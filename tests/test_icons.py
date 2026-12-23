"""Icons on tabs and buttons: each one is drawn, fits every theme, and comes with its license."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

from ally_companion.web import icons
from ally_companion.web.ui import render_console_html

ROOT = Path(__file__).resolve().parents[1]


class IconTests(unittest.TestCase):
    def setUp(self) -> None:
        self.page = render_console_html("token")

    def test_every_icon_belongs_to_a_button_that_exists_and_has_words(self) -> None:
        ids = icons.icon_ids()
        self.assertEqual(len(ids), len(set(ids)), "one button has two icons")
        for one in ids:
            with self.subTest(button=one):
                button = re.search(rf'<button[^>]*id="{one}"[^>]*>([^<]*)', self.page)
                self.assertIsNotNone(button, "there is no such button")
                self.assertTrue(button[1].strip(), "an icon alone says nothing to a screen reader")

    def test_every_icon_that_is_named_in_the_page_is_drawn(self) -> None:
        named = set(re.findall(r'data-icon="([a-z0-9-]+)"', self.page)) | set(re.findall(r'\bicon: "([a-z0-9-]+)"', self.page))
        self.assertGreater(len(named), 3)
        css = icons.icon_css()
        for name in named:
            self.assertIn(f"[data-icon={name}]", css)

    def test_the_drawings_are_whole_and_need_no_download(self) -> None:
        found = re.findall(r'url\("data:image/svg\+xml,([^"]*)"\)', icons.icon_css())
        self.assertGreater(len(found), 20)
        for one in found:
            ElementTree.fromstring(unquote(one))
        self.assertEqual(icons.icon_css().count("url("), len(found))
        self.assertNotRegex(self.page.split("</head>")[0], r"url\(.?https?:")

    def test_the_license_comes_with_the_drawings(self) -> None:
        self.assertIn("Permission to use, copy, modify, and/or distribute", icons.__doc__ or "")
        self.assertIn("Lucide", (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"))

    def test_icons_can_be_seen_in_high_contrast(self) -> None:
        self.assertRegex(icons.icon_css(), r"forced-colors: active\) \{ :is\(.*\)::before \{ background: ButtonText")

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_the_icon_stops_and_the_check_mark_waits_for_the_last_reading(self) -> None:
        def cut(start: str) -> str:
            at = self.page.index(start)
            return self.page[at:self.page.index("\n}\n", at) + 3]

        js = cut("const turning = new Map") + cut("function showOutcome") + """
const marks = new Set(); let busy = false;
const btn = {classList: {add: (m) => marks.add(m), remove: (...m) => m.forEach((x) => marks.delete(x))},
  setAttribute: () => { busy = true; }, removeAttribute: () => { busy = false; }};
const document = {getElementById: () => btn};
const nap = (ms) => new Promise((done) => setTimeout(done, ms));
const read = async (ms, ok) => { await turn("x", () => nap(ms)); showOutcome("x", ok); };
(async () => {
  const seen = []; const look = () => seen.push([busy, [...marks].join()]);
  const long = read(1500, false); read(100, true);
  await nap(900); look();
  await long; await nap(700); look();
  await nap(2100); look();
  await turn("x", async () => { throw new Error("no"); }).catch(() => {}); await nap(600); look();
  console.log(JSON.stringify(seen));
})();
"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=90, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [[True, ""], [False, "problem"], [False, ""], [False, ""]], out.stderr)

    def test_the_refresh_buttons_turn(self) -> None:
        self.assertIn('.btn[aria-busy="true"]::before', self.page)
        turned = set(re.findall(r'turn\("(\w+)"', self.page))
        for one in ("refreshBtn", "syncNowBtn", "refreshMediaBtn", "refreshSnapshotsBtn", "emuRefreshBtn", "findSavesBtn"):
            self.assertIn(one, turned)
        reduced = self.page.split("prefers-reduced-motion: reduce")[1:]
        self.assertTrue(any("aria-busy" in part[:200] and "ally-breathe" in part[:200] for part in reduced))


if __name__ == "__main__":
    unittest.main()
