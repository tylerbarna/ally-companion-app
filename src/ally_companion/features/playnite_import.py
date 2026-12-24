"""Turn files exported from Playnite into play sessions and totals. Playnite itself is never opened or changed.

Two kinds of files are understood: the sessions of the GameActivity add-on (its CSV export, or its JSON file per game),
and a CSV of the whole library from an exporter add-on, which has totals only.
"""

from __future__ import annotations

import bisect
import csv
import functools
import hashlib
import io
import json
import math
import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

from ..safety import SafetyViolationError
from .game_info import _same

MAX_FILES = 5000
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ALL_BYTES = 512 * 1024 * 1024
MAX_ROWS = 200_000
MAX_CELL = 1024 * 1024  # a description or note in a library export
MAX_TEXT = 200
_DAY = 86400
_LONGEST_TOTAL = 100 * 366 * _DAY
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
# Playnite is from 2016. An empty .NET date is the year 1.
_FIRST_REAL_DATE = datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp()

# The column names Playnite and the add-ons use, in the languages of their public translations.
_HEADERS = {
    "name": "name|game|game name|gamename|nom|nombre|nome|nazwa|название|название игры|名称|名稱|タイトル|naam|jméno|isim|이름|게임 이름|назва|név|namn|titel",
    "source": "source|sources|quelle|quellen|fuente|fuentes|sorgente|sorgenti|fonte|fontes|źródło|źródła|источник|источники|来源|來源|ソース|bron|bronnen|"
              "zdroj|zdroje|kaynak|kaynaklar|소스|джерело|джерела|forrás|források|källkod|källor",
    "session": "date session|datesession|session date|date de la session|datum sitzung|data sessione|sessão de data|data sesji|дата сессии|会话日期|セッションの日付",
    "time": "time played|playtime|playtimeseconds|playtimeformatted|zeit gespielt|temps de jeu|tiempo jugado|tempo di gioco|tempo de jogo|tempo jogado|"
            "czas gry|времени в игре|游玩时间|遊玩時數|プレイ時間|tijd gespeeld|odehraný čas|oynama süresi|플레이 시간|часу зіграно|játékidő|speltid",
    "count": "play count|playcount|spielhäufigkeit|nombre de sessions|veces jugado|numero di partite|vezes jogado|número de sessões de jogo|liczba uruchomień|"
             "запускалась раз(а)|游玩次数|遊玩次數|プレイ回数|aantal keer gespeeld|počet zahrání|oynanma sayısı|플레이 횟수|разів зіграно|indítások száma|antal speltillfällen",
    "last": "last played|lastactivity|last activity|zuletzt gespielt|dernière activité|jugado por última vez|giocato l'ultima volta|última sessão|"
            "última sessão de jogo|ostatnio uruchomiono|последний запуск|上次游玩|最後遊玩|最後のプレイ|laatst gespeeld|naposledy hráno|son oynanma|"
            "최근 플레이|востаннє зіграно|utoljára játszva|senast aktivitet",
    "game_id": "game id|gameid|spiel-id|id jeu|id del juego|id del gioco|id do jogo|id gry|id игры|游戏 id|遊戲 id|ゲーム id|spel id|id hry|oyun kimliği|"
               "게임 id|ігровий id|játék azonosító|spel-id",
    "plugin_id": "pluginid|plugin id",
    "playnite_id": "id",
    # Other dates in a library export, so that they are not taken for the day of a session.
    "": "added|hinzugefügt|ajouté le|añadido|aggiunto|adicionado|dodano|добавлено|添加日期|已新增|追加日|toegevoegd|přidáno|eklenme|추가일|додано|hozzáadva|tillagd|"
        "date modified|datum: geändert|dernière modification|fecha de modificación|data di modifica|data de modificação|data modyfikacji|дата изменения|"
        "修改日期|更新日|datum gewijzigd|datum změny|değiştirilme tarihi|변경된 날짜|дата зміни|módosítás dátuma|ändrad datum|"
        "recent activity|letzte aktivität|activité récente|actividad reciente|attività recenti|atividade recente|actividade recente|ostatnia aktywność|"
        "недавняя активность|最近动态|近期活動|最近のアクティビティ|recente activiteit|nedávná aktivita|son etkinlik|최근 활동|останні дії|aktivitás|senaste aktivitet|"
        "release date|erscheinungsdatum|date de sortie|fecha de publicación|data di uscita|data de lançamento|data wydania|дата выхода|发行日期|發行日期|発売日|"
        "datum van uitgave|datum vydání|çıkış tarihi|출시일|дата випуску|megjelenési dátum|utgivningsdatum",
}


def _header_key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).lower().replace("i̇", "i").split())


_FIELD_OF = {_header_key(word): field for field, words in _HEADERS.items() for word in words.split("|")}
_FIELDS = tuple(field for field in _HEADERS if field)

