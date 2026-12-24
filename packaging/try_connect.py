"""Connect a handheld the new way, on one of GitHub's throwaway Windows computers, which plays both sides.

It installs the real Ally-Companion-Setup.exe, chooses "Connect It to My Computer" in the open app, lets the computer's
side look for it, presses the right code in the real window, and signs in over SSH. From then on the installed program
does all the work, without Python. Then it undoes everything. It changes Windows for real, so it refuses to run anywhere
else.

    python packaging/try_connect.py Ally-Companion-Setup.exe
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from try_pair_file import FAILED, ROOT, check, firewall_rule, powershell, what_windows_says

# Clicks like a person: a press that a program only simulates is ignored while another window is the active one.
PRESS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -Namespace Try -Name Mouse -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[DllImport("user32.dll")] public static extern void mouse_event(uint what, uint x, uint y, uint data, IntPtr more);
'@
$name = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, 'WANTED')
function Find-Button {
    try { return [System.Windows.Automation.AutomationElement]::RootElement.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $name) } catch { return $null }
}
$end = (Get-Date).AddSeconds(40)
$shown = ''
$clicks = 0
while ((Get-Date) -lt $end) {
    $button = Find-Button
    if (-not $button) {
        if ($clicks) { "pressed after $clicks"; $shown; exit 0 }
        Start-Sleep -Milliseconds 300
        continue
    }
    try {
        if (-not $shown) {
            $window = [System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($button)
            $all = $window.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
            $shown = @($all | ForEach-Object { $_.Current.Name }) -join "`n"
        }
        $place = $button.Current.BoundingRectangle
        $null = [Try.Mouse]::SetCursorPos([int]($place.X + $place.Width / 2), [int]($place.Y + $place.Height / 2))
        Start-Sleep -Milliseconds 200
        [Try.Mouse]::mouse_event(2, 0, 0, 0, [IntPtr]::Zero)
        [Try.Mouse]::mouse_event(4, 0, 0, 0, [IntPtr]::Zero)
        $clicks++
    } catch { [Console]::Error.WriteLine("$_") }
    Start-Sleep -Milliseconds 1500
}
"not pressed, clicks: $clicks, place: $place"
$shown
"""


def until(what: str, done: Callable[[], Any], seconds: float) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := done():
            return found
        time.sleep(0.5)
    raise RuntimeError(f"waited {seconds:.0f} seconds for {what}")


def press(name: str) -> list[str]:
    """Click a button in the window of the handheld, and return every text that window showed."""
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Sta", "-Command", PRESS.replace("WANTED", name)],
        capture_output=True, text=True, timeout=120, check=False, env=env,
    )
    said = done.stdout.strip().splitlines()
    check(f"the button {name} can be clicked, and its window closes", said[:1] != [] and said[0].startswith("pressed"), (said, done.stderr[-900:]))
    return said[1:]


class App:
    """The installed app with its page, used like a person's browser would."""

    def __init__(self, exe: Path, base: Path) -> None:
        said = base / "app.txt"
        with said.open("w") as out:
            self.program = subprocess.Popen([str(exe), "web", "--app"], cwd=exe.parent, stdout=out, stderr=out)
        link = until("the app to open", lambda: re.findall(r"one-time link: (\S+)", said.read_text()), 90)[-1]
        time.sleep(3)
        jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        self._web = urllib.request.build_opener(urllib.request.ProxyHandler({}), jar)
        self._web.open(link).read()
        self._root = link.split("/launch")[0]
        token = re.search(r"const TOKEN = (.*?);", self._web.open(self._root + "/").read().decode())
        assert token is not None
        self._headers = {"X-Ally-Token": json.loads(token[1]), "Content-Type": "application/json"}

    def call(self, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        return json.loads(self._web.open(urllib.request.Request(self._root + path, headers=self._headers, data=data)).read())

    def stage(self, *wanted: str, seconds: float = 90) -> dict[str, Any]:
        def there() -> dict[str, Any] | None:
            now: dict[str, Any] = self.call("/api/connect/handheld")
            if now["stage"] == "stopped" and "stopped" not in wanted:
                raise RuntimeError(f"it stopped: {now['problem']}")
            return now if now["stage"] in wanted else None

        found: dict[str, Any] = until(f"the stage {wanted}", there, seconds)
        return found

    def close(self) -> None:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.program.pid)], capture_output=True, check=False)


