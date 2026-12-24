"""Standalone macOS 'Ally Companion.app' bundle builder with pure-Python PNG/ICNS/SVG icon generation."""

from __future__ import annotations

import contextlib
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__

APP_NAME = "Ally Companion.app"
BUNDLE_ID = "org.opensource.ally-companion"
APP_VERSION = __version__
LSREGISTER_BIN = Path(
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
)


def generate_icon_svg() -> str:
    """Return a clean vector SVG icon representing a handheld gaming companion."""
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <rect x="16" y="16" width="224" height="224" rx="52" fill="#0f172a"/>
  <rect x="34" y="68" width="188" height="120" rx="36" fill="#1e293b" stroke="#58a6ff" stroke-width="8"/>
  <rect x="78" y="86" width="100" height="84" rx="12" fill="#0d1117" stroke="#38bdf8" stroke-width="4"/>
  <circle cx="56" cy="116" r="10" fill="#58a6ff"/>
  <rect x="48" y="140" width="16" height="6" rx="2" fill="#94a3b8"/>
  <rect x="53" y="135" width="6" height="16" rx="2" fill="#94a3b8"/>
  <circle cx="200" cy="112" r="7" fill="#38bdf8"/>
  <circle cx="200" cy="144" r="10" fill="#58a6ff"/>
