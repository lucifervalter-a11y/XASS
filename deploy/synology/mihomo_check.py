"""No bot/API tokens. Check fixed destinations. Do not log bodies, URLs or credentials."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import sys
import time

from app.services.integration_route import Route, RouteError, failure_code, private_io
from app.services.mihomo_profile import API_HOSTS

API_PATHS = {"api.openai.com": "/v1/models", "api.anthropic.com": "/v1/models",
             "generativelanguage.googleapis.com": "/v1beta/models", "discord.com": "/api/v10/gateway"}


def fail(stage, exc):
    return {"ok": False, "stage": stage, "phase": failure_code(exc)}


async def request(route, host):
    stage = "proxy_tcp"
    async def trace(event, info):
        nonlocal stage
        if event == "connection.connect_tcp.complete":
            stage = "connect"
        elif event.endswith("start_tls.started"):
            stage = "tls"
        elif event.endswith("start_tls.complete"):
            stage = "http"
    try:
        started = time.monotonic()
        async with asyncio.timeout(18), route.http_client(timeout=12) as client:
            # A HEAD on the bare API hostname may return 404/421 even if the API is healthy.
            # Do not request inference, read a body, send a key or follow a redirect.
            method = "GET" if host in API_PATHS else "HEAD"
            async with client.stream(method, "https://" + host + API_PATHS.get(host, "/"),
                                     extensions={"trace": trace}) as response:
                http = response.status_code
        if host in API_PATHS and host != "discord.com" and http in (401, 403):
            return {"ok": False, "stage": "http", "tls": True, "http": http,
                    "phase": "authentication_required" if http == 401 else "access_denied",
                    "ms": round((time.monotonic() - started) * 1000)}
        return {"ok": 200 <= http < 400, "stage": "http", "tls": True,
                "http": http, "ms": round((time.monotonic()-started)*1000)}
    except Exception as exc:
        return fail(stage, exc)


async def gateway(route):
    from deploy.discord_voice_bot import _connector
    import aiohttp
    if not route.local_mihomo or route.service != "discord":
        raise RouteError("route_invalid")
    # Two distinct proxy tunnels. Never IDENTIFY, never log or echo the payload.
    connected = 0
    try:
        for _ in range(2):
            async with asyncio.timeout(15), aiohttp.ClientSession(
                    connector=_connector(route), trust_env=False, cookie_jar=aiohttp.DummyCookieJar()) as client:
                async with client.ws_connect(
                        "wss://gateway.discord.gg/?v=10&encoding=json", proxy=route.proxy_url,
                        max_msg_size=65536, autoping=False, ssl=True) as channel:
                    msg = await channel.receive(timeout=7)
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        raise ValueError
                    hello = json.loads(msg.data)
                    if hello.get("op") != 10 or not 0 < hello["d"]["heartbeat_interval"] <= 600000:
                        raise ValueError
                    connected += 1
        return {"ok": connected == 2, "hellos": connected}
    except Exception as exc:
        return {**fail("gateway", exc), "hellos": connected}


async def check(env=None):
    env = os.environ if env is None else env
    if any(n in env for n in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "DISCORD_TOKEN", "DISCORD_BOT_TOKEN",
                              "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "XASS_SEALED_SHA256")
           ) or any(n.endswith("_PROXY_AUTH_FILE") for n in env):
        return {"ok": False, "phase": "credentials_forbidden"}
    try:
        routes = {k: Route.load(k, env) for k in API_HOSTS}
        if not all(r.local_mihomo for r in routes.values()):
            raise RouteError("route_invalid")
    except RouteError as exc:
        return {"ok": False, "phase": exc.code}
    # Do not assume one denied AI endpoint makes Telegram unavailable, or vice versa.
    with private_io():
        jobs = {(svc, host): request(route, host)
                for svc, route in routes.items() for host in API_HOSTS[svc] if host != "gateway.discord.gg"}
        values = await asyncio.gather(*jobs.values())
        results = {host: value for (_, host), value in zip(jobs, values)}
        if results["discord.com"].get("tls"):
            results["gateway.discord.gg"] = await gateway(routes["discord"])
        else:
            results["gateway.discord.gg"] = {"ok": False, "phase": "rest_unavailable"}
    # Outcome is transport only. API permission and account access are never asserted.
    return {"ok": all(row.get("ok") or row.get("phase") == "authentication_required"
                      for row in results.values()), "checks": results}


def main():
    if (len(sys.argv) != 1 or os.name != "posix" or os.geteuid() == 0
            or not os.statvfs("/").f_flag & os.ST_RDONLY or
            any(Path(p).exists() for p in ("/run/xass", "/srv/live", "/srv/recovery", "/run/vpn",
                                          "/var/run/docker.sock"))):
        raise SystemExit("Require an isolated read-only check without volumes")
    logging.disable(logging.CRITICAL)
    try:
        result = asyncio.run(check())
    except Exception:
        result = {"ok": False, "phase": "probe_error"}
    for host, status in result.get("checks", {}).items():
        print(json.dumps({"host": host, **status}), flush=True)
    print(json.dumps({"ok": result["ok"], "phase": result.get("phase", "route_check_complete")}), flush=True)
    if not result["ok"]:
        raise SystemExit(1)
