"""Update a published release to the newest published one, with the app's own Get Updates, as a person would.

try_windows_installer.py does this before a release, with a server of its own. This one uses the real files on GitHub
and runs after a release. It installs the app for real, so with an installer it only runs on GitHub's own computers.

    python packaging/try_published_update.py 1.0.0 1.1.0
    python packaging/try_published_update.py 1.0.0 1.1.0 --portable-only
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "packaging")]

from try_windows_installer import QUIET, check, wait

from ally_companion import update_helper, updates

SETTINGS = {"mode": "remote_ssh", "host": "", "pc_streaming_host": "keep-me"}


def download(version: str, name: str, folder: Path) -> Path:
    target = folder / name
    address = f"https://github.com/{updates.REPO}/releases/download/v{version}/{name}"
    with urllib.request.urlopen(address, timeout=60) as answer, target.open("wb") as out:
        shutil.copyfileobj(answer, out)
    return target


class Page:
    """The page of an app that was just opened, and its buttons."""

    def __init__(self, exe: Path, said: Path, env: dict[str, str]) -> None:
        with said.open("w") as out:
            subprocess.Popen([str(exe), "web", "--app"], cwd=exe.parent, stdout=out, stderr=out, env=env)
        found = wait("the app to open", lambda: re.findall(r"one-time link: (\S+)", said.read_text()), show=said.read_text)
        time.sleep(3)
        jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        self.web = urllib.request.build_opener(urllib.request.ProxyHandler({}), jar)
        self.web.open(found[-1]).read()
        self.root = found[-1].split("/launch")[0]
        token = re.search(r"const TOKEN = (.*?);", self.web.open(self.root + "/").read().decode())
        assert token is not None
        self.headers = {"X-Ally-Token": json.loads(token[1]), "Content-Type": "application/json"}

    def call(self, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        return json.loads(self.web.open(urllib.request.Request(self.root + path, headers=self.headers, data=data)).read())

    def ask_for_updates(self) -> dict[str, Any]:
        """Many programs share the address of a GitHub computer, so GitHub may ask to come back later."""
        for attempt in range(6):
            try:
                self.call("/api/updates/check", {})
                break
            except urllib.error.HTTPError as exc:
                print(f"GitHub did not answer ({exc.code}: {exc.read()[:200]!r}).", flush=True)
                if attempt == 5:
                    raise
                time.sleep(30)
        answer: dict[str, Any] = self.call("/api/updates")
        return answer


def update(kind: str, exe: Path, base: Path, old: str, new: str) -> None:
    app, settings = exe.parent, base / f"{kind} settings"
    settings.mkdir()
    (settings / "config.json").write_text(json.dumps(SETTINGS), encoding="utf-8")
    (app / "my notes.txt").write_text("mine", encoding="utf-8")
    env = {**os.environ, "ALLY_COMPANION_CONFIG_DIR": str(settings)}
    work, result = app / updates.WORK_DIR_NAME, settings / "last-update.json"

    def version() -> str:
        return updates.version_in(app / "_internal" / "src" / "ally_companion")

    def state() -> dict[str, Any]:
        return {"plan": updates.read_json(work / "plan.json"), "result": updates.read_json(result), "version": version()}

    check(f"{kind}: starts as {old}", version() == old, version())
    page = Page(exe, base / f"{kind}.txt", env)
    try:
        seen = page.ask_for_updates()
        check(f"{kind}: Get Updates offers {new}", seen["available"] and seen["newest"] == new and seen["can_update"], seen)
        job = page.call("/api/updates/install", {"version": new})["job"]["job_id"]

        def over() -> Any:
            return next((j for j in page.call("/api/jobs")["jobs"] if j["job_id"] == job and j["status"] in ("completed", "failed")), None)

        done = wait("the download", over, 240)
        check(f"{kind}: the download is checked and laid ready", done["status"] == "completed", done)

        def finished() -> bool:
            said = updates.read_json(result)  # the page deletes this once it has shown it
            if said.get("ok") is False:
                raise SystemExit(f"FAILED: {kind}: the new version was not kept. {said}")
            return version() == new and not work.exists()

        wait("the update to finish", finished, 300, show=state)
        check(f"{kind}: the new version runs", bool(update_helper._programs_in(app)))
        kept = json.loads((settings / "config.json").read_text(encoding="utf-8"))
        same = {name: kept.get(name) for name in SETTINGS}
        check(f"{kind}: settings and the person's own file are kept", same == SETTINGS and (app / "my notes.txt").is_file(), same)
    finally:
        for pid in update_helper._programs_in(app):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
    wait("the app to close", lambda: not update_helper._programs_in(app), 30)


def main() -> int:
    old, new = sys.argv[1], sys.argv[2]
    portable_only = "--portable-only" in sys.argv[3:]
    if sys.platform != "win32":
        raise SystemExit("This is for Windows.")
    if not portable_only and os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("The installer changes this computer for real, so it only runs on GitHub's own Windows computers.")
    base = Path(tempfile.mkdtemp(prefix="ally_published_")).resolve()
    try:
        with zipfile.ZipFile(download(old, updates.PORTABLE_ASSET, base)) as packed:
            packed.extractall(base / "portable")
        update("portable folder", next((base / "portable").rglob("AllyCompanion.exe")), base, old, new)
        if portable_only:
            return 0

        import winreg

        def listed(name: str) -> str:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, update_helper.UNINSTALL_KEY) as key:
                return str(winreg.QueryValueEx(key, name)[0])

        setup = download(old, updates.INSTALLER_ASSET, base)
        subprocess.run([str(setup), *QUIET, "/CURRENTUSER"], check=True, timeout=300)
        app = Path(listed("InstallLocation"))
        update("installed app", app / "AllyCompanion.exe", base, old, new)
        check("installed app: Windows lists the new version", listed("DisplayVersion") == new, listed("DisplayVersion"))
        subprocess.run([str(app / "unins000.exe"), *QUIET], check=True, timeout=120)
        wait("the app to be removed", lambda: not (app / "AllyCompanion.exe").exists(), 60)
        print("ok: installed app: it can still be removed", flush=True)
        return 0
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
