# Mod Manager Guide

The **Mods** page lists the PC games on your handheld. You can find mods, add them, switch them on and off, and undo changes. Nothing is copied before you have seen what will change.

The first time, the page may show **Turn On Mods**. Choose it once. If you never use mods, choose **Hide this tab**.

## What you need

- **No account and no key.** Mods come as `.zip` or `.7z` files, and most sites let you download them for free.
- **A mod loader, for most games.** This is a small program that makes the game read mods, such as SMAPI for Stardew Valley. If it's missing, the page says so.
- **A backup of your saves.** On the **Saves** page, choose **Find My Saves**, tick the game and back it up. To have this done before every change, tick **Back up a game's saves before its mods change** under **Automatic Backups** there.

## The Mods page

- **Installed:** your mods, each with a switch. Changes take effect the next time you start the game.
- **Find Mods:** searches Nexus Mods and Thunderstore for the chosen game. **Install** adds a mod with everything it needs. Where there's no such button, open the mod's page, download the file, then choose **Add Mod**.
- **Add Mod:** picks a file you downloaded. You can also drag it onto the page. Don't unzip it first. Some mods ask a few questions before they are added.
- **Profiles & Undo:** a profile remembers which mods are on, so you can switch between setups. **Undo** puts back the files a change replaced or removed.
- **Setup Guide:** the steps for the chosen game.

The app knows how mods work for more than 1,000 games. For about 800 others, it knows that they have a Steam Workshop. The list on the left has up to three groups:

- **Known mod tools:** the app puts the files in the right place by itself. These are Stardew Valley, Cyberpunk 2077, Baldur's Gate 3, Balatro, Celeste, Hollow Knight and about 300 games whose mods use BepInEx.
- **With a mod guide:** the app suggests the right folder, says which loader the game needs, and lists the other steps. Examples are Skyrim, Fallout 4, The Witcher 3, RimWorld and Bannerlord.
- **Other games:** you choose the folder, as a later part of this page shows. You can also make a guide for the game.

## Games under "With a mod guide"

Choose the game. As long as it has no mods, its steps are on the **Installed** page. Later you find them under **Setup Guide**.

- **Add Mod** puts the usual folder first. You still see each file before anything is copied.
- A loader, such as SKSE64 or MelonLoader, is a small program that many mods need. Download it from the page the app links to. Where the guide says so, add it with **Add Mod** like a mod.
- Some games read their mods from Documents or AppData, such as The Sims 4 and Stellaris. The app only adds mods inside the game's folder, so it names the right place and you copy the files there yourself.
- Some games need a mod tool of their own, such as Fluffy Mod Manager for Resident Evil 4. The app says which one and links to it.
- Some games have a Steam Workshop. There, Steam adds the mods, not this app.

**Guides come from the community and from public pages.** Not every one was tried. Your game's version, its store or your folders may need something different, so you may have to adjust a guide. If the mod's own page says something else, follow that.

## Make or change a guide

If a game has no guide, or its guide is wrong for you, you can fill in your own. It counts at once, only on this computer.

1. Choose the game on the **Mods** page and open **Setup Guide**.
2. Choose **Make a Guide** or **Change This Guide**.
3. Say how most mods are added, and into which folder. The mod's own page says that. Under **More details** you can add a loader, other steps and a warning. Leave out what you don't know.
4. Choose **Save**. **Add Mod** now suggests your folder first.

To go back to the app's guide, open yours again and choose **Remove My Guide**. Your mods stay as they are.

### Share your guide

You need a free account on GitHub. Your GitHub name and the guide will be public.

1. In your guide, fill in **Where does this come from?** with a link to a page that says the same.
2. Choose **Save and Share...** The app checks the guide and says what has to change, if anything.
3. Look at the text. It is all that will be public. Then choose **Open GitHub**.
4. Sign in there, and follow the steps that the app shows. GitHub calls this a pull request.
5. If you corrected a guide, the app also shows what you changed. Choose **Copy What Changed** and paste it where GitHub asks what the pull request is for.

