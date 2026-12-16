from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from app import main
from app.services.miniapp import MiniAppUser
from app.services.public_projects import PublicProjects, cleaned_cover, project_url
from deploy.synology.original_site import application


class ProjectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        for key, value in {
            "projects_json_path": root/"data"/"projects.json",
            "projects_assets_dir": root/"assets"/"projects",
            "projects_backups_dir": root/"data"/"backups",
            "projects_audit_log_path": root/"data"/"projects_audit.log",
        }.items():
            self.enterContext(patch.object(main.settings,key,str(value)))
        self.enterContext(patch.object(main.settings, "telegram_mini_bot_id", 99999))
        self.enterContext(patch.object(main,"_require_pwa_action_proof"))
        self.enterContext(patch.object(main.Path,"cwd",return_value=root))
        self.private = MiniAppUser(101,"Owner","","",True)
        self.enterContext(patch.dict(main.app.dependency_overrides, {main.require_mini_owner: lambda:self.private}))
        self.base={
            "index.html":(b'<div class="project-list reveal" data-delay="1">before</div>',[],b'old'),
            "projects/index.html":(b'<main class="wrap"><header></header>before</main>',[],b'old')
        }
        self.pub=PublicProjects(self.base,main.settings)
        self.enterContext(patch.object(main.app.state,"projects_publication",self.pub,create=True))
        gateway=application(main.app,self.base,{},publication=self.pub)
        self.web=await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gateway),base_url="https://redvps.site"))

    async def api(self,path="",**kw):
        route="/api/mini/site/projects"+path
        response=await self.web.request("POST" if kw else "GET","/proxy.php",params={"_p":route},**kw)
        value=response.json()
        return value["_s"], json.loads(value["_b"])

    async def test_one_time_catalog_addition_is_distinct_from_private_draft(self):
        from app.services.public_projects import add_catalog_entry
        original = [{"id":"first", "title":"Public", "url":"https://example.org"}]
        path = Path(main.settings.projects_json_path)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(original + [{"title":"Still private"}]))
        add_catalog_entry(main.settings, original)
        view = PublicProjects(self.base,main.settings)
        self.assertEqual(len(view.preview()["projects"]),3)
        for key in ("index.html","projects/index.html"):
            page = view.files[key][0].decode()
            self.assertEqual(page.count('href="https://waevue.cfd"'),1)
            self.assertIn("Public",page)
            self.assertNotIn("Still private",page)
            self.assertNotIn('class="wrap"',page)
        headers = dict(view.files["projects/index.html"][1])
        self.assertIn(b"'sha256-", headers[b"content-security-policy"])
        self.assertIn(b"frame-ancestors 'none'", headers[b"content-security-policy"])
        add_catalog_entry(main.settings, original)
        self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))),3)
        path.write_text(json.dumps(original),encoding="utf-8")
        view.publish(view.preview()["revision"])
        add_catalog_entry(main.settings, original)
        self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))),1)
        self.assertNotIn("waevue.cfd",PublicProjects(self.base, main.settings).files["projects/index.html"][0].decode())

    async def test_domain_jpeg_two_stage_preview_and_persistence(self):
        code,saved=await self.api(json={"title":"WaeVue","url":"waevue.cfd","description":"Example <script>bad()</script>"})
        self.assertEqual(code,200)
        self.assertEqual(saved["project"]["url"],"https://waevue.cfd")
        pid=saved["project"]["id"]
        picture=io.BytesIO()
        Image.new("RGB",(60,20),"red").save(picture,"JPEG",comment=b"secret-comment")
        code,cover=await self.api("/"+pid+"/cover",content=picture.getvalue(),headers={"Content-Type":"image/jpeg"})
        self.assertEqual(code,200)
        self.assertEqual(len(cover["projects"]),1)
        self.assertEqual((await self.web.get(cover["cover_url"])).status_code,404)
        code,info=await self.api("/preview")
        self.assertEqual(code,200)
        self.assertNotIn("WaeVue",(await self.web.get("/projects")).text)
        self.assertEqual((await self.api("/publish",json={"revision":info["revision"]}))[0],200)
        main._require_pwa_action_proof.assert_awaited_once()
        for path in ("/","/projects/","/projects.php"):
            html=(await self.web.get(path)).text
            self.assertIn('href="https://waevue.cfd"',html)
            self.assertNotIn("<script>bad", html)
            self.assertIn("WaeVue",html)
        public_name="/assets/project-"+info["projects"][0]["image_hash"]+".jpg"
        media=await self.web.get(public_name)
        self.assertEqual(media.status_code,200)
        self.assertNotIn(b"secret-comment",media.content)
        self.assertEqual(PublicProjects(self.base,main.settings).revision, info["revision"])
        self.assertEqual((await self.api("/preview"))[1]["current"],True)

    async def test_no_stale_publication_and_no_external_cover_fetch(self):
        await self.api(json={"title":"Draft","url":"waevue.cfd"})
        _, info=await self.api("/preview")
        await self.api(json={"title":"Other"})
        self.assertEqual((await self.api("/publish",json={"revision":info["revision"]}))[0],409)
        self.assertIsNone(self.pub.revision)
        await self.api(json={"title":"Other","cover_src":"https://external.example/photo"})
        self.assertEqual((await self.api("/preview"))[0],422)
        self.assertNotIn("waevue",(await self.web.get("/")).text)

    async def test_validate_fields_and_invalid_file(self):
        for link in ("file:///etc/passwd","https://user:password@foo.test","javascript:alert(1)","bad url","//example.org"):
            with self.assertRaises(ValueError):
                project_url(link)
        self.assertEqual((await self.api(json={"title":"X","year_to":0}))[0],422)
        self.assertEqual((await self.api(json={"title":"X","url":"https://name@"}))[0],422)
        with self.assertRaises(ValueError):
            cleaned_cover(b"\xff\xd8\xffjunk")
