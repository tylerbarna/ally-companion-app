"""The pages a newcomer reads: every link leads somewhere, and every download they name exists."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from ally_companion import updates
from ally_companion.web import ui

REPO_ROOT = Path(__file__).resolve().parents[1]
PAGES = (
    *(REPO_ROOT / name for name in ("README.md", "SECURITY.md", "CHANGELOG.md", "THIRD_PARTY_NOTICES.md")),
    *sorted((REPO_ROOT / "docs").glob("*.md")),
)
DOWNLOAD = "https://github.com/tylerbarna/ally-companion-app/releases/latest/download/"


def _anchor(heading: str) -> str:
    """Return the name GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


class PublicPagesTests(unittest.TestCase):
    def test_every_link_between_the_pages_works(self) -> None:
        checked = 0
        for page in PAGES:
            for target in re.findall(r"\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
                if target.startswith(("http://", "https://")):
                    continue
                with self.subTest(page=page.name, link=target):
                    name, _, anchor = target.partition("#")
                    place = (page.parent / name).resolve() if name else page
                    self.assertTrue(place.is_file())
                    if anchor:
                        headings = re.findall(r"(?m)^#+ (.+)$", place.read_text(encoding="utf-8"))
                        self.assertIn(anchor, [_anchor(h) for h in headings])
                    checked += 1
        self.assertGreater(checked, 20)

    def test_every_download_the_pages_name_is_part_of_a_release(self) -> None:
        workflow = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        named = {n for page in PAGES for n in re.findall(r"\bAlly-Companion-[\w.-]*\.(?:exe|zip)\b", page.read_text("utf-8"))}
        self.assertEqual(named, {updates.INSTALLER_ASSET, updates.MAC_ASSET, updates.PORTABLE_ASSET})
        for name in named:
            self.assertIn(f"dist/release/{name}", workflow)
        guide = "".join((REPO_ROOT / "docs" / n).read_text(encoding="utf-8") for n in ("GETTING_STARTED.md", "SETUP_ON_A_MAC.md"))
        for name in named:
            self.assertIn(DOWNLOAD + name, guide)

    def test_the_readme_leads_to_the_guide_the_warnings_and_the_place_to_report(self) -> None:
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for needed in (
            "docs/GETTING_STARTED.md", "#why-windows-and-macos-warn-you", "/issues/new/choose", "SECURITY.md", "CHANGELOG.md"
        ):
            self.assertIn(needed, readme)

    def test_every_library_in_the_windows_downloads_is_named_in_the_notices(self) -> None:
        pinned = (REPO_ROOT / "packaging" / "requirements" / "windows-build.txt").read_text(encoding="utf-8")
        notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8").lower().replace(".", "-")
        only_for_building = {"altgraph", "pefile", "pywin32-ctypes", "pyinstaller-hooks-contrib"}
        only_elsewhere = {"brotlicffi", "macholib"}
        for name in re.findall(r"(?m)^([a-z0-9._-]+)==", pinned):
            if name not in only_for_building | only_elsewhere:
                self.assertIn(name.replace(".", "-"), notices, name)



class WalkthroughSiteTests(unittest.TestCase):
    def test_every_page_is_on_the_site_and_visitors_stay_on_it(self) -> None:
        settings = (REPO_ROOT / "website" / "mkdocs.yml").read_text(encoding="utf-8")
        listed = set(re.findall(r": ([A-Za-z_]+\.md)$", settings, re.MULTILINE))
        pages = [*(REPO_ROOT / "docs").glob("*.md"), *(REPO_ROOT / "website").glob("*.md")]
        self.assertEqual(listed, {p.name for p in pages})
        # Both would make every visitor's browser contact another company.
        self.assertIn("font: false", settings)
        self.assertNotRegex(settings, r"(?m)^(repo_url|extra_javascript|\s*analytics):")

    def test_the_step_by_step_guide_uses_the_words_and_files_of_the_app(self) -> None:
        guide = (REPO_ROOT / "website" / "walkthrough.md").read_text(encoding="utf-8")
        page = ui.render_console_html("t")
        for words in (
            "Setup Wizard", "Next Step", "Which device is this?", "This is my computer", "This is my handheld", "Connect It to My Computer",
            "Are you at home?", "Yes, This Is My Home", "Waiting for your computer", "Looking for your handheld", "I Tapped It", "Try Again",
            "Other ways to connect", "Type the address of the handheld", "did not answer yet", "Use It on Its Own", "Find My Saves",
            "Finish Setup", "Paired with",
        ):
            self.assertIn(words, guide)
            self.assertIn(words, page)
        workflow = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        builder = (REPO_ROOT / "packaging" / "build_pair_file.py").read_text(encoding="utf-8")
        for name in re.findall(re.escape(DOWNLOAD) + r"([\w.-]+)", guide):
            self.assertIn(name, workflow + builder)
        script = (REPO_ROOT / "website" / "walkthrough.js").read_text(encoding="utf-8")
        self.assertNotRegex(script, r"fetch\(|XMLHttpRequest|innerHTML|https?://")

    def test_getting_started_uses_the_words_of_the_app_and_its_installer(self) -> None:
        guide = (REPO_ROOT / "docs" / "GETTING_STARTED.md").read_text(encoding="utf-8")
        shown = ui.render_console_html("t") + "".join(
            (REPO_ROOT / name).read_text(encoding="utf-8")
            for name in ("setup/Connect-This-Handheld.ps1", "packaging/windows_installer.iss", "src/ally_companion/pairing_wizard.py")
        )
        steps, _, _rest = guide.partition("## Optional extras")
        for words in (
            "Open Ally Companion now", "Which device is this?", "This is my computer", "This is my handheld", "Connect It to My Computer",
            "Are you at home?", "Yes, This Is My Home", "Waiting for your computer", "None of these", "I Tapped It", "Paired with",
            "Use It on Its Own", "Find My Saves",
        ):
            self.assertIn(words, steps)
            self.assertIn(words, shown)
        for words in ("Type the address of the handheld", "Use a USB drive", "Codes Match", "1-Double-Click-To-Pair-Handheld"):
            self.assertIn(words, guide)
            self.assertIn(words, shown)

    def test_the_site_says_that_games_have_to_be_legal(self) -> None:
        for name in ("index.md", "RETRO_GAMES.md"):
            text = (REPO_ROOT / "website" / name).read_text(encoding="utf-8")
            for part in ("comes with no games, BIOS", "obtained legally", "You are responsible", "take no responsibility"):
                self.assertIn(part, text)
        self.assertIn("without a warranty", (REPO_ROOT / "website" / "mkdocs.yml").read_text(encoding="utf-8"))

    def test_read_the_docs_installs_only_checked_versions(self) -> None:
        recipe = (REPO_ROOT / ".readthedocs.yaml").read_text(encoding="utf-8")
        self.assertIn("--require-hashes -r packaging/requirements/website.txt", recipe)
        locked = (REPO_ROOT / "packaging" / "requirements" / "website.txt").read_text(encoding="utf-8")
        self.assertRegex(locked, r"(?m)^mkdocs-material==[\d.]+ ")


if __name__ == "__main__":
    unittest.main()
