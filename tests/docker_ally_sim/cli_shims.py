#!/usr/bin/python3 -S
"""Standalone Windows 11 CLI shims: powercfg, robocopy, ludusavi, icacls, cmd, py, winget, sc, netsh, tasklist, where."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, "/usr/local/lib/ally_sim")
from sim_common import load_state, reg_get_value, update_state, win_to_sim_path


def _resolve_scheme_guid(schemes_block: dict, raw_guid: str) -> str:
    tok = (raw_guid or "").strip()
    if tok.upper() == "SCHEME_CURRENT":
        return str(schemes_block.get("active") or "")
    low = tok.lower()
    for g in schemes_block.get("schemes") or {}:
        if g.lower() == low:
            return g
    return low


def run_powercfg(args: list[str]) -> int:
    if not args:
        return 0
    sub = args[0].lower().lstrip("-/")

    if sub in ("list", "l"):
        st = load_state()
        pb = st.get("power_schemes") or {}
        active = str(pb.get("active") or "").lower()
        print("Existing Power Schemes (* Active)")
        print("-----------------------------------")
        for guid, meta in (pb.get("schemes") or {}).items():
            star = " *" if guid.lower() == active else ""
            name = meta.get("name", "Power Plan")
            print(f"Power Scheme GUID: {guid}  ({name}){star}")
        return 0

    if sub in ("getactivescheme",):
        st = load_state()
        pb = st.get("power_schemes") or {}
        active = str(pb.get("active") or "")
        meta = (pb.get("schemes") or {}).get(active, {})
        print(f"Power Scheme GUID: {active}  ({meta.get('name', 'Balanced')})")
        return 0

    if sub in ("query", "q", "qh", "queryhidden"):
        is_hidden_query = sub in ("qh", "queryhidden") or os.environ.get("ALLY_SIM_UNHIDE_PBUTTON") == "1"
        st = load_state()
        pb = st.get("power_schemes") or {}
        guid = _resolve_scheme_guid(pb, args[1] if len(args) > 1 else "SCHEME_CURRENT")
        scheme = (pb.get("schemes") or {}).get(guid)
        if not isinstance(scheme, dict):
            sys.stderr.write(f"Power scheme {guid} does not exist.\n")
            return 1
        # On Modern Standby (S0 Low Power Idle) Windows 11 handhelds (ROG Ally X),
        # PBUTTONACTION has ATTRIB_HIDE: `powercfg /query` prints only the 1-line header,
        # while `powercfg /qh` prints all 17 lines including Possible Setting Index & Current AC/DC hex lines.
        if not is_hidden_query:
            print(f"Power Scheme GUID: {guid}  ({scheme.get('name', 'Plan')})")
            return 0
        setting_arg = args[3].upper() if len(args) > 3 else ""
        if setting_arg in ("RTCWAKE", "BD3B718A-0680-4D9D-8AB2-E1D2B4AC806D"):
            ac_rtc = int(scheme.get("rtcwake_ac", 2))
            dc_rtc = int(scheme.get("rtcwake_dc", 2))
            print(f"Power Scheme GUID: {guid}  ({scheme.get('name', 'Plan')})")
            print("  Subgroup GUID: 238c9fa8-0aad-41ed-83f4-97be242c8f20  (Sleep)")
            print("    GUID Alias: SUB_SLEEP")
            print("    Power Setting GUID: bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d  (Allow wake timers)")
            print("      GUID Alias: RTCWAKE")
            for idx, fname in (
                ("000", "Disable"),
                ("001", "Enable"),
                ("002", "Important Wake Timers Only"),
            ):
                print(f"      Possible Setting Index: {idx}")
                print(f"      Possible Setting Friendly Name: {fname}")
            print(f"    Current AC Power Setting Index: 0x{ac_rtc:08x}")
            print(f"    Current DC Power Setting Index: 0x{dc_rtc:08x}")
            return 0
        ac_v = int(scheme.get("pbutton_ac", 1))
        dc_v = int(scheme.get("pbutton_dc", 1))
        print(f"Power Scheme GUID: {guid}  ({scheme.get('name', 'Plan')})")
        print("  Subgroup GUID: 4f971e89-eebd-4455-a8de-9e59040e7347  (Power buttons and lid)")
        print("    GUID Alias: SUB_BUTTONS")
        print("    Power Setting GUID: 7648efa3-dd9c-4e3e-b566-50f929386280  (Power button action)")
        print("      GUID Alias: PBUTTONACTION")
        for idx, fname in (
            ("000", "Do nothing"),
            ("001", "Sleep"),
            ("002", "Hibernate"),
            ("003", "Shut down"),
            ("004", "Turn off the display"),
        ):
            print(f"      Possible Setting Index: {idx}")
            print(f"      Possible Setting Friendly Name: {fname}")
        print(f"    Current AC Power Setting Index: 0x{ac_v:08x}")
        print(f"    Current DC Power Setting Index: 0x{dc_v:08x}")
        return 0

    if sub in ("availablesleepstates", "a"):
        st = load_state()
        ok_hb, hb_val = reg_get_value(
            st, "HKLM", ["SYSTEM", "CurrentControlSet", "Control", "Session Manager", "Power"], "HiberbootEnabled"
        )
        fast_on = (int(hb_val) == 1) if (ok_hb and hb_val is not None) else False
        print("The following sleep states are available on this system:")
        print("    Standby (S0 Low Power Idle) Network Disconnected")
        print("    Hibernate")
        if fast_on:
            print("    Fast Startup")
        print()
        print("The following sleep states are not available on this system:")
        for s_state in ("Standby (S1)", "Standby (S2)", "Standby (S3)"):
            print(f"    {s_state}")
            print("\tThe system firmware does not support this standby state.")
            print("\tThis standby state is disabled when S0 low power idle is supported.")
        print("    Hybrid Sleep")
        print("\tStandby (S3) is not available.")
        print("\tThe hypervisor does not support this standby state.")
        if not fast_on:
            print("    Fast Startup")
            print("\tThis action is disabled in the current system policy.")
        print("    Standby (S0 Low Power Idle) Network Connected")
        print("\tConnectivity in standby is not supported.")
        return 0

    if sub in ("setdcvalueindex", "setacvalueindex"):
        if len(args) < 5:
            return 1
        is_dc = sub == "setdcvalueindex"
        raw_guid = args[1]
        setting = args[3].upper()
        try:
            val = int(args[4], 0)
        except ValueError:
            return 1

        def _mut(st: dict) -> int:
            pb = st.setdefault("power_schemes", {})
            guid = _resolve_scheme_guid(pb, raw_guid)
            scheme = (pb.setdefault("schemes", {})).get(guid)
            if not isinstance(scheme, dict):
                return 1
            if setting in ("PBUTTONACTION", "7648EFA3-DD9C-4E3E-B566-50F929386280"):
                key = "pbutton_dc" if is_dc else "pbutton_ac"
                scheme[key] = val
            elif setting in ("RTCWAKE", "BD3B718A-0680-4D9D-8AB2-E1D2B4AC806D"):
                key = "rtcwake_dc" if is_dc else "rtcwake_ac"
                scheme[key] = val
            return 0

        return int(update_state(_mut))

    if sub in ("setactive", "s"):
        raw_guid = args[1] if len(args) > 1 else "SCHEME_CURRENT"

        def _mut_active(st: dict) -> int:
            pb = st.setdefault("power_schemes", {})
            guid = _resolve_scheme_guid(pb, raw_guid)
            if guid in (pb.get("schemes") or {}):
                pb["active"] = guid
                return 0
            return 1

        return int(update_state(_mut_active))

    if sub in ("batteryreport",):
        out_path = ""
        for idx, tok in enumerate(args):
            if tok.lower().lstrip("-/") == "output" and idx + 1 < len(args):
                out_path = args[idx + 1]
                break
        if out_path:
            st = load_state()
            hw = st.get("hardware") or {}
            bat = st.get("battery") or {}
            design_mwh = int(bat.get("design_capacity") or (40000 if "RC71L" in str(hw.get("model") or "") else 80000))
            full_mwh = int(bat.get("full_charge_capacity") or int(design_mwh * 0.92))
            posix_out = win_to_sim_path(out_path)
            os.makedirs(os.path.dirname(posix_out) or ".", exist_ok=True)
            xml_payload = (
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<BatteryReport xmlns="http://schemas.microsoft.com/battery/2012" version="1.0">\n'
                "  <Batteries>\n"
                "    <Battery>\n"
                "      <Id>ASUS Battery</Id>\n"
                "      <Manufacturer>ASUSTeK</Manufacturer>\n"
                "      <Chemistry>LIon</Chemistry>\n"
                f"      <DesignCapacity>{design_mwh}</DesignCapacity>\n"
                f"      <FullChargeCapacity>{full_mwh}</FullChargeCapacity>\n"
                "      <CycleCount>0</CycleCount>\n"
                "    </Battery>\n"
                "  </Batteries>\n"
                "</BatteryReport>\n"
            )
            with open(posix_out, "w", encoding="utf-8") as xfh:
                xfh.write(xml_payload)
        return 0

    if sub in ("waketimers",):
        print("There are no active wake timers in the system.")
        return 0

    if sub in ("lastwake",):
        print("Wake History Count - 0")
        return 0

    if sub in ("requests",):
        print("DISPLAY:\nNone.\n\nSYSTEM:\nNone.\n\nAWAYMODE:\nNone.\n")
        return 0

    if sub in ("hibernate", "h"):
        return 0

    return 0


def run_robocopy(args: list[str]) -> int:
    flags = {a.upper() for a in args if a.startswith("/")}
    list_only = "/L" in flags
    positional = [a for a in args if not a.startswith("/")]
    if len(positional) < 2:
        sys.stderr.write("ERROR : Invalid Robocopy parameters.\n")
        return 16
    src = win_to_sim_path(positional[0])
    dst = win_to_sim_path(positional[1], require_mounted_drive=not list_only)
    file_patterns = positional[2:]
    if not os.path.isdir(src):
        sys.stderr.write(f"ERROR 2 : Accessing Source Directory {positional[0]}\n")
        return 16

    import fnmatch

    def _matches(fname: str) -> bool:
        if not file_patterns:
            return True
        return any(fnmatch.fnmatch(fname.lower(), pat.lower()) for pat in file_patterns)

    copied_any = False
    if not list_only:
        os.makedirs(dst, exist_ok=True)
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target_dir = dst if rel == "." else os.path.join(dst, rel)
        if not list_only:
            os.makedirs(target_dir, exist_ok=True)
            for d in dirs:
                os.makedirs(os.path.join(target_dir, d), exist_ok=True)
        for f in files:
            if not _matches(f):
                continue
            sp = os.path.join(root, f)
            if os.path.islink(sp):
                continue
            if not list_only:
                dp = os.path.join(target_dir, f)
                shutil.copy2(sp, dp)
            copied_any = True

    if list_only and "/NJH" not in flags and "/NJS" not in flags:
        print(f"   ROBOCOPY :: Dry-run (/L) {positional[0]} -> {positional[1]}")
    elif list_only and not copied_any:
        print()
    return 1 if copied_any else 0


def run_ludusavi(args: list[str]) -> int:
    if args and args[0] in ("--version", "-V"):
        print("ludusavi 0.31.0")
        return 0
    if not args or args[0] != "backup":
        print(json.dumps({"overall": {"totalGames": 0, "totalBytes": 0}, "games": {}}))
        return 0

    preview = "--preview" in args
    backup_win_path = ""
    for idx, tok in enumerate(args):
        if tok == "--path" and idx + 1 < len(args):
            backup_win_path = args[idx + 1]
            break

    st = load_state()
    uname = str(st.get("username") or "player")
    candidates = [
        ("Stardew Valley", f"C:\\Users\\{uname}\\AppData\\Roaming\\StardewValley\\Saves"),
        ("Cyberpunk 2077", f"C:\\Users\\{uname}\\Saved Games\\CD Projekt Red\\Cyberpunk 2077"),
    ]

    games_out: dict[str, dict] = {}
    total_bytes = 0
    backup_posix = win_to_sim_path(backup_win_path, require_mounted_drive=not preview) if backup_win_path else ""

    for game_name, win_save_root in candidates:
        posix_root = win_to_sim_path(win_save_root)
        if not os.path.isdir(posix_root):
            continue
        files_map: dict[str, dict] = {}
        game_bytes = 0
        collected: list[tuple[str, str, int]] = []
        for r, _, fnames in os.walk(posix_root):
            for fn in sorted(fnames):
                fp = os.path.join(r, fn)
                if os.path.islink(fp):
                    continue
                sz = int(os.path.getsize(fp))
                rel = os.path.relpath(fp, posix_root).replace("\\", "/")
                win_full = win_save_root.rstrip("\\") + "\\" + rel.replace("/", "\\")
                files_map[win_full] = {"bytes": sz, "hash": "simulated"}
                collected.append((fp, rel, sz))
                game_bytes += sz
        if not collected:
            continue

        games_out[game_name] = {
            "decision": "Processed",
            "change": "New",
            "files": files_map,
        }
        total_bytes += game_bytes

        if not preview and backup_posix:
            safe_dir = re.sub(r"[^A-Za-z0-9 _.-]+", "_", game_name)
            g_dest = os.path.join(backup_posix, safe_dir)
            drive_0 = os.path.join(g_dest, "drive-C")
            os.makedirs(drive_0, exist_ok=True)
            for src_fp, rel_p, _ in collected:
                dst_fp = os.path.join(drive_0, *rel_p.split("/"))
                os.makedirs(os.path.dirname(dst_fp), exist_ok=True)
                shutil.copy2(src_fp, dst_fp)
            with open(os.path.join(g_dest, "mapping.yaml"), "w", encoding="utf-8") as yfh:
                yfh.write(f'---\nname: {game_name}\ndrives:\n  drive-C: "C:"\n')

    payload = {
        "overall": {
            "totalGames": len(games_out),
            "totalBytes": total_bytes,
            "processedGames": len(games_out),
            "processedBytes": total_bytes,
        },
        "games": games_out,
    }
    print(json.dumps(payload))
    return 0


def run_winget(args: list[str]) -> int:
    if not args or args[0] in ("--version", "-v"):
        print("v1.9.25200")
        return 0
    return 0


def run_py_launcher(args: list[str]) -> int:
    filtered = list(args)
    if filtered and re.fullmatch(r"-3(?:\.\d+)?", filtered[0]):
        filtered = filtered[1:]
    if filtered == ["--version"] or filtered == ["-V"]:
        print("Python 3.11.9")
        return 0
    child_env = dict(os.environ)
    child_env.pop("ALLY_SIM_NATIVE_PY", None)
    proc = subprocess.run(["/usr/local/bin/python", *filtered], env=child_env, check=False)
    return int(proc.returncode)


def run_sc(args: list[str]) -> int:
    if not args:
        return 0
    verb = args[0].lower()
    if verb == "query":
        svc_name = args[1] if len(args) > 1 else ""
        st = load_state()
        svcs = st.get("services") or {}
        found = next((v for k, v in svcs.items() if k.lower() == svc_name.lower()), None)
        if not isinstance(found, dict):
            print("[SC] EnumQueryServicesStatus:OpenService FAILED 1060:\n")
            print("The specified service does not exist as an installed service.")
            return 1060
        is_run = str(found.get("Status") or "").lower() == "running"
        state_line = "4  RUNNING " if is_run else "1  STOPPED "
        print(f"SERVICE_NAME: {found.get('Name', svc_name)} ")
        print("        TYPE               : 10  WIN32_OWN_PROCESS  ")
        print(f"        STATE              : {state_line}")
        if is_run:
            print("                                (STOPPABLE, NOT_PAUSABLE, IGNORES_SHUTDOWN)")
        print("        WIN32_EXIT_CODE    : 0  (0x0)")
        print("        SERVICE_EXIT_CODE  : 0  (0x0)")
        print("        CHECKPOINT         : 0x0")
        print("        WAIT_HINT          : 0x0")
        return 0
    return 0


def run_netsh(args: list[str]) -> int:
    # Real Windows `netsh advfirewall firewall show rule name=<X>` matches DisplayName (not InstanceID!)
    name_val = ""
    for tok in args:
        if tok.lower().startswith("name="):
            name_val = tok.split("=", 1)[1].strip().strip("\"'")
            break
    st = load_state()
    rules = list(st.get("firewall_rules") or [])
    matched = [
        r
        for r in rules
        if name_val.lower() == "all" or str(r.get("DisplayName") or "").lower() == name_val.lower()
    ]
    if not matched:
        print("\nNo rules match the specified criteria.")
        return 1
    for r in matched:
        en_yes = "Yes" if str(r.get("Enabled") or "").lower() in ("true", "1", "yes") else "No"
        dir_in = "In" if str(r.get("Direction") or "").lower() in ("inbound", "in", "1") else "Out"
        print(f"\nRule Name:                            {r.get('DisplayName')}")
        print("----------------------------------------------------------------------")
        print(f"Enabled:                              {en_yes}")
        print(f"Direction:                            {dir_in}")
        print(f"Profiles:                             {r.get('Profile', 'Private')}")
        print("Grouping:                             OpenSSH Server")
        print("LocalIP:                              Any")
        rem = r.get("RemoteAddress") or ["Any"]
        rem_str = ",".join(rem) if isinstance(rem, list) else str(rem)
        print(f"RemoteIP:                             {rem_str}")
        print(f"Protocol:                             {r.get('Protocol', 'TCP')}")
        print(f"LocalPort:                            {r.get('LocalPort', '22')}")
        print("RemotePort:                           Any")
        print("Edge traversal:                       No")
        print(f"Action:                               {r.get('Action', 'Allow')}")
    return 0


def run_tasklist(args: list[str]) -> int:
    st = load_state()
    proc_entries = st.get("process_details")
    if not isinstance(proc_entries, list):
        proc_entries = [
            {"image": f"{p}.exe" if not str(p).lower().endswith(".exe") and str(p) != "System" else str(p), "pid": 1000 + i * 4, "session_name": "Services" if str(p).lower() in ("system", "sshd", "svchost") else "Console", "session_id": 0 if str(p).lower() in ("system", "sshd", "svchost") else 1, "mem_k": "8,192 K"}
            for i, p in enumerate(st.get("processes") or [])
        ]

    img_filter = ""
    for idx, tok in enumerate(args):
        if tok.upper() == "/FI" and idx + 1 < len(args):
            m = re.match(r"IMAGENAME\s+eq\s+(.+)$", args[idx + 1].strip(), flags=re.IGNORECASE)
            if m:
                img_filter = m.group(1).strip().strip("\"'").lower()

    rows = [
        p
        for p in proc_entries
        if not img_filter or str(p.get("image") or "").lower() == img_filter
    ]
    if not rows:
        print("INFO: No tasks are running which match the specified criteria.")
        return 0

    for p in rows:
        print(f'"{p["image"]}","{p["pid"]}","{p["session_name"]}","{p["session_id"]}","{p["mem_k"]}"')
    return 0


def run_where(args: list[str]) -> int:
    targets = [a for a in args if not a.startswith("/")]
    if not targets:
        return 1
    q = targets[0].lower()
    if q.endswith(".exe"):
        q_stem = q[:-4]
    else:
        q_stem = q
    st = load_state()
    uname = str(st.get("username") or "player")

    known = {
        "python": [
            r"C:\Program Files\Python311\python.exe",
            f"C:\\Users\\{uname}\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe",
        ],
        "py": [r"C:\Windows\py.exe"],
        "powershell": [r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"],
        "powercfg": [r"C:\Windows\System32\powercfg.exe"],
        "robocopy": [r"C:\Windows\System32\Robocopy.exe"],
        "sc": [r"C:\Windows\System32\sc.exe"],
        "netsh": [r"C:\Windows\System32\netsh.exe"],
        "tasklist": [r"C:\Windows\System32\tasklist.exe"],
        "where": [r"C:\Windows\System32\where.exe"],
        "winget": [f"C:\\Users\\{uname}\\AppData\\Local\\Microsoft\\WindowsApps\\winget.exe"],
    }
    if shutil.which("ludusavi"):
        known["ludusavi"] = [r"C:\Program Files\Ludusavi\ludusavi.exe"]

    if q_stem in known:
        for line in known[q_stem]:
            print(line)
        return 0
    sys.stderr.write("INFO: Could not find files for the given pattern(s).\n")
    return 1


def run_cmd(args: list[str]) -> int:
    if len(args) >= 2 and args[0].lower() == "/c":
        raw = " ".join(args[1:]).strip()
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            raw = raw[1:-1]
        proc = subprocess.run(["/bin/sh", "-c", raw], check=False)
        return proc.returncode
    return 0


def main() -> int:
    os.environ["ALLY_SIM_NATIVE_PY"] = "1"
    prog = os.path.basename(sys.argv[0]).lower()
    prog = prog.removesuffix(".exe")
    args = sys.argv[1:]

    dispatch = {
        "powercfg": run_powercfg,
        "robocopy": run_robocopy,
        "ludusavi": run_ludusavi,
        "winget": run_winget,
        "py": run_py_launcher,
        "sc": run_sc,
        "netsh": run_netsh,
        "tasklist": run_tasklist,
        "where": run_where,
        "cmd": run_cmd,
    }
    fn = dispatch.get(prog)
    if fn is not None:
        rc = int(fn(args))
        if rc > 255:
            wrc_file = os.environ.get("ALLY_SIM_WIN32_RC_FILE", "")
            if wrc_file:
                try:
                    with open(wrc_file, "w", encoding="utf-8") as fh:
                        fh.write(str(rc))
                except OSError:
                    pass
        return rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
