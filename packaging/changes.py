"""Print what is new in one version, from CHANGELOG.md, for the start of its release notes."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ally_companion.updates import END_OF_NEWS


def changes_for(version: str, text: str) -> str:
    """Return the text under the version's heading. A release without one is refused."""
    match = re.search(rf"^## {re.escape(version)}\s*\n(.*?)(?=^## |\Z)", text, flags=re.MULTILINE | re.DOTALL)
    if match is None or not match.group(1).strip():
        raise SystemExit(f"CHANGELOG.md says nothing about version {version}.")
    return f"{match.group(1).strip()}\n\n{END_OF_NEWS}"


if __name__ == "__main__":
    print(changes_for(sys.argv[1].removeprefix("v"), (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")))
