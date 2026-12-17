"""One opt-in archive per Business owner. No global or cross-account delivery."""
from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import delete, func, select, update

from app.bot_api import TelegramApiError
from app.inbox_models import InboxMessage as Item
from app.inbox_models import InboxDelivery as Delivery
from app.inbox_models import InboxPreferences as Prefs, InboxReceipt as Receipt, InboxVersion as Version
from app.models import AccessGrant, AppConfig, BusinessConnection
from app.services.access_grants import grant_user_access, revoke_user_access
from app.music_models import MusicTrack
from app.services import inbox_ui as ui
from app.services import inbox_links
from app.services import inbox_delivery
from app.services.app_config import get_or_create_app_config, get_muted_chat_ids
from app.services.heartbeat import is_quiet_hours
from app.services.inbox_legacy import index_legacy
from app.services.inbox_media import collect_one, deliver_media
from app.services.music_ingest import IngestError, TelegramMusicIngest, music_attachment
from app.services.personal_inbox import BUSINESS, Bindings, last_content, number, permitted, preferences, protected
from app.services.inbox_cards import render as render_card

LOG = logging.getLogger(__name__)
SUMMARY_COOLDOWN = 60
MAX_LIVE_CARDS = 4
REPORT_BYTES = 2 * 1024 * 1024
ACTIONS = {"/start": "home", "/help": "info", "/menu": "home", "/archive": "all", "/inbox": "home",
           "/link": "link", "/unlink": "unlink", "/myid": "myid",
           "/diagnostics": "diagnostics",
           "/changes": "all", "/deleted": "delete", "/edited": "edit", "/settings": "settings",
           "/privacy": "privacy", "/music": "music", "/mute": "mute", "/pause": "pause",
           "/unmute": "unmute", "/resume": "consent", "/status": "home", "/new": "new"}


def private_request(update, bot_id):
    """The callback selector is untrusted. Never accept recipient IDs as user input."""
    cb = update.get("callback_query")
    if cb is not None and (not isinstance(cb, dict) or not cb.get("id")):
        return None
    envelope = cb if cb is not None else update.get("message")
    if not isinstance(envelope, dict):
        return None
    msg = cb.get("message") if cb else envelope
    sender = envelope.get("from")
    if not isinstance(msg, dict) or not isinstance(sender, dict) or sender.get("is_bot") or msg.get("business_connection_id"):
        return None
    uid = number(sender.get("id"))
    chat = msg.get("chat")
    if (not uid or not isinstance(chat, dict) or chat.get("type") != "private"
            or number(chat.get("id")) != uid or not number(msg.get("message_id"))):
        return None
    if cb:
        author = msg.get("from")
        if not isinstance(author, dict) or not author.get("is_bot") or author.get("id") != bot_id:
            return None
        # Only honor a button offered by this bot in this private message.
        kb = msg.get("reply_markup") or {}
        if not isinstance(kb, dict) or not any(
            isinstance(b, dict) and b.get("callback_data") == cb.get("data")
            for row in kb.get("inline_keyboard") or [] if isinstance(row, list) for b in row
        ):
            return None
    return uid, msg, cb


def command(message, settings):
    raw = message.get("text") or ""
    if not isinstance(raw, str) or not raw.strip():
        return None
    name, _, suffix = raw.strip().split()[0].lower().partition("@")
    if suffix and suffix != settings.telegram_bot_username.lstrip("@").lower():
        return None
    return ACTIONS.get(name)


