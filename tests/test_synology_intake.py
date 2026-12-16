from __future__ import annotations

import json
import secrets
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import wave

from deploy.synology import intake
from cryptography.exceptions import InvalidTag
from app.services import legacy_recovery
from app.services.recovery_envelope import SIDECAR, protect, unlock
from app.services.server_backup import encrypted_writer, encrypt_file


def fixture(target, password):
    """Build only synthetic, explicitly fake records used in the network-free smoke test."""
    from sqlalchemy import create_engine
    from app.db import Base, register_models

    register_models()
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            tables = [t for t in Base.metadata.sorted_tables if t.name not in {"music_tracks"}]
            Base.metadata.create_all(conn, tables=tables)
            conn.exec_driver_sql("INSERT INTO message_logs(id,chat_id,chat_type,telegram_message_id,"
                                "direction,message_date,deleted,created_at,updated_at,raw_event) VALUES "
                                "(1,1,'private',1,'in',CURRENT_TIMESTAMP,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,'{}')")
            conn.exec_driver_sql("INSERT INTO media_assets(id,message_id,media_type,file_id,file_size,local_path,"
                                "archive_allowed,created_at) VALUES(1,1,'photo','fixture',6,'data/media/m.bin',1,CURRENT_TIMESTAMP)")
            raw = conn.connection.driver_connection.serialize()
    finally:
        engine.dispose()
    report = {"messages": 1, "revisions": 0, "assets": 1, "unavailable": 0, "pc_links": 0}
    meta = {"format": "xass-server", "version": 1, "source_root": "/fixture", "path_map": {},
            "revision": "data-only", "database": "sqlite", "recovery": report}
    index = {}
    with encrypted_writer(target, password=password) as writer, tarfile.open(fileobj=writer, mode="w|gz") as tar:
        for name, body in (("database/sqlite.db", raw), ("settings.json", b"{}"), ("payload/data/media/m.bin", b"sample")):
            legacy_recovery.add_bytes(tar, name, body, index)
        legacy_recovery.add_bytes(tar, "payload/data/recovery-index.json", json.dumps(index).encode(), index)
        legacy_recovery.add_bytes(tar, "manifest.json", json.dumps(meta).encode(), index)


class SynologyIntakeTests(unittest.TestCase):
    def test_explicit_activation_keeps_inner_guard_until_last_and_retries(self):
        from deploy.migrate import activate
        with tempfile.TemporaryDirectory() as work:
            base = Path(work)
            inbox = base / "inbox"
            inbox.mkdir()
            source = inbox / intake.FILENAME
            password = secrets.token_urlsafe(36)
            fixture(source, password)
            output = base / "out"
            output.mkdir(mode=0o700)
            nested = inbox / "output"
            nested.mkdir(mode=0o700)
            with self.assertRaises(ValueError):
                intake.check_target(nested, source)
            intake.stage(source, output, password)
            root = output / "staged"
            outer, inner = root / ".migration-pending", root / "data/.migration-pending"
            with self.assertRaises(ValueError):
                activate(root, False)
            body = inner.read_bytes()
            inner.write_bytes(b"other operator lock")
            with self.assertRaises(ValueError):
                activate(root, True)
            self.assertTrue(outer.exists())
            self.assertTrue(inner.exists())
            inner.write_bytes(body)
            real = Path.unlink
            def fail_at_last(path, *args, **kwargs):
                if path == inner:
                    raise OSError("simulated failure")
                return real(path, *args, **kwargs)
            with patch.object(Path, "unlink", fail_at_last), self.assertRaises(OSError):
                activate(root, True)
            self.assertFalse(outer.exists())
            self.assertTrue(inner.exists())
            with self.assertRaises(ValueError):
                activate(root, False)
            activate(root, True)
            self.assertFalse(inner.exists())
            self.assertFalse(outer.exists())
            with self.assertRaises(ValueError):
                activate(root, True)

    def test_password_envelope_tamper_misassociation_and_existing_key(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / SIDECAR
            password = "fixture-only-passphrase"
            secret = secrets.token_urlsafe(36)
            expected = "41" * 32
            protect(path, expected, secret, password)
            self.assertNotIn(secret, path.read_text())
            self.assertNotIn(password, path.read_text())
            self.assertEqual(unlock(path, expected, password), secret)
            with self.assertRaises(FileExistsError):
                protect(path, expected, secret, password)
            with self.assertRaises(InvalidTag):
                unlock(path, expected, password + "1")
            with self.assertRaises(ValueError):
                unlock(path, "42" * 32, password)
            data = json.loads(path.read_bytes())
            data["archive"] = "42" * 32
            path.write_text(json.dumps(data))
            with self.assertRaises(InvalidTag):
                unlock(path, "42" * 32, password)

    def test_isolated_intake(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            inbox, out = folder / "inbox", folder / "output"
            inbox.mkdir()
            out.mkdir(mode=0o700)
            source = inbox / intake.FILENAME
            password = secrets.token_urlsafe(36)
            fixture(source, password)
            checksum = intake.digest(source)
            protect(inbox / SIDECAR, checksum, password, "test-recovery-password")
            password = unlock(inbox / SIDECAR, checksum, "test-recovery-password")
            self.assertEqual(intake.verify_delivery(inbox, checksum), source)
            with self.assertRaises(ValueError):
                intake.stage(source, out, password + "X")
            self.assertEqual(list(out.iterdir()), [])
            self.assertEqual(intake.stage(source, out, password)["messages"], 1)
            self.assertTrue((out / "staged/data/.migration-pending").is_file())
            self.assertTrue((out / "staged/.migration-pending").is_file())
            self.assertEqual(checksum, intake.digest(source))
            example = folder / "test.wav"
            with wave.open(str(example), "wb") as track:
                track.setparams((1, 2, 8000, 0, "NONE", ""))
                track.writeframes(b"\0" * 16000)
            encrypted = inbox / "test.wav.xass-encrypted"
            encrypt_file(example, encrypted, password=password)
            song_hash = intake.digest(encrypted)
            with self.assertRaises(ValueError):
                intake.import_song(out / "staged", encrypted, "00" * 32, password)
            self.assertEqual(intake.import_song(out / "staged", encrypted, song_hash, password), 1)
            self.assertEqual(intake.import_song(out / "staged", encrypted, song_hash, password), 0)
            with legacy_recovery.database(out / "staged/data/serverredus.db") as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM message_logs").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM music_tracks").fetchone()[0], 1)
            songs = list((out / "staged/data/music-library").glob("*.wav"))
            self.assertEqual(len(songs), 1)
            self.assertEqual(intake.digest(songs[0]), intake.digest(example))
            with self.assertRaises(ValueError):
                intake.stage(source, out, password)


if __name__ == "__main__":
    unittest.main()
