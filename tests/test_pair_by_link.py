"""Pairing without a USB drive: the same file for everyone, a PIN on the handheld, and the same code on both screens."""

from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from ally_companion import pairing_wizard as pairing
from ally_companion import updates
from ally_companion.web import ui

ROOT = Path(__file__).resolve().parents[1]


def _files() -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(pairing.build_pin_pairing_bundle(ROOT))) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


class PairingFileTests(unittest.TestCase):
    def test_it_is_the_same_for_everyone_and_holds_no_key(self) -> None:
        self.assertEqual(pairing.build_pin_pairing_bundle(ROOT), pairing.build_pin_pairing_bundle(ROOT))
        files = _files()
        self.assertEqual(set(files), {
            "1-Double-Click-To-Pair-Handheld.cmd", "Pair-With-PIN.ps1", "Setup-Handheld-Remote.ps1",
            "Install-Handheld-LocalApp.ps1", "parts.txt", "AllyCompanion-LocalApp.zip",
        })
        for name, data in files.items():
            if not name.endswith(".zip"):
                self.assertNotRegex(data, rb"ssh-ed25519 +AAAA", name)
                self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), name)
                data.decode("ascii")  # Windows PowerShell reads files without a mark as an old character set

    def test_what_it_downloads_has_exact_versions_and_checksums(self) -> None:
        files = _files()
        parts = re.findall(r"(?m)^[a-z].*(?:\n    .*)*", files["parts.txt"].decode().replace("\r", ""))
        self.assertEqual({p.split("==")[0] for p in parts}, {"cryptography", "cffi", "pycparser", "typing-extensions"})
        for part in parts:
            self.assertRegex(part, r"--hash=sha256:[0-9a-f]{64}")
        self.assertIn("--require-hashes", files["Pair-With-PIN.ps1"].decode())

    def test_the_window_that_runs_the_app_has_no_special_rights(self) -> None:
        script = _files()["Pair-With-PIN.ps1"].decode()
        self.assertEqual(script.count("RunAs"), 1)
        asked = next(line for line in script.splitlines() if "$helperArgs =" in line)
        self.assertIn("$SetupScript", asked)
        self.assertNotIn("net session", _files()["1-Double-Click-To-Pair-Handheld.cmd"].decode())
        setup = _files()["Setup-Handheld-Remote.ps1"].decode()
        rule = setup[setup.index("function Open-ForPinPairing"):setup.index("if ($ShowResult)")]
        for part in ("-Profile Private", "-RemoteAddress LocalSubnet", "-Program $PythonPath", "Wait-Process -Id $PairingWindow", "} finally {"):
            self.assertIn(part, rule)
        self.assertIn("AllyCompanion-Pairing", (ROOT / "setup" / "Undo-Handheld-Remote.ps1").read_text(encoding="utf-8"))

    def test_every_release_has_it_and_the_wizard_says_where(self) -> None:
        self.assertIn("python packaging/build_pair_file.py dist/release", (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
        page = ui.render_console_html("t")
        self.assertIn(f">{updates.PAIR_PAGE}<", page)
        self.assertNotIn("__PAIR_PAGE__", page)
        self.assertEqual("https://" + updates.PAIR_PAGE, updates.DOWNLOAD_PAGE)
        self.assertLess(page.index('id="pinPairCodeInput"'), page.index('id="usbPairing"'))
        self.assertLess(page.index('id="usbPairing"'), page.index('id="wizDownloadZipBtn"'))
        self.assertIn(updates.DOWNLOAD_PAGE, (ROOT / "docs/GETTING_STARTED.md").read_text(encoding="utf-8"))

    @unittest.skipUnless(sys.platform == "win32", "needs Windows")
    def test_the_pairing_window_from_start_to_end(self) -> None:
        """Windows itself is played by stand-ins, so nothing on this computer changes."""
        files = _files()
        stand_ins = r"""
$global:asked = 0
function Get-NetConnectionProfile {
    [pscustomobject]@{ Name = 'Virtual'; InterfaceIndex = 3; InterfaceAlias = 'vEthernet (x)'; NetworkCategory = 'Public'; IPv4Connectivity = 'Internet' }
    if ($env:STUB_SECOND) { [pscustomobject]@{ Name = 'Home'; InterfaceIndex = 8; InterfaceAlias = 'Wi-Fi'; NetworkCategory = 'Private'; IPv4Connectivity = 'Internet' } }
    if ($env:STUB_PUBLIC -and ($env:STUB_STAYS_PUBLIC -or $global:asked -eq 0)) { [pscustomobject]@{ Name = 'Cafe'; InterfaceIndex = 7; NetworkCategory = 'Public'; IPv4Connectivity = 'Internet' } } }
function Read-Host { $global:asked = 1; "$env:STUB_ANSWER" }
function Start-Process { param($FilePath, $ArgumentList, $Verb, $WindowStyle, [switch]$PassThru)
    if ($env:STUB_DECLINE) { throw 'declined' }
    Write-Host "ASKED $Verb $ArgumentList"; [pscustomobject]@{ HasExited = [bool]$env:STUB_NO_PYTHON } }
function Get-ItemProperty { if (-not $env:STUB_NO_PYTHON) { [pscustomobject]@{ 'AllyCompanion-Pairing' = 'v2.33|Action=Allow|Dir=In|App=%STUB_PYTHON%|Name=x|' } } }
function Fake-Python { Write-Host "PYTHON $args"; Write-Host "PATH $env:PYTHONPATH"; $global:LASTEXITCODE = 0 }
& "$PSScriptRoot\Pair-With-PIN.ps1" -Port 8799
exit $LASTEXITCODE
"""

        def run(**env: str) -> tuple[int, str]:
            with tempfile.TemporaryDirectory() as tmp:
                here = Path(tmp)
                (here / "Pair-With-PIN.ps1").write_bytes(files["Pair-With-PIN.ps1"])
                (here / "Install-Handheld-LocalApp.ps1").write_text("'APP ADDED'", encoding="ascii")
                (here / "run.ps1").write_text(stand_ins, encoding="ascii")
                out = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(here / "run.ps1")],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90, check=False,
                    env={**os.environ, "STUB_PYTHON": "Fake-Python", **env},
                )
                return out.returncode, out.stdout + out.stderr

        code, text = run()
        self.assertEqual(code, 0, text)
        self.assertRegex(text, r"ASKED RunAs .*Setup-Handheld-Remote\.ps1. -InstallPython -PairingWindow \d+ -PairingPort 8799")
        self.assertRegex(text, r"PYTHON -I -m pip .*--only-binary :all: .*--require-hashes .*-r .*parts\.txt")
        self.assertIn("PYTHON -m ally_companion pair-host --port 8799 --keep-going", text)
        self.assertRegex(text, r"PATH .*AllyCompanion\\app\\src;.*\\parts")
        self.assertLess(text.index("APP ADDED"), text.index("pair-host"))

        code, text = run(STUB_PUBLIC="1")
        self.assertEqual(code, 0, text)
        self.assertIn("network 'Cafe' as Public", text)
        self.assertIn("Nothing was changed.", text)
        self.assertNotIn("-HomeNetwork", text)
        code, text = run(STUB_PUBLIC="1", STUB_ANSWER="yes")
        self.assertEqual(code, 0, text)
        self.assertIn("-PairingPort 8799 -HomeNetworks NyBDYWZl", text)  # "7 Cafe"
        self.assertNotIn("still a Public network", text)
        code, text = run(STUB_PUBLIC="1", STUB_ANSWER="yes", STUB_STAYS_PUBLIC="1")
        self.assertEqual(code, 0, text)
        self.assertIn("'Cafe' is still a Public network", text)
        code, text = run(STUB_PUBLIC="1", STUB_SECOND="1")
        self.assertEqual(code, 0, text)  # the other network is Private already, so a no to this one is fine
        self.assertNotIn("Nothing was changed.", text)
        for reason, said in ({"STUB_DECLINE": "1"}, "Nothing was changed"), ({"STUB_NO_PYTHON": "1"}, "Python could not be installed"):
            code, text = run(**reason)
            self.assertNotEqual(code, 0, text)
            self.assertIn(said, text)
            self.assertNotIn("pair-host", text)


