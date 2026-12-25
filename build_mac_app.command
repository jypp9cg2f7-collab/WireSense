#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "ERROR: Build WireSense.app on your Mac. PyInstaller must run on macOS to create a real .app bundle."
  exit 1
fi
if [[ "$(uname -m)" != "arm64" ]]; then
  echo "ERROR: This build is for Apple Silicon Macs (M1/M2/M3/M4)."
  exit 1
fi

# Prefer a Tkinter-capable Python 3.11+ interpreter. The old CyberAI venv may lack Tkinter, so skip it if so.
# discover newer interpreters commonly installed by python.org or Homebrew.
if [[ -z "${PYTHON:-}" ]]; then
  for candidate in \
    "$HOME/cyber-ai/.venv/bin/python" \
    /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    "$(command -v python3.14 2>/dev/null || true)" \
    "$(command -v python3.13 2>/dev/null || true)" \
    "$(command -v python3.12 2>/dev/null || true)" \
    "$(command -v python3.11 2>/dev/null || true)" \
    "$(command -v python3 2>/dev/null || true)"; do
    if [[ -n "$candidate" && -x "$candidate" ]] && \
       "$candidate" -c 'import sys, tkinter; raise SystemExit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
      PYTHON="$candidate"
      break
    fi
  done
fi

if [[ -z "${PYTHON:-}" ]]; then
  cat <<'EOF'
ERROR: Could not find Python 3.11 or newer.
Your existing project may already have it in ~/cyber-ai/.venv.
Check with: ~/cyber-ai/.venv/bin/python --version
Or install an Apple Silicon Python 3.11+ from python.org.
Then run: PYTHON="$HOME/cyber-ai/.venv/bin/python" ./build_mac_app.command
EOF
  exit 1
fi

"$PYTHON" - <<'PY'
import platform, sys
if sys.version_info < (3, 11):
    raise SystemExit(f"Python 3.11+ required; found {sys.version.split()[0]} at {sys.executable}")
if platform.machine() != "arm64":
    raise SystemExit(f"An Apple Silicon Python is required; this interpreter reports {platform.machine()} at {sys.executable}. Try the python.org macOS Apple Silicon installer.")
try:
    import tkinter
except Exception as exc:
    raise SystemExit(f"This Python does not include Tkinter: {exc}\\nInstall Python 3.11+ for Apple Silicon from python.org, then rerun.")
print("Using Python", sys.version.split()[0], "at", sys.executable, "on", platform.machine())
PY

if ! command -v sips >/dev/null 2>&1 || ! command -v iconutil >/dev/null 2>&1; then
  echo "ERROR: macOS sips and iconutil are required to create the app icon."
  exit 1
fi

BUILD_ENV="$ROOT/.build-venv"
if [[ ! -d "$BUILD_ENV" ]]; then
  "$PYTHON" -m venv "$BUILD_ENV"
fi
source "$BUILD_ENV/bin/activate"
python -m pip install --upgrade pip wheel
# Install inference/runtime dependencies only. Training tools remain in the
# project source folder and are not needed just to open the desktop app.
python -m pip install \
  "mlx-lm>=0.25.2" \
  "fastapi>=0.110" \
  "starlette>=1.3.1" \
  "pydantic>=2" \
  "platformdirs>=4" \
  "scapy>=2.8.0" \
  "python-multipart>=0.0.27" \
  "pyinstaller>=6.10" \
  "pyinstaller-hooks-contrib" \
  "requests>=2.31" \
  "beautifulsoup4>=4.12"

ICONSET="$ROOT/.build-icon/WireSense.iconset"
ICON_ICNS="$ROOT/.build-icon/WireSense.icns"
rm -rf "$ROOT/.build-icon"
mkdir -p "$ICONSET"
ICON_PNG="$ROOT/dmg-assets/wiresense-icon.png"
if [[ ! -f "$ICON_PNG" ]]; then
  echo "ERROR: Missing app icon: $ICON_PNG"
  exit 1
fi

make_icon() {
  local size="$1"; local file="$2"
  sips -s format png -z "$size" "$size" "$ICON_PNG" --out "$ICONSET/$file" >/dev/null
}
make_icon 16 icon_16x16.png
make_icon 32 icon_16x16@2x.png
make_icon 32 icon_32x32.png
make_icon 64 icon_32x32@2x.png
make_icon 128 icon_128x128.png
make_icon 256 icon_128x128@2x.png
make_icon 256 icon_256x256.png
make_icon 512 icon_256x256@2x.png
make_icon 512 icon_512x512.png
make_icon 1024 icon_512x512@2x.png
iconutil -c icns "$ICONSET" -o "$ICON_ICNS"