GitHub runs the same checks again, and then someone looks at the guide. An accepted guide comes with the next version of the app.

### Get new guides sooner

Under **Setup Guide**, choose **Get New Guides**. To do this by itself, turn on **Get new and corrected guides once a day**. It is off at first. The app asks GitHub for the accepted guides, checks each one again, and sends nothing about you or your games. Your own guides always count first.

## Games under "Other games"

1. Open the mod's own page and look for the folder its files belong in, often under "Installation".
2. Back up your saves, then download the mod. Don't unzip it.
3. On the **Mods** page, choose the game, then **Add Mod**.
4. The app asks where the files go. It suggests folders that fit the mod or the game, and says why. If none of them matches the mod's page, choose **Another folder** and type its name.
5. Look at the preview. It shows where each file goes and which files of the game it replaces. If a path looks doubled, such as `Mods/Mods`, tick or untick **Keep them together in a folder**.
6. Choose **Add Mod** and start the game.

Turning the mod off or removing it brings back the files it replaced. If the game got an update in the meantime, the newer file stays.

- Nothing changed in the game? The folder was probably wrong. Remove the mod and add it again with another folder.
- The game doesn't start? Turn the mod off. If the game still doesn't start, let Steam repair it: in the game's Properties, open Installed Files and choose Verify integrity of game files.
- Two mods with the same file can't be on at the same time. The app tells you which one to turn off.
- Adding a newer version of a mod takes the place of the one you have.
- Mods with program files (`.dll` or `.exe`) can do anything on the handheld. Add them only from places you trust.
- From the phone, files still go into the game's Mods folder. Use the computer to choose another one.

## Mods from Nexus Mods

You don't have to set anything up: choose **Manual Download** on the site, then **Add Mod** in the app.

To skip that step, open **Find Mods**, then **Nexus Mods**:

1. Choose **Turn On** next to **Mod Manager Download links**.
2. Save your free personal key. The page links to where you find it. The key stays on this computer and is left out when you export your settings.

After that, choose **Mod Manager Download** on the site. The mod appears under **Sent from Nexus Mods** at the top of the **Mods** page, where you choose **Install**. A free account is enough.

## What the app protects

- **Online games with anti-cheat are locked,** because mods can get your account banned. Examples are Fortnite, Valorant, Apex Legends, Call of Duty and Destiny 2.
- **Mod files are checked first.** A file that tries to write outside the game's mod folder, or that unpacks to more than 2 GB, is refused.
- **Files are backed up** before a mod replaces them.
- **Hide a game:** open the **⋯** menu and choose **Hide This Game**. To get it back, open **Locked or hidden** below the list and choose **Restore**.

## Example 1: Stardew Valley (easy)

1. On the **Saves** page, choose **Find My Saves**, tick the game and back it up.
2. On the **Mods** page, choose Stardew Valley, then **Find Mods** and **Search**. Choose **Install** next to **SMAPI**. It loads the mods.
3. The **Installed** page now shows a line that ends in `%command%`, with a **Copy** button. On the handheld, right-click the game in Steam, choose **Properties** and paste the line into **Launch Options**. Without it, Steam starts the game without mods.
4. Download a mod's `.zip` file, such as [UI Info Suite 2](https://github.com/Annosz/UIInfoSuite2/releases). Don't unzip it. On the **Mods** page, choose the game, then **Add Mod**.
5. Start the game. A window with text opens first and lists your mods. To undo something, switch the mod off or open **Profiles & Undo**.

## Example 2: Balatro (easy)

1. Back up your saves, as above.
2. On the **Mods** page, choose Balatro, then **Find Mods** and **Search**. Choose **Install** next to **Steamodded**. It brings Lovely Injector with it, which loads the mods.
3. Start the game. The title screen now has a **Mods** button.
4. Choose **Install** next to any other mod you like.

## Example 3: a bigger Stardew Valley mod (medium)

Stardew Valley Expanded adds new people, places and events. It needs two helper mods.

