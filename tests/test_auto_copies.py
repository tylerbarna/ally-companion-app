"""Automatic backups only ever read saves, and remove nothing but their own old copies."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion.features import auto_copies, save_picker
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult

T0 = 1_700_000_000


class _Runs:
    """Runs the code for the handheld in a process of its own."""

    def run_python(self, code: str, timeout: int = 0) -> CommandResult:
        res = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
        return CommandResult(res.returncode, res.stdout, res.stderr)


def _photo(folder: Path) -> dict[str, Any]:
    """Every file and folder with its content, date and rights."""
    out: dict[str, Any] = {}
    for path in sorted(folder.rglob("*")):
        st = path.lstat()
        out[str(path.relative_to(folder))] = (path.read_bytes() if path.is_file() else b"dir", st.st_mode, path.is_file() and st.st_mtime_ns)
    return out


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.saves = self.root / "Users" / "Player" / "Saved Games"
        self.backups = self.root / "data" / "backups" / "saves"
        self.backups.mkdir(parents=True)
        for game, files in {"Oak": ["farm/one.sav", "farm/deep/two.sav"], "Birch": ["b.sav"]}.items():
            for rel in files:
                path = self.saves / game / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(f"{game} {rel}".encode() * 50)
        where = mock.patch.object(auto_copies, "_backup_dir", lambda *_a: str(self.backups))
        where.start()
        self.addCleanup(where.stop)
        self.tx: Any = _Runs()
        self.before = _photo(self.saves)
        self.addCleanup(lambda: self.assertEqual(_photo(self.saves), self.before, "A SAVE CHANGED"))

    def scan(self) -> dict[str, Any]:
        files = {
            game.name: [[p.as_posix(), p.stat().st_size, int(p.stat().st_mtime)] for p in sorted(game.rglob("*")) if p.is_file()]
            for game in self.saves.iterdir()
        }
        return save_picker.build_save_list({"files": files})

    def copy(self, game: str = "Oak", at: int = T0, **more: Any) -> str:
        return str(auto_copies.make_copy(self.tx, self.scan(), game, now=at, **more)["snapshot_id"])

    def remove(self, *names: str, never: list[str] | None = None, here: bool = True) -> tuple[list[str], dict[str, str]]:
        never = auto_copies.save_folders(self.scan()) if never is None else never
        out = (
            auto_copies.remove_copies_here(self.backups, names, never=never)
            if here else auto_copies.remove_copies(self.tx, names, never=never)
        )
        return out["removed"], {x["snapshot_id"]: x["why"] for x in out["left_alone"]}

    def edit(self, name: str, **changes: Any) -> None:
        path = self.backups / name / "snapshot_manifest.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    def assert_left(self, name: str, *names: str, why: str, **more: Any) -> None:
        before = _photo(self.backups)
        removed, left = self.remove(name, *names, **more)
        self.assertEqual(removed, [])
        self.assertIn(why, left[name])
        self.assertEqual(_photo(self.backups), before)


class CopyTests(_Case):
    def test_a_copy_holds_every_save_and_says_what_it_is(self) -> None:
        mods = [{"name": "Map", "version": "1.2", "on": True}]
        name = self.copy(reason="mods", keep_days=7, mods=mods)
        out = auto_copies.list_copies(self.tx)
        [copy] = out["copies"]
        self.assertEqual(out["left_alone"], [])
        self.assertEqual(
            {k: copy[k] for k in ("snapshot_id", "game", "at", "reason", "keep_until", "forever", "complete", "mods")},
            {"snapshot_id": name, "game": "Oak", "at": T0, "reason": "mods", "keep_until": T0 + 7 * 86400, "forever": False,
             "complete": True, "mods": mods},
        )
        copied = sorted(p.read_bytes() for p in (self.backups / name).rglob("*.sav"))
        self.assertEqual(copied, sorted(p.read_bytes() for p in (self.saves / "Oak").rglob("*.sav")))
        self.assertEqual(copy["bytes"], sum(map(len, copied)))
        self.assertEqual(auto_copies.list_copies_here(self.backups)["copies"], out["copies"])

    def test_a_game_without_files_is_named(self) -> None:
        scan = save_picker.build_save_list({"files": {"Reg": []}, "registry": ["Reg"]})
        with self.assertRaisesRegex(SafetyViolationError, "registry"):
            auto_copies.make_copy(self.tx, scan, "Reg")
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_a_copy_that_lost_a_file_is_not_whole(self) -> None:
        name = self.copy()
        next((self.backups / name).rglob("two.sav")).unlink()
        self.assertFalse(auto_copies.list_copies(self.tx)["copies"][0]["complete"])


class KeepTests(_Case):
    def test_both_sides_stay_alike(self) -> None:
        name = self.copy(keep_days=7)
        here = self.root / "here"
        shutil.copytree(self.backups, here)
        auto_copies.keep_copy(self.tx, name, forever=True)
        auto_copies.keep_copy_here(here, name, forever=True)
        lists = [(folder / name / "snapshot_manifest.json").read_bytes() for folder in (self.backups, here)]
        self.assertEqual(lists[0], lists[1])
        self.assertTrue(json.loads(lists[0])["forever"])
        auto_copies.keep_copy_here(here, "Auto_20200101_000000", forever=True)  # not here, and that is fine

    def test_keeping_one_forever_and_letting_it_go_again(self) -> None:
        old, _new = self.copy(at=T0), self.copy(at=T0 + 9)
        auto_copies.keep_copy(self.tx, old, forever=True)
        self.assertIn("forever", self.remove(old)[1][old])
        auto_copies.keep_copy(self.tx, old, forever=False)
        (self.backups / old / "snapshot_manifest.json.0123abcd.new").write_text("{")  # a cut while keeping it
        self.assertEqual(self.remove(old), ([old], {}))

    def test_only_an_automatic_backup_is_changed(self) -> None:
        name = self.copy()
        self.edit(name, made_by="somebody")
        before = _photo(self.root)
        for wrong in (name, "../saves", "Auto_20200101_000000"):
            with self.assertRaises(SafetyViolationError):
                auto_copies.keep_copy(self.tx, wrong, forever=True)
        self.assertEqual(_photo(self.root), before)


class RemoveTests(_Case):
    def two(self) -> tuple[str, str]:
        return self.copy(at=T0), self.copy(at=T0 + 100)

    def test_an_old_copy_goes_and_everything_else_stays(self) -> None:
        for here in (True, False):
            with self.subTest(here=here):
                other = self.copy("Birch")
                old, new = self.two()
                by_hand = self.backups / "ChosenSaves_20200101_000000"
                shutil.copytree(self.backups / new, by_hand, dirs_exist_ok=True)
                (self.backups / "EmuDeckSaves_20200101_000000.zip").write_bytes(b"zip")
                rest = {k: v for k, v in _photo(self.backups).items() if Path(k).parts[0] != old}
                self.assertEqual(self.remove(old, here=here), ([old], {}))
                self.assertEqual(_photo(self.backups), rest)
                self.assertTrue((self.backups / other).is_dir())

    def test_a_read_only_copy_goes_too(self) -> None:
        old, _ = self.two()
        for path in (self.backups / old).rglob("*.sav"):
            path.chmod(0o444)
        self.assertEqual(self.remove(old), ([old], {}))

    def test_only_a_name_the_automatic_backup_gives(self) -> None:
        old, _new = self.two()
        for name in ("", ".", "..", "saves", f"../saves/{old}", f"{old}/..", str(self.backups / old), "C:\\Users", old + " ",
                     old.lower(), "ChosenSaves_20200101_000000", "ludusavi_latest", old + "\n"):
            with self.subTest(name=name):
                before = _photo(self.root)
                self.assertEqual(self.remove(name)[0], [])
                self.assertEqual(_photo(self.root), before)

    def test_never_the_newest_good_one(self) -> None:
        old, new = self.two()
        self.assert_left(new, why="newest good backup")
        self.assert_left(old, new, why="newest good backup")  # both asked for: nothing would be left
        next((self.backups / new).rglob("one.sav")).write_bytes(b"cut")  # the newer one is damaged
        self.assert_left(old, why="newest good backup")

    def test_never_one_that_is_still_kept(self) -> None:
        old, _ = self.two()
        for changes, why in (({"forever": True}, "forever"), ({"forever": None}, "forever"), ({"keep_until": 9_999_999_999}, "later day"),
                             ({"keep_until": "soon"}, "later day")):
            self.edit(old, **{"forever": False, "keep_until": None, **changes})
            self.assert_left(old, why=why)

    def test_never_what_the_automatic_backup_did_not_make(self) -> None:
        old, new = self.two()
        whole = (self.backups / old / "snapshot_manifest.json").read_text()
        for changes, why in (
            ({"made_by": ""}, "did not make it"), ({"kind": "chosen_saves"}, "did not make it"), ({"format": 2}, "newer version"),
            ({"snapshot_id": new}, "does not fit"), ({"reason": "me"}, "does not fit"), ({"folders": []}, "empty"),
            ({"folders": [{"folder_key": "..", "files": [{"rel_path": "a", "bytes": 1}]}]}, "damaged"),
        ):
            with self.subTest(changes=changes):
                self.edit(old, **changes)
                self.assert_left(old, why=why)
                (self.backups / old / "snapshot_manifest.json").write_text(whole)
        (self.backups / old / "snapshot_manifest.json").write_text(whole[:200])
        self.assert_left(old, why="cannot be read")
        (self.backups / old / "snapshot_manifest.json").unlink()
        self.assert_left(old, why="not a whole automatic backup")

    def test_never_when_a_file_is_in_it_that_the_backup_did_not_put_there(self) -> None:
        old, _ = self.two()
        (self.backups / old / "my own.sav").write_bytes(b"mine")
        self.assert_left(old, why="did not put there")

    def test_never_when_the_backups_and_the_saves_lie_in_each_other(self) -> None:
        old, _ = self.two()
        for path in (self.backups, self.backups / old, self.backups.parent, self.root):
            self.assert_left(old, why="lie in each other", never=[str(path)])
        self.assert_left(old, why="not known where", never=[])

    def test_never_a_list_that_was_copied_into_a_save_folder(self) -> None:
        old, new = self.two()
        # Somebody points the backup folder at the saves, where a folder with a fitting name and list lies.
        fake = self.root / "other" / old
        shutil.copytree(self.backups / old, fake)
        shutil.copytree(self.backups / new, fake.parent / new)
        manifest = json.loads((fake / "snapshot_manifest.json").read_text())
        manifest["folders"][0]["source_path"] = str(fake.parent)
        (fake / "snapshot_manifest.json").write_text(json.dumps(manifest))
        before = _photo(fake.parent)
        out = auto_copies.remove_copies_here(fake.parent, [old], never=[str(self.saves)])
        self.assertIn("same place", out["left_alone"][0]["why"])
        self.assertEqual(_photo(fake.parent), before)

    def link(self, at: Path, to: Path) -> None:
        if os.name == "nt":  # a junction needs no rights, unlike a link
            subprocess.run(["cmd", "/c", "mklink", "/J", str(at), str(to)], check=True, capture_output=True)
        else:
            at.symlink_to(to, target_is_directory=True)
        self.addCleanup(lambda: os.path.lexists(at) and (os.rmdir(at) if os.name == "nt" else os.unlink(at)))

    def test_never_through_a_link(self) -> None:
        old, _new = self.two()
        self.link(self.backups / old / "x", self.saves / "Oak")
        self.assertIn("link", self.remove(old)[1][old])
        self.assertTrue((self.backups / old).is_dir())

    def test_never_a_copy_that_is_a_link_itself(self) -> None:
        old, _new = self.two()
        os.rename(self.backups / old, self.root / "elsewhere")
        self.link(self.backups / old, self.root / "elsewhere")
        before = _photo(self.root / "elsewhere")
        self.assertEqual(self.remove(old)[0], [])
        self.assertEqual(_photo(self.root / "elsewhere"), before)

    def test_never_when_the_backup_folder_is_a_link_to_the_saves(self) -> None:
        old, _ = self.two()
        self.link(self.root / "shortcut", self.backups)
        out = auto_copies.remove_copies_here(self.root / "shortcut", [old], never=auto_copies.save_folders(self.scan()))
        self.assertEqual(out["removed"], [])

    def test_never_a_file_with_a_second_name(self) -> None:
        old, _ = self.two()
        copied = next((self.backups / old).rglob("one.sav"))
        copied.unlink()
        os.link(self.saves / "Oak" / "farm" / "one.sav", copied)
        self.assert_left(old, why="link")

    def test_cut_at_every_step_and_finished_later(self) -> None:
        class Cut(BaseException):
            pass

        steps = 0
        while True:
            for item in list(self.backups.iterdir()):
                shutil.rmtree(item)
            old, new = self.two()
            keep = _photo(self.backups / new)
            count = 0

            def cut(real: Any, limit: int = steps) -> Any:
                def step(*args: Any) -> Any:
                    nonlocal count
                    if count == limit:
                        raise Cut
                    count += 1
                    return real(*args)
                return step

            patches = [mock.patch.object(os, name, cut(getattr(os, name))) for name in ("rename", "chmod", "remove", "rmdir")]
            try:
                for p in patches:
                    p.start()
                self.remove(old)
                finished = True
            except Cut:
                finished = False
            finally:
                for p in patches:
                    p.stop()
            if finished:
                break
            listed = [c["snapshot_id"] for c in auto_copies.list_copies_here(self.backups)["copies"]]
            self.assertEqual(listed, sorted(listed))
            if old in listed:  # not begun yet, so it has to be whole
                self.assertTrue(all(c["complete"] for c in auto_copies.list_copies_here(self.backups)["copies"]))
            self.assertEqual(self.remove(*([old] if old in listed else []))[1], {}, f"cut at step {steps}")
            self.assertEqual([p.name for p in self.backups.iterdir()], [new])
            self.assertEqual(_photo(self.backups / new), keep)
            steps += 1
        self.assertGreater(steps, 8)

    def test_a_folder_in_use_is_left_and_named(self) -> None:
        old, _ = self.two()
        with mock.patch.object(os, "rename", side_effect=PermissionError("in use")):
            self.assert_left(old, why="in use")

    def test_a_damaged_newer_backup_does_not_push_out_a_good_one(self) -> None:
        old, new = self.two()
        path = next((self.backups / new).rglob("one.sav"))
        path.write_bytes(bytes(path.stat().st_size))  # what a power cut can leave: the right size, and only zeros
        self.assertTrue(all(c["complete"] for c in auto_copies.list_copies_here(self.backups)["copies"]))
        self.assert_left(old, why="newest good backup")

    def test_one_with_a_file_missing_goes_only_for_another_that_holds_as_much(self) -> None:
        old, new = self.copy(at=T0), self.copy(at=T0 + 9)
        for name in (old, new):
            self.edit(name, skipped_files=[{"path": "x", "reason": "in use"}])
        meta = json.loads((self.backups / new / "snapshot_manifest.json").read_text())
        self.edit(new, folders=[{**f, "files": f["files"][:-1]} for f in meta["folders"]])
        self.assert_left(old, why="newest good backup")  # the newer one holds less
        self.edit(new, folders=meta["folders"])
        self.assertEqual(self.remove(old), ([old], {}))
        self.assert_left(new, why="newest good backup")  # the last one there is

    def test_a_whole_one_never_goes_for_one_with_a_file_missing(self) -> None:
        old, new = self.two()
        self.edit(new, skipped_files=[{"path": "x", "reason": "in use"}])
        self.assert_left(old, why="newest good backup")

    def test_a_newer_backup_of_another_game_is_no_reason(self) -> None:
        only = self.copy("Oak", at=T0)
        self.copy("Birch", at=T0 + 9)
        self.assert_left(only, why="newest good backup of this game")

    def test_only_its_own_half_written_list_goes_with_it(self) -> None:
        old, _ = self.two()
        for name in ("mine.new", "snapshot_manifest.json.new", "snapshot_manifest.json.0123abcd.new.txt"):
            path = self.backups / old / name
            path.write_text("mine")
            self.assert_left(old, why="did not put there")
            path.unlink()

    def test_a_file_that_a_person_put_in_its_place_stays(self) -> None:
        old, _ = self.two()
        next((self.backups / old).rglob("one.sav")).write_bytes(b"my own")
        self.assert_left(old, why="not the one that the backup put there")

    def test_something_put_in_at_the_last_moment_gives_the_backup_its_name_back(self) -> None:
        old, _ = self.two()
        real = os.rename

        def rename(a: Any, b: Any) -> None:
            real(a, b)
            if ".ally-deleting-" in str(b):
                (Path(b) / "mine.txt").write_text("mine")

        with mock.patch.object(os, "rename", rename):
            self.assertIn("did not put there", self.remove(old)[1][old])
        self.assertEqual((self.backups / old / "mine.txt").read_text(), "mine")
        self.assertFalse([p for p in self.backups.iterdir() if p.name.startswith(".")])

    def test_one_strange_backup_does_not_hide_the_others(self) -> None:
        old, new = self.two()
        path = self.backups / old / "snapshot_manifest.json"
        meta = json.loads(path.read_text())
        meta["folders"][0]["files"][0]["bytes"] = float("inf")
        path.write_text(json.dumps(meta))
        out = auto_copies.list_copies(self.tx)
        self.assertEqual(([c["snapshot_id"] for c in out["copies"]], [x["snapshot_id"] for x in out["left_alone"]]), ([new], [old]))

    def test_deleting_stays_in_one_function(self) -> None:
        folder = Path(auto_copies.__file__).parent
        text = (folder / "auto_copies.py").read_text(encoding="utf-8")
        body = text[text.index("def _remove_one("):text.index("def keep_copy(backup_dir")]
        delete = re.compile(r"\b(remove|unlink|rmdir|rmtree|rename|replace|removedirs|truncate|move)\(")
        self.assertEqual(sorted(delete.findall(body)), ["remove", "rename", "rename", "rmdir", "rmdir", "rmdir"])
        # Outside of it, only the list inside a copy is written anew.
        self.assertEqual(delete.findall(text.replace(body, "")), ["replace"])
        self.assertIn('path = os.path.join(folder, MANIFEST)\n    tmp = f"{path}.{secrets.token_hex(4)}.new"\n    with open(tmp, "x"', text)
        self.assertNotIn("rmtree", text)
        self.assertEqual(delete.findall((folder / "auto_backup.py").read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    unittest.main()