_PLUGIN_STORES = {
    "cb91dfc9-b977-43bf-8e70-55f46e410fab": "steam",
    "aebe8b7c-6dc3-4a66-af31-e7375c6b5e9e": "gog",
    "00000002-dbd1-46c6-b5d0-b1ba559d10e4": "epic",
    "7e4fbb5e-2ae3-48d4-8ba0-6b30e7a4e287": "xbox",
}
_NO_PLUGIN = "00000000-0000-0000-0000-000000000000"
_SOURCE_STORES = {
    "steam": "steam", "gog": "gog", "gog.com": "gog", "epic": "epic", "epic games": "epic", "epic games store": "epic",
    "xbox": "xbox", "xbox game pass": "xbox", "xbox app": "xbox", "pc game pass": "xbox", "microsoft store": "xbox",
    # The add-on writes its own name for games without a source.
    "": "", "playnite": "",
}

_ISO_DATE = re.compile(
    r"(\d{4})(?:-|/|\. ?)(\d{1,2})(?:-|/|\. ?)(\d{1,2})\.?(?:[T ](\d{1,2})[:.](\d\d)(?:[:.](\d\d)(?:[.,]\d+)?)?)?\s?(Z|[+-]\d\d:?\d\d)?", re.ASCII
)
_OTHER_DATE = re.compile(
    r"(\d{1,2})(-|/|\. ?)(\d{1,2})(?:-|/|\. ?)(\d{4})(?:,? (\d{1,2})[:.](\d\d)(?:[:.](\d\d))? ?(AM|PM)?)?", re.ASCII | re.IGNORECASE
)
_JSON_DATE = re.compile(r"/Date\((-?\d{1,17})([+-]\d{4})?\)/", re.ASCII)
_CLOCK = re.compile(r"(?:(\d+)\.)?(\d+):([0-5]\d):([0-5]\d)(?:[.,]\d+)?", re.ASCII)
_AMOUNT = re.compile(r"(\d+(?:[.,]\d+)?)\s*([^\W\d_]+)\.?\s*")
_UNITS = {
    **dict.fromkeys(("d", "day", "days", "tag", "tage", "jour", "jours", "día", "días", "giorni", "dias"), _DAY),
    **dict.fromkeys(("h", "hr", "hrs", "hour", "hours", "std", "stunde", "stunden", "heure", "heures", "hora", "horas", "ora", "ore", "godz", "ч"), 3600),
    **dict.fromkeys(("m", "min", "mins", "minute", "minutes", "minuten", "minuto", "minutos", "minuti", "мин"), 60),
    **dict.fromkeys(("s", "sec", "secs", "second", "seconds", "sek", "sekunden", "seconde", "secondes", "segundos", "secondi", "сек"), 1),
}

LEFT_OUT = {
    "zero": "They have no playing time.",
    "negative": "Their playing time is below zero.",
    "no_time": "Their playing time could not be read.",
    "too_long": "They are longer than 24 hours, so the PC was probably asleep.",
    "future": "They are in the future.",
    "unclear_date": "Their day or time could not be read.",
    "clock_change": "They started in the hour that happens twice or not at all when the clocks change.",
    "overlap": "They overlap with a session of the same game that is already there.",
    "double": "They are already there.",
    "damaged": "Their line in the file is damaged.",
}


# A library of thousands of games is compared with everything installed.
clean_name = functools.lru_cache(20_000)(_same)


def _text(value: Any) -> str:
    """One line of plain text. A name such as "=1+1" stays what it is, because nothing here ever runs it."""
    raw = value[:MAX_TEXT * 4] if isinstance(value, str) else ""
    plain = "".join(" " if c.isspace() or (k := unicodedata.category(c)) == "Cc" else "" if k in ("Cf", "Cs") else c for c in raw)
    return " ".join(plain.split())[:MAX_TEXT]


def _name_key(name: str) -> str:
    """The name as it goes into session ids. Changing this would import everything a second time."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def _decode(data: bytes) -> str:
    try:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = data.decode("utf-16")
        elif len(data) >= 4 and data[1] == 0 != data[0] and data[3] == 0:
            text = data.decode("utf-16-le")
        elif len(data) >= 4 and data[0] == 0 != data[1] and data[2] == 0:
            text = data.decode("utf-16-be")
        else:
            text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        # Another code page would turn names into wrong ones without anybody noticing.
        raise SafetyViolationError("This file was saved in an old text format. Export it again, or save it as UTF-8.") from exc
    # The add-on can write the mark at the start twice.
    return text.lstrip("\ufeff").replace("\0", "")


def _number(raw: Any) -> float | None:
    """A number with a point or a comma. None for "3.600", which can be 3.6 or 3600."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw) if abs(raw) < 1e18 else math.inf
    text = str(raw or "").strip()
    if not re.fullmatch(r"-?\d+([.,]\d+)?", text, re.ASCII) or re.fullmatch(r"-?\d{1,3}[.,]\d{3}", text, re.ASCII):
        return None
    return float(text.replace(",", ".")) if len(text) < 19 else math.inf


