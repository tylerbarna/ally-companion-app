"""Play time tracking: a small helper on the handheld that notes how long each game was played, and its on and off switch.

It is off until a person turns it on. The helper starts at sign-in through a scheduled task, without administrator rights,
looks at the running programs every 30 seconds, or once a minute while a game runs, and is the only one that writes play
sessions. It gives way to every other program and never opens a game's program, because it must not slow a game down.

Everything is in ``.ally-companion/playtime`` on the handheld: ``helper.py``, ``games.json`` (written by the app),
``sessions.jsonl`` (one finished session on each line), ``state.json`` (what is being played right now) and ``helper.lock``.
"""

from __future__ import annotations

import contextlib
import json
import ntpath
from collections.abc import Iterable
from typing import Any

from ..device_lock import device_operation
from ..safety import SafetyViolationError, parse_remote_json_result
from ..transport.base import HandheldTransport
from ..transport.ssh import _PS_RESOLVE_PYTHON

TASK_NAME = "AllyCompanion-Playtime"
HELPER_VERSION = 2
START_SECONDS = 20
STOP_SECONDS = 40  # longer than a helper that Windows did not stop needs to notice that it was turned off
NOT_ANSWERED = "The handheld did not say whether play time tracking is on. Check that it is awake, then try again."
NEWER_DATA = "The play time on this handheld was saved by a newer version of Ally Companion. Update the app on this computer first."
_LOOK_THERE = "Check whether play time tracking is on, then try again."

