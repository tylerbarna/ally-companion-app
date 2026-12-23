"""The list of installed games from every store, read on the handheld."""

from .anti_cheat import ANTI_CHEAT_SCAN_REMOTE_PY
from .xbox import XBOX_ADDON_REMOTE_SNIPPET

# Needs the folders found by DISCOVER_ENVIRONMENT_REMOTE_SNIPPET. ``measure=False`` leaves out the slow folder sizes.
INSTALLED_GAMES_REMOTE_SNIPPET = (
    XBOX_ADDON_REMOTE_SNIPPET
    + "\nimport glob, stat\nfrom concurrent.futures import ThreadPoolExecutor\n"
    + ANTI_CHEAT_SCAN_REMOTE_PY
    + r"""
def scan_installed_games(steam_libs_list, xbox_roots_list, vols_list=None, measure=True):
    def parse_acf(txt):
        out = {}
        for m in re.finditer(r'"([A-Za-z0-9_]+)"\s+"([^"]*)"', txt):
            if m.group(1) not in out:
                out[m.group(1)] = m.group(2)
        return out

    def safe_install_name(raw):
        s = (raw or "").strip()
        if not s or s in (".", "..") or any(c in s for c in ("/", "\\", ":", "\x00")):
            return ""
        return s

    def dir_size_safe(root_dir):
        total = 0
        stack = [root_dir]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            # One question for each file instead of four: a game can have a hundred thousand of them.
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
                            continue
                        if stat.S_ISDIR(st.st_mode):
                            stack.append(entry.path)
                        elif stat.S_ISREG(st.st_mode):
                            total += int(st.st_size)
            except OSError:
                continue
        return total

    found_games = []
    active_libs_norm = set()
    for lib in steam_libs_list:
        lib_norm = os.path.normcase(os.path.normpath(lib))
        if lib_norm in active_libs_norm:
            continue
        active_libs_norm.add(lib_norm)
        sa = os.path.join(lib, "steamapps")
        if not os.path.isdir(sa):
            continue
        drive = lib[0].upper() if len(lib) >= 2 and lib[1] == ":" else ""
        for acf in sorted(glob.glob(os.path.join(glob.escape(sa), "appmanifest_*.acf"))):
            try:
                with open(acf, "r", encoding="utf-8", errors="replace") as afh:
                    txt = afh.read()
            except OSError:
                continue
            meta = parse_acf(txt)
            appid = meta.get("appid", "").strip()
            name = meta.get("name", "").strip()
            inst = safe_install_name(meta.get("installdir", ""))
            try:
                size_b = int(meta.get("SizeOnDisk") or 0)
            except (TypeError, ValueError):
                size_b = 0
            if not appid or not name or not inst:
                continue
            if "steamworks" in name.lower() or "proton" in name.lower():
                continue
            found_games.append({
                "store": "steam",
                "id": appid,
                "name": name,
                "drive": drive,
                "library": lib,
                "installdir": inst,
                "install_dir": os.path.join(sa, "common", inst),
                "size_bytes": size_b,
                "acf_path": acf,
            })

    for v in (vols_list or []):
        dl = str(v.get("letter") or "").strip().upper()
        if not dl:
            continue
        arch_root = f"{dl}:\\SteamArchive"
        if os.path.normcase(os.path.normpath(arch_root)) in active_libs_norm:
            continue
        arch_sa = os.path.join(arch_root, "steamapps")
        if not os.path.isdir(arch_sa):
            continue
        for acf in sorted(glob.glob(os.path.join(glob.escape(arch_sa), "appmanifest_*.acf"))):
            try:
                with open(acf, "r", encoding="utf-8", errors="replace") as afh:
                    txt = afh.read()
            except OSError:
                continue
            meta = parse_acf(txt)
            appid = meta.get("appid", "").strip()
            name = meta.get("name", "").strip()
            inst = safe_install_name(meta.get("installdir", ""))
            if not appid or not name or not inst:
                continue
            inst_full = os.path.join(arch_sa, "common", inst)
            try:
                size_b = int(meta.get("SizeOnDisk") or 0)
            except (TypeError, ValueError):
                size_b = 0
            if size_b <= 0 and os.path.isdir(inst_full):
                size_b = None  # added up below
            found_games.append({
                "store": "steam_archived",
                "id": appid,
                "name": name,
                "drive": dl,
                "library": arch_root,
                "installdir": inst,
                "install_dir": inst_full,
                "size_bytes": size_b,
                "acf_path": acf,
            })

    for xr in xbox_roots_list:
        if not os.path.isdir(xr):
            continue
        drive = xr[0].upper() if len(xr) >= 2 and xr[1] == ":" else ""
        try:
            entries = sorted(os.listdir(xr))
        except OSError:
            continue
        for entry in entries:
            full = os.path.join(xr, entry)
            try:
                is_d = os.path.isdir(full) and not _safe_islink(full)
            except OSError:
                continue
            if is_d and not ally_xbox_is_addon(full):
                found_games.append({
                    "store": "xbox",
                    "id": entry,
                    "name": entry,
                    "drive": drive,
                    "library": xr,
                    "install_dir": full,
                    "size_bytes": None,
                })

    epic_dir = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), r"Epic\EpicGamesLauncher\Data\Manifests")
    if os.path.isdir(epic_dir):
        try:
            epic_files = sorted(os.listdir(epic_dir))
        except OSError:
            epic_files = []
        seen_epic = set()
        for fn in epic_files:
            if not fn.lower().endswith(".item"):
                continue
            try:
                with open(os.path.join(epic_dir, fn), "r", encoding="utf-8", errors="replace") as efh:
                    edata = json.loads(efh.read())
            except (OSError, ValueError):
                continue
            if not isinstance(edata, dict):
                continue
            app_name = str(edata.get("AppName") or "").strip()
            disp_name = str(edata.get("DisplayName") or "").strip()
            iloc_raw = str(edata.get("InstallLocation") or "").strip()
            if not app_name or not disp_name or not iloc_raw or app_name in seen_epic:
                continue
            iloc = os.path.normpath(iloc_raw)
            if not os.path.isdir(iloc):
                continue
            seen_epic.add(app_name)
            try:
                esize = int(edata.get("InstallSize") or 0)
            except (TypeError, ValueError):
                esize = 0
            if esize <= 0:
                esize = None
            edrive = iloc[0].upper() if len(iloc) >= 2 and iloc[1] == ":" else ""
            found_games.append({
                "store": "epic",
                "id": app_name,
                "name": disp_name,
                "drive": edrive,
                "library": os.path.dirname(iloc),
                "install_dir": iloc,
                "size_bytes": esize,
            })

    if winreg:
        seen_gog = set()
        for gog_sub in (r"SOFTWARE\WOW6432Node\GOG.com\Games", r"SOFTWARE\GOG.com\Games"):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, gog_sub) as gk:
                    gidx = 0
                    while True:
                        try:
                            sub_name = winreg.EnumKey(gk, gidx)
                            gidx += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(gk, sub_name) as gsub:
                                def _qv(vname, _k=gsub):
                                    try:
                                        v, _ = winreg.QueryValueEx(_k, vname)
                                        return str(v or "").strip()
                                    except OSError:
                                        return ""
                                gpath_raw = _qv("path") or _qv("PATH")
                                gname = _qv("gameName") or _qv("GAMENAME") or sub_name
                                gid = _qv("gameID") or _qv("GAMEID") or sub_name
                        except OSError:
                            continue
                        if not gpath_raw or gid in seen_gog:
                            continue
                        gpath = os.path.normpath(gpath_raw)
                        if not os.path.isdir(gpath):
                            continue
                        seen_gog.add(gid)
                        gdrive = gpath[0].upper() if len(gpath) >= 2 and gpath[1] == ":" else ""
                        found_games.append({
                            "store": "gog",
                            "id": gid,
                            "name": gname,
                            "drive": gdrive,
                            "library": os.path.dirname(gpath),
                            "install_dir": gpath,
                            "size_bytes": None,
                        })
            except OSError:
                continue

    def look_into(game):
        if game["size_bytes"] is None:
            game["size_bytes"] = dir_size_safe(game["install_dir"]) if measure else 0
        game["has_anticheat_binaries"] = anti_cheat_in(game.get("install_dir", ""))

    # Most of this is waiting for the drive, so several games are read at the same time.
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(look_into, found_games))

    return found_games
"""
)
