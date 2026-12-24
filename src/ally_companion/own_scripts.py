"""Find the scripts for Windows that travel with the app, such as ``setup/Setup-Handheld-Remote.ps1``.

A copy of the app has them in its own ``setup`` and ``launchers`` folders. The Python package has them in ``shipped``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .safety import SafetyViolationError


def script_file(name: str, *roots: Path) -> Path:
    """Return the file for a name like ``setup/Connect-This-Handheld.ps1``, looking in ``roots`` first."""
    package = Path(__file__).resolve().parent
    packed = getattr(sys, "_MEIPASS", None)
    for root in (*roots, *([Path(str(packed)).resolve()] if packed else []), package.parents[1], package / "shipped"):
        file = root / name
        if file.is_file() and not file.is_symlink():
            return file
    raise SafetyViolationError("A part of Ally Companion is missing on this device. Install Ally Companion again.")
