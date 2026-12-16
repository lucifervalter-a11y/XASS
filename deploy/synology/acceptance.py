"""One-shot unprivileged NAS checks. No shell, no writes, no secrets, no network."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import struct
import sys


class Rejected(ValueError):
    """Only these fixed error codes may be printed by a preflight."""


def require(ok, reason):
    if not ok:
        raise Rejected(reason)


def check_source(path, expected, length):
    state = path.lstat()
    require(stat.S_ISREG(state.st_mode) and state.st_nlink == 1, "bad_input")
    require(state.st_uid == os.geteuid(), "wrong_owner")
    require(state.st_size == length, "wrong_length")
    with path.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == expected, "checksum_error")


def show_owner(path):
    item = path.lstat()
    require(stat.S_ISREG(item.st_mode), "mount_is_not_file")
    require(item.st_uid > 0, "not_a_private_owner")
    print(json.dumps({"uid": item.st_uid, "gid": item.st_gid, "readable": os.access(path, os.R_OK)}), flush=True)


def network_report():
    """Inspect this process's kernel network namespace, without sending traffic.

    Some NAS kernels expose inactive tunnel devices or the host's sysfs view.
    Never trust sysfs alone and never log interface names or addresses.
    """
    import fcntl
    names = {name for _, name in socket.if_nameindex()}
    devices = {l.split(":", 1)[0].strip() for l in Path("/proc/self/net/dev").read_text().splitlines()[2:] if ":" in l}
    require("lo" in names and names == devices, "unknown_network_namespace")
    nonlocal_up = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as fd:
        for name in names:
            data = struct.pack("16s24x", name.encode("ascii"))
            # SIOCGIFFLAGS, read-only. Check both IFF_UP and IFF_LOOPBACK.
            flags = struct.unpack_from("H", fcntl.ioctl(fd, 0x8913, data), 16)[0]
            require(name != "lo" or flags & 8, "loopback_not_verified")
            nonlocal_up += int(name != "lo" and bool(flags & 1))
    ipv4 = [r.split() for r in Path("/proc/self/net/route").read_text().splitlines()[1:] if r.strip()]
    path6 = Path("/proc/self/net/ipv6_route")
    ipv6 = [r.split() for r in path6.read_text().splitlines() if r.strip()] if path6.exists() else []
    routes = sum(r[0] != "lo" for r in ipv4) + sum(r[-1] != "lo" for r in ipv6)
    return {"interfaces": len(names), "nonlocal_up": nonlocal_up, "external_routes": routes}


def isolated():
    require(sys.platform == "linux" and os.geteuid() > 0, "need_nonroot_linux")
    report = network_report()
    require(not report["nonlocal_up"] and not report["external_routes"], "network_not_isolated")
    require(os.statvfs("/").f_flag & os.ST_RDONLY, "need_readonly_fs")
    require(not any(key in os.environ for key in ("BOT_TOKEN", "DISCORD_BOT_TOKEN")), "no_credentials_expected")


def main():
    if sys.argv[1:] == ["inspect"] and sys.platform == "linux":
        print(json.dumps({"nonroot": os.geteuid() > 0,
                          "root_read_only": bool(os.statvfs("/").f_flag & os.ST_RDONLY),
                          "namespace": network_report(),
                          "input_read_only": bool(os.statvfs("/input/package").f_flag & os.ST_RDONLY),
                          "regular_file": stat.S_ISREG(Path("/input/package").lstat().st_mode)}), flush=True)
    isolated()
    if sys.argv[1:] == ["inspect"]:
        require(os.statvfs("/input/package").f_flag & os.ST_RDONLY, "writable_input")
        show_owner(Path("/input/package"))
        return
    if sys.argv[1:] == ["verify"]:
        from nas import main as launch
        for name in ("package", "backup", "song"):
            var = "XASS_" + name.upper()
            check_source(Path("/input") / name, os.environ[var + "_SHA256"], int(os.environ[var + "_BYTES"]))
            print(json.dumps({"sha256_ok": name}), flush=True)
        sys.argv[1:] = ["smoke"]
        launch()
        return
    raise Rejected("unsupported")


if __name__ == "__main__":
    try:
        # Only the read-only installation inside the image. Never import from user files.
        sys.path.insert(0, "/opt/xass")
        main()
    except Exception as exc:
        print(json.dumps({"ok": False, "reason": str(exc) if isinstance(exc, Rejected)
                          else type(exc).__name__}), flush=True)
        sys.exit(1)
