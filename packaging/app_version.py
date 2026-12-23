"""Show, set or check the version number.

The number is written in src/ally_companion/__init__.py. The Python package, the Mac app and both Windows downloads
read it from there. The phone app's tools need their own copies, so "set" writes them all and "check" compares them.

    python packaging/app_version.py                  show it
    python packaging/app_version.py set 1.1.0.dev1   change it everywhere
    python packaging/app_version.py check [TAG]      compare all copies, and the release tag when there is one
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_FILE = "src/ally_companion/__init__.py"

# A release is 1.1.0. A test version is 1.1.0.dev1, which the phone app's tools write as 1.1.0-dev.1.
_VERSION = re.compile(r"(\d+\.\d+\.\d+)(?:\.dev(\d+))?")
_APP = r'(?m)^(__version__ = ")([^"]*)(")'
_FIRST_IN_JSON = r'\A(\s*\{\s*"name": "[^"]*",\s*"version": ")([^"]*)(")'
_COPIES = {
    "mobile/package.json": (_FIRST_IN_JSON,),
    "mobile/package-lock.json": (
        _FIRST_IN_JSON,
        r'("packages": \{\s*"": \{\s*"name": "[^"]*",\s*"version": ")([^"]*)(")',
    ),
    "mobile/modules/ally-tls/package.json": (_FIRST_IN_JSON,),
    "mobile/modules/ally-tls/android/build.gradle": (
        r"(?m)^(version = ')([^']*)(')",
        r'(?m)^(\s*versionName ")([^"]*)(")',
    ),
}


def _read(root: Path, name: str, pattern: str) -> str:
    match = re.search(pattern, (root / name).read_text(encoding="utf-8"))
    if match is None:
        raise SystemExit(f"{name} has no version number where one is expected.")
    return match.group(2)


def app_version(root: Path = ROOT) -> str:
    return _read(root, APP_FILE, _APP)


def phone_version(version: str) -> str:
    match = _VERSION.fullmatch(version)
    if match is None:
        raise SystemExit(f"{version!r} is not a version number like 1.1.0 or 1.1.0.dev1.")
    return f"{match[1]}-dev.{match[2]}" if match[2] else match[1]


def file_version(version: str) -> tuple[int, int, int, int]:
    """Return the four plain numbers that Windows wants in a file's details."""
    major, minor, patch = (int(part) for part in phone_version(version).split("-")[0].split("."))
    return major, minor, patch, 0


def set_version(version: str, root: Path = ROOT) -> None:
    phone = phone_version(version)
    changes = {APP_FILE: ((_APP,), version), **{name: (found, phone) for name, found in _COPIES.items()}}
    new_text = {}
    for name, (patterns, number) in changes.items():
        text = (root / name).read_text(encoding="utf-8")
        for pattern in patterns:
            _read(root, name, pattern)
            text = re.sub(pattern, rf"\g<1>{number}\g<3>", text, count=1)
        new_text[name] = text
    for name, text in new_text.items():
        (root / name).write_text(text, encoding="utf-8", newline="\n")


def problems(tag: str = "", root: Path = ROOT) -> list[str]:
    """Return one line for everything that does not agree. A release tag must name exactly this version."""
    version = app_version(root)
    phone = phone_version(version)
    found = [
        f"{name} says {number}, but it should say {phone}."
        for name, patterns in _COPIES.items()
        for number in dict.fromkeys(_read(root, name, pattern) for pattern in patterns)
        if number != phone
    ]
    if tag and tag != f"v{version}":
        found.append(f"The tag is {tag}, but the app is version {version}.")
    if tag and phone != version:
        found.append(f"{version} is a test version, so it cannot be released.")
    return found


def main(args: list[str]) -> int:
    if not args:
        print(app_version())
    elif args[0] == "set" and len(args) == 2:
        set_version(args[1])
        print(f"Version {app_version()}")
    elif args[0] == "check" and len(args) <= 2:
        if found := problems(*args[1:]):
            print("\n".join(found))
            return 1
        print(f"Version {app_version()} everywhere")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
