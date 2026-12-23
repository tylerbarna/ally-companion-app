"""The program that runs all other tests must never report a success that did not happen."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "packaging" / "run_tests.py"
GOOD = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self) -> None:\n        pass\n"
FILES = {
    "test_good": GOOD,
    "test_skips": GOOD.replace("        pass", "        self.skipTest('not here')"),
    "test_fails": GOOD.replace("        pass", "        self.assertEqual(1, 2, 'the reason')"),
    "test_empty": "import unittest\n",
    "test_broken": "import nothing_like_this\n",
    "test_quits": "import os\n\nos._exit(0)\n",
}
MANY = "import unittest\n\n\nclass T(unittest.TestCase):\n" + "".join(
    f"    def test_{i}(self) -> None:\n        self.assertNotEqual({i}, BAD)\n\n" for i in range(13)
)


class RunTestsTests(unittest.TestCase):
    def _run(self, *names: str, files: dict[str, str] = FILES) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("packaging", "src", "tests"):
                (Path(tmp) / name).mkdir()
            (Path(tmp) / "packaging" / "run_tests.py").write_text(SOURCE.read_text(encoding="utf-8"), encoding="utf-8")
            for name, text in files.items():
                (Path(tmp) / "tests" / f"{name}.py").write_text(text, encoding="utf-8")
            return subprocess.run(
                [sys.executable, "-B", str(Path(tmp) / "packaging" / "run_tests.py"), *names],
                capture_output=True, text=True, timeout=120, check=False,
            )

    def test_everything_passed(self) -> None:
        out = self._run("test_good", "test_skips")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("2 tests in 2 files, 1 skipped", out.stdout)
        self.assertIn("All passed.", out.stdout)

    def test_every_kind_of_failure_is_named(self) -> None:
        out = self._run()  # all files, as on GitHub
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("FAILED: test_broken, test_empty, test_fails, test_quits\n", out.stdout)
        self.assertIn("the reason", out.stdout)

    def test_a_file_that_is_shared_out_still_runs_every_test(self) -> None:
        out = self._run(files={"test_updates": MANY + "\nBAD = 99\n"})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("13 tests in 1 files", out.stdout)
        out = self._run(files={"test_updates": MANY + "\nBAD = 12\n"})
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("FAILED: test_updates\n", out.stdout)
        # Fewer tests than parts leaves some parts without any, which must not go unnoticed.
        self.assertEqual(self._run(files={"test_updates": GOOD}).returncode, 1)

    def test_no_files_is_not_a_success(self) -> None:
        self.assertNotEqual(self._run(files={}).returncode, 0)
        self.assertNotEqual(self._run("test_typo").returncode, 0)


if __name__ == "__main__":
    unittest.main()
