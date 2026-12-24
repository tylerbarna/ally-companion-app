"""Key-only SSH transport supporting native Windows OpenSSH, macOS, Linux, and WSL."""

from __future__ import annotations

import base64
import contextlib
import errno
import getpass
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..safety import (
    LOOK_THEN_RETRY,
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SafetyViolationError,
    encode_powershell_command,
    lost_connection,
    plain_handheld_text,
    sanitize_ssh_field,
    sha256_file,
    strip_powershell_clixml,
    win_long_path,
)
from .base import (
    DEFAULT_TRANSFER_CHUNK_SIZE,
    NO_HANDHELD_YET,
    CommandResult,
    notify_transfer_progress,
    validate_download_paths,
    validate_upload_destination,
)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_ORIG_SUBPROCESS_RUN = subprocess.run
_ORIG_SUBPROCESS_POPEN = subprocess.Popen
_PYTHON_CACHE_LOCK = threading.Lock()
_RESOLVED_REMOTE_PYTHON: dict[tuple[str, int, str], str] = {}
_REPAIRED_KEY_ACLS: set[str] = set()

_PQ_BANNER_HEAD_PREFIX = "** warning: connection is not using a post-quantum key exchange"
_PQ_BANNER_CONTINUATION_TOKENS = (
    "store now, decrypt later",
    "server may need to be upgraded",
    "openssh.com/pq",
    "post-quantum",
)

_PS_SYSTEM_MODULES = r"""$env:PSModulePath = "$PSHOME\Modules;$env:ProgramFiles\WindowsPowerShell\Modules"
"""

_PS_RESOLVE_PYTHON = r"""
$ErrorActionPreference = 'SilentlyContinue'
function Test-RealPython([string]$ExePath) {
    if (-not $ExePath -or $ExePath -match '[\\/]Microsoft[\\/]WindowsApps[\\/]') { return '' }
    if (-not (Test-Path -LiteralPath $ExePath)) { return '' }
    $item = Get-Item -LiteralPath $ExePath -ErrorAction SilentlyContinue
    if (-not $item -or $item.Length -le 0) { return '' }
    $out = & $ExePath -I -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null
    if ($LASTEXITCODE -eq 0 -and $out) {
        $resolved = ("$out").Trim()
        if ($resolved -and (Test-Path -LiteralPath $resolved)) { return $resolved }
    }
    return ''
}

# First the folder that only administrators can change.
foreach ($f in @(Get-Item -Path "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)) {
    $ok = Test-RealPython $f.FullName
    if ($ok) { Write-Output $ok; exit 0 }
}

$pyLauncher = "$env:SystemRoot\py.exe"
if (-not (Test-Path -LiteralPath $pyLauncher)) {
    $pyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
}
if ($pyLauncher) {
    $fromPy = & $pyLauncher -3 -I -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null
    if ($LASTEXITCODE -eq 0 -and $fromPy) {
        $cleanPy = ("$fromPy").Trim()
        $checked = Test-RealPython $cleanPy
        if ($checked) { Write-Output $checked; exit 0 }
    }
}

$candidates = New-Object System.Collections.Generic.List[string]
foreach ($cmd in @(Get-Command python.exe -All -ErrorAction SilentlyContinue)) {
    if ($cmd.Source) { $candidates.Add($cmd.Source) }
}
foreach ($pattern in @(
    "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
    "$env:ProgramFiles\Python3*\python.exe",
    "${env:ProgramFiles(x86)}\Python3*\python.exe",
    "C:\Python3*\python.exe"
)) {
    if ($pattern) {
        $found = @(Get-Item -Path $pattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)
        foreach ($f in $found) { $candidates.Add($f.FullName) }
    }
}

foreach ($cand in ($candidates | Select-Object -Unique)) {
    $ok = Test-RealPython $cand
    if ($ok) { Write-Output $ok; exit 0 }
}

# The installed app can do the same work, so a handheld that has it needs no Python.
$places = @("$env:LOCALAPPDATA\Programs\Ally Companion")
foreach ($hive in 'HKCU:', 'HKLM:') {
    $key = "$hive\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E3D5D2F-6B2C-4F18-9A74-4D6A1F0B8C21}_is1"
    $places += "$((Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue).InstallLocation)".TrimEnd('\')
}
foreach ($place in ($places | Where-Object { $_ } | Select-Object -Unique)) {
    $app = Join-Path $place 'AllyCompanion.exe'
    if (-not (Test-Path -LiteralPath $app)) { continue }
    # PowerShell does not wait for a program without a console window. cmd.exe does.
    $said = & "$env:SystemRoot\System32\cmd.exe" /d /s /c "`"$app`" -I -c `"import sys; print(sys.executable)`"" 2>$null
    if ($LASTEXITCODE -eq 0 -and "$said".Trim() -eq $app) { Write-Output $app; exit 0 }
}
exit 1
"""

