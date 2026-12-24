"""Auto-discovery of moddable games with built-in anti-cheat name and binary protections."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from ...discovery.anti_cheat import ANTI_CHEAT_BINARY_MARKERS, ANTI_CHEAT_SCAN_REMOTE_PY
from ...safety import MOD_ADAPTER_ALIASES
from ...transport.base import HandheldTransport
from ..storage import list_installed_games
from .game_rules import describe
from .thunderstore_games import BEPINEX_GAMES, BEPINEX_ON_XBOX

DEFAULT_ANTI_CHEAT_EXCLUDES = (
    "genshin impact",
    "honkai",
    "zenless zone zero",
    "wuthering waves",
    "valorant",
    "fortnite",
    "apex legends",
    "call of duty",
    "destiny 2",
    "helldivers 2",
    "pubg",
    "rainbow six",
    "dead by daylight",
    "lost ark",
    "overwatch",
    "league of legends",
    "roblox",
    "the finals",
    "ea sports fc",
    "nba 2k",
    "battleye",
    "easyanticheat",
    "vanguard",
    "ricochet",
    "gameguard",
    "battle.net",
)

KNOWN_ADAPTER_HINTS = {
    "stardew valley": ("smapi", "Stardew Valley (SMAPI)"),
    "cyberpunk 2077": ("cyberpunk", "Cyberpunk 2077 (RED4ext / ArchiveXL)"),
    "balatro": ("balatro", "Balatro (Lovely / Steamodded)"),
    "celeste": ("celeste", "Celeste (Everest)"),
    "hollow knight": ("hollow-knight", "Hollow Knight (Lumafly)"),
    "baldur's gate 3": ("bg3", "Baldur's Gate 3 (.pak)"),
}

VALID_MOD_ADAPTERS = frozenset({
    "smapi",
    "cyberpunk",
    "balatro",
    "celeste",
    "hollow-knight",
    "bg3",
    "bepinex",
    "generic",
})


def detect_anticheat_binaries_in_dir(install_dir: str | Path) -> bool:
    """Look in a game's folder on this computer for the files that anti-cheat programs install."""
    here: dict[str, Any] = {}
    exec(ANTI_CHEAT_SCAN_REMOTE_PY, here)  # noqa: S102 - our own constant, shared with the check on the handheld
    return bool(here["anti_cheat_in"](str(install_dir or "").strip()))


def is_anti_cheat_protected(
    game_name: str,
    install_dir: str = "",
    *,
    has_anticheat_binaries: bool = False,
) -> bool:
    """Return True when a title uses online kernel anti-cheat by title, path, or on-disk markers."""
    if has_anticheat_binaries:
        return True
    blob = f"{game_name} {install_dir}".lower()
    if any(tok in blob for tok in DEFAULT_ANTI_CHEAT_EXCLUDES):
        return True
    if any(tok in blob for tok in ANTI_CHEAT_BINARY_MARKERS):
        return True
    if install_dir and os.path.isdir(install_dir):
        return detect_anticheat_binaries_in_dir(install_dir)
    return False


def _plain_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


_THUNDERSTORE_BY_NAME = {_plain_name(name): page for page, name, _ in BEPINEX_GAMES}
_THUNDERSTORE_BY_STEAM = {steam: page for page, _, steam in BEPINEX_GAMES if steam}


def thunderstore_page(game_name: str, steam_id: str = "") -> str:
    """Return the address on Thunderstore of a game whose mods use BepInEx, or nothing for any other game."""
    return _THUNDERSTORE_BY_STEAM.get(str(steam_id)) or _THUNDERSTORE_BY_NAME.get(_plain_name(game_name or ""), "")


def is_bepinex_pack(name: str) -> bool:
    """Tell BepInEx itself on Thunderstore from mods that only mention it, like BepInEx_Configuration_Manager."""
    return name.lower() == "bepinex" or name.lower().startswith("bepinexpack")


def steam_id_of(game: dict[str, Any]) -> str:
    return str(game.get("id") or "") if str(game.get("store") or "").lower() == "steam" else ""


def infer_mod_adapter(game_name: str, steam_id: str = "", store: str = "") -> str:
    page = thunderstore_page(game_name, steam_id)
    # The Xbox version of a game can need another build of BepInEx, and the wrong one can stop it from starting.
    if page and (store.lower() != "xbox" or page in BEPINEX_ON_XBOX):
        return "bepinex"
    low = (game_name or "").strip().lower()
    for key, (adapter, _) in KNOWN_ADAPTER_HINTS.items():
        if key in low:
            return adapter
    return "generic"


def normalize_mod_adapter(adapter: str, game_name: str = "", steam_id: str = "", store: str = "") -> str:
    cleaned = (adapter or "").strip().lower()
    if not cleaned:
        return infer_mod_adapter(game_name, steam_id, store)
    cleaned = MOD_ADAPTER_ALIASES.get(cleaned, cleaned)
    return cleaned if cleaned in VALID_MOD_ADAPTERS else "generic"


