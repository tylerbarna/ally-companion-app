"""Single-source setup, progressive workspace, QoL tools, safety, and public README reference."""

from __future__ import annotations

from typing import Any

HELP_SECTIONS: list[dict[str, Any]] = [
    {
        "id": "step_by_step_setup",
        "title": "Getting started",
        "summary": "Connecting your handheld to this computer, or using the app on the handheld itself.",
        "items": [
            {
                "question": "How do I connect my handheld to this computer?",
                "answer": (
                    "Install Ally Companion on the handheld too, with the same Ally-Companion-Setup.exe. "
                    "There, choose This is my handheld and then Connect It to My Computer. On this "
                    "computer, choose Setup Wizard at the top of the page and This is my computer. The "
                    "handheld appears by itself. Choose Connect, then tap the code that this computer "
                    "shows on the handheld. Other ways to connect has the earlier ways: typing the "
                    "address, a PIN, or a USB drive."
                ),
            },
            {
                "question": "Can I use Ally Companion on the handheld by itself?",
                "answer": (
                    "Yes. Open Ally Companion from the handheld's Start menu, choose Setup Wizard, "
                    "then This is my handheld, and Use It on Its Own. It also appears in the Apps list of "
                    "the Xbox full screen view on handhelds that have it."
                ),
            },
            {
                "question": "Which handhelds work?",
                "answer": (
                    "Windows 11 handhelds, including the ASUS ROG Ally, ROG Ally X and ROG Xbox Ally "
                    "models, Lenovo Legion Go and Legion Go S, MSI Claw, and a Steam Deck running "
                    "Windows."
                ),
            },
            {
                "question": "What does the handheld need?",
                "answer": (
                    "Ally Companion, installed with Ally-Companion-Setup.exe, and a home Wi-Fi network "
                    "that Windows treats as private. The app asks whether you are at home and sets that "
                    "for you. The handheld needs no Python, unless you connect it with the older pairing "
                    "file, which installs it. To check the network yourself, open Settings -> "
                    "Network & internet -> Wi-Fi, select your network, and look at Network profile "
                    "type. Keep public Wi-Fi, such as in a hotel or cafe, set to Public."
                ),
            },
            {
                "question": "How do I update Ally Companion?",
                "answer": (
                    "Choose Update Ready at the top of the page when it shows up, or open Health & "
                    "Settings -> Get Updates and choose Check for a New Version. You see what is new, "
                    "and nothing is installed until you choose Update Now. The app closes, updates and "
                    "opens again by itself. If the new version does not start, the old one comes back. "
                    "Your settings and backups stay. Then connect to the handheld: if Overview says a "
                    "newer version is ready, choose Update on Handheld."
                ),
            },
            {
                "question": "Can I go back to an earlier version?",
                "answer": (
                    "Yes. Open Health & Settings -> Get Updates and choose Earlier Versions. The app copies "
                    "your settings first. Your backups and what newer versions stored stay, and features the "
                    "earlier version does not have pause until you update again. You can go back as far as 1.1.4."
                ),
            },
            {
                "question": "Something is wrong. Where can I ask or report it?",
                "answer": (
                    "Look at Troubleshooting on the app's GitHub page first: "
                    "github.com/tylerbarna/ally-companion-app. To report a problem, choose Details for a Problem Report "
                    "at the top of this page. The app puts together what helps to find the cause. Look it over, "
                    "then choose Open the Form, which opens a form on GitHub with the text filled in. Nothing is public until you "
                    "submit it there. You need a free GitHub account, and everyone can read what you write, so leave out "
                    "names, passwords and keys."
                ),
            },
            {
                "question": "Can I use it on Windows, Mac and my phone?",
                "answer": (
                    "Yes. Windows and Mac computers can do everything. The phone app covers the "
                    "common jobs: battery and storage, moving games, save backups, adding mods, "
                    "screenshots, travel check, closing a frozen game, and hibernating the handheld."
                ),
            },
        ],
    },
    {
        "id": "progressive_tabs_and_setup",
        "title": "Tabs and optional features",
        "summary": "Turn on what you want and hide the rest.",
        "items": [
            {
                "question": "Why does a tab ask me to set something up?",
                "answer": (
                    "Saves, Mods, Emulation and Streaming each rely on other programs. If those are "
                    "already on the handheld, the tab opens straight away. If not, it shows what's "
                    "missing and offers to install it. To hide a tab you don't use, or bring one "
                    "back, open Health & Settings -> Tabs & Features."
                ),
            },
            {
                "question": "How do I use my phone?",
                "answer": (
                    "Choose Pair Mobile Phone at the top, then Turn On Phone Pairing. Open the Ally "
                    "Companion app on your phone and scan the code within two minutes. You can "
                    "remove a phone or turn this off in the same place."
                ),
            },
            {
                "question": "Can I use it away from home?",
                "answer": (
                    "Yes, with Tailscale, a free app that connects your own devices securely. Set it "
                    "up under Health & Settings -> Use It Away From Home. You don't need it at home."
                ),
            },
        ],
    },
    {
        "id": "storage_ntfs_and_media",
        "title": "Games, screenshots and files",
        "summary": "Moving games, getting screenshots, and memory cards.",
        "items": [
            {
                "question": "Is it safe to move a Steam game?",
                "answer": (
                    "Yes. Steam has to be closed first. The game is copied, the copy is checked, and "
                    "only then is the original removed. Xbox games stay where they are, because they "
                    "need an NTFS drive."
                ),
            },
            {
                "question": "How do I find games I no longer play?",
                "answer": (
                    "Open Storage & Captures. Choose the Last Played column title, or show only games you "
                    "have not played for months. Tick games to see how much space they take up. Then "
                    "uninstall them in Steam or in Windows Settings."
                ),
            },
            {
                "question": "What is Cold Archive?",
                "answer": (
                    "It stores a Steam game on your other drive and hides it from Steam, which frees "
                    "space on the main drive. Choose Restore to C: when you want to play it again. "
                    "That's quicker than downloading it."
                ),
            },
            {
                "question": "How does converting a memory card work?",
                "answer": (
                    "Everything on the card is backed up and checked. Then the card is erased and "
                    "reformatted as NTFS, and your files are copied back and checked again. You need "
                    "the charger connected and enough free space for the backup. If it's "
                    "interrupted, choose Finish Restoring Card. Your main drive can't be erased this "
                    "way."
                ),
            },
            {
                "question": "How do I get my screenshots?",
                "answer": (
                    "Open Storage & Captures. Click a screenshot to zoom and pan. Download one, tick "
                    "several, or choose Download All. Ones you already have are skipped. "
                    "They go to Pictures -> Ally Companion Captures on this computer."
                ),
            },
            {
                "question": "Can I see what a game is about?",
                "answer": (
                    "Yes. Choose a game's name on Storage & Captures or Emulation. The first time, it "
                    "asks before going online. Then it shows a picture, a short description and "
                    "the release date from Steam's store or Wikipedia. Only that game's name or "
                    "Steam number is sent. Turn it off in Health & Settings -> Game Info."
                ),
            },
            {
                "question": "Which folders can Send or Get Files use?",
                "answer": (
                    "Only the Ally Companion inbox, Downloads, Screenshots, your emulation games, "
                    "and your save backups, which are download only. Files can be up to 4 GB. The "
                    "Emulation tab takes larger games."
                ),
            },
        ],
    },
    {
        "id": "qol_battery_startup_travel_rescue",
        "title": "Battery, travel and frozen games",
        "summary": "Everyday help for a handheld.",
        "items": [
            {
                "question": "What should I do before a trip?",
                "answer": (
                    "Open Overview -> Travel & Flight Check. It looks at the battery, sleep "
                    "settings, free space, Steam offline login, your latest save backup, and "
                    "anything running in the background. You can back up saves and hibernate the "
                    "handheld from the same window."
                ),
            },
            {
                "question": "A game is frozen. What now?",
                "answer": (
                    "Open Overview -> Unstick Frozen Game. Choose the game and try Close Gracefully. "
                    "If that doesn't work, choose Force Close, which loses anything you haven't "
                    "saved. Windows itself can't be closed from here."
                ),
            },
            {
                "question": "Why does my handheld get hot or lose charge in its bag?",
                "answer": (
                    "Windows can wake it to do background work. Open Health & Settings and choose "
                    "Stop It Waking in a Bag. Setting the power button to hibernate helps too. Both "
                    "can be undone."
                ),
            },
            {
                "question": "What do the Startup Apps switches do?",
                "answer": (
                    "They stop an app from opening when Windows starts. Nothing is uninstalled, and "
                    "the app still opens when you need it. Restore Original Startup Apps puts "
                    "everything back."
                ),
            },
        ],
    },
    {
        "id": "saves_and_mods",
        "title": "Saves and mods",
        "summary": "Backing up, going back, and modding games.",
        "items": [
            {
                "question": "Which of my saves are already online?",
                "answer": (
                    "Open Saves and choose Find My Saves. Each game shows one of these labels:\n"
                    "Steam Cloud or Xbox cloud: there is a copy online.\n"
                    "Partly in the cloud: some files have no copy online.\n"
                    "Steam Cloud is behind: the save changed after Steam last uploaded it.\n"
                    "No cloud copy found: the only copy may be on the handheld. Back these up first."
                ),
            },
            {
                "question": "Where are my save backups kept?",
                "answer": (
                    "On the handheld. Open Saves and choose Copy to This Computer to keep them here too. "
                    "Then you still have your saves if the handheld is lost or reset. Tick Copy every new "
                    "backup to this computer by itself, and you never have to think of it again."
                ),
            },
            {
                "question": "Can it back up my saves by itself?",
                "answer": (
                    "Yes. Open Saves and choose the games under Automatic Backups. It runs while Ally "
                    "Companion is open on a computer or the handheld, and waits while you play. Your "
                    "saves are only read. Old automatic backups are removed only if you allow it, and "
                    "the newest good one of each game always stays."
                ),
            },
            {
                "question": "Can it show how long I play my games?",
                "answer": (
                    "Yes. Open Playtime and choose Turn On Playtime. From then on the handheld counts, also while Ally "
                    "Companion is closed, and the page shows charts of your games, days and times. Time asleep does not "
                    "count. The list stays on your own devices, and you can delete it at any time."
                ),
            },
            {
                "question": "What does Sync Now do?",
                "answer": (
                    "It makes the app's settings the same on this computer and the handheld. It doesn't copy "
                    "save backups. For those, open Saves and choose Copy to This Computer."
                ),
            },
            {
                "question": "What happens when I restore a save backup?",
                "answer": (
                    "Ally Companion checks that no game is running and that the backup isn't "
                    "damaged. It saves a copy of your current saves first, so you can go back if you "
                    "change your mind."
                ),
            },
            {
                "question": "How do I add a mod?",
                "answer": (
                    "Open Mods and choose the game. Its Setup Guide lists the steps, because many games "
                    "need a free helper program first. Then use Find Mods, or drop in a .zip or .7z "
                    "file. You see what will change before anything is copied. To undo a change, open "
                    "Profiles & Undo."
                ),
            },
            {
                "question": "Why is a game locked in Mods?",
                "answer": "It's an online game or uses anti-cheat. Mods there can get your account banned.",
            },
            {
                "question": "Do I need a Nexus Mods account?",
                "answer": (
                    "No. Mods you've downloaded yourself work without one. If you do use Nexus Mods, "
                    "you can connect it so its download buttons open here."
                ),
            },
        ],
    },
    {
        "id": "streaming_emulation_controller",
        "title": "Streaming, retro games and controllers",
        "summary": "Playing from other devices, and emulators.",
        "items": [
            {
                "question": "How do I play games from my Xbox, PlayStation or PC?",
                "answer": (
                    "For Xbox, turn on remote features on the console, then use the Xbox app. For "
                    "PlayStation, install chiaki-ng, which works with the handheld's own controls. "
                    "Sony's own app needs a PlayStation controller connected. For a PC, install "
                    "Sunshine on the PC and Moonlight on the handheld. Set the handheld's Control "
                    "Mode to Gamepad."
                ),
            },
            {
                "question": "How do I set up emulators and add my own retro games?",
                "answer": (
                    "Open Emulation -> Setup Guide for EmuDeck, step by step. Once it's installed, "
                    "the tab lists your games by console. Choose Add Games, or drag files onto the "
                    "page, to copy them to the handheld. Files already there are never replaced. "
                    "System Files shows which consoles still need a BIOS from your own console."
                ),
            },
            {
                "question": "Does backing up controller layouts change my controller?",
                "answer": (
                    "No. It only copies your saved button layouts. Controller drivers aren't "
                    "touched, and the controller test only reads the buttons."
                ),
            },
        ],
    },
    {
        "id": "driver_safety_and_undo",
        "title": "Safety and undoing changes",
        "summary": "What the app never touches, and how to put things back.",
        "items": [
            {
                "question": "Can Ally Companion break my handheld?",
                "answer": (
                    "It never changes drivers, BIOS, fan or power limits, Windows security, or your "
                    "handheld's control app. It shows some of that information but can't alter it."
                ),
            },
            {
                "question": "How do I undo what I changed?",
                "answer": (
                    "For power settings, open Health & Settings and choose Restore Saved Power "
                    "Settings. For startup apps, choose Restore Original Startup Apps. For mods, "
                    "open Mods -> Profiles & Undo."
                ),
            },
            {
                "question": "How do I remove remote access from the handheld?",
                "answer": (
                    "Open Health & Settings -> Technical details and removing "
                    "remote access. It shows what to do on the "
                    "handheld. After that, none of your computers can connect "
                    "to the handheld until you pair it again. To remove only one, "
                    "use Health & Settings -> Your Computers."
                ),
            },
            {
                "question": "Can I use more than one computer?",
                "answer": (
                    "Yes. Install the app on the other computer too and pair the handheld "
                    "there in the same way. Both stay connected, and both have the same "
                    "settings for games and folders. While one of them does something big, such "
                    "as moving a game or restoring saves, the other asks you to try again later. "
                    "Health & Settings -> Your Computers shows them all."
                ),
            },
        ],
    },
]


