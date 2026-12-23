#!/usr/bin/env python3
"""End-to-end Dockerized ROG Ally test appliance builder and 4-profile SSH verifier."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _ensure_ally_companion_importable() -> None:
    candidates = [
        HERE.parents[1] / "src",
        Path(os.environ.get("ALLY_COMPANION_SRC", "")) if os.environ.get("ALLY_COMPANION_SRC") else None,
        Path.cwd() / "src",
        Path.cwd().parent / "ally-companion" / "src",
    ]
    for cand in candidates:
        if cand and (cand / "ally_companion" / "__init__.py").is_file():
            cand_str = str(cand)
            if cand_str not in sys.path:
                sys.path.insert(0, cand_str)
            return


_ensure_ally_companion_importable()

from ally_companion.discovery.hardware import detect_hardware_profile
from ally_companion.discovery.paths import discover_environment
from ally_companion.features.cleaner import preview_or_clean_orphaned_caches
from ally_companion.features.emudeck import audit_emudeck
from ally_companion.features.health import run_health_audit
from ally_companion.features.mods.engines import (
    list_installed_mods,
    toggle_or_remove_mod_via_transport,
)
from ally_companion.features.presets import apply_preset, inspect_presets
from ally_companion.features.saves import list_save_snapshots, run_save_backup
from ally_companion.features.snapshot import collect_overview_snapshot
from ally_companion.features.storage import (
    list_installed_games,
    preview_or_archive_steam_game,
    preview_or_move_steam_game,
    preview_or_restore_archived_game,
)
from ally_companion.features.streaming import (
    inspect_streaming_and_emulation,
    launch_streaming_app,
)
from ally_companion.features.transfers import (
    list_remote_directory,
    pull_file_from_handheld,
    send_file_to_handheld,
)
from ally_companion.transport.ssh import SshTransport, clear_resolved_python_cache

IMAGE_TAG = "ally-companion-sim:test"
PROFILES = ("fresh_rc72la", "brownfield_rc72la", "dual_ntfs_rc72la", "thermal_rc71l")


def _resolve_docker_binary() -> str:
    for cand in (Path("/usr/local/bin/docker"), Path("/opt/homebrew/bin/docker")):
        if cand.is_file():
            return str(cand)
    found = shutil.which("docker")
    if found:
        return found
    raise RuntimeError("Docker CLI binary was not found on PATH or at /usr/local/bin/docker.")


def _assert(cond: Any, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _run_docker(docker_bin: str, args: list[str], *, orig_env: dict[str, str], check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [docker_bin, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=orig_env,
        check=False,
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise RuntimeError(f"docker {' '.join(args[:3])} failed: {detail}")
    return proc


def _generate_temp_ed25519_key(tmp_dir: Path) -> tuple[Path, str]:
    keygen = shutil.which("ssh-keygen") or "/usr/bin/ssh-keygen"
    priv = tmp_dir / "id_ed25519_sim_test"
    proc = subprocess.run(
        [keygen, "-q", "-t", "ed25519", "-N", "", "-C", "ally-sim-verifier", "-f", str(priv)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ssh-keygen failed: {proc.stderr or proc.stdout}")
    os.chmod(priv, 0o600)
    pub_text = (tmp_dir / "id_ed25519_sim_test.pub").read_text(encoding="utf-8").strip()
    return priv, pub_text


def _boot_profile_container(
    docker_bin: str,
    *,
    profile: str,
    pubkey: str,
    priv_key: Path,
    orig_env: dict[str, str],
    ready_timeout: float = 20.0,
) -> tuple[str, int, SshTransport, float]:
    t0 = time.monotonic()
    hostname = f"ALLY-SIM-{profile.upper().replace('_', '-')}"
    cname = f"ally-sim-{profile}-{os.getpid()}-{int(time.time() * 1000) % 100000}"
    run_proc = _run_docker(
        docker_bin,
        [
            "run",
            "-d",
            "-p",
            "127.0.0.1::22",
            "--hostname",
            hostname,
            "--name",
            cname,
            "-e",
            f"ALLY_SIM_PROFILE={profile}",
            "-e",
            f"AUTHORIZED_PUBLIC_KEY={pubkey}",
            IMAGE_TAG,
        ],
        orig_env=orig_env,
    )
    cid = run_proc.stdout.strip()
    port_proc = _run_docker(docker_bin, ["port", cid, "22/tcp"], orig_env=orig_env)
    port_line = port_proc.stdout.strip().splitlines()[0].strip()
    host_port = int(port_line.rsplit(":", 1)[1])

    clear_resolved_python_cache()
    transport = SshTransport(
        host="127.0.0.1",
        ssh_user="player",
        ssh_key=str(priv_key),
        port=host_port,
    )

    deadline = time.monotonic() + ready_timeout
    last_probe: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last_probe = transport.probe(timeout=4)
        if last_probe.get("ok") and last_probe.get("hostname") == hostname:
            return cid, host_port, transport, round(time.monotonic() - t0, 3)
        time.sleep(0.2)

    logs = _run_docker(docker_bin, ["logs", cid], orig_env=orig_env, check=False)
    raise RuntimeError(
        f"Container for {profile} did not become SSH-ready within {ready_timeout}s: "
        f"probe={last_probe}, logs={logs.stdout}\n{logs.stderr}"
    )


def _verify_fresh_rc72la(transport: SshTransport, tmp_dir: Path) -> dict[str, Any]:
    hw = detect_hardware_profile(transport)
    _assert(hw.manufacturer == "ASUSTeK COMPUTER INC.", f"Unexpected manufacturer: {hw.manufacturer}")
    _assert(hw.model == "ROG Ally X RC72LA_RC72LA", f"Unexpected model: {hw.model}")
    _assert(hw.device_class == "rog_ally_x", f"Unexpected device_class: {hw.device_class}")
    _assert(hw.total_ram_gb == 24.0, f"Expected 24.0 GB RAM, got {hw.total_ram_gb}")
    _assert(hw.advisories == [], f"Unexpected advisories on RC72LA: {hw.advisories}")

    bios_ps = transport.run_powershell("Get-CimInstance Win32_BIOS | ConvertTo-Json -Compress")
    _assert(bios_ps.ok, f"Win32_BIOS query failed: {bios_ps.stderr}")
    bios_obj = json.loads(bios_ps.stdout)
    _assert(bios_obj.get("SMBIOSBIOSVersion") == "RC72LA.313", f"Unexpected BIOS: {bios_obj}")

    fw_ps = transport.run_powershell(
        "Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' | Select-Object Name, Enabled, Profile | ConvertTo-Json -Compress"
    )
    _assert(fw_ps.ok, f"Get-NetFirewallRule failed: {fw_ps.stderr}")
    fw_obj = json.loads(fw_ps.stdout)
    _assert(fw_obj.get("Profile") in ("Private", 2) and fw_obj.get("Enabled") in (True, 1), f"Unexpected firewall: {fw_obj}")

    snap = collect_overview_snapshot(transport)
    health = run_health_audit(transport)
    vols = snap["environment"]["volumes"]
    _assert(len(vols) == 1 and vols[0]["letter"] == "C" and vols[0]["fs"] == "NTFS", f"Expected C: NTFS only: {vols}")
    _assert(snap["games"] == [] and snap["excluded"] == [], f"Expected 0 games on fresh_rc72la: {snap['games']}")
    _assert(snap["environment"]["emulation_roots"] == [], f"Expected no EmuDeck on fresh_rc72la: {snap['environment']}")
    _assert(snap["streaming"]["detected"].get("moonlight") is False, "Expected Moonlight absent on fresh_rc72la")
    _assert(health["system"]["sshd_status"] == "Running", f"Expected sshd Running: {health['system']}")
    _assert(health["system"]["bios_version"] == "RC72LA.313", f"Expected BIOS RC72LA.313: {health['system']}")
    _assert(
        snap["environment"]["backup_root"] == r"C:\Users\player\AllyCompanion",
        f"Expected C: user fallback backup_root, got {snap['environment']['backup_root']}",
    )

    # Powercfg & Fast Startup preset apply + restore roundtrip
    pre_p = inspect_presets(transport)
    _assert(pre_p["fast_startup_enabled"] is True and pre_p["all_schemes_hibernate"] is False, f"Preset init mismatch: {pre_p}")
    hib_res = apply_preset(transport, "hibernate_on_power_button", dry_run=False)
    _assert(hib_res["ok"], f"apply hibernate_on_power_button failed: {hib_res}")
    fs_res = apply_preset(transport, "disable_fast_startup", dry_run=False)
    _assert(fs_res["ok"], f"apply disable_fast_startup failed: {fs_res}")
    mid_p = inspect_presets(transport)
    _assert(
        mid_p["all_schemes_hibernate"] is True and mid_p["fast_startup_enabled"] is False and mid_p["has_backup"] is True,
        f"Preset state did not update: {mid_p}",
    )
    rst_res = apply_preset(transport, "restore_windows_defaults", dry_run=False)
    _assert(rst_res["ok"], f"restore_windows_defaults failed: {rst_res}")
    end_p = inspect_presets(transport)
    _assert(
        end_p["all_schemes_hibernate"] is False and end_p["fast_startup_enabled"] is True,
        f"Preset state did not restore: {end_p}",
    )

    # Verify Ludusavi is absent on fresh_rc72la
    save_prev = run_save_backup(transport, dry_run=True)
    _assert(save_prev.get("engine") == "native_folders", f"Expected native_folders on fresh_rc72la, got {save_prev}")

    # SHA-256 verified SSH file upload + directory list + download roundtrip
    payload = b"ROG-ALLY-SIM-TRANSFER-ROUNDTRIP\n" * 512
    expected_sha = hashlib.sha256(payload).hexdigest()
    src_file = tmp_dir / "roundtrip_sample.bin"
    dst_file = tmp_dir / "downloaded_sample.bin"
    src_file.write_bytes(payload)

    up = send_file_to_handheld(transport, local_path=src_file, root_id="inbox", safety_buffer_bytes=0)
    _assert(up["ok"] and up["sha256"] == expected_sha, f"Upload verification mismatch: {up}")
    listing = list_remote_directory(transport, root_id="inbox")
    _assert(any(e["name"] == "roundtrip_sample.bin" for e in listing["entries"]), f"Uploaded file missing: {listing}")
    dl = pull_file_from_handheld(transport, root_id="inbox", rel_path="roundtrip_sample.bin", local_dest=dst_file)
    _assert(dl["ok"] and dl["sha256"] == expected_sha and dst_file.read_bytes() == payload, f"Download mismatch: {dl}")

    mob_smoke = _verify_mobile_bridge_over_docker_ssh(transport, tmp_dir, expected_min_games=0)
    return {"volumes": len(vols), "games": 0, "transfer_bytes": len(payload), "mobile_bridge": mob_smoke}


def _verify_brownfield_rc72la(transport: SshTransport) -> dict[str, Any]:
    # Confirm pre-existing authorized_keys entry survived alongside injected test key
    keys_chk = transport.run_python(
        r"""
