"""Unit and adversarial tests for Wave C1 battery diagnostics, startup trim, and app rescue."""

from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import nullcontext, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

from ally_companion.features import battery, presets, rescue, startup
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult

# Empirical Windows 11 25H2 (ROG Ally X RC72LA) battery report XML schema.
REAL_ALLY_BATTERY_XML = """<?xml version="1.0" encoding="utf-8"?>
<BatteryReport xmlns="http://schemas.microsoft.com/battery/2012" version="1.0">
  <SystemInformation>
    <ComputerName>HANDHELD-PC</ComputerName>
    <SystemManufacturer>ASUSTeK COMPUTER INC.</SystemManufacturer>
    <SystemProductName>ROG Ally X RC72LA_RC72LA</SystemProductName>
    <BIOSDate>08/02/2026</BIOSDate>
    <BIOSVersion>RC72LA.313</BIOSVersion>
    <OSBuild>26200.1.amd64fre.ge_release.240331-1435</OSBuild>
    <ConnectedStandby>1</ConnectedStandby>
  </SystemInformation>
  <Batteries>
    <Battery>
      <Id>ASUS Battery</Id>
      <Manufacturer>ASUSTeK</Manufacturer>
      <Chemistry>LIon</Chemistry>
      <DesignCapacity>80000</DesignCapacity>
      <FullChargeCapacity>69920</FullChargeCapacity>
      <CycleCount>0</CycleCount>
    </Battery>
  </Batteries>
</BatteryReport>
"""

REAL_ALLY_WAKETIMERS_OUTPUT = (
    "Timer set by [SERVICE] \\Device\\HarddiskVolume3\\Windows\\System32\\svchost.exe "
    "(SystemEventsBroker) expires at 7:30:30 AM on 12/22/2026.\n"
    "  Reason: Windows will execute "
    "'NT TASK\\Microsoft\\Windows\\UpdateOrchestrator\\Schedule Wake To Work' "
    "scheduled task that requested waking the computer.\n"
)

REAL_ALLY_LASTWAKE_OUTPUT = """Wake History Count - 1
Wake History [0]
  Wake Source Count - 1
  Wake Source [0]
    Type: Wake Timer
    Owner: [SERVICE] \\Device\\HarddiskVolume3\\Windows\\System32\\svchost.exe (SystemEventsBroker)
"""

REAL_ALLY_REQUESTS_OUTPUT = """DISPLAY:
None.

SYSTEM:
[DRIVER] AMD Audio Device (HDAUDIO\\FUNC_01)
An audio stream is currently in use.

AWAYMODE:
None.

EXECUTION:
None.

PERFBOOST:
None.

ACTIVELOCKSCREEN:
None.
"""


def _build_rtcwake_qh_output(ac_idx: int, dc_idx: int) -> str:
    return (
        "Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)\n"
        f"  Subgroup GUID: {battery.SUB_SLEEP_GUID}  (Sleep)\n"
        f"    Power Setting GUID: {battery.RTCWAKE_GUID}  (Allow wake timers)\n"
        "      Possible Setting Index: 000\n"
        "      Possible Setting Friendly Name: Disable\n"
        "      Possible Setting Index: 001\n"
        "      Possible Setting Friendly Name: Enable\n"
        "      Possible Setting Index: 002\n"
        "      Possible Setting Friendly Name: Important Wake Timers Only\n"
        f"    Current AC Power Setting Index: 0x{ac_idx:08x}\n"
        f"    Current DC Power Setting Index: 0x{dc_idx:08x}\n"
    )


class _MockTransport:
    """Deterministic mock transport tracking single-round-trip calls."""

    def __init__(
        self,
        *,
        python_result: CommandResult | None = None,
        ps_result: CommandResult | None = None,
    ) -> None:
        self.mode_name = "remote_ssh"
        self.target_label = "Mock Handheld"
        self.python_result = python_result or CommandResult(0, "{}", "")
        self.ps_result = ps_result or CommandResult(0, "[]", "")
        self.python_calls: list[str] = []
        self.ps_calls: list[str] = []

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.python_calls.append(script)
        return self.python_result

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.ps_calls.append(script)
        return self.ps_result


class _InMemoryHkcuWinreg:
    """In-memory winreg emulator that strictly enforces HKCU-only registry access."""

    HKEY_CURRENT_USER = 0x80000001
    HKEY_LOCAL_MACHINE = 0x80000002
    KEY_READ = 0x20019
    KEY_SET_VALUE = 0x0002
    REG_SZ = 1
    REG_EXPAND_SZ = 2
    REG_BINARY = 3
    REG_DWORD = 4

    def __init__(self, initial_hkcu: dict[str, dict[str, tuple[Any, int]]]) -> None:
        self.hkcu: dict[str, dict[str, tuple[Any, int]]] = {
            self._norm_subkey(k): dict(v) for k, v in initial_hkcu.items()
        }
        self.hklm_touched = False
        self.machine_guid = "11111111-2222-3333-4444-555555555555"

    @staticmethod
    def QueryValueEx(handle: _RegHandle, name: str) -> tuple[Any, int]:
        return handle.store[name]

    @staticmethod
    def _norm_subkey(subkey: str) -> str:
        return subkey.strip("\\/").replace("/", "\\").lower()

    def _assert_hkcu(self, hive: int) -> None:
        if hive != self.HKEY_CURRENT_USER:
            self.hklm_touched = True
            raise PermissionError(f"Access outside HKCU is prohibited (got hive {hive:#x}).")

    def OpenKey(
        self,
        hive: int,
        subkey: str,
        reserved: int = 0,
        access: int = KEY_READ,
    ) -> nullcontext[_RegHandle]:
        if (
            hive == self.HKEY_LOCAL_MACHINE
            and self._norm_subkey(subkey) == r"software\microsoft\cryptography"
            and not access & self.KEY_SET_VALUE
        ):
            # Read-only device identity lookup is the single permitted HKLM access.
            return nullcontext(_RegHandle({"MachineGuid": (self.machine_guid, self.REG_SZ)}, writable=False))
        self._assert_hkcu(hive)
        norm = self._norm_subkey(subkey)
        if norm not in self.hkcu:
            raise FileNotFoundError(subkey)
        return nullcontext(_RegHandle(self.hkcu[norm], writable=bool(access & self.KEY_SET_VALUE)))

    def CreateKeyEx(
        self,
        hive: int,
        subkey: str,
        reserved: int = 0,
        access: int = KEY_READ,
    ) -> nullcontext[_RegHandle]:
        self._assert_hkcu(hive)
        norm = self._norm_subkey(subkey)
        if norm not in self.hkcu:
            self.hkcu[norm] = {}
        return nullcontext(_RegHandle(self.hkcu[norm], writable=bool(access & self.KEY_SET_VALUE)))

    @staticmethod
    def EnumValue(handle: _RegHandle, index: int) -> tuple[str, Any, int]:
        keys = list(handle.store.keys())
        if index < 0 or index >= len(keys):
            raise OSError("No more data is available.")
        name = keys[index]
        val, rtype = handle.store[name]
        return name, val, rtype

    @staticmethod
    def SetValueEx(handle: _RegHandle, name: str, reserved: int, reg_type: int, value: Any) -> None:
        if not handle.writable:
            raise PermissionError("Registry key opened read-only.")
        existing_match = next((k for k in handle.store if k.lower() == name.lower()), None)
        if existing_match is not None and existing_match != name:
            del handle.store[existing_match]
        stored_val = bytes(value) if isinstance(value, (bytes, bytearray)) else value
        handle.store[name] = (stored_val, int(reg_type))

    @staticmethod
    def DeleteValue(handle: _RegHandle, name: str) -> None:
        if not handle.writable:
            raise PermissionError("Registry key opened read-only.")
        existing_match = next((k for k in handle.store if k.lower() == name.lower()), None)
        if existing_match is None:
            raise FileNotFoundError(name)
        del handle.store[existing_match]


class _RegHandle:
    def __init__(self, store: dict[str, tuple[Any, int]], *, writable: bool) -> None:
        self.store = store
        self.writable = writable


