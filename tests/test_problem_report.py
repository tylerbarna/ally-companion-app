"""A problem report is public, so nothing about the person may be in it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from threading import Thread
from unittest import mock

from ally_companion import __version__
from ally_companion.config import CompanionConfig
from ally_companion.problem_report import (
    build_problem_report,
    form_answers,
    without_private_details,
)
from ally_companion.web.server import create_server
from ally_companion.web.ui import render_console_html


class ProblemReportTests(unittest.TestCase):
    def test_private_details_are_taken_out(self) -> None:
        private = {
            r"C:\Users\Player One\AppData\Local\x.log": "One",
            "/Users/player/Library/x and /home/player/x": "player",
            "robin@192.168.1.45: Permission denied (publickey)": "192.168.1.45",
            "[fe80::1c2:3ff:fe4a:5b6c]:22 refused": "fe80",
            "no answer from 100.64.0.7:22": "100.64",
            "wake 3C-7C-3F-12-34-56 or 3c:7c:3f:12:34:56": "12",
            "write to robin.example@mail.example.org": "mail.example",
            "could not find robins-mac.local": "robins",
            "could not find ally.tailnet.ts.net": "tailnet",
            "key ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGmade": "AAAA",
            "the key is SHA256:q7Yt0madeUpFingerprint0123456789": "q7Yt0",
            r"D:\Steam\userdata\123456789\remote and 76561190000000001": "56",
            "nxm://stardewvalley/mods/1/files/2?key=abc&expires=3&user_id=4": "abc",
            "https://example.org/get?token=abc": "abc",
            "the key 9f86d081884c7d659a2feaa0c55ad015 is wrong": "9f86",
            "save_76561198000000001.sav": "7656",
            "[U:1:52000001] and STEAM_0:1:26000001 and xuid 2535400000000001": "0000",
            "2001:db8::5: Connection refused": "db8",
            "::ffff:192.168.1.5 and 192.168.1.5_22": "192.168",
            "C:\\" + r"Users\O'Example\x.sav": "Example",
            r"\\ROBINS-PC\share\x is gone": "ROBIN",
            "DESKTOP-AB12CD3 and laptop-ab12cd3 refused": "12",
            "rog-ally.fritz.box or ally.localdomain": "ally",
            "ssh-ed25519 AAAAC3Nz robins-laptop": "robin",
        }
        for text, gone in private.items():
            with self.subTest(text):
                self.assertNotIn(gone, without_private_details(text))

    def test_what_helps_stays(self) -> None:
        for text in (
            "Another task is still running: backing up saves. Wait for it to finish, then try again.",
            "WinError 32 at 12:30:45 on 2026-12-23T10:11:12+01:00",
            "Could not reach http://127.0.0.1:8765",
            r"D:\SteamLibrary\steamapps\common\Hades\x.dll is in use",
            "SMAPI-4.1.10-installer.zip has no manifest.json",
            "BIOS: RC72LA.313",
            "Can't open D:\\Games\\Baldur's Gate 3\\x.pak",
            "win-arm64 build 26100",
        ):
            with self.subTest(text):
                self.assertEqual(without_private_details(text), text)

    def test_names_that_the_app_knows_are_taken_out(self) -> None:
        cfg = CompanionConfig(nexus_api_key="made-up")
        cfg.upsert_device(name="Robin's Ally", mode="remote_ssh", host="robinally", ssh_user="robby", activate=True)
        with mock.patch("ally_companion.problem_report.socket.gethostname", return_value="ROBINBOOK.lan"):
            report = build_problem_report(cfg, overview=None, messages=[
                "Robin's Ally did not answer", "ROBINALLY refused robby", "made-up is no key", "robinbook is not known", "Ally Companion stopped",
            ])
        said = report[report.index("What the app said"):]
        for word in ("robin", "robby", "made-up"):
            self.assertNotIn(word, said.lower())
        self.assertIn("- Ally Companion stopped", said)
        self.assertIn("nothing read from it yet", report)

    def test_names_that_only_the_handheld_told_are_taken_out_too(self) -> None:
        cfg = CompanionConfig(host="192.168.1.5")
        cfg.upsert_device(name="Robin\u2019s Ally", mode="remote_ssh", host="192.168.1.5", ssh_user="", activate=True)
        seen = {
            "environment": {"username": "Janet Example", "user_profile": "D:\\People\\jexam"}, "connection": {"hostname": "JANS-ALLY", "ok": True},
            "handheld_profile": {"display_name": "ASUS ROG Ally X (RC72LA)"},
        }
        report = build_problem_report(cfg, overview=seen, messages=[
            r"Access denied for JANS-ALLY\Janet", r"D:\Backup\JanetExample\x.sav is in use", "jexam_backup and Robin's Ally", "robin was here",
        ])
        said = report[report.index("What the app said"):].lower()
        for word in ("jan", "jexam", "robin"):
            self.assertNotIn(word, said)

    def test_the_facts_stay_when_a_handheld_is_named_after_them(self) -> None:
        cfg = CompanionConfig()
        cfg.upsert_device(name="ROG Ally X", mode="remote_ssh", host="192.0.2.7", ssh_user="home", activate=True)
        report = build_problem_report(cfg, overview={
            "handheld_profile": {"display_name": "ASUS ROG Ally X (RC72LA)"}, "hardware": {"os_caption": "Windows 11 Home", "os_build": "26.1.2.3"},
        })
        self.assertIn("Handheld: ASUS ROG Ally X (RC72LA)", report)
        self.assertIn("Its Windows: Windows 11 Home 26.1.2.3", report)

    def test_a_handheld_that_went_to_sleep_is_not_called_connected(self) -> None:
        seen = {"connection": {"ok": True}}
        for now, said in ((None, "yes"), (True, "yes"), (False, "no")):
            self.assertIn(f"Connected: {said}", build_problem_report(CompanionConfig(), overview=seen, connected=now))

    def test_strange_input_does_not_break_it(self) -> None:
        report = build_problem_report(
            CompanionConfig(), overview={"environment": {"volumes": [{"letter": "C"}]}, "capabilities": None}, messages=[None, 5, "x" * 9000, *"abcdefgh"],
        )
        self.assertLess(len(report), 3000)

    def test_the_short_answers_fit_the_form_on_github(self) -> None:
        form = (Path(__file__).resolve().parents[1] / ".github/ISSUE_TEMPLATE/problem.yml").read_text(encoding="utf-8")
        for mode, system in (("local_handheld", "Windows"), ("remote_ssh", "Darwin"), ("remote_ssh", "Windows")):
            with mock.patch("ally_companion.problem_report.platform.system", return_value=system):
                answers = form_answers(CompanionConfig(mode=mode), {"handheld_profile": {"display_name": "ROG Ally X"}})
            self.assertIn(f"        - {answers['where']}\n", form)
            self.assertEqual((answers["handheld"], answers["version"]), ("ROG Ally X", __version__))
        self.assertEqual(form_answers(CompanionConfig(), None)["handheld"], "")
        for field in (*answers, "more"):
            self.assertIn(f"    id: {field}\n", form)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_the_form_opens_with_the_text_that_is_on_screen(self) -> None:
        page = render_console_html("x")
        start = page.index("function reportFormUrl(")
        js = page[start:page.index("\n}\n", start) + 3] + """
