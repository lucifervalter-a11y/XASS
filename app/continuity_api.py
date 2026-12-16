"""Short-lived, owner-scoped XAIPS/1 rendezvous and opaque packet relay.

Single-process by design: a restart ends all links. No keys, addresses or
attachments are written to the database. A second worker needs sticky routing.
"""
import asyncio
import base64
import binascii
import hmac
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError


ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
MAX_PACKET = 96 * 1024
MAX_PENDING = 4
JOIN_SECONDS = 120
IDLE_SECONDS = 90
MAX_SECONDS = 3600


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Create(Payload):
    key: str = Field(pattern=r"^[A-Za-z0-9_-]{87}$")


class Join(Create):
    room: str = Field(pattern=r"^[2-9A-HJ-NP-Z]{10}$")


class Rendezvous(Create):
    hint: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class Ticket(Payload):
    room: str = Field(pattern=r"^[2-9A-HJ-NP-Z]{10}$")
    ticket: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class Exchange(Ticket):
    cursor: int = Field(ge=0, le=2**32-1)
    seq: int = Field(default=0, ge=0, le=2**32-1)
    box: str = Field(default="", max_length=MAX_PACKET)


async def read_json(request: Request, schema, limit: int):
    """Reject oversized requests and never reflect input in a validation error."""
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Ожидается JSON")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Откройте приложение напрямую")
    data = bytearray()
    try:
        async for part in request.stream():
            if len(data) + len(part) > limit:
                raise HTTPException(413, "Слишком большой пакет")
            data.extend(part)
    except ClientDisconnect:
        raise HTTPException(499, "Соединение закрыто устройством") from None
    try:
        return schema.model_validate_json(data)
    except (ValidationError, ValueError):
        raise HTTPException(422, "Проверьте данные запроса") from None


def private(data):
    return JSONResponse({"ok": True, **data}, headers={"Cache-Control": "private, no-store"})


def verify_key(key):
    try:
        raw = base64.urlsafe_b64decode(key + "=")
        if raw[0] != 4 or base64.urlsafe_b64encode(raw).decode().rstrip("=") != key:
            raise ValueError
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except (ValueError, binascii.Error):
        raise HTTPException(422, "Некорректный ключ устройства") from None


@dataclass
class Peer:
    key: str
    seen: float
    ticket: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    sent: int = 0
    read: int = 0
    pending: deque = field(default_factory=deque)


@dataclass
class Room:
    owner: int
    start: float
    peers: list[Peer]
    hint: str = ""

    def expired(self, now):
        if len(self.peers) == 1:
            return now - self.start >= JOIN_SECONDS
        return (now - self.start >= MAX_SECONDS or
                any(now - peer.seen >= IDLE_SECONDS for peer in self.peers))


def gone():
    return HTTPException(410, "Связь завершена или код устарел. Создайте новый код на первом устройстве.")


