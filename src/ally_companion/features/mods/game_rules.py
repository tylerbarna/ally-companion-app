"""What is known about mods for a game: which folder, which loader, and what else someone has to do.

This is for games without their own mod tool in this app. It never decides anything: it puts the right folder first in the
list that ``placed.suggest`` makes, and the person still sees each file before it is added. Three sources, the best first:

- ``popular_games``: read up for this app, one game at a time, in the guides of the game, the loader or its big mods
- ``thunderstore_games``: games on Thunderstore with a loader other than BepInEx. The loader decides, not the game.
- ``known_games``: the mod folder that Mod Organizer uses
"""

from __future__ import annotations

import functools
from typing import Any

from .known_games import MOD_FOLDER_BY_STEAM_ID
from .popular_games import POPULAR_GAMES
from .thunderstore_games import OTHER_LOADER_GAMES


def _plain(name: str) -> str:
    return "".join(c for c in name.lower() if c.isalnum() and c.isascii())


def _place(folder: str, *endings: str, what: str = "", own_folder: bool = False) -> dict[str, Any]:
    return {"folder": folder, "endings": list(endings), "tops": [], "own_folder": own_folder, "what": what}


_MELON: dict[str, Any] = {
    "loader": {"name": "MelonLoader", "url": "https://github.com/LavaGang/MelonLoader/releases/latest", "needed": "all", "files": ["MelonLoader"]},
    "places": [_place("Mods", ".dll", what="ordinary mods"), _place("Plugins", ".dll", what="plugins, only when the mod's page says so"),
               _place("UserLibs", ".dll", what="libraries that other mods share")],
    "steps": ["The first start with MelonLoader takes a few minutes longer, because it prepares the game."],
}


def _own_manager(loader: str) -> dict[str, Any]:
    return {
        "loader": None, "places": [], "copying_works": False,
        "tool": {"name": "r2modman", "url": "https://thunderstore.io/package/ebkr/r2modman/"},
        "steps": [f"Its mods use {loader}, which needs a mod manager to put them in place. r2modman is free and does that."],
    }


# How the mods of each loader on Thunderstore are installed. A loader that is not here has no rules that copying could follow.
_BY_LOADER: dict[str, dict[str, Any]] = {
    "melonloader": _MELON,
    "recursive-melonloader": _MELON,
    "shimloader": _own_manager("UE4SS"),
    "godotml": _own_manager("Godot Mod Loader"),
    "gdpatch": _own_manager("GDPatch"),
    "gdweave": _own_manager("GDWeave"),
    "umm": _own_manager("Unity Mod Manager"),
    "northstar": _own_manager("Northstar"),
    "return-of-modding": _own_manager("Return of Modding"),
    "mio": _own_manager("MIO Mod Loader"),
    "rivet": _own_manager("Rivet"),
    "bepisloader": _own_manager("BepisLoader"),
}

_EMPTY: dict[str, Any] = {
    "places": [], "outside": "", "loader": None, "steps": [], "online": "", "copying_works": True, "tool": {"name": "", "url": ""}, "workshop": False,
}


@functools.cache
def _tables() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    by_steam: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    listed: list[tuple[list[str], list[str], dict[str, Any]]] = [
        ([steam] if steam else [], [name], {**_EMPTY, **_BY_LOADER[loader], "name": name, "source": "thunderstore"})
        for _page, name, steam, loader in OTHER_LOADER_GAMES if loader in _BY_LOADER
    ]
    listed += [(g["steam"], [g["name"], *g.get("aliases", [])], {**_EMPTY, **g, "source": "guides"}) for g in POPULAR_GAMES]
    for steam_ids, names, rules in listed:  # the later ones win
        by_steam.update(dict.fromkeys(steam_ids, rules))
        by_name.update({_plain(n): rules for n in names if _plain(n)})
    return by_steam, by_name


def rules_for(game_name: str, steam_id: str = "") -> dict[str, Any] | None:
    """Return what is known about this game's mods, or nothing."""
    by_steam, by_name = _tables()
    found = by_steam.get(steam_id) or by_name.get(_plain(game_name or ""))
    if found is None and steam_id in MOD_FOLDER_BY_STEAM_ID:
        found = {**_EMPTY, "name": game_name, "source": "mod-organizer", "places": [_place(MOD_FOLDER_BY_STEAM_ID[steam_id])]}
    return found