</svg>
"""


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def generate_icon_png(size: int = 256) -> bytes:
    """Render a deterministic RGBA PNG icon using pure-Python stdlib struct + zlib chunks."""
    dim = max(32, int(size))
    rows: list[bytes] = []
    half = dim / 2.0
    scale = dim / 256.0

    for y in range(dim):
        row = bytearray([0])  # filter type 0 (None)
        yn = y / scale
        for x in range(dim):
            xn = x / scale
            # Rounded outer squircle bounds [16..240] radius 48
            dx_outer = max(0.0, abs(xn - 128.0) - (112.0 - 48.0))
            dy_outer = max(0.0, abs(yn - 128.0) - (112.0 - 48.0))
            if (dx_outer * dx_outer + dy_outer * dy_outer) > (48.0 * 48.0):
                row.extend((0, 0, 0, 0))
                continue

            # Base dark slate tile
            r, g, b, a = (15, 23, 42, 255)

            # Handheld body [34..222] x [68..188], corner radius 32
            dx_body = max(0.0, abs(xn - 128.0) - (94.0 - 32.0))
            dy_body = max(0.0, abs(yn - 128.0) - (60.0 - 32.0))
            dist_body = (dx_body * dx_body + dy_body * dy_body) ** 0.5
            if dist_body <= 32.0:
                if dist_body >= 26.0:
                    r, g, b = (88, 166, 255)
                else:
                    r, g, b = (30, 41, 59)

                # Inner display [78..178] x [86..170]
                if 78.0 <= xn <= 178.0 and 86.0 <= yn <= 170.0:
                    if xn < 82.0 or xn > 174.0 or yn < 90.0 or yn > 166.0:
                        r, g, b = (56, 189, 248)
                    else:
                        r, g, b = (13, 17, 23)
                        # Subtle telemetry bar inside screen
                        if 94.0 <= xn <= 162.0 and 122.0 <= yn <= 134.0:
                            r, g, b = (21, 94, 239) if xn <= 142.0 else (31, 38, 48)

                # Left stick & right thumb buttons
                if (
                    ((xn - 56.0) ** 2 + (yn - 118.0) ** 2) <= 100.0
                    or ((xn - 200.0) ** 2 + (yn - 138.0) ** 2) <= 100.0
                ):
                    r, g, b = (88, 166, 255)
                elif ((xn - 200.0) ** 2 + (yn - 110.0) ** 2) <= 49.0:
                    r, g, b = (56, 189, 248)
            elif yn < half:
                # Subtle top highlight on outer tile
                r, g, b = (19, 29, 52)

            row.extend((r, g, b, a))
        rows.append(bytes(row))

    raw_scanlines = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", dim, dim, 8, 6, 0, 0, 0)
    compressed = zlib.compress(raw_scanlines, level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def generate_icns_bytes(png_256: bytes | None = None, png_128: bytes | None = None) -> bytes:
    """Wrap pure-Python PNG icon frames into a standard Apple ICNS container (ic07 + ic08)."""
    p128 = png_128 if png_128 is not None else generate_icon_png(128)
    p256 = png_256 if png_256 is not None else generate_icon_png(256)

    chunk_128 = b"ic07" + struct.pack(">I", 8 + len(p128)) + p128
    chunk_256 = b"ic08" + struct.pack(">I", 8 + len(p256)) + p256
    body = chunk_128 + chunk_256
    return b"icns" + struct.pack(">I", 8 + len(body)) + body


def _copy_clean_tree(src: Path, dst: Path) -> None:
    if not src.is_dir():
        return
    for item in sorted(src.rglob("*")):
        if item.is_symlink():
            continue
        rel = item.relative_to(src)
        if any(part == "__pycache__" or part.startswith(".") for part in rel.parts):
            continue
        if item.suffix in (".pyc", ".pyo"):
            continue
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def register_app_with_launch_services(app_path: Path, *, unregister: bool = False) -> bool:
    """Register or unregister a macOS .app bundle with LaunchServices when lsregister is present."""
    if sys.platform != "darwin" or not LSREGISTER_BIN.is_file():
        return False
    if os.environ.get("ALLY_COMPANION_SKIP_LSREGISTER", "") == "1":
        return False
    flag = "-u" if unregister else "-f"
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        proc = subprocess.run(
            [str(LSREGISTER_BIN), flag, str(app_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc.returncode == 0
    return False


def running_app_bundle() -> Path | None:
    """Return the .app this copy runs from, or None when it was started another way."""
    parts = Path(__file__).resolve().parents  # ally_companion, src, app, Resources, Contents, the .app
    if len(parts) > 5 and parts[5].suffix == ".app" and (parts[4].name, parts[2].name) == ("Contents", "app"):
        return parts[5]
    return None


def open_installed_app() -> bool:
    """Open the installed Mac app. Return False when it is not installed."""
    app = running_app_bundle() or Path.home() / "Applications" / APP_NAME
    if sys.platform != "darwin" or not app.is_dir():
        return False
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        return subprocess.run(["/usr/bin/open", str(app)], capture_output=True, timeout=15, check=False).returncode == 0
    return False


def _resolve_default_bundle_roots() -> tuple[Path, Path | None]:
    pkg_dir = Path(__file__).resolve().parent
    if len(pkg_dir.parents) >= 2:
        cand_root = pkg_dir.parents[1]
        if (cand_root / "src" / "ally_companion" / "__init__.py").is_file():
            return pkg_dir, cand_root
    return pkg_dir, None


# Exact versions with checksums, so that nobody can slip in something else. How to renew them is in parts.in.
MAC_PARTS = Path(__file__).resolve().parent / "mac_parts"


def install_window_support() -> dict[str, Any]:
    """Give the Mac app its own window by installing pywebview in Ally Companion's private Python folder.

    The app still works without it, in a browser window, so a failure is reported and not raised.
    """
    if sys.platform != "darwin" or os.environ.get("ALLY_COMPANION_SKIP_WINDOW_SUPPORT", "") == "1":
        return {"ok": False, "skipped": True}
    venv = Path.home() / ".local" / "share" / "ally-companion" / "venv"
    python = venv / "bin" / "python"

    def run(*args: str, timeout: int = 300) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False, env=env)

    def runs(program: Path) -> bool:
        try:
            return run(str(program), "-c", "pass", timeout=60).returncode == 0
        except OSError:
            return False

    try:
        if runs(python) and run(str(python), "-c", "import webview, cryptography, py7zr, segno", timeout=60).returncode == 0:
            return {"ok": True}
        if not runs(python):
            # Updating or removing the Python this folder was made with leaves dead links in it, so start over.
            made = run(sys.executable, "-m", "venv", "--clear", str(venv))
            if made.returncode != 0:
                return {"ok": False, "error": (made.stderr or made.stdout).strip()[-400:]}
        if run(str(python), "-m", "pip", "--version", timeout=60).returncode != 0:
            run(str(python), "-m", "ensurepip")
        install = [str(python), "-I", "-m", "pip", "--isolated", "install", "--quiet", "--disable-pip-version-check"]
        install += ["--index-url", "https://pypi.org/simple", "--require-hashes", "--no-deps"]
        for how in (
            ["--only-binary", ":all:", "-r", str(MAC_PARTS / "wheels.txt")],
            ["--no-build-isolation", "-r", str(MAC_PARTS / "source.txt")],
        ):
            got = run(*install, *how, timeout=600)
            if got.returncode != 0:
                return {"ok": False, "error": (got.stderr or got.stdout).strip()[-400:]}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True}


def _dialog(text: str, *buttons: str, seconds: int = 0) -> list[str]:
    """Return the command that shows a small macOS window. The last button is the one Return chooses."""
    names = ", ".join(f'"{b}"' for b in buttons)
    script = f'display dialog "{text}" buttons {{{names}}} default button "{buttons[-1]}" with title "Ally Companion"'
    if seconds:
        script += f" giving up after {seconds}"
    return ["osascript", "-e", "tell me to activate", "-e", script]


def prepare_first_start() -> bool:
    """Offer a downloaded Mac app the parts that "Install Mac App" gets, before its first window opens.

    Without them it opens in a browser window, and phone pairing may not work. Asks again at the next start.
    """
    if sys.platform != "darwin" or os.environ.get("ALLY_COMPANION_SKIP_WINDOW_SUPPORT", "") == "1":
        return False
    try:
        answer = subprocess.run(
            _dialog(
                "Ally Companion needs a few free parts for its own window, phone pairing and some mods."
                " It gets them once from PyPI, Python's package site. This usually takes under a minute.",
                "Not Now",
                "Download",
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        if "Download" not in answer.stdout:
            return False
        waiting = subprocess.Popen(
            _dialog("Getting the parts. Ally Companion opens by itself when it is ready.", "Hide", seconds=900),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    try:
        done = bool(install_window_support()["ok"])
    finally:
        waiting.terminate()
        waiting.wait()
    if not done:
        with contextlib.suppress(OSError):
            subprocess.run(
                _dialog(
                    "The parts could not be downloaded, so Ally Companion opens in a browser window for now."
                    " Check your internet connection. It asks again the next time you open it.",
                    "OK",
                    seconds=60,
                ),
                capture_output=True,
                check=False,
            )
    return done


def install_mac_app(
    apps_dir: str | Path, *, register: bool, own_window: bool, say: Callable[[str], None] = lambda _text: None
) -> dict[str, Any]:
    """Install the app and what it needs for its own window. ``say`` gets a short line before each slow part."""
    say("Building the app...")
    out = build_macos_app_bundle(apps_dir, register_launch_services=register)
    out["message"] = "Ally Companion is installed. Open it with Command + Space, like any other app."
    if own_window:
        say("Getting the parts that give the app its own window. This usually takes under a minute, or longer on slow internet...")
        window = out["own_window"] = install_window_support()
        if not window["ok"] and not window.get("skipped"):
            out["message"] += (
                " Some parts could not be downloaded, so it will open in a browser window for now,"
                " and phone pairing may not work."
                " To fix this, check your internet connection and install it again."
            )
    return out


def build_macos_app_bundle(
    output_dir: str | Path,
    *,
    repo_root: str | Path | None = None,
    stage_dmg_folder: bool = False,
    register_launch_services: bool = False,
) -> dict[str, Any]:
    """Create a self-contained 'Ally Companion.app' bundle inside output_dir.

    The new copy is finished before it takes the old one's place, so a failed install leaves the old app working.
    """
    pkg_dir, detected_root = _resolve_default_bundle_roots()
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else detected_root
    out_root = Path(output_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    app_dir = out_root / APP_NAME
    work_dir = Path(tempfile.mkdtemp(prefix=".ally-companion-", dir=out_root))
    try:
        new_app = work_dir / APP_NAME
        _write_app_bundle(new_app, pkg_dir=pkg_dir, root=root)
        old_app = work_dir / "old"
        had_old = app_dir.exists() or app_dir.is_symlink()
        if had_old:
            app_dir.rename(old_app)
        try:
            new_app.rename(app_dir)
        except OSError:
            if had_old:
                old_app.rename(app_dir)
            raise
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    contents_dir = app_dir / "Contents"
    lsregistered = False
    if register_launch_services:
        lsregistered = register_app_with_launch_services(app_dir)

    dmg_staging_path = ""
    if stage_dmg_folder:
        dmg_dir = out_root / "dmg_staging"
        if dmg_dir.exists():
            shutil.rmtree(dmg_dir)
        dmg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app_dir, dmg_dir / APP_NAME)
        apps_link = dmg_dir / "Applications"
        with contextlib.suppress(OSError):
            apps_link.symlink_to("/Applications")
        dmg_staging_path = str(dmg_dir)

    return {
        "ok": True,
        "app_path": str(app_dir),
        "plist_path": str(contents_dir / "Info.plist"),
        "launcher_path": str(contents_dir / "MacOS" / "AllyCompanionLauncher"),
        "icns_path": str(contents_dir / "Resources" / "AllyCompanion.icns"),
        "dmg_staging_path": dmg_staging_path,
        "launch_services_registered": lsregistered,
    }


def _write_app_bundle(app_dir: Path, *, pkg_dir: Path, root: Path | None) -> None:
    """Write a complete, signed app bundle at app_dir, which must not exist yet."""
    contents_dir = app_dir / "Contents"
    macos_dir = contents_dir / "MacOS"
    resources_dir = contents_dir / "Resources"
    payload_dir = resources_dir / "app"

    macos_dir.mkdir(parents=True, exist_ok=True)
    payload_dir.mkdir(parents=True, exist_ok=True)

    if root is not None and (root / "src" / "ally_companion" / "__init__.py").is_file():
        _copy_clean_tree(root / "src", payload_dir / "src")
    else:
        _copy_clean_tree(pkg_dir, payload_dir / "src" / "ally_companion")

    if root is not None:
        _copy_clean_tree(root / "setup", payload_dir / "setup")
        _copy_clean_tree(root / "docs", payload_dir / "docs")
        _copy_clean_tree(root / "launchers", payload_dir / "launchers")
        for top_file in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
            src_top = root / top_file
            if src_top.is_file() and not src_top.is_symlink():
                shutil.copy2(src_top, payload_dir / top_file)

    png_256 = generate_icon_png(256)
    png_128 = generate_icon_png(128)
    icns_bytes = generate_icns_bytes(png_256=png_256, png_128=png_128)
    svg_text = generate_icon_svg()

    icns_path = resources_dir / "AllyCompanion.icns"
    png_path = resources_dir / "AllyCompanion.png"
    svg_path = resources_dir / "AllyCompanion.svg"
    icns_path.write_bytes(icns_bytes)
    png_path.write_bytes(png_256)
    svg_path.write_text(svg_text, encoding="utf-8")

    info_plist: dict[str, Any] = {
        "CFBundleName": "Ally Companion",
        "CFBundleDisplayName": "Ally Companion",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleVersion": APP_VERSION,
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": "AllyCompanionLauncher",
        "CFBundleIconFile": "AllyCompanion.icns",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        # No CFBundleURLTypes: macOS would send Nexus links here, and this app cannot receive them.
        # The small helper app from "Turn On" on the Mods page does (see features/capabilities.py).
    }
    plist_path = contents_dir / "Info.plist"
    plist_path.write_bytes(plistlib.dumps(info_plist, sort_keys=True))

    launcher_script = """#!/usr/bin/env bash
