"""Mod guides that people write: the file format, and the check that every guide has to pass.

A guide says in a fixed form how one game is modded. It is only data: it can put a folder first in the list that Add Mod
shows, and it can show steps and links. The same check runs when somebody saves a guide in the app, before they share it,
on GitHub for each pull request, and again on every computer that fetches guides. Nobody has to trust an earlier check.

    python -m ally_companion.features.mods.guide_files game-guides

checks a folder of them, and that is what GitHub runs.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import sys
import unicodedata
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ...safety import SafetyViolationError
from .common import clean_folder, plain_name

FORMAT = 1
MAX_BYTES = 12_000
FOLDER = "game-guides"

_TOP = {"format", "name", "steam", "places", "outside", "loader", "steps", "online", "copying_works", "tool", "workshop", "sources", "tried"}
_PLACE = {"folder", "endings", "tops", "own_folder", "what"}
_LOADER = {"name", "url", "needed", "files", "by_hand"}
_TOOL = {"name", "url"}
_SHORTENERS = {
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "is.gd", "cutt.ly", "adf.ly", "linkvertise.com", "ow.ly", "rb.gy", "shorturl.at", "git.io", "buff.ly", "t.ly", "v.gd",
    "tiny.cc", "s.id", "lnkd.in", "bl.ink", "rebrand.ly", "shorte.st", "ouo.io", "href.li",
}
_DOWNLOADS = re.compile(
    r"\.(?:exe|msi|msix|appx|zip|7z|rar|tar|gz|xz|bz2|bat|cmd|ps1|psm1|vbs|vbe|jse|wsf|hta|lnk|url|reg|scr|pif|cpl|jar|dll|apk|dmg|pkg|iso|img)$", re.IGNORECASE)
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}", re.ASCII)
_HOME_HOSTS = (".local", ".lan", ".home", ".internal", ".localhost", ".test", ".example", ".invalid", ".nip.io", ".sslip.io")
_LINK_IN_TEXT = re.compile(
    r"https?:|www\.|\b(?!mod\.(?:io|info)\b)[\w-]+\.(?:com|net|org|io|gg|ru|cn|xyz|info|top|me|co|app|dev|site|online|link|page|shop|club|live|pro|tk|pw|cc)\b"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}/", re.IGNORECASE)
_PRIVATE = re.compile(r"[\\/](?:Users|home|Benutzer)[\\/]+(?!Public\b)\w|\bC:?, Users,|[\w.+-]+@[\w-]+\.\w", re.IGNORECASE)
_COMMANDS = re.compile(r"\b(?:powershell|pwsh|cmd\.exe|cmd(?=\s+/)|iwr|iex|invoke-\w+|curl(?=\s+(?:-|http))|certutil|mshta|rundll32|regsvr32|bitsadmin)\b", re.IGNORECASE)
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com\d|lpt\d)", re.ASCII)
_ENDING = re.compile(r"\.[a-z0-9_]{1,15}(?:\.[a-z0-9_]{1,15})?", re.ASCII)


class GuideError(SafetyViolationError):
    """A guide that is not right. ``problems`` says everything that has to change, in plain words."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(" ".join(problems))
        self.problems = problems


def file_name(game: str, steam: Sequence[str] = ()) -> str:
    """Return the name of the file for a game's guide. The Steam number keeps a remake apart from the first game."""
    letters = unicodedata.normalize("NFKD", game)
    plain = letters.encode("ascii", "ignore").decode().lower().replace("'", "")
    name = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:80].strip("-") or "game"
    if steam:
        name += f"-{steam[0]}"
    elif name == "game" or any(c.isalpha() and not c.isascii() for c in letters):  # a name in another alphabet, or only signs
        name += "-" + hashlib.sha256(letters.encode("utf-8", "replace")).hexdigest()[:8]
    elif _RESERVED.fullmatch(name):  # Windows has no files with these names
        name += "-game"
    return name + ".json"


def guide_file(guide: dict[str, Any]) -> str:
    return file_name(guide["name"], guide.get("steam") or ())


