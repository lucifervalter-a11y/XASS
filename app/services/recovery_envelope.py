"""Small, authenticated password envelope for a DPAPI-protected recovery secret."""
from __future__ import annotations

import json
from pathlib import Path
import re
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.services.server_backup import _derive
from app.services.server_migration import _no_symlinks

LABEL = b"XASS-recovery-password-v1\0"
SIDECAR = "XASS-data.recovery-key"


def unlock(path: Path, sha256: str, passphrase: str) -> str:
    _no_symlinks(path)
    if not path.is_file() or path.stat().st_size > 2048 or not re.fullmatch("[a-f0-9]{64}", sha256):
        raise ValueError("Invalid recovery input")
    envelope = json.loads(path.read_bytes())
    if envelope["version"] != 1 or envelope["archive"] != sha256:
        raise ValueError("Wrong recovery envelope")
    salt = bytes.fromhex(envelope["salt"])
    nonce = bytes.fromhex(envelope["nonce"])
    if len(salt) != 16 or len(nonce) != 12:
        raise ValueError("Invalid recovery envelope")
    key = _derive(passphrase, salt)
    return AESGCM(key).decrypt(nonce, bytes.fromhex(envelope["data"]), LABEL + bytes.fromhex(sha256)).decode("ascii")


def protect(path: Path, sha256: str, secret: str, passphrase: str) -> None:
    _no_symlinks(path)
    if not re.fullmatch("[a-f0-9]{64}", sha256) or len(passphrase) < 16 or len(secret) < 40:
        raise ValueError("Invalid recovery input")
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    encrypted = AESGCM(_derive(passphrase, salt)).encrypt(
        nonce, secret.encode("ascii"), LABEL + bytes.fromhex(sha256)
    )
    obj = {"version": 1, "archive": sha256, "salt": salt.hex(), "nonce": nonce.hex(), "data": encrypted.hex()}
    with path.open("xb") as file:
        file.write(json.dumps(obj, separators=(",", ":")).encode())
    if not secrets.compare_digest(unlock(path, sha256, passphrase), secret):
        raise ValueError("Failed to verify recovery envelope")
