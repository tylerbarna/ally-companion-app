"""Small changes that let the pages in docs/, which are written for GitHub, work as a website too."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

from mkdocs.structure.files import File

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ally_companion.guides.emudeck import render_emudeck_steps, render_emulator_table

CODE = "https://github.com/tylerbarna/ally-companion-app/blob/main/"


def on_files(files: Any, config: Any) -> Any:
    for own in sorted((ROOT / "website").iterdir()):
        if own.suffix in (".md", ".css", ".js"):
            files.append(File.generated(config, own.name, abs_src_path=str(own)))
    for picture in sorted((ROOT / ".github" / "images").glob("*.png")):
        files.append(File.generated(config, f"images/{picture.name}", abs_src_path=str(picture)))
    return files


def on_page_markdown(markdown: str, **_kw: Any) -> str:
    markdown = markdown.replace("](../.github/images/", "](images/")
    # The same text as in the app.
    markdown = markdown.replace("<!-- EMUDECK_STEPS -->", render_emudeck_steps("steps"))
    markdown = markdown.replace("<!-- EMULATORS -->", render_emulator_table())
    markdown = markdown.replace("<details>\n\n", '<details markdown="1">\n\n')
    markdown = re.sub(r"<summary><strong>(.*?)</strong></summary>", r"<summary>\1</summary>", markdown)
    return re.sub(r"\]\(\.\./([^)]+)\)", rf"]({CODE}\1)", markdown)  # a file outside docs/ is only on GitHub
