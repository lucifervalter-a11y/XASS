"""Index verified legacy edits and deletions without relaying the snapshot as fresh updates."""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.inbox_models import InboxMessage as Item, InboxVersion as Version
from app.models import MessageLog, MessageRevision
from app.services.personal_inbox import allowed_id, number, protected, label, text, unix


def matches(row, cid):
    raw = row.raw_event
    if protected(raw) or row.business_connection_id not in (None, cid) or raw.get("business_connection_id") != cid:
        return False
    if not number(row.chat_id) or not number(row.telegram_message_id):
        return False
    chat = raw.get("chat")
    if not isinstance(chat, dict) or chat.get("type") != "private" or number(chat.get("id")) != row.chat_id:
        return False
    if raw.get("message_id") is not None:
        return number(raw.get("message_id")) == row.telegram_message_id
    mids = raw.get("message_ids")
    return bool(row.deleted and isinstance(mids, list) and row.telegram_message_id in [number(m) for m in mids])


def restore_versions(item, row):
    revisions = sorted(row.revisions, key=lambda x: (x.revision_index, x.id))
    result = []
    deleted_at = None
    for rev in revisions:
        kind = rev.event_type
        if kind == "delete":
            deleted_at = unix(rev.created_at)
        if kind not in {"create", "edit"}:
            continue
        result.append(Version(item_id=item.id, account_id=item.account_id, event_key="legacy:" + str(rev.id),
                              kind=kind, at=unix(rev.created_at) if kind != "create" else
                              item.sent_at or unix(rev.created_at), body=text(rev.text_content) or None,
                              notify=False))
    if not result and (row.text_content or row.media_assets):
        result.append(Version(item_id=item.id, account_id=item.account_id, event_key="legacy:body",
                              kind="create", at=item.sent_at or unix(row.created_at),
                              body=text(row.text_content) or None, notify=False))
    if result and row.media_assets:
        media = max(row.media_assets, key=lambda m: m.id)
        result[-1].file_id = text(media.file_id, 512) or None
        result[-1].media_type = text(media.media_type, 32)
        result[-1].file_size = media.file_size
        result[-1].file_status = "legacy" if media.local_path else "remote"
        # Never copy a path from raw Telegram data. Recheck the restoration index when serving.
        result[-1].media_path = media.local_path
    if row.deleted:
        result.append(Version(item_id=item.id, account_id=item.account_id, event_key="legacy:delete",
                              kind="delete", at=unix(row.deleted_at) or deleted_at or unix(row.updated_at),
                              notify=False))
    return result


async def index_legacy(session, bindings):
    """Only proven historical *owner* rows. Disabled IDs cannot archive new messages.

    Original rows stay immutable. Index only the changes; all other historical
    content remains on disk and can be joined lazily on an exact match.
    """
    raw_id = func.json_extract(MessageLog.raw_event, "$.business_connection_id")
    pending = (MessageLog.chat_type == "private", MessageLog.chat_id > 0,
               MessageLog.id.not_in(select(Item.legacy_id).where(Item.legacy_id.is_not(None))),
               or_(MessageLog.deleted.is_(True), MessageLog.id.in_(
                   select(MessageRevision.message_id).where(MessageRevision.event_type == "edit"))))
    candidates = list(await session.scalars(select(raw_id).where(*pending, raw_id.is_not(None)).distinct().limit(21)))
    if len(candidates) > 20:
        raise ValueError("unexpected legacy bindings")
    total = 0
    for cid in candidates:
        if not allowed_id(cid):
            continue
        conn = await bindings.resolve(session, cid, historical=True, force=True)
        if not conn or conn.user_id != bindings.settings.owner_user_id:
            continue
        await session.commit()
        last = 0
        while True:
            rows = list(await session.scalars(select(MessageLog).options(
                selectinload(MessageLog.revisions), selectinload(MessageLog.media_assets)
            ).where(*pending, raw_id == cid, MessageLog.id > last).order_by(MessageLog.id).limit(150)))
            if not rows:
                break
            for row in rows:
                last = row.id
                if matches(row, cid):
                    total += int(await index_one(session, conn, row))
            await session.commit()
    return total


async def index_one(session, conn, row):
    keys = dict(account_id=conn.user_id, connection_id=conn.connection_id,
                chat_id=row.chat_id, message_id=row.telegram_message_id)
    if await session.scalar(select(Item.id).filter_by(**keys)):
        return False
    item = Item(**keys, legacy_id=row.id, sent_at=unix(row.message_date),
                label=label(row.raw_event["chat"]) or text(row.chat_title, 128),
                outgoing=row.direction == "outgoing", deleted=row.deleted)
    session.add(item)
    await session.flush()
    session.add_all(restore_versions(item, row))
    return True


async def load_predecessor(session, conn, chat_id, message_id):
    """An edit may be the first event after recovery. Keep the old text only on exact provenance."""
    row = await session.scalar(select(MessageLog).options(
        selectinload(MessageLog.revisions), selectinload(MessageLog.media_assets)).where(
        MessageLog.chat_id == chat_id, MessageLog.telegram_message_id == message_id,
        MessageLog.chat_type == "private"))
    if row and matches(row, conn.connection_id):
        await index_one(session, conn, row)
