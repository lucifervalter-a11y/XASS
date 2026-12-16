"""Offline: profile isolation, encrypted envelope, deployment and backup contracts."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
from app.services import mihomo_profile as cfg
from app.services.integration_route import Route, RouteError
from deploy.synology import mihomo_worker as vpn, worker_backup as backup, live

SAMPLE = {"type": "hysteria2", "server": "1.1.1.1", "port": 443, "name": "untrusted",
          "password": "only-a-fixture", "sni": "fixture.invalid", "alpn": ["h3"]}


class ProfileTests(unittest.TestCase):
    def test_scoped_listener_and_fail_closed_rules(self):
        conf = cfg.profile(SAMPLE)
        self.assertEqual(conf["listeners"], [{"name": "xass-only", "type": "http",
                                              "listen": "127.0.0.1", "port": 17890}])
        self.assertEqual(conf["rules"][-1], "MATCH,REJECT")
        for rule in conf["rules"][:-1]:
            self.assertIn("(NETWORK,TCP),(DST-PORT,443)", rule)
            self.assertTrue(rule.endswith(",XASS-VPN"))
        self.assertNotIn("DIRECT", str(conf))
        self.assertNotIn("untrusted", str(conf))
        self.assertNotIn("external-controller", conf)
        self.assertFalse(conf["tun"]["enable"])
        self.assertFalse(conf["dns"]["enable"])
        self.assertFalse(conf["allow-lan"])
        self.assertFalse(conf["proxies"][0]["skip-cert-verify"])
        self.assertEqual(conf["log-level"], "silent")
        self.assertEqual(cfg.node(cfg.node(SAMPLE)), cfg.node(SAMPLE))

    def test_rejects_unsafe_or_unintended_node(self):
        for extra in ({"type": "direct"}, {"skip-cert-verify": True}, {"server": "127.0.0.1"},
                      {"server": "192.168.10.2"}, {"server": "10.0.1.2"}, {"server": "224.1.2.3"},
                      {"server": "169.254.169.254"}, {"port": 0}, {"port": True}, {"sni": "localhost"},
                      {"password": "bad\nsecret"}, {"client": "file.pem"}, {"alpn": ["wrong"]},
                      {"dialer-proxy": "DIRECT"}, {"interface-name": "some"}, {"proxies": []},
                      {"external-controller": "bad"}, {"rules": ["MATCH,DIRECT"]}):
            with self.assertRaises((ValueError, KeyError)):
                cfg.node({**SAMPLE, **extra})

    def test_allow_only_exact_mihomo_route(self):
        for name in cfg.API_HOSTS:
            var = "XASS_" + name.upper() + "_PROXY"
            self.assertEqual(Route.load(name, {var: cfg.ROUTE}).proxy_url, "http://127.0.0.1:17890")
            for value in (cfg.ROUTE + "/", cfg.ROUTE + "?x", "mihomo://localhost:17890",
                          "mihomo://0.0.0.0:17890", "mihomo://127.0.0.1:7890", "http://127.0.0.1:17890"):
                with self.assertRaises(RouteError):
                    Route.load(name, {var: value})
            with self.assertRaises(RouteError):
                Route.load(name, {var: cfg.ROUTE, var + "_AUTH_FILE": "/test"})


class VpnKeyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.pub = vpn.prepare_key(self.root)
        self.packet = vpn.seal(self.pub, SAMPLE)
        self.sha = hashlib.sha256(self.packet).hexdigest()
        self.target = self.root/vpn.SEALED
        self.target.write_bytes(self.packet)

    def test_roundtrip_tamper_and_wrong_key(self):
        self.assertEqual(self.pub, vpn.prepare_key(self.root))
        self.assertNotIn(SAMPLE["password"].encode(), self.packet)
        self.assertNotIn(SAMPLE["server"].encode(), self.packet)
        self.assertNotEqual(vpn.seal(self.pub, SAMPLE), self.packet)
        self.assertEqual(vpn.unseal(self.root, self.sha), cfg.node(SAMPLE))
        new = self.root/"second"
        new.mkdir()
        vpn.prepare_key(new)
        (new/vpn.SEALED).write_bytes(self.packet)
        with self.assertRaises(InvalidTag):
            vpn.unseal(new, self.sha)
        edited = self.packet[:-1] + bytes([self.packet[-1] ^ 1])
        self.target.write_bytes(edited)
        with self.assertRaises(ValueError):
            vpn.unseal(self.root, self.sha)
        with self.assertRaises(InvalidTag):
            vpn.unseal(self.root, hashlib.sha256(edited).hexdigest())

    def test_refuse_unrelated_folder_or_hardlink(self):
        new = self.root/"other"
        new.mkdir()
        (new/"xass-telegram.key").touch()
        with self.assertRaises(ValueError):
            vpn.prepare_key(new)
        os.link(self.root/vpn.KEY, new/vpn.KEY)
        with self.assertRaises(ValueError):
            vpn.unseal(self.root, self.sha)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.live = base/"live"
        self.original = self.live/"telegram"
        self.dest = base/"private-backups"
        self.dest.mkdir()
        (self.original/"data/media").mkdir(parents=True)
        (self.original/"data/music-library").mkdir(parents=True)
        for i, name in enumerate((live.MARKER, *live.PINS, "data/media/record", "data/music-library/song")):
            (self.original/name).write_bytes(bytes([i]))
        self.counters = dict(locked=False, messages=1, revisions=2, assets=1, tracks=1)

    def test_never_overwrite_original_and_verify_snapshot(self):
        check = lambda folder: self.counters
        info = backup.snapshot(self.live, self.dest, check)
        self.assertEqual(info["phase"], "backup_verified")
        self.assertEqual(info["files"], 6)
        for path in self.original.rglob("*"):
            if path.is_file():
                copy = self.dest/backup.NAME/path.relative_to(self.original)
                self.assertEqual(copy.read_bytes(), path.read_bytes())
                self.assertFalse(copy.samefile(path))
        with self.assertRaises(ValueError):
            backup.snapshot(self.live, self.dest, check)

    def test_never_copy_secrets_or_publish_partial_data(self):
        check = lambda folder: self.counters
        (self.original/".env").touch()
        with self.assertRaises(ValueError):
            backup.snapshot(self.live, self.dest, check)
        self.assertFalse(list(self.dest.iterdir()))

    def test_seeded_original_can_be_snapshotted_without_web_session_key(self):
        for item in ("profile", "quotes", "projects", "site_config"):
            (self.original/"data"/(item+".json")).write_bytes(b"{}")
        (self.live/".xass-session-v2").write_bytes(b"private")
        result = backup.snapshot(self.live, self.dest, lambda folder: self.counters)
        self.assertEqual(result["files"], 10)
        self.assertFalse(list(self.dest.rglob(".xass-session*")))

    def test_pre_stage_keeps_live_legacy_secret_private_and_final_scan_adds_new_items(self):
        secret=self.original/"data/.xass-session-v1"
        secret.write_bytes(b"synthetic-only")
        counters=lambda folder: self.counters
        original_checksum=live.checksum
        def guarded(path):
            self.assertNotEqual(path,secret)
            return original_checksum(path)
        with patch.object(live,"checksum",guarded):
            status=backup.snapshot(self.live,self.dest,counters,stage_only=True)
            self.assertEqual(status,dict(phase="backup_staged",checked=6,payload=2))
            self.assertFalse((self.dest/backup.NAME).exists())
            self.assertFalse(list(self.dest.rglob("*.db")))
            self.assertFalse(list(self.dest.rglob(".xass-session*")))
            (self.original/live.DB).write_bytes(b"changed")
            (self.original/"data/media/new").write_bytes(b"added")
            result=backup.snapshot(self.live,self.dest,counters)
        self.assertEqual(result["files"],7)
        target=self.dest/backup.NAME
        self.assertEqual((target/live.DB).read_bytes(),b"changed")
        self.assertEqual((target/"data/media/new").read_bytes(),b"added")
        self.assertFalse(list(target.rglob(".xass-session*")))
        self.assertEqual(secret.read_bytes(),b"synthetic-only")
        (target/"data/.xass-session-v1").touch()
        self.assertRaises(ValueError,backup.inventory,target)

    @unittest.skipUnless(os.name=="posix", "requires POSIX modes")
    def test_only_new_private_stage_is_tightened_before_any_output(self):
        create = Path.mkdir
        def inherited(path, *args, **kwargs):
            create(path,*args,**kwargs)
            path.chmod(0o755)
        with patch.object(Path,"mkdir",inherited):
            stage = backup.private_stage(self.dest)
        self.assertEqual(stage.stat().st_mode & 0o777, 0o700)
        self.assertFalse(list(stage.iterdir()))
        stage.chmod(0o755)
        with self.assertRaises(ValueError):
            backup.private_stage(self.dest)
        self.assertEqual(stage.stat().st_mode & 0o777, 0o755)

    def test_stage_refuses_changed_payload_or_legacy_key_links(self):
        secret=self.original/"data/.xass-session-v1"
        os.link(self.original/live.DB,secret)
        with self.assertRaises(ValueError):
            backup.snapshot(self.live,self.dest,stage_only=True)
        secret.unlink()
        backup.snapshot(self.live,self.dest,stage_only=True)
        (self.original/"data/media/record").write_bytes(b"new")
        with self.assertRaises(ValueError):
            backup.snapshot(self.live,self.dest,lambda folder:self.counters)
        self.assertFalse((self.dest/backup.NAME).exists())

    def test_unexpected_and_hidden_keys_fail_closed(self):
        for name in ("data/unknown.json", "data/media/.env.bak", "data/avatars/.xass-session-v2", "data/media/secret.pem"):
            path = self.original/name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"synthetic")
            self.assertRaises(ValueError, backup.inventory, self.original)
            path.unlink()

    def test_corruption_detected_before_publication(self):
        def corrupt(src, dst, size, expected):
            dst.write_bytes(b"bad")
        with patch.object(live, "copy_verified", corrupt):
            with self.assertRaises(ValueError):
                backup.snapshot(self.live, self.dest, lambda folder: self.counters)
        self.assertFalse((self.dest/backup.NAME).exists())
        self.assertEqual((self.original/live.MARKER).read_bytes(), b"\0")
