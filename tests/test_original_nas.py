"""Synthetic full-stack check. Never load a real bot token or contact Telegram."""
import base64
import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.bot_api import TelegramApiError
from app.db import Base, get_session, register_models
from app.models import AppConfig, BusinessConnection, MessageLog
from app.services import miniapp, owner_archive
from app.services.inbox_worker import PersonalWorker
from app.services.original_panel import OwnerPanel
from app.services.worker_status import snapshot
from deploy.synology.original_site import application


def auth(private, user=101, bot=99999, stamp=None, **extra):
    fields = {"user":json.dumps({"id":user, "first_name":"Тест"}, ensure_ascii=False),
              "auth_date":str(stamp or int(time.time())), "query_id":"test+01", **extra}
    check = f"{bot}:WebAppData\n"+"\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    fields.update(signature=base64.urlsafe_b64encode(private.sign(check.encode())).decode().rstrip("="),
                  hash="0"*64)
    return urlencode(fields)


class OriginalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        # Use the same connection isolation as the NAS. In-memory SQLite shares a
        # single connection: closing a background reader rolls back the poller's write.
        self.engine = create_async_engine("sqlite+aiosqlite:///" + (self.root / "test.db").as_posix())
        register_models()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.db = async_sessionmaker(self.engine, expire_on_commit=False)
        self.addAsyncCleanup(self.engine.dispose)
        self.private = Ed25519PrivateKey.generate()
        self.enterContext(patch.object(miniapp,"PRODUCTION_KEY",self.private.public_key()))
        self.api = AsyncMock()
        self.now = int(time.time()) - 25
        self.cfg = Settings(_env_file=None, owner_user_id=101, bot_token="99999:fake_only",
            telegram_bot_username="xass_bot", authorized_user_ids=[], admin_user_ids=[],
            media_root=str(self.root/"media"), music_root=str(self.root/"music"))
        self.panel = OwnerPanel(self.cfg, self.api)
        self.worker = PersonalWorker(self.cfg, self.api, self.db, started=self.now-2, panel=self.panel)
        self.addAsyncCleanup(self.worker.close)
        self.addAsyncCleanup(self.panel.close)
        async with self.db() as session:
            session.add(AppConfig(id=1, save_mode="SAVE_FULL"))
            session.add_all([BusinessConnection(user_id=x, user_chat_id=x, connection_id=c, is_enabled=True)
                             for x,c in [(101,"a"),(202,"b")]])
            await session.commit()
        self.api.get_business_connection.side_effect = lambda cid: {
            "id":cid,"user":{"id":101},"user_chat_id":101,"is_enabled":True}

    async def consume(self, seq, txt, who=101, old=False, kind="private"):
        async with self.db() as session:
            await self.worker.handle_update(session, {"update_id":seq,"message":{
                "chat":{"id":who,"type":kind}, "from":{"id":who}, "text":txt,"message_id":seq,
                "date":self.now-10 if old else self.now}})

    async def test_owner_panel_private_single(self):
        await self.panel.register()
        self.assertEqual(self.api.set_my_commands.call_args.kwargs["scope"],{"type":"chat","chat_id":101})
        await self.consume(1,"/start",old=True)
        await self.consume(2,"/start",kind="group")
        await self.consume(3,"/start",who=202)
        await self.consume(4,"/start@other")
        self.api.send_message.assert_not_called()
        await self.consume(5,"/start")
        await self.consume(5,"/start")
        self.api.send_message.assert_called_once()
        call = self.api.send_message.call_args
        self.assertIn("Панель управления",call.args[1])
        self.assertEqual(call.kwargs["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"],
                         "https://redvps.site/miniapp.php")
        await self.consume(6,"/help")
        self.assertIn("Команды бота",self.api.send_message.call_args.args[1])
        await self.consume(7,"/music")
        self.assertIn("?view=music",str(self.api.send_message.call_args.kwargs))
        await self.consume(8,"/webapp")
        self.assertIn("web_app",str(self.api.send_message.call_args.kwargs))
        await self.consume(9,"/changes")
        self.assertIn("изменени",self.api.send_message.call_args.args[1].lower())

    async def press(self, seq, kb, action, *, who=101, old=False):
        self.assertIn(action, [b.get("callback_data") for row in kb["inline_keyboard"] for b in row])
        async with self.db() as session:
            await self.worker.handle_update(session, {"update_id": seq, "callback_query": {
                "id": str(seq), "data": action, "from": {"id": who},
                "message": {"date": self.now - 10 if old else self.now, "message_id": 91,
                            "chat": {"type": "private", "id": who},
                            "from": {"is_bot": True, "id": 99999}, "reply_markup": kb}}})

    def assert_notice_actions(self, kb):
        buttons = [b for row in kb["inline_keyboard"] for b in row]
        self.assertEqual([b["web_app"]["url"] for b in buttons if "inbox-settings" in str(b)],
                         ["https://redvps.site/miniapp.php?view=inbox-settings"])
        for action in ("xi:settings", "xi:diagnostics"):
            self.assertEqual(sum(b.get("callback_data") == action for b in buttons), 1)
        self.assertTrue(all(kb["inline_keyboard"]))

    async def test_parallel_web_read_cannot_discard_an_uncommitted_deletion(self):
        # The poller, read-only Web view and background tasks use independent
        # sessions. Closing a read transaction must not roll back a pending write.
        from app.inbox_models import InboxVersion as Event
        from sqlalchemy import func, select
        await self.worker.after_batch(0)
        async with self.db() as writer:
            incoming = {"business_connection_id":"a",
                        "chat":{"type":"private","id":777,"first_name":"Demo"}}
            cfg = await writer.get(AppConfig, 1)
            await self.worker.bindings.accept(writer, {"update_id":401, "business_message":dict(
                incoming, message_id=9,date=int(time.time()),text="not-committed")}, cfg)
            await writer.commit()
            await self.worker.bindings.accept(writer, {"update_id":402,
                "deleted_business_messages":dict(incoming, message_ids=[9])}, cfg)
            await writer.flush()
            deleted = select(func.count()).select_from(Event).where(Event.kind == "delete")
            self.assertEqual(await writer.scalar(deleted), 1)
            async with self.db() as reader:
                self.assertIsNotNone(await reader.get(AppConfig, 1))
                self.assertEqual(await reader.scalar(deleted), 0)
            self.assertEqual(await writer.scalar(deleted), 1)
            await writer.commit()
        async with self.db() as check:
            self.assertEqual(await check.scalar(deleted), 1)
        await self.worker.offers(catchup=False)
        self.api.send_message.assert_awaited_once()
        self.assertIn("not-committed", self.api.send_message.call_args.args[1])

    async def test_owner_tools_settings_link_to_real_private_notices_after_changes(self):
        await self.consume(10, "/tools")
        keys = self.api.send_message.call_args.kwargs["reply_markup"]
        await self.press(11, keys, "panel:settings")
        first = self.api.edit_message_text.call_args.kwargs
        self.assert_notice_actions(first["reply_markup"])
        self.assertIn("личный чат", first["text"])
        self.assertNotIn("Чат уведомлений:", first["text"])
        self.assertNotIn("None", first["text"])
        await self.press(12, first["reply_markup"], "settings:quiet")
        again = self.api.edit_message_text.call_args.kwargs
        self.assert_notice_actions(again["reply_markup"])
        self.assertNotIn("Чат уведомлений:", again["text"])
        await self.press(13, again["reply_markup"], "xi:settings")
        archive = self.api.edit_message_text.call_args
        self.assertIn("Настройки архива", archive.args[2])
        await self.press(14, archive.kwargs["reply_markup"], "xi:diagnostics")
        self.assertIn("Проверка архива", self.api.edit_message_text.call_args.args[2])
        self.assertEqual(self.api.edit_message_text.call_args.args[0], 101)
        self.api.send_message.assert_awaited_once()

    async def test_help_owner_and_invitee_open_notice_settings_without_admin_crossover(self):
        await self.consume(21, "/help")
        first = self.api.send_message.call_args
        self.assertIn("/diagnostics", first.args[1])
        self.assert_notice_actions(first.kwargs["reply_markup"])
        await self.press(22, first.kwargs["reply_markup"], "xi:settings")
        self.assertIn("Настройки архива", self.api.edit_message_text.call_args.args[2])
        await self.consume(23, "/grant 202")
        await self.consume(24, "/help", who=202)
        second = self.api.send_message.call_args
        self.assertEqual(second.args[0], 202)
        self.assert_notice_actions(second.kwargs["reply_markup"])
        self.assertNotIn("panel:", str(second))
        self.assertNotIn("/ai", str(second))
        await self.press(25, second.kwargs["reply_markup"], "xi:settings", who=202)
        self.assertIn("Настройки архива", self.api.edit_message_text.call_args.args[2])
        self.assertEqual(self.api.edit_message_text.call_args.args[0], 202)

    async def test_stale_settings_menu_prompts_privately_and_never_toggles(self):
        await self.worker.after_batch(0)
        kb = self.panel._tools_kb()
        await self.press(31, kb, "panel:settings", old=True)
        self.api.answer_callback_query.assert_awaited_once()
        alert = self.api.answer_callback_query.await_args.kwargs
        self.assertTrue(alert["show_alert"])
        self.assertIn("/settings", alert["text"])
        await self.press(32, kb, "panel:settings", who=202, old=True)
        self.api.answer_callback_query.assert_awaited_once()
        self.api.edit_message_text.assert_not_called()
        self.api.send_message.assert_not_called()

    def signed(self, **kw):
        return auth(self.private,**kw)

    async def test_studio_links_are_owner_only_and_quiet(self):
        for i, name in enumerate(("link", "models"), 100):
            await self.consume(i, "/" + name, who=202)
            self.api.send_message.assert_not_called()
        for i, name in enumerate(("link", "models"), 200):
            await self.consume(i, "/" + name)
            call = self.api.send_message.call_args
            self.assertTrue(call.kwargs["disable_notification"])
            self.assertTrue(call.kwargs["protect_content"])
            self.assertEqual(call.kwargs["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"],
                             "https://redvps.site/miniapp.php?view=" + name)
        await self.consume(202, "/tools")
        self.assertIn("panel:profile", str(self.api.send_message.call_args.kwargs))

    async def test_only_paired_devices_after_restore(self):
        from app.models import AgentCredential, HeartbeatSource
        from app.services.heartbeat import device_lists
        nas = self.cfg.model_copy(update={"telegram_mini_bot_id":99999,"agent_api_key_enabled":False})
        async with self.db() as session:
            for idx, (name, who, active) in enumerate((
                ("new", 101, True), ("other", 202, True), ("revoked", 101, False), ("old", None, False)
            )):
                session.add(HeartbeatSource(source_name=name, source_type="PC_AGENT", is_online=True,
                                            last_payload={"now_playing":"private-" + name}))
                if who:
                    session.add(AgentCredential(source_name=name, source_type="PC_AGENT", key_hint="fake",
                        created_by_user_id=who, is_active=active, api_key_hash=str(idx) * 64))
            await session.commit()
            devices, old = await device_lists(session,nas,include_history=True)
            self.assertEqual([x.source_name for x in devices], ["new"])
            self.assertEqual(len(old), 3)
            self.assertEqual((await device_lists(session,nas))[1], [])
            self.assertEqual([x.source_name for x in await self.panel._device_list(session)], ["new"])
            self.assertIn("private-new", await self.panel._latest_pc_activity_line(session))
            self.assertEqual(len((await device_lists(session,self.cfg))[0]), 4)

    async def test_ai_shortcuts_never_relay_private_command(self):
        await self.consume(300, "/ai test-unforwarded", who=202)
        self.api.send_message.assert_not_called()
        for i, cmd in enumerate(("/ai", "/hermes"), 301):
            await self.consume(i, cmd + " test-unforwarded")
            call = self.api.send_message.call_args
            self.assertTrue(call.kwargs["protect_content"])
            self.assertNotIn("test-unforwarded", str(call))
            self.assertIn("?view=archive", str(call))
            self.assertIn("?view=models", str(call))

    async def test_partial_registration_rate_limit_retries_only_missing_step(self):
        self.api.set_my_commands.side_effect = [TelegramApiError("not-for-log", error_code=429,
                                                               retry_after=120), True]
        with self.assertLogs("app.services.original_panel") as logs:
            self.assertFalse(await self.panel.register())
        self.assertNotIn("not-for-log", str(logs.output))
        self.assertGreater(self.panel._defer_until, time.monotonic() + 115)
        self.assertFalse(await self.panel.register())
        self.api.set_my_commands.assert_awaited_once()
        self.panel._defer_until = 0
        await asyncio.gather(*(self.panel.ensure_registered(asyncio.Event()) for _ in range(3)))
        self.api.set_chat_menu_button.assert_awaited_once()
        self.assertEqual(self.api.set_my_commands.await_count, 2)
        self.api.send_message.assert_not_called()

    async def test_menu_requires_positive_confirmation_and_exposes_only_counts(self):
        from deploy.synology.status import payload
        self.api.set_chat_menu_button.side_effect = [False, True]
        self.api.set_my_commands.side_effect = [False, True]
        for ready, commands, retries in ((0, 0, 1), (1, 0, 2), (1, 1, 2)):
            self.panel._defer_until = 0
            self.assertEqual(await self.panel.register(), bool(commands))
            counts = dict(menu_ready=ready, commands_ready=commands, menu_retries=retries)
            self.assertEqual(self.panel.registration_metrics, counts)
            event = payload("online", **counts, skip_duplicate=1, skip_unknown=2, skip_connection="not an int")
            self.assertEqual({key: event[key] for key in counts}, counts)
            self.assertEqual(event["skip_duplicate"], 1)
            self.assertNotIn("skip_unknown", event)
            self.assertNotIn("skip_connection", event)
        self.assertEqual(self.api.set_chat_menu_button.await_count, 2)
        self.assertEqual(self.api.set_my_commands.await_count, 2)
        self.api.send_message.assert_not_called()

    async def test_menu_retry_cancellable(self):
        stopped = asyncio.Event()
        self.api.set_chat_menu_button.side_effect = TimeoutError()
        with self.assertLogs("app.services.original_panel"):
            task = asyncio.create_task(self.panel.ensure_registered(stopped))
            await asyncio.sleep(0)
            stopped.set()
            await asyncio.wait_for(task, 1)
        self.api.set_chat_menu_button.assert_awaited_once()
        self.api.set_my_commands.assert_not_called()

    def test_signed_telegram(self):
        opts = self.cfg.model_copy(update={"bot_token":"","telegram_mini_bot_id":99999})
        good = self.signed()
        self.assertTrue(miniapp.authenticate(good, opts).is_owner)
        with patch.object(miniapp, "PRODUCTION_KEY", Ed25519PrivateKey.generate().public_key()):
            self.assertIsNone(miniapp.authenticate(good,opts))
        for value in ["",good+"&user=101",good.replace("101","102"), self.signed(user=202),
                      self.signed(bot=12345),self.signed(stamp=1),self.signed(stamp=self.now+500),
                      good.replace("signature=","ignored="),self.signed(extra="test\nfield=x")]:
            self.assertIsNone(miniapp.authenticate(value,opts))

    async def test_merge_no_cross_account_or_resurrection(self):
        def event(cid,mid):
            return {"chat":{"id":55,"type":"private"},"message_id":mid,
                    "business_connection_id":cid,"from":{"id":55},"date":self.now}
        async with self.db() as s:
            for n,cid in enumerate(["a","a","b","a","a"],1):
                old = event(cid,n)
                if n==4:
                    old["has_protected_content"]=True
                s.add(MessageLog(chat_id=55,chat_type="private",telegram_message_id=n,
                    raw_event=old,text_content="text"+str(n)))
            await s.commit()
            await self.worker.handle_update(s, {"update_id":100,"edited_business_message":
                dict(event("a",2),edit_date=self.now+5,text="changed")})
            await self.worker.handle_update(s, {"update_id":101,"business_message":
                dict(event("a",6),text="new")})
            await self.worker.handle_update(s, {"update_id":102,"edited_business_message":
                dict(event("a",5),has_protected_content=True,edit_date=self.now+6)})
            await self.worker.handle_update(s, {"update_id":103,"deleted_business_messages":
                {"business_connection_id":"a","message_ids":[2],"chat":{"type":"private","id":55}}})
            chats = await owner_archive.conversations(s,101)
            self.assertEqual(chats["archive"]["messages"],3)
            self.assertEqual(chats["archive"]["deleted"],1)
            page = await owner_archive.thread(s,101,55,limit=1)
            self.assertTrue(page["has_more"])
            self.assertEqual(page["messages"][0]["text"],"new")
            older = await owner_archive.thread(s,101,55,before=page["messages"][0]["id"])
            self.assertEqual([x["text"] for x in older["messages"]],["text1","changed"])
            self.assertEqual([x["event"] for x in older["messages"][1]["revisions"]],["create","edit","delete"])
            private = await owner_archive.thread(s,202,55)
            self.assertEqual([x["text"] for x in private["messages"]],["text3"])
            self.assertEqual((await owner_archive.summary(s,101))["messages"],3)
            for kind in ({"edited_only": True}, {"deleted_only": True}):
                feed = await owner_archive.thread(s,101,feed=True,**kind)
                self.assertEqual([x["text"] for x in feed["messages"]], ["changed"])
                self.assertEqual(feed["messages"][0]["chat_id"],55)
                after = await owner_archive.thread(s,101,feed=True,before=feed["messages"][0]["id"],**kind)
                self.assertEqual(after["messages"],[])

    async def test_linked_feed_scopes_cursors_and_rechecks_consent(self):
        from app.inbox_models import InboxMessage, InboxPreferences, InboxVersion
        from app.models import AccessGrant
        from fastapi import HTTPException
        async with self.db() as s:
            pref=InboxPreferences(account_id=202,enabled=True)
            s.add_all([pref,AccessGrant(user_id=202,is_active=True,can_business=True,can_view_deleted=True)])
            for account,cid,chat,mid,changed,body in (
                    (101,"a",55,1,1,"primary"),(202,"b",55,1,1,"secondary"),
                    (202,"b",101,2,1,"do-not-echo"),(202,"b",55,3,0,"ordinary"),
                    (202,"a",55,4,1,"wrong-binding")):
                item=InboxMessage(account_id=account,connection_id=cid,chat_id=chat,message_id=mid,deleted=bool(changed))
                s.add(item)
                await s.flush()
                for n,kind in enumerate(("create","edit","delete") if changed else ("create",)):
                    s.add(InboxVersion(account_id=account,item_id=item.id,event_key=f"tg:{n}",at=self.now+n,
                        body=None if n==2 else body+str(n),kind=kind,file_status="saved",media_path="never-send"))
            await s.commit()
            async def feed(scope=-1, **kwargs):
                return (await owner_archive.thread(s,101,feed=True,deleted_only=True,scope=scope,**kwargs))["messages"]
            self.assertEqual([x["text"] for x in await feed()],["primary1"])
            with self.assertRaises(HTTPException):
                await feed(202)
            pref.linked_to = 101
            await s.commit()
            shared = await feed(202)
            self.assertEqual([x["text"] for x in shared],["secondary1"])
            self.assertEqual(shared[0]["linked_account"],202)
            self.assertEqual(shared[0]["media"],[])
            self.assertNotIn("primary",str(shared))
            self.assertEqual([x["text"] for x in await feed()],["primary1","secondary1"])
            latest = await feed(limit=1)
            self.assertEqual(latest,shared)
            self.assertEqual([x["text"] for x in await feed(before=latest[0]["id"])],["primary1"])
            pref.linked_to = 0
            await s.commit()
            self.assertEqual(await feed(before=latest[0]["id"]),[])
            with self.assertRaises(HTTPException):
                await feed(202)

    async def test_stale_status(self):
        path = self.root/"status"
        path.write_text('{"service":"XASS Telegram","phase":"online","time_utc":"2020-01-01T04:14:00Z"}')
        self.assertFalse(snapshot(path)["available"])
        from deploy.synology.status import payload
        path.write_text(json.dumps(payload("online",last_ok_seconds=10)))
        self.assertTrue(snapshot(path)["available"])

    async def inbox_gateway(self):
        from app import main
        for key,value in dict(telegram_mini_bot_id=99999, owner_user_id=101, authorized_user_ids=[],
                              admin_user_ids=[], bot_token="", media_root=self.cfg.media_root,
                              telegram_worker_status=str(self.root/"unavailable")).items():
            self.enterContext(patch.object(main.settings, key, value))
        async def local():
            async with self.db() as session:
                yield session
        self.enterContext(patch.dict(main.app.dependency_overrides, {get_session:local}))
        app = application(main.app, {}, {})
        web = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://redvps.site",
                                headers={"X-Telegram-Init-Data":self.signed(), "Origin":"https://redvps.site"})
        self.addAsyncCleanup(web.aclose)
        return web

    async def send_change(self, start=80, cid="a", chat=777, body="Карточка автора", mid=14):
        common = {"business_connection_id":cid,"chat":{"type":"private","id":chat,"first_name":"Тест"}}
        msg = dict(common, date=int(time.time()), message_id=mid)
        for i, (kind, record) in enumerate((
            ("business_message",dict(msg, text=body)),
            ("edited_business_message",dict(msg, text=body+"!", edit_date=int(time.time()))),
            ("deleted_business_messages",dict(common, message_ids=[mid])))):
            async with self.db() as session:
                await self.worker.handle_update(session, {"update_id":start+i,kind:record})

    async def test_inbox_web_diagnostics_cards_and_one_explicit_replay(self):
        from app.services.inbox_delivery import process_one
        web = await self.inbox_gateway()
        path = "/api/mini/inbox/"
        self.api.send_message.return_value = {"message_id":77,"chat":{"type":"private","id":101}}
        await self.worker.after_batch(0)
        self.worker._pace = AsyncMock()
        async with self.db() as session:
            (await session.get(AppConfig,1)).quiet_hours_enabled = False
            await session.commit()
        for action in ("mute","restore"):
            r = await web.post(path+"settings",json={"action":action})
            self.assertEqual(r.status_code,200,r.text)
        await self.send_change()
        await self.worker.after_batch(3)
        self.assertEqual(self.api.send_message.await_count,2)
        edit, deleted = self.api.send_message.await_args_list
        self.assertIn("Изменилось:", edit.args[1])
        self.assertIn("Карточка автора!", deleted.args[1])
        self.assertNotIn("reply_markup",deleted.kwargs)
        self.assertFalse(deleted.kwargs["disable_notification"])
        self.assertEqual(self.worker.metrics["confirmed_notices"],2)
        r = await web.get("/proxy.php",params={"_p":path+"status"})
        data = json.loads(r.json()["_b"])
        self.assertEqual(data["last"]["state"],"card")
        self.assertEqual(data["last"]["content"],"Содержимое сохранено")
        self.assertTrue(data["last"]["has_text"])
        self.assertNotIn("Карточка автора",r.text)
        self.assertTrue(data["sound"] and data["cards"] and data["connected"])
        self.assertEqual(set(data["events"]),{"create","edit","delete"})
        payload = {"kind":"replay","version":data["last"]["version"]}
        self.assertEqual((await web.post(path+"request",json={**payload,"account":202})).status_code,422)
        self.assertEqual((await web.post(path+"request",json=payload)).status_code,200)
        self.assertEqual((await web.post(path+"request",json=payload)).status_code,429)
        self.assertTrue(await process_one(self.worker))
        self.assertFalse(await process_one(self.worker))
        self.assertEqual(self.api.send_message.await_count,3)
        self.assertEqual(self.api.send_message.await_args.args[0],101)
        self.assertIn("По вашему запросу", self.api.send_message.await_args.args[1])
        self.assertEqual((await web.get(path+"status")).json()["request"]["state"],"sent")

    async def test_dialog_search_is_private_and_not_limited_to_first_page(self):
        from app.inbox_models import InboxMessage, InboxPreferences, InboxVersion
        web = await self.inbox_gateway()
        path = "/api/mini/inbox/dialogs"
        async with self.db() as session:
            session.add(InboxPreferences(account_id=101, enabled=True))
            for idx in range(60):
                session.add(InboxMessage(id=idx+1, account_id=101, connection_id="a", chat_id=500+idx, message_id=1,
                    label="Ёжик" if idx == 0 else "Имя " + str(idx),
                    peer_username="first_person" if idx == 0 else None, deleted=idx == 0))
            session.add(InboxMessage(id=100, account_id=202, connection_id="b", chat_id=500, message_id=1,
                                     label="Другое имя", deleted=True))
            session.add(InboxMessage(id=101, account_id=101, connection_id="a", chat_id=799, message_id=2,
                                     label="Скрытый", restricted=True))
            await session.flush()
            for item in [*range(1,61),100,101]:
                session.add(InboxVersion(item_id=item, account_id=202 if item==100 else 101,
                    event_key="tg:" + str(item), kind="create", body="Секретное содержимое", at=100))
            await session.commit()
        self.assertNotIn("Ёжик", (await web.get(path)).text)
        async def find(term, **kw):
            r = await web.post("/proxy.php", params={"_p":path+"/search"}, json={"query":term, **kw})
            self.assertIn("no-store", r.headers["cache-control"])
            self.assertNotIn("Секретное содержимое",r.text)
            self.assertNotIn(term, str(r.request.url))
            self.assertEqual(r.json()["_s"],200)
            return json.loads(r.json()["_b"])
        for term in ("ёЖИК", "@first_PERSON"):
            self.assertEqual((await find(term, deleted=True))["items"],[{"id":500,"name":"Ёжик","count":1}])
        first=await find("ИМЯ")
        next_page=await find("ИМЯ", before=first["next"])
        self.assertEqual(len(first["items"]),50)
        self.assertEqual(len(next_page["items"]),9)
        self.assertEqual(next_page["next"],0)
        for term in ("Другое", "Скрытый", "Секретное"):
            self.assertEqual((await find(term))["items"],[])
        for payload in ({"query":"x","account":202},{"query":"x"*101}):
            self.assertEqual((await web.post(path+"/search",json=payload)).status_code,422)

    async def test_inbox_web_guest_scope_and_revoke_queued(self):
        from app.services.inbox_delivery import process_one
        from app.services.access_grants import grant_user_access, revoke_user_access
        web = await self.inbox_gateway()
        p = "/api/mini/inbox/"
        await self.worker.after_batch(0)
        await self.send_change()
        vid = (await web.get(p+"status")).json()["last"]["version"]
        web.headers["X-Telegram-Init-Data"]=self.signed(user=202)
        self.assertEqual((await web.get(p+"status")).status_code,403)
        async with self.db() as s:
            await grant_user_access(s, user_id=202, can_business=True, can_view_deleted=True)
        self.assertEqual((await web.get("/api/mini/bootstrap")).status_code,401)
        self.assertEqual((await web.get("/api/mini/music/library")).status_code,401)
        self.assertFalse((await web.get(p+"status")).json()["enabled"])
        self.assertEqual((await web.get(p+"dialogs")).status_code,403)
        self.assertEqual((await web.post(p+"settings",json={"action":"enable"})).status_code,200)
        self.api.get_business_connection.side_effect = lambda cid: {
            "id":cid,"user":{"id":202},"user_chat_id":202,"is_enabled":True}
        await self.send_change(start=90, cid="b",body="Только для гостя")
        await self.send_change(start=93, cid="b",chat=101,body="Зеркало")
        r = await web.get(p+"dialogs?deleted=1")
        self.assertEqual(r.json()["items"],[{"id":777,"name":"Тест","count":1}])
        r = await web.get(p+"messages?chat=777&deleted=1")
        guest = await web.get(p+"status")
        self.assertFalse(guest.json()["owner"])
        self.assertNotIn("Карточка автора", guest.text)
        self.assertNotIn("Только для гостя", guest.text)
        self.assertNotIn("Зеркало", guest.text)
        self.assertNotEqual(guest.json()["last"]["version"], vid)
        self.assertIn("Только для гостя",r.text)
        self.assertNotIn("Карточка автора",r.text)
        self.assertEqual(len(r.json()["items"][0]["versions"]),2)
        self.assertEqual((await web.get(p+"messages?chat=101")).json()["items"],[])
        self.assertEqual((await web.get(p+"media/"+str(vid))).status_code,404)
        self.assertEqual((await web.post(p+"request",json={"kind":"replay","version":vid})).status_code,404)
        self.assertEqual((await web.post(p+"request",json={"kind":"test"})).status_code,200)
        async with self.db() as s:
            await revoke_user_access(s, 202)
        await process_one(self.worker)
        self.api.send_message.assert_not_called()
        self.assertEqual((await web.get(p+"messages?chat=777")).status_code,403)

    async def test_inbox_web_read_does_not_authorize_an_action(self):
        from app import main
        from app.services.pwa_auth import COOKIE_NAME, issue_session
        web = await self.inbox_gateway()
        self.enterContext(patch.object(main.settings, "setup_api_key", "test-session-signing-only"))
        p = "/api/mini/inbox/"
        del web.headers["X-Telegram-Init-Data"]
        self.assertEqual((await web.get(p+"status")).status_code,401)
        web.cookies.set(COOKIE_NAME,issue_session(miniapp.MiniAppUser(101,"","","",True),main.settings))
        r = await web.get(p+"status")
        self.assertEqual(r.status_code,200)
        self.assertIn("no-store", r.headers["cache-control"])
        self.assertTrue(r.json()["owner"])
        self.assertEqual((await web.post(p+"settings",json={"action":"mute"})).status_code,428)
        self.assertEqual((await web.post(p+"request",json={"kind":"test"})).status_code,428)
        self.assertIsNone((await web.get(p+"status")).json()["request"])
        self.assertTrue((await web.get(p+"status")).json()["digests"])
        web.headers["X-Telegram-Init-Data"] = self.signed(user=202)
        self.assertEqual((await web.get(p+"status")).status_code,403)
        self.api.send_message.assert_not_called()

    async def test_id_only_replay_never_borrows_a_nearby_message(self):
        from app.services.inbox_delivery import process_one
        web = await self.inbox_gateway()
        p = "/api/mini/inbox/"
        await self.worker.after_batch(0)
        self.worker._pace = AsyncMock()
        self.api.send_message.return_value={"message_id":7,"chat":{"type":"private","id":101}}
        await self.send_change()
        async with self.db() as session:
            await self.worker.handle_update(session, {"update_id":83, "deleted_business_messages":{
                "business_connection_id":"a", "message_ids":[15], "chat":{"type":"private","id":777}}})
        event = (await web.get(p+"status")).json()["last"]
        self.assertFalse(event["has_text"])
        self.assertIn("только номер", event["content"])
        replay = await web.post(p+"request",json={"kind":"replay","version":event["version"]})
        self.assertEqual(replay.status_code, 200)
        self.assertTrue(await process_one(self.worker))
        args = self.api.send_message.await_args.args
        self.assertEqual(args[0], 101)
        self.assertIn("только номер", args[1])
        self.assertNotIn("Карточка автора", args[1])

    async def test_inbox_reports_why_a_new_notification_did_not_go_out(self):
        web = await self.inbox_gateway()
        p = "/api/mini/inbox/"
        await self.worker.after_batch(0)
        await self.send_change()
        async def category(expected):
            result = await web.get(p+"status")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["last"]["category"], expected)
            self.assertNotIn("Карточка автора", result.text)
            self.assertNotIn("777", result.json()["last"]["reason"])
        await category("pending")
        with patch("app.inbox_api.is_quiet_hours", return_value=True):
            await category("deferred")
        with patch("app.inbox_api.is_chat_muted", return_value=True):
            await category("chat_muted")
        self.assertEqual((await web.post(p+"settings",json={"action":"mute"})).status_code, 200)
        await category("manual")
        await self.send_change(start=130, mid=71)
        await category("disabled")
        self.api.send_message.assert_not_called()

    async def test_inbox_web_quiet_opt_in_and_bad_ack(self):
        from app.services.inbox_delivery import process_one
        web = await self.inbox_gateway()
        p = "/api/mini/inbox/"
        await self.worker.after_batch(0)
        self.worker._pace = AsyncMock()
        self.api.send_message.return_value={"message_id":7,"chat":{"type":"private","id":101}}
        self.assertEqual((await web.post(p+"settings",json={"action":"quiet_silent"})).status_code,200)
        with patch("app.services.inbox_worker.is_quiet_hours",return_value=True):
            await self.send_change()
            await self.worker.after_batch(3)
        call = self.api.send_message.await_args
        self.assertIn("Карточка автора",call.args[1])
        self.assertTrue(call.kwargs["disable_notification"])
        self.assertEqual((await web.get(p+"status")).json()["last"]["state"],"quiet_card")
        self.api.send_message.return_value={"message_id":7,"chat":{"type":"private","id":202}}
        self.assertEqual((await web.post(p+"request",json={"kind":"test"})).status_code,200)
        await process_one(self.worker)
        self.assertIn("пример карточки", self.api.send_message.await_args.args[1])
        self.assertNotIn("Карточка автора", self.api.send_message.await_args.args[1])
        self.assertEqual((await web.get(p+"status")).json()["request"]["state"],"unknown")
        self.assertFalse(await process_one(self.worker))

    async def test_pc_profile_claim_across_synology_gateway(self):
        from pc_client.connection_file import parse_connection_text
        from cryptography.hazmat.primitives.asymmetric import ec
        web = await self.inbox_gateway()
        def public_key():
            numbers = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()
            def binary(n):
                return base64.urlsafe_b64encode(n.to_bytes(32, "big")).decode().rstrip("=")
            return dict(kty="EC", crv="P-256", x=binary(numbers.x), y=binary(numbers.y))
        owner, agent = public_key(), public_key()
        response = await web.post("/proxy.php", params={"_p":"/api/mini/agents/pair-code"},
            json={"server_url": "https://redvps.site", "e2e_public_jwk": owner})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["_s"], 200)
        answer = json.loads(response.json()["_b"])
        self.assertTrue(answer["ok"])
        self.assertIn("no-store", response.headers["cache-control"])
        profile = parse_connection_text(json.dumps(answer["connection"]))
        self.assertEqual(profile.e2e_public_jwk, owner)
        self.assertEqual(profile.server_url, "https://redvps.site")
        self.assertEqual(profile.pair_code, answer["code"])
        self.assertNotIn("agent_api_key", response.text)
        del web.headers["X-Telegram-Init-Data"]
        del web.headers["Origin"]
        claim = {"source_name":"Test PC", "pair_code":profile.pair_code, "e2e_public_jwk":agent}
        first = await web.post("/agent/pair/claim",json=claim)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["owner_e2e_public_jwk"], owner)
        self.assertTrue(first.json()["agent_api_key"])
        self.assertEqual((await web.post("/agent/pair/claim",json=claim)).status_code,400)

    async def test_real_gateway(self):
        from app import main
        src = Path(__file__).resolve().parents[1]
        html = (src/"miniapp.php").read_bytes().split(b"?>",1)[1].lstrip()
        app = application(main.app, {}, {"miniapp.php":html})
        for name,value in dict(telegram_mini_bot_id=99999, owner_user_id=101, authorized_user_ids=[],
                               admin_user_ids=[],bot_token="",setup_api_key="not-used-in-production",
                               telegram_worker_status=str(self.root/"unavailable"),
                               profile_json_path=str(self.root/"profile.json"),
                               quotes_json_path=str(self.root/"quotes.json"),
                               scenarios_json_path=str(self.root/"scenarios.json"),
                               rules_json_path=str(self.root/"rules.json")).items():
            self.enterContext(patch.object(main.settings,name,value))
        self.enterContext(patch.object(main,"_public_site_status",AsyncMock(return_value={
            "status":"online","available":True})))
        async def local():
            async with self.db() as session:
                yield session
        self.enterContext(patch.dict(main.app.dependency_overrides,{get_session:local}))
        transport=httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://redvps.site") as web:
            view = await web.get("/miniapp.php")
            self.assertEqual(view.status_code,200)
            self.assertIn("XASS",view.text)
            self.assertNotIn("<?php",view.text)
            self.assertIn("frame-ancestors",view.headers["content-security-policy"])
            sensitive = ("/api/mini/server/overview", "/api/mini/archive/changes?account=-1")
            for p in ("/api/mini/bootstrap","/api/mini/conversations","/api/mini/music/library",*sensitive):
                self.assertEqual((await web.get(p)).status_code,401)
            self.assertEqual((await web.get("/miniapp.php",headers={"host":"bogus"})).status_code,421)
            for p in ("/telegram/setup-webhook","/data/serverredus.db","/api/mini/../secret",
                      "/api/mini/diagnostics/action","https://external.test"):
                r = await web.get("/proxy.php",params={"_p":p})
                self.assertIn(r.status_code,(400,404))
            web.headers["X-Telegram-Init-Data"]=self.signed()
            from app.services.pwa_auth import COOKIE_NAME,issue_session
            web.cookies.set(COOKIE_NAME,issue_session(miniapp.MiniAppUser(101,"","","",True),main.settings))
            denied=await web.get("/api/mini/bootstrap",headers={"X-Telegram-Init-Data":self.signed(user=202)})
            self.assertEqual(denied.status_code,401)
            for p in sensitive:
                self.assertEqual((await web.get(p,headers={"X-Telegram-Init-Data":self.signed(user=202)})).status_code,401)
            self.assertEqual((await web.get("/api/mini/archive/changes?account=202")).status_code,403)
            self.assertEqual((await web.get("/api/mini/archive/changes?kind=all")).status_code,422)
            self.assertEqual((await web.get("/api/mini/archive/changes?account=-1")).json()["messages"],[])
            self.assertEqual((await web.post("/api/mini/conversations/55/pin",json={"pinned":True})).status_code,404)
            overview=(await web.get("/api/mini/server/overview")).json()
            self.assertEqual(overview["linked"],[])
            self.assertTrue(overview["personal"]["connected"])
            self.assertFalse(overview["worker"]["available"])
            web.cookies.clear()
            r=await web.get("/proxy.php",params={"_p":"/api/mini/bootstrap"})
            self.assertEqual(r.json()["_s"],200)
            result=json.loads(r.json()["_b"])
            self.assertEqual(result["user"]["id"],101)
            self.assertFalse(result["system_status"]["telegram_bot"]["available"])
            for p in ("/api/mini/conversations","/api/mini/music/library"):
                self.assertEqual((await web.get(p)).status_code,200)
            r=await web.get("/proxy.php",params={"_p":"/api/music/tracks/1/stream?ticket=wrong","_binary":"1","_media":"1"})
            self.assertEqual(r.status_code,401)