class _LiveStartupSimTransport:
    """Executes real startup.py remote Python scripts against an in-memory HKCU + real %APPDATA%."""

    def __init__(self, winreg_sim: _InMemoryHkcuWinreg, appdata_dir: Path) -> None:
        self.mode_name = "local_handheld"
        self.target_label = "Simulated Handheld"
        self.winreg_sim = winreg_sim
        self.appdata_dir = appdata_dir
        self.python_calls: list[str] = []

    def probe(self) -> dict[str, Any]:
        return {"ok": True}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        raise AssertionError("startup.py must not invoke PowerShell.")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.python_calls.append(script)
        fake_mod = types.ModuleType("winreg")
        for attr in (
            "HKEY_CURRENT_USER",
            "HKEY_LOCAL_MACHINE",
            "KEY_READ",
            "KEY_SET_VALUE",
            "REG_SZ",
            "REG_EXPAND_SZ",
            "REG_BINARY",
            "REG_DWORD",
            "OpenKey",
            "CreateKeyEx",
            "EnumValue",
            "QueryValueEx",
            "SetValueEx",
            "DeleteValue",
        ):
            setattr(fake_mod, attr, getattr(self.winreg_sim, attr))

        prev_winreg = sys.modules.get("winreg")
        prev_appdata = os.environ.get("APPDATA")
        buf = io.StringIO()
        try:
            sys.modules["winreg"] = fake_mod
            os.environ["APPDATA"] = str(self.appdata_dir)
            ns: dict[str, Any] = {"__name__": "__main__"}
            with redirect_stdout(buf):
                exec(compile(script, "<startup_remote>", "exec"), ns)  # noqa: S102
            return CommandResult(0, buf.getvalue(), "")
        except Exception as exc:  # noqa: BLE001
            return CommandResult(1, buf.getvalue(), str(exc))
        finally:
            if prev_winreg is None:
                sys.modules.pop("winreg", None)
            else:
                sys.modules["winreg"] = prev_winreg
            if prev_appdata is None:
                os.environ.pop("APPDATA", None)
            else:
                os.environ["APPDATA"] = prev_appdata


class _SimulatedRescuePsTransport:
    """Interprets rescue.py PowerShell payloads against a mutable live process table."""

    def __init__(self, processes: list[dict[str, Any]]) -> None:
        self.mode_name = "remote_ssh"
        self.target_label = "Simulated Handheld"
        self.processes: dict[int, dict[str, Any]] = {int(p["pid"]): dict(p) for p in processes}
        self.ps_calls: list[str] = []
        # Optional hook triggered during CloseMainWindow wait to simulate PID exit + immediate reuse.
        self.on_graceful_wait_hook: Any = None

    def probe(self) -> dict[str, Any]:
        return {"ok": True}

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        raise AssertionError("rescue.py uses run_powershell.")

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.ps_calls.append(script)
        if "Get-Process" in script and "$items.Add(" in script:
            return CommandResult(0, json.dumps(list(self.processes.values())), "")

        pid_match = re.search(r"\$targetPid\s*=\s*(-?\d+)", script)
        hex_matches = re.findall(r"ConvertFrom-HexUtf8\s+'([0-9a-fA-F]*)'", script)
        force_match = re.search(r"\$forceClose\s*=\s*\$(true|false)", script)
        if not pid_match or len(hex_matches) < 3 or not force_match:
            return CommandResult(1, "", "Unrecognized PowerShell rescue script structure.")

        target_pid = int(pid_match.group(1))
        expected_stem = bytes.fromhex(hex_matches[0]).decode("utf-8")
        blocked_exact = set(json.loads(bytes.fromhex(hex_matches[1]).decode("utf-8")))
        blocked_prefixes = tuple(json.loads(bytes.fromhex(hex_matches[2]).decode("utf-8")))
        force_close = force_match.group(1) == "true"

        if target_pid <= 4:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "protected_pid",
                        "error": f"System PID {target_pid} cannot be targeted.",
                    }
                ),
                "",
            )

        proc = self.processes.get(target_pid)
        if proc is None:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": True,
                        "closed": True,
                        "already_exited": True,
                        "forced": False,
                        "graceful_attempted": False,
                        "method": "already_exited",
                        "pid": target_pid,
                        "process_name": expected_stem,
                    }
                ),
                "",
            )

        sess_id = int(proc.get("session_id", 0))
        actual_name = str(proc.get("process_name") or "")
        actual_stem = actual_name.strip().lower().removesuffix(".exe")
        exe_path = str(proc.get("exe_path") or "")

        if sess_id <= 0:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "session_zero",
                        "error": f"Refusing to terminate Session 0 process {actual_name}.",
                        "actual_process_name": actual_name,
                        "session_id": sess_id,
                    }
                ),
                "",
            )

        if actual_stem != expected_stem:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "pid_reuse_mismatch",
                        "error": f"PID {target_pid} belongs to {actual_name!r}, not {expected_stem!r}.",
                        "actual_process_name": actual_name,
                        "session_id": sess_id,
                    }
                ),
                "",
            )

        if actual_stem in blocked_exact or any(actual_stem.startswith(p) for p in blocked_prefixes):
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "protected_process",
                        "error": f"Process {actual_name!r} is protected.",
                        "actual_process_name": actual_name,
                        "session_id": sess_id,
                    }
                ),
                "",
            )

        if not exe_path:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "unverifiable_path",
                        "error": f"Path for {actual_name!r} could not be verified.",
                        "actual_process_name": actual_name,
                        "session_id": sess_id,
                    }
                ),
                "",
            )

        norm_path = exe_path.strip().replace("/", "\\").lower()
        if re.match(
            r"^[a-z]:\\(?:windows|programdata\\ssh|program files\\asus|program files \(x86\)\\asus)(?:\\|$)",
            norm_path,
        ) or re.search(r"(?:window|winnt|progra)[a-z0-9_$-]*~\d+", norm_path):
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "protected_path",
                        "error": f"Protected binary path {exe_path!r} cannot be terminated.",
                        "actual_process_name": actual_name,
                        "exe_path": exe_path,
                        "session_id": sess_id,
                    }
                ),
                "",
            )

        graceful_tried = False
        if not force_close:
            graceful_tried = True
            if callable(self.on_graceful_wait_hook):
                self.on_graceful_wait_hook(self.processes, target_pid)
            elif bool(proc.get("accepts_wm_close", False)):
                del self.processes[target_pid]
                return CommandResult(
                    0,
                    json.dumps(
                        {
                            "ok": True,
                            "closed": True,
                            "already_exited": False,
                            "forced": False,
                            "graceful_attempted": True,
                            "method": "graceful",
                            "pid": target_pid,
                            "process_name": actual_name,
                            "exe_path": exe_path,
                            "session_id": sess_id,
                        }
                    ),
                    "",
                )

        recheck = self.processes.get(target_pid)
        if recheck is None:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": True,
                        "closed": True,
                        "already_exited": False,
                        "forced": False,
                        "graceful_attempted": graceful_tried,
                        "method": "graceful",
                        "pid": target_pid,
                        "process_name": actual_name,
                        "exe_path": exe_path,
                        "session_id": sess_id,
                    }
                ),
                "",
            )

        recheck_name = str(recheck.get("process_name") or "")
        recheck_stem = recheck_name.strip().lower().removesuffix(".exe")
        if recheck_stem != expected_stem or int(recheck.get("session_id", 0)) <= 0:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "pid_reuse_mismatch",
                        "error": f"PID {target_pid} changed to {recheck_name!r} during close wait.",
                        "actual_process_name": recheck_name,
                        "session_id": int(recheck.get("session_id", 0)),
                    }
                ),
                "",
            )

        if graceful_tried:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": False,
                        "closed": False,
                        "still_running": True,
                        "error_code": "still_running",
                        "error": f"{actual_name} is still running.",
                        "forced": False,
                        "graceful_attempted": True,
                        "method": "graceful",
                        "pid": target_pid,
                        "process_name": actual_name,
                    }
                ),
                "",
            )

        del self.processes[target_pid]
        return CommandResult(
            0,
            json.dumps(
                {
                    "ok": True,
                    "closed": True,
                    "already_exited": False,
                    "forced": True,
                    "graceful_attempted": graceful_tried,
                    "method": "forced",
                    "pid": target_pid,
                    "process_name": actual_name,
                    "exe_path": exe_path,
                    "session_id": sess_id,
                }
            ),
            "",
        )


