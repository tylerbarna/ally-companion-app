"""The Install button for Thunderstore mods: it brings what the mod needs, and adds nothing before a yes."""

from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path
from unittest import mock

from ally_companion.config import CompanionConfig
from ally_companion.features.mods import search, sources, thunderstore
from ally_companion.safety import SafetyViolationError
from ally_companion.web import server as web_server
from ally_companion.web import ui
from tests.test_mod_search import SMAPI_FILES, smapi_installer
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport

PAGE = ["manifest.json", "icon.png", "README.md"]
# The needs and layouts of the real packages, read on 23 December 2026.
PACKAGES = {
    "Thunderstore/lovely": ([], ["winmm.dll", "lovely/config.toml"]),
    "Steamodded/Steamodded": (["Thunderstore-lovely-0.9.0"], ["version.lua", "lovely/core.toml"]),
    "just_frostice482/Amulet": (["Steamodded-Steamodded-1.0.0"], ["talisman.lua", "lovely.toml"]),
    "spectralpack/Cryptid": (["just_frostice482-Amulet-3.5.4", "Steamodded-Steamodded-1.1814.0"], ["Cryptid.lua", "lovely/a.toml"]),
}


class _Thunderstore:
    def __init__(self) -> None:
        self.downloaded: list[str] = []
        self.broken = self.elsewhere = ""

    def _github(self, url: str):
        if self.broken == "github":
            raise urllib.error.HTTPError(url, 403, "asked too often", {}, io.BytesIO())
        is_list = url.endswith("/repos/Pathoschild/SMAPI/releases/latest")
        files = [{"name": f["name"], "browser_download_url": f["url"]} for f in SMAPI_FILES]
        if not is_list:
            self.downloaded.append(url)
        resp = io.BytesIO(json.dumps({"tag_name": "4.5.2", "assets": files}).encode() if is_list else smapi_installer())
        resp.geturl = lambda: self.elsewhere or "https://release-assets.githubusercontent.com/x"  # type: ignore[attr-defined]
        return resp

    def __call__(self, req, timeout=0):
        parts = urllib.parse.urlsplit(req.full_url)
        if parts.netloc.endswith("github.com"):
            return self._github(req.full_url)
        key = "/".join(parts.path.strip("/").split("/")[3:5] if "/api/" in parts.path else parts.path.strip("/").split("/")[2:4])
        if key not in PACKAGES or key == self.broken:
            raise urllib.error.HTTPError(req.full_url, 404, "gone", {}, io.BytesIO())
        needs, files = PACKAGES[key]
        if "/api/" in parts.path:
            url = f"https://thunderstore.io/package/download/{key}/1.0.0/"
            body = json.dumps({"latest": {"download_url": url, "dependencies": needs}}).encode()
        else:
            self.downloaded.append(key.split("/")[1])
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for f in (*files, *PAGE):
                    z.writestr(f, "x")
            body = buf.getvalue()
        resp = io.BytesIO(body)
        resp.geturl = lambda: self.elsewhere or "https://ccdn.thunderstore.io/live/x.zip"  # type: ignore[attr-defined]
        return resp


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.game = self.root / "Balatro"
        self.game.mkdir()
        self.mods = self.root / "Roaming" / "Balatro" / "Mods"
        self.site = _Thunderstore()
        for patch in (
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.root / "cfg")}),
            mock.patch.object(sources.urllib.request, "urlopen", self.site),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def _serve(self, **kw) -> None:
        cfg = CompanionConfig(mode="remote_ssh", host="handheld", data_root=str(self.root / "data"))
        server, self.state = web_server.create_server(port=0, cfg=cfg, ssh_dir=self.root / "ssh", **kw)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for stop in (self.state.cleanup, server.server_close, server.shutdown):
            self.addCleanup(stop)

    def _start_server(self) -> None:
        self._serve(transport_override=_TempHandheldTransport(extra_env={"APPDATA": str(self.root / "Roaming")}))

    def _ask(self, path: str, **body):
        conn = http.client.HTTPConnection("127.0.0.1", self.state.port, timeout=60)
        game = {"game_name": "Balatro", "install_dir": str(self.game), "adapter": "balatro"}
        conn.request("POST", path, json.dumps({**game, **body}), {
            "Origin": f"http://127.0.0.1:{self.state.port}", "X-Ally-Token": self.state.token,
            "Content-Type": "application/json",
        })
        answer = json.loads(conn.getresponse().read())
        conn.close()
        if "job" not in answer:
            return answer
        for _ in range(300):
            job = self.state.job_manager.get(answer["job"]["job_id"])
            if job.status in ("completed", "failed", "cancelled"):
                return job
            time.sleep(0.05)
        self.fail("the job did not finish")

    def _download(self, package: str = "spectralpack-Cryptid"):
        return self._ask("/api/mods/thunderstore/download", package=package)

    def test_a_mod_arrives_with_what_it_needs_and_only_after_a_yes(self) -> None:
        self._start_server()
        job = self._download()
        self.assertEqual(job.status, "completed", job.error)
        titles = [m["title"] for m in job.result["mods"]]
        self.assertEqual(titles, ["lovely", "Steamodded", "Amulet", "Cryptid"])  # what is needed comes first
        self.assertEqual(list(self.game.iterdir()), [])
        self.assertFalse(self.mods.exists())

        done = self._ask("/api/mods/install-set", mods=job.result["mods"])
        self.assertEqual((done.result["added"], done.result["error"]), (titles, ""))
        self.assertTrue((self.game / "winmm.dll").is_file())
        for path in ("Steamodded-Steamodded/lovely/core.toml", "just_frostice482-Amulet/lovely.toml", "spectralpack-Cryptid/Cryptid.lua"):
            self.assertTrue((self.mods / path).is_file(), path)
        self.assertEqual(list(self.state.get_staging_root().iterdir()), [])  # no downloads left behind

        self.site.downloaded.clear()
        self.assertEqual([m["title"] for m in self._download().result["mods"]], ["Cryptid"])
        self.assertEqual(self.site.downloaded, ["Cryptid"])

    def test_mods_added_by_hand_count_and_turned_off_ones_are_named(self) -> None:
        self._start_server()
        (self.game / "version.dll").touch()
        (self.mods / "smods-1.0.0-beta").mkdir(parents=True)
        (self.mods.parent / "Mods.disabled" / "Amulet").mkdir(parents=True)
        job = self._download()
        self.assertEqual([m["title"] for m in job.result["mods"]], ["Cryptid"])
        self.assertEqual(job.result["turned_off"], ["Amulet"])

    def test_a_problem_part_way_leaves_nothing_behind(self) -> None:
        self._start_server()
        self.site.broken = "Steamodded/Steamodded"
        job = self._download()
        self.assertEqual((job.status, self.site.downloaded), ("failed", []))
        self.assertIn("Steamodded is no longer on Thunderstore", job.error)
        self.site.broken, self.site.elsewhere = "", "https://thunderstore.io.example.com/x.zip"
        self.assertIn("not secure", self._download().error)
        self.assertEqual(list(self.state.get_staging_root().iterdir()), [])

    def test_the_rest_is_not_added_when_a_needed_mod_fails(self) -> None:
        self._start_server()
        mods = self._download().result["mods"]
        self.state.get_staged_mod(mods[1]["stage_id"]).write_bytes(b"damaged")
        done = self._ask("/api/mods/install-set", mods=mods)
        self.assertEqual(done.result["added"], ["lovely"])
        self.assertIn("Steamodded could not be added", done.result["error"])
        self.assertFalse((self.mods / "spectralpack-Cryptid").exists())
        self.assertEqual(list(self.state.get_staging_root().iterdir()), [])

    def test_only_thunderstore_mods_for_games_the_app_knows_are_fetched(self) -> None:
        self._start_server()
        for package in ("", "no", "../x-y", "a-b/c", "a-b?x"):
            with self.subTest(package):
                self.assertIn("not a mod from Thunderstore", self._download(package).error)
        answer = self._ask("/api/mods/thunderstore/download", package="a-b", adapter="generic")
        self.assertIn("Open the mod's page", json.dumps(answer))
        with self.assertRaises(SafetyViolationError):
            sources.download_mod_file("https://evil.example/x", self.root / "x", max_bytes=9, only_from=("thunderstore.io",))

    def test_smapi_is_fetched_and_put_beside_the_game_after_a_yes(self) -> None:
        self._start_server()
        stardew = {"game_name": "Stardew Valley", "adapter": "smapi"}
        (self.game / "Stardew Valley.deps.json").write_text("{}", encoding="utf-8")
        job = self._ask("/api/mods/thunderstore/download", package="Pathoschild-SMAPI", **stardew)
        self.assertEqual(job.status, "completed", job.error)
        self.assertEqual([m["title"] for m in job.result["mods"]], ["SMAPI"])
        self.assertEqual(self.site.downloaded, ["https://github.com/x/installer.zip"])
        self.assertEqual([p.name for p in self.game.iterdir()], ["Stardew Valley.deps.json"])
        done = self._ask("/api/mods/install-set", mods=job.result["mods"], **stardew)
        self.assertEqual((done.result["added"], done.result["error"]), (["SMAPI"], ""))
        self.assertTrue((self.game / "StardewModdingAPI.exe").is_file())
        self.assertTrue((self.game / "smapi-internal" / "0Harmony.dll").is_file())
        self.assertEqual(list(self.state.get_staging_root().iterdir()), [])

        other = self._ask("/api/mods/thunderstore/download", package="spectralpack-Cryptid", **stardew)
        self.assertIn("Open the mod's page", json.dumps(other))
        self.site.elsewhere = "https://github.com.example.com/x.zip"
        self.assertIn("not secure", self._ask("/api/mods/thunderstore/download", package="Pathoschild-SMAPI", **stardew).error)
        self.site.broken = "github"
        self.assertIn("Could not reach GitHub", self._ask("/api/mods/thunderstore/download", package="Pathoschild-SMAPI", **stardew).error)

    def test_preview_mode_shows_it_without_the_internet(self) -> None:
        self._serve(demo=True)
        mods = self._download().result["mods"]
        self.assertEqual(self._ask("/api/mods/install-set", mods=mods).result["added"], ["Sample helper", "Cryptid"])
        self.assertEqual(self.site.downloaded, [])


