"""Supplementary read-only online snapshot for code-only XASS Web maintenance.

A SQLite backup uses the real committed view, including its WAL. Volatile SQLite
sidecars are not copied as data. Abort on any change to the non-DB inventory.
The offline snapshot is still required for migrations and Telegram upgrades.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time

from app.services.server_migration import _no_symlinks
from deploy.synology import live, worker_backup as wb
from deploy.synology.worker_backup import need

SQLITE_FILES = {live.DB, live.DB + "-wal", live.DB + "-shm", live.DB + "-journal"}


def online_db(source, target, timeout=110):
    for p in (source, target):
        _no_symlinks(p)
    need(source.is_file() and source.stat().st_nlink==1 and not target.exists())
    deadline=time.monotonic()+timeout
    def progress(status,remaining,total):
        need(time.monotonic()<deadline)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True, timeout=5)) as src:
        src.execute("PRAGMA query_only=ON")
        src.execute("PRAGMA trusted_schema=OFF")
        with target.open('xb'):
            pass
        with closing(sqlite3.connect(target, timeout=5)) as dst:
            dst.execute("PRAGMA trusted_schema=OFF")
            dst.execute("PRAGMA synchronous=FULL")
            src.backup(dst,pages=512, progress=progress, sleep=0.1)
            need(dst.execute("PRAGMA journal_mode=delete").fetchone()==("delete",))
            need(dst.execute("PRAGMA integrity_check").fetchall()==[("ok",)])
            need(dst.execute("PRAGMA foreign_key_check").fetchone() is None)
    with target.open('r+b') as f:
        os.fsync(f.fileno())
    return live.checksum(target)


def snapshot(root, destination, inspect=wb.bots.inspect_data):
    source, dest = root / "telegram", destination / wb.NAME
    for p in (root, source, destination, dest):
        _no_symlinks(p)
    need(source.is_dir() and destination.is_dir() and not dest.exists())
    need(not root.resolve().is_relative_to(destination.resolve())
         and not destination.resolve().is_relative_to(root.resolve()))
    need(all((source / name).is_dir() for name in ("data/media", "data/music-library")))
    attrs = wb.inventory(source, source=True)
    need(shutil.disk_usage(destination).free > sum(s for s, _, _ in attrs.values()) + 1024**3)
    current = wb.private_stage(destination)
    need(not any(current.iterdir()))
    for name in ("data/media", "data/music-library"):
        (current / name).mkdir(mode=0o700, parents=True, exist_ok=False)
    def fixed(entries):
        return {k:v for k,v in entries.items() if k not in SQLITE_FILES}
    files = fixed(attrs)
    def stable():
        need(files == fixed(wb.inventory(source, source=True)))
    digest = hashlib.sha256()
    for i, name in enumerate(sorted(files), 1):
        wanted = live.checksum(source / name)
        out = current / name
        size = files[name][0]
        live.copy_verified(source / name, out, size, wanted)
        need(live.checksum(out) == wanted)
        digest.update(json.dumps([name, size, wanted], separators=(",",":")).encode()+b"\n")
        if i % 1000 == 0:
            print(json.dumps({"phase":"backup_copy","files":i}), flush=True)
    stable()
    db = current / live.DB
    db_hash = online_db(source / live.DB, db)
    digest.update(json.dumps([live.DB, db.stat().st_size, db_hash], separators=(",",":")).encode()+b"\n")
    result = inspect(current)
    need(not result["locked"] and live.checksum(db) == db_hash)
    need(set(wb.inventory(current)) == set(files) | {live.DB})
    stable()
    live.sync_dir(current / "data")
    live.sync_dir(current)
    need(not dest.exists())
    current.rename(dest)
    live.sync_dir(destination)
    return {"phase":"online_verified", "files":len(files)+1, "copied_sha256":digest.hexdigest(),
            "db_sha256":db_hash, **{k:result[k] for k in ("messages","revisions","assets","tracks","unavailable")}}


def isolated_copy():
    from deploy.synology.acceptance import isolated
    os.umask(0o077)
    isolated()
    need(os.geteuid()>0 and os.statvfs("/").f_flag & os.ST_RDONLY)
    need(os.statvfs(wb.ROOT).f_flag & os.ST_RDONLY and not os.statvfs(wb.BACKUPS).f_flag & os.ST_RDONLY)
    need(not any(Path(p).exists() for p in ("/run/xass", "/run/vpn", "/var/run/docker.sock")))
    need(wb.ROOT.stat().st_uid == wb.BACKUPS.stat().st_uid == os.geteuid())
    print(json.dumps(snapshot(wb.ROOT, wb.BACKUPS)), flush=True)


def isolated_audio():
    import tempfile
    from types import SimpleNamespace
    import wave
    from deploy.synology.acceptance import isolated
    from app.services import music_compatibility as compat
    os.umask(0o077)
    isolated()
    need(os.geteuid()>0 and os.statvfs("/").f_flag & os.ST_RDONLY)
    need(os.statvfs("/srv/live/telegram").f_flag & os.ST_RDONLY)
    need(not any(Path(p).exists() for p in ("/run/xass", "/run/vpn", "/var/run/docker.sock")))
    need(shutil.which("ffprobe") is None)
    decoder = compat.ffmpeg_executable()
    need(decoder and live.checksum(Path(decoder)) ==
         "e7e7fb30477f717e6f55f9180a70386c62677ef8a4d4d1a5d948f4098aa3eb99")
    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        root = Path(work)
        path = root / ("1"*32 + ".wav")
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1,2,16000,0,"NONE","not compressed"))
            stream.writeframes(b"\x01\x18\xff\xe7"*8000)
        track = SimpleNamespace(storage_name=path.name, sha256=live.checksum(path), mime="audio/wav")
        need(compat.prepare(root, track, ["pcm_s16le"])["path"] == path)
        for target in ("flac", "mp3"):
            result = compat.prepare(root, track, [target])
            codec, seconds = compat.probe_codec(result["path"])
            need(codec == target and abs(seconds-1)<.25 and live.checksum(path)==track.sha256)
    print(json.dumps({"phase":"compatibility_verified","pcm":1,"flac":1,"mp3":1}), flush=True)
