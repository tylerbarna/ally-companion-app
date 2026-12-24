"""Connect a handheld and a computer without typing anything: the computer finds the handheld, and both show one code.

On the handheld, ``HandheldSide`` starts ``setup/Connect-This-Handheld.ps1`` after Windows has asked its question. That
script has the rights of an administrator and shows the window with the codes. This app only carries messages between it
and the computer, so nothing that comes in between can let a computer in. On the computer, ``Finder`` looks through the
home network. The messages and the code are the ones of ``pairing_wizard``, only without a PIN: instead, the person
chooses the right one of three codes, so tapping without looking does not let a stranger in.
"""

from __future__ import annotations

import base64
import contextlib
import getpass
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import platform
import secrets
import selectors
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any

from .pairing_wizard import (
    DEFAULT_PAIR_PORT,
    PAIR_SERVICE,
    _create_ephemeral_pair_tls_context,
    _load_setup_handheld_ps1_source,
    _read_windows_ssh_host_key,
    checked_script_command,
    own_home_addresses,
    pairing_listener,
)
from .safety import SafetyViolationError

HELPER_NAME = "Connect-This-Handheld.ps1"
OPEN_SECONDS = 90.0  # from Windows' yes until the pairing port is open
STILL_PUBLIC = (
    "Windows still treats this network as public, so your computer may not find this handheld. Open Settings, Network & internet,"
    " choose your network, and pick Private network there. If you can't change it, an employer or a school may manage this handheld."
)
IN_USE = (
    "Something else on this handheld already uses port 8766, which this needs. If Ally Companion or an older pairing window is open"
    " a second time, close that one and try again. If you set up the phone service on this handheld, that uses it too."
)
ANSWER_SECONDS = 8.0
DELIVER_SECONDS = 90.0  # how long the handheld goes on answering after it is connected
NO_PERMISSION = "Windows did not get permission, so nothing was changed. Choose Try Again, and then Yes when Windows asks."

_LOOK_FOR_NETWORKS = r"""
$found = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object {
    "$($_.IPv4Connectivity)" -ne 'Disconnected' -and $_.InterfaceAlias -notmatch 'Tailscale|vEthernet|Loopback'
} | ForEach-Object { @{ index = [int]$_.InterfaceIndex; name = "$($_.Name)"; public = ("$($_.NetworkCategory)" -eq 'Public') } })
ConvertTo-Json -Compress -InputObject $found
"""


def _no_window() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def connected_networks() -> list[dict[str, Any]]:
    """Return the networks this Windows device is on, each with its number, name, and whether Windows calls it Public."""
    if os.name != "nt":
        return []
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
         base64.b64encode(("[Console]::OutputEncoding = [Text.Encoding]::UTF8\n" + _LOOK_FOR_NETWORKS).encode("utf-16-le")).decode()],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40, check=False, creationflags=_no_window(),
    )
    try:
        found = json.loads(done.stdout.strip() or "[]")
    except json.JSONDecodeError:
        return []
    return [n for n in (found if isinstance(found, list) else [found]) if isinstance(n, dict) and n.get("name")]


# --- The handheld ------------------------------------------------------------------------------------------------


def _helper_source() -> str:
    from .provisioning import _resolve_package_and_repo_roots

    _, root = _resolve_package_and_repo_roots()
    path = root / "setup" / HELPER_NAME if root else None
    if path is None or not path.is_file():
        raise SafetyViolationError("A part of Ally Companion is missing on this handheld. Install Ally Companion again.")
    return path.read_text(encoding="utf-8")


def _this_program() -> str:
    """Return the file Windows sees this process as, which is what a firewall rule has to name."""
    if os.name == "nt":
        import ctypes

        name = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetModuleFileNameW(None, name, len(name)):  # type: ignore[attr-defined]
            return name.value
    return sys.executable


