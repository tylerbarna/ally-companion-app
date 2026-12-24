#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -f "${ROOT}/src/ally_companion/__main__.py" ]; then
  echo "Ally Companion files were not found. Extract the full .zip folder before launching."
  read -r -p "Press Enter to close..."
  exit 1
fi

export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="${ROOT}/src"

find_python() {
  # This copy of Python can open the app in its own window; any other one uses a browser window.
  local own="${HOME}/.local/share/ally-companion/venv/bin/python"
  if [ -x "$own" ] && "$own" -c "import sys, importlib.util as u; raise SystemExit(0 if sys.version_info >= (3, 10) and u.find_spec('webview') else 1)" >/dev/null 2>&1; then
    echo "$own"
    return 0
  fi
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

# If the computer went off in the middle of an update, the earlier version's own copy goes on with it: it opens the
# new version once more, and brings the earlier one back if that does not start. See update_helper.py.
finish_cut_off_update() {
  local work="$1" py="$2" unfinished='"state": *"(replacing|starting)"'
  local helper="${work}/helper/ally_companion/__main__.py"
  if [ -n "${ALLY_COMPANION_UPDATE_RESUMED:-}" ] || [ ! -f "$helper" ]; then return 1; fi
  if ! grep -Eqs "$unfinished" "${work}/plan.json"; then return 1; fi
  case "$(ps -axwwo command= 2>/dev/null)" in *"$helper"*) return 1 ;; esac  # it is at work right now
  export ALLY_COMPANION_UPDATE_RESUMED=1
  env -u PYTHONPATH "$py" "$helper" --internal-finish-update || true
  ! grep -Eqs "$unfinished" "${work}/plan.json"
}

if PY="$(find_python)"; then
  if finish_cut_off_update "$(cd "$ROOT" && pwd -P)/.ally-companion-update" "$PY"; then exit 0; fi
  exec "$PY" -m ally_companion web --app "$@"
fi

echo "Python 3.10 or newer is required on macOS (macOS built-in Python 3.9 is older than 3.10)."
echo "Install Python from https://www.python.org/downloads/ or run: brew install python"
read -r -p "Press Enter to close..."
exit 1
