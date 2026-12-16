"""Local-only transport tests: no Discord, credentials, or external UDP traffic."""
import asyncio
import socket
import unittest
from unittest.mock import patch, AsyncMock, Mock
from types import SimpleNamespace

from app.services.integration_route import Route, RouteError
from app.services.mihomo_profile import profile, ROUTE
from deploy import discord_voice_relay as voice


class RelayTests(unittest.IsolatedAsyncioTestCase):
    def test_isolated_profile_and_opt_in(self):
        node = dict(type="hysteria2",server="1.1.1.1",port=8080,password="only-test",sni="example.org")
        regular = profile(node)
        self.assertEqual(len(regular["listeners"]),1)
        self.assertFalse(regular["proxies"][0]["udp"])
        opts = profile(node,discord_voice=True)
        self.assertTrue(opts["proxies"][0]["udp"])
        self.assertEqual(opts["rules"][-1],"MATCH,REJECT")
        self.assertTrue(all(x["listen"]=="127.0.0.1" for x in opts["listeners"]))
        for text in ("DIRECT","telegram.org","openai.com"):
            self.assertNotIn(text,str(opts))
        env={"XASS_DISCORD_PROXY":ROUTE}
        self.assertFalse(Route.load("discord",env).supports_voice_udp())
        env["XASS_DISCORD_VOICE"]="mihomo-loopback"
        self.assertTrue(Route.load("discord",env).supports_voice_udp())
        for address in ("https://localhost:4555","socks5://127.0.0.1:6789",""):
            with self.assertRaises(RouteError):
                Route.load("discord",dict(env,XASS_DISCORD_PROXY=address))

    def test_no_direct_sockets(self):
        for addr,port in (("127.0.0.1",50000),("192.168.0.1",58000),("255.255.255.255",50001),
                          ("224.0.0.1",50000),("169.254.1.2",63555),("1.1.1.1",443),("1.1.1.1",99999),
                          ("example.com",55433),("1.1.1.1",False)):
            with self.assertRaises(voice.VoiceRouteError):
                voice.endpoint(addr,port)
        with voice.VoiceSocket() as s:
            with self.assertRaises(voice.VoiceRouteError):
                s.connect(("1.1.1.1",50000))
            with self.assertRaises(voice.VoiceRouteError):
                s.sendall(b"audio")

    async def asyncSetUp(self):
        self.socket=socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.socket.close)
        self.socket.bind(("127.0.0.1",0))
        self.port=self.socket.getsockname()[1]
        self.enterContext(patch.object(voice,"VOICE_PORT",self.port))
        self.bound = socket.inet_aton("127.0.0.1")
        self.drop = asyncio.Event()
        async def handshake(reader,writer):
            try:
                self.assertEqual(await reader.readexactly(3),b"\x05\x01\x00")
                writer.write(b"\x05\x00")
                self.assertEqual(await reader.readexactly(10),b"\x05\x03\x00\x01"+bytes(6))
                writer.write(b"\x05\x00\x00\x01"+self.bound+self.port.to_bytes(2,"big"))
                await writer.drain()
                await self.drop.wait()
            finally:
                writer.close()
                await writer.wait_closed()
        self.server = await asyncio.start_server(handshake,"127.0.0.1",self.port)

    async def asyncTearDown(self):
        self.drop.set()
        self.server.close()
        await self.server.wait_closed()

    async def test_declines_non_local_associate_reply(self):
        self.bound=socket.inet_aton("1.1.1.1")
        with self.assertRaises(voice.VoiceRouteError):
            await voice.associate()

    async def test_discovery_audio_and_disconnect(self):
        from discord.gateway import DiscordVoiceWebSocket
        client=SimpleNamespace(loop=asyncio.get_running_loop(),supported_modes=["aead_aes256_gcm_rtpsize"])
        state=voice.client_class().create_connection_state(client)
        self.addCleanup(state._socket_reader.stop)
        state._create_socket()
        self.addCleanup(state.socket.close)
        self.addCleanup(state.drop_relay)
        state.disconnect=AsyncMock()
        state.endpoint="bad.invalid"
        with self.assertRaises(voice.VoiceRouteError):
            await state._connect_websocket(False)
        state.endpoint="voice-unit.discord.media:2048"
        async def local_ws(cls, connection, **kw):
            ws=cls(Mock(),loop=client.loop)
            ws._connection=connection
            ws.select_protocol=AsyncMock()
            return ws
        with patch.object(DiscordVoiceWebSocket,"from_connection_state",classmethod(local_ws)):
            ws=await state._connect_websocket(False)
        ready=dict(ip="1.1.1.1",port=51111,ssrc=123,modes=client.supported_modes)
        head=voice.endpoint(ready["ip"],ready["port"])
        self.socket.settimeout(3)
        async def fake_ip():
            data, peer=await asyncio.to_thread(self.socket.recvfrom,4096)
            self.assertEqual(peer[0],"127.0.0.1")
            self.assertEqual(data[:10],head)
            self.assertEqual(len(data),84)
            await asyncio.sleep(.04)
            packet=bytearray(data[10:])
            packet[1]=2
            packet[8:15]=b"1.0.0.1"
            packet[-2:]=(50003).to_bytes(2,"big")
            self.socket.sendto(head+packet,peer)
        await asyncio.wait_for(asyncio.gather(fake_ip(),ws.initial_connection(ready)), timeout=5)
        ws.select_protocol.assert_awaited_once_with("1.0.0.1",50003,client.supported_modes[0])
        self.assertEqual(state.socket.getpeername(),("127.0.0.1",self.port))
        state.send_packet(b"test-encrypted-packet")
        data,_=await asyncio.to_thread(self.socket.recvfrom,4096)
        self.assertEqual(data,head+b"test-encrypted-packet")
        task=state.watcher
        self.drop.set()
        await asyncio.wait_for(task,timeout=2)
        state.disconnect.assert_awaited_once_with(force=True)
        with self.assertRaises(voice.VoiceRouteError):
            state.send_packet(b"no-fallback")
