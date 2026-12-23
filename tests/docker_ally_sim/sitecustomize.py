"""Windows filesystem, NTFS junction/reparse, virtual winreg, and Win32 ctypes shim for remote SSH Python payloads."""

from __future__ import annotations

import builtins
import concurrent.futures  # noqa: F401
import ctypes
import datetime  # noqa: F401
import errno
import glob
import hashlib  # noqa: F401
import io
import json
import ntpath
import os
import pathlib
import platform  # noqa: F401
import posixpath
import re
import shutil
import socket  # noqa: F401
import stat as _stat_mod
import subprocess
import sys
import tempfile  # noqa: F401
import threading  # noqa: F401
import types
import xml.etree.ElementTree  # noqa: F401
import zipfile  # noqa: F401
from ctypes import wintypes  # noqa: F401

# Windows 11 25H2 GetVolumeInformationW bitmasks measured on ROG Ally X:
# NTFS (0x03E72EFF) includes FILE_PERSISTENT_ACLS (0x8) | FILE_SUPPORTS_REPARSE_POINTS (0x80);
# exFAT (0x00020206) lacks both bits.
_WIN11_NTFS_VOLUME_FLAGS = 0x03E72EFF
_WIN11_EXFAT_VOLUME_FLAGS = 0x00020206

_FILE_ATTRIBUTE_DIRECTORY = 0x0010
_FILE_ATTRIBUTE_ARCHIVE = 0x0020
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
_IO_REPARSE_TAG_SYMLINK = 0xA000000C
_ERROR_UNTRUSTED_MOUNT_POINT = 448