class TestWaveC1BatteryDiagnostics(unittest.TestCase):
    def test_rog_ally_battery_xml_namespace_and_zero_cycle_count(self) -> None:
        parsed = battery.parse_battery_report_xml(REAL_ALLY_BATTERY_XML)
        self.assertEqual(parsed["battery_id"], "ASUS Battery")
        self.assertEqual(parsed["chemistry"], "LIon")
        self.assertEqual(parsed["design_capacity_mwh"], 80000)
        self.assertEqual(parsed["full_charge_capacity_mwh"], 69920)
        self.assertEqual(parsed["health_pct"], 87.4)
        self.assertEqual(parsed["wear_pct"], 12.6)
        self.assertIsNone(parsed["cycle_count"])

        with_cycles_xml = REAL_ALLY_BATTERY_XML.replace(
            "<CycleCount>0</CycleCount>",
            "<CycleCount>84</CycleCount>",
        )
        parsed_cycles = battery.parse_battery_report_xml(with_cycles_xml)
        self.assertEqual(parsed_cycles["cycle_count"], 84)

        empty_cycles_xml = REAL_ALLY_BATTERY_XML.replace(
            "<CycleCount>0</CycleCount>",
            "<CycleCount></CycleCount>",
        )
        self.assertIsNone(battery.parse_battery_report_xml(empty_cycles_xml)["cycle_count"])

        with self.assertRaises(ValueError):
            battery.parse_battery_report_xml(
                '<!DOCTYPE foo [<!ENTITY xxe "secret">]><BatteryReport/>'
            )

    def test_batched_diagnostics_update_orchestrator_and_battery_care_80(self) -> None:
        payload = {
            "battery_report_xml": REAL_ALLY_BATTERY_XML,
            "battery_report_error": "",
            "win32_battery": {"estimated_charge_remaining": 80, "battery_status": 2},
            "system_power": {"battery_percent": 80, "on_ac": True},
            "lastwake_raw": REAL_ALLY_LASTWAKE_OUTPUT,
            "waketimers_raw": REAL_ALLY_WAKETIMERS_OUTPUT,
            "requests_raw": REAL_ALLY_REQUESTS_OUTPUT,
            "rtcwake_qh_raw": _build_rtcwake_qh_output(ac_idx=1, dc_idx=2),
            "power_button": {
                "scheme_count": 4,
                "all_schemes_hibernate": True,
                "dc_index": 2,
                "ac_index": 2,
            },
        }
        transport = _MockTransport(python_result=CommandResult(0, json.dumps(payload), ""))
        diag = battery.get_battery_and_sleep_diagnostics(transport)

        self.assertEqual(len(transport.python_calls), 1)
        self.assertEqual(len(transport.ps_calls), 0)
        self.assertTrue(diag["ok"])
        self.assertEqual(diag["health_pct"], 87.4)
        self.assertIsNone(diag["cycle_count"])
        self.assertEqual(diag["estimated_charge_remaining"], 80)
        self.assertTrue(diag["on_ac"])
        self.assertTrue(diag["battery_care_80_likely"])
        self.assertIn("80%", diag["calibration_note"])
        self.assertIn("100%", diag["calibration_note"])

        self.assertEqual(diag["rtcwake_ac_index"], 1)
        self.assertEqual(diag["rtcwake_dc_index"], 2)
        self.assertEqual(diag["rtcwake_dc_mode"], "important_only")
        self.assertTrue(diag["has_windows_update_wake_timer"])
        self.assertEqual(len(diag["wake_timers"]), 1)
        self.assertEqual(diag["wake_timers"][0]["owner_type"], "SERVICE")
        self.assertIn("UpdateOrchestrator", diag["wake_timers"][0]["reason"])

        self.assertEqual(diag["bag_safety_status"], "attention")
        self.assertIn("Windows Update plans to wake it", diag["bag_safety_explanation"])
        self.assertIn("Stop it waking in a bag", diag["bag_safety_explanation"])

        self.assertEqual(diag["last_wake"]["wake_history_count"], 1)
        self.assertEqual(diag["last_wake"]["source_type"], "Wake Timer")
        self.assertTrue(diag["power_requests"]["has_active_requests"])
        self.assertEqual(len(diag["power_requests"]["categories"]["system"]), 2)

    def test_bag_safety_protected_when_hibernate_and_dc_wake_disabled(self) -> None:
        payload = {
            "battery_report_xml": REAL_ALLY_BATTERY_XML,
            "battery_report_error": "",
            "win32_battery": {"estimated_charge_remaining": 64, "battery_status": 1},
            "system_power": {"battery_percent": 64, "on_ac": False},
            "lastwake_raw": "Wake History Count - 0\n",
            "waketimers_raw": "There are no active wake timers in the system.\n",
            "requests_raw": "DISPLAY:\nNone.\nSYSTEM:\nNone.\n",
            "rtcwake_qh_raw": _build_rtcwake_qh_output(ac_idx=2, dc_idx=0),
            "all_schemes_rtcwake_disabled": True,
            "hibernate_available": True,
            "power_button": {
                "scheme_count": 4,
                "all_schemes_hibernate": True,
                "dc_index": 2,
                "ac_index": 2,
            },
        }
        transport = _MockTransport(python_result=CommandResult(0, json.dumps(payload), ""))
        diag = battery.get_battery_and_sleep_diagnostics(transport)
        self.assertEqual(diag["bag_safety_status"], "protected")
        self.assertFalse(diag["battery_care_80_likely"])
        self.assertEqual(diag["calibration_note"], "")
        self.assertFalse(diag["on_ac"])

        # Power button set to Sleep (index 1) must still report "attention" even if DC wake timers == 0.
        payload["power_button"]["all_schemes_hibernate"] = False
        payload["power_button"]["dc_index"] = 1
        transport_sleep = _MockTransport(python_result=CommandResult(0, json.dumps(payload), ""))
        diag_sleep = battery.get_battery_and_sleep_diagnostics(transport_sleep)
        self.assertEqual(diag_sleep["bag_safety_status"], "attention")
        self.assertIn("Power button turns it fully off", diag_sleep["bag_safety_explanation"])

    def test_remote_battery_script_cleans_up_temp_xml_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            work_tmp = Path(tmp) / "work_tmp"
            bin_dir.mkdir()
            work_tmp.mkdir()

            fake_powercfg_py = bin_dir / ("_powercfg_shim.py" if os.name == "nt" else "powercfg")
            fake_powercfg_py.write_text(
                f"#!{sys.executable}\n"
                "import pathlib, sys\n"
                "if len(sys.argv) > 1 and sys.argv[1] == '/batteryreport':\n"
                "    out_p = pathlib.Path(sys.argv[4])\n"
                "    out_p.write_text(\n"
                "        '<BatteryReport xmlns=\"http://schemas.microsoft.com/battery/2012\">'\n"
                "        '<Batteries><Battery><Id>ASUS Battery</Id><Chemistry>LIon</Chemistry>'\n"
                "        '<DesignCapacity>80000</DesignCapacity><FullChargeCapacity>72000</FullChargeCapacity>'\n"
                "        '<CycleCount>0</CycleCount></Battery></Batteries></BatteryReport>',\n"
                "        encoding='utf-8',\n"
                "    )\n"
                "    sys.exit(0)\n"
                "print('Current AC Power Setting Index: 0x00000002')\n"
                "print('Current DC Power Setting Index: 0x00000000')\n",
                encoding="utf-8",
            )
            fake_ps_py = bin_dir / ("_powershell_shim.py" if os.name == "nt" else "powershell")
            fake_ps_py.write_text(
                f"#!{sys.executable}\n"
                "print('{\"EstimatedChargeRemaining\":79,\"BatteryStatus\":2}')\n",
                encoding="utf-8",
            )
            if os.name == "nt":
                (bin_dir / "powercfg.cmd").write_text(
                    f'@"{sys.executable}" "{fake_powercfg_py}" %*\r\n',
                    encoding="utf-8",
                )
                (bin_dir / "powershell.cmd").write_text(
                    f'@"{sys.executable}" "{fake_ps_py}" %*\r\n',
                    encoding="utf-8",
                )
            else:
                fake_powercfg_py.chmod(0o755)
                fake_ps_py.chmod(0o755)

            env = dict(os.environ)
            env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
            env["TMPDIR"] = str(work_tmp)
            env["TEMP"] = str(work_tmp)
            env["TMP"] = str(work_tmp)
            env["PYTHONDONTWRITEBYTECODE"] = "1"

            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-u", "-"],
                input=battery._BATTERY_AND_SLEEP_REMOTE_PY,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=90,
                check=True,
            )
            parsed = json.loads(proc.stdout)
            self.assertIn("ASUS Battery", parsed["battery_report_xml"])
            leftover_xml = list(work_tmp.glob("ally_battery_*.xml"))
            self.assertEqual(leftover_xml, [])

    def test_bag_safe_wake_preset_spec_structure(self) -> None:
        spec = battery.get_bag_safe_wake_preset_spec()
        self.assertEqual(spec["preset_id"], "bag_safe_wake_guard")
        self.assertEqual(spec["sub_sleep_guid"], "238c9fa8-0aad-41ed-83f4-97be242c8f20")
        self.assertEqual(spec["rtcwake_guid"], "bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d")
        self.assertEqual(spec["apply_dc_index"], 0)
        self.assertEqual(spec["restore_default_dc_index"], 2)
        self.assertEqual(spec["restore_default_ac_index"], 2)
        self.assertFalse(spec["preset_definition"]["requires_admin"])
        self.assertIn("/setdcvalueindex", spec["apply_powershell_script"])
        # The guard never writes the plugged-in index, so its restore must not touch it either.
        self.assertIn("'dc' 0", spec["restore_powershell_snippet"])
        self.assertNotIn("'ac'", spec["restore_powershell_snippet"])
        self.assertIn("bag_safe_wake_guard", presets.PRESET_DEFINITIONS)
        self.assertNotIn("wifi_no_power_save", presets.PRESET_DEFINITIONS)
        self.assertIn("schemes_rtcwake", presets.build_preset_powershell_script("bag_safe_wake_guard"))
        self.assertIn("schemes_rtcwake", presets.build_preset_powershell_script("restore_windows_defaults"))


