"""End-to-end HTTP contract for status-only agents, using in-memory ASGI and SQLite.

From the XASS root: python -B -m unittest discover -s status_agents/tests
"""

import secrets
import unittest
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings

MEMORY_DB = "sqlite+aiosqlite:///:memory:"
# Skip settings sources (.env and process credentials) while importing the app.
TEST_SETTINGS = Settings.model_construct(database_url=MEMORY_DB, owner_user_id=17)
with patch("app.config.get_settings", return_value=TEST_SETTINGS):
    from app import main
    from app.db import Base, get_session
    from app.models import AgentCommand, AgentCredential, AgentPairCode, HeartbeatSource

from app.services.agent_commands import enqueue_agent_command
from app.services.agent_lifecycle import AgentDetachedError, detach_agent
from app.services.agent_pairing import issue_pair_code


class StatusAgentContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine(MEMORY_DB)
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def isolated_session():
            async with self.sessions() as session:
                yield session

        self.enterContext(patch.dict(main.app.dependency_overrides, {get_session: isolated_session}))
        self.enterContext(patch.object(main, "settings", TEST_SETTINGS))
        self.enterContext(patch.object(main, "bot_client", None))
        for name in ("build_update_manifest", "build_installer_manifest", "sync_profile_now_playing_from_heartbeat",
                     "emit_notification", "archive_events_after", "deliver_agent_commands"):
            self.enterContext(patch.object(main, name, side_effect=AssertionError(f"Unexpected status-only call: {name}")))
        # ASGITransport sends requests directly to app without lifespan, sockets or a server.
        self.http = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=main.app), base_url="https://fixture.invalid", trust_env=False,
        ))

    async def check_agent(self, platform_tag, consented_metrics):
        owner = TEST_SETTINGS.owner_user_id
        name = f"fixture-{platform_tag}"
        async with self.sessions() as session:
            code = await issue_pair_code(session, actor_user_id=owner)

        for _ in range(2):
            probe = await self.http.head("/agent/pair/claim")
            self.assertEqual(probe.status_code, 204)
            self.assertEqual(probe.headers.get("X-XASS-Status-Only"), "1")
            self.assertEqual(probe.content, b"")
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(AgentPairCode.used_count)), 0)
            self.assertIsNone(await session.scalar(select(HeartbeatSource.id)))
            self.assertIsNone(await session.scalar(select(AgentCredential.id)))

        claim = {"pair_code": code.code, "source_name": name, "source_type": "CUSTOM", "status_only": True}
        paired = await self.http.post("/agent/pair/claim", json=claim)
        self.assertEqual(paired.status_code, 200)
        identity = paired.json()
        self.assertEqual(identity["source_type"], "CUSTOM")
        self.assertEqual(identity["source_name"], name)
        self.assertIs(identity["status_only"], True)
        headers = {"X-API-Key": identity["agent_api_key"]}
        repeated = await self.http.post("/agent/pair/claim", json=claim)
        self.assertEqual(repeated.status_code, 400)

        async with self.sessions() as session:
            credential = await session.scalar(select(AgentCredential).where(AgentCredential.source_name == name))
            self.assertEqual(credential.created_by_user_id, owner)
            self.assertIs(credential.status_only, True)
            queued = await enqueue_agent_command(session, source_name=name, command="ping", payload={}, actor_user_id=owner)
            command_id = queued.id

        pulse = {
            "source_name": name, "source_type": "CUSTOM", "tags": [platform_tag], "agent_distribution": "status-only",
        }
        legacy_pulse = {key: value for key, value in pulse.items() if key != "agent_distribution"}
        out_of_scope = await self.http.post("/agent/heartbeat", headers=headers, json=legacy_pulse)
        self.assertEqual(out_of_scope.status_code, 401)
        update_manifest = await self.http.get("/agent/update-manifest", headers=headers)
        self.assertEqual(update_manifest.status_code, 401)
        async with self.sessions() as session:
            self.assertEqual((await session.get(AgentCommand, command_id)).status, "pending")

        shared_key = secrets.token_urlsafe(32)
        legacy_settings = TEST_SETTINGS.model_copy(update={"agent_api_key": shared_key, "agent_api_key_enabled": True})
        with patch.object(main, "settings", legacy_settings):
            shared = await self.http.post("/agent/heartbeat", headers={"X-API-Key": shared_key}, json=legacy_pulse)
        self.assertEqual(shared.status_code, 403)

        anonymous = await self.http.post("/agent/heartbeat", json=pulse)
        self.assertEqual(anonymous.status_code, 401)
        unavailable = {"thermal_state": "fair"} if platform_tag == "android" else {"battery_temperature_c": 31.5}
        for invalid in ({"unsupported_metric": 1}, unavailable):
            rejected = await self.http.post("/agent/heartbeat", headers=headers, json={**pulse, "metrics": invalid})
            self.assertEqual(rejected.status_code, 422)

        # Opt in to sensors on the second pulse and remove that consent on the third.
        for metrics in (None, consented_metrics, None):
            payload = dict(pulse)
            if metrics is not None:
                payload["metrics"] = metrics
            result = await self.http.post("/agent/heartbeat", headers=headers, json=payload)
            self.assertEqual(result.status_code, 200)
            data = result.json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["source_name"], name)
            self.assertEqual(data["commands"], [])
            self.assertEqual(data["archive_events"], [])
            self.assertFalse(data["archive_enabled"])
            self.assertIsNone(data["update"])
            self.assertIsNone(data["installer_update"])
            async with self.sessions() as session:
                command = await session.get(AgentCommand, command_id)
                self.assertEqual(command.status, "pending")
                source = await session.scalar(select(HeartbeatSource).where(HeartbeatSource.source_name == name))
                self.assertTrue(source.is_online)
                self.assertEqual(source.last_payload["metrics"], metrics or {})
                self.assertEqual(source.last_payload["tags"], [platform_tag])
                source_id = source.id

        with patch.object(main, "ensure_agent_attached", new=AsyncMock(side_effect=AgentDetachedError())):
            gone = await self.http.post("/agent/heartbeat", headers=headers, json=pulse)
        self.assertEqual(gone.status_code, 410)

        async with self.sessions() as session:
            await detach_agent(session, source_name=name, source_id=source_id, actor_user_id=owner)
        revoked = await self.http.post("/agent/heartbeat", headers=headers, json=pulse)
        self.assertEqual(revoked.status_code, 401)
        async with self.sessions() as session:
            self.assertIsNone(await session.get(HeartbeatSource, source_id))
            self.assertEqual((await session.get(AgentCommand, command_id)).status, "cancelled")

    async def test_owner_can_revoke_before_first_heartbeat(self):
        name = "fixture-awaiting-heartbeat"
        owner = main.MiniAppUser(TEST_SETTINGS.owner_user_id, "Owner", "", "", True)
        async with self.sessions() as session:
            code = await issue_pair_code(session, actor_user_id=owner.user_id)
        paired = await self.http.post("/agent/pair/claim", json={
            "source_name": name, "source_type": "CUSTOM", "status_only": True, "pair_code": code.code,
        })
        self.assertEqual(paired.status_code, 200)
        headers = {"X-API-Key": paired.json()["agent_api_key"]}
        async with self.sessions() as session:
            source = await session.scalar(select(HeartbeatSource).where(HeartbeatSource.source_name == name))
            self.assertIsNotNone(source)
            self.assertFalse(source.is_online)
            self.assertEqual(source.last_payload.get("metrics", {}), {})
            source_id = source.id

        fake_init_data = "fixture-owner"
        def owner_auth(token, settings):
            return owner if token == fake_init_data else None

        with patch.object(main, "miniapp_authenticate", side_effect=owner_auth):
            removed = await self.http.request("DELETE", f"/api/mini/agents/{name}",
                headers={"X-Telegram-Init-Data": fake_init_data},
                json={"source_id": source_id, "confirm_name": name})
        self.assertEqual(removed.status_code, 200)
        self.assertTrue(removed.json()["detached"])
        first_heartbeat = await self.http.post("/agent/heartbeat", headers=headers, json={
            "source_name": name, "source_type": "CUSTOM", "tags": ["android"], "agent_distribution": "status-only",
        })
        self.assertEqual(first_heartbeat.status_code, 401)
        async with self.sessions() as session:
            self.assertIsNone(await session.get(HeartbeatSource, source_id))

    async def test_legacy_pair_claim_without_status_flag(self):
        async with self.sessions() as session:
            code = await issue_pair_code(session, actor_user_id=TEST_SETTINGS.owner_user_id)
        claim = {"pair_code": code.code, "source_name": "fixture-desktop", "source_type": "PC_AGENT"}
        response = await self.http.post("/agent/pair/claim", json=claim)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json().get("status_only"))
        async with self.sessions() as session:
            credential = await session.scalar(select(AgentCredential).where(AgentCredential.source_name == "fixture-desktop"))
            self.assertFalse(credential.status_only)

    async def test_dedicated_server_code_cannot_claim_desktop_or_accept_commands(self):
        async with self.sessions() as session:
            code=await issue_pair_code(session, actor_user_id=17, server_monitor=True)
        claim=dict(pair_code=code.code, source_name="linux-demo", source_type="SERVER_AGENT", status_only=True)
        route="/agent/pair/claim"
        self.assertEqual((await self.http.head(route)).headers["X-XASS-Server-Monitor"],"1")
        for invalid in (dict(status_only=False),dict(source_type="PC_AGENT",status_only=False),dict(source_type="CUSTOM")):
            self.assertEqual((await self.http.post(route,json={**claim,**invalid})).status_code,400)
        result=await self.http.post(route,json=claim)
        self.assertEqual(result.status_code,200)
        self.assertTrue(result.json()["status_only"])
        self.assertEqual((await self.http.post(route,json=claim)).status_code,400)
        auth={"X-API-Key":result.json()["agent_api_key"]}
        heartbeat=dict(source_name="another",source_type="SERVER_AGENT",tags=["linux-server"],
                       agent_distribution="status-only",metrics={"cpu_percent":56.3,"uptime_seconds":10})
        async def send(**patches):
            return await self.http.post("/agent/heartbeat",headers=auth,json={**heartbeat,**patches})
        self.assertEqual((await send(source_type="CUSTOM",tags=["linux"],metrics={})).status_code,403)
        self.assertEqual((await send(agent_distribution="source")).status_code,401)
        self.assertEqual((await send(metrics={"ram_used_percent":101})).status_code,422)
        self.assertEqual((await send(metrics={"token":"no"})).status_code,422)
        ok=await send(processes=[{"test":"data"}])
        self.assertEqual(ok.status_code,200)
        self.assertEqual(ok.json()["commands"],[])
        self.assertEqual(ok.json()["archive_events"],[])
        self.assertEqual(ok.json()["source_name"],"linux-demo")
        self.assertEqual((await self.http.get("/agent/update-manifest",headers=auth)).status_code,401)
        async with self.sessions() as session:
            row=await session.scalar(select(HeartbeatSource))
            self.assertEqual(row.last_payload["metrics"],heartbeat["metrics"])
            self.assertFalse(row.last_payload["processes"])
            regular=await issue_pair_code(session,actor_user_id=17)
            self.assertEqual((await self.http.post(route,json={**claim,"pair_code":regular.code})).status_code,400)
            cred=await session.scalar(select(AgentCredential))
            cred.is_active=False
            await session.commit()
        self.assertEqual((await send()).status_code,401)

    async def test_android_status(self):
        await self.check_agent("android", {"battery_percent": 67, "battery_temperature_c": 32.1})

    async def test_macos_status(self):
        await self.check_agent("macos", {"battery_percent": 84, "thermal_state": "nominal"})

    async def test_linux_status_only(self):
        await self.check_agent("linux", {"battery_percent": 65})
