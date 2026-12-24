"""Get Updates: find the newest release, download it, check it, and lay it ready beside this copy of the app.

Going back to an earlier version takes the same way. Only the choice of the release differs.

Nothing the app runs from is touched here. ``update_helper`` replaces the files after the app has closed.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from . import __version__, build_proof
from .config import _read_raw_config, config_dir, config_path, config_write_lock
from .safety import SafetyViolationError, sha256_file, write_bytes_atomic, write_json_atomic

REPO = "tylerbarna/ally-companion-app"
DOWNLOAD_PAGE = f"https://github.com/{REPO}/releases/latest"
# What someone types into the browser of a handheld to get Pair-This-Handheld.zip. Short is good, https comes by itself.
PAIR_PAGE = f"github.com/{REPO}/releases/latest"
GUIDE_PAGE = "ally-companion.readthedocs.io"  # short enough to type on a handheld; it begins with the download
WORK_DIR_NAME = ".ally-companion-update"
CHECK_EVERY_SECONDS = 24 * 3600
END_OF_NEWS = "<!-- end of changes -->"  # release.yml puts the technical part of the notes after this line

MAC_ASSET = "Ally-Companion-macOS.app.zip"
INSTALLER_ASSET = "Ally-Companion-Setup.exe"
PORTABLE_ASSET = "Ally-Companion-Windows-Portable-x64.zip"
SOURCE_ASSET = "ally-companion-app-source.zip"
CHECKSUM_ASSET = "SHA256SUMS.txt"
PROOF_ASSET = "BUILD-PROOF.jsonl"

# Versions before this one remove settings they do not know when they save, so going back to them would lose data.
OLDEST_TO_GO_BACK_TO = "1.1.4"
SETTINGS_COPIES = 5
# In config.json, because every version since OLDEST_TO_GO_BACK_TO keeps what it does not know there.
LEFT_VERSION_KEY = "left_version"
# The first version that can work with a handheld that has the installed app instead of Python, and the note about one.
FIRST_WITHOUT_PYTHON = "1.3.2"
OLDEST_FOR_HANDHELD_KEY = "oldest_version_for_handheld"

_MAX_DOWNLOAD_BYTES = 500 * 1024**2
_MAX_UNPACKED_BYTES = 2 * 1024**3
_SPARE_BYTES = 200 * 1024**2
_DOWNLOAD_HOSTS = ("github.com", "api.github.com", ".githubusercontent.com")
_VERSION = re.compile(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?:\.dev(\d{1,6}))?")
_RELEASE_VERSION = re.compile(r"v\d{1,6}\.\d{1,6}\.\d{1,6}", re.ASCII)
_SETTINGS_COPY = re.compile(r"config-before-going-back-\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d(?:_\d+)?\.json")
_TRY_AGAIN = "Nothing was changed, and this version still works. Try again."
_UNREADABLE = "GitHub's answer could not be read. Try again in a few minutes."


class UpdateError(SafetyViolationError):
    """The update cannot go on. The copy of the app in use has not been changed."""


def version_key(version: str) -> tuple[int, int, int, int, int] | None:
    """Return a value that sorts versions by age, or None for anything that is not one of this app's versions."""
    match = _VERSION.fullmatch((version or "").strip())
    if match is None:
        return None
    major, minor, patch, dev = match.groups()
    # A test version such as 1.1.0.dev1 comes before 1.1.0.
    return int(major), int(minor), int(patch), 0 if dev else 1, int(dev or 0)


def is_newer(version: str, than: str) -> bool:
    """Return True only when both are known versions and the first one is newer."""
    new, old = version_key(version), version_key(than)
    return new is not None and old is not None and new > old


# --- How this copy was installed ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Install:
    """One copy of the app: ``root`` is the .app on a Mac, else the folder that holds the app's files."""

    kind: str  # mac_app | windows_installer | windows_portable | folder | handheld | other
    root: Path
    asset: str = ""
    problem: str = ""  # why this copy cannot update itself

    @property
    def work_dir(self) -> Path:
        # On the same drive as the app, so that putting files in place is a rename. Never inside the signed .app.
        return (self.root.parent if self.kind == "mac_app" else self.root) / WORK_DIR_NAME


