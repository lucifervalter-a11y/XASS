"""Fresh interpreter smoke test: no production token, network or copied files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class WorkerProcess(unittest.TestCase):
    def test_owner_panel_single_poller_without_web_server(self):
        self.run_worker(panel=True)

    def test_telegram_worker_offline_first_start_and_shutdown(self):
        self.run_worker(panel=False)

    def test_release_panel_from_pinned_zip(self):
        release = os.environ.get("XASS_TEST_RELEASE")
        if not release:
            self.skipTest("set XASS_TEST_RELEASE to the prepared Synology directory")
        from hashlib import sha256
        bundle = Path(release).resolve(strict=True) / "XASS-original.zip"
        manifest = json.loads((bundle.parent/"XASS-23-Original-Telegram-DSM.yaml").read_bytes())
        definition = manifest["services"]["telegram"]
        self.assertEqual(definition["command"], ["telegram"])
        self.assertEqual(definition["network_mode"], "service:vpn")
        self.assertEqual(definition["environment"]["XASS_ORIGINAL_PANEL"], "1")
        self.assertEqual(sha256(bundle.read_bytes()).hexdigest(), definition["environment"]["XASS_CODE"])
        self.run_worker(panel=True, bundle=bundle)

    def run_worker(self, panel, bundle=None):
        # Do not let project .env, env credentials or cached import-time Settings
        # enter the worker. Use an isolated interpreter and an empty working dir.
        with tempfile.TemporaryDirectory() as work:
            allowed = {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "SYSTEMDRIVE", "TMPDIR", "LANG"}
            env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
            env["XASS_ORIGINAL_PANEL"] = "1" if panel else "0"
            if bundle:
                env["XASS_TEST_BUNDLE"] = str(bundle)
            run = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).absolute()), "smoke"],
                                 cwd=work, env=env, capture_output=True, timeout=60, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr[-1700:])
            phase, done = run.stdout.strip().splitlines()
            self.assertEqual(json.loads(phase), {"phase": "online", "processed": 5 if bundle else 1, "archived": 0,
                                                 "skipped": 0 if panel else 1, "notices": 0, "failures": 0,
                                                 "telegram_errors": 0, "last_ok_seconds": 0, "created": 0,
                                                 "edited": 0, "deleted": 0, "protected_skips": 0, "business_skips": 0})
            self.assertEqual(done, "TEST_ONLY_OK")


def smoke():
    import asyncio
    import sqlite3
    from contextlib import closing
    from unittest.mock import patch

    root = Path.cwd()
    if any(root.iterdir()):
        raise RuntimeError("fresh workdir required")
    bundle = os.environ.get("XASS_TEST_BUNDLE")
    sys.path.insert(0, bundle or str(Path(__file__).resolve().parents[1]))

    def offline(event, args):
        # Windows asyncio creates its internal socketpair over loopback.
        if (os.name == "nt" and event == "socket.connect" and isinstance(args[1], tuple)
                and args[1][0] in {"127.0.0.1", "::1"}):
            return
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname"}:
            raise RuntimeError("unexpected network operation")

    sys.addaudithook(offline)
    from deploy.synology import bots
    if bundle:
        assert str(bots.__file__).startswith(bundle + os.sep)
    bots.ARCHIVE = root
    (root / "data/music-library").mkdir(parents=True)
    (root / "assets").mkdir()
    config = root / "test-only"
    config.mkdir()
    for name, value in (("token", "99999:fake_local_test_bot_only_never_live"), ("username", "test_bot"),
                        ("owner_id", "901")):
        path = config / name
        path.write_text(value, encoding="ascii")
        path.chmod(0o600)
    with patch.object(bots, "check_owner"):
        os.environ.update(bots.safe_bot_environment(root, "telegram", config))
    os.environ["XASS_SOURCE_STOPPED"] = "yes"
    from app.db import init_db, engine
    from app.poller import telegram_polling_loop

    calls = []
    panel = os.environ.get("XASS_ORIGINAL_PANEL") == "1"
    commands = ["/start", "/help", "/music", "/webapp", "/start webapp"] if bundle else ["/start"]
    expected = ["Панель управления", "Команды бота", "Музыка · XASS", "XASS · Центр управления",
                "XASS · Центр управления"]
    responses = []

    class Fake:
        async def set_chat_menu_button(self, **kw):
            assert kw["chat_id"] == 901
            assert kw["menu_button"]["web_app"]["url"] == "https://redvps.site/miniapp.php"
            calls.append("menu")
            return True

        async def set_my_commands(self, entries, *, scope):
            assert scope == {"type": "chat", "chat_id": 901}
            assert {"start","help","music","webapp","link","models"} <= {x["command"] for x in entries}
            calls.append("commands")
            return True

        async def send_message(self, user_id, body, **kw):
            assert user_id == 901 and expected[len(responses)] in body
            assert kw["disable_notification"] and kw["protect_content"]
            app = kw["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]
            assert app == "https://redvps.site/miniapp.php" + ("?view=music" if len(responses) == 2 else "")
            responses.append(True)
            calls.append("start")

        def __init__(self, token):
            assert token == os.environ["BOT_TOKEN"]

        async def close(self):
            calls.append("closed")

        async def get_updates(self, *, offset, **kwargs):
            calls.append(offset)
            if offset is None:
                if panel:
                    import time
                    return [{"update_id":41+i, "message":{"message_id":50+i, "date":int(time.time())+1,
                             "chat":{"id":901,"type":"private"}, "from":{"id":901}, "text":text}}
                            for i,text in enumerate(commands)]
                return [{"update_id": 41, "message": {"message_id": 50, "date": 1770000010,
                         "chat": {"id": 901, "type": "private"}, "from": {"id": 901}, "text": "test plain text"}}]
            done.set()
            return []

    async def once(settings, client, handler, stop, status, **kw):
        global done
        done = stop
        assert kw["stop_on_conflict"] and not settings.polling_drop_pending_updates
        await asyncio.wait_for(telegram_polling_loop(settings, client, handler, stop, status, **kw), 8)
        assert status.processed == len(commands)

    async def run():
        await init_db()
        await engine.dispose()
        with patch("app.bot_api.TelegramBotClient", Fake), patch("app.poller.telegram_polling_loop", once):
            await bots.serve_telegram()

    asyncio.run(run())
    if panel:
        # A first accepted batch must precede owner-menu edits. Subsequent
        # polling and registration are independent; their order may vary.
        assert calls[:len(commands)+1] == [None, *(["start"]*len(commands))], calls
        assert [x for x in calls if x in ("menu", "commands")] == ["menu", "commands"], calls
        assert [x for x in calls if x not in ("menu", "commands")] == [
            None, *(["start"]*len(commands)), 41+len(commands), "closed"], calls
        assert calls[-1] == "closed", calls
    else:
        assert calls == [None, 42, "closed"], calls
    assert "app.main" not in sys.modules
    with closing(sqlite3.connect((root/bots.DATABASE).as_uri()+"?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert db.execute("SELECT COUNT(*) FROM app_config").fetchone()[0] == 1
    print("TEST_ONLY_OK")


if __name__ == "__main__":
    if sys.argv[1:] == ["smoke"]:
        smoke()
    else:
        unittest.main()
