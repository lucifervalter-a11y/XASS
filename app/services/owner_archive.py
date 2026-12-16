"""Private view of the verified legacy snapshot and subsequent Telegram events.

Legacy rows are immutable and may refer to another Business account. Index only
their identities locally, never re-send or import them as new events.
"""
from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException, Response
from sqlalchemy import func, select, text

from app.inbox_models import InboxVersion as Version
from app.models import MediaAsset, MessageLog as Old, MessageRevision, PinnedConversation
from app.services.inbox_legacy import matches
from app.services.inbox_media import file_location
from app.services.inbox_ui import business_scope, scoped
from app.services.personal_inbox import unix

SPLIT = 1 << 44
MIME = {"photo":"image/jpeg", "video":"video/mp4", "voice":"audio/ogg",
        "audio":"audio/mpeg", "sticker":"image/webp", "video_note":"video/mp4", "animation":"video/mp4"}


def iso(value):
    return datetime.fromtimestamp(value or 0, timezone.utc).isoformat()



async def verified_index(session, owner):
    # The NAS image does not write to message_logs. Revalidate on a change of
    # binding, on new legacy rows or a process restart. No message bodies cached.
    ids = tuple(sorted(await session.scalars(business_scope(owner, owner))))
    if not ids:
        return "[]"
    key = (session.bind, owner, ids, await session.scalar(select(func.max(Old.id))))
    if key in _index:
        return _index[key]
    async with _index_lock:
        if key in _index:
            return _index[key]
        allowed = []
        rows = await session.stream(select(Old.id, Old.chat_id, Old.telegram_message_id,
            Old.business_connection_id, Old.raw_event).where(Old.chat_type == "private",
            Old.chat_id > 0, Old.id < SPLIT).execution_options(yield_per=250))
        try:
            async for row in rows:
                raw = row.raw_event
                cid = raw.get("business_connection_id") if isinstance(raw, dict) else None
                if (cid in ids and type(raw.get("message_id")) is int
                        and matches(row, cid)):
                    allowed.append(row.id)
        finally:
            await rows.close()
        _index.clear()
        _index[key] = json.dumps(allowed, separators=(",", ":"))
        return _index[key]


_index = {}
_index_lock = asyncio.Lock()

# Reconciliation is by account, connection, chat AND message. A restricted
# live event also hides the legacy copy. Keep a linked message's old cursor.
COMMON = """
WITH owned AS (
  SELECT connection_id FROM business_connections WHERE user_id=:me AND user_chat_id=:me
), sources AS (
  SELECT :me AS uid, connection_id FROM owned WHERE :scope IN (0,-1)
  UNION ALL
  SELECT p.account_id, b.connection_id FROM inbox_preferences p
    JOIN access_grants g ON g.user_id=p.account_id
    JOIN business_connections b ON b.user_id=p.account_id AND b.user_chat_id=p.account_id
  WHERE :scope!=0 AND (:scope=-1 OR :scope=p.account_id)
    AND p.account_id!=:me AND p.linked_to=:me AND p.enabled=1 AND p.erasure_requested_at=0
    AND b.is_enabled=1 AND g.is_active=1 AND g.can_business=1 AND g.can_view_deleted=1
), old_rows AS (
  SELECT m.id, m.chat_id, m.telegram_message_id mid, m.chat_title label,
         m.direction, m.text_content body, m.deleted, m.edited_at IS NOT NULL edited,
         CAST(strftime('%s', coalesce(m.message_date,m.created_at)) AS INTEGER) ts,
         CAST(strftime('%s', coalesce(m.deleted_at,m.edited_at,m.message_date,m.created_at)) AS INTEGER) changed_at,
         json_extract(m.raw_event,'$.business_connection_id') cid
  FROM message_logs m WHERE :scope IN (0,-1) AND m.id IN (SELECT value FROM json_each(:legacy))
   AND json_extract(m.raw_event,'$.business_connection_id') IN (SELECT connection_id FROM owned)
), live AS (
  SELECT i.*, (SELECT v.id FROM inbox_versions v WHERE v.item_id=i.id
    AND v.account_id=i.account_id AND v.kind!='delete'
    ORDER BY v.event_key LIKE 'tg:%' DESC, v.at DESC,v.id DESC LIMIT 1) last_id
  FROM inbox_messages i JOIN sources s ON s.uid=i.account_id AND s.connection_id=i.connection_id
  WHERE i.restricted=0 AND (i.account_id=:me OR i.chat_id!=:me)
), merged AS (
 SELECT m.id, m.chat_id, m.mid, m.label, m.direction, m.body, m.deleted, m.edited, m.ts,
        (SELECT count(*) FROM media_assets a WHERE a.message_id=m.id AND a.archive_allowed=1
           AND a.local_path IS NOT NULL) media, NULL live_id, NULL media_state, m.changed_at, :me account_id
 FROM old_rows m
 WHERE NOT EXISTS (SELECT 1 FROM inbox_messages i WHERE i.account_id=:me AND i.connection_id=m.cid
                    AND i.chat_id=m.chat_id AND i.message_id=m.mid)
 UNION ALL
 SELECT CASE WHEN i.account_id=:me THEN coalesce(i.legacy_id,:split+i.id) ELSE :split+i.id END,
        i.chat_id, i.message_id, i.label,
        CASE WHEN i.outgoing THEN 'outgoing' ELSE 'incoming' END,v.body,i.deleted,
        EXISTS(SELECT 1 FROM inbox_versions e WHERE e.account_id=i.account_id AND e.item_id=i.id AND e.kind='edit'),
        coalesce(i.sent_at, v.at, (SELECT max(e.at) FROM inbox_versions e WHERE e.item_id=i.id AND e.account_id=i.account_id)),
        CASE WHEN v.file_status IN ('saved','legacy') AND v.media_path IS NOT NULL THEN 1 ELSE 0 END,i.id,v.file_status,
        (SELECT max(ch.at) FROM inbox_versions ch WHERE ch.item_id=i.id AND ch.account_id=i.account_id AND ch.kind!='create'),
        i.account_id
 FROM live i LEFT JOIN inbox_versions v ON i.last_id=v.id AND v.account_id=i.account_id
 WHERE i.last_id IS NOT NULL OR i.deleted
)
"""


