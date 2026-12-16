"""Optional one-shot encrypted carry-over for an authorized, stopped-source migration.

This is NOT another poller. The operator must stop the NAS worker first and
explicitly choose a temporary collector. Only ordinary eligible Business
events are retained. The encrypted package contains no commands or bot token.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.services.personal_inbox import BUSINESS, allowed_id, number, protected
from app.services.server_migration import _no_symlinks

LABEL = b"XASS/Telegram/PrivateCatchup/v1"
LIMIT = 4 * 1024 * 1024
DIGEST = re.compile(r"[a-f0-9]{64}")


def check(ok):
    if not ok:
        raise ValueError("Invalid private recovery package")


def eligible(event):
    """Project onto a small allow-list. Exclude DMs, raw metadata and nested quoted content."""
    if not isinstance(event, dict) or type(event.get("update_id")) is not int or not 0 <= event["update_id"] < 2**53:
        return None
    kind = next((name for name in BUSINESS if name in event), None)
    if not kind or not isinstance(event[kind], dict):
        return None
    msg = event[kind]
    chat = msg.get("chat")
    cid = msg.get("business_connection_id")
    if (protected(msg) or not allowed_id(cid) or not isinstance(chat, dict)
            or not number(chat.get("id")) or chat.get("type") != "private"):
        return None
    clean = {"chat": {"id": chat["id"], "type": "private"}, "business_connection_id": cid}
    for key in ("first_name", "last_name", "username"):
        if isinstance(chat.get(key), str):
            clean["chat"][key] = chat[key][:64]
    if kind == "deleted_business_messages":
        ids = msg.get("message_ids")
        if not isinstance(ids, list) or not 0 < len(ids) <= 1000 or not all(number(mid) for mid in ids):
            return None
        clean["message_ids"] = list(dict.fromkeys(ids))
    else:
        if not number(msg.get("message_id")) or not number(msg.get("date")):
            return None
        for key in ("message_id", "date", "edit_date"):
            if number(msg.get(key)):
                clean[key] = msg[key]
        sender = msg.get("from")
        if isinstance(sender, dict) and number(sender.get("id")):
            clean["from"] = {"id": sender["id"]}
        for key in ("text", "caption"):
            if isinstance(msg.get(key), str):
                clean[key] = msg[key][:4096]
        from app.services.personal_inbox import version_media
        media = version_media(msg, True)
        if media:
            key = media["media_type"]
            brief = {"file_id": media["file_id"], "file_size": media["file_size"]}
            clean[key] = [brief] if key == "photo" else brief
        elif not (clean.get("text") or clean.get("caption")):
            return None
    return {"update_id": event["update_id"], kind: clean}


def keys(key, other, salt, token):
    peer = X25519PublicKey.from_public_bytes(other)
    shared = key.exchange(peer)
    # A NAS public key alone does not authenticate the collector. Mix in an
    # authorized shared secret to reject fabricated updates from other senders.
    auth = hmac.new(token.encode("ascii"), LABEL + salt, "sha256").digest()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=LABEL).derive(shared + auth)


def batch(events, recipient, token):
    check(0 < len(events) <= 100 and all(isinstance(e, dict) and eligible(e) == e for e in events))
    ids = [e["update_id"] for e in events]
    check(ids == sorted(set(ids)))
    data = json.dumps(events, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    check(len(data) <= LIMIT and token.encode("ascii") not in data)
    ephemeral = X25519PrivateKey.generate()
    tag = ephemeral.public_key().public_bytes_raw()
    salt, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
    return tag + salt + nonce + AESGCM(keys(ephemeral, recipient, salt, token)).encrypt(
        nonce, data, LABEL + tag + recipient)


def unpack(packet, expected, private, token):
    check(92 < len(packet) <= LIMIT + 92 and DIGEST.fullmatch(expected))
    check(hmac.compare_digest(hashlib.sha256(packet).hexdigest(), expected))
    tag, salt, nonce, body = packet[:32], packet[32:64], packet[64:76], packet[76:]
    own = private.public_key().public_bytes_raw()
    data = AESGCM(keys(private, tag, salt, token)).decrypt(nonce, body, LABEL + tag + own)
    events = json.loads(data)
    check(isinstance(events, list) and 0 < len(events) <= 100 and all(
        isinstance(e, dict) and eligible(e) == e for e in events))
    ids = [e["update_id"] for e in events]
    check(ids == sorted(set(ids)))
    return events


def store(directory: Path, packet: bytes):
    """Fsync encrypted bytes, publish and read back before authorizing any cursor advance."""
    _no_symlinks(directory)
    check(directory.is_dir() and 92 < len(packet) <= LIMIT + 92)
    digest = hashlib.sha256(packet).hexdigest()
    dest = directory / (digest + ".xass-events")
    _no_symlinks(dest)
    if not dest.exists():
        fd, path = tempfile.mkstemp(prefix=".carry-", dir=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(packet)
                stream.flush()
                os.fsync(stream.fileno())
            check(not dest.exists())
            Path(path).rename(dest)
            if os.name == "posix":
                handle = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(handle)
                finally:
                    os.close(handle)
        finally:
            Path(path).unlink(missing_ok=True)
    check(dest.is_file() and dest.stat().st_nlink == 1 and dest.stat().st_size == len(packet))
    check(hmac.compare_digest(dest.read_bytes(), packet))
    return digest


async def replay(handler, sessions, packet, digest, private, token):
    """Offline batches go through the same Business authorization checks at delivery time."""
    events = unpack(packet, digest, private, token)
    for event in events:
        async with sessions() as session:
            await handler.handle_update(session, event)
    return len(events)
