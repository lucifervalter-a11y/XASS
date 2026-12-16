"""XASS Discord Voice Bot: plays music from XASS library in voice channels.

Usage:
    python -m deploy.discord_voice_bot
    or run via systemd / background process.
Requires:
    DISCORD_BOT_TOKEN, DISCORD_APPLICATION_ID, DISCORD_GUILD_ID. Set DISCORD_OWNER_ID for team apps.
    ffmpeg installed on the host. Register /music explicitly once with --register-music.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
import math
import subprocess
import unicodedata
import logging
import os
from pathlib import Path
import sqlite3
import sys

try:
    import discord
    import aiohttp
    from yarl import URL
    from discord import app_commands
    from discord.ext import commands
except ImportError:
    discord = None
    app_commands = None
    commands = None

logger = logging.getLogger("xass.discord_voice")

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.services.integration_route import (
    MESSAGES, Route, RouteError, failure_code, guard_logs, private_io, verified_tls,
)


def _load_env_file(path: Path) -> dict[str, str]:
    values = {}
    if not path.is_file():
        return values
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            values[key.strip()] = val.strip().strip("'\"")
    except OSError:
        pass
    return values


ENV = {**_load_env_file(ROOT_DIR / ".env"), **os.environ}
BOT_TOKEN = ENV.get("DISCORD_BOT_TOKEN") or ENV.get("DISCORD_TOKEN") or ""
MUSIC_ROOT = Path(ENV.get("MUSIC_ROOT") or (ROOT_DIR / "data" / "music-library")).resolve()
DB_URL = ENV.get("DATABASE_URL") or "sqlite+aiosqlite:///./data/serverredus.db"


def _resolve_sqlite_path(url: str) -> Path:
    raw = url.replace("sqlite+aiosqlite:///", "").replace("sqlite:///", "")
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT_DIR / path
    return path.resolve()


DB_PATH = _resolve_sqlite_path(DB_URL)


def catalog_available() -> bool:
    if ENV.get("XASS_DISCORD_CATALOG") != "projection":
        return True
    from deploy.synology.discord_catalog import fresh
    return fresh(DB_PATH)


def normal_query(value) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().replace("ё", "е")
    return " ".join(text.replace("_", " ").split())


def local_audio(name: str) -> Path | None:
    if (not isinstance(name, str) or not name or len(name) > 160 or any(x in name for x in "/\\:\0")
            or name.startswith(".") or Path(name).suffix.lower() not in {".mp3", ".wav", ".m4a", ".flac", ".ogg"}):
        return None
    try:
        path = MUSIC_ROOT / name
        if (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
                or path.resolve().parent != MUSIC_ROOT.resolve()):
            return None
        return path
    except (OSError, RuntimeError):
        return None


def find_track(query: str) -> dict | None:
    """Search the owner's local library. Never interpret a query as SQL, a path or a URL."""
    query = normal_query(query)
    if not query or len(query) > 240 or not DB_PATH.is_file() or not catalog_available():
        return None
    try:
        with closing(sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.row_factory = sqlite3.Row
            db.create_function("fold", 1, normal_query, deterministic=True)
            rows = db.execute("""
                SELECT id, title, artist, album, storage_name, duration, size, mime
                FROM music_tracks WHERE deleted=0 AND
                    (instr(fold(title), ?) OR instr(fold(artist), ?) OR instr(fold(album), ?)
                     OR instr(fold(artist || ' ' || title), ?) OR instr(fold(title || ' ' || artist), ?))
                ORDER BY (fold(title)=?) DESC, (instr(fold(title),?)=1) DESC,
                         (instr(fold(title),?)>0) DESC, favorite DESC, id DESC
            """, (query,) * 8)
            for row in rows:
                path = local_audio(row["storage_name"])
                if path is not None:
                    return {**dict(row), "file_path": str(path)}
        return None
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.error("Track lookup error: %s", type(exc).__name__)
        return None


def format_duration(seconds: float | int | None) -> str:
    if not seconds or seconds <= 0 or not math.isfinite(seconds):
        return "—"
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def voice_access(interaction, owner: int, guild_id: int) -> bool:
    return bool(owner > 0 and guild_id > 0 and interaction.guild is not None
                and interaction.guild.id == guild_id and interaction.user.id == owner)


def channel_of(interaction):
    return getattr(getattr(interaction.user, "voice", None), "channel", None)


def check_application(info, expected_app: int, owner: int) -> int:
    if expected_app <= 0 or info.id != expected_app:
        raise RuntimeError("Wrong Discord application")
    if info.interactions_endpoint_url:
        raise RuntimeError("Discord HTTP interactions enabled; gateway commands are disabled")
    if not owner:
        if info.team or not info.owner:
            raise RuntimeError("Set explicit Discord owner for a team-owned app")
        owner = info.owner.id
    if owner <= 0:
        raise RuntimeError("Invalid Discord owner")
    return owner


async def register_music(bot, guild_id: int):
    """Only add a missing guild command. Never bulk replace / delete existing commands."""
    if guild_id <= 0:
        raise ValueError("Choose one guild")
    existing = await bot.http.get_guild_commands(bot.application_id, guild_id)
    music = next((c for c in existing if c.get("name") == "music" and c.get("type", 1) == 1), None)
    if music is not None:
        opts = music.get("options", [])
        if (len(opts) != 1 or opts[0].get("type") != 3 or opts[0].get("name") != "query"
                or not opts[0].get("required")):
            raise RuntimeError("Conflicting /music command; no changes made")
        return "present"
    command = bot.tree.get_command("music")
    spec = command.to_dict(bot.tree)
    result = await bot.http.upsert_guild_command(bot.application_id, guild_id, {
        k: spec[k] for k in ("name", "type", "description", "options")
    })
    if result.get("name") != "music" or int(result.get("guild_id") or 0) != guild_id:
        raise RuntimeError("Discord did not confirm registration")
    return "created"


def media_source(track):
    # Force the demuxer corresponding to a supported local format, not a playlist.
    path = local_audio(track["storage_name"])
    if path is None or str(path) != track["file_path"]:
        raise ValueError("Missing or invalid local audio")
    demux = {".mp3": "mp3", ".m4a": "mov", ".wav": "wav", ".ogg": "ogg", ".flac": "flac"}[path.suffix.lower()]
    return discord.FFmpegOpusAudio(
        str(path), executable=os.environ.get("XASS_FFMPEG") or "ffmpeg", bitrate=128,
        before_options="-nostdin -protocol_whitelist file,pipe -f " + demux,
        options="-vn -sn -dn", stderr=subprocess.DEVNULL,
    )


def discord_failure(exc):
    if isinstance(exc, aiohttp.ClientHttpProxyError):
        return "route_auth" if exc.status == 407 else "route_denied"
    if isinstance(exc, aiohttp.ClientSSLError):
        return "route_tls"
    return failure_code(exc)


def _connector(route):
    """Prevent any SDK request/redirect/reconnect from using a direct socket."""
    expected = URL(route.proxy_url)

    class RoutedConnector(aiohttp.TCPConnector):
        async def connect(self, req, traces, timeout):
            host = req.url.host or ""
            media = (route.supports_voice_udp() and req.url.scheme == "wss"
                     and host.endswith(".discord.media")
                     and (req.url.port == 443 or 1024 <= req.url.port <= 65535))
            if (req.proxy != expected or req.url.scheme not in ("https", "wss")
                    or req.ssl is not True or not (media or
                        (req.url.port == 443 and (host in ("discord.com", "discordapp.com")
                         or host.endswith((".discord.com", ".discord.gg", ".discordapp.com")))))):
                raise RouteError("route_denied")
            try:
                return await super().connect(req, traces, timeout)
            except (aiohttp.ClientError, OSError, TimeoutError) as exc:
                logger.warning("Discord: %s", MESSAGES[discord_failure(exc)])
                raise

    return RoutedConnector(ssl=verified_tls())


def create_bot(*, route: Route | None = None) -> commands.Bot | None:
    if discord is None:
        logger.error("Install discord.py[voice] before enabling voice")
        return None

    route = route or Route.load("discord", ENV)
    if route.local_byedpi or (route.local_mihomo and route.service != "discord"):
        raise RouteError("route_invalid")
    guard_logs("discord", "aiohttp")
    guild_id = int(ENV.get("DISCORD_GUILD_ID") or 0)
    expected_app = int(ENV.get("DISCORD_APPLICATION_ID") or 0)
    configured_owner = int(ENV.get("DISCORD_OWNER_ID") or 0)
    play_lock = asyncio.Lock()
    voice_type = None
    if route.supports_voice_udp():
        from deploy.discord_voice_relay import client_class
        voice_type = client_class()

    class VoiceBot(commands.Bot):
        xass_owner = 0

        async def login(self, token: str):
            # Build the connector on the loop that will own the session.
            self.http.connector = _connector(route)
            with private_io():
                await super().login(token)

        async def connect(self, *, reconnect=True):
            # Includes SDK RESUME connections and the associated event tasks.
            with private_io():
                delay = 1
                while not self.is_closed():
                    try:
                        return await super().connect(reconnect=reconnect)
                    except AttributeError as exc:
                        # discord.py 2.7.1 reads self.ws.sequence in its retry
                        # path even if the first handshake never created a WS.
                        # Only retry this exact failure; do not hide SDK errors.
                        if (not reconnect or self.ws is not None or exc.obj is not None
                                or exc.name != "sequence"
                                or not isinstance(exc.__context__, (aiohttp.ClientError, OSError, TimeoutError))):
                            raise
                        logger.warning("Discord Gateway: первый вход не состоялся. Повтор через прокси через %d с.", delay)
                        await asyncio.sleep(delay)
                        delay = min(delay * 2, 60)

        async def setup_hook(self):
            if guild_id <= 0:
                raise RuntimeError("Missing selected guild")
            self.xass_owner = check_application(self.application, expected_app, configured_owner)

    intents = discord.Intents.none()
    intents.guilds = intents.voice_states = True
    bot = VoiceBot(command_prefix="!xass ", intents=intents, help_command=None,
                   proxy=route.proxy_url, proxy_auth=aiohttp.BasicAuth(*route.auth) if route.auth else None,
                   allowed_mentions=discord.AllowedMentions.none())

    @bot.event
    async def on_ready():
        # Reconnects do not perform any writes to the command registry.
        logger.info("Discord connected. Selected guild available: %s", bot.get_guild(guild_id) is not None)

    @bot.event
    async def on_disconnect():
        if not bot.is_closed():
            logger.warning("Discord Gateway: связь прервана, повтор только через заданный прокси.")

    @bot.event
    async def on_resumed():
        logger.info("Discord Gateway: сеанс восстановлен через прокси.")

    async def allow_owner(interaction: discord.Interaction):
        allowed = voice_access(interaction, bot.xass_owner, guild_id)
        if not allowed:
            await interaction.response.send_message("Команда доступна владельцу XASS на выбранном сервере.", ephemeral=True)
        return allowed

    bot.tree.interaction_check = allow_owner

    @bot.tree.command(name="music", description="Включить музыку из медиатеки XASS в своём голосовом канале")
    @app_commands.describe(query="Название трека или исполнитель")
    async def music_cmd(interaction: discord.Interaction, query: str):
        if voice_type is None:
            await interaction.response.send_message(
                "Для голоса Discord нужен разрешённый UDP-маршрут. HTTPS CONNECT поддерживает только TCP.",
                ephemeral=True,
            )
            return
        requested = channel_of(interaction)
        if requested is None:
            await interaction.response.send_message("Сначала войдите в голосовой канал.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        async with play_lock:
            if not await asyncio.to_thread(catalog_available):
                await interaction.followup.send("Медиатека не синхронизирована. Проверьте индекс музыки XASS.", ephemeral=True)
                return
            track = await asyncio.to_thread(find_track, query)
            if not track:
                await interaction.followup.send("Трек не найден в медиатеке XASS или файл недоступен.", ephemeral=True)
                return
            if requested != channel_of(interaction):
                await interaction.followup.send("Вы сменили канал. Повторите команду.", ephemeral=True)
                return
            guild = interaction.guild
            vc, audio = guild.voice_client, None
            try:
                if vc is None:
                    vc = await requested.connect(timeout=15.0, reconnect=True, cls=voice_type, self_deaf=True)
                elif not isinstance(vc, voice_type):
                    raise RuntimeError("Unexpected voice route")
                elif vc.channel != requested:
                    # Never move an audible stream into another channel.
                    vc.stop()
                    await vc.move_to(requested, timeout=15.0)
                if requested != channel_of(interaction) or not vc.is_connected() or vc.channel != requested:
                    raise RuntimeError("Channel changed")
                audio = media_source(track)
                if vc.is_playing() or vc.is_paused():
                    vc.stop()
                vc.play(audio)
                audio = None
            except Exception as exc:
                logger.warning("Voice start failed: %s", type(exc).__name__)
                if audio is not None:
                    audio.cleanup()
                if vc is not None and not (vc.is_playing() or vc.is_paused()):
                    try:
                        await vc.disconnect(force=True)
                    except Exception:
                        logger.warning("Failed to leave the empty channel")
                await interaction.followup.send("Не удалось запустить звук. Проверьте доступ бота к голосовому каналу и файл.", ephemeral=True)
                return
        embed = discord.Embed(title=str(track.get("title") or "Без названия")[:240], color=0x376DFF)
        embed.add_field(name="Исполнитель", value=track.get("artist") or "Не указан")
        embed.add_field(name="Длительность", value=format_duration(track.get("duration")))
        await interaction.followup.send(embed=embed, ephemeral=True)

    async def control(interaction, action):
        await interaction.response.defer(ephemeral=True)
        async with play_lock:
            vc = interaction.guild.voice_client if interaction.guild else None
            msg = "Войдите в канал, где играет бот."
            if vc and vc.is_connected() and channel_of(interaction) == vc.channel:
                if action == "stop":
                    await vc.disconnect(force=True)
                    msg = "Воспроизведение остановлено."
                elif action == "pause" and vc.is_playing():
                    vc.pause()
                    msg = "Пауза."
                elif action == "resume" and vc.is_paused():
                    vc.resume()
                    msg = "Воспроизведение продолжено."
                else:
                    msg = "Сейчас нет подходящего для этой команды трека."
        await interaction.followup.send(msg, ephemeral=True)

    @bot.tree.command(name="stop", description="Остановить музыку и выйти из голосового канала")
    async def stop_cmd(interaction: discord.Interaction):
        await control(interaction, "stop")

    @bot.tree.command(name="pause", description="Поставить музыку на паузу")
    async def pause_cmd(interaction: discord.Interaction):
        await control(interaction, "pause")

    @bot.tree.command(name="resume", description="Продолжить воспроизведение")
    async def resume_cmd(interaction: discord.Interaction):
        await control(interaction, "resume")

    return bot


async def register_once(bot):
    async with bot:
        await bot.login(BOT_TOKEN)
        state = await register_music(bot, int(ENV["DISCORD_GUILD_ID"]))
        logger.info("Guild /music registration: %s", state)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN:
        raise SystemExit("Missing DISCORD_BOT_TOKEN")
    if any(p.exists() for p in (ROOT_DIR / ".migration-pending", DB_PATH.parent / ".migration-pending")):
        raise SystemExit("Activation required before Discord connection")
    if not DB_PATH.is_file() or not MUSIC_ROOT.is_dir():
        raise SystemExit("Check database and local music path")
    try:
        bot = create_bot()
        if bot is None:
            raise SystemExit(1)
        with private_io():
            if sys.argv[1:] == ["--register-music"]:
                asyncio.run(register_once(bot))
            elif not sys.argv[1:]:
                bot.run(BOT_TOKEN, log_handler=None, reconnect=True)
            else:
                raise SystemExit("Use --register-music or omit arguments")
    except RouteError as exc:
        raise SystemExit("Discord: " + MESSAGES[exc.code]) from None
    except (aiohttp.ClientError, OSError, TimeoutError) as exc:
        raise SystemExit("Discord: " + MESSAGES[discord_failure(exc)]) from None
    except Exception as exc:
        raise SystemExit("Discord: ошибка запуска (" + type(exc).__name__ + ")") from None


if __name__ == "__main__":
    main()