REMOTE_UPLOAD_RECEIVER_SCRIPT = (
    "import base64, hashlib, json, os, sys\n"
    + REMOTE_WIN_LONG_PATH_PREAMBLE
    + r"""
def sha256_disk(p):
    h = hashlib.sha256()
    with open(lp(p), "rb") as fh:
        while True:
            b = fh.read(65536)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

# A long copy must not be cut off by the handheld going to sleep. This ends when this script exits.
if os.name == "nt":
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    except Exception:
        pass
raw_in = sys.stdin.buffer
hdr_line = raw_in.readline()
if not hdr_line:
    print(json.dumps({"ok": False, "error": "Missing upload metadata header."}))
    sys.exit(1)

meta = json.loads(hdr_line.decode("utf-8"))
raw_remote_path = str(meta.get("remote_path") or "").strip()
if os.name == "nt" and (not raw_remote_path or raw_remote_path.startswith(("/", "\\")) or ":" not in raw_remote_path[:3]):
    print(json.dumps({"ok": False, "error": f"Drive-qualified Windows path required: {raw_remote_path!r}"}))
    sys.exit(1)
dest_path = os.path.normpath(unlp(raw_remote_path))
expected_bytes = int(meta["expected_bytes"])
parent_dir = os.path.dirname(dest_path)
if parent_dir:
    os.makedirs(lp(parent_dir), exist_ok=True)
dest_leaf = os.path.basename(dest_path)
part_suffix = f".part.{os.getpid()}"
if len(dest_leaf) + len(part_suffix) > 240:
    short_tag = hashlib.sha256(dest_leaf.encode("utf-8")).hexdigest()[:16]
    part_path = os.path.join(parent_dir, f".ally_up_{short_tag}{part_suffix}")
else:
    part_path = f"{dest_path}{part_suffix}"

stream_hash = hashlib.sha256()
written = 0
expected_sha = ""

try:
    with open(lp(part_path), "wb") as out_fh:
        while True:
            line = raw_in.readline()
            if not line:
                raise RuntimeError("Upload stream ended before EOF verification frame.")
            if line.startswith(b"B "):
                want = int(line[2:])
                if want < 1 or want > 67108864:
                    raise RuntimeError("Unexpected upload frame size.")
                chunk = raw_in.read(want)
                if len(chunk) != want:
                    raise RuntimeError("Upload stream ended in the middle of a frame.")
                out_fh.write(chunk)
                stream_hash.update(chunk)
                written += len(chunk)
            elif line.startswith(b"E "):
                parts = line.decode("ascii").strip().split()
                if len(parts) != 3:
                    raise RuntimeError("Malformed upload EOF frame.")
                expected_sha = parts[1].lower()
                eof_bytes = int(parts[2])
                if eof_bytes != expected_bytes or written != expected_bytes:
                    raise RuntimeError(f"Byte count mismatch ({written} vs {expected_bytes}).")
                break
            else:
                raise RuntimeError("Unexpected upload frame prefix.")
        out_fh.flush()
        os.fsync(out_fh.fileno())

    disk_sha = sha256_disk(part_path)
    if stream_hash.hexdigest().lower() != expected_sha or disk_sha.lower() != expected_sha:
        raise RuntimeError("The file did not reach the handheld complete. Send it again.")
    os.replace(lp(part_path), lp(dest_path))
    print(json.dumps({"ok": True, "bytes": written, "sha256": disk_sha}))
except BaseException as exc:
    try:
        if os.path.exists(lp(part_path)):
            os.remove(lp(part_path))
    except OSError:
        pass
    print(json.dumps({"ok": False, "error": str(exc)}))
    sys.exit(1)
"""
)

REMOTE_DOWNLOAD_SENDER_SCRIPT = (
    "import base64, hashlib, json, os, sys\n"
    + REMOTE_WIN_LONG_PATH_PREAMBLE
    + r"""
# A long copy must not be cut off by the handheld going to sleep. This ends when this script exits.
if os.name == "nt":
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    except Exception:
        pass
req_line = sys.stdin.buffer.readline()
if not req_line:
    sys.stdout.buffer.write(b'ERR {"error":"Missing download request header."}\n')
    sys.exit(1)

req = json.loads(req_line.decode("utf-8"))
out = sys.stdout.buffer
raw_remote_path = str(req.get("remote_path") or "").strip()
unprefixed_remote = unlp(raw_remote_path)
if os.name == "nt" and (
    not unprefixed_remote
    or unprefixed_remote.startswith(("/", "\\"))
    or ":" not in unprefixed_remote[:3]
):
    msg = json.dumps({"error": f"Drive-qualified Windows path required: {raw_remote_path!r}"}).encode("utf-8")
    out.write(b"ERR " + msg + b"\n")
    out.flush()
    sys.exit(1)
src_path = os.path.normpath(unprefixed_remote)
src_lp = lp(src_path)
chunk_sz = max(4096, int(req.get("chunk_size") or 1048576))

if not os.path.isfile(src_lp):
    msg = json.dumps({"error": f"This file is no longer on the handheld: {src_path}"}).encode("utf-8")
    out.write(b"ERR " + msg + b"\n")
    out.flush()
    sys.exit(1)

total = int(os.path.getsize(src_lp))
out.write(b"META " + json.dumps({"size": total}).encode("utf-8") + b"\n")
out.flush()

h = hashlib.sha256()
sent = 0
with open(src_lp, "rb") as fh:
    while True:
        buf = fh.read(chunk_sz)
        if not buf:
            break
        h.update(buf)
        sent += len(buf)
        out.write(b"D " + base64.b64encode(buf) + b"\n")

out.write(f"EOF {h.hexdigest()} {sent}\n".encode("ascii"))
out.flush()
"""
)


