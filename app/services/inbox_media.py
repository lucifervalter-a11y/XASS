"""Bounded private file cache. A file failure never blocks the getUpdates cursor."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time

from sqlalchemy import select

from app.bot_api import TelegramApiError
from app.inbox_models import InboxMessage as Item, InboxPreferences as Prefs, InboxVersion as Version
from app.models import AppConfig
from app.services.inbox_ui import scoped
from app.services.legacy_recovery import media_path
from app.services.personal_inbox import MAX_FILE, permitted
from app.services.server_migration import _no_symlinks

RESERVE_BYTES = 512 * 1024 * 1024
EXPORTED_EXT = {"photo": ".jpg", "voice": ".ogg", "audio": ".audio", "video": ".mp4",
                "video_note": ".mp4", "animation": ".mp4", "sticker": ".sticker"}


def file_location(root: Path, version: Version):
    if not version.media_path or not version.file_status:
        raise ValueError("No saved file")
    root = root.absolute()
    _no_symlinks(root)
    if version.file_status == "legacy":
        name = media_path(version.media_path)
        index = root.parent / "recovery-index.json"
        _no_symlinks(index)
        if not index.is_file() or index.stat().st_size > 32*1024*1024:
            raise ValueError("No recovery index")
        expected = json.loads(index.read_bytes()).get("payload/" + name)
        if not expected or len(expected) != 2:
            raise ValueError("No file confirmation")
        path = root.joinpath(*name.split("/")[2:])
        size, checksum = expected
    else:
        name = version.media_path
        if version.file_status != "saved" or not re.fullmatch(r"inbox/[a-f0-9]{2}/[a-f0-9]{64}\.bin", name):
            raise ValueError("Invalid media path")
        path = root / name
        size, checksum = version.file_size, version.content_hash
    _no_symlinks(path)
    if not path.resolve().is_relative_to(root.resolve()) or type(size) is not int or not 1 <= size <= MAX_FILE:
        raise ValueError("File unavailable")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != size:
        raise ValueError("Incorrect file state")
    content = path.read_bytes()
    if len(content) != size or hashlib.sha256(content).hexdigest() != checksum:
        raise ValueError("Unverified file")
    return content


def save_cache(root, account, content):
    if not content or len(content) > MAX_FILE:
        raise ValueError("File outside size limits")
    root = root.absolute()
    checksum = hashlib.sha256(content).hexdigest()
    marker = hashlib.sha256(f"{account}:{checksum}".encode()).hexdigest()
    name = f"inbox/{marker[:2]}/{marker}.bin"
    final = root / name
    _no_symlinks(final)
    final.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _no_symlinks(final)
    if final.exists():
        info = final.lstat()
        if info.st_nlink != 1 or not stat.S_ISREG(info.st_mode) or info.st_size != len(content) or (
                hashlib.sha256(final.read_bytes()).hexdigest() != checksum):
            raise ValueError("Unexpected file")
    else:
        if shutil.disk_usage(root).free < RESERVE_BYTES + len(content):
            raise OSError("Media reserve reached")
        fd, tmp = tempfile.mkstemp(dir=final.parent, prefix=".xass-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, final)
        finally:
            Path(tmp).unlink(missing_ok=True)
    return name, checksum


async def collect_one(session, settings, client):
    now = int(time.time())
    config = await session.get(AppConfig, 1)
    if not config or config.save_mode != "SAVE_FULL":
        return False
    row = await session.scalar(select(Version).join(Item, Item.id == Version.item_id)
        .join(Prefs, Prefs.account_id == Version.account_id)
        .where(Version.file_status == "queued", Version.retry_at <= now, Prefs.enabled.is_(True),
               Item.restricted.is_(False), Item.account_id == Version.account_id)
        .order_by(Version.id).limit(1))
    if not row:
        return False
    user = row.account_id
    if not await permitted(session, user, settings) or not await session.scalar(
        scoped(user, settings.owner_user_id).where(Version.id == row.id)
    ):
        row.file_status = "remote"
        await session.commit()
        return True
    fid, version_id = row.file_id, row.id
    row.attempts += 1
    row.retry_at = now + min(3600, 15 * 2 ** min(8, row.attempts))
    await session.commit()
    try:
        info = await client.get_file(fid)
        path = info.get("file_path") if isinstance(info, dict) else None
        size = info.get("file_size") if isinstance(info, dict) else None
        if not isinstance(path, str) or not path or (size and (type(size) is not int or size > MAX_FILE)):
            raise ValueError("Invalid metadata")
        data, _ = await client.download_file_bytes(path, max_bytes=MAX_FILE, timeout=60)
        if not data or (size and len(data) != size):
            raise OSError("Truncated file")
        await session.refresh(row)
        allowed = await session.scalar(select(Prefs.enabled).where(Prefs.account_id == user))
        if (row.file_status != "queued" or not allowed or not await permitted(session, user, settings)
                or not await session.scalar(scoped(user, settings.owner_user_id).where(Version.id == version_id))):
            return True
        row.media_path, row.content_hash = await asyncio.to_thread(save_cache, Path(settings.media_root), user, data)
        row.file_status = "saved"
        row.file_size = len(data)
    except (OSError, ValueError, TelegramApiError, TimeoutError) as exc:
        wait = getattr(exc, "retry_after", 0) or 0
        row.retry_at = max(row.retry_at, now + wait)
        if row.attempts >= 5 or isinstance(exc, ValueError) or getattr(exc, "error_code", None) in (400, 403, 404):
            row.file_status = "remote"
        if wait:
            await session.commit()
            raise
    await session.commit()
    return True


async def deliver_media(session, prefs, settings, client, version_id):
    uid = prefs.account_id
    record = (await session.execute(scoped(uid, settings.owner_user_id).where(Version.id == version_id))).first()
    if not record:
        return False
    media = record[0]
    if media.file_id:
        try:
            await client.send_media_by_file_id(uid, media.file_id, media.media_type, private=True)
            return True
        except TelegramApiError as exc:
            # Do not retry an uncertain delivery or override a Telegram restriction.
            if (exc.error_code or exc.status_code) != 400 or not any(
                word in (exc.description or "").lower() for word in
                ("file reference", "file_id", "file identifier", "file not found", "file is unavailable")
            ):
                raise
    try:
        content = await asyncio.to_thread(file_location, Path(settings.media_root), media)
    except (ValueError, KeyError, TypeError, OSError):
        return False
    name = "XASS-" + str(version_id) + EXPORTED_EXT.get(media.media_type, ".bin")
    await client.send_private_document(uid, name, content)
    return True
