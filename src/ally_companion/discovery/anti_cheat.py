"""Find the files that anti-cheat programs install next to a game. Mods in such a game can get an account banned."""

ANTI_CHEAT_BINARY_MARKERS = (
    "easyanticheat",
    "eaanticheat",
    "anticheatexpert",
    "beservice",
    "battleye",
    "vgk.sys",
    "vgc.exe",
    "gameguard.des",
    "xigncode",
    "equ8",
)

# Runs on the handheld. It looks in the game's folder, in each folder there, and further down only where games keep
# their programs: Unreal games have them in Game\\Binaries\\Win64 or Game\\Plugins, Xbox games all of it in Content.
ANTI_CHEAT_SCAN_REMOTE_PY = (
    "import os\n_ac_markers = "
    + repr(ANTI_CHEAT_BINARY_MARKERS)
    + r"""
_ac_program_dirs = ("binaries", "win64", "x64", "wingdk", "plugins")

def anti_cheat_in(root, problems=None):
    # True if anti-cheat files are found. What could not be read is added to the problems list.
    problems = [] if problems is None else problems

    def look(path, depth, every_folder):
        deeper = []
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    low = entry.name.lower()
                    if any(m in low for m in _ac_markers):
                        return True
                    try:
                        if depth < 5 and (every_folder or low in _ac_program_dirs) and entry.is_dir(follow_symlinks=False):
                            deeper.append((entry.path, depth + 1, depth == 0 and low == "content"))
                    except OSError as exc:
                        problems.append(str(exc))
        except OSError as exc:
            problems.append(str(exc))
        return any(look(*d) for d in deeper)

    try:
        return bool(root) and os.path.isdir(root) and look(root, 0, True)
    except OSError as exc:
        problems.append(str(exc))
        return False
"""
)
