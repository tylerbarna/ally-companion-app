"""The icons on tabs and buttons, from Lucide (https://lucide.dev), the same set the phone app uses.

They are drawn by the stylesheet as a mask in the color of the text, so they fit every theme and stay when a button changes
its text. The text always says what a button does, so an icon needs no words of its own.

The drawings are under this license:

ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT). All other copyright (c) for Lucide are held by Lucide Contributors 2022.

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
"""

from __future__ import annotations

from urllib.parse import quote

# Name in Lucide -> what is drawn in a square of 24 by 24.
_DRAWN = {
    "layout-dashboard": "<rect width='7' height='9' x='3' y='3' rx='1'/><rect width='7' height='5' x='14' y='3' rx='1'/><rect width='7' height='9' x='14' y='12' rx='1'/><rect width='7' height='5' x='3' y='16' rx='1'/>",
    "hard-drive": "<line x1='22' x2='2' y1='12' y2='12'/><path d='M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z'/><line x1='6' x2='6.01' y1='16' y2='16'/><line x1='10' x2='10.01' y1='16' y2='16'/>",
    "save": "<path d='M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z'/><path d='M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7'/><path d='M7 3v4a1 1 0 0 0 1 1h7'/>",
    "puzzle": "<path d='M15.39 4.39a1 1 0 0 0 1.68-.474 2.5 2.5 0 1 1 3.014 3.015 1 1 0 0 0-.474 1.68l1.683 1.682a2.414 2.414 0 0 1 0 3.414L19.61 15.39a1 1 0 0 1-1.68-.474 2.5 2.5 0 1 0-3.014 3.015 1 1 0 0 1 .474 1.68l-1.683 1.682a2.414 2.414 0 0 1-3.414 0L8.61 19.61a1 1 0 0 0-1.68.474 2.5 2.5 0 1 1-3.014-3.015 1 1 0 0 0 .474-1.68l-1.683-1.682a2.414 2.414 0 0 1 0-3.414L4.39 8.61a1 1 0 0 1 1.68.474 2.5 2.5 0 1 0 3.014-3.015 1 1 0 0 1-.474-1.68l1.683-1.682a2.414 2.414 0 0 1 3.414 0z'/>",
    "gamepad-2": "<line x1='6' x2='10' y1='11' y2='11'/><line x1='8' x2='8' y1='9' y2='13'/><line x1='15' x2='15.01' y1='12' y2='12'/><line x1='18' x2='18.01' y1='10' y2='10'/><path d='M17.32 5H6.68a4 4 0 0 0-3.978 3.59c-.006.052-.01.101-.017.152C2.604 9.416 2 14.456 2 16a3 3 0 0 0 3 3c1 0 1.5-.5 2-1l1.414-1.414A2 2 0 0 1 9.828 16h4.344a2 2 0 0 1 1.414.586L17 18c.5.5 1 1 2 1a3 3 0 0 0 3-3c0-1.545-.604-6.584-.685-7.258-.007-.05-.011-.1-.017-.151A4 4 0 0 0 17.32 5z'/>",
    "cast": "<path d='M2 8V6a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-6'/><path d='M2 12a9 9 0 0 1 8 8'/><path d='M2 16a5 5 0 0 1 4 4'/><line x1='2' x2='2.01' y1='20' y2='20'/>",
    "heart-pulse": "<path d='M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z'/><path d='M3.22 12H9.5l.5-1 2 4.5 2-7 1.5 3.5h5.27'/>",
    "circle-help": "<circle cx='12' cy='12' r='10'/><path d='M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3'/><path d='M12 17h.01'/>",
    "clock": "<circle cx='12' cy='12' r='10'/><polyline points='12 6 12 12 16 14'/>",
    "refresh-cw": "<path d='M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8'/><path d='M21 3v5h-5'/><path d='M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16'/><path d='M8 16H3v5'/>",
    "arrow-left-right": "<path d='M8 3 4 7l4 4'/><path d='M4 7h16'/><path d='m16 21 4-4-4-4'/><path d='M20 17H4'/>",
    "smartphone": "<rect width='14' height='20' x='5' y='2' rx='2' ry='2'/><path d='M12 18h.01'/>",
    "wand-sparkles": "<path d='m21.64 3.64-1.28-1.28a1.21 1.21 0 0 0-1.72 0L2.36 18.64a1.21 1.21 0 0 0 0 1.72l1.28 1.28a1.2 1.2 0 0 0 1.72 0L21.64 5.36a1.2 1.2 0 0 0 0-1.72'/><path d='m14 7 3 3'/><path d='M5 6v4'/><path d='M19 14v4'/><path d='M10 2v2'/><path d='M7 8H3'/><path d='M21 16h-4'/><path d='M11 3H9'/>",
    "download": "<path d='M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4'/><polyline points='7 10 12 15 17 10'/><line x1='12' x2='12' y1='15' y2='3'/>",
    "square": "<rect width='18' height='18' x='3' y='3' rx='2'/>",
    "trash-2": "<path d='M3 6h18'/><path d='M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6'/><path d='M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2'/><line x1='10' x2='10' y1='11' y2='17'/><line x1='14' x2='14' y1='11' y2='17'/>",
    "search": "<circle cx='11' cy='11' r='8'/><path d='m21 21-4.3-4.3'/>",
    "plus": "<path d='M5 12h14'/><path d='M12 5v14'/>",
    "folder-open": "<path d='m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2'/>",
    "upload": "<path d='M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4'/><polyline points='17 8 12 3 7 8'/><line x1='12' x2='12' y1='3' y2='15'/>",
    "monitor-down": "<path d='M12 13V7'/><path d='m15 10-3 3-3-3'/><rect width='20' height='14' x='2' y='3' rx='2'/><path d='M12 17v4'/><path d='M8 21h8'/>",
    "cloud": "<path d='M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z'/>",
    "palette": "<circle cx='13.5' cy='6.5' r='.5' fill='currentColor'/><circle cx='17.5' cy='10.5' r='.5' fill='currentColor'/><circle cx='8.5' cy='7.5' r='.5' fill='currentColor'/><circle cx='6.5' cy='12.5' r='.5' fill='currentColor'/><path d='M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z'/>",
    "dices": "<rect width='12' height='12' x='2' y='10' rx='2' ry='2'/><path d='m17.92 14 3.5-3.5a2.24 2.24 0 0 0 0-3l-5-4.92a2.24 2.24 0 0 0-3 0L10 6'/><path d='M6 18h.01'/><path d='M10 14h.01'/><path d='M15 6h.01'/><path d='M18 9h.01'/>",
    "undo-2": "<path d='M9 14 4 9l5-5'/><path d='M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5a5.5 5.5 0 0 1-5.5 5.5H11'/>",
    "battery-charging": "<path d='M15 7h1a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2h-2'/><path d='M6 7H4a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h1'/><path d='m11 7-3 5h4l-3 5'/><line x1='22' x2='22' y1='11' y2='13'/>",
    "moon": "<path d='M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z'/>",
    "power": "<path d='M12 2v10'/><path d='M18.4 6.6a9 9 0 1 1-12.77.04'/>",
    "plane": "<path d='M17.8 19.2 16 11l3.5-3.5C21 6 21.5 4 21 3c-1-.5-3 0-4.5 1.5L13 8 4.8 6.2c-.5-.1-.9.1-1.1.5l-.3.5c-.2.5-.1 1 .3 1.3L9 12l-2 3H4l-1 1 3 2 2 3 1-1v-3l3-2 3.5 5.3c.3.4.8.5 1.3.3l.5-.2c.4-.3.6-.7.5-1.2z'/>",
    "life-buoy": "<circle cx='12' cy='12' r='10'/><path d='m4.93 4.93 4.24 4.24'/><path d='m14.83 9.17 4.24-4.24'/><path d='m14.83 14.83 4.24 4.24'/><path d='m9.17 14.83-4.24 4.24'/><circle cx='12' cy='12' r='4'/>",
    "copy": "<rect width='14' height='14' x='8' y='8' rx='2' ry='2'/><path d='M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2'/>",
    "clipboard-list": "<rect width='8' height='4' x='8' y='2' rx='1' ry='1'/><path d='M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2'/><path d='M12 11h4'/><path d='M12 16h4'/><path d='M8 11h.01'/><path d='M8 16h.01'/>",
    "eye-off": "<path d='M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49'/><path d='M14.084 14.158a3 3 0 0 1-4.242-4.242'/><path d='M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143'/><path d='m2 2 20 20'/>",
    "check": "<path d='M20 6 9 17l-5-5'/>",
    "triangle-alert": "<path d='m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3'/><path d='M12 9v4'/><path d='M12 17h.01'/>",
}

