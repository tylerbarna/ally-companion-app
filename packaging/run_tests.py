"""Run all Python tests, several files side by side.

    python3 packaging/run_tests.py                     everything
    python3 packaging/run_tests.py test_updates        only these files
    python3 packaging/run_tests.py --jobs 2            fewer at a time

Every file gets its own process, home folder and temporary folder, so tests cannot disturb each other or your settings.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT_SECONDS = 900
PARTS = {"test_updates": 5, "test_placed_mods": 5}  # these take longest, so they are shared out


def run_part(name: str, part: int, parts: int) -> int:
    """Run every ``parts``-th test of one file in this process, starting with number ``part``."""

    def flat(suite: unittest.TestSuite) -> list[unittest.TestCase]:
        return [t for item in suite for t in (flat(item) if isinstance(item, unittest.TestSuite) else [item])]

    tests = flat(unittest.defaultTestLoader.loadTestsFromName(f"tests.{name}"))
    result = unittest.TextTestRunner().run(unittest.TestSuite(tests[part::parts]))
    print(f"One part of {len(tests)} tests.", flush=True)
    return 0 if result.wasSuccessful() else 1


def run_file(name: str, base: Path, part: int = 0) -> dict[str, object]:
    parts = PARTS.get(name, 1)
    command = ["-m", "unittest", f"tests.{name}"] if parts == 1 else [str(Path(__file__).resolve()), "--part", str(part), name]
    home = base / f"{name}{part or ''}"
    temp = home / "tmp"
    temp.mkdir(parents=True)
    env = {**os.environ, "HOME": str(home), "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), str(ROOT)))}
    if os.name == "nt":
        env.update(dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA"), str(home)))
        env.update(dict.fromkeys(("TEMP", "TMP"), str(temp)))
    started = time.monotonic()
    try:
        done = subprocess.run(
            [sys.executable, *command], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
            timeout=TIMEOUT_SECONDS, check=False,
        )
        output, code = done.stdout, done.returncode
    except subprocess.TimeoutExpired as exc:
        shown = exc.stdout or b""
        output = shown.decode("utf-8", "replace") if isinstance(shown, bytes) else shown
        output, code = f"{output}\nStopped after {TIMEOUT_SECONDS} seconds.", 1
    ran = re.findall(r"(?m)^Ran (\d+) tests? in ", output)
    count = int(ran[-1]) if ran else 0
    skipped = re.findall(r"(?m)^OK \(.*?skipped=(\d+)", output)
    whole = re.findall(r"(?m)^One part of (\d+) tests\.", output)
    return {
        # A file without a single test would otherwise look like a success.
        "name": name, "ok": code == 0 and count > 0, "count": count, "whole": int(whole[-1]) if whole else count, "skipped": int(skipped[-1]) if skipped else 0,
        "seconds": time.monotonic() - started, "output": output,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Python tests, several files side by side.")
    parser.add_argument("files", nargs="*", help="for example test_updates (default: all)")
    parser.add_argument("--part", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--jobs", type=int, default=min(os.cpu_count() or 2, 7), help="files at the same time")
    args = parser.parse_args(argv)
    if args.part is not None:
        return run_part(args.files[0], args.part, PARTS[args.files[0]])
    known = {p.stem: p.stat().st_size for p in (ROOT / "tests").glob("test_*.py")}
    wanted = [Path(f).stem.removeprefix("tests.") for f in args.files] or list(known)
    unknown = [name for name in wanted if name not in known]
    if unknown or not wanted:
        print(f"No such test file: {', '.join(unknown) or 'tests/test_*.py'}")
        return 2
    wanted.sort(key=lambda name: -known[name])  # large files first, so none of them starts last

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    started = time.monotonic()
    results = []
    with (
        tempfile.TemporaryDirectory(prefix="ally_tests_", ignore_cleanup_errors=True) as tmp,
        concurrent.futures.ThreadPoolExecutor(max(1, args.jobs)) as pool,
    ):
        base = Path(tmp).resolve()
        waiting = [pool.submit(run_file, name, base, part) for name in wanted for part in range(PARTS.get(name, 1))]
        for done in concurrent.futures.as_completed(waiting):
            result = done.result()
            results.append(result)
            print(f"{'ok    ' if result['ok'] else 'FAILED'} {result['seconds']:4.0f}s {result['count']:4} tests  {result['name']}", flush=True)
            if not result["ok"]:
                print(result["output"], flush=True)
    failed = sorted({str(r["name"]) for r in results if not r["ok"]})
    for name in PARTS.keys() & set(wanted):
        shares = [r for r in results if r["name"] == name]
        if sum(r["count"] for r in shares) != max(r["whole"] for r in shares) and name not in failed:
            failed.append(f"{name} (the parts together are not the whole file)")
    print(
        f"\n{sum(r['count'] for r in results)} tests in {len(wanted)} files, {sum(r['skipped'] for r in results)} skipped,"
        f" {time.monotonic() - started:.0f} seconds with {args.jobs} at a time."
    )
    print(f"FAILED: {', '.join(failed)}" if failed else "All passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
