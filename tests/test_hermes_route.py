"""Isolated test of the NAS model route. Only synthetic keys, local streams and metadata."""
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from app.services.model_gateway import Gateway

ROOT = Path(__file__).resolve().parents[1]/"deploy/synology/hermes-chat"


def module(name):
    spec = importlib.util.spec_from_file_location(name,ROOT/(name+".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class HermeticRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.relay = module("relay")
        self.prepare = module("prepare")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    async def test_unavailable_socket_never_uses_loopback_or_tolerates_redirect(self):
        settings = SimpleNamespace(xass_hermes_chat_enabled=True, xass_hermes_chat_key="synthetic",
                                   xass_hermes_chat_socket=str(self.root/"chat.sock"),
                                   xass_ollama_enabled=False,xass_hermes_chat_port=8642)
        send = AsyncMock(side_effect=AssertionError("unexpected http fallback"))
        gateway = Gateway(settings,httpx.MockTransport(send))
        for existing in (False,True):
            if existing:
                (self.root/"chat.sock").write_bytes(b"not a socket")
            result = await gateway.describe("hermes")
            self.assertFalse(result["models"])
            self.assertIn("Прямое соединение отключено",result["note"])
        send.assert_not_awaited()

    async def test_loopback_bidirectional_path_then_no_retry_or_direct_after_failure(self):
        incoming = []
        async def route(reader,writer):
            incoming.append(await reader.readexactly(10))
            writer.write(b"RESULT")
            await writer.drain()
            writer.close()
        async with await asyncio.start_server(route,"127.0.0.1",0) as listener:
            port = listener.sockets[0].getsockname()[1]
            target = AsyncMock(side_effect=lambda: None)
            async def connect():
                await target()
                return await asyncio.open_connection("127.0.0.1",port)
            async with await asyncio.start_server(self.relay.handler(connect),"127.0.0.1",0) as relay:
                endpoint = relay.sockets[0].getsockname()[1]
                reader, writer = await asyncio.open_connection("127.0.0.1",endpoint)
                writer.write(b"TEST_BYTES")
                await writer.drain()
                self.assertEqual(await asyncio.wait_for(reader.read(),3),b"RESULT")
                writer.close()
                self.assertEqual(incoming,[b"TEST_BYTES"])
                target.assert_awaited_once()
                listener.close()
                await listener.wait_closed()
                reader, writer = await asyncio.open_connection("127.0.0.1",endpoint)
                self.assertEqual(await asyncio.wait_for(reader.read(),3),b"")
                writer.close()
                self.assertEqual(target.await_count,2)

    async def test_private_route_forwards_only_to_local_mihomo(self):
        with patch.object(self.relay.asyncio,"open_unix_connection",new_callable=AsyncMock,create=True) as connect:
            connect.side_effect=ConnectionRefusedError()
            with patch.object(self.relay.asyncio,"open_connection",new_callable=AsyncMock) as net:
                with self.assertRaises(ConnectionRefusedError):
                    await self.relay.private_connect()
                net.assert_not_awaited()
                connect.assert_awaited_once_with(str(Path("/run/chat-route/connect.sock")))

    def test_isolated_compose_splits_volumes_and_never_joins_the_live_bot(self):
        image = "test/hermes@sha256:" + "1"*64
        common = dict(image="local-runtime", network_mode="bridge",user="1026:100",read_only=True,
                      cap_drop=["ALL"])
        folders = lambda s: {v["target"] for v in s["volumes"]}
        web = dict(common,environment={"XASS_CODE":hashlib.sha256(b"test").hexdigest()},
                   volumes=[dict(source="/volume1/private/recovery",target="/srv/live")],ports=["127.0.0.1:18089:8080/tcp"])
        vpn = dict(common,command=["vpn-serve"],volumes=[dict(source="/volume1/private/vpn",target="/run/vpn",read_only=True)],
                   environment={"XASS_PACK_INDEX":"fixture","XASS_VPN_PROFILE_SHA256":"test"})
        (self.root/"XASS-original.zip").write_bytes(b"test")
        (self.root/"XASS-22-Original-Web-DSM.yaml").write_text(json.dumps({"services":{"web":web}}))
        worker = self.root/"XASS-23-Original-Telegram-DSM.yaml"
        worker.write_text(json.dumps({"services":{"vpn":vpn,"telegram":{"environment":{"BOT_TOKEN":"test-no-inheritance"}}}}))
        create = lambda: self.prepare.create(self.root,image,"/volume1/private/xass-hermes-chat")
        spec = create()["services"]
        self.assertEqual(set(spec),{"web","chat","chatvpn","channel"})
        self.assertEqual(spec["chat"]["network_mode"],"none")
        self.assertEqual(spec["channel"]["network_mode"],"service:chatvpn")
        self.assertEqual(spec["chatvpn"],vpn)
        self.assertNotIn("test-no-inheritance",json.dumps(spec))
        self.assertNotIn("BOT_TOKEN",json.dumps(spec))
        self.assertEqual(spec["web"]["ports"],web["ports"])
        self.assertEqual(folders(spec["chat"])&folders(spec["chatvpn"]),set())
        self.assertEqual(folders(spec["channel"]),{"/srv/relay.py","/run/chat-route"})
        for name in ("chat","chatvpn","channel"):
            self.assertNotIn("ports",spec[name])
            self.assertNotIn("/srv/live",folders(spec[name]))
        for attribute,value in (("privileged",True),("ports",["443:443"]),("network_mode","host")):
            worker.write_text(json.dumps({"services":{"vpn":{**vpn,attribute:value}}}))
            with self.assertRaises(ValueError):
                create()
