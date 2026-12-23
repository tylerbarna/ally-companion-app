"""Shared state lock, Windows path mapper, and typed virtual registry helpers for the ROG Ally simulator."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
from typing import Any

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None  # type: ignore[assignment]


@contextlib.contextmanager
def _locked_state_handle(*, exclusive: bool):
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    with open(LOCK_PATH, "a+b") as lfh:
        if _fcntl is not None:
            mode = _fcntl.LOCK_EX if exclusive else _fcntl.LOCK_SH
            _fcntl.flock(lfh.fileno(), mode)
            try:
                yield
            finally:
                _fcntl.flock(lfh.fileno(), _fcntl.LOCK_UN)
        elif _msvcrt is not None:
            lfh.seek(0)
            lock_mode = _msvcrt.LK_LOCK if exclusive else _msvcrt.LK_RLCK
            _msvcrt.locking(lfh.fileno(), lock_mode, 1)
            try:
                yield
            finally:
                lfh.seek(0)
                with contextlib.suppress(OSError):
                    _msvcrt.locking(lfh.fileno(), _msvcrt.LK_UNLCK, 1)
        else:
            yield

STATE_PATH = os.environ.get("ALLY_SIM_STATE", "/sim_state/state.json")
LOCK_PATH = os.environ.get("ALLY_SIM_LOCK", "/sim_state/state.lock")
DRIVES_ROOT = os.environ.get("ALLY_SIM_DRIVES", "/sim_drives")

WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")

HIVE_ALIASES = {
    "HKLM": "HKLM",
    "HKEY_LOCAL_MACHINE": "HKLM",
    "HKCU": "HKCU",
    "HKEY_CURRENT_USER": "HKCU",
    "HKCR": "HKCR",
    "HKEY_CLASSES_ROOT": "HKCR",
    "HKU": "HKU",
    "HKEY_USERS": "HKU",
}

REG_SZ = 1
REG_EXPAND_SZ = 2
REG_BINARY = 3
REG_DWORD = 4
REG_MULTI_SZ = 7
REG_QWORD = 11


def load_state() -> dict[str, Any]:
    with _locked_state_handle(exclusive=False), open(STATE_PATH, "r", encoding="utf-8") as sfh:
        return json.load(sfh)


def save_state(state: dict[str, Any]) -> None:
    state_dir = os.path.dirname(STATE_PATH)
    os.makedirs(state_dir, exist_ok=True)
    with _locked_state_handle(exclusive=True):
        tmp_path = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as tfh:
            json.dump(state, tfh, indent=2)
            tfh.write("\n")
            tfh.flush()
            os.fsync(tfh.fileno())
        os.chmod(tmp_path, 0o664)
        os.replace(tmp_path, STATE_PATH)


def update_state(mutator: Any) -> Any:
    state_dir = os.path.dirname(STATE_PATH)
    os.makedirs(state_dir, exist_ok=True)
    with _locked_state_handle(exclusive=True):
        with open(STATE_PATH, "r", encoding="utf-8") as sfh:
            state = json.load(sfh)
        result = mutator(state)
        tmp_path = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as tfh:
            json.dump(state, tfh, indent=2)
            tfh.write("\n")
            tfh.flush()
            os.fsync(tfh.fileno())
        os.chmod(tmp_path, 0o664)
        os.replace(tmp_path, STATE_PATH)
        return result


def _strip_win_ext_prefix(raw_path: str) -> str:
    if not raw_path:
        return raw_path
    up8 = raw_path[:8].upper()
    if up8 in ("\\\\?\\UNC\\", "//?/UNC/"):
        return "\\\\" + raw_path[8:].lstrip("\\/")
    if raw_path.startswith(("\\\\?\\", "//?/")):
        return raw_path[4:]
    return raw_path


def win_to_sim_path(raw_path: str, *, require_mounted_drive: bool = False) -> str:
    cleaned = _strip_win_ext_prefix((raw_path or "").strip())
    m = WIN_DRIVE_RE.match(cleaned)
    if not m:
        return cleaned
    letter = m.group(1).upper()
    rest = (m.group(2) or "").replace("\\", "/")
    drive_root = os.path.join(DRIVES_ROOT, letter)
    if not os.path.isdir(drive_root):
        if require_mounted_drive:
            raise FileNotFoundError(errno.ENOENT, "The system cannot find the drive specified", raw_path)
        return os.path.join("/sim_unmounted", letter, rest) if rest else os.path.join("/sim_unmounted", letter)

    parts = [seg for seg in rest.split("/") if seg and seg != "."]
    resolved: list[str] = []
    cur = drive_root
    still_exists = True
    for seg in parts:
        if seg == "..":
            if resolved:
                resolved.pop()
                cur = os.path.dirname(cur)
            continue
        if still_exists:
            cand = os.path.join(cur, seg)
            if os.path.lexists(cand):
                resolved.append(seg)
                cur = cand
            else:
                matched = None
                if os.path.isdir(cur):
                    low = seg.lower()
                    try:
                        for entry in os.listdir(cur):
                            if entry.lower() == low:
                                matched = entry
                                break
                    except OSError:
                        matched = None
                if matched is not None:
                    resolved.append(matched)
                    cur = os.path.join(cur, matched)
                else:
                    still_exists = False
                    resolved.append(seg)
                    cur = os.path.join(cur, seg)
        else:
            resolved.append(seg)
            cur = os.path.join(cur, seg)
    return os.path.join(drive_root, *resolved) if resolved else drive_root


def sim_to_win_path(posix_path: str) -> str:
    norm = os.path.normpath(posix_path)
    root_norm = os.path.normpath(DRIVES_ROOT)
    prefix = root_norm.rstrip("/") + "/"
    if not norm.startswith(prefix):
        return posix_path
    rel = norm[len(prefix) :]
    segs = [s for s in rel.split("/") if s]
    if not segs or len(segs[0]) != 1 or not segs[0].isalpha():
        return posix_path
    letter = segs[0].upper()
    if len(segs) == 1:
        return f"{letter}:\\"
    tail = "\\".join(segs[1:])
    return f"{letter}:\\{tail}"


def parse_registry_path(raw_reg_path: str) -> tuple[str, list[str]]:
    cleaned = (raw_reg_path or "").strip().strip("\"'")
    if cleaned.lower().startswith("registry::"):
        cleaned = cleaned[len("registry::") :]
    cleaned = cleaned.replace("/", "\\")
    first, _, rest = cleaned.partition("\\")
    hive_token = first.rstrip(":").upper()
    hive = HIVE_ALIASES.get(hive_token)
    if not hive:
        raise KeyError(f"Unsupported registry hive: {raw_reg_path}")
    parts = [seg for seg in rest.split("\\") if seg]
    return hive, parts


def reg_get_node(state: dict[str, Any], hive: str, parts: list[str], *, create: bool = False) -> dict[str, Any] | None:
    reg_root = state.setdefault("registry", {})
    node = reg_root.setdefault(hive, {"__values__": {}, "__subkeys__": {}})
    for part in parts:
        subkeys = node.setdefault("__subkeys__", {})
        matched_key = None
        low = part.lower()
        for existing in subkeys:
            if existing.lower() == low:
                matched_key = existing
                break
        if matched_key is None:
            if not create:
                return None
            matched_key = part
            subkeys[matched_key] = {"__values__": {}, "__subkeys__": {}}
        node = subkeys[matched_key]
    return node


def decode_reg_entry_for_ps(raw_val: Any) -> Any:
    """Decode stored JSON registry value into PowerShell ConvertTo-Json representation."""
    if isinstance(raw_val, dict) and "__regtype__" in raw_val:
        rt = int(raw_val["__regtype__"])
        if rt == REG_BINARY:
            b = bytes.fromhex(str(raw_val.get("hex") or ""))
            return list(b)
        return raw_val.get("val")
    return raw_val


def reg_get_value(state: dict[str, Any], hive: str, parts: list[str], value_name: str) -> tuple[bool, Any]:
    node = reg_get_node(state, hive, parts, create=False)
    if node is None:
        return False, None
    vals = node.get("__values__", {})
    low = (value_name or "").lower()
    for k, v in vals.items():
        if k.lower() == low:
            return True, decode_reg_entry_for_ps(v)
    return False, None


def reg_set_value(
    state: dict[str, Any],
    hive: str,
    parts: list[str],
    value_name: str,
    value: Any,
    *,
    regtype: int | None = None,
) -> None:
    node = reg_get_node(state, hive, parts, create=True)
    assert node is not None
    vals = node.setdefault("__values__", {})
    low = (value_name or "").lower()
    target_key = value_name
    for k in vals:
        if k.lower() == low:
            target_key = k
            break
    if isinstance(value, (bytes, bytearray)):
        vals[target_key] = {"__regtype__": REG_BINARY, "hex": bytes(value).hex()}
    elif regtype is not None:
        vals[target_key] = {"__regtype__": int(regtype), "val": value}
    else:
        vals[target_key] = value
