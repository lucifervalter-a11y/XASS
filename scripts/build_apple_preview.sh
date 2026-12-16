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
out=$(mktemp -d "$root/artifacts/Apple-0.22.0.XXXXXX")
echo "Сборка: $out"
package="$root/status_agents/macos"
swift test --package-path "$package" --scratch-path "$out/mac-build"
swift build -c release --package-path "$package" --scratch-path "$out/mac-build" --product XASSMacStatus
macbin=$(swift build -c release --package-path "$package" --scratch-path "$out/mac-build" --show-bin-path)
macapp="$out/XASS.app"
mkdir -p "$macapp/Contents/MacOS" "$macapp/Contents/Resources" "$out/XASS.iconset"
cp "$macbin/XASSMacStatus" "$macapp/Contents/MacOS/XASSMacStatus"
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

bash ios/prepare.sh
sim=$(xcrun simctl list devices available --json | python3 -c 'import json,sys
data=json.load(sys.stdin)["devices"]
candidates=[d for rt,devices in data.items() if "iOS-" in rt and int(rt.split("iOS-")[-1].split("-")[0])>=17 for d in devices if d["name"].startswith("iPhone")]
if not candidates: sys.exit("Добавьте iPhone Simulator с iOS 17 или новее в Xcode.")
print(candidates[-1]["udid"])')
common=(-project "$root/ios/XASS.xcodeproj" -scheme XASS -derivedDataPath "$out/DerivedData" CODE_SIGNING_ALLOWED=NO)
xcodebuild test "${common[@]}" -destination "platform=iOS Simulator,id=$sim" \
  -parallel-testing-enabled NO -resultBundlePath "$out/Tests.xcresult" 2>&1 | tee "$out/testing.log"
xcodebuild build "${common[@]}" -destination 'generic/platform=iOS' -configuration Release \
  CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" 2>&1 | tee "$out/iphone.log"
mkdir -p "$out/Payload"
ditto "$out/DerivedData/Build/Products/Release-iphoneos/XASS.app" "$out/Payload/XASS.app"
cd "$out"
ditto -c -k --sequesterRsrc --keepParent Payload XASS-0.22.0-unsigned.ipa
python3 -c 'import plistlib, zipfile
with zipfile.ZipFile("XASS-0.22.0-unsigned.ipa") as z:
    for root,expected in [("Payload/XASS.app","app.xass.mobile"), ("Payload/XASS.app/PlugIns/XASSWidgets.appex","app.xass.mobile.widgets")]:
        p=plistlib.loads(z.read(root+"/Info.plist"))
        if p.get("CFBundleIdentifier")!=expected or p.get("CFBundleShortVersionString")!="0.22.0" or p.get("CFBundleVersion")!="7" or "iPhoneOS" not in p["CFBundleSupportedPlatforms"]:
            raise SystemExit("Incorrect application or widget version")
        z.getinfo(root+"/"+p["CFBundleExecutable"])'
shasum -a 256 XASS-0.22.0-unsigned.ipa XASS-0.22.0-local-macOS.zip > SHA256SUMS
shasum -a 256 -c SHA256SUMS
echo "Готово: $out. Для установки IPA подпишите приложение и виджет. macOS: локальная ad-hoc подпись, без нотарификации."
