"""Regression tests for the hardware-safety audit: reversible settings, honest verdicts and fail-closed checks."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion import provisioning
from ally_companion.config import CompanionConfig
from ally_companion.discovery.paths import DiscoveredEnvironment
from ally_companion.features import (
    battery,
    capabilities,
    cleaner,
    controller,
    presets,
    rescue,
    startup,
    travel,
)
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from tests.test_wave_c1_battery_startup_rescue import (
    _InMemoryHkcuWinreg,
    _LiveStartupSimTransport,
    _MockTransport,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SETUP = REPO_ROOT / "setup"
APPROVED = startup.HKCU_STARTUP_APPROVED_RUN_SUBKEY
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
ENABLED = bytes([2]) + bytes(11)


def _ps(stdout: str = "", returncode: int = 0, stderr: str = "") -> _MockTransport:
    return _MockTransport(ps_result=CommandResult(returncode, stdout, stderr))


class HibernateAvailabilityTests(unittest.TestCase):
    def test_query_is_true_false_or_unknown(self) -> None:
        cases: list[tuple[CommandResult, bool | None]] = [
            (CommandResult(0, '{"hibernate_available":true}\r\n', ""), True),
            (CommandResult(0, '{"hibernate_available":false}', ""), False),
            (CommandResult(0, '{"hibernate_available":null}', ""), None),
            (CommandResult(0, '{"hibernate_available":"true"}', ""), None),
            (CommandResult(0, "", ""), None),
            (CommandResult(0, "not json", ""), None),
            (CommandResult(1, '{"hibernate_available":true}', "failed"), None),
        ]
        for result, expected in cases:
            with self.subTest(result=result):
                self.assertIs(battery.query_hibernate_available(_MockTransport(ps_result=result)), expected)

    def test_bag_safety_needs_every_input_known_and_good(self) -> None:
        good: dict[str, Any] = {
            "power_button_hibernate": True,
            "rtcwake_dc_index": 0,
            "wake_timers": [],
            "all_schemes_rtcwake_disabled": True,
            "hibernate_available": True,
        }
        self.assertEqual(battery.evaluate_bag_safety(**good)[0], "protected")
        for key, bad_values in {
            "power_button_hibernate": [False],
            "rtcwake_dc_index": [None, 1, 2],
            "wake_timers": [None],
            "all_schemes_rtcwake_disabled": [None, False],
            "hibernate_available": [None, False],
        }.items():
            for bad in bad_values:
                with self.subTest(key=key, bad=bad):
                    self.assertEqual(battery.evaluate_bag_safety(**{**good, key: bad})[0], "attention")

    def test_hibernate_preset_checks_availability_before_any_change(self) -> None:
        script = presets.build_preset_powershell_script("hibernate_on_power_button")
        gate = script.index("$hibAvailable = Get-AllyHibernateAvailable")
        self.assertLess(gate, script.index("powercfg /setdcvalueindex $guid SUB_BUTTONS PBUTTONACTION 2"))
        self.assertIn("if ($null -eq $hibAvailable) { throw", script)
        self.assertIn("if (-not $hibAvailable) { throw", script)


class TravelVerdictTests(unittest.TestCase):
    def _bag_check(self, **overrides: Any) -> str:
        sim = {
            "battery_percent": 90,
            "on_ac": True,
            "pbutton_all_hibernate": True,
            "rtcwake_dc": 0,
            "hibernate_available": True,
            "active_wake_timers": [],
            **overrides,
        }
        from tests.test_wave_bc_capabilities_media_travel import _LocalPythonTransport

        with tempfile.TemporaryDirectory() as tmp:
            tp = _LocalPythonTransport(extra_env={"USERPROFILE": tmp, "ALLY_TRAVEL_SIM_JSON": json.dumps(sim)})
            report = travel.run_travel_readiness_check(tp)
        return next(c["status"] for c in report["checks"] if c["id"] == "bag_safe_sleep_guard")

    def test_unreadable_values_are_never_ready(self) -> None:
        self.assertEqual(self._bag_check(), "ready")
        self.assertEqual(self._bag_check(hibernate_available=False), "action_needed")
        for key in ("hibernate_available", "rtcwake_dc", "active_wake_timers", "pbutton_all_hibernate"):
            with self.subTest(key=key):
                self.assertNotEqual(self._bag_check(**{key: None}), "ready")


class PresetRestoreTests(unittest.TestCase):
    def test_every_script_refuses_a_corrupt_backup_and_replaces_atomically(self) -> None:
        for preset_id in (*presets.PRESET_DEFINITIONS, "restore_windows_defaults"):
            script = presets.build_preset_powershell_script(preset_id)
            with self.subTest(preset=preset_id):
                self.assertIn("is unreadable, so no power settings were changed", script)
                self.assertIn("[System.IO.File]::Replace($tmp, $path", script)
                self.assertNotRegex(script, r"catch\s*\{\s*\$bak\s*=")

    def test_restore_only_writes_recorded_values_and_retires_the_baseline(self) -> None:
        script = presets.build_preset_powershell_script("restore_windows_defaults")
        self.assertIn("Nothing to restore", script)
        self.assertIn("if ($current -ne $appValue -or $current -eq $target) { return 0 }", script)
        self.assertNotRegex(script, r"(?i)(?:else\s*\{\s*|=\s*)[12]\s*\}?\s*#?\s*default")
        # The Wi-Fi driver key is only touched to undo a recorded value that this app wrote.
        guard = script.index("[int]$curPnp -ne 24")
        self.assertLess(guard, script.index("Set-ItemProperty -Path $k.PSPath -Name PnPCapabilities"))
        self.assertGreater(script.index("Remove-Item -LiteralPath $bakFile"), guard)
        # Fast Startup that could not be restored is an error, not a success message.
        self.assertIn("if (-not $isAdmin -and ($hasHiberbootBackup", script)
        for preset_id in presets.PRESET_DEFINITIONS:
            self.assertNotIn("PnPCapabilities", presets.build_preset_powershell_script(preset_id))

    def test_dry_run_restore_says_when_there_is_nothing_to_restore(self) -> None:
        state = {"is_admin": True, "has_backup": False, "backup_readable": True, "scheme_count": 3}
        out = presets.apply_preset(_ps(json.dumps(state)), "restore_windows_defaults", dry_run=True)
        self.assertFalse(out["has_backup"])
        state = {**state, "has_backup": True, "backup_readable": False}
        out = presets.apply_preset(_ps(json.dumps(state)), "restore_windows_defaults", dry_run=True)
        self.assertFalse(out["backup_readable"])
        self.assertIn("is damaged, so they can't be put back", out["summary"])


class StartupRestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mirror = self.root / "mirror"
        self.reg, self.tp = self._device("one")
        self.approved = self.reg.hkcu[self.reg._norm_subkey(APPROVED)]
        self.backup = self.root / "one" / "AllyCompanion" / "startup_approved_backup.json"

    def _device(self, name: str) -> tuple[_InMemoryHkcuWinreg, _LiveStartupSimTransport]:
        reg = _InMemoryHkcuWinreg({
            RUN: {n: (rf"C:\Apps\{n}\{n}.exe", 1) for n in ("Discord", "Spotify")},
            APPROVED: {n: (ENABLED, 3) for n in ("Discord", "Spotify")},
        })
        reg.machine_guid = f"guid-{name}"
        appdata = self.root / name
        appdata.mkdir()
        return reg, _LiveStartupSimTransport(reg, appdata)

    def _set(self, name: str, enabled: bool) -> dict[str, Any]:
        out = startup.set_user_startup_app_enabled(self.tp, name=name, enabled=enabled, backup_dir=self.mirror)
        self.assertTrue(out["ok"], out)
        return out

    def _restore(self, transport: Any = None) -> dict[str, Any]:
        try:
            return startup.restore_user_startup_defaults(transport or self.tp, backup_dir=self.mirror)
        except SafetyViolationError as exc:
            return {"ok": False, "error": str(exc)}

    def test_only_values_still_holding_the_app_value_are_reverted(self) -> None:
        self._set("Discord", False)
        self._set("Spotify", False)
        users_value = bytes([3]) + bytes(range(11))
        self.approved["Spotify"] = (users_value, 3)
        out = self._restore()
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.approved["Discord"][0], ENABLED)
        self.assertEqual(self.approved["Spotify"][0], users_value)
        self.assertEqual(out["skipped_values"], ["Spotify"])

    def test_baseline_is_retired_so_a_later_restore_cannot_reapply_it(self) -> None:
        self._set("Discord", False)
        self.assertTrue(self._restore()["ok"])
        self.assertFalse(self.backup.exists())
        users_value = bytes([3]) + bytes(range(11))
        self.approved["Discord"] = (users_value, 3)
        self.assertFalse(self._restore()["ok"])
        self.assertEqual(self.approved["Discord"][0], users_value)

    def test_corrupt_backup_is_refused_by_set_and_restore(self) -> None:
        self._set("Discord", False)
        before = dict(self.approved)
        self.backup.write_text("{broken", encoding="utf-8")
        self.assertFalse(self._restore()["ok"])
        out = startup.set_user_startup_app_enabled(self.tp, name="Spotify", enabled=False, backup_dir=self.mirror)
        self.assertFalse(out["ok"], out)
        self.assertIn("nothing was changed", out["error"])
        self.assertEqual(self.approved, before)
        self.assertEqual(self.backup.read_text(encoding="utf-8"), "{broken")

    def test_mirror_from_one_handheld_is_never_applied_to_another(self) -> None:
        self._set("Discord", False)
        reg_two, tp_two = self._device("two")
        before = dict(reg_two.hkcu[reg_two._norm_subkey(APPROVED)])
        self.assertFalse(self._restore(tp_two)["ok"])
        self.assertEqual(reg_two.hkcu[reg_two._norm_subkey(APPROVED)], before)


class RescueCloseTests(unittest.TestCase):
    def test_script_only_kills_when_forced(self) -> None:
        payload = {"ok": False, "still_running": True, "error_code": "still_running", "error": "still running"}
        tp = _ps(json.dumps(payload))
        out = rescue.close_hung_application(tp, pid=4242, process_name="Game.exe", force=False)
        self.assertFalse(out["ok"])
        self.assertTrue(out["still_running"])
        self.assertTrue(out["message"])
        self.assertRegex(tp.ps_calls[0], r"\$forceClose = \$false")
        script = tp.ps_calls[0]
        self.assertLess(script.index("error_code = 'still_running'"), script.index("Stop-Process"))
        self.assertNotIn("forced_after_graceful", script)

    def test_firmware_installers_and_updaters_are_not_closable(self) -> None:
        for name, path in (
            ("BIOSRenewal.exe", r"C:\Users\Player\Downloads\BIOSRenewal.exe"),
            ("AFUWINx64.exe", r"D:\Tools\AFUWINx64.exe"),
            ("FirmwareUpdate.exe", r"C:\Tools\FirmwareUpdate.exe"),
            ("setup.exe", r"C:\Users\Player\Downloads\setup.exe"),
            ("AMDSoftwareInstaller.exe", r"C:\AMD\AMDSoftwareInstaller.exe"),
        ):
            with self.subTest(name=name):
                self.assertTrue(rescue.is_maintenance_process(name, path))
        self.assertFalse(
            rescue.is_maintenance_process("Hades2.exe", r"D:\SteamLibrary\steamapps\common\Hades II\Hades2.exe")
        )


class FailClosedFeatureTests(unittest.TestCase):
    def test_controller_restore_refuses_when_running_apps_are_unknown(self) -> None:
        for tp in (_ps("", 1, "timeout"), _ps("")):
            with self.assertRaises(SafetyViolationError):
                controller._query_blocking_ui_processes(tp)
        self.assertEqual(controller._query_blocking_ui_processes(_ps("explorer,notepad")), [])

    def test_winget_needs_an_explicit_zero_exit_code(self) -> None:
        for stdout, expected in (
            ('{"exit_code":0}', True),
            ('{"exit_code":null}', False),
            ('{"exit_code":1}', False),
            ("", False),
            ("garbage", False),
        ):
            tp = _ps(stdout)
            with self.subTest(stdout=stdout):
                ok, _detail = capabilities._run_allowlisted_winget_install(tp, "ludusavi")
                self.assertIs(ok, expected)
                self.assertIn("--source winget", tp.ps_calls[0])

    def test_ludusavi_download_must_match_the_published_digest(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("ludusavi.exe", b"MZ")
        data = buf.getvalue()
        name = "ludusavi-v1.0.0-win64.zip"
        asset: dict[str, Any] = {
            "name": name,
            "browser_download_url": f"https://github.com/mtkennerly/ludusavi/releases/download/v1.0.0/{name}",
        }
        good = f"sha256:{hashlib.sha256(data).hexdigest()}"
        self.assertEqual(
            capabilities._select_ludusavi_win64_asset({"assets": [{**asset, "digest": good}]})[2], good[7:]
        )
        for digest in (None, "", "md5:abc", "sha256:1234"):
            with self.subTest(digest=digest), self.assertRaises(SafetyViolationError):
                capabilities._select_ludusavi_win64_asset({"assets": [{**asset, "digest": digest}]})

        release = json.dumps({"assets": [{**asset, "digest": "sha256:" + "0" * 64}]}).encode()

        def _open(req: Any, timeout: float = 30.0) -> io.BytesIO:
            url = getattr(req, "full_url", str(req))
            return io.BytesIO(release if url == capabilities.LUDUSAVI_GITHUB_LATEST_API else data)

        tp = _ps("", 1, "winget unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = CompanionConfig()
            cfg.config_directory = tmp  # type: ignore[attr-defined]
            with self.assertRaisesRegex(SafetyViolationError, "download was damaged, so it was not installed"):
                capabilities.run_capability_setup_action(
                    tp, cfg, capability_id="saves", action_id="install_ludusavi", urlopen_fn=_open
                )

    def test_nxm_scripts_never_recreate_an_existing_key(self) -> None:
        source = Path(capabilities.__file__).read_text(encoding="utf-8")
        creates = re.findall(r"^.*New-Item -Path \$nxm\w+ -Force.*$", source, flags=re.MULTILINE)
        self.assertGreaterEqual(len(creates), 3)
        for line in creates:
            self.assertIn("-not (Test-Path $nxm", line)

    def test_cleaner_reports_failure_when_nothing_was_removed(self) -> None:
        from tests.test_wave_bc_capabilities_media_travel import _LocalPythonTransport

        class _NoRemoveTransport(_LocalPythonTransport):
            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                return super().run_python(script.replace("shutil.rmtree(", "(lambda *a, **k: None)("), timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib = root / "Steam"
            orphan = lib / "steamapps" / "shadercache" / "888888"
            orphan.mkdir(parents=True)
            (orphan / "foz.bin").write_bytes(b"A" * 10)
            (lib / "steamapps" / "appmanifest_413150.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"413150"\n}\n', encoding="utf-8"
            )
            env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(lib),
                steam_libraries=[str(lib)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[],
                backup_root=str(root / "AllyCompanion"),
                user_profile=str(root / "User"),
            )
            with mock.patch("ally_companion.features.cleaner.discover_environment", return_value=env):
                out = cleaner.preview_or_clean_orphaned_caches(_NoRemoveTransport(), dry_run=False)
                self.assertFalse(out["ok"], out)
                self.assertEqual((out["failed_count"], out["removed_count"]), (1, 0))
                self.assertIn("could be removed", out["error"])
                out = cleaner.preview_or_clean_orphaned_caches(_LocalPythonTransport(), dry_run=False)
                self.assertTrue(out["ok"], out)
                self.assertEqual(out["failed_paths"], [])

    def test_provisioning_keeps_a_copy_of_an_unreadable_config(self) -> None:
        from tests.test_wave4b_sd_sync_provisioning import _SimulatedHandheldTransport

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cfg_dir = root / "cfg"
            cfg_dir.mkdir()
            (cfg_dir / "config.json").write_text('{"excluded_games": ["413150"', encoding="utf-8")
            out = provisioning.deploy_local_app_to_handheld(
                _SimulatedHandheldTransport(),
                create_shortcuts=False,
                install_dir_override=str(root / "app"),
                config_dir_override=str(cfg_dir),
                repo_or_pkg_root=REPO_ROOT,
            )
            self.assertTrue(out["ok"], out)
            kept = list(cfg_dir.glob("config.json.unreadable-*"))
            self.assertEqual(len(kept), 1)
            self.assertIn('["413150"', kept[0].read_text(encoding="utf-8"))
            self.assertIn(str(kept[0]), out["warnings"][0])
            json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))


class BundleTests(unittest.TestCase):
    def test_lock_files_are_never_bundled(self) -> None:
        for name in ("operation.lock", "operation.lock.held", "device-operation.lock", "device-operation.guard"):
            self.assertFalse(provisioning._should_bundle_relative_file(Path(name)), name)
        self.assertTrue(provisioning._should_bundle_relative_file(Path("locks.py")))


class SetupScriptTests(unittest.TestCase):
    """Static checks only: PowerShell itself needs a Windows device."""

    def test_remote_setup_orders_host_keys_validation_and_rollback(self) -> None:
        src = (SETUP / "Setup-Handheld-Remote.ps1").read_text(encoding="ascii")
        self.assertLess(src.index("& $KeygenExe -A"), src.index("& $SshdExe -t"))
        self.assertLess(src.index("& $SshdExe -t"), src.index("Restart-Service sshd"))
        refuse = src.index("throw $ReplaceConfigMessage")
        for change in ("Add-WindowsCapability -Online -Name", "WriteAllText($StatePath", "WriteAllText($KeyFile"):
            self.assertLess(refuse, src.index(change))
        body, rollback = src.split("} catch {\n    $SetupError = $_\n")
        snapshot = body.index("$FileSnapshot[$trackedFile] = Get-FileBytesOrNull $trackedFile")
        self.assertLess(snapshot, body.index("WriteAllText($StatePath"))
        for restored in ("WriteAllBytes($trackedFile", "Restore-OpenSshFirewallRule $LiveFw", "$LiveSshd.start_type"):
            self.assertIn(restored, rollback)
        self.assertIn("($ExistingKeys -notcontains $AuthorizedPublicKey) -and -not $AddedKeys", src)
        for hardening in (
            "PasswordAuthentication no",
            "KbdInteractiveAuthentication no",
            "PermitEmptyPasswords no",
            'AllowUsers "$UserName"',
            "MaxAuthTries 3",
        ):
            self.assertIn(hardening, src)

    def test_firewall_restore_is_identical_in_setup_and_undo(self) -> None:
        pattern = re.compile(r"^function Restore-OpenSshFirewallRule.*?^\}", re.MULTILINE | re.DOTALL)
        bodies = []
        for name in ("Setup-Handheld-Remote.ps1", "Undo-Handheld-Remote.ps1"):
            found = pattern.search((SETUP / name).read_text(encoding="ascii"))
            assert found is not None
            bodies.append(found.group(0))
        self.assertEqual(*bodies)

    def test_undo_uses_recorded_state_and_lists_what_stays(self) -> None:
        src = (SETUP / "Undo-Handheld-Remote.ps1").read_text(encoding="ascii")
        self.assertRegex(src, r"\$PreserveBrownfield = \[bool\]\(\s*\$StateObj -or")
        self.assertIn("Not changed by this script", src)
        self.assertNotIn("Reverses Setup", src)

    def test_elevated_scripts_do_not_run_python_to_find_it(self) -> None:
        for name in ("Setup-Handheld-Remote.ps1", "Setup-Handheld-Mobile.ps1"):
            src = (SETUP / name).read_text(encoding="ascii")
            finder = src[src.index("function Find-RealPython310") :]
            finder = finder[: finder.index("\n}\n")]
            with self.subTest(name=name):
                self.assertNotIn("& $", finder)
                self.assertIn("Test-IsMachineWidePath $cand", finder)
        self.assertIn("--only-binary :all:", (SETUP / "Setup-Handheld-Mobile.ps1").read_text(encoding="ascii"))

    def test_elevated_mobile_setup_only_starts_python_to_install_packages(self) -> None:
        src = (SETUP / "Setup-Handheld-Mobile.ps1").read_text(encoding="ascii")
        self.assertIn("if ($HasValidPython -and $RunsElevated) {\n    $HasCryptography = Test-CryptographyFiles", src)
        self.assertIn("if ($HasValidPython -and $HasCryptography -and $RunsElevated) {\n    Write-Output", src)
        calls = [line.strip() for line in src.splitlines() if "& $ResolvedPython" in line]
        self.assertEqual(len(calls), 3)  # two unelevated branches and the guarded install
        self.assertEqual(sum(" -I -m pip --isolated install " in line for line in calls), 1)


@unittest.skipIf(os.name == "nt", "bash script")
class MacSshConfigTests(unittest.TestCase):
    CONFIG = (
        "# mine\nHost github.com\n  User git\n\n"
        "Host ally-companion\n  HostName 192.168.1.1\n  User old\n\n"
        "# work laptop only\nMatch host work exec \"true\"\n  ForwardAgent no\n\n"
        "Host *\n  AddKeysToAgent yes\n"
    )

    def _run(self, home: Path, host: str) -> str:
        res = subprocess.run(
            [
                "bash",
                str(SETUP / "Setup-Mac-Companion.sh"),
                "--host",
                host,
                "--user",
                "Player",
                "--non-interactive",
            ],
            env={**os.environ, "HOME": str(home), "ALLY_COMPANION_NO_CLIPBOARD": "1"},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return (home / ".ssh" / "config").read_text(encoding="utf-8")

    def _home(self, config: str) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / ".ssh").mkdir(mode=0o700)
        (home / "Desktop").mkdir()
        (home / ".ssh" / "config").write_text(config, encoding="utf-8")
        return home

    def test_match_blocks_comments_and_every_backup_survive(self) -> None:
        home = self._home(self.CONFIG)
        out = self._run(home, "192.168.1.2")
        self.assertIn("HostName 192.168.1.2", out)
        self.assertNotIn("192.168.1.1", out)
        tail = self.CONFIG[self.CONFIG.index("\n# work laptop only") :]
        self.assertTrue(out.endswith(tail), out)
        self.assertEqual((home / ".ssh" / "config.bak").read_text(encoding="utf-8"), self.CONFIG)

        self._run(home, "192.168.1.3")
        self.assertEqual((home / ".ssh" / "config.bak").read_text(encoding="utf-8"), self.CONFIG)
        self.assertEqual(len(list((home / ".ssh").glob("config.bak*"))), 2)

    def test_shared_host_line_keeps_its_other_aliases(self) -> None:
        home = self._home("Host rog ally-companion\n  HostName 192.168.1.1\n")
        out = self._run(home, "192.168.1.2")
        self.assertIn("Host rog\n  HostName 192.168.1.1\n", out)
        self.assertIn("Host ally-companion\n  HostName 192.168.1.2\n", out)

    def test_windows_script_uses_the_same_block_boundary(self) -> None:
        mac = (SETUP / "Setup-Mac-Companion.sh").read_text(encoding="utf-8")
        parts = re.search(r'pattern = re\.compile\(\n\s+r"(.*)"\n\s+r"(.*)"\n\)', mac)
        win = re.search(r"\$HostPattern = '(.*)'", (SETUP / "Setup-PC-Companion.ps1").read_text(encoding="ascii"))
        assert parts is not None and win is not None
        self.assertEqual((parts.group(1) + parts.group(2)).replace(r"\Z", r"\z"), win.group(1))


class TestWindowsPowerShell51Pitfalls(unittest.TestCase):
    def test_object_lists_are_not_wrapped_in_an_array_subexpression(self) -> None:
        # Windows PowerShell 5.1 throws "Argument types do not match" for @($list) on a List[object].
        root = Path(__file__).resolve().parents[1]
        sources = [*(root / "src").rglob("*.py"), *(root / "setup").glob("*.ps1")]
        self.assertGreater(len(sources), 20)
        for path in sources:
            text = path.read_text(encoding="utf-8")
            for name in set(re.findall(r"\$(\w+) = New-Object System\.Collections\.Generic\.List\[object\]", text)):
                self.assertIsNone(re.search(r"^[^#\n]*@\(\$" + name + r"\)", text, re.MULTILINE), f"{path.name}: ${name}")


if __name__ == "__main__":
    unittest.main()