const answers = {version: "1.3.4", where: "Mac", handheld: "ROG Ally X"};
console.log(JSON.stringify(["1.3.4, ROG Ally X\\n- Can't read <name> & 50% + ``` #1", "1.3.4 only", "", "1.3.4 " + "\u00e9\U0001f3ae<x>".repeat(2000) + "newest"].map((t) => reportFormUrl(t, answers))));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=True)
        seen = [dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(u).query)) for u in json.loads(out.stdout)]
        self.assertEqual(seen[0], {
            "template": "problem.yml", "version": "1.3.4", "where": "Mac", "handheld": "ROG Ally X",
            "more": "```text\n1.3.4, ROG Ally X\n- Can't read <name> & 50% + ''' #1\n```",
        })
        self.assertNotIn("handheld", seen[1])  # the person took it out
        self.assertEqual(seen[2], {"template": "problem.yml", "where": "Mac"})
        self.assertTrue(seen[3]["more"].endswith("newest\n```") and "(This part did not fit.)" in seen[3]["more"])
        self.assertTrue(all(len(u) < 4600 and u.startswith("https://github.com/tylerbarna/ally-companion-app/issues/new?") for u in json.loads(out.stdout)))

    def test_the_page_gets_it_without_asking_the_handheld(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            asked = mock.Mock(side_effect=AssertionError("the handheld was asked"))
            for demo in (True, False):
                with self.subTest(demo=demo):
                    server, state = create_server(port=0, demo=demo, cfg=CompanionConfig(mode="remote_ssh", host="192.0.2.7"))
                    Thread(target=server.serve_forever, daemon=True).start()
                    try:
                        with mock.patch.object(state, "make_transport", asked), urllib.request.urlopen(urllib.request.Request(
                            f"http://127.0.0.1:{state.port}/api/problem-report", data=b'{"messages": ["No answer from 192.0.2.7"]}',
                            headers={"X-Ally-Token": state.token, "Content-Type": "application/json"}), timeout=60) as resp:
                            answer = json.loads(resp.read())
                            report = answer["report"]
                            self.assertEqual(answer["form"]["version"], __version__)
                    finally:
                        server.shutdown()
                        server.server_close()
                        state.cleanup()
                    self.assertIn(f"Ally Companion {__version__}", report)
                    self.assertIn("No answer from <", report)
                    self.assertNotIn("192.0.2.7", report)
                    self.assertEqual("Preview Mode" in report, demo)


if __name__ == "__main__":
    unittest.main()
