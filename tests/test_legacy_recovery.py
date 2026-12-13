from __future__ import annotations

from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest

from app.services import legacy_recovery as recovery
from app.services.server_backup import restore_snapshot
from deploy.synology import intake


class LegacyRecoveryTests(unittest.TestCase):
    def setUp(self):
        import zstandard
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input = self.root / "source"
        self.input.mkdir()
        self.archive = self.root / intake.FILENAME
        self.pc = self.root / "pc"
        (self.pc / "media").mkdir(parents=True)
        self.key = "synthetic-only-recovery-test"
        self.db = self.input / recovery.DB
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(r"""
                CREATE TABLE app_config(id INTEGER PRIMARY KEY, away_mode_enabled INT,service_base_url TEXT);
                INSERT INTO app_config VALUES(1,1,'https://old.invalid');
                CREATE TABLE agent_commands(id INTEGER PRIMARY KEY,status TEXT,result TEXT);
                INSERT INTO agent_commands VALUES(1,'pending',NULL),(2,'delivered',NULL),(3,'awaiting_media',NULL),(4,'completed','ok');
                CREATE TABLE agent_credentials(is_active INT);
                INSERT INTO agent_credentials VALUES(1);
                CREATE TABLE agent_archive_targets(enabled INT);
                INSERT INTO agent_archive_targets VALUES(1);
                CREATE TABLE agent_pair_codes(is_active INT);
                INSERT INTO agent_pair_codes VALUES(1);
                CREATE TABLE message_logs(id INT PRIMARY KEY, chat_id INT,telegram_message_id INT,deleted INT);
                INSERT INTO message_logs VALUES(1,11,101,0),(2,11,102,0),(3,11,103,1),(4,11,104,0);
                CREATE TABLE message_revisions(id INT PRIMARY KEY);
                CREATE TABLE media_assets(id INT PRIMARY KEY,message_id INT,file_unique_id TEXT,file_size INT,
                    local_path TEXT,download_error TEXT,archive_allowed INT);
                INSERT INTO media_assets VALUES(1,1,'a',4,'data\media\old.jpg',NULL,1),
                    (2,2,'b',5,NULL,NULL,1),(3,3,'c',5,NULL,NULL,1),(4,4,'d',5,NULL,NULL,0);
            """)
        (self.pc / "media" / "new.bin").write_bytes(b"added")
        self.pc_db = self.pc / "xass-archive.sqlite3"
        with closing(sqlite3.connect(self.pc_db)) as db, db:
            db.executescript("""
                CREATE TABLE messages(id INT,chat_id INT,telegram_message_id INT);
                INSERT INTO messages VALUES(2,11,102),(3,11,103),(4,11,104);
                CREATE TABLE media(asset_id INT,message_id INT,file_unique_id TEXT,file_size INT,checksum TEXT,saved INT,local_path TEXT);
            """)
            for n, uid in ((2, "b"), (3, "c"), (4, "d")):
                db.execute("INSERT INTO media VALUES(?,?,?,?,?,1,?)",
                           (n, n, uid, 5, hashlib.sha256(b"added").hexdigest(), "/not/to/be/read"))
        self.app = self.input / "xass-app-20260819.tar.zst"
        self.system = self.input / "xass-system-20260819.tar.zst"
        self.system.write_bytes(b"not imported")
        self.files = [("data/media/old.jpg", b"test"), ("data/profile.json", b"{}"),
                      (".env", b"BOT_TOKEN=do-not-import"), ("data/serverredus.db", b"raw DB ignored"),
                      (".git/refs/heads/main", b"not code"), ("app/main.py", b"never execute")]
        self.zstd = zstandard
        self.source()

    def source(self):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for name, body in self.files:
                info = tarfile.TarInfo(recovery.ROOT + name)
                if body is None:
                    info.type, info.linkname = tarfile.SYMTYPE, "../../outside"
                else:
                    info.size = len(body)
                tar.addfile(info, io.BytesIO(body or b""))
        self.app.write_bytes(self.zstd.ZstdCompressor().compress(raw.getvalue()))
        meta = {"created_at": "2026-08-19", "files": [
            {"name": file.name, "size": file.stat().st_size, "sha256": recovery.digest(file),
             "verified_entries": len(self.files)} for file in (self.app, self.system, self.db)
        ]}
        (self.input / "BACKUP-MANIFEST.json").write_text(json.dumps(meta))

    def test_roundtrip_only_matching_pc_media_and_safe_state(self):
        before = recovery.digest(self.db)
        result = recovery.convert(self.input, self.archive, self.key, pc=self.pc)
        self.assertEqual((result["pc_links"], result["normalized"], result["unavailable"], result["cancelled"]), (1, 1, 2, 3))
        self.assertEqual(before, recovery.digest(self.db))
        output = self.root / "staging"
        restore_snapshot(self.archive, output, password=self.key)
        self.assertEqual(recovery.verify_restored(output), result)
        self.assertFalse((output / "app/main.py").exists())
        self.assertNotIn("do-not-import", (output / ".env").read_text())
        self.assertFalse((output / ".git").exists())
        with recovery.database(output / "data/serverredus.db") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_commands WHERE status='failed'").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT is_active FROM agent_pair_codes").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT service_base_url FROM app_config").fetchone()[0], None)
        (output / "data/media/old.jpg").write_bytes(b"oops")
        with self.assertRaises(ValueError):
            recovery.verify_restored(output)

    def test_client_identity_mismatch_never_attaches(self):
        with closing(sqlite3.connect(self.pc_db)) as db, db:
            db.execute("UPDATE messages SET chat_id=99")
        self.assertEqual(recovery.convert(self.input, self.archive, self.key, pc=self.pc)["pc_links"], 0)

    def test_incomplete_or_corrupt_pc_source_fails_closed(self):
        (self.pc / "media/new.bin").write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            recovery.convert(self.input, self.archive, self.key, pc=self.pc)
        self.assertFalse(self.archive.exists())

    def test_paths_links_duplicates_and_missing_media_abort_encryption(self):
        for other in (("data/media/link", None), ("data/media/../escape", b"no"),
                      ("data/media/OLD.jpg", b"test"), ("data/media/a:b", b"no")):
            with self.subTest(other=other):
                self.files.append(other)
                self.source()
                with self.assertRaises(ValueError):
                    recovery.convert(self.input, self.archive, self.key)
                self.assertFalse(self.archive.exists())
                self.files.pop()
        self.files.pop(0)
        self.source()
        with self.assertRaises(ValueError):
            recovery.convert(self.input, self.archive, self.key)
        self.assertFalse(self.archive.exists())

    def test_refuses_bad_checksum_and_nonempty_targets(self):
        self.archive.write_bytes(b"untouched")
        checksum = recovery.digest(self.archive)
        self.assertEqual(intake.verify_delivery(self.root, checksum), self.archive)
        with self.assertRaises(ValueError):
            intake.verify_delivery(self.root, "0" * 64)
        with self.assertRaises(ValueError):
            recovery.convert(self.input, self.archive, self.key)
        self.assertEqual(self.archive.read_bytes(), b"untouched")
        with self.assertRaises(ValueError):
            intake.check_target(self.input, self.archive)
        self.system.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            recovery.verified_sources(self.input)

    def test_legacy_recovery_refuses_active_journal_and_unknown_db(self):
        Path(str(self.db) + "-wal").write_bytes(b"active")
        with self.assertRaises(ValueError):
            recovery.convert(self.input, self.archive, self.key)
        self.assertFalse(self.archive.exists())
