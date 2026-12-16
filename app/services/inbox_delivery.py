"""Short-lived, single-consumer requests from WebUI. No Bot API token on Web."""
from __future__ import annotations

import time

from sqlalchemy import select, update

from app.bot_api import TelegramApiError
from app.inbox_models import InboxDelivery as Delivery, InboxPreferences as Prefs, InboxVersion as Version
from app.models import AppConfig, BusinessConnection
from app.services import inbox_ui as ui
from app.services.heartbeat import is_quiet_hours
from app.services.inbox_cards import render
from app.services.personal_inbox import number, permitted

TTL = 90
COOLDOWN = 60


def confirmed(response, user):
    target = response.get("chat") if isinstance(response, dict) else None
    return bool(isinstance(target, dict) and target.get("type") == "private"
                and number(target.get("id")) == user and number(response.get("message_id")))


async def active_deletion(session, user, owner, version_id=None):
    """Never replay an imported, disabled, restricted or other user's message."""
    active = select(BusinessConnection.connection_id).filter_by(
        user_id=user, user_chat_id=user, is_enabled=True)
    from app.inbox_models import InboxMessage
    query = ui.scoped(user, owner).where(Version.kind == "delete", Version.event_key.like("tg:%"),
                                         InboxMessage.connection_id.in_(active))
    if version_id is not None:
        query = query.where(Version.id == version_id)
    return (await session.execute(query.order_by(Version.id.desc()).limit(1))).first()


async def enqueue(session, user, kind, version_id=0):
    """Atomic rate limit, including two simultaneous web views."""
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    now = int(time.time())
    values = dict(requested_at=now, kind=kind, version_id=version_id, state="queued")
    stmt = insert(Delivery).values(account_id=user, **values).on_conflict_do_update(
        index_elements=[Delivery.account_id], set_=values,
        where=(Delivery.requested_at <= now - COOLDOWN) & (
            ~Delivery.state.in_(("queued", "sending")) | (Delivery.requested_at < now - TTL)))
    return (await session.execute(stmt)).rowcount == 1


async def process_one(worker):
    if worker.syncing or worker.backoff_until > time.monotonic() or worker._stop.is_set():
        return False
    async with worker.sessions() as session:
        candidate = (await session.execute(select(Delivery.account_id, Delivery.requested_at)
            .where(Delivery.state == "queued").order_by(Delivery.requested_at).limit(1))).first()
    if not candidate:
        return False
    user, stamp = candidate
    match = (Delivery.account_id == user, Delivery.requested_at == stamp)
    async with worker._delivery:
        await worker._pace(user)
        if worker._stop.is_set() or worker.backoff_until > time.monotonic():
            return False
        async with worker.sessions() as session:
            claim = await session.execute(update(Delivery).where(*match, Delivery.state == "queued")
                                          .values(state="sending"))
            await session.commit()
            if claim.rowcount != 1:
                return False
        # Commit before the network side effect. A lost ACK is not permission
        # for the next process to try again.
        state = "unknown"
        try:
            state = await _perform(worker, user, stamp)
        except TelegramApiError as exc:
            worker.backoff(exc)
            if exc.error_code in (400, 401, 403):
                state = "refused"
            elif exc.retry_after:
                state = "limited"
        finally:
            async with worker.sessions() as session:
                await session.execute(update(Delivery).where(*match, Delivery.state == "sending")
                                      .values(state=state))
                await session.commit()
        return True


async def _perform(worker, user, stamp):
    if not 0 <= time.time() - stamp <= TTL:
        return "expired"
    async with worker.sessions() as session:
        task = await session.get(Delivery, user)
        prefs = await session.get(Prefs, user)
        if (not task or task.state != "sending" or task.requested_at != stamp
                or not prefs or prefs.erasure_requested_at
                or not await permitted(session, user, worker.settings, view=True)):
            return "cancelled"
        if task.kind == "binding":
            result = await worker.check_binding(session, user)
            await session.commit()
            return result
        if task.kind == "test":
            screen = ui.Screen("🗑 <b>Удалено</b> · Проверка XASS\n\n"
                               "<blockquote>Это пример карточки. Настоящие сообщения не использовались.</blockquote>",
                               [], web_view="inbox-settings")
        elif task.kind == "replay" and prefs.enabled and task.version_id:
            row = await active_deletion(session, user, worker.owner, task.version_id)
            if not row:
                return "cancelled"
            screen = await render(session, row[1], row[0], worker.settings, links=False)
            screen.body = "<i>По вашему запросу</i>\n" + screen.body
        else:
            return "cancelled"
        cfg = await session.get(AppConfig, 1)
        silent = (not cfg or is_quiet_hours(cfg, worker.settings)
                  or not ui.sound_enabled(prefs, worker.owner))
        await session.commit()
    response = await worker.send(user, screen, silent=silent)
    worker._next_card[user] = time.monotonic() + 1.05
    if not confirmed(response, user):
        return "unknown"
    return "silent" if silent else "sent"
