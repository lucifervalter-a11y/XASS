"""Original XASS commands, inside the single consent-aware Telegram worker."""
from __future__ import annotations

import asyncio
import logging
import time

from app.bot_api import TelegramApiError
from app.services.heartbeat import enrolled_source_query
from app.services.panel import dot_commands_help_text, format_settings_text, main_panel_keyboard, settings_keyboard
from app.telegram_handler import TelegramUpdateHandler

URL = "https://redvps.site/miniapp.php"
COMMANDS = (
    ("start", "Панель управления"), ("webapp", "Открыть XASS"),
    ("help", "Команды и справка"), ("status", "Состояние устройств"),
    ("pc", "Компьютер"), ("agents", "Подключить устройство"),
    ("music", "Медиатека"), ("changes", "Изменения в архиве"),
    ("new", "Пропущенные изменения"), ("deleted", "Удалённые"),
    ("edited", "Правки"), ("settings", "Настройки архива"),
    ("diagnostics", "Проверка сохранения и уведомлений"),
    ("theme", "Темы"), ("access", "Управление доступом"),
    ("link", "Передать файл или показать экран"), ("models", "Ollama и Hermes"),
    ("ai", "Спросить ИИ или разобрать чат"),
)
ARCHIVE = {"/settings", "/privacy", "/changes", "/new", "/edited", "/deleted", "/mute", "/diagnostics",
           "/unlink", "/myid",
           "/unmute", "/pause", "/resume", "/grant", "/revoke", "/access", "/inbox"}
ENTRY = {"text": "📱 Открыть XASS", "web_app": {"url": URL}}

