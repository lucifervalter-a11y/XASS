"""Pack only Apple client source inputs and tests, without a remote push."""
from pathlib import Path
import hashlib
import json
import plistlib
import re
import sys
import zipfile


ROOT = Path(__file__).resolve().parents[1]
ALLOW = re.compile(
    r'(?:ios/(?:project\.yml|prepare\.sh|README\.md|UNSIGNED\.md|(?:Sources|Tests|UITests|Shared|Widgets)/'
    r'[A-Za-z0-9_+-]+\.(?:swift|m|h)|Resources/Assets\.xcassets/(?:AppIcon\.appiconset/|XASSBrand\.imageset/)?Contents\.json)'
    r'|status_agents/macos/(?:Package\.swift|PreviewInfo\.plist|(?:Tests|Sources)/XASSMacStatus(?:Tests)?/[A-Za-z0-9_+-]+\.swift)'
    r'|assets/xass-app-icon-source\.png|scripts/build_apple_preview\.sh|APPLE-PREVIEW\.md)'
)
REQUIRED = {
    "ios/project.yml", "ios/prepare.sh", "ios/Sources/XASSApp.swift", "ios/Tests/XAIPSTests.swift",
    "ios/Sources/NativePublishProjects.swift","ios/Sources/NativeExchange.swift","ios/Sources/NativeExchangeView.swift",
    "ios/Sources/XASS-Bridging-Header.h", "ios/Sources/DownloadTaskFactory.m",
    "ios/Resources/Assets.xcassets/AppIcon.appiconset/Contents.json","ios/Resources/Assets.xcassets/XASSBrand.imageset/Contents.json",
    "status_agents/macos/Package.swift","status_agents/macos/PreviewInfo.plist",
    "status_agents/macos/Sources/XASSMacStatus/XASSMacStatusApp.swift",
    "status_agents/macos/Sources/XASSMacStatus/MacLibrary.swift","status_agents/macos/Tests/XASSMacStatusTests/StatusAgentTests.swift",
    "assets/xass-app-icon-source.png","scripts/build_apple_preview.sh","APPLE-PREVIEW.md"
}


def collect():
    names = {}
    files = [ROOT / f for f in ("assets/xass-app-icon-source.png","scripts/build_apple_preview.sh","APPLE-PREVIEW.md")]
    for folder in ("ios","status_agents/macos"):
        files.extend(p for p in (ROOT / folder).rglob("*") if p.is_file())
    for path in sorted(files):
        name = path.relative_to(ROOT).as_posix()
        if not ALLOW.fullmatch(name):
            if name.endswith((".swift",".m",".h")) and "/.build/" not in name and "/build/" not in name:
                raise ValueError(f"review unexpected source {name}")
            continue
        if path.is_symlink() or path.resolve()!=path or not path.is_file():
            raise ValueError("unexpected link or absent source")
        data = path.read_bytes()
        if not name.endswith(".png"):
            data = data.replace(b"\r\n",b"\n")
            if re.search(rb"-----BEGIN [^\n]+PRIVATE KEY-----|[0-9]{7,12}:[a-zA-Z0-9_-]{33,}|gh[pousr]_[a-zA-Z0-9_]{28,}",data):
                raise ValueError(f"review sensitive value in {name}")
        if name.endswith(".json"): json.loads(data)
        if name.endswith(".plist"): plistlib.loads(data)
        names[name] = data
    if REQUIRED-set(names): raise ValueError(sorted(REQUIRED-set(names)))
    return names


def pack(dest):
    names=collect()
    dest.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(dest,"x") as archive:
        for name,data in names.items():
            item=zipfile.ZipInfo("XASS-Apple/"+name)
            item.create_system=3
            item.compress_type=zipfile.ZIP_DEFLATED
            item.external_attr=(0o100755 if name.endswith(".sh") else 0o100644)<<16
            archive.writestr(item,data)
    with zipfile.ZipFile(dest) as archive:
        if archive.testzip() is not None or len(archive.namelist())!=len(names):
            raise ValueError("archive integrity check")
        for name,data in names.items():
            if archive.read("XASS-Apple/"+name)!=data: raise ValueError("source mismatch")
    print(dest.name,len(names),"files",hashlib.sha256(dest.read_bytes()).hexdigest())


if __name__=="__main__":
    pack(Path(sys.argv[1]))
