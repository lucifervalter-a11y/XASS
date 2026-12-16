"""One credential-free HEAD via an explicit route. Never start a bot or a direct pool."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time

import httpx
from app.services.integration_route import MESSAGES, Route, RouteError, failure_code


_TARGETS = {"telegram": "https://api.telegram.org/", "discord": "https://discord.com/"}


async def check(env=None, *, sleeper=asyncio.sleep, https_service=None):
    # Keep the existing local-only command strict. A TLS proxy must be selected
    # explicitly; it must never become an automatic fallback for ByeDPI.
    service = "telegram" if https_service is None else https_service
    if service not in _TARGETS:
        return {"ok": False, "phase": "route_invalid", "message": MESSAGES["route_invalid"]}
    env = os.environ if env is None else env
    if any(key in env for key in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "DISCORD_BOT_TOKEN",
                                  "XASS_SEALED_SHA256", "TELEGRAM_SECRET_TOKEN",
                                  "XASS_TELEGRAM_PROXY_AUTH_FILE", "XASS_DISCORD_PROXY_AUTH_FILE")):
        return {"ok": False, "phase": "credentials_forbidden"}
    try:
        route = Route.load(service, env)
        if route.local_mihomo or route.local_byedpi != (https_service is None):
            raise RouteError("route_invalid")
    except RouteError as exc:
        return {"ok": False, "phase": exc.code, "message": str(exc)}
    started = time.monotonic()
    stage = "proxy_tcp"

    async def trace(event, info):
        nonlocal stage
        if event == "connection.connect_tcp.complete":
            stage = "connect_telegram" if route.local_byedpi else "proxy_tls"
        elif event == "connection.start_tls.complete":
            stage = "connect_" + service
        elif event.endswith("start_tls.started"):
            stage = "proxy_tls" if event == "connection.start_tls.started" else service + "_tls"
        elif event.endswith("start_tls.complete"):
            stage = service + "_http"

    # Retry only a short local startup race, not a rejected or slow remote handshake.
    for attempt in range(4):
        stage = "proxy_tcp"
        try:
            async with asyncio.timeout(18), route.http_client(timeout=12) as client:
                response = await client.head(_TARGETS[service], extensions={"trace": trace})
            if not 200 <= response.status_code < 400:
                return {"ok": False, "phase": service + "_http", "http": response.status_code,
                        "tls": True, "message": "HTTPS доступен, но сервис вернул ошибку. Не запускайте бота."}
            return {"ok": True, "phase": service + "_https_verified", "http": response.status_code,
                    "tls": True, "ms": round((time.monotonic() - started) * 1000)}
        except (httpx.HTTPError, TimeoutError, RouteError) as exc:
            code = failure_code(exc)
            if code == "byedpi_offline" and attempt < 3:
                await sleeper(1 + attempt)
                continue
            return {"ok": False, "phase": code, "stage": stage, "message": MESSAGES[code],
                    "ms": round((time.monotonic() - started) * 1000)}


def main(*, https_service=None):
    if (len(sys.argv) != 1 or os.name != "posix" or os.geteuid() == 0
            or not os.statvfs("/").f_flag & os.ST_RDONLY or
            any(Path(p).exists() for p in ("/run/xass", "/srv/live", "/srv/recovery", "/var/run/docker.sock"))):
        raise SystemExit("Require an isolated read-only check without volumes")
    try:
        result = asyncio.run(check(https_service=https_service))
    except Exception:
        result = {"ok": False, "phase": "probe_error"}
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if not result["ok"]:
        raise SystemExit(1)