def _seconds(raw: Any) -> float | None:
    """Playing time from seconds, "1:23:45", ".NET" days such as "1.02:03:04", or "5 h 30 min"."""
    number = _number(raw)
    if number is not None or not isinstance(raw, str):
        return number
    text = raw.strip().lower()[:60]
    if match := _CLOCK.fullmatch(text.lstrip("-")):
        days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
        return (days * _DAY + hours * 3600 + minutes * 60 + seconds) * (-1 if text.startswith("-") else 1)
    parts = _AMOUNT.findall(text)
    if not parts or _AMOUNT.sub("", text).strip() or any(unit not in _UNITS for _, unit in parts):
        return None
    return sum(float(amount.replace(",", ".")) * _UNITS[unit] for amount, unit in parts)


def _date(raw: Any, day_first: bool | None = None) -> tuple[datetime | None, bool]:
    """Return the date, with a time zone only if the text names one, and whether day and month could be swapped."""
    text = " ".join(str(raw or "").split())[:60]
    try:
        if match := _JSON_DATE.fullmatch(text):
            offset = _zone_of(match[2]) if match[2] else timezone.utc
            return (_EPOCH + timedelta(milliseconds=int(match[1]))).astimezone(offset), False
        if match := _ISO_DATE.fullmatch(text):
            numbers = [int(part or 0) for part in match.groups()[:6]]
            return datetime(*numbers, tzinfo=_zone_of(match[7]) if match[7] else None), False
        if match := _OTHER_DATE.fullmatch(text):
            first, sign, second, year, hour, minute, second_, half = match.groups()
            a, b, h = int(first), int(second), int(hour or 0)
            if half:
                if not 1 <= h <= 12:
                    return None, False
                h = h % 12 + (12 if half.upper() == "PM" else 0)
            swapped = a <= 12 and b <= 12 and a != b and not sign.startswith(".")
            if swapped and day_first is None:
                return None, True
            first_is_day = day_first if swapped else sign.startswith(".") or a > 12
            day, month = (a, b) if first_is_day else (b, a)
            return datetime(int(year), month, day, h, int(minute or 0), int(second_ or 0)), False  # noqa: DTZ001 (the text names no zone)
    except (OverflowError, ValueError):
        pass
    return None, False


def _zone_of(text: str) -> timezone:
    if text == "Z":
        return timezone.utc
    digits = text[1:].replace(":", "")
    return timezone((-1 if text[0] == "-" else 1) * timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))


def _here(date: datetime) -> datetime:
    """The same reading of the clock, in the time zone of this computer. Python takes a date without a zone for that."""
    return date


