"""Bounded audio ingestion and purpose-bound media tickets. No remote downloader."""
from __future__ import annotations

import base64
import asyncio
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import time
from weakref import WeakValueDictionary

from app.services.audio_inspection import FORMATS, display_title, inspect_audio, mutagen

from app.services.music_query import filename_artist_title
from app.services.pwa_auth import _session_generation, _session_secret

CHUNK_BYTES = 512 * 1024
MAX_ARCHIVE_UPLOAD_BYTES = 1024 * 1024 * 1024
_content_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()


def archive_upload_limit(settings) -> int:
    return min(MAX_ARCHIVE_UPLOAD_BYTES, max(1, int(getattr(settings, "music_max_archive_upload_bytes", 512 * 1024 * 1024))))


def content_lock(root: Path, sha256: str) -> asyncio.Lock:
    """Serialize SHA check + commit across imports in this single-worker server."""
    key = (str(root.resolve()), sha256)
    lock = _content_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _content_locks[key] = lock
    return lock


def filename(value: str) -> str:
    name = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()[:240]
    if not name or Path(name).suffix.lower() not in FORMATS:
        raise ValueError("Поддерживаются MP3, WAV, FLAC, OGG и M4A")
    return name


def track_path(root: Path, storage_name: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}\.(mp3|wav|flac|ogg|m4a)", storage_name):
        raise ValueError("Invalid music storage name")
    path = (root / storage_name).resolve()
    if path.parent != root.resolve():
        raise ValueError("Invalid music storage path")
    return path


def track_json(track) -> dict:
    payload = {key: getattr(track, key) for key in ("id", "title", "artist", "album", "duration", "favorite", "size", "mime", "filename")}
    if payload["title"] == Path(payload["filename"]).stem:
        payload["title"] = display_title(payload["filename"])
        # Untagged downloads keep "Artist - Title.mp3" in the title column.
        # The list shows the two names; the file and its tags stay as imported.
        split = filename_artist_title(payload["title"], payload["artist"])
        if split:
            payload["artist"], payload["title"] = split
    payload["artwork_path"] = f"/api/mini/music/tracks/{track.id}/artwork"
    return payload


def issue_ticket(settings, track_id: int, *, purpose="listen", binding="", ttl=3600, variant="") -> str:
    payload = {"id": track_id, "p": purpose, "b": binding, "exp": int(time.time()) + ttl,
               "gen": _session_generation(settings), "nonce": secrets.token_hex(8)}
    if variant:
        if purpose != "agent" or variant not in {"mp3", "flac"}:
            raise ValueError("Invalid media variant")
        payload["variant"] = variant
    encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    mac = hmac.new(_session_secret(settings), b"music-v1:" + encoded.encode(), hashlib.sha256).hexdigest()
    return encoded + "." + mac


def verify_ticket(settings, ticket: str, track_id: int, *, purposes=("listen", "download")) -> dict | None:
    try:
        if len(ticket) > 1024:
            return None
        encoded, signature = ticket.split(".")
        expected = hmac.new(_session_secret(settings), b"music-v1:" + encoded.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        if payload["id"] != track_id or payload["p"] not in purposes or payload["exp"] <= time.time():
            return None
        if payload["gen"] != _session_generation(settings):
            return None
        return payload
    except (ValueError, TypeError, KeyError, UnicodeError):
        return None