def _probe_remote_dirs_for_anticheat(
    transport: HandheldTransport,
    install_dirs: list[str],
    *,
    timeout: int = 15,
) -> dict[str, str]:
    """Say for each folder whether anti-cheat files are "found", there are "none", or it is "unknown"."""
    if not install_dirs:
        return {}
    py = (
        ANTI_CHEAT_SCAN_REMOTE_PY
        + f"\nimport json\ndirs = {json.dumps(install_dirs)}\n"
        + "answer = {}\nfor d in dirs:\n    unread = []\n    answer[d] = 'found' if anti_cheat_in(d, unread) else 'unknown' if unread else 'none'\n"
        + "print(json.dumps(answer))\n"
    )
    res = transport.run_python(py, timeout=timeout)
    try:
        parsed = json.loads(res.stdout) if res.ok else {}
    except json.JSONDecodeError:
        parsed = {}
    answers = parsed if isinstance(parsed, dict) else {}
    return {d: answers[d] if answers.get(d) in ("found", "none") else "unknown" for d in install_dirs}


def classify_moddable_games(
    raw_games: list[dict[str, Any]],
    *,
    user_excluded: list[str] | None = None,
    custom_targets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Partition pre-collected installed games (plus custom targets) into active vs protected/hidden titles."""
    hidden_set = {x.strip().lower() for x in (user_excluded or []) if x.strip()}
    combined: list[dict[str, Any]] = list(raw_games)
    if custom_targets:
        seen_ids = {str(g.get("id") or "").lower() for g in combined if g.get("id")}
        for ct in custom_targets:
            if not isinstance(ct, dict):
                continue
            cname = str(ct.get("name") or "").strip()
            cdir = str(ct.get("install_dir") or "").strip()
            if not cname or not cdir:
                continue
            cid = str(ct.get("id") or f"custom:{cname.lower().replace(' ', '-')}").strip()
            if cid.lower() in seen_ids:
                continue
            seen_ids.add(cid.lower())
            combined.append({
                "store": "custom",
                "id": cid,
                "name": cname,
                "install_dir": cdir,
                "adapter": normalize_mod_adapter(str(ct.get("adapter") or ""), cname),
                "has_anticheat_binaries": bool(ct.get("has_anticheat_binaries", False)),
                "anti_cheat_unknown": bool(ct.get("anti_cheat_unknown", False)),
                "size_bytes": int(ct.get("size_bytes") or 0),
            })

    active: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for g in combined:
        name = str(g.get("name") or "")
        inst_dir = str(g.get("install_dir") or "")
        has_ac_bins = bool(g.get("has_anticheat_binaries", False))
        found = is_anti_cheat_protected(name, inst_dir, has_anticheat_binaries=has_ac_bins)
        unknown = not found and bool(g.get("anti_cheat_unknown"))
        protected = found or unknown  # A game that could not be checked stays locked too.
        item = {
            **g,
            "adapter": normalize_mod_adapter(
                str(g.get("adapter") or ""), name, steam_id_of(g), str(g.get("store") or "")
            ),
            "anti_cheat_protected": protected,
            "anti_cheat_unknown": unknown,
            "mod_rules": None,
            "user_excluded": name.lower() in hidden_set or str(g.get("id") or "").lower() in hidden_set,
        }
        if protected or item["user_excluded"]:
            if unknown:
                reason = "This game's folder could not be checked for anti-cheat, so it stays locked for now."
            elif protected and has_ac_bins and not is_anti_cheat_protected(name):
                reason = "Protected anti-cheat binaries detected in game folder (kept locked for account safety)"
            elif protected:
                reason = "Protected online/anti-cheat title (kept locked for account safety)"
            else:
                reason = "Hidden by your preferences"
            item["exclude_reason"] = reason
            excluded.append(item)
        else:
            if item["adapter"] == "generic":
                item["mod_rules"] = describe(name, steam_id_of(g), str(g.get("store") or ""))
            active.append(item)

    return {"active": active, "excluded": excluded, "total_scanned": len(combined)}


def discover_moddable_games(
    transport: HandheldTransport,
    *,
    user_excluded: list[str] | None = None,
    preferred_data_root: str = "",
    installed_games: list[dict[str, Any]] | None = None,
    custom_targets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Discover installed games, mark anti-cheat titles protected, and filter hidden titles."""
    if installed_games is None:
        inv = list_installed_games(transport, preferred_data_root=preferred_data_root)
        games_list = inv["games"]
    else:
        games_list = installed_games
    enriched_custom: list[dict[str, Any]] | None = None
    if custom_targets:
        dirs_to_probe: list[str] = []
        for ct in custom_targets:
            if isinstance(ct, dict):
                cdir = str(ct.get("install_dir") or "").strip()
                if cdir and "\x00" not in cdir and cdir not in dirs_to_probe:
                    dirs_to_probe.append(cdir)
        remote_ac_map = _probe_remote_dirs_for_anticheat(transport, dirs_to_probe)
        enriched_custom = []
        for ct in custom_targets:
            if not isinstance(ct, dict):
                continue
            cdir = str(ct.get("install_dir") or "").strip()
            ct_copy = dict(ct)
            answer = remote_ac_map.get(cdir, "none")
            if answer == "found":
                ct_copy["has_anticheat_binaries"] = True
            ct_copy["anti_cheat_unknown"] = answer == "unknown"
            enriched_custom.append(ct_copy)

    return classify_moddable_games(
        games_list,
        user_excluded=user_excluded,
        custom_targets=enriched_custom if enriched_custom is not None else custom_targets,
    )