1. Follow example 1 up to SMAPI and the line for Steam. Back up your saves again.
2. Download [Content Patcher](https://www.nexusmods.com/stardewvalley/mods/1915?tab=files), [Farm Type Manager](https://www.nexusmods.com/stardewvalley/mods/3231?tab=files) and [Stardew Valley Expanded](https://www.nexusmods.com/stardewvalley/mods/3753?tab=files). Nexus Mods needs a free account. Choose **Manual Download**, and don't unzip the files.
3. Choose **Add Mod** for each one.
4. Start the game. If a helper mod is missing, the window with text says so in red.
5. Keep the mod for as long as you play that farm. A farm that used it may not work properly without it.

Other big mods work the same way. The **Requirements** on a mod's page list the helpers it needs.

## Example 4: Cyberpunk 2077 (advanced)

1. Back up your saves, as above.
2. A game update breaks most mods until they are updated too. On the **Mods** page, open the **⋯** menu and choose **Steam Update Settings**, then **Update Only When Launched**. Steam then no longer updates it in the background.
3. Many mods need some of these tools. A mod's page lists which ones. Download the newest main file of each and choose **Add Mod**. It goes into the right folder by itself.
   - [RED4ext](https://www.nexusmods.com/cyberpunk2077/mods/2380?tab=files) and [redscript](https://www.nexusmods.com/cyberpunk2077/mods/1511?tab=files): get these two first, because the others need them.
   - [Cyber Engine Tweaks](https://www.nexusmods.com/cyberpunk2077/mods/107?tab=files): runs small scripts and adds a mod menu. It asks you to choose a key for the menu, so have a keyboard ready.
   - [ArchiveXL](https://www.nexusmods.com/cyberpunk2077/mods/4198?tab=files) and [TweakXL](https://www.nexusmods.com/cyberpunk2077/mods/4197?tab=files): for new clothes, items and cars.
   - [Codeware](https://www.nexusmods.com/cyberpunk2077/mods/7780?tab=files): a helper for other mods.
4. Start the game once and check that it reaches the menu.
5. Add mods a few at a time with **Add Mod**, and start the game after each few.
6. After a game update, update the tools first, then the mods. If an error about scripts appears when the game starts, turn off the mods you added last.

## If you also use Vortex or another mod manager

You can keep it. Use only one mod manager for each game, so that they don't undo each other's changes. The Mods page tells you when Vortex has put mods into the chosen game.

- **Vortex** puts its mods into the game's folder, so you may see them here too. Change those in Vortex. If you switch one off here, Vortex still has its own copy, but it will report a change made outside Vortex and may put the mod back.
- **Moving a game from Vortex to Ally Companion:** choose **Purge Mods** for that game in Vortex. This takes its mods out of the game's folder. Then add them here with **Add Mod**.
- **Mod Organizer 2, r2modman and the Thunderstore app** keep mods outside the game's folder. Ally Companion doesn't show those mods, and they only work when you start the game from that program.
- **The Mod Manager Download button on Nexus Mods** can open only one app. **Turn On** here takes it over from Vortex, and **Turn Off** gives it back.

## When a game needs a different start button

If the game runs but no mod shows up, it was probably started the wrong way.

- **Stardew Valley:** on Steam, paste the line from example 1, and then use Play as usual. With the GOG or Xbox version there is no such line. [SMAPI's own guide](https://stardewvalleywiki.com/Modding:Installing_SMAPI_on_Windows) shows the steps for both. The Xbox app undoes them with each game update, so repeat them then.
- **Cyberpunk 2077:** most mods work with the normal Play button. Mods made for **REDmod**, mainly new sounds, also need the free REDmod add-on from your store. In the game's own launcher, open the settings next to Play and switch on **Enable mods**.
- **Skyrim and Fallout 4:** many mods need a script extender, SKSE or F4SE. Start the game with that program (`skse64_loader.exe` or `f4se_loader.exe`), or from your mod manager, not with Play in Steam.

To start such a program with the controller, open Steam on the handheld, choose **Games**, then **Add a Non-Steam Game to My Library**, and pick it.
