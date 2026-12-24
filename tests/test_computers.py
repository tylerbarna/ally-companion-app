"""Several computers for one handheld: a list with names, and taking one away without cutting off the others."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ally_companion.config import CompanionConfig, save_config
from ally_companion.features import computers
from ally_companion.pairing_wizard import compute_pubkey_fingerprint
from ally_companion.safety import SafetyViolationError
from ally_companion.sync import record_local_mutation, sync_bidirectional_state
from ally_companion.transport.base import CommandResult
from ally_companion.web.server import create_server
from ally_companion.web.ui import render_console_html


def a_key(number: int, comment: str) -> str:
    raw = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes([number]) * 32
    return f"ssh-ed25519 {base64.b64encode(raw).decode()} {comment}"


class Handheld:
    """Runs the handheld's part for real, in a folder of its own."""

    mode_name = "remote_ssh"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.ssh = root / "ProgramData" / "ssh"
        self.home = root / "home"
        self.ssh.mkdir(parents=True)
        self.home.mkdir()
        self.keys = self.ssh / "administrators_authorized_keys"

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ALLY_COMPANION_")}
        env.update(ProgramData=str(self.root / "ProgramData"), HOME=str(self.home), USERPROFILE=str(self.home))
        done = subprocess.run(
            [sys.executable, "-B", "-"], input=script, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90, check=False
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)


class ComputersTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.handheld = Handheld(self.root / "handheld")
        self.laptop, self.desktop = a_key(1, "ally-companion-macos"), a_key(2, "ally-companion-windows")
        self.own_key = a_key(3, "alex@workshop")
        self.handheld.keys.write_bytes("".join(k + "\r\n" for k in (self.laptop, self.own_key, self.desktop)).encode())
        self.folders: dict[str, Path] = {}
        self.key_of: dict[str, str] = {}
        for name, key in (("laptop", self.laptop), ("desktop", self.desktop)):
            self.folders[name] = self.root / name
            self.folders[name].mkdir()
            private = self.folders[name] / "id_ed25519_ally_companion"
            private.write_text("made up", encoding="utf-8")
            private.with_name(private.name + ".pub").write_text(key + "\n", encoding="utf-8")
            self.key_of[name] = str(private)

    def _list(self, who: str) -> dict[str, dict[str, Any]]:
        with unittest.mock.patch.object(computers, "this_computers_name", return_value=who.title()):
            found = computers.list_computers(self.handheld, ssh_key=self.key_of[who])["computers"]
        return {one["fingerprint"]: one for one in found}

    def test_each_computer_leaves_its_name_and_sees_the_other(self) -> None:
        self._list("laptop")
        seen = self._list("desktop")
        laptop, desktop = seen[compute_pubkey_fingerprint(self.laptop)], seen[compute_pubkey_fingerprint(self.desktop)]
        self.assertEqual((laptop["name"], laptop["this_one"], laptop["can_remove"]), ("Laptop", False, True))
        self.assertEqual((desktop["name"], desktop["this_one"], desktop["can_remove"]), ("Desktop", True, False))
        other = seen[compute_pubkey_fingerprint(self.own_key)]
        self.assertEqual((other["name"], other["from_app"], other["comment"]), ("", False, "alex@workshop"))
        self.assertFalse(other["can_remove"])
        with self.assertRaisesRegex(SafetyViolationError, "did not add this one"):
            computers.remove_computer(self.handheld, other["fingerprint"], ssh_key=self.key_of["desktop"])
        self.assertIn("alex@workshop", self.handheld.keys.read_text(encoding="utf-8"))

    def test_taking_the_laptop_away_leaves_the_others(self) -> None:
        before = self.handheld.keys.stat().st_ino
        computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=self.key_of["desktop"])
        self.assertEqual(self.handheld.keys.read_bytes().decode(), f"{self.own_key}\r\n{self.desktop}\r\n")
        self.assertEqual(self.handheld.keys.stat().st_ino, before, "a new file would have other permissions")
        with self.assertRaisesRegex(SafetyViolationError, "not in the list any more"):
            computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=self.key_of["desktop"])

    def test_no_computer_can_cut_itself_off(self) -> None:
        before = self.handheld.keys.read_bytes()
        with self.assertRaisesRegex(SafetyViolationError, "the computer you are using"):
            computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=self.key_of["laptop"])
        nobody, new = self.root / "gone", self.root / "new"
        new.write_text("made up", encoding="utf-8")
        new.with_name("new.pub").write_text(a_key(8, "new"), encoding="utf-8")  # not on the handheld's list
        for key in ("", str(nobody), str(new)):
            listed = computers.list_computers(self.handheld, ssh_key=key)["computers"]
            self.assertEqual([(one["can_remove"], one["this_one"]) for one in listed], [(False, False)] * 3)
            with self.assertRaisesRegex(SafetyViolationError, "which key belongs to this computer"):
                computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=key)
        for wrong in ("", "SHA256:short", "x' ; rm"):
            with self.assertRaises(SafetyViolationError):
                computers.remove_computer(self.handheld, wrong, ssh_key=self.key_of["laptop"])
        self.assertEqual(self.handheld.keys.read_bytes(), before)

    def test_two_computers_share_the_settings_and_neither_loses_any(self) -> None:
        def computer(name: str, **settings: Any) -> tuple[CompanionConfig, Path]:
            cfg = CompanionConfig(mode="remote_ssh", host="192.0.2.7", ssh_user="Player", ssh_key=self.key_of[name], **settings)
            save_config(cfg, self.folders[name] / "config.json")
            return cfg, self.folders[name]

        def sync(one: tuple[CompanionConfig, Path]) -> None:
            sync_bidirectional_state(self.handheld, cfg=one[0], config_directory=one[1])

        def hide(one: tuple[CompanionConfig, Path], game: str) -> None:
            record_local_mutation(one[0], excluded_game_changes={game: True}, config_directory=one[1])

        def names() -> dict[str, Any]:
            return dict(json.loads((self.handheld.home / ".ally-companion" / "computers.json").read_text(encoding="utf-8")))

        laptop = computer("laptop", data_root="D:\\Mine", excluded_games=["Halo"], hidden_features=["mods"])
        sync(laptop)
        first = names()[compute_pubkey_fingerprint(self.laptop)]["last_seen"]
        self.assertAlmostEqual(first, time.time(), delta=60)
        # Its settings file is newer, and one thing was already chosen there. The settings in use still count.
        desktop = computer("desktop", data_root="D:\\Other")
        sync(desktop)
        self.assertEqual(set(names()), {compute_pubkey_fingerprint(self.laptop), compute_pubkey_fingerprint(self.desktop)})
        self.assertEqual(names()[compute_pubkey_fingerprint(self.laptop)]["last_seen"], first)
        self.assertEqual((desktop[0].data_root, desktop[0].excluded_games, desktop[0].hidden_features), ("D:\\Mine", ["Halo"], ["mods"]))
        hide(laptop, "Celeste")
        hide(desktop, "Hades")
        for one in (laptop, desktop, laptop):
            sync(one)
        for cfg, _folder in (laptop, desktop):
            self.assertEqual([g.lower() for g in sorted(cfg.excluded_games or [])], ["celeste", "hades", "halo"])
            self.assertEqual(cfg.data_root, "D:\\Mine")

    def test_the_page_shows_and_removes_them(self) -> None:
        cfg = CompanionConfig(mode="remote_ssh", host="192.0.2.7", ssh_key=self.key_of["desktop"], active_device_id="one")
        httpd, state = create_server(port=0, cfg=cfg, transport_override=self.handheld)
        self.addCleanup(httpd.server_close)
        self.addCleanup(state.cleanup)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        def call(path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
            request = urllib.request.Request(
                f"http://127.0.0.1:{state.port}{path}",
                headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
                data=None if body is None else json.dumps(body).encode(),
            )
            with urllib.request.urlopen(request, timeout=60) as answer:
                return dict(json.loads(answer.read()))

        seen = call("/api/computers")
        self.assertEqual([one["this_one"] for one in seen["computers"]].count(True), 1)
        laptop = compute_pubkey_fingerprint(self.laptop)
        before = self.handheld.keys.read_bytes()
        for other in ("two:192.0.2.7", "one:192.0.2.8", None):
            # The list on the page was of another handheld, which can know the same computers.
            with self.assertRaises(urllib.error.HTTPError) as refused:
                call("/api/computers/remove", {"fingerprint": laptop, "device": other})
            self.assertIn("Another handheld was chosen", refused.exception.read().decode())
        self.assertEqual(self.handheld.keys.read_bytes(), before)
        call("/api/computers/remove", {"fingerprint": laptop, "device": seen["device"]})
        self.assertEqual(len(call("/api/computers")["computers"]), 2)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
    def test_the_private_key_counts_and_not_a_file_beside_it(self) -> None:
        key = self.root / "real"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "x", "-f", str(key)], check=True, timeout=60)
        mine = compute_pubkey_fingerprint(Path(f"{key}.pub").read_text(encoding="utf-8"))
        for beside in (self.laptop, None):
            Path(f"{key}.pub").unlink() if beside is None else Path(f"{key}.pub").write_text(beside, encoding="utf-8")
            computers._mark_of.cache_clear()
            self.assertEqual(computers.key_in_use(str(key)), mine)
        with unittest.mock.patch.dict(os.environ, {"WHERE": str(self.root)}):
            self.assertEqual(computers.key_in_use("%WHERE%/real" if os.name == "nt" else "$WHERE/real"), mine)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_the_page_never_shows_the_list_of_another_handheld(self) -> None:
        page = render_console_html("t")
        start = page.index('let computersFor = "";')
        code = page[start:page.index('document.getElementById("refreshComputersBtn")', start)]
        js = """
const parts = {}; const el = (id) => parts[id] ||= {hidden: false, children: [], set innerHTML(t) { this.text = t; this.children = t ? [1] : []; }, get innerHTML() { return this.text || ""; }};
const document = {getElementById: el}; const esc = String, fmtAgo = String, waiting = (t) => t;
let isConnected = true, stateCache, asked = 0, answers = [];
const api = () => { asked += 1; return new Promise((ok, no) => answers.push({ok, no})); };
const on = (host) => { stateCache = {mode: "remote_ssh", config: {active_device_id: "", host}}; };
const list = (host, name) => ({device: ":" + host, computers: [{fingerprint: "f", name, from_app: true, can_remove: true, comment: ""}]});
const rest = () => new Promise((done) => setTimeout(done, 5));
""" + code + """
(async () => {
  const out = {}; const shown = () => el("computersBox").innerHTML;
  on("a"); showComputers(); on("b"); showComputers();
  answers[1].ok(list("b", "Of B")); await rest(); answers[0].ok(list("a", "Of A")); await rest();
  out.late = shown().includes("Of B") && !shown().includes("Of A") && shown().includes('data-device=":b"');
  showComputers(); out.askedOnce = asked === 2;
  on("c"); showComputers(); out.oldListGone = !shown().includes("Of B");
  answers[2].ok(list("b", "Of B")); await rest(); out.wrongDevice = !shown().includes("Of B");
  showComputers(); answers[3].no(new Error("asleep")); await rest(); out.error = shown().includes("asleep");
  showComputers(); answers[4].ok(list("c", "Of C")); await rest(); out.again = shown().includes("Of C");
  isConnected = false; showComputers(); out.offline = el("computersCard").hidden;
  isConnected = true; showComputers(); out.back = !el("computersCard").hidden && asked === 6;
  console.log(JSON.stringify(out));
})();
"""
        done = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=90, check=False)
        self.assertEqual({k for k, ok in json.loads(done.stdout or "{}").items() if ok},
                         {"late", "askedOnce", "oldListGone", "wrongDevice", "error", "again", "offline", "back"}, done.stdout + done.stderr)

    def test_nothing_is_removed_while_the_other_computer_is_at_work(self) -> None:
        from ally_companion.device_lock import device_operation
        from ally_companion.locks import OperationLockedError

        before = self.handheld.keys.read_bytes()
        with device_operation(self.handheld, "saves.restore"), self.assertRaises(OperationLockedError):
            computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=self.key_of["desktop"])
        self.assertEqual(self.handheld.keys.read_bytes(), before)

    def test_a_write_that_stops_halfway_is_taken_back(self) -> None:
        before = self.handheld.keys.read_bytes()
        whole = computers._REMOTE
        broken = whole.replace("            fh.write(content)\n", "            fh.write(content if content == before else content[:-9])\n")
        self.assertNotEqual(whole, broken)
        with unittest.mock.patch.object(computers, "_REMOTE", broken), self.assertRaisesRegex(SafetyViolationError, "nothing was removed"):
            computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=self.key_of["desktop"])
        self.assertEqual(self.handheld.keys.read_bytes(), before)

    def test_a_key_that_only_setup_remembers_can_be_removed(self) -> None:
        mark = compute_pubkey_fingerprint(self.own_key)
        (self.handheld.ssh / "ally_companion_ssh_state.json").write_text(json.dumps({"added_public_keys": [self.own_key]}), encoding="utf-8-sig")
        self.assertTrue(self._list("desktop")[mark]["can_remove"])
        computers.remove_computer(self.handheld, mark, ssh_key=self.key_of["desktop"])
        self.assertNotIn(b"alex@workshop", self.handheld.keys.read_bytes())

    def test_a_note_is_no_computer(self) -> None:
        # The own key only stands in a note, so taking the other one away would leave nobody.
        self.handheld.keys.write_bytes(f"# {self.desktop}\n{self.laptop}\n".encode())
        self.assertEqual(list(self._list("desktop")), [compute_pubkey_fingerprint(self.laptop)])
        with self.assertRaisesRegex(SafetyViolationError, "which key belongs to this computer"):
            computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=self.key_of["desktop"])

    def test_strange_lines_and_a_missing_list_do_no_harm(self) -> None:
        job = f'restrict,command="run ssh-add now \\"x\\"" {a_key(9, "nightly job")}'
        hidden = a_key(7, "hidden")
        odd = f"\ufeff# a note\r\n{job}\nssh-ed25519 not-a-key broken\r\n\n".encode()
        odd += f"{self.own_key} \u2028{hidden}\r\n".encode() + b"ssh-ed25519 " + a_key(6, "x").split()[1].encode() + b" caf\xe9\r\n"
        self.handheld.keys.write_bytes(odd + (self.laptop + "\r\n" + self.desktop).encode())
        seen = self._list("desktop")
        self.assertEqual(len(seen), 5)
        self.assertEqual(seen[compute_pubkey_fingerprint(a_key(9, ""))]["comment"], "nightly job")
        self.assertNotIn(compute_pubkey_fingerprint(hidden), seen)
        computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=self.key_of["desktop"])
        self.assertEqual(self.handheld.keys.read_bytes(), odd + self.desktop.encode())
        self.handheld.keys.unlink()
        self.assertEqual(self._list("desktop"), {})

    def test_a_name_cannot_break_the_file_and_leaves_with_its_computer(self) -> None:
        computers.this_computers_name.cache_clear()
        self.addCleanup(computers.this_computers_name.cache_clear)
        with unittest.mock.patch.object(computers.platform, "node", return_value="Al\x00ex\n's PC" + "x" * 99), \
                unittest.mock.patch.object(computers.sys, "platform", "win32"):
            self.assertLessEqual(len(computers.this_computers_name()), 60)
            self.assertNotRegex(computers.this_computers_name(), r"[\x00-\x1f]")
        self._list("laptop")
        self._list("desktop")
        computers.remove_computer(self.handheld, compute_pubkey_fingerprint(self.laptop), ssh_key=self.key_of["desktop"])
        self._list("desktop")
        names = json.loads((self.handheld.home / ".ally-companion" / "computers.json").read_text(encoding="utf-8"))
        self.assertEqual([one["name"] for one in names.values()], ["Desktop"])


if __name__ == "__main__":
    unittest.main()
