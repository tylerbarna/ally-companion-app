"""Find mods for one game by name on Nexus Mods and Thunderstore. Neither site asks for a key to search."""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

from .discovery import is_bepinex_pack, normalize_mod_adapter, thunderstore_page
from .sources import CURATED_GITHUB_RELEASES, USER_AGENT, curated_loaders

NEXUS_SEARCH_URL = "https://api.nexusmods.com/v2/graphql"
_NEXUS_GAME = "query($f: GamesSearchFilter) { games(filter: $f, count: 1) { nodes { domainName } } }"
_NEXUS_MODS = (
    "query($f: ModsFilter, $s: [ModsSort!], $n: Int) { mods(filter: $f, sort: $s, count: $n) "
    "{ nodes { modId name summary version downloads } } }"
)
_MOD_MANAGERS = {"r2modman", "galemodmanager"}
# The loader is already at the top of the list, so its page on a mod site is left out.
_SAME_AS_LOADER = {"smapi": "smapi - stardew modding api", "balatro": "lovely"}
_DOMAIN_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,80}")

_nexus_domains: dict[str, str] = {}


def _read_json(url: str, timeout: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=None if payload is None else json.dumps(payload).encode("utf-8"),
        headers={"User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read(8 * 1024 * 1024).decode("utf-8", errors="replace"))
    if not isinstance(data, dict) or data.get("errors"):
        raise ValueError("The site sent an answer this app does not understand.")
    return data


def _nodes(data: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [n for n in data["data"][kind]["nodes"] if isinstance(n, dict)]


def _plain_name(game_name: str) -> str:
    return " ".join(re.sub(r"[™®©]", "", game_name).split())


def _nexus_domain(game_name: str, timeout: int) -> str:
    """Return the short name Nexus Mods uses for a game, or nothing when it does not have the game."""
    key = game_name.lower()
    if key not in _nexus_domains:
        where = {"name": [{"value": game_name, "op": "EQUALS"}]}
        found = _nodes(_read_json(NEXUS_SEARCH_URL, timeout, {"query": _NEXUS_GAME, "variables": {"f": where}}), "games")
        domain = str(found[0].get("domainName") or "") if found else ""
        _nexus_domains[key] = domain if _DOMAIN_RE.fullmatch(domain) else ""
    return _nexus_domains[key]


def search_nexus_mods(game_name: str, query: str, *, limit: int = 15, timeout: int = 12) -> list[dict[str, Any]]:
    domain = _nexus_domain(game_name, timeout)
    if not domain:
        return []
    where: dict[str, Any] = {
        "gameDomainName": [{"value": domain, "op": "EQUALS"}],
        "adultContent": [{"value": False, "op": "EQUALS"}],
    }
    if query:
        where["name"] = [{"value": query, "op": "WILDCARD"}]
    variables = {"f": where, "s": [{"downloads": {"direction": "DESC"}}], "n": limit}
    found = _nodes(_read_json(NEXUS_SEARCH_URL, timeout, {"query": _NEXUS_MODS, "variables": variables}), "mods")
    return [
        {
            "source": "nexus",
            "name": str(m.get("name") or "Unnamed mod"),
            "description": str(m.get("summary") or ""),
            "version": str(m.get("version") or ""),
            "downloads": int(m.get("downloads") or 0),
            "page_url": f"https://www.nexusmods.com/{domain}/mods/{int(m['modId'])}?tab=files",
        }
        for m in found
    ]


def search_thunderstore_mods(
    game_name: str, query: str, *, page: str = "", limit: int = 15, timeout: int = 12
) -> list[dict[str, Any]]:
    # A game's address there is normally its name with dashes.
    slug = page or re.sub(r"[^a-z0-9]+", "-", game_name.lower().replace("'", "")).strip("-")
    if not slug:
        return []
    args = urllib.parse.urlencode({"ordering": "most-downloaded", **({"q": query} if query else {})})
    try:
        data = _read_json(f"https://thunderstore.io/api/cyberstorm/listing/{slug}/?{args}", timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # Thunderstore does not have this game.
            return []
        raise
    out = []
    for m in data["results"]:
        name, owner = str(m.get("name") or ""), str(m.get("namespace") or "")
        if not name or not owner or m.get("is_nsfw") or name.lower() in _MOD_MANAGERS:
            continue
        out.append({
            "source": "thunderstore",
            "package": f"{owner}-{name}",
            "name": name.replace("_", " "),
            "description": str(m.get("description") or ""),
            "version": "",
            "downloads": int(m.get("download_count") or 0),
            "page_url": f"https://thunderstore.io/c/{slug}/p/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}/",
        })
    return out[:limit]


def _take_loader_pack(found: list[dict[str, Any]], game: str) -> list[dict[str, Any]]:
    """Move the game's own BepInEx pack out of the results. Games differ in which build of BepInEx they need."""
    packs = [m for m in found if is_bepinex_pack(m["name"])]
    if not packs:
        return []
    pack = max(packs, key=lambda m: m["downloads"])
    found.remove(pack)
    return [{**pack, "is_loader": True, "name": "BepInEx", "description": f"Lets {game} load mods."}]


def search_mods(
    adapter: str, game_name: str, query: str = "", *, online: bool = False, steam_id: str = ""
) -> dict[str, Any]:
    """Return the game's mod loader and, when ``online``, mods from both sites with the most downloaded first."""
    query, game = " ".join((query or "").split()), _plain_name(game_name)
    clean = normalize_mod_adapter(adapter or "generic")
    page = thunderstore_page(game, steam_id)
    # Without a known mod tool, the loaders in the list belong to other games. A game on Thunderstore has its own.
    is_listed = clean in {i["adapter"] for i in CURATED_GITHUB_RELEASES} and not page
    loaders = curated_loaders(clean, query, live=online) if is_listed else []
    results = [{**item, "page_url": item["download_url"], "is_loader": True} for item in loaders]
    unreachable: list[str] = []
    if online and game and len(query) != 1:  # Nexus Mods refuses one letter
        sites = {"Nexus Mods": search_nexus_mods, "Thunderstore": partial(search_thunderstore_mods, page=page)}
        found: list[dict[str, Any]] = []
        with ThreadPoolExecutor(len(sites)) as pool:
            asked = {site: pool.submit(search, game, query) for site, search in sites.items()}
            for site, answer in asked.items():
                try:
                    found += answer.result()
                except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
                    unreachable.append(site)
        if loaders:
            found = [m for m in found if m["name"].lower() != _SAME_AS_LOADER.get(clean)]
        if clean == "bepinex" and not loaders:
            results += _take_loader_pack(found, game)
        for mod in found:  # no Install button where the app does not know the folder
            if clean not in ("balatro", "bepinex") or mod["name"].lower() == "melonloader":
                mod.pop("package", None)
        results += sorted(found, key=lambda m: -m["downloads"])
    return {"results": results, "unreachable": unreachable}


def update_check_message(
    adapter: str, was_asked: bool, answer: list[dict[str, Any]] | None, loaders: list[dict[str, Any]]
) -> str:
    """Say what an update check found. ``answer`` is None when the update list could not be reached."""
    if answer is None:
        return "The update list at smapi.io did not answer, so nothing was checked. Try again in a moment."
    updates = [f"{u.get('name') or u.get('id')} {u['suggested_update_version']}" for u in answer if u.get("suggested_update_version")]
    if updates:
        more = f" and {len(updates) - 4} more" if len(updates) > 4 else ""
        text = f"{len(updates)} {'update' if len(updates) == 1 else 'updates'} found: {', '.join(updates[:4])}{more}."
    elif was_asked:
        text = "Your mods are up to date." if answer else "smapi.io does not know these mods, so they could not be checked."
    elif adapter == "smapi":
        text = "There are no installed mods to check."
    else:
        text = "Only Stardew Valley mods can be checked here. For this game, look where you downloaded them."
    newest = [f"{c['name']} is {c['version']}" for c in loaders if c.get("version")]
    return f"{text} The newest {', '.join(newest)}." if newest else text