rm -rf "$ROOT/build" "$ROOT/dist/WireSense.app"
mkdir -p "$ROOT/dist"

NATIVE_SHELL="$ROOT/build/native/libWireSenseShell.dylib"
mkdir -p "$(dirname "$NATIVE_SHELL")"
xcrun swiftc -module-cache-path "$ROOT/build/native/cache" -target arm64-apple-macosx13.0 -emit-library -O \
  "$ROOT/WireSenseShell.swift" -o "$NATIVE_SHELL"

PYI=(
  --noconfirm --clean --windowed --onedir
  --name WireSense
  --icon "$ICON_ICNS"
  --osx-bundle-identifier "com.wiresense.desktop"
  --target-arch arm64
  --add-data "server.py:." \
  --add-data "threat_intel_training.py:." \
  --add-data "packet_feedback_training.py:." \
  --add-data "setup_training.command:." \
  --collect-all mlx \
  --collect-all mlx_lm \
  --collect-all transformers \
  --collect-all tokenizers \
  --collect-all sentencepiece \
  --collect-all huggingface_hub \
  --collect-all safetensors \
  --collect-all scapy \
  --collect-all fastapi \
  --collect-all pydantic \
  --collect-all requests \
  --collect-all bs4 \
  --hidden-import mlx.core \
  --hidden-import mlx_lm.generate \
  --hidden-import mlx_lm.utils \
  --hidden-import pydantic_core._pydantic_core \
  --hidden-import tkinter \
  --hidden-import _tkinter \
  --hidden-import html_scraper_train \
  --hidden-import requests \
  --hidden-import bs4
)

python -m PyInstaller "${PYI[@]}" wiresense_app.py
APP="$ROOT/dist/WireSense.app"
if [[ ! -d "$APP" ]]; then
  echo "ERROR: PyInstaller did not produce dist/WireSense.app. Check the build output above."
  exit 1
fi

# Keep application resources and user model data outside the read-only code area.
mkdir -p "$APP/Contents/Resources"
cp server.py "$APP/Contents/Resources/server.py"
mkdir -p "$APP/Contents/Frameworks"
cp "$NATIVE_SHELL" "$APP/Contents/Frameworks/libWireSenseShell.dylib"
ln -s ../Frameworks/libWireSenseShell.dylib "$APP/Contents/Resources/libWireSenseShell.dylib"
ADAPTER_SOURCE="$ROOT/adapters"
if [[ -d "$ADAPTER_SOURCE" ]]; then
  ditto "$ADAPTER_SOURCE" "$APP/Contents/Resources/adapters"
fi
if [[ -f html_scraper_train.py ]]; then
  cp html_scraper_train.py "$APP/Contents/Resources/html_scraper_train.py"
fi
if [[ -f threat_intel_training.py ]]; then
  cp threat_intel_training.py "$APP/Contents/Resources/threat_intel_training.py"
fi
if [[ -f packet_feedback_training.py ]]; then
  cp packet_feedback_training.py "$APP/Contents/Resources/packet_feedback_training.py"
fi
if [[ -f setup_training.command ]]; then
  cp setup_training.command "$APP/Contents/Resources/setup_training.command"
  chmod 700 "$APP/Contents/Resources/setup_training.command"
fi
# Keep the operating guide, training architecture and disclaimer accessible
# from the installed app's Resources folder as well as in the source bundle.
for doc in README.md DISCLAIMER.md TRAINING_ARCHITECTURE.md; do
  if [[ -f "$doc" ]]; then
    cp "$doc" "$APP/Contents/Resources/$doc"
  fi
done

INFO="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName WireSense" "$INFO" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string WireSense" "$INFO"
/usr/libexec/PlistBuddy -c "Set :CFBundleName WireSense" "$INFO" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString 1.0.0" "$INFO" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion 1" "$INFO" 2>/dev/null || true

# Ad-hoc signing is suitable for a locally built app, but is not Developer ID
# signing or Apple notarization for public distribution.
if command -v codesign >/dev/null 2>&1; then
  codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || echo "Note: ad-hoc signing skipped; macOS may ask you to Control-click > Open on first launch."
fi

cat <<EOF

SUCCESS: Created a real macOS app bundle:
  $APP

You can now:
  1. Open the dist folder in Finder.
  2. Drag WireSense.app into Applications.
  3. Launch WireSense from Applications, Spotlight, or the Dock.

The app bundles Python and its installed libraries. The 3B model weights are
still downloaded the first time Built-in MLX is used; later runs can be local.
To make an installer DMG, run: ./make_dmg.command

EOF