class Relay:
    """All mutations happen without awaits on the application's event loop."""

    def __init__(self, clock=time.monotonic):
        self.rooms = {}
        self.clock = clock
        self.cleanup = None

    def prune(self):
        now = self.clock()
        for code, room in list(self.rooms.items()):
            if room.expired(now):
                del self.rooms[code]
        return now

    def sweep(self):
        self.cleanup = None
        if self.rooms:
            self.prune()
            if self.rooms:
                self.cleanup = asyncio.get_running_loop().call_later(15, self.sweep)

    def create(self, owner, body):
        now = self.prune()
        if len(self.rooms) >= 48 or sum(r.owner == owner for r in self.rooms.values()) >= 5:
            raise HTTPException(429, "Завершите ненужные сеансы или подождите две минуты.")
        verify_key(body.key)
        while True:
            code = "".join(secrets.choice(ALPHABET) for _ in range(10))
            if code not in self.rooms:
                break
        first = Peer(body.key, now)
        self.rooms[code] = Room(owner, now, [first])
        if self.cleanup is None:
            self.sweep()
        return dict(room=code, ticket=first.ticket, ttl=JOIN_SECONDS)

    def rendezvous(self, owner, body):
        # A local user action on BOTH sides starts this path. The blinded
        # handle is not proof: peers authenticate the new transcript inside
        # the encrypted link. Never accept a short-code join to such a room.
        now = self.prune()
        verify_key(body.key)
        for code, room in self.rooms.items():
            if room.owner != owner or not hmac.compare_digest(room.hint, body.hint):
                continue
            if len(room.peers) != 1 or room.peers[0].key == body.key:
                raise HTTPException(409, "Сеанс уже открыт. Завершите его на обоих устройствах.")
            if now - room.peers[0].seen >= IDLE_SECONDS:
                raise gone()
            second = Peer(body.key, now)
            room.peers.append(second)
            return dict(room=code, ticket=second.ticket, key=room.peers[0].key)
        result = self.create(owner, body)
        self.rooms[result["room"]].hint = body.hint
        return result

    def join(self, owner, body):
        now = self.prune()
        room = self.rooms.get(body.room)
        if not room or room.hint or room.owner != owner or len(room.peers) != 1 or room.peers[0].key == body.key:
            raise gone()
        verify_key(body.key)
        if now - room.peers[0].seen >= IDLE_SECONDS:
            raise gone()
        second = Peer(body.key, now)
        room.peers.append(second)
        return dict(room=body.room, ticket=second.ticket, key=room.peers[0].key)

    def resolve(self, owner, body):
        now = self.prune()
        room = self.rooms.get(body.room)
        if room and room.owner == owner:
            for idx, peer in enumerate(room.peers):
                if hmac.compare_digest(peer.ticket, body.ticket):
                    peer.seen = now
                    return peer, room.peers[1-idx] if len(room.peers) == 2 else None
        raise gone()

    def leave(self, owner, body):
        self.resolve(owner, body)
        del self.rooms[body.room]
        return {"ok": True}

    def exchange(self, owner, body):
        peer, other = self.resolve(owner, body)
        if not other:
            if body.cursor or body.seq or body.box:
                raise HTTPException(409, "Второе устройство ещё не подключено")
            return dict(key=None, packets=[], ack=0)
        if not peer.read <= body.cursor <= other.sent:
            raise HTTPException(409, "Неверная позиция обмена")
        if bool(body.seq) != bool(body.box) or body.seq > peer.sent + 1:
            raise HTTPException(409, "Неверный номер пакета")
        if body.box and not re.fullmatch(r"[a-zA-Z0-9_-]{23,}", body.box):
            raise HTTPException(422, "Повреждённый пакет")
        peer.read = body.cursor
        while other.pending and other.pending[0]["seq"] <= body.cursor:
            other.pending.popleft()
        # Backpressure is indicated by an unchanged ack. Lost responses are
        # retried with the identical packet, never appended twice.
        if body.seq == peer.sent + 1 and len(peer.pending) < MAX_PENDING:
            peer.pending.append(dict(seq=body.seq, box=body.box))
            peer.sent = body.seq
        return dict(key=other.key, packets=list(other.pending), ack=peer.sent)


def build_router(require_owner, *, relay=None, prefix="/api/mini/link"):
    router = APIRouter(prefix=prefix)
    if relay is None:
        relay = Relay()

    @router.post("/create")
    async def create(request: Request, owner=Depends(require_owner)):
        return private(relay.create(owner.user_id, await read_json(request, Create, 512)))

    @router.post("/rendezvous")
    async def rendezvous(request: Request, owner=Depends(require_owner)):
        return private(relay.rendezvous(owner.user_id, await read_json(request, Rendezvous, 512)))

    @router.post("/join")
    async def join(request: Request, owner=Depends(require_owner)):
        return private(relay.join(owner.user_id, await read_json(request, Join, 512)))

    @router.post("/exchange")
    async def exchange(request: Request, owner=Depends(require_owner)):
        return private(relay.exchange(owner.user_id, await read_json(request, Exchange, MAX_PACKET + 512)))

    @router.post("/leave")
    async def leave(request: Request, owner=Depends(require_owner)):
        return private(relay.leave(owner.user_id, await read_json(request, Ticket, 512)))

    return router


def build_pc_router(settings, relay):
    """Only explicit per-PC credentials issued by this owner. No global
    fallback, status-only credentials, PWA session creation or profile data."""
    import hashlib
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.db import get_session
    from app.models import AgentCredential

    async def paired_pc(request: Request, session=Depends(get_session)):
        keys = request.headers.getlist("x-api-key")
        owner_id = settings.owner_user_id
        if not owner_id or len(keys) != 1 or not 1 <= len(keys[0]) <= 256:
            raise HTTPException(401, "Подключите компьютер к XASS")
        digest = hashlib.sha256(keys[0].encode("utf-8")).hexdigest()
        row = await session.scalar(select(AgentCredential.id).where(
            AgentCredential.api_key_hash == digest, AgentCredential.created_by_user_id == owner_id,
            AgentCredential.source_type == "PC_AGENT", AgentCredential.status_only.is_(False),
            AgentCredential.is_active.is_(True),
        ))
        if row is None:
            raise HTTPException(401, "Для обмена требуется привязка ПК владельцем")
        return SimpleNamespace(user_id=owner_id)

    return build_router(paired_pc, relay=relay, prefix="/agent/link")
