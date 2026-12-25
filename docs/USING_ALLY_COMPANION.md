# Using Ally Companion

For setup, see [Getting Started](GETTING_STARTED.md). If something goes wrong, see [Troubleshooting](TROUBLESHOOTING.md).

## Every day

1. Wake the handheld. While it's asleep, the app shows what it last saw.
2. Open Ally Companion on your computer: from the Start menu on Windows, or from Applications on a Mac.
3. Check that the top of the page says **Connected**.

At the top you can also switch between handhelds, choose **Sync Now**, pair a phone, or turn on **Gamepad Nav** to move around with a controller. **Sync Now** makes the app's settings the same on this computer and the handheld.

## Tabs

**Saves**, **Mods**, **Emulation** and **Streaming** are optional. If the programs they need are already on the handheld, they open straight away. If not, they show what's missing and offer to install it. Hide or show them, and **Playtime**, under **Health & Settings -> Tabs & Features**.

You can change how the app looks under **Health & Settings**, with **Change the Look**: pick a theme, make your own, and choose the text size, the spacing, the page to start with and the order of the pages. If a color you pick is hard to read, the app changes it a little. The look belongs to one computer. **Export Settings** takes it along to another one. The phone app has the same themes in its own settings.

### Overview

- **What to Do Next** names the few things worth doing now, such as games without an up-to-date backup or a drive that is almost full.
- Battery, storage, and basic facts about your handheld.
- **Travel & Flight Check** looks at the battery, sleep settings, free space, Steam offline login, latest save backup, and background activity.
- **Unstick Frozen Game** closes a game that has stopped responding. Windows itself can't be closed from here.

### Storage & Captures

- **Installed Games:** move Steam games between drives. **Cold Archive** stores a game on the other drive and hides it from Steam until you restore it. Xbox games stay on an NTFS drive.
  - The list shows when you last played each game, for how long, and whether its saves are online or backed up. Choose a column title to sort. Choose it again to turn the order around.
  - Tick games to see how much space uninstalling them frees. **Back Up Their Saves** backs up those that are not known to be saved anywhere else. You uninstall a game in its own store.
  - Dates and times come from Steam's own notes. What is not known is called **Unknown**, and is never counted as "not played".
- **Game info:** choose a game's name for a picture, a short description and the release date from Steam's store or Wikipedia. It's off until you turn it on, and sends only that game's name or Steam number. Retro games on the Emulation page have it too.
- **Screenshots & Gameplay Clips:** open a screenshot to zoom and pan. Download one, a selection, or everything new.
- **Send or Get Files:** copy files up to 4 GB to or from a few chosen folders.
- **Free Up Space:** remove leftover graphics files from uninstalled Steam games.
- **Convert a Memory Card to NTFS:** backs up the card, checks the backup, erases and reformats the card, then restores and checks every file. Your main drive can't be chosen.

### Saves

Back up your PC game and emulator saves, and restore an earlier backup. The list shows which games Steam or Xbox keep online, when each game was last backed up, and whether its saves changed since. Your current saves are copied first, so you can go back. **Cloud Save Check** tells you whether Steam and Xbox have finished uploading.

Backups are kept on the handheld. **Copy to This Computer** keeps them on your computer too, and **Copy every new backup to this computer by itself** does it after each backup. If the handheld was lost or reset, **Copy Back to the Handheld** brings them back. When a newer version replaces a copy on your computer, the earlier one is kept there for 30 days, in the folder `Ludusavi.previous` of Ally Companion's own folder. **Delete** removes an old backup you don't need any more. The app says first if it is the only one of a game. The current backup of your games can't be deleted.

Tick **Look for changed saves each time the app opens** if the app should tell you by itself which games need a new backup. It only looks. Whether to back up stays your choice.

**Automatic Backups** makes backups by itself. Choose the games and how often: each time the app opens, every 3 or 12 hours, once a day, or once a week.

- It runs while Ally Companion is open on a computer or on the handheld, and waits while a game is running. Only saves that changed are backed up. Each backup is a separate one with its date, so you can go back to an earlier day.
- The settings are kept on the handheld, so you can change them from any computer that manages it.
- Set the most space the automatic backups may use. The app tells you when they use more. If you choose **Remove the oldest automatic backups**, it first shows which ones would go. The newest good backup of each game always stays, and so do backups you made yourself or chose to **Keep Forever**.
- It can also back up a game's saves before its mods change. When you restore such a backup, the app says if your mods are different now.
- Saves that a game keeps in the Windows registry can't be backed up this way. Use **Back Up** for those. Emulator folders that are links to another place are not included either. The app names them.
- If a file is in use, the app tries once more an hour later, and then at the next regular time.