# The whole helper. It is written to the handheld as it is, so it may only use what comes with Python.
HELPER_SOURCE = r'''# Ally Companion play time helper. It notes how long each game was played. Turn it off in the app.
import ctypes
import json
import ntpath
import os
import re
import struct
import sys
import time
import uuid

VERSION = 2
FORMAT = 1
LOOK_SECONDS = 30
PLAYING_LOOK_SECONDS = 60  # a game needs the processor more
# More awake time than this between two looks means that the helper was held up, so nobody knows what happened in it.
LOOK_CAP = 150
SAVE_SECONDS = 55        # about once a minute
IDLE_SAVE_SECONDS = 295  # nothing can be lost while nothing is played
PAUSE_LIMIT = 300        # a longer sleep ends the session
RESTART_LIMIT = 120      # a game that is back this soon goes on with its session
SHORTEST_SESSION = 60
LEAST_CPU = 0.1          # seconds for each look; Windows gives a game it has put to sleep none at all
MISSED_LIMIT = 600       # awake time without the helper, such as at the sign-in screen, that still counts as watched
LOG, STATE, GAMES, LOCK = "sessions.jsonl", "state.json", "games.json", "helper.lock"

IGNORED_PROGRAMS = re.compile(
    r"crash[\W_]*(handler|report|pad|send|dump|monitor|client|upload|service)|bugsplat|bssndrpt|errorreport"
    r"|(^|[\W_])setup|setup(32|64|_?x64|_?x86)?$|^install|install(er)?$|uninst|unins\d|redist|dxwebsetup|dotnetfx|oalinst"
    r"|launcher|updater|(?<!dis)patcher|anti[\W_]?cheat|battleye|beservice|start_protected_game"
    r"|overlay|webhelper|subprocess|gamelaunchhelper|gamingservices|dowser"
    r"|^wallpaper(32|64|service32)$|^losslessscaling$|^steam(service)?$"
)
IGNORED_FOLDERS = {
    "_commonredist", "commonredist", "redist", "_redist", "redistributables", "__installer", "directx", "vcredist",
    "easyanticheat", "easyanticheat_eos", "battleye",
}
# A list that names one of these as a game's folder would count every program in it.
TOO_BROAD = {"windows", "program files", "program files (x86)", "programdata", "users", "games", "xboxgames", "epic games", "gog games"}


class NewerData(Exception):
    pass


# Which game is running

def clean_path(path):
    path = str(path or "").removeprefix("\\\\?\\")
    return ntpath.normcase(ntpath.normpath(path)) if path else ""


def game_key(game):
    return f"{game['store']}:{game['store_id'] or game['game']}"


def games_by_folder(entries):
    found = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("folder"):
            continue
        game = {"game": str(entry["name"]), "store": str(entry.get("store") or ""), "store_id": str(entry.get("store_id") or "")}
        folder = str(entry["folder"])
        # Windows names a program by its real place, also when the library was reached through a link.
        for path in {clean_path(folder), clean_path(os.path.realpath(folder) if os.path.isdir(folder) else folder)}:
            inside = ntpath.splitdrive(path)[1].strip("\\")
            if inside and inside not in TOO_BROAD:
                found[path] = game
    return found


def game_of(path, games):
    path = clean_path(path)
    if IGNORED_PROGRAMS.search(ntpath.splitext(ntpath.basename(path))[0]):
        return None
    folder, passed = ntpath.dirname(path), set()
    while folder not in games:  # from the inside out, so a game inside another one's folder is found first
        up, name = ntpath.split(folder)
        if not name or up == folder:
            return None
        passed.add(name)
        folder = up
    return None if passed & IGNORED_FOLDERS else games[folder]


def running_games(processes, games, cpu_before, known=None):
    """Return ({key: {"game": ..., "active": bool}}, processor time of each game program).

    processes: (id, full path, start time, processor seconds) of every program.
    known: {path: game or None} from earlier looks at the same list of games. This look adds what is new.
    """
    running, cpu_now = {}, {}
    known = {} if known is None else known
    for pid, path, created, cpu in processes:
        if path not in known:
            known[path] = game_of(path, games)
        game = known[path]
        if game is None:
            continue
        program = (pid, created)
        cpu_now[program] = cpu
        before = cpu_before.get(program)
        active = before is None or cpu - before >= LEAST_CPU
        entry = running.setdefault(game_key(game), {"game": game, "active": False})
        entry["active"] = entry["active"] or active
    return running, cpu_now


# How time is counted. Nothing here reads a clock or a file.
#
# now = {"wall": seconds since 1970, "awake": seconds without sleep, "up": seconds with sleep, "offset": minutes from UTC}
# Only "awake" is ever counted as played. "up" cannot be changed by anyone, so it tells sleep from a changed clock.

def closed(session):
    start, end = round(session["start"]), round(session["end"])
    seconds = min(round(session["seconds"]), end - start)
    if seconds < SHORTEST_SESSION:
        return None
    return {
        "id": session["id"], "game": session["game"], "store": session["store"], "store_id": session["store_id"],
        "start": start, "end": end, "seconds": seconds, "source": "tracker", "utc_offset": session["utc_offset"],
    }


def step(last, sessions, now, running, just_started=False, new_id=lambda: uuid.uuid4().hex):
    """Go from one look to the next. Return (open sessions, finished sessions)."""
    up = awake = moved = 0
    unbroken = last is not None
    if unbroken:
        up, awake = now["up"] - last["up"], now["awake"] - last["awake"]
        moved = now["wall"] - last["wall"] - up  # the clock was changed by this much
        # Both run from zero again after a restart of Windows. If they are already further than before, the clock tells.
        unbroken = up >= 0 and awake >= 0 and not (just_started and abs(moved) > 60)
    played = min(awake, up) if unbroken and awake <= LOOK_CAP else 0

    still_open, finished = {}, []
    for key, session in sessions.items():
        here = running.get(key)
        unseen = now["up"] - session["up"]
        if not unbroken or unseen > (PAUSE_LIMIT if here else RESTART_LIMIT):
            finished.append(closed(session))
            continue
        session = dict(session, start=session["start"] + moved, end=session["end"] + moved)
        if abs(moved) > 60:
            session["utc_offset"] = now["offset"]
        if here and here["active"]:
            if session["up"] == last["up"]:
                session["seconds"] += played
            session["end"], session["up"] = now["wall"], now["up"]
        still_open[key] = session
    for key, here in running.items():
        if here["active"] and key not in still_open:
            still_open[key] = dict(
                here["game"], id=new_id(), start=now["wall"], end=now["wall"], seconds=0,
                up=now["up"], utc_offset=now["offset"],
            )
    return still_open, [s for s in finished if s]


def watched(periods, last, now):
    """Return the times in which the helper was watching, with this moment added."""
    periods = [list(p) for p in periods]
    if last is not None and periods:
        missed, up = now["awake"] - last["awake"], now["up"] - last["up"]
        if missed < 0:
            missed = now["awake"]  # Windows was restarted
        moved = now["wall"] - last["wall"] - up if up >= 0 else 0
        if missed <= MISSED_LIMIT and abs(moved) <= 60 and now["wall"] >= periods[-1][1]:
            periods[-1][1] = now["wall"]
            return periods
    return periods + [[now["wall"], now["wall"]]]


# Files

def replace_file(path, data):
    """Write a file so that after a power cut there is either the old one or the new one."""
    temp = path + ".tmp"
    with open(temp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    for attempt in range(10):
        try:
            os.replace(temp, path)
            return
        except PermissionError:  # Windows, while another program is just reading it
            if attempt == 9:
                raise
            time.sleep(0.1)


def read_log(path):
    """Return the ids in the list of sessions, and the name of the list."""
    out = {"ids": set(), "log": ""}
    if not os.path.exists(path):
        return out
    with open(path, "rb") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # damaged; it stays in the file as it is
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("format"), int):
                if entry["format"] > FORMAT:
                    raise NewerData()
                out["log"] = str(entry.get("log") or "")
            elif entry.get("id"):
                out["ids"].add(entry["id"])
    return out


def end_last_line(path):
    """If the power went away in the middle of a line, keep what is there, and let the next line begin on its own."""
    if os.path.exists(path):
        with open(path, "a+b") as fh:
            size = fh.seek(0, 2)
            if size:
                fh.seek(size - 1)
                if fh.read(1) != b"\n":
                    fh.seek(0, 2)
                    fh.write(b"\n")


def add_to_log(path, sessions):
    """Add sessions that are not in the list yet. Lines that are there already are never changed."""
    log = read_log(path)
    lines = [] if log["log"] else [{"format": FORMAT, "log": uuid.uuid4().hex}]
    new = [s for s in sessions if s["id"] not in log["ids"]]
    if not new:
        return
    end_last_line(path)
    with open(path, "ab") as fh:
        fh.write(b"".join(json.dumps(entry).encode("ascii") + b"\n" for entry in lines + new))
        fh.flush()
        os.fsync(fh.fileno())


def empty_state():
    return {"format": FORMAT, "last": None, "open": {}, "waiting": [], "periods": []}


def load_state(folder):
    path = os.path.join(folder, STATE)
    try:
        with open(path, "rb") as fh:
            state = json.loads(fh.read())
    except FileNotFoundError:
        return empty_state()
    except ValueError:
        state = None
    if isinstance(state, dict) and isinstance(state.get("format"), int) and state["format"] > FORMAT:
        raise NewerData()
    if not isinstance(state, dict) or not all(isinstance(state.get(k), type(v)) for k, v in empty_state().items() if v is not None):
        os.replace(path, os.path.join(folder, f"state.damaged-{int(time.time())}.json"))
        return empty_state()
    return state


def save_state(folder, state):
    replace_file(os.path.join(folder, STATE), json.dumps(state).encode("ascii"))


def without_written(folder, state):
    """Forget what is in the list already, if the helper was stopped between writing the list and the state."""
    path = os.path.join(folder, LOG)
    known = read_log(path)["ids"]
    end_last_line(path)
    state["open"] = {k: s for k, s in state["open"].items() if s["id"] not in known}
    state["waiting"] = [s for s in state["waiting"] if s["id"] not in known]
    return state


def finish(folder):
    """Write down what was being played. Only for whoever holds the lock."""
    state = without_written(folder, load_state(folder))
    state["waiting"] += [s for s in map(closed, state["open"].values()) if s]
    if state["waiting"]:
        add_to_log(os.path.join(folder, LOG), state["waiting"])
    state.update(last=None, open={}, waiting=[])
    save_state(folder, state)


def hold_lock(folder, seconds=0):
    """Return the open lock file, or None if another helper has it. Windows lets go of it when a program ends in any way."""
    end = time.monotonic() + seconds
    fh = open(os.path.join(folder, LOCK), "a+b")
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if time.monotonic() >= end:
                fh.close()
                return None
            time.sleep(0.1)


class Tracker:
    """One helper at work. clocks() and processes() come from outside, so that all of it can be tried without Windows."""

    def __init__(self, folder, clocks, processes):
        self.folder, self.clocks, self.processes = folder, clocks, processes
        self.games, self.games_mark, self.cpu, self.saved_up = {}, None, {}, None
        self.known = {}  # which game each program belongs to
        self.state = None

    def start(self):
        self.state = without_written(self.folder, load_state(self.folder))
        self.state.update(run=uuid.uuid4().hex, version=VERSION, pid=os.getpid())
        self.look(just_started=True)

    def read_games(self):
        path = os.path.join(self.folder, GAMES)
        try:
            about = os.stat(path)
            mark = (about.st_mtime_ns, about.st_size)
            if mark == self.games_mark:
                return
            with open(path, "rb") as fh:
                content = json.loads(fh.read())
            if content["format"] == FORMAT:
                self.games, self.known = games_by_folder(content["games"]), {}
            self.games_mark = mark
        except (OSError, ValueError, KeyError, TypeError):
            pass  # the list from before is still good

    def pause(self):
        """Seconds until the next look."""
        return PLAYING_LOOK_SECONDS if self.cpu else LOOK_SECONDS

    def look(self, just_started=False):
        self.read_games()
        now, state = self.clocks(), self.state
        running, self.cpu = running_games(self.processes(), self.games, self.cpu, self.known)
        if len(self.known) > 5000:
            self.known = {}  # it runs for weeks
        periods = watched(state["periods"], state["last"], now)
        still_open, finished = step(state["last"], state["open"], now, running, just_started)
        state.update(last=now, open=still_open, periods=periods, waiting=state["waiting"] + finished)
        if state["waiting"]:
            # First the list, then the state. Stopped in between, the ids tell what is there already.
            add_to_log(os.path.join(self.folder, LOG), state["waiting"])
            state["waiting"] = []
        since = now["up"] - self.saved_up if self.saved_up is not None else -1
        if finished or not 0 <= since < (SAVE_SECONDS if still_open else IDLE_SAVE_SECONDS):
            save_state(self.folder, state)
            self.saved_up = now["up"]


# Windows

def windows_parts():
    """Return (clocks, processes), and give way to every other program."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.GetTickCount64.restype = ctypes.c_ulonglong
    for name, kinds in {
        "OpenProcess": (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong),
        "CloseHandle": (ctypes.c_void_p,),
        "SetPriorityClass": (ctypes.c_void_p, ctypes.c_ulong),
        "K32EnumProcesses": (ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p),
        "QueryFullProcessImageNameW": (ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.c_void_p),
        "GetProcessTimes": (ctypes.c_void_p,) * 5,
        "QueryUnbiasedInterruptTime": (ctypes.c_void_p,),
        "GetTimeZoneInformation": (ctypes.c_void_p,),
        "SetProcessInformation": (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong),
        "QueryDosDeviceW": (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong),
    }.items():
        getattr(kernel, name).argtypes = kinds
    kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x40)  # only when nothing else needs the processor
    # "Efficiency mode", which leaves the power and the high clock speeds to the game. Older Windows says no, which is fine.
    kernel.SetProcessInformation(kernel.GetCurrentProcess(), 4, struct.pack("<III", 1, 1, 1), 12)
    name_buffer = ctypes.create_unicode_buffer(32768)

    def offset():
        # Asked every time, because Python would not notice a trip to another time zone.
        zone = ctypes.create_string_buffer(172)
        summer = kernel.GetTimeZoneInformation(zone) == 2
        return -(struct.unpack_from("<i", zone, 0)[0] + struct.unpack_from("<i", zone, 168 if summer else 84)[0])

    def clocks():
        awake = ctypes.c_ulonglong()
        if not kernel.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
            raise OSError("Windows did not say how long it was awake")
        return {"wall": time.time(), "awake": awake.value / 1e7, "up": kernel.GetTickCount64() / 1e3, "offset": offset()}

    def opened(pid):
        handle = kernel.OpenProcess(0x1000, 0, pid)  # may only ask for its name and times
        if not handle:
            return "", 0, 0
        try:
            length = ctypes.c_ulong(len(name_buffer))
            times = [ctypes.c_ulonglong() for _ in range(4)]  # started, ended, system, own
            if kernel.QueryFullProcessImageNameW(handle, 0, name_buffer, ctypes.byref(length)) and kernel.GetProcessTimes(
                handle, *map(ctypes.byref, times)
            ):
                return name_buffer.value, times[0].value, (times[2].value + times[3].value) / 1e7
            return "", 0, 0
        finally:
            kernel.CloseHandle(handle)

    def one_by_one():
        ids, size = (ctypes.c_ulong * 8192)(), ctypes.c_ulong()
        if not kernel.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(size)):
            raise OSError("Windows did not list the running programs")
        found = []
        for pid in ids[: size.value // 4]:
            path, created, cpu = opened(pid)
            if path:
                found.append((pid, path, created, cpu))
        return found

    if struct.calcsize("P") != 8:
        return clocks, one_by_one

    ask = ctypes.WinDLL("ntdll").NtQuerySystemInformation
    ask.argtypes, ask.restype = (ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p), ctypes.c_ulong
    # One program in the answer: where the next one begins, started, own and system time, id.
    entry = struct.Struct("<I28xQqq24xQ")
    answer = [ctypes.create_string_buffer(1 << 20)]
    paths = {}  # {(id, start time): full path}

    def drives():
        found = {}
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            if kernel.QueryDosDeviceW(letter + ":", name_buffer, len(name_buffer)):
                found[name_buffer.value.lower()] = letter + ":"
        return found

    def path_of(pid, letters):
        # Windows says this without opening the program. Anti-cheat protection watches who opens a game.
        name = ctypes.create_string_buffer(struct.pack("<QHH4xQ", pid, 0, 65534, ctypes.addressof(name_buffer)), 24)
        if ask(88, name, 24, None):
            return None  # asked again at the next look
        path = name_buffer[: struct.unpack_from("<H", name, 8)[0] // 2]
        parts = path.split("\\", 3)  # "", "Device", "HarddiskVolume3", the rest
        if len(parts) < 4:
            return ""  # a part of Windows itself
        if parts[2].lower() == "mup":
            return "\\\\" + parts[3]  # on another computer
        letter = letters.get("\\".join(parts[:3]).lower())
        return letter + "\\" + parts[3] if letter else opened(pid)[0]  # a drive that is a folder of another one

    def at_once():
        """The same as one_by_one with a single question, and about five times as fast."""
        size = ctypes.c_ulong()
        while True:
            problem = ask(5, answer[0], len(answer[0]), ctypes.byref(size))
            if problem != 0xC0000004 or len(answer[0]) > 1 << 26:
                break
            answer[0] = ctypes.create_string_buffer(max(size.value, len(answer[0])) * 3 // 2)
        if problem:
            raise OSError("Windows did not list the running programs")
        found, at, step, letters = {}, 0, 1, None
        while step:
            step, created, own, system, pid = entry.unpack_from(answer[0], at)
            found[pid, created] = (own + system) / 1e7
            at += step
        for gone in paths.keys() - found.keys():
            del paths[gone]
        for program in found.keys() - paths.keys():
            letters = letters or drives()
            path = path_of(program[0], letters)
            if path is not None:
                paths[program] = path
        return [(pid, paths[pid, created], created, cpu) for (pid, created), cpu in found.items() if paths.get((pid, created))]

    try:
        works = os.getpid() in {program[0] for program in at_once()}
    except (OSError, struct.error):
        works = False
    return clocks, at_once if works else one_by_one


def main(folder, parts=windows_parts, wait=time.sleep):
    # Whoever asks whether a helper is running holds the lock for a moment too, so it is worth a second try.
    lock = hold_lock(folder, 5)
    if lock is None:
        return 0
    with lock:
        tracker = Tracker(folder, *parts())
        try:
            tracker.start()
            while True:
                wait(tracker.pause())
                if not os.path.exists(os.path.join(folder, "helper.py")):
                    # Turned off, but Windows did not let the app stop this program.
                    save_state(folder, tracker.state)
                    finish(folder)
                    return 0
                try:
                    tracker.look()
                except OSError:
                    continue  # a full drive or a busy file; everything is still in memory for the next look
        except NewerData:
            return 0


if __name__ == "__main__":
    sys.exit(main(os.path.dirname(os.path.abspath(__file__))))
'''

