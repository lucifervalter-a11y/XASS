"""Offline HTTPS CONNECT contract tests. No production endpoint, account or trust-store change."""
from __future__ import annotations

import asyncio
import base64
from contextlib import ExitStack, redirect_stdout, suppress
from datetime import datetime, timedelta, timezone
import io
import json
import logging
import os
from pathlib import Path
import socket
import ssl
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.services import integration_route as routes
from app.bot_api import TelegramApiError, TelegramBotClient
from deploy.synology import bots, live

try:
    from aiohttp import web, WSMsgType
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
except ImportError:
    web = None

TG_TOKEN = "123456:offline-telegram-not-real"
DS_TOKEN = "offline-discord-not-real"
PASSWORD = "fixture-proxy-secret"
AUTH = base64.b64encode(("local:" + PASSWORD).encode()).decode()
SESSION_ID = "fixture-private-session"

class Configuration(unittest.TestCase):
    def test_strict_settings(self):
        with patch.dict(os.environ, {"HTTP_PROXY": "http://example.invalid:4",
                                     "HTTPS_PROXY": "https://example.invalid:5", "NO_PROXY": "*"}, clear=True):
            for service in ("telegram", "discord"):
                with self.assertRaises(routes.RouteError) as err:
                    routes.Route.load(service)
                self.assertEqual(err.exception.code, "route_missing")
            with self.assertRaises(routes.RouteError):
                TelegramBotClient(TG_TOKEN)
            for url in ("http://proxy.test:3128", "https://test", "socks5://host:42",
                        "https://proxy.test:443?token=hidden", "https://proxy.test:443/other",
                        "https://name:hidden@proxy.test:44", "https://proxy.test:443#hidden",
                        "https://bad\nhost:44", "https://:445", "https://host:65536",
                        "https://host:0", "https://host:443@127.0.0.1:99"):
                with self.assertRaises(routes.RouteError) as err:
                    routes.Route(url)
                self.assertEqual(err.exception.code, "route_invalid")
                self.assertNotIn("hidden", str(err.exception))

    def test_scoped_private_auth(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work).resolve()
            auth = folder / "test-only"
            env = {"XASS_TELEGRAM_PROXY": "https://proxy.test:8443",
                   "XASS_TELEGRAM_PROXY_AUTH_FILE": str(auth),
                   "XASS_DISCORD_PROXY": "https://[::1]:8555"}
            self.assertIsNone(routes.Route.load("discord", env).auth)
            with self.assertRaises(routes.RouteError):
                routes.Route.load("telegram", env)
            auth.write_text("test:" + PASSWORD)
            auth.chmod(0o600)
            route = routes.Route.load("telegram", env)
            self.assertEqual(route.auth, ("test", PASSWORD))
            self.assertNotIn(PASSWORD, repr(route))
            auth.write_text("test:pass\nbad")
            with self.assertRaises(routes.RouteError):
                routes.Route.load("telegram", env)
            if os.name == "posix":
                auth.write_text("private:only")
                auth.chmod(0o644)
                with self.assertRaises(routes.RouteError):
                    routes.Route.load("telegram", env)

    def test_tls_verification_always_enabled(self):
        ctx = routes.verified_tls()
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertIsNone(ctx.keylog_filename)

    def test_byedpi_is_an_explicit_loopback_route_only_for_telegram(self):
        address = "byedpi://127.0.0.1:1080"
        self.assertTrue(routes.Route.load("telegram", {"XASS_TELEGRAM_PROXY": address}).local_byedpi)
        with self.assertRaises(routes.RouteError):
            routes.Route.load("discord", {"XASS_DISCORD_PROXY": address})
        with self.assertRaises(routes.RouteError):
            routes.Route.load("telegram", {"XASS_TELEGRAM_PROXY": address, "XASS_TELEGRAM_PROXY_AUTH_FILE": "x"})
        for invalid in ("http://127.0.0.1:1080", "byedpi://1.2.3.4:1080", "byedpi://localhost:1080",
                        "byedpi://127.0.0.1:80", "byedpi://127.0.0.1:65536", "byedpi://127.0.0.1:01080",
                        address + "#s", address + "/", address + "?secret=s", address + "@elsewhere:8080",
                        "byedpi://user:pass@127.0.0.1:1080"):
            with self.assertRaises(routes.RouteError):
                routes.Route(invalid)