### Playtime

See how long you play each game, on which days and at which times. It is off until you choose **Turn On Playtime**.

- A small helper on the handheld looks every 30 seconds which of your installed games is running, also while Ally Companion is closed. While you play, it looks once a minute, and it only works when no other program needs the processor. It starts when you sign in to Windows. Time asleep or in hibernation does not count, and neither does a game that was open for less than a minute.
- Choose the time at the top: today, 7 or 30 days, this month, this year, all of it, or the days you pick. You can also look at one game or one store. Choose a bar or point at it for its numbers, or open **Show as table**.
- The play time is kept on the handheld. Each computer that manages it keeps a copy, so you can look at the charts while the handheld is asleep. You can turn Playtime on or off from any of them.
- If two games run at the same time, that time counts for each of them, but only once in the total.
- A new game counts once you have opened Ally Companion after installing it. Retro games in emulators are not counted.
- **Import From Playnite** adds sessions that Playnite's GameActivity add-on noted, from its CSV export or its JSON files. You see what is new before anything is added. **Undo** takes one import out again. Imports are kept on the computer you made them on.
- **Turn Off** removes the helper. The play time stays unless you delete it too.

### Mods

Choose a game, then add `.zip` or `.7z` files by dragging them in or choosing **Add Mod**. Turn mods on and off, save sets of them as profiles, and undo changes. Games with anti-cheat are locked. For more than 1,000 games the app knows how mods work, and shows the steps. For games under **Other games** you choose the folder that a mod's files go into. The app suggests likely ones and shows what would change, and brings back the files a mod replaced when you turn it off. See [Mod Manager](MOD_MANAGER.md).

### Emulation

See your retro games by console, with search. Choose **Add Games** or drag files onto the page to copy them to the right console folder. Files already on the handheld are never replaced. **System Files** shows which BIOS files are missing, and **Setup Guide** walks you through installing EmuDeck. The **⋯** menu opens ES-DE or EmuDeck on the handheld, backs up emulator saves, checks for problems, and changes the emulation folder.

### Streaming

Open the Xbox app, Moonlight or chiaki-ng on the handheld, and check that it can reach your gaming PC. You can also back up controller layouts and test a controller. See [PC Streaming](PC_STREAMING.md).

### Health & Settings

- **Battery & Sleep:** how well the battery is holding up, what last woke the handheld, and **Stop It Waking in a Bag**.
- **Startup Apps:** choose which apps open with Windows. **Restore Original Startup Apps** puts everything back.
- **Power Settings:** optional changes. **Restore Saved Power Settings** undoes them.
- **Your Handhelds**, **Use It Away From Home**, and **Settings Backup & Nexus Mods**.

## What works where

- **Windows PC or Mac:** everything.
- **The handheld by itself:** everything except the parts that need a second device.
- **Phone:** battery and storage, moving games, save backups, adding mods, screenshots, travel check, closing a frozen game, and hibernating.

## Get a new version

1. Choose **Update Ready** at the top of the page. It shows up when there is a newer version. Or open **Health & Settings**, find **Get Updates** and choose **Check for a New Version**.
2. Read what is new and choose **Update Now**. The app waits for running tasks, closes, updates itself and opens again. Until it closes, you can choose **Stop**.
3. Connect to the handheld. If **Overview** says a newer version is ready there, choose **Update on Handheld**. If you use the app on the handheld by itself, it can also update there, the same way.

Your settings, paired devices and save backups stay. If the connection is lost, or the new version does not start, you keep the version you had.

Once a day the app looks whether there is a newer version. You can turn that off under **Get Updates**.

**If it says this copy cannot update itself,** choose **Open the Download Page**, close the app, and install the new version over the old one, the same way as the first time.

## Go back to an earlier version

1. Open **Health & Settings**, find **Get Updates** and choose **Earlier Versions**.
2. Choose a version and then **Go Back**. The app copies your settings first, closes, installs that version and opens again.
3. If the handheld has a newer version than your computer, **Overview** offers to put your computer's version there.

Your settings, paired devices and backups stay. What newer versions stored stays too: features the earlier version does not have pause until you update again. Only Playtime goes on counting on the handheld, so turn it off first if you don't want that. You can go back as far as 1.1.4, because older versions could lose newer settings.

## When you're done

Close the window. Nothing keeps running in the background unless you turned on phone pairing. If you turned on Playtime, its small helper goes on counting on the handheld.
