"""Play sessions imported from Playnite, kept on this computer beside its copy of the play time.

They have a file of their own, ``synced/<handheld>/playnite.json``. So the handheld stays the only one that writes what was
counted there, one import can be undone as a whole, and an earlier version of the app leaves the file alone.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..config import CompanionConfig
from ..safety import SafetyViolationError, write_bytes_atomic
from ..sync import synced_device_dir
from .playtime_store import clean_session

IMPORT_FILE = "playnite.json"
FORMAT = 1
_ONE_AT_A_TIME = threading.Lock()


def _path(cfg: CompanionConfig | None, config_directory: Path | None) -> Path:
    return synced_device_dir(cfg=cfg, config_directory=config_directory) / IMPORT_FILE


def _load(path: Path) -> list[dict[str, Any]]:
    """Return all imports. A file that cannot be understood is an error, so that it is never written over."""
    try:
        saved = json.loads(path.read_bytes())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise SafetyViolationError(f"What was imported from Playnite could not be read. The file is {path}.") from exc
    if not isinstance(saved, dict) or not isinstance(saved.get("imports"), list) or not isinstance(saved.get("format"), int):
        raise SafetyViolationError(f"What was imported from Playnite is damaged. The file is {path}.")
    if saved["format"] > FORMAT:
        raise SafetyViolationError("What was imported from Playnite was saved by a newer version of Ally Companion. Update the app first.")
    if not all(map(_whole, saved["imports"])):  # left out, it would be gone after the next change
        raise SafetyViolationError(f"What was imported from Playnite is damaged. The file is {path}.")
    return list(saved["imports"])


def _whole(one: Any) -> bool:
    return (
        isinstance(one, dict) and isinstance(one.get("id"), str) and bool(one["id"]) and type(one.get("at")) is int
        and all(isinstance(one.get(part), list) and all(isinstance(entry, dict) for entry in one[part]) for part in ("sessions", "totals"))
    )


def _save(path: Path, imports: list[dict[str, Any]]) -> None:
    write_bytes_atomic(path, json.dumps({"format": FORMAT, "imports": imports}, separators=(",", ":")).encode("ascii"))


def list_imports(*, cfg: CompanionConfig | None = None, config_directory: Path | None = None) -> list[dict[str, Any]]:
    """Return every import with its sessions (``source`` is "playnite") and totals, the newest last."""
    return [
        {**one, "sessions": [s for s in map(clean_session, one["sessions"]) if s], "totals": one["totals"]}
        for one in _load(_path(cfg, config_directory))
    ]


def add_import(
    sessions: Iterable[dict[str, Any]], totals: Iterable[dict[str, Any]], *, at: float,
    cfg: CompanionConfig | None = None, config_directory: Path | None = None,
) -> str:
    """Keep these sessions as one import, and return the name under which it can be undone."""
    path, name = _path(cfg, config_directory), secrets.token_hex(6)
    with _ONE_AT_A_TIME:
        _save(path, [*_load(path), {"id": name, "at": int(at), "sessions": list(sessions), "totals": list(totals)}])
    return name


def undo_import(name: str, *, cfg: CompanionConfig | None = None, config_directory: Path | None = None) -> bool:
    """Take one import out again, with everything it brought. Return whether it was there."""
    path = _path(cfg, config_directory)
    with _ONE_AT_A_TIME:
        before = _load(path)
        after = [i for i in before if i["id"] != name]
        if len(after) != len(before):
            _save(path, after)
    return len(after) != len(before)


__all__ = ["add_import", "list_imports", "undo_import"]
