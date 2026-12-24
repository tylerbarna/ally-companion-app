"""The text a person can paste into a public problem report: what helps to find the cause, and nothing about them.

Nothing is sent from here. The page shows the text first. The person then opens the project's form on GitHub with it
filled in, or copies it, and submits the form there.
"""

from __future__ import annotations

import getpass
import ipaddress
import os
import platform
import re
import socket
from collections.abc import Iterable
from typing import Any

from . import __version__
from .config import CompanionConfig

MAX_MESSAGE_CHARS = 700
MAX_MESSAGES = 5
_NOT_PRIVATE = {"ally", "companion", "handheld", "windows", "steam", "xbox", "this windows handheld", "localhost"}

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_ACCOUNT_AT = re.compile(r"[\w.+-]+@(?=<|[\w-])")  # "player@handheld", as SSH writes it
_USER_FOLDER = re.compile(r"(?i)((?:[a-z]:)?[\\/]+(?:users|home)[\\/]+)(?:[^\\/\r\n\"'<>|:*?]|'(?=\w))+")
_SHARE = re.compile(r"(?<![^\s\"'=(])\\\\(?![?.])[\w.-]+(?=\\)")  # \\COMPUTER\folder
_KEY_LINE = re.compile(r"\b(?:ssh-(?:rsa|ed25519|dss)|ecdsa-sha2-\S+|sk-\S+@openssh\.com)\s+[^\r\n\"']+")
_FINGERPRINT = re.compile(r"\b(?:SHA256|MD5):[\w+/=:]+")
_MAC = re.compile(r"(?i)(?<![0-9a-f:-])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f:-])")
_ADDRESS = re.compile(r"(?i)(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![^\W_]|\.\d)|(?<![\w.:])(?:(?=[0-9a-f:]*:[0-9a-f:]*:)[0-9a-f:]{3,39}(?![\w:]|\.\d))")
_LOCAL_NAME = re.compile(r"(?i)\b[\w-]+(?:\.[\w-]+)*\.(?:local|localdomain|lan|home|home\.arpa|fritz\.box|internal|ts\.net)\b")
# The names that Windows makes up, such as DESKTOP-AB12CD3.
_MADE_UP_NAME = re.compile(r"\b(?:DESKTOP|LAPTOP|WIN)-[A-Z0-9]{6,15}\b|(?i:\b(?:desktop|laptop|win)-(?=[a-z]*\d)[a-z0-9]{6,15}\b)")
_LINK_DETAILS = re.compile(r"(?i)\b((?:https?|nxm)://[^\s?#\"'<>]+)[?#][^\s\"'<>]*")
_ACCOUNT_NUMBER = re.compile(r"(?i)(userdata[\\/]+)\d+|(?<!\d)(?:7656119\d{10}|253[35]\d{12})(?!\d)|\[U:1:\d+\]|\bSTEAM_\d:\d:\d+")
_SECRET = re.compile(r"(?<![\w/+=-])(?=[\w/+=-]*\d)(?=[\w/+=-]*[A-Za-z])[\w+/=-]{24,}(?![\w/+=-])")


def _own_words(cfg: CompanionConfig, seen: dict[str, Any]) -> list[str]:
    """Names this computer or the handheld told the app: accounts, computers and handhelds."""
    there = seen.get("environment") or {}
    accounts = {cfg.ssh_user, str(there.get("username") or ""), re.split(r"[\\/]", str(there.get("user_profile") or ""))[-1]}
    accounts.add(os.path.basename(os.path.expanduser("~")))
    words = {cfg.host, cfg.pc_streaming_host, cfg.nexus_api_key, socket.gethostname(), platform.node()}
    words.add(str((seen.get("connection") or {}).get("hostname") or ""))
    for device in cfg.get_devices():
        words |= {str(device.get(k) or "") for k in ("name", "host", "mac_address")}
        words |= set(re.findall(r"(\w+)['\u2019]s\b", str(device.get("name") or "")))  # Robin's Ally
        accounts.add(str(device.get("ssh_user") or ""))
    try:
        accounts.add(getpass.getuser())
    except (OSError, KeyError, ImportError):
        pass
    for account in accounts:
        parts = [p for p in re.split(r"[\W_]+", account) if len(p) >= 3]
        words |= {account, "".join(parts), *parts}
    words |= {w.partition(".")[0] for w in words if not re.fullmatch(r"[\d.]+", w)}
    own = {w.strip() for w in words if len(w.strip()) >= 2 and w.strip().lower() not in _NOT_PRIVATE}
    return sorted(own, key=len, reverse=True)