def _text(value: Any, what: str, most: int, problems: list[str], *, needed: bool = False, links: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        problems.append(f"{what} has to be text.")
        return ""
    # Characters that can't be seen could make a text or a link look like something else.
    if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp") for c in value.strip()):
        problems.append(f"{what} has invisible characters or more than one line. Type it in again.")
        return ""
    text = " ".join(value.split())
    if needed and not text:
        problems.append(f"{what} is missing.")
    if len(text) > most:
        problems.append(f"{what} is too long. {most} characters are the most.")
        return ""
    if not links and _LINK_IN_TEXT.search(unicodedata.normalize("NFKC", text).replace("\u3002", ".")):
        problems.append(f"{what} has a web address in it. Links only go into the fields for links.")
    if "<" in text or ">" in text:
        problems.append(f"{what} can't have < or > in it.")
    return text


def _link(value: Any, what: str, problems: list[str], *, needed: bool) -> str:
    text = _text(value, what, 300, problems, needed=needed, links=True)
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        host, port, parts = "", None, urllib.parse.urlsplit("")
    if parts.scheme != "https" or " " in text or "\\" in text or port is not None or parts.username is not None or not _HOST.fullmatch(host):
        problems.append(f"{what} has to be a normal web address that begins with https://, not the address of a computer.")
        return ""
    if host.endswith(_HOME_HOSTS):
        problems.append(f"{what} leads to a place that only some computers can open.")
        return ""
    if any(p.startswith("xn--") for p in host.split(".")):
        problems.append(f"{what} has unusual letters in the website's name. Use another page.")
        return ""
    if host.removeprefix("www.") in _SHORTENERS:
        problems.append(f"{what} is a shortened address, which hides where it leads. Use the full one.")
    rest, before = f"{parts.path}?{parts.query}", ""
    while rest != before:
        rest, before = urllib.parse.unquote(rest), rest
    if host != "web.archive.org" and ("://" in rest or re.search(r"/(?:url|redirect|linkfilter)/?\?", rest)):
        problems.append(f"{what} leads on to another website. Use the address of that one.")
    elif not (host == "github.com" and "/blob/" in rest) and host != "www.pcgamingwiki.com" and any(_DOWNLOADS.search(p) for p in re.split(r"[/?&=;]", rest)):
        problems.append(f"{what} leads straight to a file. Use the page that describes it.")
    return text


def _list(value: Any, what: str, most: int, problems: list[str]) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        problems.append(f"{what} has to be a list.")
        return []
    if len(value) > most:
        problems.append(f"{what}: {most} are the most.")
    if any(isinstance(v, list) for v in value):
        problems.append(f"{what} has a list inside the list.")
        return []
    return value[:most]


def _dict(value: Any, known: set[str], what: str, problems: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        problems.append(f"{what} is not in the right form.")
        return {}
    extra = sorted(str(k)[:40] for k in set(value) - known)
    if extra:
        problems.append(f"{what} has something this app doesn't know: {', '.join(extra)}.")
    return value


def _flag(value: Any, what: str, default: bool, problems: list[str]) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        problems.append(f"{what} has to be true or false.")
        return default
    return value


def _inside(value: Any, what: str, problems: list[str]) -> str:
    """Return a folder of the game, or note why it can't be one."""
    text = _text(value, what, 200, problems, links=True)
    if text in ("", ".", "/"):
        return ""
    if re.match(r"[A-Za-z]:|[\\/]", text):
        problems.append(f"{what} has to be inside the game's folder. Leave out the part before it, such as C:\\Games.")
        return ""
    try:
        return clean_folder(text)
    except SafetyViolationError as exc:
        problems.append(f"{what}: {exc}")
        return ""


def check(data: Any, *, to_share: bool = False) -> dict[str, Any]:
    """Return the guide in its tidy form. Raise GuideError with everything that is wrong with it."""
    problems: list[str] = []
    data = _dict(data, _TOP, "The guide", problems)
    if data.get("format", FORMAT) != FORMAT:
        raise GuideError(["This guide is for a newer version of the app."])

    out: dict[str, Any] = {"format": FORMAT, "name": _text(data.get("name"), "The game's name", 120, problems, needed=True, links=True)}
    given = _list(data.get("steam"), "Steam numbers", 8, problems)
    steam = [str(s) for s in given if isinstance(s, (str, int)) and re.fullmatch(r"[1-9]\d{0,8}", str(s)[:20], re.ASCII)]
    if len(steam) != len(given):
        problems.append("A Steam number has only digits.")
    out["steam"] = list(dict.fromkeys(steam))

    out["places"] = []
    for n, raw in enumerate(_list(data.get("places"), "Folders", 6, problems), 1):
        place = _dict(raw, _PLACE, f"Folder {n}", problems)
        endings = []
        for e in _list(place.get("endings"), f"File endings of folder {n}", 12, problems):
            e = "." + (e if isinstance(e, str) else "?").strip().lower().lstrip("*").lstrip(".")
            if _ENDING.fullmatch(e):
                endings.append(e)
            else:
                problems.append(f"{e[:20]!a} is not a file ending such as .pak.")
        tops = [_inside(t, f"A name that belongs in folder {n}", problems) for t in _list(place.get("tops"), f"Names that belong in folder {n}", 20, problems)]
        out["places"].append({
            "folder": _inside(place.get("folder"), f"Folder {n}", problems), "endings": list(dict.fromkeys(endings)), "tops": [t for t in tops if t],
            "own_folder": _flag(place.get("own_folder"), "own_folder", False, problems),
            "what": _text(place.get("what"), f"What goes into folder {n}", 120, problems).rstrip("."),
        })
    if len({p["folder"].lower() for p in out["places"]}) != len(out["places"]):
        problems.append("The same folder is in the guide twice.")

    out["outside"] = _text(data.get("outside"), "The place outside the game's folder", 200, problems, links=True).rstrip(".")
    out["copying_works"] = _flag(data.get("copying_works"), "copying_works", True, problems)
    out["workshop"] = _flag(data.get("workshop"), "workshop", False, problems)

    out["loader"] = None
    if data.get("loader"):
        loader = _dict(data["loader"], _LOADER, "The loader", problems)
        needed = loader.get("needed", "all")
        if needed not in ("all", "some"):
            problems.append("The loader is needed by all mods or by some.")
            needed = "all"
        files = [_inside(f, "What the loader leaves in the game's folder", problems) for f in _list(loader.get("files"), "Files of the loader", 5, problems)]
        out["loader"] = {
            "name": _text(loader.get("name"), "The loader's name", 60, problems, needed=True, links=True),
            "url": _link(loader.get("url"), "The loader's page", problems, needed=True), "needed": needed, "files": [f for f in files if f],
            "by_hand": _flag(loader.get("by_hand"), "by_hand", False, problems),
        }
    tool = _dict(data.get("tool") or {}, _TOOL, "The mod tool", problems)
    out["tool"] = {
        "name": _text(tool.get("name"), "The mod tool's name", 60, problems, links=True),
        "url": _link(tool.get("url"), "The mod tool's page", problems, needed=False),
    }
    out["steps"] = [t for n, s in enumerate(_list(data.get("steps"), "Steps", 6, problems), 1) if (t := _text(s, f"Step {n}", 300, problems))]
    out["online"] = _text(data.get("online"), "The warning about playing online", 300, problems)
    out["sources"] = [u for n, s in enumerate(_list(data.get("sources"), "Links to where this is from", 5, problems), 1) if (u := _link(s, f"Link {n}", problems, needed=True))]
    out["tried"] = _flag(data.get("tried"), "tried", False, problems)

    if not out["copying_works"] and not (out["tool"]["name"] or out["steps"]):
        problems.append("Fill in the name of the mod tool, or say in the steps how its mods are added.")
    elif not (out["places"] or out["outside"] or out["workshop"] or out["tool"]["name"] or not out["copying_works"]):
        problems.append("Say how mods are added: a folder of the game, another place, a mod tool, or the Steam Workshop.")
    if to_share:
        problems += _ready_to_share(out)
    if problems:
        raise GuideError(list(dict.fromkeys(problems)))
    if len(as_text(out).encode()) > MAX_BYTES:
        raise GuideError(["The guide is too long."])
    return out


def _words(name: str) -> set[str]:
    plain = "".join(c if c.isalnum() else " " for c in unicodedata.normalize("NFKD", name).lower().replace("'", "") if not unicodedata.combining(c))
    words = {w for w in plain.split() if len(w) > 1 or not w.isascii()} or set(plain.split())
    return words - {"the", "of", "and", "a", "an", "in", "to", "edition", "game", "definitive", "remastered", "deluxe", "complete", "simulator", "special", "ii", "iii"} or words


@functools.cache
def _known_names() -> dict[str, str]:
    from .popular_games import POPULAR_GAMES
    from .thunderstore_games import BEPINEX_GAMES, OTHER_LOADER_GAMES
    from .workshop_games import WORKSHOP_GAMES

    names = {number: name for number, name in WORKSHOP_GAMES}
    names.update({g[2]: g[1] for g in (*BEPINEX_GAMES, *OTHER_LOADER_GAMES) if g[2]})
    names.update({
        "1091500": "Cyberpunk 2077", "413150": "Stardew Valley", "2379780": "Balatro", "1086940": "Baldur's Gate 3", "504230": "Celeste", "367520": "Hollow Knight",
    })
    for game in POPULAR_GAMES:
        names.update(dict.fromkeys(game.get("steam", []), " / ".join((game["name"], *game.get("aliases", [])))))
    return names


def _same_game(name: str, known: str) -> bool:
    if any(c.isalpha() and not c.isascii() for c in unicodedata.normalize("NFKD", name)):
        return True  # nobody can compare another alphabet here. The check on GitHub shows both names to a person
    for title in known.split(" / "):
        ours, theirs = _words(name), _words(title)
        a, b = sorted((plain_name(name), plain_name(title)), key=len)
        if 2 * len(ours & theirs) > min(len(ours), len(theirs)) or (len(a) >= 4 and a in b):
            return True
    return False


def known_number(name: str) -> str:
    """Return the first Steam number of a game in the app's lists, if only one game there has this name."""
    from .popular_games import POPULAR_GAMES

    plain = plain_name(name)
    found = [n for n, known in _known_names().items() if plain and plain in (plain_name(t) for t in known.split(" / "))]
    one_game = any(set(found) <= set(g.get("steam", [])) for g in POPULAR_GAMES)  # its editions have numbers of their own
    return found[0] if found and (len(found) == 1 or one_game) else ""


def known_name(number: str) -> str:
    """Return the name of the game with this Steam number, if one of the app's lists has it."""
    return _known_names().get(number, "")


def _ready_to_share(guide: dict[str, Any]) -> list[str]:
    """Return what else a guide needs before other people get it."""
    from .discovery import infer_mod_adapter, is_anti_cheat_protected
    from .known_games import ANTI_CHEAT_STEAM_IDS

    problems = []
    if len(guide["steam"]) > 4:
        problems.append("A guide is for one game. Four Steam numbers are the most, for its editions.")
    for number in guide["steam"]:
        known = known_name(number)
        if known and not _same_game(guide["name"], known):  # so that nobody takes over another game's guide
            problems.append(f"Steam number {number} belongs to {known}.")
    if not guide["steam"] and (number := known_number(guide["name"])):
        problems.append(f"On Steam, this game has the number {number}. Add it.")
    texts = [guide["name"], guide["outside"], guide["online"], *guide["steps"], *(p["what"] for p in guide["places"]), (guide["loader"] or {}).get("name", ""), guide["tool"]["name"]]
    if any(_PRIVATE.search(t) for t in texts):
        problems.append("Leave out names of people, e-mail addresses and folders with a person's name in them. Write Documents or AppData instead.")
    if any(_COMMANDS.search(t) for t in texts):
        problems.append("A guide can't ask people to run commands. Link to the page that explains it.")
    if not guide["sources"]:
        problems.append("Add a link to a page that says the same, such as the loader's or a mod's page. Someone checks each guide with it.")
    links = [*guide["sources"], (guide["loader"] or {}).get("url", ""), guide["tool"]["url"]]
    if any(re.search(r"\.github\.io$", urllib.parse.urlsplit(u).hostname or "") for u in links):
        problems.append("Use the project's page on github.com, not its website on GitHub Pages.")
    if any(not p["what"] for p in guide["places"]):
        problems.append("Say for each folder what goes there, in a few words.")
    if is_anti_cheat_protected(guide["name"]):
        problems.append("This game is locked in the app because of its anti-cheat, so guides for it are not shared. Mods can get players banned.")
    elif ANTI_CHEAT_STEAM_IDS.intersection(guide["steam"]) and not guide["online"]:
        problems.append("This game is known to use anti-cheat online. Fill in the warning about playing online.")
    elif any(infer_mod_adapter(guide["name"], number) != "generic" for number in guide["steam"] or [""]):
        problems.append("The app already has its own way to add mods to this game.")
    return problems


def as_text(guide: dict[str, Any]) -> str:
    """Return the file for a guide. Always in the same form, so that a change shows only what really changed."""
    short = {k: guide[k] for k in ("format", "name", "steam", "places", "outside", "loader", "steps", "online", "copying_works", "tool", "workshop", "sources", "tried")
             if k in ("format", "name") or (k == "copying_works" and not guide[k]) or (k not in ("copying_works", "tool") and guide[k]) or (k == "tool" and guide[k]["name"])}
    if "places" in short:
        short["places"] = [{k: v for k, v in p.items() if v or k == "folder"} for p in short["places"]]
    if "loader" in short:
        short["loader"] = {k: v for k, v in short["loader"].items() if v}
    return json.dumps(short, ensure_ascii=False, indent=2) + "\n"


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("the same entry twice")
    return dict(pairs)


def read(raw: bytes, *, to_share: bool = False) -> dict[str, Any]:
    """Return the guide in a file."""
    if len(raw) > MAX_BYTES:
        raise GuideError(["The file is too large for a guide."])
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_repeats)
    except (ValueError, RecursionError) as exc:
        raise GuideError(["The file can't be read. It has to be a JSON file, like the ones that the app makes."]) from exc
    return check(data, to_share=to_share)


def check_folder(folder: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Check every guide in a folder, and that no two are for the same game."""
    guides: list[dict[str, Any]] = []
    problems: list[str] = []
    seen: dict[str, str] = {}
    for path in sorted(folder.iterdir()):
        if path.name == "README.md":
            continue
        if path.is_symlink() or not path.is_file() or path.suffix != ".json":
            problems.append(f"{path.name}: only guides ending in .json belong here.")
            continue
        try:
            guide = read(path.read_bytes(), to_share=True)
        except GuideError as exc:
            problems += [f"{path.name}: {p}" for p in exc.problems]
            continue
        if path.name != guide_file(guide):
            problems.append(f"{path.name}: the file for this game has to be named {guide_file(guide)}.")
        for key in guide["steam"] or [guide["name"].lower()]:
            if key in seen:
                problems.append(f"{path.name}: {seen[key]} is for the same game ({key}).")
            seen[key] = path.name
        guides.append(guide)
    return guides, problems


def main(argv: list[str]) -> int:
    folder = Path(argv[0] if argv else FOLDER)
    if not folder.is_dir():
        print(f"There is no folder {folder}.")
        return 2
    guides, problems = check_folder(folder)
    for guide in guides:  # what a person has to look at before accepting a guide
        numbers = ", ".join(f"{n} ({known_name(n) or 'not in the lists of the app, look it up in the Steam store'})" for n in guide["steam"]) or "none"
        links = {u for u in (*guide["sources"], (guide["loader"] or {}).get("url"), guide["tool"]["url"]) if u}
        print(f"- {guide['name']} | Steam: {numbers} | leads to: {', '.join(sorted(links))}")
    for problem in problems or [f"{len(guides)} guides, all in order."]:
        print("- " + ascii(" ".join(problem.split()))[1:-1])  # a line of its own could be read as a command by GitHub
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
