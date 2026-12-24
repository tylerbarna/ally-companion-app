"""Centralized safety guardrails and rollback manifest engine."""

from __future__ import annotations

import base64
import contextlib
import datetime as _dt
import errno
import hashlib
import json
import ntpath
import os
import posixpath
import re
import secrets
import shutil
import stat
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any


class SafetyViolationError(ValueError):
    """Raised when an operation violates a filesystem, hardware, or process guardrail."""


def pairing_part_missing() -> str:
    """What to do when the Python running this app has no ``cryptography``, which pairing needs."""
    start = "Pairing needs a free part that is not on this computer yet. Close Ally Companion"
    if sys.platform == "darwin":
        if ".app/Contents/" in __file__:
            return f"{start}, connect to the internet, open it again, and choose Download when it asks."
        return f"{start}, connect to the internet, and run Install Mac App from the Ally Companion download again."
    # The Python in use, because "py" or "python" can start another one.
    python = f'& "{sys.executable}"' if " " in sys.executable else sys.executable
    return f"{start}, open Terminal, paste this line and press Enter: {python} -m pip install cryptography segno"


BLOCKED_WINDOWS_PREFIXES = (
    "c:\\windows",
    "c:\\programdata",
    "c:\\recovery",
    "c:\\boot",
    "c:\\efi",
    "c:\\system volume information",
    "c:\\$recycle.bin",
    "c:\\users",
    "c:\\program files\\windowsapps",
    "c:\\program files\\asus",
    "c:\\program files (x86)\\asus",
)

BLOCKED_USER_SUBPATHS = (
    "\\appdata\\local\\asus",
    "\\appdata\\local\\microsoft\\windows",
    "\\ntuser.dat",
)

WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
})

MOD_ADAPTER_ALIASES: dict[str, str] = {
    "lovely": "balatro",
    "steamodded": "balatro",
    "everest": "celeste",
    "lumafly": "hollow-knight",
    "hollow_knight": "hollow-knight",
    "red4ext": "cyberpunk",
    "baldurs-gate-3": "bg3",
}

SAFETY_SPACE_BUFFER_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety headroom
DEFAULT_LARGE_EXFAT_MOVE_BYTES = 20 * 1024 * 1024 * 1024  # 20 GiB large exFAT transfer advisory threshold
WIN32_EXTENDED_PATH_MAX_CHARS = 32767
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:(?:[/\\]|$)")
_CLIXML_MARKER_RE = re.compile(r"#<\s*CLIXML\b[ \t]*(?:\r?\n)?", re.IGNORECASE)
_PS_XMLNS_OBJS_OPEN_RE = re.compile(
    r"<Objs\b[^>]*\bxmlns\s*=\s*['\"]http://schemas\.microsoft\.com/powershell/2004/04['\"][^>]*>",
    re.IGNORECASE,
)
_OBJS_TAG_TOKEN_RE = re.compile(r"<(/?)Objs\b([^>]*)>", re.IGNORECASE)

# Small helpers for scripts that run on the handheld. The long path preamble below brings them along.
REMOTE_FILE_HELPERS = r"""
import hashlib, os, stat

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError:
        return False

def _safe_islink(p):
    # Windows junctions count as links too.
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _safe_listdir(p):
    try:
        return os.listdir(p)
    except OSError:
        return []

def _clear_ro(func, path, _exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass

def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(65536)
            if not b:
                break
            h.update(b)
    return h.hexdigest()
"""

REMOTE_WIN_LONG_PATH_PREAMBLE = REMOTE_FILE_HELPERS + r"""
import datetime as _lp_dt
import ntpath as _ntpath

def fmt_epoch_local(epoch_sec):
    utc_dt = _lp_dt.datetime.fromtimestamp(float(epoch_sec), tz=_lp_dt.timezone.utc)
    try:
        return utc_dt.astimezone().isoformat(timespec="seconds")
    except (OSError, OverflowError, ValueError):
        tz_now = _lp_dt.datetime.now().astimezone().tzinfo or _lp_dt.timezone.utc
        return utc_dt.astimezone(tz_now).isoformat(timespec="seconds")

def unlp(raw_p):
    if not raw_p:
        return raw_p
    s = str(raw_p)
    if s.startswith("/") and not s.startswith("//"):
        return s
    up8 = s[:8].upper()
    if up8 in ("\\\\?\\UNC\\", "//?/UNC/"):
        return "\\\\" + s[8:].lstrip("\\/").replace("/", "\\")
    if s.startswith(("\\\\?\\", "//?/")):
        tail = s[4:]
        return tail if tail.startswith("/") else tail.replace("/", "\\")
    return s

def lp(raw_p):
    if not raw_p or (os.name != "nt" and os.environ.get("ALLY_FORCE_WIN_LP") != "1"):
        return raw_p
    s = str(raw_p)
    if s.startswith("/") and not s.startswith("//"):
        return s
    if s.startswith(("\\\\.\\", "//./")):
        return "\\\\.\\" + s[4:].replace("/", "\\")
    base = unlp(s)
    if len(base) >= 2 and base[0].isalpha() and base[1] == ":" and (len(base) == 2 or base[2] in ("\\", "/")):
        cand = (base + "\\") if len(base) == 2 else base.replace("/", "\\")
        norm = _ntpath.normpath(cand)
        if len(norm) == 2 and norm[1] == ":":
            norm = norm + "\\"
        return "\\\\?\\" + norm
    if base.startswith(("\\\\", "//")):
        norm_unc = _ntpath.normpath("\\\\" + base.lstrip("\\/").replace("/", "\\"))
        if norm_unc.startswith("\\\\") and len(norm_unc) > 2:
            return "\\\\?\\UNC\\" + norm_unc[2:]
    return s

def _safe_temp_sibling(dest_p, suffix):
    d_dir = os.path.dirname(dest_p)
    leaf = os.path.basename(dest_p)
    if len(leaf) + len(suffix) + 1 > 240:
        stem, ext = os.path.splitext(leaf)
        keep = max(16, 220 - len(suffix) - len(ext))
        leaf = stem[:keep] + ext
    cand_name = leaf + suffix if leaf.startswith(".") else "." + leaf + suffix
    return os.path.join(d_dir, cand_name)

def enable_remote_win_long_paths():
    if os.name != "nt" and os.environ.get("ALLY_FORCE_WIN_LP") != "1":
        return
    import builtins as _lp_bi
    import io as _lp_io
    import shutil as _lp_sh
    if getattr(_lp_bi, "_ally_lp_enabled", False):
        return
    _lp_bi._ally_lp_enabled = True
    _b_open = _lp_bi.open
    _i_open = _lp_io.open
    _o_stat = os.stat
    _o_lstat = os.lstat
    _o_listdir = os.listdir
    _o_scandir = os.scandir
    _o_mkdir = os.mkdir
    _o_makedirs = os.makedirs
    _o_remove = os.remove
    _o_unlink = os.unlink
    _o_rmdir = os.rmdir
    _o_chmod = os.chmod
    _o_utime = os.utime
    _o_rename = os.rename
    _o_replace = os.replace
    _p_exists = os.path.exists
    _p_lexists = os.path.lexists
    _p_isfile = os.path.isfile
    _p_isdir = os.path.isdir
    _p_islink = os.path.islink
    _p_getsize = os.path.getsize
    _p_getmtime = os.path.getmtime
    _p_realpath = os.path.realpath
    _s_disk_usage = _lp_sh.disk_usage

    def _p1(fn):
        def _w(p, *a, **kw):
            return fn(lp(p) if isinstance(p, str) else p, *a, **kw)
        return _w

    def _p1_dfd(fn):
        def _w(p, *a, **kw):
            use_lp = isinstance(p, str) and kw.get("dir_fd") is None
            return fn(lp(p) if use_lp else p, *a, **kw)
        return _w

    def _p2_dfd(fn):
        def _w(src, dst, *a, **kw):
            s_arg = lp(src) if (isinstance(src, str) and kw.get("src_dir_fd") is None) else src
            d_arg = lp(dst) if (isinstance(dst, str) and kw.get("dst_dir_fd") is None) else dst
            return fn(s_arg, d_arg, *a, **kw)
        return _w

    _lp_bi.open = _p1(_b_open)
    _lp_io.open = _p1(_i_open)
    os.stat = _p1_dfd(_o_stat)
    os.lstat = _p1_dfd(_o_lstat)
    os.listdir = lambda p=".": _o_listdir(lp(p) if isinstance(p, str) else p)
    os.scandir = lambda p=".": _o_scandir(lp(p) if isinstance(p, str) else p)
    os.mkdir = _p1_dfd(_o_mkdir)
    os.makedirs = lambda name, mode=0o777, exist_ok=False: _o_makedirs(lp(name) if isinstance(name, str) else name, mode=mode, exist_ok=exist_ok)
    os.remove = _p1_dfd(_o_remove)
    os.unlink = _p1_dfd(_o_unlink)
    os.rmdir = _p1_dfd(_o_rmdir)
    os.chmod = _p1_dfd(_o_chmod)
    os.utime = _p1_dfd(_o_utime)
    os.rename = _p2_dfd(_o_rename)
    os.replace = _p2_dfd(_o_replace)
    os.path.exists = _p1(_p_exists)
    os.path.lexists = _p1(_p_lexists)
    os.path.isfile = _p1(_p_isfile)
    os.path.isdir = _p1(_p_isdir)
    os.path.islink = _p1(_p_islink)
    os.path.getsize = _p1(_p_getsize)
    os.path.getmtime = _p1(_p_getmtime)
    os.path.realpath = lambda p, *a, **kw: unlp(_p_realpath(lp(p), *a, **kw)) if isinstance(p, str) else _p_realpath(p, *a, **kw)
    _lp_sh.disk_usage = _p1(_s_disk_usage)
"""


