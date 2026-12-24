# Ally Companion App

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
