"""What someone new meets first: setup that was stopped halfway, Preview Mode, and pairing with a PIN."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion import safety
from ally_companion.config import CompanionConfig, load_config, save_config
from ally_companion.web import ui
from ally_companion.web.server import create_server

ROOT = Path(__file__).resolve().parents[1]
PIN_LINES = (
    'cd "$env:LOCALAPPDATA\\AllyCompanion\\app\\src"',
    "py -3 -m pip install cryptography",
    "py -3 -m ally_companion pair-host",
)


def _function(html: str, start: str) -> str:
    at = html.index(start)
    return html[at : html.index("\n}\n", at) + 3]


@unittest.skipUnless(shutil.which("node"), "needs Node")
class UnfinishedSetupTests(unittest.TestCase):
    def _run(self, js: str) -> Any:
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_an_address_alone_is_not_a_finished_setup(self) -> None:
        html = ui.render_console_html("t")
        off = {"ok": False}
        remote = {"mode": "remote_ssh", "host": "192.168.1.45"}
        cases = [
            ({"mode": "remote_ssh", "config": {"mode": "remote_ssh"}, "connection": off}, True),
            ({"mode": "remote_ssh", "config": remote, "connection": off}, True),
            ({"mode": "remote_ssh", "config": remote, "connection": off, "is_offline_cache": True}, False),
            ({"mode": "remote_ssh", "config": remote, "connection": {"ok": True}}, False),
            ({"mode": "local_handheld", "config": {"mode": "local_handheld"}, "connection": off}, False),
            ({"mode": "demo", "config": {}}, False),
        ]
        js = (
            _function(html, "function nothingReadYet")
            + _function(html, "function setupUnfinished")
            + f"console.log(JSON.stringify({json.dumps([c for c, _ in cases])}.map(setupUnfinished)))"
        )
        self.assertEqual(self._run(js), [want for _, want in cases])

    def test_the_wizard_goes_on_where_it_stopped(self) -> None:
        html = ui.render_console_html("t")
        js = (
            """
const els = {};
const document = {getElementById: (id) => els[id] ||= {}, querySelectorAll: () => []};
const setupDlg = {showModal() {}}; const syncHostPlatformModeControls = () => {}; const renderWizardStep = () => {};
const loadPreflightIntoWizard = () => {}; const preflightCache = null; const hostCanRunLocalHandheld = true;
let wizardStep = 0, wizardChosenMode = "", stateCache = null;
"""
            + _function(html, "function nothingReadYet")
            + _function(html, "function setupUnfinished")
            + _function(html, "function openWizard")
            + """