def strip_win_long_path(path: str) -> str:
    """Remove Win32 ``\\\\?\\`` or ``\\\\?\\UNC\\`` extended-length prefixes while leaving POSIX paths intact."""
    if not path:
        return path
    if path.startswith("/") and not path.startswith("//"):
        return path
    prefix_upper = path[:8].upper()
    if prefix_upper in ("\\\\?\\UNC\\", "//?/UNC/"):
        tail = path[8:].lstrip("\\/").replace("/", "\\")
        return "\\\\" + tail
    if path.startswith(("\\\\?\\", "//?/")):
        tail = path[4:]
        return tail if tail.startswith("/") else tail.replace("/", "\\")
    return path


def win_long_path(path: str, *, max_length: int = WIN32_EXTENDED_PATH_MAX_CHARS) -> str:
    """Convert a Windows drive or UNC path to a normalized Win32 ``\\\\?\\`` extended-length path.

    POSIX paths (``/tmp/...``) and relative paths are returned unchanged so cross-platform
    macOS, Linux, and container test harnesses operate without branching.
    """
    if not path:
        return path
    if path.startswith("/") and not path.startswith("//"):
        return path
    if path.startswith(("\\\\.\\", "//./")):
        return "\\\\.\\" + path[4:].replace("/", "\\")

    base = strip_win_long_path(path)
    eff_max = max(260, int(max_length))

    if _DRIVE_PATH_RE.match(base):
        candidate = (base + "\\") if len(base) == 2 else base.replace("/", "\\")
        had_trailing_sep = len(base) == 2 or (len(base) == 3 and base[2] in ("\\", "/"))
        norm = ntpath.normpath(candidate)
        if len(norm) == 2 and norm[1] == ":":
            norm = norm + "\\"
        elif had_trailing_sep and len(norm) == 3 and norm[1:] == ":\\":
            pass
        extended = "\\\\?\\" + norm
        if len(extended) > eff_max:
            raise ValueError(
                f"Windows extended-length path exceeds {eff_max} characters ({len(extended)} chars)."
            )
        return extended

    if base.startswith(("\\\\", "//")):
        raw_unc = "\\\\" + base.lstrip("\\/").replace("/", "\\")
        norm_unc = ntpath.normpath(raw_unc)
        if not norm_unc.startswith("\\\\") or len(norm_unc) <= 2:
            return path
        extended_unc = "\\\\?\\UNC\\" + norm_unc[2:]
        if len(extended_unc) > eff_max:
            raise ValueError(
                f"Windows extended-length UNC path exceeds {eff_max} characters ({len(extended_unc)} chars)."
            )
        return extended_unc

    return path


def _consume_balanced_objs_block(text: str, start_idx: int) -> int | None:
    """Return index immediately after a balanced ``<Objs ...>...</Objs>`` block (plus optional EOL)."""
    m_first = _OBJS_TAG_TOKEN_RE.match(text, start_idx)
    if not m_first or m_first.group(1) == "/":
        return None
    if m_first.group(2).rstrip().endswith("/"):
        end_pos = m_first.end()
    else:
        depth = 1
        pos = m_first.end()
        end_pos = -1
        while depth > 0:
            m_next = _OBJS_TAG_TOKEN_RE.search(text, pos)
            if not m_next:
                return None
            is_closing = m_next.group(1) == "/"
            is_self_closing = not is_closing and m_next.group(2).rstrip().endswith("/")
            if is_closing:
                depth -= 1
            elif not is_self_closing:
                depth += 1
            pos = m_next.end()
            if depth == 0:
                end_pos = pos
                break
        if end_pos < 0:
            return None

    if text.startswith("\r\n", end_pos):
        return end_pos + 2
    if text.startswith("\n", end_pos):
        return end_pos + 1
    return end_pos


