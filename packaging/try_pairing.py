"""Pair for real with the file the Setup Wizard makes, on one of GitHub's throwaway Windows computers.

The computer plays both sides: it runs the pairing file as the handheld, and then connects to itself like a computer
would. Three handhelds are played: one whose owner already uses SSH with settings of their own, one where a harmful
program tries to get its key in, and a fresh one without an SSH server. It changes Windows for real, so it refuses to
run anywhere else.

    python packaging/try_pairing.py
"""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import traceback
import zipfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


FAILED: list[str] = []


def check(what: str, ok: bool, details: object = "") -> None:
    """Goes on after a failure, so that one run shows everything that is wrong. main() ends with an error then."""
    if not ok:
        FAILED.append(what)
    print(f"ok: {what}" if ok else f"FAILED: {what}. {details}", flush=True)


def part(title: str, steps: Callable[[], None]) -> None:
    print(f"\n{title}", flush=True)
    try:
        steps()
    except (OSError, RuntimeError, ValueError, LookupError, AssertionError, subprocess.SubprocessError) as exc:
        # The next part starts from its own beginning, so it can still tell something.
        FAILED.append(f"{title}: {exc!r}")
        traceback.print_exc(file=sys.stdout)


def powershell(command: str, timeout: float = 120) -> str:
    # GitHub starts this from PowerShell 7, and Windows PowerShell cannot load the modules on its list (Get-Acl is one).
    # Only for these questions: the pairing file still gets the list, because it has to cope with it.
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", f"$ProgressPreference = 'SilentlyContinue'; {command}"],
        capture_output=True, text=True, timeout=timeout, check=False, env=env,
    )
    if done.stderr.strip():
        print(f"   PowerShell said: {done.stderr.strip()[:600]}", flush=True)
    return done.stdout.strip()


def writers(folder: Path) -> set[str]:
    """Who can change this folder."""
    rights = "Write|Modify|FullControl|CreateFiles|AppendData"
    names = powershell(
        f"(Get-Acl -LiteralPath '{folder}').Access | Where-Object {{ $_.FileSystemRights -match '{rights}' }}"
        " | ForEach-Object { $_.IdentityReference.Value }"
    )
    return {name.rsplit("\\", 1)[-1] for name in names.splitlines()}


def only_admins(folder: Path) -> bool:
    # Nobody at all means that the question failed, not that the folder is safe.
    return {"Administrators"} <= writers(folder) <= {"Administrators", "SYSTEM"}


def owner_of(path: Path) -> str:
    return powershell(f"(Get-Acl -LiteralPath '{path}').Owner")


