from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.config import Settings

# initData older than this many seconds is rejected.
MAX_AUTH_AGE_SEC = 24 * 60 * 60
# https://core.telegram.org/bots/webapps#validating-data-for-third-party-use
PRODUCTION_KEY = Ed25519PublicKey.from_public_bytes(bytes.fromhex(
    "e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d"))


def verify_signed_init_data(raw: str, bot_id: int) -> dict[str, str] | None:
    """Verify Telegram's production signature, independent of the Bot API token."""
    if not raw or len(raw) > 16384 or not raw.isascii() or bot_id <= 0:
        return None
    try:
        fields = parse_qsl(raw, keep_blank_values=True, strict_parsing=True,
                           errors="strict", max_num_fields=40)
        pairs = dict(fields)
        if len(pairs) != len(fields) or any(
            not re.fullmatch(r"[a-zA-Z0-9_]+", k) or "\n" in v or "\r" in v
            for k, v in fields
        ):
            return None
        stamp = pairs.get("auth_date", "")
        if not re.fullmatch(r"[0-9]{1,11}", stamp) or not -60 <= time.time() - int(stamp) <= MAX_AUTH_AGE_SEC:
            return None
        signature = pairs.pop("signature", "")
        pairs.pop("hash", None)
        if not re.fullmatch(r"[A-Za-z0-9_-]{86}(?:==)?", signature):
            return None
        check = f"{bot_id}:WebAppData\n" + "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        PRODUCTION_KEY.verify(base64.urlsafe_b64decode(signature.rstrip("=") + "=="), check.encode())
        return pairs
    except (InvalidSignature, ValueError):
        return None


@dataclass(slots=True)
class MiniAppUser:
    user_id: int
    first_name: str
    last_name: str
    username: str
    is_owner: bool


def _secret_key(bot_token: str) -> bytes:
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()


def verify_init_data(init_data: str, bot_token: str) -> dict[str, str] | None:
    """Validate a Telegram WebApp initData string.

    Returns the parsed key/value pairs when the HMAC signature matches and the
    payload is fresh, otherwise None.
    """
    raw = (init_data or "").strip()
    if not raw or not bot_token:
        return None

    pairs = dict(parse_qsl(raw, keep_blank_values=True))
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        return None

    data_check_string = "\n".join(
        f"{key}={pairs[key]}" for key in sorted(pairs.keys())
    )
    secret = _secret_key(bot_token)
    computed = hmac.new(secret, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed, received_hash):
        return None

    auth_date_raw = pairs.get("auth_date", "")
    if auth_date_raw.isdigit():
        age = time.time() - int(auth_date_raw)
        if age > MAX_AUTH_AGE_SEC:
            return None

    return pairs


def parse_user(pairs: dict[str, str]) -> dict[str, Any] | None:
    user_raw = pairs.get("user")
    if not user_raw:
        return None
    try:
        data = json.loads(user_raw)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def authenticate(init_data: str, settings: Settings) -> MiniAppUser | None:
    """Full Mini App authentication: verify signature, extract user, check authz."""
    bot_id = getattr(settings, "telegram_mini_bot_id", 0)
    pairs = verify_signed_init_data(init_data, bot_id) if bot_id else verify_init_data(init_data, settings.bot_token)
    if pairs is None:
        return None
    user = parse_user(pairs)
    if user is None or (bot_id and (type(user.get("id")) is not int or user.get("is_bot"))):
        return None
    try:
        user_id = int(user.get("id") or 0)
    except (TypeError, ValueError):
        user_id = 0
    if user_id <= 0:
        return None
    if user_id not in settings.all_authorized_user_ids:
        return None
    return MiniAppUser(
        user_id=user_id,
        first_name=str(user.get("first_name") or ""),
        last_name=str(user.get("last_name") or ""),
        username=str(user.get("username") or ""),
        is_owner=bool(settings.owner_user_id and user_id == settings.owner_user_id),
    )
