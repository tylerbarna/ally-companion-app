"""Clean handheld app bundler, local-mode deployment, and on-device installation inspector."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

import ally_companion
from ally_companion.device_lock import device_operation
from ally_companion.safety import (
    SafetyViolationError,
    assert_safe_archive_member,
    assert_safe_windows_target,
    parse_remote_json_result,
)
from ally_companion.transport.base import DEFAULT_TRANSFER_CHUNK_SIZE, HandheldTransport
from ally_companion.updates import (
    FIRST_WITHOUT_PYTHON,
    INSTALLER_ASSET,
    OLDEST_TO_GO_BACK_TO,
    fetch_installer,
    is_newer,
)

_SKIP_DIR_NAMES = frozenset({
    ".git",
    ".github",
    "__pycache__",
    ".ruff_cache",
    ".pytest_cache",
    ".mypy_cache",
    ".venv",
    "venv",
    "dist",
    "build",
    "tests",
    "packaging",
    "node_modules",
    "mobile",
    ".expo",
    "coverage",
    ".ally-companion",
})

_SKIP_FILE_SUFFIXES = (
    ".pyc",
    ".pyo",
    ".pyd",
    ".so",
    ".dylib",
    ".dll",
    ".zip",
    ".enc",
    ".bak",
    ".tmp",
    ".lock",
    ".part",
)

_DETERMINISTIC_ZIP_DATETIME = (2026, 1, 1, 0, 0, 0)

_FIND_PROGRAM = """
def find_program():
    # The app from Ally-Companion-Setup.exe. It comes first, because it is the one the person installed on purpose.
    places = [os.path.join(local_appdata, "Programs", "Ally Companion")] if local_appdata else []
    try:
        import winreg
        key = r"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{8E3D5D2F-6B2C-4F18-9A74-4D6A1F0B8C21}_is1"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as found:
                    places.append(str(winreg.QueryValueEx(found, "InstallLocation")[0]).rstrip("\\\\"))
            except OSError:
                pass
    except ImportError:
        pass
    for place in places:
        try:
            with open(os.path.join(place, "_internal", "src", "ally_companion", "__init__.py"), "r", encoding="utf-8") as fh:
                version = re.search(r'(?m)^__version__\\s*=\\s*"([^"]+)"', fh.read())
        except OSError:
            continue
        if version and os.path.isfile(os.path.join(place, "AllyCompanion.exe")):
            return {"folder": place, "version": version[1]}
    return None
"""

_EMBEDDED_LAUNCH_CMD = r"""@echo off
setlocal EnableDelayedExpansion
set "ROOT=%~dp0.."
if not exist "%ROOT%\src\ally_companion\__main__.py" (
    echo.
    echo Ally Companion files were not found next to this launcher.
    echo If you opened this file directly inside a .zip preview, right-click the .zip file,
    echo choose "Extract All...", and run Launch Ally Companion.cmd from the extracted folder.
    echo.
    pause
    exit /b 1
)

set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH=%ROOT%\src"

:TRY_LAUNCH
where py >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
    if !ERRORLEVEL! EQU 0 (
        py -3 -m ally_companion web --app %*
        set "RC=!ERRORLEVEL!"
        if !RC! NEQ 0 pause
        exit /b !RC!
    )
)

for %%P in (
    "python.exe"
    "%LOCALAPPDATA%\Microsoft\WinGet\Links\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "%ProgramFiles%\Python314\python.exe"
    "%ProgramFiles%\Python313\python.exe"
    "%ProgramFiles%\Python312\python.exe"
    "%ProgramFiles%\Python311\python.exe"
    "%ProgramFiles%\Python310\python.exe"
) do (
    "%%~P" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
    if !ERRORLEVEL! EQU 0 (
        "%%~P" -m ally_companion web --app %*
        set "RC=!ERRORLEVEL!"
        if !RC! NEQ 0 pause
        exit /b !RC!
    )
)

for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\Python.Python.3.*") do (
    if exist "%%~fD\python.exe" (
        "%%~fD\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
        if !ERRORLEVEL! EQU 0 (
            "%%~fD\python.exe" -m ally_companion web --app %*
            set "RC=!ERRORLEVEL!"
            if !RC! NEQ 0 pause
            exit /b !RC!
        )
    )
)

echo.
echo Python 3.10 or newer was not found on this Windows device.
echo.
where winget >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    choice /C YN /M "Press Y to install Python 3.12 automatically via winget now, or N for manual download options"
    if !ERRORLEVEL! EQU 1 (
        echo.
        echo Installing Python 3.12 via winget...
        winget install -e --id Python.Python.3.12 --source winget --scope user --accept-package-agreements --accept-source-agreements
        if !ERRORLEVEL! EQU 0 (
            echo Python 3.12 installed. Launching Ally Companion...
            goto TRY_LAUNCH
        )
    )
)

echo Install Python 3.10+ with either option:
echo   1. Download the official installer from https://www.python.org/downloads/
echo      (Check "Add python.exe to PATH" on the first screen)
echo   2. Or open PowerShell and run: winget install -e --id Python.Python.3.12 --source winget
echo.
pause
exit /b 1
"""

_EMBEDDED_SHORTCUT_PS1 = r"""#Requires -Version 5.1
<#
.SYNOPSIS
Creates a Start Menu and Desktop shortcut for Ally Companion on native Windows (no WSL or active explorer.exe shell required).
#>
param([switch]$StartMenuOnly, [string]$ProgramsDir = '')
$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Launcher = Join-Path $RepoRoot 'launchers\Launch Ally Companion.cmd'
if (-not (Test-Path -LiteralPath $Launcher)) {
    throw "Launcher not found at $Launcher"
}

