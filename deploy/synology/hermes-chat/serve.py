"""Opt-in Hermes sidecar, not the Telegram gateway and not the Hermes dashboard."""
import asyncio
import hmac
import logging
import os
from pathlib import Path
import re
import sys

from aiohttp import web


def check_profile(config):
    from hermes_cli.tools_config import _get_platform_tools
    memory = config.get("memory") or {}
    if (config.get("platform_toolsets", {}).get("api_server") != []
            or config.get("mcp_servers") or config.get("fallback_providers")
            or config.get("hooks") or memory.get("memory_enabled") is not False
            or memory.get("user_profile_enabled") is not False
            or _get_platform_tools(config, "api_server")):
        raise RuntimeError("chat-only profile required")


def build(key, *, readiness, local_socket=False):
    from gateway.config import PlatformConfig
    from gateway.platforms.api_server import APIServerAdapter
    from hermes_cli.config import load_config
    if not re.fullmatch(r"[a-f0-9]{64}",key):
        raise RuntimeError("invalid private service key")
    check_profile(load_config())
    agent = APIServerAdapter(PlatformConfig(enabled=True, extra={"key":key, "model_name":"hermes-agent"}))

    @web.middleware
    async def guard(request, handler):
        if (not local_socket and request.remote != "127.0.0.1") or not hmac.compare_digest(
                request.headers.get("Authorization", "").encode(), ("Bearer " + key).encode()):
            raise web.HTTPUnauthorized()
        if (request.query_string or "Origin" in request.headers or
                any(k.lower().startswith(("x-hermes-", "x-forwarded-", "x-openai-")) for k in request.headers)):
            raise web.HTTPBadRequest()
        if request.path in {"/v1/toolsets", "/v1/chat/completions"}:
            await readiness()
        if request.method == "POST" and request.path == "/v1/chat/completions":
            try:
                body = await request.json()
                messages = body["messages"]
                valid = (set(body) == {"model","stream","messages"} and body["model"] == "hermes-agent"
                         and body["stream"] is False and isinstance(messages,list)
                         and 1 <= len(messages) <= 11 and len(messages) % 2 == 1
                         and all(isinstance(m,dict) and set(m) == {"role","content"}
                                 and m["role"] == ("user" if i%2 == 0 else "assistant")
                                 and isinstance(m["content"],str) and 1 <= len(m["content"]) <= 16000
                                 for i,m in enumerate(messages)))
            except (TypeError, KeyError, ValueError, RecursionError):
                valid = False
            if not valid:
                raise web.HTTPBadRequest()
            check_profile(load_config())
        return await handler(request)

    app = web.Application(client_max_size=110000, middlewares=[guard])
    app.router.add_get("/v1/toolsets", agent._handle_toolsets, allow_head=False)
    app.router.add_get("/v1/models", agent._handle_models, allow_head=False)
    app.router.add_post("/v1/chat/completions", agent._handle_chat_completions)
    async def shutdown(_app):
        await agent.disconnect()
    app.on_cleanup.append(shutdown)
    return app, agent


async def readiness():
    from hermes_cli.auth import get_codex_auth_status
    from hermes_cli.config import load_config
    from relay import private_connect
    model = load_config().get("model") or {}
    if model.get("provider") != "openai-codex" or not model.get("default"):
        raise web.HTTPFailedDependency()
    try:
        status = await asyncio.to_thread(get_codex_auth_status)
    except Exception:
        raise web.HTTPFailedDependency() from None
    if status.get("logged_in") is not True:
        raise web.HTTPFailedDependency()
    try:
        async with asyncio.timeout(2):
            reader, writer = await private_connect()
            try:
                # Verify the local listener exists without transmitting any credentials.
                # A non-routable destination is deliberately NOT contacted here.
                writer.write(b"OPTIONS * HTTP/1.1\r\nConnection: close\r\n\r\n")
                await writer.drain()
                if not (await reader.readline()).startswith(b"HTTP/"):
                    raise web.HTTPServiceUnavailable()
            finally:
                writer.close()
    except (TimeoutError, OSError):
        raise web.HTTPServiceUnavailable() from None


async def isolated():
    from relay import chat_listener, fresh_socket
    from hermes_cli.config import get_hermes_home
    if get_hermes_home().resolve() != Path("/opt/data") or os.geteuid() == 0:
        raise RuntimeError
    if {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}:
        raise RuntimeError("chat must have network_mode none")
    key = Path("/run/secrets/xass_chat").read_text(encoding="ascii").strip()
    endpoint = Path("/run/chat-api/chat.sock")
    fresh_socket(endpoint)
    app, _ = build(key, readiness=readiness, local_socket=True)
    async with await chat_listener() as listener:
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.UnixSite(runner,str(endpoint)).start()
            await listener.serve_forever()
        finally:
            await runner.cleanup()


def main():
    os.umask(0o077)
    sys.path.insert(0,"/opt/hermes")
    sys.path.insert(0,"/srv/chat")
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(isolated())
    except Exception:
        raise SystemExit("XASS: check isolated Hermes profile, dependencies and service key") from None


if __name__ == "__main__":
    main()
