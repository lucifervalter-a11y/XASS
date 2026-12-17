import logging
import secrets
import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot_api import TelegramApiError, TelegramBotClient
from app.config import Settings
from app.models import AgentArchiveTarget, AppConfig, HeartbeatSource, MediaAsset, MessageLog, MessageRevision
from app.services.agent_archive import archive_summary, set_archive_target
from app.services.app_config import (
    DEFAULT_AWAY_MESSAGE,
    add_away_bypass_user_id,
    clear_away_until,
    cycle_save_mode,
    cycle_timeout,
    format_time_range,
    get_or_create_app_config,
    get_away_bypass_user_ids,
    is_chat_muted,
    is_away_mode_active,
    log_admin_action,
    mute_chat,
    parse_time_range,
    remove_away_bypass_user_id,
    set_away_message,
    set_away_bypass_user_ids,
    set_away_mode,
    set_away_for_minutes,
    set_away_schedule,
    set_quiet_hours_window,
    set_notify_chat,
    set_iphone_shortcut_url,
    set_service_base_url,
    toggle_away_mode,
    toggle_quiet_hours,
    unmute_chat,
)
from app.services.agent_pairing import issue_pair_code
from app.services.auth import is_authorized, is_owner
from app.services.access_grants import (
    find_user_by_username,
    get_business_connection,
    get_user_connection_ids,
    grant_user_access,
    has_active_grant,
    is_user_permitted,
    list_all_grants,
    revoke_user_access,
    upsert_business_connection,
)
from app.services.export import export_messages_csv
from app.services.heartbeat import delete_source_by_id, list_sources, rename_source
from app.services.message_logging import handle_update_logging
from app.services.message_logging import mark_single_deleted_message
from app.services.monitoring import collect_server_metrics, collect_systemd_statuses
from app.services.music_card import build_music_card, build_search_links, normalize_track_input
from app.services.music_ingest import IngestError, TelegramMusicIngest, music_attachment
from app.services.panel import (
    format_pc_text,
    dot_commands_help_text,
    format_server_text,
    format_settings_text,
    format_status_text,
    main_panel_keyboard,
    panel_text,
    settings_keyboard,
)
from app.services.profile_editor import (
    ensure_profile_exists,
    load_profile,
    parse_link_input,
    parse_link_rename_input,
    parse_one_based_index,
    parse_stack_replace,
    parse_weather_location_input,
    profile_preview_text,
    rollback_last_profile_version,
    save_profile_with_backup,
    validate_http_url,
)
from app.services.profile_runtime import set_profile_now_playing_source, sync_profile_now_playing_from_heartbeat, sync_profile_weather
from app.services.projects_bot import ProjectsBotService
from app.services.quotes_store import add_quote, delete_quote, load_quotes
from app.services.restart_notice import clear_restart_notice, save_restart_notice
from app.services.weather_card import build_weather_card, build_weather_links
from app.services.hermes import HermesService
from app.services.projects_store import (
    VALID_THEMES,
    load_site_config,
    save_site_config,
    append_audit_log as append_projects_audit_log,
)
from app.services.updater import (
    CommitInfo,
    UpdateStatus,
    get_update_status,
    read_update_log_tail,
    restart_service,
    rollback,
    run_update,
)

logger = logging.getLogger(__name__)

MESSAGE_KEYS = ("message", "business_message")
EDIT_NOTIFICATION_KEYS = ("edited_message", "edited_business_message")
DELETED_NOTIFICATION_KEY = "deleted_business_messages"
ALLOWED_AVATAR_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_AVATAR_FILE_SIZE = 15 * 1024 * 1024
MUTE_NOTICE_COOLDOWN_SEC = 5 * 60
DEFAULT_MUTE_NOTICE_TEXT = "🔇 Вас замутил пользователь, сорри.\n\nСнять мут может только владелец."
MOJIBAKE_CYR_RE = re.compile(r"(?:[\u0420\u0421\u0440\u0441][\u0400-\u04FF]){2,}")
MOJIBAKE_LAT_RE = re.compile(r"(?:[\u00D0\u00D1\u00F0\u00F1].){3,}")
NON_TRACK_STATUS_MARKERS = (
    "сейчас ничего не играет",
    "iphone: нет свежих данных",
    "нет свежих данных",
    "нет данных с пк",
    "нет данных",
    "не в сети",
    "vk: нет данных",
)



THEMES_DATA: dict[str, dict[str, str]] = {
    "cyber": {
        "name": "Cyber OLED",
        "icon": "⚡",
        "accent": "#376dff",
        "desc": "Глубокий OLED-чёрный, неоновый синий и электрический фиолетовый",
    },
    "tokyo": {
        "name": "Tokyo Night",
        "icon": "🌃",
        "accent": "#ff007f",
        "desc": "Полуночный индиго, неоновая маджента и киберпанк-циан",
    },
    "nordic": {
        "name": "Nordic Frost",
        "icon": "❄️",
        "accent": "#38bdf8",
        "desc": "Арктический тёмный сланец, ледяной циан и морозные рамки",
    },
    "matrix": {
        "name": "Matrix Terminal",
        "icon": "📟",
        "accent": "#10b981",
        "desc": "Обсидиановый зелёный, изумрудный фосфор и мятное свечение",
    },
    "sunset": {
        "name": "Sunset Amber",
        "icon": "🌅",
        "accent": "#f59e0b",
        "desc": "Тёмный титан, тёплое янтарное золото и багровый закат",
    },
    "glass": {
        "name": "Liquid Glass",
        "icon": "💎",
        "accent": "#818cf8",
        "desc": "Полупрозрачные стеклянные панели, глубокий блюр и призматические грани",
    },
}

