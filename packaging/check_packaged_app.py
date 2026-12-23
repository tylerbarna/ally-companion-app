"""Start the packaged Windows app and check that it answers with its own code and every part it needs."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

QUESTION = """
import cryptography.x509, py7zr, segno
import ally_companion, ally_companion.web.server, ally_companion.api.server, ally_companion.updates as updates
print("ANSWER", ally_companion.__version__, updates.find_install().kind, flush=True)
"""


def main() -> int:
    exe = Path(sys.argv[1]).resolve()
    init = Path(__file__).resolve().parents[1] / "src" / "ally_companion" / "__init__.py"
    found = re.search(r'__version__ = "([^"]+)"', init.read_text(encoding="utf-8"))
    version = found.group(1) if found else "?"
    try:
        done = subprocess.run(
            [str(exe), "--internal-exec-stdin"], input=QUESTION, capture_output=True, text=True, timeout=60, check=False
        )
    except subprocess.TimeoutExpired as exc:
        for text in (exc.stdout, exc.stderr):
            print(text.decode(errors="replace") if isinstance(text, bytes) else text or "")
        print("The app did not answer within a minute. It probably failed to start and shows a message box.")
        return 1
    print(done.stdout, done.stderr)
    if f"ANSWER {version} windows_" not in done.stdout:
        print(f"The app did not answer as version {version}.")
        return 1
    missing = [n for n in ("python", "py7zr", "cryptography") if not (exe.parent / "_internal/licenses" / n).is_dir()]
    if missing:
        print(f"License texts are missing: {', '.join(missing)}.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
