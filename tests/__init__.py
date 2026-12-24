import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

# Fakes run handheld scripts on this computer, so keep their lease file out of the real home folder.
if "ALLY_COMPANION_DEVICE_LOCK_DIR" not in os.environ:
    _LOCK_DIR = tempfile.mkdtemp(prefix="ally_test_lock_")
    os.environ["ALLY_COMPANION_DEVICE_LOCK_DIR"] = _LOCK_DIR
    atexit.register(shutil.rmtree, _LOCK_DIR, ignore_errors=True)

# Python calls test folders "tmp" and random letters. "tmpubg..." contains the name of a game with anti-cheat, which the
# app rightly refuses to touch, so a test failed now and then.
tempfile.template = "test_"