def get_help_reference() -> list[dict[str, Any]]:
    """Return a deep copy of the packaged single-source help and safety reference sections."""
    return [
        {
            "id": sec["id"],
            "title": sec["title"],
            "summary": sec["summary"],
            "items": [dict(item) for item in sec["items"]],
        }
        for sec in HELP_SECTIONS
    ]


def build_public_readme_markdown() -> str:
    """Return the public README.md. The file in the repository must be the same text."""
    return _README


_README = """# Ally Companion App

Look after your Windows gaming handheld from your computer: back up game saves, install mods, make room for games, and get your screenshots. It works over your home Wi-Fi, or on the handheld by itself.

It's free and open source. You need no account, and your files stay on your own devices.

![The Overview page of Ally Companion with sample data: battery, storage and what to do next](.github/images/overview.png)

## Get it

**[Getting Started](docs/GETTING_STARTED.md) takes you through it step by step.** You install the same app on your computer and on your handheld, and the two find each other. Allow about 20 minutes. Or use the [interactive guide](https://ally-companion.readthedocs.io), where you tick off each step.

| Where you want to use it | Download |
| :--- | :--- |
| Windows PC, and the handheld itself | [Ally-Companion-Setup.exe](https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-Setup.exe) |
| Mac | [Ally-Companion-macOS.app.zip](https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-macOS.app.zip), and [Python](https://www.python.org/downloads/). A Mac is slightly harder to set up: [every step for the Mac](docs/SETUP_ON_A_MAC.md) |

Windows and macOS will warn you the first time, because the app has no paid certificate yet. [What the warnings mean, and what to choose](docs/GETTING_STARTED.md#why-windows-and-macos-warn-you).

After that, the app tells you when there is a new version, and installs it when you say yes. All versions, and what changed in them, are under [Releases](https://github.com/tylerbarna/ally-companion-app/releases/latest).

You can look around before you connect anything: choose **Just look around** in the **Setup Wizard**.

## What you can do

- **Saves:** see which games Steam or Xbox already keep online and which they don't. Back up the ones you choose, by hand or automatically, and restore them later.
- **Playtime:** if you turn it on, see how long you play each game, and on which days and times.
- **Mods:** search for mods and add them, with an undo. The app knows the mod tools for Stardew Valley, Balatro, Cyberpunk 2077, Baldur's Gate 3, Celeste, Hollow Knight and many games that use BepInEx. Games with online anti-cheat are locked, because mods could get your account banned.
- **Storage:** move Steam games between drives, or pack away the ones you aren't playing. Change a memory card to the format Xbox games need: the app copies your files off, erases the card and puts them back.
- **Screenshots and clips:** look through them and download them to your computer.
- **Retro games:** copy games to the right console folder, and see which system files are missing.
- **Streaming:** open Moonlight, the Xbox app or chiaki-ng to play from your gaming PC or console.
- **Travel and battery:** check the handheld before a trip, stop it from waking up in your bag, and see how the battery is holding up.
- **Frozen games:** close a game that has stopped responding.
- **Several computers:** manage the same handheld from your laptop and your desktop, and remove one of them when you no longer use it.

![The Saves page with sample data: each game shows whether its saves are also online](.github/images/saves.png)

[Using Ally Companion](docs/USING_ALLY_COMPANION.md) goes through every page of the app.

## What it works with

Handhelds with Windows 11:

- ASUS ROG Ally and ROG Ally X
- ASUS ROG Xbox Ally and ROG Xbox Ally X
- Lenovo Legion Go and Legion Go S
- MSI Claw
- Steam Deck, if it runs Windows

| Where you use it | What works |
| :--- | :--- |
| Windows PC or Mac | Everything |
| The handheld by itself | Everything except the parts that need a second device |
| iPhone or Android phone | The everyday parts, such as saves, mods, moving games and screenshots. The phone app isn't in an app store, so someone has to [build it](mobile/README.md) first. |

## What it changes, and what it never touches

- **You see it first.** Before the app moves, replaces or erases files, it shows what will happen and waits for your yes. Your current saves are copied before older ones are restored.
- **It never changes these:** drivers, BIOS, video memory, power limits, fans, Windows Update, Windows Defender, or the handheld maker's own software, such as Armoury Crate.
- **Power settings and startup apps:** they change only when you choose it. The app remembers what they were, so you can put them back.
- **Pairing turns on remote access.** The handheld then accepts connections from your computer through SSH, which is part of Windows. It works only on networks that Windows calls private, and only with the key that pairing made. Anyone who gets that key can control the handheld, so pair only a computer you trust. [How to turn it off again](docs/TROUBLESHOOTING.md#remove-remote-access-from-the-handheld).

[Safety & Security](docs/SAFETY_AND_SECURITY.md) has the technical details. There is no account and no tracking: the [privacy policy](docs/PRIVACY.md) lists everything the app contacts.

## Only for games you have legally

The app contains no games and no system files, and it doesn't help you find any. Use only games, system files and mods that you obtained legally and are allowed to use this way. The rules differ between countries, and you are responsible for following them and the terms of your games and services. The app comes without a warranty, as the [license](LICENSE) says. It isn't made or approved by the companies whose handhelds, games and services it works with.

## More help

- [Troubleshooting, and how to undo anything](docs/TROUBLESHOOTING.md)
- [Mods](docs/MOD_MANAGER.md)
- [Play games from your PC](docs/PC_STREAMING.md), [from an Xbox or the cloud](docs/XBOX_REMOTE_PLAY.md), or [from a PlayStation](docs/PLAYSTATION_REMOTE_PLAY.md)
- [Report a problem or suggest something](https://github.com/tylerbarna/ally-companion-app/issues/new/choose), or [report a security problem privately](SECURITY.md)
- [What is new](CHANGELOG.md)

## Code signing policy

The downloads are not signed yet. The [code signing policy](docs/CODE_SIGNING.md) says who may change and approve releases, how they are built, and how you can check a download today.

## For developers

The app needs Python 3.10 or newer. Start it from this folder, or add `--demo` to try it with sample data and no handheld:

```bash
python3 -m pip install cryptography py7zr segno
PYTHONPATH=src python3 -m ally_companion web
PYTHONPATH=src python3 -m ally_companion web --demo
```

Run the tests:

```bash
python3 packaging/run_tests.py
```

The license is [MIT](LICENSE). Other projects used here are listed in [Third-Party Notices](THIRD_PARTY_NOTICES.md).
"""