def strip_powershell_clixml(text: str) -> str:
    """Remove leading or embedded PowerShell ``#< CLIXML`` ... ``</Objs>`` progress/stream blocks."""
    if not text or ("CLIXML" not in text.upper() and "<OBJS" not in text.upper()):
        return text

    out_parts: list[str] = []
    idx = 0
    n = len(text)

    while idx < n:
        m_marker = _CLIXML_MARKER_RE.search(text, idx)
        m_xmlns = _PS_XMLNS_OBJS_OPEN_RE.search(text, idx)

        candidates = [m for m in (m_marker, m_xmlns) if m is not None]
        if not candidates:
            out_parts.append(text[idx:])
            break

        chosen = min(candidates, key=lambda m: m.start())
        if chosen.start() > idx:
            out_parts.append(text[idx : chosen.start()])

        if chosen is m_marker:
            cursor = m_marker.end()
            consumed_any = False
            while cursor < n:
                ws_cursor = cursor
                while ws_cursor < n and text[ws_cursor] in (" ", "\t", "\r", "\n"):
                    ws_cursor += 1
                after_objs = _consume_balanced_objs_block(text, ws_cursor)
                if after_objs is None:
                    break
                cursor = after_objs
                consumed_any = True
            if not consumed_any and text[cursor : cursor + 5].lower() == "<objs":
                idx = n
                break
            idx = cursor
        else:
            after_xmlns_objs = _consume_balanced_objs_block(text, m_xmlns.start())
            if after_xmlns_objs is None:
                idx = n
                break
            idx = after_xmlns_objs

    return "".join(out_parts)


def encode_powershell_command(script: str, suppress_progress: bool = True) -> str:
    """Encode a PowerShell script as UTF-16LE base64 for ``powershell.exe -EncodedCommand``."""
    body = script or ""
    if suppress_progress:
        body = "$ProgressPreference = 'SilentlyContinue'\n" + body
    return base64.b64encode(body.encode("utf-16-le")).decode("ascii")


def build_encoded_powershell_argv(
    script: str,
    *,
    executable: str = "powershell.exe",
    suppress_progress: bool = True,
    execution_policy: str = "Bypass",
) -> list[str]:
    """Build a non-interactive PowerShell CLI argument vector using ``-EncodedCommand``."""
    encoded = encode_powershell_command(script, suppress_progress=suppress_progress)
    argv = [executable, "-NoProfile", "-NonInteractive"]
    if execution_policy:
        argv.extend(["-ExecutionPolicy", execution_policy])
    argv.extend(["-EncodedCommand", encoded])
    return argv


@dataclass(frozen=True)
class ParityReport:
    source_files: int
    source_bytes: int
    dest_files: int
    dest_bytes: int

    @property
    def matched(self) -> bool:
        return (
            self.source_files == self.dest_files
            and self.source_bytes == self.dest_bytes
            and self.dest_files > 0
        )


@dataclass(frozen=True)
class SpaceCheck:
    required_bytes: int
    buffer_bytes: int
    available_bytes: int

    @property
    def ok(self) -> bool:
        return self.available_bytes >= (self.required_bytes + self.buffer_bytes)


_PROTECTED_POSIX_MIRROR_PREFIXES = (
    "/windows",
    "/programdata",
    "/recovery",
    "/boot",
    "/efi",
    "/system volume information",
    "/$recycle.bin",
    "/program files/windowsapps",
    "/program files/asus",
    "/program files (x86)/asus",
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/usr",
    "/bin",
    "/sbin",
    "/system",
    "/library",
    "/mnt/c/windows",
    "/mnt/c/programdata",
    "/mnt/c/recovery",
    "/mnt/c/boot",
    "/mnt/c/efi",
    "/mnt/c/system volume information",
    "/mnt/c/$recycle.bin",
    "/mnt/c/program files/windowsapps",
    "/mnt/c/program files/asus",
    "/mnt/c/program files (x86)/asus",
)

_PROTECTED_SHORTNAME_RE = re.compile(
    r"^(?:progra|window|winnt|recove|system|users|docume|appdat|\$recyc)[a-z0-9_$-]*~\d+$",
    re.IGNORECASE,
)
_ARCHIVE_FORBIDDEN_CHARS = frozenset('<>:"|?*')


def _has_unsafe_win32_segment(segments: Iterable[str], *, allow_drive_prefix: bool = False) -> bool:
    seg_idx = 0
    for seg in segments:
        if not seg or seg in ("\\", "/"):
            continue
        is_first = seg_idx == 0
        seg_idx += 1
        if allow_drive_prefix and is_first and len(seg) == 2 and seg[1] == ":" and seg[0].isalpha():
            continue
        if any(ord(ch) < 32 or ch in _ARCHIVE_FORBIDDEN_CHARS for ch in seg):
            return True
        if seg.endswith((".", " ")):
            return True
        if _PROTECTED_SHORTNAME_RE.match(seg):
            return True
        stripped_seg = seg.rstrip(". ")
        if not stripped_seg or _PROTECTED_SHORTNAME_RE.match(stripped_seg):
            return True
        if seg.split(".", 1)[0].strip().upper() in WINDOWS_RESERVED_NAMES:
            return True
    return False


def _canonicalize_win32_segments(segments: Iterable[str]) -> list[str]:
    out: list[str] = []
    for seg in segments:
        if not seg or seg in ("\\", "/"):
            continue
        if not out and len(seg) == 2 and seg[1] == ":" and seg[0].isalpha():
            out.append(seg.lower())
        else:
            out.append(seg.rstrip(". ").lower())
    return out


def is_protected_windows_path(raw_path: str) -> bool:
    """Return True if a Windows path points inside protected OS/vendor folders or is non-absolute."""
    if not raw_path or not raw_path.strip():
        return True
    stripped = raw_path.strip()
    if "\x00" in stripped or stripped.startswith(("\\\\", "//", "\\")):
        return True

    if stripped.startswith("/"):
        if os.name == "nt":
            return True
        if "\\" in stripped or ".." in Path(stripped).parts:
            return True
        raw_posix_segs = [seg for seg in stripped.split("/") if seg]
        if _has_unsafe_win32_segment(raw_posix_segs, allow_drive_prefix=False):
            return True
        posix_norm = posixpath.normpath(stripped).rstrip("/")
        if posix_norm in ("", ".", "/users", "/mnt/c", "/mnt/c/users"):
            return True
        canon_posix = "/" + "/".join(seg.rstrip(". ").lower() for seg in posix_norm.split("/") if seg)
        if canon_posix in ("/", "/users", "/mnt/c", "/mnt/c/users"):
            return True
        for p_pref in _PROTECTED_POSIX_MIRROR_PREFIXES:
            if canon_posix == p_pref or canon_posix.startswith(p_pref + "/"):
                return True
        for sub in BLOCKED_USER_SUBPATHS:
            if sub.replace("\\", "/") in canon_posix:
                return True
        return False

    if not re.match(r"^[A-Za-z]:[/\\]", stripped):
        return True
    cleaned = stripped.replace("/", "\\")
    raw_win_segs = [seg for seg in cleaned.split("\\") if seg]
    if _has_unsafe_win32_segment(raw_win_segs, allow_drive_prefix=True):
        return True
    win_p = PureWindowsPath(cleaned)
    if not win_p.is_absolute() or ".." in win_p.parts:
        return True
    canon_parts = _canonicalize_win32_segments(raw_win_segs)
    if not canon_parts:
        return True
    norm = "\\".join(canon_parts)
    if len(norm) <= 3 and norm.endswith(":"):
        return True
    if norm == "c:\\users":
        return True
    for prefix in BLOCKED_WINDOWS_PREFIXES:
        if prefix == "c:\\users":
            # Block C:\Users itself, while allowing specific subpaths unless matched by BLOCKED_USER_SUBPATHS.
            continue
        if norm == prefix or norm.startswith(prefix + "\\"):
            return True
    for sub in BLOCKED_USER_SUBPATHS:
        if sub in norm:
            return True
    return False


