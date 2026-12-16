"""Assemble a strict, clean delivery directory; never publish from a working tree."""
from pathlib import Path
import hashlib
import json
import plistlib
import re
import shutil
import stat
import sys
import zipfile

VERSION = "0.22.0"
WIN = "XASS-Native-Test-Setup.exe"
IPA = "XASS-0.22.0-unsigned.ipa"
MAC = "XASS-0.22.0-local-macOS.zip"
APK = "XASS-Android-0.22.0-preview.apk"
DEB = "xass-studio_0.22.0_all.deb"
GUIDE = "INSTALL-RU.md"
MANIFEST = "native-test-update.json"
FILES = (WIN, WIN+".sha256", WIN[:-4]+".json", MANIFEST, IPA, MAC, APK, DEB, GUIDE)


def require(value, label):
    if not value:
        raise ValueError(label)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def asset(root, name):
    hits=list(root.rglob(name))
    require(len(hits)==1, "Missing or ambiguous: "+name)
    path=hits[0]
    require(not path.is_symlink() and path.resolve().is_relative_to(root.resolve()) and
            stat.S_ISREG(path.lstat().st_mode) and 0<path.stat().st_size<2**31, "Invalid asset: "+name)
    return path


def prepare(src, out, rev, guide):
    require(re.fullmatch(r"[a-f0-9]{40}",rev), "Invalid revision")
    require(not out.exists(), "Use a fresh output directory")
    win=src/"windows"/"native-test"
    report=json.loads((src/"windows"/"verification"/"verified-checks.json").read_bytes())
    require(report["all_modules_executed"] is True and report["revision"]==rev and
            report["cross_channel_rollback"]=="both-directions-passed" and report["version"]==VERSION,
            "Installer and rollback must be verified for this commit")
    binary=asset(win,WIN)
    with binary.open("rb") as f:
        require(f.read(2)==b"MZ", "Not an installer")
    sha=digest(binary)
    for name in (MANIFEST,WIN[:-4]+".json"):
        meta=json.loads(asset(win,name).read_bytes())
        require(meta["sha256"]==sha and meta["revision"]==rev and meta["distribution"]=="native-test"
                and meta["version"]==VERSION and meta.get("size",meta.get("bytes"))==binary.stat().st_size,
                "Invalid beta metadata")
        if name==MANIFEST:
            require(meta["filename"]==WIN and report["channels"]["native-test"]==meta, "Incorrect delivery set")
    require(asset(win,WIN+".sha256").read_text().strip()==sha+"  "+WIN, "Wrong installer checksum")
    apple=src/"apple"
    sums=asset(apple,"SHA256SUMS").read_text().splitlines()
    for name in (MAC,IPA):
        f=asset(apple,name)
        require(digest(f)+"  "+name in sums, "Wrong Apple checksum")
        with zipfile.ZipFile(f) as z:
            require(z.testzip() is None, "Damaged Apple package")
            if name==IPA:
                for root in ("Payload/XASS.app","Payload/XASS.app/PlugIns/XASSWidgets.appex"):
                    info=plistlib.loads(z.read(root+"/Info.plist"))
                    require(info["CFBundleShortVersionString"]==VERSION and
                            z.getinfo(root+"/"+info["CFBundleExecutable"]).file_size>0, "Invalid IPA")
            else:
                require(any(".app/Contents/MacOS/" in path for path in z.namelist()), "No macOS executable")
    with zipfile.ZipFile(asset(src/"android",APK)) as z:
        require(z.testzip() is None and {"classes.dex","AndroidManifest.xml"}<=set(z.namelist()), "Invalid APK")
    with asset(src/"linux",DEB).open("rb") as stream:
        require(stream.read(8)==b"!<arch>\n", "Not a Debian package")
    out.mkdir()
    for file in FILES:
        root=apple if file in (MAC,IPA) else src/"android" if file==APK else src/"linux" if file==DEB else win
        shutil.copyfile(guide if file==GUIDE else asset(root,file),out/file)
    (out/"SHA256SUMS").write_text("".join(f"{digest(out/f)}  {f}\n" for f in FILES),encoding="ascii")


if __name__=="__main__":
    prepare(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
