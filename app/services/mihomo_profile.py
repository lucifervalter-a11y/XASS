"""Allow-listed configuration for the isolated XASS Mihomo service.

Do not execute the rules, providers, DNS, UI or other settings from a subscription.
This module is intentionally usable with only the Python standard library.
"""
from __future__ import annotations

import base64
import ipaddress
import re
import uuid

PORT = 17890
VOICE_PORT = 17891
ROUTE = f"mihomo://127.0.0.1:{PORT}"
API_HOSTS = {
    "telegram": ("api.telegram.org",),
    "discord": ("discord.com", "gateway.discord.gg"),
    "openai": ("api.openai.com", "chatgpt.com"),
    "anthropic": ("api.anthropic.com",),
    "gemini": ("generativelanguage.googleapis.com",),
}
AI = ("openai", "anthropic", "gemini")


def need(ok):
    if not ok:
        raise ValueError("Invalid VPN profile")


def _name(value):
    need(type(value) is str and 0 < len(value) <= 253 and "." in value)
    value = value.lower()
    need(not value.endswith((".local", ".lan", ".internal", ".localhost", ".localdomain")))
    need(all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
             for label in value.split(".")) and re.search(r"[a-z]", value.split(".")[-1]))
    return value


def _text(value, limit=512):
    need(type(value) is str and 0 < len(value) <= limit and value.isascii()
         and all(33 <= ord(c) <= 126 for c in value))
    return value


def node(source):
    """Pick only supported fields. No addresses from the private LAN or subscription hooks."""
    need(type(source) is dict)
    proto = source.get("type")
    need(proto in ("hysteria2", "vless") and source.get("skip-cert-verify", False) is False)
    server = ipaddress.IPv4Address(_text(source["server"]))
    need(server.is_global and not server.is_multicast and not server.is_reserved)
    port = source["port"]
    need(type(port) is int and 1 <= port <= 65535)
    result = {"name": "XASS-VPN", "type": proto, "server": str(server), "port": port,
              "udp": False, "skip-cert-verify": False}
    common = set(result) | {"client-fingerprint"}
    if proto == "hysteria2":
        need(set(source) <= common | {"password", "sni", "alpn"})
        need(source.get("alpn", ["h3"]) == ["h3"])
        result.update(password=_text(source["password"]), sni=_name(source["sni"]), alpn=["h3"])
    else:
        need(set(source) <= common | {"uuid", "flow", "network", "tls", "servername", "reality-opts",
                                      "packet-encoding"})
        need(source.get("tls") is True and source.get("network", "tcp") == "tcp")
        need(source.get("flow", "") in ("", "xtls-rprx-vision"))
        need(source.get("packet-encoding", "") in ("", "xudp", "packetaddr"))
        server_name = _name(source["servername"])
        result.update(uuid=str(uuid.UUID(_text(source["uuid"]))), tls=True, servername=server_name, network="tcp")
        for key in ("flow", "packet-encoding"):
            if source.get(key):
                result[key] = source[key]
        if "reality-opts" in source:
            opts = source["reality-opts"]
            need(type(opts) is dict and set(opts) == {"public-key", "short-id"})
            key = _text(opts["public-key"])
            sid = opts["short-id"]
            need(re.fullmatch(r"[a-zA-Z0-9_-]{43}", key)
                 and len(base64.urlsafe_b64decode(key + "=")) == 32)
            need(isinstance(sid, str) and re.fullmatch("(?:[a-fA-F0-9]{2}){0,8}", sid))
            result["reality-opts"] = {"public-key": key, "short-id": sid}
        fp = source.get("client-fingerprint", "chrome")
        need(fp in ("chrome", "firefox", "safari", "ios", "android", "edge"))
        result["client-fingerprint"] = fp
    return result


def profile(source, *, port=PORT, discord_voice=False):
    selected = node(source)
    need(type(port) is int and 1024 <= port <= 65535)
    rules = [f"AND,((NETWORK,TCP),(DST-PORT,443),(DOMAIN,{host})),XASS-VPN"
             for hosts in API_HOSTS.values() for host in hosts]
    # The Gateway may return a regional hostname for RESUME.
    rules.append("AND,((NETWORK,TCP),(DST-PORT,443),(DOMAIN-SUFFIX,discord.gg)),XASS-VPN")
    listeners = [{"name": "xass-only", "type": "http", "listen": "127.0.0.1", "port": port}]
    if discord_voice:
        # A separate, opt-in Discord sidecar. Never open UDP in the shared
        # Telegram worker or publish these listeners on the NAS or its LAN.
        need(port != VOICE_PORT)
        selected["udp"] = True
        listeners.append({"name": "xass-voice", "type": "socks", "listen": "127.0.0.1",
                          "port": VOICE_PORT, "udp": True})
        rules = [
            "AND,((IN-NAME,xass-only),(NETWORK,TCP),(DST-PORT,443),(DOMAIN,discord.com)),XASS-VPN",
            "AND,((IN-NAME,xass-only),(NETWORK,TCP),(DST-PORT,443),(DOMAIN-SUFFIX,discord.gg)),XASS-VPN",
            "AND,((IN-NAME,xass-only),(NETWORK,TCP),(DOMAIN-SUFFIX,discord.media)),XASS-VPN",
            "AND,((IN-NAME,xass-voice),(NETWORK,UDP),(DST-PORT,1024-65535)),XASS-VPN",
        ]
    rules.append("MATCH,REJECT")
    return {
        "mode": "rule", "allow-lan": False, "ipv6": False, "log-level": "silent",
        "find-process-mode": "off", "geo-auto-update": False,
        "profile": {"store-selected": False, "store-fake-ip": False},
        "dns": {"enable": False}, "tun": {"enable": False},
        "listeners": listeners,
        "proxies": [selected], "rules": rules,
    }
