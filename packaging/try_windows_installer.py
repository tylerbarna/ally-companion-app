"""Install, update and remove the app with its real Windows installer, on one of GitHub's throwaway computers.

An installed app that cannot update itself could never be repaired from here, so a release needs this to pass:
install, open, a download that breaks off, a new version that cannot start (the old one must come back), a good
update, and removing the app, which must leave the person's settings alone.

It installs for real, so it refuses to run anywhere else.

    python packaging/try_windows_installer.py ISCC.exe Ally-Companion-Setup.exe
"""

from __future__ import annotations

import hashlib
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

QUIET = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]


def wait(what: str, done: Callable[[], Any], seconds: float = 90, *, show: Callable[[], Any] = lambda: "") -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = done()
        if found:
            return found
        time.sleep(0.25)
    raise SystemExit(f"FAILED: waited {seconds:.0f} seconds for: {what}. {show()}")


def check(what: str, ok: bool, details: object = "") -> None:
    if not ok:
        raise SystemExit(f"FAILED: {what}. {details}")
    print(f"ok: {what}", flush=True)


def file_details(file: Path) -> list[str]:
    """Read what Windows shows under Properties, Details: the product and its version."""
    ask = "$v = (Get-Item -LiteralPath $env:FILE_TO_READ).VersionInfo; $v.ProductName; $v.ProductVersion"
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ask],
        env={**{k: v for k, v in os.environ.items() if k != "PSModulePath"}, "FILE_TO_READ": str(file)},
        capture_output=True, text=True, check=True, timeout=60,
    )
    print(f"{file.name}: {done.stdout.splitlines()}", flush=True)  # Inno fills these up with spaces
    return [line.strip() for line in done.stdout.splitlines()]


def build_newer_app(folder: Path, version: str) -> Path:
    """Build the app once more under a higher version number.

    Changing the number in a finished app is not enough: the program runs a compiled copy of its code, and would go on
    saying that it is the old version.
    """
    skip = shutil.ignore_patterns(".git", ".venv", "node_modules", "__pycache__", "dist", "build", "mobile", "tests")
    shutil.copytree(ROOT, folder, ignore=skip)
    about = folder / "src" / "ally_companion" / "__init__.py"
    text = re.sub(r"(?m)^__version__ = .*$", f'__version__ = "{version}"', about.read_text(encoding="utf-8"))
    about.write_text(text, encoding="utf-8")
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "ERROR", "packaging/ally_companion.spec"],
        cwd=folder, check=True, timeout=300,
    )
    app = folder / "dist" / "AllyCompanion"
    checker = folder / "packaging" / "check_packaged_app.py"  # beside the new version number, so it asks for that one
    subprocess.run([sys.executable, str(checker), str(app / "AllyCompanion.exe")], check=True, timeout=120)
    return app


def make_setup(iscc: Path, folder: Path, version: str) -> bytes:
    """Pack the app in this folder into an installer."""
    script = folder / "packaging" / "windows_installer.iss"
    subprocess.run([str(iscc), "/Q", f"/DMyAppVersion={version}", str(script)], check=True, timeout=300)
    return (folder / "dist" / "installer" / "Ally-Companion-Setup.exe").read_bytes()


