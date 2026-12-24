"""The import of Playnite's exported files: take the files, show what they hold, add it, and undo it."""

from __future__ import annotations

import contextlib
import copy
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import CompanionConfig
from ..features import playnite_store
from ..features.playnite_import import (
    MAX_ALL_BYTES,
    MAX_FILES,
    choose,
    for_display,
    not_counted,
    preview,
)
from ..features.playtime_store import merge_sessions, read_playtime
from ..safety import SafetyViolationError

if TYPE_CHECKING:
    from .server import ConsoleState


AGAIN = "Choose the files from Playnite again."


class PlayniteImport:
    """One per app. Files wait in a temporary folder until the import is finished or left.

    Each import has a name. A window that gives another one was overtaken by a second window, and must not add what
    its person never saw.
    """

    def __init__(self, state: ConsoleState) -> None:
        self.state = state
        self._guard = threading.RLock()
        self._made_up: list[dict[str, Any]] = []  # imports in Preview Mode, which are never written
        self._name = ""
        self._places = 0
        self._folder: Path | None = None
        self._files: list[tuple[str, Path]] = []
        self._found: dict[str, Any] | None = None
        self._for = ""

    def _demo(self) -> bool:
        return self.state.demo_mode and self.state.transport_override is None

    @staticmethod
    def _who(cfg: CompanionConfig) -> str:
        return f"{cfg.active_device_id}|{cfg.host}|{cfg.resolved_mode()}"

    def _imports(self, cfg: CompanionConfig) -> list[dict[str, Any]]:
        return copy.deepcopy(self._made_up) if self._demo() else playnite_store.list_imports(cfg=cfg)

    def sessions(self, cfg: CompanionConfig, counted: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return the counted sessions together with the imported ones."""
        with contextlib.suppress(SafetyViolationError):  # the dialog says what is wrong with the file
            return merge_sessions(counted, not_counted([s for one in self._imports(cfg) for s in one["sessions"]], counted))
        return counted

    def totals(self, cfg: CompanionConfig) -> list[dict[str, Any]]:
        """Return the totals of games, which say how long but not when."""
        with contextlib.suppress(SafetyViolationError):
            return [t for one in self._imports(cfg) for t in one["totals"]]
        return []

    def _known(self, cfg: CompanionConfig) -> list[dict[str, Any]]:
        counted = self.state.playtime._demo_state()["sessions"] if self._demo() else read_playtime(None, cfg=cfg)["sessions"]
        for one in self._imports(cfg):  # a file that cannot be read is an error here, or everything would be added twice
            counted = merge_sessions(counted, one["sessions"])
        return counted

    def start(self) -> dict[str, Any]:
        """Forget the files of an earlier try, name the new one, and say what was imported before."""
        cfg = self.state.config_snapshot()
        with self._guard:
            self._forget()
            self._name, self._for = secrets.token_hex(8), self._who(cfg)
            return {"ok": True, "name": self._name, "imports": self._listed(cfg)}

    def leave(self, name: str) -> dict[str, Any]:
        """A window is done. The import of another window goes on."""
        with self._guard:
            if name == self._name:
                self._forget()
        return {"ok": True}

    def _forget(self) -> None:
        if self._folder:
            shutil.rmtree(self._folder, ignore_errors=True)
        self._name, self._places, self._folder, self._files, self._found = "", 0, None, [], None

    def _check(self, name: str) -> None:
        if not name or name != self._name or self._for != self._who(self.state.config_snapshot()):
            raise SafetyViolationError(AGAIN)

    def _listed(self, cfg: CompanionConfig) -> list[dict[str, Any]]:
        return [
            {"id": i["id"], "at": i["at"], "sessions": len(i["sessions"]), "seconds": sum(s["seconds"] for s in i["sessions"]),
             "games": len({(s["store"], s["store_id"] or s["game"]) for s in i["sessions"]})}
            for i in reversed(self._imports(cfg))
        ]

    def place_for_file(self, name: str) -> Path:
        """Return where the next file goes. ``took`` follows when all of it has arrived."""
        with self._guard:
            self._check(name)
            if self._places >= MAX_FILES:
                raise SafetyViolationError("These are too many files for one import. Choose fewer at a time.")
            if self._folder is None:
                self._folder = self.state.get_staging_root() / f"playnite_{time.monotonic_ns()}"
                self._folder.mkdir(parents=True)
            self._places += 1
            return self._folder / f"{self._places}.txt"  # never the name from the browser

    def took(self, file_name: str, path: Path) -> None:
        with self._guard:
            late = path.parent != self._folder  # the import was left while the file was on its way
            size = sum(p.stat().st_size for _, p in [*self._files, ("", path)]) if not late else 0
            if late or size > MAX_ALL_BYTES:
                path.unlink(missing_ok=True)
                if late:
                    with contextlib.suppress(OSError):
                        path.parent.rmdir()
                raise SafetyViolationError(AGAIN if late else "These files are too large for one import. Choose fewer at a time.")
            self._files.append((file_name, path))

    def look(self, name: str, answers: Any, installed: list[dict[str, Any]]) -> dict[str, Any]:
        """Say what the files hold and what would be added. ``answers`` belong to the questions of the last look."""
        if answers is not None and not isinstance(answers, dict):
            raise SafetyViolationError("The answers are not valid.")
        if not installed:
            # Without the list nothing can be matched, and the same evening could be added twice under another name.
            raise SafetyViolationError("The app does not know your installed games yet. Choose Refresh while the handheld is connected, then try again.")
        cfg = self.state.config_snapshot()
        with self._guard:
            self._check(name)
            if not self._files:
                raise SafetyViolationError(AGAIN)
            files = ((file_name, path.read_bytes()) for file_name, path in self._files)
            self._found = preview(files, installed, self._known(cfg), answers=answers)
            return {"ok": True, **for_display(self._found)}

    def add(self, name: str, choices: Any) -> dict[str, Any]:
        if choices is not None and not (isinstance(choices, dict) and all(isinstance(v, str) for v in choices.values())):
            raise SafetyViolationError("The choices are not valid.")
        cfg = self.state.config_snapshot()
        with self._guard:
            self._check(name)
            if not self._found:
                raise SafetyViolationError(AGAIN)
            if self._found["questions"]:
                raise SafetyViolationError("Answer the questions about the files first.")
            out = choose(self._found, choices, self._known(cfg))
            played = {g["key"] for g in self._found["games"] if g["sessions"] or g["total_seconds"]}
            undecided = [g["name"] for g in out["undecided"] if g["key"] in played]
            if undecided:
                raise SafetyViolationError(f"Choose first which game {undecided[0]} is.")
            if not out["sessions"] and not out["totals"]:
                raise SafetyViolationError("There is nothing new in these files.")
            if self._demo():
                self._made_up.append({"id": f"sample-{len(self._made_up)}", "at": int(time.time()), "sessions": out["sessions"], "totals": out["totals"]})
            else:
                playnite_store.add_import(out["sessions"], out["totals"], at=time.time(), cfg=cfg)
            self._forget()
        return {"ok": True, "imports": self._listed(cfg), "added": len(out["sessions"]), "left_out": out["left_out"]}

    def undo(self, name: str) -> dict[str, Any]:
        cfg = self.state.config_snapshot()
        if self._demo():
            self._made_up = [i for i in self._made_up if i["id"] != name]
        elif not playnite_store.undo_import(name, cfg=cfg):
            raise SafetyViolationError("This import was already undone.")
        return {"ok": True, "imports": self._listed(cfg)}


__all__ = ["PlayniteImport"]
