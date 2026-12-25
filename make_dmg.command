#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "ERROR: DMG creation requires macOS and Apple's hdiutil."
  exit 1
fi
APP="$ROOT/dist/WireSense.app"
if [[ ! -d "$APP" ]]; then
  echo "WireSense.app was not found. Building it first..."
  ./build_mac_app.command
fi

OUT="$ROOT/WireSense-Installer.dmg"
WORK="$(mktemp -d)"
STAGE="$WORK/stage"
MOUNT="$WORK/mount"
RW_DMG="$WORK/WireSense-rw.dmg"
mkdir -p "$STAGE/.background" "$MOUNT"
cleanup() {
  hdiutil detach "$MOUNT" -quiet >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

ditto "$APP" "$STAGE/WireSense.app"
ln -s /Applications "$STAGE/Applications"
cp "$ROOT/dmg-assets/dmg-background.png" "$STAGE/.background/background.png"
# Include the full documentation alongside the installer, not just inside the app.
for doc in README.md DISCLAIMER.md TRAINING_ARCHITECTURE.md; do
  if [[ -f "$ROOT/$doc" ]]; then cp "$ROOT/$doc" "$STAGE/$doc"; fi
done
cat > "$STAGE/Quick Start.txt" <<'TXT'
WIRESENSE — MAC INSTALLER

1. Drag WireSense.app onto the Applications shortcut in this window.
2. Eject the WireSense disk image.
3. Open WireSense from Applications, Spotlight, or the Dock.
4. Choose Built-in MLX for local Apple Silicon inference, or FastAPI Server
   to connect to a separately running WireSense server.
5. Read README.md for setup, operation and troubleshooting.
6. Read DISCLAIMER.md before relying on any analysis; training details are in
   TRAINING_ARCHITECTURE.md.

FIRST MODEL RUN
The first Built-in MLX analysis downloads the selected model weights and needs
an internet connection. Later analyses can run locally. Model weights are
stored in your user cache; they are not inside this installer.

OPTIONAL MODEL TRAINING
Open WireSense > Training. Use Set up MLX training to create a separate
training environment. Scraped articles remain pending until human-approved.
Approved threat-intelligence articles and reviewed packet feedback train
separate candidate adapters. Neither candidate is activated automatically.

SECURITY NOTE
WireSense analyzes imported packet metadata offline. An anomaly is a reason to
review traffic, not proof of malicious activity.
TXT

SIZE_MB=$(( $(du -sm "$STAGE" | awk '{print $1}') + 180 ))
hdiutil create -quiet -size "${SIZE_MB}m" -fs HFS+ -volname "WireSense" -type UDIF -layout SPUD "$RW_DMG"
hdiutil attach -quiet -readwrite -noverify -noautoopen -mountpoint "$MOUNT" "$RW_DMG"
ditto "$STAGE" "$MOUNT"
sync

# Finder cosmetics are best-effort; failure here never blocks the installer.
/usr/bin/osascript <<APPLESCRIPT || echo "Finder window styling skipped; the installer DMG is still valid."
tell application "Finder"
  activate
  open (POSIX file "$MOUNT" as alias)
  delay 2
  try
    set dmgWindow to front window
    set current view of dmgWindow to icon view
    set toolbar visible of dmgWindow to false
    set statusbar visible of dmgWindow to false
    set bounds of dmgWindow to {120, 100, 900, 650}
    set viewOptions to icon view options of dmgWindow
    set icon size of viewOptions to 112
    set text size of viewOptions to 13
    try
      set background picture of viewOptions to (POSIX file "$MOUNT/.background/background.png" as alias)
    end try
    set position of item "WireSense.app" of dmgWindow to {240, 260}
    set position of item "Applications" of dmgWindow to {620, 260}
    set position of item "Quick Start.txt" of dmgWindow to {430, 450}
    update dmgWindow without registering applications
    delay 2
    close dmgWindow
  end try
end tell
APPLESCRIPT

sync
hdiutil detach "$MOUNT" -quiet
hdiutil convert "$RW_DMG" -quiet -format UDZO -imagekey zlib-level=9 -o "$OUT"
echo "Created installer: $OUT"