class PersonalWorker:
    def __init__(self, settings, client, sessions, *, started=None, panel=None):
        self.settings = settings
        self.client = client
        self.sessions = sessions
        self.panel = panel
        self.owner = settings.owner_user_id
        self.bot_id = int(settings.bot_token.partition(":")[0])
        self.bindings = Bindings(client, settings)
        self.started = int(time.time()) if started is None else started
        self.music = TelegramMusicIngest(settings, client, sessions, self.music_summary)
        self.syncing = True
        self.cache_task = None
        self.request_task = None
        self.archived = self.notices = self.skipped = self.errors = 0
        self.changes_pending = False
        self.metrics = dict(created=0, edited=0, deleted=0, protected_skips=0, business_skips=0)
        self._media_ready = asyncio.Event()
        self.last_digest = self.last_music = 0
        self.backoff_until = 0.0
        self._stop = asyncio.Event()
        self._seed_retry_at = 0
        self._initialized = False
        self._delivery = asyncio.Lock()
        self._catchup_through = 0
        self._next_card = {}
        self._last_poll = time.monotonic()
        self._binding_status = {}

    async def start(self, *, queued=None):
        async with self.sessions() as session:
            await get_or_create_app_config(session, self.settings)
            await session.execute(delete(Receipt).where(Receipt.received_at < int(time.time()) - 14 * 86400))
            await session.commit()
        await self.seed()
        async with self.sessions() as session:
            await self.check_binding(session, self.owner)
            await session.commit()
        if type(queued) is int and queued == 0:
            # There is no Telegram backlog. Keep persisted unoffered events
            # quiet, but don't swallow the first new notification after boot.
            async with self.sessions() as session:
                self._catchup_through = await session.scalar(select(func.max(Version.id))) or 0
            self.syncing = False
        await self.music.start()
        self.cache_task = asyncio.create_task(self._collect())
        self.request_task = asyncio.create_task(self._requests())

    async def seed(self):
        if self._initialized or self._seed_retry_at > time.monotonic():
            return
        try:
            async with self.sessions() as session:
                await index_legacy(session, self.bindings)
                await session.commit()
            self._initialized = True
        except TelegramApiError as exc:
            self._seed_retry_at = time.monotonic() + max(90, exc.retry_after or 0)
            self.errors += 1
            LOG.warning("Legacy connection check deferred")

    async def check_binding(self, session, who):
        """Check only the caller's own binding, never another private account or chat."""
        now = time.monotonic()
        # A normal Business account has a single active connection to this bot.
        # A phone may have replaced or revoked it while the worker was offline.
        cid = await session.scalar(select(BusinessConnection.connection_id).where(
            BusinessConnection.user_id == who, BusinessConnection.user_chat_id == who,
            BusinessConnection.is_enabled.is_(True)).order_by(BusinessConnection.id.desc()).limit(1))
        if not cid:
            self._binding_status.pop(who, None)
            if who == self.owner:
                self.metrics.pop("owner_binding_confirmed", None)
                self.metrics.pop("owner_check_unavailable", None)
            return "missing"
        previous = self._binding_status.get(who)
        if previous and previous[2] == cid and now - previous[0] < 30:
            return previous[1]
        try:
            checked = await asyncio.wait_for(self.bindings.resolve(session, cid, force=True), timeout=6)
            status = "confirmed" if checked and checked.is_enabled and checked.user_id == who else "unconfirmed"
        except (TelegramApiError, asyncio.TimeoutError):
            # A network problem is not a revocation and must never suppress
            # archival or mark a stale database entry as Telegram-confirmed.
            status = "unavailable"
        if who == self.owner:
            self.metrics["owner_binding_confirmed"] = int(status == "confirmed")
            self.metrics["owner_check_unavailable"] = int(status == "unavailable")
        self._binding_status[who] = (time.monotonic(), status, cid)
        return status

    async def close(self):
        self._stop.set()
        workers = [job for job in (self.request_task, self.cache_task) if job]
        for job in workers:
            job.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await self.music.close()

    async def _requests(self):
        # Web checks have a 90-second deadline. A large media download or its
        # retry timer cannot block them. Sends still use the same delivery lock.
        while not self._stop.is_set():
            delay = 2
            try:
                if await inbox_delivery.process_one(self):
                    delay = 0.35
            except Exception as exc:
                self.errors += 1
                LOG.warning("Private notification check failed (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def _collect(self):
        while not self._stop.is_set():
            self._media_ready.clear()
            wait = 4
            try:
                async with self.sessions() as session:
                    if await collect_one(session, self.settings, self.client):
                        wait = 0.35
            except Exception as exc:
                self.errors += 1
                wait = max(30, getattr(exc, "retry_after", 0) or 0)
                LOG.warning("Attachment queue deferred (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(self._media_ready.wait(), timeout=wait)
            except TimeoutError:
                pass

    async def music_summary(self, user_id, message):
        if self.syncing or user_id != self.owner or self.last_music > time.monotonic():
            return
        # Snapshot before awaiting the database: another file can arrive meanwhile.
        counts = self.music.last_counts or "Проверьте медиатеку."
        async with self.sessions() as session:
            prefs = await preferences(session, self.owner, self.settings)
            cfg = await session.get(AppConfig, 1)
            if not prefs.digests or not cfg or is_quiet_hours(cfg, self.settings):
                return
        self.last_music = time.monotonic() + 60
        await self.send(user_id, ui.Screen("<b>Музыка</b>\n\n" + counts,
                                          [[("Последние треки", "music")]]))

    async def send(self, user_id, screen, *, edit=None, silent=True):
        opts = dict(parse_mode="HTML", disable_web_page_preview=True)
        keyboard = screen.keyboard
        if edit is not None or keyboard["inline_keyboard"]:
            opts["reply_markup"] = keyboard
        if edit is not None:
            return await self.client.edit_message_text(user_id, edit, screen.body, **opts)
        return await self.client.send_message(user_id, screen.body, **opts,
                                              disable_notification=silent, protect_content=True)

    def backoff(self, exc):
        self.errors += 1
        self.backoff_until = max(self.backoff_until, time.monotonic() + (exc.retry_after or 0))

    async def handle_update(self, session, event):
        update_id = event.get("update_id")
        if type(update_id) is not int or not 0 <= update_id < 2**53:
            raise ValueError("Invalid event")
        if await session.get(Receipt, update_id):
            return
        config = await get_or_create_app_config(session, self.settings)
        received = int(time.time())
        seen = Receipt(update_id=update_id, received_at=received)
        business = next((name for name in BUSINESS if name in event), None)
        if business:
            result = await self.bindings.accept(session, event, config)
            session.add(seen)
            await session.commit()
            # Keep skip totals per Telegram update. Detail counters are per
            # rejected envelope or per distinct message in a mixed deletion.
            count = result.saved
            for reason, amount in result.reasons.items():
                key = "skip_" + reason
                self.metrics[key] = self.metrics.get(key, 0) + amount
            self.archived += count
            if result.owner_saved:
                self.metrics["owner_saved"] = self.metrics.get("owner_saved", 0) + result.owner_saved
                self.metrics["owner_binding_confirmed"] = 1
                self.metrics["owner_check_unavailable"] = 0
            elif result.reasons.get("connection"):
                self._binding_status.clear()
            self.skipped += int(count == 0)
            if count:
                field = dict(zip(BUSINESS, ("created", "edited", "deleted")))[business]
                self.metrics[field] += count
                if field != "created":
                    self.changes_pending = True
                if field != "deleted":
                    self._media_ready.set()
            else:
                self.metrics["protected_skips" if protected(event[business]) else "business_skips"] += 1
            return
        if "business_connection" in event:
            connection = event.get("business_connection") or {}
            if isinstance(connection, dict):
                await self.bindings.resolve(session, connection.get("id"), force=True)
                self._binding_status.clear()
                self.metrics.pop("owner_binding_confirmed", None)
                self.metrics.pop("owner_check_unavailable", None)
            session.add(seen)
            await session.commit()
            return
        request = private_request(event, self.bot_id)
        if not request:
            self.skipped += 1
            return
        who, msg, cb = request
        stamp = number(msg.get("date"))
        # Direct owner uploads can be pending during a restart, including the
        # exact startup second. Treat them as data, never as commands. The
        # journal must exist before committing the poll receipt. Keep the
        # time window bounded and exclude Business, callbacks and protected media.
        if (not cb and who == self.owner and stamp and received - 86400 <= stamp <= received + 60
                and not protected(msg) and music_attachment(msg, self.owner)):
            try:
                if not self.music.enqueue(msg, require_slot=True):
                    raise RuntimeError("Music queue is not available")
            except (IngestError, OSError, asyncio.QueueFull) as exc:
                # A full disk/queue must not hold subsequent Business events
                # hostage at the same polling offset. Record an explicit refusal.
                self.music.last_counts = (
                    "Очередь заполнена. Отправьте файл ещё раз после импорта."
                    if isinstance(exc, asyncio.QueueFull) else
                    "Не удалось сохранить задание. Проверьте место на сервере и отправьте файл ещё раз.")
                self.skipped += 1
                session.add(seen)
                await session.commit()
                try:
                    await self.music_summary(who, "")
                except TelegramApiError as err:
                    self.backoff(err)
                return
            session.add(seen)
            await session.commit()
            return
        if not stamp or stamp <= self.started or stamp > received + 60:
            # Callback has no independent click date. Old panels are intentionally inert.
            self.skipped += 1
            if (cb and stamp and stamp <= self.started and not self.syncing and
                    isinstance(cb.get("data"), str) and
                    (cb["data"] in {"xi:settings", "xi:diagnostics", "xi:restore", "xi:cards", "xi:digest",
                                    "xi:sound", "xi:silent", "xi:mute", "xi:unmute", "xi:consent",
                                    "xi:enable", "xi:pause", "xi:info"} or
                     (who == self.owner and cb["data"] in {"panel:settings", "owner:tools", "owner:help"})) and
                    self.backoff_until <= time.monotonic() and
                    await permitted(session, who, self.settings, view=True)):
                session.add(seen)
                await session.commit()
                try:
                    await self.client.answer_callback_query(
                        cb["id"], text="Эта панель устарела. Откройте настройки заново: /settings", show_alert=True)
                except TelegramApiError as exc:
                    if exc.retry_after:
                        self.backoff(exc)
            return
        if not cb and command(msg, self.settings) == "myid":
            # Does not require a grant, send only the requester's own chat ID.
            if self.syncing or self.backoff_until > time.monotonic():
                return
            session.add(seen)
            await session.commit()
            try:
                await self.send(who, ui.Screen(f"Ваш Telegram ID: <code>{who}</code>", []))
            except TelegramApiError as exc:
                self.backoff(exc)
            return
        if not await permitted(session, who, self.settings):
            self.skipped += 1
            return
        if self.backoff_until > time.monotonic():
            self.skipped += 1
            return
        choice = ui.decode(cb.get("data")) if cb else (command(msg, self.settings), ())
        if not cb and choice[0] in {"link", "unlink"}:
            argv = msg["text"].strip().split()[1:]
            if argv:
                if len(argv) != 1 or not argv[0].isascii() or not argv[0].isdigit() or len(argv[0]) > 16:
                    return
                choice = (choice[0], (int(argv[0]),))
        if not cb and who == self.owner and isinstance(msg.get("text"), str):
            # A historical /grant or an inline callback can never grant access.
            words = msg["text"].strip().split()
            if words and words[0] in {"/grant", "/revoke", "/access"}:
                choice = ("access", tuple(words))
        owner_action = self.panel and who == self.owner and self.panel.accepts(msg, cb)
        if not owner_action and (not choice or not choice[0]):
            return
        prefs = await preferences(session, who, self.settings)
        # Reserve the update before any remote side effect (including answering a callback).
        session.add(seen)
        await session.commit()
        try:
            if owner_action:
                # The original controls share this one worker's receipt and private-chat checks.
                await self.panel.dispatch(session, config, msg, cb)
                await session.commit()
                return
            if cb:
                try:
                    await self.client.answer_callback_query(cb["id"])
                except TelegramApiError as exc:
                    if (exc.error_code or exc.status_code) != 400:
                        raise
            if not await permitted(session, who, self.settings, view=True):
                return
            screen = await self.perform(session, prefs, *choice, cb=cb)
            await session.commit()
            if screen:
                await self.send(who, screen, edit=msg["message_id"] if cb else None)
        except TelegramApiError as exc:
            self.backoff(exc)
            # A user blocking the bot, a stale button or an unchanged card must
            # never prevent the next user's message from being accepted.
            LOG.warning("Private response not delivered (%s)", exc.error_code or exc.status_code or 0)

    async def perform(self, session, prefs, mode, args, *, cb):
        user = prefs.account_id
        if mode in {"link", "linkok", "linkno", "unlink"}:
            return await inbox_links.handle(session, self.settings, prefs, mode, args, callback=bool(cb))
        if mode == "access" and not cb and user == self.owner and args:
            return await self.access(session, args)
        if mode in ui.KINDS:
            return await ui.card(session, prefs, self.settings, mode, args)
        if mode == "text":
            return await ui.detail(session, prefs, self.settings, args)
        if mode == "music" and user == self.owner:
            tracks = (await session.scalars(select(MusicTrack).where(MusicTrack.deleted.is_(False))
                                             .order_by(MusicTrack.id.desc()).limit(6))).all()
            titles = [f"♫  {ui.short(t.title)}" + (f" · {ui.short(t.artist, 36)}" if t.artist else "") for t in tracks]
            return ui.Screen("<b>Моя музыка</b>\n\n" + ("\n".join(titles) or "Треков пока нет.") +
                             ("\n\nПоследний импорт\n" + self.music.last_counts if self.music.last_counts else "") +
                             "\n\nОтправьте боту аудиофайл или ZIP до 20 МБ. Для больших файлов используйте Mini App.",
                             [[("Обновить", "music")], ui.back()])
        if mode in {"pause", "enable", "mute", "unmute", "sound", "silent", "cards", "digest", "restore"}:
            if mode == "pause":
                prefs.enabled = False
                inbox_links.unlink(prefs)
            if mode == "enable" and cb and not prefs.erasure_requested_at:
                if not prefs.enabled:
                    prefs.enabled_at = int(time.time())
                prefs.enabled = True
            if mode in ("mute", "unmute"):
                prefs.digests = mode == "unmute"
            if mode in ("sound", "silent") and cb and not prefs.erasure_requested_at:
                prefs.digests = True
                prefs.notice_mode = mode
            if mode in ("cards", "digest") and cb and not prefs.erasure_requested_at:
                prefs.notice_format = mode
                if mode == "cards" and prefs.enabled:
                    prefs.digests = True
            if mode == "restore" and cb and prefs.enabled and not prefs.erasure_requested_at:
                prefs.digests = True
                prefs.notice_format, prefs.notice_mode = "cards", "sound"
            if mode in {"mute", "pause", "digest"}:
                await session.execute(update(Delivery).where(
                    Delivery.account_id == user, Delivery.state == "queued").values(state="cancelled"))
            return ui.settings_view(prefs, self.owner)
        if mode == "settings":
            return ui.settings_view(prefs, self.owner)
        if mode == "diagnostics":
            state = await self.check_binding(session, user)
            screen = await ui.diagnostics(session, prefs, self.settings, check=state)
            screen.web_view = "inbox-settings"
            return screen
        if mode == "info":
            return ui.info_view()
        if mode == "consent":
            return ui.consent_view()
        if mode == "privacy":
            return privacy_view(prefs)
        if mode == "revoke" and cb:
            return ui.Screen("<b>Отозвать согласие?</b>\n\nСохранение и сводки прекратятся. "
                             "Заявка на удаление попадёт в закрытый журнал администратора без текста переписки. "
                             "Это не удаляет файлы моментально.",
                             [[("Отозвать и подать заявку", "request")], [("Отмена", "privacy")]])
        if mode == "request" and cb:
            inbox_links.unlink(prefs)
            prefs.enabled, prefs.digests = False, False
            prefs.erasure_requested_at = prefs.erasure_requested_at or int(time.time())
            return privacy_view(prefs)

        if mode in {"done", "later"} and cb and len(args) == 1:
            upper = await ui.latest(session, prefs, self.owner)
            if args[0] <= upper:
                prefs.offered_id = max(prefs.offered_id, args[0])
                if mode == "done":
                    prefs.read_id = max(prefs.read_id, args[0])
            return ui.Screen("Готово. Историю можно открыть в /changes." if mode == "done" else
                             "Отложено. Открыть сводку в любое время — /new.", [ui.back()])
        if mode in {"file", "report"} and cb:
            now = int(time.time())
            if now - prefs.last_action_at < 8:
                return None
            prefs.last_action_at = now
            await session.commit()
            if mode == "file" and len(args) == 1:
                if await deliver_media(session, prefs, self.settings, self.client, args[0]):
                    return None
                return ui.Screen("Файл недоступен. Сохранённая версия текста остаётся в архиве.",
                                 [[("К изменениям", "all")], ui.back()])
            if mode == "report" and len(args) == 2:
                return await self.report(session, prefs, *args)
        if mode == "home":
            return await ui.dashboard(session, prefs, self.settings)
        return ui.unavailable()

    async def access(self, session, args):
        if len(args) == 1 and args[0] == "/access":
            n = await session.scalar(select(func.count()).select_from(AccessGrant).where(
                AccessGrant.is_active.is_(True)))
            requests = await session.scalar(select(func.count()).select_from(Prefs).where(
                Prefs.erasure_requested_at > 0))
            return ui.Screen(f"<b>Доступ</b>\n\nАктивных разрешений: {n} · Заявок на удаление: {requests}\n"
                             "Выдать: /grant ID\nОтключить: /revoke ID\n\n"
                             "Каждый видит только свой архив. Сохранение требует личного согласия.",
                             [ui.back()])
        target = int(args[1]) if len(args) == 2 and args[1].isascii() and args[1].isdigit() and len(args[1]) <= 16 else 0
        if not number(target) or target in (self.owner, self.bot_id) or args[0] not in ("/grant", "/revoke"):
            return ui.Screen("Укажите числовой Telegram ID: /grant ID или /revoke ID.", [ui.back()])
        profile = await preferences(session, target, self.settings)
        if args[0] == "/revoke":
            inbox_links.unlink(profile)
            profile.enabled = False
            profile.digests = False
            await revoke_user_access(session, target)
            return ui.Screen("Доступ отключён. Новые сообщения сохраняться не будут.", [ui.back()])
        if profile.erasure_requested_at:
            return ui.Screen("Согласие отозвано. Проверьте заявку на удаление.", [ui.back()])
        await grant_user_access(session, user_id=target, granted_by=self.owner, can_music=False)
        return ui.Screen("Доступ выдан. Пользователю нужно открыть /start, включить сохранение "
                         "и подключить чат-бота в Telegram Business. Бот сам ему не пишет.", [ui.back()])

    async def report(self, session, prefs, low, high):
        user = prefs.account_id
        if not high or high <= low:
            return ui.unavailable()
        q = ui.changes(prefs, self.owner, "new", low, high)
        # One bounded text attachment per click, ordered by receive sequence;
        # if the backlog is huge, the next range requires another explicit click.
        pending = (await session.execute(q.order_by(Version.id).limit(251))).all()
        if not pending:
            return ui.unavailable()
        result = bytearray("XASS · Пропущенные изменения\n\n".encode("utf-8-sig"))
        through, count = low, 0
        for version, item in pending[:250]:
            previous = await last_content(session, item, before=version if version.kind == "edit" else None)
            old = (previous.body or ("[Вложение]" if previous.file_id or previous.media_path else "")) if previous else ""
            content = (f"{ui.when(version.at, self.settings)}  ·  {' '.join(item.label.split()) or 'Диалог'}\n")
            if version.kind == "delete":
                content += "Удалено: " + (old or "[Текст не поступил]")
            else:
                content += f"Было: {old or '[Нет предыдущей версии]'}\nСтало: {version.body or '[Вложение]'}"
            payload = (content + "\n\n").encode()
            if len(result) + len(payload) > REPORT_BYTES:
                break
            result.extend(payload)
            through, count = version.id, count + 1
        await self.client.send_private_document(user, "XASS-changes.txt", bytes(result), mime="text/plain")
        nav = []
        if count < len(pending):
            nav.append([("Следующая часть", f"report:{through}:{high}")])
        else:
            nav.append([("Отметить просмотренными", f"done:{high}")])
        nav += [[("Показать карточки", f"new:{low}:{high}:0")], ui.back()]
        return ui.Screen(f"<b>История отправлена</b>\n\nИзменений в файле: {count}. "
                         "Вложения доступны в карточках по запросу.", nav)

    async def after_batch(self, count):
        # A long outage must be handled like startup, even if the process stayed alive.
        now = time.monotonic()
        if now - self._last_poll > max(120, self.settings.polling_request_timeout_sec + 60):
            self.syncing = True
        self._last_poll = now
        if count >= 100:
            self.syncing = True
            return
        catchup = self.syncing
        self.syncing = False
        await self.seed()
        if catchup:
            async with self.sessions() as session:
                self._catchup_through = await session.scalar(select(func.max(Version.id))) or 0
        if self.backoff_until > now or (
                not catchup and not self.changes_pending and self.last_digest > now):
            return
        self.last_digest = now + 15
        await self.offers(catchup=catchup)
        self.changes_pending = False

    async def _pace(self, who):
        remaining = self._next_card.get(who, 0) - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(min(remaining, 1.05))

    async def offers(self, *, catchup=True):
        async with self._delivery:
            async with self.sessions() as session:
                cfg = await session.get(AppConfig, 1)
                if not cfg:
                    return
                eligible = select(Prefs.account_id).where(
                    Prefs.enabled.is_(True), Prefs.digests.is_(True), Prefs.erasure_requested_at == 0,
                    Prefs.notice_retry_at <= int(time.time()))
                if is_quiet_hours(cfg, self.settings):
                    eligible = eligible.where(Prefs.account_id.in_(
                        select(Delivery.account_id).where(Delivery.silent_in_quiet.is_(True))))
                accounts = list(await session.scalars(eligible))
            for who in accounts:
                if self.backoff_until > time.monotonic() or self._stop.is_set():
                    break
                await self._offer_account(who, catchup)

    async def _offer_account(self, who, catchup):
        # One session per send. A callback/revocation between sends must not
        # inherit prior consent, a previous recipient or a stale DB snapshot.
        for _ in range(MAX_LIVE_CARDS + 1):
            await self._pace(who)
            if self._stop.is_set():
                break
            async with self.sessions() as session:
                now = int(time.time())
                prefs = await session.get(Prefs, who)
                cfg = await session.get(AppConfig, 1)
                if (not prefs or not prefs.enabled or not prefs.digests or prefs.erasure_requested_at
                        or prefs.notice_retry_at > now or not cfg
                        or not await permitted(session, who, self.settings, view=True)):
                    return
                silent_hours = is_quiet_hours(cfg, self.settings)
                if silent_hours:
                    option = await session.get(Delivery, who)
                    if not option or not option.silent_in_quiet:
                        return
                low = max(prefs.read_id, prefs.offered_id)
                # Re-check the active binding for both the owner and delegates.
                # Historical disconnected bindings are view-only, never pushed.
                active = select(BusinessConnection.connection_id).where(
                    BusinessConnection.is_enabled.is_(True), BusinessConnection.user_id == who,
                    BusinessConnection.user_chat_id == who)
                pending = ui.changes(prefs, self.owner, "new", low).where(Item.connection_id.in_(active))
                muted = get_muted_chat_ids(cfg)
                if muted:
                    pending = pending.where(Item.chat_id.not_in(muted))
                backlog = catchup or low < self._catchup_through
                if backlog and not catchup:
                    # Only use a summary if this account really has a pending
                    # version from recovery. Unrelated accounts do not count.
                    old = pending.where(Version.id <= self._catchup_through)
                    backlog = bool(await session.scalar(old.with_only_columns(
                        func.min(Version.id), maintain_column_froms=True)))
                    if backlog:
                        pending = old
                # A deferred edit or deletion (quiet hours, backoff) must not
                # turn the next live card into a silent summary. Only advance
                # the monotonic cursor over a contiguous prefix of one class.
                # Compare receipt order too: edits can arrive out of order.
                cutoff = now - 2 * SUMMARY_COOLDOWN
                cards = ui.live_cards(prefs, self.owner)
                split = False
                if cards and not backlog:
                    first_at = await session.scalar(pending.with_only_columns(
                        Version.at, maintain_column_froms=True).order_by(Version.id).limit(1))
                    if first_at is None:
                        return
                    boundary = await session.scalar(pending.where(
                        Version.at >= cutoff if first_at < cutoff else Version.at < cutoff
                    ).with_only_columns(func.min(Version.id), maintain_column_froms=True))
                    if boundary is not None:
                        pending = pending.where(Version.id < boundary)
                        split = True
                q = pending.subquery()
                stats = (await session.execute(select(q.c.kind, func.count(), func.max(q.c.id),
                                                       func.min(q.c.at)).group_by(q.c.kind))).all()
                if not stats:
                    return
                totals = {row[0]:row[1] for row in stats}
                last_pending = high = max(row[2] for row in stats)
                quiet = backlog or min(row[3] for row in stats) < cutoff
                detail = cards and not quiet and sum(totals.values()) <= MAX_LIVE_CARDS
                if not cards and not backlog and prefs.last_offer_at > now - SUMMARY_COOLDOWN:
                    return
                if detail:
                    row = (await session.execute(pending.order_by(Version.id).limit(1))).first()
                    if not row:
                        return
                    version, item = row
                    high = version.id
                    screen = await render_card(session, item, version, self.settings)
                    silent = not ui.sound_enabled(prefs, self.owner)
                else:
                    screen = ui.prompt(low, high, totals.get("delete", 0), totals.get("edit", 0), catchup=quiet)
                    silent = quiet or not ui.sound_enabled(prefs, self.owner)
                silent = silent_hours or silent
                previous = prefs.offered_id, prefs.last_offer_at
                targets = pending.where(Version.id <= high).with_only_columns(
                    Version.id, maintain_column_froms=True)
                async def mark(status):
                    await session.execute(update(Version).where(
                        Version.account_id == who, Version.id.in_(targets)
                    ).values(notice_state=status).execution_options(synchronize_session=False))
                prefs.offered_id = high
                prefs.last_offer_at = now
                prefs.notice_retry_at = 0
                await mark("unknown")
                await session.commit()
                try:
                    try:
                        response = await self.send(who, screen, silent=silent)
                    except TelegramApiError as exc:
                        # Telegram can explicitly reject a mention of a peer
                        # that hasn't interacted with the bot. Retry without links
                        # only on a definite rejection, never on a lost ACK.
                        if not detail or exc.error_code != 400 or exc.retry_after:
                            raise
                        self.metrics["card_link_rejections"] = self.metrics.get("card_link_rejections", 0) + 1
                        clean = await render_card(session, item, version, self.settings, links=False)
                        response = await self.send(who, clean, silent=silent)
                    if inbox_delivery.confirmed(response, who):
                        await mark(("quiet_" if silent else "") + ("card" if detail else "digest"))
                        await session.commit()
                        self.metrics["confirmed_notices"] = self.metrics.get("confirmed_notices", 0) + 1
                    else:
                        self.metrics["unknown_notices"] = self.metrics.get("unknown_notices", 0) + 1
                    self.notices += 1
                    metric = "live_cards" if detail else "summaries"
                    self.metrics[metric] = self.metrics.get(metric, 0) + 1
                    self._next_card[who] = time.monotonic() + 1.05
                except TelegramApiError as exc:
                    self.backoff(exc)
                    if exc.retry_after:
                        prefs.offered_id, prefs.last_offer_at = previous
                        prefs.notice_retry_at = now + exc.retry_after
                        await mark("retry")
                        await session.commit()
                    elif exc.error_code in (400, 401, 403):
                        await mark("refused")
                        self.metrics["refused_notices"] = self.metrics.get("refused_notices", 0) + 1
                        await session.commit()
                    return
                if high == last_pending and not split and not (backlog and not catchup):
                    return


def privacy_view(prefs):
    if prefs.erasure_requested_at:
        return ui.Screen("<b>Заявка на удаление сохранена</b>\n\nСохранение и сводки выключены. "
                         "Удаление старых данных администратором ещё не подтверждено.", [ui.back()])
    return ui.Screen("<b>Приватность</b>\n\n"
                     "Текст, версии и доступные вложения из подключённых диалогов хранятся на сервере XASS "
                     "для возврата по вашему запросу, до удаления или отзыва согласия. Показ — только вам в личке. "
                     "Отключить новые записи без удаления можно в настройках. "
                     "Чтобы ограничить набор диалогов, измените доступ бота в Telegram Business.",
                     [[("Настройки", "settings")], [("Отозвать согласие", "revoke")], ui.back()])
