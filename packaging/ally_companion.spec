# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir build specification for Ally Companion."""

import importlib.metadata
import importlib.util
import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

REPO_ROOT = Path(SPECPATH).resolve().parent
SRC_ROOT = REPO_ROOT / "src"

# The build looks for the app's parts by importing it. Without this it finds none, and packs an app that cannot start.
sys.path.insert(0, str(SRC_ROOT))
hidden_imports = collect_submodules("ally_companion")
if "ally_companion.web.server" not in hidden_imports:
    raise SystemExit("The app's own code was not found, so nothing was built.")
if "glob" not in hidden_imports:
    hidden_imports.append("glob")
# The packaged app also runs the scripts that a computer sends to the handheld. They are only text here, so PyInstaller
# does not see what they import.
SENT_IMPORT = re.compile(r"(?m)^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w., ]+))")
for _source in SRC_ROOT.rglob("*.py"):
    for _from, _names in SENT_IMPORT.findall(_source.read_text(encoding="utf-8")):
        for _name in [_from, *_names.split(",")]:
            _name = _name.split(" as ")[0].strip()
            if _name.split(".")[0] in sys.stdlib_module_names and importlib.util.find_spec(_name) is not None:
                hidden_imports.append(_name)
hidden_imports = sorted(set(hidden_imports))
for _opt_mod in ("webview", "segno", "py7zr"):
    if importlib.util.find_spec(_opt_mod) is not None:
        hidden_imports.extend(collect_submodules(_opt_mod))

bundled_datas = [
    (str(REPO_ROOT / "setup" / "Setup-Handheld-Remote.ps1"), "setup"),
    (str(REPO_ROOT / "setup" / "Undo-Handheld-Remote.ps1"), "setup"),
    (str(REPO_ROOT / "setup" / "Connect-This-Handheld.ps1"), "setup"),
    (str(REPO_ROOT / "setup" / "Setup-Handheld-Mobile.ps1"), "setup"),
    (str(REPO_ROOT / "setup" / "Undo-Handheld-Mobile.ps1"), "setup"),
    (str(REPO_ROOT / "launchers" / "Launch Ally Companion.cmd"), "launchers"),
    (str(REPO_ROOT / "launchers" / "install_windows_shortcut.ps1"), "launchers"),
    (str(REPO_ROOT / "docs"), "docs"),
    (str(REPO_ROOT / "pyproject.toml"), "."),
    (str(REPO_ROOT / "README.md"), "."),
    (str(REPO_ROOT / "LICENSE"), "."),
]
if (REPO_ROOT / "THIRD_PARTY_NOTICES.md").is_file():
    bundled_datas.append((str(REPO_ROOT / "THIRD_PARTY_NOTICES.md"), "."))

# The app holds a copy of these libraries and of Python, so it has to hold their license texts too.
LICENSE_NAME = re.compile(r"(LICEN[CS]E|COPYING|NOTICE|AUTHORS)", re.IGNORECASE)
pinned = (REPO_ROOT / "packaging" / "requirements" / "windows-build.txt").read_text(encoding="utf-8")
for name in re.findall(r"(?m)^([A-Za-z0-9._-]+)==", pinned):
    try:
        dist = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        continue  # needed on another system only
    texts = [f for f in dist.files or [] if ".dist-info" in f.parts[0] and LICENSE_NAME.match(f.name)]
    if not texts:
        raise SystemExit(f"No license text was found for {name}.")
    bundled_datas += [(str(dist.locate_file(f)), f"licenses/{name}") for f in texts]
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if sys.platform == "win32" and not python_license.is_file():
    raise SystemExit("Python's license text was not found.")
if python_license.is_file():
    bundled_datas.append((str(python_license), "licenses/python"))

pkg_src_dir = SRC_ROOT / "ally_companion"
for py_fp in sorted(pkg_src_dir.rglob("*.py")):
    if "__pycache__" in py_fp.parts or py_fp.is_symlink():
        continue
    rel_parent = py_fp.relative_to(REPO_ROOT).parent.as_posix()
    bundled_datas.append((str(py_fp), rel_parent))

a = Analysis(
    [str(REPO_ROOT / "packaging" / "start_app.py")],
    pathex=[str(SRC_ROOT)],
    binaries=[],
    datas=bundled_datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

# What Windows shows under Properties, Details. Signing refuses a file that does not name the product and the version.
sys.path.insert(0, str(REPO_ROOT / "packaging"))
from app_version import app_version, file_version
from PyInstaller.utils.win32 import versioninfo

VERSION = app_version(REPO_ROOT)
details = {
    "CompanyName": "Ally Companion Open Source",
    "FileDescription": "Ally Companion",
    "FileVersion": VERSION,
    "InternalName": "AllyCompanion",
    "LegalCopyright": "MIT License",
    "OriginalFilename": "AllyCompanion.exe",
    "ProductName": "Ally Companion",
    "ProductVersion": VERSION,
}
about = versioninfo.VSVersionInfo(
    ffi=versioninfo.FixedFileInfo(filevers=file_version(VERSION), prodvers=file_version(VERSION)),
    kids=[
        versioninfo.StringFileInfo(
            [versioninfo.StringTable("040904B0", [versioninfo.StringStruct(k, v) for k, v in details.items()])]
        ),
        versioninfo.VarFileInfo([versioninfo.VarStruct("Translation", [0x0409, 1200])]),
    ],
)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AllyCompanion",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    version=about,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="AllyCompanion",
)