_REMOTE = r"""
import glob, hashlib, re, shutil, time
helper = {"__name__": "ally_playtime"}
exec(compile(req["helper"], "helper.py", "exec"), helper)
home = os.environ.get("ALLY_COMPANION_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".ally-companion")
folder = os.path.join(home, "playtime")
path = os.path.join(folder, "helper.py")

def forget_copies():
    # The app on the handheld itself keeps a copy too, like on every computer.
    for copy in glob.glob(os.path.join(glob.escape(home), "synced", "*", "playtime.*json")):
        if re.fullmatch(r"playtime\.(damaged-\d+\.)?json", os.path.basename(copy)):
            os.remove(copy)

def own_program():
    # The installed app can do what Python does. A copy of it does this, because Windows would not let the app be
    # updated while a program from its own folder runs.
    base = os.environ.get("LOCALAPPDATA", "")
    return os.path.join(base, "AllyCompanion", "playtime-program") if base else ""

def remove_programs(keep=""):
    place = own_program()
    for name in os.listdir(place) if place and os.path.isdir(place) else ():
        for attempt in range(1 if keep else 20):
            old = os.path.join(place, name)
            if name == keep or not os.path.isdir(old):
                break
            shutil.rmtree(old, ignore_errors=True)  # Windows holds the files for a moment after the helper has ended
            time.sleep(0.25)
    if place and not keep:
        try:
            os.rmdir(place)
        except OSError:
            pass

def copy_program(exe):
    place, source = own_program(), os.path.dirname(exe)
    if not place or not os.path.isdir(os.path.join(source, "_internal")):
        answer(ok=False, no_python=True)
    with open(exe, "rb") as fh:
        name = hashlib.sha256(fh.read()).hexdigest()[:12]  # one folder for each version, because the old one may still run
    target = os.path.join(place, name)
    if not os.path.isdir(target):
        fresh = target + "-" + str(os.getpid())
        os.makedirs(fresh)
        shutil.copy2(exe, fresh)
        leave_out = {"src", "docs", "setup", "launchers"}  # the app's own pages and texts
        shutil.copytree(os.path.join(source, "_internal"), os.path.join(fresh, "_internal"),
                        ignore=lambda here, names: leave_out & set(names) if os.path.basename(here) == "_internal" else ())
        os.replace(fresh, target)
    remove_programs(keep=name)
    return os.path.join(target, os.path.basename(exe))

def answer(**more):
    print(json.dumps({"playtime_answer": True, **more}))
    sys.exit(0)

def patiently(work, *args):
    # Windows refuses to open a file in the moment in which the helper replaces it.
    for attempt in range(10):
        try:
            return work(*args)
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)

def installed_version():
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return int((re.search(r"(?m)^VERSION = (\d+)", fh.read()) or [0, 0])[1])
    except FileNotFoundError:
        return 0

def is_running():
    if not os.path.isdir(folder):
        return False
    lock = helper["hold_lock"](folder)
    if lock:
        lock.close()
    return lock is None

def write_games():
    content = json.dumps({"format": helper["FORMAT"], "games": req["games"]}).encode("ascii")
    target = os.path.join(folder, helper["GAMES"])
    try:
        with open(target, "rb") as fh:
            before = fh.read()
    except FileNotFoundError:
        before = b""
    try:
        if json.loads(before)["format"] > helper["FORMAT"]:
            return
    except (ValueError, KeyError, TypeError):
        pass
    if before != content:
        helper["replace_file"](target, content)

act = req["action"]
try:
    if act == "install":
        if os.path.basename(req["python"]).lower() == "allycompanion.exe":
            pythonw = copy_program(req["python"])
        else:
            pythonw = os.path.join(os.path.dirname(req["python"]), "pythonw.exe" if os.name == "nt" else os.path.basename(req["python"]))
        if not os.path.isfile(pythonw):
            answer(ok=False, no_python=True)
        os.makedirs(folder, exist_ok=True)
        run = helper["load_state"](folder).get("run", "")
        helper["read_log"](os.path.join(folder, helper["LOG"]))
        write_games()
        if installed_version() <= helper["VERSION"]:  # a newer one from another computer stays
            helper["replace_file"](path, req["helper"].encode("utf-8"))
        answer(ok=True, path=path, pythonw=pythonw, run=run)
    elif act == "verify":
        end = time.monotonic() + req["wait"]
        while True:
            state = patiently(helper["load_state"], folder)
            if state.get("run") and state["run"] != req["run"] and is_running():
                answer(ok=True)
            if time.monotonic() >= end:
                answer(ok=False)
            time.sleep(0.5)
    elif act == "games":
        if installed_version():
            write_games()
        answer(ok=True, on=bool(installed_version()), outdated=0 < installed_version() < helper["VERSION"])
    elif act == "off":
        if not os.path.isdir(folder):
            if req["delete_data"]:
                forget_copies()
            answer(ok=True)
        if req["delete_data"]:
            helper["load_state"](folder)
            helper["read_log"](os.path.join(folder, helper["LOG"]))
        if os.path.exists(path):
            os.remove(path)  # a helper that is still running ends by itself when this is gone
        lock = helper["hold_lock"](folder, req["wait"])
        if lock is None:
            answer(ok=False, still_running=True)
        remove_programs()
        with lock:
            try:
                helper["finish"](folder)
            except helper["NewerData"]:
                pass
            if req["delete_data"]:
                for name in os.listdir(folder):
                    if name != helper["LOCK"] and re.match(r"(sessions|state|games)\.", name):
                        os.remove(os.path.join(folder, name))
        if req["delete_data"]:
            forget_copies()
            for remove, what in ((os.remove, os.path.join(folder, helper["LOCK"])), (os.rmdir, folder)):
                try:
                    remove(what)
                except OSError:
                    pass
        answer(ok=True)
    else:
        version, out = installed_version(), {}
        if version:
            state = patiently(helper["load_state"], folder) if os.path.isfile(os.path.join(folder, helper["STATE"])) else helper["empty_state"]()
            last = state["last"]
            out = {
                "last_seen": last["wall"] if last else 0,
                "playing": sorted(s["game"] for s in state["open"].values()),
                "tracked_since": state["periods"][0][0] if state["periods"] else 0,
            }
        answer(ok=True, on=bool(version), version=version, running=bool(version) and is_running(), **out)
except helper["NewerData"]:
    answer(ok=False, newer=True)
"""