def validate_single_folder_name(name: str, label: str = "folder name") -> str:
    """Validate a single non-empty, non-traversing, non-reserved Windows filename/folder."""
    cleaned = (name or "").strip()
    if not cleaned or cleaned in (".", ".."):
        raise SafetyViolationError(f"Invalid {label}: {name!r}")
    if any(ord(ch) < 32 or ch in ("/", "\\") or ch in _ARCHIVE_FORBIDDEN_CHARS for ch in cleaned):
        raise SafetyViolationError(f"Unsafe characters in {label}: {name!r}")
    if cleaned.endswith("."):
        raise SafetyViolationError(f"Trailing dot is invalid on Windows in {label}: {name!r}")
    stem = cleaned.split(".", 1)[0].strip().upper()
    if stem in WINDOWS_RESERVED_NAMES:
        raise SafetyViolationError(f"Windows reserved name rejected for {label}: {name!r}")
    return cleaned


def assert_safe_steam_appid(appid: str) -> str:
    """Require a strictly numeric Steam AppID."""
    cleaned = str(appid or "").strip()
    if not re.fullmatch(r"\d{1,12}", cleaned):
        raise SafetyViolationError(f"Invalid Steam AppID: {appid!r}")
    return cleaned


def assert_safe_drive_letter(letter: str) -> str:
    """Validate a single Windows drive letter A-Z."""
    cleaned = str(letter or "").strip().rstrip(":\\/")
    if not re.fullmatch(r"[A-Za-z]", cleaned):
        raise SafetyViolationError(f"Invalid drive letter: {letter!r}")
    return cleaned.upper()


def sanitize_ssh_field(value: str, label: str, *, allow_empty: bool = True, allow_spaces: bool = False) -> str:
    """Reject leading dashes, unsupported whitespace, and control/shell characters in SSH host/user fields."""
    cleaned = (value or "").strip()
    if len(cleaned) >= 2 and ((cleaned[0] == cleaned[-1] == '"') or (cleaned[0] == cleaned[-1] == "'")):
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise SafetyViolationError(f"{label} cannot be empty.")
    if cleaned.startswith("-"):
        raise SafetyViolationError(f"{label} cannot start with '-': {cleaned!r}")
    for ch in cleaned:
        if ord(ch) < 32 or ch in ";|&$`<>\"'\\":
            raise SafetyViolationError(f"{label} contains unsupported characters: {cleaned!r}")
        if ch.isspace() and not (allow_spaces and ch == " "):
            raise SafetyViolationError(f"{label} contains unsupported characters: {cleaned!r}")
    return cleaned


def assert_safe_windows_target(raw_path: str, allowed_roots: Iterable[str] | None = None) -> str:
    """Validate that a target path is concrete, absolute, non-traversing, and non-system."""
    stripped = (raw_path or "").strip()
    if not stripped:
        raise SafetyViolationError("Target path cannot be empty.")
    if "\x00" in stripped:
        raise SafetyViolationError(f"Null byte blocked in path: {raw_path!r}")
    if stripped.startswith(("\\\\", "//")):
        raise SafetyViolationError(f"UNC network paths are blocked: {raw_path}")
    if stripped.startswith("\\"):
        raise SafetyViolationError(f"Drive-less backslash-rooted paths are blocked: {raw_path}")

    if stripped.startswith("/"):
        if os.name == "nt":
            raise SafetyViolationError(f"Drive-less forward-slash paths are blocked on Windows: {raw_path}")
        if "\\" in stripped or ".." in Path(stripped).parts:
            raise SafetyViolationError(f"Path traversal ('..') or mixed separators blocked: {raw_path}")
        if is_protected_windows_path(stripped):
            raise SafetyViolationError(f"Protected root or system folder cannot be modified: {raw_path}")
        posix_norm = posixpath.normpath(stripped).rstrip("/")
        if allowed_roots is not None:
            p_roots = [posixpath.normpath(r.strip()).rstrip("/") for r in allowed_roots if r and r.strip()]
            if not any(rt and (posix_norm == rt or posix_norm.startswith(rt + "/")) for rt in p_roots):
                raise SafetyViolationError(f"Target path is outside allowed game or backup folders: {raw_path}")
        return posix_norm

    if not re.match(r"^[A-Za-z]:[/\\]", stripped):
        raise SafetyViolationError(f"Target path must be an absolute drive-qualified path: {raw_path}")
    cleaned = stripped.replace("/", "\\")
    win_p = PureWindowsPath(cleaned)
    if not win_p.is_absolute() or ".." in win_p.parts:
        raise SafetyViolationError(f"Path traversal ('..') is blocked: {raw_path}")
    if is_protected_windows_path(cleaned):
        raise SafetyViolationError(f"Protected Windows or vendor folder cannot be modified: {raw_path}")
    norm = str(win_p).rstrip("\\")
    if allowed_roots is not None:
        roots = [str(PureWindowsPath(r.strip().replace("/", "\\"))).rstrip("\\").lower() for r in allowed_roots if r.strip()]
        norm_l = norm.lower()
        if not any(norm_l == rt or norm_l.startswith(rt + "\\") for rt in roots):
            raise SafetyViolationError(f"Target path is outside allowed game or backup folders: {raw_path}")
    return norm


def assert_safe_archive_member(member_name: str) -> str:
    """Block Zip-Slip path traversal, drive letters, NTFS ADS colons, illegal characters, and reserved names."""
    normalized = member_name.replace("\\", "/").strip()
    if not normalized or "\x00" in normalized or normalized.startswith("/"):
        raise SafetyViolationError(f"Blocked unsafe archive path: {member_name}")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        raise SafetyViolationError(f"Blocked unsafe archive path: {member_name}")
    for seg in parts:
        if seg in (".", ".."):
            raise SafetyViolationError(f"Blocked path traversal in archive entry: {member_name}")
        if seg.endswith((".", " ")):
            raise SafetyViolationError(f"Blocked trailing dot or space in archive entry: {member_name}")
        if any(ord(ch) < 32 or ch in _ARCHIVE_FORBIDDEN_CHARS for ch in seg):
            raise SafetyViolationError(f"Blocked unsafe filename character in archive entry: {member_name}")
        stem = seg.split(".", 1)[0].strip().upper()
        if stem in WINDOWS_RESERVED_NAMES:
            raise SafetyViolationError(f"Blocked Windows reserved filename in archive: {member_name}")
    posix_norm = posixpath.normpath(normalized)
    if posix_norm in ("", ".", "..") or posix_norm.startswith("../") or "/../" in posix_norm:
        raise SafetyViolationError(f"Blocked path traversal in archive entry: {member_name}")
    return posix_norm


