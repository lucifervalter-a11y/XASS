from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from deploy.synology import acceptance


class Acceptance(unittest.TestCase):
    def test_isolation_is_mandatory(self):
        with patch.object(acceptance.sys, "platform", "linux"), \
             patch.object(acceptance.os, "geteuid", create=True, return_value=1444) as uid, \
             patch.object(acceptance.os, "statvfs", create=True, return_value=Mock(f_flag=1)) as flags, \
             patch.object(acceptance.os, "ST_RDONLY", create=True, new=1), \
             patch.object(acceptance, "network_report", return_value={"nonlocal_up": 0, "external_routes": 0}) as devices, \
             patch.dict(os.environ, {}, clear=True):
            acceptance.isolated()
            flags.return_value.f_flag = 0
            with self.assertRaisesRegex(ValueError, "readonly"):
                acceptance.isolated()
            flags.return_value.f_flag = 1
            devices.return_value["nonlocal_up"] = 1
            with self.assertRaisesRegex(ValueError, "network"):
                acceptance.isolated()
            devices.return_value.update(nonlocal_up=0, external_routes=1)
            with self.assertRaisesRegex(ValueError, "network"):
                acceptance.isolated()
            devices.return_value["external_routes"] = 0
            os.environ["BOT_TOKEN"] = "fake_test"
            with self.assertRaisesRegex(ValueError, "credentials"):
                acceptance.isolated()
            uid.return_value = 0
            with self.assertRaisesRegex(ValueError, "nonroot"):
                acceptance.isolated()

    def test_exact_hash_length_and_identity(self):
        with tempfile.TemporaryDirectory() as work:
            f = Path(work) / "fake"
            f.write_bytes(b"synthetic test")
            digest = hashlib.sha256(f.read_bytes()).hexdigest()
            with patch.object(acceptance.os, "geteuid", create=True, return_value=f.stat().st_uid) as uid:
                acceptance.check_source(f, digest, 14)
                with self.assertRaisesRegex(ValueError, "checksum"):
                    acceptance.check_source(f, "0"*64, 14)
                with self.assertRaisesRegex(ValueError, "length"):
                    acceptance.check_source(f, digest, 12)
                uid.return_value += 1
                with self.assertRaisesRegex(ValueError, "owner"):
                    acceptance.check_source(f, digest, 14)