async def rows(session, owner, sql, **params):
    params.setdefault("scope", 0)
    params.update(me=owner, split=SPLIT, legacy=await verified_index(session, owner))
    return (await session.execute(text(COMMON + sql), params)).mappings().all()

async def summary(session, owner):
    totals, = await rows(session, owner, """
        SELECT count(*) messages, coalesce(sum(deleted),0) deleted, coalesce(sum(media),0) media
        FROM merged""")
    return dict(totals, mode="synology", targets=await session.scalar(text(
        "SELECT count(*) FROM agent_archive_targets WHERE enabled=1")))


async def conversations(session, owner):
    results = await rows(session, owner, """
        SELECT * FROM (SELECT m.*, row_number() OVER w AS rn,
          count(*) OVER c AS amount, sum(deleted) OVER c AS removed,
          first_value(CASE WHEN deleted THEN substr(body,1,160) END) OVER
            (c ORDER BY deleted DESC,ts DESC,id DESC) AS last_deleted_text,
          first_value(CASE WHEN edited THEN substr(body,1,160) END) OVER
            (c ORDER BY edited DESC,ts DESC,id DESC) AS last_edited_text,
          sum(edited) OVER c AS changed, sum(media) OVER c AS attachments
        FROM merged m WINDOW c AS (PARTITION BY chat_id), w AS (c ORDER BY ts DESC,id DESC))
        WHERE rn=1 ORDER BY ts DESC,id DESC""")
    pins = set(await session.scalars(select(PinnedConversation.chat_id).where(
        PinnedConversation.pinned_by_user_id == owner)))
    chats = [dict(chat_id=r.chat_id, title=r.label or str(r.chat_id), chat_type="private",
        count=r.amount, deleted=r.removed, edited=r.changed, media=r.attachments,
        last_deleted_text=r.last_deleted_text, last_edited_text=r.last_edited_text,
        pinned=r.chat_id in pins, last_text=(r.body or "Медиа / сообщение без текста")[:160],
        last_date=iso(r.ts)) for r in results]
    chats.sort(key=lambda c: not c["pinned"])
    return {"ok": True, "chats": chats, "archive": {
        "messages": sum(c["count"] for c in chats), "deleted": sum(c["deleted"] for c in chats),
        "media": sum(c["media"] for c in chats), "mode": "synology", "targets": await session.scalar(
            text("SELECT count(*) FROM agent_archive_targets WHERE enabled=1"))}}


