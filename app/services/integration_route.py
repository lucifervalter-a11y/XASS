"""Per-integration CONNECT routes; no implicit direct pool or global proxy."""
from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path
import re
import ssl
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlsplit

import certifi
import httpx

from app.services.mihomo_profile import AI, API_HOSTS, ROUTE as MIHOMO_ROUTE

MESSAGES = {
    "route_missing": "Не задан прокси. Прямое подключение запрещено.",
    "route_invalid": "Проверьте адрес прокси и закрытый файл авторизации.",
    "route_unavailable": "Нет связи через заданный прокси. Прямое подключение запрещено.",
    "byedpi_offline": "Локальный ByeDPI не отвечает. Проверьте контейнер byedpi. Прямой выход запрещён.",
    "byedpi_upstream": "ByeDPI не установил соединение с Telegram. Проверьте DNS и доступ по TCP 443 с NAS.",
    "mihomo_offline": "Модуль VPN XASS не отвечает. Проверьте контейнер Mihomo. Прямой выход запрещён.",
    "mihomo_upstream": "VPN XASS не подтвердил соединение с сервисом. Проверьте выбранный узел.",
    "route_denied": "Прокси отклонил CONNECT. Проверьте разрешённые адреса и порт 443.",
    "route_auth": "Прокси отклонил авторизацию. Проверьте закрытый файл доступа.",
    "route_tls": "Ошибка TLS на пути через прокси. Проверьте сертификаты и время.",
}


class RouteError(RuntimeError):
    """Fixed public diagnostic. Never keep a URL, response body or credentials."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(MESSAGES[code])


class _LocalRouteFailure(httpx.TransportError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(MESSAGES[code])


def _causes(exc):
    for _ in range(10):
        yield exc
        cause = exc.__cause__ or exc.__context__
        if cause is None:
            break
        exc = cause


def failure_code(exc: BaseException) -> str:
    """The client may wrap proxy/TLS errors several times."""
    for error in _causes(exc):
        if isinstance(error, (RouteError, _LocalRouteFailure)):
            return error.code
        if isinstance(error, ssl.SSLError):
            return "route_tls"
        if isinstance(error, httpx.ProxyError):
            return "route_auth" if str(error).startswith("407 ") else "route_denied"
    return "route_unavailable"


def _auth_file(name: str) -> tuple[str, str]:
    path = Path(name)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                           | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024:
            raise ValueError
        if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError
        line = stream.read(1025).decode("ascii").removesuffix("\n").removesuffix("\r")
    user, _, password = line.partition(":")
    if not user or not password or not all(33 <= ord(c) <= 126 for c in line):
        raise ValueError
    return user, password


def verified_tls() -> ssl.SSLContext:
    # Do not honor SSLKEYLOGFILE or an inherited CA override in a bot container.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=certifi.where())
    return ctx


# HTTPX logs request URLs (the Telegram token is in the path). httpcore DEBUG
# traces may include response headers. Suppress these only for this task.
_private_io = ContextVar("xass_private_io", default=False)


def _public_only(record: logging.LogRecord) -> bool:
    return not _private_io.get()


@contextmanager
def private_io():
    token = _private_io.set(True)
    try:
        yield
    finally:
        _private_io.reset(token)


class _PrivateClient(httpx.AsyncClient):
    async def send(self, *args, **kwargs):
        with private_io():
            return await super().send(*args, **kwargs)

    async def aclose(self):
        with private_io():
            await super().aclose()


class _MihomoLoopback(httpx.AsyncHTTPTransport):
    """Only explicit HTTPS CONNECT through the matching service's private listener."""

    def __init__(self, service, **kwargs):
        super().__init__(**kwargs)
        self.allowed = API_HOSTS[service]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if (url.scheme != "https" or url.host not in self.allowed or url.port not in (443, None)
                or url.userinfo or request.headers.get("host") not in (url.host, url.host + ":443")
                or "proxy-authorization" in request.headers):
            raise RouteError("route_denied")
        try:
            return await super().handle_async_request(request)
        except httpx.ProxyError as exc:
            if str(exc).startswith(("502 ", "503 ", "504 ")):
                raise _LocalRouteFailure("mihomo_upstream") from None
            raise
        except httpx.ConnectError as exc:
            if any(isinstance(err, ConnectionRefusedError) for err in _causes(exc)):
                raise _LocalRouteFailure("mihomo_offline") from None
            raise