@unittest.skipUnless(sys.platform == "win32", "needs Windows")
class HomeNetworkTests(unittest.TestCase):
    """A Public network becomes Private only after a yes, and only if it is still the same one."""

    def _run(self, call: str, *, now: str = "Home", change: str = "$global:kind = $NetworkCategory") -> str:
        setup = (ROOT / "setup" / "Setup-Handheld-Remote.ps1").read_text(encoding="utf-8")
        parts = setup[setup.index("function Set-HomeNetwork"):setup.index("function Get-PublicNetworks")]
        # The stand-ins come first, so nothing on this computer changes.
        script = f"""
$ErrorActionPreference = 'Stop'
$global:kind = 'Public'
function Get-NetConnectionProfile {{ [pscustomobject]@{{ Name = '{now}'; InterfaceIndex = 7; NetworkCategory = $global:kind }} }}
function Set-NetConnectionProfile {{ param($InterfaceIndex, $NetworkCategory) Write-Host "SET $InterfaceIndex $NetworkCategory"; {change} }}
{parts}
{call}
"""
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "run.ps1"
            file.write_text(script, encoding="utf-8")
            out = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(file)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False,
            )
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        return out.stdout

    def test_only_the_network_that_was_asked_about(self) -> None:
        self.assertEqual(self._run("Set-HomeNetwork 7 'Home'").split(), ["SET", "7", "Private", "True"])
        for other in ("Cafe", "home"):
            self.assertEqual(self._run("Set-HomeNetwork 7 'Home'", now=other).split(), ["False"])

    def test_a_change_that_windows_refuses_is_not_called_done(self) -> None:
        for refused in ("throw 'not allowed'", "return"):
            self.assertEqual(self._run("Set-HomeNetwork 7 'Home'; 'GOES ON'", change=refused).split()[-3:], ["False", "GOES", "ON"])

    def test_nobody_there_is_a_no(self) -> None:
        self.assertEqual(self._run("Read-HomeNetworkAnswer 'Home'").split(), ["False"])


