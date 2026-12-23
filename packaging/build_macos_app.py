#!/usr/bin/env python3
"""CLI wrapper to build a standalone macOS 'Ally Companion.app' bundle."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ally_companion.macos_app import (
    APP_NAME,
    APP_VERSION,
    BUNDLE_ID,
    build_macos_app_bundle,
    generate_icns_bytes,
    generate_icon_png,
    generate_icon_svg,
)

__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "BUNDLE_ID",
    "build_macos_app_bundle",
    "generate_icns_bytes",
    "generate_icon_png",
    "generate_icon_svg",
    "main",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build standalone macOS Ally Companion.app bundle")
    parser.add_argument("--output-dir", default="dist/macos", help="Target output directory")
    parser.add_argument("--stage-dmg", action="store_true", help="Also stage a .dmg folder with /Applications link")
    args = parser.parse_args(argv)
    result = build_macos_app_bundle(
        args.output_dir,
        repo_root=_REPO_ROOT,
        stage_dmg_folder=args.stage_dmg,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