SSH_KEEPALIVE_INTERVAL_SECONDS = 15
SSH_KEEPALIVE_MAX_MISSES = 4
TRANSFER_STALL_SECONDS = 120


def _strip_openssh_pq_warning(stderr_text: str) -> str:
    """Strip OpenSSH 9.8+ post-quantum KEX warning banners while preserving real SSH errors."""
    if not stderr_text:
        return ""
    kept: list[str] = []
    in_pq_banner = False
    for raw_line in stderr_text.splitlines(keepends=True):
        stripped_low = raw_line.strip().lower()
        if stripped_low.startswith(_PQ_BANNER_HEAD_PREFIX):
            in_pq_banner = True
            continue
        if in_pq_banner:
            if stripped_low.startswith("**") and any(
                tok in stripped_low for tok in _PQ_BANNER_CONTINUATION_TOKENS
            ):
                continue
            in_pq_banner = False
        kept.append(raw_line)
    return "".join(kept)


def clear_resolved_python_cache() -> None:
    """Clear cached remote Python executable paths (primarily for tests or host resets)."""
    with _PYTHON_CACHE_LOCK:
        _RESOLVED_REMOTE_PYTHON.clear()


def resolve_ssh_binary() -> str:
    """Prefer native Windows OpenSSH on Windows and standard ssh on Unix/macOS/WSL."""
    if os.name == "nt":
        win_sys_ssh = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
        if win_sys_ssh.is_file():
            return str(win_sys_ssh)
    return shutil.which("ssh") or "ssh"


def is_missing_or_store_stub_python(returncode: int, stdout: str, stderr: str) -> bool:
    """Return True if remote ``python`` hit Windows exit 9009 or the zero-byte Store alias."""
    if returncode == 0:
        return False
    if returncode in (9009, 49, 127):
        return True
    blob = f"{stdout or ''}\n{stderr or ''}".lower()
    markers = (
        "python was not found",
        "microsoft\\windowsapps\\python",
        "microsoft/windowsapps/python",
        "is not recognized as an internal or external command",
        "is not recognized as the name of a cmdlet",
        "app execution aliases",
    )
    return any(m in blob for m in markers)


def is_host_key_mismatch_output(stdout: str, stderr: str) -> bool:
    """Return True if OpenSSH output indicates a changed remote host key."""
    blob = f"{stderr or ''}\n{stdout or ''}".lower()
    if "remote host identification has changed" in blob:
        return True
    return "host key verification failed" in blob and "offending" in blob


def explain_ssh_failure(output: str, host: str, user: str = "") -> dict[str, Any]:
    """Turn what OpenSSH printed into a message and next steps for someone who has never used it."""
    low = output.lower()
    connect_again = "Open Setup Wizard here and on the handheld, and connect them again."
    check_address = "The address of the handheld may have changed. " + connect_again
    if "could not resolve hostname" in low:
        code, message = "name_not_found", f"No device called {host} was found."
        tips = ["If you typed the address, check it for typing mistakes. It usually looks like 192.168.1.45.", check_address]
    elif "permission denied" in low or "too many authentication failures" in low:
        code, message = "not_accepted", f"A device answered at {host}, but it did not accept this computer."
        tips = [
            connect_again,
            "If you used a pairing file, it has to be one that you downloaded on this computer, and the account name has to be the one it showed.",
        ]
        if not user:
            tips = ["Fill in the Windows account name of the handheld. The pairing window there shows it.", connect_again]
    elif "connection refused" in low:
        code, message = "refused", f"A device answered at {host}, but it is not ready to connect."
        tips = ["Restart the handheld, then try again.", connect_again]
    elif any(word in low for word in ("timed out", "no route", "unreachable", "is down", "connection reset", "connection closed")):
        code, message = "no_answer", f"Nothing answered at {host}."
        tips = [
            "Wake the handheld and keep its screen on.",
            "Check that both devices are on the same Wi-Fi.",
            "On the handheld, open that Wi-Fi network in Settings and set it to Private.",
            check_address,
        ]
    else:
        code, message = "failed", "The connection did not work."
        tips = ["Restart the handheld, then try again.", check_address]
    return {"error_code": code, "message": message, "tips": tips, "detail": output.strip()[-600:]}


_REMOTE_CMD = r"C:\Windows\System32\cmd.exe"
_REMOTE_POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def _build_remote_python_tokens(python_exe: str, *, inline_script: str | None = None) -> list[str]:
    """Return the command that starts Python on the handheld, reading its script from stdin or carrying it along.

    SSH starts in the user's folder, often as administrator, and any program of that user can put files there. So
    neither Windows (``python.bat``, by the ``set``) nor Python (``json.py``, by ``-I``) may look for anything in it.
    """
    exe = (python_exe or "python").strip()
    if " " in exe:
        exe = f'"{exe}"'
    script = "-"
    if inline_script is not None:
        packed = base64.b64encode(zlib.compress(inline_script.encode("utf-8"), level=9)).decode("ascii")
        # Without spaces and double quotes, so that every Windows command line passes it on as it is.
        script = f"-c exec(__import__('zlib').decompress(__import__('base64').b64decode('{packed}')).decode())"
    return [f'{_REMOTE_CMD} /d /s /c "set NoDefaultCurrentDirectoryInExePath=1& {exe} -I -X utf8 -u {script}"']


