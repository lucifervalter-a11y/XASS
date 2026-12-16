import io
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"linux"))
import build_deb
import xass_studio as studio


class LinuxClientTests(unittest.TestCase):
    pair = ("https://fixture.invalid", "My computer", "test-code", True)
    success = (200, {"ok": True, "status_only": True, "source_type": "CUSTOM",
                     "source_name": "bound", "agent_api_key": "test-key"})

    def test_require_consent_https_and_capability(self):
        private = Mock(return_value=(204, None))
        session = studio.Session(private)
        self.assertRaises(studio.Notice, session.pair, *self.pair[:-1], False)
        for origin in ("http://test.invalid", "https://name:pw@test.invalid", "https://test.invalid/?token",
                       "https://test.invalid/a", "https://test.invalid:70000", "https://test.invalid\\@evil"):
            self.assertRaises(studio.Notice, session.pair, origin, *self.pair[1:])
        private.assert_not_called()
        self.assertRaises(studio.Notice, session.pair, *self.pair)
        private.assert_called_once_with(self.pair[0], "/agent/pair/claim")

    def test_status_and_revocation(self):
        reply = (200, {"ok": True, "source_name": "bound"})
        send = Mock(side_effect=[(204, "1"), self.success, reply, reply, (410, {})])
        s = studio.Session(send)
        s.pair(*self.pair)
        self.assertTrue(send.call_args.args[2]["status_only"])
        with patch.object(studio, "battery_percent", return_value=45) as battery:
            s.send()
            battery.assert_not_called()
            self.assertNotIn("metrics", send.call_args.args[2])
            s.send(True)
            self.assertEqual(send.call_args.args[2]["metrics"], {"battery_percent": 45})
            self.assertEqual(send.call_args.args[2]["tags"], ["linux"])
            self.assertEqual(send.call_args.args[3], "test-key")
        self.assertRaises(studio.Notice, s.send)
        self.assertIsNone(s.key)
        self.assertRaises(studio.Notice, s.send)

    def test_cancel_during_probe_and_after_request(self):
        for when in (1, 2):
            calls = []
            def request(*args):
                calls.append(args)
                if len(calls) == when:
                    session.forget()
                return (204, "1") if len(calls) == 1 else self.success
            session = studio.Session(request)
            if when == 1:
                self.assertRaises(studio.Notice, session.pair, *self.pair)
            else:
                session.pair(*self.pair)
            self.assertIsNone(session.key)
            self.assertEqual(len(calls), when)

    def test_battery_range(self):
        with TemporaryDirectory() as test:
            path = Path(test)/"BAT0"
            path.mkdir()
            for text, expected in (("9", 9), ("101", None), ("bad", None)):
                (path/"capacity").write_text(text)
                self.assertEqual(studio.battery_percent(path.parent), expected)

    def test_archive_shape_and_reproducibility(self):
        data = build_deb.package()
        self.assertEqual(data, build_deb.package())
        self.assertEqual(data[:8], b"!<arch>\n")
        offset = 8
        parts = {}
        while offset < len(data):
            header = data[offset:offset+60]
            count = int(header[48:58].decode())
            parts[header[:16].decode().strip().rstrip("/")] = data[offset+60:offset+60+count]
            offset += 60 + count + count % 2
        self.assertEqual(parts["debian-binary"], b"2.0\n")
        with tarfile.open(fileobj=io.BytesIO(parts["data.tar.xz"])) as payload:
            items = payload.getmembers()
            self.assertEqual(len(items), 3)
            self.assertEqual(items[0].name, "./usr/bin/xass-studio")
            self.assertEqual(items[0].mode, 0o755)
            self.assertTrue(payload.extractfile(items[0]).read().startswith(b"#!/usr/bin/env python3\n"))
        with tarfile.open(fileobj=io.BytesIO(parts["control.tar.xz"])) as control:
            self.assertEqual(control.getnames(), ["./control"])