# Name in Lucide -> the ids of the tabs and buttons that show it. Others say data-icon="name" themselves.
_SHOWN_ON: dict[str, tuple[str, ...]] = {
    "layout-dashboard": ("tabbtn-overview",),
    "hard-drive": ("tabbtn-storage", "previewSdNtfsBtn"),
    "save": ("tabbtn-saves", "backupEmudeckSavesBtn", "travelBackupSavesBtn", "backupSavesBtn", "wizBackupNowBtn", "backUpPickedBtn", "autoNowBtn", "saveModProfileBtn", "backupControllerBtn"),
    "puzzle": ("tabbtn-mods",),
    "clock": ("tabbtn-playtime", "playOnBtn"),
    "gamepad-2": ("tabbtn-emulation", "gamepadNavBtn", "toggleGamepadTesterBtn"),
    "cast": ("tabbtn-streaming",),
    "heart-pulse": ("tabbtn-safety",),
    "circle-help": ("tabbtn-help",),
    "refresh-cw": ("refreshBtn", "refreshMediaBtn", "refreshSnapshotsBtn", "emuRefreshBtn", "refreshStartupBtn", "refreshTailscaleBtn", "refreshTravelBtn", "refreshRescueBtn", "refreshComputersBtn", "findSavesBtn", "refreshMobileQrBtn"),
    "arrow-left-right": ("syncNowBtn",),
    "smartphone": ("openMobilePairBtn", "enablePhoneCompanionBtn"),
    "wand-sparkles": ("openSetupBtn", "bannerOpenWizardBtn"),
    "download": ("topUpdateBtn", "exportMediaBtn", "wizDownloadZipBtn", "mvDownloadBtn", "updateGoBtn", "checkUpdatesBtn", "checkModUpdatesBtn", "exportConfigBtn", "overviewDeployLocalAppBtn", "wizDeployLocalAppBtn", "installTailscaleBtn"),
    "square": ("cancelJobBtn", "mediaStopBtn", "transferStopBtn", "saveStopBtn", "snapshotStopBtn", "updateStopBtn"),
    "trash-2": ("cleanCachesBtn", "playDeleteBtn"),
    "search": ("scanCachesBtn", "searchCatalogBtn", "runEmudeckAuditBtn"),
    "plus": ("emuAddBtn", "uploadModArchiveBtn"),
    "folder-open": ("openCustomGameBtn", "emuFolderBtn", "refreshTransferBtn"),
    "upload": ("uploadFileBtn", "playniteBtn", "copyBackBtn"),
    "monitor-down": ("copyHereBtn",),
    "cloud": ("cloudSyncCheckBtn",),
    "palette": ("openLookBtn", "newThemeBtn"),
    "dices": ("randomThemeBtn",),
    "undo-2": ("earlierBtn", "earlierGoBtn", "resetLookBtn", "restoreStartupBtn", "restoreDefaultsBtn"),
    "battery-charging": ("refreshBatteryBtn",),
    "moon": ("applyBagSafeGuardBtn", "travelApplyWakeGuardBtn", "travelHibernateNowBtn"),
    "power": ("overviewWakeBtn",),
    "plane": ("openTravelCheckBtn",),
    "life-buoy": ("openRescueBtn",),
    "copy": ("copyThemeCodeBtn", "reportCopyBtn", "copyRemoveRemoteBtn"),
    "clipboard-list": ("reportBtn", "autoGamesBtn"),
    "eye-off": ("hideSelectedGameBtn", "hideTailscaleCardBtn"),
}