def _is_unprotected_key_error(stderr_text: str) -> bool:
    low = (stderr_text or "").lower()
    return "unprotected private key file" in low or "bad permissions" in low


def _repair_windows_private_key_acl(raw_key: str) -> bool:
    if os.name != "nt" or not raw_key or subprocess.run is not _ORIG_SUBPROCESS_RUN:
        return False
    expanded = Path(os.path.expanduser(os.path.expandvars(raw_key)))
    if not expanded.is_file() or expanded.is_symlink():
        return False
    norm_key = os.path.normcase(str(expanded.resolve()))
    with _PYTHON_CACHE_LOCK:
        if norm_key in _REPAIRED_KEY_ACLS:
            return False
        _REPAIRED_KEY_ACLS.add(norm_key)
    username = (os.environ.get("USERNAME") or getpass.getuser() or "").strip()
    icacls_exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "icacls.exe"
    if not username or not icacls_exe.is_file():
        return False
    res = subprocess.run(
        [str(icacls_exe), str(expanded), "/inheritance:r", "/grant:r", f"{username}:(R,W)"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=8,
        check=False,
        creationflags=CREATE_NO_WINDOW,
    )
    return res.returncode == 0


class _TransferWatchdog:
    """Kill a streaming ssh process that stops moving data or whose job was cancelled.

    Pipe reads and writes block without a timeout, so only ending the process can release them.
    """

    def __init__(self, proc: subprocess.Popen[bytes], progress_cb: Any, stall_seconds: float) -> None:
        self._proc = proc
        self._is_cancelled = getattr(progress_cb, "is_cancelled", None)
        self._stall_seconds = max(1.0, float(stall_seconds))
        self._last_progress = time.monotonic()
        self._stop = threading.Event()
        self.reason = ""
        self._thread = threading.Thread(target=self._run, name="ally-ssh-watchdog", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)

    def beat(self) -> None:
        self._last_progress = time.monotonic()

    def _run(self) -> None:
        while not self._stop.wait(0.25):
            if callable(self._is_cancelled) and self._is_cancelled():
                self.reason = "cancelled"
            elif time.monotonic() - self._last_progress > self._stall_seconds:
                self.reason = "stalled"
            else:
                continue
            with contextlib.suppress(OSError):
                self._proc.kill()
            return

    def raise_if_tripped(self) -> None:
        if self.reason == "cancelled":
            from ..jobs import JobCancelledError

            raise JobCancelledError("Transfer cancelled.")
        if self.reason == "stalled":
            raise RuntimeError(
                f"The transfer stopped making progress for {int(self._stall_seconds)} seconds. "
                "Check that the handheld is awake and connected, then try again."
            )


_WHOLE_FILES_ONLY = "Only whole files are kept, so nothing is half there. " + LOOK_THEN_RETRY


def _close_pipes(proc: subprocess.Popen[bytes]) -> None:
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            with contextlib.suppress(OSError):
                pipe.close()


def _spawn_ssh_popen(cmd: list[str], *, pipe_stdin: bool) -> subprocess.Popen[bytes]:
    """Spawn ssh with overlapped child pipes on Windows (OpenSSH 9.5+ w32posix fix)."""
    if os.name != "nt" or subprocess.Popen is not _ORIG_SUBPROCESS_POPEN:
        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if pipe_stdin else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )

    import asyncio.windows_utils as _wu
    import msvcrt

    h_pout, h_cout = _wu.pipe(overlapped=(False, True), duplex=False)
    os.set_handle_inheritable(h_cout, True)
    h_perr, h_cerr = _wu.pipe(overlapped=(False, True), duplex=False)
    os.set_handle_inheritable(h_cerr, True)
    out_r = open(msvcrt.open_osfhandle(h_pout, os.O_RDONLY), "rb", closefd=True)  # noqa: SIM115
    err_r = open(msvcrt.open_osfhandle(h_perr, os.O_RDONLY), "rb", closefd=True)  # noqa: SIM115
    fd_cout = msvcrt.open_osfhandle(h_cout, os.O_WRONLY)
    fd_cerr = msvcrt.open_osfhandle(h_cerr, os.O_WRONLY)

    in_w = None
    fd_cin: int | None = None
    if pipe_stdin:
        h_cin, h_pin = _wu.pipe(overlapped=(True, False), duplex=False)
        os.set_handle_inheritable(h_cin, True)
        in_w = open(msvcrt.open_osfhandle(h_pin, os.O_WRONLY), "wb", closefd=True)  # noqa: SIM115
        fd_cin = msvcrt.open_osfhandle(h_cin, os.O_RDONLY)

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=fd_cin if fd_cin is not None else subprocess.DEVNULL,
            stdout=fd_cout,
            stderr=fd_cerr,
            creationflags=CREATE_NO_WINDOW,
        )
    except BaseException:
        for stream in (in_w, out_r, err_r):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        raise
    finally:
        for fd in (fd_cin, fd_cout, fd_cerr):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)

    proc.stdin = in_w  # type: ignore[assignment]
    proc.stdout = out_r  # type: ignore[assignment]
    proc.stderr = err_r  # type: ignore[assignment]
    return proc