def _hide_address(found: re.Match[str]) -> str:
    text = found[0]
    if text.endswith(":") and not text.endswith("::"):  # "2001:db8::5: Connection refused"
        end, text = ":", text[:-1]
    else:
        end = ""
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return text + end  # such as a time, 12:30:45
    return text + end if text in ("127.0.0.1", "::1", "0.0.0.0", "::") else "<address>" + end


def without_private_details(text: str, words: Iterable[str] = ()) -> str:
    """Take out names, addresses, keys and account numbers. Better one word too many than one too few."""
    out = _LINK_DETAILS.sub(r"\1", text)
    out = _USER_FOLDER.sub(r"\1<name>", out)
    out = _SHARE.sub(r"\\\\<computer>", out)
    out = _KEY_LINE.sub("<key>", _FINGERPRINT.sub("<key>", out))
    out = _ACCOUNT_NUMBER.sub(lambda m: f"{m[1] or ''}<number>", out)
    out = _MAC.sub("<address>", _EMAIL.sub("<email>", out))
    out = _LOCAL_NAME.sub("<computer>", _ADDRESS.sub(_hide_address, out))
    out = _MADE_UP_NAME.sub("<computer>", out)
    for word in words:
        same = re.escape(word.replace("\u2019", "'")).replace("'", "['\u2019]")
        out = re.sub(rf"(?i)(?<![^\W_]){same}(?![^\W_])", "<name>", out)
    out = _ACCOUNT_AT.sub("<name>@", out)
    return _SECRET.sub("<key>", out)


def _computer() -> str:
    if platform.system() == "Darwin":
        return f"macOS {platform.mac_ver()[0]} ({platform.machine()})"
    return f"{platform.system()} {platform.release()} {platform.version()} ({platform.machine()})"


def form_answers(cfg: CompanionConfig, overview: dict[str, Any] | None) -> dict[str, str]:
    """The short answers for .github/ISSUE_TEMPLATE/problem.yml, by the names of its fields."""
    seen = overview or {}
    where = "The handheld itself" if cfg.resolved_mode() == "local_handheld" else "Mac" if platform.system() == "Darwin" else "Windows PC"
    return {"version": __version__, "where": where, "handheld": _model(seen)}


def _model(seen: dict[str, Any]) -> str:
    return str((seen.get("handheld_profile") or {}).get("display_name") or (seen.get("hardware") or {}).get("friendly_name") or "")


def build_problem_report(
    cfg: CompanionConfig,
    *,
    overview: dict[str, Any] | None,
    messages: Iterable[Any] = (),
    preview: bool = False,
    connected: bool | None = None,
) -> str:
    """``overview`` is what the app read last. ``messages`` are the errors the page showed, the newest last.

    ``connected`` is what the page shows now, because the last answer of a handheld stays after it went to sleep.
    """
    seen = overview or {}
    system, hardware = seen.get("system") or {}, seen.get("hardware") or {}
    link = seen.get("connection") or {}
    where = "on the handheld itself" if cfg.resolved_mode() == "local_handheld" else "on a computer"
    states = (seen.get("capabilities") or {}).get("capabilities") or {}
    drives = [
        f"{v.get('letter')}: {v.get('fs') or '?'}, {int(v.get('free_bytes') or 0) // 1024**3} of {int(v['total_bytes']) // 1024**3} GB free"
        for v in (seen.get("environment") or {}).get("volumes") or [] if v.get("total_bytes")
    ]
    lines = [
        f"Ally Companion {__version__}, {where}{', in Preview Mode' if preview else ''}",
        f"This computer: {_computer()}, Python {platform.python_version()}",
    ]
    if overview:
        lines += [
            f"Handheld: {_model(seen) or 'unknown model'}",
            f"Its Windows: {hardware.get('os_caption') or 'unknown'} {hardware.get('os_build') or ''}".rstrip(),
            f"Connected: {'yes' if (link.get('ok') if connected is None else connected) else 'no'}",
        ]
        if system.get("bios_version"):
            lines.append(f"BIOS: {system['bios_version']}")
        if drives:
            lines.append(f"Drives: {'; '.join(drives)}")
        if states:
            lines.append("Parts: " + ", ".join(f"{k} {(v or {}).get('state')}" for k, v in sorted(states.items()) if isinstance(v, dict)))
    else:
        lines.append("Handheld: nothing read from it yet")
    words = _own_words(cfg, seen)
    # These lines hold only models, versions and sizes. A handheld named after its model must not blank them out.
    report = list(lines)
    shown: list[str] = []
    for message in list(messages)[-MAX_MESSAGES:]:
        text = without_private_details(str(message)[:4000], words).strip()[:MAX_MESSAGE_CHARS]
        if text and text not in shown:
            shown.append(text)
    report += ["", "What the app said:", *(f"- {m}" for m in shown)] if shown else ["", "The app showed no error since it was opened."]
    return "\n".join(report)
