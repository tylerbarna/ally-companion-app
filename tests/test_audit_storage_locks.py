"""Regression tests for data-loss and locking faults in card migration, game moves, SSH transfers, and the CLI."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion import __main__ as cli
from ally_companion.device_lock import assert_device_idle, device_operation
from ally_companion.features import sd_formatter, storage
from ally_companion.jobs import JobCancelledError
from ally_companion.locks import OperationLockedError, OperationLockManager, plain_operation_name
from ally_companion.safety import SafetyViolationError
from ally_companion.transport import ssh
from ally_companion.transport.base import CommandResult

GIB = 1024**3
SRC_DIR = Path(__file__).resolve().parents[1] / "src"


def _run_local(script: str, timeout: int = 60) -> CommandResult:
    proc = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-"],
        input=script,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return CommandResult(proc.returncode, proc.stdout, proc.stderr)


class _CardTransport:
    """Runs the real handheld Python scripts against temp folders and simulates the PowerShell side."""

    def __init__(self, card: Path, home: Path, **target: Any) -> None:
        self.card = card
        self.home = home
        self.events: list[str] = []
        self.on_ac: bool | None = True
        self.processes = [{"name": "explorer", "path": "C:\\Windows\\explorer.exe"}]
        self.flush_ok = True
        self.fail_restore = False
        self.after_first_preflight: dict[str, Any] = {}
        self.target = {
            "exists": True,
            "fs": "exFAT",
            "label": "CARD",
            "volume_serial": "1A2B3C4D",
            "disk_number": 1,
            "partition_number": 1,
            "total_bytes": 256 * GIB,
            "bus_type": "SD",
            "media_type": "Unspecified",
            "drive_type": "Removable",
            "gpt_type": "",
            **target,
        }

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        if "Format-Volume -DriveLetter" in script:
            self.events.append("format")
            self.format_script = script
            for child in self.card.iterdir():
                shutil.rmtree(child) if child.is_dir() else child.unlink()
            self.target["fs"] = "NTFS"
            return CommandResult(0, json.dumps({"ok": True, "fs": "NTFS"}), "")
        if "Write-VolumeCache" in script:
            self.events.append("flush")
            return CommandResult(0 if self.flush_ok else 1, "", "" if self.flush_ok else "device error")
        if "preflight" in self.events:
            for key, value in self.after_first_preflight.items():
                if key in self.target:
                    self.target[key] = value
                else:
                    setattr(self, key, value)
        self.events.append("preflight")
        payload = {
            "is_admin": True,
            "on_ac": self.on_ac,
            "system_drive": "C",
            "user_profile": str(self.home),
            "volumes": [
                {"letter": "C", "fs": "NTFS", "free_bytes": 900 * GIB, "total_bytes": 1024 * GIB, "drive_type": "Fixed"},
                {"letter": "D", "fs": "exFAT", "free_bytes": GIB, "total_bytes": 256 * GIB},
            ],
            "target": self.target,
            "processes": self.processes,
        }
        return CommandResult(0, json.dumps(payload), "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        if self.fail_restore and "restored_files" in script:
            # Copy the first file for real, then lose the connection.
            _run_local(script.replace("        restored_files += 1\n        restored_bytes += written", "        break"))
            return CommandResult(255, "", "Connection reset by peer")
        return _run_local(script)


class _Reporter:
    """Keeps every update, and asks to stop when ``stop_at`` is reached."""

    def __init__(self, stop_at: str = "") -> None:
        self.stop_at = stop_at
        self.seen: list[dict[str, Any]] = []

    def update(self, **what: Any) -> None:
        self.seen.append(what)

    def is_cancelled(self) -> bool:
        return bool(self.seen) and self.seen[-1]["stage"] == self.stop_at

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled():
            raise JobCancelledError("Stopped.")


class TestCardMigration(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.card = self.root / "card"
        self.home = self.root / "home"
        (self.card / "saves").mkdir(parents=True)
        self.home.mkdir()
        (self.card / "saves" / "a.srm").write_text("SAVE-A")
        (self.card / "saves" / "b.srm").write_text("SAVE-B")

    def _go(self, tx: _CardTransport, **kwargs: Any) -> dict[str, Any]:
        opts: dict[str, Any] = {"dry_run": False, "confirm_token": "FORMAT-D-TO-NTFS", **kwargs}
        return sd_formatter.preview_or_migrate_sd_to_ntfs(
            tx, drive_letter="D", drive_root_overrides={"D": str(self.card)}, **opts
        )

    def _staged(self) -> list[Path]:
        return sorted(self.home.rglob("*_to_ntfs_*/files/saves/*.srm"))

    def _assert_not_formatted(self, tx: _CardTransport) -> None:
        self.assertNotIn("format", tx.events)
        self.assertEqual((self.card / "saves" / "b.srm").read_text(), "SAVE-B")

    def test_same_size_save_rewritten_during_backup_blocks_format_on_large_cards(self) -> None:
        tx = _CardTransport(self.card, self.home)

        def _edit(root: str, _staging: str) -> None:
            Path(root, "saves", "a.srm").write_text("SAVE-Z")

        with self.assertRaisesRegex(SafetyViolationError, "The backup does not match the card"):
            self._go(tx, pre_format_verify_hook=_edit, pre_format_full_sha_max_bytes=0)
        self._assert_not_formatted(tx)
        self.assertEqual((self.card / "saves" / "a.srm").read_text(), "SAVE-Z")

    def test_change_between_verification_and_format_is_caught(self) -> None:
        tx = _CardTransport(self.card, self.home)
        real = sd_formatter._assert_still_safe_to_format

        def _edit_then_check(*args: Any, **kwargs: Any) -> None:
            save = self.card / "saves" / "a.srm"
            save.write_text("SAVE-Z")
            os.utime(save, (1, 1))
            real(*args, **kwargs)

        with (
            mock.patch.object(sd_formatter, "_assert_still_safe_to_format", _edit_then_check),
            self.assertRaisesRegex(SafetyViolationError, "changed after it was backed up"),
        ):
            self._go(tx)
        self._assert_not_formatted(tx)

    def test_hard_drives_and_unidentifiable_cards_are_refused(self) -> None:
        for fields, message in (
            ({"bus_type": "USB", "drive_type": "Fixed"}, "not a removable card"),
            ({"bus_type": "SCSI", "drive_type": "Fixed"}, "not a removable card"),
            ({"bus_type": "USB", "drive_type": ""}, "not a removable card"),
            ({"volume_serial": ""}, "could not be identified"),
        ):
            with self.subTest(fields=fields):
                tx = _CardTransport(self.card, self.home, **fields)
                with self.assertRaisesRegex(SafetyViolationError, message):
                    self._go(tx)
                self._assert_not_formatted(tx)

    def test_card_reader_reporting_removable_media_is_accepted(self) -> None:
        self.assertTrue(self._go(_CardTransport(self.card, self.home, bus_type="USB"))["ok"])

    def test_charger_is_required_and_unknown_power_is_not_treated_as_charging(self) -> None:
        for state in (False, None):
            with self.subTest(on_ac=state):
                tx = _CardTransport(self.card, self.home)
                tx.on_ac = state
                self.assertFalse(self._go(tx, dry_run=True)["is_on_ac_power"])
                with self.assertRaisesRegex(SafetyViolationError, "charger"):
                    self._go(tx)
                self._assert_not_formatted(tx)

    def test_checks_are_repeated_after_the_backup(self) -> None:
        for change, message in (
            ({"volume_serial": "FFFF0000"}, "no longer the card"),
            ({"disk_number": 2}, "no longer the card"),
            ({"on_ac": False}, "charger was disconnected"),
            ({"processes": [{"name": "steam", "path": "D:\\steam.exe"}]}, "started during the backup"),
            ({"processes": []}, "Could not list running programs"),
        ):
            with self.subTest(change=change):
                tx = _CardTransport(self.card, self.home)
                tx.after_first_preflight = change
                with self.assertRaisesRegex(SafetyViolationError, message):
                    self._go(tx)
                self._assert_not_formatted(tx)

    def test_format_script_checks_identity_before_formatting(self) -> None:
        tx = _CardTransport(self.card, self.home)
        self._go(tx)
        script = tx.format_script
        self.assertIn("-ne '1A2B3C4D'", script)
        self.assertLess(script.index("throw"), script.index("Format-Volume -DriveLetter"))

    def _watched(self, **after: Any) -> tuple[_CardTransport, _Reporter]:
        """A card that takes a moment to copy, looked at often."""
        for n in range(8):
            (self.card / "saves" / f"{n}.bin").write_bytes(bytes(1000))
        tx = _CardTransport(self.card, self.home)
        plain = tx.run_python

        def slow(script: str, timeout: int = 30) -> CommandResult:
            res = plain(script.replace('_pg["next"] = now + 1.0', "_pg_time.sleep(0.05)"), timeout)
            tx.events.append(f"script:{'stopped' in (res.stdout + res.stderr)}")
            return res

        tx.run_python = slow  # type: ignore[method-assign]
        patcher = mock.patch.object(sd_formatter, "_WATCH_SECONDS", 0.05)
        patcher.start()
        self.addCleanup(patcher.stop)
        return tx, _Reporter(**after)

    def test_every_long_step_shows_how_far_it_is(self) -> None:
        tx, rep = self._watched()
        self.assertTrue(self._go(tx, progress=rep)["ok"])
        moving = {u["stage"] for u in rep.seen if 0 < u["bytes_done"] < u["bytes_total"]}
        self.assertEqual(moving, {"stage1_backup", "stage1_verify_parity", "stage3_restore", "stage3_verify_parity"})
        pcts = [u["pct"] for u in rep.seen]
        self.assertEqual(pcts, sorted(pcts))
        self.assertEqual(rep.seen[-1]["message"], "D: is now an NTFS card. 10 files put back and checked.")

    def test_stop_ends_the_copy_at_once_and_leaves_the_card_alone(self) -> None:
        for stage in ("stage1_backup", "stage1_verify_parity"):
            with self.subTest(stage):
                tx, rep = self._watched(stop_at=stage)
                with self.assertRaisesRegex(JobCancelledError, "The card was not changed"):
                    self._go(tx, progress=rep)
                self.assertIn("script:True", tx.events)  # the script itself ended early
                self._assert_not_formatted(tx)
                self.assertEqual(list(self.home.rglob("*_to_ntfs_*")), [])

    def test_stop_after_the_erase_still_puts_the_files_back(self) -> None:
        tx, rep = self._watched(stop_at="stage3_restore")
        self.assertTrue(self._go(tx, progress=rep)["ok"])
        self.assertEqual((self.card / "saves" / "b.srm").read_text(), "SAVE-B")

    def test_the_steps_shown_first_say_what_will_happen(self) -> None:
        tx = _CardTransport(self.card, self.home)
        tx.on_ac = False
        out = self._go(tx, dry_run=True)
        self.assertFalse(out["can_proceed"])
        self.assertIn("charger", out["warnings"][0])
        self.assertEqual([s.split()[0] for s in out["safety_steps"]], ["Copies", "Compares", "Erases", "Copies"])
        shutil.rmtree(self.card / "saves")
        self.assertEqual([s.split()[0] for s in self._go(tx, dry_run=True)["safety_steps"]], ["The", "Erases"])

    def test_unconfirmed_flush_keeps_the_backup(self) -> None:
        tx = _CardTransport(self.card, self.home)
        tx.flush_ok = False
        out = self._go(tx)
        self.assertTrue(out["ok"])
        self.assertFalse(out["staging_cleaned"])
        self.assertTrue(out["warnings"])
        self.assertEqual(len(self._staged()), 2)

    def _interrupt(self) -> _CardTransport:
        tx = _CardTransport(self.card, self.home)
        tx.fail_restore = True
        with self.assertRaisesRegex(SafetyViolationError, "Finish Restoring Card"):
            self._go(tx)
        tx.fail_restore = False
        self.assertEqual(len(list(self.card.rglob("*.srm"))), 1)
        return tx

    def _resume(self, tx: _CardTransport, **kwargs: Any) -> dict[str, Any]:
        return sd_formatter.preview_or_resume_sd_restore(
            tx, drive_letter="D", drive_root_overrides={"D": str(self.card)}, **kwargs
        )

    def test_interrupted_restore_can_be_resumed(self) -> None:
        tx = self._interrupt()
        preview = self._resume(tx)
        self.assertEqual((preview["dry_run"], preview["files"]), (True, 2))
        self.assertEqual(len(list(self.card.rglob("*.srm"))), 1)

        rep = _Reporter()
        done = self._resume(tx, dry_run=False, progress=rep)
        self.assertEqual([u["message"][:11] for u in rep.seen], ["Step 1 of 2", "Step 2 of 2"])
        self.assertTrue(done["staging_cleaned"])
        self.assertEqual((self.card / "saves" / "a.srm").read_text(), "SAVE-A")
        self.assertEqual((self.card / "saves" / "b.srm").read_text(), "SAVE-B")
        self.assertEqual(tx.events.count("format"), 1)
        self.assertEqual(self._staged(), [])

    def test_resume_never_replaces_a_newer_file(self) -> None:
        tx = self._interrupt()
        (self.card / "saves" / "a.srm").write_text("NEWER!")
        with self.assertRaisesRegex(SafetyViolationError, "already a different file on the card"):
            self._resume(tx, dry_run=False)
        self.assertEqual((self.card / "saves" / "a.srm").read_text(), "NEWER!")
        self.assertEqual(len(self._staged()), 2)

    def test_second_computer_cannot_start_while_the_handheld_is_busy(self) -> None:
        tx = _CardTransport(self.card, self.home)
        with device_operation(tx, "storage.move"), self.assertRaises(OperationLockedError):
            self._go(tx)
        self._assert_not_formatted(tx)
        assert_device_idle(tx)


_HOLD_LOCK = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from ally_companion.locks import OperationLockManager
lease = OperationLockManager(Path(sys.argv[2])).acquire("mods.install", holder="cli")
print("held", flush=True)
time.sleep(60)
"""


