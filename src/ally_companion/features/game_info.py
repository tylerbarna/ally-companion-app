"""Look up a picture and a few facts about one game on Steam's store or Wikipedia.

Neither site asks for a key. Only the game's name or its Steam number is sent, and only when a person opens that game.
A page counts only if its name matches. No answer is better than facts about another game.
"""

from __future__ import annotations

import base64
import hashlib
import html
import http.client
import json
import re
import shutil
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ..safety import SafetyViolationError, write_json_atomic
from .mods.sources import USER_AGENT

STEAM = "Steam"
WIKIPEDIA = "Wikipedia"
KEEP_SECONDS = 30 * 24 * 3600
MAX_IMAGE_BYTES = 3 * 1024 * 1024
_HOSTS = ("store.steampowered.com", "en.wikipedia.org", ".steamstatic.com", ".wikimedia.org")
_IMAGE_TYPES = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"GIF8", "image/gif"))

# A page about a newer game than this cannot be the one for that console, such as Doom (2016) for the Super Nintendo.
_LAST_YEAR = {
    "nes": 1995, "famicom": 1995, "snes": 2000, "snesna": 2000, "sfc": 2000, "n64": 2002, "gc": 2007, "gb": 2001,
    "gbc": 2003, "gba": 2008, "nds": 2014, "virtualboy": 1996, "mastersystem": 1998, "genesis": 1998, "megadrive": 1998,
    "gamegear": 1997, "segacd": 1996, "sega32x": 1996, "saturn": 2000, "dreamcast": 2004, "psx": 2005, "ps2": 2013,
    "psp": 2014, "atari2600": 1992, "atari7800": 1992, "tg16": 1995, "tg-cd": 1997, "pcengine": 1999, "neogeo": 2004,
}
_NOT_ONE_GAME = re.compile(
    r"\b(series|franchise|film|movie|character|soundtrack|album|song|novel|book|manga|anime|comics?|list|console|company|toys?)\b"
)
_PLAYERS = {
    "Single-player": "Single-player", "Multi-player": "Multiplayer", "Co-op": "Co-op", "Online Co-op": "Online co-op",
    "Shared/Split Screen": "Split screen",
}


def _allowed(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host.endswith(h) if h[0] == "." else host == h for h in _HOSTS)


class _SameSites(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if not _allowed(newurl):
            raise ValueError("The site pointed to another site.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read(url: str, *, limit: int = 4 * 1024 * 1024, timeout: int = 12) -> bytes:
    if not _allowed(url):
        raise ValueError("Not one of the sites used for game info.")
    opener = urllib.request.build_opener(_SameSites())
    with opener.open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=timeout) as resp:
        data: bytes = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError("The answer was too large.")
    return data


def _json(url: str, **params: str) -> dict[str, Any]:
    data = json.loads(_read(f"{url}?{urllib.parse.urlencode(params)}").decode("utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise TypeError("The site sent an answer this app does not understand.")
    return data


def _image(url: Any) -> str:
    """Return the picture itself, so the page never contacts another site. Facts without a picture are still useful."""
    try:
        data = _read(str(url or ""), limit=MAX_IMAGE_BYTES)
    except (OSError, ValueError, http.client.HTTPException):
        return ""
    kind = next((mime for start, mime in _IMAGE_TYPES if data.startswith(start)), "")
    if not kind and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        kind = "image/webp"
    return f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}" if kind else ""


def _text(raw: Any) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(raw or ""))).split())


def tidy_name(name: str) -> str:
    """Turn a store or file name into the name people use: "Zelda, The - Oracle" becomes "The Zelda: Oracle"."""
    clean = " ".join(re.sub(r"[™®©]", "", name).split())
    clean = re.sub(r"^(.+?), (The|A|An)\b(.*)$", r"\2 \1\3", clean)
    return clean.replace(" - ", ": ")


