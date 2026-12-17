#!/bin/bash
# Local Mac build only. Never publish, sign into an account or update a device.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
[ "$(uname -s)" = Darwin ] || { echo "Для сборки нужен macOS с Xcode."; exit 2; }
for tool in xcrun xcodebuild xcodegen swift python3 sips iconutil codesign ditto; do
  command -v "$tool" >/dev/null || { echo "Не установлен $tool"; exit 2; }
done
mkdir -p "$root/artifacts"
step=${1:-all}
case "$step" in
  all) out=$(mktemp -d "$root/artifacts/Apple-0.22.0.XXXXXX") ;;
  mac|unit|ui|device)
    [ "${GITHUB_ACTIONS:-}" = true ] || exit 2
    out="$root/artifacts/Apple-run"
    mkdir -p "$out" ;;
  *) exit 2 ;;
esac
echo "Сборка: $out"

# These jobs only use built-in fixtures. Publish test and file identifiers,
# never assertion values, credentials, response bodies or full logs.
diagnose() {
  python3 - "$1" "$2" <<'PY'
import os, re, sys
step=sys.argv[2]
with open(sys.argv[1], errors="replace") as data:
    lines=data.readlines()
items={}
for line in lines:
    if "error:" in line or "failed" in line:
        loc=re.search(r"([a-zA-Z0-9+_-]+\.(?:swift|m|h)):(\d+)", line)
        test=re.search(r"([a-zA-Z0-9_]+Tests)[ .](test[a-zA-Z0-9_]+)",line)
        name=(test[1]+"."+test[2]) if test else ""
        if loc: name+=(" "+loc[1]+":"+loc[2])
        tab=re.search(r"tab-selection-(home|music|site|tools|weather|other)\b", line)
        if test and tab: name+=" (tab: "+tab[1]+")"
        if loc and not test:
            # Only compile diagnostics from this public checkout. Assertions
            # and process logs may contain unrelated runtime information.
            for signature in ("no member named", "use of undeclared identifier", "cannot find",
                              "incorrect argument", "type of expression", "cannot convert", "no such module",
                              "no visible @interface", "not a member", "has no member", "ambiguous",
                              "not found", "missing argument", "initialization", "cannot infer",
                              "is unavailable", "does not conform"):
                if signature.lower() in line.lower():
                    name += " (" + signature + ")"
                    break
        if name and (loc or test): items[name.strip()]=None
for label in list(items)[:30] or ["No failing test identified; see Xcode build log"]:
    prefix="::error::" if os.environ.get("GITHUB_ACTIONS")=="true" else ""
    print(prefix+step+": "+label)
PY
  exit 1
}
if [[ "$step" == all || "$step" == mac ]]; then
package="$root/status_agents/macos"
swift test --package-path "$package" --scratch-path "$out/mac-build"
for arch in arm64 x86_64; do
  options=(-c release --package-path "$package" --scratch-path "$out/mac-$arch" --triple "$arch-apple-macosx13.0")
  swift build "${options[@]}" --product XASSMacStatus
  macbin=$(swift build "${options[@]}" --show-bin-path)
  cp "$macbin/XASSMacStatus" "$out/XASS-$arch"
done
macapp="$out/XASS.app"
mkdir -p "$macapp/Contents/MacOS" "$macapp/Contents/Resources" "$out/XASS.iconset"
lipo -create "$out/XASS-arm64" "$out/XASS-x86_64" -output "$macapp/Contents/MacOS/XASSMacStatus"
architectures="$(lipo -archs "$macapp/Contents/MacOS/XASSMacStatus")"
[[ " $architectures " == *" arm64 "* && " $architectures " == *" x86_64 "* ]] || exit 1
cp "$package/PreviewInfo.plist" "$macapp/Contents/Info.plist"
plutil -lint "$macapp/Contents/Info.plist"
for edge in 16 32 128 256 512; do
  for scale in 1 2; do
    size=$((edge * scale))
    name="icon_${edge}x${edge}"
    if [ "$scale" = 2 ]; then name="$name@2x"; fi
    sips -s format png -z "$size" "$size" assets/xass-app-icon-source.png --out "$out/XASS.iconset/$name.png" >/dev/null
  done
