"""End-to-end offline poll replay using fake Telegram updates only."""
from __future__ import annotations

import asyncio
from collections import Counter
import tempfile
from pathlib import Path
import time
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import poller
from app.bot_api import TelegramApiError
from app.config import Settings
from app.db import Base
from app.inbox_models import InboxMessage, InboxPreferences, InboxVersion, InboxReceipt
from app.models import AppConfig
from app.services.inbox_worker import PersonalWorker


class BurstTests(unittest.TestCase):
    def test_914_updates_process_restart_and_lost_ack(self):
        with tempfile.TemporaryDirectory() as work:
            asyncio.run(self.simulate(Path(work)))

    async def simulate(self, root):
        db = root / "synthetic.db"
        settings = Settings(_env_file=None, owner_user_id=101, bot_token="123456:fake_only",
                            telegram_bot_username="xass_bot", timezone="Europe/Moscow",
                            authorized_user_ids=[], admin_user_ids=[],
                            database_url="sqlite+aiosqlite:///" + db.as_posix(),
                            media_root=str(root/"media"), music_root=str(root/"music"))
        engine = create_async_engine(settings.database_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as writer:
            await writer.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            session.add(AppConfig(id=1, save_mode="SAVE_FULL", quiet_hours_enabled=False))
            await session.commit()
        bot = AsyncMock()
        bot.get_business_connection.return_value = {"id": "test-business", "user": {"id": 101},
                                                   "user_chat_id": 101, "is_enabled": True}
        now = int(time.time())
        chat = {"id": 701, "type": "private"}
        scope = {"business_connection_id": "test-business", "chat": chat}
        events = []
        for i in range(300):
            msg = dict(scope, message_id=i+1, date=now-300, text=f"fake original {i}")
            events.extend([{"business_message": msg},
                           {"edited_business_message": dict(msg, edit_date=now-200, text=f"fake edit {i}")},
                           {"deleted_business_messages": dict(scope, message_ids=[i+1, i+1])}])
        for i in range(14):
            events.append({"message": {"chat": {"type": "private", "id": 101},
                                         "from": {"id": 101}, "message_id": 100+i,
                                         "date": now-100, "text": "/grant 902"}})
        for i, event in enumerate(events):
            event.update(update_id=8001+i)

        async def run(offset_start, inject_stop=False):
            stop = asyncio.Event()
            state = poller.PollStatus()
            handler = PersonalWorker(settings, bot, sessions, started=now)
            async def get_updates(*, offset, **kwargs):
                if offset and offset >= 8401 and inject_stop:
                    # Do not let Telegram confirm the fourth batch: emulate a dropped connection.
                    stop.set()
                    raise TelegramApiError("simulated network error", method="getUpdates")
                current = offset or offset_start
                batch = events[current-8001:current-8001+100]
                if not batch:
                    stop.set()
                return batch

            bot.get_updates.side_effect = get_updates
            try:
                await handler.start()
                with patch.object(poller, "SessionLocal", sessions):
                    await asyncio.wait_for(poller.telegram_polling_loop(
                        settings, bot, handler, stop, state, after_batch=handler.after_batch, stop_on_conflict=True
                    ), timeout=160)
                return state.processed
            finally:
                await handler.close()

        try:
            self.assertEqual(await run(8001, True), 400)
            bot.send_message.assert_not_called()
            self.assertEqual(await run(8301), 614)  # 100 duplicates + 514 unprocessed.
            self.assertEqual(await run(8901), 14)  # last batch repeated on another restart.
            bot.send_message.assert_awaited_once()
            self.assertEqual(bot.send_message.await_args.args[0], 101)
            self.assertNotIn("fake", bot.send_message.await_args.args[1])
            self.assertTrue(bot.send_message.await_args.kwargs["disable_notification"])
            bot.send_private_document.assert_not_called()
            bot.delete_webhook.assert_not_called()
            async with sessions() as session:
                self.assertEqual(await session.scalar(select(func.count()).select_from(InboxMessage)), 300)
                self.assertEqual(Counter((await session.scalars(select(InboxVersion.kind))).all()),
                                 Counter(create=300, edit=300, delete=300))
                self.assertEqual(await session.scalar(select(func.count()).select_from(InboxReceipt)), 900)
                self.assertEqual(await session.scalar(select(func.count()).select_from(InboxPreferences)), 1)
                self.assertEqual((await session.get(InboxPreferences, 101)).offered_id, 900)
                from app.models import AccessGrant
                self.assertEqual(await session.scalar(select(func.count()).select_from(AccessGrant)), 0)
        finally:
            await engine.dispose()