def _to_epoch(date: datetime, zone: str) -> tuple[int | None, int | None]:
    """Return the moment and its distance to UTC in minutes. No moment for an hour the clock had twice or never."""
    if date.tzinfo:
        minutes = int(date.utcoffset().total_seconds() // 60)
        # "Z" says when it was, not which time the clock on the wall showed.
        return math.floor(date.timestamp()), minutes if date.tzinfo is not timezone.utc else None
    if zone == "utc":
        return int(date.replace(tzinfo=timezone.utc).timestamp()), None
    local = _here(date)
    try:
        moment, other = local.timestamp(), local.replace(fold=1).timestamp()
    except (OSError, OverflowError, ValueError):
        return None, None
    if moment != other:
        return None, None
    return int(moment), int((date.replace(tzinfo=timezone.utc).timestamp() - moment) // 60)


def _check_zone(zone: Any) -> str:
    # Others would need a list of time zones, which Windows does not bring along for Python.
    if zone not in ("", None, "here", "utc"):
        raise SafetyViolationError("The app does not know this time zone. Choose another one.")
    return zone or ""


def _read_table(text: str) -> tuple[list[str], list[list[str]]]:
    """Return the first line and the other lines, with whichever separator makes the first line make sense."""
    chosen = re.match(r"sep=([;,\t|])\r?\n", text, re.IGNORECASE)
    if chosen:
        text = text[chosen.end():]
    separators = chosen[1] if chosen else ";,\t|"

    def lines(separator: str) -> Any:
        return csv.reader(io.StringIO(text, newline=""), delimiter=separator)

    before = csv.field_size_limit(MAX_CELL)
    try:
        def fit(separator: str) -> tuple[int, int]:
            first = next(lines(separator), [])
            return sum(_header_key(cell) in _FIELD_OF for cell in first), len(first)

        reader = lines(max(separators, key=fit))
        header = [_text(cell) for cell in next(reader, [])]
        rows: list[list[str]] = []
        for row in reader:
            if len(rows) >= MAX_ROWS:
                raise SafetyViolationError(f"This file has more than {MAX_ROWS} lines. Export fewer games at a time.")
            if any(cell.strip() for cell in row):
                rows.append(row)
    except csv.Error as exc:
        raise SafetyViolationError("This file is damaged. Export it again.") from exc
    finally:
        csv.field_size_limit(before)
    return header, rows


def _columns(header: list[str], rows: list[list[str]], answer: dict[str, Any] | None) -> tuple[dict[str, list[int]], list[str]]:
    """Return the columns of each field, and which fields a person has to point out."""
    found: dict[str, list[int]] = {}
    unknown = []
    for at, cell in enumerate(header):
        field = _FIELD_OF.get(_header_key(cell))
        if field is None:
            unknown.append(at)
        elif field:
            found.setdefault(field, []).append(at)
    if answer is not None:
        for field, at in answer.items():
            if field not in _FIELDS or not (at is None or (type(at) is int and 0 <= at < len(header))):
                raise SafetyViolationError("This column is not in the file. Choose the columns again.")
            found = {f: [c for c in columns if c != at] for f, columns in found.items()}
            found[field] = [] if at is None else [at]
        found = {f: columns for f, columns in found.items() if columns}
        unknown = []
    sample = [row for row in rows[:200] if len(row) == len(header)]

    def mostly(at: int, test: Callable[[str], Any]) -> bool:
        cells = [row[at].strip() for row in sample if row[at].strip()]
        return bool(cells) and sum(bool(test(c)) for c in cells) >= 0.9 * len(cells)

    clocks = [at for at in unknown if mostly(at, _CLOCK.fullmatch)]
    if "time" not in found and len(clocks) == 1:
        # Only playing time looks like 1:23:45, and the same number in seconds stands next to it.
        found["time"] = [
            *(at for at in unknown if at not in clocks and mostly(at, str.isdecimal)
              and all(_seconds(r[at]) == _seconds(r[clocks[0]]) for r in sample)),
            *clocks,
        ]
    dates = [at for at in unknown if mostly(at, lambda c: _date(c)[0] or _date(c)[1])]
    missing = [field for field in ("name",) if field not in found]
    if dates and "session" not in found:
        missing.append("session")
    if not {"time", "count", "last"} & set(found) or ("session" in found and "time" not in found):
        missing.append("time")
    return found, missing


def _guess(header: list[str], rows: list[list[str]], found: dict[str, list[int]]) -> dict[str, int]:
    """What the page can preselect in its question. It is never used without an answer."""
    taken = {at for columns in found.values() for at in columns}
    guess = {field: columns[0] for field, columns in found.items()}
    row = next((r for r in rows if len(r) == len(header)), [])
    for at, cell in enumerate(row):
        field = "session" if any(_date(cell)) else "time" if _seconds(cell) is not None else "name"
        if at not in taken and field not in guess:
            guess[field] = at
    return guess


class _Reader:
    """Collects sessions and totals from all files, and what has to be asked."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.zones = {kind: _check_zone((answers.get("time_zone") or {}).get(kind)) for kind in ("csv", "json")}
        self.rows: list[dict[str, Any]] = []
        self.totals: list[dict[str, Any]] = []
        self.questions: list[dict[str, Any]] = []
        self.problems: list[dict[str, str]] = []
        self.no_zone: dict[str, dict[str, Any]] = {}
        self.damaged: list[dict[str, Any]] = []

    def read(self, label: str, data: bytes) -> None:
        if len(data) > MAX_FILE_BYTES:
            raise SafetyViolationError("This file is too large.")
        text = _decode(data)
        if not text.strip():
            raise SafetyViolationError("This file is empty.")
        if text.lstrip()[0] in "{[":
            self._json(label, text)
        else:
            self._csv(label, text)

    def _session(self, kind: str, label: str, date: datetime | None, **more: Any) -> None:
        waits = bool(date and not date.tzinfo and not self.zones[kind])
        if waits:
            asked = self.no_zone.setdefault(kind, {"files": [], "sessions": 0, "example": date.isoformat(" ")})
            asked["sessions"] += 1
            if label not in asked["files"]:
                asked["files"].append(label)
        self.rows.append({"kind": kind, "date": date, "waits": waits, **more})

    def _json(self, label: str, text: str) -> None:
        try:
            data = json.loads(text)
        except (RecursionError, ValueError) as exc:
            raise SafetyViolationError("This file is damaged. Copy it from Playnite again.") from exc
        items = data.get("Items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise SafetyViolationError("This is not a file with the sessions of a game from GameActivity.")
        name, playnite_id = _text(data.get("Name")), _text(data.get("Id")).lower()
        if len(items) > MAX_ROWS:
            raise SafetyViolationError(f"This file has more than {MAX_ROWS} sessions.")
        for item in items:
            if not isinstance(item, dict):
                self.damaged.append({"game": name, "reason": "damaged", "when": ""})
                continue
            self._session(
                "json", label, _date(item.get("DateSession"))[0], name=name, playnite_id=playnite_id, store="", store_id="",
                seconds=_number(item.get("ElapsedSeconds")), when=_text(item.get("DateSession")),
            )

    def _csv(self, label: str, text: str) -> None:
        header, rows = _read_table(text)
        found, missing = _columns(header, rows, (self.answers.get("columns") or {}).get(label))
        if missing:
            if len(header) < 2 or not rows:
                raise SafetyViolationError("This is not a list of games or sessions from Playnite.")
            self.questions.append({
                "kind": "columns", "file": label, "missing": missing, "columns": header, "guess": _guess(header, rows, found),
                "sample": [[_text(cell) for cell in row] for row in rows[:3]],
                "text": "Some columns of this file were not recognized. Choose what they are.",
            })
            return
        order = {"day_first": True, "month_first": False}.get((self.answers.get("date_order") or {}).get(label))
        dates = [at for field in ("session", "last") for at in found.get(field, [])[:1]]
        cells = [row[at] for at in dates for row in rows if at < len(row)]
        unclear = [cell for cell in cells if _date(cell)[1]]
        if unclear and order is None:
            # One 23/12 in the file settles all others.
            shapes = [_OTHER_DATE.fullmatch(" ".join(cell.split())) for cell in cells]
            days = {int(m[1]) > 12 for m in shapes if m and not m[2].startswith(".") and max(int(m[1]), int(m[3])) > 12}
            order = days.pop() if len(days) == 1 else None
            if order is None:
                self.questions.append({
                    "kind": "date_order", "file": label, "example": _text(unclear[0]), "options": ["day_first", "month_first"],
                    "text": "Does the day or the month come first in the dates of this file?",
                })
                return

        for row in rows:
            def cell(field: str, row: list[str] = row) -> str:
                return next((row[at] for at in found.get(field, []) if row[at].strip()), "")

            if len(row) != len(header):
                self.damaged.append({"game": "", "reason": "damaged", "when": ""})
                continue
            plugin, source = _text(cell("plugin_id")).lower(), _text(cell("source")).lower()
            store = _SOURCE_STORES.get(source, "other") if plugin in ("", _NO_PLUGIN) else _PLUGIN_STORES.get(plugin, "other")
            store_id = _text(cell("game_id")) if store and plugin != _NO_PLUGIN else ""
            if store in ("steam", "gog") and not store_id.isdecimal():
                store_id = ""  # A game somebody added by hand has a made-up id.
            times = [t for t in (_seconds(row[at]) for at in found.get("time", [])) if t is not None]
            entry = {
                "name": _text(cell("name")), "playnite_id": _text(cell("playnite_id")).lower(), "store": store, "store_id": store_id,
                "seconds": times[0] if times else None,
            }
            if "session" in found:
                self._session("csv", label, _date(cell("session"), order)[0], when=_text(cell("session")), **entry)
                continue
            last, count = _date(cell("last"), order)[0], _number(cell("count"))
            # Playnite writes 0 for games it knows nothing about.
            usable = entry["seconds"] is not None and 0 < entry["seconds"] <= _LONGEST_TOTAL
            self.totals.append({
                **entry, "seconds": int(entry["seconds"]) if usable else None,
                "play_count": int(count) if count and 0 < count < 1e9 else None,
                "last_activity": last.isoformat() if last and last.year >= 2000 else None,
            })


def _add_store_ids(rows: list[dict[str, Any]], totals: list[dict[str, Any]]) -> None:
    """Files with sessions have no store id. A library file picked together with them does."""
    by_id = {t["playnite_id"]: t for t in totals if t["playnite_id"]}
    by_name: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for total in totals:
        for store in {total["store"], ""}:
            by_name.setdefault((_name_key(total["name"]), store), []).append(total)
    for row in rows:
        same = by_name.get((_name_key(row["name"]), row["store"]), [])
        same = [t for t in same if t["name"] == row["name"]] or same
        total = by_id.get(row["playnite_id"]) or (same[0] if len(same) == 1 else None)
        if total:
            row["name"] = row["name"] or total["name"]
            row["store"], row["store_id"] = total["store"], total["store_id"]


def _group_keys(rows: list[dict[str, Any]]) -> None:
    """Give each row the key of its game. Two stores make two games, and a row without a store joins the only one.

    So do two ids: DOOM and Doom are different games in the same store.
    """
    stores: dict[str, set[str]] = {}
    for row in rows:
        row["who"] = _name_key(row["name"]) or row["playnite_id"]
        stores.setdefault(row["who"], set()).add(row["store"])
    for row in rows:
        name = row["who"]
        known = stores[name] - {""}
        store = row["store"] or (next(iter(known)) if len(known) == 1 else "")
        row["key"] = f"{store}|{name}"
    ids: dict[str, dict[str, set[str]]] = {}
    for row in rows:
        for kind in ("store_id", "playnite_id"):
            ids.setdefault(row["key"], {}).setdefault(kind, set()).update({row[kind]} - {""})
    for row in rows:
        kind = "store_id" if ids[row["key"]]["store_id"] else "playnite_id"
        if len(ids[row["key"]][kind]) > 1 and row[kind]:
            row["key"] += f"|{row[kind]}"


@functools.lru_cache(20_000)
def _without_edition(name: str) -> str:
    return re.sub(r"( (standard|deluxe|ultimate|complete|definitive|premium|gold|goty|game of the year|enhanced|special|\d{4}))?( edition)$", "", clean_name(name))


def _match(game: dict[str, Any], installed: list[dict[str, Any]]) -> None:
    """Say which installed game this is: by store id, then by exact name, then by the name without signs and accents."""
    store, store_id, name = game["store"], game["store_id"], game["name"]

    def settle(how: str, found: list[dict[str, Any]]) -> None:
        only = found[0] if how != "unsure" and len(found) == 1 else None
        game.update(match=how if only else "unsure", installed=only, candidates=[] if only else found)

    if store_id:
        found = [i for i in installed if (i["store"], i["store_id"]) == (store, store_id)]
        if found:
            return settle("store_id", found[:1])
    for how, same in (("name", lambda n: n == name), ("clean_name", lambda n: clean_name(n) == clean_name(name) != "")):
        found = [i for i in installed if same(i["name"])]
        if found:
            fits = [i for i in found if not store or i["store"] == store]
            # Xbox games are listed by folder name here. In the other stores another id is another game.
            other_id = store_id and store in ("steam", "gog", "epic")
            return settle(how if fits and not other_id else "unsure", fits or found)
    found = [i for i in installed if _without_edition(name) and _without_edition(i["name"]) == _without_edition(name)]
    if found:
        return settle("unsure", found)
    game.update(match="not_installed", installed=None, candidates=[])


def _installed(games: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    out = {}
    for game in games:
        store = str(game.get("store") or "").replace("steam_archived", "steam")
        store_id = str(game.get("store_id") or game.get("id") or "")
        out[store, store_id] = {"key": f"{store}:{store_id}", "store": store, "store_id": store_id, "name": str(game.get("name") or "")}
    return list(out.values())


def _identities(session: dict[str, Any]) -> list[tuple[str, ...]]:
    found: list[tuple[str, ...]] = [("name", clean_name(str(session.get("game") or "")))]
    if session.get("store") and session.get("store_id"):
        found.append(("id", str(session["store"]), str(session["store_id"])))
    return [f for f in found if f[-1]]


_FURTHEST_ZONES = 26 * 3600


class _Timeline:
    """Knows when each game was already played, so that no evening is counted twice."""

    def __init__(self, existing: Iterable[dict[str, Any]]) -> None:
        self.ids: set[str] = set()
        self.lengths: dict[tuple[Any, ...], list[tuple[int, str]]] = {}
        self.spans: dict[tuple[str, ...], list[tuple[int, int]]] = {}
        for session in sorted(existing, key=lambda s: _epoch(s.get("start")) or 0):
            self._keep(session, "saved")

    def _keep(self, session: dict[str, Any], origin: str) -> None:
        start, end = _epoch(session.get("start")), _epoch(session.get("end"))
        self.ids.add(str(session.get("id") or ""))
        if start is None:
            return
        for who in _identities(session):
            if session.get("source") == "playnite":
                bisect.insort(self.lengths.setdefault((who, int(_number(session.get("seconds")) or 0)), []), (start, origin))
            # Spans that touch become one, so that only the nearest one has to be looked at.
            spans = self.spans.setdefault(who, [])
            span = (start, max(end or start, start))
            at = bisect.bisect_left(spans, span)
            while at > 0 and spans[at - 1][1] >= span[0]:
                at -= 1
                span = (spans[at][0], max(span[1], spans.pop(at)[1]))
            while at < len(spans) and spans[at][0] <= span[1]:
                span = (span[0], max(span[1], spans.pop(at)[1]))
            spans.insert(at, span)

    def overlaps(self, session: dict[str, Any]) -> bool:
        """Say whether this game was already played during the session."""
        for who in _identities(session):
            spans = self.spans.get(who, [])
            at = bisect.bisect_right(spans, (session["end"], 0))
            # One second can come from rounding.
            if at and spans[at - 1][1] - 1 > session["start"]:
                return True
        return False

    def add(self, session: dict[str, Any], origin: str) -> str:
        """Take the session in and return "", or return the reason why it is left out."""
        start = session["start"]
        if session["id"] in self.ids:
            return "double"
        for who in _identities(session):
            same = self.lengths.get((who, session["seconds"]), [])
            near = slice(bisect.bisect_left(same, (start - _FURTHEST_ZONES, "")), bisect.bisect_left(same, (start + _FURTHEST_ZONES + 1, "")))
            # The same length to the second, whole quarter hours apart: the same session read with another time zone.
            if any(origin != other_origin and (start - other) % 900 == 0 for other, other_origin in same[near]):
                return "double"
        if self.overlaps(session):
            return "overlap"
        self._keep(session, origin)
        return ""


def _epoch(value: Any) -> int | None:
    """Seconds since 1970 from a number, or from an ISO text with a time zone."""
    if isinstance(value, str):
        date = _date(value)[0]
        return math.floor(date.timestamp()) if date and date.tzinfo else None
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _day(session: dict[str, Any], at: str) -> str:
    offset = session["utc_offset"]
    moment = datetime.fromtimestamp(session[at], timezone.utc)
    return moment.astimezone(None if offset is None else timezone(timedelta(minutes=offset))).date().isoformat()


def _left_out(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "reason": reason, "text": text, "count": len(same),
            "examples": [{"game": i["game"], "when": i["when"]} for i in same[:5]],
        }
        for reason, text in LEFT_OUT.items()
        if (same := [i for i in items if i["reason"] == reason])
    ]


def preview(
    files: Iterable[tuple[str, bytes]],
    installed_games: Iterable[dict[str, Any]],
    existing_sessions: Iterable[dict[str, Any]],
    *,
    answers: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Say what these files hold and what would be added. Saves nothing.

    ``answers`` holds what a person said to an earlier preview's ``questions``: ``{"columns": {file: {field: number or
    None}}, "time_zone": {"csv" or "json": "here" or "utc"}, "date_order": {file:
    "day_first" or "month_first"}}``.
    """
    now = time.time() if now is None else now
    reader = _Reader(answers or {})
    labels: set[str] = set()
    size = 0
    for number, (raw_name, data) in enumerate(files, 1):
        size += len(data)
        if number > MAX_FILES or size > MAX_ALL_BYTES:
            raise SafetyViolationError("These are too many files for one import. Choose fewer at a time.")
        label = base = _text(raw_name) or "File"
        copies = 1
        while label in labels:
            copies += 1
            label = f"{base} ({copies})"
        labels.add(label)
        try:
            reader.read(label, data)
        except SafetyViolationError as exc:
            reader.problems.append({"file": label, "text": str(exc)})
        if len(reader.rows) + len(reader.totals) > MAX_ROWS:
            raise SafetyViolationError(f"These files have more than {MAX_ROWS} sessions. Import fewer at a time.")

    _add_store_ids(reader.rows, reader.totals)
    _group_keys([*reader.rows, *reader.totals])
    games: dict[str, dict[str, Any]] = {}
    for row in [*reader.totals, *reader.rows]:
        game = games.setdefault(row["key"], {
            "key": row["key"], "name": row["name"] or "Game without a name", "store": row["key"].split("|")[0], "store_id": "",
            "sessions": 0, "seconds": 0, "total_seconds": None, "play_count": None, "last_activity": None,
        })
        game["store_id"] = game["store_id"] or row["store_id"]
    for total in reader.totals:
        game = games[total["key"]]
        for field, value in (("total_seconds", total["seconds"]), *((f, total[f]) for f in ("play_count", "last_activity"))):
            # A game listed twice shows its larger total, because the smaller one may be part of it.
            game[field] = max((v for v in (game[field], value) if v is not None), default=None)
    installed = _installed(installed_games)
    for game in games.values():
        _match(game, installed)

    left_out, ready, waiting = reader.damaged, [], 0
    for row in reader.rows:
        waiting += row["waits"]
        if row["waits"]:
            continue
        start, offset = _to_epoch(row["date"], reader.zones[row["kind"]]) if row["date"] else (None, None)
        seconds = row["seconds"]
        reason = (
            "unclear_date" if row["date"] is None or row["date"].year < 2000
            else "clock_change" if start is None
            else "no_time" if seconds is None
            else "negative" if seconds < 0
            else "zero" if seconds < 1
            else "too_long" if seconds > _DAY
            # Two clocks can differ by a few minutes.
            else "future" if start + seconds > now + 300
            else ""
        )
        if reason:
            left_out.append({"game": row["name"], "when": row["when"], "reason": reason})
            continue
        game = games[row["key"]]
        known = game["installed"] or game
        ready.append({
            "id": hashlib.sha256(f"playnite|{row['who']}|{start}".encode()).hexdigest()[:24],
            "game": known["name"], "store": known["store"], "store_id": known["store_id"],
            "start": start, "end": start + int(seconds), "seconds": int(seconds), "source": "playnite", "utc_offset": offset,
            "_key": row["key"], "_kind": row["kind"], "_when": row["when"],
        })
    sessions, doubled = _new_sessions(ready, existing_sessions)
    left_out += doubled
    for session in sessions:
        game = games[session["_key"]]
        game["sessions"] += 1
        game["seconds"] += session["seconds"]

    usual = {
        "csv": ("here", "GameActivity writes the time that the clock of the PC showed. Was that PC in the same time zone as this computer?"),
        "json": ("utc", "GameActivity normally keeps these times in UTC. Your files do not say so."),
    }
    questions = reader.questions + [
        {"kind": "time_zone", "where": kind, **asked, "options": ["here", "utc"], "usual": usual[kind][0], "text": usual[kind][1]}
        for kind, asked in reader.no_zone.items()
    ]
    found = sorted(games.values(), key=lambda g: (clean_name(g["name"]), g["key"]))
    total = sum(s["seconds"] for s in sessions)
    return {
        "summary": {
            "games": len(found),
            "matched": sum(g["installed"] is not None for g in found),
            "unsure": sum(g["match"] == "unsure" for g in found),
            "not_installed": sum(g["match"] == "not_installed" for g in found),
            "sessions": len(sessions),
            "waiting": waiting,
            "left_out": len(left_out),
            "first_day": min((_day(s, "start") for s in sessions), default=None),
            "last_day": max((_day(s, "end") for s in sessions), default=None),
            "hours": round(total / 3600, 1),
        },
        "games": found,
        "questions": questions,
        "problems": reader.problems,
        "left_out": _left_out(left_out),
        "sessions": sessions,
    }


def _new_sessions(
    sessions: list[dict[str, Any]], existing: Iterable[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    timeline = _Timeline(existing)
    fresh, left_out = [], []
    for session in sorted(sessions, key=lambda s: (s["start"], s["id"])):
        reason = timeline.add(session, session["_kind"])
        if reason:
            left_out.append({"game": session["game"], "when": session["_when"], "reason": reason})
        else:
            fresh.append(session)
    return fresh, left_out


def not_counted(imported: Iterable[dict[str, Any]], counted: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the imported sessions during which the game was not also counted here.

    The import looks at that too, but the handheld may have been asleep then, and its sessions arrive later.
    """
    timeline = _Timeline(counted)
    return [s for s in imported if not timeline.overlaps(s)]


def choose(
    found: dict[str, Any], choices: dict[str, str] | None, existing_sessions: Iterable[dict[str, Any]]
) -> dict[str, Any]:
    """Pick what to add from a preview and the person's choices, which name for a game's ``key`` one of:

    the ``key`` of a candidate, "own" to keep it as a game that is not installed here, or "skip". Games that were
    matched need no choice. Unsure games without one are left out and named in ``undecided``.
    """
    choices = choices or {}
    games = {g["key"]: g for g in found["games"]}
    if set(choices) - set(games):
        raise SafetyViolationError("This game is not in the files any more. Choose the files again.")
    who: dict[str, dict[str, Any]] = {}
    undecided = []
    for key, game in games.items():
        choice = choices.get(key, "")
        candidates = {c["key"]: c for c in [*game["candidates"], *([game["installed"]] if game["installed"] else [])]}
        if choice in candidates:
            who[key] = candidates[choice]
        elif choice == "own" or (not choice and game["match"] != "unsure"):
            who[key] = game if choice == "own" else game["installed"] or game
        elif not choice:
            undecided.append({"key": key, "name": game["name"]})
        elif choice != "skip":
            raise SafetyViolationError(f"Choose again which game {game['name']} is.")

    def named(key: str) -> dict[str, str]:
        return {"game": who[key]["name"], "store": who[key]["store"], "store_id": who[key]["store_id"]}

    chosen = [{**s, **named(s["_key"])} for s in found["sessions"] if s["_key"] in who]
    # Checked again: the choices can join two games, and the handheld may have been used since the preview.
    fresh, left_out = _new_sessions(chosen, existing_sessions)
    return {
        "sessions": [{k: v for k, v in s.items() if not k.startswith("_")} for s in fresh],
        "totals": [
            {**named(key), "seconds": g["total_seconds"], "play_count": g["play_count"], "last_activity": g["last_activity"], "source": "playnite"}
            for key, g in games.items()
            if key in who and (g["total_seconds"] or g["play_count"] or g["last_activity"])
        ],
        "undecided": undecided,
        "left_out": _left_out(left_out),
    }


def for_display(found: dict[str, Any]) -> dict[str, Any]:
    """Return a preview for the browser, without the single sessions."""
    return {k: v for k, v in found.items() if k != "sessions"}


__all__ = ["LEFT_OUT", "choose", "for_display", "not_counted", "preview"]
