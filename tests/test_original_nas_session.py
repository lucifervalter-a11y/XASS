"""NAS key lifecycle: no access to production credentials, logs, network or files."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy.synology import original_runtime as runtime


class SessionTests(unittest.TestCase):
    def setUp(self):
        test = tempfile.TemporaryDirectory()
        self.addCleanup(test.cleanup)
        self.root = Path(test.name).resolve()
        self.key = self.root / runtime.SESSION_KEY

    def test_persistent_and_independent_from_first_release(self):
        old = self.root / "telegram/data/.xass-session-v1"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"f"*96)
        key = runtime.independent_secret(self.root)
        self.assertRegex(key, "^[a-f0-9]{96}$")
        self.assertNotEqual(key, "f"*96)
        self.assertEqual(key, runtime.independent_secret(self.root))
        self.assertEqual(old.read_bytes(), b"f"*96)
        if os.name == "posix":
            self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)

    def test_write_only_after_mode_check(self):
        with patch.object(runtime, "_session_file", side_effect=RuntimeError), \
                patch.object(runtime.secrets, "token_hex") as random_key:
            with self.assertRaises(RuntimeError):
                runtime.independent_secret(self.root)
            random_key.assert_not_called()
        self.assertEqual(self.key.stat().st_size, 0)

    def test_reject_malformed_or_partial_key_without_overwriting(self):
        for data in (b"", b"1"*95, b"z"*96, b"a"*97):
            self.key.write_bytes(data)
            if os.name == "posix":
                self.key.chmod(0o600)
            with self.assertRaises(RuntimeError):
                runtime.independent_secret(self.root)
            self.assertEqual(self.key.read_bytes(), data)

    def test_linked_key_is_not_used(self):
        runtime.independent_secret(self.root)
        os.link(self.key, self.root / "not-a-key")
        with self.assertRaises(RuntimeError):
            runtime.independent_secret(self.root)

    @unittest.skipUnless(os.name == "posix", "requires POSIX modes")
    def test_existing_insecure_key_is_not_used_or_repaired(self):
        runtime.independent_secret(self.root)
        self.key.chmod(0o644)
        with self.assertRaises(RuntimeError):
            runtime.independent_secret(self.root)
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o644)