def validate_storage_move(
    *,
    store_type: str,
    dest_fs: str,
    running_processes: Iterable[str],
    transfer_bytes: int,
    dest_free_bytes: int,
    hardware_model: str = "",
    safety_buffer_bytes: int = SAFETY_SPACE_BUFFER_BYTES,
    large_exfat_threshold_bytes: int = DEFAULT_LARGE_EXFAT_MOVE_BYTES,
) -> dict:
    """Validate filesystem, lock, space, and hardware advisories before moving a game.

    Args:
        store_type: Store identifier (``"steam"``, ``"steam_archived"``, ``"xbox"``, ``"epic"``, ``"gog"``).
        dest_fs: Destination volume filesystem label (such as ``"NTFS"`` or ``"exFAT"``).
        running_processes: Active process names on the handheld.
        transfer_bytes: Total bytes required for the game transfer.
        dest_free_bytes: Free bytes currently available on the destination volume.
        hardware_model: Detected handheld model string for model-specific thermal advisories.
        safety_buffer_bytes: Minimum free headroom in bytes kept after copying completes.
        large_exfat_threshold_bytes: Byte threshold above which RC71L exFAT moves add a sustained-write warning.
    """
    fs = (dest_fs or "").strip().upper()
    store = (store_type or "").strip().lower()
    procs = {p.strip().lower() for p in running_processes if p.strip()}
    xfer_bytes = max(0, int(transfer_bytes))

    if store in ("xbox", "xboxgames", "uwp", "msstore") and fs == "EXFAT":
        raise SafetyViolationError(
            "Microsoft Store / Xbox games cannot be moved to an exFAT microSD card because "
            "Windows Store licensing requires NTFS. Keep Xbox games on your internal SSD (C:)."
        )

    if store in ("steam", "steam_archived") and any(
        p in procs for p in ("steam.exe", "steamservice.exe", "steamwebhelper.exe")
    ):
        raise SafetyViolationError(
            "Steam is currently running. Close Steam completely before moving games between drives."
        )

    space = SpaceCheck(
        required_bytes=xfer_bytes,
        buffer_bytes=max(0, int(safety_buffer_bytes)),
        available_bytes=max(0, int(dest_free_bytes)),
    )
    if not space.ok:
        need_gb = (space.required_bytes + space.buffer_bytes) / (1024**3)
        avail_gb = space.available_bytes / (1024**3)
        buf_gb = space.buffer_bytes / (1024**3)
        raise SafetyViolationError(
            f"Not enough free space on that drive: this needs {need_gb:.1f} GiB ({buf_gb:.1f} GiB of that is kept spare), and {avail_gb:.1f} GiB is free."
        )

    advisories: list[str] = []
    if "rc71l" in (hardware_model or "").lower() and fs == "EXFAT":
        advisories.append(
            "ROG Ally (2023 RC71L) detected: the built-in microSD reader sits near a warm exhaust vent under heavy load. "
            "Prefer smaller or lighter games on the microSD card and keep heavy titles on your internal SSD."
        )
        threshold_b = max(0, int(large_exfat_threshold_bytes))
        if xfer_bytes > threshold_b:
            xfer_gib = xfer_bytes / (1024**3)
            thresh_gib = threshold_b / (1024**3)
            advisories.append(
                f"Large {xfer_gib:.1f} GiB exFAT transfer (>{thresh_gib:.0f} GiB) on RC71L: sustained multi-gigabyte "
                "microSD writes and active gameplay streaming generate extra card-reader heat. Consider keeping active "
                "large installs on internal NVMe (C:) and using Cold Archive for inactive titles."
            )

    return {"allowed": True, "space": asdict(space), "advisories": advisories}


def _win_io_path(p: Path | str) -> Path:
    if os.name == "nt" or os.environ.get("ALLY_FORCE_WIN_LP") == "1":
        return Path(win_long_path(str(p)))
    return p if isinstance(p, Path) else Path(p)


def _resolve_clean_path(p: Path | str) -> Path:
    if os.name == "nt" or os.environ.get("ALLY_FORCE_WIN_LP") == "1":
        return Path(strip_win_long_path(os.path.realpath(str(_win_io_path(p)))))
    return (p if isinstance(p, Path) else Path(p)).resolve()


def verify_directory_parity(source_dir: Path, dest_dir: Path) -> ParityReport:
    """Compare recursive file count and byte total between source and destination."""
    if not _win_io_path(source_dir).is_dir():
        raise SafetyViolationError(f"This folder was not found: {source_dir}")
    if not _win_io_path(dest_dir).is_dir():
        raise SafetyViolationError(f"This folder was not found: {dest_dir}")

    def _scan(root: Path) -> tuple[int, int]:
        count = 0
        total = 0
        walk_errors: list[OSError] = []
        for dirpath, _, filenames in os.walk(_win_io_path(root), onerror=walk_errors.append):
            for name in filenames:
                fp = Path(dirpath) / name
                if _is_link_or_reparse_point(fp):
                    continue
                count += 1
                total += _win_io_path(fp).stat().st_size
        if walk_errors:
            raise SafetyViolationError(f"The copy could not be compared with the original: {walk_errors[0]}")
        return count, total

    sf, sb = _scan(source_dir)
    df, db = _scan(dest_dir)
    report = ParityReport(source_files=sf, source_bytes=sb, dest_files=df, dest_bytes=db)
    if not report.matched:
        raise SafetyViolationError(
            f"The copy does not match the original, so the original files were kept. (Original: {sf} files, {sb} bytes. Copy: {df} files, {db} bytes.)"
        )
    return report


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with _win_io_path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def local_iso_now() -> str:
    """Return the current timestamp formatted in the host's local timezone."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def epoch_to_local_iso(epoch_seconds: float) -> str:
    """Convert a UNIX epoch timestamp (seconds) to local-timezone ISO-8601 safely on all platforms."""
    utc_dt = datetime.fromtimestamp(float(epoch_seconds), tz=timezone.utc)
    try:
        return utc_dt.astimezone().isoformat(timespec="seconds")
    except (OSError, OverflowError, ValueError):
        local_tz = datetime.now().astimezone().tzinfo or _dt.timezone.utc
        return utc_dt.astimezone(local_tz).isoformat(timespec="seconds")


def write_all_to_fd(fd: int, data: bytes) -> None:
    """Write every byte of ``data``; a single ``os.write`` may stop early on a nearly full disk."""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError(errno.ENOSPC, "Short write: no bytes were accepted by the disk")
        view = view[written:]


def json_int(value: Any, label: str) -> int:
    """Return a non-negative integer from handheld JSON, rejecting strings, floats, booleans, and negatives."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SafetyViolationError(f"Handheld returned an invalid number for {label}.")
    return value


