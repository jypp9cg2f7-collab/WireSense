#!/bin/bash
set -euo pipefail

if [[ "$(uname -s)" != "Darwin" || "$(uname -m)" != "arm64" ]]; then
  echo "WireSense MLX training setup requires macOS on Apple Silicon (M1 or later)."
  exit 1
fi

APP_SUPPORT="$HOME/Library/Application Support/WireSense"
VENV="$APP_SUPPORT/venvs/mlx-training"
mkdir -p "$APP_SUPPORT/venvs"
chmod 700 "$APP_SUPPORT" "$APP_SUPPORT/venvs" 2>/dev/null || true

PYTHON=""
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
     "$candidate" -c 'import sys, platform; raise SystemExit(sys.version_info < (3, 11) or platform.machine() != "arm64")' >/dev/null 2>&1; then
    PYTHON="$candidate"
    break
  fi
done

if [[ -z "$PYTHON" ]]; then
  echo "Python 3.11+ for Apple Silicon was not found. Install the Apple Silicon macOS package from python.org, then retry."
  exit 1
fi

if [[ ! -x "$VENV/bin/python" ]]; then
  "$PYTHON" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --upgrade pip wheel
"$VENV/bin/python" -m pip install --upgrade 'mlx-lm[train]>=0.25.2'
"$VENV/bin/python" -c 'import mlx, mlx_lm; print("MLX training environment ready")'
chmod -R go-rwx "$APP_SUPPORT/venvs" 2>/dev/null || true

echo
echo "WireSense MLX training environment is ready."
echo "Python path: $VENV/bin/python"
echo "Paste this path into the Training page's Python environment field."
