"""Voice-only discord.py 2.7.1 adapter for the isolated loopback Mihomo worker.

Only Discord's WSS Ready event supplies the IP/port. The OS socket always
connects to loopback; discovery and encrypted audio share its association.
No system proxy, no direct UDP, no audio capture or recording.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import struct

from app.services.mihomo_profile import VOICE_PORT

LOCAL = "127.0.0.1"
MEDIA = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+discord\.media\Z")


class VoiceRouteError(OSError):
    def __init__(self):
        super().__init__("Discord voice relay unavailable")


def endpoint(ip, port):
    try:
        addr = ipaddress.IPv4Address(ip)
    except (ValueError, TypeError):
        raise VoiceRouteError() from None
    if (type(ip) is not str or type(port) is not int or not 1024 <= port <= 65535
            or not addr.is_global or addr.is_reserved or addr.is_multicast):
        raise VoiceRouteError()
    return b"\x00\x00\x00\x01" + addr.packed + struct.pack("!H", port)


async def associate():
    reader, writer = await asyncio.open_connection(LOCAL, VOICE_PORT, family=socket.AF_INET)
    try:
        writer.write(b"\x05\x01\x00")
        await writer.drain()
        if await reader.readexactly(2) != b"\x05\x00":
            raise VoiceRouteError()
        writer.write(b"\x05\x03\x00\x01" + bytes(6))
        await writer.drain()
        reply = await reader.readexactly(10)
        if (reply[:4] != b"\x05\x00\x00\x01"
                or reply[4:8] not in (socket.inet_aton(LOCAL), bytes(4))
                or int.from_bytes(reply[-2:], "big") != VOICE_PORT):
            raise VoiceRouteError()
        return reader, writer
    except BaseException:
        writer.close()
        raise


class VoiceSocket(socket.socket):
    def __init__(self):
        super().__init__(socket.AF_INET, socket.SOCK_DGRAM)
        self.bind((LOCAL, 0))
        self.setblocking(False)
        self.header = None

    def connect(self, address):
        if address != (LOCAL, VOICE_PORT):
            raise VoiceRouteError()
        return super().connect(address)

    def send(self, data, flags=0):
        header = self.header
        if not header:
            raise VoiceRouteError()
        size = super().send(header + bytes(data), flags)
        if size != len(header) + len(data):
            raise VoiceRouteError()
        return len(data)

    def sendall(self, data, flags=0):
        self.send(data, flags)

    def recv(self, size, flags=0):
        data = super().recv(size + 10, flags)
        if not self.header or len(data) < 12 or data[:10] != self.header:
            raise VoiceRouteError()
        return data[10:]

    def close(self):
        self.header = None
        super().close()


def client_class():
    import discord
    from discord.gateway import DiscordVoiceWebSocket
    from discord.voice_state import VoiceConnectionState, ConnectionFlowState, has_dave

    if discord.__version__ != "2.7.1" or not has_dave:
        raise VoiceRouteError()

    class RelayWebSocket(DiscordVoiceWebSocket):
        async def discover_ip(self):
            # Windows' proactor writes to a raw handle in loop.sock_sendall,
            # bypassing socket overrides. Use the same framed send_packet as RTP.
            state = self._connection
            query = struct.pack("!HHI66x", 1, 70, state.ssrc)
            reply = self.loop.create_future()

            def finish(value):
                if not reply.done():
                    reply.set_result(value)

            def receive(packet):
                if (len(packet) != 74 or packet[:8] != struct.pack("!HHI", 2, 70, state.ssrc)):
                    return
                try:
                    ip = str(ipaddress.IPv4Address(packet[8:72].split(b"\0", 1)[0].decode("ascii")))
                    port = int.from_bytes(packet[72:], "big")
                    if port:
                        self.loop.call_soon_threadsafe(finish, (ip, port))
                except ValueError:
                    return

            state.add_socket_listener(receive)
            try:
                state.send_packet(query)
                return await asyncio.wait_for(reply, timeout=7)
            finally:
                state.remove_socket_listener(receive)

        async def initial_connection(self, data):
            state = self._connection
            header = endpoint(data.get("ip"), data.get("port"))
            if not isinstance(state.socket, VoiceSocket):
                raise VoiceRouteError()
            state.drop_relay()
            reader, writer = await asyncio.wait_for(associate(), timeout=5)
            state.relay = writer
            state.watcher = asyncio.create_task(state.watch(reader, writer))
            state.socket.header = header
            try:
                # The SDK sees only a loopback socket. It still owns the
                # discovery protocol, DAVE negotiation, playback and resume.
                await super().initial_connection(dict(data, ip=LOCAL, port=VOICE_PORT))
            except BaseException:
                state.drop_relay()
                raise

    class RelayState(VoiceConnectionState):
        relay = None
        watcher = None

        def drop_relay(self):
            if isinstance(self.socket, VoiceSocket):
                self.socket.header = None
            if self.watcher and self.watcher is not asyncio.current_task():
                self.watcher.cancel()
            self.watcher = None
            if self.relay is not None:
                self.relay.close()
            self.relay = None

        async def watch(self, reader, writer):
            try:
                await reader.read(1)
            except OSError:
                pass
            if self.relay is writer:
                self.drop_relay()
                await self.disconnect(force=True)

        def _create_socket(self):
            self.drop_relay()
            if isinstance(self.socket, VoiceSocket):
                self.socket.close()
            self.socket = VoiceSocket()
            self._socket_reader.resume()

        async def _connect_websocket(self, resume):
            host, _, port = (self.endpoint or "").partition(":")
            if not MEDIA.fullmatch(host) or (port and not (
                    re.fullmatch(r"[1-9][0-9]{0,4}", port) and
                    (int(port) == 443 or 1024 <= int(port) <= 65535))):
                raise VoiceRouteError()
            ws = await RelayWebSocket.from_connection_state(
                self, resume=resume, hook=self.hook, seq_ack=self.ws.seq_ack if self.ws else -1)
            self.state = ConnectionFlowState.websocket_connected
            return ws

        async def disconnect(self, **kwargs):
            self.drop_relay()
            await super().disconnect(**kwargs)

        async def soft_disconnect(self, **kwargs):
            self.drop_relay()
            await super().soft_disconnect(**kwargs)

    class RelayVoiceClient(discord.VoiceClient):
        def create_connection_state(self):
            return RelayState(self)
    return RelayVoiceClient
