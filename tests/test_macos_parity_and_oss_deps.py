"""Unit tests for v0.1 macOS feature parity, open-source dependencies (py7zr, segno), and mode guards."""

from __future__ import annotations

import contextlib
import io
import json
import os
import plistlib
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from unittest import mock

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

import ally_companion
from ally_companion import safety

_LOCAL_PKG = str(_LOCAL_SRC / "ally_companion")
if (_LOCAL_SRC / "ally_companion").is_dir() and _LOCAL_PKG not in ally_companion.__path__:
    ally_companion.__path__.insert(0, _LOCAL_PKG)

import py7zr
import segno

from ally_companion.__main__ import main as ally_cli_main
from ally_companion.api.pairing import (
    PairingManager,
    build_pairing_uri,
    encode_qr_matrix,
    render_pairing_card_svg,
    render_qr_svg,
)
from ally_companion.config import CompanionConfig
from ally_companion.features.capabilities import run_capability_setup_action
from ally_companion.features.mods.archive import (
    _find_7z_unpackers,
    extract_mod_archive_to_staging,
    inspect_mod_archive,
    plan_fomod_install,
    read_fomod_xml_from_archive,
)
from ally_companion.macos_app import APP_NAME, BUNDLE_ID, build_macos_app_bundle
from ally_companion.safety import SafetyViolationError
from ally_companion.web.server import create_server

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestMacOSParityAndOpenSourceDeps(unittest.TestCase):
    def test_dependencies_are_named_in_the_third_party_notices(self) -> None:
        pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"py7zr>=0.21"', pyproject_text)
        self.assertIn('"segno>=1.6"', pyproject_text)

        notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for dep_name in ("cryptography", "py7zr", "segno", "pywebview", "Ludusavi", "Tailscale"):
            self.assertIn(dep_name, notices)

    def test_a_7z_file_one_program_cannot_read_is_opened_with_another(self) -> None:
        """py7zr cannot read the BCJ2 kind, and such mods were called damaged."""
        import py7zr
        from py7zr.exceptions import UnsupportedCompressionMethodError

        if not any(kind != "py7zr" for kind, _ in _find_7z_unpackers()):
            self.skipTest("nothing else here opens .7z files")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = root / "Mod.7z"
            with py7zr.SevenZipFile(mod, "w") as z:
                z.writestr(b"code", "Mod/Mod.dll")
            cannot = UnsupportedCompressionMethodError(b"", "BCJ2 filter is not supported by py7zr.")
            for step in ("__init__", "extractall"):
                with self.subTest(step), mock.patch.object(py7zr.SevenZipFile, step, side_effect=cannot):
                    self.assertEqual(inspect_mod_archive(mod)["members"], ["Mod/Mod.dll"])
                    got = extract_mod_archive_to_staging(mod, root / step)
                    self.assertEqual([p.read_bytes() for p in got], [b"code"])
            mod.write_bytes(mod.read_bytes()[:40])
            with self.assertRaisesRegex(SafetyViolationError, "Download it again"):
                extract_mod_archive_to_staging(mod, root / "cut")
            self.assertFalse((root / "cut").exists())

    def test_7_zip_is_found_where_its_installer_puts_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "7-Zip" / ("7z.exe" if os.name == "nt" else "7z")
            exe.parent.mkdir()
            exe.write_bytes(b"")
            exe.chmod(0o755)
            with mock.patch.dict(os.environ, {"ProgramFiles": tmp, "PATH": ""}):
                found = dict(_find_7z_unpackers())
        self.assertEqual(found.get("7z", "").lower(), str(exe).lower())

    def test_the_missing_pairing_part_is_explained_for_this_python(self) -> None:
        with mock.patch.object(sys, "platform", "win32"):
            for python, line in ((r"C:\Py\python.exe", r": C:\Py\python.exe -m pip"), (r"C:\A B\python.exe", r'& "C:\A B\python.exe" -m pip')):
                with mock.patch.object(sys, "executable", python):
                    self.assertIn(line, safety.pairing_part_missing())
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIn("run Install Mac App", safety.pairing_part_missing())

    def test_py7zr_mod_and_fomod_inspection_appledouble_stripping_and_safety(self) -> None:
        self.assertEqual(_find_7z_unpackers()[0], ("py7zr", ""))

        # Graceful fallback when py7zr is unavailable
        with (
            mock.patch.dict(sys.modules, {"py7zr": None}),
            mock.patch("ally_companion.features.mods.archive.shutil.which", return_value=None),
        ):
            self.assertEqual(_find_7z_unpackers(), [])

        fomod_xml = """<config xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <moduleName>Sample 7z FOMOD</moduleName>
  <requiredInstallFiles>
    <folder source="core" destination="Mods/Sample7zMod" />
  </requiredInstallFiles>
  <installSteps order="Explicit">
    <installStep name="Visual Pack">
      <optionalFileGroups order="Explicit">
        <group name="Textures" type="SelectExactlyOne">
          <plugins order="Explicit">
            <plugin name="HD Pack">
              <description>High-res assets</description>
              <files>
                <file source="optional_hd/hd_pack.pak" destination="Mods/Sample7zMod/hd_pack.pak" />
              </files>
              <typeDescriptor><type name="Recommended" /></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
  </installSteps>
</config>
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "fomod_src"
            (src_dir / "fomod").mkdir(parents=True)
            (src_dir / "core").mkdir(parents=True)
            (src_dir / "optional_hd").mkdir(parents=True)
            (src_dir / "__MACOSX" / "core").mkdir(parents=True)

            (src_dir / "fomod" / "ModuleConfig.xml").write_text(fomod_xml, encoding="utf-8")
            (src_dir / "core" / "manifest.json").write_text('{"Name": "Sample7zMod"}', encoding="utf-8")
            (src_dir / "core" / "Sample7zMod.dll").write_bytes(b"MZ_SAMPLE_7Z_PAYLOAD" * 8)
            (src_dir / "optional_hd" / "hd_pack.pak").write_bytes(b"PAK_HD_TEXTURE_DATA" * 8)
            # macOS Finder resource forks & metadata clutter that must be stripped cleanly
            (src_dir / "__MACOSX" / "core" / "._manifest.json").write_bytes(b"\x00\x05\x16\x07appledouble")
            (src_dir / "core" / "._Sample7zMod.dll").write_bytes(b"\x00\x05\x16\x07appledouble")
            (src_dir / "core" / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
            (src_dir / "._root_fork").write_bytes(b"\x00\x05\x16\x07appledouble")

            archive_7z = root / "Sample7zMod.7z"
            with py7zr.SevenZipFile(archive_7z, mode="w") as szf:
                for item in sorted(src_dir.rglob("*")):
                    if item.is_file():
                        szf.write(item, item.relative_to(src_dir).as_posix())

            summary = inspect_mod_archive(archive_7z)
            self.assertEqual(summary["format"], "7z")
            self.assertTrue(summary["has_fomod"])
            self.assertEqual(summary["file_count"], 4)
            for member in summary["members"]:
                self.assertNotIn("__MACOSX", member)
                self.assertFalse(member.endswith(".DS_Store"))
                self.assertFalse(Path(member).name.startswith("._"))

            loaded_xml = read_fomod_xml_from_archive(archive_7z)
            self.assertIn("Sample 7z FOMOD", loaded_xml)
            planned = plan_fomod_install(loaded_xml, summary["members"])
            dests = [dst for _src, dst in planned]
            self.assertIn("Mods/Sample7zMod/manifest.json", dests)
            self.assertIn("Mods/Sample7zMod/Sample7zMod.dll", dests)
            self.assertIn("Mods/Sample7zMod/hd_pack.pak", dests)
            self.assertEqual(len(planned), 3)

            stage_dir = root / "staged_7z"
            extracted = extract_mod_archive_to_staging(archive_7z, stage_dir)
            self.assertEqual(len(extracted), 4)
            all_on_disk = [p.relative_to(stage_dir).as_posix() for p in stage_dir.rglob("*") if p.exists()]
            for rel_disk in all_on_disk:
                self.assertNotIn("__MACOSX", rel_disk)
                self.assertFalse(rel_disk.endswith(".DS_Store"))
                self.assertFalse(Path(rel_disk).name.startswith("._"))

            # Enforce max_bytes cap prior to extraction
            with self.assertRaises(SafetyViolationError):
                inspect_mod_archive(archive_7z, max_bytes=32)
            with self.assertRaises(SafetyViolationError):
                extract_mod_archive_to_staging(archive_7z, root / "over_cap", max_bytes=32)

            # Reject symlinks inside .7z archives via py7zr
            tar_exe = "/usr/bin/tar" if Path("/usr/bin/tar").is_file() else ""
            used_tar_7z = False
            if tar_exe:
                ver_proc = subprocess.run(
                    [tar_exe, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                if "bsdtar" in f"{ver_proc.stdout} {ver_proc.stderr}".lower():
                    sym_src = root / "sym_src"
                    sym_src.mkdir()
                    (sym_src / "evil_link.dll").symlink_to("../outside_target")
                    sym_7z = root / "symlink_mod.7z"
                    subprocess.run(
                        [tar_exe, "--format", "7zip", "-cf", str(sym_7z), "-C", str(sym_src), "evil_link.dll"],
                        check=True,
                    )
                    with self.assertRaises(SafetyViolationError):
                        inspect_mod_archive(sym_7z)
                    used_tar_7z = True
            if not used_tar_7z:
                sym_info = mock.Mock()
                sym_info.filename = "EvilMod/evil_link.dll"
                sym_info.is_symlink = True
                sym_info.is_junction = False
                sym_info.is_directory = False
                sym_info.uncompressed = 0
                sym_szf = mock.MagicMock()
                sym_szf.__enter__.return_value.list.return_value = [sym_info]
                with (
                    mock.patch("py7zr.SevenZipFile", return_value=sym_szf),
                    self.assertRaises(SafetyViolationError),
                ):
                    inspect_mod_archive(archive_7z)

            # Reject Zip-Slip '../' traversal inside .7z headers via py7zr inspection
            fake_info = mock.Mock()
            fake_info.filename = "../escaped.dll"
            fake_info.is_symlink = False
            fake_info.is_junction = False
            fake_info.is_directory = False
            fake_info.uncompressed = 16
            fake_szf = mock.MagicMock()
            fake_szf.__enter__.return_value.list.return_value = [fake_info]
            with (
                mock.patch("py7zr.SevenZipFile", return_value=fake_szf),
                self.assertRaises(SafetyViolationError),
            ):
                inspect_mod_archive(archive_7z)

    def test_segno_qr_matrix_pairing_svg_and_stdlib_fallback(self) -> None:
        uri = build_pairing_uri(
            device_id="handheld-01",
            role="handheld",
            device_name="ROG Ally X",
            spki_sha256_b64url="A" * 43,
            pairing_token="pairing-token-v01-demo",
            endpoints=["https://192.168.1.42:8766", "https://100.64.0.42:8766"],
        )
        matrix = encode_qr_matrix(uri)
        expected_qr = segno.make(uri.encode("utf-8"), error="l", micro=False)
        expected_matrix = [[bool(cell) for cell in row] for row in expected_qr.matrix]
        self.assertEqual(matrix, expected_matrix)
        self.assertGreaterEqual(len(matrix), 21)
        self.assertEqual(len(matrix), len(matrix[0]))

        qr_svg = render_qr_svg(uri)
        qr_root = ET.fromstring(qr_svg)
        self.assertTrue(qr_root.tag.endswith("svg"))

        with tempfile.TemporaryDirectory() as tmp:
            pm = PairingManager(
                devices_path=Path(tmp) / "paired_devices.json",
                device_name="ROG Ally X",
                role="handheld",
            )
            session = pm.start_pairing(
                spki_sha256_b64url="A" * 43,
                endpoints=["https://192.168.1.42:8766"],
            )
            card_svg = render_pairing_card_svg(session)
            card_root = ET.fromstring(card_svg)
            self.assertTrue(card_root.tag.endswith("svg"))
            self.assertIn(session.manual_code, card_svg)

        # Verify stdlib QR encoder fallback when segno is absent
        with mock.patch.dict(sys.modules, {"segno": None}):
            fallback_matrix = encode_qr_matrix(uri)
            self.assertGreaterEqual(len(fallback_matrix), 21)
            self.assertEqual(len(fallback_matrix), len(fallback_matrix[0]))
            fallback_svg = render_qr_svg(uri)
            self.assertTrue(ET.fromstring(fallback_svg).tag.endswith("svg"))

    def test_macos_app_bundle_builder_nxm_plist_and_launcher(self) -> None:
        install_cmd = REPO_ROOT / "launchers" / "Install Mac App.command"
        self.assertTrue(install_cmd.is_file())
        if sys.platform != "win32":
            mode = stat.S_IMODE(install_cmd.stat().st_mode)
            self.assertEqual(mode & 0o111, 0o111)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "apps"
            res = build_macos_app_bundle(
                out_dir,
                repo_root=REPO_ROOT,
                stage_dmg_folder=True,
                register_launch_services=False,
            )
            self.assertTrue(res["ok"])
            app_dir = Path(res["app_path"])
            self.assertEqual(app_dir.name, APP_NAME)
            self.assertTrue(app_dir.is_dir())
            self.assertTrue((out_dir / "dmg_staging" / APP_NAME).is_dir())

            plist_data = plistlib.loads((app_dir / "Contents" / "Info.plist").read_bytes())
            self.assertEqual(plist_data["CFBundleIdentifier"], BUNDLE_ID)
            self.assertEqual(plist_data["CFBundleShortVersionString"], ally_companion.__version__)
            # The app cannot receive links from macOS. The helper app made by "Turn On" can.
            self.assertNotIn("CFBundleURLTypes", plist_data)

            icns_bytes = (app_dir / "Contents" / "Resources" / "AllyCompanion.icns").read_bytes()
            png_bytes = (app_dir / "Contents" / "Resources" / "AllyCompanion.png").read_bytes()
            self.assertEqual(icns_bytes[:4], b"icns")
            self.assertEqual(png_bytes[:8], b"\x89PNG\r\n\x1a\n")
            self.assertTrue((app_dir / "Contents" / "Resources" / "app" / "THIRD_PARTY_NOTICES.md").is_file())
            self.assertFalse((app_dir / "Contents" / "Resources" / "app" / "scripts").exists())

            # Verify CLI subcommand ally-companion install-mac-app
            cli_dir = Path(tmp) / "cli_apps"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = ally_cli_main(["install-mac-app", "--output", str(cli_dir)])
            self.assertEqual(rc, 0)
            self.assertTrue((cli_dir / APP_NAME / "Contents" / "Info.plist").is_file())

    @unittest.skipUnless(sys.platform == "darwin", "macOS osacompile droplet registration runs on darwin")
    def test_macos_native_register_nxm_bridge_droplet_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            apps_dir = Path(tmp) / "Applications"
            cfg = CompanionConfig(mode="remote_ssh", host="handheld")

            reg_res = run_capability_setup_action(
                None,
                cfg,
                capability_id="mods",
                action_id="register_nxm_bridge",
                params={"macos_apps_dir": str(apps_dir)},
            )
            self.assertTrue(reg_res["ok"])
            self.assertTrue(cfg.nxm_handler_registered)

            droplet = apps_dir / "Ally Companion NXM Handler.app"
            plist_path = droplet / "Contents" / "Info.plist"
            self.assertTrue(plist_path.is_file())

            plist_data = plistlib.loads(plist_path.read_bytes())
            self.assertEqual(plist_data["CFBundleIdentifier"], "org.opensource.ally-companion.nxm")
            self.assertIs(plist_data["LSBackgroundOnly"], True)
            schemes = [
                s
                for entry in plist_data.get("CFBundleURLTypes", [])
                for s in entry.get("CFBundleURLSchemes", [])
            ]
            self.assertIn("nxm", schemes)

            lint = subprocess.run(
                ["/usr/bin/plutil", "-lint", str(plist_path)],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertEqual(lint.returncode, 0, lint.stderr)

            if Path("/usr/bin/codesign").is_file():
                verify = subprocess.run(
                    ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(droplet)],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(verify.returncode, 0, verify.stderr)

            unreg_res = run_capability_setup_action(
                None,
                cfg,
                capability_id="mods",
                action_id="register_nxm_bridge",
                params={"unregister": True, "macos_apps_dir": str(apps_dir)},
            )
            self.assertTrue(unreg_res["ok"])
            self.assertFalse(cfg.nxm_handler_registered)
            self.assertFalse(droplet.exists())

    def test_non_windows_local_handheld_mode_guard_and_setup_install_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "cfg"
            ssh_dir = root / "ssh"
            mac_out_dir = root / "MacApps"

            with (
                mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(cfg_dir)}),
                mock.patch("ally_companion.web.server._can_host_run_local_handheld_mode", return_value=False),
                mock.patch("ally_companion.pairing_wizard.sys.platform", "darwin"),
                mock.patch("ally_companion.pairing_wizard._host_os_label", return_value="macOS"),
            ):
                server, state = create_server(
                    port=0,
                    demo=True,
                    cfg=CompanionConfig(mode="remote_ssh", host="handheld"),
                    ssh_dir=ssh_dir,
                )
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base_url = f"http://127.0.0.1:{state.port}"

                def _req(method: str, ep: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
                    headers = {
                        "Origin": base_url,
                        "Referer": f"{base_url}/",
                        "X-Ally-Token": state.token,
                    }
                    raw_data = None
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                        raw_data = json.dumps(body).encode("utf-8")
                    request = urllib.request.Request(
                        f"{base_url}{ep}",
                        data=raw_data,
                        headers=headers,
                        method=method,
                    )
                    try:
                        with urllib.request.urlopen(request, timeout=60) as resp:
                            return int(resp.status), json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as exc:
                        return int(exc.code), json.loads(exc.read().decode("utf-8"))

                try:
                    st_pre, pre_payload = _req("GET", "/api/setup/preflight")
                    self.assertEqual(st_pre, 200)
                    pre_obj = pre_payload.get("preflight", pre_payload)
                    self.assertFalse(pre_obj["can_run_local_handheld_mode"])

                    # Reject switching non-Windows host into local_handheld via POST /api/config
                    st_bad_cfg, bad_cfg = _req("POST", "/api/config", {"mode": "local_handheld"})
                    self.assertEqual(st_bad_cfg, 400)
                    self.assertIn("Windows handheld", bad_cfg.get("error", ""))

                    # Reject upserting a local_handheld device profile on non-Windows host
                    st_bad_dev, bad_dev = _req(
                        "POST",
                        "/api/devices/upsert",
                        {"label": "Mac Self", "mode": "local_handheld"},
                    )
                    self.assertEqual(st_bad_dev, 400)
                    self.assertIn("Windows handheld", bad_dev.get("error", ""))

                    # Paired SSH configuration succeeds cleanly
                    st_ok_cfg, ok_cfg = _req(
                        "POST",
                        "/api/config",
                        {"mode": "remote_ssh", "host": "192.168.1.77", "ssh_user": "player"},
                    )
                    self.assertEqual(st_ok_cfg, 200)
                    self.assertEqual(ok_cfg["config"]["mode"], "remote_ssh")

                    if sys.platform == "darwin":
                        st_mac, mac_payload = _req(
                            "POST",
                            "/api/setup/install-mac-app",
                            {"output_dir": str(mac_out_dir), "register_launch_services": False},
                        )
                        self.assertEqual(st_mac, 200, mac_payload)
                        self.assertTrue((mac_out_dir / APP_NAME / "Contents" / "Info.plist").is_file())
                finally:
                    server.shutdown()
                    server.server_close()
                    state.cleanup()


if __name__ == "__main__":
    unittest.main()