class _TelegramLoopback(httpx.AsyncHTTPTransport):
    """Only TLS to Bot API via the XASS-local CONNECT listener. Never follow a redirect."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if (url.scheme != "https" or url.host != "api.telegram.org" or url.port not in (443, None)
                or url.userinfo or request.headers.get("host") not in ("api.telegram.org", "api.telegram.org:443")
                or "proxy-authorization" in request.headers):
            raise RouteError("route_denied")
        try:
            return await super().handle_async_request(request)
        except httpx.ProxyError as exc:
            # ciadpi 0.17.3 explicitly returns 503 when it cannot connect to the target.
            if str(exc).startswith("503 "):
                raise _LocalRouteFailure("byedpi_upstream") from None
            raise
        except httpx.ConnectError as exc:
            if failure_code(exc) == "route_tls":
                raise
            if any(isinstance(err, ConnectionRefusedError) for err in _causes(exc)):
                raise _LocalRouteFailure("byedpi_offline") from None
            raise


def guard_logs(*prefixes: str):
    for name in set(prefixes).union(logging.root.manager.loggerDict.copy()):
        if any(name == p or name.startswith(p + ".") for p in prefixes):
            logging.getLogger(name).addFilter(_public_only)


@dataclass(frozen=True, repr=False)
class Route:
    endpoint: str
    auth: tuple[str, str] | None = field(default=None, repr=False)
    service: str | None = None
    voice_relay: bool = False

    @property
    def local_byedpi(self) -> bool:
        return isinstance(self.endpoint, str) and self.endpoint.startswith("byedpi://")

    @property
    def local_mihomo(self) -> bool:
        return self.endpoint == MIHOMO_ROUTE

    @property
    def proxy_url(self) -> str:
        if self.local_mihomo:
            return self.endpoint.replace("mihomo://", "http://", 1)
        return self.endpoint

    def __post_init__(self):
        if self.voice_relay and not (self.local_mihomo and self.service == "discord"):
            raise RouteError("route_invalid")
        if not self.endpoint:
            raise RouteError("route_missing")
        try:
            if self.local_mihomo:
                if self.service not in API_HOSTS or self.auth is not None:
                    raise ValueError
                return
            if self.local_byedpi:
                if (self.service not in (None, "telegram") or self.auth is not None
                        or not re.fullmatch(r"byedpi://127\.0\.0\.1:[1-9][0-9]{3,4}", self.endpoint)
                        or not 1024 <= urlsplit(self.endpoint).port <= 65535):
                    raise ValueError
                return
            if not re.fullmatch(r"https://[A-Za-z0-9.\[\]:-]+:[0-9]{1,5}/?", self.endpoint):
                raise ValueError
            parts = urlsplit(self.endpoint)
            host = parts.hostname or ""
            if not parts.port or not host or len(host) > 253:
                raise ValueError
            if ":" in host:
                ipaddress.IPv6Address(host)
            elif re.fullmatch("[.0-9]+", host):
                ipaddress.IPv4Address(host)
            elif not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                         for label in host.split(".")):
                raise ValueError
        except (ValueError, TypeError):
            raise RouteError("route_invalid") from None

    @classmethod
    def load(cls, service: str, env: Mapping[str, str] | None = None) -> Route:
        if service not in API_HOSTS:
            raise ValueError("Invalid integration")
        env = os.environ if env is None else env
        name = f"XASS_{service.upper()}_PROXY"
        address = env.get(name, "")
        if not address:
            raise RouteError("route_missing")
        try:
            filename = env.get(name + "_AUTH_FILE")
            if not isinstance(address, str) or (address.startswith("byedpi://") and (service != "telegram" or filename)):
                raise RouteError("route_invalid")
            if (address == MIHOMO_ROUTE and filename) or (service in AI and address != MIHOMO_ROUTE):
                raise RouteError("route_invalid")
            voice = env.get("XASS_DISCORD_VOICE", "") if service == "discord" else ""
            if voice not in ("", "mihomo-loopback"):
                raise RouteError("route_invalid")
            return cls(address, _auth_file(filename) if filename else None, service,
                       voice_relay=voice == "mihomo-loopback")
        except (ValueError, OSError, TypeError):
            raise RouteError("route_invalid") from None

    def supports_voice_udp(self) -> bool:
        # CONNECT alone cannot carry UDP. This only selects the local voice
        # adapter; it must complete a fresh SOCKS handshake before each call.
        return self.local_mihomo and self.service == "discord" and self.voice_relay

    def http_client(self, *, timeout: float, base_url: str = "", headers=None) -> httpx.AsyncClient:
        # A single explicit transport, not proxy mounts plus a default direct pool.
        if self.local_mihomo:
            proxy = httpx.Proxy(self.proxy_url)
            transport = _MihomoLoopback(self.service, proxy=proxy, verify=verified_tls(), trust_env=False)
        elif self.local_byedpi:
            # Only CONNECT itself is plain on the dedicated loopback. HTTPS stays end-to-end.
            proxy = httpx.Proxy("http://127.0.0.1:" + str(urlsplit(self.endpoint).port))
            transport = _TelegramLoopback(proxy=proxy, verify=verified_tls(), trust_env=False)
        else:
            proxy = httpx.Proxy(self.endpoint, auth=self.auth, ssl_context=verified_tls())
            transport = httpx.AsyncHTTPTransport(proxy=proxy, verify=verified_tls(), trust_env=False)
        guard_logs("httpx", "httpcore")
        return _PrivateClient(transport=transport, trust_env=False, follow_redirects=False,
                              base_url=base_url, timeout=timeout, headers=headers)
