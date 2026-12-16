"""Isolated Mihomo worker. No subscription fetch, bot data, shell or host networking."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import stat
import subprocess
import sys
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.services.mihomo_profile import PORT, need, node, profile

LABEL = b"XASS/NAS/Mihomo/selected-node/v1"
KEY = "xass-vpn.private"
SEALED = "XASS-VPN-v1.sealed"
FOLDER = Path("/run/vpn")
BINARY = Path("/opt/vpn/mihomo")
DIGEST = "ca4825ba317d5c3bdc0822e64216c0f103fa58e4d80e1b2ee38f4e6f073526d4"


def regular(path: Path, limit: int, private=False):
    for item in (path, *path.parents):
        need(not item.is_symlink() and not (hasattr(item, "is_junction") and item.is_junction()))
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                           | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)), "rb") as f:
        info = os.fstat(f.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit)
        if os.name == "posix":
            need(info.st_uid == os.geteuid() and (not private or info.st_mode & 0o077 == 0))
        data = f.read(limit+1)
        need(len(data) == info.st_size)
        return data


def prepare_key(folder):
    need(folder.is_dir() and not folder.is_symlink())
    path = folder / KEY
    if not path.exists():
        need(all(p.name in ("@eaDir", "#recycle") for p in folder.iterdir()))
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
                info = os.fstat(stream.fileno())
                need(info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0)
            stream.write(X25519PrivateKey.generate().private_bytes_raw())
            stream.flush()
            os.fsync(stream.fileno())
    key = X25519PrivateKey.from_private_bytes(regular(path, 32, True))
    return key.public_key().public_bytes_raw().hex()


def derive(private, peer, salt):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=LABEL).derive(
        private.exchange(X25519PublicKey.from_public_bytes(peer)))


def seal(public_hex, selected):
    public = bytes.fromhex(public_hex)
    ephemeral = X25519PrivateKey.generate()
    tag = ephemeral.public_key().public_bytes_raw()
    salt, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
    blob = json.dumps(node(selected), separators=(",", ":"), sort_keys=True).encode()
    return tag + salt + nonce + AESGCM(derive(ephemeral, public, salt)).encrypt(
        nonce, blob, LABEL + tag + public)


def unseal(folder, digest):
    key = X25519PrivateKey.from_private_bytes(regular(folder / KEY, 32, True))
    packet = regular(folder / SEALED, 4096)
    need(len(packet) > 92 and secrets.compare_digest(hashlib.sha256(packet).hexdigest(), digest))
    tag, salt, nonce, blob = packet[:32], packet[32:64], packet[64:76], packet[76:]
    raw = AESGCM(derive(key, tag, salt)).decrypt(
        nonce, blob, LABEL + tag + key.public_key().public_bytes_raw())
    return node(json.loads(raw))


def active():
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1):
            return True
    except OSError:
        return False


def serve():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    need(os.statvfs(FOLDER).f_flag & os.ST_RDONLY and not active())
    with BINARY.open("rb") as f:
        need(hashlib.file_digest(f, "sha256").hexdigest() == DIGEST)
    mode = os.environ.get("XASS_MIHOMO_SCOPE", "integrations")
    need(mode in {"integrations", "discord-voice"})
    config = json.dumps(profile(unseal(FOLDER, os.environ["XASS_VPN_PROFILE_SHA256"]),
                                discord_voice=mode == "discord-voice"),
                        separators=(",", ":")).encode()
    work = Path("/tmp/mihomo")
    work.mkdir(mode=0o700, exist_ok=True)
    need(not work.is_symlink() and work.stat().st_uid == os.geteuid())
    args = [str(BINARY), "-d", str(work), "-f", "-"]
    options = dict(cwd=work, env={"HOME": str(work), "TMPDIR": "/tmp", "GOMEMLIMIT": "96MiB",
                                 "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt"},
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    need(subprocess.run(args+["-t"], input=config, timeout=15, **options).returncode == 0)
    child = subprocess.Popen(args, stdin=subprocess.PIPE, **options)
    stopped = False

    def stop(signum, frame):
        nonlocal stopped
        stopped = True
        if child.poll() is None:
            child.terminate()

    try:
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        child.stdin.write(config)
        child.stdin.close()
        del config
        for _ in range(120):
            if stopped:
                return
            need(child.poll() is None)
            if active():
                break
            time.sleep(.1)
        else:
            raise TimeoutError
        print('{"phase":"vpn_loopback_ready"}', flush=True)
        need(child.wait() == 0 and stopped)
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=4)


def main(action):
    try:
        os.umask(0o077)
        need(sys.platform == "linux" and os.geteuid() > 0 and os.statvfs("/").f_flag & os.ST_RDONLY)
        need(not any(Path(p).exists() for p in ("/var/run/docker.sock", "/srv/live", "/srv/recovery", "/run/xass")))
        need(not any(name in os.environ for name in ("BOT_TOKEN", "DISCORD_BOT_TOKEN", "XASS_SEALED_SHA256")))
        if action == "vpn-health":
            raise SystemExit(0 if active() else 1)
        need(FOLDER.stat().st_uid == os.geteuid())
        if action == "vpn-key":
            from deploy.synology.acceptance import isolated
            isolated()
            need(not os.statvfs(FOLDER).f_flag & os.ST_RDONLY)
            print(json.dumps({"vpn_public_x25519": prepare_key(FOLDER)}), flush=True)
        elif action == "vpn-serve":
            serve()
        else:
            raise ValueError
    except Exception:
        print('{"phase":"vpn_setup_error"}', flush=True)
        raise SystemExit(1) from None
