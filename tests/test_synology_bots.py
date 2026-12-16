from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from deploy.synology import bots


class NasChecks(unittest.TestCase):
    def test_empty_and_missing_database_never_bootstrap(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            with self.assertRaisesRegex(bots.Stop, "missing_database"):
                bots.inspect_data(folder)
            self.assertFalse((folder / "data").exists())
            (folder / "data").mkdir()
            (folder / bots.DATABASE).touch()
            with self.assertRaisesRegex(bots.Stop, "missing_database"):
                bots.inspect_data(folder, thorough=False)

    def test_separate_approval_and_both_locks_required(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, XASS_SOURCE_STOPPED="no"):
            root = Path(work)
            (root / "data").mkdir()
            with self.assertRaisesRegex(bots.Stop, "confirm_source_stopped"):
                bots.require_active(root)
            os.environ["XASS_SOURCE_STOPPED"] = "yes"
            for rel in (".migration-pending", "data/.migration-pending"):
                anchor = root / rel
                anchor.touch()
                with self.assertRaisesRegex(bots.Stop, "migration_locked"):
                    bots.require_active(root)
                anchor.unlink()
            bots.require_active(root)

    def test_refuse_shared_secret_or_multiline(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "token"
            path.write_text("test-only\nsecond-line")
            path.chmod(0o600)
            with self.assertRaisesRegex(bots.Stop, "invalid_token"):
                bots.private_value(root, "token")
            path.write_text("fake-sample\n")
            self.assertEqual(bots.private_value(root, "token"), "fake-sample")
            if os.name == "posix":
                path.chmod(0o644)
                with self.assertRaisesRegex(bots.Stop, "private_file_required"):
                    bots.private_value(root, "token")


class Preflight(unittest.IsolatedAsyncioTestCase):
    async def test_no_webhook_changes_and_no_polling(self):
        client = AsyncMock()
        client.get_me.return_value = {"username": "Sample_Bot", "is_bot": True}
        for payload in ({}, {"url": "https://example.invalid"}, None):
            client.get_webhook_info.return_value = payload
            with self.assertRaisesRegex(bots.Stop, "webhook_active"):
                await bots.telegram_check(client, "sample_bot")
        client.get_webhook_info.return_value = {"url": "", "pending_update_count": 8}
        status = await bots.telegram_check(client, "sample_bot")
        self.assertEqual(status["queued"], 8)
        client.delete_webhook.assert_not_called()
        client.get_updates.assert_not_called()
        client.send_message.assert_not_called()
        with self.assertRaisesRegex(bots.Stop, "wrong_bot"):
            await bots.telegram_check(client, "other_bot")

    async def test_discord_check_read_only_even_if_endpoint_is_active(self):
        calls = []
        app = {"id": "555", "interactions_endpoint_url": "https://example.invalid"}
        def mock(req):
            self.assertEqual(req.method, "GET")
            self.assertEqual(req.url.host, "discord.com")
            calls.append(req.url.path)
            data = app if req.url.path.endswith("/@me") else ([] if req.url.path.endswith("commands") else {"id": "222"})
            return httpx.Response(200, json=data)
        original = httpx.AsyncClient
        def factory(*args, **kw):
            return original(transport=httpx.MockTransport(mock), **kw)
        with patch.dict(os.environ, XASS_DISCORD_PROXY="https://127.0.0.1:1"), patch.object(bots.Route, "http_client", factory):
            with self.assertRaisesRegex(bots.Stop, "endpoint_active"):
                await bots.discord_check("fixture", 555, 222)
            self.assertEqual(calls, ["/api/v10/applications/@me"])
            app["interactions_endpoint_url"] = None
            self.assertEqual((await bots.discord_check("fixture", 555, 222))["music"], "absent")
