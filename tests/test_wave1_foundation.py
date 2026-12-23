from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import ally_companion.features.storage as storage_mod
from ally_companion.discovery.hardware import classify_handheld_model
from ally_companion.discovery.paths import (
    choose_backup_root,
    parse_emudeck_settings_ps1,
    parse_es_de_settings_xml,
)
from ally_companion.features.presets import (
    PRESET_DEFINITIONS,
    apply_preset,
    build_preset_powershell_script,
    inspect_presets,
)
from ally_companion.features.snapshot import collect_overview_snapshot
from ally_companion.jobs import JobManager, ProgressReporter
from ally_companion.locks import OperationLockedError, OperationLockManager
from ally_companion.safety import SafetyViolationError
from ally_companion.transport import (
    CommandResult,
    LocalWindowsTransport,
    SshTransport,
    clear_resolved_python_cache,
)
from ally_companion.transport.ssh import (
    REMOTE_DOWNLOAD_SENDER_SCRIPT,
    REMOTE_UPLOAD_RECEIVER_SCRIPT,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class _CountingTransport:
    def __init__(
        self,
        *,
        python_stdout: str = "{}",
        ps_stdout: str = "{}",
        mode_name: str = "remote_ssh",
    ) -> None:
        self.python_stdout = python_stdout
        self.ps_stdout = ps_stdout
        self.mode_name = mode_name
        self.target_label = "Mock Handheld"
        self.python_calls: list[str] = []
        self.ps_calls: list[str] = []

    def probe(self) -> dict:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.python_calls.append(script)
        return CommandResult(0, self.python_stdout, "")

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.ps_calls.append(script)
        return CommandResult(0, self.ps_stdout, "")


class TestWave1Foundation(unittest.TestCase):
    def tearDown(self) -> None:
        clear_resolved_python_cache()

    def test_operation_lock_contention_and_stale_pid_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_file = Path(tmp) / "operation.lock"
            mgr_a = OperationLockManager(lock_file)
            mgr_b = OperationLockManager(lock_file)

            with mgr_a.acquire("storage_move", holder="desktop_web", job_id="job-101"):
                self.assertTrue(mgr_a.is_locked())
                self.assertTrue(lock_file.is_file())
                with self.assertRaises(OperationLockedError) as ctx_inproc:
                    mgr_a.acquire("saves_backup", holder="cli", job_id="job-102")
                self.assertEqual(ctx_inproc.exception.holder, "desktop_web")
                self.assertEqual(ctx_inproc.exception.operation, "storage_move")
                self.assertEqual(ctx_inproc.exception.job_id, "job-101")
                self.assertTrue(bool(ctx_inproc.exception.started_at))

                with self.assertRaises(OperationLockedError) as ctx_cross:
                    mgr_b.acquire("preset_apply", holder="mobile_api", job_id="job-103")
                self.assertEqual(ctx_cross.exception.holder, "desktop_web")
                self.assertEqual(ctx_cross.exception.job_id, "job-101")

            self.assertFalse(mgr_a.is_locked())
            self.assertFalse(lock_file.exists())

            # Spawn and reap a short-lived process to obtain a guaranteed dead local PID
            short_proc = subprocess.Popen([sys.executable, "-c", "pass"])
            short_proc.wait(timeout=30)
            dead_pid = short_proc.pid

            stale_meta = {
                "holder": "crashed_cli",
                "operation": "mod_install",
                "job_id": "dead-job",
                "started_at": "2026-12-21T19:00:00-06:00",
                "pid": dead_pid,
                "hostname": socket.gethostname(),
                "token": "deadbeef",
            }
            lock_file.write_text(json.dumps(stale_meta), encoding="utf-8")

            with mgr_b.acquire("saves_backup", holder="cli", job_id="fresh-job") as lease:
                self.assertEqual(lease.metadata["pid"], os.getpid())
                on_disk = json.loads(lock_file.read_text(encoding="utf-8"))
                self.assertEqual(on_disk["job_id"], "fresh-job")
                self.assertEqual(on_disk["holder"], "cli")

            self.assertFalse(lock_file.exists())

    def test_job_manager_progress_completion_cancellation_and_sse_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_mgr = OperationLockManager(Path(tmp) / "operation.lock")
            jm = JobManager(lock_manager=lock_mgr)

            with jm.subscription() as events_q:
                def _work(rep: ProgressReporter) -> dict:
                    rep.update(pct=20.0, stage="preparing", message="Checking space")
                    rep.update(bytes_done=512, bytes_total=1024, stage="copying", message="Halfway")
                    return {"copied": 1024}

                submitted = jm.submit("storage_move", _work, holder="desktop_web")
                seen_events: list[dict] = []
                while True:
                    ev = events_q.get(timeout=30)
                    seen_events.append(ev)
                    if ev["job_id"] == submitted.job_id and ev["event"] in ("completed", "failed", "cancelled"):
                        break

                event_types = [e["event"] for e in seen_events if e["job_id"] == submitted.job_id]
                self.assertIn("progress", event_types)
                self.assertEqual(event_types[-1], "completed")
                progress_pcts = [e["job"]["progress_pct"] for e in seen_events if e["event"] == "progress"]
                self.assertIn(20.0, progress_pcts)
                self.assertIn(50.0, progress_pcts)

                final_rec = jm.get(submitted.job_id)
                assert final_rec is not None
                self.assertEqual(final_rec.status, "completed")
                self.assertEqual(final_rec.progress_pct, 100.0)
                self.assertEqual(final_rec.bytes_done, 1024)
                self.assertEqual(final_rec.result, {"copied": 1024})
                self.assertIsNotNone(final_rec.finished_at)
                self.assertFalse(lock_mgr.is_locked())

            # Test contention while job is active + cooperative cancellation releasing the lock
            running_gate = threading.Event()
            release_gate = threading.Event()

            def _cancellable(rep: ProgressReporter) -> dict:
                rep.update(pct=10.0, stage="streaming")
                running_gate.set()
                release_gate.wait(timeout=30)
                rep.raise_if_cancelled()
                return {"unexpected": True}

            with jm.subscription() as cancel_q:
                active_job = jm.submit("mod_upload", _cancellable, holder="desktop_web")
                self.assertTrue(running_gate.wait(timeout=30))
                self.assertTrue(lock_mgr.is_locked())

                with self.assertRaises(OperationLockedError) as lock_err:
                    jm.submit("conflicting_task", lambda _r: None, holder="cli")
                self.assertEqual(lock_err.exception.job_id, active_job.job_id)

                self.assertTrue(jm.cancel(active_job.job_id))
                release_gate.set()

                while True:
                    ev = cancel_q.get(timeout=30)
                    if ev["job_id"] == active_job.job_id and ev["event"] in ("completed", "failed", "cancelled"):
                        self.assertEqual(ev["event"], "cancelled")
                        break

            cancelled_rec = jm.get(active_job.job_id)
            assert cancelled_rec is not None
            self.assertEqual(cancelled_rec.status, "cancelled")
            self.assertFalse(jm.cancel(active_job.job_id))
            self.assertFalse(lock_mgr.is_locked())

            recent = jm.list_recent(limit=2)
            self.assertEqual(len(recent), 2)
            self.assertEqual(recent[0].job_id, active_job.job_id)

            # Failing job records error cleanly and releases the operation lock
            def _failing(_rep: ProgressReporter) -> None:
                raise RuntimeError("simulated transfer error")

            with jm.subscription() as fail_q:
                failed_job = jm.submit("failing_op", _failing, holder="cli")
                while True:
                    ev = fail_q.get(timeout=30)
                    if ev["job_id"] == failed_job.job_id and ev["event"] in ("completed", "failed", "cancelled"):
                        self.assertEqual(ev["event"], "failed")
                        break
            failed_rec = jm.get(failed_job.job_id)
            assert failed_rec is not None
            self.assertEqual(failed_rec.status, "failed")
            self.assertIn("simulated transfer error", failed_rec.error or "")
            self.assertFalse(lock_mgr.is_locked())

    def test_discovery_precedence_emudeck_parsers_and_backup_root(self) -> None:
        self.assertEqual(classify_handheld_model("LENOVO", "83E1")[0], "legion_go")
        self.assertNotEqual(classify_handheld_model("ASUSTeK", "8AP-Custom")[0], "legion_go")
        self.assertEqual(classify_handheld_model("Micro-Star International", "Claw 8 AI+")[0], "msi_claw")
        self.assertNotEqual(classify_handheld_model("MSI", "MAG Tomahawk Desktop")[0], "msi_claw")

        ps1 = '# Commented $emulationPath = "C:\\Ignored"\n$emulationPath = "E:\\HandheldEmu"\n'
        self.assertEqual(parse_emudeck_settings_ps1(ps1), [r"E:\HandheldEmu"])

        es_xml = (
            '<?xml version="1.0"?>\n<config>\n'
            '  <string name="ROMDirectory" value="F:\\CustomEmu\\roms" />\n'
            '  <string name="ROMDirectory" value="G:\\roms" />\n'
            "</config>"
        )
        self.assertEqual(parse_es_de_settings_xml(es_xml), [r"F:\CustomEmu", r"G:\roms"])

        # Prefer >=32 GiB microSD over a 16 GiB removable USB thumb drive
        volumes = [
            {"letter": "C", "free_bytes": 200 * 1024**3, "total_bytes": 1000 * 1024**3, "drive_type": 3},
            {"letter": "D", "free_bytes": 12 * 1024**3, "total_bytes": 16 * 1024**3, "drive_type": 2, "label": "USB"},
            {"letter": "E", "free_bytes": 180 * 1024**3, "total_bytes": 256 * 1024**3, "drive_type": 2, "label": "SD"},
        ]
        self.assertEqual(choose_backup_root(volumes, user_profile=r"C:\Users\Player"), r"E:\AllyCompanion")

        # Fallback to >5 GiB secondary drive when it is the only non-C volume
        only_small_secondary = [
            {"letter": "C", "free_bytes": 200 * 1024**3, "total_bytes": 512 * 1024**3, "drive_type": 3},
            {"letter": "D", "free_bytes": 10 * 1024**3, "total_bytes": 16 * 1024**3, "drive_type": 2},
        ]
        self.assertEqual(
            choose_backup_root(only_small_secondary, user_profile=r"C:\Users\Player"),
            r"D:\AllyCompanion",
        )

    def test_single_roundtrip_snapshot_readonly_diagnostics_and_local_sshd_calm(self) -> None:
        batched_payload = {
            "hardware": {
                "manufacturer": "ASUSTeK COMPUTER INC.",
                "model": "ROG Ally X RC72LA_RC72LA",
                "system_family": "ROG Ally",
                "total_ram_gb": 24.0,
                "os_caption": "Windows 11 Home",
                "os_build": "26200",
            },
            "environment": {
                "username": "Player",
                "user_profile": r"C:\Users\Player",
                "steam_path": r"C:\Program Files (x86)\Steam",
                "steam_libraries": [r"C:\Program Files (x86)\Steam", r"E:\SteamLibrary"],
                "xbox_roots": [r"C:\XboxGames"],
                "epic_roots": [r"C:\Program Files\Epic Games"],
                "gog_roots": [r"E:\GOG Games"],
                "emulation_roots": [r"E:\Emulation"],
                "volumes": [
                    {"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 300 * 1024**3, "total_bytes": 1000 * 1024**3, "drive_type": 3},
                    {"letter": "D", "root": "D:\\", "fs": "FAT32", "free_bytes": 8 * 1024**3, "total_bytes": 16 * 1024**3, "drive_type": 2},
                    {"letter": "E", "root": "E:\\", "fs": "exFAT", "free_bytes": 200 * 1024**3, "total_bytes": 256 * 1024**3, "drive_type": 2},
                ],
            },
            "system": {
                "battery_percent": 76,
                "on_ac": False,
                "defender_enabled": True,
                "realtime_protection": True,
                "fast_startup_enabled": False,
                "sshd_status": "Not installed",
                "sshd_start_type": "N/A",
                "is_admin": False,
                "bios_version": "RC72LA.313",
                "gpu_name": "Microsoft Basic Display Adapter",
                "gpu_driver_version": "10.0.26100.1",
                "gpu_driver_provider": "Microsoft",
                "smart_app_control": "off",
                "disk_health": [{"name": "WD SN740", "media_type": "SSD", "health_status": "Healthy"}],
            },
            "presets_current": {
                "is_admin": False,
                "fast_startup_enabled": False,
                "all_schemes_hibernate": True,
                "has_backup": True,
                "scheme_count": 4,
            },
            "games": [
                {"store": "steam", "id": "413150", "name": "Stardew Valley", "drive": "E", "size_bytes": 600_000_000},
                {"store": "steam", "id": "999999", "name": "VALORANT", "drive": "C", "size_bytes": 1000},
            ],
            "streaming_detected": {"moonlight": True, "emudeck": True, "es_de": True},
        }
        transport = _CountingTransport(
            python_stdout=json.dumps(batched_payload),
            mode_name="local_handheld",
        )
        snap = collect_overview_snapshot(transport)

        self.assertEqual(len(transport.python_calls), 1)
        self.assertEqual(len(transport.ps_calls), 0)
        self.assertEqual(snap["hardware"]["device_class"], "rog_ally_x")
        self.assertEqual(snap["environment"]["backup_root"], r"E:\AllyCompanion")
        self.assertEqual(snap["environment"]["epic_roots"], [r"C:\Program Files\Epic Games"])
        self.assertEqual(snap["environment"]["gog_roots"], [r"E:\GOG Games"])
        self.assertEqual(snap["system"]["bios_version"], "RC72LA.313")
        self.assertEqual(snap["system"]["smart_app_control"], "off")
        self.assertEqual(snap["system"]["disk_health_summary"], "Healthy")
        self.assertEqual(snap["system"]["sshd_status"], "Not needed in local mode")
        self.assertFalse(any("sshd" in w.lower() for w in snap["warnings"]))
        self.assertTrue(any("MyASUS" in w and "Basic Display" in w for w in snap["warnings"]))
        self.assertEqual([g["name"] for g in snap["games"]], ["Stardew Valley"])
        self.assertEqual([g["name"] for g in snap["excluded"]], ["VALORANT"])
        self.assertNotIn("wifi_no_power_save", snap["presets"])

    def test_ssh_host_key_mismatch_and_windowsapps_python_resolution(self) -> None:
        ssh = SshTransport(host="192.168.1.45", ssh_user="Player")
        mismatch_stderr = (
            "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
            "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
            "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
            "Host key verification failed.\n"
        )
        with mock.patch("ally_companion.transport.ssh.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=["ssh"],
                returncode=255,
                stdout="",
                stderr=mismatch_stderr,
            )
            probe_out = ssh.probe()
            self.assertFalse(probe_out["ok"])
            self.assertEqual(probe_out.get("error_code"), "host_key_changed")
            self.assertEqual(probe_out.get("remediation_command"), "ssh-keygen -R 192.168.1.45")
            self.assertIn("may have a new address", probe_out["tips"][0])
            self.assertIn("ssh-keygen -R 192.168.1.45", probe_out["tips"][1])

        # WindowsApps 0-byte python stub (exit 9009) triggers PowerShell discovery + caches path
        with mock.patch("ally_companion.transport.ssh.subprocess.run") as mock_run:
            mock_run.side_effect = [
                subprocess.CompletedProcess(
                    args=["ssh"],
                    returncode=9009,
                    stdout="",
                    stderr="Python was not found; run without arguments to install from the Microsoft Store.",
                ),
                subprocess.CompletedProcess(
                    args=["ssh"],
                    returncode=0,
                    stdout="C:\\Program Files\\Python312\\python.exe\n",
                    stderr="",
                ),
                subprocess.CompletedProcess(
                    args=["ssh"],
                    returncode=0,
                    stdout='{"resolved": true}\n',
                    stderr="",
                ),
                subprocess.CompletedProcess(
                    args=["ssh"],
                    returncode=0,
                    stdout='{"cached": true}\n',
                    stderr="",
                ),
            ]
            res1 = ssh.run_python("print(1)")
            self.assertTrue(res1.ok)
            self.assertIn("resolved", res1.stdout)
            self.assertEqual(mock_run.call_count, 3)

            res2 = ssh.run_python("print(2)")
            self.assertTrue(res2.ok)
            self.assertIn("cached", res2.stdout)
            self.assertEqual(mock_run.call_count, 4)
            last_cmd = mock_run.call_args_list[-1].args[0]
            self.assertTrue(any("Python312" in tok for tok in last_cmd))

    def test_local_and_ssh_chunked_transfers_with_sha256_and_part_cleanup(self) -> None:
        payload = os.urandom(19_457)
        expected_sha = hashlib.sha256(payload).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_file = root / "mod_bundle.zip"
            src_file.write_bytes(payload)

            local_transport = LocalWindowsTransport()
            with self.assertRaises(SafetyViolationError):
                local_transport.upload_file(src_file, r"C:\Windows\System32\driver.dll")

            progress_steps: list[tuple[int, int]] = []
            local_up_dst = root / "local_stage" / "uploaded.zip"
            up_res = local_transport.upload_file(
                src_file,
                str(local_up_dst),
                chunk_size=4096,
                progress_cb=lambda done, tot: progress_steps.append((done, tot)),
            )
            self.assertTrue(up_res["ok"])
            self.assertEqual(up_res["sha256"], expected_sha)
            self.assertEqual(local_up_dst.read_bytes(), payload)
            self.assertFalse(local_up_dst.with_name("uploaded.zip.part").exists())
            self.assertGreaterEqual(len(progress_steps), 4)
            self.assertEqual(progress_steps[-1], (len(payload), len(payload)))

            local_dl_dst = root / "local_dl" / "downloaded.zip"
            dl_res = local_transport.download_file(str(local_up_dst), local_dl_dst, chunk_size=4096)
            self.assertEqual(dl_res["sha256"], expected_sha)
            self.assertEqual(local_dl_dst.read_bytes(), payload)

            # End-to-end SshTransport framing test running the real receiver/sender scripts over local pipes
            ssh = SshTransport(host="192.168.1.45", ssh_user="Player")
            remote_root = root / "remote_fs"
            remote_root.mkdir()
            remote_target = remote_root / "Mods" / "StardewMod.zip"
            real_popen = subprocess.Popen

            def _fake_ssh_popen(cmd, **kwargs):
                tail = cmd[-1]
                script = (
                    REMOTE_UPLOAD_RECEIVER_SCRIPT
                    if REMOTE_UPLOAD_RECEIVER_SCRIPT.strip()[:30] not in tail
                    and "expected_bytes" in tail
                    else None
                )
                if script is None:
                    self.assertLess(len(tail), 8000)
                    b64_tok = tail.split("b64decode('", 1)[1].split("')", 1)[0]
                    import base64 as _b64
                    import zlib as _zlib

                    raw_b = _b64.b64decode(b64_tok)
                    decoded_script = (
                        _zlib.decompress(raw_b) if "'zlib').decompress" in tail else raw_b
                    ).decode("utf-8")
                else:
                    decoded_script = script
                return real_popen(
                    [sys.executable, "-X", "utf8", "-u", "-c", decoded_script],
                    stdin=kwargs.get("stdin"),
                    stdout=kwargs.get("stdout"),
                    stderr=kwargs.get("stderr"),
                )

            ssh_progress: list[tuple[int, int]] = []
            with mock.patch("ally_companion.transport.ssh.subprocess.Popen", side_effect=_fake_ssh_popen):
                with self.assertRaises(SafetyViolationError):
                    ssh.upload_file(src_file, r"C:\Program Files\ASUS\Armoury.zip")

                ssh_up = ssh.upload_file(
                    src_file,
                    str(remote_target),
                    chunk_size=4096,
                    progress_cb=lambda d, t: ssh_progress.append((d, t)),
                )
                self.assertEqual(ssh_up["sha256"], expected_sha)
                self.assertEqual(remote_target.read_bytes(), payload)
                self.assertEqual(ssh_progress[-1], (len(payload), len(payload)))
                self.assertEqual(list(remote_target.parent.glob("*.part*")), [])

                ssh_dl_dst = root / "from_ssh" / "pulled.zip"
                ssh_dl = ssh.download_file(
                    str(remote_target),
                    ssh_dl_dst,
                    chunk_size=4096,
                )
                self.assertEqual(ssh_dl["sha256"], expected_sha)
                self.assertEqual(ssh_dl_dst.read_bytes(), payload)
                self.assertFalse(ssh_dl_dst.with_name("pulled.zip.part").exists())

                self.assertIn("REMOTE_DOWNLOAD_SENDER_SCRIPT", globals())
                self.assertTrue(len(REMOTE_DOWNLOAD_SENDER_SCRIPT) > 100)

    def test_mac_and_handheld_setup_scripts(self) -> None:
        mac_script = REPO_ROOT / "setup" / "Setup-Mac-Companion.sh"
        handheld_script = REPO_ROOT / "setup" / "Setup-Handheld-Remote.ps1"
        self.assertTrue(mac_script.is_file())
        self.assertTrue(os.access(mac_script, os.X_OK))

        ps_text = handheld_script.read_text(encoding="utf-8")
        self.assertIn("[switch]$InstallPython", ps_text)
        self.assertIn("Python.Python.3.12", ps_text)
        self.assertIn("WindowsApps", ps_text)
        self.assertIn("100.64.0.0/10", ps_text)
        self.assertIn("fd7a:115c:a1e0::/48", ps_text)

        if os.name != "nt":
            with tempfile.TemporaryDirectory() as tmp_home:
                home_p = Path(tmp_home)
                (home_p / "Desktop").mkdir()
                env = {
                    **os.environ,
                    "HOME": str(home_p),
                    "ALLY_COMPANION_NO_CLIPBOARD": "1",
                }
                run1 = subprocess.run(
                    [
                        "bash",
                        str(mac_script),
                        "--host",
                        "192.168.1.77",
                        "--user",
                        "Player One",
                        "--non-interactive",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(run1.returncode, 0, run1.stderr)
                self.assertTrue((home_p / ".ssh" / "id_ed25519_ally_companion").is_file())
                self.assertTrue((home_p / "Desktop" / "handheld-key.pub.txt").is_file())
                cfg_txt = (home_p / ".ssh" / "config").read_text(encoding="utf-8")
                self.assertIn("Host ally-companion", cfg_txt)
                self.assertIn("HostName 192.168.1.77", cfg_txt)
                self.assertIn('User "Player One"', cfg_txt)

                # Second run creates config.bak and updates Host block cleanly
                run2 = subprocess.run(
                    [
                        "bash",
                        str(mac_script),
                        "--host",
                        "192.168.1.99",
                        "--user",
                        "Player One",
                        "--non-interactive",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(run2.returncode, 0, run2.stderr)
                self.assertTrue((home_p / ".ssh" / "config.bak").is_file())
                cfg_txt2 = (home_p / ".ssh" / "config").read_text(encoding="utf-8")
                self.assertEqual(cfg_txt2.count("Host ally-companion"), 1)
                self.assertIn("HostName 192.168.1.99", cfg_txt2)

    def test_safe_all_scheme_presets_and_vdf_failure_abort(self) -> None:
        self.assertEqual(
            set(PRESET_DEFINITIONS.keys()),
            {"hibernate_on_power_button", "disable_fast_startup", "bag_safe_wake_guard"},
        )
        self.assertNotIn("wifi_no_power_save", PRESET_DEFINITIONS)

        # Deprecated wifi_no_power_save alias performs zero driver registry mutations
        transport = _CountingTransport(
            ps_stdout=json.dumps({
                "is_admin": True,
                "fast_startup_enabled": False,
                "all_schemes_hibernate": True,
                "has_backup": True,
                "scheme_count": 4,
            })
        )
        legacy_res = apply_preset(transport, "wifi_no_power_save", dry_run=False)
        self.assertTrue(legacy_res.get("deprecated"))
        self.assertFalse(legacy_res.get("ok"))
        self.assertEqual(len(transport.ps_calls), 0)

        inspected = inspect_presets(transport)
        self.assertTrue(inspected["is_admin"])
        self.assertFalse(inspected["fast_startup_enabled"])
        self.assertTrue(inspected["all_schemes_hibernate"])
        self.assertTrue(inspected["has_backup"])

        hib_script = build_preset_powershell_script("hibernate_on_power_button")
        self.assertIn("powercfg /list", hib_script)
        self.assertIn("schemes_pbutton", hib_script)
        self.assertIn("foreach ($guid in $guids)", hib_script)
        self.assertIn("powercfg /setdcvalueindex $guid SUB_BUTTONS PBUTTONACTION 2", hib_script)
        self.assertIn("powercfg /setacvalueindex $guid SUB_BUTTONS PBUTTONACTION 2", hib_script)
        self.assertIn("powercfg /setactive SCHEME_CURRENT", hib_script)

        restore_script = build_preset_powershell_script("restore_windows_defaults")
        self.assertIn("schemes_pbutton", restore_script)
        self.assertIn("if ($hasLegacyWifiBackup)", restore_script)

        # Verify corrupted libraryfolders.vdf aborts BEFORE deleting source game files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_lib = root / "Steam"
            dst_lib = root / "SD" / "SteamLibrary"
            src_sa = src_lib / "steamapps"
            src_game = src_sa / "common" / "SafeGame"
            src_game.mkdir(parents=True)
            (src_game / "game.dat").write_bytes(b"important-data")
            src_acf = src_sa / "appmanifest_413150.acf"
            src_acf.write_text('"AppState"\n{\n\t"appid"\t\t"413150"\n}\n', encoding="utf-8")
            corrupt_vdf = src_sa / "libraryfolders.vdf"
            corrupt_vdf.write_text('"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"unclosed"\n', encoding="utf-8")

            move_script = storage_mod._build_cold_archive_transfer_script(
                src_dir=str(src_game),
                acf_path=str(src_acf),
                src_lib=str(src_lib),
                dest_lib=str(dst_lib),
                appid="413150",
                vdf_path=str(corrupt_vdf),
                mode="move",
            )
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-u", "-c", move_script],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            out_obj = json.loads(proc.stdout.strip())
            self.assertFalse(out_obj["ok"])
            self.assertIn("Steam's list of game folders could not be updated", out_obj["error"])
            self.assertTrue((src_game / "game.dat").is_file())
            self.assertTrue(src_acf.is_file())
            self.assertFalse((dst_lib / "steamapps" / "common" / "SafeGame").exists())

    def test_frozen_pyinstaller_run_python_post_cancel_job_failure_and_lock_release_recovery(self) -> None:
        import threading
        import time
        from typing import Any
        from unittest import mock

        from ally_companion.jobs import JobManager
        from ally_companion.locks import OperationLockManager
        from ally_companion.safety import SafetyViolationError
        from ally_companion.transport.local_windows import LocalWindowsTransport

        # 1. Simulate frozen PyInstaller AllyCompanion.exe (sys.frozen = True) invoking __main__.main()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sample_a.rom").write_bytes(b"ROM_A")
            (root / "sample_b.rom").write_bytes(b"ROM_B")
            src_dir = Path(__file__).resolve().parents[1] / "src"
            fake_frozen_py = root / "FakeAllyCompanionExe.py"
            fake_frozen_py.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                f"sys.path.insert(0, {json.dumps(str(src_dir))})\n"
                "sys.frozen = True\n"
                "from ally_companion.__main__ import main\n"
                "raise SystemExit(main())\n",
                encoding="utf-8",
            )
            if os.name == "nt":
                fake_frozen_exe = root / "FakeAllyCompanionExe.cmd"
                fake_frozen_exe.write_text(
                    f'@"{sys.executable}" "{fake_frozen_py}" %*\r\n',
                    encoding="utf-8",
                )
            else:
                fake_frozen_py.chmod(0o755)
                fake_frozen_exe = fake_frozen_py

            snippet = (
                "import glob, json, os\n"
                f"matches = sorted(os.path.basename(p) for p in glob.glob({json.dumps(str(root / '*.rom'))}))\n"
                "print(json.dumps({'ok': True, 'matches': matches}))\n"
            )
            with (
                mock.patch("ally_companion.transport.local_windows.os.name", "nt"),
                mock.patch.object(sys, "frozen", True, create=True),
                mock.patch.object(sys, "executable", str(fake_frozen_exe)),
            ):
                res = LocalWindowsTransport().run_python(snippet, timeout=15)
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
            parsed = json.loads(res.stdout)
            self.assertTrue(parsed["ok"])
            self.assertEqual(parsed["matches"], ["sample_a.rom", "sample_b.rom"])

        # 2. JobManager must preserve status='failed' and rec.error when non-JobCancelledError is raised after cancel()
        jm = JobManager()
        entered_post_format = threading.Event()
        proceed_after_cancel = threading.Event()

        def _uninterruptible_post_format_worker(rep: Any) -> dict[str, object]:
            rep.update(pct=60.0, stage="stage3_restore", message="Restoring after Format-Volume")
            entered_post_format.set()
            proceed_after_cancel.wait(timeout=30)
            # Post-format allow_cancel=False does NOT call rep.raise_if_cancelled()
            raise SafetyViolationError(
                "Stage 3 parity check failed; complete backup remains preserved at C:\\AllyStaging\\sd_backup_01"
            )

        rec = jm.submit("storage.migrate_sd_ntfs", _uninterruptible_post_format_worker)
        self.assertTrue(entered_post_format.wait(timeout=30))
        jm.cancel(rec.job_id)
        proceed_after_cancel.set()

        deadline = time.time() + 5.0
        final_rec = jm.get(rec.job_id)
        while final_rec is not None and final_rec.status not in ("completed", "failed", "cancelled") and time.time() < deadline:
            time.sleep(0.02)
            final_rec = jm.get(rec.job_id)
        assert final_rec is not None
        self.assertEqual(final_rec.status, "failed")
        self.assertIsNotNone(final_rec.error)
        self.assertIn("C:\\AllyStaging\\sd_backup_01", str(final_rec.error))

        # 3. OperationLockManager.release() must not self-deadlock subsequent in-process acquire() after transient contention
        with tempfile.TemporaryDirectory() as lock_tmp:
            lock_file = Path(lock_tmp) / "operation.lock"
            lm = OperationLockManager(lock_path=lock_file, read_retries=2, retry_delay_seconds=0.001)
            lease1 = lm.acquire("storage.move", holder="desktop_web")
            self.assertTrue(lock_file.is_file())

            # A virus scanner briefly holding the description file must not keep the operation locked.
            with mock.patch.object(Path, "unlink", side_effect=PermissionError("in use")):
                lease1.release()

            self.assertTrue(lock_file.is_file())
            lease2 = lm.acquire("saves.backup", holder="desktop_web")
            try:
                self.assertEqual(lease2.metadata["operation"], "saves.backup")
            finally:
                lease2.release()
            self.assertFalse(lock_file.exists())

    def test_round4_windows_einval_stdin_pipe_wifi_adapter_winreg_and_dynamic_low_space_pct(self) -> None:
        import base64
        import errno
        import io

        from ally_companion.features.snapshot import _BATCHED_OVERVIEW_PAYLOAD
        from ally_companion.transport.ssh import clear_resolved_python_cache

        # 1. Windows OSError(errno.EINVAL) on proc.stdin.write() during SshTransport.upload_file / download_file
        class _EinvalStdin:
            def __init__(self) -> None:
                self.closed = False

            def write(self, _data: bytes) -> int:
                raise OSError(errno.EINVAL, "Invalid argument")

            def flush(self) -> None:
                raise OSError(errno.EINVAL, "Invalid argument")

            def close(self) -> None:
                self.closed = True

        class _FakeEarlyExitProc:
            def __init__(self, rc: int, out_bytes: bytes, err_bytes: bytes) -> None:
                self.returncode = rc
                self._out = out_bytes
                self._err = err_bytes
                self.stdin = _EinvalStdin()
                self.stdout = io.BytesIO(out_bytes)
                self.stderr = io.BytesIO(err_bytes)

            def communicate(self, timeout: int | None = None) -> tuple[bytes, bytes]:
                return self._out, self._err

            def poll(self) -> int:
                return self.returncode

            def wait(self, timeout: int | None = None) -> int:
                return self.returncode

            def kill(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_f = root / "payload.bin"
            src_f.write_bytes(b"X" * 8192)
            dst_f = root / "dl.bin"

            clear_resolved_python_cache()
            tx = SshTransport(host="192.168.1.55", ssh_user="Player", port=22)

            # (a) upload_file preserves remote JSON disk-full error when stdin raises EINVAL
            disk_full_proc = _FakeEarlyExitProc(
                1,
                b'{"ok": false, "error": "Remote disk D: is full (ENOSPC)"}\n',
                b"",
            )
            with (
                mock.patch("shutil.which", return_value="/usr/bin/ssh"),
                mock.patch("subprocess.Popen", return_value=disk_full_proc),
                self.assertRaisesRegex(RuntimeError, "Remote disk D: is full"),
            ):
                tx.upload_file(src_f, r"D:\AllyCompanion\Inbox\payload.bin")

            # (b) upload_file retries when attempt==0 hits WindowsApps Python 9009 stub + EINVAL on stdin
            payload_sha = hashlib.sha256(b"X" * 8192).hexdigest()

            class _AcceptingStdin:
                def write(self, _d: bytes) -> int:
                    return len(_d)

                def flush(self) -> None:
                    pass

                def close(self) -> None:
                    pass

            ok_up_proc = _FakeEarlyExitProc(
                0,
                json.dumps({"ok": True, "bytes": 8192, "sha256": payload_sha}).encode("utf-8"),
                b"",
            )
            ok_up_proc.stdin = _AcceptingStdin()  # type: ignore[assignment]
            stub_up_proc = _FakeEarlyExitProc(
                9009,
                b"",
                b"Python was not found; run without arguments to install from the Microsoft Store",
            )
            clear_resolved_python_cache()
            with (
                mock.patch("shutil.which", return_value="/usr/bin/ssh"),
                mock.patch("subprocess.Popen", side_effect=[stub_up_proc, ok_up_proc]) as popen_up,
                mock.patch.object(tx, "_resolve_remote_python", return_value=r"C:\Python312\python.exe"),
            ):
                up_out = tx.upload_file(src_f, r"D:\AllyCompanion\Inbox\payload.bin")
                self.assertTrue(up_out["ok"])
                self.assertEqual(popen_up.call_count, 2)

            # (c) download_file retries when attempt==0 hits WindowsApps Python 9009 stub + EINVAL on stdin
            dl_bytes = b"DOWNLOAD_OK_PAYLOAD"
            dl_sha = hashlib.sha256(dl_bytes).hexdigest()
            dl_b64 = base64.b64encode(dl_bytes)
            ok_dl_stream = (
                f'META {{"size": {len(dl_bytes)}}}\n'.encode()
                + b"D "
                + dl_b64
                + b"\n"
                + f"EOF {dl_sha} {len(dl_bytes)}\n".encode()
            )
            stub_dl_proc = _FakeEarlyExitProc(
                9009,
                b"",
                b"Python was not found; run without arguments to install from the Microsoft Store",
            )
            ok_dl_proc = _FakeEarlyExitProc(0, ok_dl_stream, b"")
            ok_dl_proc.stdin = _AcceptingStdin()  # type: ignore[assignment]
            clear_resolved_python_cache()
            with (
                mock.patch("shutil.which", return_value="/usr/bin/ssh"),
                mock.patch("subprocess.Popen", side_effect=[stub_dl_proc, ok_dl_proc]) as popen_dl,
                mock.patch.object(tx, "_resolve_remote_python", return_value=r"C:\Python312\python.exe"),
            ):
                dl_out = tx.download_file(r"D:\AllyCompanion\Inbox\payload.bin", dst_f)
                self.assertTrue(dl_out["ok"])
                self.assertEqual(dst_f.read_bytes(), dl_bytes)
                self.assertEqual(popen_dl.call_count, 2)

        # 2. Read-only winreg Wi-Fi adapter probe in _BATCHED_OVERVIEW_PAYLOAD + dynamic low_space_warn_fraction label
        self.assertIn("{4d36e972-e325-11ce-bfc1-08002be10318}", _BATCHED_OVERVIEW_PAYLOAD)
        self.assertIn('"wifi_adapter"', _BATCHED_OVERVIEW_PAYLOAD)

        low_space_payload = {
            "hardware": {
                "manufacturer": "ASUSTeK COMPUTER INC.",
                "model": "ROG Ally X RC72LA_RC72LA",
                "system_family": "ROG Ally",
                "total_ram_gb": 24.0,
                "os_caption": "Windows 11 Home",
                "os_build": "26200",
            },
            "environment": {
                "username": "Player",
                "user_profile": r"C:\Users\Player",
                "steam_path": "",
                "steam_libraries": [],
                "xbox_roots": [],
                "epic_roots": [],
                "gog_roots": [],
                "emulation_roots": [],
                "volumes": [
                    {
                        "letter": "C",
                        "root": "C:\\",
                        "fs": "NTFS",
                        "label": "OS",
                        "free_bytes": 12 * 1024**3,
                        "total_bytes": 100 * 1024**3,
                        "drive_type": 3,
                    }
                ],
            },
            "system": {
                "battery_percent": 90,
                "on_ac": True,
                "defender_enabled": True,
                "realtime_protection": True,
                "fast_startup_enabled": False,
                "all_schemes_hibernate": True,
                "sshd_status": "Running",
                "sshd_start_type": "Automatic",
                "is_admin": True,
                "wifi_adapter": "MediaTek Wi-Fi 6E MT7922 160MHz",
                "disk_health": [],
            },
            "presets_current": {"all_schemes_hibernate": True, "fast_startup_enabled": False},
            "games": {"steam": [], "steam_archived": [], "xbox": [], "epic": [], "gog": []},
            "streaming": {"detected": {}, "gamepad_reminder": ""},
        }

        class _SnapTx:
            mode_name = "remote_ssh"
            target_label = "192.168.1.55"

            def probe(self) -> dict[str, object]:
                return {"ok": True}

            def run_python(self, _s: str, timeout: int = 20) -> CommandResult:
                return CommandResult(0, json.dumps(low_space_payload), "")

            def run_powershell(self, _s: str, timeout: int = 20) -> CommandResult:
                return CommandResult(0, "", "")

        snap_15 = collect_overview_snapshot(_SnapTx(), low_space_warn_fraction=0.15)
        volume = low_space_payload["environment"]["volumes"][0]
        with mock.patch.dict(volume, total_bytes=1906 * 1024**3, free_bytes=167 * 1024**3):
            roomy = collect_overview_snapshot(_SnapTx())
        self.assertFalse(any("free space" in w for w in roomy["warnings"]), roomy["warnings"])
        self.assertEqual(snap_15["system"]["wifi_adapter"], "MediaTek Wi-Fi 6E MT7922 160MHz")
        self.assertTrue(any("15%" in w for w in snap_15["warnings"]), snap_15["warnings"])
        self.assertFalse(any("10%" in w for w in snap_15["warnings"]), snap_15["warnings"])


if __name__ == "__main__":
    unittest.main()