class OwnerPanel(TelegramUpdateHandler):
    def __init__(self, settings, client):
        super().__init__(settings.model_copy(update={
            "profile_public_url": "https://redvps.site", "telegram_management_buttons": True
        }), client)
        self._menu_done = False
        self._commands_done = False
        self._defer_until = 0.0
        self._menu_attempts = 0
        self._registration_lock = asyncio.Lock()

    def _source_query(self):
        return enrolled_source_query(self.settings.owner_user_id)

    async def _device_list(self, session):
        from app.models import HeartbeatSource
        return list(await session.scalars(self._source_query().order_by(HeartbeatSource.source_name)))

    def _miniapp_url(self, config=None):
        return URL

    def _main_kb(self, config=None):
        return {"inline_keyboard": [
            [ENTRY],
            self._notice_keys()[0],
            [{"text": "Музыка", "callback_data": "owner:music"},
             {"text": "Мой архив", "callback_data": "xi:home"}],
            [{"text": "Обмен", "web_app": {"url": URL + "?view=link"}},
             {"text": "Модели ИИ", "web_app": {"url": URL + "?view=models"}}],
            [{"text": "Устройства", "callback_data": "panel:agents"},
             {"text": "Состояние", "callback_data": "panel:status"}],
            [{"text": "Все инструменты", "callback_data": "owner:tools"},
             {"text": "Справка", "callback_data": "owner:help"}],
        ]}

    @staticmethod
    def _notice_keys():
        return [
            [{"text": "Уведомления об удалениях", "web_app": {"url": URL + "?view=inbox-settings"}}],
            [{"text": "Карточки и звук", "callback_data": "xi:settings"},
             {"text": "Проверка доставки", "callback_data": "xi:diagnostics"}],
        ]

    def _settings_kb(self):
        rows = settings_keyboard(private_archive=True)["inline_keyboard"]
        return {"inline_keyboard": [*self._notice_keys(), *rows]}

    def _settings_text(self, config):
        return format_settings_text(config, private_archive=True)

    def _tools_kb(self):
        rows = main_panel_keyboard()["inline_keyboard"]
        # The NAS is managed by Container Manager, not the old systemd/git updater.
        for row in rows:
            for button in row:
                if button["callback_data"] == "panel:update":
                    button.update(text="🗂 Мой архив", callback_data="xi:home")
        return {"inline_keyboard": [self._notice_keys()[0], *rows,
                                    [{"text": "Назад", "callback_data": "panel:home"}]]}

    @property
    def registration_metrics(self):
        return {"menu_ready": int(self._menu_done), "commands_ready": int(self._commands_done),
                "menu_retries": self._menu_attempts}

    async def register(self):
        # Scope to the owner's existing private chat; never message or edit other users' menus.
        async with self._registration_lock:
            if self._menu_done and self._commands_done:
                return True
            if time.monotonic() < self._defer_until:
                return False
            owner = self.settings.owner_user_id
            try:
                async with asyncio.timeout(12):
                    if not self._menu_done:
                        accepted = await self.bot_client.set_chat_menu_button(chat_id=owner, menu_button={
                            "type": "web_app", "text": "XASS", "web_app": {"url": URL}})
                        if not accepted:
                            raise ValueError("menu not acknowledged")
                        self._menu_done = True
                    if not self._commands_done:
                        accepted = await self.bot_client.set_my_commands(
                            [{"command": name, "description": text} for name, text in COMMANDS],
                            scope={"type": "chat", "chat_id": owner})
                        if not accepted:
                            raise ValueError("commands not acknowledged")
                        self._commands_done = True
                return True
            except Exception as exc:
                self._menu_attempts += 1
                code = (exc.error_code or exc.status_code) if isinstance(exc, TelegramApiError) else None
                wait = (exc.retry_after or 0) if isinstance(exc, TelegramApiError) else 0
                delay = max(min(900, 15 * 2 ** min(6, self._menu_attempts - 1)), wait)
                if code in {400, 401, 403, 409}:
                    delay = max(3600, delay)
                self._defer_until = time.monotonic() + delay
                logging.getLogger(__name__).warning("Owner menu deferred for %ds", delay)
                return False

    async def ensure_registered(self, stopped):
        """One cancellable task. Never block polling or send startup messages."""
        while not stopped.is_set() and not await self.register():
            try:
                await asyncio.wait_for(stopped.wait(), timeout=max(1, self._defer_until - time.monotonic()))
            except TimeoutError:
                pass

    def accepts(self, msg, cb):
        if cb:
            return isinstance(cb.get("data"), str) and not cb["data"].startswith("xi:")
        text = (msg.get("text") or "").strip()
        head = (text.split() or [""])[0].lower()
        cmd, _, username = head.partition("@")
        if cmd == "/link" and len(text.split()) > 1:
            return False  # /link alone opens device transfer; /link ID requests archive access.
        if username and username != self.settings.telegram_bot_username.lstrip("@").lower():
            return False
        return cmd not in ARCHIVE and (cmd.startswith(("/", ".")) or bool(
            self.profile_dialogs or self.profile_avatar_upload_context or self.projects_service.dialogs
            or self.projects_service.upload_ctx or self.away_bypass_contact_context
        ))

    async def dispatch(self, session, config, msg, cb):
        user = self.settings.owner_user_id
        text = (msg.get("text") or "").strip()
        head = (text.split() or [""])[0].lower().partition("@")[0]
        if cb:
            head = cb["data"]
        keyboard = self._main_kb(config)
        mid = msg["message_id"] if cb else None
        async def answer(body, kb=keyboard):
            if cb:
                await self._answer_callback_safe(cb["id"])
            if mid is not None:
                await self._safe_edit_or_send(user, mid, body, kb)
            else:
                await self.bot_client.send_message(user, body, reply_markup=kb,
                    disable_notification=True, protect_content=True, disable_web_page_preview=True)
        if head == "/start" and text.split()[1:] == ["webapp"]:
            head = "/webapp"
        if head in {"/start", "/menu", "/panel", "panel", "panel:home"}:
            return await answer("XASS · Панель управления\n\nВыберите раздел или откройте приложение."
                                "\nАудио и ZIP можно прислать прямо сюда.")
        if head in {"owner:tools", "/tools"}:
            return await answer("Инструменты · XASS\n\nУстройства, профиль и настройки.", self._tools_kb())
        if head in {"/ai", "/hermes"}:
            return await answer("ИИ · XASS\n\nЗадайте вопрос в приложении или выберите диалог в архиве. "
                                "Перед отправкой вы увидите фрагмент и выберете модель. "
                                "Текст этой команды провайдеру не передан.", {"inline_keyboard": [
                [{"text": "Задать вопрос", "web_app": {"url": URL + "?view=models"}}],
                [{"text": "Выбрать диалог", "web_app": {"url": URL + "?view=archive"}}],
                [{"text": "Назад", "callback_data": "panel:home"}],
            ]})
        if head in {"/link", "/models"}:
            title, hint = (("Обмен", "Откройте раздел на обоих устройствах и сверьте цифры. "
                                     "Не отправляйте код и файл в чат Telegram.") if head == "/link" else
                           ("Модели ИИ", "Выберите локальную модель Ollama или провайдера через Hermes."))
            return await answer(title + " · XASS\n\n" + hint, {"inline_keyboard": [
                [{"text": title, "web_app": {"url": URL + "?view=" + head[1:]}}],
                [{"text": "Назад", "callback_data": "panel:home"}],
            ]})
        if head in {"/help", ".help", "owner:help"}:
            return await answer(
                "Команды бота · XASS\n\nУдаления и правки\n"
                "Если в архиве сообщение есть, а в личке нет, откройте «Уведомления об удалениях». "
                "Там можно проверить привязку, включить карточки и прислать себе тест.\n\n"
                "/settings — карточки и звук\n/diagnostics — проверить доставку\n"
                "/deleted — удалённые · /edited — правки\n/new — пропущенное · /changes — вся история\n\n"
                "/link — обмен между устройствами\n/music — музыка · /pc — компьютер\n"
                "/ai — открыть ИИ · /models — модели", {"inline_keyboard": [
                    [ENTRY], *self._notice_keys(),
                    [{"text": "Все команды", "callback_data": "owner:commands"},
                     {"text": "Назад", "callback_data": "panel:home"}],
                ]})
        if head == "owner:commands" and cb:
            return await answer(dot_commands_help_text(), {"inline_keyboard": [
                [{"text": "К справке", "callback_data": "owner:help"}],
            ]})
        if head in {"/webapp", "/miniapp", "/app"}:
            return await answer("XASS · Центр управления", {"inline_keyboard": [[ENTRY]]})
        if head in {"/music", "/muz", "owner:music"} and (cb or len(text.split()) == 1):
            return await answer("Музыка · XASS\n\nОткройте плеер или отправьте аудиофайл либо ZIP в этот чат.",
                {"inline_keyboard": [[{"text": "🎵 Открыть плеер", "web_app": {"url": URL + "?view=music"}}],
                 [{"text": "Последние треки", "callback_data": "xi:music"},
                  {"text": "Назад", "callback_data": "panel:home"}]]})

        if head in {"/update", "panel:update"} or head.startswith("update:"):
            return await answer("Сервер работает на Synology. Обновления устанавливаются в Container Manager.")
        if head in {"/logs", "/chats", "/chat", "/archive", "/export", "/media", "panel:logs", "panel:export"}:
            return await self.archive_entry(session, head, text, answer)
        if cb:
            return await self._handle_callback(session, cb)
        if head in {"/music", "/muz"}:
            return await self._handle_muz_command(session, config, msg, text)
        if head.startswith("/"):
            return await self._handle_command(session, msg, text)
        if head.startswith(".") and await self._handle_dot_command(session, config, msg, text):
            return
        if await self._maybe_handle_away_bypass_contact(session, config, msg):
            return
        if await self._maybe_handle_profile_avatar_upload(msg):
            return
        if await self._maybe_handle_profile_dialog_input(msg):
            return
        if await self._maybe_handle_projects_upload(msg):
            return
        await self._maybe_handle_projects_dialog_input(msg)

    async def archive_entry(self, session, head, text, answer):
        from app.services.owner_archive import conversations, thread
        owner = self.settings.owner_user_id
        if head == "/chat" and len(text.split()) == 2 and text.split()[1].isdigit() and len(text.split()[1]) <= 16:
            result = await thread(session, owner, int(text.split()[1]), limit=12)
            rows = [("Я" if row["direction"] == "outgoing" else row["chat_title"][:40]) + ": " +
                    (row["text"][:150] or "Вложение") for row in result["messages"]]
            return await answer("\n".join(rows) or "Нет доступных сообщений.")
        if head in {"/export", "panel:export"}:
            return await answer("Экспорт сохранённых изменений: /new → «Все изменения одним отчётом». Полная история — в XASS.",
                {"inline_keyboard": [[{"text": "Мои изменения", "callback_data": "xi:new"}], [ENTRY]]})
        result = await conversations(session, owner)
        rows = [f"{c['title'][:45]} · {c['count']}  /chat {c['chat_id']}" for c in result["chats"][:10]]
        await answer("Личный архив · " + str(result["archive"]["messages"]) + " сообщений\n\n" +
            ("\n".join(rows) or "Нет доступных диалогов."), {"inline_keyboard": [
                [{"text": "Открыть архив", "web_app": {"url": URL + "?view=archive"}}],
                [{"text": "Правки и удаления", "callback_data": "xi:all"},
                 {"text": "Назад", "callback_data": "panel:home"}]]})
