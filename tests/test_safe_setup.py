"""Setting up a handheld must not help a harmful program that already runs there to get more rights."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from ally_companion.features.playtime_tracker import TASK_NAME
from ally_companion.pairing_wizard import (
    _build_local_app_install_ps1,
    checked_script_command,
)
from ally_companion.transport.ssh import (
    _PS_RESOLVE_PYTHON,
    SshTransport,
    _build_remote_python_tokens,
)

ROOT = Path(__file__).resolve().parents[1]
KEY = "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + b"\x07" * 32).decode() + " test@pc"
PLANTED = "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + b"\x09" * 32).decode() + " planted"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    assert POWERSHELL is not None
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=90, check=False,
    )


@unittest.skipUnless(POWERSHELL, "needs PowerShell")
class ApprovedScriptTests(unittest.TestCase):
    # The curly quote comes back as its number, because Windows computers print it in different encodings.
    SCRIPT = (
        "#Requires -Version 5.1\nparam([string]$Name = '', [switch]$Go)\n"
        "$Name = $Name.Replace([string][char]0x2019, '<2019>')\n\"RAN $Name $Go\"\nexit 7\n"
    )

    def _call(self, change: str = "", *, before: bool = False) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "it's a setup.ps1"
            script.write_bytes((change if before else self.SCRIPT).encode())
            command = checked_script_command(script, self.SCRIPT.encode(), "-Name", "it's \u2019; $(1+1) \"x\"", "-Go")
            if change:
                script.write_bytes(change.encode())
            return _run("-OutputFormat", "Text", "-EncodedCommand", command)

    def test_it_runs_with_its_values_and_its_own_exit_code(self) -> None:
        out = self._call()
        self.assertEqual(out.returncode, 7, out.stderr)
        self.assertIn("RAN it's <2019>; $(1+1) \"x\" True", out.stdout)

    def test_a_script_changed_while_windows_asks_does_not_run(self) -> None:
        for before in (False, True):  # also when it was changed before the question
            out = self._call("'HARMFUL'", before=before)
            self.assertNotEqual(out.returncode, 0)
            self.assertNotIn("HARMFUL", out.stdout + out.stderr)
            self.assertIn("changed by another program", re.sub(r"\s+", " ", out.stdout + out.stderr))


@unittest.skipUnless(POWERSHELL, "needs PowerShell")
class PreparedFolderTests(unittest.TestCase):
    def _setup(self, root: Path, sshd_there: bool, others_can_change_it: bool = False) -> tuple[Path, str]:
        ssh = root / "ProgramData" / "ssh"
        ssh.mkdir(parents=True)
        (ssh / "administrators_authorized_keys").write_text(PLANTED + "\n", encoding="ascii")
        (ssh / "sshd_config").write_text("PasswordAuthentication yes\n", encoding="ascii")
        if others_can_change_it:
            (ssh / "_sandbox_others_can_change_it").touch()
        service = {"existed": sshd_there, "status": "Running" if sshd_there else "NotInstalled", "start_type": "Automatic"}
        (ssh / "_sandbox_sshd_service.json").write_text(json.dumps(service), encoding="ascii")
        out = _run(
            "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "setup" / "Setup-Handheld-Remote.ps1"), "-SandboxRoot", str(root),
            "-AuthorizedPublicKey", KEY, "-AllowedUser", "Player", "-ReplaceExistingConfig",
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        return ssh, out.stdout

    def test_a_key_in_a_folder_that_no_server_used_cannot_sign_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ssh, said = self._setup(Path(tmp), sshd_there=False)
            self.assertEqual((ssh / "administrators_authorized_keys").read_text(encoding="utf-8").split("\n")[0].strip(), KEY)
            self.assertNotIn("planted", (ssh / "administrators_authorized_keys").read_text(encoding="utf-8"))
            kept = [p for p in ssh.parent.iterdir() if p != ssh]
            self.assertEqual(len(kept), 1)
            self.assertIn("planted", (kept[0] / "administrators_authorized_keys").read_text(encoding="utf-8"))
            self.assertIn(kept[0].name, said)

    def test_after_a_setup_that_stopped_halfway_a_planted_key_still_cannot_sign_in(self) -> None:
        # The server is there by then, but the folder still belongs to whoever made it.
        with tempfile.TemporaryDirectory() as tmp:
            ssh, said = self._setup(Path(tmp), sshd_there=True, others_can_change_it=True)
            self.assertNotIn("planted", (ssh / "administrators_authorized_keys").read_text(encoding="utf-8"))
            self.assertIn("could be changed by any program here", said)
            self.assertNotIn("already accepted", said)
            # Windows' own settings allow passwords, so the server must not come back without the old folder.
            self.assertEqual(self._undo(Path(tmp)), {"existed": True, "status": "Stopped", "start_type": "Disabled"})

    def _undo(self, root: Path) -> dict[str, object]:
        out = _run("-ExecutionPolicy", "Bypass", "-File", str(ROOT / "setup" / "Undo-Handheld-Remote.ps1"), "-SandboxRoot", str(root))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads((root / "ProgramData" / "ssh" / "_sandbox_sshd_service.json").read_text(encoding="utf-8-sig"))

    def test_undo_does_not_restore_what_any_program_could_have_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ssh, _ = self._setup(Path(tmp), sshd_there=True)
            (ssh / "_sandbox_others_can_change_it").touch()
            (ssh / "ally_companion_ssh_state.json").write_text("not a record", encoding="ascii")
            (ssh / "sshd_config.ally_companion.bak").write_text("PasswordAuthentication yes\n", encoding="ascii")
            self.assertEqual(self._undo(Path(tmp)), {"existed": True, "status": "Stopped", "start_type": "Disabled"})
            self.assertFalse((ssh / "_sandbox_firewall.json").exists())
            self.assertNotIn("PasswordAuthentication yes", (ssh / "sshd_config").read_text(encoding="utf-8"))

    def test_undo_turns_the_playtime_helper_off_and_keeps_what_it_counted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._setup(Path(tmp), sshd_there=True)
            folder = Path(tmp) / ".ally-companion" / "playtime"
            folder.mkdir(parents=True)
            for name in ("helper.py", "sessions.jsonl", "state.json"):
                (folder / name).write_text(name, encoding="ascii")
            self._undo(Path(tmp))
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["sessions.jsonl", "state.json"])

    @unittest.skipIf(sys.platform == "win32", "links need more rights there")
    def test_undo_follows_no_link_to_the_playtime_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._setup(Path(tmp), sshd_there=True)
            other = Path(tmp) / "other"
            other.mkdir()
            (other / "helper.py").write_text("not ours", encoding="ascii")
            (Path(tmp) / ".ally-companion").mkdir(exist_ok=True)
            (Path(tmp) / ".ally-companion" / "playtime").symlink_to(other, target_is_directory=True)
            self._undo(Path(tmp))
            self.assertTrue((other / "helper.py").exists())

    def test_undo_knows_the_name_of_the_playtime_task(self) -> None:
        script = (ROOT / "setup" / "Undo-Handheld-Remote.ps1").read_text(encoding="utf-8")
        self.assertIn(f"$PlaytimeTask = '{TASK_NAME}'", script)
        self.assertIn("Unregister-ScheduledTask -TaskName $PlaytimeTask -Confirm:$false", script)

    @unittest.skipUnless(sys.platform == "win32", "reads real Windows permissions")
    def test_it_recognizes_folders_that_only_administrators_can_change(self) -> None:
        script = (ROOT / "setup" / "Setup-Handheld-Remote.ps1").read_text(encoding="utf-8")
        start = script.index("function Test-IsAdminOnly")
        check = script[start:script.index("function New-AdminOnlyFolder")]
        with tempfile.TemporaryDirectory() as tmp:
            for path, expected in (
                (r"C:\Windows\System32", True), (r"C:\Windows\System32\cmd.exe", True), (r"C:\ProgramData", False),
                (tmp, False), (r"C:\Documents and Settings", False), (tmp + r"\missing", False),
            ):
                out = _run("-Command", f"{check}\nTest-IsAdminOnly '{path}'")
                self.assertEqual(out.stdout.strip(), str(expected), (path, out.stderr))

    @unittest.skipUnless(sys.platform == "win32", "makes a folder with real Windows permissions")
    def test_a_new_folder_never_takes_over_one_that_is_already_there(self) -> None:
        script = (ROOT / "setup" / "Setup-Handheld-Remote.ps1").read_text(encoding="utf-8")
        functions = script[script.index("function Test-IsAdminOnly"):script.index("function Resolve-HandheldSshDir")]
        with tempfile.TemporaryDirectory() as tmp:
            made, taken = Path(tmp) / "made", Path(tmp) / "taken"
            taken.mkdir()
            out = _run("-Command", (
                f"{functions}\ntry {{ New-AdminOnlyFolder '{made}' }} catch {{ if (\"$_\" -match 'owner') {{ 'NO RIGHTS'; exit }}; throw }}\n"
                f"Test-IsAdminOnly '{made}'\ntry {{ New-AdminOnlyFolder '{taken}'; 'TOOK IT' }} catch {{ 'refused' }}\n"
                f"Remove-Item -LiteralPath '{made}'"
            ))
            if "NO RIGHTS" in out.stdout:
                self.skipTest("only an administrator can make such a folder")
            self.assertEqual(out.stdout.split(), ["True", "refused"], out.stderr)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["taken"])

    def test_an_empty_folder_is_not_reported_as_an_old_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ssh = Path(tmp) / "ProgramData" / "ssh"
            ssh.mkdir(parents=True)
            out = _run(
                "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "setup" / "Setup-Handheld-Remote.ps1"),
                "-SandboxRoot", tmp, "-AuthorizedPublicKey", KEY, "-AllowedUser", "Player",
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn("already there", out.stdout)
            self.assertEqual([p.name for p in ssh.parent.iterdir()], ["ssh"])

    def test_keys_of_a_server_in_use_stay_and_are_mentioned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ssh, said = self._setup(Path(tmp), sshd_there=True)
            keys = (ssh / "administrators_authorized_keys").read_text(encoding="utf-8")
            self.assertIn(PLANTED, keys)
            self.assertIn(KEY, keys)
            self.assertIn("already accepted 1 other key", said)


class TextTests(unittest.TestCase):
    def test_scripts_that_run_as_administrator_use_nothing_from_the_users_folders(self) -> None:
        for name in ("Setup-Handheld-Remote", "Undo-Handheld-Remote", "Setup-Handheld-Mobile", "Undo-Handheld-Mobile"):
            text = (ROOT / "setup" / f"{name}.ps1").read_text(encoding="utf-8")
            self.assertIn("$env:PSModulePath = ", text, name)
            self.assertNotRegex(text, r"&\s*winget\b", name)
        text = _build_local_app_install_ps1("1.0.0", "")
        self.assertIn('$env:PSModulePath = "$PSHOME\\Modules;$env:SystemRoot\\System32\\WindowsPowerShell\\v1.0\\Modules;', text)

    def test_the_servers_own_keys_are_handed_over_before_it_starts(self) -> None:
        """Without this, the server never starts on a handheld that did not have it before."""
        text = (ROOT / "setup" / "Setup-Handheld-Remote.ps1").read_text(encoding="utf-8")
        steps = [text.index(step) for step in ("& $KeygenExe -A", "Protect-HostKeys $SshDir", "& $SshdExe -t", "Restart-Service sshd\n\n")]
        self.assertEqual(steps, sorted(steps))

    @unittest.skipUnless(sys.platform == "win32", "runs Windows' own PowerShell")
    def test_only_the_servers_keys_are_changed(self) -> None:
        text = (ROOT / "setup" / "Setup-Handheld-Remote.ps1").read_text(encoding="utf-8")
        function = text[text.index("function Protect-HostKeys"):text.index("function Resolve-HandheldSshDir")]
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("ssh_host_rsa_key", "ssh_host_rsa_key.pub", "administrators_authorized_keys", "sshd_config"):
                (Path(tmp) / name).write_text("x", encoding="ascii")
            script = Path(tmp) / "run.ps1"
            stand_in = "function icacls { \"$(Split-Path -Leaf $args[0]) $($args[1..9] -join ' ')\" | Out-Host; $global:LASTEXITCODE = 0 }"
            script.write_text(f"{stand_in}\n{function}\nProtect-HostKeys '{tmp}'\n", encoding="ascii")
            out = _run("-ExecutionPolicy", "Bypass", "-File", str(script))
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        self.assertEqual([line.strip() for line in out.stdout.splitlines() if line.strip()], [
            "ssh_host_rsa_key /setowner *S-1-5-18", "ssh_host_rsa_key /reset",
            "ssh_host_rsa_key /inheritance:r /grant *S-1-5-18:(F) /grant *S-1-5-32-544:(F)",
            "ssh_host_rsa_key.pub /setowner *S-1-5-18", "ssh_host_rsa_key.pub /reset",
        ])

    @unittest.skipUnless(sys.platform == "win32", "runs Windows' own PowerShell")
    def test_the_app_is_unpacked_even_when_another_command_list_comes_along(self) -> None:
        """PowerShell 7 passes the list of its own commands on. Its Expand-Archive cannot run in Windows' PowerShell."""
        with tempfile.TemporaryDirectory() as tmp:
            home, bundle = Path(tmp) / "it's home", Path(tmp) / "app.zip"
            module = Path(tmp) / "modules" / "Microsoft.PowerShell.Archive"
            module.mkdir(parents=True)
            home.mkdir()
            (module / "Microsoft.PowerShell.Archive.psm1").write_text("function Expand-Archive { throw 'WRONG ONE' }", encoding="ascii")
            with zipfile.ZipFile(bundle, "w") as zf:
                zf.writestr("src/ally_companion/__main__.py", "print(1)")
            script = Path(tmp) / "install.ps1"
            script.write_text(_build_local_app_install_ps1("9.9.9", hashlib.sha256(bundle.read_bytes()).hexdigest()), encoding="utf-8")
            wrong = {"PSModulePath": f"{module.parent};{os.environ.get('PSModulePath', '')}"}
            with mock.patch.dict(os.environ, {**wrong, "LOCALAPPDATA": str(home), "USERPROFILE": str(home)}):
                for _again in range(2):
                    out = _run("-ExecutionPolicy", "Bypass", "-File", str(script), "-BundlePath", str(bundle))
                    self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            app = home / "AllyCompanion" / "app"
            self.assertEqual((app / "src" / "ally_companion" / "__main__.py").read_text(encoding="utf-8"), "print(1)")
            self.assertEqual(json.loads((app / "installed_version.json").read_text(encoding="utf-8"))["version"], "9.9.9")

    def test_the_installer_starts_nothing_from_a_folder_others_can_change(self) -> None:
        text = _build_local_app_install_ps1("1.0.0", "ab" * 32)
        self.assertNotIn("powershell.exe", text)
        self.assertNotIn("install_windows_shortcut", text)
        self.assertEqual(text.count("$BundlePath)"), 3)  # is it given, is it there, and read once
        self.assertIn("ComputeHash($Bundle)", text)
        self.assertIn("MemoryStream(,$Bundle)", text)

    def test_the_connection_starts_programs_without_looking_in_the_start_folder(self) -> None:
        for exe in ("python", r"C:\Python312\python.exe", r"C:\Program Files\Python312\python.exe"):
            for script in (None, "print(1)"):
                command = " ".join(_build_remote_python_tokens(exe, inline_script=script))
                self.assertTrue(command.startswith("C:\\Windows\\System32\\cmd.exe "), command)
                self.assertIn("NoDefaultCurrentDirectoryInExePath=1&", command)
                self.assertIn(" -I -X utf8 -u ", command)
        with mock.patch("ally_companion.transport.ssh._run_ssh_text", side_effect=OSError("stop here")) as run:
            SshTransport(host="192.168.1.45").run_powershell("1")
        sent = run.call_args.args[0]
        self.assertIn(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", sent)
        script = base64.b64decode(sent[-1]).decode("utf-16-le")
        self.assertIn('$env:PSModulePath = "$PSHOME\\Modules;$env:ProgramFiles\\WindowsPowerShell\\Modules"\n', script)
        self.assertEqual(_PS_RESOLVE_PYTHON.count(" -I -c "), _PS_RESOLVE_PYTHON.count(" -c "))  # every Python it tries starts with -I

    @unittest.skipUnless(sys.platform == "win32", "runs the Windows command line")
    def test_files_planted_in_the_start_folder_do_not_run(self) -> None:
        script = "import json, sys; print('fine', sys.flags.isolated, 'caf\u00e9')"
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in (("python.bat", "@echo PLANTED"), ("json.py", "print('PLANTED')"), ("cmd.bat", "@echo PLANTED")):
                (Path(tmp) / name).write_text(text, encoding="ascii")
            env = {**os.environ, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}
            for exe in ("python", sys.executable):
                for inline in (None, script):
                    command = _build_remote_python_tokens(exe, inline_script=inline)[0]
                    out = subprocess.run(
                        f'cmd.exe /d /c {command}', input=None if inline else script, cwd=tmp, env=env,
                        stdin=subprocess.DEVNULL if inline else None, capture_output=True, encoding="utf-8", check=False,
                    )
                    self.assertEqual(out.stdout.strip(), "fine 1 caf\u00e9", (command[:120], out.stderr))

    def test_every_part_for_the_mac_has_an_exact_version_and_a_checksum(self) -> None:
        folder = ROOT / "src" / "ally_companion" / "mac_parts"
        text = (folder / "wheels.txt").read_text(encoding="utf-8") + (folder / "source.txt").read_text(encoding="utf-8")
        parts = re.findall(r"(?m)^[a-z].*(?:\n    .*)*", text)
        for part in parts:
            self.assertRegex(part, r"^[\w.-]+==[\w.]+")
            self.assertRegex(part, r"--hash=sha256:[0-9a-f]{64}")
        names = {re.split("==", p)[0] for p in parts}
        self.assertLessEqual({"pywebview", "cryptography", "py7zr", "segno", "proxy-tools", "setuptools"}, names)
        # Newer versions have no ready-made build for Intel Macs, and one missing part would leave them without all.
        lines = [p.splitlines()[0] for p in parts if p.startswith("cryptography==")]
        self.assertEqual(len(lines), 2)
        self.assertTrue(any("platform_machine == 'x86_64' and sys_platform == 'darwin'" in line for line in lines), lines)
        used = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py"))
        self.assertNotRegex(used, r"x509\.verification|pkcs7_decrypt")  # what is known to be wrong in that older version


if __name__ == "__main__":
    unittest.main()
