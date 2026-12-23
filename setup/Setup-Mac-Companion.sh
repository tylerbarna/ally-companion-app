#!/usr/bin/env bash
# Generates an OpenSSH pairing key on macOS for Ally Companion Remote Mode.
# Saves handheld-key.pub.txt to ~/Desktop, copies the public key to the clipboard,
# and optionally writes a Host ally-companion block into ~/.ssh/config (with .bak backup).

set -euo pipefail

HANDHELD_HOST=""
HANDHELD_USER=""
NON_INTERACTIVE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)
      if [[ $# -lt 2 ]]; then
        echo "Error: --host requires a handheld IP or hostname argument." >&2
        exit 1
      fi
      HANDHELD_HOST="$2"
      shift 2
      ;;
    --user)
      if [[ $# -lt 2 ]]; then
        echo "Error: --user requires a Windows username argument." >&2
        exit 1
      fi
      HANDHELD_USER="$2"
      shift 2
      ;;
    --non-interactive)
      NON_INTERACTIVE=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--host <handheld_ip>] [--user <windows_username>] [--non-interactive]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

strip_outer_quotes() {
  local val="$1"
  val="${val#"${val%%[![:space:]]*}"}"
  val="${val%"${val##*[![:space:]]}"}"
  if [[ ${#val} -ge 2 ]]; then
    if [[ ( "${val:0:1}" == '"' && "${val: -1}" == '"' ) || ( "${val:0:1}" == "'" && "${val: -1}" == "'" ) ]]; then
      val="${val:1:${#val}-2}"
      val="${val#"${val%%[![:space:]]*}"}"
      val="${val%"${val##*[![:space:]]}"}"
    fi
  fi
  printf '%s' "$val"
}

assert_safe_ssh_token() {
  local raw="$1"
  local label="$2"
  local allow_spaces="${3:-0}"
  local clean
  clean="$(strip_outer_quotes "$raw")"
  if [[ -z "$clean" || "${clean:0:1}" == "-" ]]; then
    echo "Error: $label contains an invalid leading dash or is empty: '$raw'" >&2
    exit 1
  fi
  if [[ "$clean" =~ [\;\&\|\`\$\<\>\\\"\'$'\r'$'\n'$'\t'] ]]; then
    echo "Error: $label contains unsupported characters: '$raw'" >&2
    exit 1
  fi
  if [[ "$allow_spaces" != "1" && "$clean" =~ [[:space:]] ]]; then
    echo "Error: $label cannot contain spaces: '$raw'" >&2
    exit 1
  fi
  printf '%s' "$clean"
}

if ! command -v ssh-keygen >/dev/null 2>&1; then
  echo "Error: ssh-keygen was not found on PATH." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SSH_DIR="$HOME/.ssh"
mkdir -p "$SSH_DIR"
chmod 700 "$SSH_DIR"

KEY_PATH="$SSH_DIR/id_ed25519_ally_companion"
if [[ ! -f "$KEY_PATH" ]]; then
  ssh-keygen -q -t ed25519 -N "" -C "ally-companion-mac" -f "$KEY_PATH"
  chmod 600 "$KEY_PATH"
  chmod 644 "$KEY_PATH.pub"
  echo "Created new pairing key at $KEY_PATH"
else
  echo "Using existing pairing key at $KEY_PATH"
fi

PUB_KEY="$(tr -d '\r\n' < "$KEY_PATH.pub")"

if [[ "${ALLY_COMPANION_NO_CLIPBOARD:-0}" != "1" ]] && command -v pbcopy >/dev/null 2>&1; then
  printf '%s' "$PUB_KEY" | pbcopy 2>/dev/null || true
fi

if [[ -d "$HOME/Desktop" ]]; then
  EXPORT_PATH="$HOME/Desktop/handheld-key.pub.txt"
else
  EXPORT_PATH="$SCRIPT_DIR/handheld-key.pub.txt"
fi
printf '%s\n' "$PUB_KEY" > "$EXPORT_PATH"

echo ""
echo "Pairing public key saved to:"
echo "  $EXPORT_PATH"
echo ""
echo "Public key:"
echo "  $PUB_KEY"
echo ""

if [[ -z "$HANDHELD_HOST" && -z "$HANDHELD_USER" && "$NON_INTERACTIVE" != "1" && -t 0 ]]; then
  echo "Optional: enter your handheld's IPv4 address and Windows account name to save an 'ally-companion' SSH shortcut."
  echo "(Press Return to skip and fill these in inside Ally Companion -> Setup Wizard later.)"
  read -r -p "Handheld Wi-Fi IPv4 address: " HANDHELD_HOST
  if [[ -n "${HANDHELD_HOST// /}" ]]; then
    read -r -p "Handheld Windows account name (folder under C:\\Users\\): " HANDHELD_USER
  fi
fi

if [[ -n "${HANDHELD_HOST// /}" && -n "${HANDHELD_USER// /}" ]]; then
  CLEAN_HOST="$(assert_safe_ssh_token "$HANDHELD_HOST" "HandheldHost" 0)"
  CLEAN_USER="$(assert_safe_ssh_token "$HANDHELD_USER" "HandheldUser" 1)"
  CFG_PATH="$SSH_DIR/config"
  CFG_BACKUP=""
  if [[ -f "$CFG_PATH" ]]; then
    CFG_BACKUP="$CFG_PATH.bak"
    if [[ -e "$CFG_BACKUP" ]]; then
      CFG_BACKUP="$CFG_PATH.bak.$(date +%Y%m%d-%H%M%S)"
      SUFFIX=1
      while [[ -e "$CFG_BACKUP" ]]; do
        CFG_BACKUP="$CFG_PATH.bak.$(date +%Y%m%d-%H%M%S)-$SUFFIX"
        SUFFIX=$((SUFFIX + 1))
      done
    fi
    cp -p "$CFG_PATH" "$CFG_BACKUP"
    chmod 600 "$CFG_BACKUP"
  fi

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
      "$(command -v python3 2>/dev/null || true)"; do
      # On a Mac without developer tools, this one only opens a window that offers to install them.
      if [ "$cand" = /usr/bin/python3 ] && ! /usr/bin/xcode-select -p >/dev/null 2>&1; then continue; fi
      if [[ -n "$cand" && -x "$cand" ]]; then
        if "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
          printf '%s' "$cand"
          return 0
        fi
      fi
    done
    return 1
  }

  PY_BIN="$(find_python || true)"
  if [[ -z "$PY_BIN" ]]; then
    echo "Error: Python 3.10+ was not found to update $CFG_PATH (install Python from https://www.python.org/downloads/ or run 'brew install python')." >&2
    exit 1
  fi

  "$PY_BIN" - "$CFG_PATH" "$CLEAN_HOST" "$CLEAN_USER" "$KEY_PATH" "$CFG_BACKUP" <<'PY'
import os
import re
import sys

cfg_path, host_val, user_val, key_path, backup_path = sys.argv[1:6]
existing = ""
if os.path.isfile(cfg_path):
    with open(cfg_path, "r", encoding="utf-8", errors="surrogateescape", newline="") as fh:
        existing = fh.read()

block = (
    "Host ally-companion\n"
    f"  HostName {host_val}\n"
    f'  User "{user_val}"\n'
    f'  IdentityFile "{key_path}"\n'
    "  IdentitiesOnly yes\n"
    "  ServerAliveInterval 30\n"
    "  ServerAliveCountMax 4\n"
)

# Other aliases sharing a Host line keep their settings; ally-companion gets its own entry.
def _drop_shared_alias(match):
    names = match.group(2).split()
    others = [name for name in names if name.lower() != "ally-companion"]
    if len(others) == len(names) or not others or others[0].startswith("#"):
        return match.group(0)
    return match.group(1) + " ".join(others)


existing = re.sub(r"(?im)^([ \t]*Host[ \t]+)([^\r\n]*)", _drop_shared_alias, existing)

# The entry ends at the next Host or Match line. Comments and blank lines just above that line belong to it.
pattern = re.compile(
    r"(?ims)^[ \t]*Host[ \t]+ally-companion[ \t]*(?:#[^\r\n]*)?\r?$.*?"
    r"(?=(?:^[ \t]*(?:#[^\r\n]*)?\r?\n)*(?:^[ \t]*(?:Host|Match)\b|(?:^[ \t]*#[^\r\n]*)?\Z))"
)
if pattern.search(existing):
    updated = pattern.sub(lambda _m: block, existing, count=1)
    action = f"Updated 'Host ally-companion' entry in {cfg_path} (previous file saved as {backup_path})."
else:
    prefix = ""
    if existing and not existing.endswith("\n"):
        prefix = "\n\n"
    elif existing:
        prefix = "\n"
    updated = existing + prefix + block
    action = f"Added 'Host ally-companion' entry to {cfg_path}."

with open(cfg_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as out_fh:
    out_fh.write(updated)
os.chmod(cfg_path, 0o600)
print(action)
PY
fi

echo ""
echo "Next step on your Windows handheld (Administrator PowerShell inside the unzipped AllyCompanion folder):"
echo "  powershell -ExecutionPolicy Bypass -File \".\\setup\\Setup-Handheld-Remote.ps1\" -InstallPython -AuthorizedPublicKey \"$PUB_KEY\""