class TelegramUpdateHandler:
    def __init__(self, settings: Settings, bot_client: TelegramBotClient | None, *, actions_after: int | None = None):
        self.settings = settings
        self.bot_client = bot_client
        self.actions_after = actions_after
        self.profile_dialogs: dict[int, dict[str, Any]] = {}
        self.profile_avatar_cursor: dict[int, int] = {}
        self.profile_avatar_upload_context: dict[int, dict[str, Any]] = {}
        self.away_bypass_contact_context: dict[int, dict[str, Any]] = {}
        self.recent_message_cache: dict[tuple[str | None, int, int], dict[str, Any]] = {}
        self.chat_mute_notice_sent_at: dict[int, datetime] = {}
        self.background_tasks: set[asyncio.Task[Any]] = set()
        self.update_jobs: dict[int, asyncio.Task[Any]] = {}
        self.start_shortcut_hint_sent: set[int] = set()
        self.music_ingest: TelegramMusicIngest | None = None
        self.hermes_service: HermesService | None = None
        self.hermes_active_sessions: dict[int, str] = {}
        # Session ids returned by the shared runtime are not an ownership proof.
        # Only sessions created through this owner-only Telegram surface may be
        # selected here; the mapping is intentionally process-local and starts
        # empty after a restart.
        self.hermes_owned_sessions: dict[int, set[str]] = {}
        self.projects_service = ProjectsBotService(
            settings=settings,
            bot_client=bot_client,
            safe_send=self._safe_send,
            safe_edit_or_send=self._safe_edit_or_send,
            path_to_url=self._avatar_path_to_url,
        )

    def _live_action(self, update: dict[str, Any]) -> bool:
        """A restored worker may archive past messages, not replay commands or old inline buttons."""
        if self.actions_after is None:
            return True
        if "callback_query" in update:
            item = (update["callback_query"] or {}).get("message")
        else:
            item = update.get("business_connection") or self._extract_message(update)
        stamp = item.get("date") if isinstance(item, dict) else None
        return type(stamp) is int and stamp > self.actions_after

    async def handle_update(self, session: AsyncSession, update: dict[str, Any]) -> None:
        from app.services.personal_inbox import protected
        if any(isinstance(update.get(k), dict) and protected(update[k]) for k in MESSAGE_KEYS):
            return
        await self._cache_recent_message(update)
        config = await get_or_create_app_config(session, self.settings)

        business_conn = update.get("business_connection")
        if business_conn:
            if self._live_action(update):
                await self._handle_business_connection_update(session, config, business_conn)
            else:
                await self._handle_business_connection_update(session, config, business_conn, silent=True)
            return
        await handle_update_logging(
            session,
            update,
            config=config,
            owner_user_id=self.settings.owner_user_id,
            bot_client=self.bot_client,
        )
        if not self._live_action(update):
            # Keep durable owner uploads and edit notifications during catch-up.
            # A queued caption or button never enters command dispatch.
            incoming = update.get("message")
            if isinstance(incoming, dict):
                await self._maybe_handle_music_upload(session, incoming)
            if update.get("edited_message") or update.get("edited_business_message"):
                await self._notify_edit_events(session, config, update)
            if update.get("deleted_business_messages"):
                await self._notify_deleted_events(session, config, update)
            return
        await self._notify_edit_events(session, config, update)
        await self._notify_deleted_events(session, config, update)

        callback = update.get("callback_query")
        if callback:
            await self._handle_callback(session, callback)
            return

        message = self._extract_message(update)
        if not message:
            return
        if await self._maybe_handle_away_mode(session, config, message):
            return
        if await self._maybe_handle_chat_mute(session, config, message):
            return
        if await self._maybe_handle_away_bypass_contact(session, config, message):
            return
        if await self._maybe_handle_profile_avatar_upload(message):
            return
        if await self._maybe_handle_profile_dialog_input(message):
            return
        if await self._maybe_handle_projects_upload(message):
            return
        if await self._maybe_handle_projects_dialog_input(message):
            return
        if "message" in update and await self._maybe_handle_music_upload(session, message):
            return

        text = (message.get("text") or "").strip()
        if text.startswith("."):
            handled = await self._handle_dot_command(session, config, message, text)
            if handled:
                return
        if text.startswith("/"):
            await self._handle_command(session, message, text)

    async def _maybe_handle_music_upload(self, session: AsyncSession, message: dict[str, Any]) -> bool:
        if not self.bot_client or music_attachment(message, self.settings.owner_user_id) is None:
            return False
        if self.music_ingest is None:
            self.music_ingest = TelegramMusicIngest(
                self.settings, self.bot_client,
                async_sessionmaker(session.bind, expire_on_commit=False), self._safe_send,
            )
            await self.music_ingest.start()
        try:
            return self.music_ingest.enqueue(message)
        except (IngestError, OSError) as exc:
            logger.warning("Could not queue Telegram music (%s)", type(exc).__name__)
            await self._safe_send(self.settings.owner_user_id,
                                  "Не удалось сохранить очередь музыки. Проверьте свободное место на сервере и отправьте файл повторно.")
            return True

    async def start(self) -> None:
        if self.bot_client and self.music_ingest is None:
            from app.db import SessionLocal
            self.music_ingest = TelegramMusicIngest(self.settings, self.bot_client, SessionLocal, self._safe_send)
        if self.music_ingest is not None:
            await self.music_ingest.start()

    async def close(self) -> None:
        if self.music_ingest is not None:
            await self.music_ingest.close()

    async def _handle_dot_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        message: dict[str, Any],
        text: str,
    ) -> bool:
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return False
        if not is_authorized(user_id, self.settings):
            return False

        command = text.split()[0].lower()
        if command in (".hermes", ".ai"):
            if not is_owner(user_id, self.settings):
                return False
            await self._handle_hermes_prompt_command(session, config, chat_id, user_id, text)
            return True
        if command in (".theme", ".themes"):
            await self._handle_theme_command(session, config, chat_id, user_id, text)
            return True
        if command == ".mute":
            if not is_owner(user_id, self.settings):
                return False
            await self._handle_mute_dot_command(session, config, message)
            return True
        if command == ".unmute":
            if not is_owner(user_id, self.settings):
                return False
            await self._handle_unmute_dot_command(session, config, message)
            return True
        if command in (".muz", ".music"):
            await self._handle_muz_command(session, config, message, text)
            return True
        if command == ".weather":
            await self._handle_weather_dot_command(session, config, message, text)
            return True
        if command == ".help":
            chat_id_int = int(chat_id)
            business_connection_id = message.get("business_connection_id")
            await self._safe_send(
                chat_id_int,
                dot_commands_help_text(),
                business_connection_id=business_connection_id,
            )
            await self._maybe_delete_command_message(message)
            return True
        if command == ".vk":
            if not is_owner(user_id, self.settings):
                return False
            await self._handle_vk_command(int(chat_id), config)
            return True
        return False

    async def _handle_mute_dot_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        message: dict[str, Any],
    ) -> None:
        if not self.bot_client:
            return
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None or user_id is None:
            return
        if not is_owner(user_id, self.settings):
            return
        business_connection_id = message.get("business_connection_id")
        chat_id_int = int(chat_id)

        already_muted = is_chat_muted(config, chat_id_int)
        if not already_muted:
            config = await mute_chat(session, config, chat_id_int, int(user_id))

        self.chat_mute_notice_sent_at[chat_id_int] = datetime.now(timezone.utc)
        if already_muted:
            text = "🔇 Чат уже на муте.\n\nСнять мут: команда .unmute (только владелец)."
        else:
            text = "🔇 Помолчим.\n\nВас замутил пользователь, сорри.\nСнять мут: команда .unmute (только владелец)."
        await self._safe_send(chat_id_int, text, business_connection_id=business_connection_id)
        await self._maybe_delete_command_message(message)

    async def _handle_unmute_dot_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        message: dict[str, Any],
    ) -> None:
        if not self.bot_client:
            return
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None or user_id is None:
            return
        if not is_owner(user_id, self.settings):
            return
        business_connection_id = message.get("business_connection_id")
        chat_id_int = int(chat_id)

        was_muted = is_chat_muted(config, chat_id_int)
        if was_muted:
            config = await unmute_chat(session, config, chat_id_int, int(user_id))

        self.chat_mute_notice_sent_at.pop(chat_id_int, None)
        if was_muted:
            text = f"🔊 Говори.\n\nМут снят владельцем (id: {int(user_id)})."
        else:
            text = f"🔊 Мут уже снят.\n\nПроверил владелец (id: {int(user_id)})."
        await self._safe_send(chat_id_int, text, business_connection_id=business_connection_id)
        await self._maybe_delete_command_message(message)

    async def _maybe_handle_chat_mute(
        self,
        session: AsyncSession,
        config: AppConfig,
        message: dict[str, Any],
    ) -> bool:
        if not self.bot_client:
            return False
        chat_id = (message.get("chat") or {}).get("id")
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        if chat_id is None or user_id is None:
            return False
        chat_id_int = int(chat_id)
        if not is_chat_muted(config, chat_id_int):
            return False
        if is_authorized(user_id, self.settings):
            return False
        if from_user.get("is_bot"):
            return False

        now = datetime.now(timezone.utc)
        last = self.chat_mute_notice_sent_at.get(chat_id_int)
        if last is not None:
            delta = (now - last).total_seconds()
            if delta < MUTE_NOTICE_COOLDOWN_SEC:
                return True

        self.chat_mute_notice_sent_at[chat_id_int] = now
        await self._safe_send(
            chat_id_int,
            DEFAULT_MUTE_NOTICE_TEXT,
            business_connection_id=message.get("business_connection_id"),
        )
        return True

    def _muz_keyboard(self, links: dict[str, str], album_url: str | None = None) -> dict[str, Any] | None:
        rows: list[list[dict[str, str]]] = []
        first_row: list[dict[str, str]] = []
        second_row: list[dict[str, str]] = []
        for label in ("VK", "Shazam", "Apple Music"):
            url = links.get(label)
            if url:
                first_row.append({"text": label, "url": url})
        for label in ("Google", "Yandex Music"):
            url = links.get(label)
            if url:
                second_row.append({"text": label, "url": url})
        if first_row:
            rows.append(first_row)
        if second_row:
            rows.append(second_row)
        if not rows:
            return None
        return {"inline_keyboard": rows}

    def _extract_muz_query(self, message: dict[str, Any], text: str) -> tuple[str, bool]:
        # Strip whatever command prefix was used (.muz or .music)
        parts = text.split(None, 1)
        raw = parts[1].strip() if len(parts) > 1 else ""
        if raw:
            return raw, True
        reply = message.get("reply_to_message") or {}
        replied_text = (reply.get("text") or reply.get("caption") or "").strip()
        if replied_text:
            return replied_text, True
        profile = load_profile(Path(self.settings.profile_json_path))
        return str(profile.get("now_listening_text") or "").strip(), False

    def _profile_now_playing_text(self) -> str:
        profile = load_profile(Path(self.settings.profile_json_path))
        return str(profile.get("now_listening_text") or "").strip()

    def _looks_like_mojibake(self, text: str) -> bool:
        raw = (text or "").strip()
        if not raw:
            return False
        if MOJIBAKE_CYR_RE.search(raw) or MOJIBAKE_LAT_RE.search(raw):
            return True
        suspicious_chars = set("\u0420\u0421\u0440\u0441\u00D0\u00D1\u00F0\u00F1")
        suspicious_count = sum(1 for ch in raw if ch in suspicious_chars)
        if suspicious_count >= 6 and suspicious_count >= max(4, len(raw) // 5):
            return True
        return False

    def _is_non_track_status_text(self, text: str) -> bool:
        raw = (text or "").strip()
        if not raw:
            return True
        lowered = raw.lower()
        if any(marker in lowered for marker in NON_TRACK_STATUS_MARKERS):
            return True
        if self._looks_like_mojibake(raw):
            return True
        return False

    def _source_query(self):
        return select(HeartbeatSource)

    async def _device_list(self, session: AsyncSession):
        return await list_sources(session)

    async def _resolve_live_now_playing(
        self,
        session: AsyncSession,
        heartbeat_timeout_minutes: int,
    ) -> str:
        timeout_sec = max(60, int(heartbeat_timeout_minutes) * 60)
        now_playing_ttl_sec = max(timeout_sec * 3, 45 * 60)
        now = datetime.now(timezone.utc)
        sources = list(
            await session.scalars(
                self._source_query()
                .where(HeartbeatSource.source_type == "PC_AGENT")
                .order_by(HeartbeatSource.last_seen_at.desc())
                .limit(10)
            )
        )
        for source in sources:
            payload = source.last_payload if isinstance(source.last_payload, dict) else {}
            last_seen = source.last_seen_at
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            age_sec = max(int((now - last_seen.astimezone(timezone.utc)).total_seconds()), 0)
            if age_sec > timeout_sec:
                continue

            now_playing = str(payload.get("now_playing") or "").strip()
            now_playing_seen = str(payload.get("now_playing_last_seen_at") or "").strip()
            if now_playing:
                stale_now = False
                if now_playing_seen:
                    try:
                        parsed = datetime.fromisoformat(now_playing_seen.replace("Z", "+00:00"))
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=timezone.utc)
                        now_age_sec = max(int((now - parsed.astimezone(timezone.utc)).total_seconds()), 0)
                        stale_now = now_age_sec > now_playing_ttl_sec
                    except ValueError:
                        stale_now = False
                if not stale_now:
                    normalized = normalize_track_input(now_playing)
                    if normalized:
                        return normalized

            activity = payload.get("activity") if isinstance(payload.get("activity"), dict) else {}
            activity_title = str(activity.get("title") or "").strip() if isinstance(activity, dict) else ""
            activity_text = str(activity.get("text") or "").strip() if isinstance(activity, dict) else ""
            active_app = str(payload.get("active_app") or "").strip()
            for candidate_raw in (activity_title, active_app, activity_text):
                normalized = normalize_track_input(candidate_raw)
                if normalized:
                    return normalized
        return ""

    async def _maybe_delete_command_message(self, message: dict[str, Any]) -> None:
        if not self.bot_client:
            return
        chat_id = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")
        business_connection_id = message.get("business_connection_id")
        if chat_id is None or message_id is None:
            return
        try:
            if business_connection_id:
                deleted = await self.bot_client.delete_business_messages(
                    business_connection_id=business_connection_id,
                    message_ids=[int(message_id)],
                )
                if deleted:
                    return
            await self.bot_client.delete_message(int(chat_id), int(message_id))
        except TelegramApiError as first_exc:
            try:
                await self.bot_client.delete_message(int(chat_id), int(message_id))
            except Exception:
                logger.warning("Не удалось удалить команду .muz/.weather: %s", first_exc)
        except Exception:
            logger.warning("Не удалось удалить команду .muz/.weather", exc_info=True)
            

    def _muz_no_track_hint(self) -> str:
        """Return informative hint when .muz can't find an active track."""
        try:
            profile = load_profile(Path(self.settings.profile_json_path))
            source = str(profile.get("now_listening_source") or "pc_agent").strip()
            last_text = str(profile.get("now_listening_text") or "").strip()
            last_updated_raw = str(profile.get("now_listening_updated_at") or "").strip()
            last_updated = ""
            if last_updated_raw:
                try:
                    dt = datetime.fromisoformat(last_updated_raw.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    age_sec = int((datetime.now(timezone.utc) - dt).total_seconds())
                    if age_sec < 60:
                        last_updated = "только что"
                    elif age_sec < 3600:
                        last_updated = f"{age_sec // 60} мин. назад"
                    else:
                        last_updated = f"{age_sec // 3600} ч. назад"
                except Exception:
                    pass
            lines = ["🎵 Активный трек не найден."]
            source_label = {"iphone": "iPhone Shortcut", "vk": "VK", "pc_agent": "ПК агент"}.get(source, source)
            lines.append(f"Источник: {source_label}")
            if last_text and not self._is_non_track_status_text(last_text):
                age_note = f" ({last_updated})" if last_updated else ""
                lines.append(f"Последний трек{age_note}: {last_text}")
            elif last_text:
                age_note = f" ({last_updated})" if last_updated else ""
                lines.append(f"Статус источника{age_note}: {last_text}")
            if source == "iphone":
                lines.append("\nЧтобы обновить — запустите iPhone Shortcut вручную.")
            elif source == "vk":
                lines.append("\nЧтобы обновить — включите музыку ВКонтакте.")
            else:
                lines.append("\nЧтобы указать трек вручную:")
            lines.append(".muz Исполнитель - Название трека")
        except Exception:
            lines = [
                "🎵 Активный трек не найден.",
                "Укажите трек вручную:",
                ".muz Исполнитель - Название трека",
            ]
        return "\n".join(lines)

    async def _handle_muz_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        message: dict[str, Any],
        text: str,
    ) -> None:
        if not self.bot_client:
            return
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return
        business_connection_id = message.get("business_connection_id")

        profile_query_before_sync = self._profile_now_playing_text()
        query, is_explicit = self._extract_muz_query(message, text)
        # .muz iphone  →  show iOS Shortcut setup guide instead of searching
        if is_explicit and query.strip().lower() in ("iphone", "ios", "shortcut", "айфон"):
            iphone_key = self._effective_iphone_hook_key()
            _base = self._guess_public_base_url(config)
            _endpoint = f"{_base or 'https://redvps.site'}/profile/now-playing/external"
            _key_display = iphone_key if iphone_key else "(не задан — выполни /connect_iphone)"
            iphone_guide = "\n".join([
                "📱 Настройка iOS Shortcut для Now Playing",
                "──────────────────────────────────────────",
                "",
                f"Endpoint: POST {_endpoint}",
                f"Header:   X-Api-Key: {_key_display}",
                "",
                "JSON body:",
                '{"text": "Artist - Track Name"}',
                "",
                "Как настроить:",
                "1. Открой приложение Shortcuts на iPhone",
                "2. Создай автоматизацию «Когда открывается приложение Музыка»",
                "3. Добавь действие «Получить текущую песню»",
                "4. Добавь «Получить содержимое URL» (POST):",
                f"   URL: {_endpoint}",
                "   Заголовки: X-Api-Key → твой ключ",
                '   Body (JSON): {"text": "[Artist] - [Title]"}',
                "5. Сохрани автоматизацию",
                "",
                "Источник переключить: /nowsource iphone",
                "Сгенерировать ключ: /connect_iphone",
            ])
            await self._safe_send(int(chat_id), iphone_guide, business_connection_id=business_connection_id)
            return

        if self._is_non_track_status_text(query):
            query = ""
        normalized_query = normalize_track_input(query)
        if not normalized_query and not is_explicit:
            await sync_profile_now_playing_from_heartbeat(session, self.settings, config.heartbeat_timeout_minutes)
            profile_query_after_sync = self._profile_now_playing_text()
            normalized_after_sync = (
                ""
                if self._is_non_track_status_text(profile_query_after_sync)
                else normalize_track_input(profile_query_after_sync)
            )
            normalized_before_sync = (
                ""
                if self._is_non_track_status_text(profile_query_before_sync)
                else normalize_track_input(profile_query_before_sync)
            )
            if normalized_after_sync:
                query = profile_query_after_sync
                normalized_query = normalized_after_sync
            elif normalized_before_sync:
                query = profile_query_before_sync
                normalized_query = normalized_before_sync

        # iPhone source: treat last-known track as current if updated within 3 hours.
        # iPhone Shortcut pushes on track change, so whatever is in profile IS the track.
        if not normalized_query and not is_explicit:
            try:
                _ip = load_profile(Path(self.settings.profile_json_path))
                if str(_ip.get("now_listening_source") or "").strip().lower() == "iphone":
                    _ip_text = str(_ip.get("now_listening_text") or "").strip()
                    _ip_raw = str(_ip.get("now_listening_updated_at") or "").strip()
                    _ip_fresh = False
                    if _ip_raw:
                        try:
                            _ip_dt = datetime.fromisoformat(_ip_raw.replace("Z", "+00:00"))
                            if _ip_dt.tzinfo is None:
                                _ip_dt = _ip_dt.replace(tzinfo=timezone.utc)
                            _ip_fresh = int((datetime.now(timezone.utc) - _ip_dt).total_seconds()) < 3 * 3600
                        except Exception:
                            pass
                    if _ip_fresh and _ip_text and not self._is_non_track_status_text(_ip_text):
                        _ip_norm = normalize_track_input(_ip_text)
                        if _ip_norm:
                            query = _ip_text
                            normalized_query = _ip_norm
            except Exception:
                pass

        if not normalized_query and not is_explicit:
            fallback_query = await self._resolve_live_now_playing(
                session,
                config.heartbeat_timeout_minutes,
            )
            if fallback_query:
                query = fallback_query
                normalized_query = normalize_track_input(fallback_query)
        if not normalized_query:
            await self._safe_send(
                int(chat_id),
                self._muz_no_track_hint(),
                business_connection_id=business_connection_id,
            )
            return

        card = await build_music_card(normalized_query)
        resolved_query = (card.query or normalized_query or "").strip()
        if self._is_non_track_status_text(resolved_query):
            await self._safe_send(
                int(chat_id),
                self._muz_no_track_hint(),
                business_connection_id=business_connection_id,
            )
            await self._maybe_delete_command_message(message)
            return
        links = build_search_links(card)
        keyboard = self._muz_keyboard(links, card.album_url)

        if is_explicit:
            title = query.strip()
        else:
            title = card.title or card.query or normalized_query
        lines = [f"🎵 <b>{escape(title)}</b>"]
        if card.artist and not is_explicit:
            lines.append(f"👤 {escape(card.artist)}")
        elif card.artist and is_explicit:
            found_parts = [item for item in (card.artist, card.title) if item]
            lines.append(f"🔎 Найдено: {escape(' - '.join(found_parts) if found_parts else card.artist)}")
        if card.album:
            lines.append(f"💿 Альбом: {escape(card.album)}")
        lines.append("")
        lines.append(f"🔎 Поиск: <code>{escape(card.query or normalized_query)}</code>")
        caption = "\n".join(lines)

        try:
            if card.artwork_url:
                try:
                    await self.bot_client.send_photo(
                        int(chat_id),
                        card.artwork_url,
                        business_connection_id=business_connection_id,
                        caption=caption[:1024],
                        parse_mode="HTML",
                        reply_markup=keyboard,
                    )
                except Exception:
                    await self._safe_send(
                        int(chat_id),
                        caption,
                        reply_markup=keyboard,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                        business_connection_id=business_connection_id,
                    )
            else:
                await self._safe_send(
                    int(chat_id),
                    caption,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    business_connection_id=business_connection_id,
                )
            await self._maybe_delete_command_message(message)
        except Exception:
            logger.warning("Не удалось отправить карточку .muz", exc_info=True)
            await self._safe_send(
                int(chat_id),
                "Не удалось построить карточку трека. Попробуйте позже.",
                business_connection_id=business_connection_id,
            )

    def _weather_keyboard(self, links: dict[str, str]) -> dict[str, Any] | None:
        rows: list[list[dict[str, str]]] = []
        first_row: list[dict[str, str]] = []
        second_row: list[dict[str, str]] = []
        for label in ("Google", "Яндекс"):
            url = links.get(label)
            if url:
                first_row.append({"text": label, "url": url})
        for label in ("2GIS", "Windy"):
            url = links.get(label)
            if url:
                second_row.append({"text": label, "url": url})
        if first_row:
            rows.append(first_row)
        if second_row:
            rows.append(second_row)
        if not rows:
            return None
        return {"inline_keyboard": rows}

    def _extract_weather_query(self, message: dict[str, Any], text: str) -> str:
        raw = text[len(".weather"):].strip()
        if raw:
            return raw
        reply = message.get("reply_to_message") or {}
        replied_text = (reply.get("text") or reply.get("caption") or "").strip()
        return replied_text

    async def _handle_weather_dot_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        message: dict[str, Any],
        text: str,
    ) -> None:
        if not self.bot_client:
            return
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return

        query = self._extract_weather_query(message, text)
        profile = load_profile(Path(self.settings.profile_json_path))
        card = await build_weather_card(query, profile)
        business_connection_id = message.get("business_connection_id")
        if card is None:
            await self._safe_send(
                int(chat_id),
                "Не удалось получить погоду. Пример:\n.weather Москва\nили просто .weather для сохраненной локации.",
                business_connection_id=business_connection_id,
            )
            return

        links = build_weather_links(card)
        keyboard = self._weather_keyboard(links)
        lines = [
            f"🌤 <b>Погода: {escape(card.location_name)}</b>",
            f"🌡 {escape(card.temperature)} (ощущается как {escape(card.feels_like)})",
            f"☁️ {escape(card.weather_text)}",
            f"💧 Влажность: {escape(card.humidity)}",
            f"💨 Ветер: {escape(card.wind_speed)}",
            f"🕒 Обновлено: {escape(card.updated_time)}",
        ]
        try:
            await self._safe_send(
                int(chat_id),
                "\n".join(lines),
                reply_markup=keyboard,
                parse_mode="HTML",
                disable_web_page_preview=True,
                business_connection_id=business_connection_id,
            )
            await self._maybe_delete_command_message(message)
        except Exception:
            logger.warning("Не удалось отправить карточку .weather", exc_info=True)
            await self._safe_send(
                int(chat_id),
                "Не удалось отправить погоду в чат.",
                business_connection_id=business_connection_id,
            )

    def _extract_message(self, update: dict[str, Any]) -> dict[str, Any] | None:
        for key in MESSAGE_KEYS:
            item = update.get(key)
            if item:
                return item
        return None

    def _extract_media_file_ids(self, message: dict[str, Any]) -> list[dict[str, str]]:
        media: list[dict[str, str]] = []
        photos = message.get("photo") or []
        if isinstance(photos, list) and photos:
            largest = photos[-1]
            if isinstance(largest, dict):
                file_id = (largest.get("file_id") or "").strip()
                if file_id:
                    media.append({"media_type": "photo", "file_id": file_id})

        for key in ("video", "document", "voice", "video_note", "audio", "sticker", "animation"):
            item = message.get(key)
            if not isinstance(item, dict):
                continue
            file_id = (item.get("file_id") or "").strip()
            if file_id:
                media.append({"media_type": key, "file_id": file_id})
        return media

    async def _cache_recent_message(self, update: dict[str, Any]) -> None:
        for key in MESSAGE_KEYS:
            message = update.get(key)
            if not isinstance(message, dict):
                continue
            chat = message.get("chat") or {}
            chat_id = chat.get("id")
            message_id = message.get("message_id")
            try:
                chat_id_int = int(chat_id)
                message_id_int = int(message_id)
            except (TypeError, ValueError):
                continue

            cache_key = (message.get("business_connection_id"), chat_id_int, message_id_int)
            text = (message.get("text") or message.get("caption") or "").strip()
            raw_media = self._extract_media_file_ids(message)
            previous_entry_raw = self.recent_message_cache.get(cache_key)
            previous_entry = previous_entry_raw if isinstance(previous_entry_raw, dict) else {}
            previous_media = previous_entry.get("media_items") or []

            media_items: list[dict[str, str]] = []
            for item in raw_media[:6]:
                media_type = str(item.get("media_type") or "media").strip() or "media"
                file_id = str(item.get("file_id") or "").strip()
                if not file_id:
                    continue
                # Notification metadata stays in memory. Selected PC agents fetch
                # the binary into their own archive; the VPS does not persist it.
                media_items.append({"media_type": media_type, "file_id": file_id, "local_path": ""})

            from_user = message.get("from") or {}
            from_username = str(from_user.get("username") or "").strip()
            if not from_username:
                parts = [str(from_user.get("first_name") or "").strip(), str(from_user.get("last_name") or "").strip()]
                from_username = " ".join(p for p in parts if p)
            chat_title = str(chat.get("title") or chat.get("username") or "").strip()
            self.recent_message_cache[cache_key] = {
                "text": text or str(previous_entry.get("text") or "").strip(),
                "chat_username": (chat.get("username") or str(previous_entry.get("chat_username") or "")).strip(),
                "from_name": from_username or str(previous_entry.get("from_name") or "").strip(),
                "chat_title": chat_title or str(previous_entry.get("chat_title") or "").strip(),
                "media_items": media_items or (previous_media if isinstance(previous_media, list) else []),
                "cached_at": datetime.now(timezone.utc).isoformat(),
            }

            while len(self.recent_message_cache) > 800:
                old_key = next(iter(self.recent_message_cache))
                self.recent_message_cache.pop(old_key, None)

    async def _handle_command(self, session: AsyncSession, message: dict[str, Any], text: str) -> None:
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return
        is_owner_user = is_owner(user_id, self.settings)
        is_admin_user = bool(user_id and user_id in self.settings.admin_user_ids)
        has_grant = await has_active_grant(session, user_id)
        if not (is_authorized(user_id, self.settings) or has_grant):
            await self._safe_send(chat_id, "Доступ запрещен.")
            return

        config = await get_or_create_app_config(session, self.settings)
        command = text.split()[0].split("@")[0].lower()

        if command in {"/logs", "/archive", "/chats", "/chat", "/deleted", "/export", "/media"} and (
            chat_id != user_id or (message.get("chat") or {}).get("type") != "private"
            or message.get("business_connection_id")
        ):
            return

        if has_grant and not is_owner_user and not is_admin_user:
            if command in ("/start", "/help"):
                await self._send_delegated_user_guide(chat_id, user_id or 0)
                return
            if command == "/deleted":
                await self._handle_deleted_history_command(session, chat_id, user_id)
                return
            if command == "/chats":
                await self._handle_chats_command(session, chat_id, user_id)
                return
            if command == "/chat":
                await self._handle_chat_history_command(session, chat_id, text, user_id)
                return
            if command in ("/muz", ".muz", "/music", ".music") and await is_user_permitted(session, user_id, "music", self.settings):
                await self._handle_muz_command(session, config, message, text)
                return
            await self._safe_send(chat_id, "⛔ Эта команда доступна только владельцу бота.")
            return

        if command == "/grant":
            await self._handle_grant_command(session, message, text, chat_id, user_id or 0)
            return
        if command == "/revoke":
            await self._handle_revoke_command(session, message, text, chat_id, user_id or 0)
            return
        if command in ("/access", "/grants", "/users"):
            await self._handle_access_command(session, chat_id, user_id or 0)
            return

        ai_commands = {
            "/ai", "/hermes", "/ai_status", "/hermes_status",
            "/ai_sessions", "/hermes_sessions", "/ai_session", "/ai_sess",
            "/hermes_session", "/hermes_sess", "/ai_new", "/hermes_new",
        }
        if command in ai_commands and not is_owner(user_id, self.settings):
            await self._safe_send(chat_id, "Доступ к XASS AI разрешён только владельцу.")
            return

        if command in ("/ai", "/hermes"):
            await self._handle_hermes_prompt_command(session, config, chat_id, user_id, text)
            return
        if command in ("/ai_status", "/hermes_status"):
            await self._handle_hermes_status_command(session, config, chat_id, user_id)
            return
        if command in ("/ai_sessions", "/hermes_sessions"):
            await self._handle_hermes_sessions_command(session, config, chat_id, user_id)
            return
        if command in ("/ai_session", "/ai_sess", "/hermes_session", "/hermes_sess"):
            await self._handle_hermes_switch_session_command(session, config, chat_id, user_id, text)
            return
        if command in ("/ai_new", "/hermes_new"):
            await self._handle_hermes_new_session_command(session, config, chat_id, user_id)
            return
        if command in ("/theme", "/themes"):
            await self._handle_theme_command(session, config, chat_id, user_id, text)
            return

        if not self.settings.telegram_management_buttons and command == "/help":
            await self._safe_send(chat_id, dot_commands_help_text())
            await self._send_miniapp_entry(chat_id, config)
            return
        if not self.settings.telegram_management_buttons:
            await self._send_miniapp_entry(chat_id, config)
            return

        if command in ("/start", "/panel"):
            keyboard = main_panel_keyboard()
            webapp_url = self._miniapp_url(config)
            if webapp_url:
                keyboard = {
                    "inline_keyboard": [
                        [{"text": "📱 Открыть мини-приложение", "web_app": {"url": webapp_url}}],
                        *keyboard["inline_keyboard"],
                    ]
                }
            await self._safe_send(chat_id, panel_text(), reply_markup=keyboard)
            await self._ensure_start_shortcut(chat_id)
            return
        if command == "/server":
            m = collect_server_metrics(top_processes_limit=self.settings.top_processes_limit)
            s = collect_systemd_statuses(self.settings.monitored_services)
            await self._safe_send(chat_id, format_server_text(m, s))
            return
        if command == "/status":
            await self._safe_send(chat_id, format_status_text(await self._device_list(session), config.heartbeat_timeout_minutes))
            return
        if command == "/pc":
            await self._safe_send(chat_id, format_pc_text(await self._device_list(session), config.heartbeat_timeout_minutes))
            return
        if command == "/agents":
            await self._show_agents_panel(session, config, chat_id, None)
            return
        if command == "/pairpc":
            await self._send_pair_code(session, config, chat_id, user_id)
            return
        if command == "/agentzip":
            await self._send_agent_bundle(session, config, chat_id, user_id)
            return
        if command == "/logs" and is_owner_user:
            await self._safe_send(chat_id, await self._build_logs_text(session))
            return
        if command == "/archive":
            await self._handle_archive_command(session, chat_id, int(user_id or 0), text)
            return
        if command == "/chats":
            await self._handle_chats_command(session, chat_id, user_id)
            return
        if command == "/chat":
            await self._handle_chat_history_command(session, chat_id, text, user_id)
            return
        if command == "/deleted":
            await self._handle_deleted_history_command(session, chat_id, user_id)
            return
        if command == "/export":
            await self._send_export(session, chat_id, user_id)
            return
        if command == "/media":
            await self._handle_media_command(session, chat_id, text)
            return
        if command == "/setnotify":
            await set_notify_chat(session, config, chat_id, user_id)
            await self._safe_send(chat_id, f"Чат уведомлений установлен: {chat_id}")
            return
        if command == "/seturl":
            await self._handle_set_url_command(session, config, chat_id, user_id, text)
            await self._safe_send(chat_id, self._settings_text(await get_or_create_app_config(session, self.settings)), reply_markup=self._settings_kb())
            return
        if command == "/setiphoneshortcut":
            await self._handle_set_iphone_shortcut_command(session, config, chat_id, user_id, text)
            await self._safe_send(chat_id, self._settings_text(await get_or_create_app_config(session, self.settings)), reply_markup=self._settings_kb())
            return
        if command == "/away":
            await self._handle_away_command(session, config, user_id, chat_id, text)
            await self._safe_send(chat_id, self._settings_text(await get_or_create_app_config(session, self.settings)), reply_markup=self._settings_kb())
            return
        if command == "/awayfor":
            await self._handle_away_for_command(session, config, user_id, chat_id, text)
            await self._safe_send(chat_id, self._settings_text(await get_or_create_app_config(session, self.settings)), reply_markup=self._settings_kb())
            return
        if command == "/awaytime":
            await self._handle_away_time_command(session, config, user_id, chat_id, text)
            await self._safe_send(chat_id, self._settings_text(await get_or_create_app_config(session, self.settings)), reply_markup=self._settings_kb())
            return
        if command == "/awayallow":
            await self._handle_away_allow_command(session, config, user_id, chat_id, text)
            await self._safe_send(chat_id, self._settings_text(await get_or_create_app_config(session, self.settings)), reply_markup=self._settings_kb())
            return
        if command == "/quiettime":
            await self._handle_quiet_time_command(session, config, user_id, chat_id, text)
            await self._safe_send(chat_id, self._settings_text(await get_or_create_app_config(session, self.settings)), reply_markup=self._settings_kb())
            return
        if command == "/awaytext":
            await self._handle_away_text_command(session, config, user_id, chat_id, text)
            await self._safe_send(chat_id, self._settings_text(await get_or_create_app_config(session, self.settings)), reply_markup=self._settings_kb())
            return
        if command == "/pcname":
            await self._handle_pcname_command(session, chat_id, user_id, text)
            return
        if command == "/update":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Обновление доступно только владельцу.")
                return
            await self._show_update_panel(chat_id=chat_id, message_id=None)
            return
        if command == "/projects":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Управление проектами доступно только владельцу.")
                return
            await self._show_projects_panel(chat_id=chat_id, message_id=None, page=0)
            return
        if command == "/projects_bg":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Настройка фона доступна только владельцу.")
                return
            await self._show_projects_background_panel(chat_id=chat_id, message_id=None)
            return
        if command == "/profile_panel":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Редактирование профиля доступно только владельцу.")
                return
            await self._show_profile_panel(chat_id)
            return
        if command == "/nowsource":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_now_source_command(session, config, chat_id, text)
            return
        if command == "/iphonehook":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_iphone_hook_command(config, chat_id)
            return
        if command in ("/connect_iphone", "/addiphone"):
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_connect_iphone_command(config, user_id, chat_id)
            return
        if command in ("/iphoneshortcut", "/shortcut_iphone"):
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            if user_id is None:
                return
            await self._send_iphone_shortcut_setup(config, user_id, chat_id)
            return
        if command in ("/connect_vk", "/addvk", "/vksetup"):
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_connect_vk_command(chat_id)
            return
        if command in ("/vkset", "/vk_token"):
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_vk_set_command(session, config, chat_id, user_id, text)
            return
        if command == "/vkclear":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_vk_clear_command(chat_id, user_id)
            return
        if command == "/weatherloc":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_weather_location_command(chat_id, user_id, text)
            return
        if command == "/weatherrefresh":
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_weather_refresh_command(chat_id)
            return
        if command in ("/webapp", "/miniapp", "/app"):
            await self._handle_webapp_command(config, chat_id)
            return
        if command in ("/quote", "/quoteadd"):
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_quote_add_command(chat_id, text)
            return
        if command in ("/quotes", "/quotelist"):
            await self._handle_quotes_list_command(chat_id)
            return
        if command in ("/quotedel", "/quoteremove"):
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
                return
            await self._handle_quote_delete_command(chat_id, text)
            return

        await self._safe_send(chat_id, "Неизвестная команда. Используйте /panel.")

    async def _handle_away_command(self, session: AsyncSession, config: AppConfig, user_id: int, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            await self._safe_send(
                chat_id,
                "Использование:\n"
                "/away on\n"
                "/away off\n"
                "/awayfor <минуты>\n"
                "/awaytime <ЧЧ:ММ-ЧЧ:ММ | off>\n"
                "/awayallow <list|clear|add ID|remove ID>",
            )
            return
        arg = parts[1].strip().lower()
        if arg in ("on", "1", "true", "вкл", "включить"):
            await set_away_mode(session, config, True, user_id)
            return
        if arg in ("off", "0", "false", "выкл", "выключить"):
            await set_away_mode(session, config, False, user_id)
            return
        await self._safe_send(chat_id, "Не понял аргумент. Используйте /away on или /away off.")

    async def _handle_away_for_command(self, session: AsyncSession, config: AppConfig, user_id: int, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            await self._safe_send(chat_id, "Использование:\n/awayfor <минуты>\nПример: /awayfor 90")
            return
        value = parts[1].strip().lower()
        if value in ("off", "stop", "cancel", "0"):
            await clear_away_until(session, config, user_id)
            await self._safe_send(chat_id, "Таймер режима «не в сети» отключен.")
            return
        if not value.isdigit():
            await self._safe_send(chat_id, "Минуты должны быть числом. Пример: /awayfor 120")
            return
        minutes = int(value)
        updated = await set_away_for_minutes(session, config, minutes=minutes, actor_user_id=user_id)
        until_text = updated.away_until_at.isoformat() if updated.away_until_at else "-"
        await self._safe_send(chat_id, f"Режим «не в сети» включен на {minutes} мин.\nДо: {until_text}")

    async def _handle_away_time_command(self, session: AsyncSession, config: AppConfig, user_id: int, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            await self._safe_send(chat_id, "Использование:\n/awaytime <ЧЧ:ММ-ЧЧ:ММ>\n/awaytime off\nПример: /awaytime 22:30-07:45")
            return
        value = parts[1].strip()
        if value.lower() in ("off", "disable", "0"):
            updated = await set_away_schedule(
                session,
                config,
                enabled=False,
                start_minute=config.away_schedule_start_minute,
                end_minute=config.away_schedule_end_minute,
                actor_user_id=user_id,
            )
            await self._safe_send(
                chat_id,
                f"Расписание режима «не в сети» отключено. Было: {format_time_range(updated.away_schedule_start_minute, updated.away_schedule_end_minute)}",
            )
            return
        try:
            start_minute, end_minute = parse_time_range(value)
        except ValueError as exc:
            await self._safe_send(chat_id, f"Ошибка: {exc}")
            return
        updated = await set_away_schedule(
            session,
            config,
            enabled=True,
            start_minute=start_minute,
            end_minute=end_minute,
            actor_user_id=user_id,
        )
        await self._safe_send(
            chat_id,
            f"Расписание режима «не в сети» обновлено: {format_time_range(updated.away_schedule_start_minute, updated.away_schedule_end_minute)}",
        )

    async def _handle_quiet_time_command(self, session: AsyncSession, config: AppConfig, user_id: int, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            await self._safe_send(chat_id, "Использование:\n/quiettime <ЧЧ:ММ-ЧЧ:ММ>\nПример: /quiettime 23:00-08:00")
            return
        value = parts[1].strip()
        try:
            start_minute, end_minute = parse_time_range(value)
        except ValueError as exc:
            await self._safe_send(chat_id, f"Ошибка: {exc}")
            return
        updated = await set_quiet_hours_window(
            session,
            config,
            start_minute=start_minute,
            end_minute=end_minute,
            actor_user_id=user_id,
        )
        await self._safe_send(
            chat_id,
            f"Тихие часы обновлены: {format_time_range(updated.quiet_hours_start_minute, updated.quiet_hours_end_minute)}",
        )

    async def _handle_away_allow_command(self, session: AsyncSession, config: AppConfig, user_id: int, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=2)
        if len(parts) == 1:
            await self._safe_send(chat_id, self._away_allow_list_text(config))
            return

        action = parts[1].strip().lower()
        if action in ("list", "show"):
            await self._safe_send(chat_id, self._away_allow_list_text(config))
            return
        if action in ("clear", "reset"):
            await set_away_bypass_user_ids(session, config, set(), user_id)
            await self._safe_send(chat_id, "Список обхода очищен.")
            return

        if len(parts) < 3:
            await self._safe_send(chat_id, "Использование:\n/awayallow add <user_id>\n/awayallow remove <user_id>")
            return
        raw_id = parts[2].strip()
        if not raw_id.lstrip("-").isdigit():
            await self._safe_send(chat_id, "user_id должен быть числом.")
            return
        target_user_id = int(raw_id)
        if action in ("add", "+"):
            await add_away_bypass_user_id(session, config, target_user_id, user_id)
            await self._safe_send(chat_id, f"Добавлен в список обхода: {target_user_id}")
            return
        if action in ("remove", "del", "delete", "-"):
            await remove_away_bypass_user_id(session, config, target_user_id, user_id)
            await self._safe_send(chat_id, f"Удален из списка обхода: {target_user_id}")
            return
        await self._safe_send(chat_id, "Неизвестная команда. Используйте /awayallow list|add|remove|clear")

    async def _handle_away_text_command(self, session: AsyncSession, config: AppConfig, user_id: int, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) == 1 or not parts[1].strip():
            await self._safe_send(chat_id, "Использование:\n/awaytext <ваш текст>")
            return
        await set_away_message(session, config, parts[1], user_id)

    async def _handle_pcname_command(self, session: AsyncSession, chat_id: int, user_id: int, text: str) -> None:
        parts = text.split(maxsplit=2)
        if len(parts) < 3:
            await self._safe_send(chat_id, "Использование:\n/pcname <текущее_имя> <новое_имя>")
            return
        old_name = parts[1].strip()
        new_name = parts[2].strip()
        if not new_name:
            await self._safe_send(chat_id, "Новое имя не должно быть пустым.")
            return
        source = await rename_source(session, old_name, new_name)
        if source is None:
            await self._safe_send(chat_id, f"Источник '{old_name}' не найден.")
            return
        await log_admin_action(session, user_id, "rename_pc_source", {"from": old_name, "to": new_name})
        await self._safe_send(chat_id, f"Имя ПК обновлено: {old_name} -> {new_name}")

    async def _handle_weather_location_command(self, chat_id: int, user_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await self._safe_send(
                chat_id,
                "Использование:\n"
                "/weatherloc <Название | Широта | Долгота | Timezone>\n\n"
                "Пример:\n"
                "/weatherloc Москва | 55.7558 | 37.6176 | Europe/Moscow",
            )
            return

        try:
            location_name, latitude, longitude, timezone_name = parse_weather_location_input(parts[1])
        except ValueError as exc:
            await self._safe_send(chat_id, f"Ошибка: {exc}")
            return

        profile_path, backups_dir, audit_log_path = self._profile_paths()
        profile = load_profile(profile_path)
        profile["weather_location_name"] = location_name
        profile["weather_latitude"] = latitude
        profile["weather_longitude"] = longitude
        profile["weather_timezone"] = timezone_name
        profile["weather_auto_enabled"] = True

        new_profile, backup_path, changed_fields = save_profile_with_backup(
            profile_path=profile_path,
            backup_dir=backups_dir,
            audit_log_path=audit_log_path,
            actor_user_id=user_id,
            action="profile_set_weather_location_command",
            profile_data=profile,
            payload={
                "location_name": location_name,
                "latitude": latitude,
                "longitude": longitude,
                "timezone": timezone_name,
            },
        )
        await sync_profile_weather(self.settings, force=True)
        refreshed_profile = load_profile(profile_path)

        lines = [
            "Локация погоды обновлена.",
            f"Локация: {location_name}",
            f"Координаты: {latitude}, {longitude}",
            f"Часовой пояс: {timezone_name}",
            f"Авто-погода: {'вкл' if refreshed_profile.get('weather_auto_enabled', True) else 'выкл'}",
            f"Текущая погода: {refreshed_profile.get('weather_text') or 'нет данных'}",
        ]
        if changed_fields:
            lines.append(f"Измененные поля: {', '.join(changed_fields)}")
        if backup_path:
            lines.append(f"Бэкап: {backup_path.name}")
        await self._safe_send(chat_id, "\n".join(lines))

    async def _handle_weather_refresh_command(self, chat_id: int) -> None:
        updated = await sync_profile_weather(self.settings, force=True)
        profile = load_profile(Path(self.settings.profile_json_path))
        weather_text = profile.get("weather_text") or "нет данных"
        if updated:
            await self._safe_send(chat_id, f"Погода обновлена:\n{weather_text}")
            return
        await self._safe_send(chat_id, f"Не удалось обновить погоду. Текущее значение:\n{weather_text}")

    def _normalize_service_base_url(self, raw: str) -> str | None:
        text = (raw or "").strip()
        if not text:
            return None
        if "://" not in text:
            lower = text.lower()
            if lower.startswith("localhost") or lower.startswith("127.") or lower.startswith("10.") or lower.startswith("192.168.") or lower.startswith("172.16."):
                text = f"http://{text}"
            else:
                text = f"https://{text}"
        try:
            parsed = urlsplit(text)
        except Exception:
            return None
        if not parsed.scheme or not parsed.netloc:
            return None
        return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))

    def _normalize_icloud_shortcut_url(self, raw: str) -> str | None:
        text = (raw or "").strip()
        if not text:
            return None
        try:
            parsed = urlsplit(text)
        except Exception:
            return None
        if parsed.scheme != "https":
            return None
        if parsed.netloc.lower() != "www.icloud.com":
            return None
        if not parsed.path.lower().startswith("/shortcuts/"):
            return None
        return urlunsplit(("https", "www.icloud.com", parsed.path, "", ""))

    def _guess_public_base_url(self, config: AppConfig | None = None) -> str | None:
        raw = ""
        if config and config.service_base_url:
            raw = str(config.service_base_url)
        elif self.settings.profile_public_url:
            raw = self.settings.profile_public_url
        return self._normalize_service_base_url(raw)

    def _iphone_shortcut_import_url(self, config: AppConfig | None = None) -> str | None:
        if not config:
            return None
        return self._normalize_icloud_shortcut_url(str(config.iphone_shortcut_url or ""))

    async def _handle_set_url_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int | None,
        text: str,
    ) -> None:
        if not is_owner(user_id, self.settings):
            await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
            return
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            current = self._guess_public_base_url(config) or "-"
            await self._safe_send(
                chat_id,
                (
                    "Использование:\n"
                    "/seturl https://example.com\n"
                    "/seturl https://example.com:8443\n"
                    "/seturl http://127.0.0.1:8001\n"
                    "/seturl off\n\n"
                    f"Текущий URL: {current}"
                ),
            )
            return

        value = parts[1].strip()
        if value.lower() in {"off", "clear", "none", "-"}:
            await set_service_base_url(session, config, None, int(user_id))
            await self._safe_send(chat_id, "URL сервера очищен.")
            return

        normalized = self._normalize_service_base_url(value)
        if not normalized:
            await self._safe_send(chat_id, "Некорректный URL. Пример: https://example.com")
            return

        await set_service_base_url(session, config, normalized, int(user_id))
        await self._safe_send(chat_id, f"URL сервера сохранен: {normalized}")

    async def _handle_set_iphone_shortcut_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int | None,
        text: str,
    ) -> None:
        if not is_owner(user_id, self.settings):
            await self._safe_send(chat_id, "Нет доступа. Команда доступна только владельцу.")
            return

        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            current = self._iphone_shortcut_import_url(config) or "-"
            await self._safe_send(
                chat_id,
                (
                    "Использование:\n"
                    "/setiphoneshortcut https://www.icloud.com/shortcuts/XXXXXXXX\n"
                    "/setiphoneshortcut off\n\n"
                    f"Текущий URL: {current}"
                ),
            )
            return

        value = parts[1].strip()
        if value.lower() in {"off", "clear", "none", "-"}:
            await set_iphone_shortcut_url(session, config, None, int(user_id))
            await self._safe_send(chat_id, "URL iPhone Shortcut очищен.")
            return

        normalized = self._normalize_icloud_shortcut_url(value)
        if not normalized:
            await self._safe_send(chat_id, "Некорректная ссылка. Нужен формат: https://www.icloud.com/shortcuts/...")
            return

        await set_iphone_shortcut_url(session, config, normalized, int(user_id))
        await self._safe_send(chat_id, f"URL iPhone Shortcut сохранен: {normalized}")

    def _profile_iphone_hook_key(self) -> str:
        profile = load_profile(Path(self.settings.profile_json_path))
        return str(profile.get("iphone_hook_key") or "").strip()

    def _effective_iphone_hook_key(self) -> str:
        return self._profile_iphone_hook_key() or (self.settings.iphone_now_playing_api_key or "").strip()

    def _profile_vk_credentials(self) -> tuple[int | None, str]:
        profile = load_profile(Path(self.settings.profile_json_path))
        profile_uid_raw = profile.get("vk_user_id")
        profile_uid: int | None = None
        if isinstance(profile_uid_raw, int):
            profile_uid = profile_uid_raw if profile_uid_raw > 0 else None
        elif isinstance(profile_uid_raw, str) and profile_uid_raw.strip().isdigit():
            parsed = int(profile_uid_raw.strip())
            profile_uid = parsed if parsed > 0 else None
        profile_token = str(profile.get("vk_access_token") or "").strip()
        if profile_uid and profile_token:
            return profile_uid, profile_token
        return self.settings.vk_user_id, (self.settings.vk_access_token or "").strip()

    def _build_vk_oauth_url(self) -> str | None:
        if not self.settings.vk_app_id:
            return None
        app_id = int(self.settings.vk_app_id)
        version = (self.settings.vk_api_version or "5.199").strip() or "5.199"
        return (
            "https://oauth.vk.com/authorize"
            f"?client_id={app_id}"
            "&display=mobile"
            "&redirect_uri=https://oauth.vk.com/blank.html"
            "&scope=status,offline"
            "&response_type=token"
            f"&v={version}"
        )

    async def _ensure_profile_iphone_hook_key(self, user_id: int) -> str:
        existing = self._profile_iphone_hook_key()
        if existing:
            return existing

        profile_path, backups_dir, audit_log_path = self._profile_paths()
        profile = load_profile(profile_path)
        new_key = f"iph_{secrets.token_urlsafe(24)}"
        profile["iphone_hook_key"] = new_key
        save_profile_with_backup(
            profile_path=profile_path,
            backup_dir=backups_dir,
            audit_log_path=audit_log_path,
            actor_user_id=user_id,
            action="profile_set_iphone_hook_key",
            profile_data=profile,
            payload={"source": "connect_iphone_command"},
        )
        return new_key

    async def _handle_iphone_hook_command(self, config: AppConfig, chat_id: int) -> None:
        key = self._effective_iphone_hook_key()
        base_url = self._guess_public_base_url(config)
        endpoint = f"{base_url}/profile/now-playing/external" if base_url else "(сначала задайте URL через /seturl)"

        lines = [
            "iPhone hook для now playing",
            "---------------------------",
            f"Endpoint: {endpoint}",
            f"X-Api-Key: {key if key else '(не задан)'}",
            "",
            "JSON body пример:",
            '{"text":"Artist - Title","source":"iphone"}',
            "",
            "Команда переключения источника:",
            "/nowsource iphone",
        ]
        if not key:
            lines.append("Сначала выполните /connect_iphone — бот создаст ключ автоматически.")
        await self._safe_send(chat_id, "\n".join(lines))

    async def _handle_connect_iphone_command(self, config: AppConfig, user_id: int, chat_id: int) -> None:
        key = await self._ensure_profile_iphone_hook_key(user_id)
        set_profile_now_playing_source(self.settings, "iphone")
        base_url = self._guess_public_base_url(config)
        endpoint = f"{base_url}/profile/now-playing/external" if base_url else ""
        cmd = ""
        if endpoint:
            cmd = (
                f'curl -X POST "{endpoint}" '
                f'-H "X-Api-Key: {key}" '
                '-H "Content-Type: application/json" '
                '-d "{\\"text\\":\\"Artist - Title\\",\\"source\\":\\"iphone\\"}"'
            )
        lines = [
            "Подключение iPhone готово.",
            "",
            "1) Источник уже переключен на iPhone.",
            "",
            "2) Endpoint:",
            endpoint or "(не задан)",
            "",
            "3) Ключ:",
            key,
            "",
            "4) Быстрая проверка командой:",
            cmd or "(сначала задайте URL через /seturl)",
            "",
            "5) Для iOS Shortcuts: нажмите кнопку «🧭 Галерея Shortcuts» ниже или команду /iphoneshortcut.",
        ]
        await self._safe_send(
            chat_id,
            "\n".join(lines),
            reply_markup=self._iphone_shortcut_setup_keyboard("iphone", self._iphone_shortcut_import_url(config)),
        )

    async def _send_iphone_shortcut_setup(self, config: AppConfig, user_id: int, chat_id: int) -> None:
        key = await self._ensure_profile_iphone_hook_key(user_id)
        set_profile_now_playing_source(self.settings, "iphone")

        base_url = self._guess_public_base_url(config)
        if not base_url:
            await self._safe_send(
                chat_id,
                "Сначала задайте URL сервера: /seturl https://your-domain.tld\n"
                "После этого повторите команду /iphoneshortcut.",
            )
            return

        endpoint = f"{base_url}/profile/now-playing/external"
        shortcut_name = "Serverredus Now Playing"
        run_shortcut_url = f"shortcuts://run-shortcut?name={quote(shortcut_name)}"
        import_url = self._iphone_shortcut_import_url(config)

        lines = [
            "Готовая заготовка для iPhone Shortcuts",
            "--------------------------------------",
            f"Название команды: {shortcut_name}",
            f"Endpoint: {endpoint}",
            f"X-Api-Key: {key}",
            "",
            "Как собрать команду (1-2 минуты):",
            "1) Откройте приложение Shortcuts (или кнопку «🧭 Галерея Shortcuts»).",
            "2) Создайте новую команду и добавьте действие «Получить текущую песню».",
            "3) Добавьте «Получить содержимое URL»:",
            f"   URL: {endpoint}",
            "   Метод: POST",
            "   Заголовки:",
            f"   - X-Api-Key: {key}",
            "   - Content-Type: application/json",
            "   JSON body (проще):",
            '   {"source":"iphone","artist":"[Artist]","title":"[Title]"}',
            "   или один полем text:",
            '   {"source":"iphone","text":"[Artist] - [Title]"}',
            "4) В Automation выберите запуск по «Музыка открыта» или «Началось воспроизведение».",
            "",
            "После создания можно запускать вручную по ссылке:",
            run_shortcut_url,
        ]
        if import_url:
            lines.extend(["", "Готовый импорт вашей команды:", import_url])
        else:
            lines.extend(["", "Если у вас есть iCloud-ссылка на готовую команду, задайте её:", "/setiphoneshortcut https://www.icloud.com/shortcuts/..."])
        await self._safe_send(
            chat_id,
            "\n".join(lines),
            reply_markup=self._iphone_shortcut_setup_keyboard("iphone", import_url),
        )

    async def _handle_connect_vk_command(self, chat_id: int) -> None:
        oauth_url = self._build_vk_oauth_url()
        current_uid, current_token = self._profile_vk_credentials()
        lines = [
            "Подключение VK для now listening",
            "--------------------------------",
            "Безопасный вариант: только OAuth token.",
            "Логин/пароль/коды подтверждения через бота не используются.",
            "",
            f"Текущее состояние: user_id={current_uid or '-'}, token={'задан' if current_token else 'не задан'}",
            "",
            "Команда сохранения токена:",
            "/vkset <vk_user_id> <vk_access_token>",
            "Команда очистки:",
            "/vkclear",
            "Источник:",
            "/nowsource vk",
        ]
        if oauth_url:
            lines.extend(["", "OAuth URL (получить access_token):", oauth_url])
        else:
            lines.extend(
                [
                    "",
                    "Для автополучения ссылки OAuth задайте VK_APP_ID в .env.",
                ]
            )
        await self._safe_send(chat_id, "\n".join(lines), reply_markup=self._now_source_switch_keyboard("vk"))

    async def _handle_vk_command(self, chat_id: int, config: AppConfig | None = None) -> None:
        """Dot-command .vk — show VK status and OAuth login button."""
        from urllib.parse import quote as _quote, urlsplit as _urlsplit

        current_uid, current_token = self._profile_vk_credentials()
        has_token = bool(current_token)
        current_source = self._current_now_source()

        # Build OAuth URL pointing at vk-auth.php on the configured public host.
        oauth_url: str | None = None
        if self.settings.vk_app_id:
            app_id = int(self.settings.vk_app_id)
            version = (self.settings.vk_api_version or "5.199").strip() or "5.199"
            secret = (self.settings.setup_api_key or "").strip()
            base = self._guess_public_base_url(config) or "https://redvps.site"
            split = _urlsplit(base)
            host = f"{split.scheme}://{split.netloc}" if split.scheme and split.netloc else "https://redvps.site"
            redirect_uri = f"{host}/vk-auth.php?secret={_quote(secret, safe='')}&chat_id={int(chat_id)}"
            oauth_url = (
                "https://oauth.vk.com/authorize"
                f"?client_id={app_id}"
                "&display=mobile"
                f"&redirect_uri={_quote(redirect_uri, safe='')}"
                "&scope=status,offline"
                "&response_type=token"
                f"&v={version}"
            )

        status_line = (
            f"user_id={current_uid}" if current_uid else "не подключён"
        ) + (", токен задан" if has_token else "")

        lines = [
            "ВКонтакте — now listening",
            "─────────────────────────",
            f"Статус: {status_line}",
            f"Источник: {self._display_now_source(current_source)}",
        ]

        # Last connected
        try:
            _p = load_profile(Path(self.settings.profile_json_path))
            _conn_at = str(_p.get("vk_connected_at") or "").strip()
            if _conn_at:
                lines.append(f"Подключено: {_conn_at[:19].replace('T', ' ')} UTC")
        except Exception:
            pass

        if not self.settings.vk_app_id:
            lines.extend(["", "Задайте VK_APP_ID в .env для кнопки OAuth."])

        keyboard_rows: list[list[dict[str, str]]] = []
        if oauth_url:
            keyboard_rows.append([{"text": "🔗 Войти через ВКонтакте", "url": oauth_url}])
        keyboard_rows.append([{"text": "📊 Переключить источник на VK", "callback_data": "agents:nowsource:set:vk"}])

        await self._safe_send(
            chat_id,
            "\n".join(lines),
            reply_markup={"inline_keyboard": keyboard_rows},
        )

    async def _handle_vk_set_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int,
        text: str,
    ) -> None:
        parts = text.split(maxsplit=2)
        if len(parts) < 3:
            await self._safe_send(chat_id, "Использование:\n/vkset <vk_user_id> <vk_access_token>")
            return
        vk_user_id_text = parts[1].strip()
        vk_token = parts[2].strip()
        if not vk_user_id_text.isdigit():
            await self._safe_send(chat_id, "vk_user_id должен быть числом.")
            return
        if len(vk_token) < 20:
            await self._safe_send(chat_id, "Слишком короткий token. Проверьте значение.")
            return

        vk_user_id = int(vk_user_id_text)
        profile_path, backups_dir, audit_log_path = self._profile_paths()
        profile = load_profile(profile_path)
        profile["vk_user_id"] = vk_user_id
        profile["vk_access_token"] = vk_token
        profile["vk_connected_at"] = datetime.now(timezone.utc).isoformat()

        _, backup_path, changed = save_profile_with_backup(
            profile_path=profile_path,
            backup_dir=backups_dir,
            audit_log_path=audit_log_path,
            actor_user_id=user_id,
            action="profile_set_vk_credentials",
            profile_data=profile,
            payload={"vk_user_id": vk_user_id, "token_len": len(vk_token)},
        )

        set_profile_now_playing_source(self.settings, "vk")
        await sync_profile_now_playing_from_heartbeat(session, self.settings, config.heartbeat_timeout_minutes)
        updated_profile = load_profile(profile_path)
        lines = [
            "VK подключен.",
            f"vk_user_id: {vk_user_id}",
            f"Сейчас в профиле: {updated_profile.get('now_listening_text') or 'нет данных'}",
            "Источник now listening переключен на VK.",
        ]
        if changed:
            lines.append(f"Измененные поля: {', '.join(changed)}")
        if backup_path:
            lines.append(f"Бэкап: {backup_path.name}")
        lines.extend(["", "Далее включите источник: /nowsource vk"])
        await self._safe_send(chat_id, "\n".join(lines))

    async def _handle_vk_clear_command(self, chat_id: int, user_id: int) -> None:
        profile_path, backups_dir, audit_log_path = self._profile_paths()
        profile = load_profile(profile_path)
        profile["vk_user_id"] = ""
        profile["vk_access_token"] = ""
        profile["vk_connected_at"] = ""
        _, backup_path, changed = save_profile_with_backup(
            profile_path=profile_path,
            backup_dir=backups_dir,
            audit_log_path=audit_log_path,
            actor_user_id=user_id,
            action="profile_clear_vk_credentials",
            profile_data=profile,
            payload={},
        )
        lines = ["VK-данные очищены."]
        if changed:
            lines.append(f"Измененные поля: {', '.join(changed)}")
        if backup_path:
            lines.append(f"Бэкап: {backup_path.name}")
        await self._safe_send(chat_id, "\n".join(lines))

    def _miniapp_url(self, config: AppConfig | None = None) -> str | None:
        from urllib.parse import urlsplit as _urlsplit

        base = self._guess_public_base_url(config)
        if not base:
            return None
        split = _urlsplit(base)
        if not (split.scheme and split.netloc):
            return None
        return f"{split.scheme}://{split.netloc}/miniapp.php"

    def _settings_kb(self) -> dict:
        return settings_keyboard()

    def _settings_text(self, config: AppConfig) -> str:
        return format_settings_text(config)

    def _main_kb(self, config: "AppConfig | None") -> dict:
        """Main panel keyboard always including Mini App WebApp button when URL is known."""
        kb = main_panel_keyboard()
        url = self._miniapp_url(config)
        if url:
            return {
                "inline_keyboard": [
                    [{"text": "📱 XASS", "web_app": {"url": url}}],
                    *kb["inline_keyboard"],
                ]
            }
        return kb

    async def _handle_webapp_command(self, config: AppConfig, chat_id: int) -> None:
        url = self._miniapp_url(config)
        if not url:
            await self._safe_send(
                chat_id,
                "Сначала задайте URL сервера: /seturl https://your-domain.tld\n"
                "После этого команда /webapp откроет мини-приложение.",
            )
            return
        await self._safe_send(
            chat_id,
            (
                "📱 XASS — мини-приложение\n"
                "──────────────────────\n"
                "Управляйте всем прямо из Telegram: статус, музыка, сервер,\n"
                "настройки, логи, цитаты и вход через ВКонтакте.\n\n"
                "Для iPhone откройте внутри XASS: Инструменты →\n"
                "iPhone и веб-приложение. Укажите HTTPS-адрес и создайте\n"
                "одноразовую ссылку для Safari — /setdomain для входа не нужен."
            ),
            reply_markup={
                "inline_keyboard": [
                    [{"text": "📱 Открыть XASS", "web_app": {"url": url}}],
                ]
            },
        )

    async def _handle_quote_add_command(self, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await self._safe_send(
                chat_id,
                "Использование:\n/quote <текст цитаты>\n\n"
                "Цитаты показываются на сайте в случайном порядке при каждом заходе.\n"
                "Список: /quotes",
            )
            return
        entry = add_quote(Path(self.settings.quotes_json_path), parts[1])
        if entry is None:
            await self._safe_send(chat_id, "Пустая цитата.")
            return
        quotes = load_quotes(Path(self.settings.quotes_json_path))
        await self._safe_send(
            chat_id,
            f"✅ Цитата добавлена (#{entry['id']}). Всего цитат: {len(quotes)}.",
        )

    async def _handle_quotes_list_command(self, chat_id: int) -> None:
        quotes = load_quotes(Path(self.settings.quotes_json_path))
        if not quotes:
            await self._safe_send(chat_id, "Цитат пока нет. Добавьте: /quote <текст>")
            return
        lines = ["Цитаты", "──────"]
        for index, item in enumerate(quotes, start=1):
            text_val = str(item.get("text") or "")
            preview = text_val if len(text_val) <= 80 else text_val[:77] + "…"
            lines.append(f"{index}. [{item.get('id')}] {preview}")
        lines.extend(["", "Удалить: /quotedel <id>", "Добавить: /quote <текст>"])
        await self._safe_send(chat_id, "\n".join(lines))

    async def _handle_quote_delete_command(self, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await self._safe_send(chat_id, "Использование:\n/quotedel <id>\n\nID можно посмотреть в /quotes")
            return
        removed = delete_quote(Path(self.settings.quotes_json_path), parts[1].strip())
        if not removed:
            await self._safe_send(chat_id, "Цитата с таким ID не найдена. Список: /quotes")
            return
        quotes = load_quotes(Path(self.settings.quotes_json_path))
        await self._safe_send(chat_id, f"🗑 Цитата удалена. Осталось: {len(quotes)}.")

    async def _handle_now_source_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        text: str,
    ) -> None:
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            current_source = self._current_now_source()
            await self._safe_send(
                chat_id,
                self._build_now_source_text(current_source),
                reply_markup=self._now_source_switch_keyboard(current_source),
            )
            return

        target = self._normalize_now_source(parts[1].strip())
        if not target:
            await self._safe_send(chat_id, "Неверный источник. Используйте: pc, iphone или vk.")
            return

        await self._set_now_source(
            session=session,
            config=config,
            chat_id=chat_id,
            target=target,
            message_id=None,
            from_agents_panel=False,
        )

    def _normalize_now_source(self, raw: str) -> str | None:
        source_aliases = {
            "pc": "pc_agent",
            "pc_agent": "pc_agent",
            "iphone": "iphone",
            "ios": "iphone",
            "vk": "vk",
            "vkontakte": "vk",
        }
        return source_aliases.get((raw or "").strip().lower())

    def _current_now_source(self) -> str:
        profile = load_profile(Path(self.settings.profile_json_path))
        return str(profile.get("now_listening_source") or self.settings.now_playing_source_default or "pc_agent").strip().lower()

    def _display_now_source(self, value: str) -> str:
        mapping = {"pc_agent": "PC", "iphone": "iPhone", "vk": "VK", "xass_music": "XASS Music"}
        return mapping.get(value, value or "pc_agent")

    def _now_source_switch_keyboard(self, current_source: str) -> dict[str, Any]:
        def _button(label: str, target: str) -> dict[str, str]:
            prefix = "✅ " if current_source == target else ""
            return {"text": f"{prefix}{label}", "callback_data": f"agents:nowsource:set:{target}"}

        return {
            "inline_keyboard": [
                [
                    _button("ПК", "pc_agent"),
                    _button("iPhone", "iphone"),
                    _button("VK", "vk"),
                ],
            ]
        }

    def _iphone_shortcut_setup_keyboard(self, current_source: str, import_url: str | None = None) -> dict[str, Any]:
        source_rows = self._now_source_switch_keyboard(current_source).get("inline_keyboard", [])
        import_rows: list[list[dict[str, str]]] = []
        if import_url:
            import_rows.append([{"text": "📥 Импортировать Shortcut", "url": import_url}])
        return {
            "inline_keyboard": [
                *import_rows,
                [{"text": "🧭 Галерея Shortcuts", "url": "https://www.icloud.com/shortcuts/"}],
                *source_rows,
            ]
        }

    def _build_now_source_text(self, current_source: str) -> str:
        return (
            "Источник now listening\n"
            f"Текущий: {self._display_now_source(current_source)}\n\n"
            "Выберите источник кнопкой ниже или командой:\n"
            "/nowsource pc\n"
            "/nowsource iphone\n"
            "/nowsource vk\n\n"
            "Подсказка для iPhone webhook: /iphonehook"
        )

    async def _set_now_source(
        self,
        *,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        target: str,
        message_id: int | None,
        from_agents_panel: bool,
    ) -> None:
        changed, normalized = set_profile_now_playing_source(self.settings, target)
        await sync_profile_now_playing_from_heartbeat(session, self.settings, config.heartbeat_timeout_minutes)

        lines = [
            "Источник now listening обновлён.",
            f"Новый источник: {normalized}",
            "Текущее значение пересинхронизировано.",
        ]
        if normalized == "iphone" and not self._effective_iphone_hook_key():
            lines.append("Внимание: ключ iPhone hook не задан. Выполните /connect_iphone.")
        if normalized == "vk":
            vk_uid, vk_token = self._profile_vk_credentials()
            if not vk_uid or not vk_token:
                lines.append("Внимание: VK не подключен. Выполните /connect_vk или /vkset <id> <token>.")
        if not changed:
            lines.append("Источник уже был выбран ранее.")

        text = "\n".join(lines)
        if from_agents_panel:
            sources = await self._device_list(session)
            await self._safe_edit_or_send(
                chat_id,
                message_id,
                f"{text}\n\n{self._agents_panel_text(sources, config.heartbeat_timeout_minutes)}",
                self._agents_panel_keyboard(sources),
            )
            return

        await self._safe_send(chat_id, text, reply_markup=self._now_source_switch_keyboard(normalized))

    def _agents_panel_keyboard(self, sources: list[HeartbeatSource]) -> dict[str, Any]:
        current_source = self._current_now_source()
        rows: list[list[dict[str, str]]] = [
            [
                {"text": "🔑 Код подключения", "callback_data": "agents:pair:create"},
                {"text": "➕ Как добавить", "callback_data": "agents:add_help"},
            ],
            [
                {"text": "📦 Скачать ZIP для ПК", "callback_data": "agents:bundle:send"},
            ],
            [
                {"text": "🍎 Подключить iPhone", "callback_data": "agents:connect:iphone"},
                {"text": "🟦 Подключить VK", "callback_data": "agents:connect:vk"},
            ],
            [
                {"text": "🧩 Установить Shortcut", "callback_data": "agents:iphone:shortcut"},
            ],
            [
                {
                    "text": f"{'✅ ' if current_source == 'pc_agent' else ''}ПК",
                    "callback_data": "agents:nowsource:set:pc_agent",
                },
                {
                    "text": f"{'✅ ' if current_source == 'iphone' else ''}iPhone",
                    "callback_data": "agents:nowsource:set:iphone",
                },
                {
                    "text": f"{'✅ ' if current_source == 'vk' else ''}VK",
                    "callback_data": "agents:nowsource:set:vk",
                },
            ],
            [
                {"text": "🔄 Обновить", "callback_data": "panel:agents"},
            ],
        ]
        for source in sources[:8]:
            title = source.source_name
            if len(title) > 22:
                title = f"{title[:19]}..."
            rows.append([{"text": f"🗑 Удалить: {title}", "callback_data": f"agents:delete:{source.id}"}])
        rows.append([{"text": "⬅️ Назад", "callback_data": "panel:home"}])
        return {"inline_keyboard": rows}

    def _agents_panel_text(self, sources: list[HeartbeatSource], timeout_minutes: int) -> str:
        current_source = self._current_now_source()
        if not sources:
            return (
                "Управление агентами\n"
                "-------------------\n"
                "Агенты пока не подключены.\n\n"
                "Как добавить:\n"
                "1) Нажмите «🔑 Код подключения».\n"
                "2) На ПК запустите run_agent.bat и введите URL сервера + код.\n"
                "3) После первого heartbeat агент появится в списке автоматически.\n\n"
                f"Источник музыки сейчас: {self._display_now_source(current_source)}."
            )

        now = datetime.now(timezone.utc)
        online_count = sum(1 for item in sources if item.is_online)
        lines = [
            "Управление агентами",
            "-------------------",
            f"Всего: {len(sources)} | В сети: {online_count} | Не в сети: {len(sources) - online_count}",
            f"Таймаут offline: {timeout_minutes} мин.",
            f"Источник музыки: {self._display_now_source(current_source)}",
            "",
            "Список:",
        ]
        for idx, source in enumerate(sources, start=1):
            last_seen = source.last_seen_at
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            age_sec = max(int((now - last_seen.astimezone(timezone.utc)).total_seconds()), 0)
            status = "🟢 в сети" if source.is_online else "🔴 не в сети"
            lines.append(f"{idx}. {source.source_name} [{source.source_type}] — {status}, {age_sec} сек. назад")
        lines.extend(
            [
                "",
                "Удаление: кнопки ниже.",
                "Добавление: кнопки «🔑 Код подключения» и «➕ Как добавить».",
                "Архив для ПК: кнопка «📦 Скачать ZIP для ПК».",
                "Подключение iPhone/VK: кнопки «🍎 Подключить iPhone», «🧩 Установить Shortcut» и «🟦 Подключить VK».",
                "Переключение музыки: кнопки «ПК / iPhone / VK» или команда /nowsource <pc|iphone|vk>.",
            ]
        )
        return "\n".join(lines)

    async def _show_agents_panel(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int | None,
        message_id: int | None,
    ) -> None:
        if chat_id is None:
            return
        sources = await self._device_list(session)
        text = self._agents_panel_text(sources, config.heartbeat_timeout_minutes)
        await self._safe_edit_or_send(chat_id, message_id, text, self._agents_panel_keyboard(sources))

    async def _send_pair_code(self, session: AsyncSession, config: AppConfig, chat_id: int, user_id: int | None) -> None:
        if not is_owner(user_id, self.settings):
            await self._safe_send(chat_id, "Нет доступа. Выдача кода доступна только владельцу.")
            return

        result = await issue_pair_code(
            session,
            actor_user_id=user_id,
            ttl_minutes=self.settings.agent_pair_code_ttl_minutes,
            code_length=self.settings.agent_pair_code_length,
        )
        await log_admin_action(
            session,
            int(user_id),
            "issue_pair_code",
            {"ttl_minutes": result.ttl_minutes, "expires_at": result.expires_at.isoformat()},
        )
        expires_at_utc = result.expires_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        server_url = self._agent_server_url_hint(config)
        text = (
            "Код подключения создан.\n"
            f"Код: {result.code}\n"
            f"Действует: {result.ttl_minutes} мин. (до {expires_at_utc})\n\n"
            "На ПК:\n"
            "1) Запустите run_agent.bat\n"
            "2) Введите URL сервера и этот код\n\n"
            "Либо запуск с параметрами:\n"
            f"run_agent.bat --server-url {server_url} --pair-code {result.code}"
        )
        await self._safe_send(chat_id, text)

    def _agent_server_url_hint(self, config: AppConfig | None = None) -> str:
        base = self._guess_public_base_url(config)
        if base:
            return base
        return "http://127.0.0.1:8001"

    def _build_pc_agent_archive(self, *, pair_code: str, server_url_hint: str) -> Path:
        source_dir = (Path(__file__).resolve().parent.parent / "pc_client").resolve()
        if not source_dir.exists() or not source_dir.is_dir():
            raise FileNotFoundError("pc_client directory not found")

        export_dir = Path(self.settings.export_root)
        export_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        archive_path = export_dir / f"pc_agent_bundle_{stamp}.zip"

        with ZipFile(archive_path, mode="w", compression=ZIP_DEFLATED) as archive:
            for item in source_dir.rglob("*"):
                if not item.is_file():
                    continue
                if "__pycache__" in item.parts:
                    continue
                if item.suffix.lower() in {".pyc", ".pyo"}:
                    continue
                arcname = (Path("pc_client") / item.relative_to(source_dir)).as_posix()
                archive.write(item, arcname=arcname)

            quickstart = (
                "Serverredus PC Agent Quick Start\n"
                "===============================\n\n"
                "1) Распакуйте архив в любую папку.\n"
                "2) Запустите run_agent.bat.\n"
                "3) Если нужен запуск одной командой:\n\n"
                f"run_agent.bat --server-url {server_url_hint} --pair-code {pair_code}\n\n"
                "4) (Опционально) Для автозапуска запустите install_autostart.bat.\n"
            )
            archive.writestr("pc_client/START_HERE.txt", quickstart)

        return archive_path

    async def _send_agent_bundle(self, session: AsyncSession, config: AppConfig, chat_id: int, user_id: int | None) -> None:
        if not is_owner(user_id, self.settings):
            await self._safe_send(chat_id, "Нет доступа. Выдача архива доступна только владельцу.")
            return
        if not self.bot_client:
            await self._safe_send(chat_id, "BOT_TOKEN не настроен.")
            return

        result = await issue_pair_code(
            session,
            actor_user_id=user_id,
            ttl_minutes=self.settings.agent_pair_code_ttl_minutes,
            code_length=self.settings.agent_pair_code_length,
        )
        server_url_hint = self._agent_server_url_hint(config)
        try:
            archive_path = self._build_pc_agent_archive(pair_code=result.code, server_url_hint=server_url_hint)
        except Exception as exc:
            logger.exception("Не удалось собрать ZIP агента")
            await self._safe_send(chat_id, f"Не удалось собрать архив агента: {exc}")
            return

        await log_admin_action(
            session,
            int(user_id),
            "send_pc_agent_bundle",
            {
                "archive_path": str(archive_path),
                "pair_code_ttl_minutes": result.ttl_minutes,
                "pair_code_expires_at": result.expires_at.isoformat(),
            },
        )

        expires_at_utc = result.expires_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        caption = (
            "Архив ПК-агента готов.\n"
            f"Код привязки: {result.code}\n"
            f"Действует до: {expires_at_utc}\n\n"
            "После распаковки:\n"
            f"run_agent.bat --server-url {server_url_hint} --pair-code {result.code}"
        )
        await self.bot_client.send_document(chat_id, archive_path, caption=caption)

    def _away_allow_list_text(self, config: AppConfig) -> str:
        user_ids = sorted(get_away_bypass_user_ids(config))
        if not user_ids:
            return (
                "Список обхода режима «не в сети» пуст.\n"
                "Добавить:\n"
                "• через кнопку «Кому можно писать» в /panel -> Настройки\n"
                "• или командой /awayallow add <user_id>"
            )
        lines = [
            "Список обхода режима «не в сети»:",
            *(f"{idx}. {uid}" for idx, uid in enumerate(user_ids, start=1)),
            "",
            f"Всего: {len(user_ids)}",
        ]
        return "\n".join(lines)

    def _away_bypass_inline_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "➕ Добавить контактом", "callback_data": "settings:away_bypass:add"},
                    {"text": "➖ Удалить контактом", "callback_data": "settings:away_bypass:remove"},
                ],
                [
                    {"text": "📄 Показать список", "callback_data": "settings:away_bypass:list"},
                    {"text": "🧹 Очистить", "callback_data": "settings:away_bypass:clear"},
                ],
                [
                    {"text": "⬅️ К настройкам", "callback_data": "panel:settings"},
                ],
            ]
        }

    def _contact_request_keyboard(self) -> dict[str, Any]:
        return {
            "keyboard": [
                [{"text": "📱 Отправить контакт", "request_contact": True}],
                [{"text": "Отмена"}],
            ],
            "resize_keyboard": True,
            "one_time_keyboard": True,
        }

    def _start_shortcut_keyboard(self) -> dict[str, Any]:
        return {
            "keyboard": [
                [{"text": "/start 🏠"}],
            ],
            "resize_keyboard": True,
            "is_persistent": True,
        }

    def _remove_reply_keyboard(self) -> dict[str, Any]:
        return {"remove_keyboard": True}

    async def _send_miniapp_entry(self, chat_id: int, config: AppConfig) -> None:
        url = self._miniapp_url(config)
        text = "Управление XASS перенесено в мини-приложение. Бот продолжает сохранять сообщения и уведомлять об изменениях и удалениях."
        if url:
            text += "\n\nОткрыть XASS: " + url
        else:
            text += "\n\nОткройте miniapp.php на вашем сайте."
        await self._safe_send(chat_id, text, reply_markup=self._remove_reply_keyboard())

    async def _ensure_start_shortcut(self, chat_id: int) -> None:
        if chat_id in self.start_shortcut_hint_sent:
            return
        self.start_shortcut_hint_sent.add(chat_id)
        await self._safe_send(
            chat_id,
            "Быстрый доступ включен: кнопка «/start 🏠» закреплена снизу.",
            reply_markup=self._start_shortcut_keyboard(),
            disable_notification=True,
        )

    def _set_away_contact_context(self, user_id: int, chat_id: int, mode: str) -> None:
        self.away_bypass_contact_context[user_id] = {
            "chat_id": chat_id,
            "mode": mode,
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=10),
        }

    def _clear_away_contact_context(self, user_id: int) -> None:
        self.away_bypass_contact_context.pop(user_id, None)

    async def _maybe_handle_away_bypass_contact(self, session: AsyncSession, config: AppConfig, message: dict[str, Any]) -> bool:
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        if user_id is None:
            return False
        context = self.away_bypass_contact_context.get(user_id)
        if not isinstance(context, dict):
            return False

        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None or context.get("chat_id") != chat_id:
            return False

        expires_at = context.get("expires_at")
        if isinstance(expires_at, datetime):
            expires = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expires.astimezone(timezone.utc):
                self._clear_away_contact_context(user_id)
                await self._safe_send(chat_id, "Время ожидания контакта истекло.", reply_markup=self._remove_reply_keyboard())
                return True

        text = (message.get("text") or "").strip().lower()
        if text in ("отмена", "/cancel", "cancel"):
            self._clear_away_contact_context(user_id)
            await self._safe_send(chat_id, "Операция отменена.", reply_markup=self._remove_reply_keyboard())
            return True

        contact = message.get("contact") or {}
        if not isinstance(contact, dict) or not contact:
            await self._safe_send(chat_id, "Отправьте контакт кнопкой ниже или нажмите «Отмена».")
            return True

        target_user_id = contact.get("user_id")
        if target_user_id is None:
            await self._safe_send(chat_id, "У контакта нет Telegram user_id. Нужен контакт Telegram-пользователя.")
            return True

        mode = str(context.get("mode") or "add")
        if mode == "add":
            await add_away_bypass_user_id(session, config, int(target_user_id), user_id)
            result_text = f"Добавлен в обход режима «не в сети»: {target_user_id}"
        else:
            await remove_away_bypass_user_id(session, config, int(target_user_id), user_id)
            result_text = f"Удален из обхода режима «не в сети»: {target_user_id}"

        self._clear_away_contact_context(user_id)
        updated_config = await get_or_create_app_config(session, self.settings)
        await self._safe_send(
            chat_id,
            f"{result_text}\n\n{self._away_allow_list_text(updated_config)}",
            reply_markup=self._remove_reply_keyboard(),
        )
        return True

    async def _handle_callback(self, session: AsyncSession, callback: dict[str, Any]) -> None:
        data = (callback.get("data") or "").strip()
        callback_id = callback.get("id")
        user_id = (callback.get("from") or {}).get("id")
        msg = callback.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        message_id = msg.get("message_id")

        if callback_id and self.bot_client:
            await self._answer_callback_safe(callback_id)
        if not is_authorized(user_id, self.settings):
            if chat_id is not None:
                await self._safe_send(chat_id, "Доступ запрещен.")
            return

        config = await get_or_create_app_config(session, self.settings)

        if (data.startswith("hermes:") or data == "panel:hermes") and not is_owner(user_id, self.settings):
            await self._safe_edit_or_send(
                chat_id,
                message_id,
                "Доступ к XASS AI разрешён только владельцу.",
            )
            return

        if data.startswith(("hermes:", "theme:")) or data in ("panel:hermes", "panel:themes"):
            await self._handle_hermes_or_theme_callback(session, config, callback, data, chat_id, message_id, user_id)
            return

        if not self.settings.telegram_management_buttons:
            if chat_id is not None:
                await self._safe_edit_or_send(chat_id, message_id, "Управление перенесено в мини-приложение XASS.", {"inline_keyboard": []})
                await self._send_miniapp_entry(chat_id, config)
            return

        if data.startswith(("hermes:", "theme:")) or data in ("panel:hermes", "panel:themes"):
            await self._handle_hermes_or_theme_callback(session, config, callback, data, chat_id, message_id, user_id)
            return
        if data in ("panel", "panel:home"):
            await self._safe_edit_or_send(chat_id, message_id, panel_text(), self._main_kb(config))
            return
        if data == "panel:status":
            await self._safe_edit_or_send(chat_id, message_id, format_status_text(await self._device_list(session), config.heartbeat_timeout_minutes), self._main_kb(config))
            return
        if data == "panel:server":
            m = collect_server_metrics(top_processes_limit=self.settings.top_processes_limit)
            s = collect_systemd_statuses(self.settings.monitored_services)
            await self._safe_edit_or_send(chat_id, message_id, format_server_text(m, s), self._main_kb(config))
            return
        if data == "panel:pc":
            await self._safe_edit_or_send(chat_id, message_id, format_pc_text(await self._device_list(session), config.heartbeat_timeout_minutes), self._main_kb(config))
            return
        if data == "panel:agents":
            await self._show_agents_panel(session, config, chat_id, message_id)
            return
        if data == "panel:access":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Доступ разрешён только владельцу.", self._main_kb(config))
                return
            await self._handle_access_command(session, chat_id, user_id or 0)
            return
        if data.startswith("grant:revoke:"):
            if not is_owner(user_id, self.settings):
                return
            target_uid = int(data.split(":")[2])
            await revoke_user_access(session, target_uid)
            await self._handle_access_command(session, chat_id, user_id or 0)
            return
        if data == "panel:logs" and chat_id == user_id and is_owner(user_id, self.settings):
            await self._safe_edit_or_send(chat_id, message_id, await self._build_logs_text(session), self._main_kb(config))
            return
        if data == "panel:update":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Обновление доступно только владельцу.", self._main_kb(config))
                return
            await self._show_update_panel(chat_id=chat_id, message_id=message_id)
            return
        if data == "agents:pair:create":
            if chat_id is None:
                return
            await self._send_pair_code(session, config, chat_id, user_id)
            await self._show_agents_panel(session, config, chat_id, message_id)
            return
        if data == "agents:bundle:send":
            if chat_id is None:
                return
            await self._send_agent_bundle(session, config, chat_id, user_id)
            await self._show_agents_panel(session, config, chat_id, message_id)
            return
        if data == "agents:connect:iphone":
            if chat_id is None:
                return
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Подключение iPhone доступно только владельцу.", self._agents_panel_keyboard(await self._device_list(session)))
                return
            if user_id is None:
                return
            await self._handle_connect_iphone_command(config, user_id, chat_id)
            await self._show_agents_panel(session, config, chat_id, message_id)
            return
        if data == "agents:iphone:shortcut":
            if chat_id is None:
                return
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Установка Shortcut доступна только владельцу.", self._agents_panel_keyboard(await self._device_list(session)))
                return
            if user_id is None:
                return
            await self._send_iphone_shortcut_setup(config, user_id, chat_id)
            await self._show_agents_panel(session, config, chat_id, message_id)
            return
        if data == "agents:connect:vk":
            if chat_id is None:
                return
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Подключение VK доступно только владельцу.", self._agents_panel_keyboard(await self._device_list(session)))
                return
            await self._handle_connect_vk_command(chat_id)
            await self._show_agents_panel(session, config, chat_id, message_id)
            return
        if data.startswith("agents:nowsource:set:"):
            if chat_id is None:
                return
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(
                    chat_id,
                    message_id,
                    "Нет доступа. Переключение источника доступно только владельцу.",
                    self._agents_panel_keyboard(await self._device_list(session)),
                )
                return
            raw_target = data.split(":", maxsplit=3)[3]
            target = self._normalize_now_source(raw_target)
            if not target:
                await self._safe_edit_or_send(chat_id, message_id, "Некорректный источник.", self._agents_panel_keyboard(await self._device_list(session)))
                return
            await self._set_now_source(
                session=session,
                config=config,
                chat_id=chat_id,
                target=target,
                message_id=message_id,
                from_agents_panel=True,
            )
            return
        if data == "agents:add_help":
            server_url_hint = self._agent_server_url_hint(config)
            text = (
                "Добавление агента\n"
                "-----------------\n"
                "Новый агент добавляется автоматически после первого heartbeat.\n\n"
                "Рекомендуемый способ (без общего AGENT_API_KEY):\n"
                "1) Нажмите «🔑 Код подключения» в разделе агентов.\n"
                "2) На ПК запустите run_agent.bat.\n"
                "3) Введите URL сервера и код привязки.\n\n"
                "Быстро:\n"
                "1) На машине с агентом откройте проект.\n"
                "2) Запустите install.sh и выберите режим agent.\n"
                "3) Укажите URL сервера и AGENT_API_KEY.\n\n"
                "Или вручную:\n"
                f"python agent/agent.py --server-url {server_url_hint} --api-key <AGENT_API_KEY> "
                "--source-name my-pc --source-type PC_AGENT --interval-sec 30\n\n"
                "Проще: нажмите «📦 Скачать ZIP для ПК» и запустите run_agent.bat из архива."
            )
            await self._safe_edit_or_send(chat_id, message_id, text, self._agents_panel_keyboard(await self._device_list(session)))
            return
        if data.startswith("agents:delete:"):
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Удаление агентов доступно только владельцу.", self._main_kb(config))
                return
            source_id_text = data.split(":", maxsplit=2)[2]
            try:
                source_id = int(source_id_text)
            except ValueError:
                await self._safe_edit_or_send(chat_id, message_id, "Некорректный ID агента.", self._agents_panel_keyboard(await self._device_list(session)))
                return
            deleted = await delete_source_by_id(session, source_id)
            if deleted is None:
                await self._safe_edit_or_send(chat_id, message_id, "Агент не найден или уже удален.", self._agents_panel_keyboard(await self._device_list(session)))
                return
            await log_admin_action(
                session,
                user_id,
                "delete_agent_source",
                {"source_id": source_id, "source_name": deleted.source_name, "source_type": deleted.source_type},
            )
            updated_sources = await self._device_list(session)
            text = (
                f"Агент удален: {deleted.source_name}\n\n"
                f"{self._agents_panel_text(updated_sources, config.heartbeat_timeout_minutes)}"
            )
            await self._safe_edit_or_send(chat_id, message_id, text, self._agents_panel_keyboard(updated_sources))
            return
        if data == "panel:profile":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Раздел профиля доступен только владельцу.", self._main_kb(config))
                return
            await self._show_profile_panel(chat_id, message_id)
            return
        if data == "panel:projects":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Раздел проектов доступен только владельцу.", self._main_kb(config))
                return
            await self._show_projects_panel(chat_id=chat_id, message_id=message_id, page=0)
            return
        if data == "panel:settings":
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data.startswith("profile:"):
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(
                    chat_id,
                    message_id,
                    "Нет доступа. Редактирование профиля доступно только владельцу.",
                    self._main_kb(config),
                )
                return
            await self._handle_profile_callback(chat_id, message_id, user_id, data)
            return
        if data.startswith("projects:"):
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(
                    chat_id,
                    message_id,
                    "Нет доступа. Управление проектами доступно только владельцу.",
                    self._main_kb(config),
                )
                return
            await self._handle_projects_callback(chat_id=chat_id, message_id=message_id, user_id=user_id, data=data)
            return
        if data == "panel:export":
            if chat_id is not None:
                await self._send_export(session, chat_id, user_id)
            return
        if data == "update:refresh":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Обновление доступно только владельцу.", self._main_kb(config))
                return
            await self._show_update_panel(chat_id=chat_id, message_id=message_id)
            return
        if data == "update:changes":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Обновление доступно только владельцу.", self._main_kb(config))
                return
            if chat_id is None:
                return
            await self._send_update_changes(chat_id=chat_id, message_id=message_id)
            return
        if data == "update:run":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Обновление доступно только владельцу.", self._main_kb(config))
                return
            await self._run_update_flow(chat_id=chat_id, message_id=message_id)
            return
        if data == "update:rollback:ask":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Откат доступен только владельцу.", self._main_kb(config))
                return
            await self._safe_edit_or_send(chat_id, message_id, "Откатить проект к предыдущему известному commit?", self._update_rollback_confirm_keyboard())
            return
        if data == "update:rollback:run":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Откат доступен только владельцу.", self._main_kb(config))
                return
            await self._run_rollback_flow(chat_id=chat_id, message_id=message_id)
            return
        if data == "update:rollback:cancel":
            if not is_owner(user_id, self.settings):
                await self._safe_edit_or_send(chat_id, message_id, "Нет доступа. Откат доступен только владельцу.", self._main_kb(config))
                return
            await self._show_update_panel(chat_id=chat_id, message_id=message_id)
            return
        if data == "settings:save_mode":
            config = await cycle_save_mode(session, config, user_id)
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:timeout":
            config = await cycle_timeout(session, config, user_id)
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:quiet":
            config = await toggle_quiet_hours(session, config, user_id)
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:quiet_time":
            text = (
                "Настройка тихих часов\n"
                "Формат: /quiettime ЧЧ:ММ-ЧЧ:ММ\n"
                "Пример: /quiettime 23:00-08:00\n\n"
                f"Текущее значение: {format_time_range(config.quiet_hours_start_minute, config.quiet_hours_end_minute)}"
            )
            keyboard = {
                "inline_keyboard": [
                    [
                        {"text": "🌙 23:00-08:00", "callback_data": "settings:quiet_time:set:23:00-08:00"},
                        {"text": "🌙 00:00-07:00", "callback_data": "settings:quiet_time:set:00:00-07:00"},
                    ],
                    [{"text": "⬅️ К настройкам", "callback_data": "panel:settings"}],
                ]
            }
            await self._safe_edit_or_send(chat_id, message_id, text, keyboard)
            return
        if data.startswith("settings:quiet_time:set:"):
            value = data.split(":", maxsplit=3)[3]
            try:
                start_minute, end_minute = parse_time_range(value)
            except ValueError as exc:
                await self._safe_edit_or_send(chat_id, message_id, f"Ошибка: {exc}", self._settings_kb())
                return
            config = await set_quiet_hours_window(
                session,
                config,
                start_minute=start_minute,
                end_minute=end_minute,
                actor_user_id=user_id,
            )
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:away_toggle":
            config = await toggle_away_mode(session, config, user_id)
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:away_for":
            text = (
                "Режим «не в сети» на время\n"
                "Выберите длительность ниже или команда:\n"
                "/awayfor <минуты>\n\n"
                f"Текущий таймер до: {config.away_until_at.isoformat() if config.away_until_at else '-'}"
            )
            keyboard = {
                "inline_keyboard": [
                    [
                        {"text": "30 мин", "callback_data": "settings:away_for:set:30"},
                        {"text": "60 мин", "callback_data": "settings:away_for:set:60"},
                    ],
                    [
                        {"text": "120 мин", "callback_data": "settings:away_for:set:120"},
                        {"text": "8 часов", "callback_data": "settings:away_for:set:480"},
                    ],
                    [
                        {"text": "Выключить таймер", "callback_data": "settings:away_for:off"},
                    ],
                    [{"text": "⬅️ К настройкам", "callback_data": "panel:settings"}],
                ]
            }
            await self._safe_edit_or_send(chat_id, message_id, text, keyboard)
            return
        if data.startswith("settings:away_for:set:"):
            minutes_text = data.split(":", maxsplit=3)[3]
            if not minutes_text.isdigit():
                await self._safe_edit_or_send(chat_id, message_id, "Ошибка: минуты должны быть числом.", self._settings_kb())
                return
            config = await set_away_for_minutes(session, config, minutes=int(minutes_text), actor_user_id=user_id)
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:away_for:off":
            config = await clear_away_until(session, config, user_id)
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:away_schedule":
            text = (
                "Расписание режима «не в сети»\n"
                "Формат: /awaytime ЧЧ:ММ-ЧЧ:ММ\n"
                "Отключить: /awaytime off\n\n"
                f"Текущее: {'вкл' if config.away_schedule_enabled else 'выкл'} "
                f"({format_time_range(config.away_schedule_start_minute, config.away_schedule_end_minute)})"
            )
            keyboard = {
                "inline_keyboard": [
                    [
                        {"text": "🌘 22:00-08:00", "callback_data": "settings:away_schedule:set:22:00-08:00"},
                        {"text": "🌘 00:00-07:00", "callback_data": "settings:away_schedule:set:00:00-07:00"},
                    ],
                    [{"text": "Отключить расписание", "callback_data": "settings:away_schedule:off"}],
                    [{"text": "⬅️ К настройкам", "callback_data": "panel:settings"}],
                ]
            }
            await self._safe_edit_or_send(chat_id, message_id, text, keyboard)
            return
        if data.startswith("settings:away_schedule:set:"):
            value = data.split(":", maxsplit=3)[3]
            try:
                start_minute, end_minute = parse_time_range(value)
            except ValueError as exc:
                await self._safe_edit_or_send(chat_id, message_id, f"Ошибка: {exc}", self._settings_kb())
                return
            config = await set_away_schedule(
                session,
                config,
                enabled=True,
                start_minute=start_minute,
                end_minute=end_minute,
                actor_user_id=user_id,
            )
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:away_schedule:off":
            config = await set_away_schedule(
                session,
                config,
                enabled=False,
                start_minute=config.away_schedule_start_minute,
                end_minute=config.away_schedule_end_minute,
                actor_user_id=user_id,
            )
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:away_bypass":
            text = self._away_allow_list_text(config)
            await self._safe_edit_or_send(chat_id, message_id, text, self._away_bypass_inline_keyboard())
            return
        if data == "settings:away_bypass:list":
            config = await get_or_create_app_config(session, self.settings)
            text = self._away_allow_list_text(config)
            await self._safe_edit_or_send(chat_id, message_id, text, self._away_bypass_inline_keyboard())
            return
        if data == "settings:away_bypass:clear":
            await set_away_bypass_user_ids(session, config, set(), user_id)
            config = await get_or_create_app_config(session, self.settings)
            await self._safe_edit_or_send(chat_id, message_id, self._away_allow_list_text(config), self._away_bypass_inline_keyboard())
            return
        if data == "settings:away_bypass:add":
            if chat_id is None:
                return
            self._set_away_contact_context(user_id, chat_id, "add")
            await self._safe_send(
                chat_id,
                "Отправьте контакт пользователя, которому можно писать в режиме «не в сети».",
                reply_markup=self._contact_request_keyboard(),
            )
            return
        if data == "settings:away_bypass:remove":
            if chat_id is None:
                return
            self._set_away_contact_context(user_id, chat_id, "remove")
            await self._safe_send(
                chat_id,
                "Отправьте контакт пользователя, которого нужно убрать из списка обхода.",
                reply_markup=self._contact_request_keyboard(),
            )
            return
        if data == "settings:away_help":
            text = (
                "Настройка автоответа:\n"
                "/awaytext <ваш текст>\n\n"
                "Полезные команды:\n"
                "/away on | /away off\n"
                "/awayfor 90\n"
                "/awaytime 22:00-08:00\n"
                "/awayallow list"
            )
            await self._safe_edit_or_send(chat_id, message_id, text, self._settings_kb())
            return
        if data == "settings:set_notify_chat" and chat_id is not None:
            config = await set_notify_chat(session, config, chat_id, user_id)
            await self._safe_edit_or_send(chat_id, message_id, self._settings_text(config), self._settings_kb())
            return
        if data == "settings:set_url":
            current_url = self._guess_public_base_url(config) or "-"
            text = (
                "URL сервера для авто-команд\n"
                "---------------------------\n"
                "Бот будет подставлять этот URL в команды для ПК/iPhone/VK.\n\n"
                "Установить:\n"
                "/seturl https://example.com\n"
                "или\n"
                "/seturl http://1.2.3.4:8001\n\n"
                "Очистить:\n"
                "/seturl off\n\n"
                f"Текущий URL: {current_url}"
            )
            await self._safe_edit_or_send(chat_id, message_id, text, self._settings_kb())
            return
        if data == "settings:set_iphone_shortcut_url":
            current_url = self._iphone_shortcut_import_url(config) or "-"
            text = (
                "URL готового iPhone Shortcut\n"
                "---------------------------\n"
                "Бот будет добавлять кнопку «📥 Импортировать Shortcut».\n\n"
                "Установить:\n"
                "/setiphoneshortcut https://www.icloud.com/shortcuts/XXXXXXXX\n\n"
                "Очистить:\n"
                "/setiphoneshortcut off\n\n"
                f"Текущий URL: {current_url}"
            )
            await self._safe_edit_or_send(chat_id, message_id, text, self._settings_kb())
            return

    async def _show_projects_panel(self, *, chat_id: int | None, message_id: int | None, page: int = 0) -> None:
        await self.projects_service.show_panel(chat_id=chat_id, message_id=message_id, page=page)

    async def _show_projects_background_panel(self, *, chat_id: int | None, message_id: int | None) -> None:
        await self.projects_service.show_bg(chat_id=chat_id, message_id=message_id)

    async def _handle_projects_callback(
        self,
        *,
        chat_id: int | None,
        message_id: int | None,
        user_id: int,
        data: str,
    ) -> None:
        await self.projects_service.handle_callback(chat_id=chat_id, message_id=message_id, user_id=user_id, data=data)

    async def _maybe_handle_projects_dialog_input(self, message: dict[str, Any]) -> bool:
        user_id = (message.get("from") or {}).get("id")
        return await self.projects_service.maybe_handle_dialog_input(message, user_id=user_id)

    async def _maybe_handle_projects_upload(self, message: dict[str, Any]) -> bool:
        user_id = (message.get("from") or {}).get("id")
        return await self.projects_service.maybe_handle_upload(message, user_id=user_id)

    def _format_commit_datetime(self, raw_iso: str) -> str:
        text = (raw_iso or "").strip()
        if not text:
            return "-"
        try:
            value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def _format_commit_brief(self, item: CommitInfo | None) -> str:
        if item is None:
            return "-"
        stamp = self._format_commit_datetime(item.date_iso)
        subject = (item.subject or "").strip()
        return f"{item.short_hash} ({stamp}) {subject}"

    def _update_panel_keyboard(self, status: UpdateStatus) -> dict[str, Any]:
        updates_label = "🚀 Обновить сейчас" if status.has_updates else "✅ Обновлений нет"
        updates_callback = "update:run" if status.has_updates else "update:refresh"
        rows: list[list[dict[str, str]]] = [
            [{"text": "🔄 Обновить статус", "callback_data": "update:refresh"}],
            [
                {"text": "📋 Показать изменения", "callback_data": "update:changes"},
                {"text": updates_label, "callback_data": updates_callback},
            ],
            [{"text": "↩️ Откатиться", "callback_data": "update:rollback:ask"}],
            [{"text": "⬅️ Назад", "callback_data": "panel:home"}],
        ]
        return {"inline_keyboard": rows}

    def _update_rollback_confirm_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "✅ Подтвердить откат", "callback_data": "update:rollback:run"},
                    {"text": "✖️ Отмена", "callback_data": "update:rollback:cancel"},
                ],
            ]
        }

    def _update_changes_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [{"text": "⬅️ К обновлению", "callback_data": "update:refresh"}],
            ]
        }

    def _format_update_status_text(self, status: UpdateStatus) -> str:
        lines = [
            "🆕 Обновление проекта",
            "------------------",
            f"🌿 Ветка: {status.branch}",
            f"📌 Текущая версия: {self._format_commit_brief(status.current)}",
        ]
        if status.remote:
            lines.append(f"☁️ Последняя в origin: {self._format_commit_brief(status.remote)}")
        else:
            lines.append("☁️ Последняя в origin: -")

        if status.current is None or status.remote is None:
            lines.append("⚠️ Статус: не удалось определить обновления.")
        elif status.has_updates:
            lines.append("🚀 Статус: доступно обновление.")
        else:
            lines.append("✅ Статус: обновлений нет.")

        if status.commits:
            lines.extend(["", "Коротко по изменениям:"])
            for item in status.commits[:5]:
                lines.append(f"- {item.short_hash} {item.subject}")

        if status.release:
            release_name = (status.release.get("name") or status.release.get("tag") or "").strip()
            if release_name:
                lines.extend(["", f"Release: {release_name}"])

        if status.errors:
            lines.extend(["", "Ошибки при проверке:"])
            lines.extend(f"- {err}" for err in status.errors)
            if any(".git" in err for err in status.errors):
                lines.extend(
                    [
                        "",
                        "Подсказка: папка сервера развернута без .git.",
                        "Для автообновления через бот нужен запуск из git-клона (git pull).",
                    ]
                )
        return "\n".join(lines)

    def _chunk_text(self, text: str, limit: int = 3500) -> list[str]:
        clean = text.strip()
        if not clean:
            return []
        if len(clean) <= limit:
            return [clean]
        chunks: list[str] = []
        current = ""
        for line in clean.splitlines():
            candidate = f"{current}\n{line}".strip() if current else line
            if len(candidate) <= limit:
                current = candidate
                continue
            if current:
                chunks.append(current)
            if len(line) <= limit:
                current = line
            else:
                start = 0
                while start < len(line):
                    part = line[start : start + limit]
                    if len(part) == limit:
                        chunks.append(part)
                    else:
                        current = part
                    start += limit
                if len(line) % limit == 0:
                    current = ""
        if current:
            chunks.append(current)
        return chunks

    def _schedule_background_task(self, task: asyncio.Task[Any]) -> None:
        self.background_tasks.add(task)
        task.add_done_callback(lambda t: self.background_tasks.discard(t))

    def _schedule_update_job(self, chat_id: int, task: asyncio.Task[Any]) -> None:
        self.update_jobs[chat_id] = task
        self.background_tasks.add(task)

        def _on_done(done: asyncio.Task[Any]) -> None:
            self.background_tasks.discard(done)
            if self.update_jobs.get(chat_id) is done:
                self.update_jobs.pop(chat_id, None)
            try:
                done.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Update background task failed")

        task.add_done_callback(_on_done)

    def _has_running_update_job(self, chat_id: int) -> bool:
        task = self.update_jobs.get(chat_id)
        return bool(task and not task.done())

    def _update_progress_stage(self, percent: int) -> str:
        if percent < 30:
            return "🔎 Проверяю репозиторий и доступные коммиты..."
        if percent < 60:
            return "📥 Загружаю изменения..."
        if percent < 85:
            return "📦 Применяю обновление..."
        return "🧾 Формирую итог и готовлю перезапуск..."

    def _format_update_progress_text(self, percent: int) -> str:
        bounded = max(0, min(99, int(percent)))
        filled = max(0, min(10, bounded // 10))
        bar = ("█" * filled) + ("░" * (10 - filled))
        stage = self._update_progress_stage(bounded)
        return "\n".join(
            [
                "🛠️ Обновление запущено",
                "",
                f"[{bar}] {bounded}%",
                stage,
            ]
        )

    async def _update_progress_pulse(self, *, chat_id: int, message_id: int | None, stop_event: asyncio.Event) -> None:
        percent = 12
        while not stop_event.is_set():
            await self._safe_edit_or_send(
                chat_id,
                message_id,
                self._format_update_progress_text(percent),
                None,
            )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=2.4)
                break
            except asyncio.TimeoutError:
                percent = min(93, percent + 6)

    async def _restart_service_after_delay(self, *, chat_id: int, reason: str, delay_sec: float = 0.5) -> None:
        await asyncio.sleep(max(0.2, delay_sec))
        # Save pending notice before restart attempt; after reboot/startup the app will send success.
        save_restart_notice(self.settings, chat_id=chat_id, reason=reason)
        try:
            await asyncio.to_thread(restart_service, self.settings)
            # Do not send success here: process can be terminated immediately by systemctl restart.
            # Success confirmation is sent on next startup from app.main lifespan.
        except Exception as exc:
            if self._should_fallback_to_self_restart(exc):
                await self._safe_send(
                    chat_id,
                    "⚠️ Нет прав на systemctl restart. Перезапускаю процесс через systemd (Restart=always)...",
                )
                await asyncio.sleep(1.0)
                os._exit(0)
            clear_restart_notice(self.settings)
            await self._safe_send(chat_id, f"❌ Не удалось перезапустить сервис: {exc}")

    def _should_fallback_to_self_restart(self, exc: Exception) -> bool:
        mode = (self.settings.service_restart_mode or "systemd").strip().lower()
        if mode != "systemd":
            return False
        text = str(exc or "").lower()
        auth_markers = (
            "interactive authentication required",
            "authentication is required",
            "permission denied",
            "access denied",
        )
        if not any(marker in text for marker in auth_markers):
            return False
        # Safe fallback only when running as a systemd service.
        return bool(os.environ.get("INVOCATION_ID")) or os.getppid() == 1

    async def _show_update_panel(self, *, chat_id: int | None, message_id: int | None) -> None:
        if chat_id is None:
            return
        status = await asyncio.to_thread(get_update_status, self.settings)
        text = self._format_update_status_text(status)
        await self._safe_edit_or_send(chat_id, message_id, text, self._update_panel_keyboard(status))

    async def _send_update_changes(self, *, chat_id: int, message_id: int | None = None) -> None:
        status = await asyncio.to_thread(get_update_status, self.settings)
        lines = [
            "Изменения перед обновлением",
            "---------------------------",
            f"Ветка: {status.branch}",
            "",
        ]
        unresolved_git = (status.current is None or status.remote is None) and bool(status.errors)
        if status.release:
            release_name = (status.release.get("name") or status.release.get("tag") or "").strip() or "-"
            published = self._format_commit_datetime(str(status.release.get("published_at") or ""))
            lines.extend(
                [
                    f"Release: {release_name}",
                    f"Опубликован: {published}",
                ]
            )
            release_url = str(status.release.get("url") or "").strip()
            if release_url:
                lines.append(f"URL: {release_url}")
            body = str(status.release.get("body") or "").strip()
            if body:
                lines.extend(["", "Release notes:", body])
        elif status.changelog_excerpt:
            lines.extend(["CHANGELOG.md (фрагмент):", status.changelog_excerpt])
        elif status.commits:
            lines.append("Релиз-нот не найден, показываю коммиты.")
        elif unresolved_git:
            lines.append("Не удалось построить список изменений: git-метаданные недоступны.")
        else:
            lines.append("Изменений между текущей и удаленной версией нет.")

        if status.commits:
            lines.extend(["", "Коммиты:"])
            for item in status.commits:
                lines.append(
                    f"- {item.short_hash} {item.subject} ({item.author}, {self._format_commit_datetime(item.date_iso)})"
                )

        if status.errors:
            lines.extend(["", "Ошибки при проверке:"])
            lines.extend(f"- {err}" for err in status.errors)

        text = "\n".join(lines).strip()
        chunks = self._chunk_text(text)
        if message_id is not None:
            if not chunks:
                await self._safe_edit_or_send(chat_id, message_id, "Изменений нет.", self._update_changes_keyboard())
                return
            primary = chunks[0]
            if len(chunks) > 1:
                primary = (
                    f"{primary}\n\n"
                    f"…Показана первая часть ({len(primary)} символов). "
                    "Сократите release notes/коммиты или смотрите лог на сервере."
                )
            await self._safe_edit_or_send(chat_id, message_id, primary, self._update_changes_keyboard())
            return
        for chunk in chunks:
            await self._safe_send(chat_id, chunk)

    async def _run_update_flow(self, *, chat_id: int | None, message_id: int | None) -> None:
        if chat_id is None:
            return
        if self._has_running_update_job(chat_id):
            await self._safe_send(chat_id, "⏳ Обновление уже выполняется. Дождитесь завершения.")
            await self._show_update_panel(chat_id=chat_id, message_id=message_id)
            return

        await self._safe_edit_or_send(chat_id, message_id, self._format_update_progress_text(10), None)
        self._schedule_update_job(
            chat_id,
            asyncio.create_task(
                self._run_update_flow_worker(
                    chat_id=chat_id,
                    message_id=message_id,
                )
            ),
        )

    async def _run_update_flow_worker(self, *, chat_id: int, message_id: int | None) -> None:
        stop_event = asyncio.Event()
        pulse_task = asyncio.create_task(
            self._update_progress_pulse(chat_id=chat_id, message_id=message_id, stop_event=stop_event)
        )
        try:
            result = await asyncio.to_thread(run_update, self.settings, execute_restart=False)
            stop_event.set()
            try:
                await pulse_task
            except Exception:
                pass

            log_tail = await asyncio.to_thread(read_update_log_tail, self.settings, lines=40)
            update_applied = (
                result.ok
                and result.before is not None
                and result.after is not None
                and result.before.full_hash != result.after.full_hash
            )
            no_updates = bool(result.ok and not update_applied and "no updates" in {step.strip().lower() for step in result.steps})

            summary_lines = []
            if result.ok and update_applied:
                summary_lines.append("✅ Обновление применено (100%).")
            elif result.ok and no_updates:
                summary_lines.append("ℹ️ Обновлений не было. Текущая версия уже актуальна.")
            elif result.ok:
                summary_lines.append("✅ Проверка завершена (100%).")
            else:
                summary_lines.append("❌ Обновление завершилось с ошибкой.")
                if result.error:
                    summary_lines.append(f"Ошибка: {result.error}")

            summary_lines.extend(
                [
                    f"Ветка: {result.branch}",
                    f"Было: {self._format_commit_brief(result.before)}",
                    f"Стало: {self._format_commit_brief(result.after)}",
                    f"Изменено файлов: {len(result.changed_files)}",
                ]
            )
            if result.steps:
                summary_lines.append("Шаги: " + ", ".join(result.steps))
            if update_applied and result.restart_required:
                summary_lines.append("♻️ Перезапуск: будет выполнен сразу после отправки отчета.")

            await self._safe_send(chat_id, "\n".join(summary_lines))
            if not update_applied:
                await self._show_update_panel(chat_id=chat_id, message_id=message_id)

            if log_tail and not update_applied:
                for chunk in self._chunk_text(f"Логи обновления (последние строки):\n{log_tail}"):
                    await self._safe_send(chat_id, chunk)

            if update_applied and result.restart_required:
                self._schedule_background_task(
                    asyncio.create_task(
                        self._restart_service_after_delay(
                            chat_id=chat_id,
                            reason="после обновления",
                            delay_sec=0.5,
                        )
                    )
                )
        except Exception as exc:
            stop_event.set()
            try:
                await pulse_task
            except Exception:
                pass
            await self._safe_send(chat_id, f"❌ Ошибка фонового обновления: {exc}")
            await self._show_update_panel(chat_id=chat_id, message_id=message_id)

    async def _run_rollback_flow(self, *, chat_id: int | None, message_id: int | None) -> None:
        if chat_id is None:
            return
        if self._has_running_update_job(chat_id):
            await self._safe_send(chat_id, "⏳ Уже выполняется обновление/откат. Дождитесь завершения.")
            await self._show_update_panel(chat_id=chat_id, message_id=message_id)
            return
        await self._safe_edit_or_send(
            chat_id,
            message_id,
            "🧯 Выполняю откат...\n\n🔄 Восстанавливаю commit\n♻️ Подготовка перезапуска",
            None,
        )
        self._schedule_update_job(
            chat_id,
            asyncio.create_task(
                self._run_rollback_flow_worker(
                    chat_id=chat_id,
                    message_id=message_id,
                )
            ),
        )

    async def _run_rollback_flow_worker(self, *, chat_id: int, message_id: int | None) -> None:
        result = await asyncio.to_thread(rollback, self.settings, None, execute_restart=False)
        log_tail = await asyncio.to_thread(read_update_log_tail, self.settings, lines=40)
        rollback_applied = (
            result.ok
            and result.before is not None
            and result.after is not None
            and result.before.full_hash != result.after.full_hash
        )

        lines = []
        if result.ok:
            lines.append("✅ Откат выполнен.")
        else:
            lines.append("❌ Откат завершился с ошибкой.")
            if result.error:
                lines.append(f"Ошибка: {result.error}")
        lines.extend(
            [
                f"Целевой commit: {result.target_commit or '-'}",
                f"Было: {self._format_commit_brief(result.before)}",
                f"Стало: {self._format_commit_brief(result.after)}",
            ]
        )
        if result.steps:
            lines.append("Шаги: " + ", ".join(result.steps))
        if rollback_applied and result.restart_required:
            lines.append("♻️ Перезапуск: будет выполнен сразу после отправки отчета.")

        await self._safe_send(chat_id, "\n".join(lines))
        if not rollback_applied:
            await self._show_update_panel(chat_id=chat_id, message_id=message_id)

        if log_tail and not rollback_applied:
            for chunk in self._chunk_text(f"Логи обновления (последние строки):\n{log_tail}"):
                await self._safe_send(chat_id, chunk)

        if rollback_applied and result.restart_required:
            self._schedule_background_task(
                asyncio.create_task(
                    self._restart_service_after_delay(
                        chat_id=chat_id,
                        reason="после отката",
                        delay_sec=0.5,
                    )
                )
            )

    def _profile_paths(self) -> tuple[Path, Path, Path]:
        return (
            Path(self.settings.profile_json_path),
            Path(self.settings.profile_backups_dir),
            Path(self.settings.profile_audit_log_path),
        )

    def _avatars_dir(self) -> Path:
        return Path(self.settings.profile_avatars_dir)

    def _set_avatar_upload_context(self, user_id: int, chat_id: int, *, ttl_seconds: int = 600) -> None:
        self.profile_avatar_upload_context[user_id] = {
            "chat_id": chat_id,
            "expires_at": datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds),
        }

    def _is_avatar_upload_allowed(self, user_id: int, chat_id: int) -> bool:
        context = self.profile_avatar_upload_context.get(user_id)
        if not isinstance(context, dict):
            return False
        if context.get("chat_id") != chat_id:
            return False
        expires_at = context.get("expires_at")
        if not isinstance(expires_at, datetime):
            return False
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) <= expires_at.astimezone(timezone.utc)

    def _avatar_path_to_url(self, avatar_path: Path) -> str:
        root = Path.cwd().resolve()
        resolved = avatar_path.resolve()
        try:
            relative = resolved.relative_to(root)
            return "/" + relative.as_posix()
        except ValueError:
            return resolved.as_posix()

    def _avatar_url_to_path(self, avatar_url: str | None) -> Path | None:
        if not avatar_url:
            return None
        raw = str(avatar_url).strip().replace("\\", "/")
        if not raw:
            return None

        candidate = Path(raw)
        resolved = candidate.resolve() if candidate.is_absolute() else (Path.cwd() / candidate).resolve()
        avatars_root = self._avatars_dir().resolve()
        try:
            resolved.relative_to(avatars_root)
        except ValueError:
            return None
        if not resolved.exists() or not resolved.is_file():
            return None
        return resolved

    def _list_avatar_files(self) -> list[Path]:
        avatars_dir = self._avatars_dir()
        avatars_dir.mkdir(parents=True, exist_ok=True)
        files = [
            item
            for item in avatars_dir.iterdir()
            if item.is_file() and item.suffix.lower() in ALLOWED_AVATAR_EXTENSIONS
        ]
        files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        return files

    def _resolve_avatar_cursor(self, user_id: int, profile: dict[str, Any], avatars: list[Path]) -> int:
        if not avatars:
            self.profile_avatar_cursor[user_id] = 0
            return 0

        saved_idx = self.profile_avatar_cursor.get(user_id)
        if isinstance(saved_idx, int) and 0 <= saved_idx < len(avatars):
            return saved_idx

        current_path = self._avatar_url_to_path(profile.get("avatar_url"))
        if current_path and current_path in avatars:
            idx = avatars.index(current_path)
        else:
            idx = 0
        self.profile_avatar_cursor[user_id] = idx
        return idx

    def _profile_avatars_keyboard(self, has_avatars: bool) -> dict[str, Any]:
        if not has_avatars:
            return {
                "inline_keyboard": [
                    [
                        {"text": "⬅️ К профилю", "callback_data": "profile:panel"},
                    ],
                ]
            }
        return {
            "inline_keyboard": [
                [
                    {"text": "◀️ Пред", "callback_data": "profile:avatars:prev"},
                    {"text": "▶️ След", "callback_data": "profile:avatars:next"},
                ],
                [
                    {"text": "✅ Сделать текущей", "callback_data": "profile:avatars:set"},
                    {"text": "📤 Показать", "callback_data": "profile:avatars:show"},
                ],
                [
                    {"text": "⬅️ К профилю", "callback_data": "profile:panel"},
                ],
            ]
        }

    async def _render_avatar_panel(
        self,
        *,
        chat_id: int,
        message_id: int | None,
        user_id: int,
        send_preview: bool = False,
    ) -> None:
        self._set_avatar_upload_context(user_id, chat_id)
        profile_path, _, _ = self._profile_paths()
        profile = ensure_profile_exists(profile_path)
        avatars = self._list_avatar_files()
        if not avatars:
            await self._safe_edit_or_send(
                chat_id,
                message_id,
                (
                    "Аватары\n"
                    "-------\n"
                    "Список пуст.\n"
                    "Просто отправьте боту фото или image-файл, чтобы добавить новый аватар."
                ),
                self._profile_avatars_keyboard(False),
            )
            return

        idx = self._resolve_avatar_cursor(user_id, profile, avatars)
        selected = avatars[idx]
        selected_url = self._avatar_path_to_url(selected)
        is_current = profile.get("avatar_url") == selected_url
        current_value = profile.get("avatar_url") or "не установлен"

        lines = [
            "Аватары",
            "-------",
            f"Выбран: {idx + 1}/{len(avatars)}",
            f"Файл: {selected.name}",
            f"Текущий на сайте: {current_value}",
            f"Кандидат: {selected_url}",
            "",
            "Чтобы добавить новую аватарку: отправьте фото или image-файл боту.",
        ]
        if is_current:
            lines.append("Этот файл уже активен на сайте.")

        await self._safe_edit_or_send(
            chat_id,
            message_id,
            "\n".join(lines),
            self._profile_avatars_keyboard(True),
        )

        if send_preview and self.bot_client:
            await self.bot_client.send_document(
                chat_id,
                selected,
                caption=f"Аватар {idx + 1}/{len(avatars)}: {selected.name}",
            )

    def _guess_avatar_extension(
        self,
        *,
        file_name: str | None = None,
        mime_type: str | None = None,
        telegram_file_path: str | None = None,
    ) -> str:
        for raw_value in (file_name, telegram_file_path):
            if raw_value:
                suffix = Path(str(raw_value)).suffix.lower()
                if suffix in ALLOWED_AVATAR_EXTENSIONS:
                    return suffix
        mime_map = {
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
            "image/gif": ".gif",
        }
        mapped = mime_map.get((mime_type or "").strip().lower())
        return mapped or ""

    def _extract_avatar_meta(self, message: dict[str, Any]) -> tuple[str, str, int, str] | None:
        photo_items = message.get("photo")
        if isinstance(photo_items, list) and photo_items:
            best = None
            for item in photo_items:
                if not isinstance(item, dict) or not item.get("file_id"):
                    continue
                if best is None or int(item.get("file_size") or 0) >= int(best.get("file_size") or 0):
                    best = item
            if best and best.get("file_id"):
                file_size = int(best.get("file_size") or 0)
                return str(best["file_id"]), ".jpg", file_size, "photo"

        document = message.get("document")
        if isinstance(document, dict) and document.get("file_id"):
            mime_type = str(document.get("mime_type") or "").lower()
            file_name = str(document.get("file_name") or "")
            extension = self._guess_avatar_extension(file_name=file_name, mime_type=mime_type)
            is_image = mime_type.startswith("image/") or extension in ALLOWED_AVATAR_EXTENSIONS
            if not is_image:
                return None
            if not extension:
                extension = ".jpg"
            file_size = int(document.get("file_size") or 0)
            return str(document["file_id"]), extension, file_size, "document"

        return None

    async def _maybe_handle_profile_avatar_upload(self, message: dict[str, Any]) -> bool:
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        if user_id is None or not is_owner(user_id, self.settings):
            return False
        if not self.bot_client:
            return False

        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return False
        if not self._is_avatar_upload_allowed(user_id, chat_id):
            return False

        meta = self._extract_avatar_meta(message)
        if meta is None:
            return False

        file_id, extension, file_size, source_kind = meta
        if file_size > MAX_AVATAR_FILE_SIZE:
            await self._safe_send(
                chat_id,
                f"Файл слишком большой ({file_size // (1024 * 1024)} MB). Максимум: {MAX_AVATAR_FILE_SIZE // (1024 * 1024)} MB.",
            )
            return True

        try:
            file_meta = await self.bot_client.get_file(file_id)
            telegram_file_path = file_meta.get("file_path")
            if not telegram_file_path:
                raise RuntimeError("Telegram не вернул file_path")

            extension = self._guess_avatar_extension(
                file_name=None,
                mime_type=(message.get("document") or {}).get("mime_type") if isinstance(message.get("document"), dict) else None,
                telegram_file_path=telegram_file_path,
            ) if extension == ".jpg" else extension
            if not extension:
                extension = ".jpg"

            avatars_dir = self._avatars_dir()
            avatars_dir.mkdir(parents=True, exist_ok=True)

            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
            local_path = avatars_dir / f"avatar_{stamp}{extension}"
            await self.bot_client.download_file(str(telegram_file_path), local_path)

            avatar_url = self._avatar_path_to_url(local_path)
            profile_path, backups_dir, audit_log_path = self._profile_paths()
            profile = load_profile(profile_path)
            profile["avatar_url"] = avatar_url

            new_profile, backup_path, _ = save_profile_with_backup(
                profile_path=profile_path,
                backup_dir=backups_dir,
                audit_log_path=audit_log_path,
                actor_user_id=user_id,
                action="profile_avatar_upload",
                profile_data=profile,
                payload={
                    "avatar_url": avatar_url,
                    "source": source_kind,
                    "file_size": file_size,
                },
            )

            avatars = self._list_avatar_files()
            self.profile_avatar_cursor[user_id] = avatars.index(local_path) if local_path in avatars else 0

            lines = [
                "Аватар загружен и установлен как текущий.",
                f"Файл: {local_path.name}",
                f"Путь: {new_profile.get('avatar_url')}",
            ]
            if backup_path:
                lines.append(f"Бэкап: {backup_path.name}")
            lines.append("Листание: /profile_panel -> 🖼 Аватары")
            await self._safe_send(chat_id, "\n".join(lines))
            return True
        except Exception:
            logger.exception("Не удалось загрузить аватар")
            await self._safe_send(chat_id, "Не удалось загрузить аватар. Попробуйте другое фото/файл.")
            return True

    def _profile_panel_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "✏️ Имя/заголовок/описание", "callback_data": "profile:basic"},
                    {"text": "🔗 Ссылки", "callback_data": "profile:links"},
                ],
                [
                    {"text": "🧩 Стек", "callback_data": "profile:stack"},
                    {"text": "📝 Цитата", "callback_data": "profile:set:quote"},
                ],
                [
                    {"text": "🎵 Now listening", "callback_data": "profile:set:now_listening_text"},
                    {"text": "🌤 Weather текст", "callback_data": "profile:set:weather_text"},
                ],
                [
                    {"text": "🎧 Авто-музыка", "callback_data": "profile:toggle:now_auto"},
                    {"text": "🌦 Авто-погода", "callback_data": "profile:toggle:weather_auto"},
                ],
                [
                    {"text": "📍 Локация погоды", "callback_data": "profile:set:weather_location"},
                    {"text": "⏱ Интервал погоды", "callback_data": "profile:set:weather_refresh_minutes"},
                ],
                [
                    {"text": "🔄 Обновить погоду", "callback_data": "profile:weather:refresh"},
                    {"text": "🖼 Аватары", "callback_data": "profile:avatars"},
                ],
                [
                    {"text": "👁 Предпросмотр", "callback_data": "profile:preview"},
                    {"text": "♻️ Откат", "callback_data": "profile:rollback:ask"},
                ],
                [
                    {"text": "⬅️ Назад", "callback_data": "panel:home"},
                ],
            ]
        }
    def _profile_basic_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "Имя", "callback_data": "profile:set:name"},
                    {"text": "Заголовок", "callback_data": "profile:set:title"},
                ],
                [
                    {"text": "Описание", "callback_data": "profile:set:bio"},
                    {"text": "Username", "callback_data": "profile:set:username"},
                ],
                [
                    {"text": "Telegram URL", "callback_data": "profile:set:telegram_url"},
                    {"text": "Avatar URL", "callback_data": "profile:set:avatar_url"},
                ],
                [
                    {"text": "⬅️ К профилю", "callback_data": "profile:panel"},
                ],
            ]
        }

    def _profile_links_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "➕ Добавить", "callback_data": "profile:links:add"},
                    {"text": "✏️ Переименовать", "callback_data": "profile:links:rename"},
                ],
                [
                    {"text": "🗑 Удалить", "callback_data": "profile:links:delete"},
                    {"text": "⬅️ К профилю", "callback_data": "profile:panel"},
                ],
            ]
        }

    def _profile_stack_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "➕ Добавить", "callback_data": "profile:stack:add"},
                    {"text": "🗑 Удалить", "callback_data": "profile:stack:delete"},
                ],
                [
                    {"text": "♻️ Заменить весь", "callback_data": "profile:stack:replace"},
                    {"text": "⬅️ К профилю", "callback_data": "profile:panel"},
                ],
            ]
        }

    def _profile_confirm_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "✅ Сохранить", "callback_data": "profile:confirm:save"},
                    {"text": "✖️ Отмена", "callback_data": "profile:confirm:cancel"},
                ],
            ]
        }

    def _profile_rollback_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "✅ Откатить", "callback_data": "profile:rollback:apply"},
                    {"text": "✖️ Отмена", "callback_data": "profile:rollback:cancel"},
                ],
            ]
        }

    async def _show_profile_panel(self, chat_id: int, message_id: int | None = None) -> None:
        profile_path, _, _ = self._profile_paths()
        profile = ensure_profile_exists(profile_path)
        weather_location = profile.get("weather_location_name") or "Москва"
        weather_coords = f"{profile.get('weather_latitude')}, {profile.get('weather_longitude')}"
        weather_timezone = profile.get("weather_timezone") or "Europe/Moscow"
        weather_interval = profile.get("weather_refresh_minutes") or 60
        text = (
            "Редактор профиля сайта\n"
            "----------------------\n"
            "Изменяются только разрешенные поля profile.json.\n"
            "Редактирование произвольных файлов отключено.\n\n"
            f"Текущее имя: {profile.get('name') or '-'}\n"
            f"Текущий заголовок: {profile.get('title') or '-'}\n"
            f"Текущий avatar_url: {profile.get('avatar_url') or 'не задан'}\n"
            f"Авто now playing: {'вкл' if profile.get('now_listening_auto_enabled', True) else 'выкл'}\n"
            f"Авто-погода: {'вкл' if profile.get('weather_auto_enabled', True) else 'выкл'}\n"
            f"Локация погоды: {weather_location} ({weather_coords})\n"
            f"Часовой пояс: {weather_timezone}\n"
            f"Интервал погоды: {weather_interval} мин.\n\n"
            "Добавление аватара: откройте раздел «🖼 Аватары», затем отправьте фото/файл в этот же чат.\n"
            "Команда для локации: /weatherloc Москва | 55.7558 | 37.6176 | Europe/Moscow\n"
            "Ручное обновление: /weatherrefresh\n"
            "Выберите раздел ниже."
        )
        await self._safe_edit_or_send(chat_id, message_id, text, self._profile_panel_keyboard())

    def _clear_profile_dialog(self, user_id: int) -> None:
        self.profile_dialogs.pop(user_id, None)

    async def _start_profile_dialog(
        self,
        *,
        user_id: int,
        chat_id: int,
        action: str,
        prompt: str,
        audit_action: str,
        audit_payload: dict[str, Any] | None = None,
    ) -> None:
        self.profile_dialogs[user_id] = {
            "chat_id": chat_id,
            "action": action,
            "step": "await_input",
            "audit_action": audit_action,
            "audit_payload": audit_payload or {},
        }
        text = f"{prompt}\n\nОтправьте ответ текстом. Для отмены: /cancel"
        await self._safe_send(chat_id, text)

    def _render_links_short(self, profile: dict[str, Any]) -> str:
        links = profile.get("links") or []
        if not links:
            return "Ссылок пока нет."
        lines = ["Текущие ссылки:"]
        for idx, item in enumerate(links, start=1):
            lines.append(f"{idx}. {item.get('label', '-')} -> {item.get('url', '-')}")
        return "\n".join(lines)

    def _render_stack_short(self, profile: dict[str, Any]) -> str:
        stack = profile.get("stack") or []
        if not stack:
            return "Стек пока пуст."
        lines = ["Текущий стек:"]
        for idx, item in enumerate(stack, start=1):
            lines.append(f"{idx}. {item}")
        return "\n".join(lines)

    async def _handle_profile_callback(
        self,
        chat_id: int | None,
        message_id: int | None,
        user_id: int,
        data: str,
    ) -> None:
        if chat_id is None:
            return

        profile_path, backups_dir, audit_log_path = self._profile_paths()
        profile = ensure_profile_exists(profile_path)

        if data in ("profile:panel", "profile:home"):
            await self._show_profile_panel(chat_id, message_id)
            return

        if data == "profile:basic":
            text = (
                "Редактирование основных полей\n"
                "-----------------------------\n"
                f"Имя: {profile.get('name') or '-'}\n"
                f"Заголовок: {profile.get('title') or '-'}\n"
                f"Описание: {profile.get('bio') or '-'}"
            )
            await self._safe_edit_or_send(chat_id, message_id, text, self._profile_basic_keyboard())
            return

        if data == "profile:links":
            text = (
                "Редактирование ссылок\n"
                "---------------------\n"
                f"{self._render_links_short(profile)}\n\n"
                "Выберите действие."
            )
            await self._safe_edit_or_send(chat_id, message_id, text, self._profile_links_keyboard())
            return

        if data == "profile:stack":
            text = (
                "Редактирование стека\n"
                "--------------------\n"
                f"{self._render_stack_short(profile)}\n\n"
                "Выберите действие."
            )
            await self._safe_edit_or_send(chat_id, message_id, text, self._profile_stack_keyboard())
            return

        if data == "profile:toggle:now_auto":
            profile["now_listening_auto_enabled"] = not bool(profile.get("now_listening_auto_enabled", True))
            new_profile, backup_path, _ = save_profile_with_backup(
                profile_path=profile_path,
                backup_dir=backups_dir,
                audit_log_path=audit_log_path,
                actor_user_id=user_id,
                action="profile_toggle_now_listening_auto",
                profile_data=profile,
                payload={"enabled": bool(profile.get("now_listening_auto_enabled"))},
            )
            lines = [
                f"Авто now listening: {'вкл' if new_profile.get('now_listening_auto_enabled', True) else 'выкл'}",
            ]
            if backup_path:
                lines.append(f"Бэкап: {backup_path.name}")
            await self._safe_edit_or_send(chat_id, message_id, "\n".join(lines), self._profile_panel_keyboard())
            return

        if data == "profile:toggle:weather_auto":
            profile["weather_auto_enabled"] = not bool(profile.get("weather_auto_enabled", True))
            new_profile, backup_path, _ = save_profile_with_backup(
                profile_path=profile_path,
                backup_dir=backups_dir,
                audit_log_path=audit_log_path,
                actor_user_id=user_id,
                action="profile_toggle_weather_auto",
                profile_data=profile,
                payload={"enabled": bool(profile.get("weather_auto_enabled"))},
            )
            lines = [
                f"Авто-погода: {'вкл' if new_profile.get('weather_auto_enabled', True) else 'выкл'}",
            ]
            if backup_path:
                lines.append(f"Бэкап: {backup_path.name}")
            await self._safe_edit_or_send(chat_id, message_id, "\n".join(lines), self._profile_panel_keyboard())
            return

        if data == "profile:weather:refresh":
            updated = await sync_profile_weather(self.settings, force=True)
            fresh_profile = load_profile(profile_path)
            weather_text = fresh_profile.get("weather_text") or "нет данных"
            state_text = "Погода обновлена." if updated else "Не удалось обновить погоду."
            await self._safe_edit_or_send(
                chat_id,
                message_id,
                f"{state_text}\n{weather_text}",
                self._profile_panel_keyboard(),
            )
            return

        if data == "profile:avatars":
            await self._render_avatar_panel(chat_id=chat_id, message_id=message_id, user_id=user_id, send_preview=True)
            return
        if data == "profile:avatars:prev":
            avatars = self._list_avatar_files()
            if not avatars:
                await self._render_avatar_panel(chat_id=chat_id, message_id=message_id, user_id=user_id, send_preview=False)
                return
            current = self._resolve_avatar_cursor(user_id, profile, avatars)
            self.profile_avatar_cursor[user_id] = (current - 1) % len(avatars)
            await self._render_avatar_panel(chat_id=chat_id, message_id=message_id, user_id=user_id, send_preview=True)
            return
        if data == "profile:avatars:next":
            avatars = self._list_avatar_files()
            if not avatars:
                await self._render_avatar_panel(chat_id=chat_id, message_id=message_id, user_id=user_id, send_preview=False)
                return
            current = self._resolve_avatar_cursor(user_id, profile, avatars)
            self.profile_avatar_cursor[user_id] = (current + 1) % len(avatars)
            await self._render_avatar_panel(chat_id=chat_id, message_id=message_id, user_id=user_id, send_preview=True)
            return
        if data == "profile:avatars:show":
            await self._render_avatar_panel(chat_id=chat_id, message_id=message_id, user_id=user_id, send_preview=True)
            return
        if data == "profile:avatars:set":
            avatars = self._list_avatar_files()
            if not avatars:
                await self._render_avatar_panel(chat_id=chat_id, message_id=message_id, user_id=user_id, send_preview=False)
                return
            idx = self._resolve_avatar_cursor(user_id, profile, avatars)
            chosen = avatars[idx]
            chosen_url = self._avatar_path_to_url(chosen)
            profile["avatar_url"] = chosen_url
            new_profile, backup_path, changed = save_profile_with_backup(
                profile_path=profile_path,
                backup_dir=backups_dir,
                audit_log_path=audit_log_path,
                actor_user_id=user_id,
                action="profile_avatar_set_from_gallery",
                profile_data=profile,
                payload={
                    "avatar_url": chosen_url,
                    "file_name": chosen.name,
                    "index": idx + 1,
                    "total": len(avatars),
                },
            )
            lines = ["Аватар применен."]
            if changed:
                lines.append(f"Измененные поля: {', '.join(changed)}")
            if backup_path:
                lines.append(f"Бэкап: {backup_path.name}")
            lines.append(f"Текущий avatar_url: {new_profile.get('avatar_url') or '-'}")
            lines.append("")
            lines.append("Можно листать дальше или вернуться в профиль.")
            await self._safe_edit_or_send(
                chat_id,
                message_id,
                "\n".join(lines),
                self._profile_avatars_keyboard(True),
            )
            return

        if data == "profile:preview":
            text = profile_preview_text(profile, self.settings.profile_public_url or None)
            await self._safe_edit_or_send(chat_id, message_id, text, self._profile_panel_keyboard())
            return

        if data == "profile:rollback:ask":
            await self._safe_edit_or_send(
                chat_id,
                message_id,
                "Откатить profile.json к последней резервной копии?",
                self._profile_rollback_keyboard(),
            )
            return

        if data == "profile:rollback:cancel":
            await self._show_profile_panel(chat_id, message_id)
            return

        if data == "profile:rollback:apply":
            try:
                restored, restored_from, previous_backup = rollback_last_profile_version(
                    profile_path=profile_path,
                    backup_dir=backups_dir,
                    audit_log_path=audit_log_path,
                    actor_user_id=user_id,
                )
            except FileNotFoundError:
                await self._safe_edit_or_send(
                    chat_id,
                    message_id,
                    "Откат невозможен: резервные копии не найдены.",
                    self._profile_panel_keyboard(),
                )
                return

            lines = [
                "Откат выполнен.",
                f"Восстановлено из: {restored_from.name}",
            ]
            if previous_backup:
                lines.append(f"Текущая версия перед откатом сохранена: {previous_backup.name}")
            lines.extend(["", profile_preview_text(restored, self.settings.profile_public_url or None)])
            await self._safe_edit_or_send(chat_id, message_id, "\n".join(lines), self._profile_panel_keyboard())
            return

        if data.startswith("profile:set:"):
            field_name = data.split(":", maxsplit=2)[2]
            prompts = {
                "name": ("set:name", "profile_set_name", "Введите новое имя для профиля."),
                "title": ("set:title", "profile_set_title", "Введите новый заголовок (title)."),
                "bio": ("set:bio", "profile_set_bio", "Введите новое описание (bio)."),
                "username": ("set:username", "profile_set_username", "Введите username без @."),
                "telegram_url": ("set:telegram_url", "profile_set_telegram_url", "Введите Telegram URL (https://...)."),
                "avatar_url": ("set:avatar_url", "profile_set_avatar_url", "Введите URL аватара (https://...) или '-' чтобы очистить."),
                "quote": ("set:quote", "profile_set_quote", "Введите новую цитату."),
                "now_listening_text": (
                    "set:now_listening_text",
                    "profile_set_now_listening_text",
                    "Введите текст для блока Now listening (если авто-музыка выключена).",
                ),
                "weather_text": (
                    "set:weather_text",
                    "profile_set_weather_text",
                    "Введите текст для блока Weather (если авто-погода выключена).",
                ),
                "weather_location": (
                    "set:weather_location",
                    "profile_set_weather_location",
                    "Формат: Название | Широта | Долгота | Timezone (опционально).\n"
                    "Пример: Москва | 55.7558 | 37.6176 | Europe/Moscow",
                ),
                "weather_refresh_minutes": (
                    "set:weather_refresh_minutes",
                    "profile_set_weather_refresh_minutes",
                    "Введите интервал авто-обновления погоды в минутах (10..720).",
                ),
            }
            selected = prompts.get(field_name)
            if not selected:
                await self._safe_edit_or_send(chat_id, message_id, "Неизвестное поле.", self._profile_panel_keyboard())
                return
            action, audit_action, prompt = selected
            await self._start_profile_dialog(
                user_id=user_id,
                chat_id=chat_id,
                action=action,
                prompt=prompt,
                audit_action=audit_action,
                audit_payload={"field": field_name},
            )
            return

        if data == "profile:links:add":
            await self._start_profile_dialog(
                user_id=user_id,
                chat_id=chat_id,
                action="links:add",
                prompt="Формат: Название | https://example.com",
                audit_action="profile_links_add",
            )
            return

        if data == "profile:links:rename":
            await self._start_profile_dialog(
                user_id=user_id,
                chat_id=chat_id,
                action="links:rename",
                prompt=(
                    f"{self._render_links_short(profile)}\n\n"
                    "Формат: Номер | Новое название | https://new-url (URL можно не указывать)"
                ),
                audit_action="profile_links_rename",
            )
            return

        if data == "profile:links:delete":
            await self._start_profile_dialog(
                user_id=user_id,
                chat_id=chat_id,
                action="links:delete",
                prompt=f"{self._render_links_short(profile)}\n\nВведите номер ссылки для удаления.",
                audit_action="profile_links_delete",
            )
            return

        if data == "profile:stack:add":
            await self._start_profile_dialog(
                user_id=user_id,
                chat_id=chat_id,
                action="stack:add",
                prompt="Введите технологию для добавления в стек.",
                audit_action="profile_stack_add",
            )
            return

        if data == "profile:stack:delete":
            await self._start_profile_dialog(
                user_id=user_id,
                chat_id=chat_id,
                action="stack:delete",
                prompt=f"{self._render_stack_short(profile)}\n\nВведите номер элемента для удаления.",
                audit_action="profile_stack_delete",
            )
            return

        if data == "profile:stack:replace":
            await self._start_profile_dialog(
                user_id=user_id,
                chat_id=chat_id,
                action="stack:replace",
                prompt="Введите новый стек через запятую. Пример: Python, FastAPI, PostgreSQL",
                audit_action="profile_stack_replace",
            )
            return

        if data == "profile:confirm:cancel":
            self._clear_profile_dialog(user_id)
            await self._safe_edit_or_send(chat_id, message_id, "Изменение отменено.", self._profile_panel_keyboard())
            return

        if data == "profile:confirm:save":
            state = self.profile_dialogs.get(user_id)
            if not state or state.get("step") != "await_confirm":
                await self._safe_edit_or_send(
                    chat_id,
                    message_id,
                    "Нет ожидающих изменений для сохранения.",
                    self._profile_panel_keyboard(),
                )
                return

            candidate_profile = state.get("candidate_profile")
            if not isinstance(candidate_profile, dict):
                self._clear_profile_dialog(user_id)
                await self._safe_edit_or_send(
                    chat_id,
                    message_id,
                    "Черновик изменений поврежден. Повторите редактирование.",
                    self._profile_panel_keyboard(),
                )
                return

            new_profile, backup_path, changed = save_profile_with_backup(
                profile_path=profile_path,
                backup_dir=backups_dir,
                audit_log_path=audit_log_path,
                actor_user_id=user_id,
                action=str(state.get("audit_action") or "profile_update"),
                profile_data=candidate_profile,
                payload=state.get("audit_payload") if isinstance(state.get("audit_payload"), dict) else None,
            )
            if (
                bool(new_profile.get("weather_auto_enabled", True))
                and any(
                    field in changed
                    for field in (
                        "weather_auto_enabled",
                        "weather_location_name",
                        "weather_latitude",
                        "weather_longitude",
                        "weather_timezone",
                        "weather_refresh_minutes",
                    )
                )
            ):
                await sync_profile_weather(self.settings, force=True)
                new_profile = load_profile(profile_path)
            self._clear_profile_dialog(user_id)

            lines = ["Изменения сохранены."]
            if changed:
                lines.append(f"Измененные поля: {', '.join(changed)}")
            if backup_path:
                lines.append(f"Бэкап: {backup_path.name}")
            lines.extend(["", profile_preview_text(new_profile, self.settings.profile_public_url or None)])
            await self._safe_edit_or_send(chat_id, message_id, "\n".join(lines), self._profile_panel_keyboard())
            return

    async def _maybe_handle_profile_dialog_input(self, message: dict[str, Any]) -> bool:
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        if user_id is None:
            return False

        state = self.profile_dialogs.get(user_id)
        if not state:
            return False

        if not is_owner(user_id, self.settings):
            self._clear_profile_dialog(user_id)
            return False

        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None or state.get("chat_id") != chat_id:
            return False

        text = (message.get("text") or message.get("caption") or "").strip()
        if text.lower() == "/cancel":
            self._clear_profile_dialog(user_id)
            await self._safe_send(chat_id, "Изменение отменено.")
            return True

        if state.get("step") != "await_input":
            return False

        if not text:
            await self._safe_send(chat_id, "Нужно отправить текст. Для отмены: /cancel")
            return True
        if text.startswith("/"):
            return False

        profile_path, _, _ = self._profile_paths()
        profile = load_profile(profile_path)
        try:
            candidate_profile, summary, payload = self._prepare_profile_candidate(
                profile=profile,
                action=str(state.get("action") or ""),
                raw_text=text,
            )
        except ValueError as exc:
            await self._safe_send(chat_id, f"Ошибка: {exc}\nПопробуйте снова или отмените: /cancel")
            return True

        state["step"] = "await_confirm"
        state["candidate_profile"] = candidate_profile
        state["summary"] = summary
        audit_payload = state.get("audit_payload")
        if not isinstance(audit_payload, dict):
            audit_payload = {}
        audit_payload.update(payload)
        state["audit_payload"] = audit_payload

        await self._safe_send(
            chat_id,
            f"{summary}\n\nПодтвердите действие:",
            reply_markup=self._profile_confirm_keyboard(),
        )
        return True

    def _prepare_profile_candidate(
        self,
        *,
        profile: dict[str, Any],
        action: str,
        raw_text: str,
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        candidate = dict(profile)
        candidate["links"] = [
            {"label": str(item.get("label", "")), "url": str(item.get("url", ""))}
            for item in (profile.get("links") or [])
            if isinstance(item, dict)
        ]
        candidate["stack"] = [str(item) for item in (profile.get("stack") or []) if str(item).strip()]

        payload: dict[str, Any] = {}
        value = raw_text.strip()

        if action == "set:name":
            candidate["name"] = value
            return candidate, f"Новое имя: {value}", {"value": value}
        if action == "set:title":
            candidate["title"] = value
            return candidate, f"Новый заголовок: {value}", {"value": value}
        if action == "set:bio":
            candidate["bio"] = value
            return candidate, "Описание обновлено.", {"value": value[:500]}
        if action == "set:username":
            username = value.lstrip("@").strip()
            if not username:
                raise ValueError("Username не должен быть пустым")
            candidate["username"] = username
            return candidate, f"Username: {username}", {"value": username}
        if action == "set:telegram_url":
            url = validate_http_url(value, field_name="telegram_url")
            if not url:
                raise ValueError("Telegram URL не должен быть пустым")
            candidate["telegram_url"] = url
            return candidate, f"Telegram URL: {url}", {"value": url}
        if action == "set:avatar_url":
            avatar = "" if value == "-" else validate_http_url(value, field_name="avatar_url")
            candidate["avatar_url"] = avatar
            summary = "Avatar URL очищен." if not avatar else f"Avatar URL: {avatar}"
            return candidate, summary, {"value": avatar}
        if action == "set:quote":
            candidate["quote"] = value
            return candidate, "Цитата обновлена.", {"value": value[:500]}
        if action == "set:now_listening_text":
            candidate["now_listening_text"] = value
            return candidate, "Now listening обновлен.", {"value": value[:500]}
        if action == "set:weather_text":
            candidate["weather_text"] = value
            return candidate, "Weather обновлен.", {"value": value[:500]}
        if action == "set:weather_location":
            location_name, latitude, longitude, timezone_name = parse_weather_location_input(value)
            candidate["weather_location_name"] = location_name
            candidate["weather_latitude"] = latitude
            candidate["weather_longitude"] = longitude
            candidate["weather_timezone"] = timezone_name
            candidate["weather_auto_enabled"] = True
            summary = (
                "Локация погоды обновлена.\n"
                f"{location_name}: {latitude}, {longitude}, timezone={timezone_name}"
            )
            return (
                candidate,
                summary,
                {
                    "location_name": location_name,
                    "latitude": latitude,
                    "longitude": longitude,
                    "timezone": timezone_name,
                },
            )
        if action == "set:weather_refresh_minutes":
            try:
                refresh_minutes = int(float(value.replace(",", ".")))
            except ValueError as exc:
                raise ValueError("Интервал должен быть числом") from exc
            if refresh_minutes < 10 or refresh_minutes > 720:
                raise ValueError("Интервал должен быть в диапазоне 10..720 минут")
            candidate["weather_refresh_minutes"] = refresh_minutes
            return (
                candidate,
                f"Интервал погоды: {refresh_minutes} мин.",
                {"refresh_minutes": refresh_minutes},
            )

        if action == "links:add":
            label, url = parse_link_input(value)
            candidate["links"].append({"label": label, "url": url})
            return candidate, f"Добавлена ссылка: {label} -> {url}", {"label": label, "url": url}

        if action == "links:rename":
            index, new_label, new_url = parse_link_rename_input(value)
            if index >= len(candidate["links"]):
                raise ValueError("Ссылка с таким номером не найдена")
            old = candidate["links"][index]
            candidate["links"][index]["label"] = new_label
            if new_url:
                candidate["links"][index]["url"] = new_url
            return (
                candidate,
                f"Ссылка #{index + 1} обновлена: {old.get('label')} -> {new_label}",
                {"index": index + 1, "label": new_label, "url": candidate["links"][index]["url"]},
            )

        if action == "links:delete":
            index = parse_one_based_index(value)
            if index >= len(candidate["links"]):
                raise ValueError("Ссылка с таким номером не найдена")
            deleted = candidate["links"].pop(index)
            return (
                candidate,
                f"Ссылка удалена: {deleted.get('label', '-')}",
                {"index": index + 1, "label": deleted.get("label"), "url": deleted.get("url")},
            )

        if action == "stack:add":
            chip = value
            if not chip:
                raise ValueError("Название технологии не должно быть пустым")
            candidate["stack"].append(chip)
            return candidate, f"Добавлено в стек: {chip}", {"value": chip}

        if action == "stack:delete":
            index = parse_one_based_index(value)
            if index >= len(candidate["stack"]):
                raise ValueError("Элемент стека с таким номером не найден")
            removed = candidate["stack"].pop(index)
            return candidate, f"Удалено из стека: {removed}", {"index": index + 1, "value": removed}

        if action == "stack:replace":
            new_stack = parse_stack_replace(value)
            candidate["stack"] = new_stack
            return candidate, "Стек полностью обновлен.", {"value": new_stack}

        raise ValueError("Неизвестное действие редактирования")

    async def _send_export(self, session: AsyncSession, chat_id: int, user_id: int) -> None:
        if not is_owner(user_id, self.settings) or chat_id != user_id:
            return
        if not self.bot_client:
            await self._safe_send(chat_id, "BOT_TOKEN не настроен.")
            return
        path = await export_messages_csv(session, self.settings.export_root,
                                         connection_ids=await get_user_connection_ids(session, user_id))
        await log_admin_action(session, user_id, "export_messages", {"path": str(path)})
        await self.bot_client.send_document(chat_id, path, caption="Экспорт сообщений")

    def _notify_chat_id(self, config: AppConfig) -> int | None:
        return config.notify_chat_id or self.settings.notify_chat_id or self.settings.owner_user_id

    async def _latest_pc_activity_line(self, session: AsyncSession) -> str | None:
        source = await session.scalar(
            self._source_query()
            .where(HeartbeatSource.source_type == "PC_AGENT")
            .order_by(HeartbeatSource.last_seen_at.desc())
            .limit(1)
        )
        if source is None:
            return None
        payload = source.last_payload or {}
        now_playing = (payload.get("now_playing") or "").strip()
        if now_playing:
            return f"Сейчас на ПК {source.source_name}: слушает {now_playing}"
        activity = payload.get("activity") or {}
        text = (activity.get("text") or "").strip()
        if text:
            return f"Сейчас на ПК {source.source_name}: {text}"
        active_app = (payload.get("active_app") or "").strip()
        if active_app:
            return f"Сейчас на ПК {source.source_name}: открыт {active_app}"
        return None

    async def _maybe_handle_away_mode(self, session: AsyncSession, config: AppConfig, message: dict[str, Any]) -> bool:
        if not is_away_mode_active(config, self.settings):
            return False
        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        bypass_user_ids = get_away_bypass_user_ids(config)
        if (
            user_id is None
            or from_user.get("is_bot")
            or is_authorized(user_id, self.settings)
            or user_id in bypass_user_ids
        ):
            return False

        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        message_id = message.get("message_id")
        business_connection_id = message.get("business_connection_id")
        if chat_id is None or message_id is None:
            return False

        away_text = config.away_mode_message or DEFAULT_AWAY_MESSAGE
        activity_line = await self._latest_pc_activity_line(session)
        if activity_line:
            away_text = f"{away_text}\n\n{activity_line}"

        await self._safe_send(chat_id, away_text, business_connection_id=business_connection_id)
        await self._notify_away_capture(session, config, message)

        deleted_success = False
        try:
            if self.bot_client:
                if business_connection_id:
                    deleted_success = await self.bot_client.delete_business_messages(
                        business_connection_id=business_connection_id,
                        message_ids=[message_id],
                    )
                else:
                    deleted_success = await self.bot_client.delete_message(chat_id, message_id)
        except TelegramApiError as exc:
            logger.warning("Не удалось удалить сообщение в away-режиме: %s", exc)
        except Exception:
            logger.warning("Не удалось удалить сообщение в away-режиме", exc_info=True)

        if deleted_success:
            try:
                await mark_single_deleted_message(
                    session,
                    chat_id=int(chat_id),
                    message_id=int(message_id),
                    chat_type=str(chat.get("type") or "unknown"),
                    chat_title=(chat.get("title") or chat.get("username")),
                    payload={
                        "source": "away_mode_delete",
                        "business_connection_id": business_connection_id,
                        "chat_id": chat_id,
                        "message_ids": [message_id],
                    },
                    save_mode=config.save_mode,
                )
                await session.commit()
            except Exception:
                logger.warning("Не удалось пометить сообщение удаленным в БД (away-режим)", exc_info=True)
        return True

    async def _notify_away_capture(self, session: AsyncSession, config: AppConfig, message: dict[str, Any]) -> None:
        if not self.bot_client:
            return
        notify_chat_id = self._notify_chat_id(config)
        if notify_chat_id is None:
            return

        from_user = message.get("from") or {}
        source_chat = message.get("chat") or {}
        source_chat_id = source_chat.get("id")
        source_message_id = message.get("message_id")
        business_connection_id = message.get("business_connection_id")
        if source_chat_id is None or source_message_id is None:
            return

        copied = False
        full_name = from_user.get("first_name") or from_user.get("username") or "Пользователь"
        if from_user.get("last_name"):
            full_name = f"{full_name} {from_user['last_name']}".strip()
        try:
            await self.bot_client.copy_message(
                chat_id=notify_chat_id,
                from_chat_id=source_chat_id,
                message_id=source_message_id,
                business_connection_id=business_connection_id,
            )
            copied = True
        except TelegramApiError as exc:
            logger.warning("Не удалось скопировать исходное сообщение: %s", exc)
        except Exception:
            logger.warning("Не удалось скопировать исходное сообщение", exc_info=True)

        if copied:
            return

        body = (message.get("text") or message.get("caption") or "медиа/без текста").strip()
        info = await self._latest_pc_activity_line(session)
        lines = [
            "📥 <b>Перехвачено в режиме «Не в сети»</b>",
            f"От: <b>{escape(full_name)}</b>",
            f"<blockquote>{escape(body[:1000])}</blockquote>",
        ]
        if info:
            lines.extend(["", f"<i>{escape(info)}</i>"])
        await self._safe_send(notify_chat_id, "\n".join(lines), parse_mode="HTML", disable_web_page_preview=True)

    async def _notify_edit_events(self, session: AsyncSession, config: AppConfig, update: dict[str, Any]) -> None:
        if not self.bot_client:
            return
        notify_chat_id = self._notify_chat_id(config)
        if notify_chat_id is None:
            return

        for key in EDIT_NOTIFICATION_KEYS:
            edited = update.get(key)
            if not edited:
                continue
            conn_id = edited.get("business_connection_id")
            target_chat_id: int | None = None
            if conn_id:
                conn = await get_business_connection(session, conn_id)
                if conn and conn.is_enabled:
                    if is_owner(conn.user_id, self.settings) or await is_user_permitted(session, conn.user_id, "view_deleted", self.settings):
                        target_chat_id = conn.user_chat_id or conn.user_id
            if not conn_id or target_chat_id is None or target_chat_id != conn.user_id:
                continue
            chat_id = (edited.get("chat") or {}).get("id")
            message_id = edited.get("message_id")
            if chat_id is None or message_id is None:
                continue
            message_log = await session.scalar(select(MessageLog).where(MessageLog.chat_id == chat_id, MessageLog.telegram_message_id == message_id))
            if message_log is None or message_log.business_connection_id != conn_id:
                continue
            revisions = list(await session.scalars(select(MessageRevision).where(MessageRevision.message_id == message_log.id).order_by(MessageRevision.revision_index.asc())))
            if len(revisions) < 2:
                continue
            old_text = revisions[-2].text_content or ""
            new_text = revisions[-1].text_content or ""
            if old_text == new_text:
                continue
            actor = (edited.get("from") or {}).get("first_name") or "Пользователь"
            diff = self._inline_diff(old_text, new_text)
            card = (
                f"✍️ <b>{escape(actor)} изменил сообщение.</b>\n\n"
                f"<b>Старый текст:</b>\n<blockquote>{escape(old_text[:800] or '—')}</blockquote>\n\n"
                f"<b>Новый текст:</b>\n<blockquote>{escape(new_text[:800] or '—')}</blockquote>\n\n"
                f"<b>Изменилось:</b>\n<blockquote>{diff}</blockquote>"
            )
            await self._safe_send(target_chat_id, card, parse_mode="HTML", disable_web_page_preview=True)

    def _build_deleted_message_links(self, chat_id: int, message_id: int, chat_username: str | None = None) -> list[tuple[str, str]]:
        links: list[tuple[str, str]] = []
        username = (chat_username or "").strip().lstrip("@")
        if username:
            links.append(("Открыть в чате", f"https://t.me/{username}/{message_id}"))

        chat_id_str = str(chat_id)
        if chat_id_str.startswith("-100"):
            internal_id = chat_id_str[4:]
            if internal_id.isdigit():
                links.append(("Открыть (t.me/c)", f"https://t.me/c/{internal_id}/{message_id}"))

        links.append(("Открыть в Telegram", f"tg://openmessage?chat_id={chat_id}&message_id={message_id}"))

        deduped: list[tuple[str, str]] = []
        seen_urls: set[str] = set()
        for label, url in links:
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            deduped.append((label, url))
        return deduped

    def _format_html_links(self, links: list[tuple[str, str]]) -> str:
        if not links:
            return ""
        return " | ".join(f'<a href="{escape(url, quote=True)}">{escape(label)}</a>' for label, url in links)

    def _is_hidden_deleted_command(self, text: str) -> bool:
        raw = (text or "").strip().lower()
        if not raw:
            return False
        return (
            raw.startswith(".muz")
            or raw.startswith(".weather")
            or raw.startswith(".mute")
            or raw.startswith(".unmute")
        )

    async def _send_message_media_assets(
        self,
        *,
        chat_id: int,
        source_chat_id: int,
        source_message_id: int,
        assets: list[MediaAsset],
        max_items: int = 4,
    ) -> int:
        if not self.bot_client:
            return 0
        sent = 0
        for asset in assets:
            if sent >= max_items:
                break
            caption = f"{asset.media_type}: {source_chat_id}/{source_message_id}"
            delivered = False
            local_path = (asset.local_path or "").strip()
            if local_path:
                path = Path(local_path)
                if path.exists():
                    try:
                        await self.bot_client.send_document(chat_id, path, caption=caption)
                        delivered = True
                    except TelegramApiError as exc:
                        logger.warning("Не удалось отправить сохраненный медиа-файл: %s", exc)
                    except Exception:
                        logger.warning("Не удалось отправить сохраненный медиа-файл", exc_info=True)

            if not delivered and asset.file_id:
                try:
                    await self.bot_client.send_media_by_file_id(chat_id, asset.file_id, asset.media_type, caption=caption)
                    delivered = True
                except TelegramApiError as exc:
                    logger.warning("Не удалось отправить медиа по file_id: %s", exc)
                except Exception:
                    logger.warning("Не удалось отправить медиа по file_id", exc_info=True)

            if delivered:
                sent += 1
        return sent

    async def _send_media_file_ids(
        self,
        *,
        chat_id: int,
        source_chat_id: int,
        source_message_id: int,
        media_items: list[dict[str, str]],
        max_items: int = 4,
    ) -> int:
        if not self.bot_client:
            return 0
        sent = 0
        for item in media_items:
            if sent >= max_items:
                break
            file_id = (item.get("file_id") or "").strip()
            media_type = (item.get("media_type") or "media").strip()
            local_path = (item.get("local_path") or "").strip()
            if not file_id:
                continue
            caption = f"{media_type}: {source_chat_id}/{source_message_id}"
            delivered = False
            if local_path:
                try:
                    local_file = Path(local_path)
                    if local_file.exists():
                        await self.bot_client.send_document(chat_id, local_file, caption=caption)
                        delivered = True
                except TelegramApiError as exc:
                    logger.warning("Не удалось отправить кэш-медиа локально: %s", exc)
                except Exception:
                    logger.warning("Не удалось отправить кэш-медиа локально", exc_info=True)
            if not delivered:
                try:
                    await self.bot_client.send_media_by_file_id(chat_id, file_id, media_type, caption=caption)
                    delivered = True
                except TelegramApiError as exc:
                    logger.warning("Не удалось отправить кэш-медиа по file_id: %s", exc)
                except Exception:
                    logger.warning("Не удалось отправить кэш-медиа по file_id", exc_info=True)
            if delivered:
                sent += 1
        return sent

    async def _notify_deleted_events(self, session: AsyncSession, config: AppConfig, update: dict[str, Any]) -> None:
        if not self.bot_client:
            return
        payload = update.get(DELETED_NOTIFICATION_KEY)
        if not payload:
            return
        conn_id = payload.get("business_connection_id")
        target_chat_id: int | None = None
        if conn_id:
            conn = await get_business_connection(session, conn_id)
            if conn and conn.is_enabled:
                if is_owner(conn.user_id, self.settings) or await is_user_permitted(session, conn.user_id, "view_deleted", self.settings):
                    target_chat_id = conn.user_chat_id or conn.user_id
        if not conn_id or target_chat_id is None or target_chat_id != conn.user_id:
            return
        notify_chat_id = target_chat_id
        chat = payload.get("chat") or {}
        chat_id = chat.get("id") or payload.get("chat_id")
        chat_username = chat.get("username")
        message_ids = payload.get("message_ids") or []
        if chat_id is None:
            return
        try:
            chat_id_int = int(chat_id)
        except (TypeError, ValueError):
            return
        for mid in message_ids:
            try:
                mid_int = int(mid)
            except (TypeError, ValueError):
                continue
            cache_key = (conn_id, chat_id_int, mid_int)
            cache_entry_raw = self.recent_message_cache.get(cache_key)
            cache_entry = cache_entry_raw if isinstance(cache_entry_raw, dict) else {}
            cache_used_for_delete = bool(cache_entry.get("used_for_delete"))
            cached_text = str(cache_entry.get("text") or "").strip()
            cached_username = str(cache_entry.get("chat_username") or "").strip()
            cached_media_items = cache_entry.get("media_items") or []
            if not isinstance(cached_media_items, list):
                cached_media_items = []
            if cache_used_for_delete:
                cached_media_items = []
            log_item = await session.scalar(select(MessageLog).where(MessageLog.chat_id == chat_id_int, MessageLog.telegram_message_id == mid_int))
            if log_item and log_item.business_connection_id != conn_id:
                continue
            assets: list[MediaAsset] = []
            if log_item is not None:
                assets = list(
                    await session.scalars(
                        select(MediaAsset).where(MediaAsset.message_id == log_item.id).order_by(MediaAsset.id.asc())
                    )
                )
            txt = "Есть только отметка об удалении. Содержимого в архиве нет."
            if log_item and log_item.text_content:
                txt = log_item.text_content
            elif assets:
                txt = "удалено сообщение с медиа (файлы отправлены ниже)"
            elif cached_text:
                txt = cached_text
            elif cached_media_items:
                txt = "удалено сообщение с медиа (файлы отправлены ниже)"
            if self._is_hidden_deleted_command(cached_text) or self._is_hidden_deleted_command((log_item.text_content or "") if log_item else ""):
                continue
            log_chat = (log_item.raw_event or {}).get("chat") if log_item and isinstance(log_item.raw_event, dict) else {}
            log_username = (log_chat or {}).get("username") if isinstance(log_chat, dict) else None
            effective_username = chat_username or log_username or cached_username

            # Sender info
            sender_name = ""
            if log_item:
                sender_name = (log_item.from_username or "").strip()
            if not sender_name:
                cached_from = cache_entry.get("from_name") or ""
                sender_name = str(cached_from).strip()

            # Chat title
            chat_title = ""
            if log_item:
                chat_title = (log_item.chat_title or "").strip()
            if not chat_title:
                cached_chat_title = str(cache_entry.get("chat_title") or "").strip()
                chat_title = cached_chat_title
            if not chat_title and effective_username:
                chat_title = f"@{effective_username.lstrip('@')}"

            # Message time
            msg_time = ""
            if log_item and log_item.message_date:
                try:
                    aware = log_item.message_date if log_item.message_date.tzinfo else log_item.message_date.replace(tzinfo=timezone.utc)
                    msg_time = aware.strftime("%H:%M")
                except Exception:
                    pass

            # Direction arrow
            direction = (log_item.direction or "incoming") if log_item else "incoming"
            dir_arrow = "→" if direction == "outgoing" else "←"

            link_html = self._format_html_links(self._build_deleted_message_links(chat_id_int, mid_int, effective_username))
            media_count = len(assets) if assets else len(cached_media_items)

            # Build header line: who, from which chat, at what time
            header_parts = []
            if sender_name:
                header_parts.append(escape(sender_name))
            if chat_title:
                header_parts.append(f"в <b>{escape(chat_title)}</b>")
            if msg_time:
                header_parts.append(f"в {msg_time}")
            header_line = f"{dir_arrow} {' '.join(header_parts)}" if header_parts else f"чат <code>{chat_id_int}</code>"

            # Build meta line
            meta_parts = [f"msg <code>{mid_int}</code>"]
            if media_count:
                media_emoji = "📎" if media_count == 1 else "📎"
                meta_parts.append(f"{media_emoji} медиа: <b>{media_count}</b>")
            if link_html:
                meta_parts.append(link_html)
            meta_line = " · ".join(meta_parts)

            await self._safe_send(
                notify_chat_id,
                (
                    f"🗑 <b>Удалено</b> — {header_line}\n"
                    f"<i>{meta_line}</i>\n\n"
                    f"<blockquote>{escape(txt[:900])}</blockquote>"
                ),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            if assets:
                await self._send_message_media_assets(
                    chat_id=notify_chat_id,
                    source_chat_id=chat_id_int,
                    source_message_id=mid_int,
                    assets=assets,
                )
            elif cached_media_items:
                await self._send_media_file_ids(
                    chat_id=notify_chat_id,
                    source_chat_id=chat_id_int,
                    source_message_id=mid_int,
                    media_items=cached_media_items,
                )
                cache_entry["used_for_delete"] = True
                self.recent_message_cache[cache_key] = cache_entry

    def _inline_diff(self, old_text: str, new_text: str) -> str:
        if old_text == new_text:
            return escape(new_text)
        p = 0
        m = min(len(old_text), len(new_text))
        while p < m and old_text[p] == new_text[p]:
            p += 1
        oe = len(old_text)
        ne = len(new_text)
        while oe > p and ne > p and old_text[oe - 1] == new_text[ne - 1]:
            oe -= 1
            ne -= 1
        return (
            f"{escape(old_text[:p])}"
            f"{('<s>' + escape(old_text[p:oe]) + '</s>') if old_text[p:oe] else ''}"
            f"{('<b>' + escape(new_text[p:ne]) + '</b>') if new_text[p:ne] else ''}"
            f"{escape(old_text[oe:])}"
        )

    async def _build_logs_text(self, session: AsyncSession) -> str:
        ids = await get_user_connection_ids(session, self.settings.owner_user_id)
        logs = list(await session.scalars(select(MessageLog).where(
            MessageLog.business_connection_id.in_(ids)
        ).order_by(MessageLog.id.desc()).limit(10)))
        if not logs:
            return "Логи\n----\nАрхив пока пуст."
        lines = ["Логи", "----", "Последние 10 сообщений:", ""]
        for i, item in enumerate(logs, start=1):
            state = "УДАЛЕНО" if item.deleted else "АКТИВНО"
            txt = (item.text_content or "<медиа/без текста>").replace("\n", " ")[:90]
            lines.append(f"{i}. chat={item.chat_id} msg={item.telegram_message_id} статус={state}")
            lines.append(f"   текст={txt}")
        return "\n".join(lines)

    async def _handle_archive_command(self, session: AsyncSession, chat_id: int, user_id: int, text: str) -> None:
        parts = text.split(maxsplit=2)
        if len(parts) >= 3 and parts[1].lower() in {"on", "off"}:
            if not is_owner(user_id, self.settings):
                await self._safe_send(chat_id, "Управлять хранилищами может только владелец.")
                return
            source_name = parts[2].strip()
            try:
                target = await set_archive_target(
                    session,
                    source_name=source_name,
                    enabled=parts[1].lower() == "on",
                    actor_user_id=user_id,
                )
            except ValueError as exc:
                await self._safe_send(chat_id, str(exc))
                return
            await self._safe_send(
                chat_id,
                f"Локальный архив на «{target.source_name}»: {'включён' if target.enabled else 'выключен'}.",
            )
            return

        summary = await archive_summary(session)
        targets = list(await session.scalars(select(AgentArchiveTarget).order_by(AgentArchiveTarget.source_name.asc())))
        active = [item.source_name for item in targets if item.enabled]
        await self._safe_send(
            chat_id,
            (
                "Архив XASS\n"
                f"Сообщений: {summary['messages']}\n"
                f"Удалённых: {summary['deleted']}\n"
                f"Медиа в индексе: {summary['media']}\n"
                f"ПК-хранилища: {', '.join(active) if active else 'не выбраны'}\n\n"
                "Управление:\n"
                "/archive on ИМЯ_АГЕНТА\n"
                "/archive off ИМЯ_АГЕНТА\n\n"
                "Полная переписка доступна в Mini App → Инструменты → Архив переписки. "
                "Удаления приходят только для диалогов Telegram Business, доступных подключённому боту."
            ),
        )

    async def _history_ids(self, session, user_id, chat_id):
        if not user_id or user_id != chat_id or not await is_user_permitted(
            session, user_id, "view_deleted", self.settings
        ):
            return []
        return await get_user_connection_ids(session, user_id)

    async def _handle_chats_command(self, session: AsyncSession, chat_id: int, user_id: int | None = None) -> None:
        if user_id != chat_id:
            return
        ids = await self._history_ids(session, user_id, chat_id)
        rows = list(await session.scalars(select(MessageLog).where(
            MessageLog.business_connection_id.in_(ids)
        ).order_by(MessageLog.id.desc()).limit(1000)))

        chats: dict[int, dict[str, Any]] = {}
        for row in rows:
            item = chats.setdefault(
                row.chat_id,
                {"title": row.chat_title or row.from_username or str(row.chat_id), "count": 0, "deleted": 0},
            )
            item["count"] += 1
            item["deleted"] += int(bool(row.deleted))
        if not chats:
            await self._safe_send(chat_id, "Архив переписки пока пуст.")
            return
        lines = ["Диалоги XASS", ""]
        for source_chat_id, item in list(chats.items())[:30]:
            lines.append(
                f"{item['title']} · {item['count']} сообщений · удалено {item['deleted']}\n"
                f"/chat {source_chat_id}"
            )
        lines.append("\nВ Mini App доступен поиск, пузырьки переписки и история правок.")
        await self._safe_send(chat_id, "\n\n".join(lines))

    async def _handle_chat_history_command(self, session: AsyncSession, chat_id: int, text: str, user_id: int | None = None) -> None:
        parts = text.split()
        if len(parts) != 2:
            await self._safe_send(chat_id, "Использование: /chat <chat_id>. Список: /chats")
            return
        try:
            source_chat_id = int(parts[1])
        except ValueError:
            await self._safe_send(chat_id, "chat_id должен быть числом. Список: /chats")
            return

        if user_id != chat_id:
            return
        ids = await self._history_ids(session, user_id, chat_id)
        rows = list(await session.scalars(select(MessageLog).where(
            MessageLog.chat_id == source_chat_id, MessageLog.business_connection_id.in_(ids)
        ).order_by(MessageLog.id.desc()).limit(20)))
        if not rows:
            await self._safe_send(chat_id, "Диалог не найден или у вас нет к нему доступа.")
            return
        lines = [f"Последние сообщения · {rows[0].chat_title or source_chat_id}", ""]
        for row in reversed(rows):
            direction = "→" if row.direction == "outgoing" else "←"
            deleted = " [УДАЛЕНО]" if row.deleted else ""
            stamp = (row.message_date or row.created_at).strftime("%d.%m %H:%M")
            body = (row.text_content or "<медиа/без текста>").replace("\n", " ")[:500]
            lines.append(f"{stamp} {direction}{deleted}\n{body}")
        await self._safe_send(chat_id, "\n\n".join(lines)[:4000])

    async def _handle_deleted_history_command(self, session: AsyncSession, chat_id: int, user_id: int | None = None) -> None:
        if user_id != chat_id:
            return
        ids = await self._history_ids(session, user_id, chat_id)
        stmt = select(MessageLog).where(MessageLog.deleted.is_(True),
                                         MessageLog.business_connection_id.in_(ids)).order_by(
                                             MessageLog.id.desc()).limit(20)

        rows = list(await session.scalars(stmt))
        if not rows:
            await self._safe_send(chat_id, "Удалённых сообщений в вашем доступном Business‑архиве пока нет.")
            return
        lines = ["Последние удалённые сообщения", ""]
        for row in rows:
            stamp = (row.deleted_at or row.updated_at).strftime("%d.%m %H:%M")
            body = (row.text_content or "<медиа/без текста>").replace("\n", " ")[:350]
            lines.append(f"{stamp} · {row.chat_title or row.chat_id}\n{body}\n/chat {row.chat_id}")
        await self._safe_send(chat_id, "\n\n".join(lines)[:4000])

    async def _handle_media_command(self, session: AsyncSession, chat_id: int, text: str) -> None:
        if not is_owner(chat_id, self.settings):
            return
        parts = text.split()
        if len(parts) != 3:
            await self._safe_send(chat_id, "Использование: /media <chat_id> <message_id>")
            return
        try:
            source_chat_id = int(parts[1])
            source_message_id = int(parts[2])
        except ValueError:
            await self._safe_send(chat_id, "chat_id и message_id должны быть числами.")
            return
        ids = await get_user_connection_ids(session, chat_id)
        log = await session.scalar(select(MessageLog).where(
            MessageLog.chat_id == source_chat_id, MessageLog.telegram_message_id == source_message_id,
            MessageLog.business_connection_id.in_(ids)))
        if not log:
            await self._safe_send(chat_id, "Сообщение не найдено.")
            return
        assets = list(
            await session.scalars(
                select(MediaAsset).where(
                    MediaAsset.message_id == log.id,
                    MediaAsset.archive_allowed.is_(True),
                )
            )
        )
        if not assets:
            await self._safe_send(chat_id, "Для этого сообщения нет медиа.")
            return
        if not self.bot_client:
            await self._safe_send(chat_id, "BOT_TOKEN не настроен.")
            return
        sent = await self._send_message_media_assets(
            chat_id=chat_id,
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
            assets=assets,
        )
        if not sent:
            await self._safe_send(chat_id, "Медиа не удалось отправить (нет локального файла и доступа по file_id).")


    def _get_hermes_service(self) -> HermesService:
        if self.hermes_service is None:
            self.hermes_service = HermesService(
                url=getattr(self.settings, "hermes_url", "http://127.0.0.1:9119"),
                api_key=getattr(self.settings, "hermes_api_key", ""),
                enabled=getattr(self.settings, "hermes_enabled", True),
            )
        return self.hermes_service

    async def _require_xass_ai_owner(
        self,
        chat_id: int,
        user_id: int | None,
        message_id: int | None = None,
    ) -> bool:
        if is_owner(user_id, self.settings):
            return True
        await self._safe_edit_or_send(
            chat_id,
            message_id,
            "Доступ к XASS AI разрешён только владельцу.",
        )
        return False

    def _remember_xass_ai_session(self, user_id: int, session_id: str) -> None:
        normalized = str(session_id or "").strip()
        if not normalized:
            return
        self.hermes_owned_sessions.setdefault(user_id, set()).add(normalized)
        self.hermes_active_sessions[user_id] = normalized

    def _owned_xass_ai_session_ids(self, user_id: int) -> set[str]:
        return set(self.hermes_owned_sessions.get(user_id, set()))

    def _hermes_main_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "📊 Статус агента", "callback_data": "hermes:status"},
                    {"text": "📋 Сессии", "callback_data": "hermes:sessions"},
                ],
                [
                    {"text": "➕ Новая сессия", "callback_data": "hermes:new"},
                    {"text": "🎨 Сменить тему", "callback_data": "panel:themes"},
                ],
                [
                    {"text": "◀️ В главное меню", "callback_data": "panel:home"},
                ],
            ]
        }

    def _hermes_sessions_keyboard(self, sessions: list[dict[str, Any]], active_session_id: str | None) -> dict[str, Any]:
        rows: list[list[dict[str, str]]] = []
        for s in sessions[:6]:
            sid = str(s.get("id") or "")
            title = str(s.get("title") or "Сессия")[:22]
            is_active = (sid == active_session_id)
            btn_text = f"⭐ {title}" if is_active else f"💬 {title}"
            rows.append([{"text": btn_text, "callback_data": f"hermes:switch:{sid}"}])
        rows.append([
            {"text": "➕ Новая сессия", "callback_data": "hermes:new"},
            {"text": "🔄 Обновить", "callback_data": "hermes:sessions"},
        ])
        rows.append([
            {"text": "🤖 Меню XASS AI", "callback_data": "panel:hermes"},
            {"text": "◀️ В меню", "callback_data": "panel:home"},
        ])
        return {"inline_keyboard": rows}

    def _themes_keyboard(self, current_theme: str | None = None) -> dict[str, Any]:
        meta_items = [
            ("cyber", "⚡ Cyber OLED"),
            ("tokyo", "🌃 Tokyo Night"),
            ("nordic", "❄️ Nordic Frost"),
            ("matrix", "📟 Matrix"),
            ("sunset", "🌅 Sunset Amber"),
            ("glass", "💎 Liquid Glass"),
        ]
        rows: list[list[dict[str, str]]] = []
        current_lower = (current_theme or "").lower()
        row: list[dict[str, str]] = []
        for key, label in meta_items:
            text = f"✓ {label}" if key == current_lower else label
            row.append({"text": text, "callback_data": f"theme:{key}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([
            {"text": "🤖 XASS AI", "callback_data": "panel:hermes"},
            {"text": "◀️ В меню", "callback_data": "panel:home"},
        ])
        return {"inline_keyboard": rows}

    async def _send_formatted_hermes_reply(
        self,
        chat_id: int,
        header: str,
        body: str,
        footer: str = "",
        reply_markup: dict | None = None,
    ) -> None:
        full_text = f"{header}\n\n{body}"
        if footer:
            full_text += f"\n\n{footer}"

        max_len = 3800
        if len(full_text) <= max_len:
            chunks = [full_text]
        else:
            lines = full_text.split("\n")
            chunks = []
            current = ""
            for line in lines:
                if len(current) + len(line) + 1 > max_len:
                    if current:
                        chunks.append(current)
                    current = line
                else:
                    current = f"{current}\n{line}" if current else line
            if current:
                chunks.append(current)

        for i, chunk in enumerate(chunks):
            markup = reply_markup if i == len(chunks) - 1 else None
            try:
                await self._safe_send(chat_id, chunk, reply_markup=markup, parse_mode="Markdown")
            except Exception:
                await self._safe_send(chat_id, chunk, reply_markup=markup, parse_mode=None)

    async def _handle_hermes_prompt_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int | None,
        text: str,
    ) -> None:
        if not await self._require_xass_ai_owner(chat_id, user_id):
            return
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            help_msg = (
                "🤖 *XASS AI*\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                "Интеллектуальный агент для кодинга, задач и системного анализа.\n\n"
                "💡 *Использование:*\n"
                "`/ai <ваш запрос>`\n\n"
                "📌 *Примеры:*\n"
                "• `/ai проверь статус и нагрузку сервера`\n"
                "• `/ai напиши python скрипт для парсинга RSS`\n"
                "• `/ai помоги оптимизировать SQL запрос`\n\n"
                "⚙️ *Команды управления:*\n"
                "/ai_status — проверка статуса и latency агента\n"
                "/ai_sessions — список доступных сессий\n"
                "/ai_new — начать новую сессию с чистого листа"
            )
            await self._safe_send(chat_id, help_msg, reply_markup=self._hermes_main_keyboard(), parse_mode="Markdown")
            return

        prompt = parts[1].strip()
        hermes = self._get_hermes_service()

        uid = int(user_id)
        owned_session_ids = self._owned_xass_ai_session_ids(uid)
        session_id = self.hermes_active_sessions.get(uid)
        if session_id not in owned_session_ids:
            self.hermes_active_sessions.pop(uid, None)
            session_id = None
        if not session_id:
            try:
                new_sess = await hermes.create_session(title=f"Telegram ({uid})")
                if not isinstance(new_sess, dict) or new_sess.get("mock") is True or new_sess.get("ok") is False:
                    raise RuntimeError("XASS AI не подтвердил создание сессии")
                session_id = str(new_sess.get("id") or "").strip()
                if not session_id:
                    raise RuntimeError("XASS AI не вернул ID сессии")
                self._remember_xass_ai_session(uid, session_id)
            except Exception as exc:
                logger.warning("Could not obtain session from XASS AI: %s", exc)
                await self._safe_send(
                    chat_id,
                    "⚠️ *XASS AI недоступен*\n\n"
                    f"{escape(str(exc))}\n\n"
                    "Запрос не выполнен: реальная сессия не создана.",
                    reply_markup=self._hermes_main_keyboard(),
                    parse_mode="Markdown",
                )
                return

        try:
            res = await hermes.send_prompt(session_id=session_id, prompt=prompt)
            if not isinstance(res, dict) or res.get("mock") is True or res.get("ok") is False:
                raise RuntimeError("XASS AI не подтвердил выполнение запроса")
            reply_value = res.get("response") or res.get("text")
            if not isinstance(reply_value, str) or not reply_value.strip():
                raise RuntimeError("XASS AI не подтвердил непустой ответ")
            reply_content = reply_value.strip()
            tokens = res.get("tokens_used", 0)

            footer_items = [f"Сессия: `{session_id}`"]
            if tokens:
                footer_items.append(f"Токены: {tokens}")

            footer = " • ".join(footer_items)
            header = "🤖 *XASS AI:*"
            kb = {
                "inline_keyboard": [
                    [
                        {"text": "➕ Новая сессия", "callback_data": "hermes:new"},
                        {"text": "📋 Сессии", "callback_data": "hermes:sessions"},
                    ]
                ]
            }
            await self._send_formatted_hermes_reply(chat_id, header, reply_content, footer, reply_markup=kb)
        except Exception as exc:
            logger.exception("XASS AI command error: %s", exc)
            err_msg = (
                "⚠️ *Интерактивный канал XASS AI недоступен*\n\n"
                f"Ошибка: `{escape(str(exc))}`\n\n"
                "`/ai_status` проверяет только локальный runtime на хосте backend.\n"
                "Без утверждённого WebSocket-токена и phone-to-PC транспорта запрос не выполняется."
            )
            await self._safe_send(chat_id, err_msg, reply_markup=self._hermes_main_keyboard(), parse_mode="Markdown")

    async def _handle_hermes_status_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int | None,
        message_id: int | None = None,
    ) -> None:
        if not await self._require_xass_ai_owner(chat_id, user_id, message_id):
            return
        hermes = self._get_hermes_service()
        t0 = asyncio.get_event_loop().time()
        try:
            status = await hermes.get_status()
            latency_ms = round((asyncio.get_event_loop().time() - t0) * 1000, 1)
        except Exception as exc:
            logger.warning("Error fetching XASS AI status: %s", exc)
            latency_ms = round((asyncio.get_event_loop().time() - t0) * 1000, 1)
            status = {
                "online": False,
                "enabled": hermes.enabled,
                "version": "",
                "active_model": "",
                "session_count": 0,
                "details": str(exc),
            }

        is_online = status.get("online") is True or status.get("available") is True
        status_badge = "🟢 RUNTIME ПРОВЕРЕН" if is_online else "🔴 ОФЛАЙН"
        runtime_model = status.get("active_model") or status.get("model")
        model = "XASS AI" if runtime_model else "не сообщена"
        session_count = status.get("session_count", 0)
        version = status.get("version") or "не сообщена"
        uid = int(user_id)
        curr_session = self.hermes_active_sessions.get(uid, "не выбрана")
        latency_val = status.get("latency_ms") if status.get("latency_ms") is not None else latency_ms

        text = (
            "🤖 *Статус XASS AI*\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            f"Состояние: *{status_badge}*\n"
            f"Активная модель: `{model}`\n"
            f"Всего сессий: *{session_count}*\n"
            f"Задержка (latency): `{latency_val} мс`\n"
            f"URL на хосте backend: `{hermes.url}`\n"
            f"Версия агента: `{version}`\n"
            f"Текущая сессия чата: `{curr_session}`\n"
        )
        if is_online:
            text += (
                "\n_ℹ️ Health-проверка успешна, но интерактивный канал backend/телефон "
                "не подключён без process-lifetime WebSocket-токена._"
            )
        else:
            text += (
                "\n_ℹ️ Локальный XASS AI на хосте backend недоступен; запросы не выполняются._\n"
                "_Запустите локальный runtime на 9119 или исправьте локальный URL XASS AI. "
                "Настройка телефона сама по себе не подключает AI на ПК._"
            )

        kb = {
            "inline_keyboard": [
                [
                    {"text": "➕ Новая сессия", "callback_data": "hermes:new"},
                    {"text": "📋 Сессии", "callback_data": "hermes:sessions"},
                ],
                [
                    {"text": "🔄 Обновить статус", "callback_data": "hermes:status"},
                    {"text": "🎨 Сменить тему", "callback_data": "panel:themes"},
                ],
                [
                    {"text": "◀️ В меню", "callback_data": "panel:home"},
                ],
            ]
        }
        await self._safe_edit_or_send(chat_id, message_id, text, reply_markup=kb, parse_mode="Markdown")

    async def _handle_hermes_sessions_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int | None,
        message_id: int | None = None,
    ) -> None:
        if not await self._require_xass_ai_owner(chat_id, user_id, message_id):
            return
        hermes = self._get_hermes_service()
        uid = int(user_id)
        active_sid = self.hermes_active_sessions.get(uid)
        owned_ids = self._owned_xass_ai_session_ids(uid)
        if active_sid not in owned_ids:
            self.hermes_active_sessions.pop(uid, None)
            active_sid = None
        load_error: str | None = None
        try:
            listed_sessions = await hermes.list_sessions()
            sessions = [
                item
                for item in listed_sessions
                if str(item.get("id") or "").strip() in owned_ids
            ]
        except Exception as exc:
            logger.warning("Could not list XASS AI sessions: %s", exc)
            sessions = []
            load_error = str(exc)

        lines = [
            "📋 *Сессии диалогов XASS AI*",
            "━━━━━━━━━━━━━━━━━━━━━",
        ]
        if active_sid:
            lines.append(f"⭐ Текущая активная: `{active_sid}`\n")
        else:
            lines.append("Активная сессия не выбрана.\n")

        if load_error:
            lines.append(f"⚠️ Список недоступен: `{escape(load_error)}`")
        elif not sessions:
            lines.append("Сессий пока нет. Начните новый диалог с помощью /ai_new.")
        else:
            for idx, s in enumerate(sessions[:8], start=1):
                sid = s.get("id") or ""
                title = s.get("title") or "Сессия"
                count = s.get("message_count", 0)
                marker = "⭐ " if sid == active_sid else f"{idx}. "
                lines.append(f"{marker}*{title}*\n   ID: `{sid}` • Сообщений: {count}")

        lines.append("\n_Нажмите кнопку ниже, чтобы переключить сессию, или отправьте:_ `/ai_session <id>`")
        kb = self._hermes_sessions_keyboard(sessions, active_sid)
        await self._safe_edit_or_send(chat_id, message_id, "\n".join(lines), reply_markup=kb, parse_mode="Markdown")

    async def _handle_hermes_switch_session_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int | None,
        text: str,
        message_id: int | None = None,
    ) -> None:
        if not await self._require_xass_ai_owner(chat_id, user_id, message_id):
            return
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await self._safe_send(chat_id, "Укажите ID сессии: `/ai_session <id>`", parse_mode="Markdown")
            return
        target_id = parts[1].strip()
        uid = int(user_id)
        if target_id not in self._owned_xass_ai_session_ids(uid):
            await self._safe_send(chat_id, "Сессия XASS AI с таким ID недоступна.")
            return
        try:
            available_ids = {
                str(item.get("id") or "")
                for item in await self._get_hermes_service().list_sessions()
            }
        except Exception as exc:
            await self._safe_send(
                chat_id,
                f"⚠️ Не удалось проверить сессию XASS AI: `{escape(str(exc))}`",
                parse_mode="Markdown",
            )
            return
        if target_id not in available_ids:
            await self._safe_send(chat_id, "Сессия XASS AI с таким ID не найдена.")
            return
        self.hermes_active_sessions[uid] = target_id
        msg = (
            f"✅ *Активная сессия переключена!*\n\n"
            f"ID сессии: `{target_id}`\n\n"
            "Все последующие команды `/ai <запрос>` будут направляться в эту сессию."
        )
        kb = {
            "inline_keyboard": [
                [{"text": "📋 Список сессий", "callback_data": "hermes:sessions"}],
                [{"text": "🤖 Меню XASS AI", "callback_data": "panel:hermes"}],
            ]
        }
        await self._safe_edit_or_send(chat_id, message_id, msg, reply_markup=kb, parse_mode="Markdown")

    async def _handle_hermes_new_session_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int | None,
        message_id: int | None = None,
    ) -> None:
        if not await self._require_xass_ai_owner(chat_id, user_id, message_id):
            return
        hermes = self._get_hermes_service()
        uid = int(user_id)
        now_str = datetime.now(timezone.utc).strftime("%d.%m %H:%M")
        title = f"Telegram Чат {now_str}"
        try:
            new_sess = await hermes.create_session(title=title)
            if not isinstance(new_sess, dict) or new_sess.get("mock") is True or new_sess.get("ok") is False:
                raise RuntimeError("XASS AI не подтвердил создание сессии")
            new_id = str(new_sess.get("id") or "").strip()
            if not new_id:
                raise RuntimeError("XASS AI не вернул ID сессии")
            self._remember_xass_ai_session(uid, new_id)
            text = (
                "✨ *Новая сессия XASS AI создана!*\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                f"• ID сессии: `{new_id}`\n"
                f"• Название: *{title}*\n\n"
                "Контекст диалога очищен. Теперь вы можете задавать вопросы:\n"
                "`/ai <ваш запрос>`"
            )
        except Exception as exc:
            logger.exception("Failed to create new XASS AI session: %s", exc)
            text = f"⚠️ Не удалось создать сессию XASS AI: `{escape(str(exc))}`"

        kb = {
            "inline_keyboard": [
                [{"text": "📋 К списку сессий", "callback_data": "hermes:sessions"}],
                [{"text": "🤖 Меню XASS AI", "callback_data": "panel:hermes"}],
            ]
        }
        await self._safe_edit_or_send(chat_id, message_id, text, reply_markup=kb, parse_mode="Markdown")

    async def _handle_theme_command(
        self,
        session: AsyncSession,
        config: AppConfig,
        chat_id: int,
        user_id: int | None,
        text: str,
        message_id: int | None = None,
    ) -> None:
        site_cfg_path = Path(self.settings.site_config_json_path)
        current_cfg = load_site_config(site_cfg_path)
        current_theme = current_cfg.get("theme", "cyber").lower()

        parts = text.split(maxsplit=1)
        if len(parts) >= 2 and parts[1].strip():
            candidate = parts[1].strip().lower()
            if candidate in THEMES_DATA:
                meta = THEMES_DATA[candidate]
                current_cfg["theme"] = candidate
                current_cfg["accent_color"] = meta["accent"]
                save_site_config(site_cfg_path, current_cfg)
                if user_id:
                    try:
                        append_projects_audit_log(
                            Path(self.settings.projects_audit_log_path),
                            user_id,
                            "theme_switch",
                            {"theme": candidate, "accent": meta["accent"]},
                        )
                    except Exception:
                        pass

                reply_text = (
                    f"🎨 *Тема успешно изменена на {meta['name']}!* {meta['icon']}\n"
                    "━━━━━━━━━━━━━━━━━━━━━\n"
                    f"• Описание: {meta['desc']}\n"
                    f"• Акцент: `{meta['accent']}`\n\n"
                    "✅ Новый визуальный стиль применён для мини-приложения XASS, сайта и профиля."
                )
                await self._safe_edit_or_send(
                    chat_id,
                    message_id,
                    reply_text,
                    reply_markup=self._themes_keyboard(candidate),
                    parse_mode="Markdown",
                )
                return
            else:
                valid_list = ", ".join(f"`{k}`" for k in THEMES_DATA.keys())
                err_text = (
                    f"⚠️ Неизвестная тема: `{parts[1].strip()}`\n\n"
                    f"Доступные темы: {valid_list}\n\n"
                    "Выберите тему с помощью кнопок ниже:"
                )
                await self._safe_edit_or_send(
                    chat_id,
                    message_id,
                    err_text,
                    reply_markup=self._themes_keyboard(current_theme),
                    parse_mode="Markdown",
                )
                return

        lines = [
            "🎨 *Выбор темы оформления XASS*",
            "━━━━━━━━━━━━━━━━━━━━━",
            f"Текущая тема: *{THEMES_DATA.get(current_theme, {}).get('name', current_theme)}* {THEMES_DATA.get(current_theme, {}).get('icon', '')}\n",
            "Доступные темы:",
        ]
        for key, meta in THEMES_DATA.items():
            check = "✓ " if key == current_theme else "• "
            lines.append(f"{check}{meta['icon']} *{meta['name']}* (`{key}`)\n   _{meta['desc']}_")

        lines.append("\n_Выберите тему кнопками ниже или отправьте:_ `/theme <название>`")
        await self._safe_edit_or_send(
            chat_id,
            message_id,
            "\n".join(lines),
            reply_markup=self._themes_keyboard(current_theme),
            parse_mode="Markdown",
        )

    async def _handle_hermes_or_theme_callback(
        self,
        session: AsyncSession,
        config: AppConfig,
        callback: dict[str, Any],
        data: str,
        chat_id: int | None,
        message_id: int | None,
        user_id: int | None,
    ) -> None:
        if chat_id is None:
            return

        if data.startswith("hermes:") or data == "panel:hermes":
            if not await self._require_xass_ai_owner(chat_id, user_id, message_id):
                return

        if data in ("panel:hermes", "hermes:menu"):
            text = (
                "🤖 *XASS AI*\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                "Центр управления локальным интеллектуальным агентом XASS.\n\n"
                "• Отправить запрос: `/ai <промпт>`\n"
                "• Статус и задержка: `/ai_status`\n"
                "• Сессии диалогов: `/ai_sessions`\n"
                "• Новая сессия: `/ai_new`"
            )
            await self._safe_edit_or_send(
                chat_id,
                message_id,
                text,
                reply_markup=self._hermes_main_keyboard(),
                parse_mode="Markdown",
            )
            return

        if data == "hermes:status":
            await self._handle_hermes_status_command(session, config, chat_id, user_id, message_id=message_id)
            return

        if data == "hermes:sessions":
            await self._handle_hermes_sessions_command(session, config, chat_id, user_id, message_id=message_id)
            return

        if data == "hermes:new":
            await self._handle_hermes_new_session_command(session, config, chat_id, user_id, message_id=message_id)
            return

        if data.startswith("hermes:switch:"):
            target_sid = data.split("hermes:switch:", 1)[1].strip()
            text_cmd = f"/hermes_session {target_sid}"
            await self._handle_hermes_switch_session_command(
                session, config, chat_id, user_id, text_cmd, message_id=message_id
            )
            return

        if data in ("panel:themes", "theme:menu"):
            await self._handle_theme_command(session, config, chat_id, user_id, "/theme", message_id=message_id)
            return

        if data.startswith("theme:"):
            target_theme = data.split("theme:", 1)[1].strip()
            text_cmd = f"/theme {target_theme}"
            await self._handle_theme_command(
                session, config, chat_id, user_id, text_cmd, message_id=message_id
            )
            return

    async def _safe_edit_or_send(
        self,
        chat_id: int | None,
        message_id: int | None,
        text: str,
        reply_markup: dict | None = None,
        parse_mode: str | None = None,
        disable_web_page_preview: bool = True,
    ) -> None:
        if chat_id is None or not self.bot_client:
            return
        if not self.settings.telegram_management_buttons and reply_markup and "inline_keyboard" in reply_markup:
            has_hermes_or_theme = any(
                any(
                    str(btn.get("callback_data") or "").startswith(("hermes:", "theme:", "panel:hermes", "panel:themes"))
                    for btn in row
                )
                for row in reply_markup.get("inline_keyboard", [])
            )
            if not has_hermes_or_theme:
                reply_markup = {"inline_keyboard": []}
        if message_id is not None:
            try:
                await self.bot_client.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                    disable_web_page_preview=disable_web_page_preview,
                )
                return
            except TelegramApiError as exc:
                desc = (exc.description or "").lower()
                if exc.status_code == 400 and (
                    "message is not modified" in desc
                    or "message can't be edited" in desc
                    or "message to edit not found" in desc
                ):
                    return
                logger.warning("Не удалось обновить сообщение меню: %s", exc)
                return
            except Exception:
                logger.warning("Не удалось обновить сообщение меню", exc_info=True)
                return
        await self._safe_send(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode, disable_web_page_preview=disable_web_page_preview)

    async def _safe_send(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict | None = None,
        parse_mode: str | None = None,
        disable_web_page_preview: bool = True,
        disable_notification: bool = False,
        business_connection_id: str | None = None,
    ) -> None:
        if not self.bot_client:
            return
        if not self.settings.telegram_management_buttons and reply_markup and "inline_keyboard" in reply_markup:
            has_hermes_or_theme = any(
                any(
                    str(btn.get("callback_data") or "").startswith(("hermes:", "theme:", "panel:hermes", "panel:themes"))
                    for btn in row
                )
                for row in reply_markup.get("inline_keyboard", [])
            )
            if not has_hermes_or_theme:
                reply_markup = None
        try:
            await self.bot_client.send_message(
                chat_id,
                text,
                business_connection_id=business_connection_id,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
                disable_web_page_preview=disable_web_page_preview,
                disable_notification=disable_notification,
            )
        except TelegramApiError as exc:
            logger.warning("Не удалось отправить сообщение: %s", exc)
        except Exception:
            logger.warning("Не удалось отправить сообщение", exc_info=True)

    async def _answer_callback_safe(self, callback_id: str) -> None:
        if not self.bot_client:
            return
        try:
            await self.bot_client.answer_callback_query(callback_id)
        except TelegramApiError as exc:
            desc = (exc.description or "").lower()
            if exc.status_code == 400 and ("query is too old" in desc or "query_id_invalid" in desc):
                return
            logger.warning("Не удалось подтвердить callback: %s", exc)
        except Exception:
            logger.warning("Не удалось подтвердить callback", exc_info=True)

    async def _handle_business_connection_update(
        self,
        session: AsyncSession,
        config: AppConfig,
        business_conn: dict[str, Any],
        *,
        silent: bool = False,
    ) -> None:
        conn_id = business_conn.get("id")
        user = business_conn.get("user") or {}
        user_id = user.get("id")
        user_chat_id = business_conn.get("user_chat_id") or user_id
        is_enabled = bool(business_conn.get("is_enabled"))
        can_reply = bool(business_conn.get("can_reply"))
        username = user.get("username")
        first_name = user.get("first_name") or "Пользователь"

        if not conn_id or not user_id:
            return

        is_owner_user = is_owner(user_id, self.settings)
        permitted = is_owner_user or (await is_user_permitted(session, user_id, "business", self.settings))

        if not permitted:
            if silent:
                return
            logger.warning("Неавторизованное подключение Telegram Business отклонено")
            if user_chat_id and self.bot_client:
                await self._safe_send(
                    user_chat_id,
                    "⛔ <b>Доступ ограничен</b>\n\n"
                    "У вас нет разрешения на подключение этого бота к Telegram Business.\n"
                    "Обратитесь к администратору бота для получения доступа.",
                    parse_mode="HTML",
                )
            notify_chat_id = self._notify_chat_id(config)
            if notify_chat_id and notify_chat_id != user_chat_id:
                user_label = f"@{username}" if username else f"ID {user_id}"
                await self._safe_send(
                    notify_chat_id,
                    f"⚠️ <b>Попытка подключения без доступа:</b>\n"
                    f"Пользователь: {user_label} (<code>{user_id}</code>)\n"
                    f"Чтобы выдать доступ: <code>/grant {user_id}</code>",
                    parse_mode="HTML",
                )
            return

        await upsert_business_connection(
            session,
            connection_id=conn_id,
            user_id=user_id,
            user_chat_id=user_chat_id,
            can_reply=can_reply,
            is_enabled=is_enabled,
        )

        if silent:
            return
        if is_enabled:
            if user_chat_id:
                await self._safe_send(
                    user_chat_id,
                    "✅ <b>Telegram Business подключен к XASS!</b>\n\n"
                    "Бот активен и будет отслеживать сообщения в ваших бизнес-чатах.\n"
                    "Если собеседник удалит или изменит сообщение, бот пришлёт вам копию сюда.\n\n"
                    "Команды:\n"
                    "• /deleted — список удалённых сообщений\n"
                    "• /chats — список ваших диалогов\n"
                    "• /help — справка",
                    parse_mode="HTML",
                )
            if not is_owner_user:
                notify_chat_id = self._notify_chat_id(config)
                if notify_chat_id and notify_chat_id != user_chat_id:
                    user_label = f"@{username}" if username else f"ID {user_id}"
                    await self._safe_send(
                        notify_chat_id,
                        f"📱 Делегированный пользователь {user_label} (<code>{user_id}</code>) "
                        f"подключил Telegram Business (ID <code>{conn_id}</code>).",
                        parse_mode="HTML",
                    )
        else:
            if user_chat_id:
                await self._safe_send(
                    user_chat_id,
                    "ℹ️ <b>Telegram Business отключен.</b>\n\n"
                    "Бот больше не отслеживает сообщения этого аккаунта.",
                    parse_mode="HTML",
                )
            if not is_owner_user:
                notify_chat_id = self._notify_chat_id(config)
                if notify_chat_id and notify_chat_id != user_chat_id:
                    user_label = f"@{username}" if username else f"ID {user_id}"
                    await self._safe_send(
                        notify_chat_id,
                        f"ℹ️ Делегированный пользователь {user_label} (<code>{user_id}</code>) "
                        f"отключил Telegram Business.",
                        parse_mode="HTML",
                    )

    def _extract_target_user(self, message: dict[str, Any], text: str) -> tuple[int | None, str | None, str | None, str | None]:
        reply = message.get("reply_to_message")
        if reply and isinstance(reply, dict):
            origin = reply.get("forward_origin")
            if isinstance(origin, dict):
                origin_type = origin.get("type")
                if origin_type == "user":
                    sender = origin.get("sender_user") or {}
                    return sender.get("id"), sender.get("username"), sender.get("first_name"), None
                if origin_type == "hidden_user":
                    return None, None, None, "Пользователь скрыл профиль при пересылке. Укажите числовой ID: /grant <user_id>"
                if origin_type in ("chat", "channel"):
                    return None, None, None, "Это пересылка из канала/чата. Укажите числовой ID пользователя: /grant <user_id>"
            fwd_user = reply.get("forward_from")
            if isinstance(fwd_user, dict) and fwd_user.get("id"):
                return fwd_user.get("id"), fwd_user.get("username"), fwd_user.get("first_name"), None
            from_user = reply.get("from")
            if isinstance(from_user, dict) and from_user.get("id"):
                return from_user.get("id"), from_user.get("username"), from_user.get("first_name"), None

        parts = text.split()
        if len(parts) >= 2:
            token = parts[1].strip()
            if token.isdigit():
                return int(token), None, None, None
            if token.startswith("@"):
                return None, token.lstrip("@"), None, None

        return None, None, None, "Укажите пользователя числовым ID или ответом на пересланное сообщение."

    async def _handle_grant_command(self, session: AsyncSession, message: dict[str, Any], text: str, chat_id: int, caller_user_id: int) -> None:
        if not (is_owner(caller_user_id, self.settings) or caller_user_id in self.settings.admin_user_ids):
            await self._safe_send(chat_id, "⛔ Выдавать доступ может только владелец бота.")
            return

        target_user_id, target_username, target_first_name, err = self._extract_target_user(message, text)
        if err and not target_user_id and not target_username:
            await self._safe_send(
                chat_id,
                f"ℹ️ {err}\n\n"
                "Примеры:\n"
                "• Перешлите сообщение пользователя и ответьте: <code>/grant</code>\n"
                "• По ID: <code>/grant 123456789</code>\n"
                "• Все права: <code>/grant 123456789 all</code>\n"
                "• По юзернейму: <code>/grant @username</code>",
                parse_mode="HTML",
            )
            return

        if target_user_id is None and target_username:
            target_user_id = await find_user_by_username(session, target_username)
            if not target_user_id:
                await self._safe_send(
                    chat_id,
                    f"Не удалось найти пользователя @{target_username} в истории сообщений.\n"
                    "Пожалуйста, укажите числовой ID пользователя (узнать его можно через @userinfobot) "
                    "или перешлите любое сообщение от него и ответьте <code>/grant</code>.",
                    parse_mode="HTML",
                )
                return

        tokens = [t.lower() for t in text.split()[1:] if not t.isdigit() and not t.startswith("@")]
        can_music = any(t in ("all", "full", "music") for t in tokens)
        can_business = True
        can_view_deleted = True
        note_tokens = [t for t in text.split()[1:] if not t.isdigit() and not t.startswith("@") and t.lower() not in ("all", "full", "music", "business", "deleted")]
        note = " ".join(note_tokens) if note_tokens else None

        grant = await grant_user_access(
            session,
            user_id=target_user_id,
            granted_by=caller_user_id,
            username=target_username,
            first_name=target_first_name,
            can_business=can_business,
            can_view_deleted=can_view_deleted,
            can_music=can_music,
            note=note,
        )

        user_desc = f"<b>{escape(target_first_name or 'Пользователь')}</b>"
        if target_username:
            user_desc += f" (@{escape(target_username)})"
        user_desc += f" · <code>{target_user_id}</code>"

        perms = ["📱 Telegram Business", "🗑 Чтение удалённых сообщений"]
        if can_music:
            perms.append("🎵 Музыка")

        await self._safe_send(
            chat_id,
            (
                f"✅ <b>Доступ успешно выдан!</b>\n\n"
                f"👤 {user_desc}\n"
                f"🔑 <b>Разрешения:</b> {', '.join(perms)}\n\n"
                f"📌 <b>Инструкция для пользователя:</b>\n"
                f"1. Открыть бота и нажать /start\n"
                f"2. В Telegram: <i>Настройки → Telegram Business → Чат-боты</i>\n"
                f"3. Добавить этого бота\n"
                f"После этого удалённые сообщения из бизнес-чатов будут приходить пользователю сюда."
            ),
            parse_mode="HTML",
        )

        try:
            await self._safe_send(
                target_user_id,
                (
                    "🎉 <b>Вам выдан доступ к XASS!</b>\n\n"
                    "Вы можете подключить бота к вашему аккаунту для отслеживания удалённых сообщений:\n"
                    "1. Откройте <i>Настройки Telegram → Telegram Business → Чат-боты</i>\n"
                    "2. Добавьте этого бота\n"
                    "3. Нажмите /start для просмотра команд."
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

    async def _handle_revoke_command(self, session: AsyncSession, message: dict[str, Any], text: str, chat_id: int, caller_user_id: int) -> None:
        if not (is_owner(caller_user_id, self.settings) or caller_user_id in self.settings.admin_user_ids):
            await self._safe_send(chat_id, "⛔ Отзывать доступ может только владелец бота.")
            return

        target_user_id, target_username, _, _ = self._extract_target_user(message, text)
        if target_user_id is None and target_username:
            target_user_id = await find_user_by_username(session, target_username)

        if not target_user_id:
            await self._safe_send(
                chat_id,
                "Использование:\n"
                "• Ответом на сообщение пользователя: <code>/revoke</code>\n"
                "• По ID: <code>/revoke &lt;user_id&gt;</code>\n"
                "• Список пользователей: <code>/access</code>",
                parse_mode="HTML",
            )
            return

        revoked = await revoke_user_access(session, target_user_id)
        if revoked:
            await self._safe_send(
                chat_id,
                f"🚫 <b>Доступ отозван</b> для пользователя <code>{target_user_id}</code>.",
                parse_mode="HTML",
            )
            try:
                await self._safe_send(
                    target_user_id,
                    "ℹ️ Ваш доступ к боту XASS был отозван администратором.",
                )
            except Exception:
                pass
        else:
            await self._safe_send(chat_id, f"Пользователь <code>{target_user_id}</code> не найден в списке доступов.", parse_mode="HTML")

    async def _handle_access_command(self, session: AsyncSession, chat_id: int, caller_user_id: int) -> None:
        if not (is_owner(caller_user_id, self.settings) or caller_user_id in self.settings.admin_user_ids):
            await self._safe_send(chat_id, "⛔ Эта команда доступна только владельцу бота.")
            return

        grants = await list_all_grants(session)
        if not grants:
            await self._safe_send(
                chat_id,
                "👥 <b>Управление доступом</b>\n\n"
                "Список выданных доступов пока пуст.\n\n"
                "Чтобы выдать доступ:\n"
                "• Перешлите сообщение пользователя и ответьте <code>/grant</code>\n"
                "• Либо введите <code>/grant &lt;user_id&gt;</code>",
                parse_mode="HTML",
            )
            return

        from app.models import BusinessConnection
        lines = ["👥 <b>Выданные доступы к XASS:</b>\n"]
        buttons = []
        for g in grants:
            status_emoji = "🟢" if g.is_active else "🔴"
            status_text = "активен" if g.is_active else "отозван"
            u_name = f"@{g.username}" if g.username else (g.first_name or f"ID {g.user_id}")

            conns = list(await session.scalars(select(BusinessConnection).where(BusinessConnection.user_id == g.user_id, BusinessConnection.is_enabled.is_(True))))
            conn_status = f"🟢 Подключен ({len(conns)} шт.)" if conns else "⚪ Не подключен"

            perms = []
            if g.can_business:
                perms.append("Business")
            if g.can_view_deleted:
                perms.append("Удалённые")
            if g.can_music:
                perms.append("Музыка")

            lines.append(
                f"{status_emoji} <b>{escape(str(u_name))}</b> (<code>{g.user_id}</code>)\n"
                f"   • Статус: {status_text}\n"
                f"   • Права: {', '.join(perms) or 'нет'}\n"
                f"   • Telegram Business: {conn_status}"
            )
            if g.is_active:
                buttons.append([{"text": f"🚫 Отозвать {u_name}", "callback_data": f"grant:revoke:{g.user_id}"}])

        lines.append("\nКоманды: <code>/grant &lt;user_id&gt;</code> | <code>/revoke &lt;user_id&gt;</code>")
        keyboard = {"inline_keyboard": buttons} if buttons else None
        await self._safe_send(chat_id, "\n".join(lines), parse_mode="HTML", reply_markup=keyboard)

    async def _send_delegated_user_guide(self, chat_id: int, user_id: int) -> None:
        await self._safe_send(
            chat_id,
            (
                "👋 <b>XASS — Сервис чтения удалённых сообщений</b>\n\n"
                "Вам предоставлен доступ к боту.\n\n"
                "📱 <b>Подключение Telegram Business:</b>\n"
                "1. Откройте <i>Настройки Telegram → Telegram Business → Чат-боты</i>\n"
                "2. Добавьте этого бота в качестве чат-бота\n"
                "3. Выберите нужные чаты (все или только личные)\n\n"
                "💡 После подключения бот автоматически сохраняет историю ваших бизнес-чатов. "
                "Если собеседник удалит или отредактирует сообщение, бот пришлёт вам точный текст и медиафайлы прямо в этот диалог.\n\n"
                "📋 <b>Доступные команды:</b>\n"
                "• /deleted — последние удалённые сообщения\n"
                "• /chats — список ваших бизнес-диалогов\n"
                "• /chat &lt;id&gt; — история конкретного диалога\n"
                "• /help — эта справка"
            ),
            parse_mode="HTML",
        )