def _picture(name: str) -> str:
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='#000' stroke-width='2'"
        f" stroke-linecap='round' stroke-linejoin='round'>{_DRAWN[name]}</svg>"
    )
    data = quote(svg, safe=" ='/:")
    return f'url("data:image/svg+xml,{data}")'


def icon_ids() -> list[str]:
    """Return the id of every tab and button with an icon."""
    return [one for ids in _SHOWN_ON.values() for one in ids]


def icon_css() -> str:
    """Return the style rules that put the icons in place."""
    rules = [
        f"{', '.join(['#' + one for one in ids] + [f'[data-icon={name}]'])} {{ --icon: {_picture(name)}; }}"
        for name, ids in _SHOWN_ON.items()
    ]
    everywhere = ", ".join(["[data-icon]"] + ["#" + one for one in icon_ids()])
    states = {"busy": "refresh-cw", "done": "check", "problem": "triangle-alert"}
    rules.append(f":root {{ {' '.join(f'--icon-{state}: {_picture(name)};' for state, name in states.items())} }}")
    rules.append(
        f":is({everywhere})::before {{ content: \"\"; flex: none; inline-size: 1.15em; block-size: 1.15em; background: currentColor;"
        " -webkit-mask: var(--icon) center / contain no-repeat; mask: var(--icon) center / contain no-repeat; }"
    )
    # In high contrast Windows picks the colors, and would paint the icon like the page behind it.
    rules.append(
        f"@media (forced-colors: active) {{ :is({everywhere})::before {{ background: ButtonText; }}"
        f" :is({everywhere}):disabled::before {{ background: GrayText; }} }}"
    )
    return "\n".join(rules)