const step = (s) => { stateCache = s; openWizard(); return [wizardStep, els.cfgHost.value]; };
const off = {ok: false};
console.log(JSON.stringify([
  step({mode: "remote_ssh", config: {mode: "remote_ssh"}, connection: off}),
  step({mode: "remote_ssh", config: {mode: "remote_ssh", host: "192.168.1.45"}, connection: off}),
  step({mode: "remote_ssh", config: {mode: "remote_ssh", host: "192.168.1.45"}, connection: {ok: true}}),
  step({mode: "local_handheld", config: {mode: "local_handheld"}, connection: off}),
]));
"""
        )
        self.assertEqual(self._run(js), [[1, ""], [2, "192.168.1.45"], [1, "192.168.1.45"], [1, ""]])


class FirstReadingTests(unittest.TestCase):
    def test_the_wizard_says_why_next_step_has_to_wait(self) -> None:
        saving = _function(ui.render_console_html("t"), "async function saveWizardConfigAndTest")
        said, waited, gone = (saving.index(x) for x in ("The first time can take a minute", "await refreshed", "?.remove()"))
        self.assertLess(said, waited)
        self.assertLess(waited, gone)


class PreviewModeKeepsNothingTests(unittest.TestCase):
    """Someone who already has a handheld must be able to try every button in Preview Mode."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"HOME": tmp.name, "USERPROFILE": tmp.name, "ALLY_COMPANION_CONFIG_DIR": str(Path(tmp.name) / "cfg")}
        patched = mock.patch.dict(os.environ, env)
        patched.start()
        self.addCleanup(patched.stop)
        cfg = CompanionConfig(nexus_api_key="made-up")
        cfg.upsert_device(device_id="d1", name="Mine", mode="remote_ssh", host="192.0.2.7", ssh_user="player", activate=True)
        save_config(cfg)
        self.file = Path(tmp.name) / "cfg" / "config.json"
        self.before = self.file.read_text(encoding="utf-8")

    def _serve(self, *, demo: bool) -> Any:
        server, self.state = create_server(port=0, demo=demo, cfg=load_config())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.state.cleanup)
        return server

    def _post(self, path: str, body: dict[str, Any]) -> int:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}{path}",
            data=json.dumps(body).encode(),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return int(res.status)
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code

    def test_the_next_click_works_right_after_the_answer(self) -> None:
        self._serve(demo=True)
        give_back = self.state.lock_manager.release

        def slowly(lease: Any = None) -> None:
            time.sleep(0.3)  # as on a busy computer
            give_back(lease)

        with mock.patch.object(self.state.lock_manager, "release", slowly):
            said = [self._post("/api/startup/toggle", {"name": "Discord", "enabled": on}) for on in (False, True)]
        self.assertEqual(said, [200, 200])
        with self.state.lock_manager.acquire("saves.backup", holder="test"):
            self.assertEqual(self._post("/api/startup/toggle", {"name": "Discord", "enabled": False}), 409)

    def test_nothing_tried_in_preview_mode_reaches_the_real_settings(self) -> None:
        for from_the_start in (False, True):
            with self.subTest(from_the_start=from_the_start):
                self._serve(demo=from_the_start)
                self.assertEqual(self._post("/api/setup/demo-mode", {"enabled": True}), 200)
                for path, body in (
                    ("/api/config", {"clear_nexus_key": True}),
                    ("/api/config", {"hidden_features": ["mods"], "host": "192.0.2.99"}),
                    ("/api/mods/exclude", {"name": "Stardew Valley"}),
                    ("/api/mods/custom-add", {"name": "X", "install_dir": r"D:\Games\X"}),
                    ("/api/devices/remove", {"device_id": "d1"}),
                ):
                    self.assertEqual(self._post(path, body), 200, path)
                self.assertEqual(self.state.config.devices, [])  # trying it does show an effect
                self.assertEqual(self.file.read_text(encoding="utf-8"), self.before)
                self.assertEqual(self._post("/api/setup/demo-mode", {"enabled": False}), 200)
                self.assertEqual((self.state.config.host, self.state.config.nexus_api_key), ("192.0.2.7", "made-up"))
                self.assertEqual(self._post("/api/mods/exclude", {"name": "Real choice"}), 200)
                self.assertEqual(load_config().excluded_games, ["Real choice"])
                save_config(self.state.config)
                self.file.write_text(self.before, encoding="utf-8")

    def test_work_that_ends_after_preview_mode_was_switched_stays_on_its_own_side(self) -> None:
        self._serve(demo=False)
        for starts_in_preview in (True, False):
            with self.subTest(starts_in_preview=starts_in_preview):
                self.state.set_preview(starts_in_preview)

                def work(cfg: CompanionConfig, side: bool = starts_in_preview) -> None:
                    self.state.set_preview(not side)
                    cfg.pc_streaming_host = f"practice {side}"

                self.state.update_config(work)
                self.state.set_preview(False)
                self.assertEqual(self.state.config.pc_streaming_host, "" if starts_in_preview else "practice False")

    def test_choosing_or_adding_a_real_handheld_leaves_preview_mode(self) -> None:
        self._serve(demo=False)
        self._post("/api/setup/demo-mode", {"enabled": True})
        self._post("/api/config", {"clear_nexus_key": True})
        self.assertEqual(self._post("/api/devices/select", {"device_id": "not there"}), 400)
        self.assertTrue(self.state.demo_mode, "a wrong choice must leave Preview Mode as it is")
        self.assertEqual(self._post("/api/devices/select", {"device_id": "d1"}), 200)
        self.assertFalse(self.state.demo_mode)
        self._post("/api/setup/demo-mode", {"enabled": True})
        self.assertEqual(self._post("/api/devices/upsert", {"id": "d2", "name": "Two", "host": "192.0.2.8"}), 200)
        self.assertFalse(self.state.demo_mode)
        now = load_config()
        self.assertEqual([d["id"] for d in now.get_devices()], ["d1", "d2"])
        self.assertEqual(now.nexus_api_key, "made-up")

    def test_the_phones_paired_for_real_are_set_aside(self) -> None:
        self._serve(demo=False)
        real, listener = object(), mock.Mock()
        self.state._mobile_pairing_mgr, self.state._mobile_tls_server = real, listener
        self.state.set_preview(True)
        self.assertIsNone(self.state._mobile_pairing_mgr)
        self.state.set_preview(False)
        self.assertIs(self.state._mobile_pairing_mgr, real)
        self.assertIs(self.state._mobile_tls_server, listener)
        listener.shutdown.assert_not_called()


class PreviewModeTests(unittest.TestCase):
    def test_the_handheld_itself_is_not_offered_an_update_of_the_handheld(self) -> None:
        html = ui.render_console_html("t")
        self.assertIn('getElementById("wizDeployLocalAppBtn").hidden = wizardChosenMode === "local_handheld"', html)

    def test_there_is_a_way_out_and_no_jump_to_the_sample_mod(self) -> None:
        html = ui.render_console_html("t")
        self.assertIn('id="leavePreviewBtn"', html)
        self.assertIn('getElementById("previewBanner").hidden = data.mode !== "demo"', html)
        self.assertIn("fresh.length && !nexusLinks.preview", html)


class PinPairingTextTests(unittest.TestCase):
    def test_the_command_works_with_the_copy_the_pairing_file_installs(self) -> None:
        # Nothing puts an "ally-companion" command on a handheld, so the texts must not ask for it.
        from ally_companion import pairing_wizard

        installer = pairing_wizard._build_local_app_install_ps1("1.0.0", "0" * 64)
        self.assertRegex(installer, r"Join-Path \$env:LOCALAPPDATA 'AllyCompanion'")
        for name, text in {
            "wizard": ui.render_console_html("t"),
            "guide": (ROOT / "docs/GETTING_STARTED.md").read_text(encoding="utf-8"),
        }.items():
            with self.subTest(name):
                for line in PIN_LINES:
                    self.assertIn(line, text)
                self.assertIsNone(re.search(r"(?<!-m )ally-companion pair-host", text))


class MissingPartTests(unittest.TestCase):
    def test_the_mac_app_is_not_told_to_run_a_file_it_never_had(self) -> None:
        with mock.patch.object(safety.sys, "platform", "darwin"):
            with mock.patch.object(
                safety, "__file__", "/Applications/Ally Companion.app/Contents/Resources/src/ally_companion/safety.py"
            ):
                self.assertNotIn("Install Mac App", safety.pairing_part_missing())
                self.assertIn("choose Download", safety.pairing_part_missing())
            with mock.patch.object(safety, "__file__", "/tmp/src/ally_companion/safety.py"):
                self.assertIn("Install Mac App", safety.pairing_part_missing())


if __name__ == "__main__":
    unittest.main()
