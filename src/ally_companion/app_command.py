"""How to start this copy of Ally Companion again, whether it was installed or runs from its folder."""

from __future__ import annotations

import sys
from pathlib import Path


def own_command() -> list[str]:
    """Return the program and first arguments that run this same copy, without a console window on Windows."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    if python.name.lower() == "python.exe" and windowless.is_file():
        python = windowless
    return [str(python), str(Path(__file__).resolve().parent / "__main__.py")]
