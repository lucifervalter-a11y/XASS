"""Convert a legacy XASS tar.zst + consistent SQLite backup into a data-only snapshot.

No archived code or dotenv is loaded. A PC archive is optional and supplies
only missing, already authorized media. Its rows never create messages.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import sqlite3
import tarfile
import time
from contextlib import closing, contextmanager

from app.services.server_backup import CHUNK, MAX_BYTES, encrypted_writer
from app.services.server_migration import _no_symlinks, _prepare_sqlite_connection, _safe_relative

DB = "serverredus-consistent.db"
ROOT = "serverredus/"
CONFIG = {"data/" + name + ".json" for name in ("profile", "projects", "site_config", "quotes", "rules", "scenarios")}
PICTURES = ("data/avatars/", "assets/projects/", "assets/backgrounds/")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif"}
BAD = "Неверная или неполная копия XASS"
MAX_ITEMS = 200_000
MAX_DB = 512 * 1024**2


def check(ok, reason=BAD):
    if not ok:
        raise ValueError(reason)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified_sources(folder: Path):
    _no_symlinks(folder)
    path = folder / "BACKUP-MANIFEST.json"
    _no_symlinks(path)
    check(path.stat().st_size < 128 * 1024)
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    stamp = manifest["created_at"]
    check(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp))
    suffix = stamp.replace("-", "") + ".tar.zst"
    app_name = "xass-app-" + suffix
    required = {app_name, "xass-system-" + suffix, DB}
    files = {f["name"]: f for f in manifest["files"]}
    check(set(files) == required and len(manifest["files"]) == len(required))
    for name in sorted(required):
        spec = files[name]
        file = folder / name
        _no_symlinks(file)
        check(file.is_file() and 0 < file.stat().st_size == spec["size"] <= MAX_BYTES)
        check(digest(file) == spec["sha256"].lower(), "Не совпала контрольная сумма исходного файла")
    check((folder / DB).stat().st_size <= MAX_DB)
    return stamp, folder / app_name, files[app_name]["verified_entries"]


@contextmanager
def database(path: Path):
    _no_symlinks(path)
    check(path.is_file() and 0 < path.stat().st_size <= MAX_DB)
    for suffix in ("-wal", "-journal"):
        extra = Path(str(path) + suffix)
        _no_symlinks(extra)
        check(not extra.exists() or extra.stat().st_size == 0, "Нужна завершённая копия SQLite без активного журнала")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
        src.execute("PRAGMA query_only=ON")
        src.execute("PRAGMA trusted_schema=OFF")
        src.execute("PRAGMA temp_store=MEMORY")
        check(not src.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view') OR sql LIKE 'CREATE VIRTUAL%'").fetchone())
        validate_db(src)
        yield src


def validate_db(db):
    check(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "Повреждение базы SQLite")
    check(db.execute("PRAGMA foreign_key_check").fetchone() is None, "Ошибка связей SQLite")


def media_path(path):
    name = path.replace("\\", "/").removeprefix("./")
    check(name.startswith("data/media/") and len(name) <= 500)
    return _safe_relative(name)


def prepare(db, report):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    check({"message_logs", "message_revisions", "media_assets", "agent_commands", "app_config"} <= tables)
    check("music_tracks" not in tables, "Для актуальной базы используйте полный экспорт XASS с музыкой")
    report.update(messages=db.execute("SELECT COUNT(*) FROM message_logs").fetchone()[0],
                  revisions=db.execute("SELECT COUNT(*) FROM message_revisions").fetchone()[0],
                  assets=db.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0],
                  cancelled=db.execute("SELECT COUNT(*) FROM agent_commands WHERE status IN ('pending','delivered','awaiting_media')").fetchone()[0])
    _prepare_sqlite_connection(db, {})
    # Do not silently restore access granted months ago or wake up old agents.
    for table, field in (("agent_archive_targets", "enabled"), ("agent_credentials", "is_active")):
        if table in tables:
            db.execute(f"UPDATE {table} SET {field}=0")
    columns = {r[1] for r in db.execute("PRAGMA table_info(app_config)")}
    for col in {"away_mode_enabled", "away_schedule_enabled"} & columns:
        db.execute(f"UPDATE app_config SET {col}=0")
    for col in {"service_base_url", "iphone_shortcut_url"} & columns:
        db.execute(f"UPDATE app_config SET {col}=NULL")
    expected = {}
    report["normalized"] = 0
    for asset, path, size in db.execute("SELECT id,local_path,file_size FROM media_assets WHERE local_path IS NOT NULL").fetchall():
        name = media_path(path)
        if path != name:
            db.execute("UPDATE media_assets SET local_path=? WHERE id=?", (name, asset))
            report["normalized"] += 1
        check(name not in expected or size == expected[name])
        expected[name] = size
    return expected


def supplements(db, folder: Path, report):
    """Match both message identity and Telegram media identity; never trust stored file paths."""
    _no_symlinks(folder)
    by_hash = {}
    updates = []
    with database(folder / "xass-archive.sqlite3") as client:
        records = {row[0]: row[1:] for row in client.execute("""
            SELECT a.asset_id,a.message_id,m.chat_id,m.telegram_message_id,
                   a.file_unique_id,a.file_size,a.checksum
            FROM media a JOIN messages m ON m.id=a.message_id WHERE a.saved=1""")}
    for row in db.execute("""
            SELECT a.id,a.message_id,m.chat_id,m.telegram_message_id,a.file_unique_id,a.file_size
            FROM media_assets a JOIN message_logs m ON m.id=a.message_id
            WHERE a.local_path IS NULL AND a.archive_allowed=1 AND m.deleted=0"""):
        record = records.get(row[0])
        if not record or record[:-1] != row[1:] or not row[4] or not row[5]:
            continue
        checksum = record[-1]
        check(isinstance(checksum, str) and re.fullmatch("[a-f0-9]{64}", checksum))
        name = f"data/media/recovered/{checksum[:2]}/{checksum}.bin"
        updates.append((name, row[0]))
        by_hash[checksum] = (name, row[5])
    media = folder / "media"
    _no_symlinks(media)
    sizes = {v[1] for v in by_hash.values()}
    files = {}
    def fail(error):
        raise error

    for parent, directories, entries in os.walk(media, followlinks=False, onerror=fail):
        for name in directories:
            _no_symlinks(Path(parent) / name)
        for name in entries:
            file = Path(parent) / name
            _no_symlinks(file)
            if not file.is_file() or file.stat().st_size not in sizes:
                continue
            checksum = digest(file)
            if checksum in by_hash:
                target, size = by_hash[checksum]
                check(file.stat().st_size == size)
                files[checksum] = (target, file, size)
    check(files.keys() == by_hash.keys(), "Не все дополнительные файлы ПК найдены по SHA-256")
    db.executemany("UPDATE media_assets SET local_path=?,download_error=NULL WHERE id=? AND local_path IS NULL", updates)
    report.update(pc_links=len(updates), pc_files=len(files))
    return files


class HashReader:
    def __init__(self, src):
        self.src = src
        self.hasher = hashlib.sha256()

    def read(self, n):
        block = self.src.read(n)
        self.hasher.update(block)
        return block


def add(tar, name, size, source, index, *, checksum=None):
    _safe_relative(name)
    check(name not in index and len(index) < MAX_ITEMS and 0 <= size <= MAX_BYTES)
    record = tarfile.TarInfo(name)
    record.mode, record.size = 0o600, size
    reader = HashReader(source)
    tar.addfile(record, reader)
    actual = reader.hasher.hexdigest()
    check(checksum is None or actual == checksum, "Контрольная сумма файла изменилась во время сборки")
    index[name] = [size, actual]


def add_bytes(tar, name, data, index):
    add(tar, name, len(data), io.BytesIO(data), index)


def copy_server(source, tar, index, expected, entry_count, report):
    seen = set()
    total = items = photos = originals = 0
    for member in source:
        items += 1
        check(items <= MAX_ITEMS and 0 <= member.size <= MAX_BYTES)
        total += member.size
        check(total <= MAX_BYTES and not member.issparse())
        if member.name == ROOT[:-1] and member.isdir():
            continue
        check(member.name.startswith(ROOT))
        name = member.name[len(ROOT):]
        check(not name.startswith("/") and "\\" not in name and ".." not in name.split("/"))
        if member.isdir():
            continue
        # The input may contain venv symlinks. No link in a data directory is allowed.
        if not member.isfile():
            check(not name.startswith(("data/", *PICTURES)))
            continue
        if name.startswith("data/media/"):
            name = media_path(name)
            if name in expected:
                size = expected.pop(name)
                check(size is None or size == member.size, "Размер вложения отличается от базы")
                originals += 1
        elif name.startswith(PICTURES):
            check(PurePosixPath(name).suffix.lower() in IMAGE_EXTENSIONS)
            photos += 1
        elif name not in CONFIG:
            continue
        _safe_relative(name)
        check(name.casefold() not in seen, "Конфликт имён файлов")
        seen.add(name.casefold())
        with source.extractfile(member) as block:
            add(tar, "payload/" + name, member.size, block, index)
    check(not expected, "Часть серверных файлов недоступна")
    check(items == entry_count)
    report.update(entries=items, pictures=photos, linked_server_files=originals,
                  server_files=sum(key.startswith("payload/data/media/") for key in index))


def convert(folder: Path, destination: Path, password: str, *, pc: Path | None = None):
    import zstandard
    folder, destination = folder.absolute(), destination.absolute()
    _no_symlinks(destination)
    check(not destination.exists())
    stamp, archive, entries = verified_sources(folder)
    report = {"source_date": stamp, "pc_links": 0, "pc_files": 0}
    index = {}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        with database(folder / DB) as original:
            original.backup(db)
        with db:
            expected = prepare(db, report)
            extra = supplements(db, pc.absolute(), report) if pc else {}
        validate_db(db)
        report["unavailable"] = db.execute("SELECT COUNT(*) FROM media_assets WHERE local_path IS NULL").fetchone()[0]
        with encrypted_writer(destination, password=password) as dst, \
                gzip.GzipFile(fileobj=dst, mode="wb", compresslevel=0, mtime=0) as compressed, \
                tarfile.open(fileobj=compressed, mode="w|", bufsize=CHUNK) as tar:
            with archive.open("rb") as f, zstandard.ZstdDecompressor(max_window_size=2**27).stream_reader(f) as reader, \
                    tarfile.open(fileobj=reader, mode="r|", bufsize=CHUNK) as source:
                copy_server(source, tar, index, expected, entries, report)
            for checksum, (name, path, size) in extra.items():
                _no_symlinks(path)
                check(path.stat().st_size == size)
                with path.open("rb") as src:
                    add(tar, "payload/" + name, size, src, index, checksum=checksum)
            check(sum(s for s, _ in index.values()) + MAX_DB < MAX_BYTES)
            add_bytes(tar, "database/sqlite.db", db.serialize(), index)
            # No credentials or external endpoints are imported from the archive.
            settings = dict(use_polling=False, polling_drop_pending_updates=False, agent_api_key_enabled=False,
                            agent_updates_enabled=False, hermes_enabled=False, service_restart_mode="none",
                            setup_api_key=secrets.token_urlsafe(36), telegram_webhook_path=secrets.token_urlsafe(32),
                            telegram_secret_token=secrets.token_urlsafe(32))
            add_bytes(tar, "settings.json", json.dumps(settings).encode(), index)
            add_bytes(tar, "payload/data/recovery-index.json", json.dumps(index).encode(), index)
            manifest = dict(format="xass-server", version=1, created_at=time.time(), source_root="/legacy-xass",
                            path_map={}, skipped_links=[], unreadable_system_paths=[], revision="data-only",
                            scope="offline data only; no code or credentials from dotenv", system_config=False,
                            database="sqlite", recovery=report)
            add_bytes(tar, "manifest.json", json.dumps(manifest).encode(), index)
    return report


def verify_restored(root: Path):
    """Check a fresh, still locked restore before any code, bot or network startup."""
    _no_symlinks(root)
    check((root / ".migration-pending").is_file())
    manifest = json.loads((root / "migration-manifest.json").read_text(encoding="utf-8"))
    report = manifest["recovery"]
    index = json.loads((root / "data/recovery-index.json").read_text(encoding="utf-8"))
    check(len(index) <= MAX_ITEMS)
    for name, (size, checksum) in index.items():
        if name in ("database/sqlite.db", "settings.json"):
            # Normal restore rewrites SQLite and serializes settings as dotenv.
            continue
        check(name.startswith("payload/"))
        path = root / _safe_relative(name[len("payload/"):])
        _no_symlinks(path)
        check(path.is_file() and path.stat().st_size == size and digest(path) == checksum,
              "Проверка восстановленного файла не пройдена")
    with database(root / "data/serverredus.db") as db:
        for key, table in (("messages", "message_logs"), ("revisions", "message_revisions"), ("assets", "media_assets")):
            check(report[key] == db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0])
        check(not db.execute("SELECT 1 FROM agent_commands WHERE status IN ('pending','delivered','awaiting_media')").fetchone())
        check(not db.execute("SELECT 1 FROM agent_credentials WHERE is_active=1").fetchone())
        check(not db.execute("SELECT 1 FROM agent_archive_targets WHERE enabled=1").fetchone())
        linked = 0
        for path, size in db.execute("SELECT local_path,file_size FROM media_assets WHERE local_path IS NOT NULL"):
            info = index["payload/" + media_path(path)]
            check(size is None or size == info[0])
            linked += 1
        check(report["assets"] == report["unavailable"] + linked)
    return report