def main() -> int:
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("This installs and removes the app for real, so it only runs on GitHub's own Windows computers.")
    import winreg

    iscc, setup = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
    base = Path(tempfile.mkdtemp(prefix="ally_installer_")).resolve()
    settings = base / "settings"
    settings.mkdir()
    (settings / "config.json").write_text(json.dumps({"mode": "remote_ssh", "host": "", "pc_streaming_host": "keep-me"}))
    os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(settings)

    from ally_companion import __version__ as old
    from ally_companion import update_helper, updates
    from tests.test_updates import NEW, _GitHub

    github = _GitHub()
    os.environ["ALLY_COMPANION_UPDATE_SERVER"] = github.url

    def listed(name: str) -> str:
        """Read one value from Windows' list of installed apps."""
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, update_helper.UNINSTALL_KEY) as key:
                return str(winreg.QueryValueEx(key, name)[0])
        except OSError:
            return ""

    no_check = "/MERGETASKS=!updatecheck"  # the same as taking away the tick beside the daily look for a new version
    subprocess.run([str(setup), *QUIET, "/CURRENTUSER", no_check, f"/LOG={base / 'setup.log'}"], check=True, timeout=300)
    app = Path(listed("InstallLocation"))
    exe = app / "AllyCompanion.exe"
    check("the app is installed for this person only", exe.is_file() and Path.home() in app.parents, app)
    check("Windows lists the right version", listed("DisplayVersion") == old, listed("DisplayVersion"))
    shortcut = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Ally Companion.lnk"
    check("it is in the Start menu", shortcut.is_file())
    for file in (exe, setup):
        shown = file_details(file)
        check(f"the details of {file.name} name the product and the version", shown == ["Ally Companion", old], shown)

    def daily_look() -> Any:
        return json.loads((settings / "config.json").read_text(encoding="utf-8")).get("update_check_enabled")

    check("the daily look for a new version can be refused while installing", daily_look() is False, daily_look())
    subprocess.run([sys.executable, str(ROOT / "packaging" / "check_packaged_app.py"), str(exe)], check=True, timeout=120)
    (app / "my notes.txt").write_text("mine")

    work = app / updates.WORK_DIR_NAME
    result_file = settings / "last-update.json"

    def files() -> dict[str, str]:
        return {
            str(p.relative_to(app)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in app.rglob("*")
            if p.is_file() and not str(p.relative_to(app)).startswith(updates.WORK_DIR_NAME)
        }

    def version() -> str:
        return updates.version_in(app / "_internal" / "src" / "ally_companion")

    def state() -> dict[str, Any]:
        return {"plan": updates.read_json(work / "plan.json"), "result": updates.read_json(result_file), "version": version()}

    def close_app() -> None:
        for pid in update_helper._programs_in(app):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
        wait("the app to close", lambda: not update_helper._programs_in(app), 30)

    def open_page(name: str) -> Callable[..., Any]:
        """Open the installed app and return a way to press the buttons of its page."""
        said = base / f"{name}.txt"
        with said.open("w") as out:
            subprocess.Popen([str(exe), "web", "--app"], cwd=app, stdout=out, stderr=out)
        link = wait("the app to open", lambda: re.findall(r"one-time link: (\S+)", said.read_text()), show=said.read_text)[-1]
        time.sleep(3)
        jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        web = urllib.request.build_opener(urllib.request.ProxyHandler({}), jar)
        web.open(link).read()
        root = link.split("/launch")[0]
        found = re.search(r"const TOKEN = (.*?);", web.open(root + "/").read().decode())
        assert found is not None
        headers = {"X-Ally-Token": json.loads(found[1]), "Content-Type": "application/json"}

        def call(path: str, body: dict[str, Any] | None = None) -> Any:
            data = None if body is None else json.dumps(body).encode()
            return json.loads(web.open(urllib.request.Request(root + path, headers=headers, data=data)).read())

        return call

    def update(call: Callable[..., Any]) -> dict[str, Any]:
        job = call("/api/updates/install", {"version": NEW})["job"]["job_id"]

        def over() -> dict[str, Any] | None:
            jobs = call("/api/jobs")["jobs"]
            return next((j for j in jobs if j["job_id"] == job and j["status"] in ("completed", "failed")), None)

        done: dict[str, Any] = wait("the download", over)
        return done

    before = files()

    newer = base / "newer"
    new_app = build_newer_app(newer, NEW)
    good_setup = make_setup(iscc, newer, NEW)
    (new_app / "_internal" / "base_library.zip").unlink()
    github.publish(updates.INSTALLER_ASSET, make_setup(iscc, newer, NEW))
    call = open_page("first")
    status = call("/api/updates")
    check("the installed app can update itself", status["kind"] == "windows_installer" and status["can_update"], status)
    github.cut_after = 100_000
    cut = update(call)
    why = re.search("lost during the download|did not arrive complete", cut["error"] or "")
    check("a download that breaks off is refused", cut["status"] == "failed" and why is not None, cut)
    check("and changes nothing", files() == before)
    github.cut_after = None

    done = update(call)
    check("the version that cannot start is downloaded", done["status"] == "completed", done)
    result = wait("the old version to come back", lambda: updates.read_json(result_file), 300, show=state)
    print(result["message"], flush=True)
    wait("everything to be tidied up", lambda: not work.exists(), 90, show=state)
    after = files()
    changed = sorted(n for n in {**before, **after} if before.get(n) != after.get(n) and not n.startswith("unins000."))
    check("the old version is back, file by file", not result["ok"] and not changed, changed[:10])
    check("Windows lists the old version again", listed("DisplayVersion") == old, listed("DisplayVersion"))
    close_app()
    result_file.unlink(missing_ok=True)

    # "Update on Handheld" from a computer, first with the version that cannot start. It is still the one on offer.
    from ally_companion import provisioning
    from ally_companion.safety import SafetyViolationError
    from ally_companion.transport import LocalWindowsTransport

    def from_a_computer(wanted: str, **more: bool) -> None:
        there = {"folder": str(app), "version": version()}
        provisioning._update_program(LocalWindowsTransport(), there, wanted, **more)

    try:
        from_a_computer(NEW)
        check("a computer hears that the new version did not start", False)
    except SafetyViolationError as exc:
        check("a computer hears that the new version did not start", "did not start properly" in str(exc), exc)
    wait("the program files to be free", lambda: not update_helper._programs_in(app), 60)
    changed = sorted(n for n, digest in files().items() if before.get(n) != digest and not n.startswith("unins000."))
    check("the old version is back after that too", version() == old and not changed, changed[:10])

    github.publish(updates.INSTALLER_ASSET, good_setup)
    from_a_computer(NEW)
    check("a computer can update the installed app", version() == NEW and listed("DisplayVersion") == NEW, state())
    github.tag = f"v{old}"
    github.publish(updates.INSTALLER_ASSET, setup.read_bytes())
    from_a_computer(old, allow_older=True)
    check("and take it back to its own version", version() == old and listed("DisplayVersion") == old, state())
    github.tag = f"v{NEW}"
    wait("the helper to be gone", lambda: not work.exists() or not update_helper.work_is_in_use(work), 60)

    github.publish(updates.INSTALLER_ASSET, good_setup)
    call = open_page("second")
    call("/api/updates/switch", {"on": True})
    done = update(call)
    check("the good version is downloaded", done["status"] == "completed", done)

    def finished() -> bool:
        said = updates.read_json(result_file)  # the page deletes this once it has shown it
        if said.get("ok") is False:
            raise SystemExit(f"FAILED: the good version was not kept. {said}")
        return version() == NEW and not work.exists()

    wait("the update to finish", finished, 300, show=state)
    check("Windows lists the new version", listed("DisplayVersion") == NEW, listed("DisplayVersion"))
    check("an update leaves the choice in the app alone", daily_look() is True, daily_look())
    kept = json.loads((settings / "config.json").read_text(encoding="utf-8"))
    check("settings and the person's own file are kept", kept["pc_streaming_host"] == "keep-me" and (app / "my notes.txt").is_file())

    close_app()
    # Closing the app may or may not have cut off the removal of the old version. Make sure that there is a rest of it.
    rest = app / f"{updates.WORK_DIR_NAME}-old-1" / "previous" / "_internal"
    rest.mkdir(parents=True)
    (rest / "old.dll").write_text("old")
    subprocess.run([str(app / "unins000.exe"), *QUIET], check=True, timeout=120)
    wait("the app to be removed", lambda: not exe.exists() and not listed("DisplayVersion"), 60)
    check("removing it takes the shortcut away and keeps the settings", not shortcut.exists() and (settings / "config.json").is_file())

    def left() -> list[str]:
        return sorted(str(p.relative_to(app)) for p in app.rglob("*") if p.is_file())

    # The program that removes the app can only remove itself after it has ended, a moment later.
    wait("only the person's own file to be left", lambda: left() == ["my notes.txt"], 30, show=lambda: left()[:10])
    print("ok: only the person's own file is left", flush=True)
    github.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
