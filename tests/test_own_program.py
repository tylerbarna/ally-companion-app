"""The program file with the app's name, which lists of programs such as Armoury Crate's need."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ally_companion import own_program, pairing_wizard, provisioning

ROOT = Path(__file__).resolve().parents[1]


def shortcut_of(path: Path) -> list[str]:
    script = f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{path}'); $s.TargetPath; $s.Arguments; $s.IconLocation"
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=60, check=True,
    )
    return [line.strip() for line in done.stdout.splitlines()]


class OwnProgram(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.local = Path(folder.name).resolve() / "Local"
        self.app = self.local / "AllyCompanion" / "app"
        self.start = self.local / "AllyCompanion" / "start"
        self.menu = Path(folder.name).resolve() / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        (self.app / "launchers").mkdir(parents=True)
        self.menu.mkdir(parents=True)
        self.opened = self.app / "opened.txt"
        (self.app / own_program.CMD).write_bytes(b"@echo off\r\n")
        package = self.app / "src" / "ally_companion"
        package.mkdir(parents=True)
        (package / "__main__.py").write_text(
            f"import ctypes, os\nwith open({str(self.opened) + '.tmp'!r}, 'w') as fh:\n"
            "    fh.write(f'{ctypes.windll.kernel32.GetConsoleWindow()}|{os.getcwd()}')\n"
            f"os.replace({str(self.opened) + '.tmp'!r}, {str(self.opened)!r})\n", encoding="utf-8",
        )
        (self.app / own_program.SHORTCUT_SCRIPT).write_bytes(
            (ROOT / own_program.SHORTCUT_SCRIPT).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        )
        self.shortcut = self.menu / "Ally Companion.lnk"
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local), "APPDATA": str(self.menu.parents[3])})
        env.start()
        self.addCleanup(env.stop)
        self.desktop = Path(folder.name).resolve() / "OneDrive" / "Desktop"
        self.desktop.mkdir(parents=True)
        place = mock.patch.object(own_program, "_desktop", return_value=self.desktop)
        place.start()
        self.addCleanup(place.stop)

    def make_shortcut(self) -> None:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
             str(self.app / own_program.SHORTCUT_SCRIPT), "-StartMenuOnly", "-ProgramsDir", str(self.menu)],
            capture_output=True, timeout=60, check=True,
        )

    def point_at(self, target: Path, arguments: str) -> None:
        script = (
            f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{self.shortcut}'); "
            f"$s.TargetPath='{target}'; $s.Arguments='{arguments}'; $s.Save()"
        )
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=60, check=True)

    @unittest.skipIf(os.name == "nt", "for the other systems")
    def test_nothing_happens_on_other_systems(self) -> None:
        self.shortcut.write_bytes(b"x")
        self.assertIsNone(own_program.make(self.app))
        self.assertFalse(own_program.renew(self.app))
        self.assertFalse(self.start.exists())

    def test_the_icon_is_one_windows_can_read(self) -> None:
        icon = own_program._icon()
        self.assertEqual(icon[:6], b"\0\0\1\0\1\0")
        self.assertEqual(int.from_bytes(icon[14:18], "little"), len(icon) - 22)
        self.assertEqual(icon[22:30], b"\x89PNG\r\n\x1a\n")

    def test_the_app_is_not_run_from_its_folder_over_ssh(self) -> None:
        """That connection can have more rights than the programs that can change the folder."""
        self.assertNotIn("own_program", Path(provisioning.__file__).read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_the_program_opens_the_app_without_a_console(self) -> None:
        program = own_program.make(self.app)
        self.assertEqual(program, self.start / "Ally Companion.exe")
        subprocess.run([str(program), str(self.start / "start.pyw")], timeout=60, check=True)
        end = time.monotonic() + 30
        while not self.opened.is_file() and time.monotonic() < end:
            time.sleep(0.2)
        self.assertTrue(self.opened.is_file(), "the app was not started")
        console, place = self.opened.read_text().split("|")
        self.assertEqual(console, "0")
        # An update renames the folders inside "app", and Windows does not rename one that a program works in.
        self.assertEqual(os.path.normcase(place), os.path.normcase(self.app.parent))

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_a_shortcut_to_the_launcher_becomes_one_to_the_program(self) -> None:
        self.make_shortcut()
        self.assertTrue(shortcut_of(self.shortcut)[0].endswith("Launch Ally Companion.cmd"))
        self.assertTrue(own_program.renew(self.app))
        target, arguments, icon = shortcut_of(self.shortcut)[:3]
        self.assertTrue(target.endswith("\\start\\Ally Companion.exe"), target)
        self.assertTrue(arguments.strip('"').endswith("\\start\\start.pyw"), arguments)
        self.assertTrue(icon.endswith("Ally Companion.ico,0"), icon)
        self.assertFalse(own_program.renew(self.app), "a second start changes nothing")

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_the_program_is_not_opened_minimized(self) -> None:
        """None of the entries that Armoury Crate SE lists is, and 1.3.1 to 1.3.4 made ours that way."""
        self.make_shortcut()
        self.assertTrue(own_program._opens_minimized(self.shortcut), "the launcher's own window stays out of the way")
        self.assertTrue(own_program.renew(self.app))
        self.assertFalse(own_program._opens_minimized(self.shortcut))
        script = f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{self.shortcut}'); $s.WindowStyle=7; $s.Save()"
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=60, check=True)
        self.assertTrue(own_program.renew(self.app))
        self.assertFalse(own_program._opens_minimized(self.shortcut))
        self.assertFalse(own_program.renew(self.app))

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_the_shortcut_on_the_desktop_leads_to_the_program_too(self) -> None:
        self.make_shortcut()
        on_desktop = self.desktop / "Ally Companion.lnk"
        on_desktop.write_bytes(self.shortcut.read_bytes())
        self.assertTrue(own_program.renew(self.app))
        target, _arguments, icon = shortcut_of(on_desktop)[:3]
        self.assertTrue(target.endswith("\\start\\Ally Companion.exe"), target)
        self.assertFalse(own_program._opens_minimized(on_desktop))
        self.assertTrue(icon.endswith("start\\Ally Companion.ico,0"), icon)
        self.assertFalse(own_program.renew(self.app))
        self.shortcut.unlink()
        on_desktop.write_bytes(on_desktop.read_bytes().replace(b"\x01\0\0\0", b"\x07\0\0\0"))
        self.assertFalse(own_program.renew(self.app) and self.shortcut.exists(), "the deleted one in the Start menu stays deleted")
        on_desktop.unlink()
        self.assertFalse(own_program.renew(self.app))
        self.assertFalse(on_desktop.exists(), "one that somebody deleted stays deleted")

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_a_deleted_shortcut_stays_deleted(self) -> None:
        self.assertFalse(own_program.renew(self.app))
        self.assertFalse(self.shortcut.exists())
        self.assertFalse(self.start.exists())

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_another_copy_of_the_app_is_left_alone(self) -> None:
        self.make_shortcut()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local / "elsewhere")}):
            self.assertFalse(own_program.renew(self.app))
        self.assertFalse(self.start.exists())

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_the_shortcut_of_another_installation_is_left_alone(self) -> None:
        """Setup.exe makes one of the same name for the copy it installs."""
        other = self.local / "Programs" / "Ally Companion" / "AllyCompanion.exe"
        self.point_at(other, "web --app")
        before = self.shortcut.read_bytes()
        self.assertFalse(own_program.renew(self.app))
        self.assertEqual(self.shortcut.read_bytes(), before)
        self.assertFalse(self.start.exists())

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_pairing_again_leaves_a_shortcut_that_works(self) -> None:
        """The pairing file changes the shortcut that is there, and what it does not set stays."""
        self.make_shortcut()
        self.assertTrue(own_program.renew(self.app))
        text = Path(pairing_wizard.__file__).read_text(encoding="utf-8")
        part = text[text.index("        $Shortcut = $Shell.CreateShortcut((Join-Path $Dir"):]
        part = part[:part.index("$Shortcut.Save()")] + "$Shortcut.Save()"
        script = (
            f"$Dir='{self.menu}'; $InstallDir='{self.app}'; $LauncherRel='{self.app / own_program.CMD}'\n"
            "$Shell = New-Object -ComObject WScript.Shell\n" + part
        )
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=60, check=True)
        self.assertEqual(shortcut_of(self.shortcut)[1], "")
        self.assertTrue(own_program.renew(self.app), "the next start leads it to the program again")

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_a_private_copy_that_no_shortcut_finds_is_not_used(self) -> None:
        self.make_shortcut()
        real = os.path.realpath

        def private(path: object, **options: object) -> str:
            return "C:\\Packages\\LocalCache\\x.exe" if str(path).endswith("Ally Companion.exe") else real(path, **options)

        with mock.patch.object(own_program.os.path, "realpath", private):
            self.assertIsNone(own_program.make(self.app))
            self.assertFalse(own_program.renew(self.app))
        self.assertTrue(shortcut_of(self.shortcut)[0].endswith("Launch Ally Companion.cmd"))

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_a_moved_python_is_followed(self) -> None:
        self.assertIsNotNone(own_program.make(self.app))
        (self.start / "pyvenv.cfg").write_text("home = C:\\gone\n", encoding="utf-8")
        self.assertIsNotNone(own_program.make(self.app))
        self.assertIn(str(own_program._python_home()), (self.start / "pyvenv.cfg").read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_without_a_working_program_the_shortcut_leads_to_the_launcher(self) -> None:
        self.make_shortcut()
        self.assertTrue(own_program.renew(self.app))
        (self.start / "pyvenv.cfg").write_text("home = C:\\gone\n", encoding="utf-8")
        with mock.patch.object(own_program, "_works", return_value=False):
            self.assertTrue(own_program.renew(self.app))
        self.assertTrue(shortcut_of(self.shortcut)[0].endswith("Launch Ally Companion.cmd"))


if __name__ == "__main__":
    unittest.main()
