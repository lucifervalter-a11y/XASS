import asyncio
import base64
import binascii
import hmac
import ipaddress
import logging
import os
import re
import signal
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot_api import TelegramBotClient
from app.services.integration_route import MESSAGES as ROUTE_MESSAGES, Route, RouteError
from app.config import Settings, get_settings
from app.db import SessionLocal, get_session, init_db
from app.poller import PollStatus, telegram_polling_loop
from app.server_migration_api import build_router as build_server_migration_router
from app.music_api import build_router as build_music_router
from app.inbox_api import build_router as build_inbox_router
from app.native_api import build_router as build_native_router, consume_native_proof
from app.native_dashboard_api import build_router as build_native_dashboard_router
from app.music_storage_api import build_router as build_music_storage_router
from app.hermes_api import build_router as build_hermes_router
from app.continuity_api import build_router as build_continuity_router
from app.continuity_api import Relay, build_pc_router
from app.model_api import build_router as build_model_router
from app.discord_interactions import build_router as build_discord_router
from app.music_curation_api import build_router as build_music_curation_router
from app.schemas import (
    AgentPairClaimPayload,
    AgentPairClaimResponse,
    ExternalNowPlayingPayload,
    HeartbeatPayload,
    HeartbeatResponse,
    status_only_heartbeat,
)
from app.scheduler import offline_check_loop
from app.enums import SaveMode
from app.models import AgentCommand, AgentCredential, AgentStateSnapshot, AppConfig, HeartbeatSource, MediaAsset, MessageLog, MessageRevision, PinnedConversation
from app.services.agent_commands import (
    DANGEROUS_AGENT_COMMANDS,
    SENSITIVE_AGENT_COMMANDS,
    acknowledge_agent_commands,
    cancel_agent_command,
    deliver_agent_commands,
    enqueue_agent_command,
    list_agent_commands,
    latest_agent_commands,
)
from app.services.agent_connection import build_connection_profile, normalize_server_origin
from app.services.agent_lifecycle import AgentDetachedError, detach_agent, ensure_agent_attached
from app.services.agent_archive import archive_events_after, archive_summary, archive_target_map, is_archive_target, set_archive_target
from app.services.agent_installer import (
    build_installer_manifest,
    get_agent_installer,
    installer_public_info,
    issue_installer_ticket,
    verify_installer_ticket,
)
from app.services.agent_pairing import (
    authenticate_agent_api_key,
    claim_pair_code_and_issue_key,
    dump_e2e_public_jwk,
    issue_pair_code,
    require_explicit_global_agent_key,
    revoke_active_pair_codes,
)
from app.services.agent_updates import build_agent_package, build_update_manifest
from app.services.agent_workspace import (
    AssetUploadTooLarge,
    delete_asset as delete_workspace_asset,
    latest_screenshot,
    load_asset as load_workspace_asset,
    normalize_remote_location,
    read_asset_body,
    read_bounded_body,
    safe_workspace_filename,
    store_asset as store_workspace_asset,
)
from app.services.app_config import (
    cycle_save_mode,
    get_or_create_app_config,
    list_admin_actions,
    list_recent_admin_actions,
    log_admin_action,
    parse_time_range,
    set_away_for_minutes,
    set_away_message,
    set_away_mode,
    set_away_schedule,
    set_quiet_hours_window,
    set_save_mode,
    set_service_base_url,
    toggle_away_mode,
    toggle_quiet_hours,
)
from app.services.bot_identity import load_cached_bot_username, normalize_bot_username, save_cached_bot_username
from app.services.backup_crypto import decrypt_backup, encrypt_backup
from app.services.conversation_avatar_cache import (
    load_cached_avatar,
    mark_avatar_missing,
    missing_cache_is_fresh,
    store_cached_avatar,
)
from app.services.heartbeat import device_lists, is_quiet_hours, list_sources, process_heartbeat
from app.services.miniapp import MiniAppUser, authenticate as miniapp_authenticate
from app.services.worker_status import snapshot as worker_snapshot
from app.services.message_logging import forwarded_from_label
from app.services.pwa_auth import (
    COOKIE_NAME as PWA_COOKIE_NAME,
    SESSION_AGE_SEC as PWA_SESSION_AGE_SEC,
    authenticate_session as pwa_authenticate_session,
    authenticate_telegram_login as pwa_authenticate_login,
    issue_session as issue_pwa_session,
    issue_vk_connect_proof,
    rotate_session_generation,
    _session_generation,
    verify_vk_connect_proof,
)
from app.services.pwa_action_proofs import consume_action_proof, issue_action_proof
from app.range_guard import SingleRangeGuard
from app.services.passkeys import (
    authentication_options as passkey_authentication_options,
    complete_authentication as passkey_complete_authentication,
    complete_registration as passkey_complete_registration,
    count_credentials as passkey_count_credentials,
    delete_credential as passkey_delete_credential,
    list_credentials as passkey_list_credentials,
    rename_credential as passkey_rename_credential,
    registration_options as passkey_registration_options,
    transaction_owner as passkey_transaction_owner,
)
from app.services.pwa_pairing import PwaPairingError, consume_pwa_pair_token, issue_pwa_pair_token
from app.services.monitoring import collect_server_metrics, collect_systemd_statuses
from app.services.control_status import (
    agent_attention as _agent_attention,
    canonical_web_app_url,
    public_site_status as _public_site_status,
    source_is_online,
    summarize_control_status,
)
from app.services.music_card import build_music_card, build_search_links, fallback_music_card
from app.services.notifications import (
    EVENT_TYPES as NOTIFICATION_EVENT_TYPES,
    emit_notification,
    list_notifications,
    list_preferences as list_notification_preferences,
    mark_all_read as mark_all_notifications_read,
    notification_json,
    notification_review_groups,
    save_preference as save_notification_preference,
    set_notification_status,
    unread_notification_count,
)
from app.services.profile_editor import (
    ensure_profile_exists,
    load_profile,
    normalize_profile,
    save_profile,
    save_profile_with_backup,
    validate_http_url,
)
from app.services.quotes_store import add_quote, delete_quote, ensure_quotes_exists, load_quotes, move_quote, normalize_quotes, save_quotes, update_quote
from app.services.qr_codes import connection_profile_svg
from app.services.restart_notice import clear_restart_notice, get_restart_notice, save_restart_notice
from app.services.scenarios_store import all_scenarios, delete_scenario, find_scenario, normalize_scenarios, save_scenarios, upsert_scenario
from app.services.scenario_runner import execute_scenario, finish_scenario, scenario_is_dangerous, try_start_scenario
from app.services.rules_store import delete_rule, load_rules, normalize_rule, save_rules, upsert_rule
from app.services.timeline import timeline_items
from app.services.profile_runtime import set_profile_now_playing_source, sync_profile_now_playing_from_heartbeat, update_profile_discord, update_profile_now_playing_external
from app.services.projects_store import (
    SITE_WIDGETS,
    append_audit_log as append_projects_audit_log,
    backup_json_file,
    create_project_id,
    ensure_projects_exists,
    ensure_site_config_exists,
    load_projects,
    load_site_config,
    move_sort,
    normalize_project,
    normalize_projects,
    project_url,
    normalize_site_config,
    save_projects,
    save_site_config,
)
from app.services.updater import get_update_status, restart_service, rollback as rollback_update, run_update
from app.services.web_push import push_configured, remove_subscription as remove_web_push_subscription, save_subscription as save_web_push_subscription
from app.storage import ensure_data_dirs
from app.telegram_handler import TelegramUpdateHandler

from sqlalchemy import case, func, select

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s | %(message)s")
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

APP_VERSION = "0.22.0"

settings = get_settings()


def _configured_telegram(config):
    if not config.bot_token:
        return None, None
    try:
        route = Route.load("telegram", {
            "XASS_TELEGRAM_PROXY": config.xass_telegram_proxy,
            "XASS_TELEGRAM_PROXY_AUTH_FILE": config.xass_telegram_proxy_auth_file,
        })
        return TelegramBotClient(config.bot_token, route=route), None
    except RouteError as exc:
        logger.error("Telegram: %s", exc)
        return None, exc.code


bot_client, telegram_route_problem = _configured_telegram(settings)
poll_status = PollStatus(state=telegram_route_problem or "starting")
update_handler = TelegramUpdateHandler(settings, bot_client)
conversation_avatar_fetch_slots = asyncio.Semaphore(3)


def _restart_notice_chat_candidates(primary_chat_id: Any) -> list[int]:
    candidates: list[int] = []
    for value in (primary_chat_id, settings.notify_chat_id, settings.owner_user_id):
        try:
            parsed = int(value) if value is not None else 0
        except (TypeError, ValueError):
            parsed = 0
        if parsed and parsed not in candidates:
            candidates.append(parsed)
    return candidates


def _notify_chat_id(config_chat_id: int | None) -> int | None:
    if config_chat_id:
        return config_chat_id
    if settings.notify_chat_id:
        return settings.notify_chat_id
    if settings.owner_user_id:
        return settings.owner_user_id
    return None


def _verify_api_key(header_value: str | None, expected: str, reason: str) -> None:
    if not expected:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"{reason} key is not configured")
    incoming = (header_value or "").strip()
    if not hmac.compare_digest(incoming, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=f"Invalid {reason} key")


def _resolve_external_now_playing_text(payload: ExternalNowPlayingPayload) -> str:
    direct_text = (payload.text or "").strip()
    if direct_text:
        return direct_text

    artist = (payload.artist or "").strip()
    title = (payload.title or payload.track or "").strip()
    if artist and title:
        return f"{artist} - {title}"
    if title:
        return title
    return ""


async def require_setup_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if not settings.setup_api_key or settings.setup_api_key.startswith("change-me"):
        raise HTTPException(status_code=503, detail="Setup API disabled")
    _verify_api_key(x_api_key, settings.setup_api_key, "setup")


class WebhookSetupPayload(BaseModel):
    public_base_url: HttpUrl


class VkSaveTokenPayload(BaseModel):
    access_token: str
    user_id: int
    secret: str
    chat_id: int | None = None


class MiniSettingPayload(BaseModel):
    key: str
    value: Any = None