def _run_ssh_text(
    cmd: list[str],
    *,
    input_text: str | None = None,
    timeout: int = 30,
    ssh_key: str = "",
) -> subprocess.CompletedProcess[str]:
    if (
        os.name != "nt"
        or subprocess.run is not _ORIG_SUBPROCESS_RUN
        or subprocess.Popen is not _ORIG_SUBPROCESS_POPEN
    ):
        if input_text is not None:
            return subprocess.run(
                cmd,
                input=input_text,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=timeout,
                check=False,
                creationflags=CREATE_NO_WINDOW,
            )
        return subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )

    for _attempt in range(2):
        proc = _spawn_ssh_popen(cmd, pipe_stdin=(input_text is not None))
        in_bytes = input_text.encode("utf-8") if input_text is not None else None
        try:
            out_b, err_b = proc.communicate(input=in_bytes, timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.communicate(timeout=2)
            raise
        finally:
            _close_pipes(proc)
        out_str = (out_b or b"").decode("utf-8", errors="replace")
        err_str = (err_b or b"").decode("utf-8", errors="replace")
        if (
            proc.returncode == 255
            and ssh_key
            and _is_unprotected_key_error(err_str)
            and _repair_windows_private_key_acl(ssh_key)
        ):
            continue
        return subprocess.CompletedProcess(cmd, proc.returncode, out_str, err_str)

    return subprocess.CompletedProcess(cmd, 255, "", "SSH key permission repair failed.")


@dataclass
class SshTransport:
    host: str
    ssh_user: str = ""
    ssh_key: str = ""
    port: int = 22
    mode_name: str = "remote_ssh"

    @property
    def target_label(self) -> str:
        if not self.host:
            return "Not configured"
        return f"{self.ssh_user}@{self.host}" if self.ssh_user else self.host

    def _cache_key(self) -> tuple[str, int, str]:
        return (self.host.strip().lower(), int(self.port or 22), self.ssh_user.strip().lower())

    def _get_cached_python(self) -> str:
        with _PYTHON_CACHE_LOCK:
            return _RESOLVED_REMOTE_PYTHON.get(self._cache_key(), "")

    def _set_cached_python(self, exe_path: str) -> None:
        with _PYTHON_CACHE_LOCK:
            if exe_path:
                _RESOLVED_REMOTE_PYTHON[self._cache_key()] = exe_path
            else:
                _RESOLVED_REMOTE_PYTHON.pop(self._cache_key(), None)

    def _base_cmd(self, timeout: int = 10) -> list[str]:
        if not self.host.strip():
            raise SafetyViolationError(NO_HANDHELD_YET)
        clean_host = sanitize_ssh_field(self.host, "Handheld host", allow_empty=False)
        clean_user = sanitize_ssh_field(self.ssh_user, "Handheld username", allow_empty=True, allow_spaces=True)
        port_num = int(self.port or 22)
        if not (1 <= port_num <= 65535):
            raise SafetyViolationError(f"SSH port must be between 1 and 65535 (got {port_num}).")
        cmd = [
            resolve_ssh_binary(),
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ForwardAgent=no",
            # Give up about a minute after the handheld sleeps or drops off Wi-Fi instead of hanging for hours.
            "-o",
            f"ServerAliveInterval={SSH_KEEPALIVE_INTERVAL_SECONDS}",
            "-o",
            f"ServerAliveCountMax={SSH_KEEPALIVE_MAX_MISSES}",
            "-o",
            f"ConnectTimeout={min(max(1, int(timeout)), 10)}",
        ]
        if port_num != 22:
            cmd.extend(["-p", str(port_num)])
        from ..config import sanitize_ssh_key_path

        raw_key = sanitize_ssh_key_path(self.ssh_key or "")
        if raw_key:
            key_path = Path(os.path.expanduser(os.path.expandvars(raw_key)))
            cmd.extend(["-i", str(key_path)])
            if key_path.is_file():
                # Otherwise every key in the user's SSH agent is tried too, and Windows hangs up after six.
                cmd.extend(["-o", "IdentitiesOnly=yes"])
        if clean_user:
            cmd.extend(["-l", clean_user])
        cmd.append(clean_host)
        return cmd

    def probe(self, *, timeout: int = 8) -> dict:
        if not self.host.strip():
            return {
                "ok": False,
                "mode": self.mode_name,
                "target": self.target_label,
                "error_code": "no_address",
                "message": NO_HANDHELD_YET,
            }
        try:
            clean_host = sanitize_ssh_field(self.host, "Handheld host", allow_empty=False)
            port_num = int(self.port or 22)
            proc = _run_ssh_text(
                self._base_cmd(timeout=min(6, max(1, int(timeout)))) + ["hostname"],
                timeout=max(2, int(timeout)),
                ssh_key=self.ssh_key,
            )
            clean_err = _strip_openssh_pq_warning(proc.stderr)
            if proc.returncode == 0:
                host_out = proc.stdout.strip()
                return {
                    "ok": True,
                    "mode": self.mode_name,
                    "target": self.target_label,
                    "hostname": host_out,
                    "message": f"Connected to {host_out}.",
                }
            if is_host_key_mismatch_output(proc.stdout, clean_err):
                fix_cmd = (
                    f"ssh-keygen -R {clean_host}"
                    if port_num == 22
                    else f'ssh-keygen -R "[{clean_host}]:{port_num}"'
                )
                return {
                    "ok": False,
                    "mode": self.mode_name,
                    "target": self.target_label,
                    "error_code": "host_key_changed",
                    "remediation_command": fix_cmd,
                    "message": (
                        f"The device at {clean_host} is not the one this computer remembers, so it did not connect."
                    ),
                    "tips": [
                        "Your handheld may have a new address. Check it in Windows Settings on the handheld, under Wi-Fi.",
                        "If the address is right and you reset Windows on the handheld, open a terminal on this computer "
                        + f"and run: {fix_cmd}",
                    ],
                }
            return {
                "ok": False,
                "mode": self.mode_name,
                "target": self.target_label,
                **explain_ssh_failure(clean_err or proc.stdout, clean_host, self.ssh_user.strip()),
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "mode": self.mode_name,
                "target": self.target_label,
                **explain_ssh_failure("Timed out", self.host.strip()),
            }
        except (OSError, ValueError) as exc:
            return {
                "ok": False,
                "mode": self.mode_name,
                "target": self.target_label,
                "message": str(exc),
            }

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        # Often runs as administrator, so it must not load modules from the user's own folder.
        script = _PS_SYSTEM_MODULES + (script or "")
        try:
            encoded = encode_powershell_command(script, suppress_progress=True)
            stdin_payload: str | None = None
            if len(encoded) > 6500:
                full_ps = "$ProgressPreference = 'SilentlyContinue'\n" + (script or "")
                stdin_payload = base64.b64encode(full_ps.encode("utf-8")).decode("ascii")
                boot_ps = (
                    "$b64 = [Console]::In.ReadToEnd().Trim(); "
                    "$code = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($b64)); "
                    "& ([scriptblock]::Create($code))"
                )
                encoded = encode_powershell_command(boot_ps, suppress_progress=True)
            cmd = self._base_cmd(timeout=timeout) + [
                _REMOTE_POWERSHELL,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                encoded,
            ]
            proc = _run_ssh_text(
                cmd,
                input_text=stdin_payload,
                timeout=timeout,
                ssh_key=self.ssh_key,
            )
            clean_out = strip_powershell_clixml(proc.stdout)
            clean_err = strip_powershell_clixml(_strip_openssh_pq_warning(proc.stderr))
            return CommandResult(proc.returncode, clean_out, clean_err)
        except subprocess.TimeoutExpired:
            return CommandResult(255, "", f"There was no answer within {timeout} seconds.")
        except (OSError, ValueError) as exc:
            return CommandResult(1, "", str(exc))

    def _resolve_remote_python(self, timeout: int = 15) -> str:
        res = self.run_powershell(_PS_RESOLVE_PYTHON, timeout=max(5, int(timeout)))
        if res.ok and res.stdout.strip():
            first_line = res.stdout.strip().splitlines()[0].strip()
            if first_line:
                self._set_cached_python(first_line)
                return first_line
        return ""

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        try:
            cached_exe = self._get_cached_python()
            initial_exe = cached_exe or "python"
            cmd = self._base_cmd(timeout=timeout) + _build_remote_python_tokens(initial_exe)
            proc = _run_ssh_text(
                cmd,
                input_text=script,
                timeout=timeout,
                ssh_key=self.ssh_key,
            )
            clean_err = _strip_openssh_pq_warning(proc.stderr)
            if not is_missing_or_store_stub_python(proc.returncode, proc.stdout, clean_err):
                return CommandResult(proc.returncode, proc.stdout, plain_handheld_text(clean_err))

            if cached_exe:
                self._set_cached_python("")
            resolved = self._resolve_remote_python(timeout=min(max(8, int(timeout)), 20))
            if not resolved:
                return CommandResult(
                    1,
                    "",
                    "The handheld is missing a part that Ally Companion needs. Install Ally Companion on the handheld again, with"
                    " Ally-Companion-Setup.exe or with the pairing file.",
                )

            retry_cmd = self._base_cmd(timeout=timeout) + _build_remote_python_tokens(resolved)
            retry_proc = _run_ssh_text(
                retry_cmd,
                input_text=script,
                timeout=timeout,
                ssh_key=self.ssh_key,
            )
            return CommandResult(
                retry_proc.returncode,
                retry_proc.stdout,
                plain_handheld_text(_strip_openssh_pq_warning(retry_proc.stderr)),
            )
        except subprocess.TimeoutExpired:
            return CommandResult(255, "", f"There was no answer within {timeout} seconds.")
        except (OSError, ValueError) as exc:
            return CommandResult(1, "", str(exc))

    def upload_file(
        self,
        local_path: str | Path,
        remote_win_path: str,
        *,
        chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
        progress_cb: Callable[[int, int], Any] | Any | None = None,
        timeout: int = 600,
    ) -> dict[str, Any]:
        """Stream a local file over SSH to a remote ``.part`` file and verify full SHA-256."""
        safe_dest = validate_upload_destination(remote_win_path)
        src_p = Path(local_path)
        if not src_p.is_file():
            raise FileNotFoundError(f"Local file does not exist: {src_p}")
        eff_chunk = min(67108864, max(4096, int(chunk_size)))
        total_bytes = int(src_p.stat().st_size)

        for attempt in range(2):
            py_exe = self._get_cached_python() or "python"
            cmd = self._base_cmd(timeout=timeout) + _build_remote_python_tokens(
                py_exe,
                inline_script=REMOTE_UPLOAD_RECEIVER_SCRIPT,
            )
            proc = _spawn_ssh_popen(cmd, pipe_stdin=True)
            watchdog = _TransferWatchdog(proc, progress_cb, min(float(timeout), TRANSFER_STALL_SECONDS))
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
            local_hash = hashlib.sha256()
            bytes_done = 0
            stream_err: BaseException | None = None
            watchdog.start()
            try:
                header = json.dumps({"remote_path": safe_dest, "expected_bytes": total_bytes}).encode("utf-8") + b"\n"
                try:
                    proc.stdin.write(header)
                    proc.stdin.flush()
                except OSError as exc:
                    if isinstance(exc, BrokenPipeError) or exc.errno == errno.EINVAL:
                        stream_err = exc
                    else:
                        raise

                if stream_err is None:
                    with src_p.open("rb") as rfh:
                        if total_bytes == 0:
                            notify_transfer_progress(progress_cb, 0, 0)
                        while True:
                            buf = rfh.read(eff_chunk)
                            if not buf:
                                break
                            local_hash.update(buf)
                            frame = b"B %d\n" % len(buf) + buf
                            try:
                                proc.stdin.write(frame)
                            except OSError as exc:
                                if isinstance(exc, BrokenPipeError) or exc.errno == errno.EINVAL:
                                    stream_err = exc
                                    break
                                raise
                            bytes_done += len(buf)
                            watchdog.beat()
                            notify_transfer_progress(progress_cb, bytes_done, total_bytes)

                if stream_err is None:
                    expected_sha = local_hash.hexdigest()
                    eof_frame = f"E {expected_sha} {total_bytes}\n".encode("ascii")
                    try:
                        proc.stdin.write(eof_frame)
                        proc.stdin.flush()
                        proc.stdin.close()
                        proc.stdin = None
                    except OSError as exc:
                        if isinstance(exc, BrokenPipeError) or exc.errno == errno.EINVAL:
                            stream_err = exc
                        else:
                            raise

                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                    proc.stdin = None
            except BaseException:
                watchdog.stop()
                _close_pipes(proc)
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                watchdog.raise_if_tripped()
                raise
            watchdog.stop()

            try:
                out_bytes, err_bytes = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                raise RuntimeError(lost_connection(CommandResult(255, "", ""), _WHOLE_FILES_ONLY)) from None
            finally:
                _close_pipes(proc)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            watchdog.raise_if_tripped()
            out_txt = out_bytes.decode("utf-8", errors="replace").strip()
            err_txt = _strip_openssh_pq_warning(err_bytes.decode("utf-8", errors="replace")).strip()

            if (
                attempt == 0
                and proc.returncode == 255
                and self.ssh_key
                and _is_unprotected_key_error(err_txt)
                and _repair_windows_private_key_acl(self.ssh_key)
            ):
                continue
            if attempt == 0 and is_missing_or_store_stub_python(proc.returncode, out_txt, err_txt):
                resolved = self._resolve_remote_python(timeout=15)
                if resolved:
                    continue

            if proc.returncode != 0:
                detail = err_txt or out_txt or (str(stream_err) if stream_err else "SSH upload failed.")
                try:
                    parsed_err = json.loads(out_txt)
                    if isinstance(parsed_err, dict) and parsed_err.get("error"):
                        detail = str(parsed_err["error"])
                except json.JSONDecodeError:
                    pass
                raise RuntimeError(
                    lost_connection(CommandResult(proc.returncode, out_txt, err_txt), _WHOLE_FILES_ONLY) or plain_handheld_text(detail)
                )

            resp = json.loads(out_txt)
            if not resp.get("ok"):
                raise RuntimeError(str(resp.get("error") or "Remote upload verification failed."))
            remote_sha = str(resp.get("sha256") or "").lower()
            if remote_sha != local_hash.hexdigest().lower() or int(resp.get("bytes", -1)) != total_bytes:
                raise SafetyViolationError(
                    f"Upload SHA-256 verification mismatch for {safe_dest} "
                    f"(expected {local_hash.hexdigest()}, remote reported {remote_sha})."
                )
            return {
                "ok": True,
                "bytes": total_bytes,
                "sha256": remote_sha,
                "local_path": str(src_p),
                "remote_path": safe_dest,
            }

        raise RuntimeError("Could not execute remote Python receiver for upload.")

    def download_file(
        self,
        remote_win_path: str,
        local_path: str | Path,
        *,
        chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
        progress_cb: Callable[[int, int], Any] | Any | None = None,
        timeout: int = 600,
    ) -> dict[str, Any]:
        """Stream a remote file over SSH into a local ``.part`` file and verify full SHA-256."""
        safe_remote, dst_p = validate_download_paths(remote_win_path, local_path)
        eff_chunk = max(4096, int(chunk_size))
        dst_io = Path(win_long_path(str(dst_p))) if os.name == "nt" else dst_p
        dst_io.parent.mkdir(parents=True, exist_ok=True)
        if len(dst_p.name) > 210:
            short_tag = hashlib.sha256(dst_p.name.encode("utf-8")).hexdigest()[:16]
            part_leaf = f".ally_dl_{short_tag}.{secrets.token_hex(4)}.part"
        else:
            part_leaf = f"{dst_p.name}.{secrets.token_hex(4)}.part"
        part_raw = dst_p.with_name(part_leaf)
        part_p = Path(win_long_path(str(part_raw))) if os.name == "nt" else part_raw

        for attempt in range(2):
            py_exe = self._get_cached_python() or "python"
            cmd = self._base_cmd(timeout=timeout) + _build_remote_python_tokens(
                py_exe,
                inline_script=REMOTE_DOWNLOAD_SENDER_SCRIPT,
            )
            proc = _spawn_ssh_popen(cmd, pipe_stdin=True)
            watchdog = _TransferWatchdog(proc, progress_cb, min(float(timeout), TRANSFER_STALL_SECONDS))
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
            watchdog.start()
            try:
                req = json.dumps({"remote_path": safe_remote, "chunk_size": eff_chunk}).encode("utf-8") + b"\n"
                try:
                    proc.stdin.write(req)
                    proc.stdin.flush()
                    proc.stdin.close()
                    proc.stdin = None
                except OSError as exc:
                    if isinstance(exc, BrokenPipeError) or exc.errno == errno.EINVAL:
                        if proc.stdin is not None:
                            try:
                                proc.stdin.close()
                            except OSError:
                                pass
                            proc.stdin = None
                    else:
                        raise

                first_line = proc.stdout.readline()
                if not first_line:
                    err_txt = _strip_openssh_pq_warning(
                        proc.stderr.read().decode("utf-8", errors="replace")
                    ).strip()
                    rc = proc.wait(timeout=timeout)
                    if (
                        attempt == 0
                        and rc == 255
                        and self.ssh_key
                        and _is_unprotected_key_error(err_txt)
                        and _repair_windows_private_key_acl(self.ssh_key)
                    ):
                        continue
                    if (
                        attempt == 0
                        and is_missing_or_store_stub_python(rc, "", err_txt)
                        and self._resolve_remote_python(timeout=15)
                    ):
                        continue
                    raise RuntimeError(
                        lost_connection(CommandResult(rc, "", err_txt), _WHOLE_FILES_ONLY)
                        or err_txt or "Remote download stream closed unexpectedly."
                    )

                if first_line.startswith(b"ERR "):
                    err_obj = json.loads(first_line[4:].decode("utf-8", errors="replace"))
                    proc.wait(timeout=timeout)
                    raise FileNotFoundError(str(err_obj.get("error") or f"Remote file unavailable: {safe_remote}"))

                if not first_line.startswith(b"META "):
                    err_txt = _strip_openssh_pq_warning(
                        proc.stderr.read().decode("utf-8", errors="replace")
                    ).strip()
                    first_txt = first_line.decode("utf-8", errors="replace").strip()
                    rc = proc.wait(timeout=timeout)
                    if (
                        attempt == 0
                        and is_missing_or_store_stub_python(rc, first_txt, err_txt)
                        and self._resolve_remote_python(timeout=15)
                    ):
                        continue
                    raise RuntimeError(err_txt or first_txt or "Unexpected remote download framing.")

                meta = json.loads(first_line[5:].decode("utf-8"))
                total_bytes = int(meta.get("size") or 0)
                stream_hash = hashlib.sha256()
                bytes_done = 0
                remote_sha = ""
                remote_sent = -1

                with part_p.open("wb") as wfh:
                    if total_bytes == 0:
                        notify_transfer_progress(progress_cb, 0, 0)
                    while True:
                        line = proc.stdout.readline()
                        if not line:
                            raise RuntimeError(lost_connection(CommandResult(255, "", ""), _WHOLE_FILES_ONLY))
                        if line.startswith(b"D "):
                            chunk = base64.b64decode(line[2:].strip())
                            wfh.write(chunk)
                            stream_hash.update(chunk)
                            bytes_done += len(chunk)
                            watchdog.beat()
                            notify_transfer_progress(progress_cb, bytes_done, total_bytes)
                        elif line.startswith(b"EOF "):
                            parts = line.decode("ascii").strip().split()
                            if len(parts) != 3:
                                raise RuntimeError("Malformed download EOF frame.")
                            remote_sha = parts[1].lower()
                            remote_sent = int(parts[2])
                            break
                        else:
                            raise RuntimeError("Unexpected frame in download stream.")
                    wfh.flush()
                    os.fsync(wfh.fileno())

                err_txt = _strip_openssh_pq_warning(
                    proc.stderr.read().decode("utf-8", errors="replace")
                ).strip()
                rc = proc.wait(timeout=timeout)
                if rc != 0:
                    raise RuntimeError(err_txt or f"Remote download exited with code {rc}.")

                disk_sha = sha256_file(part_p).lower()
                if (
                    bytes_done != total_bytes
                    or remote_sent != total_bytes
                    or stream_hash.hexdigest().lower() != remote_sha
                    or disk_sha != remote_sha
                ):
                    raise SafetyViolationError(
                        f"Download SHA-256 verification failed for {dst_p.name} "
                        f"(expected {remote_sha}, got {disk_sha})."
                    )
                os.replace(part_p, dst_io)
                return {
                    "ok": True,
                    "bytes": total_bytes,
                    "sha256": disk_sha,
                    "local_path": str(dst_p),
                    "remote_path": safe_remote,
                }
            except BaseException:
                part_p.unlink(missing_ok=True)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                watchdog.raise_if_tripped()
                raise
            finally:
                watchdog.stop()
                _close_pipes(proc)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

        raise RuntimeError("Could not execute remote Python sender for download.")