class NoRoute(unittest.IsolatedAsyncioTestCase):
    async def test_no_route_no_sockets_clear_nas_status(self):
        sample = {"BOT_TOKEN": TG_TOKEN, "TELEGRAM_BOT_USERNAME": "offline_bot"}
        async def stop(delay):
            self.assertEqual(delay, 300)
            raise asyncio.CancelledError
        with patch.dict(os.environ, {"NO_PROXY": "*"}, clear=True), patch.object(
                routes.Route, "http_client", side_effect=AssertionError) as attempt, redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(asyncio.CancelledError):
                await live.wait_for_telegram(bots, sample, sleeper=stop)
            with self.assertRaisesRegex(bots.Stop, "route_missing"):
                await bots.discord_check(DS_TOKEN, 1, 2)
            attempt.assert_not_called()
        self.assertEqual(json.loads(out.getvalue())["phase"], "route_missing")
        self.assertNotIn(TG_TOKEN, out.getvalue())


def _test_keypair(folder, name, names):
    # Self-signed trust anchor scoped to the in-memory client contexts below.
    from ipaddress import ip_address
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "XASS offline " + name)])
    now = datetime.now(timezone.utc)
    sans = [x509.IPAddress(ip_address(n)) if n == "127.0.0.1" else x509.DNSName(n) for n in names]
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(hours=4))
            .serial_number(x509.random_serial_number()).public_key(key.public_key())
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    path = folder / (name + ".pem")
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()) + pem)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(path)
    return ctx, pem