def _can_be_added(loader: dict[str, Any]) -> bool:
    """Whether unpacking a loader's download into the game's folder is all it takes."""
    return bool(loader["files"]) and not loader.get("by_hand")


def kind_of(rules: dict[str, Any]) -> str:
    """Say in a few words how this game is modded, for the list of games."""
    loader = rules["loader"]
    if not rules["copying_works"]:
        return f"Needs {rules['tool']['name']}" if rules["tool"]["name"] else "Needs its own mod tool"
    if loader and loader["needed"] == "all":
        return f"{loader['name']} mods"
    if rules["places"]:
        folder = rules["places"][0]["folder"]
        return f"{folder.rsplit('/', 1)[-1]} folder" if folder else "Main folder"
    return "Steam Workshop" if rules["workshop"] else "Folder outside the game" if rules["outside"] else ""


def steps_of(rules: dict[str, Any]) -> list[dict[str, str]]:
    """Return what to do, in order, as short parts with a title and sometimes a link."""
    steps: list[dict[str, str]] = []

    def add(title: str, text: str, url: str = "", link: str = "") -> None:
        steps.append({"title": title, "text": text, "url": url, "link": link})

    loader, tool = rules["loader"], rules["tool"]
    if rules["online"]:
        add("Before you start", rules["online"])
    if rules["workshop"]:
        add("Use the Steam Workshop", "With the Steam version, this is the easiest way. Open the game's Workshop page in Steam on the handheld and choose Subscribe. Steam then keeps the mods up to date.")
    if not rules["copying_works"]:
        add(f"Use {tool['name']}" if tool["name"] else "Use its own mod tool", "Copying files is not enough for this game's mods, so this app can't add most of them.", tool["url"], f"Open the {tool['name']} page" if tool["url"] else "")
    if loader and loader["name"] != tool["name"]:
        who = "Its mods need" if loader["needed"] == "all" else "Some mods need"
        how = "Download it, then choose Add Mod and pick the file. Follow its own page if that says something else." if _can_be_added(loader) else "Its page says how to install it on the handheld."
        add(f"Get {loader['name']}", f"{who} it, and it is free. {how}", loader["url"], f"Open the {loader['name']} page")
    if rules["copying_works"] and rules["places"]:
        first, *more = ((p["folder"] or "the game's main folder") + (f" ({p['what']})" if p["what"] else "") for p in rules["places"])
        others = f" Some belong in {' or '.join(more)}." if more else ""
        add("Add a mod", f"Download it and choose Add Mod. Most files go into {first}.{others} The app suggests the folder and shows each file first.")
    if rules["outside"]:
        add("Mods outside the game's folder" if rules["places"] else "Where its mods go", f"{rules['outside']}. This app only adds mods inside the game's folder, so copy those files there yourself, on the handheld.")
    for text in rules["steps"]:
        add("", text)
    return steps


def describe(game_name: str, steam_id: str = "", store: str = "") -> dict[str, Any] | None:
    """Return what the page shows about this game's mods, or nothing when nothing is known."""
    rules = rules_for(game_name, steam_id)
    if rules is None:
        return None
    steps = steps_of(rules)
    if store.lower() == "xbox":
        text = "You have this game from the Xbox app. Many mods and loaders are made for the Steam version, so check on the mod's page that it works with yours."
        steps.insert(0, {"title": "The Xbox version", "text": text, "url": "", "link": ""})
    return {
        "kind": kind_of(rules), "steps": steps, "source": rules["source"],
        "can_add": bool(rules["copying_works"] and rules["places"]), "loader": (rules["loader"] or {}).get("name", ""),
    }


def loader_files(game_name: str, steam_id: str = "") -> list[Any] | None:
    """Return a loader's name, what it leaves in the game's folder, its page, whether all mods need it, and whether Add Mod can add it."""
    loader = (rules_for(game_name, steam_id) or {}).get("loader")
    return [loader["name"], loader["files"], loader["url"], loader["needed"] == "all", _can_be_added(loader)] if loader and loader["files"] else None


__all__ = ["describe", "kind_of", "loader_files", "rules_for", "steps_of"]
