#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -f "${ROOT}/src/ally_companion/__main__.py" ]; then
  echo "Ally Companion files were not found. Extract the full .zip folder before running Install Mac App."
  if [ -t 0 ] && [ "${ALLY_COMPANION_NONINTERACTIVE:-0}" != "1" ]; then
    read -r -p "Press Return to close..."
  fi
  exit 1
fi

export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="${ROOT}/src"

find_python() {
  local cand
  for cand in \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.10/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
    "${HOME}/.local/share/ally-companion/venv/bin/python" \
    /opt/anaconda3/bin/python3 \
    "${HOME}/miniforge3/bin/python3" \
    "${HOME}/miniconda3/bin/python3" \
    "${HOME}/anaconda3/bin/python3" \
    "${HOME}/.pyenv/shims/python3" \
    "$(command -v python3 2>/dev/null || true)"; do
    # On a Mac without developer tools, this one only opens a window that offers to install them.
    if [ "$cand" = /usr/bin/python3 ] && ! /usr/bin/xcode-select -p >/dev/null 2>&1; then continue; fi
    if [ -n "$cand" ] && [ -x "$cand" ]; then
      if "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
        echo "$cand"
        return 0
      fi
    fi
  done
  return 1
}

interactive() {
  [ -t 0 ] && [ "${ALLY_COMPANION_NONINTERACTIVE:-0}" != "1" ]
}

TARGET_APPS_DIR="${ALLY_COMPANION_MAC_APPS_DIR:-${HOME}/Applications}"
LSREGISTER_BIN="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

if PY="$(find_python)"; then
  APP="${TARGET_APPS_DIR}/Ally Companion.app"
  echo "Installing Ally Companion. Keep this window open until it says it is finished."
  echo ""
  if ! "$PY" -m ally_companion install-mac-app --plain-text --output "$TARGET_APPS_DIR" "$@"; then
    echo ""
    echo "Ally Companion was not installed. If you had it before, that copy still works."
    if interactive; then
      read -r -p "Press Return to close..."
    fi
    exit 1
  fi
  if [ "${ALLY_COMPANION_SKIP_LSREGISTER:-0}" != "1" ] && [ -x "$LSREGISTER_BIN" ] && [ -d "$APP" ]; then
    "$LSREGISTER_BIN" -f "$APP" >/dev/null 2>&1 || true
  fi
  echo ""
  if pgrep -f "ally_companion web --app" >/dev/null 2>&1; then
    echo "Ally Companion is open right now. Quit it and open it again to use this version."
    if interactive; then
      read -r -p "Press Return to finish..."
    fi
  elif interactive; then
    read -r -p "Press Return to open Ally Companion now..."
    open "$APP" || echo "It did not open by itself. Press Command + Space, type Ally Companion, and press Return."
  fi
  echo "Finished. You can close this window."
  exit 0
fi

echo "Python 3.10 or newer is required on macOS (macOS built-in Python 3.9 is older than 3.10)."
echo "Install Python from https://www.python.org/downloads/ or run: brew install python"
if interactive; then
  read -r -p "Press Return to close..."
fi
exit 1
