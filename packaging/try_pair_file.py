"""Pair with the real Pair-This-Handheld.zip, on one of GitHub's throwaway Windows computers, which plays the handheld.

It does what a person does: open the file, read the address and the PIN, compare the code, and type yes. Then it signs in
over SSH with the new key, and undoes everything again. It changes Windows for real, so it refuses to run anywhere else.

    python packaging/try_pair_file.py Pair-This-Handheld.zip
"""

from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

RULES = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules"


FAILED: list[str] = []


def check(what: str, ok: bool, details: object = "") -> None:
    """Goes on after a failure, so that one run shows everything that is wrong. main() ends with an error then."""
    if not ok:
        FAILED.append(what)
    print(f"ok: {what}" if ok else f"FAILED: {what}. {details}", flush=True)


def what_windows_says() -> str:
    folder = Path(os.environ["ProgramData"]) / "ssh"
    return powershell(
        "Get-Service sshd -ErrorAction SilentlyContinue | Out-String;"
        "Get-WinEvent -LogName OpenSSH/Operational -MaxEvents 12 -ErrorAction SilentlyContinue | ForEach-Object { $_.Message };"
        "Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Service Control Manager'} -MaxEvents 4 -ErrorAction SilentlyContinue"
        f" | ForEach-Object {{ $_.Message }}; icacls '{folder}' '/T' 2>&1 | Out-String"
    )


def powershell(command: str) -> str:
    # GitHub starts this from PowerShell 7. The pairing file has to cope with its list of modules, this question need not.
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, timeout=120, check=False, env=env,
    )
    return done.stdout.strip()


def firewall_rule(name: str) -> str:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, RULES) as key:
            return str(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return ""


class Window:
    """The pairing window of the handheld: what it shows, and what the person types into it."""

    def __init__(self, file: Path) -> None:
        self.shown = ""
        self._lines: queue.Queue[str] = queue.Queue()
        self._program = subprocess.Popen(
            ["cmd.exe", "/d", "/c", str(file)], cwd=file.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1, env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self._program.stdout is not None
        for line in self._program.stdout:
            print(f"   | {line.rstrip()}", flush=True)
            self._lines.put(line)
            if "already has its own SSH settings" in line:  # GitHub's computers come with some
                self.answer("REPLACE")

    def wait_for(self, pattern: str, seconds: float) -> str:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            found = re.search(pattern, self.shown)
            if found:
                return found[1]
            try:
                self.shown += self._lines.get(timeout=1)
            except queue.Empty:
                if self._program.poll() is not None and self._lines.empty():
                    break
        raise RuntimeError(f"the pairing window did not show {pattern}. It ended with {self._program.poll()}.")

    def close(self) -> None:
        """Nothing may stay open after a failure, or GitHub would wait for it."""
        if self._program.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self._program.pid)], capture_output=True, check=False)

    def answer(self, text: str) -> None:
        assert self._program.stdin is not None
        self._program.stdin.write(text + "\n")
        self._program.stdin.flush()

    def ended(self) -> int:
        self.answer("")  # "Press any key to continue"
        return self._program.wait(60)


def pair(base: Path, window: Window) -> None:
    from ally_companion.pairing_wizard import PendingPinPairing

    address = window.wait_for(r"Handheld address : +(\d+\.\d+\.\d+\.\d+)", 600)
    pin = window.wait_for(r"PIN +: +(\d{6})", 30)
    rule = firewall_rule("AllyCompanion-Pairing")
    check("the pairing port is open for the home network only", all(
        part in rule for part in ("|Dir=In|", "|LPort=8766|", "|Profile=Private|", "|RA4=LocalSubnet|", "python.exe|")
    ), rule)
    app = Path(os.environ["LOCALAPPDATA"]) / "AllyCompanion" / "app"
    check("Ally Companion is on the handheld", (app / "src" / "ally_companion" / "__main__.py").is_file(), app)

    pending = PendingPinPairing(handheld_host=address, pin=pin, ssh_dir=base / "ssh")
    code = window.wait_for(r"Verification code: +(\S+)", 60)
    check("both screens show the same code", code == pending.code, (code, pending.code))
    window.answer("yes")
    done = pending.wait(timeout=900)
    window.wait_for("(Pairing finished)", 60)
    check("the pairing window ends well", window.ended() == 0)

    key = Path(str(pending.key_info["key_path"]))
    said = subprocess.run(
        ["ssh.exe", "-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new",
         "-o", f"UserKnownHostsFile={base / 'known_hosts'}", "-o", "ConnectTimeout=20", f"{done['ssh_user']}@{address}", "hostname"],
        capture_output=True, text=True, timeout=60, check=False,
    )
    check("the computer can sign in", said.returncode == 0 and bool(said.stdout.strip()), said.stderr[-600:])
    for _ in range(40):
        if not firewall_rule("AllyCompanion-Pairing"):
            break
        time.sleep(0.5)
    check("the pairing port is closed again", not firewall_rule("AllyCompanion-Pairing"))


def main() -> int:
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("This changes Windows for real, so it only runs on GitHub's own Windows computers.")
    base = Path(tempfile.mkdtemp(prefix="ally_pairing_")).resolve()
    os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(base / "settings")

    powershell("Get-NetConnectionProfile | Set-NetConnectionProfile -NetworkCategory Private")  # as at home
    with zipfile.ZipFile(sys.argv[1]) as zf:
        zf.extractall(base / "Pair-This-Handheld")
    window = Window(base / "Pair-This-Handheld" / "1-Double-Click-To-Pair-Handheld.cmd")
    try:
        pair(base, window)
    except (OSError, RuntimeError, ValueError, LookupError, subprocess.SubprocessError) as exc:
        FAILED.append(repr(exc))
        traceback.print_exc(file=sys.stdout)
    finally:
        window.close()
    if FAILED:
        print("What Windows says about the SSH server:\n" + what_windows_says(), flush=True)

    undo = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "setup" / "Undo-Handheld-Remote.ps1")],
        capture_output=True, text=True, timeout=300, check=False,
    )
    check("it can be undone", undo.returncode == 0, undo.stderr[-600:])
    if FAILED:
        print("WHAT FAILED\n" + "\n".join(FAILED), flush=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
