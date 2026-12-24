"""Handheld-side operation lease shared by every companion host that can reach the device.

``OperationLockManager`` only coordinates processes on one computer. This lease lives on the handheld, so a
PC, a Mac, the CLI, and the on-device phone agent all see the same long-running operation.
"""

from __future__ import annotations

import json
import platform
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .locks import OperationLockedError
from .safety import SafetyViolationError, parse_remote_json_result

DEVICE_LEASE_SECONDS = 600
DEVICE_LEASE_RENEW_SECONDS = 150
DEVICE_LOCK_TIMEOUT_SECONDS = 20

_DEVICE_LOCK_SCRIPT = r"""
import json, os, sys, time
req = json.loads(%s)
root = os.environ.get("ALLY_COMPANION_DEVICE_LOCK_DIR") or os.path.join(os.path.expanduser("~"), ".ally-companion")
path = os.path.join(root, "device-operation.lock")

def read_lock():
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {"unreadable": True}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"unreadable": True}

def is_live(cur):
    if cur is None:
        return False
    now = time.time()
    try:
        exp = float(cur["expires_at"])
    except (KeyError, TypeError, ValueError):
        try:
            exp = os.path.getmtime(path) + float(req["lease"])
        except OSError:
            return False
    # A clock that jumped backwards must not turn a crashed lease into a permanent one.
    return now < exp <= now + 2 * float(req["lease"])

def write_lock(cur):
    tmp = path + "." + req["token"] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cur, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)

def public(cur):
    try:
        left = float(cur["expires_at"]) - time.time()
    except (KeyError, TypeError, ValueError):
        left = 0
    return {**{k: str(cur.get(k) or "") for k in ("operation", "holder", "host", "started_at")}, "seconds_left": max(0, left)}

os.makedirs(root, exist_ok=True)
with open(os.path.join(root, "device-operation.guard"), "a+b") as guard:
    if os.name == "nt":
        import msvcrt
        guard.seek(0)
        msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
    try:
        cur = read_lock()
        mine = bool(cur) and cur.get("token") == req["token"]
        act = req["action"]
        out = {"ok": True, "device_lock": act}
        if act == "acquire":
            if is_live(cur) and not mine:
                out.update(ok=False, busy=True, lock=public(cur))
            else:
                write_lock({
                    "token": req["token"], "operation": req["operation"], "holder": req["holder"],
                    "host": req["host"], "started_at": time.strftime("%%Y-%%m-%%d %%H:%%M:%%S"),
                    "expires_at": time.time() + float(req["lease"]),
                })
        elif act == "renew":
            if mine:
                cur["expires_at"] = time.time() + float(req["lease"])
                write_lock(cur)
            else:
                out.update(ok=False, lost=True)
        elif act == "release":
            if mine:
                os.remove(path)
        else:
            live = is_live(cur)
            out.update(busy=live, lock=public(cur) if live else {})
        print(json.dumps(out))
    finally:
        if os.name == "nt":
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
"""


def _call(transport: Any, action: str, *, token: str, operation: str = "", holder: str = "") -> dict[str, Any]:
    req = {
        "action": action,
        "token": token,
        "operation": operation,
        "holder": holder,
        "host": platform.node(),
        "lease": DEVICE_LEASE_SECONDS,
    }
    script = _DEVICE_LOCK_SCRIPT % json.dumps(json.dumps(req))
    res = transport.run_python(script, timeout=DEVICE_LOCK_TIMEOUT_SECONDS)
    # Refuse rather than assume the device is idle when the answer is missing or is not from this script.
    parsed = parse_remote_json_result(res, "Could not check whether the handheld is busy; nothing was changed.")
    if parsed.get("device_lock") != action:
        if parsed.get("busy"):
            return parsed
        raise SafetyViolationError("Could not check whether the handheld is busy; nothing was changed.")
    return parsed


def _raise_busy(lock: Any) -> None:
    info = lock if isinstance(lock, dict) else {}
    holder = str(info.get("holder") or "another companion")
    host = str(info.get("host") or "")
    left = float(info.get("seconds_left") or 0)
    raise OperationLockedError(
        holder=f"{holder} on {host}" if host else holder,
        operation=str(info.get("operation") or "operation"),
        started_at=str(info.get("started_at") or ""),
        # Whoever is still there renews in time, so a shorter rest means that nobody has for a while.
        clears_in=left if left < DEVICE_LEASE_SECONDS - DEVICE_LEASE_RENEW_SECONDS - 60 else 0,
    )


def assert_device_idle(transport: Any) -> None:
    """Raise ``OperationLockedError`` if any companion host holds the lease; fail closed if it cannot be read."""
    out = _call(transport, "status", token="")
    if out.get("busy"):
        _raise_busy(out.get("lock"))


@contextmanager
def device_operation(transport: Any, operation: str, *, holder: str = "companion") -> Iterator[None]:
    """Hold the handheld-side lease for one mutating operation, renewing it in the background.

    If this computer disappears the lease expires on its own after ``DEVICE_LEASE_SECONDS``.
    """
    token = secrets.token_hex(12)
    out = _call(transport, "acquire", token=token, operation=operation, holder=holder)
    if not out.get("ok"):
        _raise_busy(out.get("lock"))

    stop = threading.Event()

    def _renew() -> None:
        while not stop.wait(DEVICE_LEASE_RENEW_SECONDS):
            try:
                _call(transport, "renew", token=token)
            except Exception:  # noqa: BLE001, S112 - retried on the next tick; the lease outlives several misses
                continue

    renewer = threading.Thread(target=_renew, name="ally-device-lease", daemon=True)
    renewer.start()
    try:
        yield
    finally:
        stop.set()
        renewer.join(timeout=1)
        try:
            _call(transport, "release", token=token)
        except Exception:  # noqa: BLE001, S110 - the lease expires by itself if the handheld is unreachable
            pass
