"""Real Hermes HTTP handlers with an artificial model, no real profile or Internet.

Run using the *Hermes* interpreter with -I -B -S and its source directory as argument.
This does not launch a gateway, read a real provider credential, or change user config.
"""
import asyncio
import gc
import logging
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]


def guarded(event, args):
    if event in ("socket.connect", "socket.bind", "socket.getaddrinfo"):
        host = args[0] if event.endswith("getaddrinfo") else args[1][0]
        if host not in ("localhost", "127.0.0.1", "::1"):
            raise PermissionError("offline rehearsal")
    if event in ("subprocess.Popen", "os.system"):
        raise PermissionError("no subprocesses in rehearsal")


async def probe(work):
    import httpx
    import runpy
    from aiohttp.test_utils import TestServer
    from hermes_cli.config import load_config, get_hermes_home
    from hermes_cli.tools_config import _get_platform_tools
    from app.services.model_gateway import Gateway

    assert get_hermes_home().resolve() == work
    profile = load_config()
    assert profile["platform_toolsets"]["api_server"] == []
    active = _get_platform_tools(profile, "api_server")
    print("Toolsets enabled:", len(active))
    if active:
        print("Bundled public tool identifiers:", sorted(active)[:20])
        raise AssertionError("tool-enabled profile")
    key = secrets.token_hex(32)
    sidecar = runpy.run_path(str(ROOT/"deploy/synology/hermes-chat/serve.py"))
    ready = AsyncMock()
    http, adapter = sidecar["build"](key,readiness=ready)
    model = adapter._run_agent = AsyncMock(return_value=(
        {"final_response":"Тестовый ответ", "completed":True}, {"prompt_tokens":4,"completion_tokens":3}))
    async with TestServer(http, host="127.0.0.1") as server:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.port}",trust_env=False) as test:
            assert (await test.get("/v1/models")).status_code == 401
            test.headers.update({"Authorization":"Bearer " + key})
            assert (await test.get("/api/sessions")).status_code == 404
            assert (await test.get("/v1/models",headers={"Origin":"http://example.test"})).status_code == 400
            assert (await test.post("/v1/chat/completions",json={"tools":[]})).status_code == 400
            model.assert_not_awaited()
        config = SimpleNamespace(xass_hermes_chat_enabled=True, xass_hermes_chat_key=key,
                                 xass_hermes_chat_port=server.port, xass_ollama_enabled=False)
        gateway = Gateway(config)
        assert await gateway.models("hermes") == ["hermes-agent"]
        print("Real API: /v1/toolsets + /v1/models OK")
        text = await gateway.chat("hermes","hermes-agent",[{"role":"user","content":"Проверка"}])
        assert text == "Тестовый ответ"
        model.assert_awaited_once()
        print("Real API: /v1/chat/completions OK (synthetic inference only)")
        from aiohttp import web
        for error, expected in ((web.HTTPFailedDependency, "вход"),(web.HTTPServiceUnavailable,"VPN")):
            ready.side_effect = error
            denied = await gateway.describe("hermes")
            assert not denied["models"] and expected in denied["note"]
        model.assert_awaited_once()
        ready.side_effect = None
        print("Missing login and offline VPN: no inference")
        config.xass_hermes_chat_key = "wrong-local-test"
        assert not (await gateway.describe("hermes"))["models"]
        model.assert_awaited_once()
        print("Wrong internal key rejected")


def main():
    if not sys.flags.isolated or not sys.flags.no_site or sys.flags.optimize:
        raise RuntimeError("Run with -I -B -S, without -O")
    source = Path(sys.argv[1]).resolve(strict=True)
    assert (source/"gateway/platforms/api_server.py").is_file()
    packages = Path(sys.prefix) / ("Lib/site-packages" if os.name == "nt" else
                                   f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
    assert packages.is_dir()
    sys.path[:0] = [str(ROOT),str(source),str(packages)]
    logging.disable(logging.CRITICAL)
    wd = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="xass-chat-check-") as directory:
        work = Path(directory).resolve()
        os.chdir(work)
        for name in list(os.environ):
            if name.upper() not in ("SYSTEMROOT","WINDIR","SYSTEMDRIVE","COMSPEC","TEMP","TMP","PATH","PATHEXT","LANG"):
                os.environ.pop(name,None)
        os.environ.update(HERMES_HOME=str(work),XDG_CACHE_HOME=str(work/"cache"),HF_HUB_OFFLINE="1",
                          HERMES_TELEMETRY_ENABLED="false",HERMES_NO_UPDATE_CHECK="1")
        shutil.copyfile(ROOT/"deploy/synology/hermes-chat/config.yaml",work/"config.yaml")
        sys.addaudithook(guarded)
        try:
            # Use only the selected interpreter's existing dependencies. Never
            # run the CLI setup, self-update or recovery for this temporary profile.
            with patch.object(Path, "home", return_value=work), \
                    patch("hermes_cli.venv_sync.prepare_launch", return_value=None), \
                    patch("hermes_cli._early_recovery.recover_if_needed", return_value=None), \
                    patch("pm.environments.activate_dependencies", return_value=None):
                asyncio.run(probe(work))
        finally:
            os.chdir(wd)
            gc.collect()


if __name__ == "__main__":
    main()
