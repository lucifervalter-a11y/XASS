"""Two private IPC endpoints. A chat process with network_mode=none can only
reach the restricted XASS integration listener. No TLS termination, no direct route.
"""
import asyncio
import logging
import os
from pathlib import Path
import stat

ENDPOINT = Path("/run/chat-route/connect.sock")
LOCAL = "127.0.0.1"
PORT = 17890
LIMIT = 16


def checked_directory(path):
    if (path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.geteuid()
            or stat.S_IMODE(path.stat().st_mode) != 0o700):
        raise RuntimeError("private IPC directory required")


def fresh_socket(endpoint):
    checked_directory(endpoint.parent)
    if endpoint.is_symlink():
        raise RuntimeError("invalid IPC path")
    if endpoint.exists():
        if not endpoint.is_socket() or endpoint.stat().st_uid != os.geteuid():
            raise RuntimeError("invalid IPC path")
        endpoint.unlink()


async def proxy(incoming, outgoing, upstream):
    async def pump(reader, writer):
        while data := await asyncio.wait_for(reader.read(32768), 105):
            writer.write(data)
            await asyncio.wait_for(writer.drain(), 15)
    target = None
    tasks = set()
    try:
        reader, target = await asyncio.wait_for(upstream(), 3)
        tasks = {asyncio.create_task(pump(incoming, target)),asyncio.create_task(pump(reader, outgoing))}
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED, timeout=165)
    except (TimeoutError, OSError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        for writer in (target,outgoing):
            if writer:
                writer.close()
        if tasks:
            await asyncio.gather(*tasks,return_exceptions=True)


def handler(upstream):
    slots = asyncio.Semaphore(LIMIT)
    async def accept(reader, writer):
        if slots.locked():
            writer.close()
            return
        async with slots:
            await proxy(reader, writer, upstream)
    return accept


async def private_connect():
    return await asyncio.open_unix_connection(str(ENDPOINT))


async def chat_listener():
    checked_directory(ENDPOINT.parent)
    return await asyncio.start_server(handler(private_connect),LOCAL,PORT,limit=65536,backlog=LIMIT)


async def bridge():
    if os.geteuid() == 0:
        raise RuntimeError
    os.umask(0o077)
    fresh_socket(ENDPOINT)
    # This link joins only the separate XASS VPN service's namespace.
    async with await asyncio.start_unix_server(
            handler(lambda: asyncio.open_connection(LOCAL,PORT)),path=str(ENDPOINT),backlog=LIMIT) as server:
        await server.serve_forever()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(bridge())
    except Exception:
        raise SystemExit("XASS: local VPN channel not ready") from None