def _my_sid() -> str:
    done = subprocess.run(
        ["whoami.exe", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace", timeout=20, check=False,
        creationflags=_no_window(),
    )
    sid = done.stdout.strip().rpartition(",")[2].strip('" \r\n')
    return sid if sid.startswith("S-1-") else ""


def run_as_administrator(command: str) -> Callable[[], bool]:
    """Ask Windows for permission and start the approved PowerShell command. Returns whether it still runs."""
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
        ]

    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    info = Info(
        cbSize=ctypes.sizeof(Info), fMask=0x40 | 0x400,  # keep the process handle, show no error window
        # Windows only puts its question in front when it comes from the window that is in front.
        hwnd=ctypes.windll.user32.GetForegroundWindow(),  # type: ignore[attr-defined]
        lpVerb="runas", lpFile=str(system / r"WindowsPowerShell\v1.0\powershell.exe"),
        lpParameters=f"-NoProfile -Sta -WindowStyle Hidden -ExecutionPolicy Bypass -EncodedCommand {command}",
        lpDirectory=str(system), nShow=0,
    )
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        code = ctypes.get_last_error()
        raise SafetyViolationError(NO_PERMISSION if code == 1223 else f"Windows could not start the setup (error {code}).")
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    handle = info.hProcess
    return lambda: not handle or kernel32.WaitForSingleObject(handle, 0) == 0x102


class _Helper:
    """The line to the script with an administrator's rights. It calls every quarter of a second and gets one answer."""

    def __init__(self, launch: Callable[[str], Callable[[], bool]]) -> None:
        self._launch = launch
        self._token = secrets.token_hex(24)
        self._guard = threading.Condition()
        self._want: dict[str, Any] = {"want": "nothing"}
        self.said: dict[str, Any] = {}
        self.over = False
        self._listener = socket.create_server(("127.0.0.1", 0), backlog=4)
        self._listener.settimeout(0.5)
        self.port = int(self._listener.getsockname()[1])
        self._runs: Callable[[], bool] = lambda: False

    def start(self, folder: Path, arguments: list[str]) -> None:
        """Write both scripts, ask Windows for permission, and wait for the first word."""
        script, setup = _helper_source().encode("utf-8"), _load_setup_handheld_ps1_source().encode("utf-8")
        script_path, setup_path = folder / HELPER_NAME, folder / "Setup-Handheld-Remote.ps1"
        script_path.write_bytes(script)
        setup_path.write_bytes(setup)
        command = checked_script_command(
            script_path, script, "-Port", str(self.port), "-Token", self._token, "-SetupScript", str(setup_path),
            "-SetupSha", hashlib.sha256(setup).hexdigest(), *arguments,
        )
        self._runs = self._launch(command)
        threading.Thread(target=self._serve, name="ally-connect-helper", daemon=True).start()

    def _serve(self) -> None:
        silent_since = time.monotonic()
        while not self.over:
            try:
                line, _ = self._listener.accept()
            except OSError:
                if self.over or not self._runs() or time.monotonic() - silent_since > OPEN_SECONDS:
                    break
                continue
            with line, contextlib.suppress(OSError, ValueError):
                line.settimeout(30)
                self._talk(line)
            silent_since = time.monotonic()
        with self._guard:
            self.over = True
            self._guard.notify_all()
        self._listener.close()

    def _talk(self, line: socket.socket) -> None:
        with line.makefile("rwb") as both:
            while True:
                said = json.loads(both.readline(65536) or b"null")
                if not isinstance(said, dict) or not hmac.compare_digest(str(said.get("token")), self._token):
                    return
                with self._guard:
                    self.said = said
                    self._guard.notify_all()
                    answer = dict(self._want)
                both.write(json.dumps(answer).encode("utf-8") + b"\n")
                both.flush()
                if answer["want"] == "close" and said.get("state") != "applying":
                    self.over = True
                    return

    def want(self, what: str, **more: Any) -> None:
        with self._guard:
            if self._want["want"] != "close":
                self._want = {"want": what, **more}

    def wait(self, until: Callable[[dict[str, Any]], bool], seconds: float) -> dict[str, Any]:
        with self._guard:
            self._guard.wait_for(lambda: self.over or (self.said and until(self.said)), seconds)
            return dict(self.said)

    def close(self) -> None:
        self.want("close")

    def has_ended(self, seconds: float) -> bool:
        """Wait until the script is gone. It takes its firewall rule away last."""
        end = time.monotonic() + seconds
        while self._runs() and time.monotonic() < end:
            time.sleep(0.1)
        return not self._runs()