def find_install(package_dir: Path | None = None, *, frozen_exe: Path | None = None) -> Install:
    """Work out how the running copy was installed, from where its files are."""
    if package_dir is None and frozen_exe is None and getattr(sys, "frozen", False):
        frozen_exe = Path(sys.executable)
    if frozen_exe is not None:
        root = frozen_exe.resolve().parent
        if (root / "unins000.exe").is_file():
            problem = "It was installed for everyone who uses this computer." if _installed_for_everyone(root) else ""
            return Install("windows_installer", root, INSTALLER_ASSET, problem or _write_problem(root))
        return Install("windows_portable", root, PORTABLE_ASSET, _write_problem(root))

    pkg = (package_dir or Path(__file__).resolve().parent).resolve()
    payload = pkg.parent.parent  # .../src/ally_companion -> ...
    app = payload.parent.parent.parent
    if pkg.parent.name == "src" and payload.name == "app" and app.suffix == ".app":
        problem = ""
        if "AppTranslocation" in app.parts:
            problem = "Move Ally Companion to your Applications folder first, then open it from there."
        return Install("mac_app", app, MAC_ASSET, problem or _write_problem(app.parent))
    if pkg.parent.name == "src" and (payload / "launchers").is_dir():
        if (payload / ".git").exists():
            return Install("other", payload, problem="This copy is a developer's checkout. Update it with git.")
        kind = "handheld" if (payload / "installed_version.json").is_file() else "folder"
        return Install(kind, payload, SOURCE_ASSET, _write_problem(payload))
    return Install("other", pkg, problem="This copy was installed another way, so it cannot update itself.")


UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E3D5D2F-6B2C-4F18-9A74-4D6A1F0B8C21}_is1"


