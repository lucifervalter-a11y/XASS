#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
# Resize only the existing XASS artwork; no replacement artwork or network fetch.
sips -s format png -z 1024 1024 ../assets/xass-app-icon-source.png --out Resources/Assets.xcassets/AppIcon.appiconset/Icon.png >/dev/null
cp Resources/Assets.xcassets/AppIcon.appiconset/Icon.png Resources/Assets.xcassets/XASSBrand.imageset/Brand.png
# Pinned, read-only dependency for foreground video. Keep the binary out of
# Git, and copy its redistribution notice into the application bundle.
mkdir -p Generated
framework=Generated/WebRTC-M154.xcframework.zip
if [[ ! -e "$framework" ]]; then
  tmp=$(mktemp "Generated/xass-rtc.XXXXXXXX")
  curl --proto '=https' --proto-redir '=https' -fLsS --max-time 180 --retry 2 \
    'https://github.com/stasel/WebRTC/releases/download/154.0.0/WebRTC-M154.xcframework.zip' -o "$tmp"
  echo "a2bcdda93578c82452ceb6e49d54a2746e1bcb4caf7c2fa601ffac8028b58c16  $tmp" | shasum -a 256 -c -
  mv "$tmp" "$framework"
fi
echo "a2bcdda93578c82452ceb6e49d54a2746e1bcb4caf7c2fa601ffac8028b58c16  $framework" | shasum -a 256 -c -
ditto -x -k "$framework" Generated
cp Generated/WebRTC.xcframework/LICENSE Generated/WebRTC-LICENSE.txt
xcodegen generate --spec project.yml
