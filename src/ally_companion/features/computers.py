"""The computers that may manage this handheld: who they are, and taking one of them away.

Each computer signs in with a key of its own. The handheld keeps the list of keys in one file that only administrators can
change. Next to the app's settings on the handheld, each computer leaves its name, so that the list can be read by people.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ..device_lock import device_operation
from ..safety import SafetyViolationError, parse_remote_json_result

NOT_READ = "The handheld did not say which computers it knows. Check that it is awake, then try again."
_FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")

_REMOTE = r"""
import base64, hashlib, json, os, re, sys, time
req = json.loads(%s)
ssh = os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "ssh")
keys_path = os.path.join(ssh, "administrators_authorized_keys")
state_path = os.path.join(ssh, "ally_companion_ssh_state.json")
home = os.environ.get("ALLY_COMPANION_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".ally-companion")
names_path = os.path.join(home, "computers.json")

def read_json(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

KEY = re.compile(r"((?:ssh|ecdsa|sk)-[A-Za-z0-9@.-]+)[ \t]+([A-Za-z0-9+/=]+)(?:[ \t]+(.*))?$", re.S)

def key_of(line):
    # Read as the SSH server does: a line with # is a note, and options may stand before the key, with spaces in quotes.
    text = line.decode("utf-8", "replace").strip("\ufeff \t\r\n")
    if not text or text.startswith("#"):
        return None
    found = KEY.match(text)
    if found is None:
        at, quoted = 0, False
        while at < len(text) and (quoted or text[at] not in " \t"):
            if text[at] == "\\" and text[at + 1:at + 2] == '"':
                at += 1
            elif text[at] == '"':
                quoted = not quoted
            at += 1
        found = KEY.match(text[at:].lstrip(" \t"))
    if found is None:
        return None
    try:
        raw = base64.b64decode(found[2], validate=True)
    except ValueError:
        return None
    mark = "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
    comment = "".join(c for c in found[3] or "" if c.isprintable())[:80].strip()
    return {"fingerprint": mark, "comment": comment, "text": text}

def answer(**more):
    print(json.dumps({"computers_answer": True, **more}))
    sys.exit(0)

try:
    with open(keys_path, "rb") as fh:
        before = fh.read()
except FileNotFoundError:
    answer(ok=True, computers=[])
except OSError:
    answer(ok=False, denied=True)
lines = re.findall(rb"[^\n]*\n|[^\n]+", before)  # each one keeps its line end

def from_app(key):
    return key["text"] in added or key["comment"].startswith("ally-companion")

state = read_json(state_path)
added = [str(k).strip() for k in state.get("added_public_keys") or []]
names = read_json(names_path)

me = req.get("me")
if me:
    names[me["fingerprint"]] = {"name": me["name"], "last_seen": time.time()}
    known = {k["fingerprint"] for k in map(key_of, lines) if k}
    names = {mark: about for mark, about in names.items() if mark in known}
    try:
        os.makedirs(home, exist_ok=True)
        tmp = names_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(names, fh)
        os.replace(tmp, names_path)
    except OSError:
        pass  # the list still works, only without this name

gone = req.get("remove")
if gone:
    if any(key and key["fingerprint"] == gone and not from_app(key) for key in map(key_of, lines)):
        answer(ok=False, foreign=True)
    kept = [line for line in lines if (key_of(line) or {}).get("fingerprint") != gone]
    if len(kept) == len(lines):
        answer(ok=False, unknown=True)
    if not any((key_of(line) or {}).get("fingerprint") == req["mine"] for line in kept):
        answer(ok=False, own=True)
    # Written into the same file. A new one would have other permissions, and Windows would then let nobody in.
    def put(content):
        with open(keys_path, "r+b") as fh:
            fh.write(content)
            fh.truncate()
            fh.flush()
            os.fsync(fh.fileno())
    wanted = b"".join(kept)
    try:
        put(wanted)
        with open(keys_path, "rb") as fh:
            if fh.read() != wanted:
                raise OSError("the list was not written completely")
    except OSError as exc:
        try:
            put(before)
        except OSError:
            pass
        answer(ok=False, denied=isinstance(exc, PermissionError), failed=str(exc)[:200])
    lines = kept

computers = []
for line in lines:
    key = key_of(line)
    if key is None:
        continue
    about = names.get(key["fingerprint"])
    about = about if isinstance(about, dict) else {}
    computers.append({
        "fingerprint": key["fingerprint"],
        "comment": key["comment"],
        "name": str(about.get("name") or "")[:60],
        "last_seen": about.get("last_seen") if isinstance(about.get("last_seen"), (int, float)) else 0,
        "from_app": from_app(key),
    })
answer(ok=True, computers=computers)
"""


@functools.lru_cache(maxsize=1)
def this_computers_name() -> str:
    """Return the name that people gave this computer."""
    name = ""
    if sys.platform == "darwin":
        try:
            name = subprocess.run(
                ["/usr/sbin/scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5, check=False
            ).stdout
        except (OSError, subprocess.SubprocessError):
            name = ""
    name = name.strip() or platform.node().split(".")[0]
    return re.sub(r"[\x00-\x1f\x7f]+", " ", name).strip()[:60] or "Computer"


@functools.lru_cache(maxsize=8)
def _mark_of(key: Path, _changed: int) -> str:
    from ..pairing_wizard import (
        _find_openssh_binary,
        compute_pubkey_fingerprint,
        validate_openssh_public_key,
    )

    public = ""
    tool = _find_openssh_binary("ssh-keygen")
    if tool:
        # The private key itself says which public key belongs to it. A .pub file beside it can be another one.
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            public = subprocess.run(
                [tool, "-y", "-P", "", "-f", str(key)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
                stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout.strip()
    with contextlib.suppress(OSError, ValueError):
        return compute_pubkey_fingerprint(validate_openssh_public_key(public or Path(f"{key}.pub").read_text(encoding="utf-8")))
    return ""


def key_in_use(ssh_key: str) -> str:
    """Return the mark of the key this app connects with, or nothing when that is not certain."""
    from ..config import sanitize_ssh_key_path

    clean = sanitize_ssh_key_path(ssh_key or "")
    if not clean:
        return ""
    key = Path(os.path.expanduser(os.path.expandvars(clean)))
    try:
        return _mark_of(key, key.stat().st_mtime_ns)
    except OSError:
        return ""


def my_card(ssh_key: str) -> dict[str, str] | None:
    """Return what this computer leaves on the handheld: its name, and which key is its own."""
    mark = key_in_use(ssh_key)
    return {"fingerprint": mark, "name": this_computers_name()} if mark else None


def _ask(transport: Any, request: dict[str, Any]) -> dict[str, Any]:
    res = transport.run_python(_REMOTE % json.dumps(json.dumps(request)), timeout=20)
    out = parse_remote_json_result(res, NOT_READ)
    if out.get("computers_answer") is not True:
        raise SafetyViolationError(NOT_READ)
    if out.get("denied"):
        raise SafetyViolationError(
            "Windows did not let the app read the list. It can do that only when your account on the handheld is an administrator."
        )
    return out


def list_computers(transport: Any, *, ssh_key: str = "") -> dict[str, Any]:
    """Return the computers that may sign in, and leave this one's name on the handheld."""
    me = my_card(ssh_key)
    computers = _ask(transport, {"me": me} if me else {}).get("computers") or []
    here = bool(me) and any(one["fingerprint"] == me["fingerprint"] for one in computers if me)
    for one in computers:
        one["this_one"] = bool(me) and one["fingerprint"] == (me or {}).get("fingerprint")
        # Without knowing its own key, the app could lock itself out.
        one["can_remove"] = here and not one["this_one"] and bool(one["from_app"])
    computers.sort(key=lambda one: (not one["this_one"], -float(one["last_seen"] or 0), one["name"].lower()))
    return {"ok": True, "computers": computers, "at": time.time()}


def remove_computer(transport: Any, fingerprint: str, *, ssh_key: str = "") -> dict[str, Any]:
    """Take one computer's key away from the handheld. The others stay, and this one can never remove itself."""
    if not _FINGERPRINT.fullmatch(fingerprint or ""):
        raise SafetyViolationError("That computer is not in the list.")
    mine = key_in_use(ssh_key)
    if not mine:
        raise SafetyViolationError("The app could not tell which key belongs to this computer, so it removed nothing.")
    if fingerprint == mine:
        raise SafetyViolationError("This is the computer you are using. To disconnect it, remove remote access on the handheld.")
    with device_operation(transport, "computers.remove"):
        out = _ask(transport, {"remove": fingerprint, "mine": mine})
    if out.get("unknown"):
        raise SafetyViolationError("That computer is not in the list any more.")
    if out.get("foreign"):
        raise SafetyViolationError("Ally Companion did not add this one, so it does not remove it.")
    if out.get("own"):
        raise SafetyViolationError("The app could not tell which key belongs to this computer, so it removed nothing.")
    if not out.get("ok"):
        raise SafetyViolationError("The handheld could not change its list, so nothing was removed.")
    return {"ok": True}
