"""Fetch a mod from Thunderstore together with the other mods it needs, or SMAPI from its own page on GitHub."""

from __future__ import annotations

import re
import time
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...safety import SafetyViolationError
from .discovery import _plain_name, is_bepinex_pack
from .search import _read_json
from .sources import CURATED_GITHUB_RELEASES, download_mod_file, fetch_github_latest_release

# Thunderstore mods for these tools can be put in place by this app.
INSTALLABLE_ADAPTERS = {"balatro", "bepinex"}
_SMAPI = next(item for item in CURATED_GITHUB_RELEASES if item["adapter"] == "smapi")
_PART = re.compile(r"[A-Za-z0-9_]{1,128}")
_MOST_MODS = 40


def check_can_add(adapter: str, owner: str, name: str) -> None:
    """Stardew Valley's mods come from Nexus Mods, so there only SMAPI itself can be fetched."""
    if adapter not in INSTALLABLE_ADAPTERS and not (adapter == "smapi" and f"{owner}-{name}" == _SMAPI["package"]):
        raise SafetyViolationError("Mods for this game cannot be added from here. Open the mod's page instead.")


def _ask_for_smapi() -> dict[str, Any]:
    try:
        release = fetch_github_latest_release(_SMAPI["repo"])
    except (OSError, ValueError) as exc:
        raise SafetyViolationError("Could not reach GitHub, where SMAPI is kept. Try again in a few minutes.") from exc
    for asset in release.get("assets") or []:
        if asset["url"] and re.search(_SMAPI["asset"], str(asset["name"])):
            return {"owner": "Pathoschild", "name": "SMAPI", "url": asset["url"], "sites": ("github.com", "githubusercontent.com")}
    raise SafetyViolationError("The newest SMAPI has no installer file yet. Try again later, or get it from smapi.io.")


def installed_state(owner: str, name: str, listing: dict[str, Any]) -> str:
    """Return "on", "off" or "" for a mod, given what list_installed_mods found."""
    if name.lower() == "lovely" or is_bepinex_pack(name):
        return "on" if (listing.get("loader") or {}).get("installed") else ""
    wanted = {_plain_name(name), _plain_name(owner + name)}
    for mod in listing.get("mods") or []:
        have = _plain_name(str(mod.get("name") or ""))
        # People who add Steamodded by hand get a folder called smods, often with a version behind it.
        if have in wanted or (name == "Steamodded" and have.startswith(("smods", "steamodded"))):
            return "on" if mod.get("enabled") else "off"
    return ""


def _read_patiently(url: str) -> dict[str, Any]:
    """Thunderstore limits how many questions it answers in a row. A mod that needs many others can reach that."""
    for wait in (2, 5, 10, 20):
        try:
            return _read_json(url, 20)
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise
            asked = str((exc.headers or {}).get("Retry-After") or "")
            time.sleep(min(int(asked), 30) if asked.isdigit() else wait)
    return _read_json(url, 20)


def _ask(owner: str, name: str) -> dict[str, Any]:
    if not _PART.fullmatch(owner) or not _PART.fullmatch(name):
        raise SafetyViolationError("That is not a mod from Thunderstore.")
    try:
        latest = _read_patiently(f"https://thunderstore.io/api/experimental/package/{owner}/{name}/")["latest"]
        return {
            "owner": owner,
            "name": name,
            "url": str(latest["download_url"]),
            "needs": [str(d).rsplit("-", 2)[:2] for d in latest.get("dependencies") or [] if str(d).count("-") >= 2],
        }
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise SafetyViolationError(f"{name.replace('_', ' ')} is no longer on Thunderstore.") from exc
        if exc.code == 429:
            raise SafetyViolationError("Thunderstore is busy. Try again in a few minutes.") from exc
        raise SafetyViolationError(f"Thunderstore is having a problem (error {exc.code}). Try again later.") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SafetyViolationError("Could not reach Thunderstore. Check your internet connection.") from exc


def mods_to_add(owner: str, name: str, listing: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Return what to download, needed mods first, and the needed mods that are there but turned off."""
    if f"{owner}-{name}" == _SMAPI["package"]:
        return [_ask_for_smapi()], []
    order: list[dict[str, Any]] = []
    turned_off: list[str] = []
    seen: set[str] = set()

    def visit(mod_owner: str, mod_name: str, is_chosen: bool) -> None:
        key = f"{mod_owner}-{mod_name}".lower()
        if key in seen:
            return
        seen.add(key)
        state = "" if is_chosen else installed_state(mod_owner, mod_name, listing)
        if state == "off":
            turned_off.append(mod_name.replace("_", " "))
        if state:
            return
        if len(seen) > _MOST_MODS:
            raise SafetyViolationError("This mod needs too many others to add from here. Open its page instead.")
        if mod_name.lower() == "melonloader":  # its mods do nothing in BepInEx's folders
            raise SafetyViolationError(
                f"{name.replace('_', ' ')} needs MelonLoader, which this app cannot set up. Nothing was added. "
                "Look for a BepInEx version of the mod, or open its page for instructions."
            )
        package = _ask(mod_owner, mod_name)
        for need_owner, need_name in package["needs"]:
            visit(need_owner, need_name, False)
        order.append(package)

    visit(owner, name, True)
    return order, turned_off


def download_package(
    package: dict[str, Any], folder: Path, *, max_bytes: int, on_progress: Callable[[int, int], None]
) -> Path:
    # The file name becomes the mod's folder name on the handheld.
    target = folder / f"{package['owner']}-{package['name']}.zip"
    sites = package.get("sites") or ("thunderstore.io",)
    download_mod_file(package["url"], target, max_bytes=max_bytes, on_progress=on_progress, only_from=sites)
    return target