@unittest.skipIf(web is None, "Install Synology bot test dependencies")
class Tunnel(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.loop = asyncio.get_running_loop()
        self.loop.slow_callback_duration = 5
        self.direct = []
        self.leak = []
        self.connects, self.polls, self.gateway = [], [], []
        self.tasks = set()
        self.refusal = 0
        self.abort_gateway = False
        self.reject_resume_once = False
        self.reject_first_once = False
        self.local_proxy = False
        self.mihomo_proxy = False
        self.mihomo_probe = False
        self.allow_anonymous_probe = False
        self.probe_requests = []
        self.break_poll_once = False
        self.rejected = []
        self.resumed = asyncio.Event()
        self.ready_seen = asyncio.Event()
        self.transcript = io.StringIO()
        handler = logging.StreamHandler(self.transcript)
        for logger in ("httpx", "httpcore", "discord", "aiohttp.client", "xass.discord_voice"):
            obj = logging.getLogger(logger)
            self.stack.callback(obj.setLevel, obj.level)
            obj.setLevel(logging.DEBUG)
            obj.addHandler(handler)
            self.stack.callback(obj.removeHandler, handler)
        folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        tls_proxy, self.proxy_pem = _test_keypair(folder, "proxy", ["127.0.0.1"])
        names = ["api.telegram.org", "discord.com", "gateway.discord.gg", "gateway-resume.discord.gg",
                 "api.openai.com", "chatgpt.com", "api.anthropic.com", "generativelanguage.googleapis.com"]
        self.allowed = {name + ":443" for name in names}
        tls_target, self.site_pem = _test_keypair(folder, "sites", names)
        self.ca = self.proxy_pem + self.site_pem
        self.stack.enter_context(patch("certifi.where", return_value=str(folder / "ca.pem")))
        self.ca_path = folder / "ca.pem"
        self.ca_path.write_bytes(self.ca)
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.respond)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=.5)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0, ssl_context=tls_target)
        await site.start()
        self.site_port = self.runner.addresses[0][1]
        self.proxy = await asyncio.start_server(self.tunnel, "127.0.0.1", 0, ssl=tls_proxy)
        self.port = self.proxy.sockets[0].getsockname()[1]
        self.url = "https://127.0.0.1:" + str(self.port)
        auth_path = folder / "proxy_auth"
        auth_path.write_text("local:" + PASSWORD, encoding="ascii")
        auth_path.chmod(0o600)
        self.stack.enter_context(patch.dict(os.environ, {
            "XASS_TELEGRAM_PROXY": self.url, "XASS_DISCORD_PROXY": self.url,
            "XASS_TELEGRAM_PROXY_AUTH_FILE": str(auth_path), "XASS_DISCORD_PROXY_AUTH_FILE": str(auth_path),
            "NO_PROXY": "*", "no_proxy": "*", "HTTPS_PROXY": "http://forbidden.invalid:3128",
        }))
        # A local mapping in the CONNECT fixture is the only permitted route.
        resolve = socket.getaddrinfo
        connect = socket.socket.connect
        def local_dns(host, *args, **kwargs):
            if host not in ("127.0.0.1", b"127.0.0.1"):
                self.direct.append("dns")
                raise AssertionError("Unexpected DNS")
            return resolve(host, *args, **kwargs)

        def local_connect(sock, addr):
            if addr not in (("127.0.0.1", self.port), ("127.0.0.1", self.site_port)):
                self.direct.append("tcp")
                raise AssertionError("Unexpected socket")
            return connect(sock, addr)

        self.stack.enter_context(patch.object(socket, "getaddrinfo", local_dns))
        self.stack.enter_context(patch.object(socket.socket, "connect", local_connect))
        # Also covers ProactorEventLoop/ConnectEx on Windows.
        original_connect = self.loop.sock_connect
        async def local_loop_connect(sock, addr):
            if addr not in (("127.0.0.1", self.port), ("127.0.0.1", self.site_port)):
                self.direct.append("loop")
                raise AssertionError("Unexpected loop address")
            return await original_connect(sock, addr)
        self.stack.enter_context(patch.object(self.loop, "sock_connect", local_loop_connect))

    async def asyncTearDown(self):
        self.proxy.close()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.runner.cleanup()
        await asyncio.wait_for(self.proxy.wait_closed(), 3)
        self.assertEqual(self.direct, [])
        self.assertEqual(self.leak, [])
        for secret in (TG_TOKEN, DS_TOKEN, PASSWORD, AUTH, SESSION_ID, "private-proxy-detail"):
            if secret in self.transcript.getvalue():
                self.fail("Synthetic secret found in logs")

    async def tunnel(self, reader, writer):
        """Map only fixture names to the local TLS origin; never resolve or forward arbitrary hosts."""
        self.tasks.add(asyncio.current_task())
        target, tasks = None, []
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
            method, authority, _ = head.split("\r\n")[0].split()
            if method != "CONNECT" or authority not in self.allowed:
                self.direct.append("invalid CONNECT")
                return
            self.connects.append(authority)
            if TG_TOKEN in head or DS_TOKEN in head:
                self.leak.append("bot token in CONNECT")
            status = self.refusal if ("Proxy-Authorization: Basic " + AUTH + "\r\n") in head else 407
            if self.allow_anonymous_probe or self.mihomo_proxy:
                status = self.refusal
                if "proxy-authorization" in head.lower():
                    self.leak.append("Unexpected credentials in diagnostic CONNECT")
            if self.local_proxy:
                status = self.refusal
                if "proxy-authorization" in head.lower() or authority != "api.telegram.org:443":
                    self.leak.append("Unexpected local CONNECT request")
            if self.reject_resume_once and authority == "gateway-resume.discord.gg:443":
                self.reject_resume_once = False
                status = 403
            if self.reject_first_once and authority == "gateway.discord.gg:443":
                self.reject_first_once = False
                status = 403
            if status:
                self.rejected.append(status)
                writer.write(f"HTTP/1.1 {status} private-proxy-detail\r\nContent-Length: 0\r\n\r\n".encode())
                await writer.drain()
                return
            upstream, target = await asyncio.open_connection("127.0.0.1", self.site_port)
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()

            async def pump(src, dest):
                while block := await src.read(65536):
                    dest.write(block)
                    await dest.drain()
            tasks = [asyncio.create_task(pump(reader, target)), asyncio.create_task(pump(upstream, writer))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for w in (writer, target):
                if w:
                    w.close()
                    with suppress(OSError, TimeoutError):
                        await asyncio.wait_for(w.wait_closed(), .4)
            self.tasks.discard(asyncio.current_task())

    async def respond(self, request):
        if request.headers.get("Proxy-Authorization"):
            self.leak.append("proxy credentials at origin")
        if self.mihomo_probe and request.host != "gateway.discord.gg":
            self.probe_requests.append((request.host, request.path, request.method))
            if request.headers.get("Authorization") or request.query_string or request.cookies:
                self.leak.append("Secret in unauthenticated VPN check")
            return web.Response(status=401 if request.path.endswith("/models") else 200)
        if self.allow_anonymous_probe:
            self.probe_requests.append((request.host, request.path, request.method))
            if request.headers.get("Authorization") or request.query_string or request.cookies:
                self.leak.append("Secret in preflight")
            return web.Response(status=302, headers={"Location": "https://not-followed.invalid/"})
        if request.host == "api.telegram.org":
            if request.path == "/" and request.method == "HEAD":
                if request.headers.get("Authorization") or request.query_string:
                    self.leak.append("Secret in preflight")
                return web.Response(status=302, headers={"Location": "https://not-followed.invalid/"})
            if request.path == f"/file/bot{TG_TOKEN}/one.bin":
                return web.Response(body=b"offline attachment")
            if not request.path.startswith("/bot" + TG_TOKEN + "/") or request.method != "POST":
                raise web.HTTPNotFound
            method = request.path.rsplit("/", 1)[-1]
            if method == "getUpdates":
                payload = await request.json()
                self.polls.append(payload)
                await asyncio.sleep(.035)
                if self.break_poll_once and len(self.polls) == 2:
                    self.break_poll_once = False
                    request.transport.abort()
                    return web.Response()
                result = [{"update_id": 45}] if len(self.polls) == 1 else []
            elif method == "getMe":
                result = {"username": "offline_bot", "is_bot": True}
            elif method == "getWebhookInfo":
                result = {"url": "", "pending_update_count": 1}
            else:
                raise web.HTTPNotFound
            return web.json_response({"ok": True, "result": result})
        user = {"id": "9001", "username": "fixture", "bot": True, "avatar": None, "discriminator": "0001"}
        def discord_json(data):
            # discord.py checks for the exact media type, without charset.
            return web.Response(body=json.dumps(data).encode(), content_type="application/json")
        if request.host == "discord.com":
            if request.headers.get("Authorization") != "Bot " + DS_TOKEN:
                raise web.HTTPUnauthorized
            if request.path.endswith("/users/@me"):
                return discord_json(user)
            if request.path.endswith("/applications/@me"):
                return discord_json({"id": "9001", "name": "fixture", "description": "",
                                          "bot_public": False, "bot_require_code_grant": False,
                                          "verify_key": "test", "owner": user, "icon": None})
            if request.path.endswith("/guilds/123"):
                return discord_json({"id": "123"})
            if request.path.endswith("/commands"):
                return discord_json([{"type": 1, "name": "music",
                                           "options": [{"type": 3, "name": "query", "required": True}]}])
            raise web.HTTPNotFound
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"op": 10, "d": {"heartbeat_interval": 30000}})
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                continue
            frame = json.loads(message.data)
            op, data = frame["op"], frame.get("d")
            if op == 1:
                await ws.send_json({"op": 11, "d": None})
                continue
            if data.get("token") != DS_TOKEN:
                await ws.close(code=4004)
                break
            self.gateway.append(op)
            if op == 2:
                await ws.send_json({"op": 0, "s": 7, "t": "READY", "d": {
                    "session_id": SESSION_ID, "resume_gateway_url": "wss://gateway-resume.discord.gg",
                    "guilds": [], "user": user, "application": {"id": "9001", "flags": 0}}})
                if self.abort_gateway:
                    # Do not destroy the READY frame in the kernel send buffer.
                    await asyncio.wait_for(self.ready_seen.wait(), 4)
                    request.transport.abort()
                    break
                await ws.send_json({"op": 7, "d": None})
            elif op == 6 and data.get("session_id") == SESSION_ID and data.get("seq") == 7:
                await ws.send_json({"op": 0, "s": 8, "t": "RESUMED", "d": {}})
                self.resumed.set()
            else:
                await ws.close(code=4005)
                break
        return ws

    async def switch_byedpi(self):
        self.proxy.close()
        await self.proxy.wait_closed()
        self.local_proxy = True
        self.proxy = await asyncio.start_server(self.tunnel, "127.0.0.1", self.port)
        os.environ["XASS_TELEGRAM_PROXY"] = f"byedpi://127.0.0.1:{self.port}"
        del os.environ["XASS_TELEGRAM_PROXY_AUTH_FILE"]

    async def test_byedpi_poll_and_download(self):
        await self.switch_byedpi()
        await self.check_poll_and_file()

    async def switch_mihomo(self):
        self.proxy.close()
        await self.proxy.wait_closed()
        self.mihomo_proxy = True
        self.proxy = await asyncio.start_server(self.tunnel, "127.0.0.1", self.port)
        url = f"mihomo://127.0.0.1:{self.port}"
        self.stack.enter_context(patch.object(routes, "MIHOMO_ROUTE", url))
        for svc in routes.API_HOSTS:
            var = "XASS_" + svc.upper() + "_PROXY"
            os.environ[var] = url
            os.environ.pop(var + "_AUTH_FILE", None)
        return {"XASS_" + s.upper() + "_PROXY": url for s in routes.API_HOSTS}

    async def test_mihomo_poll_and_download(self):
        await self.switch_mihomo()
        await self.check_poll_and_file()

    async def test_mihomo_poll_reconnect_keeps_cursor(self):
        await self.switch_mihomo()
        await self.check_poll_disconnect()

    async def test_mihomo_discord_resume_after_disconnect(self):
        await self.switch_mihomo()
        self.abort_gateway = self.reject_resume_once = True
        await self.check_gateway()
        self.assertEqual(self.rejected, [403])

    async def test_mihomo_no_token_check_and_fresh_gateway_hello(self):
        from deploy.synology import mihomo_check
        env = await self.switch_mihomo()
        self.mihomo_probe = True
        info = await mihomo_check.check(env)
        self.assertTrue(info["ok"], info)
        self.assertEqual(info["checks"]["gateway.discord.gg"]["hellos"], 2)
        self.assertEqual(self.connects.count("gateway.discord.gg:443"), 2)
        self.assertEqual(info["checks"]["api.openai.com"]["phase"], "authentication_required")
        self.assertEqual(set(info["checks"]), {host for hosts in routes.API_HOSTS.values() for host in hosts})
        self.assertFalse(self.polls)
        self.assertFalse(self.gateway)
        self.assertIn(("api.openai.com", "/v1/models", "GET"), self.probe_requests)
        self.assertIn(("api.telegram.org", "/", "HEAD"), self.probe_requests)
        self.assertIn(("discord.com", "/api/v10/gateway", "GET"), self.probe_requests)

    async def test_mihomo_rejects_credentials_and_other_origins(self):
        from deploy.synology import mihomo_check
        env = await self.switch_mihomo()
        for name in ("BOT_TOKEN", "DISCORD_TOKEN", "OPENAI_API_KEY", "XASS_VPN_PROXY_AUTH_FILE"):
            result = await mihomo_check.check({**env, name: TG_TOKEN})
            self.assertEqual(result["phase"], "credentials_forbidden")
        async with routes.Route.load("openai", env).http_client(timeout=3) as client:
            for url in ("http://api.openai.com/", "https://api.telegram.org/", "https://api.openai.com:8443/"):
                with self.assertRaises(routes.RouteError):
                    await client.get(url)
            with self.assertRaises(routes.RouteError):
                await client.get("https://api.openai.com", headers={"Host": "another.invalid"})
        self.assertFalse(self.connects)

    async def test_mihomo_offline_blocks_all_clients(self):
        from deploy.synology import mihomo_check
        env = await self.switch_mihomo()
        self.proxy.close()
        await self.proxy.wait_closed()
        status = await mihomo_check.check(env)
        self.assertFalse(status["ok"])
        self.assertEqual(status["checks"]["api.telegram.org"]["phase"], "mihomo_offline")
        self.assertFalse(self.connects)
        self.assertFalse(self.polls)

    async def test_byedpi_inflight_disconnect_preserves_poll_cursor(self):
        await self.switch_byedpi()
        await self.check_poll_disconnect()

    async def test_byedpi_offline_keeps_client_blocked(self):
        await self.switch_byedpi()
        self.proxy.close()
        await self.proxy.wait_closed()
        bot = TelegramBotClient(TG_TOKEN)
        try:
            with self.assertRaises(TelegramApiError) as err:
                await bot.get_updates(timeout=1)
            self.assertEqual(err.exception.route_error, "byedpi_offline")
        finally:
            await bot.close()
        self.assertFalse(self.polls)

    async def test_byedpi_cannot_open_another_destination(self):
        await self.switch_byedpi()
        async with routes.Route.load("telegram").http_client(timeout=3) as client:
            for url in ("http://api.telegram.org/", "https://discord.com/", "https://api.telegram.org:8443/"):
                with self.assertRaises(routes.RouteError):
                    await client.get(url)
            with self.assertRaises(routes.RouteError):
                await client.get("https://api.telegram.org/", headers={"Host": "another.invalid"})
        self.assertEqual(self.connects, [])

    async def test_byedpi_upstream_timeout_or_rejection_never_leaks(self):
        await self.switch_byedpi()
        self.refusal = 503
        with self.assertRaisesRegex(bots.Stop, "byedpi_upstream"):
            await bots.preflight("telegram", {"BOT_TOKEN": TG_TOKEN, "TELEGRAM_BOT_USERNAME": "offline_bot"})
        self.assertEqual(self.connects, ["api.telegram.org:443"])

    async def test_byedpi_verifies_telegram_certificate(self):
        await self.switch_byedpi()
        self.ca_path.write_bytes(self.proxy_pem)
        with self.assertRaisesRegex(bots.Stop, "route_tls"):
            await bots.preflight("telegram", {"BOT_TOKEN": TG_TOKEN, "TELEGRAM_BOT_USERNAME": "offline_bot"})

    async def test_nas_preflight_has_no_token_and_does_not_follow_redirect(self):
        from deploy.synology.telegram_route_check import check
        await self.switch_byedpi()
        env = {"XASS_TELEGRAM_PROXY": os.environ["XASS_TELEGRAM_PROXY"]}
        self.assertEqual((await check({**env, "BOT_TOKEN": TG_TOKEN}))["phase"], "credentials_forbidden")
        self.assertEqual((await check({}))["phase"], "route_missing")
        self.assertEqual((await check({"XASS_TELEGRAM_PROXY": self.url}))["phase"], "route_invalid")
        self.assertEqual(self.connects, [])
        status = await check(env)
        self.assertEqual((status["ok"], status["tls"], status["http"]), (True, True, 302))
        self.assertEqual(self.connects, ["api.telegram.org:443"])
        self.assertEqual(self.polls, [])
        self.refusal = 503
        report = await check(env)
        self.assertEqual((report["stage"], report["phase"]), ("connect_telegram", "byedpi_upstream"))
        self.assertNotIn("private-proxy-detail", str(report))

    async def test_nas_preflight_tls_fails_closed(self):
        from deploy.synology.telegram_route_check import check
        await self.switch_byedpi()
        self.ca_path.write_bytes(self.proxy_pem)
        result = await check({"XASS_TELEGRAM_PROXY": os.environ["XASS_TELEGRAM_PROXY"]})
        self.assertEqual((result["stage"], result["phase"]), ("telegram_tls", "route_tls"))
        self.assertEqual(self.polls, [])

    async def test_real_long_poll_and_file(self):
        await self.check_poll_and_file()

    async def test_explicit_https_probe_no_credentials_or_fallback(self):
        from deploy.synology.telegram_route_check import check
        self.allow_anonymous_probe = True
        for service, host in (("telegram", "api.telegram.org"), ("discord", "discord.com")):
            env = {"XASS_" + service.upper() + "_PROXY": self.url}
            status = await check(env, https_service=service)
            self.assertEqual((status["ok"], status["tls"], status["http"]), (True, True, 302))
            self.assertEqual(status["phase"], service + "_https_verified")
            self.assertEqual(self.probe_requests[-1], (host, "/", "HEAD"))
        self.assertEqual(self.connects, ["api.telegram.org:443", "discord.com:443"])
        self.assertEqual(len(self.probe_requests), 2)
        self.assertFalse(self.polls)

    async def test_probe_rejects_bad_routes_and_private_inputs_before_connect(self):
        from deploy.synology.telegram_route_check import check
        env = {"XASS_TELEGRAM_PROXY": self.url}
        for name in ("XASS_DISCORD_PROXY_AUTH_FILE", "XASS_TELEGRAM_PROXY_AUTH_FILE", "BOT_TOKEN",
                     "TELEGRAM_BOT_TOKEN", "TELEGRAM_SECRET_TOKEN", "XASS_SEALED_SHA256", "DISCORD_BOT_TOKEN"):
            result = await check({**env, name: TG_TOKEN}, https_service="telegram")
            self.assertEqual(result["phase"], "credentials_forbidden")
            self.assertNotIn(TG_TOKEN, str(result))
        for service, config, phase in (
            ("discord", env, "route_missing"), ("telegram", {}, "route_missing"),
            ("telegram", {"XASS_TELEGRAM_PROXY": "byedpi://127.0.0.1:1080"}, "route_invalid"),
            ("example.com", env, "route_invalid"),
        ):
            self.assertEqual((await check(config, https_service=service))["phase"], phase)
        self.assertFalse(self.connects)
        self.assertFalse(self.polls)

    async def test_https_probe_distinguishes_proxy_tls_connect_and_origin_tls(self):
        from deploy.synology.telegram_route_check import check
        env = {"XASS_DISCORD_PROXY": self.url}
        for ca, refusal, expected in (
            (self.site_pem, 0, ("proxy_tls", "route_tls")),
            (self.ca, 407, ("connect_discord", "route_auth")),
            (self.ca, 403, ("connect_discord", "route_denied")),
            (self.proxy_pem, 0, ("discord_tls", "route_tls")),
        ):
            self.allow_anonymous_probe = True
            self.ca_path.write_bytes(ca)
            self.refusal = refusal
            status = await check(env, https_service="discord")
            self.assertEqual((status["stage"], status["phase"]), expected)
            self.assertFalse(status["ok"])
            self.assertNotIn("private-proxy-detail", str(status))
            self.assertNotIn(self.url, str(status))
        self.assertEqual(self.connects, ["discord.com:443"] * 3)
        self.assertFalse(self.probe_requests)
        self.assertFalse(self.polls)

    async def check_poll_and_file(self):
        sample = {"BOT_TOKEN": TG_TOKEN, "TELEGRAM_BOT_USERNAME": "offline_bot"}
        self.assertEqual((await bots.preflight("telegram", sample))["queued"], 1)
        self.assertFalse(self.polls)
        client = TelegramBotClient(TG_TOKEN)
        result = await client.get_updates(timeout=25)
        self.assertEqual(result, [{"update_id": 45}])
        self.assertEqual(await client.get_updates(offset=46, timeout=25), [])
        self.assertEqual(self.polls, [{"timeout": 25}, {"timeout": 25, "offset": 46}])
        response = await client.open_file_stream("one.bin")
        try:
            self.assertEqual(b"".join([b async for b in response.aiter_bytes(4)]), b"offline attachment")
        finally:
            await response.aclose()
            await client.close()
        self.assertEqual(set(self.connects), {"api.telegram.org:443"})
        self.assertGreaterEqual(len(self.connects), 2)

    async def test_real_gateway_identify_reconnect_resume(self):
        await self.check_gateway()

    async def test_first_gateway_connect_denied_before_ready(self):
        self.reject_first_once = True
        await self.check_gateway()
        self.assertEqual(self.rejected, [403])
        self.assertEqual(self.connects.count("gateway.discord.gg:443"), 2)

    async def test_broken_websocket_and_rejected_resume_recover_only_via_proxy(self):
        self.abort_gateway = self.reject_resume_once = True
        await self.check_gateway()
        self.assertEqual(self.rejected, [403])
        self.assertIn(routes.MESSAGES["route_denied"], self.transcript.getvalue())

    async def check_gateway(self):
        from deploy import discord_voice_bot as voice
        if not voice.discord:
            self.skipTest("discord.py required")
        self.assertEqual((await bots.discord_check(DS_TOKEN, 9001, 123))["music"], "ready")
        # The SDK caches its initial environment at import. A previous CONNECT
        # fixture may have included an auth file, forbidden for local Mihomo.
        with patch.dict(voice.ENV, {**os.environ, "DISCORD_APPLICATION_ID": "9001",
                                   "DISCORD_GUILD_ID": "123", "DISCORD_OWNER_ID": "9001"}, clear=True):
            bot = voice.create_bot()
        async with bot:
            await asyncio.wait_for(bot.login(DS_TOKEN), 10)
            done = asyncio.Event()
            async def seen():
                done.set()
            bot.on_resumed = seen
            async def connected():
                self.ready_seen.set()
            bot.on_connect = connected
            connection = asyncio.create_task(bot.connect(reconnect=True))
            try:
                waiter = asyncio.create_task(done.wait())
                await asyncio.wait((connection, waiter), timeout=12, return_when=asyncio.FIRST_COMPLETED)
                if connection.done():
                    await connection
                self.assertTrue(done.is_set() and self.resumed.is_set(),
                                (self.ready_seen.is_set(), self.connects, self.gateway, self.rejected))
            finally:
                waiter.cancel()
                await bot.close()
                connection.cancel()
                await asyncio.gather(waiter, connection, return_exceptions=True)
        self.assertEqual(self.gateway, [2, 6])
        self.assertGreaterEqual(self.connects.count("discord.com:443"), 2)
        expected = ["gateway.discord.gg:443"] + ["gateway-resume.discord.gg:443"] * (2 if self.abort_gateway else 1)
        self.assertEqual(self.connects[-len(expected):], expected)

    async def test_refused_connect_no_retry_direct(self):
        for code, phase in ((407, "route_auth"), (403, "route_denied")):
            self.refusal = code
            bot = TelegramBotClient(TG_TOKEN)
            try:
                with self.assertRaises(TelegramApiError) as err:
                    await bot.get_updates(timeout=1)
                self.assertEqual(err.exception.route_error, phase)
                self.assertNotIn("private-proxy-detail", str(err.exception))
            finally:
                await bot.close()
            with self.assertRaisesRegex(bots.Stop, phase):
                await bots.discord_check(DS_TOKEN, 9001, 123)
        self.assertEqual(len(self.connects), 4)
        self.assertFalse(self.polls)

    async def test_unreachable_proxy(self):
        self.proxy.close()
        await self.proxy.wait_closed()
        with self.assertRaisesRegex(bots.Stop, "route_unavailable"):
            await bots.preflight("telegram", {"BOT_TOKEN": TG_TOKEN, "TELEGRAM_BOT_USERNAME": "offline_bot"})
        with self.assertRaisesRegex(bots.Stop, "route_unavailable"):
            await bots.discord_check(DS_TOKEN, 9001, 123)
        self.assertFalse(self.polls)

    async def test_real_poll_loop_keeps_offset_after_disconnect(self):
        await self.check_poll_disconnect()

    async def check_poll_disconnect(self):
        from app import poller
        self.break_poll_once = True
        client = TelegramBotClient(TG_TOKEN)
        stop, state = asyncio.Event(), poller.PollStatus()
        settings = SimpleNamespace(polling_request_timeout_sec=25, polling_retry_delay_sec=.01)
        handler = SimpleNamespace(handle_update=AsyncMock())
        async def batch(count):
            if count == 0:
                stop.set()
        try:
            with patch.object(poller, "SessionLocal", return_value=AsyncMock()):
                await asyncio.wait_for(poller.telegram_polling_loop(
                    settings, client, handler, stop, state, after_batch=batch), 10)
        finally:
            await client.close()
        self.assertEqual([p.get("offset") for p in self.polls], [None, 46, 46])
        self.assertEqual(self.connects, ["api.telegram.org:443"] * 2)
        self.assertEqual(state.processed, 1)
        handler.handle_update.assert_awaited_once()

    async def test_sdk_refuses_missing_proxy_or_plain_resume_before_dial(self):
        from deploy import discord_voice_bot as voice
        if not voice.discord:
            self.skipTest("discord.py required")
        with patch.dict(voice.ENV, DISCORD_APPLICATION_ID="9001", DISCORD_GUILD_ID="123"):
            bot = voice.create_bot(route=routes.Route.load("discord"))
        async with bot:
            await asyncio.wait_for(bot.login(DS_TOKEN), 10)
            for url in ("ws://gateway.discord.gg", "wss://non-discord.invalid", "wss://gateway.discord.gg:444"):
                with self.assertRaises(routes.RouteError):
                    await bot.http.ws_connect(url)
            bot.http.proxy = None
            with self.assertRaises(routes.RouteError):
                await bot.http.ws_connect("wss://gateway.discord.gg")
        self.assertEqual(self.connects, ["discord.com:443"])

    async def test_sdk_rejects_bad_proxy_certificate_before_login(self):
        from deploy import discord_voice_bot as voice
        if not voice.discord:
            self.skipTest("discord.py required")
        self.ca_path.write_bytes(self.site_pem)
        bot = voice.create_bot(route=routes.Route.load("discord"))
        async with bot:
            with self.assertRaises(voice.aiohttp.ClientSSLError):
                await asyncio.wait_for(bot.login(DS_TOKEN), 10)
        self.assertFalse(self.connects)
        self.assertIn(routes.MESSAGES["route_tls"], self.transcript.getvalue())

    async def test_untrusted_certificate_each_layer(self):
        for pem in (self.site_pem, self.proxy_pem):
            self.ca_path.write_bytes(pem)
            with self.assertRaisesRegex(bots.Stop, "route_tls"):
                await bots.preflight("telegram", {"BOT_TOKEN": TG_TOKEN, "TELEGRAM_BOT_USERNAME": "offline_bot"})
            with self.assertRaisesRegex(bots.Stop, "route_tls"):
                await bots.discord_check(DS_TOKEN, 9001, 123)
        self.assertEqual(self.connects, ["api.telegram.org:443", "discord.com:443"])
        self.assertFalse(self.polls)
