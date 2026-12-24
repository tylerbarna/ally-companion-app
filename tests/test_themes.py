"""Themes: every look stays readable, a choice is kept, and nothing in a theme can harm the page."""

from __future__ import annotations

import importlib.util
import json
import os
import random
import tempfile
import unittest
import urllib.request
from dataclasses import asdict
from pathlib import Path
from threading import Thread
from typing import Any
from unittest import mock

from ally_companion import themes
from ally_companion.config import CompanionConfig, load_config, save_config
from ally_companion.pairing_wizard import export_sanitized_config, import_config_json
from ally_companion.sync import NEVER_SYNCED_CONFIG_FIELDS
from ally_companion.web import native_window, ui
from ally_companion.web.server import ConsoleState, create_server

OWN = {"id": "own-1", "name": "Mine", "bg": "#102030", "accent": "#ffcc00"}


class ReadableTests(unittest.TestCase):
    def _check(self, name: str, colors: dict[str, str]) -> None:
        plain = [colors["bg"], colors["surface"], colors["surface-2"]]
        drawing = themes.mix(colors["bg"], colors["accent"], themes.DRAWN)
        pairs = [("text", b, 7.0) for b in plain]
        pairs += [("muted", b, 4.5) for b in (*plain, colors["accent-soft"], drawing)]
        pairs += [("accent", b, 4.5) for b in (*plain, colors["accent-soft"])]
        for state in ("ok", "warn", "danger"):
            label = themes.mix(colors["surface"], colors[state], 0.11)
            pairs += [(state, b, 4.5) for b in (*plain, label)]
        pairs.append(("on-accent", colors["accent"], 4.5))
        for key, behind, least in pairs:
            self.assertGreaterEqual(themes.contrast(colors[key], behind), least, f"{name}: {key} on {behind}")

    def test_every_theme_with_every_accent_color(self) -> None:
        self.assertGreater(len(themes.THEMES), 25)
        self.assertEqual(len({t.id for t in themes.THEMES}), len(themes.THEMES))
        for theme in themes.THEMES:
            for kind, base in (("light", theme.light), ("dark", theme.dark)):
                if base:
                    self.assertEqual(themes.build(base)["scheme"], kind, theme.id)
                    for accent in ("", *(color for _name, color in themes.ACCENTS)):
                        self._check(f"{theme.id} {kind} {accent}", themes.build(base, accent=accent))

    def test_any_colors_someone_picks(self) -> None:
        pick = random.Random(7)
        for _ in range(1500):
            base = {k: f"#{pick.randrange(1 << 24):06x}" for k in ("bg", "accent", "surface", "text", "ok", "warn", "danger")}
            self._check(str(base), themes.build(base))
        gray = dict.fromkeys(("bg", "accent", "surface", "text", "ok", "warn", "danger"), "#808080")
        self._check("all gray", themes.build(gray))

    def test_the_version_made_for_the_other_brightness(self) -> None:
        pick = random.Random(11)
        for _ in range(400):
            own = {**OWN, "both": True, **{k: f"#{pick.randrange(1 << 24):06x}" for k in ("bg", "accent", "surface", "text")}}
            theme = themes.own_as_theme(own)
            assert theme.light and theme.dark
            for kind, base in (("light", theme.light), ("dark", theme.dark)):
                built = themes.build(base)
                self.assertEqual(built["scheme"], kind, own)
                self._check(f"{kind} of {own}", built)
        self.assertTrue(themes.clean_appearance({"own_themes": [{**OWN, "both": True}]})["own_themes"][0]["both"])
        self.assertNotIn("both", themes.clean_appearance({"own_themes": [{**OWN, "both": "yes"}]})["own_themes"][0])

    def test_the_phone_app_has_the_same_themes(self) -> None:
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("phone_themes", root / "packaging" / "phone_themes.py")
        assert spec and spec.loader
        phone = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(phone)
        self.assertEqual(phone.TARGET.read_text(encoding="utf-8"), phone.text(), "Run: python packaging/phone_themes.py")
        for theme in themes.THEMES:
            for base in filter(None, (theme.light, theme.dark)):
                c = themes.phone_colors(base)
                pairs = [("onAccent", "accent"), ("onDanger", "danger")]
                pairs += [(x, b) for x in ("textPrimary", "textSecondary", "accent", "success", "warning", "danger") for b in ("background", "surface", "surfaceElevated")]
                pairs += [(x, x + "Bg") for x in ("success", "warning", "danger")] + [("accent", "accentMuted"), ("textPrimary", "accentMuted")]
                for text, behind in pairs:
                    self.assertGreaterEqual(themes.contrast(c[text], c[behind]), 4.5, f"{theme.id}: {text} on {behind}")

    def test_the_standard_theme_keeps_its_colors(self) -> None:
        light, dark = themes.build(themes.THEMES[0].light), themes.build(themes.THEMES[0].dark)
        self.assertEqual((light["bg"], light["text"], light["muted"]), ("#f4f6fb", "#131922", "#4f5d72"))
        self.assertEqual((dark["bg"], dark["text"], dark["accent"]), ("#0d1117", "#edf2f8", "#58a6ff"))