def _installed_for_everyone(root: Path) -> bool:
    """Return True when an administrator installed this copy, so only an administrator can replace it."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            place = str(winreg.QueryValueEx(key, "InstallLocation")[0])
    except OSError:
        return False
    return os.path.normcase(os.path.normpath(place)) == os.path.normcase(str(root))


def _write_problem(folder: Path) -> str:
    probe = folder / f"{WORK_DIR_NAME}-check-{os.getpid()}"
    try:
        # Asking for permissions is not reliable on Windows, so try it.
        probe.mkdir()
        probe.rmdir()
    except OSError:
        return f"Your account is not allowed to change the folder the app is in ({folder})."
    return ""


# --- Asking GitHub -----------------------------------------------------------------------------------------------


def _test_server() -> str:
    """Tests use a stand-in for GitHub on this same computer. No other address is accepted."""
    value = os.environ.get("ALLY_COMPANION_UPDATE_SERVER", "").strip()
    return value if re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", value) else ""


def _allowed(url: str) -> bool:
    test = _test_server()
    if test:
        return url.startswith(test + "/")
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(
        host.endswith(known) if known.startswith(".") else host == known for known in _DOWNLOAD_HOSTS
    )


class _SameSites(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if not _allowed(newurl):
            raise UpdateError(f"The download pointed to another website, so it was stopped. {_TRY_AGAIN}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, *, timeout: float) -> Any:
    if not _allowed(url):
        raise UpdateError(f"The download pointed to another website, so it was stopped. {_TRY_AGAIN}")
    # The name is the same for everyone: GitHub learns nothing about the person, their version or their games.
    request = urllib.request.Request(url, headers={"User-Agent": "Ally-Companion", "Accept": "*/*"})
    handlers: list[Any] = [_SameSites()]
    if _test_server():
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def _network_problem(exc: BaseException) -> UpdateError:
    """Say in plain words why GitHub could not be asked."""
    if isinstance(exc, UpdateError):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 429 or (exc.code == 403 and exc.headers.get("x-ratelimit-remaining") == "0"):
            when = ""
            with contextlib.suppress(TypeError, ValueError, OverflowError, OSError):
                when = time.strftime(" after %H:%M", time.localtime(int(exc.headers.get("x-ratelimit-reset"))))
            return UpdateError(f"GitHub has had too many requests from your network. Try again{when or ' in an hour'}.")
        return UpdateError(f"GitHub could not answer right now (error {exc.code}). Try again in a few minutes.")
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLCertVerificationError):
        hint = (
            " If you installed Python from python.org, open its folder in Applications and run Install Certificates."
            if sys.platform == "darwin"
            else " Check that the date and time of this computer are right."
        )
        return UpdateError("This computer could not check that it was really talking to GitHub." + hint)
    return UpdateError("GitHub could not be reached. Check your internet connection, then try again.")


_NETWORK_ERRORS = (OSError, http.client.HTTPException)


def _ask_github(what: str, *, timeout: float) -> Any:
    """Return GitHub's answer about this app's releases, or None when there is none."""
    base = _test_server() or "https://api.github.com"
    try:
        with _open(f"{base}/repos/{REPO}/{what}", timeout=timeout) as resp:
            raw = resp.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise _network_problem(exc) from exc
    except _NETWORK_ERRORS as exc:
        raise _network_problem(exc) from exc
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise UpdateError(_UNREADABLE) from exc


def _read_release(data: Any) -> dict[str, Any] | None:
    """Return what the app needs to know about a release, or None when it is not a finished version."""
    try:
        tag = str(data["tag_name"])
        if data.get("draft") or data.get("prerelease") or not _RELEASE_VERSION.fullmatch(tag):
            return None
        files = {
            str(a["name"]): {"size": int(a["size"]), "digest": str(a.get("digest") or "")}
            for a in data.get("assets") or []
        }
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise UpdateError(_UNREADABLE) from exc
    news = str(data.get("body") or "").split(END_OF_NEWS, 1)[0].strip()
    day = re.match(r"\d{4}-\d\d-\d\d", str(data.get("published_at") or ""), flags=re.ASCII)
    return {"version": tag[1:], "date": day[0] if day else "", "news": news[:20_000], "files": files}


def newest_release(*, timeout: float = 15) -> dict[str, Any] | None:
    """Return the newest published release, or None when there is none."""
    data = _ask_github("releases/latest", timeout=timeout)
    return None if data is None else _read_release(data)


def _file_for(install: Install, release: dict[str, Any]) -> dict[str, Any] | None:
    """Return the size and checksum of the file this kind of install needs, or None when it cannot be used."""
    asset: dict[str, Any] | None = release["files"].get(install.asset)
    if asset is None or CHECKSUM_ASSET not in release["files"] or not 0 < asset["size"] <= _MAX_DOWNLOAD_BYTES:
        return None
    return asset


def oldest_to_go_back_to() -> str:
    """Return the oldest version that keeps everything working that was set up here."""
    needed = str(read_json(config_path()).get(OLDEST_FOR_HANDHELD_KEY) or "")
    return needed if is_newer(needed, OLDEST_TO_GO_BACK_TO) else OLDEST_TO_GO_BACK_TO


def note_handheld_without_python() -> None:
    """Remember that a handheld was connected which an older version of this app could not talk to."""
    path = config_path()
    with contextlib.suppress(OSError, SafetyViolationError), config_write_lock():
        settings, _problem = _read_raw_config(path)
        if settings is not None and settings.get(OLDEST_FOR_HANDHELD_KEY) != FIRST_WITHOUT_PYTHON:
            write_json_atomic(path, {**settings, OLDEST_FOR_HANDHELD_KEY: FIRST_WITHOUT_PYTHON})


def _earlier_releases(install: Install, *, timeout: float = 15) -> list[dict[str, Any]]:
    """Return the releases this copy can go back to, newest first."""
    oldest = oldest_to_go_back_to()
    data = _ask_github("releases?per_page=50", timeout=timeout)
    if not isinstance(data, list):
        if data is None:
            return []
        raise UpdateError(_UNREADABLE)
    found = [
        release
        for release in map(_read_release, data)
        if release is not None
        and is_newer(__version__, release["version"])
        and not is_newer(oldest, release["version"])
        and _file_for(install, release) is not None
        and (PROOF_ASSET in release["files"] or _test_server())  # without it the download would be refused
    ]
    return sorted(found, key=lambda release: version_key(release["version"]) or (), reverse=True)


def earlier_versions(install: Install | None = None) -> list[dict[str, Any]]:
    """Ask GitHub which published versions this copy can go back to, newest first."""
    here = install or find_install()
    return [
        {"version": r["version"], "date": r["date"], "news": r["news"], "size": r["files"][here.asset]["size"]}
        for r in _earlier_releases(here)
    ]


# --- What the page shows, kept between starts --------------------------------------------------------------------


def _memory_path() -> Path:
    return config_dir() / "updates.json"


def _result_path() -> Path:
    return config_dir() / "last-update.json"


def read_json(path: Path) -> dict[str, Any]:
    """Return the object in a small JSON file, or an empty one when it is missing or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def check_now(*, quiet: bool = False) -> dict[str, Any]:
    """Ask GitHub for the newest release and remember the answer. A quiet check never raises."""
    memory = read_json(_memory_path())
    memory["tried_at"] = time.time()
    try:
        release = newest_release()
    except UpdateError:
        with contextlib.suppress(OSError):
            write_json_atomic(_memory_path(), memory)
        if quiet:
            return memory
        raise
    memory.update(checked_at=time.time(), version="", news="", size=0)
    if release is not None:
        asset = release["files"].get(find_install().asset) or {}
        memory.update(version=release["version"], news=release["news"], size=int(asset.get("size") or 0))
    with contextlib.suppress(OSError):
        write_json_atomic(_memory_path(), memory)
    return memory


