"""Offline backup of a stopped XASS Telegram worker. Never overwrite an earlier snapshot."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat

from app.services.server_migration import _no_symlinks
from deploy.synology import live, bots

ROOT = Path("/srv/live")
BACKUPS = Path("/srv/backup")
NAME = "telegram-pre-vpn"
SKIP = {"@eaDir", "#recycle"}
ALLOWED = {live.MARKER, *live.PINS, live.DB + "-wal", live.DB + "-shm", live.DB + "-journal"}
PANEL_DATA = {"data/" + path for path in (
    "profile.json", "projects.json", "site_config.json", "quotes.json", "audit.log",
    "projects_audit.log", "projects-public.json", "pwa_session_generation", "telegram_bot_identity.json",
)}
PANEL_TREE = ("data/media/", "data/music-library/", "data/avatars/",
              "data/conversation_avatars/", "data/backups/", "data/projects_backups/", "assets/projects/")


def need(ok):
    if not ok:
        raise ValueError("Invalid snapshot")


@contextmanager
def lock_existing(root):
    # The worker holds LOCK_EX throughout its lifetime, even while offline.
    import fcntl
    path = root / ".telegram-worker.lock"
    _no_symlinks(path)
    with path.open("rb") as stream:
        state = os.fstat(stream.fileno())
        need(stat.S_ISREG(state.st_mode) and state.st_nlink == 1 and state.st_uid == os.geteuid())
        fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        yield


def inventory(root, *, source=False):
    out = {}
    _no_symlinks(root)
    need(root.is_dir())
    for directory, children, files in os.walk(root, followlinks=False, onerror=fail_walk):
        folder = Path(directory)
        for name in children[:]:
            if name in SKIP:
                children.remove(name)
                continue
            _no_symlinks(folder / name)
        for name in files:
            path = folder / name
            _no_symlinks(path)
            rel = path.relative_to(root).as_posix()
            if source and rel == "data/.xass-session-v1":
                # Obsolete pre-r5 key, never read it or allow it on the target.
                info = path.lstat()
                need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                continue
            need(rel in ALLOWED or rel in PANEL_DATA or rel.startswith(PANEL_TREE))
            info = path.stat()
            need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            need(not name.lower().startswith((".env", ".xass-session-")))
            need(not name.lower().endswith((".key", ".pem", ".p12", ".pfx")))
            out[rel] = (info.st_size, info.st_mtime_ns, info.st_ino)
    need({live.MARKER, *live.PINS}.issubset(out))
    return out


def fail_walk(_):
    raise ValueError("Unreadable snapshot")


def private_stage(destination):
    # DSM may apply a shared-folder ACL even to mkdir(0700). Tighten only
    # the new directory we created, before placing any owner data there.
    stage = destination / ("." + NAME + ".private.partial")
    _no_symlinks(stage)
    created = False
    try:
        stage.mkdir(mode=0o700)
        created = True
    except FileExistsError:
        pass
    need(stage.is_dir())
    if os.name == "posix":
        fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            need(os.fstat(fd).st_uid == os.geteuid())
            if created:
                os.fchmod(fd,0o700)
            info = os.fstat(fd)
            need(stat.S_IMODE(info.st_mode)==0o700 and os.path.samestat(info,stage.lstat()))
        finally:
            os.close(fd)
    return stage


def snapshot(root, destination, inspect=bots.inspect_data, *, stage_only=False):
    source = root / "telegram"
    dest = destination / NAME
    for p in (root, source, destination, dest):
        _no_symlinks(p)
    need(source.is_dir() and destination.is_dir() and not dest.exists())
    need(not root.resolve().is_relative_to(destination.resolve())
         and not destination.resolve().is_relative_to(root.resolve()))
    attrs = inventory(source, source=True)
    need(all((source / name).is_dir() for name in ("data/media", "data/music-library")))
    need(shutil.disk_usage(destination).free > sum(s for s, _, _ in attrs.values()) + 1024**3)
    current = private_stage(destination)
    for name in ("data/media", "data/music-library"):
        _no_symlinks(current / name)
        (current / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256()
    files = sorted((name, attributes) for name, attributes in attrs.items()
                   if not stage_only or name.startswith(("data/media/", "data/music-library/")))
    for i, (name, (size, _, _)) in enumerate(files, 1):
        wanted = live.checksum(source / name)
        out = current / name
        live.copy_verified(source / name, out, size, wanted)
        need(live.checksum(out) == wanted)
        digest.update(json.dumps([name, size, wanted], separators=(",", ":")).encode() + b"\n")
        if i % 1000 == 0:
            print(json.dumps({"phase": "backup_copy", "files": i}), flush=True)
    if stage_only:
        return {"phase":"backup_staged", "checked":len(attrs), "payload":len(files)}
    need(attrs == inventory(source,source=True) and attrs.keys() == inventory(current).keys())
    # Inspect the copy, not the live mount. A valid WAL may be merged on the
    # copy; count/integrity checks are performed after any such recovery.
    result = inspect(current)
    need(not result["locked"])
    need(attrs == inventory(source,source=True))
    live.sync_dir(current)
    need(not dest.exists())
    current.rename(dest)
    live.sync_dir(destination)
    return {"phase": "backup_verified", "files": len(attrs), "copied_sha256": digest.hexdigest(),
            **{k: result[k] for k in ("messages", "revisions", "assets", "tracks")}}


def main(*, stage_only=False):
    from deploy.synology.acceptance import isolated
    try:
        os.umask(0o077)
        isolated()
        need(os.statvfs(ROOT).f_flag & os.ST_RDONLY and not os.statvfs(BACKUPS).f_flag & os.ST_RDONLY)
        need(not any(Path(p).exists() for p in ("/run/xass", "/run/vpn", "/var/run/docker.sock")))
        need(ROOT.stat().st_uid == BACKUPS.stat().st_uid == os.geteuid())
        if stage_only:
            print(json.dumps(snapshot(ROOT, BACKUPS, stage_only=True)), flush=True)
            return
        with lock_existing(ROOT):
            print(json.dumps(snapshot(ROOT, BACKUPS)), flush=True)
    except BlockingIOError:
        raise SystemExit("backup_source_busy") from None
    except Exception as exc:
        trace = exc.__traceback__
        lines = []
        while trace:
            if trace.tb_frame.f_code.co_filename == __file__:
                lines.append(trace.tb_lineno)
            trace = trace.tb_next
        print(json.dumps(dict(phase="snapshot_error", kind=type(exc).__name__, lines=lines)),flush=True)
        raise SystemExit("backup_not_verified") from None