class ChoiceTests(unittest.TestCase):
    def test_a_damaged_choice_becomes_a_usable_one(self) -> None:
        standard = themes.clean_appearance({})
        for raw in (None, [], "x", {"theme": []}, {"theme": {"a": 1}, "spacing": [1], "text_size": True}, {"tab_order": "x", "own_themes": 3}):
            self.assertEqual(themes.clean_appearance(raw), standard)
        kept = themes.clean_appearance({"theme": "own-1", "own_themes": [OWN, {"id": "own-2"}, 5], "tab_order": ["mods", "x", "mods"]})
        self.assertEqual((kept["theme"], len(kept["own_themes"]), kept["tab_order"][0]), ("own-1", 1, "mods"))
        self.assertEqual(sorted(kept["tab_order"]), sorted(themes.TABS))  # a page never disappears this way
        self.assertEqual(themes.clean_appearance(kept), kept)

    def test_a_new_page_stands_behind_the_one_it_follows(self) -> None:
        before = ["help", "saves", "overview", "storage", "mods", "emulation", "streaming", "safety"]  # as 1.2 kept it
        order = themes.clean_appearance({"tab_order": before})["tab_order"]
        self.assertEqual(order, ["help", "saves", "playtime", *before[2:]])

    def test_nothing_in_a_theme_reaches_the_page_as_code(self) -> None:
        name = '</script><img src=x> __HELP_CARDS_HTML__'
        look = {"theme": "own-1", "own_themes": [{**OWN, "name": name, "text": "red;}</style>", "font": "x;}", "pattern": "url(//x)"}]}
        cleaned = themes.clean_appearance(look)
        self.assertEqual(cleaned["own_themes"], [{**OWN, "name": name}])
        page = ui.render_console_html("t", appearance=look)
        self.assertNotIn(name, page)
        self.assertIn("\\u003c/script>\\u003cimg src=x> __HELP_CARDS_HTML__", page)
        self.assertNotIn("<", themes.css(cleaned))
        self.assertIn("--bg: #102030;", page)

    def test_the_page_starts_with_the_chosen_look(self) -> None:
        page = ui.render_console_html("t", appearance={"theme": "synthwave", "text_size": 125, "spacing": "roomy"})
        for part in ("--bg: #1a0b2e;", "font-size: 125%;", "--tap-target: 56px;", "--drawing: linear-gradient("):
            self.assertIn(part, page)
        self.assertNotIn("--drawing: l", ui.render_console_html("t", appearance={"theme": "synthwave", "decorations": False}))
        self.assertNotIn("__THEME_CSS__", ui.render_console_html("t"))

    def test_the_first_moment_has_the_color_of_the_page(self) -> None:
        clean = themes.clean_appearance
        light, dark = themes.backgrounds(clean(None))
        self.assertNotEqual(light, dark)
        self.assertEqual(themes.backgrounds(clean({"brightness": "dark"})), (dark, dark))
        self.assertEqual(themes.backgrounds(clean({"brightness": "light"})), (light, light))
        for theme in themes.THEMES:
            for brightness in themes.BRIGHTNESS:
                choice = clean({"theme": theme.id, "brightness": brightness})
                for color in themes.backgrounds(choice):
                    self.assertRegex(color, r"^#[0-9a-f]{6}$")  # the only form that the window accepts
                    self.assertIn(f"--bg: {color};", themes.css(choice))
        server = mock.Mock()
        server.companion_state.config_snapshot.return_value = CompanionConfig(appearance=clean({"theme": "standard"}))
        for is_dark, color in ((False, light), (True, dark)):
            with mock.patch.object(native_window, "_computer_is_dark", return_value=is_dark):
                self.assertEqual(native_window._first_color(server), color)

    def test_the_choice_is_kept_and_travels_only_in_a_settings_file(self) -> None:
        look = themes.clean_appearance({"theme": "own-1", "own_themes": [OWN], "start_tab": "mods"})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            save_config(CompanionConfig(host="192.168.1.45", appearance=look), path)
            self.assertEqual(load_config(path).appearance, look)
            # A settings file from before themes existed.
            old = json.loads(path.read_text(encoding="utf-8"))
            del old["appearance"]
            path.write_text(json.dumps(old), encoding="utf-8")
            self.assertEqual(load_config(path).appearance["theme"], "standard")
        self.assertIn("appearance", NEVER_SYNCED_CONFIG_FIELDS)
        used = CompanionConfig(host="192.168.1.45", appearance=look)
        exported = json.dumps(export_sanitized_config(used))
        self.assertEqual(import_config_json(exported, existing_cfg=CompanionConfig()).appearance, look)
        short = {"mode": "remote_ssh", "host": "192.168.1.9"}
        self.assertEqual(import_config_json(short, existing_cfg=used).appearance, look)
        self.assertEqual(asdict(used)["appearance"], look)

    def test_the_editor_is_told_which_colors_moved(self) -> None:
        gray = {**OWN, "bg": "#808080", "text": "#7f7f7f"}
        shown = themes.describe_appearance(themes.clean_appearance({"theme": "own-1", "own_themes": [gray]}), with_themes=True)
        self.assertIn("text", shown["moved"])
        self.assertEqual(shown["themes"][-1]["group"], "own")
        self.assertEqual(themes.describe_appearance(themes.clean_appearance({"theme": "terminal"}))["only"], "dark")


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": folder.name})
        env.start()
        self.addCleanup(env.stop)

    def _serve(self, *, demo: bool) -> ConsoleState:
        server, state = create_server(
            port=0, demo=demo, cfg=CompanionConfig(), transport_override=None if demo else mock.Mock())
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return state

    def _post(self, state: ConsoleState, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/api/appearance", data=json.dumps(body).encode(),
            headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=60) as answer:
            return json.load(answer)

    def test_trying_a_look_on_keeps_nothing(self) -> None:
        state = self._serve(demo=False)
        self.assertIn("--bg: #1a0b2e;", self._post(state, {"appearance": {"theme": "synthwave"}})["css"])
        self.assertEqual(load_config().appearance["theme"], "standard")
        self._post(state, {"appearance": {"theme": "synthwave"}, "save": True})
        self.assertEqual(load_config().appearance["theme"], "synthwave")
        self.assertEqual(self._post(state, {"appearance": None})["appearance"]["theme"], "synthwave")

    def test_the_page_before_the_app_has_the_chosen_color(self) -> None:
        state = self._serve(demo=False)
        self._post(state, {"appearance": {"theme": "synthwave"}, "save": True})
        with urllib.request.urlopen(state.mint_launch_url(), timeout=10) as answer:
            page = answer.read().decode()
        self.assertIn("html { background: #1a0b2e; }", page)
        self.assertIn('content="0;url=/"', page)

    def test_preview_mode_does_not_change_the_real_look(self) -> None:
        state = self._serve(demo=True)
        self._post(state, {"appearance": {"theme": "synthwave"}, "save": True})
        self.assertEqual(load_config().appearance["theme"], "standard")


if __name__ == "__main__":
    unittest.main()
