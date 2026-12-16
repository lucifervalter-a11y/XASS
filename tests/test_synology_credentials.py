import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from cryptography.exceptions import InvalidTag

from deploy.synology import credentials as c


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name).resolve()
        self.data = {"token": "99999:fake_only_do_not_use_in_production",
                     "owner_id": "801", "username": "fake_bot"}
        self.public = c.setup_key(self.directory)
        self.sealed = self.directory / c.SEALED
        self.blob = c.seal(self.public, self.data)
        self.sealed.write_bytes(self.blob)

    def test_roundtrip_no_plaintext_no_replacement(self):
        self.assertEqual(self.public, c.setup_key(self.directory))
        self.assertNotEqual(c.seal(self.public, self.data), self.blob)
        self.assertNotIn(self.data["token"].encode(), self.blob)
        self.assertEqual(c.unseal(self.directory, digest(self.blob)), self.data)

    def test_wrong_recipient_and_altered_packet_fail_closed(self):
        other = self.directory / "another"
        other.mkdir()
        c.setup_key(other)
        (other / c.SEALED).write_bytes(self.blob)
        with self.assertRaises(InvalidTag):
            c.unseal(other, digest(self.blob))
        data = bytearray(self.blob)
        data[-1] ^= 1
        self.sealed.write_bytes(data)
        with self.assertRaises(ValueError):
            c.unseal(self.directory, digest(self.blob))
        with self.assertRaises(InvalidTag):
            c.unseal(self.directory, digest(data))

    def test_reject_bad_config(self):
        for kwargs in ({"owner_id": "0"}, {"username": "evil\n"}, {"token": ""}, {"unused": "x"}):
            with self.assertRaisesRegex(ValueError, "Invalid private configuration"):
                c.seal(self.public, {**self.data, **kwargs})

    def test_no_write_to_wrong_folder_or_reuse_of_link(self):
        bad = self.directory / "wrong"
        bad.mkdir()
        (bad / "other").touch()
        with self.assertRaises(ValueError):
            c.setup_key(bad)
        self.assertFalse((bad / c.KEY).exists())
        os.link(self.directory / c.KEY, bad / c.KEY)
        with self.assertRaises(ValueError):
            c.unseal(self.directory, digest(self.blob))
