from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from scripts import synology_online_snapshot as hot


class OnlineSnapshotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "live"
        self.src = self.root / "telegram"
        self.dest = Path(tmp.name) / "backups"
        self.dest.mkdir()
        (self.src / "data/media").mkdir(parents=True)
        (self.src / "data/music-library").mkdir()
        (self.src / "data/media/test").write_bytes(b"fixture")
        for marker in (hot.live.MARKER, *hot.live.PINS[1:]):
            (self.src / marker).write_bytes(b"{}")
        self.db = sqlite3.connect(self.src / hot.live.DB)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.execute("PRAGMA journal_mode=wal").fetchone()[0], "wal")
        self.db.execute("PRAGMA wal_autocheckpoint=0")
        self.db.execute("CREATE TABLE sample (n INTEGER PRIMARY KEY)")
        self.db.execute("INSERT INTO sample VALUES (101)")
        self.db.commit()
        self.db.execute("INSERT INTO sample VALUES (102)")
        self.target = self.dest / hot.wb.NAME

    def inspect(self, data):
        with closing(sqlite3.connect(data / hot.live.DB)) as db:
            self.assertEqual(db.execute("SELECT n FROM sample").fetchall(), [(101,)])
        return dict(locked=False, messages=1, revisions=1, assets=1, tracks=0, unavailable=0)

    def test_committed_wal_included_open_transaction_excluded(self):
        report = hot.snapshot(self.root, self.dest, self.inspect)
        self.assertEqual(report["phase"], "online_verified")
        self.assertEqual(report["files"], 5)
        self.assertEqual(hot.live.checksum(self.target / hot.live.DB), report["db_sha256"])
        self.assertTrue(self.db.in_transaction)
        self.db.commit()
        self.inspect(self.target)
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse((self.target / (hot.live.DB + suffix)).exists())
        with self.assertRaises(ValueError):
            hot.snapshot(self.root, self.dest, self.inspect)
        self.inspect(self.target)

    def test_change_during_inspection_not_published(self):
        def change(data):
            (self.src / "data/media/new").write_bytes(b"added")
            return self.inspect(data)
        with self.assertRaises(ValueError):
            hot.snapshot(self.root, self.dest, change)
        self.assertFalse(self.target.exists())

    def test_nested_secret_refused(self):
        (self.src / "data/media/.env").write_bytes(b"not-a-token")
        with self.assertRaises(ValueError):
            hot.snapshot(self.root, self.dest, self.inspect)
        self.assertFalse(self.target.exists())

    def test_inspection_failure_preserves_source_and_old_backup(self):
        old = self.dest / "older"
        old.write_bytes(b"previous")
        with self.assertRaises(ValueError):
            hot.snapshot(self.root, self.dest, lambda _: dict(locked=True))
        self.assertFalse(self.target.exists())
        self.assertEqual(old.read_bytes(), b"previous")
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sample").fetchone()[0], 2)