def write_bytes_atomic(
    path: Path,
    data: bytes,
    *,
    mode: int | None = 0o600,
    dir_mode: int | None = None,
) -> Path:
    """Atomically write bytes via an exclusive sibling .tmp file with fsync and optional chmod."""
    io_parent = _win_io_path(path.parent)
    io_parent.mkdir(parents=True, exist_ok=True)
    if dir_mode is not None:
        with contextlib.suppress(OSError):
            os.chmod(io_parent, dir_mode)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    io_tmp = _win_io_path(tmp_path)
    io_dest = _win_io_path(path)
    # Without O_BINARY, Windows writes every line ending as two characters and so changes the file.
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    fd = os.open(str(io_tmp), flags, mode if mode is not None else 0o644)
    try:
        try:
            write_all_to_fd(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(io_tmp, mode)
        os.replace(io_tmp, io_dest)
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(io_dest, mode)
    finally:
        with contextlib.suppress(OSError):
            io_tmp.unlink(missing_ok=True)
    return path


def write_json_atomic(path: Path, payload: Any, *, mode: int | None = 0o600) -> Path:
    """Serialize payload as indented UTF-8 JSON and write atomically."""
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    return write_bytes_atomic(path, encoded, mode=mode)


def is_posix_target_path(raw_path: str) -> bool:
    """Return True when raw_path is a single-slash POSIX path rather than a Windows or UNC path."""
    cleaned = (raw_path or "").strip()
    return cleaned.startswith("/") and not cleaned.startswith("//")


def join_remote_target_path(base: str, *parts: str) -> str:
    """Join relative segments onto a Windows drive path or sandboxed POSIX path preserving separator style."""
    cleaned = (base or "").strip()
    if is_posix_target_path(cleaned):
        root = cleaned.rstrip("/") or "/"
        rel = "/".join(p.strip("/\\") for p in parts if p and p.strip("/\\"))
        return f"{root}/{rel}" if (rel and root != "/") else (f"/{rel}" if rel else root)
    trimmed = cleaned.rstrip("\\/")
    rel_win = "\\".join(p.strip("\\/") for p in parts if p and p.strip("\\/"))
    return f"{trimmed}\\{rel_win}" if rel_win else trimmed


HANDHELD_PROBLEM = "The handheld reported a problem: "
_DRIVE_FULL = re.compile(r"\[(Errno 28|WinError (39|112))\]")


def plain_handheld_text(text: str) -> str:
    """Turn what a script on the handheld printed when it failed into one sentence, without Python's list of code lines."""
    said = (text or "").strip()
    if "Traceback (most recent call last)" in said:
        last = next((line.strip() for line in reversed(said.splitlines()) if line.strip()), "")
        said = HANDHELD_PROBLEM + re.sub(r"^(OSError|PermissionError|FileNotFoundError|RuntimeError|ValueError): ", "", last)
    if _DRIVE_FULL.search(said):
        said = f"The drive is full. Free up some space, then try again. ({said})"
    return said


LOOK_THEN_RETRY = "Check that it is awake and connected, then try again."


def lost_connection(res: Any, after: str = LOOK_THEN_RETRY) -> str:
    """Say what a missing answer means for the person, or return "" if the handheld did answer.

    ``after`` tells what may have happened on the handheld already, and where to look. SSH itself ends with 255.
    """
    if res.returncode != 255:
        return ""
    with contextlib.suppress(json.JSONDecodeError):
        answer = json.loads(res.stdout or "")
        if isinstance(answer, dict) and (answer.get("error") or answer.get("ok") is False):
            return ""
    said = str(res.stderr or "").lower()
    if "permission denied" in said or "host key" in said or "identification has changed" in said:
        return ""  # it answered, and its own words say more
    if "connect to host" in said or "could not resolve" in said:
        return "The handheld could not be reached, so nothing was changed. " + LOOK_THEN_RETRY
    return "The handheld stopped answering before it was done. " + after


def plain_error(exc: BaseException) -> str:
    """Say what went wrong in words for a person. Python's own text for a broken connection helps nobody."""
    import http.client
    import subprocess
    import urllib.error

    if isinstance(exc, urllib.error.HTTPError):
        return f"The website answered with an error ({exc.code}). Try again later."
    if isinstance(exc, (urllib.error.URLError, http.client.HTTPException)):
        return "The connection to the website was lost. Check the internet connection, then try again."
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"There was no answer within {int(exc.timeout)} seconds. Try again."
    return str(exc) or exc.__class__.__name__


def parse_remote_json_result(
    res: Any,
    error_default: str,
    *,
    require_ok: bool = False,
    if_lost: str = LOOK_THEN_RETRY,
) -> dict[str, Any]:
    """Parse a JSON object from a transport CommandResult or raise SafetyViolationError."""
    lost = lost_connection(res, if_lost)
    if lost:
        raise SafetyViolationError(lost)
    raw_out = (res.stdout or "").strip()
    if not res.ok:
        err = ((res.stderr or "") or raw_out or error_default).strip()
        if raw_out:
            with contextlib.suppress(json.JSONDecodeError):
                eobj = json.loads(raw_out)
                if isinstance(eobj, dict) and eobj.get("error"):
                    err = str(eobj["error"])
        raise SafetyViolationError(plain_handheld_text(err))
    if not raw_out:
        raise SafetyViolationError(((res.stderr or "") or error_default).strip())
    try:
        parsed = json.loads(raw_out)
    except json.JSONDecodeError as exc:
        raise SafetyViolationError(error_default) from exc
    if not isinstance(parsed, dict):
        raise SafetyViolationError(error_default)
    if require_ok and not parsed.get("ok"):
        raise SafetyViolationError(plain_handheld_text(str(parsed.get("error") or error_default)))
    return parsed


def assert_remote_answer(res: Any, action: str, recovery_hint: str) -> None:
    """Explain a dropped or timed-out call: the script may have finished, stopped partway, or still be running."""
    stderr = str(res.stderr or "").strip()
    if (res.stdout or "").strip() or "Traceback (most recent call last)" in stderr or HANDHELD_PROBLEM in stderr:
        return
    if lost_connection(res).startswith("The handheld could not be reached"):
        raise SafetyViolationError(lost_connection(res))
    raise SafetyViolationError(
        f"The handheld did not confirm the {action}: {(stderr or 'no answer')[:300]} "
        f"It may have finished, stopped partway, or still be running. {recovery_hint}"
    )


def lookup_own_addresses(*, timeout: float = 2.0) -> list[str]:
    """Return addresses this computer's own name resolves to, or an empty list if that takes too long.

    The system lookup has no timeout of its own and can stall for half a minute on some networks.
    """
    import queue
    import socket
    import threading

    answers: queue.SimpleQueue[list[str]] = queue.SimpleQueue()

    def _lookup() -> None:
        try:
            answers.put([str(entry[4][0]) for entry in socket.getaddrinfo(socket.gethostname(), None)])
        except OSError:
            answers.put([])

    threading.Thread(target=_lookup, name="own-address-lookup", daemon=True).start()
    try:
        return answers.get(timeout=timeout)
    except queue.Empty:
        return []


def bind_exclusive_http_server(server: Any) -> None:
    """Bind an HTTPServer socket, with SO_EXCLUSIVEADDRUSE on Windows.

    ``HTTPServer.server_bind`` also asks DNS for the host's full name, which nothing here uses and which can
    delay startup for many seconds, so only the underlying TCP bind is run.
    """
    import socketserver

    if os.name == "nt":
        import socket

        excl_opt = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if excl_opt is not None:
            with contextlib.suppress(OSError):
                server.socket.setsockopt(socket.SOL_SOCKET, excl_opt, 1)
    socketserver.TCPServer.server_bind(server)
    server.server_name, server.server_port = str(server.server_address[0]), int(server.server_address[1])


def send_http_json_response(
    handler: Any,
    status: int,
    payload: Any,
    *,
    extra_headers: dict[str, str] | None = None,
    close_connection: bool = False,
) -> None:
    """Serialize payload as UTF-8 JSON and send standard security-hardened HTTP response headers."""
    raw = json.dumps(payload).encode("utf-8")
    if close_connection:
        handler.close_connection = True
    handler.send_response(int(status))
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(raw)))
    if close_connection:
        handler.send_header("Connection", "close")
    for hk, hv in (extra_headers or {}).items():
        handler.send_header(hk, hv)
    sec_fn = getattr(handler, "_send_security_headers", None)
    if callable(sec_fn):
        sec_fn()
    else:
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
        handler.wfile.write(raw)
        handler.wfile.flush()