_PS_REGISTER = r"""
$ErrorActionPreference = 'Stop'
try {
    $name = '{task}'
    $old = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($old) {
        $old | Stop-ScheduledTask
        for ($i = 0; $i -lt 25 -and (Get-ScheduledTask -TaskName $name).State -eq 'Running'; $i++) { Start-Sleep -Milliseconds 200 }
    }
    $me = [Security.Principal.WindowsIdentity]::GetCurrent()
    $action = New-ScheduledTaskAction -Execute '{pythonw}' -Argument '-I -S -B "{helper}"'
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $me.Name
    $principal = New-ScheduledTaskPrincipal -UserId $me.Name -LogonType Interactive -RunLevel Limited
    # Without a time limit of zero, Windows would end it after three days.
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    try {
        # Turned on from a computer, the task belongs to the administrators. The person must be able to turn it off here too.
        $service = New-Object -ComObject Schedule.Service
        $service.Connect()
        $service.GetFolder('\').GetTask($name).SetSecurityDescriptor("D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;FA;;;$($me.User.Value))", 0)
    } catch { }
    Start-ScheduledTask -TaskName $name
    @{ ok = $true } | ConvertTo-Json -Compress
} catch {
    @{ ok = $false; error = "Windows did not add the sign-in task: $($_.Exception.Message)" } | ConvertTo-Json -Compress
}
"""

