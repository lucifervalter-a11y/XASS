"""Synology service entry point. Reads individual secret files, not a restored .env.

A preflight never polls, changes bot commands, sends a message or joins voice.
Start is a separate operator action, gated by the two migration guards and
the explicit source-stopped acknowledgement.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import sys

CODE = Path(__file__).absolute().parents[2]
sys.path.insert(0, str(CODE))
from app.services.server_migration import _no_symlinks
from app.services.integration_route import MESSAGES, Route, RouteError, failure_code

ARCHIVE = Path("/srv/xass")
CONFIG = Path("/run/xass")
DATABASE = "data/serverredus.db"
SECRET_LIMIT = 1024


class Stop(Exception):
    """Fixed status only. Never return an API response, token or URL."""


def need(test, reason):
    if not test:
        raise Stop(reason)


def private_value(directory: Path, name: str) -> str:
    path = directory / name
    _no_symlinks(path)
    need(path.is_file(), "missing_" + name)
    info = path.stat()
    need(info.st_nlink == 1 and 0 < info.st_size <= SECRET_LIMIT, "invalid_" + name)
    if os.name == "posix":
        need(info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0, "private_file_required")
    value = path.read_text(encoding="utf-8").strip()
    need(value and value.isascii() and all(32 < ord(c) < 127 for c in value), "invalid_" + name)
    return value


def positive(text: str) -> int:
    need(re.fullmatch(r"[1-9][0-9]{0,19}", text), "invalid_identifier")
    return int(text)


def locked(root: Path) -> bool:
    blocked = False
    for name in (".migration-pending", "data/.migration-pending"):
        path = root / name
        _no_symlinks(path)
        blocked |= path.exists()
    return blocked


def inspect_data(root: Path, *, thorough: bool = True) -> dict:
    db_path = root / DATABASE
    _no_symlinks(db_path)
    need(db_path.is_file() and db_path.stat().st_size > 0, "missing_database")
    need(db_path.stat().st_nlink == 1, "invalid_database")
    music = root / "data/music-library"
    _no_symlinks(music)
    need(music.is_dir(), "missing_music_root")
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=8)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN")
        if thorough:
            need(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "integrity_error")
            need(db.execute("PRAGMA foreign_key_check").fetchone() is None, "foreign_keys_error")
        status = {"locked": locked(root)}
        for field, table in (("messages", "message_logs"), ("revisions", "message_revisions"),
                             ("assets", "media_assets"), ("tracks", "music_tracks")):
            status[field] = db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
        need(status["messages"] > 0, "empty_restored_database")
        if status["locked"]:
            manifest = root / "migration-manifest.json"
            _no_symlinks(manifest)
            need(manifest.is_file() and manifest.stat().st_size < 131072, "missing_manifest")
            recovery = json.loads(manifest.read_text(encoding="utf-8"))["recovery"]
            need(all(status[k] == recovery[k] for k in ("messages", "revisions", "assets")), "wrong_snapshot")
            need(not db.execute("SELECT 1 FROM agent_commands WHERE status IN ('pending','delivered','awaiting_media') LIMIT 1").fetchone(), "pending_commands")
            for table, field in (("agent_credentials", "is_active"), ("agent_archive_targets", "enabled"),
                                 ("access_grants", "is_active"), ("native_devices", "revoked=0"),
                                 ("web_push_subscriptions", "active"), ("pwa_pair_tokens", "is_active"),
                                 ("agent_pair_codes", "is_active")):
                need(not db.execute(f"SELECT 1 FROM {table} WHERE {field} LIMIT 1").fetchone(), "review_old_access")
        if thorough:
            from app.services.legacy_recovery import digest, media_path, verify_restored
            if status["locked"]:
                verify_restored(root)
            missing = 0
            for name, size in db.execute("SELECT local_path,file_size FROM media_assets"):
                if not name:
                    missing += 1
                    continue
                path = root / media_path(name)
                _no_symlinks(path)
                need(path.is_file() and (size is None or path.stat().st_size == size), "missing_media")
            status["unavailable"] = missing
            for name, size, checksum in db.execute("SELECT storage_name,size,sha256 FROM music_tracks WHERE deleted=0"):
                need(name and "/" not in name and "\\" not in name and not name.startswith("."), "bad_song_path")
                path = music / name
                _no_symlinks(path)
                need(path.is_file() and path.stat().st_size == size and digest(path) == checksum, "song_mismatch")
        return status


def check_owner(path: Path, owner: int):
    _no_symlinks(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=8)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        need(db.execute("SELECT 1 FROM app_config WHERE id=1 AND (notify_chat_id IS NULL OR notify_chat_id=?)", (owner,)).fetchone(),
             "notification_owner_mismatch")
        need(not db.execute("SELECT 1 FROM passkey_credentials WHERE owner_user_id<>? LIMIT 1", (owner,)).fetchone(),
             "passkey_owner_mismatch")
        need(db.execute("SELECT 1 FROM admin_actions WHERE actor_user_id=? LIMIT 1", (owner,)).fetchone(),
             "unconfirmed_owner")


async def telegram_check(client, expected: str) -> dict:
    identity = await client.get_me()
    need(identity.get("is_bot") is True and str(identity.get("username") or "").lower() == expected.lower(),
         "telegram_wrong_bot")
    state = await client.get_webhook_info()
    need(isinstance(state, dict) and state.get("url") == "", "telegram_webhook_active_or_unknown")
    return {"identity": True, "webhook": False, "queued": int(state.get("pending_update_count") or 0)}


async def discord_check(token: str, app_id: int, guild_id: int) -> dict:
    import httpx
    try:
        route = Route.load("discord")
        async with route.http_client(base_url="https://discord.com/api/v10/",
                                     headers={"Authorization": "Bot " + token}, timeout=15) as client:
            return await _check_discord_resources(client, app_id, guild_id)
    except (RouteError, httpx.TransportError) as exc:
        raise Stop(failure_code(exc)) from None


async def _check_discord_resources(client, app_id, guild_id):
    info = await client.get("applications/@me")
    need(info.status_code == 200 and info.json().get("id") == str(app_id), "discord_wrong_bot")
    need(not info.json().get("interactions_endpoint_url"), "discord_interactions_endpoint_active")
    guild = await client.get(f"guilds/{guild_id}")
    need(guild.status_code == 200 and guild.json().get("id") == str(guild_id), "discord_guild_missing")
    response = await client.get(f"applications/{app_id}/guilds/{guild_id}/commands")
    need(response.status_code == 200, "discord_command_list_unavailable")
    cmd = next((c for c in response.json() if c.get("name") == "music" and c.get("type") == 1), None)
    opts = cmd.get("options", []) if cmd else []
    ready = bool(len(opts) == 1 and opts[0].get("type") == 3 and opts[0].get("required")
                 and opts[0].get("name") == "query")
    return {"identity": True, "guild": True, "music": "ready" if ready else "conflict" if cmd else "absent"}


def require_active(root: Path):
    need(not locked(root), "migration_locked")
    need(os.environ.get("XASS_SOURCE_STOPPED") == "yes", "confirm_source_stopped")


def safe_bot_environment(root: Path, service: str, config: Path) -> dict:
    db_path = root / DATABASE
    env = {"DATABASE_URL": "sqlite+aiosqlite:///" + db_path.as_posix(),
           "MUSIC_ROOT": str(root / "data/music-library")}
    if service == "telegram":
        sealed_hash = os.environ.get("XASS_SEALED_SHA256")
        if sealed_hash:
            from deploy.synology.credentials import unseal
            private = unseal(config, sealed_hash)
        else:
            private = {k: private_value(config, k) for k in ("owner_id", "username", "token")}
        owner = positive(private["owner_id"])
        check_owner(db_path, owner)
        username = private["username"].lstrip("@")
        need(re.fullmatch(r"[a-zA-Z0-9_]{3,64}", username), "telegram_name")
        token = private["token"]
        need(re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,100}", token), "telegram_token_format")
        env.update(BOT_TOKEN=token, OWNER_USER_ID=str(owner), NOTIFY_CHAT_ID=str(owner),
                   TELEGRAM_BOT_USERNAME=username, AUTHORIZED_USER_IDS="", ADMIN_USER_IDS="",
                   USE_POLLING="true", POLLING_DROP_PENDING_UPDATES="false", TELEGRAM_SECRET_TOKEN="",
                   AGENT_API_KEY_ENABLED="false", AGENT_UPDATES_ENABLED="false", HERMES_ENABLED="false",
                   SERVICE_RESTART_MODE="none", SETUP_API_KEY="", TELEGRAM_WEBHOOK_PATH="",
                   PROFILE_PUBLIC_URL="", TELEGRAM_MANAGEMENT_BUTTONS="false",
                   TIMEZONE=os.environ.get("XASS_TIMEZONE", "Europe/Moscow"))
    else:
        env.update(DISCORD_BOT_TOKEN=private_value(config, "token"),
                   DISCORD_APPLICATION_ID=str(positive(private_value(config, "application_id"))),
                   DISCORD_GUILD_ID=str(positive(private_value(config, "guild_id"))),
                   DISCORD_OWNER_ID=str(positive(private_value(config, "owner_id"))))
    return env


async def preflight(service, env):
    if service == "telegram":
        from app.bot_api import TelegramBotClient
        try:
            client = TelegramBotClient(env["BOT_TOKEN"])
        except RouteError as exc:
            raise Stop(exc.code) from None
        try:
            return await telegram_check(client, env["TELEGRAM_BOT_USERNAME"])
        except Exception as exc:
            if isinstance(exc, Stop):
                raise
            if getattr(exc, "route_error", None) in MESSAGES:
                raise Stop(exc.route_error) from None
            # Only a fixed class, never the request (which embeds the token).
            code = getattr(exc, "error_code", None)
            if isinstance(code, int) and code in (401, 403, 409, 429):
                refusal = Stop("telegram_http_" + str(code))
                refusal.retry_after = max(1, getattr(exc, "retry_after", 0) or 300)
                raise refusal from None
            raise Stop("telegram_unreachable") from None
        finally:
            await client.close()
    return await discord_check(env["DISCORD_BOT_TOKEN"], int(env["DISCORD_APPLICATION_ID"]), int(env["DISCORD_GUILD_ID"]))


async def serve_telegram(*, status_dir=None, queued=None):
    """Only the Telegram worker: no web server, scheduled jobs or command mutations."""
    import signal
    import time
    from app.config import get_settings
    from app.bot_api import TelegramBotClient
    from app.db import SessionLocal, engine, init_db
    from app.poller import PollStatus, telegram_polling_loop
    from app.storage import ensure_data_dirs
    from app.services.inbox_worker import PersonalWorker
    from deploy.synology.status import emit

    settings = get_settings()
    need(settings.database_url == os.environ["DATABASE_URL"] and settings.bot_token == os.environ["BOT_TOKEN"]
         and str(settings.owner_user_id) == os.environ["OWNER_USER_ID"] and settings.use_polling
         and not settings.polling_drop_pending_updates and not settings.hermes_enabled, "unexpected_configuration")
    require_active(ARCHIVE)
    ensure_data_dirs()
    await init_db()
    stopped = asyncio.Event()
    status = PollStatus()
    loop = asyncio.get_running_loop()
    signals = []
    client = TelegramBotClient(settings.bot_token)
    panel = None
    if os.environ.get("XASS_ORIGINAL_PANEL") == "1":
        from app.services.original_panel import OwnerPanel
        panel = OwnerPanel(settings, client)
    handler = PersonalWorker(settings, client, SessionLocal, started=int(time.time()), panel=panel)
    async def monitor():
        while not stopped.is_set():
            state = status.snapshot(settings.polling_request_timeout_sec)
            phase = state["state"]
            if phase == "online" and handler.syncing:
                phase = "catchup"
            emit(status_dir, phase, processed=status.processed, archived=handler.archived,
                 skipped=handler.skipped, notices=handler.notices, failures=status.failures,
                 telegram_errors=handler.errors, last_ok_seconds=state["last_ok_seconds"],
                 retry_seconds=state["retry_in_seconds"], **handler.metrics,
                 **(panel.registration_metrics if panel else {}))
            try:
                await asyncio.wait_for(stopped.wait(), timeout=60)
            except TimeoutError:
                pass

    heartbeat = None
    registration = None
    try:
        if os.name == "posix":
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, stopped.set)
                signals.append(sig)
        require_active(ARCHIVE)
        if status_dir is not None:
            heartbeat = asyncio.create_task(monitor())
        await handler.start(queued=queued)
        last_report = None

        async def batch(count):
            nonlocal last_report, registration
            # Only the confirmed consumer should edit the owner's menu.
            if panel and registration is None and not stopped.is_set():
                registration = asyncio.create_task(panel.ensure_registered(stopped))
            await handler.after_batch(count)
            now = time.monotonic()
            if last_report is None or now - last_report >= 300 or (count and not handler.syncing and now-last_report > 30):
                # Status only, no identifiers, token-containing URLs or message text.
                counts = dict(processed=status.processed, archived=handler.archived,
                              skipped=handler.skipped, notices=handler.notices, failures=status.failures,
                              telegram_errors=handler.errors, last_ok_seconds=0, **handler.metrics)
                phase = "catchup" if handler.syncing else "online"
                if status_dir is not None:
                    emit(status_dir, phase, **counts)
                else:
                    print(json.dumps({"phase": phase, **counts}), flush=True)
                last_report = now

        await telegram_polling_loop(settings, client, handler, stopped, status, stop_on_conflict=True,
                                    after_batch=batch)
        if status.state in {"conflict", "unauthorized"}:
            if registration:
                registration.cancel()
            if status_dir is not None:
                emit(status_dir, status.state)
            print(json.dumps({"ok": False, "reason": status.state, "action": "stop_and_review"}), flush=True)
            # Do not let a Docker restart policy retry a competing getUpdates call.
            await stopped.wait()
    finally:
        if registration:
            registration.cancel()
            await asyncio.gather(registration, return_exceptions=True)
        if heartbeat:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            if status.state not in ("conflict", "unauthorized"):
                emit(status_dir, "stopped" if stopped.is_set() else "interrupted")
        try:
            if panel:
                await panel.close()
            await handler.close()
        finally:
            await client.close()
            await engine.dispose()
            for sig in signals:
                loop.remove_signal_handler(sig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "check", "serve", "register-music", "live"))
    parser.add_argument("service", nargs="?", choices=("telegram", "discord"))
    args = parser.parse_args()
    os.umask(0o077)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    need(os.name != "posix" or os.geteuid() != 0, "non_root_only")
    if args.action == "live":
        need(args.service == "telegram", "telegram_only")
        from deploy.synology import live
        live.start(sys.modules[__name__])
        return
    need(ARCHIVE.is_dir(), "missing_restore")
    if args.action == "verify":
        print(json.dumps(inspect_data(ARCHIVE)), flush=True)
        return
    need(args.service, "select_service")
    if args.action != "check":
        require_active(ARCHIVE)
    inspect_data(ARCHIVE, thorough=False)
    env = safe_bot_environment(ARCHIVE, args.service, CONFIG)
    status = asyncio.run(preflight(args.service, env))
    print(json.dumps({"service": args.service, "check": status}), flush=True)
    if args.action == "check":
        return
    require_active(ARCHIVE)
    need(not (Path.cwd() / ".env").exists() and not (CODE / ".env").exists(), "unexpected_dotenv")
    os.environ.update(env)
    if args.service == "discord":
        from deploy import discord_voice_bot
        if args.action == "serve":
            need(status["music"] == "ready", "register_music_before_start")
        sys.argv = [sys.argv[0]] + (["--register-music"] if args.action == "register-music" else [])
        discord_voice_bot.main()
    else:
        need(args.action == "serve", "discord_only")
        # The working directory contains only the working snapshot, never a restored .env.
        need(Path("data/serverredus.db").samefile(ARCHIVE / DATABASE), "wrong_working_directory")
        asyncio.run(serve_telegram(queued=status.get("queued")))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never include API exception strings, URLs or restored values in DSM logs.
        reason = exc.code if isinstance(exc, RouteError) else str(exc) if isinstance(exc, Stop) else type(exc).__name__
        print(json.dumps({"ok": False, "reason": reason, **({"message": MESSAGES[reason]} if reason in MESSAGES else {})},
                         ensure_ascii=False), flush=True)
        sys.exit(1)
