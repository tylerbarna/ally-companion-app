"""Let the packaged Windows app do the work of ``python.exe``, so that a handheld with the installed app needs no Python.

A computer starts ``python -I -X utf8 -u -`` on the handheld and sends a script. ``AllyCompanion.exe`` understands the same
arguments: a script from its input (``-``), one that comes along (``-c``), or one from a file. A packaged app never looks
for modules in the current folder or in the environment, which is what ``-I`` asks for.
"""

from __future__ import annotations

import builtins
import contextlib
import io
import itertools
import os
import subprocess
import sys
import traceback
from typing import Any

_FLAGS = frozenset({"-I", "-S", "-B", "-u", "-E", "-s"})


def is_python_command(argv: list[str]) -> bool:
    """Return True for a command line meant for ``python``. The app itself has no option that begins with ``-I``."""
    return argv[:1] == ["-I"]


def _utf8_streams() -> None:
    for name, line_by_line in (("stdin", False), ("stdout", True), ("stderr", True)):
        stream = getattr(sys, name, None)
        if stream is None:  # started without any, as from the Start menu or a scheduled task
            setattr(sys, name, io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
            continue
        with contextlib.suppress(AttributeError, OSError, ValueError):
            options: dict[str, Any] = {"line_buffering": True, "write_through": True} if line_by_line else {}
            stream.reconfigure(encoding="utf-8", errors="replace", **options)


def _utf8_files() -> None:
    """Do what ``-X utf8`` does for files and other programs. A packaged app cannot switch that on after its start."""
    if sys.flags.utf8_mode:
        return
    plain_open = io.open

    def utf8_open(file: Any, mode: str = "r", buffering: int = -1, encoding: str | None = None, *more: Any, **named: Any) -> Any:
        if encoding is None and "b" not in mode:
            encoding = "utf-8"
        return plain_open(file, mode, buffering, encoding, *more, **named)

    builtins.open = io.open = utf8_open  # type: ignore[assignment]
    if hasattr(subprocess, "_text_encoding"):
        subprocess._text_encoding = lambda: "utf-8"  # type: ignore[attr-defined]


def run_like_python(argv: list[str]) -> int:
    """Run the script that ``argv`` names, as ``python`` would. Its own ``sys.exit`` goes on to the caller."""
    rest = list(argv)
    utf8 = any(pair == ("-X", "utf8") for pair in itertools.pairwise(rest))
    while rest and rest[0] in (*_FLAGS, "-X"):
        rest = rest[2:] if rest[0] == "-X" else rest[1:]
    if not rest or (rest[0] == "-c" and len(rest) < 2) or (rest[0].startswith("-") and rest[0] not in ("-", "-c")):
        return 2
    os.environ.pop("PSModulePath", None)  # as in __main__.main(): one of PowerShell 7 would confuse Windows PowerShell
    _utf8_streams()
    if utf8:
        _utf8_files()
    if rest[0] == "-c":
        script, name, sys.argv = rest[1], "<string>", ["-c", *rest[2:]]
    elif rest[0] == "-":
        script, name, sys.argv = sys.stdin.read(), "<stdin>", rest
    else:
        name, sys.argv = rest[0], rest
        with open(name, encoding="utf-8-sig") as fh:
            script = fh.read()
    known: dict[str, Any] = {"__name__": "__main__", "__builtins__": __builtins__}
    if rest[0] not in ("-", "-c"):
        known["__file__"] = name
    try:
        exec(compile(script, name, "exec"), known)  # noqa: S102
    except Exception:  # noqa: BLE001 - as Python does; a packaged app would show a message box that nobody on the handheld expects
        traceback.print_exc()
        return 1
    return 0
