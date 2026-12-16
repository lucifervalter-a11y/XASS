from contextlib import redirect_stdout, closing
import io
import json
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from deploy.synology import bots, live
from deploy.synology import status


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_has_only_fixed_fields_and_no_telegram_metadata(self):
        with tempfile.TemporaryDirectory() as name, redirect_stdout(io.StringIO()) as out:
            path = Path(name).resolve()
            status.emit(path, "waiting_for_telegram", retry_seconds=30, owner=9001, queued="SECRET",
                        details="SECRET", url="https://example.invalid", BOT_TOKEN="SECRET")
            data = (path / status.FILENAME).read_text(encoding="utf-8")
            self.assertNotIn("SECRET", out.getvalue() + data)
            self.assertNotIn("9001", out.getvalue() + data)
            self.assertEqual(set(json.loads(data)), {"service", "time_utc", "phase", "status", "retry_seconds"})
            status.emit(path, "online", processed=100)
            self.assertEqual(json.loads((path/status.FILENAME).read_text(encoding="utf-8"))["processed"], 100)
            self.assertEqual(set(path.iterdir()), {path / status.FILENAME, path / status.indicator("online")})
            self.assertTrue(status.is_indicator(path / status.indicator("online")))
            self.assertEqual(status.LABELS.keys(), status.STATES.keys())
            with self.assertRaises(ValueError):
                status.emit(path, "unknown-secret-value")

    async def test_unreachable_retries_without_polling_or_logging_token(self):
        stop = bots.Stop("telegram_http_429")
        stop.retry_after = 413
        check = AsyncMock(side_effect=[bots.Stop("telegram_unreachable"), bots.Stop("telegram_unreachable"),
                                       stop, {"queued": 9}])
        wait = AsyncMock()
        output = io.StringIO()
        with patch.object(bots, "preflight", check), redirect_stdout(output):
            result = await live.wait_for_telegram(bots, {"BOT_TOKEN": "private-fixture"}, sleeper=wait)
        self.assertEqual(wait.await_count, 3)
        self.assertEqual([x.args[0] for x in wait.await_args_list], [10, 20, 413])
        self.assertEqual(result["queued"], 9)
        self.assertNotIn("private-fixture", output.getvalue())

    async def test_conflict_requires_human_review(self):
        for refusal in ("telegram_wrong_bot", "telegram_webhook_active_or_unknown", "telegram_http_409"):
            with patch.object(bots, "preflight", AsyncMock(side_effect=bots.Stop(refusal))):
                waiter = AsyncMock()
                with self.assertRaises(bots.Stop):
                    await live.wait_for_telegram(bots, {}, sleeper=waiter)
                waiter.assert_not_called()


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        source, dest = root / "snapshot", root / "worker"
        dest.mkdir()
        (source / "data/media").mkdir(parents=True)
        for guard in (live.GUARD, "data/"+live.GUARD):
            (source / guard).touch()
        (source / ".env").write_text("NOT_FOR_COPY=fixture")
        (source / "migration-manifest.json").write_text("{}")
        media = source / "data/media/test.txt"
        media.write_bytes(b"fixture")
        (source / live.PINS[1]).write_text(json.dumps({"payload/data/media/test.txt": [7, live.checksum(media)]}))
        with closing(sqlite3.connect(source / live.DB)) as db:
            db.execute("CREATE TABLE music_tracks (storage_name TEXT, size INTEGER, sha256 TEXT, deleted INTEGER)")
            db.commit()
        self.source, self.dest = source, dest
        self.pins = [live.checksum(source / key) for key in live.PINS]

    def prepare(self, owner=123):
        return live.prepare(self.source, self.dest, self.pins, owner,
                            lambda p, thorough=True: {"locked": bots.locked(p)})

    def test_pinned_copy_crash_and_retry_preserves_original_and_edits(self):
        copy = live.copy_verified
        def fail(src, *args):
            if src.name == "test.txt":
                raise OSError("test interruption")
            return copy(src, *args)
        with patch.object(live, "copy_verified", fail), self.assertRaises(OSError):
            self.prepare()
        self.assertFalse((self.dest / "telegram").exists())
        self.assertTrue(bots.locked(self.source))
        active = self.prepare()
        self.assertFalse(bots.locked(active))
        self.assertFalse((active / ".env").exists())
        self.assertEqual((active / "data/media/test.txt").read_bytes(), b"fixture")
        with closing(sqlite3.connect(active / live.DB)) as db:
            db.execute("CREATE TABLE changes(id INTEGER)")
            db.commit()
        changed = live.checksum(active / live.DB)
        self.assertNotEqual(changed, self.pins[0])
        self.assertEqual(live.checksum(self.prepare() / live.DB), changed)
        self.assertEqual(live.checksum(self.source / live.DB), self.pins[0])
        with self.assertRaises(ValueError):
            self.prepare(456)

    def test_reject_modified_snapshot_and_nonempty_destination(self):
        (self.dest / "unrelated").touch()
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse((self.dest / "telegram").exists())
        (self.source / live.PINS[1]).write_text("modified")
        with self.assertRaisesRegex(ValueError, "wrong_source"):
            self.prepare()

    def test_never_commits_partial_media(self):
        (self.source / "data/media/test.txt").write_bytes(b"INVALID")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse((self.dest / "telegram").exists())
