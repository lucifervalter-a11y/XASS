"""Run a private Telegram copy from a verified, read-only NAS restore.

Never make the restored source bootable. Publish a new, owner-verified working
directory with one rename; preserve it on restart. No reverse proxy required.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3

from app.services.integration_route import MESSAGES
from app.services.server_migration import _no_symlinks, _safe_relative
from deploy.synology.status import FILENAME, emit, is_indicator

DB = "data/serverredus.db"
MARKER = ".xass-telegram-copy-v1"
GUARD = ".migration-pending"
PINS = (DB, "data/recovery-index.json", "migration-manifest.json")
SOURCE = Path("/srv/recovery")
DEST = Path("/srv/live")


def require(ok, reason="invalid_copy"):
    if not ok:
        raise ValueError(reason)


def checksum(path):
    _no_symlinks(path)
    require(path.is_file() and path.stat().st_nlink == 1)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_inputs(source, pins):
    _no_symlinks(source)
    require(len(pins) == len(PINS))
    for name, value in zip(PINS, pins, strict=True):
        require(bool(re.fullmatch(r"[a-f0-9]{64}", value)) and checksum(source / name) == value, "wrong_source")
    for guard in (GUARD, "data/" + GUARD):
        _no_symlinks(source / guard)
        require((source / guard).is_file())


@contextmanager
def singleton(root):
    """Lock the directory, not the database. Closing the process releases it on crashes."""
    import fcntl
    _no_symlinks(root)
    require(root.is_dir() and root.stat().st_uid == os.geteuid() and os.geteuid() > 0)
    with os.fdopen(os.open(root / ".telegram-worker.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600),
                   "r+b") as lock:
        require(os.fstat(lock.fileno()).st_nlink == 1 and os.fstat(lock.fileno()).st_uid == os.geteuid())
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def sync_dir(folder):
    if os.name == "posix":
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def copy_verified(src, dst, size, expected):
    _no_symlinks(src)
    _no_symlinks(dst)
    require(src.is_file() and src.stat().st_nlink == 1 and src.stat().st_size == size)
    if dst.exists():
        require(checksum(dst) == expected)
        return
    dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    import tempfile
    fd, temp = tempfile.mkstemp(prefix=".copy-", dir=dst.parent)
    try:
        h = hashlib.sha256()
        with os.fdopen(fd, "wb") as target, src.open("rb") as source:
            while block := source.read(1024 * 1024):
                h.update(block)
                target.write(block)
            target.flush()
            os.fsync(target.fileno())
        require(h.hexdigest() == expected and not dst.exists())
        Path(temp).rename(dst)
    finally:
        Path(temp).unlink(missing_ok=True)


def signature(pins, owner):
    return hashlib.sha256((":".join(pins) + ":" + str(owner)).encode("ascii")).hexdigest()


def validate_instance(root, pins, owner):
    for name in (MARKER, DB, ".env", GUARD, "data/" + GUARD, "data/media", "data/music-library"):
        _no_symlinks(root / name)
    require((root / MARKER).is_file() and (root / MARKER).stat().st_size == 64)
    require((root / MARKER).read_text(encoding="ascii") == signature(pins, owner))
    require((root / DB).is_file() and (root / DB).stat().st_nlink == 1)
    require(checksum(root / PINS[1]) == pins[1])
    require(not any((root / name).exists() for name in (".env", GUARD, "data/" + GUARD)))
    require((root / "data/media").is_dir() and (root / "data/music-library").is_dir())
    return root


def prepare(source, dest, pins, owner, inspect):
    """Whitelist the data used by this dedicated worker. No .env, source code or agent state."""
    _no_symlinks(dest)
    require(dest.is_dir() and source.resolve() != dest.resolve())
    require(not source.resolve().is_relative_to(dest.resolve()) and not dest.resolve().is_relative_to(source.resolve()))
    active = dest / "telegram"
    _no_symlinks(active)
    if active.exists():
        return validate_instance(active, pins, owner)
    verify_inputs(source, pins)
    require(inspect(source)["locked"] is True)
    work = dest / (".preparing-" + signature(pins, owner)[:16])
    _no_symlinks(work)
    if not work.exists():
        require(all(p.name in {"@eaDir", "#recycle", ".telegram-worker.lock", FILENAME}
                    or is_indicator(p) for p in dest.iterdir()))
        work.mkdir(mode=0o700)
    require(work.is_dir())
    required = {key: ((source / key).stat().st_size, val) for key, val in zip(PINS, pins, strict=True)}
    index = json.loads((source / PINS[1]).read_bytes())
    for key, record in index.items():
        if key.startswith("payload/data/media/"):
            name = _safe_relative(key[len("payload/"):])
            size, sha = record
            require(type(size) is int and size >= 0 and bool(re.fullmatch(r"[a-f0-9]{64}", sha)))
            required[name] = (size, sha)
    with closing(sqlite3.connect((source/DB).as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        for track, length, digest in db.execute("SELECT storage_name,size,sha256 FROM music_tracks WHERE deleted=0"):
            require(track == _safe_relative(track) and "/" not in track and not track.startswith("."))
            required["data/music-library/" + track] = (length, digest)
    remaining = sum(size for key, (size, _) in required.items() if not (work / key).exists())
    require(shutil.disk_usage(work).free > remaining + 1024**3, "space_reserve")
    for folder in ("data/media", "data/music-library"):
        _no_symlinks(work / folder)
        (work / folder).mkdir(mode=0o700, parents=True, exist_ok=True)
    for n, (key, (size, sha)) in enumerate(required.items()):
        copy_verified(source / key, work / key, size, sha)
        if n and n % 1500 == 0:
            print(json.dumps({"phase": "copying", "verified": n}), flush=True)
    require(all(p.is_dir() or p.relative_to(work).as_posix() in required or p == work/MARKER or
                (p.name.startswith(".copy-") and p.is_file()) for p in work.rglob("*")))
    require(not any(p.is_symlink() for p in work.rglob("*")))
    require(not inspect(work, thorough=False)["locked"])
    marker = work / MARKER
    if not marker.exists():
        with marker.open("x", encoding="ascii") as output:
            output.write(signature(pins, owner))
            output.flush()
            os.fsync(output.fileno())
    validate_instance(work, pins, owner)
    sync_dir(work)
    require(not active.exists())
    work.rename(active)
    sync_dir(dest)
    return active


async def wait_for_telegram(bots, env, *, sleeper=asyncio.sleep, status_dir=None):
    """Do not poll or change routing until identity and webhook mode are verified."""
    failures = 0
    while True:
        try:
            status = await bots.preflight("telegram", env)
        except bots.Stop as exc:
            reason = str(exc)
            if reason not in MESSAGES and reason not in {"telegram_unreachable", "telegram_http_429"}:
                emit(status_dir, "preflight_blocked")
                raise
            failures += 1
            pause = min(300, 10 * 2 ** min(5, failures-1))
            if str(exc) == "telegram_http_429":
                pause = max(pause, getattr(exc, "retry_after", 300))
            if reason in {"route_missing", "route_invalid", "route_auth", "route_denied", "route_tls"}:
                pause = 300
            phase = reason if reason in MESSAGES else "rate_limited" if reason == "telegram_http_429" else "waiting_for_telegram"
            emit(status_dir, phase,
                 attempts=failures, retry_seconds=pause)
            await sleeper(pause)
        else:
            emit(status_dir, "preflight_ok", queued=status["queued"])
            return status


def start(bots):
    import resource
    import logging
    os.umask(0o077)
    for name in ("httpx", "httpcore", "sqlalchemy.engine", "sqlalchemy.pool"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    require(os.environ.get("XASS_SOURCE_STOPPED") == "yes" and os.environ.get("XASS_SEALED_SHA256"))
    # Ambient proxy variables can be injected by the engine. Bot clients ignore
    # them; do not make a NAS-wide setting a prerequisite for a useful status.
    require(not any(k in os.environ for k in ("BOT_TOKEN", "DISCORD_BOT_TOKEN")))
    require(all(os.statvfs(p).f_flag & os.ST_RDONLY for p in ("/", SOURCE, bots.CONFIG)))
    require(not os.statvfs(DEST).f_flag & os.ST_RDONLY)
    require(DEST.stat().st_uid == os.geteuid() and os.geteuid() > 0)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    pins = tuple(os.environ[key] for key in ("XASS_BASE_DB", "XASS_BASE_INDEX", "XASS_BASE_MANIFEST"))
    with singleton(DEST):
        verify_inputs(SOURCE, pins)
        env = bots.safe_bot_environment(SOURCE, "telegram", bots.CONFIG)
        owner = int(env["OWNER_USER_ID"])
        emit(DEST, "verifying_snapshot")
        bots.ARCHIVE = prepare(SOURCE, DEST, pins, owner, bots.inspect_data)
        bots.require_active(bots.ARCHIVE)
        bots.check_owner(bots.ARCHIVE / DB, owner)
        approved = bots.inspect_data(bots.ARCHIVE, thorough=False)
        require(not approved["locked"])
        emit(DEST, "working_copy_ready", messages=approved["messages"])
        os.chdir(bots.ARCHIVE)
        env = bots.safe_bot_environment(bots.ARCHIVE, "telegram", bots.CONFIG)
        os.environ.update(env)
        require(not Path(".env").exists())
        preflight = asyncio.run(wait_for_telegram(bots, env, status_dir=DEST))
        asyncio.run(bots.serve_telegram(status_dir=DEST, queued=preflight.get("queued")))