def record_rollback_manifest(backup_root: Path, action: str, target: str, files: list[Path]) -> Path:
    """Back up files into a timestamped folder with a JSON rollback manifest."""
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    safe_action = "".join(c if c.isalnum() or c in "-_" else "_" for c in action)
    base_name = f"{stamp}_{safe_action}"
    entry_dir = backup_root / base_name
    suffix_idx = 1
    while _win_io_path(entry_dir).exists():
        entry_dir = backup_root / f"{base_name}_{suffix_idx}"
        suffix_idx += 1
    files_dir = entry_dir / "files"
    _win_io_path(files_dir).mkdir(parents=True, exist_ok=True)

    entries = []
    for idx, src in enumerate(files):
        src_io = _win_io_path(src)
        if src_io.is_file() and not _is_link_or_reparse_point(src):
            rel = f"{idx}_{src.name}"
            if len(rel) > 200:
                digest12 = hashlib.sha256(src.name.encode("utf-8")).hexdigest()[:12]
                rel = f"{idx}_{src.name[:170]}_{digest12}"
            dst = files_dir / rel
            shutil.copy2(src_io, _win_io_path(dst))
            entries.append(
                {
                    "original_path": strip_win_long_path(str(src)),
                    "backup_file": rel,
                    "sha256": sha256_file(src),
                }
            )

    manifest = {
        "action": action,
        "target": strip_win_long_path(target),
        "created_at": local_iso_now(),
        "entries": entries,
    }
    return write_json_atomic(entry_dir / "manifest.json", manifest, mode=None)


def _looks_like_windows_path(raw_path: str) -> bool:
    cleaned = (raw_path or "").strip()
    return bool(re.match(r"^[A-Za-z]:", cleaned) or cleaned.startswith("\\\\"))