def _same(name: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFKD", tidy_name(name)) if not unicodedata.combining(c))
    plain = re.sub(r"[^\w]+", " ", re.sub(r"['’]", "", plain.lower().replace("&", " and "))).strip()
    return re.sub(r" version$", "", plain)


def _name_choices(name: str) -> list[str]:
    """The name as it is, then without an ending such as "2023 Edition" or "for Windows"."""
    full = tidy_name(name)
    short = re.sub(r"\s+for (Windows|PC|Xbox)( 1[01])?$", "", full, flags=re.IGNORECASE)
    short = re.sub(r"(\s*:\s*[^:]*|\s+(\d{4}|standard|deluxe|ultimate|complete|definitive|premium|gold|game of the year))\s+edition$",
                   "", short, flags=re.IGNORECASE).strip()
    return [full, short] if short and short != full else [full]


def _facts(pairs: list[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"label": label, "value": value} for label, value in pairs if value]


def _steam_app(app_id: str, *, games_only: bool = False) -> dict[str, Any] | None:
    answer = _json("https://store.steampowered.com/api/appdetails", appids=app_id, l="english").get(app_id)
    data = answer.get("data") if isinstance(answer, dict) and answer.get("success") else None
    if not isinstance(data, dict) or not data.get("name") or (games_only and data.get("type") != "game"):
        return None

    def names(key: str) -> list[str]:
        return [_text(x.get("description")) for x in data.get(key) or [] if isinstance(x, dict)]

    released = data.get("release_date") or {}
    score = (data.get("metacritic") or {}).get("score")
    modes = names("categories")
    return {
        "name": _text(data["name"]),
        "summary": _text(data.get("short_description")),
        "image": _image(data.get("header_image")),
        "facts": _facts([
            ("Released", "Not out yet" if released.get("coming_soon") else _text(released.get("date"))),
            ("Made by", ", ".join(_text(d) for d in (data.get("developers") or [])[:3])),
            ("Type", ", ".join(names("genres")[:4])),
            ("Players", ", ".join(label for mode, label in _PLAYERS.items() if mode in modes)),
            ("Controller", {"full": "Full support", "partial": "Partial support"}.get(str(data.get("controller_support")), "")),
            ("Critics' score", f"{score} out of 100 (Metacritic)" if isinstance(score, int) else ""),
        ]),
        "source": STEAM,
        "url": f"https://store.steampowered.com/app/{app_id}/",
    }


def _steam_by_name(name: str) -> dict[str, Any] | None:
    for choice in _name_choices(name):
        found = _json("https://store.steampowered.com/api/storesearch/", term=choice, l="english", cc="us").get("items")
        for item in found if isinstance(found, list) else []:
            app_id = str(item.get("id") or "")
            if item.get("type") == "app" and app_id.isdigit() and _same(str(item.get("name") or "")) == _same(choice):
                info = _steam_app(app_id, games_only=True)
                if info:
                    return info
    return None


def _wikipedia(name: str, last_year: int | None = None) -> dict[str, Any] | None:
    for choice in _name_choices(name):
        answer = _json(
            "https://en.wikipedia.org/w/api.php", action="query", format="json", formatversion="2",
            generator="search", gsrsearch=f"{choice} video game", gsrlimit="10",
            prop="extracts|pageimages|description|info", exintro="1", explaintext="1", exsentences="3", exlimit="10",
            piprop="thumbnail", pithumbsize="400", pilicense="any", inprop="url",
        )
        pages = (answer.get("query") or {}).get("pages")
        exact, others = [], []
        for page in pages if isinstance(pages, list) else []:
            title, about, start = (str(page.get(k) or "") for k in ("title", "description", "extract"))
            base = re.sub(r"\s*\([^)]*\bgame\)$", "", title)
            if _same(base) != _same(choice) or "game" not in (about + start[:200]).lower() or _NOT_ONE_GAME.search(about.lower()):
                continue
            year = re.search(r"\b(19[5-9]\d|20\d\d)\b", f"{title[len(base):]} {about} {start}")
            if last_year and year and int(year.group()) > last_year:
                continue
            (exact if base == title else others).append((page, title, start, year.group() if year else ""))
        # Two games with one name, and nothing to tell them apart: say nothing.
        match = exact[0] if exact else others[0] if len(others) == 1 else None
        if match:
            page, title, start, year_text = match
            return {
                "name": title,
                "summary": _text(start),
                "image": _image((page.get("thumbnail") or {}).get("source")),
                "facts": _facts([("Released", year_text)]),
                "source": WIKIPEDIA,
                "url": f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'), safe='()_:,')}",
            }
    return None


def look_up_game(game: dict[str, Any], cache_dir: Path) -> dict[str, Any] | None:
    """Return facts about one game, or ``None`` when neither site has a clear match. Answers are kept for 30 days."""
    name, store, game_id, system = (str(game.get(k) or "").strip() for k in ("name", "store", "id", "system"))
    if not name or len(name) > 200 or any(ord(c) < 32 for c in name):
        raise SafetyViolationError("This game has no name to look up.")
    by_number = store in ("steam", "steam_archived") and game_id.isdigit() and len(game_id) <= 12
    key = f"steam:{game_id}" if by_number else f"{system or 'windows'}:{name}"
    kept = cache_dir / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]}.json"
    try:
        saved = json.loads(kept.read_text(encoding="utf-8"))
        if saved["key"] == key and 0 <= time.time() - saved["at"] < KEEP_SECONDS:
            return dict(saved["info"])
    except (OSError, ValueError, KeyError, TypeError):
        pass

    site = WIKIPEDIA if system else STEAM
    try:
        info = None
        if by_number:
            info = _steam_app(game_id)
        elif not system:
            info = _steam_by_name(name)
        if info is None:
            site = WIKIPEDIA
            info = _wikipedia(name, _LAST_YEAR.get(system))
    except urllib.error.HTTPError as exc:
        exc.close()
        busy = exc.code in (403, 429)
        raise SafetyViolationError(
            f"{site} is getting too many requests. Try again in a few minutes." if busy else f"{site} has a problem right now. Try again later."
        ) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise SafetyViolationError(f"Could not reach {site}. Check this computer's internet connection, then try again.") from exc
    except (ValueError, AttributeError, TypeError) as exc:
        raise SafetyViolationError(f"{site} sent an answer this app does not understand.") from exc
    if info:
        cache_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(kept, {"key": key, "at": int(time.time()), "info": info})
    return info


def forget_game_info(cache_dir: Path) -> None:
    """Remove everything that was looked up."""
    shutil.rmtree(cache_dir, ignore_errors=True)