done
iconutil -c icns "$out/XASS.iconset" -o "$macapp/Contents/Resources/XASS.icns"
codesign --force --sign - --timestamp=none "$macapp"
codesign --verify --strict "$macapp"
ditto -c -k --sequesterRsrc --keepParent "$macapp" "$out/XASS-0.22.0-local-macOS.zip"
fi
if [[ "$step" == all || "$step" == unit ]]; then
bash ios/prepare.sh
fi
if [[ "$step" == all || "$step" == unit || "$step" == ui ]]; then
sim=$(xcrun simctl list devices available --json | python3 -c 'import json,sys
data=json.load(sys.stdin)["devices"]
candidates=[d for rt,devices in data.items() if "iOS-" in rt and int(rt.split("iOS-")[-1].split("-")[0])>=17 for d in devices if d["name"].startswith("iPhone")]
if not candidates: sys.exit("Добавьте iPhone Simulator с iOS 17 или новее в Xcode.")
phones=[d for d in candidates if d["name"] in ("iPhone 17","iPhone 16","iPhone 15")]
print((phones or candidates)[-1]["udid"])')
fi
common=(-project "$root/ios/XASS.xcodeproj" -scheme XASS -derivedDataPath "$out/DerivedData" CODE_SIGNING_ALLOWED=NO)
if [[ "$step" == all || "$step" == unit ]]; then
  xcodebuild test "${common[@]}" -destination "platform=iOS Simulator,id=$sim" \
    -only-testing:XASSTests -parallel-testing-enabled NO -resultBundlePath "$out/Unit.xcresult" \
    2>&1 | tee "$out/unit.log" || diagnose "$out/unit.log" Unit
fi
if [[ "$step" == all || "$step" == ui ]]; then
  ui_status=0
  xcodebuild test "${common[@]}" -destination "platform=iOS Simulator,id=$sim" \
    -retry-tests-on-failure -test-iterations 2 \
    -only-testing:XASSUITests -parallel-testing-enabled NO -resultBundlePath "$out/UI.xcresult" \
    2>&1 | tee "$out/ui.log" || ui_status=$?
  # Keep the first failure visible even if the simulator recovers. Print
  # only source identifiers, bounded enum labels and synthetic test names.
  python3 - "$out/ui.log" "$out/UI.xcresult" <<'PY'
import json, os, re, subprocess, sys
from pathlib import Path
lines = Path(sys.argv[1]).read_text(errors='replace').splitlines()
labels = set()
where = re.compile(r'\b([A-Za-z0-9_]+\.swift):([0-9]+)\b')
stage = re.compile(r'\b(?:exchange-(?:entry|hit|route|create|field)|fixture-(?:mini|home|foreground)|tab-selection-(?:home|music|site|tools|weather|other))\b')
test = re.compile(r'\b(\w+Tests)[ ./](test\w+)')
def summarize(line, name=''):
    source = where.search(line)
    checkpoint = stage.search(line)
    method = test.search(name or line)
    label = method[1]+'.'+method[2] if method else ''
    if source: label += ' '+source[1]+':'+source[2]
    if checkpoint: label += ' '+checkpoint[0]
    for key in ('XCTAssertTrue','XCTAssertFalse','XCTAssertEqual','XCTAssertLessThanOrEqual',
                'failed to launch','crashed','timed out','interrupted','multiple matching',
                'Failed to get matching','no matches','not hittable','Failed to tap','Failed to scroll',
                'failed to synthesize','not found','stalled','exited','Failed to get snapshot','idle'):
        if key.lower() in line.lower():
            label+=' '+key
            break
    if label.strip(): labels.add(label.strip())
for line in lines:
    if 'error:' in line or ' failed' in line:
        summarize(line)
try:
    raw=subprocess.run(['xcrun','xcresulttool','get','test-results','summary','--path',sys.argv[2]],
                       check=True,capture_output=True,timeout=40)
    summary=json.loads(raw.stdout)
    for issue in summary.get("testFailures",[]):
        summarize(str(issue.get('failureText','')),str(issue.get('testIdentifierString','')))
    for key in ('totalTestCount','passedTests','failedTests','skippedTests','expectedFailures'):
        if type(summary.get(key)) is int: print("::notice::UI "+key+"="+str(summary[key]))
except (OSError,ValueError,TypeError,AttributeError,subprocess.SubprocessError):
    print("::warning::Xcode UI summary unavailable")
for label in sorted(labels)[:32]: print("::warning::UI attempt: "+label)
PY
  if [[ "$ui_status" != 0 ]]; then diagnose "$out/ui.log" UI; fi
fi
if [[ "$step" == all || "$step" == device ]]; then
xcodebuild build "${common[@]}" -destination 'generic/platform=iOS' -configuration Release \
  CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" 2>&1 | tee "$out/iphone.log" || diagnose "$out/iphone.log" Device
mkdir -p "$out/Payload"
ditto "$out/DerivedData/Build/Products/Release-iphoneos/XASS.app" "$out/Payload/XASS.app"
cd "$out"
ditto -c -k --sequesterRsrc --keepParent Payload XASS-0.22.0-unsigned.ipa
python3 -c 'import plistlib, zipfile
with zipfile.ZipFile("XASS-0.22.0-unsigned.ipa") as z:
    for root,expected in [("Payload/XASS.app","app.xass.mobile"), ("Payload/XASS.app/PlugIns/XASSWidgets.appex","app.xass.mobile.widgets")]:
        p=plistlib.loads(z.read(root+"/Info.plist"))
        if p.get("CFBundleIdentifier")!=expected or p.get("CFBundleShortVersionString")!="0.22.0" or p.get("CFBundleVersion")!="8" or "iPhoneOS" not in p["CFBundleSupportedPlatforms"]:
            raise SystemExit("Incorrect application or widget version")
        z.getinfo(root+"/"+p["CFBundleExecutable"])
    z.getinfo("Payload/XASS.app/Frameworks/WebRTC.framework/WebRTC")
    z.getinfo("Payload/XASS.app/WebRTC-LICENSE.txt")'
shasum -a 256 XASS-0.22.0-unsigned.ipa XASS-0.22.0-local-macOS.zip > SHA256SUMS
shasum -a 256 -c SHA256SUMS
echo "Готово: $out. Для установки IPA подпишите приложение и виджет. macOS: локальная ad-hoc подпись, без нотарификации."
fi
