"""Write the Pair-This-Handheld.zip that belongs to a release: ``python packaging/build_pair_file.py FOLDER``."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ally_companion.pairing_wizard import build_pin_pairing_bundle

if __name__ == "__main__":
    target = Path(sys.argv[1]) / "Pair-This-Handheld.zip"
    target.write_bytes(build_pin_pairing_bundle(ROOT))
    print(f"Wrote {target.name}, {target.stat().st_size // 1024} KB.")