class HandheldSide:
    """One "Connect to my computer" on the handheld, from Windows' question until the computer is connected."""

    def __init__(
        self,
        *,
        port: int = DEFAULT_PAIR_PORT,
        bind_host: str = "0.0.0.0",
        launch: Callable[[str], Callable[[], bool]] = run_as_administrator,
        host_key: Callable[[], str] = _read_windows_ssh_host_key,
        networks: Callable[[], list[dict[str, Any]]] = connected_networks,
    ) -> None:
        self._networks = networks
        self._port, self._bind_host = port, bind_host
        self._host_key = host_key
        self._helper = _Helper(launch)
        self._guard = threading.Lock()
        self._session = ""
        self._httpd: Any = None
        self._stage = "permission"
        self._problem = ""
        self._note = ""
        self._delivered = threading.Event()
        self._ended = threading.Event()
        self._cert = b""

    # What the page shows

    def status(self) -> dict[str, Any]:
        """Say how far it is. ``stage`` is permission, opening, waiting, choose, setting_up, replace, connected or stopped."""
        said = self._helper.said
        stage, problem = self._stage, self._problem
        if stage == "waiting":
            state = str(said.get("state") or "")
            stage = {"choosing": "choose", "applying": "setting_up", "asking": "replace", "done": "connected"}.get(state, "waiting")
            if state in ("denied", "failed"):
                problem = str(said.get("error") or "")
            elif state == "locked":
                stage, problem = "stopped", "That did not work several times, so it was stopped. Start again."
            elif self._helper.over and state != "done":
                stage, problem = "stopped", problem or "The setup window was closed. Start again."
            elif stage == "waiting":
                problem = problem or self._note
        return {"ok": True, "stage": stage, "problem": problem, "name": platform.node(), "addresses": own_home_addresses()}

    def start(self, home_networks: list[dict[str, Any]]) -> None:
        """Begin in the background. ``home_networks`` are those the person called their home; they are made Private."""
        threading.Thread(target=self._run, args=(home_networks,), name="ally-connect", daemon=True).start()

    def stop(self) -> None:
        """End it. A setup that has begun is finished first, and the computer still hears about it."""
        self._helper.close()

    def make_room(self, seconds: float = 20) -> None:
        """Stop, and wait until nothing of it is left, so that another one can begin."""
        self.stop()
        if not self._ended.wait(seconds):
            raise SafetyViolationError(
                "Windows is still asking for your permission. Answer that question first."
                if self._stage == "permission" else "This handheld is still finishing the last attempt. Wait a minute, then try again."
            )

    def _run(self, home_networks: list[dict[str, Any]]) -> None:
        import tempfile

        try:
            with tempfile.TemporaryDirectory(prefix="ally_connect_") as tmp:
                context, self._cert = _create_ephemeral_pair_tls_context()
                chosen = "\n".join(f"{int(n['index'])} {n['name']}" for n in home_networks)
                self._helper.start(Path(tmp), [
                    "-CertSha", self._cert.hex(), "-Program", _this_program(), "-PairingPort", str(self._port),
                    "-HomeNetworks", base64.b64encode(chosen.encode("utf-8")).decode("ascii"), "-ForUser", _my_sid() if os.name == "nt" else "",
                ])
                self._stage = "opening"
                said = self._helper.wait(lambda s: s.get("state") in ("open", "failed"), OPEN_SECONDS)
                if said.get("state") != "open":
                    raise SafetyViolationError(str(said.get("error") or "") or "The setup did not start. Try again.")
                # Only now: without the rule for it, Windows would ask a second question about its firewall.
                self._httpd = pairing_listener(self, context, self._bind_host, self._port)
                threading.Thread(target=self._httpd.serve_forever, name="ally-connect-listen", daemon=True).start()
                self._stage = "waiting"
                networks = self._networks()
                if networks and all(n["public"] for n in networks):
                    self._note = STILL_PUBLIC
                over = False
                while not over:
                    time.sleep(0.25)
                    over = self._helper.over  # read first, because the last word can come together with the end
                    if (state := self._helper.said.get("state")) in ("done", "locked"):
                        self._delivered.wait(DELIVER_SECONDS if state == "done" else 4)
                        time.sleep(4)  # so that the computer can ask again if this answer got lost
                        break
        except (SafetyViolationError, OSError, ValueError, subprocess.SubprocessError) as exc:
            in_use = isinstance(exc, OSError) and exc.errno in (48, 98, 10013, 10048)
            self._problem = IN_USE if in_use else str(exc)
            self._stage = "stopped"
        finally:
            self._helper.close()
            if self._httpd is not None:
                with contextlib.suppress(OSError):
                    self._httpd.shutdown()
                    self._httpd.server_close()
            self._helper.has_ended(15)
            self._ended.set()

    # What the computer asks, through _PinPairingHandler

    def info(self) -> dict[str, Any]:
        state = self._helper.said.get("state")
        return {"needs_pin": False, "locked": self._helper.over or state in ("done", "locked"), "busy": state in ("choosing", "applying", "asking")}

    def handle_start(self, body: dict[str, Any], client_ip: str = "") -> tuple[int, dict[str, Any]]:
        commitment = str(body.get("commitment") or "")
        if len(commitment) != 64 or commitment.strip("0123456789abcdef"):
            return HTTPStatus.BAD_REQUEST, {"error": "Update Ally Companion on your computer, then try again."}
        with self._guard:
            if self.info()["busy"]:
                return HTTPStatus.CONFLICT, {"error": "Another computer is being connected to this handheld. Finish or refuse that on the handheld first."}
            session = secrets.token_hex(16)
            self._helper.want("start", id=session, commitment=commitment)
            said = self._helper.wait(lambda s: s.get("id") == session or s.get("state") in ("done", "locked"), ANSWER_SECONDS)
            if said.get("id") != session or said.get("state") != "started":
                return HTTPStatus.GONE, {"error": "The handheld is not waiting for a computer any more. Start again on the handheld."}
            self._session = session
            return HTTPStatus.OK, {"ok": True, "session_id": session, "server_nonce": said["nonce"]}

    def _is_mine(self, body: dict[str, Any]) -> bool:
        return bool(self._session) and hmac.compare_digest(str(body.get("session_id") or "").encode(), self._session.encode())

    def handle_reveal(self, body: dict[str, Any], client_ip: str = "") -> tuple[int, dict[str, Any]]:
        with self._guard:
            if not self._is_mine(body):
                return HTTPStatus.CONFLICT, {"error": "This request is no longer active."}
            self._helper.want(
                "reveal", id=self._session, public_key=str(body.get("public_key") or ""), allowed_subnet=str(body.get("allowed_subnet") or ""),
                include_tailscale=body.get("include_tailscale", True) is True, client_nonce=str(body.get("client_nonce") or ""),
            )
            said = self._helper.wait(lambda s: s.get("state") != "started", ANSWER_SECONDS)
        if said.get("state") in ("denied", "failed", "started"):
            return HTTPStatus.BAD_REQUEST, {"error": str(said.get("error") or "The handheld did not answer. Try again.")}
        return HTTPStatus.ACCEPTED, {"ok": True, "status": "awaiting_confirmation"}

    def handle_status(self, body: dict[str, Any], client_ip: str = "") -> tuple[int, dict[str, Any]]:
        said = dict(self._helper.said)
        if not self._is_mine(body) or said.get("id") != self._session:
            return HTTPStatus.CONFLICT, {"error": "This request is no longer active."}
        state = str(said.get("state") or "")
        if state == "done":
            self._delivered.set()
            return HTTPStatus.OK, {
                "ok": True, "status": "done", "ssh_user": os.environ.get("USERNAME") or getpass.getuser(), "hostname": platform.node(),
                "ssh_port": 22, "ssh_host_key": self._host_key(), "program": bool(getattr(sys, "frozen", False)),
            }
        status = {"choosing": "awaiting_confirmation", "asking": "awaiting_confirmation", "locked": "denied"}.get(state, state)
        if self._helper.over and state in ("choosing", "asking", "started"):
            status, said["error"] = "denied", "The window on the handheld was closed."
        out: dict[str, Any] = {"ok": True, "status": status}
        if said.get("error") and status in ("denied", "failed"):
            out["error"] = str(said["error"])
        return HTTPStatus.OK, out

    def handle_cancel(self, body: dict[str, Any], client_ip: str = "") -> tuple[int, dict[str, Any]]:
        if self._is_mine(body):
            self._helper.want("cancel", id=self._session)
            # The computer may ask for a new code right away, and that needs the window to be gone.
            self._helper.wait(lambda s: s.get("state") not in ("started", "choosing"), ANSWER_SECONDS)
        return HTTPStatus.OK, {"ok": True}