_PS_UNREGISTER = r"""
$name = '{task}'
$task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if ($task) {
    $task | Stop-ScheduledTask -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
}
@{ ok = $true; left = [bool](Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) } | ConvertTo-Json -Compress
"""


def _powershell(transport: HandheldTransport, script: str, **values: str) -> dict[str, Any]:
    for name, value in {"task": TASK_NAME, **values}.items():
        script = script.replace("{" + name + "}", value.replace("'", "''"))
    return parse_remote_json_result(transport.run_powershell(script, timeout=45), NOT_ANSWERED, if_lost=_LOOK_THERE)


def _ask(transport: HandheldTransport, action: str, *, timeout: int = 30, **more: Any) -> dict[str, Any]:
    request = json.dumps({"action": action, "helper": HELPER_SOURCE, **more})
    script = f"import json, os, sys\nreq = json.loads({json.dumps(request)})\n{_REMOTE}"
    out = parse_remote_json_result(transport.run_python(script, timeout=timeout), NOT_ANSWERED, if_lost=_LOOK_THERE)
    if out.get("playtime_answer") is not True:
        raise SafetyViolationError(NOT_ANSWERED)
    if out.get("newer"):
        raise SafetyViolationError(NEWER_DATA)
    return out


def game_list(installed: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    """Turn the games of ``list_installed_games`` into the list for the helper."""
    out = []
    for game in installed:
        store = str(game.get("store") or "")
        entry = {
            "name": str(game.get("name") or "").strip(),
            "folder": str(game.get("install_dir") or "").strip(),
            "store": "steam" if store == "steam_archived" else store,  # the same game, on another drive
            "store_id": str(game.get("id") or ""),
        }
        if entry["name"] and ntpath.isabs(entry["folder"]):
            out.append(entry)
    return out


def tracker_status(transport: HandheldTransport) -> dict[str, Any]:
    """Say whether tracking is on and whether the helper really runs. Changes nothing."""
    out = _ask(transport, "status")
    on, running = bool(out.get("on")), bool(out.get("running"))
    return {
        "ok": True,
        "on": on,
        "running": running,
        "outdated": on and int(out.get("version") or 0) < HELPER_VERSION,
        "last_seen": float(out.get("last_seen") or 0),
        "tracked_since": float(out.get("tracked_since") or 0),
        "playing": [str(name) for name in out.get("playing") or []] if running else [],
        "problem": "Play time is not being counted right now. Sign in on the handheld, or turn tracking off and on again."
        if on and not running
        else "",
    }


def update_game_list(transport: HandheldTransport, installed: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Tell the helper which games there are now. Does nothing while tracking is off."""
    games = game_list(installed)
    out = _ask(transport, "games", games=games)
    return {"ok": True, "on": bool(out.get("on")), "outdated": bool(out.get("outdated")), "games": len(games)}


def _remove(transport: HandheldTransport, *, delete_data: bool = False) -> None:
    task = _powershell(transport, _PS_UNREGISTER)
    out = _ask(transport, "off", timeout=STOP_SECONDS + 20, delete_data=delete_data, wait=STOP_SECONDS)
    if out.get("still_running"):
        raise SafetyViolationError("The play time helper is still running. It ends by itself within a minute. Then try again.")
    if task.get("left"):
        raise SafetyViolationError(
            "Play time is not counted any more, but Windows kept the sign-in task. Turn tracking off once more from your computer."
        )


def turn_on(transport: HandheldTransport, installed: Iterable[dict[str, Any]], *, updating: bool = False) -> dict[str, Any]:
    """Put the helper on the handheld, start it, and report success only when it really runs.

    With ``updating`` it is on already: a new helper that cannot start now stays, and begins at the next sign-in.
    """
    games = game_list(installed)
    with device_operation(transport, "playtime.on"):
        found = transport.run_powershell(_PS_RESOLVE_PYTHON, timeout=30)
        python = (found.stdout.strip().splitlines() or [""])[0].strip() if found.ok else ""
        if not python and found.returncode == 255:
            parse_remote_json_result(found, NOT_ANSWERED)
        ready = _ask(transport, "install", games=games, python=python) if python else {"no_python": True}
        if ready.get("no_python"):
            raise SafetyViolationError(
                "The handheld is missing a part that Ally Companion needs. Install Ally Companion on the handheld again, with"
                " Ally-Companion-Setup.exe or with the pairing file."
            )
        try:
            made = _powershell(transport, _PS_REGISTER, pythonw=ready["pythonw"], helper=ready["path"])
            if not made.get("ok"):
                raise SafetyViolationError(str(made.get("error") or "Windows did not add the sign-in task."))
            if not _ask(transport, "verify", timeout=START_SECONDS + 25, run=ready["run"], wait=START_SECONDS).get("ok"):
                raise SafetyViolationError(
                    "The play time helper did not start, so tracking is off. Sign in to Windows on the handheld, then try again."
                )
        except SafetyViolationError:
            # Nothing half-done may stay. What was collected before is kept.
            if not updating:
                with contextlib.suppress(SafetyViolationError):
                    _remove(transport)
            raise
        return tracker_status(transport)


def turn_off(transport: HandheldTransport, *, delete_data: bool = False) -> dict[str, Any]:
    """Stop and remove the helper and its task. The collected play time stays unless ``delete_data`` is set."""
    with device_operation(transport, "playtime.off"):
        _remove(transport, delete_data=delete_data)
    return {"ok": True, "on": False, "data_deleted": delete_data}


__all__ = ["HELPER_VERSION", "TASK_NAME", "game_list", "tracker_status", "turn_off", "turn_on", "update_game_list"]
