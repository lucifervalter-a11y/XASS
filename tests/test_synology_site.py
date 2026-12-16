"""Offline contract of the public, data-free Synology portal."""
import hashlib
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
import zipfile

import httpx

from deploy.synology import site_public as portal
from deploy.synology import site_snapshot as snapshot


def archive(extra=None):
    raw = BytesIO()
    with zipfile.ZipFile(raw, "w") as out:
        out.writestr("index.html", b"<!doctype html><script>1</script>")
        out.writestr("projects/index.html", b"<!doctype html><main>projects</main>")
        if extra:
            out.writestr(extra, b"private")
    return raw.getvalue()


class Package(unittest.TestCase):
    def test_digest_required(self):
        with self.assertRaises(ValueError):
            portal.assets(archive(), "0"*64)

    def test_no_database_or_backup_in_package(self):
        for name in (".env", "serverredus.db", "data/profile.json", "profile.php", "assets/other.jpg",
                     "assets/../.env", "keys/private.pem", "assets/cover-00000000000000000000.jpg"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                raw = archive(name)
                portal.assets(raw, hashlib.sha256(raw).hexdigest())

    def test_public_links_only(self):
        self.assertEqual(snapshot.safe_url("https://example.com/web"), "https://example.com/web")
        for value in ("//example.org", "file:///data", "javascript:void(0)", "http://example.org",
                      "https://example.org/?secret=foo", "https://me:password@example.org"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                snapshot.safe_url(value)

    def test_index_validation(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder/"data").mkdir()
            (folder/"data/recovery-index.json").write_text("{}",encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "index mismatch"):
                snapshot.site_data(folder, "0"*64)


class Responses(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        raw = archive()
        app = portal.application(portal.assets(raw, hashlib.sha256(raw).hexdigest()))
        self.client = httpx.AsyncClient(base_url="https://redvps.site", transport=httpx.ASGITransport(app=app))

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_pages_and_controls(self):
        for path in ("/", "/index.php", "/profile.php", "/projects", "/projects/", "/projects.php"):
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.text.startswith("<!doctype html>"))
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertNotIn("set-cookie",response.headers)
            self.assertEqual((await self.client.head(path)).content,b"")
            cached = await self.client.get(path,headers={"If-None-Match":response.headers["etag"]})
            self.assertEqual((cached.status_code,cached.content), (304,b""))
        self.assertEqual((await self.client.get("/",headers={"host":"www.redvps.site"})).status_code,200)
        self.assertIn("script-src 'sha256-", (await self.client.get("/")).headers["content-security-policy"])

    async def test_vhost_and_methods(self):
        for host in ("play.redvps.site","localhost","other.test","redvps.site.other.test","redvps.site:80"):
            self.assertEqual((await self.client.get("/",headers={"host":host})).status_code,421)
        self.assertEqual((await self.client.post("/")).status_code,405)
        self.assertEqual((await self.client.get("/",headers=[("host","redvps.site"),("host","example.com")])).status_code,421)

    async def test_closed_endpoints(self):
        for path in ("/data/profile.json","/.env","/data/serverredus.db","/assets/","/xass-live","/keys/","/site_public.py"):
            self.assertEqual((await self.client.get(path)).status_code,404)
        for path in ("/api/mini/bootstrap","/miniapp.php","/agent/update-manifest","/proxy.php?_p=/api/mini/site"):
            r = await self.client.get(path)
            self.assertEqual(r.status_code,503)
            self.assertFalse(r.json()["ok"])
        self.assertFalse((await self.client.get("/health")).json()["api"])