# --- The computer ------------------------------------------------------------------------------------------------

_AT_ONCE = 100  # a Mac app may have about 250 connections open
_KNOCK_SECONDS = 1.2
_FORGET_SECONDS = 30.0  # three networks take about 11 seconds


def _who_answers(addresses: list[str], port: int) -> list[str]:
    """Return those of the addresses where something listens on ``port``."""
    found = []
    with selectors.DefaultSelector() as waiting:
        for address in addresses:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setblocking(False)
            try:
                sock.connect_ex((address, port))
                waiting.register(sock, selectors.EVENT_WRITE, address)
            except (OSError, ValueError):
                sock.close()
        end = time.monotonic() + _KNOCK_SECONDS
        while waiting.get_map() and (left := end - time.monotonic()) > 0:
            for key, _ in waiting.select(left):
                sock = key.fileobj  # type: ignore[assignment]
                if sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0:
                    found.append(key.data)
                waiting.unregister(sock)
                sock.close()
        for key in list(waiting.get_map().values()):
            waiting.unregister(key.fileobj)
            key.fileobj.close()  # type: ignore[union-attr]
    return found


def ask_who(address: str, port: int = DEFAULT_PAIR_PORT, timeout: float = 5.0) -> dict[str, Any] | None:
    """Ask what waits at this address. Returns None unless it is a handheld that can be paired now."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # nothing secret is sent here, and the code both screens show proves who it is
    conn = http.client.HTTPSConnection(address, port, timeout=timeout, context=context)
    try:
        conn.request("GET", "/pair/info")
        said = json.loads(conn.getresponse().read(4096))
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        conn.close()
    if not isinstance(said, dict) or said.get("service") != PAIR_SERVICE or said.get("locked"):
        return None
    name = "".join(c for c in str(said.get("name") or "") if c.isprintable()).strip()[:40]
    return {"address": address, "name": name or "Handheld", "needs_pin": said.get("needs_pin") is not False}


def nearby_addresses(own: list[str]) -> list[str]:
    """Return every address next to our own ones, at most three small networks."""
    networks = list(dict.fromkeys(ipaddress.IPv4Network(f"{ip}/24", strict=False) for ip in own))[:3]
    return [str(host) for net in networks for host in net.hosts()]


class Finder:
    """Looks for handhelds for as long as somebody asks for the result."""

    def __init__(self, port: int = DEFAULT_PAIR_PORT, addresses: Callable[[], list[str]] | None = None) -> None:
        self._port = port
        self._addresses = addresses or (lambda: nearby_addresses(own_home_addresses()))
        self._guard = threading.Lock()
        self._asked = 0.0
        self._running = False
        self._rounds = 0
        self._found: dict[str, tuple[float, dict[str, Any]]] = {}

    def look(self) -> dict[str, Any]:
        """Return what was found so far, and go on looking for a little while."""
        with self._guard:
            self._asked = time.monotonic()
            if not self._running:
                self._running, self._rounds = True, 0
                threading.Thread(target=self._run, name="ally-find-handheld", daemon=True).start()
            now = time.monotonic()
            found = [one for seen, one in self._found.values() if now - seen < _FORGET_SECONDS]
            return {"ok": True, "found": sorted(found, key=lambda one: one["name"].lower()), "rounds": self._rounds}

    def _run(self) -> None:
        while True:
            with contextlib.suppress(OSError, ValueError):
                self._round()
            with self._guard:
                self._rounds += 1
                if time.monotonic() - self._asked > 6:
                    self._running = False
                    return
            time.sleep(1.5)

    def _round(self) -> None:
        addresses = self._addresses()
        for start in range(0, len(addresses), _AT_ONCE):
            for address in _who_answers(addresses[start : start + _AT_ONCE], self._port):
                one = ask_who(address, self._port)
                with self._guard:
                    if one is None:
                        self._found.pop(address, None)
                    else:
                        self._found[address] = (time.monotonic(), one)