def connect(app: App, exe: Path, base: Path) -> None:
    from ally_companion import provisioning
    from ally_companion.connect import Finder
    from ally_companion.features.snapshot import collect_overview_snapshot
    from ally_companion.pairing_wizard import PendingPinPairing
    from ally_companion.safety import SafetyViolationError
    from ally_companion.transport import ssh

    networks = app.call("/api/connect/networks")["networks"]
    check("the app sees that Windows calls the network public", bool(networks) and all(n["public"] for n in networks), networks)
    app.call("/api/connect/handheld/start", {"home": [networks[0]["index"]]})
    now = app.stage("waiting")
    category = powershell(f"(Get-NetConnectionProfile -InterfaceIndex {networks[0]['index']}).NetworkCategory")
    check("the network called home is private now", category == "Private", category)
    rule = firewall_rule("AllyCompanion-Pairing")
    check("the port is open for the home network and this program only", all(
        part.lower() in rule.lower() for part in ("|Dir=In|", "|LPort=8766|", "|Profile=Private|", "|RA4=LocalSubnet|", f"|App={exe}|")
    ), rule)

    finder = Finder()
    found = until("the computer to find the handheld", lambda: finder.look()["found"], 60)
    check("the computer finds the handheld by its name", found[0]["name"] == now["name"] and not found[0]["needs_pin"], (found, now))
    address = found[0]["address"]

    refused = PendingPinPairing(handheld_host=address, pin="", needs_pin=False, ssh_dir=base / "ssh")
    app.stage("choose")
    press("None of these")
    try:
        refused.wait(30)
        check("None of these lets nobody in", False)
    except SafetyViolationError as exc:
        check("None of these lets nobody in", "refused" in str(exc), exc)

    old = PendingPinPairing(handheld_host=address, pin="", needs_pin=False, ssh_dir=base / "ssh")
    app.stage("choose")
    old.cancel()  # "New Code" on the computer
    pending = PendingPinPairing(handheld_host=address, pin="", needs_pin=False, ssh_dir=base / "ssh")
    app.stage("choose")
    shown = press(pending.code)
    codes = [text for text in shown if re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", text)]
    check("the window shows three codes, with the right one", len(set(codes)) == 3 and pending.code in codes, shown)
    if app.stage("setting_up", "replace", "connected", seconds=900)["stage"] == "setting_up":
        app.stage("replace", "connected", seconds=900)
    if app.call("/api/connect/handheld")["stage"] == "replace":  # GitHub's computers come with settings of their own
        press("Replace them")
    done = pending.wait(900)
    check("the computer hears that it is connected", done["status"] == "done" and bool(done["ssh_host_key"]) and done["program"], done)
    app.stage("connected")
    until("the firewall rule to go", lambda: not firewall_rule("AllyCompanion-Pairing"), 60)
    print("ok: the port is closed again", flush=True)

    # As on a handheld without Python: neither the name nor the search may find the one of this computer.
    real = ssh._build_remote_python_tokens
    ssh._build_remote_python_tokens = lambda name, **more: real("no-python-here" if name == "python" else name, **more)
    ssh._PS_RESOLVE_PYTHON = "$ErrorActionPreference = 'SilentlyContinue'\n#" + ssh._PS_RESOLVE_PYTHON.partition("# The installed app can do")[2]
    link = ssh.SshTransport(host=address, ssh_user=done["ssh_user"], ssh_key=str(pending.key_info["key_path"]))
    ran = link.run_python("import sys; print(sys.executable, sys.flags.isolated)", timeout=90)
    check("over SSH, the installed program does the work of Python", "AllyCompanion.exe 1" in ran.stdout, (ran.stdout, ran.stderr[-600:]))
    sent, back = base / "sent.bin", base / "back.bin"
    sent.write_bytes(os.urandom(3_000_000))
    link.upload_file(sent, str(base / "there.bin"))
    link.download_file(str(base / "there.bin"), back)
    check("a file gets there and back unchanged", back.read_bytes() == sent.read_bytes())
    seen = collect_overview_snapshot(link)
    check("the overview can be read", bool((seen.get("environment") or {}).get("volumes")), str(seen)[:600])
    status = provisioning.inspect_handheld_local_app_status(link)
    check("the installed app is found and up to date", status["installed_by"] == "setup" and status["up_to_date"], status)


def main() -> int:
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("This changes Windows for real, so it only runs on GitHub's own Windows computers.")
    base = Path(tempfile.mkdtemp(prefix="ally_connect_try_")).resolve()
    os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(base / "settings")
    powershell("Get-NetConnectionProfile | Set-NetConnectionProfile -NetworkCategory Public")  # as after the first sign-in
    subprocess.run(
        [str(Path(sys.argv[1]).resolve()), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", "/MERGETASKS=!updatecheck"],
        check=True, timeout=300,
    )
    exe = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ally Companion" / "AllyCompanion.exe"
    app = None
    try:
        app = App(exe, base)
        connect(app, exe, base)
    except (OSError, RuntimeError, ValueError, LookupError, subprocess.SubprocessError) as exc:
        FAILED.append(repr(exc))
        traceback.print_exc(file=sys.stdout)
    finally:
        if app is not None:
            app.close()
    if FAILED:
        print("What Windows says about the SSH server:\n" + what_windows_says(), flush=True)
    undo = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(exe.parent / "_internal" / "setup" / "Undo-Handheld-Remote.ps1")],
        capture_output=True, text=True, timeout=300, check=False,
    )
    check("it can be undone with the installed script", undo.returncode == 0, undo.stderr[-600:])
    subprocess.run([str(exe.parent / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=120, check=False)
    if FAILED:
        print("WHAT FAILED\n" + "\n".join(FAILED), flush=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    raise SystemExit(main())