class PairingWindowTests(unittest.TestCase):
    def test_a_computer_is_paired_with_what_the_window_shows(self) -> None:
        lines: list[str] = []
        ready = threading.Event()

        def show(*parts: object, **_kw: object) -> None:
            lines.append(" ".join(map(str, parts)))
            if "Leave this window open" in lines[-1]:
                ready.set()

        installed: list[str] = []

        def apply(pubkey: str, _subnet: str, _tailscale: bool, **_kw: object) -> dict[str, object]:
            installed.append(pubkey)
            return {"ssh_user": "Player", "hostname": "ALLY"}

        listener = pairing.TemporaryPinPairingServer
        made: list[pairing.TemporaryPinPairingServer] = []

        def make(**kw: object) -> pairing.TemporaryPinPairingServer:
            made.append(listener(**{**kw, "port": 0}))  # type: ignore[arg-type]
            return made[-1]

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(pairing, "TemporaryPinPairingServer", make),
            mock.patch.object(pairing, "_default_windows_apply_pubkey", apply),
            mock.patch.object(pairing, "own_home_addresses", return_value=["192.168.1.45", "192.168.1.46"]),
            mock.patch("builtins.print", show),
            mock.patch("builtins.input", return_value="yes"),
        ):
            result: list[int] = []
            window = threading.Thread(target=lambda: result.append(
                pairing.run_pairing_window(bind_host="127.0.0.1", port=0, ttl_seconds=60, keep_going=True)))
            window.start()
            self.assertTrue(ready.wait(20))
            text = "\n".join(lines)
            pin = re.search(r"PIN +: +(\d{6})", text)
            assert pin
            self.assertIn("Handheld address :  192.168.1.45", text)
            self.assertIn("try: 192.168.1.46", text)
            pending = pairing.PendingPinPairing(handheld_host="127.0.0.1", pin=pin.group(1), pair_port=made[0].port, ssh_dir=Path(tmp))
            done = pending.wait(timeout=30)
            window.join(40)
        self.assertEqual((result, done["ssh_user"], len(installed)), ([0], "Player", 1))
        self.assertIn(pending.code, "\n".join(lines))
        self.assertIn("Pairing finished", "\n".join(lines))

    def test_a_pin_that_ran_out_is_followed_by_a_new_one(self) -> None:
        for keep_going, answers, windows in (True, [1, 0], 2), (False, [1], 1):
            made: list[mock.Mock] = []

            def make(answers: list[int] = answers, made: list[mock.Mock] = made, **_kw: object) -> mock.Mock:
                made.append(mock.Mock(pin=f"00000{len(made)}", ttl_seconds=300))
                made[-1].serve_until_done.return_value = answers[len(made) - 1]
                return made[-1]

            with (
                mock.patch.object(pairing, "TemporaryPinPairingServer", make),
                mock.patch.object(pairing, "own_home_addresses", return_value=[]),
                mock.patch("builtins.input", return_value=""),
                mock.patch("builtins.print"),
            ):
                out = pairing.run_pairing_window(bind_host="127.0.0.1", port=0, ttl_seconds=300, keep_going=keep_going)
            self.assertEqual((out, len(made)), (answers[-1], windows))


if __name__ == "__main__":
    unittest.main()
