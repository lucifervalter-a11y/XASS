from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from starlette.requests import Request

import app.main as main
from app import poller
from app.bot_api import TelegramApiError, TelegramBotClient


class ContinuityTests(unittest.IsolatedAsyncioTestCase):
    async def test_conflict_does_not_detach_another_instance(self):
        stop, status = asyncio.Event(), poller.PollStatus()
        bot = SimpleNamespace(delete_webhook=AsyncMock(), get_updates=AsyncMock(
            side_effect=TelegramApiError("private", status_code=409)))
        settings = SimpleNamespace(polling_drop_pending_updates=True, polling_request_timeout_sec=25, polling_retry_delay_sec=2)
        with self.assertLogs("app.poller", level="WARNING") as logs:
            task = asyncio.create_task(poller.telegram_polling_loop(settings, bot, None, stop, status))
            try:
                for _ in range(10):
                    await asyncio.sleep(0)
                    if status.failures:
                        break
                self.assertEqual(status.snapshot(25)["state"], "conflict")
                self.assertGreater(status.snapshot(25)["retry_in_seconds"], 20)
            finally:
                stop.set()
                await asyncio.wait_for(task, 1)
        self.assertNotIn("private", repr(logs.output))
        bot.delete_webhook.assert_not_called()
        bot.get_updates.assert_awaited_once()

    async def test_flood_control_and_redaction(self):
        bot = TelegramBotClient("fakeToken")
        await bot.client.aclose()
        body = {"ok": False, "description": "sensitive-detail", "error_code": 429, "parameters": {"retry_after": 73}}
        bot.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(429, json=body)))
        try:
            with self.assertRaises(TelegramApiError) as error:
                await bot.get_updates()
            self.assertEqual(error.exception.retry_after, 73)
            self.assertNotIn("sensitive-detail", str(error.exception))
            self.assertGreaterEqual(poller.retry_delay(2, 1, 429, error.exception.retry_after), 73)
            self.assertLessEqual(poller.retry_delay(2, 1000000, 500, None), 70)
        finally:
            await bot.close()

    async def test_malformed_success_is_not_a_healthy_empty_poll(self):
        for body in ([], {"ok": True}, {"ok": True, "result": {}}):
            bot = TelegramBotClient("fakeToken")
            await bot.client.aclose()
            bot.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=body)))
            try:
                with self.assertRaises(TelegramApiError):
                    await bot.get_updates()
            finally:
                await bot.close()

    async def test_unconfigured_webhook_and_polling_deny_updates(self):
        settings = SimpleNamespace(use_polling=False, telegram_webhook_path="path", telegram_secret_token="",
                                   setup_api_key="change-me-setup-key")
        with patch.object(main, "settings", settings), patch.object(main, "bot_client", object()):
            with self.assertRaises(HTTPException) as error:
                await main.require_setup_api_key("change-me-setup-key")
            self.assertEqual(error.exception.status_code, 503)
            for mode, token, code in ((False, "", 404), (True, "valid", 404), (False, "valid", 401)):
                settings.use_polling, settings.telegram_secret_token = mode, token
                request = Request({"type": "http", "headers": []})
                with self.assertRaises(HTTPException) as error:
                    await main.telegram_webhook("path", request)
                self.assertEqual(error.exception.status_code, code)

    async def test_webhook_secret_and_invalid_update_rejected_before_handler(self):
        settings = SimpleNamespace(use_polling=False, telegram_webhook_path="path", telegram_secret_token="valid")
        with patch.object(main, "settings", settings), patch.object(main, "bot_client", object()), \
                patch.object(main, "update_handler") as handler:
            for body in ([], {"update_id": True}, {"update_id": -1}):
                request = SimpleNamespace(headers={"X-Telegram-Bot-Api-Secret-Token": "valid"}, json=AsyncMock(return_value=body))
                with self.assertRaises(HTTPException) as error:
                    await main.telegram_webhook("path", request)
                self.assertEqual(error.exception.status_code, 400)
            handler.handle_update.assert_not_called()
