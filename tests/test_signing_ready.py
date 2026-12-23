"""What a signing service asks for: files that name themselves, open policies, and no signing by accident."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from ally_companion.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("app_version", ROOT / "packaging" / "app_version.py")
assert _spec is not None and _spec.loader is not None
app_version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app_version)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


class SigningTests(unittest.TestCase):
    def test_windows_gets_four_plain_numbers(self) -> None:
        self.assertEqual(app_version.file_version("1.12.3"), (1, 12, 3, 0))
        self.assertEqual(app_version.file_version("1.1.0.dev1"), (1, 1, 0, 0))

    def test_only_our_two_files_are_signed_and_both_name_the_product_and_version(self) -> None:
        space = "{http://signpath.io/artifact-configuration/v1}"
        signed = []
        for name in ("app", "installer"):
            tree = ElementTree.fromstring(read(f"packaging/signpath/{name}.xml").encode())
            files = tree.findall(f".//{space}pe-file")
            self.assertEqual(len(files), len(tree.findall(f".//{space}authenticode-sign")))
            for one in files:
                signed.append(one.get("path"))
                self.assertEqual((one.get("product-name"), one.get("product-version")), ("Ally Companion", "${version}"))
            self.assertIn(f"artifact-configuration-slug: {name}\n", read(".github/workflows/release.yml"))
        self.assertEqual(signed, ["AllyCompanion.exe", "Ally-Companion-Setup.exe"])
        self.assertIn("VersionInfoProductTextVersion={#MyAppVersion}", read("packaging/windows_installer.iss"))
        self.assertIn('"ProductVersion": VERSION', read("packaging/ally_companion.spec"))

    def test_nothing_is_signed_until_it_is_switched_on(self) -> None:
        steps = re.split(r"(?m)^      - ", read(".github/workflows/release.yml"))
        using = [step for step in steps if "signpath/github-action" in step]
        self.assertEqual(len(using), 2)
        for step in using:
            self.assertIn("if: vars.ENABLE_SIGNPATH == 'true'", step)

    def test_the_policies_can_be_found_and_do_not_claim_a_signature(self) -> None:
        readme = read("README.md")
        self.assertIn("## Code signing policy", readme)
        for name in ("docs/CODE_SIGNING.md", "docs/PRIVACY.md"):
            self.assertIn(name, readme)
            self.assertIn(name, read(".github/workflows/release.yml"))
        self.assertIn("**The downloads are not signed yet.**", read("docs/CODE_SIGNING.md"))
        self.assertIn(
            "will not transfer any information to other networked systems unless specifically requested by the user",
            read("docs/PRIVACY.md"),
        )

    def test_installing_says_what_is_sent_and_lets_people_refuse_it(self) -> None:
        setup = read("packaging/windows_installer.iss")
        self.assertIn("InfoBeforeFile=before_installing.txt", setup)
        self.assertIn('Name: "updatecheck"', setup)
        for state, when in (("off", "TurnUpdateCheckOff"), ("on", "TurnUpdateCheckOn")):
            self.assertRegex(setup, rf'(?m)^Filename: .*Parameters: "update-check {state}";.*Check: {when}$')
            self.assertIn(f"function {when}: Boolean;", setup)
        # The installer reads the setting as the app writes it.
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": folder}):
            for state, written in (("off", "false"), ("on", "true")):
                with redirect_stdout(StringIO()):
                    main(["update-check", state])
                line = f'"update_check_enabled": {written}'
                self.assertIn(line, (Path(folder) / "config.json").read_text(encoding="utf-8"))
                self.assertIn(f"Pos('{line}'", setup)
        said = read("packaging/before_installing.txt")
        self.assertIn("once a day it asks GitHub", said)
        self.assertIn("docs/PRIVACY.md", said)

    def test_the_command_of_the_installer_changes_only_this_choice(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": folder}):
            settings = Path(folder) / "config.json"
            settings.write_text(json.dumps({"host": "192.168.1.20", "pc_streaming_host": "keep-me"}), encoding="utf-8")
            for state in ("off", "on"):
                with redirect_stdout(StringIO()):
                    self.assertEqual(main(["update-check", state]), 0)
                now = json.loads(settings.read_text(encoding="utf-8"))
                self.assertEqual(now["update_check_enabled"], state == "on")
                self.assertEqual((now["host"], now["pc_streaming_host"]), ("192.168.1.20", "keep-me"))


if __name__ == "__main__":
    unittest.main()