def _install_windows_shim() -> None:
    if os.environ.get("ALLY_SIM_NATIVE_PY") == "1":
        return
    argv0 = sys.argv[0] if sys.argv else ""
    if argv0.startswith(("/usr/local/lib/ally_sim/", "/usr/local/bin/")):
        # Note: /usr/local/bin/python is a symlink to /usr/bin/python3, while CLI shims
        # set ALLY_SIM_NATIVE_PY=1 and start with /usr/local/bin/<tool>.
        base_prog = posixpath.basename(argv0).lower()
        if base_prog not in ("python", "python.exe", "python3", ""):
            return
    if not os.path.isfile(os.environ.get("ALLY_SIM_STATE", "/sim_state/state.json")):
        return

    # Capture unpatched POSIX primitives before installing Windows wrappers
    _orig_open = builtins.open
    _orig_io_open = io.open
    _orig_os_open = os.open
    _orig_stat = os.stat
    _orig_lstat = os.lstat
    _orig_access = os.access
    _orig_chmod = os.chmod
    _orig_utime = os.utime
    _orig_listdir = os.listdir
    _orig_scandir = os.scandir
    _orig_mkdir = os.mkdir
    _orig_makedirs = os.makedirs
    _orig_remove = os.remove
    _orig_unlink = os.unlink
    _orig_rmdir = os.rmdir
    _orig_rename = os.rename
    _orig_replace = os.replace
    _orig_symlink = os.symlink
    _orig_readlink = os.readlink
    _orig_walk = os.walk

    _orig_exists = posixpath.exists
    _orig_lexists = posixpath.lexists
    _orig_isfile = posixpath.isfile
    _orig_isdir = posixpath.isdir
    _orig_islink = posixpath.islink
    _orig_getsize = posixpath.getsize
    _orig_getmtime = posixpath.getmtime
    _orig_getatime = posixpath.getatime
    _orig_getctime = posixpath.getctime
    _orig_samefile = posixpath.samefile
    _orig_realpath = posixpath.realpath
    _orig_join = posixpath.join
    _orig_normpath = posixpath.normpath
    _orig_normcase = posixpath.normcase
    _orig_abspath = posixpath.abspath
    _orig_dirname = posixpath.dirname
    _orig_basename = posixpath.basename
    _orig_split = posixpath.split
    _orig_splitext = posixpath.splitext
    _orig_splitdrive = posixpath.splitdrive
    _orig_isabs = posixpath.isabs
    _orig_relpath = posixpath.relpath
    _orig_commonpath = posixpath.commonpath
    _orig_expandvars = posixpath.expandvars

    _orig_glob = glob.glob
    _orig_iglob = glob.iglob
    _orig_copy = shutil.copy
    _orig_copy2 = shutil.copy2
    _orig_copyfile = shutil.copyfile
    _orig_copytree = shutil.copytree
    _orig_rmtree = shutil.rmtree
    _orig_move = shutil.move
    _orig_disk_usage = shutil.disk_usage

    # Ensure pathlib.Path continues to instantiate PosixPath even after os.name = "nt"
    _OrigPosixPath = pathlib.PosixPath

    def _patched_path_new(cls, *args, **kwargs):
        if cls is pathlib.Path:
            cls = _OrigPosixPath
        return _OrigPosixPath.__new__(cls, *args, **kwargs)

    pathlib.Path.__new__ = staticmethod(_patched_path_new)  # type: ignore[method-assign]

    state_file = os.environ.get("ALLY_SIM_STATE", "/sim_state/state.json")
    drives_root = os.environ.get("ALLY_SIM_DRIVES", "/sim_drives").rstrip("/")
    win_drive_re = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")

    def _read_state() -> dict:
        try:
            with _orig_open(state_file, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    init_state = _read_state()
    uname = str(init_state.get("username") or os.environ.get("USERNAME") or "player")
    uprof = f"C:\\Users\\{uname}"
    os.environ["USERNAME"] = uname
    os.environ["USERPROFILE"] = uprof
    os.environ["APPDATA"] = f"{uprof}\\AppData\\Roaming"
    os.environ["LOCALAPPDATA"] = f"{uprof}\\AppData\\Local"
    os.environ["ProgramData"] = r"C:\ProgramData"
    os.environ["ProgramFiles"] = r"C:\Program Files"
    os.environ["ProgramFiles(x86)"] = r"C:\Program Files (x86)"
    os.environ["SystemRoot"] = r"C:\Windows"
    os.environ["windir"] = r"C:\Windows"
    os.environ["HOMEDRIVE"] = "C:"
    os.environ["HOMEPATH"] = f"\\Users\\{uname}"
    os.environ["COMPUTERNAME"] = str(init_state.get("hostname") or "ROG-ALLY-SIM")
    os.environ["OS"] = "Windows_NT"
    # Linux os.pathsep is ':' and Linux /usr/local/bin is case-sensitive (.exe lowercase)
    os.environ["PATHEXT"] = ".exe:.EXE:.bat:.BAT:.cmd:.CMD:.com:.COM"

    def _strip_win_ext(s: str) -> str:
        up8 = s[:8].upper()
        if up8 in ("\\\\?\\UNC\\", "//?/UNC/"):
            return "\\\\" + s[8:].lstrip("\\/")
        if s.startswith(("\\\\?\\", "//?/")):
            return s[4:]
        return s

    def _is_win_path(p: object) -> bool:
        if not isinstance(p, str):
            return False
        s = _strip_win_ext(p)
        return bool(win_drive_re.match(s)) or ("\\" in s and not s.startswith("/"))

    def _to_posix(p: object, *, require_drive: bool = False) -> object:
        if not isinstance(p, str):
            return p
        s_in = _strip_win_ext(p)
        m = win_drive_re.match(s_in)
        if not m:
            if "\\" in s_in and not s_in.startswith("/"):
                return s_in.replace("\\", "/")
            return s_in
        letter = m.group(1).upper()
        rest = (m.group(2) or "").replace("\\", "/")
        drive_dir = f"{drives_root}/{letter}"
        if not _orig_isdir(drive_dir):
            if require_drive:
                raise FileNotFoundError(errno.ENOENT, "The system cannot find the drive specified", p)
            return f"/sim_unmounted/{letter}/{rest}" if rest else f"/sim_unmounted/{letter}"

        segs = [s for s in rest.split("/") if s and s != "."]
        resolved: list[str] = []
        cur = drive_dir
        still_exists = True
        for seg in segs:
            if seg == "..":
                if resolved:
                    resolved.pop()
                    cur = _orig_dirname(cur)
                continue
            if any(wc in seg for wc in ("*", "?", "[")):
                still_exists = False
                resolved.append(seg)
                cur = f"{cur}/{seg}"
                continue
            if still_exists:
                cand = f"{cur}/{seg}"
                if _orig_lexists(cand):
                    resolved.append(seg)
                    cur = cand
                else:
                    matched = None
                    if _orig_isdir(cur):
                        low = seg.lower()
                        try:
                            for ent in _orig_listdir(cur):
                                if ent.lower() == low:
                                    matched = ent
                                    break
                        except OSError:
                            matched = None
                    if matched is not None:
                        resolved.append(matched)
                        cur = f"{cur}/{matched}"
                    else:
                        still_exists = False
                        resolved.append(seg)
                        cur = f"{cur}/{seg}"
            else:
                resolved.append(seg)
                cur = f"{cur}/{seg}"
        return f"{drive_dir}/" + "/".join(resolved) if resolved else drive_dir

    def _from_posix_to_win(px: str) -> str:
        norm = _orig_normpath(px)
        pref = drives_root + "/"
        if not norm.startswith(pref):
            return px
        rel = norm[len(pref) :]
        parts = [s for s in rel.split("/") if s]
        if not parts or len(parts[0]) != 1 or not parts[0].isalpha():
            return px
        letter = parts[0].upper()
        if len(parts) == 1:
            return f"{letter}:\\"
        tail = "\\".join(parts[1:])
        return f"{letter}:\\{tail}"

    def _canonical_win_key(p: object) -> str:
        if not isinstance(p, str):
            return ""
        p_clean = _strip_win_ext(p)
        if _is_win_path(p_clean):
            w = ntpath.normpath(p_clean)
        elif p_clean.startswith(drives_root + "/"):
            w = _from_posix_to_win(p_clean)
        else:
            return ""
        if len(w) == 3 and w[1:] == ":\\":
            return w[:2].lower()
        return w.rstrip("\\/").lower()

    def _lookup_junction_exact(p: object, st: dict | None = None) -> str | None:
        key = _canonical_win_key(p)
        if not key:
            return None
        jmap = ((st if st is not None else _read_state()).get("junctions")) or {}
        for jk, jv in jmap.items():
            if jk.lower() == key:
                return str(jv)
        return None

    def _check_untrusted_junction_follow(p: object) -> None:
        key = _canonical_win_key(p)
        if not key:
            return
        st = _read_state()
        if not bool(st.get("is_admin", True)):
            return
        jmap = st.get("junctions") or {}
        vols = st.get("volumes") or {}
        for jk, jv in jmap.items():
            jlow = jk.lower()
            if key == jlow or key.startswith(jlow + "\\"):
                src_drv = jlow[:1].upper()
                dst_str = str(jv)
                dst_drv = dst_str[:1].upper() if len(dst_str) >= 2 and dst_str[1] == ":" else ""
                src_fs = str((vols.get(src_drv) or {}).get("fs") or "").upper()
                dst_fs = str((vols.get(dst_drv) or {}).get("fs") or "").upper()
                # Elevated Windows 11 25H2 blocks following NTFS reparse points into non-ACL exFAT volumes (winerror=448)
                if src_fs == "NTFS" and dst_fs == "EXFAT":
                    err = OSError(errno.EINVAL, "The file cannot be accessed by the system", p)
                    err.winerror = _ERROR_UNTRUSTED_MOUNT_POINT  # type: ignore[attr-defined]
                    raise err

    class _WinStatResult:
        __slots__ = ("_raw", "st_file_attributes", "st_reparse_tag")

        def __init__(self, raw_st: os.stat_result, file_attrs: int, reparse_tag: int) -> None:
            self._raw = raw_st
            self.st_file_attributes = file_attrs
            self.st_reparse_tag = reparse_tag

        def __getattr__(self, name: str):
            return getattr(self._raw, name)

        def __getitem__(self, idx):
            return self._raw[idx]

        def __len__(self) -> int:
            return len(self._raw)

        def __iter__(self):
            return iter(self._raw)

        def __repr__(self) -> str:
            return repr(self._raw)

    def _decorate_stat(raw_st: os.stat_result, orig_path: object, *, followed: bool) -> _WinStatResult:
        if not followed:
            j_target = _lookup_junction_exact(orig_path)
            if j_target is not None:
                return _WinStatResult(
                    raw_st,
                    _FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_DIRECTORY,
                    _IO_REPARSE_TAG_MOUNT_POINT,
                )
            if _stat_mod.S_ISLNK(raw_st.st_mode):
                return _WinStatResult(
                    raw_st,
                    _FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_ARCHIVE,
                    _IO_REPARSE_TAG_SYMLINK,
                )
        if _stat_mod.S_ISDIR(raw_st.st_mode):
            return _WinStatResult(raw_st, _FILE_ATTRIBUTE_DIRECTORY, 0)
        return _WinStatResult(raw_st, _FILE_ATTRIBUTE_ARCHIVE, 0)

    # Hybrid os.path functions supporting both Windows paths and container Linux stdlib paths
    def _hyb_join(a, *p):
        if _is_win_path(a) or any(_is_win_path(x) for x in p):
            return ntpath.join(a, *p)
        return _orig_join(a, *p)

    def _hyb_normpath(p):
        return ntpath.normpath(p) if _is_win_path(p) else _orig_normpath(p)

    def _hyb_normcase(p):
        return ntpath.normcase(p) if _is_win_path(p) else _orig_normcase(p)

    def _hyb_abspath(p):
        if _is_win_path(p):
            norm = ntpath.normpath(p)
            if len(norm) == 2 and norm[0].isalpha() and norm[1] == ":":
                return norm[0].upper() + ":\\"
            return norm
        return _orig_abspath(p)

    def _hyb_realpath(p, *, strict=False):
        if _is_win_path(p):
            px = _to_posix(p)
            real_px = _orig_realpath(px, strict=strict)
            return _from_posix_to_win(real_px)
        return _orig_realpath(p, strict=strict)

    def _hyb_dirname(p):
        return ntpath.dirname(p) if _is_win_path(p) else _orig_dirname(p)

    def _hyb_basename(p):
        return ntpath.basename(p) if _is_win_path(p) else _orig_basename(p)

    def _hyb_split(p):
        return ntpath.split(p) if _is_win_path(p) else _orig_split(p)

    def _hyb_splitext(p):
        return ntpath.splitext(p) if _is_win_path(p) else _orig_splitext(p)

    def _hyb_splitdrive(p):
        return ntpath.splitdrive(p) if _is_win_path(p) else _orig_splitdrive(p)

    def _hyb_isabs(p):
        return ntpath.isabs(p) if _is_win_path(p) else _orig_isabs(p)

    def _hyb_relpath(path, start=None):
        if _is_win_path(path) or (start is not None and _is_win_path(start)):
            return ntpath.relpath(path, start) if start is not None else ntpath.relpath(path)
        return _orig_relpath(path, start) if start is not None else _orig_relpath(path)

    def _hyb_commonpath(paths):
        seq = list(paths)
        if not seq:
            raise ValueError("commonpath() arg is an empty sequence")
        win_flags = [_is_win_path(x) for x in seq]
        if all(win_flags):
            return ntpath.commonpath(seq)
        if not any(win_flags):
            return _orig_commonpath(seq)
        return ""

    def _hyb_expandvars(path):
        if isinstance(path, str) and (_is_win_path(path) or "%" in path):
            return ntpath.expandvars(path)
        return _orig_expandvars(path)

    def _hyb_islink(p) -> bool:
        # On Python 3.8-3.11 on Windows, os.path.islink is False for NTFS directory junctions (IO_REPARSE_TAG_MOUNT_POINT)
        if _lookup_junction_exact(p) is not None:
            return False
        return _orig_islink(_to_posix(p))

    os.path.join = _hyb_join  # type: ignore[assignment]
    os.path.normpath = _hyb_normpath  # type: ignore[assignment]
    os.path.normcase = _hyb_normcase  # type: ignore[assignment]
    os.path.abspath = _hyb_abspath  # type: ignore[assignment]
    os.path.realpath = _hyb_realpath  # type: ignore[assignment]
    os.path.dirname = _hyb_dirname  # type: ignore[assignment]
    os.path.basename = _hyb_basename  # type: ignore[assignment]
    os.path.split = _hyb_split  # type: ignore[assignment]
    os.path.splitext = _hyb_splitext  # type: ignore[assignment]
    os.path.splitdrive = _hyb_splitdrive  # type: ignore[assignment]
    os.path.isabs = _hyb_isabs  # type: ignore[assignment]
    os.path.relpath = _hyb_relpath  # type: ignore[assignment]
    os.path.commonpath = _hyb_commonpath  # type: ignore[assignment]
    os.path.expandvars = _hyb_expandvars  # type: ignore[assignment]

    os.path.exists = lambda p: _orig_exists(_to_posix(p))  # type: ignore[assignment]
    os.path.lexists = lambda p: _orig_lexists(_to_posix(p))  # type: ignore[assignment]
    os.path.isfile = lambda p: _orig_isfile(_to_posix(p))  # type: ignore[assignment]
    os.path.isdir = lambda p: _orig_isdir(_to_posix(p))  # type: ignore[assignment]
    os.path.islink = _hyb_islink  # type: ignore[assignment]
    os.path.getsize = lambda p: _orig_getsize(_to_posix(p))  # type: ignore[assignment]
    os.path.getmtime = lambda p: _orig_getmtime(_to_posix(p))  # type: ignore[assignment]
    os.path.getatime = lambda p: _orig_getatime(_to_posix(p))  # type: ignore[assignment]
    os.path.getctime = lambda p: _orig_getctime(_to_posix(p))  # type: ignore[assignment]
    os.path.samefile = lambda f1, f2: _orig_samefile(_to_posix(f1), _to_posix(f2))  # type: ignore[assignment]

    # File I/O and OS syscall wrappers
    def _wrap_open(file, mode="r", *args, **kwargs):
        _check_untrusted_junction_follow(file)
        req = any(c in str(mode) for c in ("w", "a", "x", "+"))
        return _orig_open(_to_posix(file, require_drive=req), mode, *args, **kwargs)

    def _wrap_io_open(file, mode="r", *args, **kwargs):
        _check_untrusted_junction_follow(file)
        req = any(c in str(mode) for c in ("w", "a", "x", "+"))
        return _orig_io_open(_to_posix(file, require_drive=req), mode, *args, **kwargs)

    def _wrap_os_open(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is None:
            _check_untrusted_junction_follow(path)
            req = bool(flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR))
            return _orig_os_open(_to_posix(path, require_drive=req), flags, mode)
        return _orig_os_open(path, flags, mode, dir_fd=dir_fd)

    builtins.open = _wrap_open  # type: ignore[assignment]
    io.open = _wrap_io_open  # type: ignore[assignment]
    os.open = _wrap_os_open  # type: ignore[assignment]

    def _wrap_stat(path, *args, **kwargs):
        follow = kwargs.get("follow_symlinks", True)
        orig_p = path
        if kwargs.get("dir_fd") is None:
            if follow:
                _check_untrusted_junction_follow(orig_p)
            path = _to_posix(path)
        raw_st = _orig_stat(path, *args, **kwargs)
        return _decorate_stat(raw_st, orig_p, followed=bool(follow))

    def _wrap_lstat(path, *args, **kwargs):
        orig_p = path
        if kwargs.get("dir_fd") is None:
            path = _to_posix(path)
        raw_st = _orig_lstat(path, *args, **kwargs)
        return _decorate_stat(raw_st, orig_p, followed=False)

    def _wrap_listdir(p="."):
        _check_untrusted_junction_follow(p)
        return _orig_listdir(_to_posix(p))

    def _wrap_readlink(p, **kw):
        if kw.get("dir_fd") is None:
            j_target = _lookup_junction_exact(p)
            if j_target is not None:
                return j_target if j_target.startswith("\\\\?\\") else f"\\\\?\\{j_target}"
            p = _to_posix(p)
        return _orig_readlink(p, **kw)

    os.stat = _wrap_stat  # type: ignore[assignment]
    os.lstat = _wrap_lstat  # type: ignore[assignment]
    os.access = lambda p, mode, **kw: _orig_access(_to_posix(p) if kw.get("dir_fd") is None else p, mode, **kw)  # type: ignore[assignment]
    os.chmod = lambda p, mode, **kw: _orig_chmod(_to_posix(p) if kw.get("dir_fd") is None else p, mode, **kw)  # type: ignore[assignment]
    os.utime = lambda p, *a, **kw: _orig_utime(_to_posix(p) if kw.get("dir_fd") is None else p, *a, **kw)  # type: ignore[assignment]
    os.listdir = _wrap_listdir  # type: ignore[assignment]
    os.mkdir = lambda p, mode=0o777, **kw: _orig_mkdir(_to_posix(p, require_drive=True) if kw.get("dir_fd") is None else p, mode, **kw)  # type: ignore[assignment]
    os.makedirs = lambda name, mode=0o777, exist_ok=False: _orig_makedirs(_to_posix(name, require_drive=True), mode=mode, exist_ok=exist_ok)  # type: ignore[assignment]
    os.remove = lambda p, **kw: _orig_remove(_to_posix(p) if kw.get("dir_fd") is None else p, **kw)  # type: ignore[assignment]
    os.unlink = lambda p, **kw: _orig_unlink(_to_posix(p) if kw.get("dir_fd") is None else p, **kw)  # type: ignore[assignment]
    os.rmdir = lambda p, **kw: _orig_rmdir(_to_posix(p) if kw.get("dir_fd") is None else p, **kw)  # type: ignore[assignment]
    os.rename = lambda src, dst, **kw: _orig_rename(_to_posix(src, require_drive=True), _to_posix(dst, require_drive=True), **kw)  # type: ignore[assignment]
    os.replace = lambda src, dst, **kw: _orig_replace(_to_posix(src, require_drive=True), _to_posix(dst, require_drive=True), **kw)  # type: ignore[assignment]
    os.symlink = lambda src, dst, *a, **kw: _orig_symlink(_to_posix(src), _to_posix(dst, require_drive=True), *a, **kw)  # type: ignore[assignment]
    os.readlink = _wrap_readlink  # type: ignore[assignment]

    class _WinDirEntry:
        __slots__ = ("_raw", "name", "path")

        def __init__(self, raw_entry, win_path: str) -> None:
            self._raw = raw_entry
            self.name = raw_entry.name
            self.path = win_path

        def __fspath__(self) -> str:
            return self.path

        def inode(self) -> int:
            return self._raw.inode()

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            if not follow_symlinks and _lookup_junction_exact(self.path) is not None:
                return True
            return self._raw.is_dir(follow_symlinks=follow_symlinks)

        def is_file(self, *, follow_symlinks: bool = True) -> bool:
            return self._raw.is_file(follow_symlinks=follow_symlinks)

        def is_symlink(self) -> bool:
            if _lookup_junction_exact(self.path) is not None:
                return False
            return self._raw.is_symlink()

        def stat(self, *, follow_symlinks: bool = True):
            raw_st = self._raw.stat(follow_symlinks=follow_symlinks)
            return _decorate_stat(raw_st, self.path, followed=follow_symlinks)

    class _WinScandirIterator:
        def __init__(self, raw_cm, win_base: str) -> None:
            self._raw_cm = raw_cm
            self._win_base = win_base
            self._it = iter(raw_cm)

        def __enter__(self):
            self._raw_cm.__enter__()
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return self._raw_cm.__exit__(exc_type, exc_val, exc_tb)

        def __iter__(self):
            return self

        def __next__(self):
            ent = next(self._it)
            return _WinDirEntry(ent, ntpath.join(self._win_base, ent.name))

        def close(self) -> None:
            self._raw_cm.close()

    def _wrap_scandir(path="."):
        _check_untrusted_junction_follow(path)
        if isinstance(path, str) and _is_win_path(path):
            raw_cm = _orig_scandir(_to_posix(path))
            return _WinScandirIterator(raw_cm, path)
        return _orig_scandir(path)

    os.scandir = _wrap_scandir  # type: ignore[assignment]

    def _wrap_walk(top, topdown=True, onerror=None, followlinks=False):
        if isinstance(top, str) and _is_win_path(top):
            px_top = _to_posix(top)
            for root_px, dirs, files in _orig_walk(px_top, topdown=topdown, onerror=onerror, followlinks=followlinks):
                rel = _orig_relpath(root_px, px_top)
                if rel == ".":
                    win_root = top
                else:
                    win_rel = rel.replace("/", "\\")
                    win_root = ntpath.join(top, win_rel)
                yield win_root, dirs, files
        else:
            yield from _orig_walk(top, topdown=topdown, onerror=onerror, followlinks=followlinks)

    os.walk = _wrap_walk  # type: ignore[assignment]

    # glob & shutil wrappers
    def _wrap_glob(pathname, *args, **kwargs):
        if isinstance(pathname, str) and _is_win_path(pathname):
            matches = _orig_glob(_to_posix(pathname), *args, **kwargs)
            return [_from_posix_to_win(m) for m in matches]
        return _orig_glob(pathname, *args, **kwargs)

    def _wrap_iglob(pathname, *args, **kwargs):
        if isinstance(pathname, str) and _is_win_path(pathname):
            for m in _orig_iglob(_to_posix(pathname), *args, **kwargs):
                yield _from_posix_to_win(m)
        else:
            yield from _orig_iglob(pathname, *args, **kwargs)

    glob.glob = _wrap_glob  # type: ignore[assignment]
    glob.iglob = _wrap_iglob  # type: ignore[assignment]

    shutil.copy = lambda src, dst, **kw: _orig_copy(_to_posix(src), _to_posix(dst, require_drive=True), **kw)  # type: ignore[assignment]
    shutil.copy2 = lambda src, dst, **kw: _orig_copy2(_to_posix(src), _to_posix(dst, require_drive=True), **kw)  # type: ignore[assignment]
    shutil.copyfile = lambda src, dst, **kw: _orig_copyfile(_to_posix(src), _to_posix(dst, require_drive=True), **kw)  # type: ignore[assignment]
    shutil.copytree = lambda src, dst, *a, **kw: _orig_copytree(_to_posix(src), _to_posix(dst, require_drive=True), *a, **kw)  # type: ignore[assignment]
    shutil.rmtree = lambda path, *a, **kw: _orig_rmtree(_to_posix(path), *a, **kw)  # type: ignore[assignment]
    shutil.move = lambda src, dst, *a, **kw: _orig_move(_to_posix(src), _to_posix(dst, require_drive=True), *a, **kw)  # type: ignore[assignment]

    def _wrap_disk_usage(path):
        if isinstance(path, str):
            m = win_drive_re.match(_strip_win_ext(path))
            if m:
                letter = m.group(1).upper()
                st = _read_state()
                vol = (st.get("volumes") or {}).get(letter)
                if isinstance(vol, dict):
                    tot = int(vol.get("total_bytes") or 0)
                    free = int(vol.get("free_bytes") or 0)
                    return shutil._ntuple_diskusage(tot, max(0, tot - free), free)  # type: ignore[attr-defined]
        return _orig_disk_usage(_to_posix(path))

    shutil.disk_usage = _wrap_disk_usage  # type: ignore[assignment]

    # Virtual winreg module backed by /sim_state/state.json
    winreg_mod = types.ModuleType("winreg")
    winreg_mod.HKEY_CLASSES_ROOT = 0x80000000  # type: ignore[attr-defined]
    winreg_mod.HKEY_CURRENT_USER = 0x80000001  # type: ignore[attr-defined]
    winreg_mod.HKEY_LOCAL_MACHINE = 0x80000002  # type: ignore[attr-defined]
    winreg_mod.HKEY_USERS = 0x80000003  # type: ignore[attr-defined]
    winreg_mod.KEY_QUERY_VALUE = 0x0001  # type: ignore[attr-defined]
    winreg_mod.KEY_SET_VALUE = 0x0002  # type: ignore[attr-defined]
    winreg_mod.KEY_READ = 0x20019  # type: ignore[attr-defined]
    winreg_mod.KEY_WRITE = 0x20006  # type: ignore[attr-defined]
    winreg_mod.KEY_ALL_ACCESS = 0xF003F  # type: ignore[attr-defined]
    winreg_mod.KEY_WOW64_64KEY = 0x0100  # type: ignore[attr-defined]
    winreg_mod.KEY_WOW64_32KEY = 0x0200  # type: ignore[attr-defined]
    winreg_mod.REG_SZ = 1  # type: ignore[attr-defined]
    winreg_mod.REG_EXPAND_SZ = 2  # type: ignore[attr-defined]
    winreg_mod.REG_BINARY = 3  # type: ignore[attr-defined]
    winreg_mod.REG_DWORD = 4  # type: ignore[attr-defined]
    winreg_mod.REG_MULTI_SZ = 7  # type: ignore[attr-defined]
    winreg_mod.REG_QWORD = 11  # type: ignore[attr-defined]
    winreg_mod.error = OSError  # type: ignore[attr-defined]

    _hive_map = {
        0x80000000: "HKCR",
        0x80000001: "HKCU",
        0x80000002: "HKLM",
        0x80000003: "HKU",
    }

    def _winreg_not_found(msg: str, target: str | None = None) -> FileNotFoundError:
        exc = FileNotFoundError(errno.ENOENT, msg, target) if target is not None else FileNotFoundError(errno.ENOENT, msg)
        exc.winerror = 2  # type: ignore[attr-defined]
        return exc

    def _decode_stored_reg_value(raw_val):
        if isinstance(raw_val, dict) and "__regtype__" in raw_val:
            rt = int(raw_val["__regtype__"])
            if rt == winreg_mod.REG_BINARY:
                return bytes.fromhex(str(raw_val.get("hex") or "")), winreg_mod.REG_BINARY
            return raw_val.get("val"), rt
        if isinstance(raw_val, int) and not isinstance(raw_val, bool):
            return raw_val, winreg_mod.REG_DWORD
        if isinstance(raw_val, list):
            return raw_val, winreg_mod.REG_MULTI_SZ
        return raw_val, winreg_mod.REG_SZ

    class _SimRegKey:
        def __init__(self, hive_name: str, parts: list[str]) -> None:
            self.hive_name = hive_name
            self.parts = parts

        def Close(self) -> None:
            return None

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return False

    def _resolve_reg_node(hive_name: str, parts: list[str]) -> dict | None:
        st = _read_state()
        node = (st.get("registry") or {}).get(hive_name)
        if not isinstance(node, dict):
            return None
        cur = node
        for seg in parts:
            subs = cur.get("__subkeys__")
            if not isinstance(subs, dict):
                return None
            low = seg.lower()
            found_k = None
            for k in subs:
                if k.lower() == low:
                    found_k = k
                    break
            if found_k is None:
                return None
            cur = subs[found_k]
        return cur

    def _winreg_open_key(key, sub_key: str = "", reserved: int = 0, access: int = 0x20019) -> _SimRegKey:
        if isinstance(key, _SimRegKey):
            hive_name = key.hive_name
            base_parts = list(key.parts)
        elif isinstance(key, int) and key in _hive_map:
            hive_name = _hive_map[key]
            base_parts = []
        else:
            raise _winreg_not_found("Invalid registry hive handle", str(key))

        extra = [s for s in (sub_key or "").replace("/", "\\").split("\\") if s]
        full_parts = base_parts + extra
        if _resolve_reg_node(hive_name, full_parts) is None:
            raise _winreg_not_found("The system cannot find the file specified", sub_key)
        return _SimRegKey(hive_name, full_parts)

    def _winreg_query_value_ex(key: _SimRegKey, value_name: str):
        node = _resolve_reg_node(key.hive_name, key.parts)
        if node is None:
            raise _winreg_not_found("The system cannot find the file specified")
        vals = node.get("__values__") or {}
        low = (value_name or "").lower()
        for k, val in vals.items():
            if k.lower() == low:
                return _decode_stored_reg_value(val)
        raise _winreg_not_found("The system cannot find the file specified", value_name)

    def _winreg_enum_key(key: _SimRegKey, index: int) -> str:
        node = _resolve_reg_node(key.hive_name, key.parts)
        if node is None:
            err = OSError(errno.EINVAL, "No more data is available")
            err.winerror = 259  # type: ignore[attr-defined]
            raise err
        subs = list((node.get("__subkeys__") or {}).keys())
        if index < 0 or index >= len(subs):
            err = OSError(errno.EINVAL, "No more data is available")
            err.winerror = 259  # type: ignore[attr-defined]
            raise err
        return subs[index]

    def _winreg_enum_value(key: _SimRegKey, index: int):
        node = _resolve_reg_node(key.hive_name, key.parts)
        if node is None:
            err = OSError(errno.EINVAL, "No more data is available")
            err.winerror = 259  # type: ignore[attr-defined]
            raise err
        items = list((node.get("__values__") or {}).items())
        if index < 0 or index >= len(items):
            err = OSError(errno.EINVAL, "No more data is available")
            err.winerror = 259  # type: ignore[attr-defined]
            raise err
        k, raw_val = items[index]
        decoded, rtype = _decode_stored_reg_value(raw_val)
        return k, decoded, rtype

    def _winreg_query_info_key(key: _SimRegKey):
        node = _resolve_reg_node(key.hive_name, key.parts) or {}
        return (len(node.get("__subkeys__") or {}), len(node.get("__values__") or {}), 0)

    winreg_mod.HKEYType = _SimRegKey  # type: ignore[attr-defined]
    winreg_mod.OpenKey = _winreg_open_key  # type: ignore[attr-defined]
    winreg_mod.OpenKeyEx = _winreg_open_key  # type: ignore[attr-defined]
    winreg_mod.QueryValueEx = _winreg_query_value_ex  # type: ignore[attr-defined]
    winreg_mod.EnumKey = _winreg_enum_key  # type: ignore[attr-defined]
    winreg_mod.EnumValue = _winreg_enum_value  # type: ignore[attr-defined]
    winreg_mod.QueryInfoKey = _winreg_query_info_key  # type: ignore[attr-defined]
    winreg_mod.CloseKey = lambda k: None  # type: ignore[attr-defined]
    sys.modules["winreg"] = winreg_mod

    # Virtual ctypes.windll (kernel32, shell32, advapi32)
    def _unwrap_wstr(arg) -> str:
        if hasattr(arg, "value"):
            return str(arg.value or "")
        return str(arg or "")

    def _unwrap_ref(ref_arg):
        return ref_arg._obj if hasattr(ref_arg, "_obj") else ref_arg

    class _SimKernel32:
        def SetErrorMode(self, mode: int) -> int:
            return 0

        def GetLogicalDrives(self) -> int:
            vols = _read_state().get("volumes") or {}
            mask = 0
            for letter in vols:
                if len(letter) == 1 and letter.upper().isalpha():
                    mask |= 1 << (ord(letter.upper()) - ord("A"))
            return mask

        def GetDriveTypeW(self, root_arg) -> int:
            raw = _unwrap_wstr(root_arg).strip()
            letter = raw[0].upper() if raw else ""
            vol = (_read_state().get("volumes") or {}).get(letter)
            if not isinstance(vol, dict):
                return 1
            return int(vol.get("drive_type") or 3)

        def GetDiskFreeSpaceExW(self, root_arg, free_avail_ref, total_b_ref, total_free_ref) -> int:
            raw = _unwrap_wstr(root_arg).strip()
            letter = raw[0].upper() if raw else ""
            vol = (_read_state().get("volumes") or {}).get(letter)
            if not isinstance(vol, dict):
                return 0
            free_b = int(vol.get("free_bytes") or 0)
            tot_b = int(vol.get("total_bytes") or 0)
            _unwrap_ref(free_avail_ref).value = free_b
            _unwrap_ref(total_b_ref).value = tot_b
            _unwrap_ref(total_free_ref).value = free_b
            return 1

        def GetVolumeInformationW(
            self, root_arg, vol_buf, vol_sz, serial_ref, max_comp_ref, flags_ref, fs_buf, fs_sz
        ) -> int:
            raw = _unwrap_wstr(root_arg).strip()
            letter = raw[0].upper() if raw else ""
            vol = (_read_state().get("volumes") or {}).get(letter)
            if not isinstance(vol, dict):
                return 0
            fs_str = str(vol.get("fs") or "NTFS")
            vol_buf.value = str(vol.get("label") or "")
            fs_buf.value = fs_str
            _unwrap_ref(serial_ref).value = 0x414C4C59
            _unwrap_ref(max_comp_ref).value = 255
            _unwrap_ref(flags_ref).value = (
                _WIN11_NTFS_VOLUME_FLAGS if fs_str.upper() == "NTFS" else _WIN11_EXFAT_VOLUME_FLAGS
            )
            return 1

        def GlobalMemoryStatusEx(self, mem_ref) -> int:
            st = _read_state()
            ram_b = int(((st.get("hardware") or {}).get("total_ram_bytes")) or (24 * (1024**3)))
            mem = _unwrap_ref(mem_ref)
            mem.dwMemoryLoad = 28
            mem.ullTotalPhys = ram_b
            mem.ullAvailPhys = int(ram_b * 0.72)
            return 1

        def GetSystemPowerStatus(self, pwr_ref) -> int:
            batt = _read_state().get("battery") or {}
            on_ac = bool(batt.get("on_ac", True))
            pct = int(batt.get("percent", 94))
            pwr = _unwrap_ref(pwr_ref)
            pwr.ACLineStatus = 1 if on_ac else 0
            pwr.BatteryFlag = 8 if on_ac else 1
            pwr.BatteryLifePercent = pct
            return 1

    class _SimShell32:
        def IsUserAnAdmin(self) -> int:
            return 1 if bool(_read_state().get("is_admin", True)) else 0

    class _SimAdvapi32:
        def __init__(self) -> None:
            # Real handles are 64-bit pointers. Small ones would hide code that cuts them to 32 bits.
            self._next_handle = 0x2A8_5C3D_0000
            self._handles: dict[int, dict] = {}

        def OpenSCManagerW(self, machine, db, access) -> int:
            return 0x2A8_5C3C_FFF0

        def OpenServiceW(self, scm: int, svc_name_arg, access: int) -> int:
            target = _unwrap_wstr(svc_name_arg).strip().lower()
            svcs = _read_state().get("services") or {}
            for k, rec in svcs.items():
                if k.lower() == target and isinstance(rec, dict):
                    hid = self._next_handle
                    self._next_handle += 1
                    self._handles[hid] = rec
                    return hid
            return 0

        def QueryServiceStatus(self, svc_handle: int, status_ref) -> int:
            rec = self._handles.get(int(svc_handle))
            if not rec:
                return 0
            st_obj = _unwrap_ref(status_ref)
            is_running = str(rec.get("Status") or "").strip().lower() in ("running", "4")
            st_obj.dwCurrentState = 4 if is_running else 1
            return 1

        def CloseServiceHandle(self, handle: int) -> int:
            self._handles.pop(int(handle), None)
            return 1

    class _SimWinDLLNamespace:
        def __init__(self) -> None:
            self.kernel32 = _SimKernel32()
            self.shell32 = _SimShell32()
            self.advapi32 = _SimAdvapi32()

    ctypes.windll = _SimWinDLLNamespace()  # type: ignore[attr-defined]

    # Preserve 32-bit Win32 DWORD exit codes > 255 (e.g. sc.exe 1060, msiexec 3010) across Linux 8-bit waitpid()
    _OrigPopen = subprocess.Popen
    _wrc_counter = 0

    class _WinSimPopen(_OrigPopen):  # type: ignore[misc,valid-type]
        def __init__(self, args, *p_args, **p_kwargs):
            nonlocal _wrc_counter
            _wrc_counter += 1
            self._ally_wrc_path = f"/tmp/.ally_wrc_{os.getpid()}_{_wrc_counter}"
            base_env = p_kwargs.get("env")
            merged_env = dict(os.environ if base_env is None else base_env)
            merged_env["ALLY_SIM_WIN32_RC_FILE"] = self._ally_wrc_path
            p_kwargs["env"] = merged_env

            # Translate Windows executable / cwd paths (e.g. C:\Program Files\Ludusavi\ludusavi.exe) for Linux execve
            if isinstance(args, (list, tuple)) and args and isinstance(args[0], str) and _is_win_path(args[0]):
                mapped_exe = str(_to_posix(args[0]))
                args = [mapped_exe, *args[1:]]
            elif isinstance(args, str) and not p_kwargs.get("shell") and _is_win_path(args):
                args = str(_to_posix(args))
            if isinstance(p_kwargs.get("executable"), str) and _is_win_path(p_kwargs["executable"]):
                p_kwargs["executable"] = str(_to_posix(p_kwargs["executable"]))
            if isinstance(p_kwargs.get("cwd"), str) and _is_win_path(p_kwargs["cwd"]):
                p_kwargs["cwd"] = str(_to_posix(p_kwargs["cwd"]))

            super().__init__(args, *p_args, **p_kwargs)

        def _handle_exitstatus(self, sts, *h_args, **h_kwargs):
            super()._handle_exitstatus(sts, *h_args, **h_kwargs)
            wrc_p = getattr(self, "_ally_wrc_path", "")
            if wrc_p and _orig_isfile(wrc_p):
                try:
                    with _orig_open(wrc_p, "r", encoding="utf-8") as fh:
                        self.returncode = int(fh.read().strip())
                except (OSError, ValueError):
                    pass
                finally:
                    try:
                        _orig_unlink(wrc_p)
                    except OSError:
                        pass

    subprocess.Popen = _WinSimPopen  # type: ignore[misc]

    # Mark os.name = "nt" and sys.platform = "win32" after stdlib C/POSIX modules are initialized
    os.name = "nt"
    sys.platform = "win32"


_install_windows_shim()
