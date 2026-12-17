from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from datetime import datetime, timezone

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.bot_api import TelegramApiError
from app.config import Settings
from app.db import Base
from app.inbox_models import InboxMessage, InboxReceipt, InboxPreferences, InboxVersion, InboxDelivery
from app.models import AccessGrant, AppConfig, BusinessConnection, MessageLog, MediaAsset, MessageRevision
from app.services.access_grants import revoke_user_access
from app.services.inbox_legacy import index_legacy
from app.services.inbox_media import collect_one, file_location
from app.services.inbox_worker import PersonalWorker
from app.services.personal_inbox import last_content, preferences
from app.services import inbox_ui as ui


def binding(user, cid, enabled=True):
    return {"id": cid, "user": {"id": user}, "user_chat_id": user, "is_enabled": enabled}


class InboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            for model in (AccessGrant, AppConfig, BusinessConnection, MessageLog, MessageRevision, MediaAsset,
                          InboxMessage, InboxVersion, InboxPreferences, InboxReceipt, InboxDelivery):
                await conn.run_sync(model.__table__.create)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.settings = Settings(_env_file=None, owner_user_id=101, bot_token="123456:fake_only",
                                 telegram_bot_username="xass_bot", timezone="Europe/Moscow",
                                 authorized_user_ids=[], admin_user_ids=[],
                                 media_root=str(self.root / "media"), music_root=str(self.root / "music"))
        self.clock = int(time.time()) - 25
        self.client = AsyncMock()
        self.bindings = {"a": binding(101, "a"), "b": binding(202, "b")}
        self.client.get_business_connection.side_effect = lambda cid: self.bindings.get(cid, {})
        self.worker = self.fresh()
        self.seq = 0
        async with self.sessions() as session:
            session.add_all([AppConfig(id=1, save_mode="SAVE_FULL", quiet_hours_enabled=False),
                             AccessGrant(user_id=202, is_active=True, can_business=True, can_view_deleted=True)])
            await session.commit()

    def fresh(self):
        return PersonalWorker(self.settings, self.client, self.sessions, started=self.clock - 5)

    async def asyncTearDown(self):
        await self.worker.close()
        await self.engine.dispose()

    async def ingest(self, event, *, seq=None):
        self.seq += 1
        async with self.sessions() as session:
            await self.worker.handle_update(session, dict(event, update_id=self.seq if seq is None else seq))

    def msg(self, body, cid="a", mid=51, *, edit=0, **extra):
        payload = {"business_connection_id": cid, "message_id": mid, "date": self.clock,
                   "chat": {"type": "private", "id": 555, "first_name": "<Peer>"},
                   "from": {"id": 555}, "text": body, **extra}
        if edit:
            payload["edit_date"] = self.clock + edit
        return {"edited_business_message" if edit else "business_message": payload}

    def gone(self, cid="a", mids=(51,)):
        return {"deleted_business_messages": {
            "business_connection_id": cid, "chat": {"type": "private", "id": 555}, "message_ids": list(mids),
        }}

    def dm(self, text, who=101, *, group=False, old=False):
        return {"message": {"chat": {"type": "group" if group else "private", "id": who},
                            "text": text, "message_id": 50, "from": {"id": who},
                            "date": self.clock - 30 if old else self.clock}}

    def cb(self, choice, who=101, *, group=False, old=False, wrong=False):
        item = self.dm("", who, group=group, old=old)["message"]
        item["from"] = {"id": 123456, "is_bot": True}
        item["reply_markup"] = {"inline_keyboard": [[{"callback_data": "xi:home" if wrong else "xi:"+choice}]]}
        return {"callback_query": {"id": "test", "data": "xi:"+choice, "from": {"id": who}, "message": item}}

    async def count(self, model):
        async with self.sessions() as s:
            return await s.scalar(select(func.count()).select_from(model))

    async def test_skip_reasons_and_mixed_deletions_are_counted_after_commit(self):
        for event in (self.msg("private-marker"), self.msg("private-marker"),
                      self.msg("private-marker", edit=5), self.msg("", mid=52),
                      self.msg("private-marker", cid="b"), self.msg("secret", cid="unknown"),
                      self.msg("secret", mid=53, view_once=True), self.gone(),
                      self.gone(mids=[51, 53, 54, 54]), self.gone(mids=[])):
            await self.ingest(event)
        self.assertEqual(self.worker.metrics, dict(
            created=1, edited=0, deleted=2, protected_skips=1, business_skips=6,
            skip_duplicate=2, skip_unchanged=1, skip_no_content=1, skip_paused=1,
            owner_saved=3, owner_binding_confirmed=1, owner_check_unavailable=0,
            skip_connection=1, skip_connection_invalid_reply=1,
            skip_restricted=2, skip_invalid=1))
        self.assertEqual(self.worker.skipped, 7)
        self.assertEqual(self.worker.archived, 3)
        self.assertEqual(await self.count(InboxVersion), 3)
        self.assertEqual(await self.count(InboxReceipt), 10)
        before = self.worker.metrics.copy()
        await self.ingest(self.gone(mids=[51]), seq=9)
        async with self.sessions() as session:
            with patch.object(session, "commit", side_effect=RuntimeError("test")):
                with self.assertRaises(RuntimeError):
                    await self.worker.handle_update(session, dict(self.gone(), update_id=12))
        self.assertEqual(self.worker.metrics, before)
        self.assertEqual(await self.count(InboxReceipt), 10)
        self.client.send_message.assert_not_called()

    async def test_diagnostics_explains_only_current_accounts_delete(self):
        async def detail():
            async with self.sessions() as session:
                prefs = await session.get(InboxPreferences, 101)
                return (await ui.diagnostics(session, prefs, self.settings)).body

        await self.ingest(self.gone())
        self.assertIn("ожидает следующей", await detail())
        self.client.send_message.side_effect = [TelegramApiError("rate", error_code=429, retry_after=600), {}]
        await self.worker.offers()
        self.assertIn("запланирован повтор", await detail())
        async with self.sessions() as session:
            prefs = await session.get(InboxPreferences, 101)
            prefs.notice_retry_at = 0
            await session.commit()
        await self.fresh().offers()
        self.assertIn("повтора не будет", await detail())
        await self.fresh().offers()
        self.assertEqual(self.client.send_message.await_count, 2)
        async with self.sessions() as session:
            prefs = await session.get(InboxPreferences, 101)
            prefs.read_id = prefs.offered_id
            await session.commit()
        self.assertIn("отмечено просмотренным", await detail())
        await self.ingest(self.msg("delegate", cid="b"))
        async with self.sessions() as session:
            prefs = await session.get(InboxPreferences, 202)
            other = (await ui.diagnostics(session, prefs, self.settings)).body
            self.assertNotIn("Сводка об удалении", other)
            self.assertNotIn("отмечено просмотренным", other)

    async def test_connection_causes_are_aggregate_and_disabled_cache_is_not_authoritative(self):
        self.bindings.update(
            off=binding(101, "off", False), denied=binding(900, "denied"),
            mismatch={**binding(101, "mismatch"), "user_chat_id": 666})
        for cid in ("off", "denied", "mismatch", "not valid", "unknown"):
            await self.ingest(self.msg("never-saved", cid=cid))
        self.client.get_business_connection.side_effect = TelegramApiError("secret", error_code=403)
        await self.ingest(self.msg("never-saved", cid="removed"))
        self.assertEqual(self.worker.metrics["skip_connection"], 6)
        for cause in ("disabled", "ungranted", "identity", "invalid_id", "invalid_reply", "rejected"):
            self.assertEqual(self.worker.metrics["skip_connection_"+cause], 1)
        self.assertEqual(await self.count(InboxVersion), 0)
        self.assertNotIn("owner_saved", self.worker.metrics)
        self.bindings["off"] = binding(101, "off")
        self.client.get_business_connection.side_effect = lambda cid: self.bindings[cid]
        await self.ingest(self.msg("ordinary", cid="off", mid=80))
        self.assertEqual(await self.count(InboxVersion), 1)
        self.assertEqual(self.worker.metrics["owner_saved"], 1)
        self.client.send_message.assert_not_called()

    async def test_diagnostics_rechecks_only_own_telegram_binding_and_never_grants_access(self):
        await self.ingest(self.msg("private-marker"))
        await self.ingest(self.msg("not-for-owner", cid="b"))
        self.client.get_business_connection.reset_mock()
        await self.ingest(self.dm("/diagnostics"))
        await self.ingest(self.dm("/diagnostics"))
        self.client.get_business_connection.assert_awaited_once_with("a")
        for call in self.client.send_message.await_args_list:
            self.assertEqual(call.args[0], 101)
            self.assertIn("подтверждено Telegram", call.args[1])
            self.assertNotIn("private-marker", call.args[1])
            self.assertNotIn("not-for-owner", call.args[1])
        self.assertEqual(self.worker.metrics["owner_binding_confirmed"], 1)

        self.worker._binding_status.clear()
        self.client.get_business_connection.side_effect = TelegramApiError("timeout")
        await self.ingest(self.dm("/diagnostics"))
        self.assertIn("временно недоступна", self.client.send_message.await_args.args[1])
        self.assertEqual(self.worker.metrics["owner_check_unavailable"], 1)
        async with self.sessions() as session:
            conn = await session.scalar(select(BusinessConnection).filter_by(connection_id="a"))
            self.assertTrue(conn.is_enabled)

        self.worker._binding_status.clear()
        self.client.get_business_connection.side_effect = lambda cid: binding(101, "a", False)
        await self.ingest(self.dm("/diagnostics"))
        self.assertIn("не подтвердил", self.client.send_message.await_args.args[1])
        self.assertEqual(self.worker.metrics["owner_binding_confirmed"], 0)
        self.assertEqual(self.worker.metrics["owner_check_unavailable"], 0)

    async def test_revocation_during_diagnostics_cache_does_not_confirm_stale_owner(self):
        await self.ingest(self.msg("private-marker"))
        await self.ingest(self.dm("/diagnostics"))
        self.assertIn("подтверждено Telegram", self.client.send_message.await_args.args[1])
        self.bindings["a"] = binding(101, "a", False)
        await self.ingest({"business_connection": self.bindings["a"]})
        await self.ingest(self.dm("/diagnostics"))
        self.assertIn("нет активной привязки", self.client.send_message.await_args.args[1])
        self.assertNotIn("owner_binding_confirmed", self.worker.metrics)
        self.assertNotIn("private-marker", self.client.send_message.await_args.args[1])

    async def test_confirmation_requires_exact_telegram_response(self):
        await self.worker.after_batch(0)
        self.client.send_message.side_effect = [
            {"message_id":50,"chat":{"type":"private","id":101}},
            {"message_id":51,"chat":{"type":"private","id":202}},
            TelegramApiError("blocked",error_code=403)]
        with patch.object(self.worker,"_pace",AsyncMock()):
            for mid in (11,12,13):
                await self.ingest(self.gone(mids=[mid]))
                await self.worker.after_batch(1)
        async with self.sessions() as session:
            versions=list(await session.scalars(select(InboxVersion).order_by(InboxVersion.id)))
            self.assertEqual([x.notice_state for x in versions],["card","unknown","refused"])
            prefs=await session.get(InboxPreferences,101)
            labels=[ui.deletion_notice(v,prefs,False) for v in versions]
            for label, fragment in zip(labels, ["принял карточку","не подтверждена","отклонил"]):
                self.assertIn(fragment,label)

    async def test_live_cards_follow_the_right_revision_and_escape_html(self):
        await self.worker.after_batch(0)
        await self.ingest(self.msg("Жа <пример> & 💡", chat={"id":555, "type":"private",
                                   "first_name":"Маша", "username":"test_safe"}))
        await self.ingest(self.msg("Да <пример> & 💡", edit=4))
        await self.ingest(self.gone())
        with patch.object(self.worker, "_pace", AsyncMock()):
            await self.worker.after_batch(3)
            await self.worker.after_batch(0)
        self.assertEqual(self.client.send_message.await_count, 2)
        edit, deleted = self.client.send_message.await_args_list
        self.assertIn("<b>Старый текст:</b>", edit.args[1])
        self.assertIn("<b>Новый текст:</b>", edit.args[1])
        self.assertIn("<b>Изменилось:</b>", edit.args[1])
        self.assertIn("<s>Ж</s><b>Д</b>а &lt;пример&gt; &amp; 💡", edit.args[1])
        self.assertIn("🗑 <b>Удалено</b>", deleted.args[1])
        self.assertIn("Маша", deleted.args[1])
        self.assertIn("https://t.me/test_safe", deleted.args[1])
        self.assertIn("tg://user?id=555", deleted.args[1])
        self.assertIn("Да &lt;пример&gt; &amp; 💡", deleted.args[1])
        self.assertNotIn("Жа", deleted.args[1])
        for call in (edit, deleted):
            self.assertEqual(call.args[0], 101)
            self.assertFalse(call.kwargs["disable_notification"])
            self.assertTrue(call.kwargs["protect_content"])
            self.assertNotIn("business_connection_id",call.kwargs)
        self.assertEqual(self.worker.metrics["live_cards"],2)

    async def test_service_chat_is_never_an_archive_recipient(self):
        await self.worker.after_batch(0)
        async with self.sessions() as s:
            (await s.get(AppConfig, 1)).notify_chat_id = -400001
            await s.commit()
        await self.ingest(self.cb("enable", who=202))
        await self.ingest(self.cb("restore", who=202))
        self.clock = int(time.time())
        for cid in ("a", "b"):
            await self.ingest(self.msg("note-" + cid, cid=cid))
            await self.ingest(self.gone(cid))
        await self.worker.after_batch(4)
        calls = self.client.send_message.await_args_list
        self.assertEqual(sorted(call.args[0] for call in calls), [101, 202])
        for call in calls:
            private = call.args[0] == 101
            self.assertIn("note-a" if private else "note-b", call.args[1])
            self.assertNotIn("note-b" if private else "note-a", call.args[1])
            self.assertFalse(call.kwargs["disable_notification"])
            self.assertTrue(call.kwargs["protect_content"])
        async with self.sessions() as s:
            self.assertEqual((await s.get(AppConfig, 1)).notify_chat_id, -400001)

    async def test_same_dialog_owner_never_echoes_to_peer(self):
        await self.worker.after_batch(0)
        await self.ingest(self.cb("enable", who=202))
        await self.ingest(self.cb("cards", who=202))
        self.clock = int(time.time()) + 1
        await self.ingest(self.msg("legacy-peer", cid="b"))
        async with self.sessions() as s:
            item = await s.scalar(select(InboxMessage))
            item.chat_id = 101
            await s.commit()
        for event in (self.msg("owner-body", cid="b", mid=52), self.msg("owner-edit", cid="b", mid=52, edit=2),
                      self.gone("b", (51, 52))):
            next(iter(event.values()))["chat"]["id"] = 101
            await self.ingest(event)
        await self.worker.after_batch(3)
        self.client.send_message.assert_not_called()
        self.assertEqual(await self.count(InboxVersion), 1)
        await self.ingest(self.dm("/archive", who=202))
        self.assertNotIn("legacy-peer", str(self.client.send_message.call_args_list))

    async def test_first_live_change_after_empty_queue_gets_text(self):
        with patch.object(self.worker.music, "start", AsyncMock()):
            await self.worker.start(queued=0)
        await self.ingest(self.msg("fresh-after-restart"))
        await self.ingest(self.gone())
        await self.worker.after_batch(2)
        self.assertIn("fresh-after-restart", self.client.send_message.call_args.args[1])

    async def test_explicit_archive_link_challenges_and_revoke(self):
        from app.services.owner_archive import thread
        from app.services.inbox_links import linked_ids
        from fastapi import HTTPException
        await self.worker.after_batch(0)
        await self.ingest(self.cb("enable", who=202))
        self.clock = int(time.time()) + 1
        await self.ingest(self.msg("delegate_text", cid="b"))
        await self.ingest(self.msg("delegate_edit", cid="b", edit=1))
        await self.ingest(self.gone("b"))
        await self.ingest(self.msg("hidden_ordinary", cid="b", mid=52))
        await self.ingest(self.msg("primary"))
        await self.ingest(self.gone("a"))

        async def token():
            async with self.sessions() as s:
                return (await s.get(InboxPreferences, 202)).link_nonce

        async def ids():
            async with self.sessions() as s:
                return list(await s.scalars(linked_ids(101)))

        await self.ingest(self.dm("/link 202"))
        self.assertEqual([x.args[0] for x in self.client.send_message.call_args_list], [101])
        old = await token()
        self.assertGreater(old, 0)
        await self.ingest(self.dm("/link 202"))
        nonce = await token()
        await self.ingest(self.cb(f"linkok:{old}", who=202))
        await self.ingest(self.cb(f"linkok:{nonce}", who=101))
        await self.ingest(self.cb(f"linkok:{nonce}", who=202, group=True))
        await self.ingest(self.cb(f"linkok:{nonce}", who=202, wrong=True))
        self.assertEqual(await ids(), [])
        async with self.sessions() as s:
            (await s.get(InboxPreferences, 202)).link_deadline = 1
            await s.commit()
        await self.ingest(self.cb(f"linkok:{nonce}", who=202))
        self.assertEqual(await ids(), [])
        await self.ingest(self.dm("/link 202"))
        nonce = await token()
        await self.ingest(self.dm("/link", who=202))
        self.assertIn(f"linkok:{nonce}", str(self.client.send_message.call_args.kwargs))
        await self.ingest(self.cb(f"linkok:{nonce}", who=202))
        self.assertEqual(await ids(), [202])
        self.assertEqual(await token(), 0)
        async with self.sessions() as s:
            with self.assertRaises(HTTPException):
                await thread(s, 101, 555, scope=202)
        with patch.object(self.worker, "_pace", AsyncMock()):
            await self.worker.after_batch(6)
        for call in self.client.send_message.call_args_list:
            self.assertNotIn("primary" if call.args[0] == 202 else "delegate_text", call.args[1])
        await self.ingest(self.dm("/unlink", who=202))
        self.assertEqual(await ids(), [])
        await self.ingest(self.cb(f"linkok:{nonce}", who=202))
        self.assertEqual(await ids(), [])
        await self.ingest(self.dm("/link 202"))
        await self.ingest(self.cb(f"linkok:{await token()}", who=202))
        self.assertEqual(await ids(), [202])
        self.bindings["b"] = binding(202,"b",False)
        await self.ingest({"business_connection": self.bindings["b"]})
        self.bindings["b"] = binding(202,"b",True)
        await self.ingest({"business_connection": self.bindings["b"]})
        self.assertEqual(await ids(), [])
        await self.ingest(self.dm("/link 202"))
        await self.ingest(self.cb(f"linkok:{await token()}", who=202))
        self.assertEqual(await ids(), [202])
        await self.ingest(self.dm("/revoke 202"))
        self.assertEqual(await ids(), [])

    async def test_same_chat_same_message_two_explicit_recipients_do_not_mix(self):
        await self.worker.after_batch(0)
        await self.ingest(self.cb("enable", who=202))
        await self.ingest(self.cb("cards", who=202))
        self.clock = int(time.time()) + 1
        for cid, name in (("a","exclusive_one"),("b","exclusive_two")):
            await self.ingest(self.msg(name, cid))
            await self.ingest(self.msg(name+" correction", cid, edit=1))
            await self.ingest(self.gone(cid))
        with patch.object(self.worker, "_pace", AsyncMock()):
            await self.worker.after_batch(6)
        self.assertEqual(self.client.send_message.await_count, 4)
        counts = {101:0, 202:0}
        for call in self.client.send_message.await_args_list:
            who, text = call.args
            counts[who] += 1
            self.assertIn("exclusive_one" if who == 101 else "exclusive_two", text)
            self.assertNotIn("exclusive_two" if who == 101 else "exclusive_one", text)
        self.assertEqual(counts, {101:2,202:2})

    async def test_muted_revoked_and_disconnected_are_not_auto_forwarded(self):
        await self.worker.after_batch(0)
        await self.ingest(self.msg("private-marker"))
        await self.ingest(self.gone())
        async with self.sessions() as session:
            (await session.scalar(select(BusinessConnection))).is_enabled = False
            await session.commit()
        await self.worker.after_batch(2)
        self.client.send_message.assert_not_called()
        async with self.sessions() as session:
            (await session.scalar(select(BusinessConnection))).is_enabled = True
            (await session.get(AppConfig,1)).muted_chat_ids = "555"
            await session.commit()
        await self.worker.offers(catchup=False)
        self.client.send_message.assert_not_called()

    async def test_old_held_event_must_not_silence_a_new_deletion(self):
        await self.worker.after_batch(0)
        self.client.send_message.return_value = {"message_id": 88, "chat": {"type": "private", "id": 101}}
        await self.ingest(self.msg("should stay private"))
        await self.ingest(self.gone())
        with patch("app.services.inbox_worker.is_quiet_hours", return_value=True):
            await self.worker.after_batch(2)
        self.client.send_message.assert_not_called()
        async with self.sessions() as s:
            (await s.scalar(select(InboxVersion).filter_by(kind="delete"))).at -= 600
            await s.commit()
        await self.ingest(self.msg("new card", mid=72))
        await self.ingest(self.gone(mids=[72]))
        with patch.object(self.worker, "_pace", AsyncMock()):
            await self.worker.after_batch(2)
            await self.worker.offers(catchup=False)
        self.assertEqual(self.client.send_message.await_count, 2)
        old, fresh = self.client.send_message.await_args_list
        self.assertTrue(old.kwargs["disable_notification"])
        self.assertIn("Удалено: 1", old.args[1])
        self.assertNotIn("should stay private", str(self.client.send_message.await_args_list))
        self.assertIn("new card", fresh.args[1])
        self.assertFalse(fresh.kwargs["disable_notification"])
        async with self.sessions() as s:
            rows = await s.scalars(select(InboxVersion.notice_state).filter_by(kind="delete").order_by(InboxVersion.id))
            self.assertEqual(list(rows), ["quiet_digest", "card"])

    async def test_stale_sound_button_explains_how_to_return_without_changing_prefs(self):
        await self.worker.after_batch(0)
        await self.ingest(self.cb("silent", old=True))
        self.client.answer_callback_query.assert_awaited_once()
        alert = self.client.answer_callback_query.await_args.kwargs
        self.assertIn("/settings", alert["text"])
        self.assertTrue(alert["show_alert"])
        self.client.send_message.assert_not_called()
        self.client.edit_message_text.assert_not_called()
        async with self.sessions() as s:
            prefs = await preferences(s, 101, self.settings)
            self.assertTrue(ui.sound_enabled(prefs, 101))

    async def test_slow_attachment_does_not_block_web_test_or_leave_tasks(self):
        from app.services.inbox_delivery import enqueue
        downloading, accepted = asyncio.Event(), asyncio.Event()

        async def hold(*_):
            downloading.set()
            await asyncio.Event().wait()

        async def accept(*args, **kw):
            accepted.set()
            return {"message_id": 88, "chat": {"type": "private", "id": 101}}

        self.client.send_message.side_effect = accept
        async with self.sessions() as s:
            await preferences(s, 101, self.settings)
            self.assertTrue(await enqueue(s, 101, "test"))
            await s.commit()
        with patch.object(self.worker.music, "start", AsyncMock()), patch("app.services.inbox_worker.collect_one", hold):
            await self.worker.start(queued=0)
            await asyncio.wait_for(downloading.wait(), 4)
            await asyncio.wait_for(accepted.wait(), 4)
            self.assertFalse(self.worker.cache_task.done())
            self.client.send_message.assert_awaited_once()
            self.assertEqual(self.client.send_message.await_args.args[0], 101)
            await self.worker.close()
            self.assertTrue(self.worker.request_task.done())
            self.assertTrue(self.worker.cache_task.done())

    async def test_old_alert_quiet_during_startup_even_when_delayed(self):
        await self.ingest(self.msg("backlog"))
        await self.ingest(self.gone())
        with patch("app.services.inbox_worker.is_quiet_hours", return_value=True):
            await self.worker.after_batch(2)
        self.client.send_message.assert_not_called()
        await self.ingest(self.msg("fresh",mid=75))
        await self.ingest(self.gone(mids=[75]))
        with patch.object(self.worker, "_pace", AsyncMock()):
            await self.worker.after_batch(2)
        first, second = self.client.send_message.await_args_list
        self.assertIn("снова на связи", first.args[1])
        self.assertNotIn("backlog", str(self.client.send_message.await_args_list))
        self.assertTrue(first.kwargs["disable_notification"])
        self.assertIn("fresh", second.args[1])

    async def test_live_digest_preference_and_delegate_defaults_do_not_expose_text(self):
        await self.worker.after_batch(0)
        await self.ingest(self.cb("digest"))
        await self.ingest(self.cb("enable", who=202))
        self.clock = int(time.time()) + 1
        for cid in ("a","b"):
            await self.ingest(self.msg("no_content_in_notification",cid))
            await self.ingest(self.gone(cid))
        await self.worker.after_batch(4)
        self.assertEqual(self.client.send_message.await_count, 2)
        self.assertNotIn("no_content_in_notification", str(self.client.send_message.await_args_list))
        self.assertNotIn("Peer", str(self.client.send_message.await_args_list))
        self.assertEqual(self.worker.metrics["summaries"],2)

    async def test_only_confirmed_card_rejection_retries_without_links(self):
        await self.worker.after_batch(0)
        await self.ingest(self.msg("retained"))
        await self.ingest(self.gone())
        self.client.send_message.side_effect = [TelegramApiError("bad mention", error_code=400), {}]
        await self.worker.after_batch(2)
        first, retry = self.client.send_message.await_args_list
        self.assertIn("tg://", first.args[1])
        self.assertNotIn("tg://", retry.args[1])
        self.assertIn("retained",retry.args[1])
        self.assertEqual(self.worker.notices,1)
        self.client.send_message.side_effect = TelegramApiError("timeout")
        await self.ingest(self.gone(mids=[65]))
        with patch.object(self.worker, "_pace", AsyncMock()):
            await self.worker.after_batch(1)
            await self.worker.offers(catchup=False)
        self.assertEqual(self.client.send_message.await_count, 3)

    async def test_new_delete_not_blocked_by_poll_schedule_or_unread_offer(self):
        await self.worker.after_batch(0)
        await self.ingest(self.cb("digest"))
        await self.ingest(self.msg("do not put in notifications"))
        await self.ingest(self.gone())
        await self.worker.after_batch(2)
        first = self.client.send_message.await_args
        self.assertFalse(first.kwargs["disable_notification"])
        self.assertTrue(first.kwargs["protect_content"])
        self.assertNotIn("do not put", first.args[1])
        self.assertIn("Сообщение удалено", first.args[1])
        await self.ingest(self.cb("later:2"))
        await self.ingest(self.gone(mids=[52, 53, 53]))
        await self.worker.after_batch(1)
        self.client.send_message.assert_awaited_once()
        async with self.sessions() as session:
            row = await session.get(InboxPreferences, 101)
            row.last_offer_at -= 61
            await session.commit()
        await self.worker.offers(catchup=False)
        self.assertEqual(self.client.send_message.await_count, 2)
        second = self.client.send_message.await_args
        self.assertIn("Удалено: 2", second.args[1])
        self.assertIn("xi:new:2:4:0", str(second.kwargs["reply_markup"]))
        await self.fresh().offers()
        self.assertEqual(self.client.send_message.await_count, 2)
        self.assertEqual(self.worker.metrics["deleted"], 3)
        await self.ingest(self.dm("/new"))
        self.assertIn("из 3", self.client.send_message.await_args.args[1])

    async def test_sound_settings_and_redacted_diagnostics(self):
        await self.worker.after_batch(0)
        await self.ingest(self.cb("silent"))
        await self.ingest(self.msg("not-for-diagnostics", photo=[{"file_id": "private-key"}]))
        self.assertTrue(self.worker._media_ready.is_set())
        await self.ingest(self.gone())
        await self.worker.after_batch(2)
        self.assertTrue(self.client.send_message.await_args.kwargs["disable_notification"])
        await self.ingest(self.dm("/diagnostics"))
        info = self.client.send_message.await_args.args[1]
        self.assertIn("В очереди: 1", info)
        self.assertIn("без звука", info)
        self.assertIn("Содержимое сохранено", info)
        for value in ("not-for-diagnostics", "private-key", "Peer"):
            self.assertNotIn(value, info)
        await self.ingest(self.cb("sound"))
        self.assertIn("со звуком", self.client.edit_message_text.await_args.args[2])

    async def test_rate_limit_retries_only_rejected_notice(self):
        await self.ingest(self.gone())
        self.client.send_message.side_effect = [TelegramApiError("rate", error_code=429, retry_after=12), {}]
        await self.worker.offers()
        await self.fresh().offers()
        self.client.send_message.assert_awaited_once()
        async with self.sessions() as session:
            row = await session.get(InboxPreferences, 101)
            self.assertEqual(row.offered_id, 0)
            row.notice_retry_at -= 13
            await session.commit()
        await self.fresh().offers()
        self.assertEqual(self.client.send_message.await_count, 2)

    async def test_old_command_and_group_never_reply(self):
        for event in (self.dm("/start", group=True), self.dm("/start", old=True), self.dm("/export"),
                      self.cb("home", old=True), self.cb("home", group=True), self.cb("pause", wrong=True),
                      self.dm("/changes", 303), self.dm("/start@other_bot")):
            await self.ingest(event)
        self.client.send_message.assert_not_called()
        self.client.edit_message_text.assert_not_called()
        self.client.answer_callback_query.assert_not_called()
        await self.ingest(self.dm("/start"))
        self.assertIn("Личный архив", self.client.send_message.await_args.args[1])
        self.assertTrue(self.client.send_message.await_args.kwargs["protect_content"])

    async def test_duplicate_edits_deletes_restart_and_single_private_digest(self):
        for event in (self.msg("Первый"), self.msg("Второй", edit=4), self.msg("Второй", edit=5),
                      self.gone(mids=[51, 51, 52]), self.gone()):
            await self.ingest(event)
        await self.ingest(self.msg("Первый"), seq=1)
        self.client.send_message.assert_not_called()
        self.assertEqual(await self.count(InboxVersion), 4)
        await self.worker.after_batch(100)
        self.client.send_message.assert_not_called()
        await self.worker.after_batch(2)
        await self.worker.offers()
        await self.fresh().offers()
        self.client.send_message.assert_awaited_once()
        call = self.client.send_message.await_args
        self.assertEqual(call.args[0], 101)
        self.assertNotIn("Второй", call.args[1])
        self.assertNotIn("<Peer>", call.args[1])
        self.assertTrue(call.kwargs["disable_notification"] and call.kwargs["protect_content"])
        choice = call.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        await self.ingest(self.cb(choice[3:]))
        self.assertIn("только отметка", self.client.edit_message_text.await_args.args[2])
        await self.ingest(self.cb("edit"))
        result = self.client.edit_message_text.await_args.args[2]
        self.assertIn("Первый", result)
        self.assertIn("Второй", result)
        self.assertIn("&lt;Peer&gt;", result)
        await self.ingest(self.cb("later:4"))
        await self.fresh().offers()
        self.client.send_message.assert_awaited_once()

    async def test_cross_account_collision_and_click_revocation(self):
        await self.ingest(self.msg("wait for opt in", "b"))
        self.assertEqual(await self.count(InboxVersion), 0)
        await self.ingest(self.cb("enable", who=202))
        async with self.sessions() as session:
            prefs = await session.get(InboxPreferences, 202)
            self.assertTrue(prefs.enabled)
            self.assertGreater(prefs.enabled_at, self.clock)
        self.clock = int(time.time()) + 1
        for cid, marker in (("a", "secretA"), ("b", "secretB")):
            await self.ingest(self.msg(marker, cid, photo=[{"file_id": cid}]))
            await self.ingest(self.gone(cid))
        self.assertEqual(await self.count(InboxMessage), 2)
        await self.worker.offers()
        self.assertEqual({call.args[0] for call in self.client.send_message.await_args_list}, {101, 202})
        for owner, correct, wrong in ((101, "secretA", "secretB"), (202, "secretB", "secretA")):
            await self.ingest(self.cb("delete", owner))
            card = self.client.edit_message_text.await_args
            self.assertIn(correct, card.args[2])
            self.assertNotIn(wrong, card.args[2])
            self.assertEqual(owner, card.args[0])
            await self.ingest(self.cb("file:1" if owner == 202 else "file:3", owner))
        self.client.send_media_by_file_id.assert_not_called()
        async with self.sessions() as s:
            await revoke_user_access(s, 202)
        self.client.edit_message_text.reset_mock()
        await self.ingest(self.cb("delete", 202))
        self.client.edit_message_text.assert_not_called()
        await self.ingest(self.msg("do not save", "b", mid=55))
        self.assertEqual(await self.count(InboxMessage), 2)

    async def test_report_and_buttons_are_scoped_and_click_is_idempotent(self):
        await self.ingest(self.msg("One\n<>&"))
        await self.ingest(self.msg("Two", edit=4))
        await self.ingest(self.gone())
        await self.ingest(self.cb("enable", who=202))
        await self.ingest(self.gone("b", [90]))
        await self.worker.after_batch(2)
        self.client.send_private_document.assert_not_called()
        await self.ingest(self.cb("report:0:999"))
        self.assertEqual(self.client.send_private_document.await_args.args[0], 101)
        report = self.client.send_private_document.await_args.args[2].decode("utf-8-sig")
        self.assertIn("One\n<>&", report)
        self.assertIn("Стало: Two", report)
        self.assertIn("Удалено: Two", report)
        self.assertNotIn("[Текст не поступил]", report)
        await self.ingest(self.cb("report:0:999"))
        self.client.send_private_document.assert_awaited_once()
        await self.ingest(self.cb("done:3"))
        await self.ingest(self.dm("/new"))
        self.assertIn("Пока нет", self.client.send_message.await_args.args[1])

    async def test_paused_and_revoked_account_stops_ingestion(self):
        await self.ingest(self.dm("/pause"))
        await self.ingest(self.msg("do not store"))
        self.assertEqual(await self.count(InboxVersion), 0)
        await self.ingest(self.cb("enable"))
        self.clock = int(time.time()) + 1
        await self.ingest(self.msg("archive"))
        await self.ingest(self.cb("request"))
        await self.ingest(self.gone())
        await self.ingest(self.cb("enable"))
        await self.ingest(self.msg("not accepted", mid=40))
        async with self.sessions() as s:
            prefs = await s.get(InboxPreferences, 101)
            self.assertTrue(prefs.erasure_requested_at)
            self.assertFalse(prefs.enabled)
        self.assertEqual(await self.count(InboxVersion), 1)

    async def test_legacy_disabled_binding_cannot_write_or_send_digests(self):
        self.bindings["a"] = binding(101, "a", False)
        async with self.sessions() as s:
            for i, cid in enumerate(("a", "b", "c")):
                payload = self.gone(cid, (51+i,))["deleted_business_messages"]
                s.add(MessageLog(chat_id=555, telegram_message_id=51+i, chat_type="private",
                                 deleted=True, text_content="history "+cid, raw_event=payload))
            await s.commit()
            self.assertEqual(await index_legacy(s, self.worker.bindings), 1)
            self.assertEqual(await index_legacy(s, self.worker.bindings), 0)
        await self.worker.offers()
        self.client.send_message.assert_not_called()
        await self.ingest(self.msg("unaccepted", "a", mid=76))
        self.assertEqual(await self.count(InboxMessage), 1)
        await self.ingest(self.dm("/deleted"))
        self.assertIn("history a", self.client.send_message.await_args.args[1])
        self.assertNotIn("history b", self.client.send_message.await_args.args[1])

    async def test_saved_file_must_match_digest_and_root(self):
        blob = b"fixture, not Telegram data"
        self.client.get_file.return_value = {"file_path": "photos/offline.jpg", "file_size": len(blob)}
        self.client.download_file_bytes.return_value = (blob, "image/jpeg")
        await self.ingest(self.msg("", photo=[{"file_id": "test", "file_size": len(blob)}]))
        await self.ingest(self.gone())
        async with self.sessions() as s:
            self.assertTrue(await collect_one(s, self.settings, self.client))
            version = await s.get(InboxVersion, 1)
            self.assertEqual(version.file_status, "saved")
            root = Path(self.settings.media_root)
            self.assertEqual(file_location(root, version), blob)
            self.client.send_media_by_file_id.side_effect = TelegramApiError("expired", error_code=400,
                                                                             description="file reference expired")
            await self.ingest(self.cb("file:1"))
            self.assertEqual(self.client.send_private_document.await_args.args[2], blob)
            self.client.send_private_document.assert_awaited_once()
            real = root / version.media_path
            real.write_bytes(b"X" * len(blob))
            with self.assertRaises(ValueError):
                file_location(root, version)
            version.media_path = "../secret"
            with self.assertRaises(ValueError):
                file_location(root, version)

    async def test_no_retry_after_lost_remote_delivery_and_no_delivery_to_groups(self):
        await self.ingest(self.msg("", video={"file_id": "example"}))
        await self.ingest(self.gone())
        self.client.send_media_by_file_id.side_effect = TelegramApiError("timeout")
        await self.ingest(self.cb("file:1", group=True))
        self.client.send_media_by_file_id.assert_not_called()
        await self.ingest(self.cb("file:1"))
        await self.ingest(self.cb("file:1"))
        self.client.send_media_by_file_id.assert_awaited_once_with(101, "example", "video", private=True)
        self.client.send_private_document.assert_not_called()

    async def test_reconnect_after_lookup_error_does_not_acknowledge(self):
        self.client.get_business_connection.side_effect = TelegramApiError("timeout")
        with self.assertRaises(TelegramApiError):
            await self.ingest(self.msg("retry"), seq=99)
        self.assertEqual(await self.count(InboxReceipt), 0)
        self.client.get_business_connection.side_effect = lambda cid: self.bindings[cid]
        await self.ingest(self.msg("retry"), seq=99)
        self.assertEqual(await self.count(InboxVersion), 1)
        self.assertEqual(await self.count(InboxReceipt), 1)

    async def test_access_owner_dm_only_and_explicit_opt_in(self):
        for event in (self.dm("/grant 303", old=True), self.dm("/grant 303", who=202),
                      self.dm("/grant 303", group=True), self.cb("access")):
            await self.ingest(event)
        self.assertEqual(await self.count(AccessGrant), 1)
        await self.ingest(self.dm("/grant 303"))
        self.assertEqual(await self.count(AccessGrant), 2)
        async with self.sessions() as session:
            prefs = await session.get(InboxPreferences, 303)
            self.assertFalse(prefs.enabled)
        self.assertTrue(all(call.args[0] == 101 for call in self.client.send_message.await_args_list))
        await self.ingest(self.dm("/revoke 303"))
        async with self.sessions() as session:
            grant = await session.scalar(select(AccessGrant).filter_by(user_id=303))
            self.assertFalse(grant.is_active)

    async def test_late_text_repairs_deletion_keeps_all_revisions(self):
        await self.ingest(self.gone())
        await self.ingest(self.msg("latest", edit=6))
        await self.ingest(self.msg("original"))
        await self.ingest(self.msg("earlier", edit=2))
        await self.ingest(self.gone())
        async with self.sessions() as session:
            item = await session.scalar(select(InboxMessage))
            self.assertTrue(item.deleted)
            self.assertEqual((await last_content(session, item)).body, "latest")
            self.assertEqual(await session.scalar(select(func.count()).select_from(InboxVersion)), 4)
        await self.ingest(self.cb("delete"))
        self.assertIn("latest", self.client.edit_message_text.await_args.args[2])
        self.assertNotIn("до чтения", self.client.edit_message_text.await_args.args[2])

    async def test_unverified_disabled_or_restricted_never_leak(self):
        self.bindings.update(c=binding(101, "c", False), d=binding(909, "d"),
                             e={**binding(101, "e"), "user_chat_id": 666}, f=binding(101, "mismatch"))
        for cid in "cdefg":
            await self.ingest(self.msg("hidden", cid))
            await self.ingest(self.gone(cid))
        self.assertEqual(await self.count(InboxVersion), 0)
        for i, blocked in enumerate(({"has_protected_content": True}, {"view_once": True},
                                     {"photo": [{"file_id": "test", "ttl_seconds": 2}]},
                                     {"video": {"file_id": "test", "is_view_once": True}},
                                     {"paid_media": {"type": "x"}})):
            await self.ingest(self.msg("sensitive", mid=20+i, **blocked))
        await self.ingest(self.gone(mids=range(20,25)))
        await self.worker.offers()
        self.assertEqual(await self.count(InboxVersion), 0)
        self.client.send_message.assert_not_called()
        self.client.get_file.assert_not_called()

    async def test_quiet_hours_moscow_and_muted_contacts(self):
        async with self.sessions() as session:
            cfg = await session.get(AppConfig, 1)
            cfg.quiet_hours_enabled = True
            cfg.quiet_hours_start_minute = 23 * 60
            cfg.quiet_hours_end_minute = 7 * 60
            cfg.muted_chat_ids = "555"
            await session.commit()
        await self.ingest(self.gone())
        await self.worker.offers()
        self.client.send_message.assert_not_called()
        async with self.sessions() as session:
            cfg = await session.get(AppConfig, 1)
            cfg.muted_chat_ids = ""
            await session.commit()
        await self.ingest(self.gone(mids=[56]))
        with patch("app.services.heartbeat._now_utc", return_value=datetime(2026,12,13,21,30,tzinfo=timezone.utc)):
            await self.worker.offers()
        self.client.send_message.assert_not_called()
        with patch("app.services.heartbeat._now_utc", return_value=datetime(2026,12,14,9,0,tzinfo=timezone.utc)):
            await self.worker.offers()
        self.client.send_message.assert_awaited_once()

    async def test_failed_callback_and_delivery_do_not_break_cursor(self):
        await self.ingest(self.gone())
        self.client.send_message.side_effect = TelegramApiError("blocked", error_code=403)
        await self.worker.offers()
        await self.fresh().offers()
        self.client.send_message.assert_awaited_once()
        self.client.answer_callback_query.side_effect = TelegramApiError("old", error_code=400)
        await self.ingest(self.cb("all"))
        self.client.edit_message_text.assert_awaited_once()
        await self.ingest(self.msg("accepted", mid=53))
        self.assertEqual(await self.count(InboxMessage), 2)
