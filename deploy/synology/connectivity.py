"""Token-free connectivity check. Only the two official XASS bot endpoints."""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import ssl
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HOSTS = {"telegram": "api.telegram.org", "discord": "discord.com"}


def probe(service):
    host = HOSTS[service]
    stage = "dns"
    started = time.monotonic()
    report = {"service": service}
    try:
        # Keep the actual route, address, resolver and any proxy settings private.
        rows = socket.getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
        public = [(af, addr) for af, _, _, _, addr in rows if ipaddress.ip_address(addr[0]).is_global]
        report.update(ipv4=any(af == socket.AF_INET for af, _ in public))
        if not public:
            return dict(report, stage=stage, reason="no_public_result")
        context = ssl.create_default_context()
        attempts = []
        for family in (socket.AF_INET,):
            address = next((addr for af, addr in public if family == af), None)
            if not address:
                continue
            stage = "tcp"
            attempt = {"v": 4 if family == socket.AF_INET else 6}
            attempts.append(attempt)
            try:
                with socket.socket(family, socket.SOCK_STREAM) as raw:
                    raw.settimeout(7.0)
                    raw.connect(address)
                    stage = "tls"
                    with context.wrap_socket(raw, server_hostname=host) as channel:
                        stage = "https"
                        channel.sendall(f"HEAD / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode("ascii"))
                        first_line = channel.recv(128).split()
                        if (len(first_line) >= 2 and first_line[0].startswith(b"HTTP/")
                                and first_line[1].isdigit() and len(first_line[1]) == 3):
                            attempt.update(status=int(first_line[1]))
                        else:
                            attempt.update(reason="no_response")
            except OSError as exc:
                attempt.update(stage=stage, reason=type(exc).__name__)
                if isinstance(exc, ssl.SSLCertVerificationError):
                    attempt.update(certificate_code=exc.verify_code)
                elif isinstance(exc.errno, int):
                    attempt.update(errno=exc.errno)
        report["attempts"] = attempts
    except OSError as exc:
        report.update(stage=stage, reason=type(exc).__name__)
    report["ms"] = round((time.monotonic() - started) * 1000)
    return report


def main():
    if (sys.argv[1:] != ["check"] or os.name != "posix" or os.geteuid() == 0
            or not os.statvfs("/").f_flag & os.ST_RDONLY or any(
                k in os.environ for k in ("BOT_TOKEN", "DISCORD_BOT_TOKEN", "XASS_SEALED_SHA256"))):
        raise SystemExit("Require nonroot diagnostic without credentials")
    with ThreadPoolExecutor(max_workers=2) as pool:
        for report in pool.map(probe, HOSTS):
            print(json.dumps(report, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
