from pathlib import Path
import tempfile
import unittest
import json
import plistlib
import zipfile

from scripts import assemble_beta as beta


class BetaPackagingTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root=Path(d.name)
        self.revision="a"*40
        self.src=self.root/"checked"
        self.dest=self.root/"bundle"
        self.guide=self.root/beta.GUIDE
        self.guide.write_text("test",encoding="utf-8")
        for part in ["windows/native-test","windows/verification","apple","linux","android"]:
            (self.src/part).mkdir(parents=True)
        win=self.src/"windows"/"native-test"
        self.exe=win/beta.WIN
        self.exe.write_bytes(b"MZ"+b"x"*4096)
        sha=beta.digest(self.exe)
        (win/(beta.WIN+".sha256")).write_text(sha+"  "+beta.WIN)
        meta=dict(distribution="native-test",revision=self.revision,sha256=sha,version=beta.VERSION,
                  filename=beta.WIN,size=4098)
        (win/beta.MANIFEST).write_text(json.dumps(meta))
        (win/(beta.WIN[:-4]+".json")).write_text(json.dumps(meta))
        self.report=self.src/"windows"/"verification"/"verified-checks.json"
        self.report.write_text(json.dumps(dict(all_modules_executed=True,revision=self.revision,
            cross_channel_rollback="both-directions-passed",channels={"native-test":meta},version=beta.VERSION)))
        apple=self.src/"apple"
        with zipfile.ZipFile(apple/beta.IPA,"w") as archive:
            for name in ("Payload/XASS.app","Payload/XASS.app/PlugIns/XASSWidgets.appex"):
                archive.writestr(name+"/Info.plist",plistlib.dumps(dict(CFBundleShortVersionString=beta.VERSION,
                    CFBundleExecutable="Example")))
                archive.writestr(name+"/Example",b"example")
        with zipfile.ZipFile(apple/beta.MAC,"w") as archive:
            archive.writestr("XASS.app/Contents/MacOS/Example",b"test")
        (apple/"SHA256SUMS").write_text("".join(beta.digest(apple/f)+"  "+f+"\n" for f in (beta.IPA,beta.MAC)))
        with zipfile.ZipFile(self.src/"android"/beta.APK,"w") as archive:
            archive.writestr("AndroidManifest.xml",b"test")
            archive.writestr("classes.dex",b"data")
        (self.src/"linux"/beta.DEB).write_bytes(b"!<arch>\n")

    def build(self):
        beta.prepare(self.src,self.dest,self.revision,self.guide)

    def test_strict_delivery_set(self):
        (self.src/"windows"/"native-test"/"local-only.txt").write_text("not shipped")
        self.build()
        self.assertEqual({p.name for p in self.dest.iterdir()},set(beta.FILES)|{"SHA256SUMS"})
        self.assertEqual(len((self.dest/"SHA256SUMS").read_text().splitlines()),len(beta.FILES))
        with self.assertRaises(ValueError):
            self.build()

    def test_wrong_code_and_missing_confirmation_stop_publish(self):
        with self.assertRaises(ValueError):
            beta.prepare(self.src,self.dest,"b"*40,self.guide)
        self.report.write_text(self.report.read_text().replace("both-directions-passed","pending"))
        with self.assertRaises(ValueError):
            self.build()
        self.assertFalse(self.dest.exists())

    def test_modified_installer_stops_publish(self):
        self.exe.write_bytes(b"MZ damaged")
        with self.assertRaises(ValueError):
            self.build()

    def test_missing_platform_stops_publish(self):
        (self.src/"android"/beta.APK).rename(self.src/"android"/"other.apk")
        with self.assertRaises(ValueError):
            self.build()
        self.assertFalse(self.dest.exists())

    def test_public_downloads_are_one_preview_not_stable(self):
        html=(Path(__file__).resolve().parents[1]/"miniapp.php").read_text(encoding="utf-8")
        tag="native-test-0.22.0-beta.1"
        for name in (beta.WIN,beta.APK,beta.MAC,beta.IPA,beta.DEB):
            self.assertIn(f"https://github.com/lucifervalter-a11y/XASS/releases/download/{tag}/{name}",html)
