import base64
import hashlib
import unittest
from types import SimpleNamespace

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Header, HTTPException

from app.continuity_api import Create, IDLE_SECONDS, JOIN_SECONDS, Join, Relay, Ticket, build_pc_router, build_router


def public():
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    data = key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


async def owner(x_owner: int = Header(default=0)):
    if not x_owner:
        raise HTTPException(403, "closed")
    return SimpleNamespace(user_id=x_owner)


class ContinuityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(build_router(owner))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                        base_url="https://test.local/api/mini/link/")

    async def asyncTearDown(self):
        await self.client.aclose()

    async def send(self, path, status=200, account=12, **params):
        response = await self.client.post(path, headers={"x-owner": str(account)}, json=params)
        self.assertEqual(response.status_code, status, response.text[:40])
        if status == 200:
            self.assertIn("no-store", response.headers["cache-control"])
            body = response.json()
            self.assertIs(body.pop("ok"), True)
            return body
        return response.json()

    async def connect(self):
        a = await self.send("create", key=public())
        a.pop("ttl")
        b = await self.send("join", key=public(), room=a["room"])
        b.pop("key")
        return a, b

    async def test_only_one_other_device_same_owner_and_no_ticket_leak(self):
        private = public()
        await self.send("create", 403, 0, key=private)
        await self.send("create", 422, key="x"*87)
        a = await self.send("create", key=private)
        a.pop("ttl")
        room = a["room"]
        await self.send("join", 410, room=room, key=private)
        await self.send("join", 410, 13, room=room, key=public())
        self.assertIsNone((await self.send("exchange", **a, cursor=0))["key"])
        b = await self.send("join", room=room, key=public())
        self.assertEqual(b.pop("key"), private)
        await self.send("join", 410, room=room, key=public())
        await self.send("leave", 410, 13, **a)
        await self.send("exchange", 410, cursor=0, room=room, ticket="x"*43)
        result = await self.send("exchange", 422, cursor=-1, **b)
        self.assertNotIn(b["ticket"], str(result))
        await self.send("leave", **b)
        await self.send("exchange", 410, cursor=0, **a)

    async def test_private_rendezvous_is_not_a_reusable_join_code(self):
        hint = "u"*43
        key = public()
        await self.send("rendezvous", 422, key=key, hint="bad")
        a = await self.send("rendezvous", key=key, hint=hint)
        self.assertNotIn("key", a)
        self.assertNotIn("hint", a)
        await self.send("join", 410, room=a["room"], key=public())
        await self.send("rendezvous", 409, key=key, hint=hint)
        other = await self.send("rendezvous", account=21, key=public(), hint=hint)
        self.assertNotEqual(other["room"], a["room"])
        second = await self.send("rendezvous", key=public(), hint=hint)
        self.assertEqual(second["room"], a["room"])
        self.assertEqual(second["key"], key)
        await self.send("rendezvous", 409, key=public(), hint=hint)
        await self.send("leave", room=a["room"], ticket=a["ticket"])
        fresh = await self.send("rendezvous", key=public(), hint=hint)
        self.assertNotEqual(fresh["room"], a["room"])

    async def test_retry_backpressure_and_ack(self):
        a, b = await self.connect()
        for i in [1, 1, 2, 3, 4, 5]:
            r = await self.send("exchange", **a, cursor=0, seq=i, box="x"*30)
            self.assertEqual(r["ack"], min(4, i))
        await self.send("exchange", 409, **a, cursor=0, seq=6, box="x"*30)
        await self.send("exchange", 409, **b, cursor=5)
        for _ in range(2):
            r = await self.send("exchange", **b, cursor=0)
            self.assertEqual([x["seq"] for x in r["packets"]], [1, 2, 3, 4])
        await self.send("exchange", **b, cursor=4)
        await self.send("exchange", 409, **b, cursor=3)
        self.assertEqual((await self.send("exchange", **a, cursor=0, seq=5, box="x"*30))["ack"], 5)
        self.assertEqual((await self.send("exchange", **b, cursor=4))["packets"][0]["seq"], 5)
        await self.send("exchange", 413, **a, cursor=0, seq=6, box="x"*100000)

    async def test_expiry_and_limits_independent_from_peer_polling(self):
        now = 0
        relay = Relay(lambda: now)
        first = relay.create(1, Create(key=public()))
        now += JOIN_SECONDS
        self.assertRaises(HTTPException, relay.join, 1, Join(room=first["room"], key=public()))
        self.assertFalse(relay.rooms)
        a = relay.create(2, Create(key=public()))
        relay.join(2, Join(room=a["room"], key=public()))
        t = Ticket(room=a["room"], ticket=a["ticket"])
        now += IDLE_SECONDS - 1
        relay.resolve(2, t)
        now += 1
        self.assertRaises(HTTPException, relay.resolve, 2, t)
        for _ in range(5):
            relay.create(2, Create(key=public()))
        self.assertRaises(HTTPException, relay.create, 2, Create(key=public()))
        relay.create(3, Create(key=public()))
        relay.cleanup.cancel()

    async def test_reject_cross_site_and_non_json(self):
        r = await self.client.post("create", headers={"x-owner": "12", "sec-fetch-site": "cross-site"},
                                   json={"key": public()})
        self.assertEqual(r.status_code, 403)
        r = await self.client.post("create", headers={"x-owner": "12"}, content=b"{}")
        self.assertEqual(r.status_code, 415)

    async def test_paired_pc_allowed_only_for_current_owners_active_pc_and_revoked_immediately(self):
        from app.db import Base, get_session
        from app.models import AgentCredential
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(AgentCredential.__table__.create)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def local():
            async with sessions() as session:
                yield session

        async with sessions() as db:
            devices = []
            for name, account, limited, kind in [
                ("mine", 12, False, "PC_AGENT"), ("other", 13, False, "PC_AGENT"),
                ("status", 12, True, "CUSTOM"), ("legacy", None, False, "PC_AGENT"),
            ]:
                devices.append(AgentCredential(source_name=name, source_type=kind, created_by_user_id=account,
                    status_only=limited, key_hint="fake", api_key_hash=hashlib.sha256(name.encode()).hexdigest()))
            db.add_all(devices)
            await db.commit()
        relay = Relay()
        app = FastAPI()
        app.dependency_overrides[get_session] = local
        app.include_router(build_pc_router(SimpleNamespace(owner_user_id=12), relay))
        app.include_router(build_router(owner, relay=relay))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test.local/") as c:
            data = (await c.post("/api/mini/link/create", json={"key": public()}, headers={"x-owner": "12"})).json()
            payload = {"room": data["room"], "key": public()}
            for key in ["unknown", "other", "status", "legacy", ""]:
                r = await c.post("/agent/link/join", headers={"X-API-Key": key}, json=payload)
                self.assertEqual(r.status_code, 401)
            user = {"X-API-Key": "mine"}
            r = await c.post("/agent/link/join", headers=user, json=payload)
            self.assertEqual(r.status_code, 200)
            async with sessions() as db:
                linked = await db.get(AgentCredential, devices[0].id)
                linked.is_active = False
                await db.commit()
            stale = dict(ticket=r.json()["ticket"], room=payload["room"], cursor=0)
            r = await c.post("/agent/link/exchange", headers=user, json=stale)
            self.assertEqual(r.status_code, 401)