async def thread(session, owner, chat=None, *, limit=100, before=0, deleted_only=False,
                 edited_only=False, media_only=False, feed=False, scope=0):
    if scope:
        if not feed or chat is not None or not (deleted_only or edited_only) or media_only:
            raise HTTPException(403, "Доступны только изменения")
        from app.services.inbox_links import linked_ids
        allowed = set(await session.scalars(linked_ids(owner)))
        if scope != -1 and scope not in allowed:
            raise HTTPException(403, "Аккаунт не привязан или доступ отозван")
    count = max(1, min(200, limit))
    # A deletion of a very old message is still the newest archive event.
    # Locate the cursor only in this owner's merged records; no cross-user lookup.
    cursor = ("(:before<=0 OR (coalesce(changed_at,ts,0),id) < "
              "(SELECT coalesce(changed_at,ts,0),id FROM merged WHERE id=:before))"
              if feed else "(:before<=0 OR id<:before)")
    order = "coalesce(changed_at,ts,0) DESC, id DESC" if feed else "id DESC"
    results = await rows(session, owner, f"""
        SELECT * FROM merged WHERE (:chat IS NULL OR chat_id=:chat)
          AND {cursor} AND (:deleted=0 OR deleted=1)
          AND (:edited=0 OR edited=1) AND (:media=0 OR media>0)
        ORDER BY {order} LIMIT :n""", chat=chat, before=before, deleted=bool(deleted_only),
        edited=bool(edited_only), media=bool(media_only), n=count+1, scope=scope)
    page = results[:count]
    history, files = defaultdict(list), defaultdict(list)
    legacy_ids = [r.id for r in page if r.live_id is None]
    live_ids = {r.live_id:r.account_id for r in page if r.live_id is not None}
    for rev in await session.scalars(select(MessageRevision).where(
            MessageRevision.message_id.in_(legacy_ids)).order_by(MessageRevision.id)):
        history[None, rev.message_id].append(dict(event=rev.event_type, text=rev.text_content or "",
                                                  date=iso(unix(rev.created_at))))
    for media in await session.scalars(select(MediaAsset).where(
            MediaAsset.message_id.in_(legacy_ids), MediaAsset.archive_allowed.is_(True),
            MediaAsset.local_path.is_not(None))):
        files[None, media.message_id].append(dict(id=media.id, type=media.media_type,
            mime_type=MIME.get(media.media_type, "application/octet-stream"), size=media.file_size))
    for rev in await session.scalars(select(Version).where(Version.account_id.in_(set(live_ids.values())),
            Version.item_id.in_(live_ids.keys())).order_by(Version.event_key.like("tg:%"), Version.at, Version.id)):
        if rev.account_id != live_ids[rev.item_id]:
            continue
        key = (rev.item_id, None)
        history[key].append(dict(event=rev.kind, text=rev.body or "", date=iso(rev.at)))
        if rev.kind != "delete":
            files[key] = []
            if rev.account_id == owner and rev.media_path and rev.file_status in {"saved", "legacy"}:
                files[key].append(dict(id=SPLIT+rev.id, type=rev.media_type, size=rev.file_size,
                    mime_type=MIME.get(rev.media_type, "application/octet-stream")))
    messages = []
    for row in reversed(page):
        key = (row.live_id, None) if row.live_id is not None else (None, row.id)
        messages.append(dict(id=row.id, telegram_message_id=row.mid, chat_id=row.chat_id,
            chat_title=row.label or "", chat_type="private", from_username="", direction=row.direction,
            date=iso(row.ts), text=row.body or "", edited=bool(row.edited), deleted=bool(row.deleted),
            media_state=row.media_state if row.account_id == owner else None,
            linked_account=row.account_id if row.account_id != owner else None,
            changed_at=iso(row.changed_at or row.ts),
            deleted_at=next((v["date"] for v in history[key] if v["event"] == "delete"), None),
            media=files[key], revisions=history[key], forwarded_from="", reactions=[], media_group_id="", reply=None))
    return dict(ok=True, chat_id=chat, has_more=len(results)>count, messages=messages)


async def attachment(session, owner, asset_id, media_root):
    missing = HTTPException(404, "Вложение недоступно")
    if asset_id >= SPLIT:
        media = await session.scalar(scoped(owner, owner).where(Version.id == asset_id-SPLIT))
        if not media:
            raise missing
    else:
        asset = await session.get(MediaAsset, asset_id)
        if not asset or not asset.archive_allowed or not asset.local_path:
            raise missing
        if not await rows(session, owner, "SELECT id FROM merged WHERE id=:key AND live_id IS NULL",
                          key=asset.message_id):
            raise missing
        media = SimpleNamespace(media_path=asset.local_path, file_status="legacy", media_type=asset.media_type)
    try:
        data = await asyncio.to_thread(file_location, Path(media_root), media)
    except (ValueError, KeyError, TypeError, OSError):
        raise missing from None
    return Response(data, media_type=MIME.get(media.media_type, "application/octet-stream"),
                    headers={"X-Content-Type-Options": "nosniff", "Cache-Control":"private, no-store",
                             "Content-Security-Policy":"default-src 'none'; sandbox"})
