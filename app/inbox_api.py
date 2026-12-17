"""Personal archive only. Never authorize a guest for the owner's dashboard."""
from __future__ import annotations

import asyncio
from pathlib import Path
import time
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.db import get_session
from app.inbox_models import InboxDelivery as Delivery, InboxMessage as Item, InboxPreferences as Prefs, InboxVersion as Version
from app.models import AppConfig, BusinessConnection
from app.services import inbox_delivery as delivery, inbox_ui as ui, miniapp, inbox_links
from app.services.app_config import is_chat_muted
from app.services.heartbeat import is_quiet_hours
from app.services.inbox_media import file_location
from app.services.personal_inbox import number, permitted, preferences, last_content
from app.services.worker_status import snapshot


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["cards", "digest", "sound", "silent", "mute", "pause", "enable",
                    "quiet_silent", "quiet_defer", "restore"]


class DialogSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(min_length=1, max_length=100)
    before: int = Field(default=0, ge=0, lt=2**53)
    deleted: bool = False


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["test", "binding", "replay"]
    version: int = Field(default=0, ge=0, lt=2**53)


def denied():
    return HTTPException(403, "Этот архив недоступен. Проверьте доступ в личном чате с ботом.")


def require_history(prefs):
    if not prefs or prefs.erasure_requested_at or not prefs.enabled:
        raise denied()


def active(user):
    return select(BusinessConnection.id).filter_by(user_id=user, user_chat_id=user, is_enabled=True).limit(1)


def status_of(task):
    if not task or not task.requested_at:
        return None
    age = int(time.time()) - task.requested_at
    state = task.state
    if age > delivery.TTL:
        if state == "queued":
            state = "expired"
        elif state == "sending":
            state = "unknown"
    return dict(kind=task.kind, at=task.requested_at, state=state,
                cooldown=max(0, delivery.COOLDOWN - age))


