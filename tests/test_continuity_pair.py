import shutil
import os
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import uvicorn
from fastapi import FastAPI

from app.continuity_api import build_router


@unittest.skipUnless(shutil.which("node"), "Requires Node with Web Crypto")
class PairTests(unittest.TestCase):
    def test_browser_clients_with_lost_packet_response(self):
        self.run_client("continuity_pair.cjs")

    @unittest.skipUnless(os.getenv("XASS_TEST_DOTNET") and os.getenv("XASS_TEST_DLL"),
                         "Requires compiled windows/Xaips.Tests")
    def test_browser_and_native_windows(self):
        self.run_client("continuity_windows.cjs", os.environ["XASS_TEST_DOTNET"], os.environ["XASS_TEST_DLL"])

    def run_client(self, script, *extra):
        test_app = FastAPI()
        test_app.include_router(build_router(lambda: SimpleNamespace(user_id=99)))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            config = uvicorn.Config(test_app, log_level="error", ws="none", access_log=False)
            server = uvicorn.Server(config)
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(0.02)
                self.assertTrue(server.started)
                client = Path(__file__).parent / "fixtures" / script
                subprocess.run(["node", str(client), str(port), *extra], timeout=48, check=True)
            finally:
                server.should_exit = True
                thread.join(3)
