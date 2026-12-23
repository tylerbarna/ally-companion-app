"""Small pictures for the game lists, made from files that Steam, Xbox and ES-DE already keep on the handheld.

Nothing is looked up online. The pictures are kept on this computer, so the lists look the same while the handheld sleeps.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from ally_companion.features.media import _SMALL_JPEG_REMOTE
from ally_companion.safety import SafetyViolationError, write_json_atomic
from ally_companion.transport.base import HandheldTransport

COVERS_FILE = "covers.json"
ROM_COVERS_FILE = "rom_covers.json"
COVER_WIDTH = 200
# There can be thousands of these, and a list row is only 44 pixels high.
ROM_COVER_WIDTH = 96
MAX_ROM_COVERS = 60
# A game without a picture is looked at again after this long. Steam may have fetched one by then.
TRY_AGAIN_SECONDS = 7 * 86400
# Looking again for these is quick, and Refresh should show covers that ES-DE has just downloaded.
ROM_TRY_AGAIN_SECONDS = 20
_BASE64 = re.compile(r"[A-Za-z0-9+/]+={0,2}")

_COVERS_SNIPPET = (
    "import base64, json, os, re\n"
    + _SMALL_JPEG_REMOTE
    + r"""
from concurrent.futures import ThreadPoolExecutor

STEAM_NAMES = ("header.jpg", "library_header.jpg", "library_capsule.jpg", "library_600x900.jpg")
LOGO = re.compile(r'\b(Square150x150Logo|Square480x480Logo|StoreLogo|Logo)\s*=\s*"([^"]+)"')
LOGO_ORDER = ("Square150x150Logo", "Square480x480Logo", "Logo", "StoreLogo")

def steam_files(app_id):
    # Newer pictures are in a folder with a long random name, older ones directly in the game's folder.
    base = os.path.join(steam_cache, app_id)
    folders = [base]
    try:
        folders += [e.path for e in os.scandir(base) if e.is_dir(follow_symlinks=False)]
    except OSError:
        pass
    for name in STEAM_NAMES:
        found = [p for p in (os.path.join(d, name) for d in folders) if os.path.isfile(p)]
        for p in sorted(found, key=os.path.getmtime, reverse=True):
            yield p
        yield os.path.join(steam_cache, app_id + "_" + name)

def xbox_files(folder):
    # The game's own settings file says where its logo is.
    for root in (os.path.join(folder, "Content"), folder):
        try:
            with open(os.path.join(root, "MicrosoftGame.config"), encoding="utf-8-sig", errors="replace") as fh:
                named = dict(LOGO.findall(fh.read(200000)))
        except OSError:
            continue
        inside = os.path.normcase(os.path.realpath(root)) + os.sep
        for key in LOGO_ORDER:
            if key in named:
                p = os.path.realpath(os.path.join(root, *re.split(r"[\\/]+", named[key])))
                if os.path.normcase(p).startswith(inside):
                    yield p

def media_folders():
    # EmuDeck keeps ES-DE's pictures next to the games. Without EmuDeck they are in ES-DE's own folder, or in a chosen one.
    up, rad = os.environ.get("USERPROFILE", ""), os.environ.get("APPDATA", "")
    out = [os.path.join(rom_root, "storage", "downloaded_media"), os.path.join(rom_root, "tools", "downloaded_media")]
    for base, parts in ((up, ("ES-DE",)), (rad, ("EmuDeck", "EmulationStation-DE", "ES-DE")), (up, ("EmuDeck", "EmulationStation-DE", "ES-DE"))):
        if base:
            home = os.path.join(base, *parts)
            try:
                with open(os.path.join(home, "settings", "es_settings.xml"), encoding="utf-8", errors="replace") as fh:
                    named = re.search(r'name="MediaDirectory" value="([^"]+)"', fh.read(400000))
            except OSError:
                named = None
            out += ([named[1]] if named else []) + [os.path.join(home, "downloaded_media")]
    return [p for p in dict.fromkeys(out) if os.path.isabs(p) and os.path.isdir(p)]

def rom_files(system, stem):
    # ES-DE names a picture exactly like the game's file, also when the game is in a folder of its own.
    for kind in ("covers", "3dboxes", "miximages", "titlescreens", "screenshots"):
        for media in rom_media:
            for ext in (".png", ".jpg", ".jpeg"):
                yield os.path.join(media, system, kind, *stem.split("/")) + ext

rom_media = media_folders() if rom_root else []

def files_for(store, app_id, folder):
    if store == "rom":
        return rom_files(app_id, folder)
    return steam_files(app_id) if store == "steam" else xbox_files(folder)

