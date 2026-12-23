"""Write the themes of the computer app into the phone app, so that both always have the same ones.

Run it after a change in ``themes.py``: ``python packaging/phone_themes.py``. A test fails when it was forgotten.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "mobile" / "src" / "theme" / "themes.generated.ts"
sys.path.insert(0, str(ROOT / "src"))

from ally_companion.themes import THEMES, phone_colors


def text() -> str:
    lines = [
        "// Made by packaging/phone_themes.py from src/ally_companion/themes.py. Do not change it by hand.",
        "import type { PhoneTheme } from './palette';",
        "",
        "export const PHONE_THEMES: readonly PhoneTheme[] = [",
    ]
    for theme in THEMES:
        lines.append(f"  {{ id: {json.dumps(theme.id)}, name: {json.dumps(theme.name)}, group: {json.dumps(theme.group)}, about: {json.dumps(theme.about)},")
        for kind, base in (("light", theme.light), ("dark", theme.dark)):
            if base:
                lines.append(f"    {kind}: {{ {', '.join(f'{k}: {json.dumps(v)}' for k, v in phone_colors(base).items())} }},")
        lines.append("  },")
    return "\n".join([*lines, "];", ""])


if __name__ == "__main__":
    TARGET.write_text(text(), encoding="utf-8", newline="\n")
    print(f"Wrote {len(THEMES)} themes to {TARGET.relative_to(ROOT)}.")