class TestCutOffTask(unittest.TestCase):
    def test_a_task_that_stopped_reporting_says_when_the_handheld_is_free(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {"ALLY_COMPANION_DEVICE_LOCK_DIR": tmp}):
            handheld = mock.Mock(run_python=_run_local)
            lock = Path(tmp) / "device-operation.lock"
            with device_operation(handheld, "saves.restore"):
                held = json.loads(lock.read_text(encoding="utf-8"))
                for left, expected in ((590, ""), (440, ""), (290, "free again in about 5 minutes."), (20, "free again in about 1 minute.")):
                    lock.write_text(json.dumps({**held, "expires_at": time.time() + left}), encoding="utf-8")
                    with self.subTest(left=left), self.assertRaises(OperationLockedError) as caught, device_operation(handheld, "storage.move"):
                        pass
                    said = str(caught.exception)
                    self.assertIn("Another task is still running", said)
                    self.assertTrue(said.endswith(expected or "then try again."), said)
                lock.write_text(json.dumps({**held, "expires_at": time.time() - 1}), encoding="utf-8")
                with device_operation(handheld, "storage.move"):
                    pass  # nobody has to clear it by hand


class TestHostLock(unittest.TestCase):
    def test_a_clash_is_explained_in_plain_words(self) -> None:
        for operation, holder, said in (
            ("sync.mirror_saves", "desktop_web", "Another task is still running: syncing your saves. "),
            ("steam_move", "mobile:My Phone", "Another task is still running: moving a game (started on My Phone). "),
            ("mods.toggle", "companion on LAPTOP", "Another task is still running: changing mods (started on LAPTOP). "),
            ("something.new", "", "Another task is still running. "),
        ):
            exc = OperationLockedError(holder=holder, operation=operation, job_id="j1", started_at="2026-12-23")
            self.assertEqual(str(exc), said + "Wait for it to finish, then try again.")
            self.assertEqual((exc.to_dict()["operation"], exc.to_dict()["job_id"]), (operation, "j1"))

    def test_every_task_has_a_plain_name(self) -> None:
        call = re.compile(r"""(?:\b(?:acquire|submit)\(|device_operation\(transport, |operation=|job_type=)\s*f?"([a-z_]+[._][a-z_.]*)""")
        used = {n for p in SRC_DIR.rglob("*.py") for n in call.findall(p.read_text(encoding="utf-8"))}
        self.assertGreater(len(used), 35)
        self.assertEqual(sorted(n for n in used if not plain_operation_name(n)), [])

    def test_other_process_blocks_and_its_death_frees_the_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "operation.lock"
            proc = subprocess.Popen(
                [sys.executable, "-c", _HOLD_LOCK, str(SRC_DIR), str(path)], stdout=subprocess.PIPE, text=True
            )
            try:
                assert proc.stdout is not None
                self.assertEqual(proc.stdout.readline().strip(), "held")
                manager = OperationLockManager(path)
                self.assertEqual((manager.current_lock() or {})["operation"], "mods.install")
                with self.assertRaises(OperationLockedError) as ctx:
                    manager.acquire("saves.backup")
                self.assertEqual(ctx.exception.operation, "mods.install")
            finally:
                proc.kill()
                proc.communicate()
            self.assertIsNone(manager.current_lock())
            manager.acquire("saves.backup").release()

    def test_leftover_metadata_with_a_live_pid_or_other_hostname_is_not_a_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "operation.lock"
            path.write_text(json.dumps({"operation": "old", "pid": os.getpid(), "hostname": "renamed-computer"}))
            manager = OperationLockManager(path)
            self.assertIsNone(manager.current_lock())
            manager.acquire("saves.backup").release()

    def test_only_one_of_many_threads_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "operation.lock"
            start = threading.Barrier(8)
            wins: list[Any] = []

            def _try() -> None:
                start.wait()
                with contextlib.suppress(OperationLockedError):
                    wins.append(OperationLockManager(path).acquire("race"))

            threads = [threading.Thread(target=_try) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(len(wins), 1)
            wins[0].release()


class TestSshWatchdog(unittest.TestCase):
    def _sleeping_process(self) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )

    def _wait_killed(self, watchdog: ssh._TransferWatchdog, proc: subprocess.Popen[bytes]) -> None:
        watchdog.start()
        try:
            started = time.monotonic()
            proc.communicate(timeout=20)
            self.assertLess(time.monotonic() - started, 15)
        finally:
            watchdog.stop()
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_stalled_transfer_is_ended(self) -> None:
        proc = self._sleeping_process()
        watchdog = ssh._TransferWatchdog(proc, None, 1)
        self._wait_killed(watchdog, proc)
        with self.assertRaisesRegex(RuntimeError, "stopped making progress"):
            watchdog.raise_if_tripped()

    def test_cancel_ends_a_blocked_transfer(self) -> None:
        proc = self._sleeping_process()
        watchdog = ssh._TransferWatchdog(proc, mock.Mock(is_cancelled=lambda: True), 600)
        self._wait_killed(watchdog, proc)
        with self.assertRaises(JobCancelledError):
            watchdog.raise_if_tripped()

    def test_connections_notice_a_sleeping_handheld_and_do_not_forward_the_agent(self) -> None:
        cmd = ssh.SshTransport("ally")._base_cmd(timeout=10)
        self.assertIn("ForwardAgent=no", cmd)
        self.assertIn("ServerAliveInterval=15", cmd)
        self.assertIn("ServerAliveCountMax=4", cmd)