import json
with open(r"C:\ProgramData\ssh\administrators_authorized_keys", "r", encoding="utf-8") as fh:
    lines = [ln.strip() for ln in fh if ln.strip()]
print(json.dumps({"count": len(lines), "has_preexisting": any("workstation-existing" in x for x in lines)}))
"""
    )
    _assert(keys_chk.ok, f"Key check failed: {keys_chk.stderr}")
    keys_meta = json.loads(keys_chk.stdout)
    _assert(keys_meta["count"] >= 2 and keys_meta["has_preexisting"], f"Pre-existing key missing: {keys_meta}")

    snap = collect_overview_snapshot(transport)
    env = snap["environment"]
    vol_by_letter = {v["letter"]: v for v in env["volumes"]}
    _assert(
        set(vol_by_letter) == {"C", "D"} and vol_by_letter["C"]["fs"] == "NTFS" and vol_by_letter["D"]["fs"] == "exFAT",
        f"Expected C: NTFS + D: exFAT on brownfield_rc72la: {vol_by_letter}",
    )
    _assert(env["backup_root"] == r"D:\AllyCompanion", f"Expected D:\\AllyCompanion backup_root: {env['backup_root']}")
    _assert(
        len({s.lower() for s in env["steam_libraries"]}) == 2,
        f"Expected 2 Steam libraries across C: and D:, got {env['steam_libraries']}",
    )
    _assert(r"C:\XboxGames" in env["xbox_roots"], f"Expected C:\\XboxGames: {env['xbox_roots']}")
    _assert(r"D:\Emulation" in env["emulation_roots"], f"Expected D:\\Emulation: {env['emulation_roots']}")

    active_names = {g["name"] for g in snap["games"]}
    excluded_names = {g["name"] for g in snap["excluded"]}
    _assert(
        {"Stardew Valley", "Cyberpunk 2077", "Halo Infinite"}.issubset(active_names),
        f"Missing expected brownfield games: {active_names}",
    )
    _assert("Genshin Impact" in excluded_names, f"Expected Genshin Impact excluded by anti-cheat guard: {excluded_names}")

    # Pre-existing SMAPI mod inspection + exFAT-safe disable/enable toggle
    sv_game = next(g for g in snap["games"] if g["id"] == "413150")
    mods_before = list_installed_mods(transport, sv_game["install_dir"], adapter="smapi")
    _assert(
        any(m["name"] == "ConsoleCommands" and m["enabled"] for m in mods_before["mods"]),
        f"Expected ConsoleCommands SMAPI mod: {mods_before}",
    )
    dis_out = toggle_or_remove_mod_via_transport(
        transport,
        game_name="Stardew Valley",
        install_dir=sv_game["install_dir"],
        adapter="smapi",
        mod_name="ConsoleCommands",
        action="disable",
    )
    _assert(dis_out["ok"], f"Disable mod failed: {dis_out}")
    en_out = toggle_or_remove_mod_via_transport(
        transport,
        game_name="Stardew Valley",
        install_dir=sv_game["install_dir"],
        adapter="smapi",
        mod_name="ConsoleCommands",
        action="enable",
    )
    _assert(en_out["ok"], f"Enable mod failed: {en_out}")

    # Orphaned shader cache 999888 detection & cleanup
    clean_prev = preview_or_clean_orphaned_caches(transport, dry_run=True)
    _assert(
        any(item.get("appid") == "999888" for item in clean_prev["items"]),
        f"Expected orphaned shadercache 999888: {clean_prev}",
    )
    clean_exec = preview_or_clean_orphaned_caches(transport, dry_run=False)
    _assert(clean_exec["removed_count"] >= 1, f"Expected orphaned shadercache cleaned: {clean_exec}")

    # EmuDeck audit (ROMs + gamelist.xml + Syncthing .sync-conflict- detection)
    emu = audit_emudeck(transport)
    _assert(emu["ok"] and emu["total_roms"] == 2 and emu["valid_gamelists"] == 1, f"EmuDeck audit mismatch: {emu}")
    _assert(len(emu["syncthing_conflicts"]) == 1, f"Expected 1 .sync-conflict- fixture: {emu['syncthing_conflicts']}")

    # Ludusavi + EmuDeck save backup & snapshot listing
    bak = run_save_backup(transport, dry_run=False)
    _assert(bak["ok"] and bak["engine"] == "ludusavi", f"Expected ludusavi backup engine: {bak}")
    snaps = list_save_snapshots(transport)
    snap_kinds = {s["kind"] for s in snaps["snapshots"]}
    _assert({"ludusavi", "emudeck_zip"}.issubset(snap_kinds), f"Expected ludusavi + emudeck_zip snapshots: {snaps}")

    # Streaming detection (Moonlight + chiaki-ng + ES-DE) & Session 1 launch
    stream = inspect_streaming_and_emulation(transport)
    det = stream["detected"]
    _assert(det.get("moonlight") and det.get("chiaki_ng") and det.get("es_de"), f"Streaming detection mismatch: {det}")
    _assert(stream["preflight"]["moonlight_settings"].get("fps") == 120, f"Moonlight preflight mismatch: {stream}")
    launch = launch_streaming_app(transport, "moonlight")
    _assert(launch["ok"] and launch["method"] == "scheduled_task_session1", f"Moonlight launch failed: {launch}")

    # Guardrail check: Format-Volume must refuse C:
    fmt_c = transport.run_powershell("Format-Volume -DriveLetter C -FileSystem NTFS -Confirm:$false")
    _assert(not fmt_c.ok, "Format-Volume on C: should be rejected!")

    # Live Format-Volume converting D: from exFAT to NTFS
    fmt_d = transport.run_powershell(
        "Format-Volume -DriveLetter D -FileSystem NTFS -NewFileSystemLabel 'ALLY_NTFS' -Confirm:$false | ConvertTo-Json -Compress"
    )
    _assert(fmt_d.ok, f"Format-Volume D: -> NTFS failed: {fmt_d.stderr}")
    fmt_obj = json.loads(fmt_d.stdout)
    _assert(
        fmt_obj.get("DriveLetter") == "D"
        and fmt_obj.get("FileSystem") == "NTFS"
        and fmt_obj.get("FileSystemLabel") == "ALLY_NTFS",
        f"Unexpected Format-Volume output: {fmt_obj}",
    )

    env_after = discover_environment(transport)
    d_after = next(v for v in env_after.volumes if v["letter"] == "D")
    _assert(
        d_after["fs"] == "NTFS"
        and d_after["label"] == "ALLY_NTFS"
        and r"D:\Emulation" not in env_after.emulation_roots
        and r"D:\SteamLibrary" not in env_after.steam_libraries
        and r"C:\Program Files (x86)\Steam" in env_after.steam_libraries,
        f"D: volume state after Format-Volume mismatch: {d_after}, emu={env_after.emulation_roots}, libs={env_after.steam_libraries}",
    )

    return {"active_games": len(active_names), "excluded_games": len(excluded_names), "formatted_d_to": d_after["fs"]}


def _verify_dual_ntfs_rc72la(transport: SshTransport) -> dict[str, Any]:
    env = discover_environment(transport)
    vol_fs = {v["letter"]: v["fs"] for v in env.volumes}
    _assert(vol_fs == {"C": "NTFS", "D": "NTFS"}, f"Expected dual NTFS drives, got {vol_fs}")
    _assert(
        set(env.xbox_roots) == {r"C:\XboxGames", r"D:\XboxGames"},
        f"Expected XboxGames on both C: and D:, got {env.xbox_roots}",
    )

    inv = list_installed_games(transport)
    xbox_drives = {g["name"]: g["drive"] for g in inv["games"] if g["store"] == "xbox"}
    _assert(
        xbox_drives == {"Forza Horizon 5": "C", "Sea of Thieves": "D"},
        f"Dual NTFS Xbox game discovery mismatch: {xbox_drives}",
    )

    # Live Steam game move from C: to D:\SteamLibrary via robocopy + VDF update + parity verification
    mv = preview_or_move_steam_game(transport, appid="2379780", dest_drive_letter="D", dry_run=False)
    _assert(mv.get("ok") and mv.get("files", 0) >= 1, f"Steam game move failed: {mv}")

    inv_after = list_installed_games(transport)
    balatro_after = next(g for g in inv_after["games"] if g["id"] == "2379780")
    _assert(balatro_after["drive"] == "D", f"Expected Balatro on D: after move, got {balatro_after}")

    return {"volumes": vol_fs, "xbox_roots": len(env.xbox_roots), "moved_appid": "2379780"}


def _verify_thermal_rc71l(transport: SshTransport) -> dict[str, Any]:
    hw = detect_hardware_profile(transport)
    _assert(hw.device_class == "rog_ally_z1", f"Expected rog_ally_z1 for RC71L, got {hw.device_class}")
    _assert(hw.model == "ROG Ally RC71L_RC71L" and hw.total_ram_gb == 16.0, f"Unexpected RC71L profile: {hw}")
    _assert(any("RC71L" in adv for adv in hw.advisories), f"Expected RC71L thermal advisory: {hw.advisories}")

    snap = collect_overview_snapshot(transport)
    _assert(snap["system"]["bios_version"] == "RC71L.341", f"Expected BIOS RC71L.341: {snap['system']}")

    # Preview moving 25 GiB game to exFAT D: on RC71L -> must trigger both RC71L and >20 GiB sustained-write advisories
    big_prev = preview_or_move_steam_game(transport, appid="1091500", dest_drive_letter="D", dry_run=True)
    _assert(
        len(big_prev["advisories"]) >= 2 and any("20 GiB" in a or "sustained" in a for a in big_prev["advisories"]),
        f"Expected >20 GiB RC71L exFAT thermal advisories, got {big_prev['advisories']}",
    )

    # Live Cold Archive to D:\SteamArchive + Restore back to C:
    arch = preview_or_archive_steam_game(transport, appid="413150", archive_drive_letter="D", dry_run=False)
    _assert(arch.get("ok"), f"Cold archive failed on thermal_rc71l: {arch}")
    inv_mid = list_installed_games(transport)
    sv_arch = next(g for g in inv_mid["games"] if g["id"] == "413150")
    _assert(sv_arch["store"] == "steam_archived" and sv_arch["drive"] == "D", f"Expected archived state: {sv_arch}")

    rest = preview_or_restore_archived_game(transport, appid="413150", dest_drive_letter="C", dry_run=False)
    _assert(rest.get("ok"), f"Cold archive restore failed on thermal_rc71l: {rest}")
    inv_end = list_installed_games(transport)
    sv_rest = next(g for g in inv_end["games"] if g["id"] == "413150")
    _assert(sv_rest["store"] == "steam" and sv_rest["drive"] == "C", f"Expected restored active Steam game: {sv_rest}")

    return {"thermal_advisories": len(big_prev["advisories"]), "cold_archive_roundtrip": True}


def _verify_mobile_bridge_over_docker_ssh(
    transport: SshTransport,
    tmp_dir: Path,
    *,
    expected_min_games: int,
) -> dict[str, Any]:
    """Run an end-to-end /api/v1/* Mode B (role='bridge') pinned-TLS + Ed25519 smoke check against Docker SSH."""
    try:
        import base64
        import http.client
        import secrets
        import ssl
        import threading

        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from ally_companion.api.auth import build_canonical_string
        from ally_companion.api.server import create_mobile_server
        from ally_companion.config import CompanionConfig
    except ModuleNotFoundError:
        return {"skipped": "cryptography not installed"}

    mob_root = Path(tempfile.mkdtemp(prefix="mob_bridge_sim_", dir=str(tmp_dir)))
    cfg = CompanionConfig(mode="remote_ssh", host=transport.host, ssh_user=transport.ssh_user, ssh_key=transport.ssh_key, port=transport.port)
    srv, st = create_mobile_server(
        role="bridge",
        bind_host="127.0.0.1",
        port=0,
        cfg=cfg,
        tls_dir=mob_root / "tls",
        devices_path=mob_root / "paired.json",
        transport_override=transport,
    )
    bport = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        sess = st.pairing_manager.start_pairing(
            spki_sha256_b64url=st.tls_identity.spki_sha256_b64url,
            endpoints=[f"https://127.0.0.1:{bport}"],
        )
        priv = Ed25519PrivateKey.generate()
        pub_b64 = base64.b64encode(
            priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        ).decode("ascii")
        confirm_priv = Ed25519PrivateKey.generate()
        confirm_pub_b64 = base64.b64encode(
            confirm_priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        ).decode("ascii")
        ssl_ctx = ssl.create_default_context(cafile=str(st.tls_identity.cert_path))
        ssl_ctx.check_hostname = False

        def _call(
            method: str,
            path: str,
            body: dict[str, Any] | None = None,
            cid: str = "",
            confirmed: bool = False,
        ) -> tuple[int, dict[str, Any]]:
            raw = json.dumps(body).encode("utf-8") if body is not None else b""
            hdrs: dict[str, str] = {}
            if body is not None:
                hdrs["Content-Type"] = "application/json"
            if confirmed:
                hdrs["X-Ally-User-Confirmed"] = "true"
            if cid:
                ts_ms = str(int(time.time() * 1000))
                nonce = secrets.token_hex(16)
                b_sha = hashlib.sha256(raw).hexdigest()
                canon = build_canonical_string(method, path, ts_ms, nonce, b_sha, user_confirmed=confirmed)
                if confirmed:
                    hdrs["X-Ally-Confirm-Signature"] = base64.b64encode(confirm_priv.sign(canon)).decode("ascii")
                sig_b64 = base64.b64encode(priv.sign(canon)).decode("ascii")
                hdrs.update({
                    "X-Ally-Client-Id": cid,
                    "X-Ally-Timestamp": ts_ms,
                    "X-Ally-Nonce": nonce,
                    "X-Ally-Body-SHA256": b_sha,
                    "X-Ally-Signature": sig_b64,
                })
            conn = http.client.HTTPSConnection("127.0.0.1", bport, context=ssl_ctx, timeout=20)
            try:
                conn.request(method, path, body=raw if body is not None else None, headers=hdrs)
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()

        st_pair, pair_out = _call(
            "POST",
            "/api/v1/pair/complete",
            {
                "pairing_token": sess.pairing_token,
                "client_name": "Docker Bridge Verifier",
                "platform": "ios",
                "ed25519_pubkey_b64": pub_b64,
                "confirm_public_key": confirm_pub_b64,
            },
        )
        _assert(st_pair == 200 and pair_out.get("client_id"), f"Bridge pairing failed: {pair_out}")
        cid = str(pair_out["client_id"])

        # Seed a simulated hung user-session game process inside the Docker simulator state
        seed_res = transport.run_python(
            "import json, sys\n"
            "sys.path.insert(0, '/usr/local/lib/ally_sim')\n"
            "from sim_common import update_state\n"
            "def _seed(st):\n"
            "    details = list(st.get('process_details') or [])\n"
            "    details.append({\n"
            "        'name': 'Stardew Valley',\n"
            "        'image': 'Stardew Valley.exe',\n"
            "        'pid': 18420,\n"
            "        'session_name': 'Console',\n"
            "        'session_id': 1,\n"
            "        'window_title': 'Stardew Valley (Not Responding)',\n"
            "        'responding': False,\n"
            "        'path': r'C:\\Program Files (x86)\\Steam\\steamapps\\common\\Stardew Valley\\Stardew Valley.exe',\n"
            "        'mem_k': '655,360 K',\n"
            "    })\n"
            "    st['process_details'] = details\n"
            "update_state(_seed)\n"
            "print('SEEDED')\n"
        )
        _assert(seed_res.ok, f"Failed to seed hung game process in simulator: {seed_res.stderr}")

        routes_to_check = (
            "/api/v1/overview",
            "/api/v1/health/doctor",
            "/api/v1/storage/games",
            "/api/v1/mods/games",
            "/api/v1/capabilities",
            "/api/v1/battery",
            "/api/v1/rescue/processes",
            "/api/v1/media",
            "/api/v1/travel",
        )
        for route in routes_to_check:
            code, payload = _call("GET", route, cid=cid)
            _assert(code == 200, f"Bridge {route} failed ({code}): {payload}")
            if route == "/api/v1/overview":
                _assert(isinstance(payload["system"]["fast_startup_enabled"], bool), f"fast_startup_enabled not bool: {payload['system']}")
                _assert(isinstance(payload["system"]["all_schemes_hibernate"], bool), f"all_schemes_hibernate not bool: {payload['system']}")
            elif route == "/api/v1/storage/games":
                _assert(len(payload.get("games") or []) >= expected_min_games, f"Unexpected games count: {payload}")
            elif route == "/api/v1/capabilities":
                _assert(len(payload.get("ordered") or []) == 6, f"Expected 6 capabilities: {payload}")
            elif route == "/api/v1/battery":
                _assert(payload.get("bag_safety_status") in ("protected", "attention"), f"Unexpected bag_safety_status: {payload}")
            elif route == "/api/v1/rescue/processes":
                pids = [p.get("pid") for p in (payload.get("processes") or [])]
                _assert(18420 in pids, f"Seeded hung game PID 18420 missing from rescue/processes: {payload}")
                _assert(1120 not in pids, f"Protected sshd PID 1120 leaked into rescue/processes: {payload}")
            elif route == "/api/v1/media":
                _assert(isinstance(payload.get("items"), list), f"Invalid media items: {payload}")
            elif route == "/api/v1/travel":
                _assert(len(payload.get("checks") or []) == 6, f"Expected 6 travel readiness checks: {payload}")

        # Verify /api/v1/rescue/close confirmation guard, protected process block, and live game termination
        code_unconf, unconf_out = _call(
            "POST",
            "/api/v1/rescue/close",
            {"pid": 18420, "process_name": "Stardew Valley.exe", "force": True},
            cid=cid,
            confirmed=False,
        )
        _assert(code_unconf == 403, f"Expected 403 without X-Ally-User-Confirmed, got {code_unconf}: {unconf_out}")

        code_prot, prot_out = _call(
            "POST",
            "/api/v1/rescue/close",
            {"pid": 1120, "process_name": "sshd.exe", "force": True},
            cid=cid,
            confirmed=True,
        )
        _assert(code_prot == 400, f"Expected 400 blocking sshd.exe, got {code_prot}: {prot_out}")

        code_close, close_out = _call(
            "POST",
            "/api/v1/rescue/close",
            {"pid": 18420, "process_name": "Stardew Valley.exe", "force": False},
            cid=cid,
            confirmed=True,
        )
        _assert(code_close == 200 and close_out.get("closed") is True, f"Rescue close failed ({code_close}): {close_out}")

        code_after, after_procs = _call("GET", "/api/v1/rescue/processes", cid=cid)
        _assert(
            code_after == 200 and all(p.get("pid") != 18420 for p in (after_procs.get("processes") or [])),
            f"Closed PID 18420 still present after rescue/close: {after_procs}",
        )
        return {"ok": True, "routes_verified": len(routes_to_check) + 1}
    finally:
        srv.shutdown()
        srv.server_close()


def run_all_verifications() -> dict[str, Any]:
    docker_bin = _resolve_docker_binary()
    orig_env = dict(os.environ)

    suite_t0 = time.monotonic()
    build_t0 = time.monotonic()
    print(f"[1/5] Building Docker image {IMAGE_TAG} from {HERE} ...")
    _run_docker(docker_bin, ["build", "-t", IMAGE_TAG, str(HERE)], orig_env=orig_env)
    build_seconds = round(time.monotonic() - build_t0, 3)
    print(f"      Built {IMAGE_TAG} in {build_seconds:.3f}s")

    profile_reports: dict[str, Any] = {}

    with tempfile.TemporaryDirectory(prefix="ally_sim_verify_") as tmp_str:
        tmp_dir = Path(tmp_str)
        ssh_home = tmp_dir / "ssh_home"
        (ssh_home / ".ssh").mkdir(parents=True, exist_ok=True)
        os.chmod(ssh_home / ".ssh", 0o700)
        priv_key, pub_key = _generate_temp_ed25519_key(tmp_dir)

        prev_home = os.environ.get("HOME")
        os.environ["HOME"] = str(ssh_home)
        try:
            for idx, profile in enumerate(PROFILES, start=2):
                p_t0 = time.monotonic()
                print(f"[{idx}/5] Booting & verifying profile '{profile}' over key-only SSH ...")
                cid = ""
                try:
                    cid, port, transport, boot_sec = _boot_profile_container(
                        docker_bin,
                        profile=profile,
                        pubkey=pub_key,
                        priv_key=priv_key,
                        orig_env=orig_env,
                    )
                    if profile == "fresh_rc72la":
                        details = _verify_fresh_rc72la(transport, tmp_dir)
                    elif profile == "brownfield_rc72la":
                        details = _verify_brownfield_rc72la(transport)
                        details["mobile_bridge"] = _verify_mobile_bridge_over_docker_ssh(
                            transport,
                            tmp_dir,
                            expected_min_games=3,
                        )
                    elif profile == "dual_ntfs_rc72la":
                        details = _verify_dual_ntfs_rc72la(transport)
                    elif profile == "thermal_rc71l":
                        details = _verify_thermal_rc71l(transport)
                    else:
                        raise ValueError(f"Unhandled profile: {profile}")

                    elapsed = round(time.monotonic() - p_t0, 3)
                    profile_reports[profile] = {
                        "ok": True,
                        "ssh_port": port,
                        "boot_seconds": boot_sec,
                        "total_seconds": elapsed,
                        "details": details,
                    }
                    print(f"      PASS '{profile}' (boot={boot_sec:.3f}s, total={elapsed:.3f}s) -> {details}")
                finally:
                    if cid:
                        _run_docker(docker_bin, ["rm", "-f", cid], orig_env=orig_env, check=False)
        finally:
            if prev_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = prev_home

    total_suite_seconds = round(time.monotonic() - suite_t0, 3)
    summary = {
        "ok": True,
        "image": IMAGE_TAG,
        "build_seconds": build_seconds,
        "total_seconds": total_suite_seconds,
        "profiles": profile_reports,
    }
    print(f"\nALL 4 PROFILES PASSED in {total_suite_seconds:.3f}s (build={build_seconds:.3f}s).")
    return summary


if __name__ == "__main__":
    run_all_verifications()
