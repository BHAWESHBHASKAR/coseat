#!/bin/sh
# Build coseat.app: the menu-bar app, its icon, and a signature.
#
#   scripts/macos/bundle.sh             build dist/coseat.app
#   scripts/macos/bundle.sh --install   also copy it to /Applications
#
# Signs with CODESIGN_IDENTITY, else the first Developer ID Application identity, else ad hoc.
# A stable identity keeps the microphone and accessibility permissions across rebuilds.
# No hardened runtime: it would need an audio-input entitlement and gains nothing locally.
# If COSEAT_MODELS is set, the app is told where the voice model is (it has no environment
# when started from Finder).
set -eu

root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
version=$(sed -n 's/^version = "\(.*\)"/\1/p' Cargo.toml | head -1)

cargo build --release -p coseat-app

app="$root/dist/coseat.app"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp target/release/coseat "$app/Contents/MacOS/coseat"

# Icon from the logo.
iconset=$(mktemp -d)/coseat.iconset
mkdir -p "$iconset"
for size in 16 32 128 256 512; do
	rsvg-convert -w $size -h $size assets/logo.svg -o "$iconset/icon_${size}x${size}.png"
	rsvg-convert -w $((size * 2)) -h $((size * 2)) assets/logo.svg -o "$iconset/icon_${size}x${size}@2x.png"
done
iconutil -c icns "$iconset" -o "$app/Contents/Resources/coseat.icns"
rm -rf "$(dirname "$iconset")"

cat >"$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleExecutable</key><string>coseat</string>
	<key>CFBundleIdentifier</key><string>com.coseat.app</string>
	<key>CFBundleName</key><string>coseat</string>
	<key>CFBundleDisplayName</key><string>coseat</string>
	<key>CFBundleIconFile</key><string>coseat</string>
	<key>CFBundlePackageType</key><string>APPL</string>
	<key>CFBundleShortVersionString</key><string>$version</string>
	<key>CFBundleVersion</key><string>$version</string>
	<key>LSMinimumSystemVersion</key><string>13.0</string>
	<key>LSUIElement</key><true/>
	<key>NSHighResolutionCapable</key><true/>
	<key>NSMicrophoneUsageDescription</key><string>coseat listens when you hold its shortcut, so you can ask it things and dictate.</string>
</dict>
</plist>
EOF

identity=${CODESIGN_IDENTITY:-$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/.*"\(Developer ID Application:[^"]*\)".*/\1/p' | head -1)}
codesign --force --timestamp=none --sign "${identity:--}" "$app"
codesign --verify --strict "$app"
echo "built $app (signed by ${identity:-ad hoc})"

if [ -n "${COSEAT_MODELS:-}" ]; then
	prefs="$HOME/Library/Application Support/coseat/prefs.json"
	mkdir -p "$(dirname "$prefs")"
	python3 - "$prefs" "$COSEAT_MODELS" <<'PY'
import json, sys, os
path, models = sys.argv[1], sys.argv[2]
prefs = json.load(open(path)) if os.path.exists(path) else {}
prefs["models"] = models
json.dump(prefs, open(path, "w"), indent=2)
PY
	echo "voice model: $COSEAT_MODELS"
fi

if [ "${1:-}" = "--install" ]; then
	rm -rf /Applications/coseat.app
	cp -R "$app" /Applications/coseat.app
	echo "installed /Applications/coseat.app"
fi
