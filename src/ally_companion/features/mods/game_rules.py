"""What is known about mods for a game: which folder, which loader, and what else someone has to do.

This is for games without their own mod tool in this app. It never decides anything: it puts the right folder first in the
list that ``placed.suggest`` makes, and the person still sees each file before it is added. The sources, the best first:

- ``own_guides``: guides that somebody made on this computer, then approved ones fetched from GitHub
- ``community_games``: guides that people have shared, as of this version
- ``popular_games``: read up for this app, one game at a time, in the guides of the game, the loader or its big mods
- ``thunderstore_games``: games on Thunderstore with a loader other than BepInEx. The loader decides, not the game.
- ``known_games``: the mod folder that Mod Organizer uses
- ``workshop_games``: games that have a Steam Workshop, and nothing else is known about their mods
"""

from __future__ import annotations

import functools
from typing import Any

from . import own_guides
from .common import plain_name
from .community_games import COMMUNITY_GUIDES
from .known_games import MOD_FOLDER_BY_STEAM_ID
from .popular_games import POPULAR_GAMES
from .thunderstore_games import OTHER_LOADER_GAMES
from .workshop_games import WORKSHOP_GAMES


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
    listed: list[tuple[list[str], list[str], dict[str, Any]]] = [
        ([steam] if steam else [], [name], {**_EMPTY, **_BY_LOADER[loader], "name": name, "source": "thunderstore"})
        for _page, name, steam, loader in OTHER_LOADER_GAMES if loader in _BY_LOADER
    ]
    listed += [(g.get("steam", []), [g["name"], *g.get("aliases", [])], _rules_of(g, "guides")) for g in POPULAR_GAMES]
    listed += [(g.get("steam", []), [g["name"]], _rules_of(g, "community")) for g in COMMUNITY_GUIDES]
    return _by_number_and_name(listed)


def _rules_of(guide: dict[str, Any], source: str) -> dict[str, Any]:
    places = [{"endings": [], "tops": [], "own_folder": False, "what": "", **p} for p in guide.get("places", [])]
    loader = {"files": [], **guide["loader"]} if guide.get("loader") else None
    return {**_EMPTY, **guide, "tool": {"name": "", "url": "", **guide.get("tool", {})}, "places": places, "loader": loader, "source": source}


@functools.lru_cache(maxsize=2)
def _stored_tables(_state: Any) -> list[tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]]:
    """Return the guides kept on this computer: the person's own, then the fetched ones."""
    stored = own_guides.guides()
    return [_by_number_and_name([(g["steam"], [g["name"]], _rules_of(g, source)) for s, g in stored if s == kind])
            for kind, source in (("own", "own"), ("fetched", "community"))]


def _by_number_and_name(listed: list[tuple[list[str], list[str], dict[str, Any]]]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    by_steam: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for steam_ids, names, rules in listed:  # the later ones win
        by_steam.update(dict.fromkeys(steam_ids, rules))
        by_name.update({plain_name(n): rules for n in names if plain_name(n)})
    return by_steam, by_name


@functools.cache
def _workshop_numbers() -> frozenset[str]:
    return frozenset(number for number, _name in WORKSHOP_GAMES)


def _look_up(tables: list[tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]], game_name: str, steam_id: str) -> dict[str, Any] | None:
    """Look for the number in all the tables first, so that nothing takes a game over by its name."""
    found = next((by_steam[steam_id] for by_steam, _ in tables if steam_id in by_steam), None)
    if found is None:
        named = (by_name.get(plain_name(game_name or "")) for _, by_name in tables)
        # A remake can have the same name, and its mods go somewhere else.
        found = next((n for n in named if n and not (steam_id and n.get("steam"))), None)
    return found


def rules_for(game_name: str, steam_id: str = "", *, own: bool = True) -> dict[str, Any] | None:
    """Return what is known about this game's mods, or nothing. ``own=False`` leaves out the person's own guide."""
    mine, fetched = _stored_tables(own_guides.state())
    found = _look_up([mine], game_name, steam_id) if own else None
    found = found or _look_up([fetched, _tables()], game_name, steam_id)
    if found is None and steam_id in MOD_FOLDER_BY_STEAM_ID:
        found = {**_EMPTY, "name": game_name, "source": "mod-organizer", "places": [_place(MOD_FOLDER_BY_STEAM_ID[steam_id])]}
    if found is None and steam_id in _workshop_numbers():  # by number only: another store's version has no Workshop
        found = {**_EMPTY, "name": game_name, "source": "steam", "workshop": True}
    return found


def _can_be_added(loader: dict[str, Any]) -> bool:
    """Whether unpacking a loader's download into the game's folder is all it takes."""
    return bool(loader["files"]) and not loader.get("by_hand")


def kind_of(rules: dict[str, Any]) -> str:
    """Say in a few words how this game is modded, for the list of games."""
    loader = rules["loader"]
    if not rules["copying_works"]:
        return f"Needs {rules['tool']['name']}" if rules["tool"]["name"] else "Added by hand"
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
        add("Use the Steam Workshop", "With the Steam version, this is the easiest way. Open the game's Workshop page in Steam on the handheld. If a mod has a Subscribe button, choose it. Steam then keeps it up to date.")
        if rules["source"] == "steam":
            add("", "In a few games, people only vote for new items there. Those have no Subscribe button.")
    if not rules["copying_works"]:
        add(f"Use {tool['name']}" if tool["name"] else "Not with Add Mod", "Copying files is not enough for this game's mods, so this app can't add most of them.", tool["url"], f"Open the {tool['name']} page" if tool["url"] else "")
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