set -euo pipefail
CONTENTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_PAYLOAD="${CONTENTS_DIR}/Resources/app"
# This copy of Python can open the app in its own window; any other one uses a browser window.
OWN_PYTHON="${HOME}/.local/share/ally-companion/venv/bin/python"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="${APP_PAYLOAD}/src"

find_python() {
  local own="$OWN_PYTHON"
  if [ -x "$own" ] && "$own" -c "import sys, importlib.util as u; raise SystemExit(0 if sys.version_info >= (3, 10) and u.find_spec('webview') else 1)" >/dev/null 2>&1; then
    echo "$own"
    return 0
  fi
  local cand
  for cand in \\
    /opt/homebrew/bin/python3 \\
    /usr/local/bin/python3 \\
    /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \\
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \\
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \\
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \\
    /Library/Frameworks/Python.framework/Versions/3.10/bin/python3 \\
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \\
    "${HOME}/.local/share/ally-companion/venv/bin/python" \\
    /opt/anaconda3/bin/python3 \\
    "${HOME}/miniforge3/bin/python3" \\
    "${HOME}/miniconda3/bin/python3" \\
    "${HOME}/anaconda3/bin/python3" \\
    "${HOME}/.pyenv/shims/python3" \\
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
  UPDATE_WORK="$(cd "${CONTENTS_DIR}/../.." && pwd -P)/.ally-companion-update"
  if finish_cut_off_update "$UPDATE_WORK" "$PY"; then exit 0; fi
  # A downloaded app has to get some parts once. Not while an update is waiting for this version to show that it works.
  if [ "$PY" != "$OWN_PYTHON" ] && [ ! -e "$UPDATE_WORK" ]; then
    "$PY" -m ally_companion prepare-mac-app || true
    PY="$(find_python)"
  fi
  exec "$PY" -m ally_companion web --app "$@"
fi

if command -v osascript >/dev/null 2>&1; then
  ANSWER="$(osascript -e 'tell me to activate' -e 'display dialog "Ally Companion needs Python 3.10 or newer, the free software it runs on. Download it from python.org and install it. Then open Ally Companion again." buttons {"Close", "Open python.org"} default button "Open python.org" with title "Ally Companion"' || true)"
  case "$ANSWER" in *python.org*) open "https://www.python.org/downloads/" ;; esac
fi
exit 1
"""
    launcher_path = macos_dir / "AllyCompanionLauncher"
    launcher_path.write_text(launcher_script, encoding="utf-8", newline="\n")
    os.chmod(launcher_path, 0o755)

    codesign_bin = Path("/usr/bin/codesign")
    if sys.platform == "darwin" and codesign_bin.is_file():
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [str(codesign_bin), "--force", "--deep", "--sign", "-", str(app_dir)],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