class NeedsTests(unittest.TestCase):
    def test_a_loader_counts_as_there_only_when_it_is_in_the_game_folder(self) -> None:
        for name in ("lovely", "BepInExPack", "BepInExPack_Valheim"):
            self.assertEqual(thunderstore.installed_state("x", name, {"loader": {"installed": True}, "mods": []}), "on")
            self.assertEqual(thunderstore.installed_state("x", name, {"loader": {"installed": False}, "mods": [{"name": name}]}), "")
        manager = "BepInEx_Configuration_Manager"  # a mod, not the loader
        self.assertEqual(thunderstore.installed_state("x", manager, {"loader": {"installed": True}, "mods": []}), "")
        listing = {"mods": [{"name": "R2API.Core", "enabled": True}]}
        self.assertEqual(thunderstore.installed_state("RiskofThunder", "R2API_Core", listing), "on")

    def test_mods_that_need_each_other_or_very_many_others_end(self) -> None:
        def circle(owner: str, name: str):
            return {"owner": owner, "name": name, "url": "", "needs": [["o", "b" if name == "a" else "a"]]}

        def endless(owner: str, name: str):
            return {"owner": owner, "name": name, "url": "", "needs": [["o", name + "x"]]}

        with mock.patch.object(thunderstore, "_ask", circle):
            self.assertEqual([p["name"] for p in thunderstore.mods_to_add("o", "a", {})[0]], ["b", "a"])
        with mock.patch.object(thunderstore, "_ask", endless), self.assertRaisesRegex(SafetyViolationError, "too many others"):
            thunderstore.mods_to_add("o", "a", {})

    def test_mods_for_another_loader_are_refused(self) -> None:
        def answer(owner, name):
            return {"owner": owner, "name": name, "url": "", "needs": [["LavaGang", "MelonLoader"]]}

        for ready in (False, True):
            with (
                mock.patch.object(thunderstore, "_ask", answer),
                self.assertRaisesRegex(SafetyViolationError, "BluePrince QoL needs MelonLoader"),
            ):
                thunderstore.mods_to_add("RedSocket", "BluePrince_QoL", {"loader": {"installed": ready}, "mods": []})

    def test_a_busy_site_is_asked_again(self) -> None:
        busy = [urllib.error.HTTPError("u", 429, "busy", {"Retry-After": "3"}, io.BytesIO()) for _ in range(9)]
        good = {"latest": {"download_url": "https://thunderstore.io/x", "dependencies": []}}
        with mock.patch.object(thunderstore.time, "sleep") as slept:
            with mock.patch.object(thunderstore, "_read_json", side_effect=[*busy[:2], good]):
                self.assertEqual(thunderstore._ask("o", "a")["url"], "https://thunderstore.io/x")
            self.assertEqual([c.args[0] for c in slept.call_args_list], [3, 3])
            with (
                mock.patch.object(thunderstore, "_read_json", side_effect=busy),
                self.assertRaisesRegex(SafetyViolationError, "is busy"),
            ):
                thunderstore._ask("o", "a")

    def test_install_is_only_offered_where_the_app_knows_the_folder(self) -> None:
        for adapter, offered in (("bepinex", True), ("generic", False)):
            with (
                self.subTest(adapter),
                mock.patch.object(search, "search_nexus_mods", return_value=[]),
                mock.patch.object(search, "search_thunderstore_mods", return_value=[{"name": "A", "downloads": 1, "package": "o-A"}]),
                mock.patch.object(search, "curated_loaders", return_value=[]),
            ):
                self.assertEqual("package" in search.search_mods(adapter, "Game", online=True)["results"][0], offered)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class InstalledLabelTests(unittest.TestCase):
    def test_a_row_says_when_its_mod_is_already_there(self) -> None:
        html = ui.render_console_html("t")
        at = html.index("function isPackageAdded(")
        js = html[at:html.index("\n}\n", at) + 3] + """
const installedMods = [{name: "Steamodded-Steamodded"}, {name: "R2API.Core"}];
console.log(["Steamodded-Steamodded", "RiskofThunder-R2API_Core", "a-Other"].map(isPackageAdded).join());"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(out.stdout.strip(), "true,true,false", out.stderr)


if __name__ == "__main__":
    unittest.main()
