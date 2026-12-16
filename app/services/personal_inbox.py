"""Private Telegram Business journal. No automatic replay, raw payloads or group delivery."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
import time

from sqlalchemy import select, update

from app.bot_api import TelegramApiError
from app.enums import SaveMode
from app.inbox_models import InboxMessage as Item, InboxPreferences as Prefs, InboxVersion as Version
from app.models import BusinessConnection
from app.services.access_grants import get_business_connection, get_user_grant
from app.services.app_config import is_chat_muted
from app.services.message_logging import _extract_media_items

BUSINESS = ("business_message", "edited_business_message", "deleted_business_messages")
MAX_FILE = 20 * 1024 * 1024
RESTRICTED = ("has_protected_content", "is_paid_post", "paid_media", "is_view_once", "view_once",
              "self_destruct_type", "self_destruct_time", "self_destruct_timer", "ttl_seconds",
              "is_secret", "has_media_spoiler_locked", "is_paid_post_suggested")
MEDIA_KEYS = ("audio", "video", "photo", "voice", "animation", "sticker", "document", "video_note")


def number(value):
    return value if type(value) is int and 0 < value < 2**53 else None


def text(value, limit=4096):
    return value[:limit] if isinstance(value, str) else ""


def allowed_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 128 and value.isascii()
            and all(32 < ord(c) < 127 for c in value))


def protected(message):
    """Only material explicitly delivered for ordinary archival. No protected-media workaround."""
    if not isinstance(message, dict) or any(message.get(flag) for flag in RESTRICTED):
        return True
    for name in MEDIA_KEYS:
        part = message.get(name)
        if part is None:
            continue
        for media in part if isinstance(part, list) else [part]:
            if not isinstance(media, dict) or any(media.get(flag) for flag in RESTRICTED):
                return True
    return False


def label(chat):
    name = " ".join(text(chat.get(k), 64).strip() for k in ("first_name", "last_name")).strip()
    return (name or text(chat.get("title"), 128) or text(chat.get("username"), 64))[:128]


def unix(dt):
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()) if dt else 0


def version_media(message, full):
    if not full or protected(message):
        return {}
    media = next(iter(_extract_media_items(message)), None)
    if not media or not isinstance(media["file_id"], str) or not 1 <= len(media["file_id"]) <= 512:
        return {}
    size = number(media.get("file_size"))
    return dict(media_type=media["media_type"], file_id=media["file_id"], file_size=size,
                file_status="remote" if size and size > MAX_FILE else "queued")


async def permitted(session, account, settings, *, view=False):
    if not number(account):
        return False
    if settings.owner_user_id == account:
        return True
    grant = await get_user_grant(session, account)
    return bool(grant and grant.can_business and (not view or grant.can_view_deleted))


async def preferences(session, account, settings):
    row = await session.get(Prefs, account)
    if not row:
        # Owner approved the migration. Delegates must explicitly opt in via their own DM.
        row = Prefs(account_id=account, enabled=account == settings.owner_user_id)
        session.add(row)
        await session.flush()
    return row


@dataclass
class ArchiveResult:
    """Local to one update. No payloads or identifiers; merge only after commit."""
    saved: int = 0
    reasons: Counter[str] = field(default_factory=Counter)
    owner_saved: int = 0

    @classmethod
    def skipped(cls, reason: str) -> ArchiveResult:
        return cls(reasons=Counter({reason: 1}))

    @classmethod
    def unbound(cls, cause: str) -> ArchiveResult:
        return cls(reasons=Counter({"connection": 1, "connection_" + cause: 1}))


class Bindings:
    """Resolve archive ownership independently of a message sender, chat title or callback."""

    def __init__(self, client, settings):
        self.client, self.settings = client, settings
        self.checked = {}

    async def disable(self, session, existing):
        if not existing:
            return
        existing.is_enabled = False
        self.checked.pop(existing.connection_id, None)
        if existing.user_id != self.settings.owner_user_id:
            from app.services.inbox_links import unlink
            row = await session.get(Prefs, existing.user_id)
            if row:
                unlink(row)

    async def resolve(self, session, cid, *, force=False, historical=False):
        connection, _ = await self._resolve(session, cid, force=force, historical=historical)
        return connection

    async def _resolve(self, session, cid, *, force=False, historical=False):
        """Keep the rejection code local to this event. Never include a Telegram identifier."""
        if not allowed_id(cid):
            return None, "invalid_id"
        existing = await get_business_connection(session, cid)
        now = time.monotonic()
        if existing and existing.is_enabled and not force and now - self.checked.get(cid, -1e9) < 180:
            if existing.user_chat_id != existing.user_id:
                return None, "identity"
            return existing, None
        try:
            data = await self.client.get_business_connection(cid)
        except TelegramApiError as exc:
            if (exc.error_code or exc.status_code) in {400, 403, 404}:
                await self.disable(session, existing)
                return None, "rejected"
            # A temporary API outage must not cause us to acknowledge an unknown account.
            raise
        if not isinstance(data, dict) or not data:
            return None, "invalid_reply"
        user = data.get("user") or {}
        account = number(user.get("id")) if isinstance(user, dict) else None
        if (not account or user.get("is_bot") or data.get("id") != cid
                or number(data.get("user_chat_id")) != account or type(data.get("is_enabled")) is not bool
                or existing and existing.user_id != account):
            await self.disable(session, existing)
            return None, "identity"
        if historical and self.settings.owner_user_id != account:
            return None, "ungranted"
        if not await permitted(session, account, self.settings):
            await self.disable(session, existing)
            return None, "ungranted"
        if not existing:
            existing = BusinessConnection(connection_id=cid, user_id=account, user_chat_id=account,
                                          can_reply=False, is_enabled=data["is_enabled"])
            session.add(existing)
        existing.is_enabled = data["is_enabled"]
        if not existing.is_enabled:
            await self.disable(session, existing)
        existing.user_chat_id = account
        # This worker never sends messages as the business owner.
        existing.can_reply = False
        await session.flush()
        if existing.is_enabled:
            self.checked[cid] = now
        return existing, None if existing.is_enabled else "disabled"

    async def accept(self, session, event, config) -> ArchiveResult:
        kind = next((name for name in BUSINESS if name in event), None)
        entry = event.get(kind)
        if not isinstance(entry, dict):
            return ArchiveResult.skipped("invalid")
        chat = entry.get("chat")
        if not isinstance(chat, dict) or chat.get("type") != "private" or not number(chat.get("id")):
            return ArchiveResult.skipped("outside_private")
        if config.save_mode not in (SaveMode.SAVE_BASIC, SaveMode.SAVE_PRIVATE_ONLY, SaveMode.SAVE_FULL):
            return ArchiveResult.skipped("mode")
        cid = entry.get("business_connection_id")
        conn, cause = await self._resolve(session, cid)
        if not conn or not conn.is_enabled:
            return ArchiveResult.unbound(cause or "disabled")
        if not await permitted(session, conn.user_id, self.settings):
            return ArchiveResult.unbound("ungranted")
        # A shared private dialog may be reported once per Business connection.
        # Never build a second copy of the owner's conversation for the peer.
        if conn.user_id != self.settings.owner_user_id and chat["id"] == self.settings.owner_user_id:
            return ArchiveResult.skipped("outside_private")
        prefs = await preferences(session, conn.user_id, self.settings)
        if not prefs.enabled:
            return ArchiveResult.skipped("paused")
        is_delete = kind == "deleted_business_messages"
        stamp = number(entry.get("edit_date")) or number(entry.get("date"))
        if not is_delete and (not stamp or stamp < prefs.enabled_at):
            return ArchiveResult.skipped("before_enable")
        ids = entry.get("message_ids") if is_delete else [entry.get("message_id")]
        if not isinstance(ids, list):
            return ArchiveResult.skipped("invalid")
        valid = dict.fromkeys(n for n in ids if number(n))
        if not valid:
            return ArchiveResult.skipped("invalid")
        result = ArchiveResult()
        for mid in valid:
            if kind != "business_message" and conn.user_id == self.settings.owner_user_id:
                from app.services.inbox_legacy import load_predecessor
                await load_predecessor(session, conn, chat["id"], mid)
            reason = await record(
                session, account=conn.user_id, cid=cid, chat=chat, mid=mid,
                entry=entry, update_id=event["update_id"], stamp=stamp,
                kind="delete" if is_delete else "edit" if kind == "edited_business_message" else "create",
                full=config.save_mode == SaveMode.SAVE_FULL,
                notify=prefs.digests and not is_chat_muted(config, chat["id"]),
            )
            if reason:
                result.reasons[reason] += 1
            else:
                result.saved += 1
                if conn.user_id == self.settings.owner_user_id:
                    result.owner_saved += 1
        return result


async def record(session, *, account, cid, chat, mid, entry, update_id, stamp, kind, full, notify) -> str | None:
    keys = dict(account_id=account, connection_id=cid, chat_id=chat["id"], message_id=mid)
    item = await session.scalar(select(Item).filter_by(**keys))
    if item is None:
        item = Item(**keys, label=label(chat))
        session.add(item)
        await session.flush()
    if item.restricted:
        return "restricted"
    if protected(entry):
        # Restriction overrides any earlier summary of this item.
        item.restricted = True
        await session.execute(update(Version).where(Version.item_id == item.id).values(
            notify=False, body=None, file_id=None, file_status=None, media_path=None, content_hash=None))
        return "restricted"
    # Only use a Telegram username from the verified private chat, never
    # an arbitrary URL or a forwarded message's sender.
    handle = chat.get("username")
    if isinstance(handle, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{3,31}", handle):
        item.peer_username = handle
    if not item.label:
        item.label = label(chat)
    if kind == "delete":
        if item.deleted:
            return "duplicate"
        item.deleted = True
        media, body = {}, None
    else:
        body = text(entry.get("text")) or text(entry.get("caption")) or None
        media = version_media(entry, full)
        if not body and not media:
            return "no_content"
        item.sent_at = number(entry.get("date")) or item.sent_at
        sender = entry.get("from")
        if isinstance(sender, dict):
            item.outgoing = sender.get("id") == account
        if kind == "create":
            if await session.scalar(select(Version.id).filter_by(item_id=item.id, kind="create").limit(1)):
                return "duplicate"
        else:
            prev = await session.scalar(select(Version).where(
                Version.item_id == item.id, Version.kind != "delete", Version.at <= stamp,
            ).order_by(Version.at.desc(), Version.id.desc()).limit(1))
            if prev and prev.body == body and prev.file_id == media.get("file_id"):
                return "unchanged"
    event_key = "tg:" + str(update_id)
    if await session.scalar(select(Version.id).filter_by(item_id=item.id, event_key=event_key)):
        return "duplicate"
    session.add(Version(account_id=account, item_id=item.id, kind=kind, event_key=event_key,
                        at=stamp or int(time.time()), body=body, notify=notify and kind != "create", **media))
    await session.flush()
    return None


async def last_content(session, item, before=None):
    """Late creates repair a tombstone without resetting deletion or fabricating a read status."""
    query = select(Version).where(Version.item_id == item.id, Version.account_id == item.account_id,
                                  Version.kind != "delete")
    if before is not None:
        query = query.where((Version.at < before.at) | ((Version.at == before.at) &
                             ((Version.id < before.id) | (Version.kind == "create"))))
    return await session.scalar(query.order_by(
        Version.at.desc(), (Version.kind == "edit").desc(), Version.id.desc()).limit(1))