def build_router(settings, require_owner, proof):
    router = APIRouter(prefix="/api/mini/inbox")
    owner = lambda: settings.owner_user_id

    async def identify(request: Request, response: Response, session=Depends(get_session),
                       x_telegram_init_data: str | None = Header(default=None)):
        response.headers["Cache-Control"] = "private, no-store"
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise denied()
        if request.method == "POST" and request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "Ожидается JSON")
        if x_telegram_init_data:
            bot = settings.telegram_mini_bot_id
            pairs = (miniapp.verify_signed_init_data(x_telegram_init_data, bot) if bot
                     else miniapp.verify_init_data(x_telegram_init_data, settings.bot_token))
            data = (miniapp.parse_user(pairs) if pairs else None) or {}
            uid = number(data.get("id"))
            if not uid or data.get("is_bot"):
                raise HTTPException(401, "Откройте XASS заново из личного чата с ботом")
        else:
            person = await require_owner(request, None)
            uid = person.user_id
            request.state.inbox_passkey = person
        if not await permitted(session, uid, settings, view=True):
            raise denied()
        return uid

    async def approve(request, session, purpose, payload):
        person = getattr(request.state, "inbox_passkey", None)
        if person:
            await proof(session=session, user=person, telegram_init_data="",
                        action_proof=request.headers.get("x-xass-action-proof", ""),
                        purpose=purpose, binding=payload.model_dump(exclude_unset=True))

    @router.get("/status")
    async def status(user=Depends(identify), session=Depends(get_session)):
        prefs = await session.get(Prefs, user) or Prefs(account_id=user, enabled=user == owner(),
            digests=True, notice_mode='auto', notice_format='auto', erasure_requested_at=0,
            read_id=0, offered_id=0, notice_retry_at=0)
        cfg = await session.get(AppConfig, 1)
        task = await session.get(Delivery, user)
        connected = bool(await session.scalar(active(user)))
        quiet = bool(cfg and is_quiet_hours(cfg, settings))
        deliver_quiet = bool(task and task.silent_in_quiet)
        worker = snapshot(settings.telegram_worker_status) if settings.telegram_worker_status else {}
        enabled = prefs.enabled and not prefs.erasure_requested_at
        result = dict(ok=True, owner=user == owner(), connected=connected, enabled=bool(enabled),
                      revoked=bool(prefs.erasure_requested_at), digests=prefs.digests,
                      cards=ui.live_cards(prefs, owner()), sound=ui.sound_enabled(prefs, owner()),
                      quiet=quiet, quiet_silent=deliver_quiet, request=status_of(task),
                      mode=cfg.save_mode if cfg else "", worker=worker.get("status", "unknown"),
                      lag=worker.get("last_ok_seconds"), events={}, last=None)
        if enabled:
            for event in ("create", "edit", "delete"):
                row = (await session.execute(ui.scoped(user, owner()).where(
                    Version.kind == event, Version.event_key.like("tg:%")
                ).order_by(Version.id.desc()).limit(1))).first()
                if not row:
                    continue
                version, item = row
                result["events"][event] = version.at
                if event == "delete":
                    can_replay = bool(await delivery.active_deletion(session, user, owner(), version.id))
                    category, reason = ui.deletion_status(version, prefs, quiet and not deliver_quiet)
                    if not can_replay and not version.notice_state:
                        category, reason = "disconnected", "прежняя привязка отключена"
                    elif cfg and is_chat_muted(cfg, item.chat_id) and not version.notice_state:
                        category, reason = "chat_muted", "для этого диалога уведомления отключены"
                    source = await last_content(session, item)
                    result["last"] = dict(reason=reason, category=category, state=version.notice_state,
                                          content=ui.content_status(source), has_text=bool(source and source.body),
                                          version=version.id if can_replay else None)
        return result

    @router.post("/settings")
    async def configure(payload: Options, request: Request, user=Depends(identify), session=Depends(get_session)):
        await approve(request, session, "inbox:settings", payload)
        prefs = await preferences(session, user, settings)
        task = await session.get(Delivery, user)
        if prefs.erasure_requested_at:
            raise denied()
        action = payload.action
        if action == "enable":
            if not prefs.enabled:
                prefs.enabled_at = int(time.time())
                prefs.enabled = True
        elif action == "pause":
            prefs.enabled = False
            inbox_links.unlink(prefs)
        elif action == "mute":
            prefs.digests = False
        elif action in ("quiet_defer", "quiet_silent"):
            if not task:
                task = Delivery(account_id=user)
                session.add(task)
            task.silent_in_quiet = action == "quiet_silent"
        else:
            require_history(prefs)
            prefs.digests = True
            if action == "restore":
                prefs.notice_format, prefs.notice_mode = "cards", "sound"
            elif action in ("cards", "digest"):
                prefs.notice_format = action
            else:
                prefs.notice_mode = action
        if task and task.state == "queued" and action in ("pause", "mute", "digest"):
            task.state = "cancelled"
        await session.commit()
        return dict(ok=True)

    @router.post("/request")
    async def check(payload: Check, request: Request, user=Depends(identify), session=Depends(get_session)):
        await approve(request, session, "inbox:request", payload)
        prefs = await preferences(session, user, settings)
        if prefs.erasure_requested_at:
            raise denied()
        if payload.kind == "replay":
            require_history(prefs)
            if not payload.version or not await delivery.active_deletion(session, user, owner(), payload.version):
                raise HTTPException(404, "Карточка недоступна")
        elif payload.version:
            raise HTTPException(422, "Лишний номер версии")
        if not await delivery.enqueue(session, user, payload.kind, payload.version):
            raise HTTPException(429, "Подождите минуту между проверками")
        await session.commit()
        return dict(ok=True)

    async def dialog_page(session, user, before, deleted, search=""):
        require_history(await session.get(Prefs, user))
        q = ui.scoped(user, owner()).with_only_columns(
            Item.chat_id, func.max(Item.id).label("recent"), func.count(func.distinct(Item.id)).label("count"),
            maintain_column_froms=True)
        if deleted:
            q = q.where(Item.deleted.is_(True))
        q = q.group_by(Item.chat_id)
        if before:
            q = q.having(func.max(Item.id) < before)
        q = q.subquery()
        # Fold names in Python: the built-in SQLite lower() is ASCII only.
        # Read just one authorized label/handle per dialog, not the bodies.
        lookup = select(q, Item.label, Item.peer_username).join(Item, Item.id == q.c.recent).order_by(q.c.recent.desc())
        term = search.strip().casefold().lstrip("@")
        rows = []
        matches = await session.stream((lookup if term else lookup.limit(51)).execution_options(yield_per=100))
        try:
            async for r in matches:
                if term and term not in (r.label or "").casefold() and term not in (r.peer_username or "").casefold():
                    continue
                rows.append(r)
                if len(rows) == 51:
                    break
        finally:
            await matches.close()
        return dict(ok=True, next=rows[49].recent if len(rows) > 50 else 0,
                    items=[dict(id=r.chat_id, name=r.label or "Личный диалог", count=r._mapping["count"])
                           for r in rows[:50]])

    @router.get("/dialogs")
    async def dialogs(before: int = Query(0, ge=0, lt=2**53), deleted: bool = False,
                      user=Depends(identify), session=Depends(get_session)):
        return await dialog_page(session, user, before, deleted)

    @router.post("/dialogs/search")
    async def search_dialogs(payload: DialogSearch, user=Depends(identify), session=Depends(get_session)):
        # Search is read-only. Keep the query out of proxy URLs and access logs.
        return await dialog_page(session, user, payload.before, payload.deleted, payload.query)

    @router.get("/messages")
    async def messages(chat: int = Query(gt=0, lt=2**53), before: int = Query(0, ge=0, lt=2**53),
                       deleted: bool = False, user=Depends(identify), session=Depends(get_session)):
        require_history(await session.get(Prefs, user))
        q = ui.scoped(user, owner()).where(Item.chat_id == chat)
        if before:
            q = q.where(Item.id < before)
        if deleted:
            q = q.where(Item.deleted.is_(True))
        ids = list(await session.scalars(q.with_only_columns(Item.id, maintain_column_froms=True)
                                         .distinct().order_by(Item.id.desc()).limit(41)))
        if not ids:
            return dict(ok=True, next=0, items=[])
        ranked = q.where(Item.id.in_(ids[:40]), Version.kind != "delete").with_only_columns(
            Version.id, func.row_number().over(partition_by=Item.id,
                order_by=(Version.at.desc(), (Version.kind == "edit").desc(), Version.id.desc())).label("rank"),
            maintain_column_froms=True).subquery()
        # At most two versions per message; a long edit history cannot bloat one response.
        current = select(ranked.c.id).where(ranked.c.rank <= 2)
        data = {}
        for v, m in await session.execute(q.where(Item.id.in_(ids[:40]),
                (Version.id.in_(current)) | (Version.kind == "delete")).order_by(
                Item.id.desc(), Version.at.desc(), (Version.kind == "edit").desc(), Version.id.desc())):
            entry = data.setdefault(m.id, dict(outgoing=m.outgoing, at=m.sent_at or v.at,
                                               deleted=m.deleted, versions=[]))
            if v.kind != "delete":
                entry["versions"].append(dict(text=v.body, at=v.at, kind=v.kind, media=v.media_type,
                    file=v.id if v.file_status in ("saved", "legacy") and v.media_path else None))
        return dict(ok=True, next=ids[39] if len(ids) > 40 else 0, items=list(data.values()))

    @router.get("/media/{version}")
    async def media(version: int, user=Depends(identify), session=Depends(get_session)):
        require_history(await session.get(Prefs, user))
        if not number(version):
            raise HTTPException(404, "Файл недоступен")
        row = await session.scalar(ui.scoped(user, owner()).where(Version.id == version))
        if not row:
            raise HTTPException(404, "Файл недоступен")
        try:
            content = await asyncio.to_thread(file_location, Path(settings.media_root), row)
        except (ValueError, OSError, TypeError):
            raise HTTPException(404, "Файл недоступен") from None
        mime = {"photo":"image/jpeg", "voice":"audio/ogg", "video":"video/mp4",
                "video_note":"video/mp4"}.get(row.media_type, "application/octet-stream")
        return Response(content, media_type=mime, headers={"Cache-Control":"private, no-store",
            "Content-Disposition":"attachment", "X-Content-Type-Options":"nosniff",
            "Content-Security-Policy":"default-src 'none'; sandbox"})

    return router
