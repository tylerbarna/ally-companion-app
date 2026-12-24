"""Runs automatic save backups while the app is open, and answers the Saves page about them."""

from __future__ import annotations

import contextlib
import copy
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import CompanionConfig
from ..device_lock import device_operation
from ..features import auto_copies, auto_runs
from ..features.auto_backup import EVERY_CHOICES, HOUR, clock_problem, plan_cleanup
from ..features.computers import this_computers_name
from ..features.save_picker import load_scan
from ..jobs import ProgressReporter
from ..locks import OperationLockedError
from ..safety import SafetyViolationError, write_json_atomic
from ..sync import AUTO_HERE_FILE, _this_computers_saves, sync_save_snapshots
from ..updates import read_json

if TYPE_CHECKING:
    from .server import ConsoleState

TICK_SECONDS = 60
# Another computer may have changed the settings meanwhile.
READ_AGAIN_SECONDS = 15 * 60
# Asking what runs on the handheld costs a game a little, so while someone plays it is rarely done.
PLAYING_SECONDS = 10 * 60
HERE_DEFAULTS = {"limit_mb": 0, "may_delete": False}
_PROBLEMS = (OSError, RuntimeError, ValueError)


class AutoBackups:
    """One per app. ``known`` is what the handheld said last, for the handheld in ``known_for``."""

    def __init__(self, state: ConsoleState) -> None:
        self.state = state
        self._guard = threading.RLock()
        self._stop = threading.Event()
        self._made_up: dict[str, Any] | None = None
        self._forget("")

    def _forget(self, handheld: str) -> None:
        self.known: dict[str, Any] | None = None
        self.known_at = 0.0
        self.known_for = handheld
        self.queue: list[dict[str, Any]] = []
        self.skip: set[str] = set()
        self.cleanup: dict[str, Any] | None = None
        self.opened = True  # since this app or this handheld was opened, no run has begun
        self.problem = ""
        self.run_problem = ""  # why the last run did not work as a whole
        self.failed_runs = 0
        self.not_before = 0.0
        self.job_id = ""

    # What it works with

    def _demo(self) -> bool:
        return self.state.demo_mode and self.state.transport_override is None

    def _handheld(self) -> tuple[CompanionConfig, Any]:
        with self.state._config_lock:
            cfg = self.state.config_snapshot()
            transport = self.state.make_transport()
        who = f"{cfg.active_device_id}|{cfg.host}|{cfg.resolved_mode()}"
        with self._guard:
            if self.known_for != who:
                self._forget(who)
        return cfg, transport

    def _learn(self, known: dict[str, Any]) -> dict[str, Any]:
        with self._guard:
            self.known, self.known_at, self.problem = known, time.monotonic(), ""
        return known

    def _clock(self) -> float:
        """The handheld's clock now, worked out from its last answer."""
        assert self.known is not None
        return float(self.known["clock"]) + time.monotonic() - self.known_at

    def _mods_of(self, transport: Any) -> Callable[[str], list[dict[str, Any]] | None]:
        with self.state._cache_lock:
            games = list((self.state._cached_overview or {}).get("games") or [])

        def look(game: str) -> list[dict[str, Any]] | None:
            """The mods of a game, or None when that cannot be said. A backup never fails because of it."""
            fits = [g for g in games if g.get("install_dir") and auto_runs._plain(str(g.get("name"))) == auto_runs._plain(game)]
            if len(fits) != 1:
                return None
            return auto_runs.mods_in(transport, str(fits[0]["install_dir"]), str(fits[0].get("adapter") or "generic"))

        return look

    @contextlib.contextmanager
    def _both_locks(self, transport: Any) -> Iterator[None]:
        with self.state.lock_manager.acquire("saves.auto", holder="desktop_web"), device_operation(transport, "saves.auto"):
            yield

    # While the app is open

    def start(self) -> None:
        threading.Thread(target=self._watch, name="ally-auto-backup", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _watch(self) -> None:
        while not self._stop.wait(TICK_SECONDS):
            with contextlib.suppress(Exception):  # the next minute is another chance
                self.tick()

    def tick(self) -> bool:
        """Start a run if one is due. Return whether it did."""
        if self.state.demo_mode or self.state.job_manager.closing_message or self.running():
            return False
        if self.known is not None and time.monotonic() < self.not_before:
            return False
        cfg, transport = self._handheld()
        if not cfg.host and cfg.resolved_mode() != "local_handheld":
            return False
        if self.known is None or time.monotonic() - self.known_at > READ_AGAIN_SECONDS:
            try:
                self._learn(auto_runs.read_state(transport))
            except _PROBLEMS as exc:
                with self._guard:
                    self.problem = str(exc)  # asleep or away: look again in a minute, nothing is claimed meanwhile
                return False
        assert self.known is not None
        if not auto_runs.time_to_look(self.known, self._clock(), just_opened=self.opened):
            return False
        self.run()
        return True

    def _wait(self, seconds: float) -> None:
        self.not_before = time.monotonic() + seconds

    def running(self) -> bool:
        job = self.state.job_manager.get(self.job_id) if self.job_id else None
        return job is not None and job.status in ("queued", "running")

    def run(self, only: list[str] | None = None) -> dict[str, Any]:
        """Begin a run in the background: the games that are due, or exactly those in ``only``."""
        if self._demo():
            return self._demo_run(only)
        cfg, transport = self._handheld()
        with self._guard:
            if self.running():
                raise SafetyViolationError("Automatic backups are already running.")
            just_opened, self.opened = self.opened, False
            self.skip = set()
            self.run_problem = ""
            who = self.known_for
        scan = load_scan(cfg)["scan"] or None

        def work(rep: ProgressReporter) -> dict[str, Any]:
            def tell(queue: list[dict[str, Any]]) -> None:
                with self._guard:
                    if self.known_for == who:
                        self.queue = queue
                now = next((q["game"] for q in queue if q["state"] == "running"), "")
                ended = sum(q["state"] not in ("waiting", "running") for q in queue)
                rep.update(pct=100.0 * ended / max(1, len(queue)), message=f"Backing up {now}" if now else "Looking at your saves")

            def mine() -> bool:
                """Whether the page still shows the handheld that this run is for."""
                return self.known_for == who

            try:
                out = auto_runs.run_due(
                    transport, all_saves=scan, just_opened=just_opened, only=only or (), preferred_data_root=cfg.data_root,
                    custom_emulation_root=cfg.custom_emulation_root or None, mods_of=self._mods_of(transport),
                    lock=lambda: self._both_locks(transport), tell=tell, skipped=lambda game: game in self.skip,
                    check=rep.raise_if_cancelled,
                )
            except _PROBLEMS as exc:
                with self._guard:
                    if mine():
                        self.queue, self.run_problem, self.opened = [], str(exc), just_opened
                        self.failed_runs += 1
                        self._wait(min(HOUR, 15 * 60 * 2 ** (self.failed_runs - 1)))
                raise
            if out["queue"]:
                self.state.invalidate_cache()
            with self._guard:
                if mine():
                    self.queue, self.cleanup = out["queue"], out["cleanup"] or self.cleanup
                    self.run_problem, self.failed_runs = out.get("cleanup_problem", ""), 0
                    if not only and out.get("playing"):
                        self.opened = just_opened  # the look when the app opens is still to come
                        self._wait(PLAYING_SECONDS)
                    elif not only and out.get("again"):
                        self.opened = True
                        self._wait(HOUR)
            made = any(q["state"] == "done" for q in out["queue"])
            if made and cfg.copy_saves_here and cfg.resolved_mode() != "local_handheld":
                try:
                    with self.state.lock_manager.acquire("saves.auto", holder="desktop_web"):
                        sync_save_snapshots(transport, cfg=cfg, progress=rep, direction="to_computer")
                        out["here"] = self._clean_up_here(cfg, scan)
                except _PROBLEMS as exc:
                    out["copy_problem"] = str(exc)
                    with self._guard:
                        if mine():
                            self.run_problem = f"The backups were made, but not all were copied to this computer. {exc}"
            with contextlib.suppress(*_PROBLEMS):
                after = auto_runs.read_state(transport)
                if mine():
                    self._learn(after)
            return out

        # The lock is taken for each game, so that a longer run does not keep everything else waiting.
        job = self.state.job_manager.submit("saves.auto", work, needs_lock=False)
        self.job_id = job.job_id
        return job.to_dict()

    # The copies on this computer

    def _here_file(self, cfg: CompanionConfig) -> Path:
        return _this_computers_saves(cfg, None)[0].parent / AUTO_HERE_FILE

    def here_settings(self, cfg: CompanionConfig) -> dict[str, Any]:
        stored = read_json(self._here_file(cfg))
        out = dict(HERE_DEFAULTS)
        for key in HERE_DEFAULTS:
            with contextlib.suppress(SafetyViolationError):
                if key in stored:
                    out.update(auto_runs.checked({key: stored[key]}))
        return out

    def _clean_up_here(self, cfg: CompanionConfig, scan: dict[str, Any] | None, *, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        """Look at the automatic copies on this computer. ``settings`` asks what these would remove, and removes nothing."""
        folder = _this_computers_saves(cfg, None)[0]
        wanted = settings or self.here_settings(cfg)
        found = auto_copies.list_copies_here(folder)
        seen = self.known["done"]["seen"] if self.known else 0
        plan = plan_cleanup(
            found["copies"], limit_bytes=wanted["limit_mb"] * 1_000_000, may_delete=wanted["may_delete"] and settings is None,
            now=time.time(), clock_trouble=clock_problem(time.time(), self._clock() if self.known else None, seen),
        )
        out = {**plan, "removed": []}
        if plan["delete"] and scan:
            home = Path.home()
            own = [str(home / name) for name in ("Documents", "Saved Games", "AppData") if (home / name).exists()]
            out["removed"] = auto_copies.remove_copies_here(folder, plan["delete"], never=[*auto_copies.save_folders(scan), *own])["removed"]
            if out["removed"]:
                stored = read_json(self._here_file(cfg))
                before = stored.get("removed") if isinstance(stored.get("removed"), list) else []
                write_json_atomic(self._here_file(cfg), {**stored, "removed": [*before, *out["removed"]][-2000:]}, mode=0o600)
        return out

    # Answers for the page

    def status(self, *, fresh: bool = False) -> dict[str, Any]:
        if self._demo():
            return self._demo_status()
        cfg, transport = self._handheld()
        if fresh or self.known is None:
            try:
                self._learn(auto_runs.read_state(transport))
            except _PROBLEMS as exc:
                with self._guard:
                    self.problem = str(exc)
        with self._guard:
            known = copy.deepcopy(self.known)
            out = {
                "ok": True, "known": known is not None, "reachable": not self.problem, "problem": self.problem, "run_problem": self.run_problem,
                "running": self.running(), "job_id": self.job_id, "queue": copy.deepcopy(self.queue),
                "cleanup": self._brief(self.cleanup), "every_choices": list(EVERY_CHOICES),
            }
        if known:
            out |= {k: known[k] for k in ("settings", "changed_by", "changed_at")}
            out["problem"] = out["problem"] or known["problem"]
            out["last"] = {name: entry["at"] for name, entry in known["done"]["games"].items()}
        if cfg.resolved_mode() != "local_handheld":
            out["here"] = {**self.here_settings(cfg), "always": cfg.copy_saves_here}
        return out

    @staticmethod
    def _brief(plan: dict[str, Any] | None) -> dict[str, Any] | None:
        if plan is None:
            return None
        games = {c["snapshot_id"]: c["game"] for c in plan.get("copies") or []}
        return {
            **{k: plan[k] for k in ("frees_bytes", "total_bytes", "over_limit", "still_over_by", "note", "removed")},
            "could_delete": [{"snapshot_id": n, "game": games.get(n, "")} for n in plan["could_delete"]],
            "left_alone": plan.get("left_alone") or [],
        }

    def change(self, body: dict[str, Any]) -> dict[str, Any]:
        """Change settings. If more may be removed afterwards than before, the first answer only says what."""
        wanted = body.get("changes")
        here = body.get("here") is True
        if not isinstance(wanted, dict) or not wanted or (here and set(wanted) - set(HERE_DEFAULTS)):
            raise SafetyViolationError("The changes for automatic backups are not valid.")
        wanted = auto_runs.checked(wanted)
        if self._demo():
            return self._demo_change(wanted, here=here, confirmed=body.get("confirmed") is True)
        cfg, transport = self._handheld()
        now = self.here_settings(cfg) if here else self._learn(auto_runs.read_state(transport))["settings"]
        after = {**now, **wanted}
        if after["may_delete"] and {"may_delete", "limit_mb"} & set(wanted) and body.get("confirmed") is not True:
            scan = load_scan(cfg)["scan"] or None
            if here:
                plan = self._clean_up_here(cfg, scan, settings=after)
                plan["copies"] = auto_copies.list_copies_here(_this_computers_saves(cfg, None)[0])["copies"]
            else:
                assert self.known is not None
                plan = auto_runs.clean_up(
                    transport, {**self.known, "settings": after}, [], preferred_data_root=cfg.data_root, preview=True
                )
            return {"ok": True, "confirm": self._brief(plan)}
        if here:
            write_json_atomic(self._here_file(cfg), {**read_json(self._here_file(cfg)), **after}, mode=0o600)
        else:
            self._learn(auto_runs.change_settings(transport, wanted, computer=this_computers_name()))
        return self.status()

    def skip_game(self, game: str) -> dict[str, Any]:
        with self._guard:
            self.skip.add(game)
        return self.status()

    def keep(self, name: str, forever: bool) -> None:
        if self._demo():
            for snap in self.state.demo_old_backups:
                if snap["snapshot_id"] == name:
                    snap["forever"] = forever
            return
        cfg, transport = self._handheld()
        with self._both_locks(transport):
            auto_copies.keep_copy(transport, name, forever=forever, preferred_data_root=cfg.data_root)
            auto_copies.keep_copy_here(_this_computers_saves(cfg, None)[0], name, forever=forever)

    def mods_then_and_now(self, name: str) -> dict[str, Any]:
        """Compare the mods that were on when this backup was made with those that are on now."""
        if self._demo():
            changed = {"missing": [], "added": ["NPC Map Locations"], "other_version": []} if name.startswith("Auto_") else None
            return {"ok": True, "changed": changed}
        cfg, transport = self._handheld()
        found = [c for c in auto_copies.list_copies(transport, preferred_data_root=cfg.data_root)["copies"] if c["snapshot_id"] == name]
        if not found or not isinstance(found[0]["mods"], list):
            return {"ok": True, "changed": None}
        return {"ok": True, "changed": auto_runs.changed_mods(found[0]["mods"], self._mods_of(transport)(found[0]["game"]))}

    def before_mods(self, body: dict[str, Any], transport: Any, data_root: str) -> dict[str, Any] | None:
        """Back up a game's saves before its mods change, if that is on. Returns why it did not work, for the page to ask."""
        if self._demo() or body.get("without_backup") is True:
            return None
        cfg, _ = self._handheld()
        game, folder = str(body.get("game_name") or ""), str(body.get("install_dir") or "")
        adapter = str(body.get("adapter") or "generic")
        try:
            made = auto_runs.before_mods(
                transport, game,
                mods=lambda: auto_runs.mods_in(transport, folder, adapter) if folder else self._mods_of(transport)(game),
                known_names=[g["name"] for g in (load_scan(cfg)["scan"] or {}).get("games") or []],
                preferred_data_root=data_root, custom_emulation_root=cfg.custom_emulation_root or None,
                lock=lambda: self._both_locks(transport),
            )
        except OperationLockedError:
            raise
        except _PROBLEMS as exc:
            return {"ok": False, "backup_failed": True, "error": str(exc)}
        if made:
            self.state.invalidate_cache()
        return None

    # Preview Mode: nothing leaves this program

    def _demo_state(self) -> dict[str, Any]:
        if self._made_up is None:
            self._made_up = {
                "settings": {**auto_runs.DEFAULTS, "games": ["Stardew Valley"], "before_mods": True},
                "here": dict(HERE_DEFAULTS), "queue": [], "changed_at": time.time() - 86400, "last": {"Stardew Valley": int(time.time()) - 7200},
            }
        return self._made_up

    def _demo_status(self) -> dict[str, Any]:
        demo = self._demo_state()
        return {
            "ok": True, "known": True, "reachable": True, "problem": "", "running": self.running(), "job_id": self.job_id,
            "run_problem": "", "queue": copy.deepcopy(demo["queue"]), "cleanup": None, "every_choices": list(EVERY_CHOICES),
            "settings": copy.deepcopy(demo["settings"]), "changed_by": "Desktop PC", "changed_at": demo["changed_at"],
            "last": dict(demo["last"]), "here": {**demo["here"], "always": self.state.config.copy_saves_here},
        }

    def _demo_change(self, wanted: dict[str, Any], *, here: bool, confirmed: bool) -> dict[str, Any]:
        demo = self._demo_state()
        target = demo["here"] if here else demo["settings"]
        after = {**target, **wanted}
        if after["may_delete"] and {"may_delete", "limit_mb"} & set(wanted) and not confirmed:
            return {"ok": True, "confirm": {
                "could_delete": [], "frees_bytes": 0, "total_bytes": 48_000_000, "over_limit": False, "still_over_by": 0,
                "note": "", "removed": [], "left_alone": [],
            }}
        target.update(wanted)
        demo["changed_at"] = demo["changed_at"] if here else time.time()
        return self._demo_status()

    def _demo_run(self, only: list[str] | None) -> dict[str, Any]:
        demo = self._demo_state()
        games = only or demo["settings"]["games"]
        self.skip = set()

        def work(rep: ProgressReporter) -> dict[str, Any]:
            demo["queue"] = [{"game": g, "state": "waiting", "why": ""} for g in games]
            for n, item in enumerate(demo["queue"]):
                rep.raise_if_cancelled()
                if item["game"] in self.skip:
                    item.update(state="skipped", why="You skipped it this time.")
                    continue
                item["state"] = "running"
                rep.update(pct=100.0 * n / len(games), message=f"Backing up {item['game']}")
                time.sleep(0.8)
                item["state"] = "done"
                demo["last"][item["game"]] = int(time.time())
            return {"ok": True, "preview": True, "queue": demo["queue"], "cleanup": None}

        job = self.state.job_manager.submit("saves.auto", work, needs_lock=False)
        self.job_id = job.job_id
        return job.to_dict()


__all__ = ["AutoBackups"]