def check_is_due(now: float | None = None) -> bool:
    """Return True when the last quiet or asked-for check was at least a day ago."""
    current = time.time() if now is None else now
    last = read_json(_memory_path()).get("tried_at")
    # A clock that was set back must not stop the checks for good.
    return not isinstance(last, (int, float)) or not 0 <= current - last < CHECK_EVERY_SECONDS


def status(install: Install | None = None) -> dict[str, Any]:
    """Describe this copy and the newest release as last seen. Contacts nothing."""
    here = install or find_install()
    memory = read_json(_memory_path())
    newest = str(memory.get("version") or "")
    left = str(read_json(config_path()).get(LEFT_VERSION_KEY) or "")
    result = read_json(_result_path())
    return {
        "ok": True,
        "version": __version__,
        "newest": newest,
        # Someone who went back does not want to hear about that same version every day.
        "available": is_newer(newest, __version__) and newest != left,
        "left_version": left if is_newer(left, __version__) else "",
        "news": str(memory.get("news") or ""),
        "size": int(memory.get("size") or 0),
        "checked_at": memory.get("checked_at") or 0,
        "kind": here.kind,
        "can_update": not here.problem,
        "problem": here.problem,
        "checks_origin": build_proof.can_check(),
        "download_page": DOWNLOAD_PAGE,
        "last_result": result or None,
        "finishing": read_json(here.work_dir / "plan.json").get("state") == "starting",
    }


def forget_result() -> None:
    """The person has seen how the last update went."""
    with contextlib.suppress(OSError):
        _result_path().unlink(missing_ok=True)


def save_result(*, ok: bool, old: str, new: str, message: str) -> None:
    write_json_atomic(_result_path(), {"ok": ok, "from": old, "to": new, "message": message, "at": time.time()})


# --- Going back --------------------------------------------------------------------------------------------------


def keep_settings_copy() -> Path | None:
    """Copy the settings before an older version takes over, and keep only the newest of these copies."""
    settings = config_path()
    if not settings.is_file():
        return None
    name = f"config-before-going-back-{time.strftime('%Y-%m-%d_%H-%M-%S')}"
    copy, number = settings.with_name(f"{name}.json"), 1
    while copy.exists():
        number += 1
        copy = settings.with_name(f"{name}_{number}.json")
    write_bytes_atomic(copy, settings.read_bytes(), mode=0o600)
    # The new copy is left out of this, so a clock that was set back cannot make it the oldest one.
    others = sorted(p for p in settings.parent.iterdir() if p != copy and _SETTINGS_COPY.fullmatch(p.name) and p.is_file())
    for old in others[: 1 - SETTINGS_COPIES]:
        with contextlib.suppress(OSError):
            old.unlink()
    return copy


def remember_left_version(old: str, new: str) -> None:
    """After going back, note which version was left. After an update, forget it."""
    path = config_path()
    # The app may be open and saving. Going without this note only means one offer too many.
    with contextlib.suppress(OSError, SafetyViolationError), config_write_lock():
        settings, _problem = _read_raw_config(path)
        if settings is None:
            return
        noted = str(settings.pop(LEFT_VERSION_KEY, ""))
        # Going back twice leaves two versions, and the newer one is the one that would be offered.
        left = (noted if is_newer(noted, old) else old) if is_newer(old, new) else ""
        if left != noted:
            write_json_atomic(path, {**settings, LEFT_VERSION_KEY: left} if left else settings)


