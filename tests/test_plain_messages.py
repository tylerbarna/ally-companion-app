"""Messages a person can see say what happened and what to do, without the program's own words."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from ally_companion.api.handlers import classify_safety_error
from ally_companion.safety import SafetyViolationError
from ally_companion.web import ui

SRC = Path(__file__).resolve().parents[1] / "src" / "ally_companion"
JARGON = re.compile(
    r"sha-?256|digest|parity|payload|\binsufficient\b|libraryfolders|appmanifest|reparse|hardlink|overwrite=|via winget|URI\b"
    r"|exit code|session token|\bstaged\b|symlink|junction",
    re.IGNORECASE,
)


def _text(node: ast.AST) -> str:
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return ""


def _messages(source: str) -> list[tuple[int, str]]:
    """Every raised text, also inside the scripts that run on the handheld, which are plain strings here."""
    found = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) and n.exc.args:
            # The phone's errors have a code such as NOT_PAIRED first.
            texts = [t for t in map(_text, n.exc.args) if not re.fullmatch(r"[A-Z_]*", t)]
            found.append((n.lineno, texts[0] if texts else ""))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and "\n" in n.value:
            found += [
                (n.lineno + n.value.count("\n", 0, m.start()), re.sub(r"\{[^}]*\}", "{}", m[1]))
                for m in re.finditer(r"""(?:raise \w+\(|"error": )f?"((?:[^"\\]|\\.)*)\"""", n.value)
            ]
    return found


class PlainMessageTests(unittest.TestCase):
    maxDiff = None

    def test_everyday_problems_are_told_without_jargon(self) -> None:
        checked = 0
        bad = []
        for name in (
            "sync.py", "safety.py", "provisioning.py", "updates.py", "web/server.py", "features/transfers.py", "features/storage.py", "features/saves.py",
            "features/save_picker.py", "features/media.py", "features/roms.py", "features/rescue.py", "features/startup.py",
            "features/capabilities.py", "features/mods/archive.py", "features/mods/engines.py", "features/mods/sources.py",
        ):
            for line, text in _messages((SRC / name).read_text(encoding="utf-8")):
                checked += 1
                if JARGON.search(text):
                    bad.append(f"{name}:{line}: {text}")
        self.assertGreater(checked, 300)
        self.assertEqual(bad, [])

    def test_a_full_drive_still_reaches_the_phone_as_one(self) -> None:
        full = []
        for name in ("sync.py", "safety.py", "features/transfers.py", "features/media.py", "features/sd_formatter.py"):
            full += [t for _, t in _messages((SRC / name).read_text(encoding="utf-8")) if re.search(r"free space|GiB is free", t)]
        self.assertGreaterEqual(len(full), 6)
        for text in full:
            self.assertEqual(classify_safety_error(SafetyViolationError(text)).code, "INSUFFICIENT_SPACE", text)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_a_closed_app_is_explained(self) -> None:
        html = ui.render_console_html("t")
        js = html[html.index("async function askApp("):html.index("async function api(")] + """
const said = async (err) => { globalThis.fetch = async () => { throw err; }; try { await askApp("/x"); } catch (e) { return e.message; } };
(async () => {
  const stop = new Error("stopped by the person");
  stop.name = "AbortError";
  console.log(await said(new TypeError("Failed to fetch")) + "|" + await said(stop));
})();"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(out.stdout.strip(), "Ally Companion stopped answering. If you closed it, open it again.|stopped by the person", out.stderr)
        self.assertEqual(re.findall(r"(?<!return )await fetch\(", html), [])