def _validate_manifest_destination_path(raw_path: str) -> None:
    cleaned = (raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise SafetyViolationError(f"Invalid restore target path: {raw_path!r}")
    if ".." in PureWindowsPath(cleaned).parts or ".." in Path(cleaned).parts:
        raise SafetyViolationError(f"Path traversal ('..') blocked in restore target: {raw_path}")
    assert_safe_windows_target(cleaned)
    for part in PureWindowsPath(cleaned).parts:
        if part.endswith(":") or part in ("\\", "/"):
            continue
        stem = part.split(".", 1)[0].strip().upper()
        if stem in WINDOWS_RESERVED_NAMES:
            raise SafetyViolationError(f"Windows reserved filename blocked in restore target: {raw_path}")


def _resolve_manifest_entry_dest(
    original_path: str,
    manifest_target: str,
    target_override: Path | None,
) -> Path:
    _validate_manifest_destination_path(original_path)
    if target_override is None:
        return Path(original_path)

    override_str = str(target_override)
    _validate_manifest_destination_path(override_str)
    override_root = Path(target_override)

    orig_p = Path(original_path)
    rel_sub: Path | None = None
    if manifest_target.strip():
        _validate_manifest_destination_path(manifest_target)
        try:
            rel_sub = orig_p.relative_to(Path(manifest_target))
        except ValueError:
            try:
                win_rel = PureWindowsPath(original_path).relative_to(PureWindowsPath(manifest_target))
                rel_sub = Path(*win_rel.parts) if win_rel.parts else Path()
            except ValueError:
                rel_sub = None

    if rel_sub is not None and str(rel_sub) not in ("", "."):
        for seg in rel_sub.parts:
            validate_single_folder_name(seg, "restored path segment")
        dest_p = override_root / rel_sub
    elif rel_sub is not None and str(rel_sub) in ("", "."):
        dest_p = (override_root / orig_p.name) if _win_io_path(override_root).is_dir() else override_root
    else:
        leaf = PureWindowsPath(original_path).name or orig_p.name
        validate_single_folder_name(leaf, "restored filename")
        dest_p = override_root / leaf

    resolved_root = _resolve_clean_path(override_root)
    resolved_dest = _resolve_clean_path(dest_p)
    if resolved_dest != resolved_root and resolved_root not in resolved_dest.parents:
        raise SafetyViolationError(f"Restored entry escaped target_override: {original_path}")
    return dest_p


def _is_link_or_reparse_point(path: Path | str) -> bool:
    p_str = str(path)
    if not p_str:
        return False
    ext_str = (
        win_long_path(p_str)
        if (os.name == "nt" or os.environ.get("ALLY_FORCE_WIN_LP") == "1")
        else p_str
    )
    try:
        if os.path.islink(ext_str):
            return True
        st = os.lstat(ext_str)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def _assert_no_reparse_ancestors(dest_p: Path, stop_root: Path | None = None) -> None:
    stop_str = str(stop_root).rstrip("/\\") if stop_root is not None else ""
    for anc in (dest_p, *dest_p.parents):
        anc_str = str(anc).rstrip("/\\")
        if not anc_str or anc_str in (".", "/", "\\"):
            continue
        if os.name != "nt" and anc_str in ("/var", "/tmp", "/etc"):
            # macOS aliases /var -> private/var and /tmp -> private/tmp at OS root
            break
        if _is_link_or_reparse_point(anc):
            raise SafetyViolationError(f"{anc} is a link to another folder, so nothing was restored there.")
        if stop_str and anc_str == stop_str:
            break


def restore_rollback_manifest(
    manifest_path: Path,
    *,
    target_override: Path | None = None,
) -> dict:
    """Validate backup SHA-256 digests and atomically restore files from a rollback manifest."""
    mpath = Path(strip_win_long_path(str(manifest_path)))
    if _win_io_path(mpath).is_dir() and not _is_link_or_reparse_point(mpath):
        mpath = mpath / "manifest.json"
    if not _win_io_path(mpath).is_file() or _is_link_or_reparse_point(mpath):
        raise SafetyViolationError(f"Rollback manifest does not exist: {manifest_path}")

    try:
        manifest = json.loads(_win_io_path(mpath).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SafetyViolationError(f"Could not parse rollback manifest {mpath}: {exc}") from exc

    if not isinstance(manifest, dict) or not isinstance(manifest.get("entries"), list):
        raise SafetyViolationError(f"Malformed rollback manifest structure: {mpath}")

    manifest_target = str(manifest.get("target") or "").strip()
    if manifest_target:
        _validate_manifest_destination_path(manifest_target)

    files_dir = _resolve_clean_path(mpath.parent / "files")
    entries = manifest["entries"]
    if not entries:
        return {
            "ok": True,
            "action": str(manifest.get("action") or ""),
            "restored_count": 0,
            "restored_files": [],
        }

    if not _win_io_path(files_dir).is_dir() or _is_link_or_reparse_point(files_dir):
        raise SafetyViolationError(f"Rollback files directory is missing: {files_dir}")

    validated_plan: list[tuple[Path, Path, str]] = []
    seen_dests: set[Path] = set()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise SafetyViolationError(f"Invalid manifest entry at index {idx}.")
        orig_raw = str(entry.get("original_path") or "").strip()
        backup_rel = str(entry.get("backup_file") or "").strip()
        expected_sha = str(entry.get("sha256") or "").strip().lower()

        if not orig_raw or not backup_rel or not _SHA256_HEX_RE.fullmatch(expected_sha):
            raise SafetyViolationError(f"Incomplete or invalid manifest entry at index {idx}.")

        validate_single_folder_name(backup_rel, "backup filename")
        backup_src = _resolve_clean_path(files_dir / backup_rel)
        if (
            backup_src.parent != files_dir
            or not _win_io_path(backup_src).is_file()
            or _is_link_or_reparse_point(backup_src)
        ):
            raise SafetyViolationError(f"A file is missing from this backup ({backup_rel}), so the restore was stopped.")

        actual_sha = sha256_file(backup_src).lower()
        if actual_sha != expected_sha:
            raise SafetyViolationError(f"A file in this backup is damaged ({backup_rel}), so the restore was stopped.")

        stop_anc = (
            Path(target_override)
            if target_override is not None
            else (Path(manifest_target) if manifest_target else None)
        )
        dest_p = _resolve_manifest_entry_dest(orig_raw, manifest_target, target_override)
        if stop_anc is not None:
            _assert_no_reparse_ancestors(stop_anc, stop_root=stop_anc)
        _assert_no_reparse_ancestors(dest_p, stop_root=stop_anc)
        if _is_link_or_reparse_point(dest_p) or (
            _win_io_path(dest_p).exists() and _win_io_path(dest_p).is_dir()
        ):
            raise SafetyViolationError(f"{dest_p} is a folder or a link, so the backup can't replace it.")
        resolved_dest = _resolve_clean_path(dest_p)
        if os.name == "nt" or not _looks_like_windows_path(str(dest_p)):
            _validate_manifest_destination_path(str(resolved_dest))
        if manifest_target and target_override is None:
            mt_path = Path(manifest_target)
            _assert_no_reparse_ancestors(mt_path, stop_root=mt_path)
            if os.name == "nt" or not _looks_like_windows_path(manifest_target):
                resolved_mt = _resolve_clean_path(mt_path)
                if resolved_dest != resolved_mt and resolved_mt not in resolved_dest.parents:
                    raise SafetyViolationError(
                        f"Restored entry escaped manifest target root: {dest_p}"
                    )
        if resolved_dest in seen_dests:
            raise SafetyViolationError(f"Duplicate restore destination in manifest: {dest_p}")
        seen_dests.add(resolved_dest)
        validated_plan.append((backup_src, dest_p, expected_sha))

    stop_stage_anc = (
        Path(target_override)
        if target_override is not None
        else (Path(manifest_target) if manifest_target else None)
    )

    def _rollback_temp_sibling(dest_p: Path, kind: str, idx: int) -> Path:
        suffix = f".{kind}.{pid}.{idx}.tmp"
        leaf = dest_p.name
        if len(leaf) > 200 or (len(leaf) + len(suffix) + 1) > 240:
            digest12 = hashlib.sha256(leaf.encode("utf-8")).hexdigest()[:12]
            keep = max(16, 180 - len(suffix))
            short_leaf = f"{leaf[:keep]}_{digest12}"
            return dest_p.with_name(f".{short_leaf}{suffix}")
        return dest_p.with_name(f".{leaf}{suffix}")

    pid = os.getpid()
    staged_pairs: list[tuple[Path, Path]] = []
    prior_snapshots: list[tuple[Path, bytes | None, int | None]] = []
    try:
        for stage_idx, (backup_src, dest_p, expected_sha) in enumerate(validated_plan):
            _assert_no_reparse_ancestors(dest_p, stop_root=stop_stage_anc)
            _win_io_path(dest_p.parent).mkdir(parents=True, exist_ok=True)
            _assert_no_reparse_ancestors(dest_p, stop_root=stop_stage_anc)
            tmp_dest = _rollback_temp_sibling(dest_p, "ally_restore", stage_idx)
            shutil.copy2(_win_io_path(backup_src), _win_io_path(tmp_dest))
            if sha256_file(_win_io_path(tmp_dest)).lower() != expected_sha:
                raise SafetyViolationError(f"{dest_p.name} was not copied correctly, so the restore was stopped.")
            staged_pairs.append((tmp_dest, dest_p))

        for tmp_dest, dest_p in staged_pairs:
            dest_io = _win_io_path(dest_p)
            tmp_io = _win_io_path(tmp_dest)
            prev_bytes = dest_io.read_bytes() if dest_io.is_file() else None
            prev_mode = dest_io.stat().st_mode if prev_bytes is not None else None
            prior_snapshots.append((dest_p, prev_bytes, prev_mode))
            if prev_bytes is not None:
                with contextlib.suppress(OSError):
                    os.chmod(dest_io, stat.S_IWRITE | stat.S_IRUSR)
            os.replace(tmp_io, dest_io)
    except BaseException:
        for tmp_dest, _ in staged_pairs:
            tmp_io = _win_io_path(tmp_dest)
            with contextlib.suppress(OSError):
                if tmp_io.exists():
                    os.chmod(tmp_io, stat.S_IWRITE | stat.S_IRUSR)
            tmp_io.unlink(missing_ok=True)
        for rb_idx, (dest_p, prev_bytes, prev_mode) in enumerate(reversed(prior_snapshots)):
            try:
                dest_io = _win_io_path(dest_p)
                if dest_io.exists():
                    with contextlib.suppress(OSError):
                        os.chmod(dest_io, stat.S_IWRITE | stat.S_IRUSR)
                if prev_bytes is None:
                    dest_io.unlink(missing_ok=True)
                else:
                    rb_tmp = _rollback_temp_sibling(dest_p, "ally_rb", rb_idx)
                    rb_io = _win_io_path(rb_tmp)
                    try:
                        rb_io.write_bytes(prev_bytes)
                        os.replace(rb_io, dest_io)
                        if prev_mode is not None:
                            with contextlib.suppress(OSError):
                                os.chmod(dest_io, prev_mode)
                    finally:
                        rb_io.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return {
        "ok": True,
        "action": str(manifest.get("action") or ""),
        "restored_count": len(validated_plan),
        "restored_files": [str(dest_p) for _, dest_p, _ in validated_plan],
    }
