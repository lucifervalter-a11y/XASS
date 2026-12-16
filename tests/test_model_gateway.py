import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI, HTTPException

from app.config import Settings
from app.db import get_session
from app.model_api import build_router
from app.services.model_gateway import Gateway, ProviderError


class ModelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.settings = Settings(_env_file=None, xass_ollama_enabled=True, xass_hermes_chat_enabled=True,
                                 xass_hermes_chat_key="synthetic-key", xass_hermes_chat_port=8642,
                                 xass_ollama_port=11434)
        self.calls = []
        self.gateway = Gateway(self.settings, httpx.MockTransport(self.respond))
        self.auth = AsyncMock()
        self.app = FastAPI()
        self.app.dependency_overrides[get_session] = lambda: "synthetic"
        self.owner = lambda: SimpleNamespace(user_id=99)
        self.app.include_router(build_router(self.settings, self.owner, self.auth, gateway=self.gateway))
        self.api = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="https://test.local")
        self.prompt = dict(provider="ollama", model="gemma:1b", messages=[dict(role="user", content="Привет")])

    def respond(self, request):
        self.calls.append(request)
        if request.url.port == 11434:
            self.assertNotIn("Authorization", request.headers)
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "gemma:1b"}, {"name": "bad:cloud"},
                    {"name": "remote", "remote_model": "cloud"}, {"name": "https://foo"}]})
            self.assertEqual(request.url.path, "/api/chat")
            return httpx.Response(200, json={"message": {"content": "Локальный ответ"}})
        self.assertEqual(request.url.port, 8642)
        self.assertEqual(request.headers["Authorization"], "Bearer synthetic-key")
        if request.url.path == "/v1/toolsets":
            return httpx.Response(200, json={"platform":"api_server","data":[{"name":"terminal","enabled":False}]})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "hermes-agent"}]})
        self.assertEqual(request.url.path, "/v1/chat/completions")
        return httpx.Response(200, json={"choices": [{"message": {"content": "Hermes ответ"}}]})

    async def asyncTearDown(self):
        await self.api.aclose()

    async def test_disabled_means_no_calls_no_secret(self):
        self.settings.xass_ollama_enabled = self.settings.xass_hermes_chat_enabled = False
        r = await self.api.get("/api/mini/models")
        self.assertTrue(all(not p["enabled"] for p in r.json()["providers"]))
        self.assertNotIn("synthetic-key", r.text + repr(self.settings) + str(self.settings.model_dump()))
        self.assertEqual((await self.api.post("/api/mini/models/chat", json=self.prompt)).status_code, 503)
        self.assertFalse(self.calls)

    async def test_proof_bound_to_message_and_separate_transports(self):
        r = await self.api.get("/api/mini/models")
        self.assertEqual([x["models"] for x in r.json()["providers"]], [["gemma:1b"], ["hermes-agent"]])
        self.calls.clear()
        for provider, model, expected, port in [
                ("ollama", "gemma:1b", "Локальный ответ", 11434),
                ("hermes", "hermes-agent", "Hermes ответ", 8642)]:
            body = dict(self.prompt, provider=provider, model=model)
            result = await self.api.post("/api/mini/models/chat", json=body)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["content"], expected)
            self.assertIn("no-store", result.headers["cache-control"])
            binding = dict(body, messages=[dict(role="user", sha256=hashlib.sha256("Привет".encode()).hexdigest())])
            self.assertEqual(self.auth.await_args.kwargs["binding"], binding)
            self.assertTrue(all(c.url.host == "127.0.0.1" and c.url.port == port for c in self.calls))
            self.assertFalse(json.loads(self.calls[-1].content)["stream"])
            self.calls.clear()

    async def test_invalid_proof_input_cloud_and_redirect_rejected(self):
        for invalid in [{"url": "http://example.test"}, {"provider": "custom"},
                        {"messages": [{"role": "system", "content": "not allowed"}]}]:
            r = await self.api.post("/api/mini/models/chat", json={**self.prompt, **invalid})
            self.assertEqual(r.status_code, 422)
            self.assertNotIn("not allowed", r.text)
        self.auth.side_effect = HTTPException(428, "proof")
        self.assertEqual((await self.api.post("/api/mini/models/chat", json=self.prompt)).status_code, 428)
        self.assertFalse(self.calls)
        self.auth.side_effect = None
        r = await self.api.post("/api/mini/models/chat", json=dict(self.prompt, model="bad:cloud"))
        self.assertEqual(r.status_code, 409)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0].method, "GET")
        def redirect(request):
            self.assertEqual(request.url.host, "127.0.0.1")
            return httpx.Response(307, headers={"Location": "https://example.test"}, text="secret")
        self.gateway.transport = httpx.MockTransport(redirect)
        rows = (await self.api.get("/api/mini/models")).json()["providers"]
        self.assertTrue(all(not r["models"] and "secret" not in r["note"] for r in rows))

    async def test_changed_or_unknown_profile_cannot_receive_text(self):
        self.assertEqual(await self.gateway.models("hermes"), ["hermes-agent"])
        for case in ([], [None], [{"name":"web"}], [{"name":"memory","enabled":"false"}],
                     [{"name":"terminal","enabled":False},{"name":"file","enabled":True}]):
            self.calls.clear()
            def unavailable(request):
                self.calls.append(request)
                return httpx.Response(200, json={"platform":"api_server","data":case})
            self.gateway.transport = httpx.MockTransport(unavailable)
            body = dict(self.prompt,provider="hermes",model="hermes-agent")
            r = await self.api.post("/api/mini/models/chat", json=body)
            self.assertEqual(r.status_code, 503)
            self.assertNotIn("synthetic-key", r.text)
            self.assertEqual([(c.method,c.url.path,c.content) for c in self.calls], [("GET","/v1/toolsets",b"")])

    async def test_internal_secret_file_is_exclusive_reloadable_and_never_echoed(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/"gateway.key"
            self.settings.xass_hermes_chat_key_file = str(path)
            path.write_text("a"*64 + "\n", encoding="ascii")
            with self.assertRaises(ProviderError):
                self.gateway.config("hermes")  # two sources of truth
            self.settings.xass_hermes_chat_key = ""
            for value in ("a"*64, "b"*64):
                path.write_bytes(value.encode() + b"\n")
                self.assertEqual(self.gateway.config("hermes")[1]["Authorization"], "Bearer " + value)
            path.write_bytes(b"c"*70)
            row = await self.gateway.describe("hermes")
            self.assertFalse(row["models"])
            self.assertNotIn(str(path), str(row))
            self.assertNotIn("c"*70, str(row))
            self.assertFalse(self.calls)

    async def test_provider_lock_released_on_error(self):
        with self.assertRaises(ProviderError):
            async with self.gateway.slot(1):
                async with self.gateway.slot(1):
                    self.fail("duplicate request")
        self.assertFalse(self.gateway.inflight)
