"""Beginner's guide to EmuDeck, shown in the Emulation tab."""

from __future__ import annotations

# (title, HTML body). Written by us and contains no outside input, so it is inserted as it is.
EMUDECK_STEPS: tuple[tuple[str, str], ...] = (
    (
        "Get ready",
        ("Install Steam on the handheld and sign in. EmuDeck uses it for controller settings and for starting games. "
        "Plug in the charger. If you want your games on a memory card, put it in now."),
    ),
    (
        "Install EmuDeck",
        ('On the handheld, open <a href="https://www.emudeck.com/" target="_blank" rel="noopener">emudeck.com</a> '
        "and download the Windows version. Open the file. If Windows says it protected your PC, check that you "
        "downloaded it from emudeck.com, then choose <strong>More info</strong> and <strong>Run anyway</strong>. "
        "EmuDeck installs a few helper programs the first time, so let it finish."),
    ),
    (
        "Choose the simple setup",
        ("Pick <strong>Easy Mode</strong> unless you already know which emulators you want. If it asks you to select your "
            "device, choose the closest match. When it asks where to keep "
        "your games, choose the memory card if you have a big one, or the built-in drive if not. EmuDeck makes a "
        "folder named <strong>Emulation</strong> there and installs the emulators."),
    ),
    (
        "Check it in Ally Companion",
        ("Open the <strong>Emulation</strong> tab and choose <strong>Refresh</strong>. The folder and its consoles "
        "appear. If they don't, open the <strong>⋯</strong> menu, choose <strong>Change Folder</strong>, and type the "
        "location, such as <code>D:\\Emulation</code>."),
    ),
    (
        "Add system files, if you need them",
        ("Some consoles, such as PlayStation, PlayStation 2 and Sega Saturn, need a system file called a BIOS, copied "
        "from your own console. The <strong>System Files</strong> page shows what is missing. Older Nintendo and Sega "
        "cartridge consoles don't need one. PlayStation 3 and Switch system files are added inside their own emulators."),
    ),
    (
        "Add your games",
        ("Choose <strong>Add Games</strong>, or drag files from your computer onto the page. Ally Companion suggests the "
        "console, checks that it accepts the file, and copies it to the right folder. Only use copies of games you own. "
        "Ally Companion doesn't provide games."),
    ),
    (
        "Play",
        ("On the handheld, open <strong>ES-DE</strong>, a menu of all your emulated games. To get box covers, open its "
        "main menu, choose <strong>Scraper</strong>, then <strong>Start</strong>. The covers it downloads also appear in "
        "Ally Companion. Or put your games in your Steam library: open EmuDeck, choose <strong>Steam ROM Manager</strong>, turn on the consoles you want, choose "
        "<strong>Add Games</strong>, then <strong>Parse</strong>, then <strong>Add to Steam</strong>. "
        "With a very large collection, ES-DE is the better choice."),
    ),
    (
        "Update or remove it later",
        ("Open EmuDeck to update it, and use its <strong>Manage Emulators</strong> page to update the emulators. "
        "To remove it, choose <strong>Uninstall</strong> inside EmuDeck. "
        "Before you do, back up your emulator saves and copy the Emulation folder somewhere safe."),
    ),
)

EMULATORS: tuple[tuple[str, str], ...] = (
    ("NES, SNES, Game Boy, Nintendo 64, Sega, Atari", "RetroArch"),
    ("GameCube and Wii", "Dolphin"),
    ("Wii U", "Cemu"),
    ("Nintendo DS", "melonDS"),
    ("Nintendo 3DS", "Azahar"),
    ("Switch", "Ryujinx or Eden"),
    ("PlayStation", "DuckStation"),
    ("PlayStation 2", "PCSX2"),
    ("PlayStation 3", "RPCS3"),
    ("PSP", "PPSSPP"),
    ("PS Vita", "Vita3K"),
    ("Dreamcast", "Flycast"),
    ("Xbox", "xemu"),
    ("Xbox 360", "Xenia"),
    ("Arcade", "MAME"),
    ("Classic point-and-click games", "ScummVM"),
)


def render_emudeck_steps(list_class: str) -> str:
    items = "".join(f"<li><div><strong>{t}</strong><div>{b}</div></div></li>" for t, b in EMUDECK_STEPS)
    return f'<ol class="{list_class}">{items}</ol>'


def render_emulator_table() -> str:
    rows = "".join(f"<tr><td>{c}</td><td>{e}</td></tr>" for c, e in EMULATORS)
    return f"<table><thead><tr><th>Console</th><th>Emulator</th></tr></thead><tbody>{rows}</tbody></table>"
