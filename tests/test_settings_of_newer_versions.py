"""An older version must not remove what a newer one stored, or going back would lose it."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ally_companion.config import CompanionConfig, load_config, save_config

NEWER = {"auto_backup": {"games": ["Überspiel"], "every": "day"}, "playtime": True, "nothing_yet": None}


class SettingsOfNewerVersionsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "config.json"
        save_config(CompanionConfig(host="handheld.test"), self.path)

    def on_disk(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def add(self, settings: dict) -> None:
        self.path.write_text(json.dumps({**self.on_disk(), **settings}), encoding="utf-8")

    def assert_kept(self) -> None:
        stored = self.on_disk()
        self.assertEqual({key: stored.get(key, "GONE") for key in NEWER}, NEWER)

    def test_they_stay_when_this_version_saves(self) -> None:
        self.add(NEWER)
        for port in (2201, 2202, 2203):
            cfg = load_config(self.path)
            cfg.port = port
            save_config(cfg, self.path)
            self.assert_kept()
            self.assertEqual(self.on_disk()["port"], port)

    def test_they_stay_when_they_arrive_while_this_version_is_open(self) -> None:
        cfg = load_config(self.path)
        self.add(NEWER)
        cfg.update_check_enabled = False
        save_config(cfg, self.path)
        self.assert_kept()
        self.assertFalse(self.on_disk()["update_check_enabled"])

    def test_they_stay_when_the_settings_are_written_anew(self) -> None:
        self.add(NEWER)
        save_config(CompanionConfig(host="other.test"), self.path)
        self.assert_kept()
        self.assertEqual(self.on_disk()["host"], "other.test")

    def test_a_setting_this_version_knows_is_never_taken_from_the_old_file(self) -> None:
        self.add({**NEWER, "nexus_api_key": "old"})
        cfg = load_config(self.path)
        cfg.nexus_api_key = ""
        save_config(cfg, self.path)
        self.assertEqual(self.on_disk()["nexus_api_key"], "")
        self.assert_kept()


if __name__ == "__main__":
    unittest.main()