# Made by the app beside its folder. Lists of programs, such as the one in Armoury Crate SE, show only shortcuts to an .exe.
$StartDir = Join-Path (Split-Path -Parent $RepoRoot) 'start'
$Program = Join-Path $StartDir 'Ally Companion.exe'
$Icon = Join-Path $StartDir 'Ally Companion.ico'

if (-not $ProgramsDir) { $ProgramsDir = [Environment]::GetFolderPath('Programs') }
if (-not $ProgramsDir -and $env:APPDATA) {
    $ProgramsDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
}
$DesktopDir = [Environment]::GetFolderPath('Desktop')
if (-not $DesktopDir -and $env:USERPROFILE) {
    $DesktopDir = Join-Path $env:USERPROFILE 'Desktop'
}

$Shell = New-Object -ComObject WScript.Shell
$Destinations = @($DesktopDir, $ProgramsDir) | Where-Object { $_ }
if ($StartMenuOnly) { $Destinations = @($ProgramsDir) }

foreach ($Dir in $Destinations) {
    if (-not (Test-Path -LiteralPath $Dir)) {
        New-Item -ItemType Directory -Path $Dir -Force | Out-Null
    }
    $LinkPath = Join-Path $Dir 'Ally Companion.lnk'
    $Shortcut = $Shell.CreateShortcut($LinkPath)
    $Shortcut.TargetPath = $Launcher
    $Shortcut.Arguments = ''
    # The desktop keeps the launcher, which also works after Python has changed.
    if ($Dir -eq $ProgramsDir -and (Test-Path -LiteralPath $Program)) {
        $Shortcut.TargetPath = $Program
        $Shortcut.Arguments = '"' + (Join-Path $StartDir 'start.pyw') + '"'
    }
    if (Test-Path -LiteralPath $Icon) { $Shortcut.IconLocation = "$Icon,0" }
    $Shortcut.WorkingDirectory = $RepoRoot
    $Shortcut.WindowStyle = 7
    $Shortcut.Description = 'Launch Ally Companion local web console'
    $Shortcut.Save()
    Write-Output "Created shortcut: $LinkPath"
}
"""


def _normalize_windows_script_bytes(raw_bytes: bytes) -> bytes:
    text = raw_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    # Every line, not only the last: cmd.exe can lose a "goto" label in a file with bare line feeds.
    return (text + "\n").replace("\n", "\r\n").encode("utf-8")


def _validate_override_path_allow_posix(raw_path: str) -> str:
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return ""
    return assert_safe_windows_target(cleaned)


def _has_repo_companion_assets(root: Path) -> bool:
    return any(
        (root / marker).exists()
        for marker in ("pyproject.toml", "launchers", "setup", "docs")
    )


def _resolve_package_and_repo_roots(
    repo_or_pkg_root: str | Path | None = None,
) -> tuple[Path, Path | None]:
    """Locate ``ally_companion`` package folder and optional surrounding repo/bundle root."""
    if repo_or_pkg_root is None:
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            mp = Path(str(meipass)).resolve()
            mp_pkg = mp / "src" / "ally_companion"
            if (mp_pkg / "__init__.py").is_file():
                return mp_pkg, mp
            mp_direct = mp / "ally_companion"
            if (mp_direct / "__init__.py").is_file():
                return mp_direct, mp if _has_repo_companion_assets(mp) else None

        pkg_file = getattr(ally_companion, "__file__", None)
        if pkg_file:
            pkg_init = Path(pkg_file).resolve()
            pkg_dir = pkg_init.parent
            if (pkg_dir / "__init__.py").is_file() and (pkg_dir / "__main__.py").is_file():
                if len(pkg_dir.parents) >= 2:
                    cand_repo = pkg_dir.parents[1]
                    if (cand_repo / "src" / "ally_companion" / "__init__.py").is_file() and _has_repo_companion_assets(
                        cand_repo
                    ):
                        return pkg_dir, cand_repo
                return pkg_dir, None

            for anc in pkg_init.parents:
                for sub in (anc / "src" / "ally_companion", anc / "_internal" / "src" / "ally_companion"):
                    if (sub / "__init__.py").is_file() and (sub / "__main__.py").is_file():
                        bundle_root = sub.parents[1]
                        return sub, bundle_root if _has_repo_companion_assets(bundle_root) else None

        exe_dir = Path(sys.executable).resolve().parent
        for base in (exe_dir, exe_dir / "_internal"):
            cand_pkg = base / "src" / "ally_companion"
            if (cand_pkg / "__init__.py").is_file() and (cand_pkg / "__main__.py").is_file():
                return cand_pkg, base if _has_repo_companion_assets(base) else None

        fallback_dir = Path(ally_companion.__file__).resolve().parent
        return fallback_dir, None

    given = Path(repo_or_pkg_root).resolve()
    if not given.exists():
        raise SafetyViolationError(f"Package or repository root does not exist: {repo_or_pkg_root}")
    if given.is_file():
        given = given.parent

    # Case 1: Repository checkout or app payload root containing src/ally_companion/__init__.py
    for bundle_root in (
        given,
        given / "_internal",
        given / "Contents" / "Resources" / "app",
    ):
        repo_pkg = bundle_root / "src" / "ally_companion"
        if (repo_pkg / "__init__.py").is_file():
            return repo_pkg, bundle_root

    # Case 2: src/ or site-packages/ parent containing ally_companion/__init__.py
    direct_sub = given / "ally_companion"
    if (direct_sub / "__init__.py").is_file():
        parent_repo = given.parent if _has_repo_companion_assets(given.parent) else None
        return direct_sub, parent_repo

    # Case 3: Installed venv package directory itself (site-packages/ally_companion)
    if (given / "__init__.py").is_file() and (given / "__main__.py").is_file():
        parent_repo = None
        if len(given.parents) >= 2 and _has_repo_companion_assets(given.parents[1]):
            parent_repo = given.parents[1]
        return given, parent_repo

    raise SafetyViolationError(
        f"Could not locate a valid ally_companion package inside {repo_or_pkg_root}."
    )


def _should_bundle_relative_file(rel: Path) -> bool:
    if not rel.parts:
        return False
    for part in rel.parts:
        if part in _SKIP_DIR_NAMES or part.startswith("."):
            return False
    low_name = rel.name.lower()
    if low_name.endswith(_SKIP_FILE_SUFFIXES):
        return False
    return low_name not in (
        "config.json",
        "sync_state.json",
        "cached_snapshot.json",
        "operation.lock",
        "operation.lock.held",
        "device-operation.lock",
        "device-operation.guard",
        "config.lock",
        "snapshot_hashes.json",
    ) and not low_name.startswith(("config.json.corrupt-", "config.json.unreadable-", "config-before-going-back-"))


def _extract_version_from_zip_bytes(zip_bytes: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            if "src/ally_companion/__init__.py" in zf.namelist():
                init_txt = zf.read("src/ally_companion/__init__.py").decode("utf-8", errors="replace")
                match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', init_txt, flags=re.MULTILINE)
                if match:
                    return match.group(1).strip()
    except (OSError, zipfile.BadZipFile):
        pass
    return ally_companion.__version__


def build_clean_handheld_app_zip_bytes(
    repo_or_pkg_root: str | Path | None = None,
) -> bytes:
    """Build a deterministic, secret-free Windows handheld app .zip from a repo checkout or venv package."""
    pkg_dir, repo_root = _resolve_package_and_repo_roots(repo_or_pkg_root)
    staged_entries: dict[str, bytes] = {}

    for fp in sorted(pkg_dir.rglob("*")):
        if not fp.is_file() or fp.is_symlink():
            continue
        rel = fp.relative_to(pkg_dir)
        if not _should_bundle_relative_file(rel):
            continue
        arcname = assert_safe_archive_member(f"src/ally_companion/{rel.as_posix()}")
        staged_entries[arcname] = fp.read_bytes()

    if "src/ally_companion/__init__.py" not in staged_entries or "src/ally_companion/__main__.py" not in staged_entries:
        raise SafetyViolationError(
            f"Incomplete ally_companion package at {pkg_dir}: missing __init__.py or __main__.py."
        )

    cmd_path = (repo_root / "launchers" / "Launch Ally Companion.cmd") if repo_root else None
    ps1_path = (repo_root / "launchers" / "install_windows_shortcut.ps1") if repo_root else None

    if cmd_path is not None and cmd_path.is_file() and not cmd_path.is_symlink():
        cmd_bytes = _normalize_windows_script_bytes(cmd_path.read_bytes())
    else:
        cmd_bytes = _normalize_windows_script_bytes(_EMBEDDED_LAUNCH_CMD.encode("utf-8"))

    if ps1_path is not None and ps1_path.is_file() and not ps1_path.is_symlink():
        ps1_bytes = _normalize_windows_script_bytes(ps1_path.read_bytes())
    else:
        ps1_bytes = _normalize_windows_script_bytes(_EMBEDDED_SHORTCUT_PS1.encode("utf-8"))

    staged_entries[assert_safe_archive_member("launchers/Launch Ally Companion.cmd")] = cmd_bytes
    staged_entries[assert_safe_archive_member("launchers/install_windows_shortcut.ps1")] = ps1_bytes

    if repo_root is not None:
        for top_doc in ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "pyproject.toml"):
            doc_p = repo_root / top_doc
            if doc_p.is_file() and not doc_p.is_symlink():
                staged_entries[assert_safe_archive_member(top_doc)] = doc_p.read_bytes()

        docs_dir = repo_root / "docs"
        if docs_dir.is_dir() and not docs_dir.is_symlink():
            for doc_fp in sorted(docs_dir.rglob("*.md")):
                if not doc_fp.is_file() or doc_fp.is_symlink():
                    continue
                rel_doc = doc_fp.relative_to(repo_root)
                if _should_bundle_relative_file(rel_doc):
                    staged_entries[assert_safe_archive_member(rel_doc.as_posix())] = doc_fp.read_bytes()

        for setup_script in (
            "Setup-Handheld-Remote.ps1",
            "Undo-Handheld-Remote.ps1",
            "Connect-This-Handheld.ps1",
            "Setup-Handheld-Mobile.ps1",
            "Undo-Handheld-Mobile.ps1",
        ):
            sp = repo_root / "setup" / setup_script
            if sp.is_file() and not sp.is_symlink():
                staged_entries[assert_safe_archive_member(f"setup/{setup_script}")] = (
                    _normalize_windows_script_bytes(sp.read_bytes())
                )
    if "setup/Setup-Handheld-Remote.ps1" not in staged_entries:
        from .pairing_wizard import _FALLBACK_SETUP_HANDHELD_PS1

        staged_entries[assert_safe_archive_member("setup/Setup-Handheld-Remote.ps1")] = (
            _normalize_windows_script_bytes(_FALLBACK_SETUP_HANDHELD_PS1.encode("utf-8"))
        )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname in sorted(staged_entries):
            info = zipfile.ZipInfo(arcname, date_time=_DETERMINISTIC_ZIP_DATETIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            zf.writestr(info, staged_entries[arcname])
    return buf.getvalue()


_BEGIN_PROGRAM_UPDATE = """
import json, sys
from pathlib import Path
try:
    from ally_companion.update_helper import take_installer
    take_installer(Path(%s), %s, %s)
    print(json.dumps({"ok": True}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
"""

_PS_HOW_IT_WENT = r"""
$file = Join-Path $env:USERPROFILE '.ally-companion\last-update.json'
if (Test-Path -LiteralPath $file) { [IO.File]::ReadAllText($file) } else { '{}' }
"""
PROGRAM_UPDATE_SECONDS = 240.0


def _how_it_went(transport: HandheldTransport) -> dict[str, Any]:
    said = transport.run_powershell(_PS_HOW_IT_WENT, timeout=20)
    try:
        result = json.loads(said.stdout) if said.ok else {}
    except json.JSONDecodeError:
        return {}
    return result if isinstance(result, dict) else {}


def _update_program(
    transport: HandheldTransport, program: dict[str, Any], version: str, *, progress: Any | None = None, allow_older: bool = False
) -> dict[str, Any]:
    """Bring the installed app on the handheld to ``version`` with the published installer.

    This computer downloads and checks the file, so the handheld needs no internet for it. The app's own update helper
    there puts it in place, tries it, and goes back by itself if it does not work.
    """
    there, folder = str(program["version"]), assert_safe_windows_target(str(program["folder"]))
    done = {
        "ok": True, "version": version, "install_dir": folder, "installed_by": "setup", "mode": "local_handheld", "warnings": [],
        "shortcuts_requested": True, "shortcuts_created": True, "shortcut_paths": [],
    }
    if there == version:
        return done
    if is_newer(there, version):
        if is_newer(FIRST_WITHOUT_PYTHON, version):
            raise SafetyViolationError(
                f"The handheld cannot go back to version {version}, because versions before {FIRST_WITHOUT_PYTHON} cannot"
                " work with the app that is installed on it. Nothing was changed."
            )
        if not allow_older:
            raise SafetyViolationError(
                f"The handheld already has version {there}, which is newer than version {version} here."
                " Update Ally Companion on this computer first."
            )
    if is_newer(FIRST_WITHOUT_PYTHON, there):
        raise SafetyViolationError(
            f"The app on the handheld is version {there}, which cannot be updated from here. Open Ally Companion on the"
            " handheld once and choose Get Updates there."
        )
    before = _how_it_went(transport).get("at")
    place = transport.run_powershell("Join-Path $env:LOCALAPPDATA 'AllyCompanion'", timeout=20).stdout.strip()
    remote_file = assert_safe_windows_target(f"{place}\\Ally-Companion-Setup-{version}.exe")
    with tempfile.TemporaryDirectory() as tmp:
        local_file = Path(tmp) / INSTALLER_ASSET
        sha256 = fetch_installer(version, local_file)
        transport.upload_file(local_file, remote_file, progress_cb=progress)
    script = _BEGIN_PROGRAM_UPDATE % (json.dumps(remote_file), json.dumps(sha256), json.dumps(version))
    packed = base64.b64encode(script.encode("utf-8")).decode("ascii")
    exe = f"{folder}\\AllyCompanion.exe".replace("'", "''")
    # PowerShell puts one more pair of quotes around this, and cmd.exe takes exactly that pair away again.
    begin = f"""
$said = & "$env:SystemRoot\\System32\\cmd.exe" /d /s /c ('"{exe}" -I -c "exec(__import__(''base64'').b64decode(''{packed}'').decode())"')
Remove-Item -LiteralPath '{remote_file.replace("'", "''")}' -Force -ErrorAction SilentlyContinue
$said
"""
    with device_operation(transport, "setup.app"):  # not beside a task of another computer, or another update
        parse_remote_json_result(
            transport.run_powershell(begin, timeout=180), "The app on the handheld could not be updated.", require_ok=True,
            if_lost="The new version may already be there. Look at the version on the Overview, then try again.",
        )
        end = time.monotonic() + PROGRAM_UPDATE_SECONDS
        while time.monotonic() < end:
            time.sleep(2)
            result = _how_it_went(transport)
            if result.get("at") not in (None, before) and result.get("to") == version:
                if result.get("ok") is True:
                    return done
                raise SafetyViolationError(f"On the handheld: {result.get('message') or 'the update did not work.'}")
    raise SafetyViolationError(
        "The handheld is still busy with the update. Wait a few minutes, then look at the version on the Overview."
    )


def deploy_local_app_to_handheld(
    transport: HandheldTransport,
    *,
    create_shortcuts: bool = True,
    install_dir_override: str = "",
    config_dir_override: str = "",
    repo_or_pkg_root: str | Path | None = None,
    chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
    progress: Any | None = None,
    timeout: int = 120,
    allow_older: bool = False,
) -> dict[str, Any]:
    """Deploy a local-mode Ally Companion installation onto the handheld and write installed_version.json.

    ``allow_older`` also puts a version on it that is older than the one there. Pass it only when a person asked for that.
    """
    safe_install_override = _validate_override_path_allow_posix(install_dir_override)
    safe_config_override = _validate_override_path_allow_posix(config_dir_override)

    zip_bytes = build_clean_handheld_app_zip_bytes(repo_or_pkg_root)
    bundle_sha256 = hashlib.sha256(zip_bytes).hexdigest().lower()
    app_version = _extract_version_from_zip_bytes(zip_bytes)

    resolve_remote_py = """
import json, os, re

inst_override = %s
cfg_override = %s

up = os.environ.get("USERPROFILE") or os.path.expanduser("~")
local_appdata = os.environ.get("LOCALAPPDATA", "").strip()

if inst_override:
    install_dir = inst_override
elif local_appdata:
    install_dir = os.path.join(local_appdata, "AllyCompanion", "app")
else:
    install_dir = os.path.join(up, "AllyCompanion", "app")

if cfg_override:
    cfg_dir = cfg_override
else:
    env_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip()
    cfg_dir = os.path.expanduser(env_cfg) if env_cfg else os.path.join(up, ".ally-companion")

for _lbl, _p in (("install_dir", install_dir), ("config_dir", cfg_dir)):
    _ps = str(_p or "").strip()
    if os.name == "nt" and (not _ps or _ps.startswith(("/", "\\\\")) or ":" not in _ps[:3]):
        raise RuntimeError(f"Drive-less {_lbl} blocked on Windows: {_p!r}")

%s
program = None if inst_override else find_program()
if program and not os.path.isfile(os.path.join(install_dir, "src", "ally_companion", "__main__.py")):
    print(json.dumps({"ok": True, "program": program}))
    raise SystemExit(0)

parent_dir = os.path.dirname(os.path.normpath(install_dir))
os.makedirs(parent_dir, exist_ok=True)
installed_version = ""
try:
    with open(os.path.join(install_dir, "installed_version.json"), "r", encoding="utf-8") as vfh:
        installed_version = str(json.loads(vfh.read()).get("version") or "")
except (OSError, ValueError, AttributeError):
    pass
staging_zip = os.path.join(parent_dir, f"ally_companion_deploy_{os.getpid()}.zip")

print(json.dumps({
    "ok": True,
    "install_dir": install_dir,
    "config_dir": cfg_dir,
    "staging_zip": staging_zip,
    "installed_version": installed_version,
    "program": program,
}))
""" % (json.dumps(safe_install_override), json.dumps(safe_config_override), _FIND_PROGRAM)  # noqa: UP031

    res_paths = transport.run_python(resolve_remote_py, timeout=min(30, timeout))
    paths_info = parse_remote_json_result(
        res_paths,
        "Could not resolve handheld local application install paths.",
    )
    if isinstance(program := paths_info.get("program"), dict):
        done = _update_program(transport, program, app_version, progress=progress, allow_older=allow_older)
        if "install_dir" not in paths_info:
            return done
        # The phone service may use the copy that a computer put there earlier, so that stays up to date too.
        create_shortcuts = False
    remote_install_dir = _validate_override_path_allow_posix(str(paths_info["install_dir"]))
    remote_config_dir = _validate_override_path_allow_posix(str(paths_info["config_dir"]))
    remote_staging_zip = _validate_override_path_allow_posix(str(paths_info["staging_zip"]))
    already_there = str(paths_info.get("installed_version") or "")
    if is_newer(already_there, app_version) and not allow_older:
        raise SafetyViolationError(
            f"The handheld already has version {already_there}, which is newer than version {app_version} here."
            " Update Ally Companion on this computer first."
        )
    if is_newer(already_there, app_version) and is_newer(OLDEST_TO_GO_BACK_TO, app_version):
        raise SafetyViolationError(
            f"The handheld has version {already_there}, and it cannot go back to version {app_version}. Versions before"
            f" {OLDEST_TO_GO_BACK_TO} would remove settings that newer versions saved. Nothing was changed."
        )

    with tempfile.TemporaryDirectory() as local_tmp:
        local_zip_path = Path(local_tmp) / "ally_companion_handheld_bundle.zip"
        local_zip_path.write_bytes(zip_bytes)
        up_res = transport.upload_file(
            local_zip_path,
            remote_staging_zip,
            chunk_size=chunk_size,
            progress_cb=progress,
        )
        if not up_res.get("ok") or str(up_res.get("sha256") or "").lower() != bundle_sha256:
            raise SafetyViolationError("The app did not reach the handheld complete. Try again.")

    install_py = """
import datetime, hashlib, json, os, posixpath, re, secrets, shutil, stat, subprocess, sys, time, zipfile

install_dir = %s
cfg_dir = %s
staging_zip = %s
expected_sha = %s
app_version = %s

reserved = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}

def _clear_ro(func, path, _exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass

def sha256_disk(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            buf = fh.read(65536)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest().lower()

def safe_arc_segments(member_name):
    norm = (member_name or "").replace("\\\\", "/").strip()
    if not norm or norm.startswith("/") or ":" in norm.split("/")[0] or "\\x00" in norm:
        raise ValueError(f"Blocked unsafe bundle path: {member_name!r}")
    segs = [s for s in norm.split("/") if s]
    for seg in segs:
        if seg in (".", "..") or seg.endswith((".", " ")):
            raise ValueError(f"Blocked unsafe segment in bundle: {member_name!r}")
        if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in seg):
            raise ValueError(f"Blocked unsafe character in bundle: {member_name!r}")
        if seg.split(".", 1)[0].strip().upper() in reserved:
            raise ValueError(f"Blocked Windows reserved filename in bundle: {member_name!r}")
    pnorm = posixpath.normpath(norm)
    if pnorm in ("", ".", "..") or pnorm.startswith("../"):
        raise ValueError(f"Blocked traversal in bundle: {member_name!r}")
    return segs

def atomic_write_json(dest_path, payload):
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    tmp_p = f"{dest_path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with open(tmp_p, "w", encoding="utf-8", newline="\\n") as fh:
            fh.write(json.dumps(payload, indent=2) + "\\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_p, dest_path)
        try:
            os.chmod(dest_path, 0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp_p):
            try:
                os.remove(tmp_p)
            except OSError:
                pass

for _lbl, _p in (("install_dir", install_dir), ("config_dir", cfg_dir), ("staging_zip", staging_zip)):
    _ps = str(_p or "").strip()
    if os.name == "nt" and (not _ps or _ps.startswith(("/", "\\\\")) or ":" not in _ps[:3]):
        raise RuntimeError(f"Drive-less {_lbl} blocked on Windows: {_p!r}")

stage_dir = f"{os.path.normpath(install_dir)}._staging_{os.getpid()}"
prev_dir = f"{os.path.normpath(install_dir)}._prev_{os.getpid()}"
on_windows = os.name == "nt"

def main_of(folder):
    return os.path.join(folder, "src", "ally_companion", "__main__.py")

def left_from_before():
    # Folders of an update that was cut off. Only one computer at a time gets here, so nobody is using them.
    parent, name = os.path.split(os.path.normpath(install_dir))
    mark = re.compile(re.escape(name) + r"[.]_(staging|prev)_[0-9]+")
    return [os.path.join(parent, n) for n in sorted(os.listdir(parent)) if mark.fullmatch(n)] if os.path.isdir(parent) else []

def refuse_during_own_update():
    try:
        with open(os.path.join(install_dir, ".ally-companion-update", "plan.json"), "r", encoding="utf-8-sig") as fh:
            plan = json.load(fh)
        if plan.get("state") in ("done", "failed") or not 0 <= time.time() - float(plan["at"]) < 3600:
            return
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return
    raise RuntimeError("Ally Companion on the handheld is updating itself. Wait until it is open again, then look whether an update is still needed.")

def phone_service(what):
    # It runs inside the app's folder, and Windows does not let go of a folder that a program runs in.
    if not on_windows:
        return False
    here = os.path.normpath(install_dir).replace("'", "''") + os.sep
    script = "$t = Get-ScheduledTask -TaskName 'AllyCompanion-Mobile-Agent' -ErrorAction SilentlyContinue; "
    if what == "stop":
        script += ("if ($t -and $t.State -eq 'Running' -and ($t.Actions[0].WorkingDirectory + '" + os.sep + "').StartsWith('" + here
                   + "', 'OrdinalIgnoreCase')) { $t | Stop-ScheduledTask; 'stopped' }")
    else:
        script += "if ($t) { $t | Start-ScheduledTask }"
    try:
        said = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, timeout=40, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "stopped" in (said or "")

def move(source, target, seconds):
    # A virus scanner or a program that is just closing can hold a folder for a moment.
    end = time.monotonic() + seconds
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.25)

service_stopped = False
try:
    refuse_during_own_update()
    for old in left_from_before():
        if "._prev_" in os.path.basename(old) and not os.path.exists(install_dir) and os.path.isfile(main_of(old)):
            os.replace(old, install_dir)  # the version that was there before the cut
    if not os.path.isfile(staging_zip):
        raise RuntimeError("Uploaded application bundle zip is missing on handheld.")
    actual_sha = sha256_disk(staging_zip)
    if actual_sha != expected_sha.lower():
        raise RuntimeError("The app did not reach the handheld complete. Try again.")

    if os.path.exists(stage_dir):
        shutil.rmtree(stage_dir, onerror=_clear_ro)
    os.makedirs(stage_dir, exist_ok=True)

    extracted_files = 0
    with zipfile.ZipFile(staging_zip, "r") as zf:
        for info in zf.infolist():
            if info.is_dir() or info.filename.endswith("/"):
                continue
            segs = safe_arc_segments(info.filename)
            dst_fp = os.path.join(stage_dir, *segs)
            os.makedirs(os.path.dirname(dst_fp), exist_ok=True)
            with zf.open(info, "r") as rfh, open(dst_fp, "wb") as wfh:
                shutil.copyfileobj(rfh, wfh)
            extracted_files += 1

    staged_main = os.path.join(stage_dir, "src", "ally_companion", "__main__.py")
    staged_cmd = os.path.join(stage_dir, "launchers", "Launch Ally Companion.cmd")
    if not os.path.isfile(staged_main) or not os.path.isfile(staged_cmd):
        raise RuntimeError("Extracted handheld bundle is missing __main__.py or Launch Ally Companion.cmd.")

    now_iso = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    launcher_final = os.path.join(install_dir, "launchers", "Launch Ally Companion.cmd")
    version_meta = {
        "version": app_version,
        "bundle_sha256": expected_sha.lower(),
        "installed_at": now_iso,
        "mode": "local_handheld",
        "install_dir": install_dir,
        "launcher_path": launcher_final,
        "file_count": extracted_files,
    }
    atomic_write_json(os.path.join(stage_dir, "installed_version.json"), version_meta)

    # Read the existing config before replacing anything, and keep a copy if it cannot be parsed.
    warnings = []
    os.makedirs(cfg_dir, exist_ok=True)
    cfg_path = os.path.join(cfg_dir, "config.json")
    cfg_obj = {}
    if os.path.isfile(cfg_path) and not os.path.islink(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as cfh:
                parsed_c = json.loads(cfh.read())
        except ValueError:
            parsed_c = None
        if isinstance(parsed_c, dict):
            cfg_obj = parsed_c
        else:
            stamp = datetime.datetime.now().strftime("%%Y%%m%%d_%%H%%M%%S")
            kept_cfg = f"{cfg_path}.unreadable-{stamp}"
            shutil.copy2(cfg_path, kept_cfg)
            warnings.append(f"The existing config.json was unreadable and was reset. A copy is at {kept_cfg}.")

    if os.path.exists(prev_dir):
        shutil.rmtree(prev_dir, onerror=_clear_ro)
    had_existing = os.path.exists(install_dir)
    if had_existing:
        service_stopped = phone_service("stop")
        try:
            move(install_dir, prev_dir, 8)
        except PermissionError:
            raise RuntimeError(
                "Ally Companion is still open on the handheld, so it could not be updated. Close it there, then try again."
                " The version on the handheld still works."
            )
    try:
        move(stage_dir, install_dir, 8)
    except BaseException:
        if had_existing and os.path.exists(prev_dir) and not os.path.exists(install_dir):
            move(prev_dir, install_dir, 8)
        raise
    for old in left_from_before():
        if old != prev_dir:
            shutil.rmtree(old, onerror=_clear_ro)
    if os.path.exists(prev_dir):
        shutil.rmtree(prev_dir, onerror=_clear_ro)
        if os.path.exists(prev_dir):
            warnings.append(f"The previous app version could not be fully removed from {prev_dir}.")

    # Ensure handheld config.json exists and runs in local_handheld mode by default
    cfg_obj["mode"] = "local_handheld"
    cfg_obj.setdefault("host", "")
    cfg_obj.setdefault("ssh_user", "")
    cfg_obj.setdefault("ssh_key", "")
    cfg_obj.setdefault("port", 22)
    cfg_obj.setdefault("data_root", "")
    cfg_obj.setdefault("nexus_api_key", "")
    cfg_obj.setdefault("excluded_games", None)
    cfg_obj.setdefault("xbox_remote_play_client", "xbox_app")
    cfg_obj.setdefault("pc_streaming_host", "")
    cfg_obj.setdefault("custom_mod_targets", None)
    cfg_obj.setdefault("devices", None)
    cfg_obj.setdefault("active_device_id", "")
    atomic_write_json(cfg_path, cfg_obj)

    print(json.dumps({
        "ok": True,
        "install_dir": install_dir,
        "launcher_path": launcher_final,
        "installed_version_path": os.path.join(install_dir, "installed_version.json"),
        "config_dir": cfg_dir,
        "config_path": cfg_path,
        "mode": cfg_obj["mode"],
        "file_count": extracted_files,
        "installed_at": now_iso,
        "warnings": warnings,
    }))
except Exception as exc:
    if os.path.exists(stage_dir):
        shutil.rmtree(stage_dir, onerror=_clear_ro)
    print(json.dumps({"ok": False, "error": str(exc)}))
finally:
    if service_stopped:
        phone_service("start")
    if os.path.exists(staging_zip):
        try:
            os.remove(staging_zip)
        except OSError:
            pass
""" % (  # noqa: UP031
        json.dumps(remote_install_dir),
        json.dumps(remote_config_dir),
        json.dumps(remote_staging_zip),
        json.dumps(bundle_sha256),
        json.dumps(app_version),
    )

    with device_operation(transport, "setup.app"):  # not beside a task of another computer, or another update
        inst_res = transport.run_python(install_py, timeout=timeout)
    inst_data = parse_remote_json_result(
        inst_res,
        "The app on the handheld could not be updated.",
        require_ok=True,
        if_lost="The new version may already be there. Look at the version on the Overview, then try again.",
    )

    shortcut_paths: list[str] = []
    shortcuts_created = False
    if create_shortcuts:
        escaped_install = remote_install_dir.replace("'", "''")
        shortcut_ps = f"""
$ErrorActionPreference = 'Stop'
$InstallDir = '{escaped_install}'
$ScriptPath = Join-Path $InstallDir 'launchers\\install_windows_shortcut.ps1'
if (Test-Path -LiteralPath $ScriptPath) {{
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ScriptPath
}}
"""
        sc_res = transport.run_powershell(shortcut_ps, timeout=25)
        if sc_res.ok and sc_res.stdout.strip():
            for line in sc_res.stdout.splitlines():
                cleaned = line.strip()
                if cleaned.lower().startswith("created shortcut:"):
                    shortcut_paths.append(cleaned.split(":", 1)[1].strip())
            shortcuts_created = bool(shortcut_paths)

    if isinstance(program, dict):
        return {**done, "warnings": [str(w) for w in inst_data.get("warnings") or []]}
    return {
        "ok": True,
        "version": app_version,
        "bundle_sha256": bundle_sha256,
        "bundle_size_bytes": len(zip_bytes),
        "install_dir": str(inst_data["install_dir"]),
        "launcher_path": str(inst_data["launcher_path"]),
        "installed_version_path": str(inst_data["installed_version_path"]),
        "config_dir": str(inst_data["config_dir"]),
        "config_path": str(inst_data["config_path"]),
        "mode": str(inst_data["mode"]),
        "file_count": int(inst_data.get("file_count") or 0),
        "installed_at": str(inst_data.get("installed_at") or ""),
        "warnings": [str(w) for w in inst_data.get("warnings") or []],
        "shortcuts_requested": bool(create_shortcuts),
        "shortcuts_created": shortcuts_created,
        "shortcut_paths": shortcut_paths,
    }


def inspect_handheld_local_app_status(
    transport: HandheldTransport,
    *,
    install_dir_override: str = "",
    config_dir_override: str = "",
    repo_or_pkg_root: str | Path | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    """Inspect whether local-mode Ally Companion is installed, configured, and up to date on the handheld."""
    safe_install_override = _validate_override_path_allow_posix(install_dir_override)
    safe_config_override = _validate_override_path_allow_posix(config_dir_override)

    expected_sha = ""
    expected_version = ally_companion.__version__
    try:
        local_bundle = build_clean_handheld_app_zip_bytes(repo_or_pkg_root)
        expected_sha = hashlib.sha256(local_bundle).hexdigest().lower()
        expected_version = _extract_version_from_zip_bytes(local_bundle)
    except SafetyViolationError:
        pass

    inspect_py = """
import json, os, platform, re

inst_override = %s
cfg_override = %s

up = os.environ.get("USERPROFILE") or os.path.expanduser("~")
local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
appdata_roaming = os.environ.get("APPDATA", "").strip()

if inst_override:
    install_dir = inst_override
elif local_appdata:
    install_dir = os.path.join(local_appdata, "AllyCompanion", "app")
else:
    install_dir = os.path.join(up, "AllyCompanion", "app")

if cfg_override:
    cfg_dir = cfg_override
else:
    env_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip()
    cfg_dir = os.path.expanduser(env_cfg) if env_cfg else os.path.join(up, ".ally-companion")

for _lbl, _p in (("install_dir", install_dir), ("config_dir", cfg_dir)):
    _ps = str(_p or "").strip()
    if os.name == "nt" and (not _ps or _ps.startswith(("/", "\\\\")) or ":" not in _ps[:3]):
        raise RuntimeError(f"Drive-less {_lbl} blocked on Windows: {_p!r}")

main_py = os.path.join(install_dir, "src", "ally_companion", "__main__.py")
init_py = os.path.join(install_dir, "src", "ally_companion", "__init__.py")
launcher_cmd = os.path.join(install_dir, "launchers", "Launch Ally Companion.cmd")
ver_json = os.path.join(install_dir, "installed_version.json")
cfg_path = os.path.join(cfg_dir, "config.json")

has_core_files = os.path.isfile(main_py) and os.path.isfile(launcher_cmd)
%s
program = None if inst_override else find_program()
ver_meta = {}
if os.path.isfile(ver_json) and not os.path.islink(ver_json):
    try:
        with open(ver_json, "r", encoding="utf-8") as vfh:
            parsed_v = json.loads(vfh.read())
            if isinstance(parsed_v, dict):
                ver_meta = parsed_v
    except (OSError, ValueError):
        ver_meta = {}

installed_version = str(ver_meta.get("version") or "").strip()
if not installed_version and os.path.isfile(init_py):
    try:
        with open(init_py, "r", encoding="utf-8", errors="replace") as ifh:
            m = re.search(r'^__version__\\s*=\\s*["\\\']([^"\\\']+)["\\\']', ifh.read(), flags=re.M)
            if m:
                installed_version = m.group(1).strip()
    except OSError:
        pass

other_version = installed_version if program and has_core_files else ""
if program:
    has_core_files, install_dir, installed_version = True, program["folder"], program["version"]
    launcher_cmd, ver_meta = os.path.join(program["folder"], "AllyCompanion.exe"), {}

cfg_exists = os.path.isfile(cfg_path) and not os.path.islink(cfg_path)
configured_mode = ""
if cfg_exists:
    try:
        with open(cfg_path, "r", encoding="utf-8") as cfh:
            parsed_c = json.loads(cfh.read())
            if isinstance(parsed_c, dict):
                configured_mode = str(parsed_c.get("mode") or "")
    except (OSError, ValueError):
        configured_mode = ""

desktop_candidates = []
if os.name == "nt":
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            desktop_candidates.append(os.path.join(buf.value, "Ally Companion.lnk"))
    except Exception:
        pass
for od_var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
    od_dir = os.environ.get(od_var, "").strip()
    if od_dir:
        desktop_candidates.append(os.path.join(od_dir, "Desktop", "Ally Companion.lnk"))
if up:
    desktop_candidates.append(os.path.join(up, "Desktop", "Ally Companion.lnk"))

start_menu_lnk = (
    os.path.join(appdata_roaming, "Microsoft", "Windows", "Start Menu", "Programs", "Ally Companion.lnk")
    if appdata_roaming
    else ""
)

print(json.dumps({
    "ok": True,
    "installed": bool(has_core_files),
    "installed_by": "setup" if program else "computer",
    "install_dir": install_dir,
    "launcher_path": launcher_cmd,
    "installed_version_path": ver_json,
    "installed_version": installed_version,
    "other_version": other_version,
    "installed_bundle_sha256": str(ver_meta.get("bundle_sha256") or "").lower(),
    "installed_at": str(ver_meta.get("installed_at") or ""),
    "file_count": int(ver_meta.get("file_count") or 0),
    "config_dir": cfg_dir,
    "config_path": cfg_path,
    "config_exists": cfg_exists,
    "configured_mode": configured_mode,
    "shortcuts": {
        "desktop": any(bool(p and os.path.isfile(p)) for p in desktop_candidates),
        "start_menu": bool(start_menu_lnk and os.path.isfile(start_menu_lnk)),
    },
    "python_version": platform.python_version(),
}))
""" % (json.dumps(safe_install_override), json.dumps(safe_config_override), _FIND_PROGRAM)  # noqa: UP031

    res = transport.run_python(inspect_py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        err_msg = (res.stderr or "Could not inspect handheld local app status.").strip()
        if "Drive-less " in err_msg:
            raise SafetyViolationError(err_msg)
        return {
            "ok": False,
            "installed": False,
            "expected_version": expected_version,
            "expected_bundle_sha256": expected_sha,
            "up_to_date": False,
            "update_available": False,
            "error": err_msg,
        }

    status = json.loads(res.stdout)
    installed = bool(status.get("installed"))
    inst_ver = str(status.get("installed_version") or "")
    inst_sha = str(status.get("installed_bundle_sha256") or "").lower()

    # The installed app has no record of its files. Its version says it all, because only published ones get there.
    sha_matches = (not expected_sha) or status.get("installed_by") == "setup" or (bool(inst_sha) and inst_sha == expected_sha)
    newer_there = installed and is_newer(inst_ver, expected_version)
    # A copy that a computer put there earlier, which the phone service may still use.
    other_behind = is_newer(expected_version, str(status.get("other_version") or expected_version))
    up_to_date = bool(installed and inst_ver == expected_version and sha_matches and not other_behind)

    status["expected_version"] = expected_version
    status["expected_bundle_sha256"] = expected_sha
    status["up_to_date"] = up_to_date
    status["newer_on_handheld"] = bool(newer_there)
    status["update_available"] = bool(installed and not up_to_date and not newer_there)
    return status