class TestSteamMove(unittest.TestCase):
    def test_empty_process_list_is_not_proof_that_steam_is_closed(self) -> None:
        tx = mock.Mock()
        tx.run_powershell.return_value = CommandResult(0, "", "")
        with self.assertRaises(SafetyViolationError):
            storage._query_running_process_exes(tx)

    def _commit(self, *, copy_present: bool) -> tuple[Path, str]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name in ("src", "dst"):
            (root / name).mkdir()
            (root / name / "game.exe").write_text("x")
            (root / f"{name}.acf").write_text("acf")
        if not copy_present:
            shutil.rmtree(root / "dst")
        (root / "lib.vdf").write_text("AFTER")
        args = [str(root / n) for n in ("src", "src.acf", "dst", "dst.acf", "lib.vdf")]
        res = _run_local(
            storage._STEAM_REMOTE_TRANSFER_PREAMBLE
            + f"\nprint(_remove_moved_source(*{args!r}, b'BEFORE'))\n"
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return root, res.stdout.strip()

    def test_original_is_deleted_only_while_the_copy_exists(self) -> None:
        root, reason = self._commit(copy_present=True)
        self.assertEqual(reason, "")
        self.assertFalse((root / "src").exists())
        self.assertEqual((root / "lib.vdf").read_text(), "AFTER")

        root, reason = self._commit(copy_present=False)
        self.assertIn("cancel", reason)
        self.assertTrue((root / "src" / "game.exe").is_file())
        self.assertTrue((root / "src.acf").is_file())
        self.assertEqual((root / "lib.vdf").read_text(), "BEFORE")


class TestCliLocking(unittest.TestCase):
    def _run(self, *argv: str) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(list(argv))
        return code, err.getvalue()

    def test_changing_commands_wait_for_the_operation_lock_and_previews_do_not(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(cli, "OperationLockManager", lambda: OperationLockManager(Path(tmp) / "operation.lock")),
            mock.patch.object(cli, "_run_transport_command", return_value=0) as run,
            OperationLockManager(Path(tmp) / "operation.lock").acquire("storage.move"),
        ):
            for argv in (
                ("backup-saves", "--apply"),
                ("storage", "move", "1", "D", "--apply"),
                ("storage", "resume-sd-restore", "--drive-letter", "D", "--apply"),
                ("startup", "restore"),
                ("media", "export"),
                ("sync",),
            ):
                with self.subTest(argv=argv):
                    code, err = self._run(*argv)
                    self.assertEqual(code, 1)
                    self.assertIn("storage.move", err)
            run.assert_not_called()
            for argv in (("backup-saves",), ("startup", "list"), ("battery",)):
                with self.subTest(argv=argv):
                    self.assertEqual(self._run(*argv)[0], 0)


if __name__ == "__main__":
    unittest.main()