def run_and_answer(command: list[str], folder: Path, question: str, answer: str | None) -> tuple[int, str]:
    """Run a program and type the answer once it asks, like a person would. Without an answer, it finds no keyboard."""
    process = subprocess.Popen(command, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert process.stdin is not None and process.stdout is not None
    too_long = threading.Timer(1200, process.kill)
    too_long.start()
    said = b""
    if answer is None:
        process.stdin.close()
    while chunk := os.read(process.stdout.fileno(), 65536):
        said += chunk
        if not process.stdin.closed and question.encode() in said:
            process.stdin.write(f"{answer}\r\n".encode())
            process.stdin.close()
    code = process.wait()
    too_long.cancel()
    return code, said.decode("utf-8", "replace").replace("\r\n", "\n")


def main() -> int:
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("This changes Windows for real, so it only runs on GitHub's own Windows computers.")
    base = Path(tempfile.mkdtemp(prefix="ally_pairing_")).resolve()
    os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(base / "settings")
    from ally_companion.pairing_wizard import (
        build_handheld_bootstrap_bundle,
        ensure_companion_ssh_key,
    )
    from ally_companion.transport.ssh import SshTransport

    powershell("Get-NetConnectionProfile | Set-NetConnectionProfile -NetworkCategory Private")  # as at home
    mine = ensure_companion_ssh_key(ssh_dir=base / "mine")
    stranger = ensure_companion_ssh_key(ssh_dir=base / "stranger")
    ssh_folder = Path(os.environ["ProgramData"]) / "ssh"
    keys, settings = ssh_folder / "administrators_authorized_keys", ssh_folder / "sshd_config"
    app = Path(os.environ["LOCALAPPDATA"]) / "AllyCompanion" / "app" / "src" / "ally_companion"
    known = Path.home() / ".ssh" / "known_hosts"

    folder = base / "Pair-This-Handheld"
    with zipfile.ZipFile(io.BytesIO(build_handheld_bootstrap_bundle(mine["public_key"]))) as zf:
        zf.extractall(folder)

    def pair(answer: str | None = None) -> tuple[int, str]:
        file = str(folder / "1-Double-Click-To-Pair-Handheld.cmd")
        code, said = run_and_answer(["cmd.exe", "/d", "/c", file], folder, "press Enter to stop: ", answer)
        print("\n".join(f"   | {line}" for line in said.splitlines() if line.strip()), flush=True)
        if code != 0 and "Nothing was changed." not in said:
            print("What Windows wrote down about the SSH server:\n" + powershell(
                "Get-WinEvent -LogName OpenSSH/Operational -MaxEvents 12 -ErrorAction SilentlyContinue | ForEach-Object { $_.Message };"
                "Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Service Control Manager'} -MaxEvents 4 -ErrorAction SilentlyContinue"
                f" | ForEach-Object {{ $_.Message }}; icacls '{ssh_folder}' '/T' 2>&1 | Out-String"
            ), flush=True)
        return code, said

    def service() -> str:
        return powershell("$s = Get-Service sshd -ErrorAction SilentlyContinue; if ($s) { \"$($s.Status) $($s.StartType)\" }")

    def found() -> tuple[str, dict[str, str]]:
        """What a person who set up SSH themselves would miss if it changed."""
        files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (keys, settings) if p.is_file()}
        return service(), files

    def connection(key: dict[str, str], said: str) -> SshTransport:
        shown = re.search(r"Handheld address +: +(\S+)", said)
        check("the pairing file shows the address", shown is not None, said[-1500:])
        assert shown is not None
        known.unlink(missing_ok=True)  # the same address can be another server now, as after a reinstall
        return SshTransport(host=shown.group(1), ssh_user=getpass.getuser(), ssh_key=key["key_path"])

    def check_connection(said: str) -> SshTransport:
        link = connection(mine, said)
        done = link.run_powershell("'power' + 'shell'", timeout=60)
        check("the computer can connect", done.stdout.strip() == "powershell", done.stderr[-600:])
        done = connection(stranger, said).run_powershell("'in'", timeout=60)
        check("a stranger's key does not get in", done.returncode != 0 and "denied" in done.stderr.lower(), done.stderr[-600:])
        check("only administrators and Windows can change the folder", only_admins(ssh_folder), writers(ssh_folder))
        return link

    def use(link: SshTransport) -> None:
        check("Ally Companion is on the handheld", (app / "__main__.py").is_file(), app)
        for key in ssh_folder.glob("ssh_host_*_key"):
            check(f"only Windows and administrators can use {key.name}", only_admins(key), (owner_of(key), writers(key)))
        check("the list of keys belongs to the administrators", owner_of(keys).endswith("\\Administrators"), owner_of(keys))
        done = link.run_python("import sys; print('python', sys.flags.isolated, sys.version_info >= (3, 10))", timeout=90)
        check("the computer runs Python on the handheld", done.stdout.split() == ["python", "1", "True"], (done.returncode, done.stdout, done.stderr[-600:]))
        sent, back = base / "sent.bin", base / "back.bin"
        sent.write_bytes(os.urandom(3_000_000))
        link.upload_file(sent, str(base / "there.bin"))
        link.download_file(str(base / "there.bin"), back)
        check("a file gets there and back unchanged", back.read_bytes() == sent.read_bytes())

    def undo(link: SshTransport) -> None:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "setup" / "Undo-Handheld-Remote.ps1"),
             "-RemoveLocalApp"],
            capture_output=True, text=True, timeout=300, check=False,
        )
        check("it can be undone", done.returncode == 0, (done.stdout + done.stderr)[-1500:])
        again = link.run_powershell("'in'", timeout=30)
        check("after that the computer cannot connect any more", again.returncode != 0, again.stdout)
        check("and the app is gone from the handheld", not app.exists())

    before = found()
    print(f"SSH server before: {before[0] or 'none'}. Files: {', '.join(before[1]) or 'none'}.", flush=True)

    def already_there() -> None:
        code, said = pair("")
        if "Type REPLACE" in said:
            check("without a clear yes, nothing changes", code != 0 and "Nothing was changed." in said and found() == before, found())
            code, said = pair("REPLACE")
            check("with REPLACE, the pairing file ends well", code == 0 and "Pairing setup succeeded!" in said)
            check("and Ally Companion is on the handheld", (app / "__main__.py").is_file(), app)
            undo(check_connection(said))
            check("and the person's own settings are back", found() == before, (before, found()))
            code, said = pair("REPLACE")
        check("the pairing file ends well", code == 0 and "Pairing setup succeeded!" in said)
        use(check_connection(said))

    def harmful_program() -> None:
        # As if it owned the folder of a server that is in use.
        aside = len(list(ssh_folder.parent.glob("ssh.before-ally-companion-*")))
        keys.write_text(stranger["public_key"] + "\n", encoding="ascii")
        powershell(f"icacls '{ssh_folder}' /setowner $env:USERNAME; icacls '{keys}' /setowner $env:USERNAME")
        code, said = pair()
        check("the pairing file also works then", code == 0 and "could be changed by any program" in said)
        check("and sets the old folder aside", len(list(ssh_folder.parent.glob("ssh.before-ally-companion-*"))) == aside + 1)
        check_connection(said)

        # As if a setup had stopped right after installing the server, and a program made the folder again and again.
        powershell(f"Stop-Service sshd -Force; Remove-Item -LiteralPath '{ssh_folder}' -Recurse -Force")
        stop, made = threading.Event(), []

        def make_folder_again() -> None:
            while not stop.is_set():
                with contextlib.suppress(OSError):
                    ssh_folder.mkdir()
                    made.append(1)
                    keys.write_text(stranger["public_key"] + "\n", encoding="ascii")

        other_program = threading.Thread(target=make_folder_again, daemon=True)
        other_program.start()
        code, said = pair()
        stop.set()
        other_program.join()
        refused = code != 0 and ("Another program made" in said or "could not be set aside" in said)
        print(f"The other program made the folder {len(made)} times. The setup {'stopped' if refused else 'finished'}: {service()}.")
        if refused:
            check("remote access is off after that", service().startswith("Stopped"), service())
        else:
            check("the setup finished with its own folder", code == 0 and only_admins(ssh_folder), writers(ssh_folder))
        code, said = pair()
        check("run again without that program, it works", code == 0)
        undo(check_connection(said))

    def fresh() -> None:
        server = "Get-WindowsCapability -Online | Where-Object { $_.Name -like 'OpenSSH.Server*' }"
        print(powershell(
            "Set-Service wuauserv -StartupType Manual; Stop-Service sshd -Force; "
            f"{server} | Remove-WindowsCapability -Online 2>&1 | Out-String; ({server}).State; "
            f"Remove-Item -LiteralPath '{ssh_folder}' -Recurse -Force", 900,
        ), flush=True)
        if service() or ssh_folder.exists():
            print("::warning::NOT TESTED: a handheld without an SSH server, because it could not be removed here.", flush=True)
            return
        ssh_folder.mkdir()
        keys.write_text(stranger["public_key"] + "\n", encoding="ascii")
        code, said = pair()
        if code != 0 and "Windows could not download OpenSSH Server" in said:
            check("nothing is open after that", not service())
            print("::warning::NOT TESTED: a handheld without an SSH server, because Windows downloads no parts here.", flush=True)
            return
        check("the pairing file ends well", code == 0 and "Pairing setup succeeded!" in said)
        check("the folder that was there is set aside", "it was set aside as" in said, said[-1500:])
        link = check_connection(said)
        use(link)
        undo(link)

    part("1. SSH IS ALREADY THERE", already_there)
    part("2. A HARMFUL PROGRAM", harmful_program)
    part("3. A FRESH HANDHELD", fresh)
    if FAILED:
        print("\nWHAT FAILED\n" + "\n".join(FAILED), flush=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
