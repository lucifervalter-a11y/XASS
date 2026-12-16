"""One NAS-held X25519 key per worker. No token in image, Compose, host console or logs."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from app.services.server_migration import _no_symlinks

LABEL = b"XASS/NAS/Telegram/credentials/v1"
KEY = "xass-telegram.key"
SEALED = "XASS-Telegram-v1.sealed"


def require(ok):
    if not ok:
        raise ValueError("Invalid private configuration")


def get_key(directory: Path):
    path = directory / KEY
    _no_symlinks(path)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 32)
    if os.name == "posix":
        require(info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0)
    return X25519PrivateKey.from_private_bytes(path.read_bytes())


def setup_key(directory: Path):
    _no_symlinks(directory)
    require(directory.is_dir())
    if os.name == "posix":
        require(directory.stat().st_uid == os.geteuid() and os.geteuid() > 0)
    path = directory / KEY
    if not path.exists():
        require(all(p.name in {"@eaDir", "#recycle"} for p in directory.iterdir()))
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600), "wb") as stream:
            if os.name == "posix":
                # Synology may apply inherited ACL mode bits at creation.
                os.fchmod(stream.fileno(), 0o600)
                state = os.fstat(stream.fileno())
                require(state.st_uid == os.geteuid() and not state.st_mode & 0o077)
            stream.write(X25519PrivateKey.generate().private_bytes_raw())
            stream.flush()
            os.fsync(stream.fileno())
    return get_key(directory).public_key().public_bytes_raw().hex()


def derive(private, peer, salt):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=LABEL).derive(
        private.exchange(X25519PublicKey.from_public_bytes(peer)))


def validate(data):
    require(isinstance(data, dict) and set(data) == {"owner_id", "username", "token"})
    require(all(isinstance(v, str) for v in data.values()))
    require(re.fullmatch(r"[1-9]\d{0,19}", data["owner_id"], re.ASCII))
    require(re.fullmatch(r"[A-Za-z0-9_]{3,64}", data["username"]))
    require(re.fullmatch(r"[1-9][0-9]{4,19}:[A-Za-z0-9_-]{20,100}", data["token"]))
    return data


def seal(public_hex, data):
    recipient = bytes.fromhex(public_hex)
    ephemeral = X25519PrivateKey.generate()
    tag = ephemeral.public_key().public_bytes_raw()
    salt, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
    blob = json.dumps(validate(data), separators=(",", ":")).encode()
    return tag + salt + nonce + AESGCM(derive(ephemeral, recipient, salt)).encrypt(
        nonce, blob, LABEL + tag + recipient)


def unseal(directory: Path, expected_digest: str):
    private = get_key(directory)
    path = directory / SEALED
    _no_symlinks(path)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 92 < info.st_size <= 1024)
    if os.name == "posix":
        require(info.st_uid == os.geteuid())
    packet = path.read_bytes()
    require(secrets.compare_digest(hashlib.sha256(packet).hexdigest(), expected_digest))
    tag, salt, nonce, blob = packet[:32], packet[32:64], packet[64:76], packet[76:]
    raw = AESGCM(derive(private, tag, salt)).decrypt(
        nonce, blob, LABEL + tag + private.public_key().public_bytes_raw())
    return validate(json.loads(raw))