class TestWaveC1UserStartupDiet(unittest.TestCase):
    def _build_rog_ally_hkcu(self) -> _InMemoryHkcuWinreg:
        orig_epic_disabled = bytes.fromhex("030000008051019d6454db01")
        orig_steam_enabled = bytes.fromhex("020000000000000000000000")
        return _InMemoryHkcuWinreg(
            {
                startup.HKCU_RUN_SUBKEY: {
                    "OneDrive": (
                        r'"C:\Users\Player\AppData\Local\Microsoft\OneDrive\OneDrive.exe" /background',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "Discord": (
                        r'"C:\Users\Player\AppData\Local\Discord\Update.exe" --processStart Discord.exe',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "EpicGamesLauncher": (
                        r'"C:\Program Files (x86)\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe" -silent',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "Steam": (
                        r'"C:\Program Files (x86)\Steam\steam.exe" -silent',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "EADM": (
                        r'"C:\Program Files\Electronic Arts\EA Desktop\EA Desktop\EALauncher.exe" -silent',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "Battle.net": (
                        r'"C:\Program Files (x86)\Battle.net\Battle.net.exe" --exec="launch"',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "MicrosoftEdgeAutoLaunch_9F12C3A4": (
                        r'"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" --no-startup-window',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "ArmouryCrateSessionHelper": (
                        r'"C:\Program Files\ASUS\ArmouryCrate\ArmouryCrate.exe" -silent',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "DisguisedOemEntry": (
                        r'"C:\Program Files\ASUS\ASUSOptimization\AsusHelper.exe"',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                    "OEMHelper": (
                        r"C:\Program Files\ASUS\ArmouryCrate\ArmouryCrate.exe -silent",
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                },
                startup.HKCU_STARTUP_APPROVED_RUN_SUBKEY: {
                    "EpicGamesLauncher": (orig_epic_disabled, _InMemoryHkcuWinreg.REG_BINARY),
                    "Steam": (orig_steam_enabled, _InMemoryHkcuWinreg.REG_BINARY),
                },
            }
        )

    def test_startup_approved_12_byte_encode_and_decode(self) -> None:
        enabled_b = startup.encode_startup_approved_bytes(True)
        self.assertEqual(len(enabled_b), 12)
        self.assertEqual(enabled_b.hex(), "020000000000000000000000")
        dec_en = startup.decode_startup_approved_bytes(enabled_b)
        self.assertTrue(dec_en["enabled"])
        self.assertTrue(dec_en["present"])
        self.assertIsNone(dec_en["disabled_at"])

        # Flag 0x06 and absent values are treated as enabled by Windows Explorer.
        self.assertTrue(startup.decode_startup_approved_bytes(b"\x06" + b"\x00" * 11)["enabled"])
        self.assertTrue(startup.decode_startup_approved_bytes(None)["enabled"])

        ref_dt = datetime(2026, 12, 22, 9, 15, 30, tzinfo=timezone.utc).astimezone()
        disabled_b = startup.encode_startup_approved_bytes(False, timestamp=ref_dt)
        self.assertEqual(len(disabled_b), 12)
        self.assertEqual(disabled_b[:4], b"\x03\x00\x00\x00")
        dec_dis = startup.decode_startup_approved_bytes(disabled_b)
        self.assertFalse(dec_dis["enabled"])
        self.assertEqual(dec_dis["disabled_at"], ref_dt.isoformat(timespec="seconds"))

        # Odd byte 0x01 is also disabled.
        self.assertFalse(startup.decode_startup_approved_bytes(b"\x01" + disabled_b[1:])["enabled"])

    def test_list_toggle_backup_idempotency_and_byte_exact_restore(self) -> None:
        reg = self._build_rog_ally_hkcu()
        orig_epic_hex = "030000008051019d6454db01"
        orig_steam_hex = "020000000000000000000000"

        with tempfile.TemporaryDirectory() as tmp:
            appdata = Path(tmp) / "AppDataRoaming"
            local_mirror = Path(tmp) / "LocalMirror"
            transport = _LiveStartupSimTransport(reg, appdata)

            listed = startup.list_user_startup_apps(transport)
            self.assertTrue(listed["ok"])
            self.assertFalse(listed["has_backup"])
            by_name = {item["name"]: item for item in listed["apps"]}

            self.assertTrue(by_name["Steam"]["enabled"])
            self.assertFalse(by_name["Steam"]["recommended_trim"])
            self.assertEqual(by_name["Steam"]["note"], "Keep enabled if you launch into Steam")

            self.assertFalse(by_name["EpicGamesLauncher"]["enabled"])
            self.assertTrue(by_name["EpicGamesLauncher"]["recommended_trim"])

            for trim_target in (
                "OneDrive",
                "Discord",
                "EADM",
                "Battle.net",
                "MicrosoftEdgeAutoLaunch_9F12C3A4",
            ):
                self.assertTrue(by_name[trim_target]["enabled"])
                self.assertTrue(by_name[trim_target]["recommended_trim"])
                self.assertFalse(by_name[trim_target]["protected"])

            self.assertTrue(by_name["ArmouryCrateSessionHelper"]["protected"])
            self.assertTrue(by_name["DisguisedOemEntry"]["protected"])

            # First edit captures baseline backup atomically on handheld + local mirror.
            t1 = startup.set_user_startup_app_enabled(
                transport,
                name="Discord",
                enabled=False,
                backup_dir=local_mirror,
            )
            self.assertTrue(t1["ok"])
            self.assertTrue(t1["backup_created"])
            remote_bak = Path(t1["backup_path"])
            mirror_bak = Path(t1["local_backup_path"])
            self.assertTrue(remote_bak.is_file())
            self.assertTrue(mirror_bak.is_file())
            self.assertEqual(remote_bak.read_bytes(), mirror_bak.read_bytes())
            first_discord = json.loads(remote_bak.read_text(encoding="utf-8"))["entries"]["Discord"]
            self.assertFalse(first_discord["original_present"])

            # HKCU\...\Run entry for Discord must NEVER be deleted.
            run_norm = reg._norm_subkey(startup.HKCU_RUN_SUBKEY)
            self.assertIn("Discord", reg.hkcu[run_norm])

            # Subsequent edits must NEVER overwrite an entry's recorded original.
            t2 = startup.set_user_startup_app_enabled(
                transport,
                name="EpicGamesLauncher",
                enabled=True,
                backup_dir=local_mirror,
            )
            self.assertTrue(t2["ok"])
            self.assertFalse(t2["backup_created"])

            t3 = startup.set_user_startup_app_enabled(
                transport,
                name="Battle.net",
                enabled=False,
                backup_dir=local_mirror,
            )
            self.assertTrue(t3["ok"])
            self.assertFalse(t3["backup_created"])

            self.assertEqual(remote_bak.read_bytes(), mirror_bak.read_bytes())
            entries = json.loads(remote_bak.read_text(encoding="utf-8"))["entries"]
            self.assertEqual(entries["Discord"], first_discord)
            self.assertEqual(entries["EpicGamesLauncher"]["original_hex"], orig_epic_hex)

            # Restore defaults must bring back Epic's exact original 12 bytes and delete added keys.
            restored = startup.restore_user_startup_defaults(transport, backup_dir=local_mirror)
            self.assertTrue(restored["ok"])
            self.assertEqual(sorted(restored["deleted_values"]), ["Battle.net", "Discord"])

            approved_norm = reg._norm_subkey(startup.HKCU_STARTUP_APPROVED_RUN_SUBKEY)
            final_approved = reg.hkcu[approved_norm]
            self.assertEqual(set(final_approved.keys()), {"EpicGamesLauncher", "Steam"})
            self.assertEqual(final_approved["EpicGamesLauncher"][0].hex(), orig_epic_hex)
            self.assertEqual(final_approved["Steam"][0].hex(), orig_steam_hex)
            self.assertFalse(remote_bak.exists())
            self.assertFalse(mirror_bak.exists())

            # Even if remote backup is deleted, local mirror fallback restores byte-for-byte.
            startup.set_user_startup_app_enabled(
                transport, name="OneDrive", enabled=False, backup_dir=local_mirror
            )
            remote_bak.unlink()
            restored_from_mirror = startup.restore_user_startup_defaults(
                transport,
                backup_dir=local_mirror,
            )
            self.assertTrue(restored_from_mirror["ok"])
            self.assertEqual(restored_from_mirror["backup_source"], "local_mirror")
            self.assertNotIn("OneDrive", reg.hkcu[approved_norm])
            self.assertFalse(reg.hklm_touched)

    def test_protected_and_missing_startup_entries_hard_blocked(self) -> None:
        reg = self._build_rog_ally_hkcu()
        with tempfile.TemporaryDirectory() as tmp:
            transport = _LiveStartupSimTransport(reg, Path(tmp))

            for blocked_name in (
                "ArmouryCrateSessionHelper",
                "ASUSOptimization",
                "LegionSpaceTray",
                "MSICenterM",
                "WindowsDefenderTray",
                "SecurityHealthSystray",
                "TailscaleIPN",
                "AllyCompanionTray",
                "ally-companion-agent",
            ):
                with self.assertRaises(SafetyViolationError):
                    startup.set_user_startup_app_enabled(
                        transport,
                        name=blocked_name,
                        enabled=False,
                    )
            self.assertEqual(len(transport.python_calls), 0)

            # Disguised registry value name whose command points to an ASUS binary must also raise.
            with self.assertRaises(SafetyViolationError):
                startup.set_user_startup_app_enabled(
                    transport,
                    name="DisguisedOemEntry",
                    enabled=False,
                )

            # Unquoted spaced C:\Program Files\... OEM command under a generic value name must also be protected.
            self.assertTrue(
                startup.is_protected_startup_entry(
                    "OEMHelper",
                    r"C:\Program Files\ASUS\ArmouryCrate\ArmouryCrate.exe -silent",
                )
            )
            self.assertTrue(
                startup.is_protected_startup_entry(
                    "GenericSecurityTray",
                    r"C:\Program Files\Windows Defender\SecurityHealthSystray.EXE /quiet",
                )
            )
            self.assertFalse(
                startup.is_protected_startup_entry(
                    "CustomIndieHelper",
                    r"C:\Program Files\IndieLauncher\IndieClient.exe --minimized",
                )
            )
            listed_prot = startup.list_user_startup_apps(transport)
            oem_helper_row = next(a for a in listed_prot["apps"] if a["name"] == "OEMHelper")
            self.assertTrue(oem_helper_row["protected"])
            with self.assertRaises(SafetyViolationError):
                startup.set_user_startup_app_enabled(
                    transport,
                    name="OEMHelper",
                    enabled=False,
                )

            # Non-existent Run key must be rejected without writing orphan StartupApproved keys.
            with self.assertRaises(SafetyViolationError):
                startup.set_user_startup_app_enabled(
                    transport,
                    name="NonExistentLauncher",
                    enabled=False,
                )


class TestWaveC1HungGameRescue(unittest.TestCase):
    def _sample_ally_processes(self) -> list[dict[str, Any]]:
        return [
            {
                "pid": 4,
                "process_name": "System",
                "session_id": 0,
                "window_title": "",
                "responding": True,
                "exe_path": "",
                "memory_mb": 0.2,
            },
            {
                "pid": 980,
                "process_name": "sshd",
                "session_id": 0,
                "window_title": "",
                "responding": True,
                "exe_path": r"C:\ProgramData\ssh\sshd.exe",
                "memory_mb": 5.4,
            },
            {
                "pid": 2140,
                "process_name": "sshd",
                "session_id": 1,
                "window_title": "OpenSSH",
                "responding": False,
                "exe_path": r"C:\ProgramData\ssh\sshd.exe",
                "memory_mb": 6.0,
            },
            {
                "pid": 3400,
                "process_name": "explorer",
                "session_id": 1,
                "window_title": "File Explorer",
                "responding": False,
                "exe_path": r"C:\Windows\explorer.exe",
                "memory_mb": 145.0,
            },
            {
                "pid": 3812,
                "process_name": "ArmouryCrate.UserSessionHelper",
                "session_id": 1,
                "window_title": "Armoury Crate SE",
                "responding": False,
                "exe_path": r"C:\Program Files\ASUS\ArmouryCrate\ArmouryCrate.UserSessionHelper.exe",
                "memory_mb": 210.0,
            },
            {
                "pid": 4120,
                "process_name": "XboxPcApp",
                "session_id": 1,
                "window_title": "Xbox",
                "responding": False,
                "exe_path": r"C:\Program Files\WindowsApps\Microsoft.GamingApp\XboxPcApp.exe",
                "memory_mb": 320.0,
            },
            {
                "pid": 4500,
                "process_name": "FakeGameInWindows",
                "session_id": 1,
                "window_title": "Trap Window",
                "responding": False,
                "exe_path": r"C:\Windows\Temp\XboxGames\FakeGameInWindows.exe",
                "memory_mb": 50.0,
            },
            {
                "pid": 4600,
                "process_name": "ShortNameTrick",
                "session_id": 1,
                "window_title": "ShortName",
                "responding": False,
                "exe_path": r"C:\WINDOW~1\System32\notepad.exe",
                "memory_mb": 20.0,
            },
            {
                "pid": 4700,
                "process_name": "QuietBackgroundHelper",
                "session_id": 1,
                "window_title": "",
                "responding": True,
                "exe_path": r"C:\Users\Player\AppData\Local\Programs\SomeTool\QuietBackgroundHelper.exe",
                "memory_mb": 18.0,
            },
            {
                "pid": 4800,
                "process_name": "UnverifiedElevatedApp",
                "session_id": 1,
                "window_title": "Admin Dialog",
                "responding": False,
                "exe_path": "",
                "memory_mb": 30.0,
            },
            {
                "pid": 6120,
                "process_name": "EpicGamesLauncher",
                "session_id": 1,
                "window_title": "",
                "responding": True,
                "exe_path": r"C:\Program Files (x86)\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe",
                "memory_mb": 410.5,
            },
            {
                "pid": 7840,
                "process_name": "Stardew Valley",
                "session_id": 1,
                "window_title": "Stardew Valley",
                "responding": True,
                "exe_path": r"D:\SteamLibrary\steamapps\common\Stardew Valley\Stardew Valley.exe",
                "memory_mb": 890.2,
                "accepts_wm_close": True,
            },
            {
                "pid": 9420,
                "process_name": "Cyberpunk2077",
                "session_id": 1,
                "window_title": "Cyberpunk 2077",
                "responding": False,
                "exe_path": r"C:\Program Files (x86)\Steam\steamapps\common\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe",
                "memory_mb": 8420.0,
                "accepts_wm_close": False,
            },
        ]

    def test_list_closable_filters_all_protected_and_ranks_hung_first(self) -> None:
        sim = _SimulatedRescuePsTransport(self._sample_ally_processes())
        res = rescue.list_closable_games_and_launchers(sim)
        self.assertTrue(res["ok"])
        listed_pids = [p["pid"] for p in res["processes"]]
        # Only Cyberpunk2077 (hung), Stardew Valley (running game), and EpicGamesLauncher (known dir) pass.
        self.assertEqual(listed_pids, [9420, 7840, 6120])
        self.assertEqual(res["counts"]["unresponsive"], 1)
        self.assertEqual(res["counts"]["known_games_or_launchers"], 3)
        self.assertEqual(res["processes"][0]["status_label"], "Not Responding")

    def test_hard_blocks_protected_processes_before_and_during_execution(self) -> None:
        sim = _SimulatedRescuePsTransport(self._sample_ally_processes())

        preflight_blocked = [
            (0, "Idle"),
            (4, "System"),
            (-5, "Cyberpunk2077"),
            (True, "Cyberpunk2077"),  # type: ignore[list-item]
            (3400, "explorer.exe"),
            (2140, "sshd.exe"),
            (3812, "ArmouryCrate.UserSessionHelper.exe"),
            (3900, "ASUSOptimization.exe"),
            (3901, "ACPowerNotification"),
            (3902, "ROGScreenManager.exe"),
            (3903, "LegionSpace.exe"),
            (3904, "MSICenter.exe"),
            (4120, "XboxPcApp.exe"),
            (4121, "GamingServices.exe"),
            (4122, "SecurityHealthSystray.exe"),
            (4123, "MsMpEng.exe"),
            (4124, "tailscale-ipn.exe"),
            (4125, "python3.11.exe"),
            (4126, "powershell.exe"),
            (4127, "pwsh.exe"),
            (4128, "cmd.exe"),
            (4129, "ally-companion.exe"),
            (4500, r"C:\Windows\System32\notepad.exe"),
        ]
        for bad_pid, bad_name in preflight_blocked:
            with self.assertRaises(SafetyViolationError):
                rescue.close_hung_application(
                    sim,
                    pid=bad_pid,  # type: ignore[arg-type]
                    process_name=bad_name,
                    force=True,
                )
        self.assertEqual(len(sim.ps_calls), 0)

        # Runtime atomic blocks: process name looked non-protected on host, while remote path/session is protected.
        for runtime_pid in (4500, 4600, 4800):
            target_name = str(sim.processes[runtime_pid]["process_name"])
            with self.assertRaises(SafetyViolationError):
                rescue.close_hung_application(
                    sim,
                    pid=runtime_pid,
                    process_name=target_name,
                    force=True,
                )
            self.assertIn(runtime_pid, sim.processes)

        # Session 0 process with a game-like name must be rejected atomically on remote side.
        sim.processes[5555] = {
            "pid": 5555,
            "process_name": "Cyberpunk2077",
            "session_id": 0,
            "window_title": "",
            "responding": False,
            "exe_path": r"D:\Games\Cyberpunk2077.exe",
        }
        with self.assertRaises(SafetyViolationError):
            rescue.close_hung_application(sim, pid=5555, process_name="Cyberpunk2077")
        self.assertIn(5555, sim.processes)

    def test_pid_reuse_race_rejected_initially_and_mid_wait(self) -> None:
        sim = _SimulatedRescuePsTransport(self._sample_ally_processes())

        # Initial PID reuse: caller expected Balatro.exe on PID 3400, which is now explorer.exe.
        with self.assertRaises(SafetyViolationError):
            rescue.close_hung_application(sim, pid=3400, process_name="Balatro.exe")
        self.assertIn(3400, sim.processes)

        # Shell metacharacters in process_name are hex-encoded and rejected safely.
        with self.assertRaises(SafetyViolationError):
            rescue.close_hung_application(
                sim,
                pid=9420,
                process_name="Cyberpunk2077'; Stop-Process -Name explorer #",
            )
        self.assertIn(9420, sim.processes)

        # Mid-wait PID reuse: PID 9420 exits during CloseMainWindow wait and OS reuses 9420 for explorer.exe.
        def _swap_pid_during_wait(proc_table: dict[int, dict[str, Any]], pid_val: int) -> None:
            proc_table[pid_val] = {
                "pid": pid_val,
                "process_name": "explorer",
                "session_id": 1,
                "exe_path": r"C:\Windows\explorer.exe",
            }

        sim.on_graceful_wait_hook = _swap_pid_during_wait
        with self.assertRaises(SafetyViolationError):
            rescue.close_hung_application(sim, pid=9420, process_name="Cyberpunk2077.exe")
        self.assertEqual(sim.processes[9420]["process_name"], "explorer")

    def test_graceful_close_fallback_force_and_direct_force(self) -> None:
        sim = _SimulatedRescuePsTransport(self._sample_ally_processes())

        # Responsive game closes cleanly via CloseMainWindow().
        res_graceful = rescue.close_hung_application(
            sim,
            pid=7840,
            process_name="Stardew Valley.exe",
            force=False,
        )
        self.assertTrue(res_graceful["ok"])
        self.assertEqual(res_graceful["method"], "graceful")
        self.assertFalse(res_graceful["forced"])
        self.assertTrue(res_graceful["graceful_attempted"])
        self.assertNotIn(7840, sim.processes)

        # Hung game ignores CloseMainWindow(): it is reported, never killed without force=True.
        res_escalated = rescue.close_hung_application(
            sim,
            pid=9420,
            process_name="Cyberpunk2077.exe",
            force=False,
            graceful_wait_seconds=0.2,
        )
        self.assertFalse(res_escalated["ok"])
        self.assertTrue(res_escalated["still_running"])
        self.assertEqual(res_escalated["error_code"], "still_running")
        self.assertIn(9420, sim.processes)

        # Direct force=True skips CloseMainWindow().
        res_direct = rescue.close_hung_application(
            sim,
            pid=6120,
            process_name="EpicGamesLauncher",
            force=True,
        )
        self.assertTrue(res_direct["ok"])
        self.assertEqual(res_direct["method"], "forced")
        self.assertTrue(res_direct["forced"])
        self.assertFalse(res_direct["graceful_attempted"])
        self.assertNotIn(6120, sim.processes)

        # Already-exited PID returns idempotent success.
        res_gone = rescue.close_hung_application(
            sim,
            pid=6120,
            process_name="EpicGamesLauncher",
            force=False,
        )
        self.assertTrue(res_gone["ok"])
        self.assertTrue(res_gone["already_exited"])

    def test_all_game_launcher_directory_markers_and_post_flight_guard(self) -> None:
        valid_paths = [
            r"C:\Program Files (x86)\Steam\steamapps\common\Balatro\Balatro.exe",
            r"D:\XboxGames\Forza Horizon 5\Content\ForzaHorizon5.exe",
            r"C:\Program Files\Epic Games\Hades\x64\Hades.exe",
            r"C:\Program Files (x86)\GOG Galaxy\GalaxyClient.exe",
            r"D:\Emulation\roms\launch.exe",
            r"D:\Tools\RetroArch\retroarch.exe",
            r"C:\Users\Player\AppData\Local\Eden\eden.exe",
            r"C:\Users\Player\AppData\Local\Ryujinx\Ryujinx.exe",
            r"C:\Program Files\Electronic Arts\EA Desktop\EADesktop.exe",
            r"C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\upc.exe",
            r"C:\Program Files (x86)\Battle.net\Battle.net.exe",
        ]
        for exe_p in valid_paths:
            self.assertTrue(rescue.is_known_game_or_launcher_path(exe_p), exe_p)

        # Secondary host-side post-flight guard catches rogue transport output.
        rogue_transport = _MockTransport(
            ps_result=CommandResult(
                0,
                json.dumps(
                    {
                        "ok": True,
                        "closed": True,
                        "pid": 8123,
                        "process_name": "SomeLauncher",
                        "exe_path": r"C:\Windows\System32\SomeLauncher.exe",
                        "session_id": 1,
                    }
                ),
                "",
            )
        )
        with self.assertRaises(SafetyViolationError):
            rescue.close_hung_application(
                rogue_transport,
                pid=8123,
                process_name="SomeLauncher",
            )

    def test_transport_error_handling_across_modules(self) -> None:
        failing = _MockTransport(
            python_result=CommandResult(1, "", "SSH connection timed out"),
            ps_result=CommandResult(1, "", "PowerShell transport error"),
        )
        bat_res = battery.get_battery_and_sleep_diagnostics(failing)
        self.assertFalse(bat_res["ok"])
        self.assertIn("timed out", bat_res["error"])

        st_list = startup.list_user_startup_apps(failing)
        self.assertFalse(st_list["ok"])
        self.assertEqual(st_list["apps"], [])

        st_restore = startup.restore_user_startup_defaults(failing)
        self.assertFalse(st_restore["ok"])

        rs_list = rescue.list_closable_games_and_launchers(failing)
        self.assertFalse(rs_list["ok"])
        self.assertEqual(rs_list["processes"], [])

    def test_round2_spaced_oem_names_vendor_paths_and_multischeme_rtcwake(self) -> None:
        # 1. Spaced/underscored OEM control suite names & vendor directories in startup.py
        for oem_name in (
            "MSI Center M",
            "MSI_Center_M_Service",
            "Legion Space",
            "Armoury Crate SE",
            "ROGScreenManager",
            "ACPowerNotification",
        ):
            self.assertTrue(startup.is_protected_startup_entry(oem_name, ""), oem_name)

        for vendor_cmd in (
            r'"C:\Program Files\MSI\MSI Center M\MSI Center M.exe" --minimized',
            r"C:\Program Files\MSI\OneDragonCenter\MSI_Center_M_Service.exe -tray",
            r'"C:\Program Files\Lenovo\LegionSpace\Legion Space.exe" /autorun',
            r'"C:\Program Files\Lenovo\LegionSpace\lshelper.exe"',
            r'"C:\Program Files\ASUS\ROG\ROGScreenManager.exe"',
            r'"\\?\C:\Program Files\MSI\CustomDaemon\helper.exe"',
        ):
            self.assertTrue(
                startup.is_protected_startup_entry("GenericHelper", vendor_cmd),
                vendor_cmd,
            )

        self.assertFalse(
            startup.is_protected_startup_entry(
                "EpicGamesLauncher",
                r'"C:\Program Files (x86)\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe" -silent',
            )
        )

        # 2. Spaced/underscored OEM names, vendor directories, and \\?\ / UNC paths in rescue.py
        for oem_proc in (
            "MSI Center M",
            "MSI_Center_M_Service.exe",
            "Legion Space",
            "Legion_Space_Helper.exe",
            "Armoury Crate SE",
            "ROGScreenManager.exe",
        ):
            blocked, _ = rescue.is_protected_process(
                pid=4200,
                process_name=oem_proc,
                exe_path=r"C:\Games\Custom\game.exe",
                session_id=1,
            )
            self.assertTrue(blocked, oem_proc)

        for protected_path in (
            r"C:\Program Files\Lenovo\LegionSpace\daemon.exe",
            r"C:\Program Files (x86)\Lenovo\LegionSpace\tray.exe",
            r"C:\Program Files\MSI\CenterM\helper.exe",
            r"C:\Program Files (x86)\MSI\CenterM\helper.exe",
            r"\\?\C:\Program Files\MSI\CenterM\helper.exe",
            r"\??\C:\Program Files\Lenovo\LegionSpace\daemon.exe",
            r"\\nas\share\Games\Balatro.exe",
        ):
            p_blocked, _ = rescue.is_protected_process(
                pid=4200,
                process_name="CustomRunner.exe",
                exe_path=protected_path,
                session_id=1,
                require_verified_path=True,
            )
            self.assertTrue(p_blocked, protected_path)

        close_ps = rescue._build_close_process_powershell(
            pid=4200,
            expected_stem="balatro",
            force=True,
            graceful_wait_ms=500,
        )
        self.assertIn("StartsWith('\\\\?\\')", close_ps)
        self.assertIn("-notmatch '^[a-z]:\\\\'", close_ps)
        self.assertIn("lenovo\\\\legionspace", close_ps)
        self.assertIn("program files\\\\msi", close_ps)

        # 3. Multi-scheme mixed RTCWAKE DC indices (active scheme 0 vs inactive OEM scheme 2)
        status_mixed, note_mixed = battery.evaluate_bag_safety(
            power_button_hibernate=True,
            rtcwake_dc_index=0,
            wake_timers=[],
            all_schemes_rtcwake_disabled=False,
        )
        self.assertEqual(status_mixed, "attention")
        self.assertIn("if the power mode changes", note_mixed)

        mixed_probe_tx = _MockTransport(
            python_result=CommandResult(
                0,
                json.dumps(
                    {
                        "battery_report_xml": REAL_ALLY_BATTERY_XML,
                        "battery_report_error": "",
                        "win32_battery": {"estimated_charge_remaining": 85, "battery_status": 1},
                        "system_power": {"battery_percent": 85, "on_ac": False},
                        "lastwake_raw": "Wake History Count - 0",
                        "waketimers_raw": "There are no active wake timers in the system.",
                        "requests_raw": "DISPLAY:\nNone.\nSYSTEM:\nNone.",
                        "rtcwake_qh_raw": (
                            "    Current AC Power Setting Index: 0x00000002\n"
                            "    Current DC Power Setting Index: 0x00000000\n"
                        ),
                        "all_schemes_rtcwake_disabled": False,
                        "power_button": {
                            "scheme_count": 4,
                            "all_schemes_hibernate": True,
                            "all_schemes_rtcwake_disabled": False,
                            "dc_index": 2,
                            "ac_index": 2,
                        },
                    }
                ),
                "",
            )
        )
        diag_mixed = battery.get_battery_and_sleep_diagnostics(mixed_probe_tx)
        self.assertTrue(diag_mixed["ok"])
        self.assertEqual(diag_mixed["rtcwake_dc_index"], 0)
        self.assertFalse(diag_mixed["all_schemes_rtcwake_disabled"])
        self.assertEqual(diag_mixed["bag_safety_status"], "attention")

        # 4. Unexpanded REG_EXPAND_SZ vendor/system paths (%ProgramFiles%, %ProgramFiles(x86)%, %SystemRoot%, %windir%, %ProgramData%)
        expand_sz_entries = {
            "GenericAsusHelper": r'"%ProgramFiles%\ASUS\HelperSuite\trayhelper.exe" --background',
            "GenericMsiUtility": r'"%ProgramFiles(x86)%\MSI\UtilityDaemon\runner.exe" -silent',
            "GenericSysTool": r"%SystemRoot%\System32\customagent.exe /boot",
            "GenericWinDirTool": r'"%windir%\SysWOW64\customsvc.exe"',
            "GenericSshHelper": r'"%ProgramData%\ssh\customguard.exe"',
        }
        for val_name, cmd_val in expand_sz_entries.items():
            self.assertTrue(
                startup.is_protected_startup_entry(val_name, cmd_val),
                f"Expected is_protected_startup_entry=True for {val_name}: {cmd_val}",
            )

        reg_exp = _InMemoryHkcuWinreg(
            {
                startup.HKCU_RUN_SUBKEY: {
                    k: (v, _InMemoryHkcuWinreg.REG_EXPAND_SZ)
                    for k, v in expand_sz_entries.items()
                },
                startup.HKCU_STARTUP_APPROVED_RUN_SUBKEY: {},
            }
        )
        with tempfile.TemporaryDirectory() as tmp_exp:
            tx_exp = _LiveStartupSimTransport(reg_exp, Path(tmp_exp) / "AppData")
            listed_exp = startup.list_user_startup_apps(tx_exp)
            self.assertTrue(listed_exp["ok"])
            by_exp_name = {a["name"]: a for a in listed_exp["apps"]}
            for val_name in expand_sz_entries:
                self.assertTrue(by_exp_name[val_name]["protected"], val_name)
                with self.assertRaises(SafetyViolationError):
                    startup.set_user_startup_app_enabled(
                        tx_exp,
                        name=val_name,
                        enabled=False,
                    )
            approved_norm_exp = reg_exp._norm_subkey(startup.HKCU_STARTUP_APPROVED_RUN_SUBKEY)
            self.assertEqual(reg_exp.hkcu.get(approved_norm_exp, {}), {})

        # 5. DOS 8.3 short-name vendor and system paths in startup._is_protected_command_vendor_path
        for short_vendor_path in (
            r"C:\PROGRA~1\ASUS\Helper\updater.exe",
            r"C:\PROGRA~2\MSI\Daemon\helper.exe",
            r"C:\PROGRA~1\Lenovo\LEGION~1\runner.exe",
            r"C:\WINDOW~1\System32\helper.exe",
            r"C:\PROGRA~3\ssh\guard.exe",
        ):
            self.assertTrue(
                startup._is_protected_command_vendor_path(short_vendor_path),
                short_vendor_path,
            )
            self.assertTrue(
                startup.is_protected_startup_entry("Generic83Entry", f'"{short_vendor_path}" -bg'),
                short_vendor_path,
            )
        self.assertFalse(
            startup._is_protected_command_vendor_path(
                r"C:\PROGRA~2\Epic Games\Launcher\EpicGamesLauncher.exe"
            )
        )

        # 6. Dot-segment ('.' / '..') normalization before vendor/system subpath matching (host & remote)
        dot_protected_entries = {
            "DotAsusHelper": r'"C:\Games\..\Program Files\ASUS\Helper\custom.exe" --background',
            "DotWindowsHelper": r'"C:\Games\.\Sub\..\..\Windows\System32\custom_helper.exe"',
            "DotExpandMsi": r'"%ProgramFiles%\..\Program Files (x86)\MSI\Helper\runner.exe"',
            "DotShortLenovo": r'"C:\Games\..\PROGRA~1\Lenovo\LEGION~1\custom.exe"',
            "DotOnlySegment": r'"C:\Games\...\Helper\custom.exe"',
        }
        for val_name, cmd_val in dot_protected_entries.items():
            self.assertTrue(
                startup.is_protected_startup_entry(val_name, cmd_val),
                f"Expected dot-segment path to be protected for {val_name}: {cmd_val}",
            )
        self.assertFalse(
            startup.is_protected_startup_entry(
                "DotIndieLauncher",
                r'"C:\Games\.\Sub\..\IndieLauncher\launcher.exe" --silent',
            )
        )

        reg_dots = _InMemoryHkcuWinreg(
            {
                startup.HKCU_RUN_SUBKEY: {
                    **{k: (v, _InMemoryHkcuWinreg.REG_SZ) for k, v in dot_protected_entries.items()},
                    "DotIndieLauncher": (
                        r'"C:\Games\.\Sub\..\IndieLauncher\launcher.exe" --silent',
                        _InMemoryHkcuWinreg.REG_SZ,
                    ),
                },
                startup.HKCU_STARTUP_APPROVED_RUN_SUBKEY: {},
            }
        )
        with tempfile.TemporaryDirectory() as tmp_dots:
            tx_dots = _LiveStartupSimTransport(reg_dots, Path(tmp_dots) / "AppData")
            listed_dots = startup.list_user_startup_apps(tx_dots)
            self.assertTrue(listed_dots["ok"])
            by_dot_name = {a["name"]: a for a in listed_dots["apps"]}
            for val_name in dot_protected_entries:
                self.assertTrue(by_dot_name[val_name]["protected"], val_name)
                with self.assertRaises(SafetyViolationError):
                    startup.set_user_startup_app_enabled(tx_dots, name=val_name, enabled=False)
            self.assertFalse(by_dot_name["DotIndieLauncher"]["protected"])

        # Verify battery probe subprocess helper sets stdin=subprocess.DEVNULL and -NonInteractive
        self.assertIn("stdin=subprocess.DEVNULL", battery._BATTERY_AND_SLEEP_REMOTE_PY)
        self.assertIn('"-NonInteractive"', battery._BATTERY_AND_SLEEP_REMOTE_PY)


class TestWaveC1CodeHygiene(unittest.TestCase):
    def test_no_pii_banned_phrases_hklm_or_fstring_backslashes(self) -> None:
        banned_phrases = (
            "-".join(("non", "technical")),  # noqa: FLY002
            "".join(("non", "technical")),  # noqa: FLY002
            " ".join(("not", "knowledgeable", "about", "tech")),  # noqa: FLY002
            " ".join(("for", "beginners")),  # noqa: FLY002
            "".join(("lay", "people")),  # noqa: FLY002
            "".join(("lay", "person")),  # noqa: FLY002
        )

        feature_files = [
            Path(battery.__file__).resolve(),
            Path(startup.__file__).resolve(),
            Path(rescue.__file__).resolve(),
        ]
        all_py_files = [*feature_files, Path(__file__).resolve()]

        for path in all_py_files:
            text = path.read_text(encoding="utf-8")
            low = text.lower()
            for phrase in banned_phrases:
                self.assertNotIn(phrase, low, f"Disallowed phrase {phrase!r} found in {path.name}")

            # Verify valid Python AST and zero backslashes inside f-string expressions.
            ast.parse(text, filename=str(path))
            import io as _io
            import tokenize as _tok

            for tk in _tok.generate_tokens(_io.StringIO(text).readline):
                if tk.type != _tok.STRING:
                    continue
                pm = re.match(r"^([A-Za-z]+)", tk.string)
                pref = pm.group(1).lower() if pm else ""
                if "f" in pref:
                    for em in re.finditer(r"(?<!\{)\{([^{}]+)\}", tk.string):
                        self.assertNotIn(
                            "\\",
                            em.group(1),
                            f"Backslash inside f-string expression in {path.name}:{tk.start[0]}",
                        )

        for feat_path in feature_files:
            feat_text = feat_path.read_text(encoding="utf-8")
            # Read-only HKLM lookups are allowed; opening it for writing or changing values there is not.
            for hk in re.finditer(r"HKEY_LOCAL_MACHINE", feat_text):
                self.assertRegex(feat_text[: hk.start()], r"\.OpenKey\(\s*\w+\.$", feat_path.name)
                self.assertNotRegex(
                    feat_text[hk.start() : hk.start() + 250], r"KEY_(?:SET_VALUE|WRITE|ALL_ACCESS)", feat_path.name
                )
            self.assertNotRegex(feat_text, r"(?:Set|New|Remove)-Item(?:Property)?[^\n]*HKLM", feat_path.name)


if __name__ == "__main__":
    unittest.main()