def cover(game):
    key, store, app_id, folder = game
    for p in files_for(store, app_id, folder):
        try:
            with open(p, "rb") as fh:
                raw = fh.read(MAX_BYTES + 1)
        except OSError:
            continue
        jpg = _small_jpeg(raw, WIDTH) if len(raw) <= MAX_BYTES else None
        if jpg:
            return key, base64.b64encode(jpg).decode("ascii")
    return key, ""

with ThreadPoolExecutor(4) as pool:
    print(json.dumps({"covers": dict(pool.map(cover, games))}))
"""
)


def cover_key(game: dict[str, Any]) -> str:
    """Name one game's picture. A game keeps it when it is archived."""
    return f"{str(game.get('store') or '').removesuffix('_archived')}:{game.get('id') or ''}"


def _wanted(games: list[dict[str, Any]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for game in games:
        key = cover_key(game)
        store, _, game_id = key.partition(":")
        if (store == "steam" and game_id.isdigit()) or (store == "xbox" and game.get("install_dir")):
            out[key] = [key, store, game_id, str(game.get("install_dir") or "")]
    return out


def _fetch(
    transport: HandheldTransport, games: list[list[str]], timeout: int, *, steam_path: str = "", rom_root: str = ""
) -> dict[str, str]:
    code = (
        f"import os\ngames = {json.dumps(games)}\nrom_root = {json.dumps(rom_root)}\n"
        f"steam_cache = os.path.join({json.dumps(steam_path)}, 'appcache', 'librarycache')\n"
        f"WIDTH = {ROM_COVER_WIDTH if rom_root else COVER_WIDTH}\nMAX_BYTES = {8 * 1024 * 1024}\n" + _COVERS_SNIPPET
    )
    res = transport.run_python(code, timeout=timeout)
    with contextlib.suppress(ValueError, AttributeError):
        found = json.loads(res.stdout).get("covers") if res.ok else None
        if isinstance(found, dict):
            asked = {g[0] for g in games}
            return {k: v for k, v in found.items() if k in asked and (v == "" or (isinstance(v, str) and _BASE64.fullmatch(v)))}
    return {}


def game_covers(
    transport: HandheldTransport, games: list[dict[str, Any]], steam_path: str, folder: Path, *, timeout: int = 60
) -> dict[str, Any]:
    """Return the kept pictures as base64 JPEGs, asking the handheld only about games this computer has no answer for.

    ``complete`` is false when the handheld could not be asked, so the page knows to try again later.
    """
    return _kept_or_fetched(
        folder / COVERS_FILE, _wanted(games), TRY_AGAIN_SECONDS, lambda missing: _fetch(transport, missing, timeout, steam_path=steam_path)
    )


def rom_covers(
    transport: HandheldTransport, games: list[str], rom_root: str, folder: Path, *, timeout: int = 60
) -> dict[str, Any]:
    """Like ``game_covers``, for emulated games named ``<console>/<file>`` under ``rom_root``."""
    wanted: dict[str, list[str]] = {}
    for name in games[:MAX_ROM_COVERS]:
        system, _, file = name.partition("/")
        parts = [system, *file.split("/")]
        if any(p.strip(". ") == "" or re.search(r'[\\:*?"<>|\x00-\x1f]', p) for p in parts):
            raise SafetyViolationError("That game is not in the list any more. Choose Refresh.")
        wanted[f"rom:{name}"] = [f"rom:{name}", "rom", system, str(PurePosixPath(file).with_suffix(""))]
    return _kept_or_fetched(
        folder / ROM_COVERS_FILE, wanted, ROM_TRY_AGAIN_SECONDS, lambda missing: _fetch(transport, missing, timeout, rom_root=rom_root)
    )


def _kept_or_fetched(
    file: Path, wanted: dict[str, list[str]], try_again: int, fetch: Callable[[list[list[str]]], dict[str, str]]
) -> dict[str, Any]:
    kept: dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        saved = json.loads(file.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            kept = {k: v for k, v in saved.items() if isinstance(v, str) or (isinstance(v, int) and v > time.time() - try_again)}
    missing = [game for key, game in wanted.items() if key not in kept]
    if missing:
        found: dict[str, str] = {}
        with contextlib.suppress(SafetyViolationError, OSError):
            found = fetch(missing)
        if found:
            # An empty answer means there is no picture; remember when that was.
            kept.update({k: v or int(time.time()) for k, v in found.items()})
            file.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(file, kept)
    return {
        "covers": {k: v for k, v in kept.items() if k in wanted and isinstance(v, str)},
        "complete": all(key in kept for key in wanted),
    }