# --- Download, check and lay ready -------------------------------------------------------------------------------


def _file_url(version: str, name: str) -> str:
    base = _test_server() or "https://github.com"
    return f"{base}/{REPO}/releases/download/v{version}/{name}"


def _is_drive_full(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and (exc.errno == errno.ENOSPC or getattr(exc, "winerror", 0) == 112)


def _file_problem(exc: OSError) -> UpdateError:
    if _is_drive_full(exc):
        return UpdateError(f"The drive is full. Free up some space. {_TRY_AGAIN}")
    return UpdateError(f"The update could not be saved: {exc.strerror or exc}. {_TRY_AGAIN}")


def _check_space(folder: Path, needed: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < needed + _SPARE_BYTES:
        short = (needed + _SPARE_BYTES - free) / 1024**2
        raise UpdateError(f"There is not enough free space for the update. Free up {short:,.0f} MB and try again.")


def _download(url: str, target: Path, size: int, progress: Callable[[int], None], stop: Callable[[], None]) -> str:
    """Save one file and return its SHA-256. Fails unless exactly ``size`` bytes arrive."""
    hasher = hashlib.sha256()
    done = 0
    try:
        with _open(url, timeout=30) as resp, target.open("wb") as out:
            while chunk := resp.read(256 * 1024):
                stop()
                done += len(chunk)
                if done > size:
                    break
                out.write(chunk)
                hasher.update(chunk)
                progress(done)
            out.flush()
            os.fsync(out.fileno())
    except urllib.error.HTTPError as exc:
        raise _network_problem(exc) from exc
    except _NETWORK_ERRORS as exc:
        if _is_drive_full(exc):
            raise _file_problem(exc) from exc
        raise UpdateError(f"The connection was lost during the download. {_TRY_AGAIN}") from exc
    if done != size:
        raise UpdateError(f"The download did not arrive complete. {_TRY_AGAIN}")
    return hasher.hexdigest()


def _published_checksum(version: str, name: str) -> str:
    try:
        with _open(_file_url(version, CHECKSUM_ASSET), timeout=20) as resp:
            text = resp.read(256 * 1024).decode("utf-8", errors="replace")
    except _NETWORK_ERRORS as exc:
        raise _network_problem(exc) from exc
    for line in text.splitlines():
        digest, _, listed = line.strip().partition(" ")
        if listed.strip().lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            return digest.lower()
    raise UpdateError("This release has no way to check the download, so it was not installed.")


def _check_build_proof(release: dict[str, Any], sha256: str) -> None:
    """Refuse a file that this app's own release workflow did not build, even when its checksum was replaced as well."""
    version = release["version"]
    if PROOF_ASSET not in release["files"]:
        if _test_server():
            return  # a stand-in on this computer cannot make one
        raise UpdateError("This release has no proof of where it was built, so it was not installed.")
    if not build_proof.can_check():
        return
    try:
        with _open(_file_url(version, PROOF_ASSET), timeout=20) as resp:
            proof = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
    except _NETWORK_ERRORS as exc:
        raise _network_problem(exc) from exc
    workflow = f"https://github.com/{REPO}/.github/workflows/release.yml@refs/tags/v{version}"
    if not build_proof.is_built_by(proof, sha256=sha256, workflow=workflow):
        raise UpdateError(
            "This version could not prove that it comes from Ally Companion's makers, so it was not installed."
            " Open the download page to see whether there is news about it."
        )


def fetch_installer(version: str, target: Path, progress: Callable[[int, int], None] = lambda _done, _all: None) -> str:
    """Download the published Windows installer of one version for a handheld, check it, and return its SHA-256."""
    data = _ask_github(f"releases/tags/v{version}", timeout=20)
    release = _read_release(data) if data else None
    asset = _file_for(Install("windows_installer", target.parent, INSTALLER_ASSET), release) if release else None
    if release is None or asset is None:
        raise UpdateError(f"Version {version} is not published, so it cannot be installed on the handheld.")
    expected = _published_checksum(version, INSTALLER_ASSET)
    got = _download(_file_url(version, INSTALLER_ASSET), target, asset["size"], lambda done: progress(done, asset["size"]), lambda: None)
    listed = asset["digest"].lower()
    if got != expected or (listed.startswith("sha256:") and listed != f"sha256:{got}"):
        raise UpdateError(f"The download is damaged or is not the file that was published. {_TRY_AGAIN}")
    _check_build_proof(release, got)
    return got


def _safe_member(name: str) -> PurePosixPath | None:
    """Return where a file in the archive goes, or None when it is not part of the app."""
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or any(p in ("..", "") or ":" in p or "\x00" in p for p in path.parts):
        raise UpdateError(f"The download holds a file that does not belong in it. {_TRY_AGAIN}")
    return None if not path.parts or path.parts[0] == "__MACOSX" else path


def unpack(archive: Path, target: Path, *, strip: str = "", stop: Callable[[], None] = lambda: None) -> None:
    """Unpack a release archive into a new folder, without following links or leaving that folder."""
    try:
        with zipfile.ZipFile(archive) as zf:
            members = zf.infolist()
            total = sum(m.file_size for m in members)
            if total > _MAX_UNPACKED_BYTES:
                raise UpdateError(f"The download is much larger than the app should be. {_TRY_AGAIN}")
            _check_space(target.parent, total)
            target.mkdir()
            for member in members:
                stop()
                path = _safe_member(member.filename)
                if path is None or member.is_dir() or member.filename.endswith("\\"):
                    continue
                if strip:
                    if path.parts[0] != strip:
                        raise UpdateError(f"The download holds a file that does not belong in it. {_TRY_AGAIN}")
                    path = PurePosixPath(*path.parts[1:])
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise UpdateError(f"The download holds a file that does not belong in it. {_TRY_AGAIN}")
                out = target.joinpath(*path.parts)
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, out.open("wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                if os.name != "nt" and mode & 0o111:
                    out.chmod(0o755)
    except (zipfile.BadZipFile, EOFError, NotImplementedError) as exc:
        raise UpdateError(f"The download is damaged. {_TRY_AGAIN}") from exc
    except OSError as exc:
        raise _file_problem(exc) from exc


def version_in(package_dir: Path) -> str:
    try:
        text = (package_dir / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, flags=re.MULTILINE)
    return match.group(1) if match else ""


def _check_signature(install: Install, new: Path) -> None:
    """Refuse a file whose signature says it was changed. Unsigned files pass, because the app has no signature yet."""
    if install.kind == "mac_app" and Path("/usr/bin/codesign").is_file():
        checked = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(new)], capture_output=True, timeout=120, check=False
        )
        if checked.returncode != 0:
            raise UpdateError(f"The new version is damaged or was changed by someone. {_TRY_AGAIN}")
    if os.name == "nt" and new.suffix == ".exe":
        script = "(Get-AuthenticodeSignature -LiteralPath $env:ALLY_CHECK_FILE).Status.ToString()"
        checked = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=120, check=False, env={**os.environ, "ALLY_CHECK_FILE": str(new)},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if not checked.stdout.strip():
            raise UpdateError(f"Windows could not check the new version, so it was not installed. {_TRY_AGAIN}")
        if checked.stdout.strip() not in ("Valid", "NotSigned"):
            raise UpdateError(f"The new version is damaged or was changed by someone. {_TRY_AGAIN}")


def _lay_out(install: Install, archive: Path, work: Path, version: str, stop: Callable[[], None]) -> None:
    """Turn the download into ``work/new``, exactly as it will stand in place of the old files."""
    new = work / "new"
    if install.kind == "windows_installer":
        new.mkdir()
        os.replace(archive, new / INSTALLER_ASSET)
        _check_signature(install, new / INSTALLER_ASSET)
        return
    if install.kind == "handheld":
        from .provisioning import build_clean_handheld_app_zip_bytes

        # The same layout and record that a computer makes, so it later recognises this copy as up to date.
        unpack(archive, work / "source", strip="ally-companion-app", stop=stop)
        packed = work / "handheld.zip"
        packed.write_bytes(build_clean_handheld_app_zip_bytes(work / "source"))
        unpack(packed, new, stop=stop)
        record = {**read_json(install.root / "installed_version.json"), "version": version}
        record.update(bundle_sha256=sha256_file(packed), installed_at=datetime.now().astimezone().isoformat(timespec="seconds"))
        write_json_atomic(new / "installed_version.json", record)
    else:
        unpack(archive, new, strip="ally-companion-app" if install.kind == "folder" else "", stop=stop)
    if install.kind == "mac_app":
        app = new / "Ally Companion.app"
        package = app / "Contents" / "Resources" / "app" / "src" / "ally_companion"
        _check_signature(install, app)
    elif install.kind == "windows_portable":
        package = new / "_internal" / "src" / "ally_companion"
        if not (new / "AllyCompanion.exe").is_file():
            raise UpdateError(f"The download is not complete. {_TRY_AGAIN}")
        _check_signature(install, new / "AllyCompanion.exe")
    else:
        package = new / "src" / "ally_companion"
    if version_in(package) != version:
        raise UpdateError("The download is not the version it should be, so it was not installed.")


def prepare(
    install: Install,
    *,
    say: Callable[..., None] = lambda **_kw: None,
    stop: Callable[[], None] = lambda: None,
    accepted_version: str = "",
) -> dict[str, Any]:
    """Download the newest release and lay it ready in the work folder. The app in use is not touched."""
    if install.problem:
        raise UpdateError(install.problem)
    say(message="Looking for the newest version...", pct=0)
    release = newest_release()
    if release is None or not is_newer(release["version"], __version__):
        raise UpdateError("You already have the newest version.")
    version = release["version"]
    if accepted_version and accepted_version != version:
        raise UpdateError(f"Version {version} came out in the meantime. Check for updates again to see what is new.")
    return _lay_ready(install, release, say, stop)


def prepare_earlier(
    install: Install,
    version: str,
    *,
    say: Callable[..., None] = lambda **_kw: None,
    stop: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """Download an earlier version and lay it ready, as ``prepare`` does. Only a version from the list is accepted."""
    if install.problem:
        raise UpdateError(install.problem)
    say(message="Looking for the earlier version...", pct=0)
    release = next((r for r in _earlier_releases(install) if r["version"] == version), None)
    if release is None:
        raise UpdateError("You cannot go back to that version. Open the list of earlier versions again and choose one from it.")
    return _lay_ready(install, release, say, stop)


def _lay_ready(
    install: Install, release: dict[str, Any], say: Callable[..., None], stop: Callable[[], None]
) -> dict[str, Any]:
    """Download one release, check it, and unpack it in the work folder."""
    from .update_helper import has_old_files, room_for_replacing, work_is_in_use

    version = release["version"]
    asset = _file_for(install, release)
    if asset is None:
        raise UpdateError(f"Version {version} is not ready to download for this computer yet. Try again later.")

    work = install.work_dir
    if work_is_in_use(work):
        raise UpdateError("An update is already being installed. Wait a minute, then try again.")
    if has_old_files(work):
        raise UpdateError("The last update is still being tidied up. Close Ally Companion, open it again, and update then.")
    ready = False
    try:
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        # Marks the folder as in use, so that a second window cannot start over in the middle of this.
        write_json_atomic(work / "plan.json", {"state": "downloading", "helper_pid": os.getpid(), "at": time.time()})
        _check_space(work, asset["size"] + room_for_replacing(install))
        stop()
        expected = _published_checksum(version, install.asset)
        archive = work / "download"
        say(message=f"Downloading version {version}...", bytes_done=0, bytes_total=asset["size"])
        got = _download(
            _file_url(version, install.asset), archive, asset["size"], lambda done: say(bytes_done=done), stop
        )
        listed = asset["digest"].lower()
        if got != expected or (listed.startswith("sha256:") and listed != f"sha256:{got}"):
            raise UpdateError(f"The download is damaged or is not the file that was published. {_TRY_AGAIN}")
        say(message=f"Checking and unpacking version {version}...", pct=100)
        _check_build_proof(release, got)
        _lay_out(install, archive, work, version, stop)
        archive.unlink(missing_ok=True)
        ready = True
    except OSError as exc:
        raise _file_problem(exc) from exc
    finally:
        if not ready:
            shutil.rmtree(work, ignore_errors=True)
    return {"version": version, "work_dir": str(work)}
