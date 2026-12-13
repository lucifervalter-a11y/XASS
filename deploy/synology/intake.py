#!/usr/bin/env python3
"""Offline, single-use intake. Never imports app.main, activates a bot or starts HTTP."""
from __future__ import annotations

import argparse
import getpass
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.services.legacy_recovery import check, digest, verify_restored
from app.services.recovery_envelope import SIDECAR, unlock
from app.services.server_backup import MAX_BYTES, decrypt_file, restore_snapshot
from app.services.server_migration import _no_symlinks

FILENAME = "XASS-data.xass-server"


def verify_delivery(inbox: Path, expected: str) -> Path:
    check(re.fullmatch(r"[a-fA-F0-9]{64}", expected), "Expected a SHA-256 from the source PC")
    _no_symlinks(inbox)
    archive = inbox / FILENAME
    _no_symlinks(archive)
    info = archive.stat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= MAX_BYTES + 9000)
    check(hmac.compare_digest(digest(archive), expected.lower()), "SHA-256 mismatch; abort")
    return archive


def check_target(base: Path, archive: Path):
    _no_symlinks(base)
    check(base.is_dir() and not any(base.iterdir()), "Only a new, empty private output directory is accepted")
    check(not base.is_relative_to(archive.parent) and not archive.is_relative_to(base))
    if os.name == "posix":
        info = base.stat()
        check(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) & 0o077 == 0,
              "Output must be private and owned by the restore user")
        check(os.geteuid() != 0, "Do not run restore as root")
    check(shutil.disk_usage(base).free >= 3 * archive.stat().st_size + 1024**3, "Insufficient space")


def upgrade(root: Path, report: dict):
    # Load only the code shipped in this image. Do not initialize the bot,
    # read restored settings into this process or run service startup handlers.
    from sqlalchemy import create_engine, event
    from sqlalchemy.engine import URL
    from app.db import Base, _apply_runtime_migrations, register_models

    check((root / ".migration-pending").is_file())
    register_models()
    path = root / "data/serverredus.db"
    _no_symlinks(path)
    engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)

    @event.listens_for(engine, "connect")
    def protect(connection, _):
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA temp_store=MEMORY")
        connection.execute("PRAGMA foreign_keys=ON")

    try:
        for _ in range(2):
            with engine.begin() as conn:
                Base.metadata.create_all(conn)
                _apply_runtime_migrations(conn)
                for table in Base.metadata.sorted_tables:
                    columns = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(" + table.name + ")")}
                    check(set(table.columns.keys()) <= columns, "Missing current schema columns")
                for key, table in (("messages", "message_logs"), ("revisions", "message_revisions"), ("assets", "media_assets")):
                    check(conn.exec_driver_sql("SELECT COUNT(*) FROM " + table).scalar() == report[key])
                check(conn.exec_driver_sql("PRAGMA integrity_check").all() == [("ok",)])
                check(conn.exec_driver_sql("PRAGMA foreign_key_check").first() is None)
                check(conn.exec_driver_sql("SELECT COUNT(*) FROM music_tracks").scalar() == 0)
    finally:
        engine.dispose()


def import_song(root: Path, source: Path, checksum: str, password: str):
    """Only import one explicitly selected, encrypted XASS replica into a locked staging library."""
    from sqlalchemy import create_engine, select
    from sqlalchemy.engine import URL
    from app.music_models import MusicTrack
    from app.services.audio_inspection import inspect_audio

    check((root / ".migration-pending").is_file())
    _no_symlinks(source)
    check(re.fullmatch("[0-9a-f]{64}", checksum) and source.is_file() and source.stat().st_nlink == 1)
    check(source.stat().st_size <= 256 * 1024**2 + 9000 and digest(source) == checksum)
    ext = Path(source.stem).suffix.lower()
    check(ext in {".mp3", ".wav", ".m4a", ".flac", ".ogg"})
    library = root / "data/music-library"
    _no_symlinks(library)
    library.mkdir(mode=0o700, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(root / "data/serverredus.db")), hide_parameters=True)
    try:
        with tempfile.TemporaryDirectory(dir=library) as work:
            path = Path(work) / ("audio" + ext)
            decrypt_file(source, path, password=password)
            label = "Восстановлено с ПК" + ext
            metadata = inspect_audio(path, label)
            with engine.begin() as conn:
                conn.exec_driver_sql("PRAGMA trusted_schema=OFF")
                if conn.scalar(select(MusicTrack.id).where(MusicTrack.sha256 == metadata["sha256"])) is not None:
                    return 0
                name = secrets.token_hex(16) + ext
                check(not (library / name).exists())
                path.rename(library / name)
                conn.execute(MusicTrack.__table__.insert().values(filename=label, storage_name=name, **metadata))
                check(digest(library / name) == metadata["sha256"])
                check(conn.exec_driver_sql("PRAGMA foreign_key_check").first() is None)
            return 1
    finally:
        engine.dispose()


def stage(archive: Path, base: Path, password: str, *, song: Path | None = None, song_sha256: str = ""):
    check_target(base, archive)
    with tempfile.TemporaryDirectory(prefix=".intake-", dir=base) as tmp:
        target = Path(tmp) / "staging"
        manifest = restore_snapshot(archive, target, password=password)
        check(manifest["revision"] == "data-only" and manifest["database"] == "sqlite")
        report = verify_restored(target)
        upgrade(target, report)
        # Keep XASS's migration guard in place, including in the mounted data directory.
        with (target / "data/.migration-pending").open("xb") as fence:
            fence.write(b"Offline recovery only. Do not start before explicit cutover.\n")
        summary = {key: int(report[key]) for key in ("messages", "revisions", "assets", "unavailable", "pc_links")}
        if song is not None:
            summary["music"] = import_song(target, song, song_sha256, password)
        check(not (base / "staged").exists() and not (base / "staged").is_symlink())
        target.rename(base / "staged")
        return summary


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("verify", "stage"))
    parser.add_argument("--inbox", type=Path, default=Path("/inbox"))
    parser.add_argument("--output", type=Path, default=Path("/restore"))
    parser.add_argument("--sha256", default=os.environ.get("XASS_EXPECTED_SHA256", ""))
    parser.add_argument("--song", type=Path, help="Optional encrypted replica using the archive key")
    parser.add_argument("--song-sha256", default="")
    args = parser.parse_args()
    try:
        archive = verify_delivery(args.inbox.absolute(), args.sha256)
        print("Verified SHA-256 and length:", archive.stat().st_size, flush=True)
        if args.command == "stage":
            check(sys.stdin.isatty(), "Interactive console required")
            secret = getpass.getpass("XASS recovery passphrase: ")
            wrapped = archive.parent / SIDECAR
            _no_symlinks(wrapped)
            if wrapped.exists():
                secret = unlock(wrapped, args.sha256.lower(), secret)
            summary = stage(archive, args.output.absolute(), secret, song=args.song, song_sha256=args.song_sha256)
            print(json.dumps({"offline": True, **summary}))
    except Exception as exc:
        # Even database errors and filenames can include private material.
        print("Offline intake failed:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
