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
from app.services.integration_route import Route
from app.bot_api import TelegramApiError, TelegramBotClient


class ContinuityTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_commands_are_archived_not_replayed_during_recovery(self):
        from app.telegram_handler import TelegramUpdateHandler
        handler = TelegramUpdateHandler(main.settings, None, actions_after=800)
        msg = {"text": "/grant 888", "date": 799, "message_id": 1}
        stale = [
            {"message": msg}, {"message": {"text": "/restart", "date": 800}},
            {"callback_query": {"message": msg}}, {"callback_query": {"data": "test"}},
            {"edited_message": {**msg, "edit_date": 805}}, {"business_message": msg},
        ]
        handler._maybe_handle_music_upload = AsyncMock(return_value=False)
        handler._handle_command = AsyncMock()
        handler._handle_callback = AsyncMock()
        handler._notify_edit_events = AsyncMock()
        handler._notify_deleted_events = AsyncMock()
        handler._handle_business_connection_update = AsyncMock()
        config, session = object(), object()
        with patch("app.telegram_handler.get_or_create_app_config", AsyncMock(return_value=config)), \
                patch("app.telegram_handler.handle_update_logging", AsyncMock()) as archive:
            for update in stale:
                await handler.handle_update(session, update)
            self.assertEqual(archive.await_count, len(stale))
            self.assertEqual(handler._maybe_handle_music_upload.await_count, 2)
            handler._handle_callback.assert_not_called()
            handler._handle_command.assert_not_called()
            handler._notify_edit_events.assert_awaited_once()
            conn = {"date": 799}
            await handler.handle_update(session, {"business_connection": conn})
            handler._handle_business_connection_update.assert_awaited_once_with(session, config, conn, silent=True)
            button = {"message": {"date": 801}, "data": "test"}
            await handler.handle_update(session, {"callback_query": button})
            handler._handle_callback.assert_awaited_once_with(session, button)
        self.assertTrue(handler._live_action({"message": {**msg, "date": 801}}))
        self.assertTrue(TelegramUpdateHandler(main.settings, None)._live_action(stale[0]))

    async def test_recovery_halts_polling_on_conflict_or_invalid_token(self):
        for code, expected in ((409, "conflict"), (401, "unauthorized"), (403, "unauthorized")):
            with self.subTest(code=code):
                settings = SimpleNamespace(polling_request_timeout_sec=25, polling_retry_delay_sec=1)
                bot = SimpleNamespace(delete_webhook=AsyncMock(), get_updates=AsyncMock(
                    side_effect=TelegramApiError("not-for-logs", error_code=code)))
                status = poller.PollStatus()
                with self.assertLogs("app.poller", level="ERROR") as logs:
                    await asyncio.wait_for(poller.telegram_polling_loop(
                        settings, bot, None, asyncio.Event(), status, stop_on_conflict=True), 1)
                self.assertEqual(status.state, expected)
                self.assertEqual(status.retry_at, 0)
                self.assertNotIn("not-for-logs", repr(logs.output))
                bot.get_updates.assert_awaited_once()
                self.assertIsNone(bot.get_updates.await_args.kwargs["offset"])
                bot.delete_webhook.assert_not_called()

    async def test_recovery_retries_transport_failure(self):
        settings = SimpleNamespace(polling_request_timeout_sec=25, polling_retry_delay_sec=.001)
        stop, status = asyncio.Event(), poller.PollStatus()
        calls = []

        async def answer(**kw):
            calls.append(kw["offset"])
            if len(calls) == 1:
                raise TelegramApiError("not-for-logs", status_code=503)
            stop.set()
            return []

        bot = SimpleNamespace(get_updates=answer)
        with self.assertLogs("app.poller", level="WARNING") as logs:
            await asyncio.wait_for(poller.telegram_polling_loop(
                settings, bot, None, stop, status, stop_on_conflict=True), 1)
        self.assertEqual(calls, [None, None])
        self.assertEqual(status.state, "stopped")
        self.assertNotIn("not-for-logs", repr(logs.output))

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
        bot = TelegramBotClient("fakeToken", route=Route("https://127.0.0.1:1"))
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
            bot = TelegramBotClient("fakeToken", route=Route("https://127.0.0.1:1"))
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