class MiniQuotePayload(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class MiniMovePayload(BaseModel):
    direction: str = Field(pattern="^(up|down)$")


class MiniAgentCommandPayload(BaseModel):
    command: str = Field(min_length=1, max_length=32)
    payload: dict[str, Any] | None = None
    action_proof: str = Field(default="", max_length=2048)


def _normalize_clipboard_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if "blob" in payload or payload.get("sealed"):
        blob = payload.get("blob")
        max_bytes = 64 * 1024 * 4 + 33  # UTF-8 text + magic/version, nonce and GCM tag.
        if (payload.get("sealed") is not True or not isinstance(blob, str)
                or not 44 <= len(blob) <= 4 * ((max_bytes + 2) // 3)
                or not re.fullmatch(r"[A-Za-z0-9_-]+", blob)):
            raise HTTPException(400, "Некорректный зашифрованный буфер обмена")
        try:
            decoded = base64.b64decode(blob + "=" * (-len(blob) % 4), altchars=b"-_", validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(400, "Некорректный зашифрованный буфер обмена") from exc
        if (not 33 <= len(decoded) <= max_bytes or decoded[:5] != b"XASS\x01"
                or base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") != blob):
            raise HTTPException(400, "Некорректный зашифрованный буфер обмена")
        # Validate only the envelope; the server has no key to read its content.
        # Drop any accompanying plaintext so it cannot enter the command queue.
        return {"sealed": True, "blob": blob}
    text_value = str(payload.get("text") or "")
    if len(text_value) > 64 * 1024:
        raise HTTPException(400, "Текст превышает 64 КБ")
    return {"text": text_value}


class MiniAgentDetachPayload(BaseModel):
    source_id: int = Field(gt=0)
    confirm_name: str = Field(min_length=1, max_length=128)
    action_proof: str = Field(default="", max_length=2048)


class MiniArchiveTargetPayload(BaseModel):
    enabled: bool


class MiniConversationPinPayload(BaseModel):
    pinned: bool


class MiniNotificationPreferencePayload(BaseModel):
    event_type: str = Field(min_length=1, max_length=96)
    channels: list[str] = Field(default_factory=list, max_length=3)
    priority: str = Field(default="normal", max_length=16)
    quiet_hours: bool = True


class MiniPushSubscriptionPayload(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)
    expirationTime: int | None = None
    keys: dict[str, str]


class MiniPushUnsubscribePayload(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)


class MiniDiagnosticActionPayload(BaseModel):
    action: str = Field(min_length=1, max_length=64)
    source_name: str = Field(default="", max_length=128)


class MiniAgentPairPayload(BaseModel):
    server_monitor: bool = False
    server_url: str = Field(default="", max_length=512)
    source_name: str = Field(default="", max_length=128)
    e2e_public_jwk: dict[str, Any] | None = None


class MiniPwaPairPayload(BaseModel):
    public_url: str = Field(default="", max_length=512)


class PwaPairExchangePayload(BaseModel):
    token: str = Field(min_length=32, max_length=256)


class PwaTelegramLoginPayload(BaseModel):
    id: int
    first_name: str = Field(default="", max_length=128)
    last_name: str = Field(default="", max_length=128)
    username: str = Field(default="", max_length=128)
    photo_url: str = Field(default="", max_length=1000)
    auth_date: int
    hash: str = Field(min_length=64, max_length=64)


class PasskeyStartPayload(BaseModel):
    purpose: str = Field(default="login", max_length=300)
    binding: dict[str, Any] = Field(default_factory=dict)


class PasskeyCompletePayload(BaseModel):
    transaction: str = Field(min_length=20, max_length=256)
    credential: dict[str, Any]
    name: str = Field(default="", max_length=120)


class MiniPasskeyNamePayload(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class MiniConfigBundlePayload(BaseModel):
    bundle_format: str = Field(alias="format", min_length=1, max_length=32)
    version: int = Field(ge=1, le=1)
    profile: dict[str, Any] = Field(default_factory=dict)
    projects: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    site_config: dict[str, Any] = Field(default_factory=dict)
    quotes: list[Any] = Field(default_factory=list, max_length=500)
    settings: dict[str, Any] = Field(default_factory=dict)
    scenarios: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    rules: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    notifications: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    agents: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    archive: dict[str, Any] = Field(default_factory=dict)


class MiniConfigExportPayload(BaseModel):
    passphrase: str = Field(min_length=8, max_length=256)


class MiniEncryptedConfigPayload(BaseModel):
    passphrase: str = Field(min_length=8, max_length=256)
    bundle: dict[str, Any]


class MiniScenarioPayload(BaseModel):
    id: str = Field(default="", max_length=64)
    name: str = Field(min_length=1, max_length=120)
    icon: str = Field(default="bolt", max_length=32)
    color: str = Field(default="#376dff", max_length=7)
    devices: list[str] = Field(default_factory=list, max_length=100)
    actions: list[str] = Field(min_length=1, max_length=12)
    delay_sec: int = Field(default=0, ge=0, le=3600)
    schedule: str = Field(default="", max_length=64)
    enabled: bool = True


class MiniRulePayload(BaseModel):
    id: str = Field(default="", max_length=64)
    name: str = Field(min_length=1, max_length=120)
    condition: str = Field(min_length=1, max_length=32)
    device: str = Field(default="", max_length=128)
    service: str = Field(default="", max_length=128)
    threshold: float = Field(default=0, ge=0, le=10000)
    duration_minutes: int = Field(default=0, ge=0, le=1440)
    cooldown_minutes: int = Field(default=60, ge=1, le=10080)
    priority: str = Field(default="warning", max_length=16)
    enabled: bool = True


class MiniScenarioRunPayload(BaseModel):
    action_proof: str = Field(default="", max_length=4096)


async def _require_pwa_action_proof(
    *,
    session: AsyncSession,
    user: MiniAppUser,
    telegram_init_data: str,
    action_proof: str,
    purpose: str,
    binding: dict | None = None,
) -> None:
    if miniapp_authenticate(telegram_init_data, settings) is not None:
        return
    if action_proof.startswith("xna_"):
        if await consume_native_proof(session, action_proof, user.user_id, purpose, binding, settings):
            return
        raise HTTPException(428, "Подтверждение iPhone истекло или не соответствует действию. Повторите")
    if not await passkey_count_credentials(session, user.user_id):
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail="Сначала добавьте Face ID / Passkey в разделе iPhone и веб-приложение",
        )
    # Commit the claim before restart/update/file side effects. A failed action
    # needs a new approval; never commit unrelated work from the request session.
    async with AsyncSession(bind=session.bind, expire_on_commit=False) as proof_session:
        accepted = await consume_action_proof(proof_session, action_proof, user.user_id,
                                              purpose, binding, settings)
        await proof_session.commit()
    if not accepted:
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail="Подтвердите действие через Face ID / Passkey",
        )


def _config_settings_snapshot(config: Any) -> dict[str, Any]:
    return {
        "save_mode": config.save_mode,
        "heartbeat_timeout_minutes": int(config.heartbeat_timeout_minutes),
        "quiet_hours_enabled": bool(config.quiet_hours_enabled),
        "quiet_hours_start_minute": config.quiet_hours_start_minute,
        "quiet_hours_end_minute": config.quiet_hours_end_minute,
        "away_mode_enabled": bool(config.away_mode_enabled),
        "away_mode_message": config.away_mode_message or "",
        "away_schedule_enabled": bool(config.away_schedule_enabled),
        "away_schedule_start_minute": config.away_schedule_start_minute,
        "away_schedule_end_minute": config.away_schedule_end_minute,
        "service_base_url": config.service_base_url or "",
        "iphone_shortcut_url": config.iphone_shortcut_url or "",
    }


def _backup_profile_snapshot(profile: dict[str, Any]) -> dict[str, Any]:
    excluded = {"iphone_hook_key", "vk_access_token"}
    return {key: value for key, value in profile.items() if key not in excluded}


async def _build_config_bundle(session: AsyncSession) -> dict[str, Any]:
    config = await get_or_create_app_config(session, settings)
    sources = await list_sources(session)
    archive_targets = await archive_target_map(session)
    return {
        "format": "xass-config",
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "app_version": APP_VERSION,
        "profile": _backup_profile_snapshot(load_profile(Path(settings.profile_json_path))),
        "projects": load_projects(Path(settings.projects_json_path)),
        "site_config": load_site_config(Path(settings.site_config_json_path)),
        "quotes": load_quotes(Path(settings.quotes_json_path)),
        "settings": _config_settings_snapshot(config),
        "scenarios": [item for item in all_scenarios(Path(settings.scenarios_json_path)) if not item.get("builtin")],
        "rules": load_rules(Path(settings.rules_json_path)),
        "notifications": await list_notification_preferences(session),
        "agents": [
            {
                "source_name": item.source_name,
                "source_type": item.source_type,
                "archive_enabled": bool(
                    archive_targets.get(item.source_name) and archive_targets[item.source_name].enabled
                ),
            }
            for item in sources
        ],
        "archive": {
            "targets": [name for name, item in archive_targets.items() if item.enabled],
        },
    }


def _minute_or_none(value: Any) -> int | None:
    if value in {None, ""}:
        return None
    parsed = int(value)
    if parsed < 0 or parsed >= 24 * 60:
        raise ValueError("Время в резервной копии должно быть от 0 до 1439 минут")
    return parsed


class MiniSiteProfilePayload(BaseModel):
    name: str = Field(default="", max_length=120)
    title: str = Field(default="", max_length=180)
    bio: str = Field(default="", max_length=1200)
    username: str = Field(default="", max_length=80)
    telegram_url: str = Field(default="", max_length=500)
    avatar_url: str = Field(default="", max_length=500)
    quote: str = Field(default="", max_length=500)
    stack: list[str] = Field(default_factory=list, max_length=24)
    links: list[dict[str, str]] = Field(default_factory=list, max_length=16)


class MiniSiteProjectPayload(BaseModel):
    id: str = Field(default="", max_length=100)
    title: str = Field(default="", max_length=160)
    subtitle: str = Field(default="", max_length=240)
    description: str = Field(default="", max_length=2000)
    url: str = Field(default="", max_length=500)
    status: str = Field(default="dev", max_length=32)
    year_from: int = Field(default_factory=lambda: datetime.now(timezone.utc).year, ge=1970, le=2100)
    year_to: int = Field(default_factory=lambda: datetime.now(timezone.utc).year, ge=1970, le=2100)
    tags: list[str] = Field(default_factory=list, max_length=24)
    featured: bool = False
    cover_type: str = Field(default="image", max_length=16)
    cover_src: str = Field(default="", max_length=1000)


class ProjectRevision(BaseModel):
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class MiniSiteConfigPayload(BaseModel):
    accent_color: str = Field(default="#376dff", min_length=7, max_length=7)
    widgets: list[str] = Field(default_factory=lambda: list(SITE_WIDGETS), max_length=6)


def _safe_ip_prefix(request: Request) -> str:
    raw = str(request.headers.get("x-forwarded-for") or (request.client.host if request.client else ""))
    candidate = raw.split(",", 1)[0].strip()
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        return "unknown"
    if address.version == 4:
        return str(ipaddress.ip_network(f"{address}/24", strict=False))
    return str(ipaddress.ip_network(f"{address}/64", strict=False))


async def _run_bot_post_startup() -> None:
    """Finish Telegram setup without blocking readiness of the HTTP server."""
    if bot_client is None:
        return
    identity_cache = Path(getattr(settings, "telegram_bot_identity_cache_path", "./data/telegram_bot_identity.json"))
    if not normalize_bot_username(getattr(settings, "telegram_bot_username", "")):
        cached_username = load_cached_bot_username(identity_cache)
        if cached_username:
            settings.telegram_bot_username = cached_username
            logger.info("Telegram bot username restored from local cache: @%s", cached_username)
    if not normalize_bot_username(getattr(settings, "telegram_bot_username", "")) and hasattr(bot_client, "get_me"):
        try:
            bot_identity = await bot_client.get_me()
            discovered_username = normalize_bot_username(bot_identity.get("username"))
            if discovered_username:
                settings.telegram_bot_username = discovered_username
                save_cached_bot_username(identity_cache, discovered_username)
                logger.info("Telegram bot username discovered automatically: @%s", discovered_username)
        except Exception:
            logger.warning("Failed to discover Telegram bot username", exc_info=True)
    try:
        notice = get_restart_notice(settings)
        if isinstance(notice, dict):
            reason = str(notice.get("reason") or "перезапуск").strip() or "перезапуск"
            sent = False
            for chat_id in _restart_notice_chat_candidates(notice.get("chat_id")):
                try:
                    await bot_client.send_message(chat_id, f"✅ Сервис успешно перезапущен ({reason}).")
                    sent = True
                    break
                except Exception:
                    logger.warning("Failed to deliver restart success notice to chat_id=%s", chat_id)
            if sent:
                clear_restart_notice(settings)
            else:
                logger.warning("Restart success notice retained for next startup attempt")
    except Exception:
        logger.warning("Failed to process restart success notice", exc_info=True)

    try:
        async with SessionLocal() as session:
            config = await get_or_create_app_config(session, settings)
        raw_base = (getattr(config, "service_base_url", None) or "").strip() or (settings.profile_public_url or "").strip()
        if raw_base:
            parsed = urlsplit(raw_base)
            if parsed.scheme and parsed.netloc:
                miniapp_url = f"{parsed.scheme}://{parsed.netloc}/miniapp.php"
                await bot_client.set_chat_menu_button(
                    menu_button={"type": "web_app", "text": "XASS", "web_app": {"url": miniapp_url}}
                )
                logger.info("Chat menu button set to %s", miniapp_url)
    except Exception:
        logger.warning("Failed to set chat menu button", exc_info=True)

    try:
        await bot_client.set_my_commands(
            [
                {"command": "start", "description": "Открыть XASS"},
                {"command": "webapp", "description": "Открыть мини-приложение XASS"},
                {"command": "help", "description": "Все команды (.muz, .weather…)"},
            ]
        )
        logger.info("Bot commands registered")
    except Exception:
        logger.warning("Failed to set bot commands", exc_info=True)


async def _restart_after_mini_request(chat_id: int, reason: str) -> None:
    # This background task starts only after the HTTP response has been sent.
    await asyncio.sleep(0.35)
    save_restart_notice(settings, chat_id=chat_id, reason=reason)
    try:
        await asyncio.to_thread(restart_service, settings)
    except Exception:
        logger.exception("Mini App update applied, but service restart command failed")
        mode = (settings.service_restart_mode or "systemd").strip().lower()
        if mode == "systemd" and (os.environ.get("INVOCATION_ID") or os.getppid() == 1):
            logger.warning("Sending SIGTERM for graceful shutdown")
            try:
                os.kill(os.getpid(), signal.SIGTERM)
            except Exception:
                os._exit(0)
        clear_restart_notice(settings)


async def _update_miniapp_menu_button(public_url: str) -> None:
    """Update Telegram separately so link creation never waits on its API."""
    client = bot_client
    if client is None:
        return
    try:
        await asyncio.wait_for(
            client.set_chat_menu_button(
                menu_button={
                    "type": "web_app",
                    "text": "XASS",
                    "web_app": {"url": f"{public_url}/miniapp.php"},
                }
            ),
            timeout=4.0,
        )
    except TimeoutError:
        logger.warning("Timed out updating Mini App menu button after PWA setup")
    except Exception:
        logger.warning("Failed to update Mini App menu button after PWA setup", exc_info=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global poll_status
    poll_status = PollStatus(state=telegram_route_problem or "starting")
    if Path(".migration-pending").exists() or Path("data/.migration-pending").exists():
        raise RuntimeError("Migration is staged. Stop the source server, then run deploy/migrate.py activate")
    require_explicit_global_agent_key(settings.agent_api_key, enabled=bool(getattr(settings, "agent_api_key_enabled", False)))
    ensure_data_dirs()
    for warning in settings.validate_security():
        logger.warning("SECURITY: %s", warning)
    ensure_profile_exists(Path(settings.profile_json_path))
    ensure_projects_exists(Path(settings.projects_json_path))
    ensure_site_config_exists(Path(settings.site_config_json_path))
    ensure_quotes_exists(Path(settings.quotes_json_path))
    await init_db()
    await update_handler.start()
    async with SessionLocal() as session:
        await get_or_create_app_config(session, settings)

    stop_event = asyncio.Event()
    tasks: list[asyncio.Task] = []
    tasks.append(asyncio.create_task(offline_check_loop(settings, bot_client, stop_event)))
    if settings.use_polling:
        tasks.append(
            asyncio.create_task(
                telegram_polling_loop(
                    settings=settings,
                    bot_client=bot_client,
                    update_handler=update_handler,
                    stop_event=stop_event,
                    status=poll_status,
                )
            )
        )
        logger.info("Startup mode: polling")
    else:
        logger.info("Startup mode: webhook")

    if bot_client:
        tasks.append(asyncio.create_task(_run_bot_post_startup()))
    try:
        yield
    finally:
        stop_event.set()
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        await update_handler.close()
        if bot_client:
            await bot_client.close()


app = FastAPI(
    title="Serverredus Telegram Business Control",
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(SingleRangeGuard)


@app.exception_handler(AgentDetachedError)
async def agent_detached_error(request: Request, exc: AgentDetachedError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_410_GONE, content={"detail": str(exc)}, headers={"Cache-Control": "no-store"})


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/mini/ping")
async def mini_ping() -> dict[str, Any]:
    return {"ok": True, "python": sys.version, "status": "backend running", "app_version": APP_VERSION}


@app.head("/agent/pair/claim", status_code=204)
async def status_agent_pair_support() -> Response:
    """Status clients check support before disclosing or consuming the owner's code."""
    return Response(status_code=204, headers={"X-XASS-Status-Only": "1", "X-XASS-Server-Monitor": "1",
                                               "Cache-Control": "no-store"})


@app.post("/agent/pair/claim", response_model=AgentPairClaimResponse)
async def agent_pair_claim(
    payload: AgentPairClaimPayload,
    session: AsyncSession = Depends(get_session),
) -> AgentPairClaimResponse:
    try:
        result = await claim_pair_code_and_issue_key(
            session,
            pair_code=payload.pair_code,
            status_only=payload.status_only,
            source_name=payload.source_name,
            source_type=payload.source_type,
            e2e_public_jwk=payload.e2e_public_jwk,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return AgentPairClaimResponse(
        ok=True,
        status_only=payload.status_only,
        source_name=result.source_name,
        source_type=result.source_type,
        agent_api_key=result.agent_api_key,
        issued_at=result.issued_at,
        owner_e2e_public_jwk=None if payload.status_only else result.owner_e2e_public_jwk,
    )


@app.get("/agent/update-manifest")
async def agent_update_manifest(
    request: Request,
    response: Response,
    agent_version: str = "",
    agent_revision: str = "",
    agent_distribution: str = "source",
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
) -> dict[str, Any]:
    """Desktop update checks must never consume commands or impersonate a heartbeat."""
    auth = await authenticate_agent_api_key(
        session, api_key=x_api_key, global_agent_api_key=settings.agent_api_key, global_key_enabled=bool(getattr(settings, "agent_api_key_enabled", False)),
    )
    if auth is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent key")
    if agent_distribution not in {"source", "installer"}:
        raise HTTPException(status_code=400, detail="Unknown agent distribution")
    if len(agent_version) > 128 or len(agent_revision) > 128:
        raise HTTPException(status_code=400, detail="Invalid agent version")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "X-Api-Key"
    config = await get_or_create_app_config(session, settings)
    base_url = str(request.base_url).rstrip("/")
    configured = urlsplit((config.service_base_url or settings.profile_public_url or "").strip())
    if configured.scheme in {"http", "https"} and configured.netloc:
        base_url = f"{configured.scheme}://{configured.netloc}"
    installer = agent_distribution == "installer"
    manifest = await asyncio.to_thread(
        build_installer_manifest if installer else build_update_manifest,
        settings,
        api_key=(x_api_key or "").strip(),
        base_url=base_url,
        current_version=agent_version,
        current_revision=agent_revision,
    )
    return {"ok": True, "update": None if installer else manifest,
            "installer_update": manifest if installer else None}


@app.post("/agent/heartbeat", response_model=HeartbeatResponse)
async def agent_heartbeat(
    payload: HeartbeatPayload,
    request: Request,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
) -> HeartbeatResponse:
    auth = await authenticate_agent_api_key(
        session,
        api_key=x_api_key,
        allow_status_only=payload.agent_distribution == "status-only",
        global_agent_api_key=settings.agent_api_key, global_key_enabled=bool(getattr(settings, "agent_api_key_enabled", False)),
    )
    if auth is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent key")

    # For per-agent keys we pin source_name on server side to keep identity stable.
    if auth.source_name and payload.source_name != auth.source_name:
        payload = payload.model_copy(update={"source_name": auth.source_name})
    await ensure_agent_attached(session, payload.source_name, lock=False)

    if auth.mode == "global":
        scoped_device = await session.scalar(select(AgentCredential.id).where(
            AgentCredential.source_name == payload.source_name,
            AgentCredential.status_only.is_(True), AgentCredential.is_active.is_(True),
        ))
        if scoped_device is not None:
            raise HTTPException(status_code=403, detail="Use the device's paired key")

    if payload.agent_distribution == "status-only":
        if not auth.status_only or auth.source_type != payload.source_type.value:
            raise HTTPException(status_code=403, detail="A paired custom device is required")
        try:
            status_payload = status_only_heartbeat(payload)
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid status telemetry") from None
        source, recovered, is_new = await process_heartbeat(session, status_payload)
        return HeartbeatResponse(
            source_name=source.source_name, recovered=recovered, new_source=is_new,
            server_time=datetime.now(timezone.utc), server_version=APP_VERSION,
        )

    if auth.credential_id and payload.e2e_public_jwk:
        credential = await session.get(AgentCredential, auth.credential_id)
        try:
            dumped = dump_e2e_public_jwk(payload.e2e_public_jwk)
        except ValueError:
            dumped = None
        if credential is not None and dumped and credential.e2e_public_jwk != dumped:
            credential.e2e_public_jwk = dumped
            await session.commit()

    await acknowledge_agent_commands(
        session,
        source_name=payload.source_name,
        results=payload.command_results,
    )

    config = await get_or_create_app_config(session, settings)
    source, recovered, is_new = await process_heartbeat(session, payload)
    if auth.credential_id and source.source_type == "PC_AGENT":
        from app.services.music_agent_queue import advance_agent_queue
        queue_url = canonical_web_app_url(config.service_base_url or "", settings.profile_public_url)
        queue_parts = urlsplit(queue_url)
        try:
            await advance_agent_queue(session, settings, source, f"{queue_parts.scheme}://{queue_parts.netloc}")
        except Exception as exc:
            # Music queue failures must not disconnect monitoring or updates.
            await session.rollback()
            await session.refresh(config)
            await session.refresh(source)
            logger.warning("Music queue update failed (%s)", type(exc).__name__)
    await sync_profile_now_playing_from_heartbeat(session, settings, config.heartbeat_timeout_minutes)
    if isinstance(payload.discord, dict) and payload.discord:
        update_profile_discord(settings, payload.discord)

    new_policy: dict[str, Any] = {"channels": []}
    recovered_policy: dict[str, Any] = {"channels": [], "quiet_hours": True}
    if is_new:
        _, new_policy = await emit_notification(
            session,
            event_type="agent_connected",
            title="Подключён новый агент",
            message=f"{source.source_name} · {source.source_type}",
            device=source.source_name,
            details={"source_type": source.source_type},
            dedup_key=f"agent-connected:{source.source_name}",
            cooldown_sec=86400,
        )
    if recovered:
        _, recovered_policy = await emit_notification(
            session,
            event_type="agent_recovered",
            title=f"{source.source_name} снова в сети",
            message=f"Heartbeat восстановлен: {source.last_seen_at.isoformat()}",
            device=source.source_name,
            details={"source_type": source.source_type},
            dedup_key=f"agent-recovered:{source.source_name}:{source.last_seen_at.date()}",
            cooldown_sec=300,
        )

    if is_new and bot_client and "telegram" in new_policy["channels"]:
        chat_id = _notify_chat_id(config.notify_chat_id)
        if chat_id:
            background_tasks.add_task(
                bot_client.send_message,
                chat_id,
                (
                    "Новый агент подключен к серверу.\n"
                    f"Текущее имя: {source.source_name}\n"
                    f"Тип: {source.source_type}\n"
                    "Если хотите переименовать:\n"
                    f"/pcname {source.source_name} MY_PC"
                ),
            )

    recovered_telegram = "telegram" in recovered_policy["channels"] and (
        not recovered_policy.get("quiet_hours") or not is_quiet_hours(config, settings)
    )
    if recovered and bot_client and recovered_telegram:
        chat_id = _notify_chat_id(config.notify_chat_id)
        if chat_id:
            background_tasks.add_task(
                bot_client.send_message,
                chat_id,
                (
                    "Связь восстановлена.\n"
                    f"Источник: {source.source_name}\n"
                    f"Тип: {source.source_type}\n"
                    f"Последний heartbeat: {source.last_seen_at.isoformat()}"
                ),
            )

    commands = await deliver_agent_commands(session, source_name=source.source_name)
    archive_enabled = await is_archive_target(session, source.source_name)
    archive_events = (
        await archive_events_after(session, cursor=payload.archive_cursor, limit=100)
        if archive_enabled
        else []
    )
    manifest_base_url = str(request.base_url).rstrip("/")
    configured_base_url = (config.service_base_url or settings.profile_public_url or "").strip()
    if configured_base_url:
        configured_url = urlsplit(configured_base_url)
        if configured_url.scheme and configured_url.netloc:
            manifest_base_url = f"{configured_url.scheme}://{configured_url.netloc}"
    update_manifest = await asyncio.to_thread(
        build_update_manifest,
        settings,
        api_key=(x_api_key or "").strip(),
        base_url=manifest_base_url,
        current_version=payload.agent_version,
        current_revision=payload.agent_revision,
    ) if payload.agent_distribution != "installer" else None
    installer_manifest = await asyncio.to_thread(
        build_installer_manifest,
        settings,
        api_key=(x_api_key or "").strip(),
        base_url=manifest_base_url,
        current_version=payload.agent_version,
        current_revision=payload.agent_revision,
    ) if payload.agent_distribution == "installer" else None
    available_manifest = installer_manifest if payload.agent_distribution == "installer" else update_manifest
    if available_manifest and available_manifest.get("available"):
        await emit_notification(
            session,
            event_type="update_available",
            title="Доступно обновление агента",
            message=f"Для {source.source_name} доступна версия {available_manifest.get('version') or 'новее'}",
            device=source.source_name,
            details={"version": available_manifest.get("version"), "revision": available_manifest.get("revision")},
            dedup_key=f"update-available:{source.source_name}:{available_manifest.get('revision') or available_manifest.get('version')}",
            cooldown_sec=86400,
        )

    return HeartbeatResponse(
        ok=True,
        source_name=source.source_name,
        recovered=recovered,
        new_source=is_new,
        server_time=datetime.now(timezone.utc),
        server_version=APP_VERSION,
        update=update_manifest,
        installer_update=installer_manifest,
        commands=commands,
        archive_enabled=archive_enabled,
        archive_events=archive_events,
    )


@app.post("/agent/workspace/assets/{command_id}")
async def agent_workspace_asset_upload(
    command_id: int,
    request: Request,
    kind: str = "",
    filename: str = "",
    source_name: str = "",
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
    x_xass_source: str | None = Header(default=None),
    x_xass_filename: str | None = Header(default=None),
) -> dict[str, Any]:
    auth = await authenticate_agent_api_key(
        session, api_key=x_api_key, global_agent_api_key=settings.agent_api_key, global_key_enabled=bool(getattr(settings, "agent_api_key_enabled", False)),
    )
    if auth is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent key")
    requested_source = str(x_xass_source or source_name or "").strip()
    source_name = str(auth.source_name or requested_source).strip()
    if not source_name or (auth.source_name and requested_source and auth.source_name != requested_source):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Agent source mismatch")
    await ensure_agent_attached(session, source_name, lock=False)
    command = await session.get(AgentCommand, int(command_id))
    expected_kind = {"screenshot": "screenshot", "file_download": "file_download"}.get(command.command if command else "")
    if command is None or command.source_name != source_name or command.status != "delivered" or expected_kind != kind:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Asset does not match the delivered command")
    try:
        body = await read_asset_body(request, settings, kind=kind)
    except AssetUploadTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    try:
        metadata = await asyncio.to_thread(
            store_workspace_asset,
            settings,
            source_name=source_name,
            kind=kind,
            filename=filename or x_xass_filename or ("screenshot.jpg" if kind == "screenshot" else "xass-file.bin"),
            content_type=request.headers.get("content-type", "application/octet-stream"),
            body=body,
            command_id=command.id,
            ttl_seconds=10 * 60 if kind == "screenshot" else 30 * 60,
            cipher=request.headers.get("x-xass-cipher", ""),
            inner_type=request.headers.get("x-xass-inner-type", ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True, "asset": metadata}


@app.get("/agent/workspace/assets/{token}")
async def agent_workspace_asset_download(
    token: str,
    source_name: str = "",
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
    x_xass_source: str | None = Header(default=None),
) -> FileResponse:
    auth = await authenticate_agent_api_key(
        session, api_key=x_api_key, global_agent_api_key=settings.agent_api_key, global_key_enabled=bool(getattr(settings, "agent_api_key_enabled", False)),
    )
    if auth is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent key")
    requested_source = str(x_xass_source or source_name or "").strip()
    if auth.source_name and requested_source and auth.source_name != requested_source:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Agent source mismatch")
    source_name = str(auth.source_name or requested_source).strip()
    await ensure_agent_attached(session, source_name, lock=False)
    loaded = await asyncio.to_thread(load_workspace_asset, settings, token, source_name=source_name)
    if loaded is None or loaded[0].get("kind") != "file_upload":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Temporary upload is unavailable")
    metadata, path = loaded
    headers = {"Cache-Control": "private, no-store"}
    media_type = metadata["content_type"]
    if metadata.get("cipher") == "xass-sealed-v1":
        media_type = "application/x-xass-sealed"
        headers["X-XASS-Cipher"] = "xass-sealed-v1"
        headers["X-XASS-Inner-Type"] = metadata["content_type"]
    return FileResponse(path, media_type=media_type, filename=metadata["filename"], headers=headers)


@app.get("/agent/archive/media/{asset_id}")
async def agent_archive_media(
    asset_id: int,
    source_name: str = "",
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
    x_xass_source: str | None = Header(default=None),
) -> StreamingResponse:
    auth = await authenticate_agent_api_key(
        session,
        api_key=x_api_key,
        global_agent_api_key=settings.agent_api_key, global_key_enabled=bool(getattr(settings, "agent_api_key_enabled", False)),
    )
    if auth is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent key")
    requested_source = str(x_xass_source or source_name or "").strip()
    if auth.source_name and requested_source and requested_source != auth.source_name:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Agent source mismatch")
    source_name = str(auth.source_name or requested_source).strip()
    await ensure_agent_attached(session, source_name, lock=False)
    if not source_name or not await is_archive_target(session, source_name):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Archive is disabled for this agent")
    asset = await session.get(MediaAsset, asset_id)
    if asset is None or not asset.archive_allowed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media is not enabled for local archive")
    return await _telegram_media_response(asset, session)


async def _telegram_media_response(
    asset: MediaAsset | None,
    session: AsyncSession,
    *,
    inline: bool = False,
) -> StreamingResponse:
    if asset is None or not asset.file_id or not bot_client:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media is unavailable")
    try:
        telegram_file = await bot_client.get_file(asset.file_id)
    except Exception as exc:
        logger.warning("Could not refresh Telegram media path for asset %s: %s", asset.id, exc)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media is unavailable") from exc
    file_path = str(telegram_file.get("file_path") or "").strip()
    if not file_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media is unavailable")
    asset.telegram_file_path = file_path
    await session.commit()
    try:
        upstream = await bot_client.open_file_stream(file_path)
    except Exception as exc:
        logger.warning("Could not open Telegram media stream for asset %s: %s", asset.id, exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Telegram media stream is unavailable") from exc

    async def stream() -> Any:
        try:
            async for chunk in upstream.aiter_bytes(1024 * 256):
                yield chunk
        finally:
            await upstream.aclose()

    media_type = asset.mime_type or "application/octet-stream"
    headers = {"Cache-Control": "private, no-store"}
    if inline:
        headers["Content-Disposition"] = f'inline; filename="xass-media-{asset.id}"'
    return StreamingResponse(stream(), media_type=media_type, headers=headers)


async def _agent_update_package_response(
    revision: str,
    session: AsyncSession,
    x_api_key: str | None,
) -> FileResponse:
    auth = await authenticate_agent_api_key(
        session,
        api_key=x_api_key,
        global_agent_api_key=settings.agent_api_key, global_key_enabled=bool(getattr(settings, "agent_api_key_enabled", False)),
    )
    if auth is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent key")
    package = await asyncio.to_thread(build_agent_package, settings)
    if revision and revision != package.revision:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent package changed; refresh manifest")
    return FileResponse(
        package.path,
        media_type="application/zip",
        filename=f"xass-pc-{package.version}-{package.revision[:12]}.zip",
        headers={
            "ETag": f'"{package.sha256}"',
            "X-XASS-Revision": package.revision,
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )


@app.get("/agent/update/package/{revision}.zip")
async def agent_update_package_by_revision(
    revision: str,
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
) -> FileResponse:
    return await _agent_update_package_response(revision, session, x_api_key)


@app.get("/agent/update/package")
async def agent_update_package(
    revision: str = "",
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
) -> FileResponse:
    # Compatibility for clients that received a pre-0.4.3 manifest.
    return await _agent_update_package_response(revision, session, x_api_key)


def _agent_installer_response() -> FileResponse:
    installer = get_agent_installer(settings)
    if installer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Windows installer is not available yet")
    return FileResponse(
        installer.path,
        media_type="application/vnd.microsoft.portable-executable",
        filename=f"XASS-Setup-{installer.version}.exe",
        headers={
            "ETag": f'"{installer.sha256}"',
            "X-XASS-Version": installer.version,
            "X-XASS-Revision": installer.revision,
            "Cache-Control": "private, no-store",
        },
    )


_MIGRATION_EXPORT_RE = re.compile(r"^xass-(?:app|system)-\d{8}\.tar\.zst$")


@app.get("/agent/migration/export/{filename}")
async def agent_migration_export_download(
    filename: str,
    source_name: str = "",
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
    x_xass_source: str | None = Header(default=None),
) -> FileResponse:
    auth = await authenticate_agent_api_key(
        session,
        api_key=x_api_key,
        global_agent_api_key=settings.agent_api_key, global_key_enabled=bool(getattr(settings, "agent_api_key_enabled", False)),
    )
    if auth is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent key")
    # These legacy exports may contain the entire plaintext server, including
    # credentials. A generic/shared agent key must never grant backup access.
    if auth.mode != "issued" or not auth.source_name:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Переподключите ПК с индивидуальным ключом перед переносом архива")
    header_source = str(x_xass_source or "").strip()
    query_source = str(source_name or "").strip()
    if any(value and value != auth.source_name for value in (header_source, query_source)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Agent source mismatch")
    safe_name = Path(filename).name
    if safe_name != filename or not _MIGRATION_EXPORT_RE.fullmatch(safe_name):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Migration export not found")
    if not settings.owner_user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Server owner is not configured")
    authorization = await session.scalar(
        select(AgentCommand.id).where(
            AgentCommand.source_name == auth.source_name,
            AgentCommand.command == "migration_download",
            AgentCommand.status == "delivered",
            AgentCommand.requested_by_user_id == settings.owner_user_id,
            AgentCommand.delivered_at >= datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - 3600, timezone.utc),
            AgentCommand.payload["filename"].as_string() == safe_name,
        ).limit(1)
    )
    if authorization is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Владелец должен отправить этому ПК новую команду скачивания именно этого архива")
    export_root = Path(settings.agent_migration_export_dir).resolve()
    export_path = (export_root / safe_name).resolve()
    if export_path.parent != export_root or not export_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Migration export not found")
    return FileResponse(
        export_path,
        media_type="application/zstd",
        filename=safe_name,
        headers={"Cache-Control": "private, no-store"},
    )


@app.get("/agent/installer/{revision}.exe")
async def agent_installer_download(
    revision: str,
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
) -> FileResponse:
    auth = await authenticate_agent_api_key(
        session,
        api_key=x_api_key,
        global_agent_api_key=settings.agent_api_key, global_key_enabled=bool(getattr(settings, "agent_api_key_enabled", False)),
    )
    if auth is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent key")
    installer = get_agent_installer(settings)
    if installer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Windows installer is not available yet")
    if revision != installer.revision:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Installer changed; refresh manifest")
    return _agent_installer_response()


@app.post("/profile/now-playing/external")
async def profile_now_playing_external(
    payload: ExternalNowPlayingPayload,
    x_api_key: str | None = Header(default=None),
) -> dict[str, Any]:
    profile = load_profile(Path(settings.profile_json_path))
    profile_key = str(profile.get("iphone_hook_key") or "").strip()
    env_key = (settings.iphone_now_playing_api_key or "").strip()
    incoming = (x_api_key or "").strip()
    accepted = {key for key in (profile_key, env_key) if key}
    if not accepted:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="iphone now playing key is not configured")
    if not any(hmac.compare_digest(incoming, key) for key in accepted):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid iphone now playing key")
    resolved_text = _resolve_external_now_playing_text(payload)
    if not resolved_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty now playing payload. Send JSON with text, or artist+title.",
        )
    updated = update_profile_now_playing_external(settings, resolved_text, source=payload.source)
    return {
        "ok": True,
        "updated": updated,
        "source": payload.source,
        "text": resolved_text,
    }


@app.post("/api/vk/save-token")
async def vk_save_token(payload: VkSaveTokenPayload) -> dict[str, Any]:
    proof = verify_vk_connect_proof((payload.secret or "").strip(), settings)
    if proof is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired VK connect proof")
    token = (payload.access_token or "").strip()
    if len(token) < 20:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="access_token is too short")
    if payload.user_id <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="user_id must be positive")

    notify_chat_id = payload.chat_id
    if notify_chat_id is None and proof.get("chat_id") is not None:
        try:
            notify_chat_id = int(proof["chat_id"])
        except (TypeError, ValueError):
            notify_chat_id = None

    profile_path = Path(settings.profile_json_path)
    ensure_profile_exists(profile_path)
    profile = load_profile(profile_path)
    profile["vk_access_token"] = token
    profile["vk_user_id"] = payload.user_id
    profile["now_listening_source"] = "vk"
    profile["vk_connected_at"] = datetime.now(timezone.utc).isoformat()
    save_profile(profile_path, profile)

    if notify_chat_id and bot_client:
        try:
            await bot_client.send_message(
                int(notify_chat_id),
                (
                    "✅ ВКонтакте подключён!\n\n"
                    "Музыка из статуса ВК теперь будет обновляться автоматически.\n"
                    "Источник «сейчас слушаю» переключён на VK."
                ),
            )
        except Exception:
            logger.warning("Failed to deliver VK connect confirmation to chat_id=%s", notify_chat_id)

    return {"ok": True}


# ─────────────────────────── Telegram Mini App API ───────────────────────────


async def require_mini_user(
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> MiniAppUser:
    user = miniapp_authenticate(x_telegram_init_data or "", settings)
    if user is None and not (getattr(settings, "telegram_mini_bot_id", 0) and x_telegram_init_data):
        user = pwa_authenticate_session(request.cookies.get(PWA_COOKIE_NAME, ""), settings)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Telegram authentication")
    return user


async def require_mini_owner(
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> MiniAppUser:
    user = await require_mini_user(request, x_telegram_init_data)
    if not user.is_owner:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Owner only")
    return user


def _public_origin(request: Request) -> tuple[str, str]:
    forwarded_host = str(request.headers.get("x-forwarded-host") or request.url.netloc or "").split(",", 1)[0].strip().lower()
    forwarded_proto = str(request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",", 1)[0].strip().lower()
    parsed = urlsplit(f"{forwarded_proto}://{forwarded_host}")
    host = parsed.hostname or ""
    authority = f"[{host}]" if ":" in host else host
    if parsed.port is not None and parsed.port != {"http": 80, "https": 443}.get(parsed.scheme):
        authority += f":{parsed.port}"
    return host, f"{parsed.scheme}://{authority}"


app.include_router(build_server_migration_router(settings, require_mini_owner, _require_pwa_action_proof, _public_origin))
app.include_router(build_music_router(settings, require_mini_owner, _public_origin))
app.include_router(build_inbox_router(settings, require_mini_owner, _require_pwa_action_proof))
app.include_router(build_native_router(settings, require_mini_owner))
app.include_router(build_native_dashboard_router(settings, require_mini_owner))
app.include_router(build_music_storage_router(settings, require_mini_owner, _require_pwa_action_proof))
app.include_router(build_hermes_router(settings, require_mini_owner, _require_pwa_action_proof))
continuity_relay = Relay()
app.include_router(build_continuity_router(require_mini_owner, relay=continuity_relay))
app.include_router(build_pc_router(settings, continuity_relay))
app.include_router(build_model_router(settings, require_mini_owner, _require_pwa_action_proof))
app.include_router(build_discord_router(settings, SessionLocal))
app.include_router(build_music_curation_router(settings, require_mini_owner))


@app.get("/api/pwa/config")
async def pwa_config(request: Request) -> dict[str, Any]:
    session_user = pwa_authenticate_session(request.cookies.get(PWA_COOKIE_NAME, ""), settings)
    identity_cache = Path(getattr(settings, "telegram_bot_identity_cache_path", "./data/telegram_bot_identity.json"))
    bot_username = normalize_bot_username(getattr(settings, "telegram_bot_username", ""))
    if not bot_username:
        bot_username = load_cached_bot_username(identity_cache)
        if bot_username:
            settings.telegram_bot_username = bot_username
    if not bot_username and bot_client is not None and hasattr(bot_client, "get_me"):
        try:
            bot_identity = await asyncio.wait_for(bot_client.get_me(), timeout=3.0)
            bot_username = normalize_bot_username(bot_identity.get("username"))
            if bot_username:
                settings.telegram_bot_username = bot_username
                save_cached_bot_username(identity_cache, bot_username)
        except Exception:
            logger.warning("Could not resolve bot username for PWA login")
    forwarded_host = str(request.headers.get("x-forwarded-host") or request.url.hostname or "").strip().lower()
    public_host = forwarded_host.split(",", maxsplit=1)[0].split(":", maxsplit=1)[0]
    forwarded_proto = str(request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",", maxsplit=1)[0].strip().lower()
    requirements = {
        "bot_token": bool(settings.bot_token),
        "bot_username": bool(bot_username),
        "owner_user_id": bool(settings.owner_user_id),
        "https": forwarded_proto == "https" or public_host in {"localhost", "127.0.0.1"},
    }
    login_ready = all(requirements.values())
    async with SessionLocal() as passkey_session:
        passkey_count = await passkey_count_credentials(passkey_session, settings.owner_user_id) if settings.owner_user_id else 0
        configured_public_url = await passkey_session.scalar(select(AppConfig.service_base_url).limit(1))
    try:
        request_origin = _public_origin(request)[1]
    except ValueError:
        request_origin = ""
    web_app_url = canonical_web_app_url(
        configured_public_url or "", getattr(settings, "profile_public_url", ""), request_origin
    )
    return {
        "ok": True,
        "authenticated": bool(session_user),
        "mini_app_signed_login": bool(getattr(settings, "telegram_mini_bot_id", 0)),
        "bot_username": bot_username,
        "login_ready": login_ready,
        "domain": public_host,
        "web_app_url": web_app_url,
        "domain_verification": "telegram_only",
        "requirements": requirements,
        "passkey_available": bool(passkey_count),
        "passkey_count": passkey_count,
    }


@app.post("/api/pwa/login")
async def pwa_login(
    payload: PwaTelegramLoginPayload,
    response: Response,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    user = pwa_authenticate_login(payload.model_dump(exclude_unset=True), settings)
    if user is None:
        await emit_notification(
            session,
            event_type="auth_failed",
            title="Неудачная попытка входа",
            message="Telegram Login Widget не прошёл проверку",
            priority="high",
            requires_action=True,
            details={"ip_prefix": _safe_ip_prefix(request)},
            dedup_key=f"auth-failed:{_safe_ip_prefix(request)}",
            cooldown_sec=300,
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Telegram login is invalid or this account is not the owner")
    response.set_cookie(
        PWA_COOKIE_NAME,
        issue_pwa_session(user, settings),
        max_age=PWA_SESSION_AGE_SEC,
        httponly=True,
        secure=settings.pwa_cookie_secure,
        samesite="lax",
        path="/",
    )
    await emit_notification(
        session,
        event_type="new_login",
        title="Новый вход в XASS",
        message="Выполнен вход через Telegram",
        details={"source": "pwa", "ip_prefix": _safe_ip_prefix(request)},
        dedup_key=f"login:telegram:{_safe_ip_prefix(request)}",
        cooldown_sec=300,
    )
    await log_admin_action(
        session,
        user.user_id,
        "pwa_login",
        {"channel": "pwa", "ip_prefix": _safe_ip_prefix(request), "result": "success"},
    )
    return {"ok": True, "user": {"id": user.user_id, "first_name": user.first_name, "username": user.username}}


@app.post("/api/pwa/exchange")
async def pwa_exchange(
    payload: PwaPairExchangePayload,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        user_id = await consume_pwa_pair_token(session, payload.token)
    except PwaPairingError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    if not settings.owner_user_id or user_id != settings.owner_user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ссылка выпущена не для текущего владельца")

    user = MiniAppUser(
        user_id=user_id,
        first_name="Владелец",
        last_name="",
        username="",
        is_owner=True,
    )
    response.set_cookie(
        PWA_COOKIE_NAME,
        issue_pwa_session(user, settings),
        max_age=PWA_SESSION_AGE_SEC,
        httponly=True,
        secure=settings.pwa_cookie_secure,
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


@app.post("/api/pwa/logout")
async def pwa_logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(PWA_COOKIE_NAME, path="/", secure=settings.pwa_cookie_secure, samesite="lax")
    return {"ok": True}


@app.post("/api/pwa/logout-all")
async def pwa_logout_all(
    response: Response,
    x_xass_action_proof: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_pwa_action_proof(
        session=session,
        user=user,
        telegram_init_data=x_telegram_init_data or "",
        action_proof=x_xass_action_proof or "",
        purpose="sessions:logout-all",
    )
    generation = rotate_session_generation(settings)
    response.delete_cookie(PWA_COOKIE_NAME, path="/", secure=settings.pwa_cookie_secure, samesite="lax")
    await log_admin_action(
        session,
        user.user_id,
        "sessions_revoked",
        {"channel": "telegram" if miniapp_authenticate(x_telegram_init_data or "", settings) else "pwa"},
    )
    return {"ok": True, "generation": generation}


@app.post("/api/pwa/passkeys/login/options")
async def pwa_passkey_login_options(
    request: Request,
    payload: PasskeyStartPayload,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    rp_id, origin = _public_origin(request)
    try:
        result = await passkey_authentication_options(
            session,
            owner_user_id=settings.owner_user_id,
            rp_id=rp_id,
            origin=origin,
            purpose=(payload.purpose or "login").strip() or "login",
            binding=payload.binding,
            generation=_session_generation(settings),
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True, **result}


@app.post("/api/pwa/passkeys/login/verify")
async def pwa_passkey_login_verify(
    payload: PasskeyCompletePayload,
    response: Response,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        credential, approval = await passkey_complete_authentication(
            session,
            transaction=payload.transaction,
            credential=payload.credential,
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    purpose = approval.purpose
    action_proof = ""
    if purpose != "login":
        try:
            action_proof = await issue_action_proof(session, owner_id=credential.owner_user_id,
                credential_id=credential.id, purpose=purpose, parameters_hash=approval.binding_hash,
                generation=approval.generation, settings=settings)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
    user = MiniAppUser(
        user_id=credential.owner_user_id,
        first_name="Владелец",
        last_name="",
        username="",
        is_owner=True,
    )
    if purpose == "login":
        response.set_cookie(
            PWA_COOKIE_NAME,
            issue_pwa_session(user, settings),
            max_age=PWA_SESSION_AGE_SEC,
            httponly=True,
            secure=settings.pwa_cookie_secure,
            samesite="lax",
            path="/",
        )
        await emit_notification(
            session,
            event_type="new_login",
            title="Новый вход в XASS",
            message=f"Вход через {credential.name}",
            details={"source": "passkey", "credential_id": credential.id, "ip_prefix": _safe_ip_prefix(request)},
            dedup_key=f"login:passkey:{credential.id}:{_safe_ip_prefix(request)}",
            cooldown_sec=300,
        )
        await log_admin_action(
            session,
            credential.owner_user_id,
            "pwa_login",
            {"channel": "passkey", "credential_id": credential.id, "ip_prefix": _safe_ip_prefix(request)},
        )
    response.headers["Cache-Control"] = "no-store"
    return {
        "ok": True,
        "purpose": purpose,
        "action_proof": action_proof,
    }


@app.post("/api/pwa/passkeys/register/options")
async def pwa_passkey_register_options(
    request: Request,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    rp_id, origin = _public_origin(request)
    try:
        result = await passkey_registration_options(
            session,
            owner_user_id=user.user_id,
            owner_name=user.first_name or user.username or "Владелец XASS",
            rp_id=rp_id,
            origin=origin,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return {"ok": True, **result}


@app.post("/api/pwa/passkeys/register/verify")
async def pwa_passkey_register_verify(
    payload: PasskeyCompletePayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        transaction_owner = passkey_transaction_owner(payload.transaction, "register")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if transaction_owner != user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Owner mismatch")
    try:
        credential = await passkey_complete_registration(
            session,
            transaction=payload.transaction,
            credential=payload.credential,
            name=payload.name,
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await emit_notification(
        session,
        event_type="passkey_registered",
        title="Добавлен новый Passkey",
        message=credential.name,
        details={"credential_id": credential.id, "device_type": credential.device_type or ""},
        dedup_key=f"passkey:{credential.id}",
        cooldown_sec=0,
    )
    await log_admin_action(
        session,
        user.user_id,
        "passkey_registered",
        {"credential_id": credential.id, "name": credential.name, "channel": "pwa"},
    )
    return {"ok": True, "credential": {"id": credential.id, "name": credential.name}}


@app.put("/api/mini/passkeys/{credential_id}")
async def mini_passkey_rename(
    credential_id: int,
    payload: MiniPasskeyNamePayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        credential = await passkey_rename_credential(
            session,
            owner_user_id=user.user_id,
            credential_id=credential_id,
            name=payload.name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if credential is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Passkey не найден")
    await log_admin_action(
        session,
        user.user_id,
        "passkey_renamed",
        {"credential_id": credential.id, "name": credential.name},
    )
    return {"ok": True, "credential": {"id": credential.id, "name": credential.name}}


@app.delete("/api/mini/passkeys/{credential_id}")
async def mini_passkey_delete(
    credential_id: int,
    x_xass_action_proof: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_pwa_action_proof(
        session=session,
        user=user,
        telegram_init_data=x_telegram_init_data or "",
        action_proof=x_xass_action_proof or "",
        purpose=f"passkey:delete:{credential_id}",
    )
    credential = await passkey_delete_credential(
        session,
        owner_user_id=user.user_id,
        credential_id=credential_id,
    )
    if credential is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Passkey не найден")
    await log_admin_action(
        session,
        user.user_id,
        "passkey_deleted",
        {"credential_id": credential_id, "name": credential.name},
    )
    return {"ok": True, "deleted_id": credential_id}


def _now_source_label(value: str) -> str:
    return {"pc_agent": "PC", "iphone": "iPhone", "vk": "VK", "xass_music": "XASS Music"}.get(value, value or "pc_agent")


def _build_mini_status(profile: dict[str, Any]) -> dict[str, Any]:
    now_text = str(profile.get("now_listening_text") or "").strip()
    weather_text = str(profile.get("weather_text") or "").strip()
    source = str(profile.get("now_listening_source") or settings.now_playing_source_default or "pc_agent").strip().lower()
    vk_uid = profile.get("vk_user_id")
    vk_connected = bool(str(profile.get("vk_access_token") or "").strip())
    discord_active = bool(profile.get("discord_active"))
    discord_updated_raw = str(profile.get("discord_updated_at") or "")
    discord_fresh = False
    if discord_updated_raw:
        try:
            from datetime import timezone as _tz
            ts = datetime.fromisoformat(discord_updated_raw)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=_tz.utc)
            discord_fresh = (datetime.now(_tz.utc) - ts).total_seconds() < 300
        except Exception:
            pass
    return {
        "name": str(profile.get("name") or ""),
        "title": str(profile.get("title") or ""),
        "avatar_url": str(profile.get("avatar_url") or ""),
        "now_listening": now_text,
        "weather": weather_text,
        "now_source": source,
        "now_source_label": _now_source_label(source),
        "discord_active": discord_active,
        "discord_fresh": discord_fresh,
        "discord_game": profile.get("discord_game"),
        "discord_elapsed_sec": profile.get("discord_elapsed_sec"),
        "discord_tag": str(profile.get("discord_tag") or ""),
        "vk_connected": vk_connected,
        "vk_user_id": vk_uid if vk_connected else None,
        "vk_connected_at": str(profile.get("vk_connected_at") or ""),
    }


def _admin_action_json(item: Any) -> dict[str, Any]:
    return {
        "id": item.id,
        "actor_user_id": item.actor_user_id,
        "action": item.action,
        "payload": item.payload if isinstance(item.payload, dict) else {},
        "created_at": item.created_at.isoformat(),
    }


@app.get("/api/mini/audit")
async def mini_audit(
    limit: int = 50,
    action: str = "",
    source: str = "",
    result: str = "",
    device: str = "",
    date_from: str = "",
    date_to: str = "",
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        created_from = datetime.fromisoformat(date_from) if date_from else None
        created_to = datetime.fromisoformat(date_to) if date_to else None
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Некорректный период журнала") from exc
    rows = await list_admin_actions(
        session,
        limit=limit,
        action=action,
        source=source,
        result=result,
        device=device,
        created_from=created_from,
        created_to=created_to,
    )
    return {"ok": True, "items": [_admin_action_json(item) for item in rows]}


@app.get("/api/mini/notifications")
async def mini_notifications(
    status_filter: str = "",
    limit: int = 50,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del user
    rows = await list_notifications(session, status=status_filter, limit=limit)
    return {
        "ok": True,
        "items": [notification_json(item) for item in rows],
        "unread_count": await unread_notification_count(session),
        "preferences": await list_notification_preferences(session),
        "event_types": list(NOTIFICATION_EVENT_TYPES),
        "push_supported": push_configured(settings),
        "push_public_key": settings.pwa_vapid_public_key if push_configured(settings) else "",
    }


@app.post("/api/mini/notifications/read-all")
async def mini_notifications_read_all(
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    del user
    await mark_all_notifications_read(session)
    return {"ok": True}


@app.post("/api/mini/notifications/{notification_id}/read")
async def mini_notification_read(
    notification_id: int,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del user
    item = await set_notification_status(session, notification_id, "read")
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Уведомление не найдено")
    return {"ok": True, "item": notification_json(item)}


@app.delete("/api/mini/notifications/{notification_id}")
async def mini_notification_hide(
    notification_id: int,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    del user
    item = await set_notification_status(session, notification_id, "hidden")
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Уведомление не найдено")
    return {"ok": True}


@app.put("/api/mini/notifications/preferences")
async def mini_notification_preference_save(
    payload: MiniNotificationPreferencePayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        saved = await save_notification_preference(
            session,
            event_type=payload.event_type,
            channels=payload.channels,
            priority=payload.priority,
            quiet_hours=payload.quiet_hours,
            actor_user_id=user.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await log_admin_action(
        session,
        user.user_id,
        "notification_preference_saved",
        {"event_type": saved["event_type"], "channels": saved["channels"], "priority": saved["priority"]},
    )
    return {"ok": True, "preference": saved}


@app.post("/api/mini/push/subscribe")
async def mini_push_subscribe(
    payload: MiniPushSubscriptionPayload,
    request: Request,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not push_configured(settings):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Web Push ещё не настроен на сервере")
    try:
        item = await save_web_push_subscription(
            session,
            owner_user_id=user.user_id,
            payload=payload.model_dump(),
            user_agent=request.headers.get("user-agent", ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await log_admin_action(session, user.user_id, "push_subscription_saved", {"subscription_id": item.id, "source": "pwa"})
    return {"ok": True, "subscription_id": item.id}


@app.delete("/api/mini/push/subscribe")
async def mini_push_unsubscribe(
    payload: MiniPushUnsubscribePayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    removed = await remove_web_push_subscription(session, owner_user_id=user.user_id, endpoint=payload.endpoint)
    await log_admin_action(session, user.user_id, "push_subscription_removed", {"removed": removed, "source": "pwa"})
    return {"ok": True, "removed": removed}


@app.get("/api/mini/diagnostics")
async def mini_diagnostics(
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del user
    database_ok = False
    try:
        database_ok = bool(await session.scalar(select(1)))
    except Exception as exc:
        logger.warning("Diagnostics database check failed: %s", type(exc).__name__)
    config = await get_or_create_app_config(session, settings)
    public_site = await _public_site_status((settings.profile_public_url or config.service_base_url or "").strip())
    sources, _ = await device_lists(session, settings)
    worker = worker_snapshot(settings.telegram_worker_status) if settings.telegram_worker_status else None
    if settings.telegram_mini_bot_id:
        from app.services.owner_archive import summary
        archive = await summary(session, settings.owner_user_id)
    else:
        archive = await archive_summary(session)
    update_status = await asyncio.to_thread(get_update_status, settings, include_release_notes=False)
    config_issues: list[str] = []
    if not settings.owner_user_id:
        config_issues.append("OWNER_USER_ID не настроен")
    if worker:
        if not worker["available"]:
            config_issues.append("Нет связи с отдельной службой Telegram")
    elif not settings.bot_token:
        config_issues.append("BOT_TOKEN не настроен")
    elif not settings.use_polling and not _webhook_configured():
        config_issues.append("Вебхук отключён: проверьте путь и секрет Telegram")
    if settings.setup_api_key.startswith("change-me"):
        config_issues.append("SETUP_API_KEY использует значение по умолчанию")
    if settings.agent_api_key.startswith("change-me"):
        config_issues.append("AGENT_API_KEY использует значение по умолчанию")
    recent = await list_recent_admin_actions(session, 100)
    last_errors = [
        {
            "action": item.action,
            "error": str((item.payload or {}).get("error") or (item.payload or {}).get("message") or "")[:500],
            "created_at": item.created_at.isoformat(),
        }
        for item in recent
        if isinstance(item.payload, dict)
        and ((item.payload.get("result") in {"failed", "error"}) or item.payload.get("error"))
    ][:20]
    metrics = await asyncio.to_thread(collect_server_metrics, top_processes_limit=0)
    return {
        "ok": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "app_version": APP_VERSION,
        "connection": public_site,
        "database": {"available": database_ok, "status": "online" if database_ok else "error"},
        "telegram": {
            "mode": "polling" if settings.use_polling or worker else "webhook",
            "configured": bool(settings.bot_token or worker),
            "polling": worker or (poll_status.snapshot(settings.polling_request_timeout_sec) if settings.use_polling else None),
            "webhook_ready": _webhook_configured(),
            "webhook_path_configured": bool(settings.telegram_webhook_path and "change-me" not in settings.telegram_webhook_path),
        },
        "background_tasks": {
            "offline_monitor": "enabled",
            "weather_sync": "enabled",
            "telegram_updates": "polling" if settings.use_polling or worker else "webhook",
        },
        "archive": {**archive, "online_targets": sum(source_is_online(item, config.heartbeat_timeout_minutes) for item in sources)},
        "updates": {
            "branch": update_status.branch,
            "has_updates": update_status.has_updates,
            "errors": update_status.errors,
        },
        "storage": {
            "disk_used_percent": metrics.get("disk_used_percent"),
            "disk_free_gb": round(float(metrics.get("disk_total_gb") or 0) - float(metrics.get("disk_used_gb") or 0), 2),
        },
        "configuration": {"ok": not config_issues, "issues": config_issues},
        "last_errors": last_errors,
    }


@app.post("/api/mini/diagnostics/test-notification")
async def mini_diagnostics_test_notification(
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    item, _ = await emit_notification(
        session,
        event_type="high_load",
        title="Тест XASS",
        message="Центр уведомлений работает",
        details={"source": "diagnostics"},
        cooldown_sec=0,
    )
    await log_admin_action(session, user.user_id, "diagnostic_notification_test", {})
    return {"ok": True, "notification": notification_json(item) if item else None}


@app.post("/api/mini/diagnostics/action")
async def mini_diagnostic_action(
    payload: MiniDiagnosticActionPayload,
    background_tasks: BackgroundTasks,
    x_xass_action_proof: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    action = payload.action.strip().lower()
    dangerous = action in {"restart_backend", "rollback_update"}
    if dangerous:
        await _require_pwa_action_proof(
            session=session,
            user=user,
            telegram_init_data=x_telegram_init_data or "",
            action_proof=x_xass_action_proof or "",
            purpose=f"diagnostics:{action}",
        )
    result: dict[str, Any] = {"action": action}
    if action == "check_migrations":
        await init_db()
        result["message"] = "Схема базы проверена"
    elif action == "clear_update_cache":
        cache_root = Path(settings.agent_update_cache_dir).resolve()
        removed = 0
        if cache_root.is_dir():
            for candidate in cache_root.rglob("*.tmp"):
                resolved = candidate.resolve()
                if resolved.is_file() and resolved.is_relative_to(cache_root):
                    resolved.unlink(missing_ok=True)
                    removed += 1
        result.update({"message": "Временный кэш очищен", "removed": removed})
    elif action == "test_agent":
        source = await session.scalar(
            select(HeartbeatSource).where(HeartbeatSource.source_name == payload.source_name.strip())
        )
        if source is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Агент не найден")
        command = await enqueue_agent_command(
            session,
            source_name=source.source_name,
            command="ping",
            payload={"diagnostic": True},
            actor_user_id=user.user_id,
        )
        result.update({"message": "Тестовая команда поставлена в очередь", "command_id": command.id})
    elif action == "restart_backend":
        background_tasks.add_task(_restart_after_mini_request, user.user_id, "из диагностики Mini App")
        result["message"] = "Перезапуск backend запланирован после ответа"
    elif action == "rollback_update":
        rollback_result = await asyncio.to_thread(rollback_update, settings, execute_restart=False)
        result.update({"message": "Откат выполнен" if rollback_result.ok else "Откат не выполнен", "ok": rollback_result.ok, "error": rollback_result.error})
        await emit_notification(
            session,
            event_type="update_rollback",
            title="Обновление откачено" if rollback_result.ok else "Не удалось откатить обновление",
            message="Восстановлена предыдущая версия XASS" if rollback_result.ok else (rollback_result.error or "Резервная копия недоступна"),
            priority="high" if rollback_result.ok else "critical",
            requires_action=not rollback_result.ok,
            details={"ok": rollback_result.ok},
            dedup_key=f"update-rollback:{datetime.now(timezone.utc).strftime('%Y%m%d%H')}",
            cooldown_sec=3600,
        )
        if rollback_result.ok:
            background_tasks.add_task(_restart_after_mini_request, user.user_id, "после отката обновления")
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неизвестное действие диагностики")
    await log_admin_action(
        session,
        user.user_id,
        "diagnostic_action",
        {"action": action, "channel": "telegram" if miniapp_authenticate(x_telegram_init_data or "", settings) else "pwa", "result": "success" if result.get("ok", True) else "failure"},
    )
    return {"ok": True, **result}


@app.get("/api/mini/bootstrap")
async def mini_bootstrap(
    user: MiniAppUser = Depends(require_mini_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    config = await get_or_create_app_config(session, settings)
    profile = load_profile(Path(settings.profile_json_path))
    sources, history = await device_lists(session, settings, include_history=user.is_owner)
    latest_commands = await latest_agent_commands(session, [item.source_name for item in sources])
    archive_targets = await archive_target_map(session)
    if settings.telegram_mini_bot_id:
        from app.services.owner_archive import summary
        archive = await summary(session, user.user_id)
    else:
        archive = await archive_summary(session)
    passkeys = await passkey_list_credentials(session, user.user_id) if user.is_owner else []
    admin_actions = await list_recent_admin_actions(session, 30) if user.is_owner else []
    metrics, services = await asyncio.gather(
        asyncio.to_thread(collect_server_metrics, top_processes_limit=settings.top_processes_limit),
        asyncio.to_thread(collect_systemd_statuses, settings.monitored_services),
    )
    quotes = load_quotes(Path(settings.quotes_json_path))
    windows_installer = installer_public_info(settings)
    latest_agent_version = str(windows_installer.get("version") or "0.0.0")
    public_site = await _public_site_status((settings.profile_public_url or config.service_base_url or "").strip())
    source_rows: list[dict[str, Any]] = []
    historical_sources = [
        dict(source_name=item.source_name, source_type=item.source_type,
             last_seen_at=item.last_seen_at.isoformat() if item.last_seen_at else None)
        for item in history
    ]
    for item in sources:
        last_payload = item.last_payload if isinstance(item.last_payload, dict) else {}
        is_online = source_is_online(item, config.heartbeat_timeout_minutes)
        attention_reasons, requires_update = _agent_attention(
            last_payload,
            is_online=is_online,
            latest_version=latest_agent_version if item.source_type == "PC_AGENT" else "",
        )
        source_rows.append(
            {
                "id": item.id,
                "source_name": item.source_name,
                "source_type": item.source_type,
                "is_online": is_online,
                "last_seen_at": item.last_seen_at.isoformat() if item.last_seen_at else None,
                "went_offline_at": item.went_offline_at.isoformat() if item.went_offline_at else None,
                "last_payload": last_payload,
                "agent_version": str(last_payload.get("agent_version") or "0.0.0"),
                "agent_revision": str(last_payload.get("agent_revision") or ""),
                "system": last_payload.get("system") if isinstance(last_payload.get("system"), dict) else {},
                "requires_update": requires_update,
                "requires_attention": any(reason != "update_available" for reason in attention_reasons),
                "attention_reasons": attention_reasons,
                "latest_command": (
                    {
                        "id": latest_commands[item.source_name].id,
                        "command": latest_commands[item.source_name].command,
                        "status": latest_commands[item.source_name].status,
                        "created_at": latest_commands[item.source_name].created_at.isoformat(),
                        "result": latest_commands[item.source_name].result or {},
                    }
                    if item.source_name in latest_commands
                    else None
                ),
                "archive_enabled": bool(archive_targets.get(item.source_name) and archive_targets[item.source_name].enabled),
            }
        )

    telegram_state = poll_status.snapshot(settings.polling_request_timeout_sec)["state"] if settings.use_polling else None
    telegram_issue = telegram_route_problem or (telegram_state if telegram_state in ROUTE_MESSAGES else None)
    system_status = {
        "backend": {"status": "online", "available": True, "version": APP_VERSION},
        "database": {"status": "online", "available": True},
        "telegram_bot": {
            "status": telegram_issue or ("online" if bot_client is not None else "not_configured"),
            "available": bot_client is not None and not telegram_issue,
            **({"message": ROUTE_MESSAGES[telegram_issue]} if telegram_issue else {}),
        },
        "public_site": public_site,
        "interface": {"status": "online", "available": True, "version": APP_VERSION},
    }
    if settings.telegram_worker_status:
        system_status["telegram_bot"] = worker_snapshot(settings.telegram_worker_status)
    review_groups = (
        await notification_review_groups(session, source_names=[row["source_name"] for row in source_rows])
        if user.is_owner else []
    )
    health_summary, attention_summary = summarize_control_status(
        system_status, source_rows, metrics=metrics, review_groups=review_groups
    )
    return {
        "ok": True,
        "app_version": APP_VERSION,
        "health_summary": health_summary,
        "attention_summary": attention_summary,
        "user": {
            "id": user.user_id,
            "first_name": user.first_name,
            "username": user.username,
            "is_owner": user.is_owner,
        },
        "status": _build_mini_status(profile),
        "settings": {
            "save_mode": config.save_mode,
            "timeout_minutes": config.heartbeat_timeout_minutes,
            "quiet_enabled": bool(config.quiet_hours_enabled),
            "quiet_start": config.quiet_hours_start_minute,
            "quiet_end": config.quiet_hours_end_minute,
            "away_enabled": bool(config.away_mode_enabled),
            "away_until_at": config.away_until_at.isoformat() if config.away_until_at else None,
            "away_message": config.away_mode_message or "",
            "away_schedule_enabled": bool(config.away_schedule_enabled),
            "away_schedule_start": config.away_schedule_start_minute,
            "away_schedule_end": config.away_schedule_end_minute,
            "service_base_url": config.service_base_url or "",
        },
        "sources": source_rows,
        "historical_sources": historical_sources,
        "metrics": metrics,
        "services": services,
        "system_status": system_status,
        "windows_installer": windows_installer,
        "quotes_count": len(quotes),
        "archive": archive,
        "notifications_unread": await unread_notification_count(session) if user.is_owner else 0,
        "passkeys": [
            {
                "id": item.id,
                "name": item.name,
                "created_at": item.created_at.isoformat(),
                "last_used_at": item.last_used_at.isoformat() if item.last_used_at else None,
                "backed_up": bool(item.backed_up),
            }
            for item in passkeys
        ],
        "admin_actions": [_admin_action_json(item) for item in admin_actions],
        "scenarios": all_scenarios(Path(settings.scenarios_json_path)),
        "rules": load_rules(Path(settings.rules_json_path)),
        "vk_app_id": settings.vk_app_id or (int(str(profile.get("vk_app_id") or "").strip()) if str(profile.get("vk_app_id") or "").strip().isdigit() else None),
    }


def _mini_public_profile(profile: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "name",
        "title",
        "bio",
        "username",
        "telegram_url",
        "avatar_url",
        "quote",
        "stack",
        "links",
        "now_listening_text",
        "weather_text",
    )
    return {key: profile.get(key) for key in fields}


def _normalize_saved_avatar_url(value: str) -> str:
    raw = (value or "").strip().replace("\\", "/")
    relative = raw.lstrip("/")
    if relative.startswith("data/avatars/") and ".." not in relative.split("/"):
        return "/" + relative
    return validate_http_url(raw, field_name="avatar_url")


def _avatar_extension(content_type: str, body: bytes) -> str | None:
    media_type = (content_type or "").split(";", maxsplit=1)[0].strip().lower()
    if media_type in {"image/jpeg", "image/jpg"} and body.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if media_type == "image/png" and body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if media_type == "image/webp" and len(body) >= 12 and body.startswith(b"RIFF") and body[8:12] == b"WEBP":
        return "webp"
    return None


@app.get("/api/mini/site")
async def mini_site(
    user: MiniAppUser = Depends(require_mini_user),
) -> dict[str, Any]:
    profile = load_profile(Path(settings.profile_json_path))
    projects = load_projects(Path(settings.projects_json_path))
    return {
        "ok": True,
        "profile": _mini_public_profile(profile),
        "projects": projects,
        "site_config": load_site_config(Path(settings.site_config_json_path)),
        "publication_available": user.is_owner and hasattr(app.state, "projects_publication"),
        "public_url": (settings.profile_public_url or "").strip(),
        "can_edit": user.is_owner,
    }


@app.post("/api/mini/site/config")
async def mini_site_config_save(
    payload: MiniSiteConfigPayload,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    config_path = Path(settings.site_config_json_path)
    current = load_site_config(config_path)
    candidate = {
        **current,
        "accent_color": payload.accent_color,
        "widgets": payload.widgets,
    }
    normalized = normalize_site_config(candidate)
    if normalized["accent_color"] != payload.accent_color.lower():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Акцентный цвет должен быть в формате #RRGGBB")
    backup = backup_json_file(config_path, Path(settings.projects_backups_dir), "site_config")
    saved = save_site_config(config_path, normalized)
    append_projects_audit_log(
        Path(settings.projects_audit_log_path),
        user.user_id,
        "miniapp_site_config_save",
        {"widgets": saved["widgets"], "accent_color": saved["accent_color"], "backup_path": str(backup) if backup else None},
    )
    return {"ok": True, "site_config": saved}


@app.post("/api/mini/site/profile")
async def mini_site_profile_save(
    payload: MiniSiteProfilePayload,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    profile_path = Path(settings.profile_json_path)
    profile = load_profile(profile_path)
    links: list[dict[str, str]] = []
    try:
        for item in payload.links:
            label = str(item.get("label") or "").strip()[:60]
            raw_url = str(item.get("url") or "").strip()
            if not label or not raw_url:
                continue
            links.append({"label": label, "url": validate_http_url(raw_url, field_name="url")})
        telegram_url = validate_http_url(payload.telegram_url, field_name="telegram_url")
        avatar_url = _normalize_saved_avatar_url(payload.avatar_url)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    profile.update(
        {
            "name": payload.name.strip(),
            "title": payload.title.strip(),
            "bio": payload.bio.strip(),
            "username": payload.username.strip().lstrip("@"),
            "telegram_url": telegram_url,
            "avatar_url": avatar_url,
            "quote": payload.quote.strip(),
            "stack": [str(item).strip()[:60] for item in payload.stack if str(item).strip()],
            "links": links,
        }
    )
    saved, _backup, changed = save_profile_with_backup(
        profile_path=profile_path,
        backup_dir=Path(settings.profile_backups_dir),
        audit_log_path=Path(settings.profile_audit_log_path),
        actor_user_id=user.user_id,
        action="miniapp_profile_save",
        profile_data=profile,
    )
    return {"ok": True, "profile": _mini_public_profile(saved), "changed_fields": changed}


@app.post("/api/mini/site/avatar")
async def mini_site_avatar_upload(
    request: Request,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    try:
        body = await read_bounded_body(request, limit=8 * 1024 * 1024)
    except AssetUploadTooLarge as exc:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Аватар должен быть меньше 8 МБ") from exc
    if not body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Выберите изображение")
    extension = _avatar_extension(request.headers.get("content-type", ""), body)
    if extension is None:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Поддерживаются JPG, PNG и WebP")

    avatars_dir = Path(settings.profile_avatars_dir)
    avatars_dir.mkdir(parents=True, exist_ok=True)
    file_name = f"avatar-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}.{extension}"
    destination = avatars_dir / file_name
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_bytes(body)
    temporary.replace(destination)

    resolved_root = Path.cwd().resolve()
    try:
        avatar_url = "/" + destination.resolve().relative_to(resolved_root).as_posix()
    except ValueError:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Каталог аватаров должен находиться внутри XASS")

    profile_path = Path(settings.profile_json_path)
    profile = load_profile(profile_path)
    profile["avatar_url"] = avatar_url
    saved, _backup, changed = save_profile_with_backup(
        profile_path=profile_path,
        backup_dir=Path(settings.profile_backups_dir),
        audit_log_path=Path(settings.profile_audit_log_path),
        actor_user_id=user.user_id,
        action="miniapp_avatar_upload",
        profile_data=profile,
        payload={"file_name": file_name, "size": len(body)},
    )
    return {"ok": True, "avatar_url": avatar_url, "profile": _mini_public_profile(saved), "changed_fields": changed}


@app.get("/api/mini/site/projects/preview")
async def mini_project_preview(user: MiniAppUser = Depends(require_mini_owner)):
    publication = getattr(app.state, "projects_publication", None)
    if not publication:
        raise HTTPException(404, "Предпросмотр недоступен на этом сервере.")
    try:
        async with publication.lock:
            return await asyncio.to_thread(publication.preview)
    except (ValueError, KeyError, TypeError, OSError):
        raise HTTPException(422, "Проверьте проекты. Нужны HTTPS-ссылки без параметров и обложки из галереи.") from None


@app.post("/api/mini/site/projects/publish")
async def mini_project_publish(payload: ProjectRevision, user: MiniAppUser = Depends(require_mini_owner),
        session: AsyncSession = Depends(get_session), x_telegram_init_data: str | None = Header(default=None),
        x_xass_action_proof: str | None = Header(default=None)):
    publication = getattr(app.state, "projects_publication", None)
    if not publication:
        raise HTTPException(404, "Публикация недоступна на этом сервере.")
    await _require_pwa_action_proof(session=session, user=user, telegram_init_data=x_telegram_init_data or "",
        action_proof=x_xass_action_proof or "", purpose="projects:publish", binding=payload.model_dump())
    try:
        async with publication.lock:
            return await asyncio.to_thread(publication.publish, payload.revision)
    except (ValueError, KeyError, TypeError, OSError):
        raise HTTPException(409, "Не опубликовано. Проверьте проект и откройте предпросмотр заново.") from None


@app.post("/api/mini/site/projects")
async def mini_site_project_save(
    payload: MiniSiteProjectPayload,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    if not payload.title.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Название проекта обязательно")
    try:
        link = project_url(payload.url)
    except ValueError:
        raise HTTPException(422, "Проверьте ссылку проекта. Пример: https://waevue.cfd") from None
    if payload.year_to < payload.year_from:
        raise HTTPException(422, "Год окончания раньше начала. Исправьте годы проекта.")
    projects_path = Path(settings.projects_json_path)
    projects = load_projects(projects_path)
    project_id = payload.id.strip()
    existing_ids = {str(item.get("id") or "") for item in projects}
    if project_id and project_id not in existing_ids:
        raise HTTPException(409, "Список проектов изменился. Откройте его заново.")
    if not project_id:
        project_id = create_project_id(payload.title, existing_ids)
    project = normalize_project(
        {
            "id": project_id,
            "title": payload.title,
            "subtitle": payload.subtitle,
            "description": payload.description,
            "url": link,
            "status": payload.status,
            "years": {"from": payload.year_from, "to": payload.year_to},
            "tags": payload.tags,
            "featured": payload.featured,
            "cover": {"type": payload.cover_type, "src": payload.cover_src},
            "sort": next(
                (int(item.get("sort") or 100) for item in projects if str(item.get("id")) == project_id),
                100 + len(projects) * 10,
            ),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        fallback_id=project_id,
    )
    replaced = False
    for index, item in enumerate(projects):
        if str(item.get("id")) == project_id:
            projects[index] = project
            replaced = True
            break
    if not replaced:
        projects.append(project)
    if project["featured"]:
        for item in projects:
            item["featured"] = str(item.get("id")) == project_id

    backup = backup_json_file(projects_path, Path(settings.projects_backups_dir), "projects")
    saved = save_projects(projects_path, projects)
    append_projects_audit_log(
        Path(settings.projects_audit_log_path),
        user.user_id,
        "miniapp_project_save",
        {"project_id": project_id, "created": not replaced, "backup_path": str(backup) if backup else None},
    )
    return {"ok": True, "project": next(item for item in saved if item["id"] == project_id), "projects": saved}


@app.post("/api/mini/site/projects/{project_id}/move")
async def mini_site_project_move(
    project_id: str,
    payload: MiniMovePayload,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    projects_path = Path(settings.projects_json_path)
    projects = load_projects(projects_path)
    if not any(str(item.get("id")) == project_id for item in projects):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Проект не найден")
    backup = backup_json_file(projects_path, Path(settings.projects_backups_dir), "projects")
    saved = save_projects(projects_path, move_sort(projects, project_id, payload.direction))
    append_projects_audit_log(
        Path(settings.projects_audit_log_path),
        user.user_id,
        "miniapp_project_move",
        {"project_id": project_id, "direction": payload.direction, "backup_path": str(backup) if backup else None},
    )
    return {"ok": True, "projects": saved}


@app.post("/api/mini/site/projects/{project_id}/cover")
async def mini_site_project_cover_upload(
    project_id: str,
    request: Request,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    projects_path = Path(settings.projects_json_path)
    projects = load_projects(projects_path)
    project = next((item for item in projects if str(item.get("id")) == project_id), None)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Проект не найден")
    try:
        body = await read_bounded_body(request, limit=10 * 1024 * 1024)
    except AssetUploadTooLarge as exc:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Обложка должна быть меньше 10 МБ") from exc
    if not body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Выберите изображение")
    extension = _avatar_extension(request.headers.get("content-type", ""), body)
    if extension is None:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Поддерживаются JPG, PNG и WebP")

    if getattr(settings, "telegram_mini_bot_id", 0):
        from app.services.public_projects import cleaned_cover
        try:
            body = await asyncio.to_thread(cleaned_cover, body)
        except (ValueError, OSError):
            raise HTTPException(415, "Нужна статичная обложка до 24 Мп в формате JPEG, PNG или WebP.") from None
        extension = "jpg"
        # A concurrent edit or removal during the upload must not be overwritten.
        projects = load_projects(projects_path)
        project = next((p for p in projects if p.get("id") == project_id), None)
        if project is None:
            raise HTTPException(409, "Проект больше не существует.")
    covers_dir = Path(settings.projects_assets_dir)
    covers_dir.mkdir(parents=True, exist_ok=True)
    file_name = f"{project_id}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}.{extension}"
    destination = covers_dir / file_name
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_bytes(body)
    temporary.replace(destination)
    try:
        cover_url = "/" + destination.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError as exc:
        temporary.unlink(missing_ok=True)
        destination.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Каталог обложек должен находиться внутри XASS",
        ) from exc

    project["cover"] = {"type": "image", "src": cover_url}
    project["updated_at"] = datetime.now(timezone.utc).isoformat()
    backup = backup_json_file(projects_path, Path(settings.projects_backups_dir), "projects")
    saved = save_projects(projects_path, projects)
    append_projects_audit_log(
        Path(settings.projects_audit_log_path),
        user.user_id,
        "miniapp_project_cover_upload",
        {
            "project_id": project_id,
            "file_name": file_name,
            "size": len(body),
            "backup_path": str(backup) if backup else None,
        },
    )
    return {
        "ok": True,
        "cover_url": cover_url,
        "project": next(item for item in saved if item["id"] == project_id),
        "projects": saved,
    }


@app.delete("/api/mini/site/projects/{project_id}")
async def mini_site_project_delete(
    project_id: str,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    projects_path = Path(settings.projects_json_path)
    projects = load_projects(projects_path)
    remaining = [item for item in projects if str(item.get("id")) != project_id]
    if len(remaining) == len(projects):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Проект не найден")
    if remaining and not any(bool(item.get("featured")) for item in remaining):
        remaining[0]["featured"] = True
    backup = backup_json_file(projects_path, Path(settings.projects_backups_dir), "projects")
    saved = save_projects(projects_path, remaining)
    append_projects_audit_log(
        Path(settings.projects_audit_log_path),
        user.user_id,
        "miniapp_project_delete",
        {"project_id": project_id, "backup_path": str(backup) if backup else None},
    )
    return {"ok": True, "projects": saved}


@app.get("/api/mini/agents/monitor/{file}")
async def monitor_file(file: str, user: MiniAppUser = Depends(require_mini_owner)):
    import pkgutil
    if file not in {"xass_monitor.py", "README.md", "xass-monitor.service"}:
        raise HTTPException(404, "Файл не найден.")
    try:
        if ".zip" in __file__:
            data = pkgutil.get_data("app", "monitor/" + file)
        else:
            data = (Path(__file__).resolve().parents[1] / "status_agents" / "server" / file).read_bytes()
    except OSError:
        data = None
    if not data:
        raise HTTPException(404, "Установите сервер XASS с пакетом мониторинга.")
    return Response(data, media_type="application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="{file}"', "Cache-Control":"private, no-store",
        "X-Content-Type-Options":"nosniff"})


@app.post("/api/mini/agents/pair-code")
async def mini_agent_pair_code(
    request: Request,
    payload: MiniAgentPairPayload | None = None,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    monitor = bool(payload and payload.server_monitor)
    try:
        result = await issue_pair_code(
            session,
            actor_user_id=user.user_id,
            ttl_minutes=settings.agent_pair_code_ttl_minutes,
            code_length=max(12, settings.agent_pair_code_length) if monitor else settings.agent_pair_code_length,
            owner_e2e_public_jwk=payload.e2e_public_jwk if payload and not monitor else None,
            server_monitor=monitor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await emit_notification(
        session,
        event_type="pair_code_created",
        title="Создан код привязки агента",
        message=f"Действует {result.ttl_minutes} мин.",
        details={"expires_at": result.expires_at, "code_hint": result.code[:2] + "…"},
        dedup_key=f"pair-code:{result.expires_at.isoformat()}",
        cooldown_sec=0,
    )
    await log_admin_action(
        session,
        user.user_id,
        "agent_pair_code_created",
        {"channel": "telegram" if request.headers.get("x-telegram-init-data") else "pwa", "expires_at": result.expires_at},
    )
    config = await get_or_create_app_config(session, settings)
    requested_server = (payload.server_url if payload else "").strip()
    if requested_server and normalize_server_origin(requested_server) is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid server URL")

    forwarded_origin = ""
    forwarded_host = (request.headers.get("x-forwarded-host") or "").strip()
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "https").split(",", 1)[0].strip()
    if forwarded_host:
        forwarded_origin = f"{forwarded_proto}://{forwarded_host}"
    server_url = next(
        (
            normalized
            for candidate in (
                requested_server,
                config.service_base_url or "",
                settings.profile_public_url or "",
                forwarded_origin,
                str(request.base_url),
            )
            if (normalized := normalize_server_origin(candidate)) is not None
        ),
        None,
    )
    if server_url is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Public server URL is not configured")
    if monitor:
        return {"ok": True, "code": result.code, "expires_at": result.expires_at.isoformat(),
                "ttl_minutes": result.ttl_minutes, "server_url": server_url, "server_monitor": True}
    connection = build_connection_profile(
        server_url=server_url,
        pair_code=result.code,
        expires_at=result.expires_at,
        source_name=payload.source_name if payload else "",
        e2e_public_jwk=result.owner_e2e_public_jwk,
    )
    return {
        "ok": True,
        "code": result.code,
        "expires_at": result.expires_at.isoformat(),
        "ttl_minutes": result.ttl_minutes,
        "server_url": server_url,
        "connection": connection,
        "qr_svg": connection_profile_svg(connection),
        "connection_file_name": "xass-connect.xass",
    }


@app.post("/api/mini/agents/pair-code/revoke")
async def mini_agent_pair_code_revoke(
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    revoked = await revoke_active_pair_codes(session)
    await log_admin_action(session, user.user_id, "agent_pair_code_revoked", {"revoked": revoked})
    return {"ok": True, "revoked": revoked}


@app.post("/api/mini/pwa/pair-link")
async def mini_pwa_pair_link(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    payload: MiniPwaPairPayload | None = None,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    requested_url = (payload.public_url if payload else "").strip()
    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",", 1)[0].strip()
    forwarded_proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",", 1)[0].strip()
    forwarded_origin = f"{forwarded_proto}://{forwarded_host}" if forwarded_host else ""
    public_url = next(
        (
            normalized
            for candidate in (requested_url, forwarded_origin, str(request.base_url))
            if (normalized := normalize_server_origin(candidate)) is not None
        ),
        None,
    )
    if public_url is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Укажите полный публичный адрес XASS")
    parsed = urlsplit(public_url)
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Для iPhone нужен HTTPS-адрес")

    config = await get_or_create_app_config(session, settings)
    if config.service_base_url != public_url:
        await set_service_base_url(session, config, public_url, user.user_id)

    result = await issue_pwa_pair_token(session, actor_user_id=user.user_id)
    link = f"{public_url}/miniapp.php?standalone=1#pair={quote(result.token, safe='')}"
    response.headers["Cache-Control"] = "no-store"

    menu_update_scheduled = bot_client is not None
    if menu_update_scheduled:
        background_tasks.add_task(_update_miniapp_menu_button, public_url)

    return {
        "ok": True,
        "public_url": public_url,
        "link": link,
        "expires_at": result.expires_at.isoformat(),
        "ttl_minutes": result.ttl_minutes,
        "menu_update_scheduled": menu_update_scheduled,
    }


@app.get("/api/mini/agent-installer")
async def mini_agent_installer_info(
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, object]:
    return {"ok": True, **installer_public_info(settings)}


@app.get("/api/mini/agent-installer/download")
async def mini_agent_installer_download(
    user: MiniAppUser = Depends(require_mini_owner),
) -> FileResponse:
    return _agent_installer_response()


@app.get("/api/mini/agent-installer/ticket")
async def mini_agent_installer_ticket(
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, object]:
    try:
        ticket = issue_installer_ticket(settings, user_id=user.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {
        "ok": True,
        "expires_in": 180,
        "download_path": f"/api/agent-installer/download?ticket={quote(ticket, safe='')}",
    }


@app.get("/api/mini/timeline")
async def mini_timeline(
    limit: int = 100,
    event_type: str = "",
    device: str = "",
    level: str = "",
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del user
    items = await timeline_items(
        session, limit=limit, event_type=event_type, device=device, level=level,
    )
    return {"ok": True, "items": items}


@app.get("/api/mini/rules")
async def mini_rules(
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    del user
    return {
        "ok": True,
        "rules": load_rules(Path(settings.rules_json_path)),
        "conditions": ["agent_offline", "cpu_high", "disk_low", "service_down", "agent_outdated"],
    }


@app.post("/api/mini/rules")
async def mini_rule_save(
    payload: MiniRulePayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        item = upsert_rule(Path(settings.rules_json_path), payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await log_admin_action(session, user.user_id, "automation_rule_saved", {"rule_id": item["id"], "condition": item["condition"]})
    return {"ok": True, "rule": item, "rules": load_rules(Path(settings.rules_json_path))}


@app.delete("/api/mini/rules/{rule_id}")
async def mini_rule_delete(
    rule_id: str,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not delete_rule(Path(settings.rules_json_path), rule_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Правило не найдено")
    await log_admin_action(session, user.user_id, "automation_rule_deleted", {"rule_id": rule_id})
    return {"ok": True, "rules": load_rules(Path(settings.rules_json_path))}


@app.get("/api/mini/scenarios")
async def mini_scenarios(user: MiniAppUser = Depends(require_mini_owner)) -> dict[str, Any]:
    return {"ok": True, "scenarios": all_scenarios(Path(settings.scenarios_json_path))}


@app.post("/api/mini/scenarios")
async def mini_scenario_save(
    payload: MiniScenarioPayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        scenario = upsert_scenario(Path(settings.scenarios_json_path), payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await log_admin_action(session, user.user_id, "scenario_saved", {"scenario_id": scenario["id"], "actions": scenario["actions"]})
    return {"ok": True, "scenario": scenario, "scenarios": all_scenarios(Path(settings.scenarios_json_path))}


@app.delete("/api/mini/scenarios/{scenario_id}")
async def mini_scenario_delete(
    scenario_id: str,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not delete_scenario(Path(settings.scenarios_json_path), scenario_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользовательский сценарий не найден")
    await log_admin_action(session, user.user_id, "scenario_deleted", {"scenario_id": scenario_id})
    return {"ok": True, "scenarios": all_scenarios(Path(settings.scenarios_json_path))}


@app.post("/api/mini/scenarios/{scenario_id}/run")
async def mini_scenario_run(
    scenario_id: str,
    payload: MiniScenarioRunPayload | None = None,
    x_xass_action_proof: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    scenario = find_scenario(Path(settings.scenarios_json_path), scenario_id)
    if scenario is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Сценарий не найден")
    if not bool(scenario.get("enabled", True)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Сценарий выключен")
    if scenario_is_dangerous(scenario):
        await _require_pwa_action_proof(
            session=session,
            user=user,
            telegram_init_data=x_telegram_init_data or "",
            action_proof=(payload.action_proof if payload else "") or x_xass_action_proof or "",
            purpose=f"scenario:{scenario_id}",
            binding={"scenario_id": scenario_id, "actions": scenario.get("actions") or [],
                     "devices": scenario.get("devices") or [], "delay_sec": scenario.get("delay_sec") or 0},
        )
    if not try_start_scenario(scenario_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Этот сценарий уже выполняется")
    try:
        config = await get_or_create_app_config(session, settings)
        execution = await execute_scenario(
            session,
            scenario=scenario,
            config=config,
            actor_user_id=user.user_id,
        )
        await log_admin_action(
            session,
            user.user_id,
            "scenario_run",
            {
                "scenario_id": scenario_id,
                "actions": scenario.get("actions") or [],
                "channel": "telegram" if miniapp_authenticate(x_telegram_init_data or "", settings) else "pwa",
                "commands": len(execution["commands"]),
                "skipped_offline": execution["skipped_offline"],
                "steps": execution["steps"],
            },
        )
        return {"ok": True, "scenario": scenario, **execution}
    finally:
        finish_scenario(scenario_id)


@app.get("/api/mini/scenarios/{scenario_id}/history")
async def mini_scenario_history(
    scenario_id: str,
    limit: int = 20,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del user
    rows = await list_admin_actions(session, limit=max(20, min(limit * 5, 200)), action="scenario_run")
    history = [
        _admin_action_json(item)
        for item in rows
        if isinstance(item.payload, dict) and str(item.payload.get("scenario_id") or "") == scenario_id
    ][: max(1, min(limit, 50))]
    return {"ok": True, "scenario_id": scenario_id, "history": history}


@app.get("/api/agent-installer/download")
async def agent_installer_ticket_download(ticket: str = "") -> FileResponse:
    if not verify_installer_ticket(settings, ticket):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Download link is invalid or expired")
    return _agent_installer_response()


@app.get("/api/mini/agents/{source_name}/screenshot")
async def mini_agent_screenshot(
    source_name: str,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del user
    source = await session.scalar(select(HeartbeatSource).where(HeartbeatSource.source_name == source_name))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Агент не найден")
    item = await asyncio.to_thread(latest_screenshot, settings, source.source_name)
    if item is None:
        return {"ok": True, "available": False, "screenshot": None}
    return {
        "ok": True,
        "available": True,
        "screenshot": {
            **{key: item.get(key) for key in ("token", "size", "sha256", "created_at", "expires_at", "cipher", "inner_type", "content_type")},
            "url": f"/api/mini/agents/{quote(source.source_name, safe='')}/assets/{item['token']}",
        },
    }


@app.get("/api/mini/agents/{source_name}/assets/{token}")
async def mini_agent_asset_download(
    source_name: str,
    token: str,
    user: MiniAppUser = Depends(require_mini_owner),
) -> FileResponse:
    del user
    loaded = await asyncio.to_thread(load_workspace_asset, settings, token, source_name=source_name)
    if loaded is None or loaded[0].get("kind") not in {"screenshot", "file_download"}:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Временный файл недоступен")
    metadata, path = loaded
    sealed = str(metadata.get("cipher") or "").startswith("xass-sealed")
    disposition = "inline" if metadata["kind"] == "screenshot" and not sealed else "attachment"
    return FileResponse(
        path,
        media_type="application/x-xass-sealed" if sealed else metadata["content_type"],
        filename=metadata["filename"],
        content_disposition_type=disposition,
        headers={"Cache-Control": "private, no-store", "X-XASS-Cipher": str(metadata.get("cipher") or "")},
    )


@app.post("/api/mini/agents/{source_name}/files/upload")
async def mini_agent_file_upload(
    source_name: str,
    request: Request,
    root: str,
    path: str = "",
    filename: str = "",
    x_telegram_init_data: str | None = Header(default=None),
    x_xass_action_proof: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    source = await session.scalar(select(HeartbeatSource).where(HeartbeatSource.source_name == source_name))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Агент не найден")
    try:
        root_name, relative_path = normalize_remote_location(root, path)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    safe_name = safe_workspace_filename(filename or request.headers.get("x-xass-filename"), "xass-file.bin")
    # Authenticate before consuming a potentially large/chunked request body.
    await _require_pwa_action_proof(
        session=session,
        user=user,
        telegram_init_data=x_telegram_init_data or "",
        action_proof=x_xass_action_proof or "",
        purpose=f"agent:file_upload:{source.source_name}",
        binding={
            "source_id": source.id,
            "command": "file_upload",
            "payload": {"root": root_name, "path": relative_path, "filename": safe_name},
        },
    )
    try:
        body = await read_asset_body(request, settings, kind="file_upload")
    except AssetUploadTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    metadata: dict[str, Any] | None = None
    try:
        metadata = await asyncio.to_thread(
            store_workspace_asset,
            settings,
            source_name=source.source_name,
            kind="file_upload",
            filename=safe_name,
            content_type=request.headers.get("content-type", "application/octet-stream"),
            body=body,
            ttl_seconds=30 * 60,
            cipher=request.headers.get("x-xass-cipher", ""),
            inner_type=request.headers.get("x-xass-inner-type", ""),
        )
        command = await enqueue_agent_command(
            session,
            source_name=source.source_name,
            command="file_upload",
            payload={
                "root": root_name,
                "path": relative_path,
                "asset_token": metadata["token"],
                "filename": metadata["filename"],
            },
            actor_user_id=user.user_id,
        )
    except ValueError as exc:
        if metadata:
            await asyncio.to_thread(delete_workspace_asset, settings, metadata["token"])
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception:
        if metadata:
            await asyncio.to_thread(delete_workspace_asset, settings, metadata["token"])
        raise
    await log_admin_action(
        session,
        user.user_id,
        "agent_file_upload",
        {"source_name": source.source_name, "root": root_name, "path": relative_path, "filename": metadata["filename"], "command_id": command.id},
    )
    return {"ok": True, "command": {"id": command.id, "status": command.status}, "filename": metadata["filename"]}


@app.delete("/api/mini/agents/{source_name}")
async def mini_agent_detach(
    source_name: str,
    payload: MiniAgentDetachPayload,
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if payload.confirm_name != source_name:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Подтвердите отвязку выбранного агента")
    await _require_pwa_action_proof(
        session=session, user=user, telegram_init_data=x_telegram_init_data or "",
        action_proof=payload.action_proof, purpose=f"agent:detach:{payload.source_id}:{source_name}",
        binding={"source_id": payload.source_id, "confirm_name": payload.confirm_name},
    )
    try:
        result = await detach_agent(
            session, source_name=source_name, source_id=payload.source_id, actor_user_id=user.user_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {"ok": True, "detached": True, "already_detached": result.source is None,
            "cancelled_commands": result.cancelled_commands, "archives_preserved": True}


@app.post("/api/mini/agents/{source_name}/commands")
async def mini_agent_command(
    source_name: str,
    payload: MiniAgentCommandPayload,
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    source = await session.scalar(select(HeartbeatSource).where(HeartbeatSource.source_name == source_name))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    command_name = payload.command.strip().lower()
    command_payload = payload.payload if isinstance(payload.payload, dict) else {}
    if command_name == "native_update":
        from pc_client.native_update_request import normalize_request
        try:
            command_payload = normalize_request(command_payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if command_name in {"files_list", "file_download", "file_delete"}:
        try:
            root_name, relative_path = normalize_remote_location(command_payload.get("root"), command_payload.get("path"))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if command_name in {"file_download", "file_delete"} and not relative_path:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Выберите файл")
        command_payload = {"root": root_name, "path": relative_path}
    if command_name == "clipboard_set":
        command_payload = _normalize_clipboard_payload(command_payload)
    if command_name in {"reboot", "shutdown"}:
        try:
            delay_sec = int(command_payload.get("delay_sec") or 0)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Задержка должна быть числом секунд") from exc
        if delay_sec < 0 or delay_sec > 3600:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Задержка должна быть от 0 до 3600 секунд")
        command_payload["delay_sec"] = delay_sec
    if command_name in DANGEROUS_AGENT_COMMANDS | SENSITIVE_AGENT_COMMANDS:
        await _require_pwa_action_proof(
            session=session,
            user=user,
            telegram_init_data=x_telegram_init_data or "",
            action_proof=payload.action_proof,
            purpose=f"agent:{command_name}:{source.source_name}",
            binding={"source_id": source.id, "command": command_name, "payload": command_payload},
        )
    try:
        item = await enqueue_agent_command(
            session,
            source_name=source.source_name,
            command=command_name,
            payload=command_payload,
            actor_user_id=user.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await log_admin_action(
        session,
        user.user_id,
        "agent_command",
        {
            "command_id": item.id,
            "source_name": item.source_name,
            "command": item.command,
            "channel": "telegram" if miniapp_authenticate(x_telegram_init_data or "", settings) else "pwa",
            "status": item.status,
        },
    )
    return {
        "ok": True,
        "command": {
            "id": item.id,
            "source_name": item.source_name,
            "command": item.command,
            "status": item.status,
            "created_at": item.created_at.isoformat(),
        },
    }


@app.get("/api/mini/agents/{source_name}/commands")
async def mini_agent_commands(
    source_name: str,
    limit: int = 30,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    source = await session.scalar(select(HeartbeatSource).where(HeartbeatSource.source_name == source_name))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Агент не найден")
    rows = await list_agent_commands(session, source_name=source.source_name, limit=limit)
    return {
        "ok": True,
        "commands": [
            {
                "id": item.id,
                "command": item.command,
                "status": item.status,
                "payload": item.payload or {},
                "result": item.result or {},
                "created_at": item.created_at.isoformat(),
                "not_before_at": item.not_before_at.isoformat() if item.not_before_at else None,
                "delivered_at": item.delivered_at.isoformat() if item.delivered_at else None,
                "completed_at": item.completed_at.isoformat() if item.completed_at else None,
                "can_cancel": item.status == "pending",
            }
            for item in rows
        ],
    }


@app.get("/api/mini/agents/{source_name}/history")
async def mini_agent_state_history(
    source_name: str,
    limit: int = 48,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del user
    source = await session.scalar(select(HeartbeatSource).where(HeartbeatSource.source_name == source_name))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Агент не найден")
    rows = list(
        await session.scalars(
            select(AgentStateSnapshot)
            .where(AgentStateSnapshot.source_name == source.source_name)
            .order_by(AgentStateSnapshot.id.desc())
            .limit(max(1, min(limit, 200)))
        )
    )
    return {
        "ok": True,
        "history": [
            {
                "id": item.id,
                "is_online": bool(item.is_online),
                "metrics": item.metrics or {},
                "agent_version": item.agent_version,
                "last_error": item.last_error or "",
                "created_at": item.created_at.isoformat(),
            }
            for item in rows
        ],
    }


@app.delete("/api/mini/agents/{source_name}/commands/{command_id}")
async def mini_agent_command_cancel(
    source_name: str,
    command_id: int,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    item = await cancel_agent_command(
        session,
        source_name=source_name,
        command_id=command_id,
        actor_user_id=user.user_id,
    )
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Команда уже доставлена, выполнена или не существует",
        )
    return {"ok": True, "command_id": item.id, "status": item.status}


@app.post("/api/mini/agents/{source_name}/archive")
async def mini_agent_archive_target(
    source_name: str,
    payload: MiniArchiveTargetPayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        target = await set_archive_target(
            session,
            source_name=source_name,
            enabled=payload.enabled,
            actor_user_id=user.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {"ok": True, "source_name": target.source_name, "enabled": bool(target.enabled)}


@app.post("/api/mini/setting")
async def mini_setting(
    payload: MiniSettingPayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    config = await get_or_create_app_config(session, settings)
    key = (payload.key or "").strip()
    value = payload.value
    actor = user.user_id

    try:
        if key == "save_mode_cycle":
            config = await cycle_save_mode(session, config, actor)
        elif key == "save_mode":
            config = await set_save_mode(session, config, SaveMode(str(value)), actor)
        elif key == "timeout":
            minutes = max(1, min(int(value), 1440))
            config.heartbeat_timeout_minutes = minutes
            await session.commit()
            await session.refresh(config)
        elif key == "quiet_toggle":
            config = await toggle_quiet_hours(session, config, actor)
        elif key == "quiet_window":
            start_minute, end_minute = parse_time_range(str(value))
            config = await set_quiet_hours_window(session, config, start_minute=start_minute, end_minute=end_minute, actor_user_id=actor)
        elif key == "away_toggle":
            config = await toggle_away_mode(session, config, actor)
        elif key == "away_off":
            config = await set_away_mode(session, config, False, actor)
        elif key == "away_for":
            config = await set_away_for_minutes(session, config, minutes=int(value), actor_user_id=actor)
        elif key == "away_message":
            config = await set_away_message(session, config, str(value), actor)
        elif key == "away_schedule":
            enabled = bool(value.get("enabled")) if isinstance(value, dict) else False
            rng = str(value.get("range") or "") if isinstance(value, dict) else ""
            start_minute = end_minute = None
            if rng:
                start_minute, end_minute = parse_time_range(rng)
            config = await set_away_schedule(session, config, enabled=enabled, start_minute=start_minute, end_minute=end_minute, actor_user_id=actor)
        elif key == "now_source":
            source_aliases = {"pc": "pc_agent", "pc_agent": "pc_agent", "iphone": "iphone", "ios": "iphone", "vk": "vk"}
            target = source_aliases.get(str(value).strip().lower())
            if not target:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown source")
            set_profile_now_playing_source(settings, target)
            await sync_profile_now_playing_from_heartbeat(session, settings, config.heartbeat_timeout_minutes)
        elif key == "discord_tag":
            tag = str(value or "").strip()
            profile_path = Path(settings.profile_json_path)
            ensure_profile_exists(profile_path)
            p = load_profile(profile_path)
            p["discord_tag"] = tag
            save_profile(profile_path, p)
        elif key == "vk_app_id":
            raw = str(value or "").strip()
            if raw and not raw.isdigit():
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="VK App ID должен быть числом")
            profile_path = Path(settings.profile_json_path)
            ensure_profile_exists(profile_path)
            p = load_profile(profile_path)
            p["vk_app_id"] = raw
            save_profile(profile_path, p)
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown setting key: {key}")
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    profile = load_profile(Path(settings.profile_json_path))
    return {
        "ok": True,
        "settings": {
            "save_mode": config.save_mode,
            "timeout_minutes": config.heartbeat_timeout_minutes,
            "quiet_enabled": bool(config.quiet_hours_enabled),
            "quiet_start": config.quiet_hours_start_minute,
            "quiet_end": config.quiet_hours_end_minute,
            "away_enabled": bool(config.away_mode_enabled),
            "away_until_at": config.away_until_at.isoformat() if config.away_until_at else None,
            "away_message": config.away_mode_message or "",
            "away_schedule_enabled": bool(config.away_schedule_enabled),
            "away_schedule_start": config.away_schedule_start_minute,
            "away_schedule_end": config.away_schedule_end_minute,
        },
        "status": _build_mini_status(profile),
    }


@app.get("/api/mini/logs")
async def mini_logs(
    user: MiniAppUser = Depends(require_mini_user),
    session: AsyncSession = Depends(get_session),
    limit: int = 30,
) -> dict[str, Any]:
    bounded = max(1, min(int(limit), 100))
    if settings.telegram_mini_bot_id:
        from app.services.owner_archive import thread
        page = await thread(session, user.user_id, limit=bounded)
        return {"ok": True, "logs": list(reversed(page["messages"]))}
    rows = list(await session.scalars(select(MessageLog).order_by(MessageLog.id.desc()).limit(bounded)))
    logs = [
        {
            "id": row.id,
            "chat_title": row.chat_title or "",
            "chat_type": row.chat_type,
            "from_username": row.from_username or "",
            "direction": row.direction,
            "text": (row.text_content or "")[:400],
            "deleted": bool(row.deleted),
            "edited": row.edited_at is not None,
            "date": (row.message_date or row.created_at).isoformat() if (row.message_date or row.created_at) else None,
        }
        for row in rows
    ]
    return {"ok": True, "logs": logs}


@app.get("/api/mini/server/overview")
async def mini_server_overview(
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not settings.telegram_mini_bot_id or not user.is_owner:
        raise HTTPException(403, "Требуется вход владельца на Synology")
    from app.inbox_models import InboxPreferences
    from app.models import BusinessConnection
    from app.services.inbox_links import linked_ids
    from app.services.inbox_ui import live_cards, sound_enabled
    from app.services.owner_archive import summary
    me = user.user_id
    prefs = await session.get(InboxPreferences, me)
    cfg = await session.get(AppConfig, 1)
    connected = await session.scalar(select(func.count()).select_from(BusinessConnection).where(
        BusinessConnection.user_id == me, BusinessConnection.user_chat_id == me,
        BusinessConnection.is_enabled.is_(True)))
    worker = worker_snapshot(settings.telegram_worker_status, detailed=True)
    links = sorted(await session.scalars(linked_ids(me)))
    return {
        "ok": True, "version": APP_VERSION, "worker": worker, "linked": links,
        "archive": await summary(session, me),
        "personal": {
            "connected": bool(connected),
            "saving": bool(connected and cfg and prefs and prefs.enabled and not prefs.erasure_requested_at
                           and cfg.save_mode in (SaveMode.SAVE_BASIC, SaveMode.SAVE_PRIVATE_ONLY, SaveMode.SAVE_FULL)),
            "notify": bool(prefs and prefs.digests), "cards": bool(prefs and live_cards(prefs, me)),
            "sound": bool(prefs and sound_enabled(prefs, me)),
            "quiet": bool(cfg and is_quiet_hours(cfg, settings)),
        },
        "integrations": {
            "discord": "http_only" if settings.discord_public_key else "not_configured",
            "hermes": "configured" if settings.xass_hermes_chat_enabled else "disabled",
        },
    }


@app.get("/api/mini/archive/links")
async def mini_archive_links(
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not settings.telegram_mini_bot_id or not user.is_owner:
        raise HTTPException(403, "Требуется вход владельца на Synology")
    from app.services.inbox_links import linked_ids
    return {"ok": True, "linked": sorted(await session.scalars(linked_ids(user.user_id)))}


@app.get("/api/mini/archive/changes")
async def mini_archive_changes(
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
    kind: str = "delete",
    account: int = 0,
    limit: int = 80,
    before: int = 0,
) -> dict[str, Any]:
    if not settings.telegram_mini_bot_id or not user.is_owner:
        raise HTTPException(403, "Требуется вход владельца на Synology")
    if kind not in {"delete", "edit"} or not 0 <= before < 2**53 or not -1 <= account < 2**53:
        raise HTTPException(422, "Проверьте фильтр и позицию в архиве")
    from app.services.owner_archive import thread
    return await thread(session, user.user_id, limit=limit, before=before, feed=True, scope=account,
                        deleted_only=kind == "delete", edited_only=kind == "edit")


@app.get("/api/mini/conversations")
async def mini_conversations(
    user: MiniAppUser = Depends(require_mini_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if settings.telegram_mini_bot_id:
        from app.services.owner_archive import conversations
        return await conversations(session, user.user_id)
    summary_rows = (
        await session.execute(
            select(
                MessageLog.chat_id,
                func.count(MessageLog.id),
                func.sum(case((MessageLog.deleted.is_(True), 1), else_=0)),
                func.max(MessageLog.id),
            )
            .group_by(MessageLog.chat_id)
            .order_by(func.max(MessageLog.id).desc())
        )
    ).all()
    latest_ids = [int(row[3]) for row in summary_rows if row[3] is not None]
    latest_rows = list(await session.scalars(select(MessageLog).where(MessageLog.id.in_(latest_ids)))) if latest_ids else []
    latest_by_id = {row.id: row for row in latest_rows}
    pinned_chat_ids = set(await session.scalars(select(PinnedConversation.chat_id)))
    chats: list[dict[str, Any]] = []
    for source_chat_id, message_count, deleted_count, latest_id in summary_rows:
        latest = latest_by_id.get(int(latest_id))
        if latest is None:
            continue
        edited_count = int(
            await session.scalar(
                select(func.count(MessageLog.id)).where(
                    MessageLog.chat_id == source_chat_id,
                    MessageLog.edited_at.is_not(None),
                )
            )
            or 0
        )
        media_count = int(
            await session.scalar(
                select(func.count(MediaAsset.id))
                .join(MessageLog, MessageLog.id == MediaAsset.message_id)
                .where(MessageLog.chat_id == source_chat_id, MediaAsset.archive_allowed.is_(True))
            )
            or 0
        )
        chats.append(
            {
                "chat_id": source_chat_id,
                "title": latest.chat_title or latest.from_username or str(source_chat_id),
                "chat_type": latest.chat_type,
                "count": int(message_count or 0),
                "deleted": int(deleted_count or 0),
                "edited": edited_count,
                "media": media_count,
                "pinned": int(source_chat_id) in pinned_chat_ids,
                "last_text": (latest.text_content or "Медиа / сообщение без текста")[:160],
                "last_date": (latest.message_date or latest.created_at).isoformat(),
            }
        )
    chats.sort(key=lambda item: item["last_date"], reverse=True)
    chats.sort(key=lambda item: not item["pinned"])
    return {"ok": True, "chats": chats, "archive": await archive_summary(session)}


@app.post("/api/mini/conversations/{chat_id}/pin")
async def mini_conversation_pin(
    chat_id: int,
    payload: MiniConversationPinPayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    existing = await session.scalar(select(PinnedConversation).where(PinnedConversation.chat_id == chat_id))
    if settings.telegram_mini_bot_id:
        from app.services.owner_archive import thread
        if (not user.is_owner or (existing and existing.pinned_by_user_id != user.user_id)
                or not (await thread(session, user.user_id, chat_id, limit=1))["messages"]):
            raise HTTPException(404, "Диалог недоступен")
    if payload.pinned and existing is None:
        session.add(PinnedConversation(chat_id=chat_id, pinned_by_user_id=user.user_id))
    elif not payload.pinned and existing is not None:
        await session.delete(existing)
    await session.commit()
    return {"ok": True, "chat_id": chat_id, "pinned": payload.pinned}


@app.get("/api/mini/conversations/{chat_id}/avatar")
async def mini_conversation_avatar(
    chat_id: int,
    user: MiniAppUser = Depends(require_mini_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    if bot_client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Telegram avatar is unavailable")
    cache_dir = Path(settings.conversation_avatar_cache_dir)
    cached = await asyncio.to_thread(
        load_cached_avatar,
        cache_dir,
        chat_id,
        ttl_seconds=max(1, settings.conversation_avatar_cache_ttl_hours) * 3600,
    )
    if cached is not None:
        body, media_type = cached
        return Response(content=body, media_type=media_type, headers={"Cache-Control": "private, max-age=300"})
    negative_cached = await asyncio.to_thread(
        missing_cache_is_fresh,
        cache_dir,
        chat_id,
        ttl_seconds=settings.conversation_avatar_failure_ttl_seconds,
    )
    if negative_cached:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Telegram avatar is unavailable")
    latest = await session.scalar(
        select(MessageLog)
        .where(MessageLog.chat_id == chat_id)
        .order_by(MessageLog.id.desc())
        .limit(1)
    )
    if latest is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    file_id = ""
    try:
        async with asyncio.timeout(max(0.5, settings.conversation_avatar_fetch_timeout_seconds)):
            async with conversation_avatar_fetch_slots:
                cached = await asyncio.to_thread(
                    load_cached_avatar,
                    cache_dir,
                    chat_id,
                    ttl_seconds=max(1, settings.conversation_avatar_cache_ttl_hours) * 3600,
                )
                if cached is not None:
                    body, media_type = cached
                    return Response(content=body, media_type=media_type, headers={"Cache-Control": "private, max-age=300"})
                if latest.chat_type == "private":
                    user_id = latest.from_user_id
                    if not user_id:
                        user_id = await session.scalar(
                            select(MessageLog.from_user_id)
                            .where(MessageLog.chat_id == chat_id, MessageLog.from_user_id.is_not(None))
                            .order_by(MessageLog.id.desc())
                            .limit(1)
                        )
                    photos = await bot_client.get_user_profile_photos(int(user_id or chat_id), limit=1)
                    groups = photos.get("photos") if isinstance(photos.get("photos"), list) else []
                    sizes = groups[0] if groups and isinstance(groups[0], list) else []
                    if sizes:
                        file_id = str(sizes[-1].get("file_id") or "")
                else:
                    chat = await bot_client.get_chat(chat_id)
                    photo = chat.get("photo") if isinstance(chat.get("photo"), dict) else {}
                    file_id = str(photo.get("small_file_id") or "")
                if not file_id:
                    raise ValueError("No avatar")
                telegram_file = await bot_client.get_file(file_id)
                file_path = str(telegram_file.get("file_path") or "")
                if not file_path:
                    raise ValueError("No avatar path")
                body, media_type = await bot_client.download_file_bytes(
                    file_path, max_bytes=settings.conversation_avatar_max_bytes,
                )
                if not media_type.startswith("image/") or not body or len(body) > settings.conversation_avatar_max_bytes:
                    raise ValueError("Invalid avatar response")
                await asyncio.to_thread(store_cached_avatar, cache_dir, chat_id, body, media_type)
    except Exception as exc:
        logger.debug("Conversation avatar unavailable for chat_id=%s: %s", chat_id, exc)
        await asyncio.to_thread(mark_avatar_missing, cache_dir, chat_id)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Telegram avatar is unavailable") from exc
    return Response(
        content=body,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


@app.get("/api/mini/conversations/{chat_id}")
async def mini_conversation_messages(
    chat_id: int,
    user: MiniAppUser = Depends(require_mini_user),
    session: AsyncSession = Depends(get_session),
    limit: int = 100,
    before: int = 0,
    deleted_only: bool = False,
    edited_only: bool = False,
    media_only: bool = False,
) -> dict[str, Any]:
    if settings.telegram_mini_bot_id:
        from app.services.owner_archive import thread
        return await thread(session, user.user_id, chat_id, limit=limit, before=before,
                            deleted_only=deleted_only, edited_only=edited_only, media_only=media_only)
    query = select(MessageLog).where(MessageLog.chat_id == chat_id)
    if before > 0:
        query = query.where(MessageLog.id < before)
    if deleted_only:
        query = query.where(MessageLog.deleted.is_(True))
    if edited_only:
        query = query.where(MessageLog.edited_at.is_not(None))
    if media_only:
        query = query.where(MessageLog.media_assets.any(MediaAsset.archive_allowed.is_(True)))
    bounded = max(1, min(limit, 200))
    fetched = list(await session.scalars(query.order_by(MessageLog.id.desc()).limit(bounded + 1)))
    has_more = len(fetched) > bounded
    rows = fetched[:bounded]
    reply_ids = {int(row.reply_to_message_id) for row in rows if row.reply_to_message_id is not None}
    reply_rows = list(
        await session.scalars(
            select(MessageLog).where(
                MessageLog.chat_id == chat_id,
                MessageLog.telegram_message_id.in_(reply_ids),
            )
        )
    ) if reply_ids else []
    replies = {item.telegram_message_id: item for item in reply_rows}
    messages: list[dict[str, Any]] = []
    for row in reversed(rows):
        revisions = list(
            await session.scalars(
                select(MessageRevision).where(MessageRevision.message_id == row.id).order_by(MessageRevision.id.asc())
            )
        )
        assets = list(
            await session.scalars(
                select(MediaAsset).where(
                    MediaAsset.message_id == row.id,
                    MediaAsset.archive_allowed.is_(True),
                )
            )
        )
        messages.append(
            {
                "id": row.id,
                "telegram_message_id": row.telegram_message_id,
                "chat_id": row.chat_id,
                "chat_title": row.chat_title or "",
                "from_username": row.from_username or "",
                "direction": row.direction,
                "text": row.text_content or "",
                "deleted": bool(row.deleted),
                "deleted_at": row.deleted_at.isoformat() if row.deleted_at else None,
                "edited": row.edited_at is not None,
                "forwarded_from": forwarded_from_label(row.raw_event if isinstance(row.raw_event, dict) else {}),
                "reactions": (
                    row.raw_event.get("_xass_reactions", [])
                    if isinstance(row.raw_event, dict) and isinstance(row.raw_event.get("_xass_reactions"), list)
                    else []
                ),
                "media_group_id": str((row.raw_event or {}).get("media_group_id") or "") if isinstance(row.raw_event, dict) else "",
                "reply": (
                    {
                        "telegram_message_id": replies[row.reply_to_message_id].telegram_message_id,
                        "from_username": replies[row.reply_to_message_id].from_username or "",
                        "text": (replies[row.reply_to_message_id].text_content or "Медиа")[:240],
                    }
                    if row.reply_to_message_id in replies
                    else ({"telegram_message_id": row.reply_to_message_id, "from_username": "", "text": "Сообщение недоступно"} if row.reply_to_message_id else None)
                ),
                "date": (row.message_date or row.created_at).isoformat(),
                "revisions": [
                    {"event": item.event_type, "text": item.text_content or "", "date": item.created_at.isoformat()}
                    for item in revisions
                ],
                "media": [
                    {"id": asset.id, "type": asset.media_type, "mime_type": asset.mime_type or "", "size": asset.file_size}
                    for asset in assets
                ],
            }
        )
    return {"ok": True, "chat_id": chat_id, "messages": messages, "has_more": has_more}


@app.get("/api/mini/media/{asset_id}")
async def mini_conversation_media(
    asset_id: int,
    user: MiniAppUser = Depends(require_mini_user),
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    if settings.telegram_mini_bot_id:
        from app.services.owner_archive import attachment
        return await attachment(session, user.user_id, asset_id, settings.media_root)
    asset = await session.get(MediaAsset, asset_id)
    if asset is None or not asset.archive_allowed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media is not enabled in the current save mode")
    return await _telegram_media_response(asset, session, inline=True)


@app.get("/api/mini/music")
async def mini_music(
    q: str = "",
    user: MiniAppUser = Depends(require_mini_user),
) -> dict[str, Any]:
    query = (q or "").strip()
    if not query:
        profile = load_profile(Path(settings.profile_json_path))
        query = str(profile.get("now_listening_text") or "").strip()
    if not query:
        return {"ok": False, "detail": "Нет трека для поиска"}
    try:
        card = await asyncio.wait_for(build_music_card(query), timeout=3.0)
    except Exception:
        card = fallback_music_card(query)
    links = build_search_links(card)
    return {
        "ok": bool(card.query),
        "query": card.query,
        "artist": card.artist,
        "title": card.title,
        "album": card.album,
        "artwork_url": card.artwork_url,
        "album_url": card.album_url,
        "links": links,
    }


@app.get("/api/mini/quotes")
async def mini_quotes_list(user: MiniAppUser = Depends(require_mini_user)) -> dict[str, Any]:
    quotes = load_quotes(Path(settings.quotes_json_path))
    return {"ok": True, "quotes": quotes}


@app.post("/api/mini/quotes")
async def mini_quotes_add(
    payload: MiniQuotePayload,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    entry = add_quote(Path(settings.quotes_json_path), payload.text)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Пустая цитата")
    quotes = load_quotes(Path(settings.quotes_json_path))
    return {"ok": True, "added": entry, "quotes": quotes}


@app.delete("/api/mini/quotes/{quote_id}")
async def mini_quotes_delete(
    quote_id: str,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    removed = delete_quote(Path(settings.quotes_json_path), quote_id)
    if not removed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Цитата не найдена")
    quotes = load_quotes(Path(settings.quotes_json_path))
    return {"ok": True, "quotes": quotes}


@app.post("/api/mini/quotes/{quote_id}/move")
async def mini_quotes_move(
    quote_id: str,
    payload: MiniMovePayload,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    del user
    try:
        quotes = move_quote(Path(settings.quotes_json_path), quote_id, payload.direction)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {"ok": True, "quotes": quotes}


@app.put("/api/mini/quotes/{quote_id}")
async def mini_quotes_update(
    quote_id: str,
    payload: MiniQuotePayload,
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    updated = update_quote(Path(settings.quotes_json_path), quote_id, payload.text)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Цитата не найдена или текст пуст")
    return {"ok": True, "updated": updated, "quotes": load_quotes(Path(settings.quotes_json_path))}


@app.get("/api/mini/config/export")
async def mini_config_export(
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _build_config_bundle(session)


@app.post("/api/mini/config/export-encrypted")
async def mini_config_export_encrypted(
    payload: MiniConfigExportPayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    bundle = await _build_config_bundle(session)
    encrypted = await asyncio.to_thread(encrypt_backup, bundle, payload.passphrase)
    await log_admin_action(session, user.user_id, "config_exported", {"encrypted": True})
    return encrypted


@app.post("/api/mini/config/preview")
async def mini_config_preview(
    payload: MiniEncryptedConfigPayload,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del user
    try:
        decrypted = await asyncio.to_thread(decrypt_backup, payload.bundle, payload.passphrase)
        candidate = MiniConfigBundlePayload.model_validate(decrypted)
        projects = normalize_projects(candidate.projects)
        quotes = normalize_quotes(candidate.quotes)
        scenarios = normalize_scenarios(candidate.scenarios)
        normalize_profile(candidate.profile)
        normalize_site_config(candidate.site_config)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    current_bundle = await _build_config_bundle(session)
    return {
        "ok": True,
        "preview": {
            "profile": True,
            "projects": {"current": len(current_bundle["projects"]), "incoming": len(projects)},
            "quotes": {"current": len(current_bundle["quotes"]), "incoming": len(quotes)},
            "scenarios": {"current": len(current_bundle["scenarios"]), "incoming": len(scenarios)},
            "rules": {"current": len(current_bundle["rules"]), "incoming": len(candidate.rules)},
            "notification_rules": len(candidate.notifications),
            "archive_targets": len(candidate.archive.get("targets") or []),
            "agents_are_informational": len(candidate.agents),
            "incompatible": [],
            "secrets_preserved": True,
        },
    }


@app.post("/api/mini/config/restore")
async def mini_config_restore(
    payload: MiniConfigBundlePayload,
    x_xass_action_proof: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if payload.bundle_format != "xass-config":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Это не резервная копия XASS")
    await _require_pwa_action_proof(
        session=session,
        user=user,
        telegram_init_data=x_telegram_init_data or "",
        action_proof=x_xass_action_proof or "",
        purpose="config:restore",
    )
    try:
        current_profile = load_profile(Path(settings.profile_json_path))
        restored_profile = normalize_profile(payload.profile)
        for secret_field in ("iphone_hook_key", "vk_access_token"):
            restored_profile[secret_field] = current_profile.get(secret_field, "")
        restored_projects = normalize_projects(payload.projects)
        restored_site_config = normalize_site_config(payload.site_config)
        restored_quotes = normalize_quotes(payload.quotes)
        restored_settings = payload.settings if isinstance(payload.settings, dict) else {}
        restored_scenarios = normalize_scenarios(payload.scenarios)
        restored_rules = [
            normalized
            for index, item in enumerate(payload.rules, start=1)
            if (normalized := normalize_rule(item, f"rule-{index}")) is not None
        ]
        restored_mode = SaveMode(str(restored_settings.get("save_mode") or SaveMode.SAVE_BASIC.value)).value
        timeout_minutes = max(1, min(int(restored_settings.get("heartbeat_timeout_minutes") or 10), 1440))
        quiet_start = _minute_or_none(restored_settings.get("quiet_hours_start_minute"))
        quiet_end = _minute_or_none(restored_settings.get("quiet_hours_end_minute"))
        away_start = _minute_or_none(restored_settings.get("away_schedule_start_minute"))
        away_end = _minute_or_none(restored_settings.get("away_schedule_end_minute"))
        service_base_url = str(restored_settings.get("service_base_url") or "").strip()
        if service_base_url:
            normalized_origin = normalize_server_origin(service_base_url)
            if normalized_origin is None:
                raise ValueError("Публичный адрес в резервной копии некорректен")
            service_base_url = normalized_origin
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Резервная копия повреждена: {exc}") from exc

    profile_path = Path(settings.profile_json_path)
    projects_path = Path(settings.projects_json_path)
    site_config_path = Path(settings.site_config_json_path)
    quotes_path = Path(settings.quotes_json_path)
    projects_backup = backup_json_file(projects_path, Path(settings.projects_backups_dir), "projects")
    site_backup = backup_json_file(site_config_path, Path(settings.projects_backups_dir), "site_config")
    quotes_backup = backup_json_file(quotes_path, Path(settings.profile_backups_dir), "quotes")
    _, profile_backup, _ = save_profile_with_backup(
        profile_path=profile_path,
        backup_dir=Path(settings.profile_backups_dir),
        audit_log_path=Path(settings.profile_audit_log_path),
        actor_user_id=user.user_id,
        action="miniapp_config_restore",
        profile_data=restored_profile,
    )
    save_projects(projects_path, restored_projects)
    save_site_config(site_config_path, restored_site_config)
    save_quotes(quotes_path, restored_quotes)
    save_scenarios(Path(settings.scenarios_json_path), restored_scenarios)
    save_rules(Path(settings.rules_json_path), restored_rules)

    restored_notification_rules = 0
    for item in payload.notifications:
        if not isinstance(item, dict):
            continue
        try:
            await save_notification_preference(
                session,
                event_type=str(item.get("event_type") or ""),
                channels=[str(channel) for channel in item.get("channels") or []],
                priority=str(item.get("priority") or "normal"),
                quiet_hours=bool(item.get("quiet_hours", True)),
                actor_user_id=user.user_id,
            )
            restored_notification_rules += 1
        except ValueError:
            continue

    restored_archive_targets = 0
    for source_name in payload.archive.get("targets") if isinstance(payload.archive.get("targets"), list) else []:
        try:
            await set_archive_target(
                session,
                source_name=str(source_name),
                enabled=True,
                actor_user_id=user.user_id,
            )
            restored_archive_targets += 1
        except ValueError:
            continue

    config = await get_or_create_app_config(session, settings)
    config.save_mode = restored_mode
    config.heartbeat_timeout_minutes = timeout_minutes
    config.quiet_hours_enabled = bool(restored_settings.get("quiet_hours_enabled"))
    config.quiet_hours_start_minute = quiet_start
    config.quiet_hours_end_minute = quiet_end
    config.away_mode_enabled = bool(restored_settings.get("away_mode_enabled"))
    config.away_mode_message = str(restored_settings.get("away_mode_message") or "")[:4000]
    config.away_schedule_enabled = bool(restored_settings.get("away_schedule_enabled"))
    config.away_schedule_start_minute = away_start
    config.away_schedule_end_minute = away_end
    config.service_base_url = service_base_url or None
    config.iphone_shortcut_url = str(restored_settings.get("iphone_shortcut_url") or "")[:1000] or None
    config.updated_by_user_id = user.user_id
    await session.commit()
    await log_admin_action(
        session,
        user.user_id,
        "config_restored",
        {
            "profile_backup": str(profile_backup) if profile_backup else None,
            "projects_backup": str(projects_backup) if projects_backup else None,
            "site_backup": str(site_backup) if site_backup else None,
            "quotes_backup": str(quotes_backup) if quotes_backup else None,
        },
    )
    return {
        "ok": True,
        "restored": {
            "profile": True,
            "projects": len(restored_projects),
            "quotes": len(restored_quotes),
            "scenarios": len(restored_scenarios),
            "rules": len(restored_rules),
            "notification_rules": restored_notification_rules,
            "archive_targets": restored_archive_targets,
        },
    }


@app.post("/api/mini/config/restore-encrypted")
async def mini_config_restore_encrypted(
    payload: MiniEncryptedConfigPayload,
    x_xass_action_proof: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        decrypted = await asyncio.to_thread(decrypt_backup, payload.bundle, payload.passphrase)
        candidate = MiniConfigBundlePayload.model_validate(decrypted)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return await mini_config_restore(
        candidate,
        x_xass_action_proof=x_xass_action_proof,
        x_telegram_init_data=x_telegram_init_data,
        user=user,
        session=session,
    )


@app.get("/api/mini/vk-url")
async def mini_vk_url(
    chat_id: int | None = None,
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    profile = load_profile(Path(settings.profile_json_path))
    profile_app_id_raw = str(profile.get("vk_app_id") or "").strip()
    profile_app_id = int(profile_app_id_raw) if profile_app_id_raw.isdigit() else None
    resolved_app_id = settings.vk_app_id or profile_app_id
    if not resolved_app_id:
        return {"ok": False, "detail": "VK_APP_ID не задан — укажите его в карточке ВКонтакте в мини-апп"}
    config = await get_or_create_app_config(session, settings)
    base = (config.service_base_url or settings.profile_public_url or "").strip().rstrip("/")
    # service_base_url may point at /profile.php; reduce to scheme+host.
    if base:
        split = urlsplit(base)
        if split.scheme and split.netloc:
            base = f"{split.scheme}://{split.netloc}"
    if not base:
        base = "https://redvps.site"
    app_id = int(resolved_app_id)
    version = (settings.vk_api_version or "5.199").strip() or "5.199"
    proof = issue_vk_connect_proof(settings, chat_id=chat_id)
    redirect_target = f"{base}/vk-auth.php?secret={quote(proof, safe='')}"
    if chat_id:
        redirect_target += f"&chat_id={int(chat_id)}"
    oauth_url = (
        "https://oauth.vk.com/authorize"
        f"?client_id={app_id}"
        "&display=mobile"
        f"&redirect_uri={quote(redirect_target, safe='')}"
        "&scope=status,offline"
        "&response_type=token"
        f"&v={version}"
    )
    return {"ok": True, "url": oauth_url}


@app.get("/api/mini/update-status")
async def mini_update_status(
    user: MiniAppUser = Depends(require_mini_owner),
) -> dict[str, Any]:
    upd = await asyncio.to_thread(get_update_status, settings, include_release_notes=False)
    def _commit_dict(c: Any) -> dict[str, Any] | None:
        if c is None:
            return None
        return {"short_hash": c.short_hash, "subject": c.subject, "author": c.author, "date": c.date_iso}
    return {
        "ok": True,
        "branch": upd.branch,
        "managed_by": "Synology Container Manager" if settings.telegram_mini_bot_id else "",
        "version": APP_VERSION,
        "has_updates": upd.has_updates,
        "current": _commit_dict(upd.current),
        "remote": _commit_dict(upd.remote),
        "commits": [_commit_dict(c) for c in upd.commits],
        "errors": upd.errors,
    }


@app.post("/api/mini/run-update")
async def mini_run_update(
    background_tasks: BackgroundTasks,
    x_xass_action_proof: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_pwa_action_proof(
        session=session,
        user=user,
        telegram_init_data=x_telegram_init_data or "",
        action_proof=x_xass_action_proof or "",
        purpose="server:update",
    )
    result = await asyncio.to_thread(run_update, settings, execute_restart=False)
    await log_admin_action(
        session,
        user.user_id,
        "server_update",
        {
            "channel": "telegram" if miniapp_authenticate(x_telegram_init_data or "", settings) else "pwa",
            "ok": bool(result.ok),
            "before": result.before.short_hash if result.before else None,
            "after": result.after.short_hash if result.after else None,
            "error": str(result.error or "")[:500],
        },
    )
    update_applied = bool(
        result.ok
        and result.before is not None
        and result.after is not None
        and result.before.full_hash != result.after.full_hash
    )
    restart_scheduled = bool(update_applied and result.restart_required)
    if restart_scheduled:
        background_tasks.add_task(_restart_after_mini_request, user.user_id, "после обновления из Mini App")
    def _commit_dict(c: Any) -> dict[str, Any] | None:
        if c is None:
            return None
        return {"short_hash": c.short_hash, "subject": c.subject}
    return {
        "ok": result.ok,
        "branch": result.branch,
        "before": _commit_dict(result.before),
        "after": _commit_dict(result.after),
        "steps": result.steps,
        "restart_performed": result.restart_performed,
        "restart_scheduled": restart_scheduled,
        "error": result.error,
    }


@app.post("/api/mini/restart")
async def mini_restart(
    background_tasks: BackgroundTasks,
    x_xass_action_proof: str | None = Header(default=None),
    x_telegram_init_data: str | None = Header(default=None),
    user: MiniAppUser = Depends(require_mini_owner),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_pwa_action_proof(
        session=session,
        user=user,
        telegram_init_data=x_telegram_init_data or "",
        action_proof=x_xass_action_proof or "",
        purpose="server:restart",
    )
    await log_admin_action(
        session,
        user.user_id,
        "server_restart",
        {
            "channel": "telegram" if miniapp_authenticate(x_telegram_init_data or "", settings) else "pwa",
            "status": "scheduled",
        },
    )
    background_tasks.add_task(_restart_after_mini_request, user.user_id, "по команде из Mini App")
    return {"ok": True, "restart_scheduled": True}


@app.get("/server/metrics", dependencies=[Depends(require_setup_api_key)])
async def server_metrics() -> dict[str, Any]:
    metrics, services = await asyncio.gather(
        asyncio.to_thread(collect_server_metrics, top_processes_limit=settings.top_processes_limit),
        asyncio.to_thread(collect_systemd_statuses, settings.monitored_services),
    )
    return {"metrics": metrics, "services": services}


@app.get("/heartbeat/sources", dependencies=[Depends(require_setup_api_key)])
async def heartbeat_sources(session: AsyncSession = Depends(get_session)) -> list[dict[str, Any]]:
    sources, _ = await device_lists(session, settings)
    return [
        {
            "source_name": item.source_name,
            "source_type": item.source_type,
            "is_online": item.is_online,
            "last_seen_at": item.last_seen_at,
            "last_payload": item.last_payload,
        }
        for item in sources
    ]


@app.post("/telegram/setup-webhook", dependencies=[Depends(require_setup_api_key)])
async def telegram_setup_webhook(payload: WebhookSetupPayload) -> dict[str, Any]:
    if not bot_client:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="BOT_TOKEN is not configured")

    if not _webhook_configured():
        raise HTTPException(status_code=409, detail="Webhook mode and secret must be configured")
    base = payload.public_base_url
    if base.scheme != "https" or base.username or base.password or base.query or base.fragment:
        raise HTTPException(status_code=400, detail="Use an HTTPS base URL")
    webhook_url = f"{str(base).rstrip('/')}/telegram/webhook/{settings.telegram_webhook_path}"
    result = await bot_client.set_webhook(webhook_url, settings.telegram_secret_token)
    return {"ok": True, "result": result}


def _webhook_configured() -> bool:
    return bool(bot_client and not settings.use_polling and settings.telegram_secret_token
                and settings.telegram_webhook_path and not settings.telegram_webhook_path.startswith("change-me")
                and not settings.telegram_secret_token.startswith("change-me"))


@app.post("/telegram/webhook/{secret_path}")
async def telegram_webhook(secret_path: str, request: Request) -> dict[str, bool]:
    if not _webhook_configured() or not hmac.compare_digest(secret_path.encode(), settings.telegram_webhook_path.encode()):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook path not found")

    header_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(header_secret.encode(), settings.telegram_secret_token.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Telegram secret token")

    try:
        update = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid Telegram update") from None
    if not isinstance(update, dict) or type(update.get("update_id")) is not int or update["update_id"] < 0:
        raise HTTPException(status_code=400, detail="Invalid Telegram update")
    async with SessionLocal() as session:
        await update_handler.handle_update(session, update)
    return {"ok": True}
