"""Deployment contracts for the isolated Telegram proxy. Never needs Docker or secrets."""
import unittest
from copy import deepcopy

from deploy.synology import package_byedpi as package


class Layout(unittest.TestCase):
    def setUp(self):
        self.live = {
            "user": "1201:1201", "command": ["bots", "live", "telegram"], "network_mode": "bridge",
            "read_only": True, "environment": {
                "XASS_SOURCE_STOPPED": "yes", "XASS_TIMEZONE": "Europe/Moscow",
                "XASS_SEALED_SHA256": "0"*64, "XASS_BASE_DB": "1"*64,
                "XASS_BASE_INDEX": "2"*64, "XASS_BASE_MANIFEST": "3"*64,
                "DO_NOT_COPY": "forbidden", "BOT_TOKEN": "forbidden", "HTTP_PROXY": "forbidden",
            },
            "volumes": [
                {"type": "bind", "source": "/volume1/private" + name, "target": name, "read_only": ro,
                 "bind": {"create_host_path": False}}
                for name, ro in (("/srv/recovery", True), ("/run/xass", True), ("/srv/live", False))
            ],
        }
        self.args = ("xass:test", "proxy:test", "1"*64)

    def test_isolated_proxy(self):
        for live in (None, self.live):
            project = package.telegram_project(*self.args, live_service=live)
            services = project["services"]
            self.assertNotIn("forbidden", str(project))
            for item in services.values():
                for field in ("extra_hosts", "ports", "network", "privileged", "cap_add", "devices",
                              "dns", "sysctls", "env_file", "pid", "ipc"):
                    self.assertNotIn(field, item)
                self.assertEqual(item["cap_drop"], ["ALL"])
                self.assertEqual(item["security_opt"], ["no-new-privileges:true"])
                self.assertTrue(item["read_only"])
                self.assertFalse(item["user"].startswith("0:"))
            sidecar = services["byedpi"]
            self.assertEqual(sidecar["network_mode"], "bridge")
            self.assertNotIn("volumes", sidecar)
            self.assertNotIn("environment", sidecar)
            worker = services["telegram" if live else "check"]
            self.assertEqual(worker["network_mode"], "service:byedpi")
            self.assertEqual(worker["environment"]["XASS_TELEGRAM_PROXY"], "byedpi://127.0.0.1:1080")
            if live:
                self.assertEqual(worker["volumes"], self.live["volumes"])
                self.assertEqual(worker["user"], self.live["user"])
            else:
                self.assertNotIn("volumes", worker)
                self.assertEqual(set(worker["environment"]), {"XASS_PACK_INDEX", "XASS_TELEGRAM_PROXY"})
                self.assertEqual(worker["command"], ["check-telegram-route"])
                self.assertTrue(all(s["restart"] == "no" for s in services.values()))

    def test_proxy_settings(self):
        opts = package.ARGS
        self.assertEqual(opts[opts.index("--ip")+1], "127.0.0.1")
        self.assertEqual(opts[opts.index("--port")+1], "1080")
        self.assertIn("--no-udp", opts)
        self.assertIn("--no-ipv6", opts)
        self.assertIn("--http-connect", opts)
        self.assertNotIn("--transparent", opts)
        self.assertEqual(opts[opts.index("--debug")+1], "0")

    def test_invalid_prior_configuration_cannot_start(self):
        for key, value in (("user", "0:0"), ("network_mode", "host"), ("read_only", False)):
            with self.assertRaises(ValueError):
                package.telegram_project(*self.args, live_service={**self.live, key: value})
        original = deepcopy(self.live)
        original["volumes"][1]["read_only"] = False
        with self.assertRaises(ValueError):
            package.telegram_project(*self.args, live_service=original)
