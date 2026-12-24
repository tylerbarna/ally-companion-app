"""How mods are added to well-known games by hand, read up one game at a time in December 2026.

Only facts, in our own words. ``sources`` are the pages they come from. Nobody has tried them with the games themselves.
``game_rules`` fills in what an entry leaves out.
"""

from __future__ import annotations

from typing import Any

POPULAR_GAMES: tuple[dict[str, Any], ...] = (
    {
        "steam": ["251570"], "name": "7 Days to Die",
        "places": [
            {"folder": "Mods", "endings": [], "tops": ["Config"], "own_folder": True, "what": "one folder for each mod, with ModInfo.xml directly inside"},
        ],
        "online": "Without Easy Anti-Cheat you can only join servers that do not ask for it.",
        "steps": [
            "For mods with a .dll file, start the game without Easy Anti-Cheat.",
        ],
        "sources": [
            "https://help.freakhosting.com/games/7-days-to-die/how-to-install-mods-on-7-days-to-die",
            "https://github.com/Nexus-Mods/vortex-games",
        ],
    },
    {
        "steam": ["813780"], "name": "Age of Empires II: Definitive Edition",
        "outside": "Your user folder, Games, Age of Empires 2 DE, the folder with a long number, mods, local",
        "steps": [
            "Most people subscribe to mods in the game's own Mods menu; copying by hand is a way round when that fails.",
            "Start the game again afterwards and check the mod in the list of installed mods.",
        ],
        "sources": [
            "https://forums.ageofempires.com/t/mods-dont-seem-to-work/65271",
        ],
    },
    {
        "steam": ["270880"], "name": "American Truck Simulator",
        "outside": "Documents, American Truck Simulator, mod",
        "steps": [
            "Copy the .scs file as it is.",
            "Switch the mod on for your profile in the Mod Manager, on the screen where you choose the profile.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/MechtaFork/AmericanTruckSimulatorMods",
            "https://github.com/HumanTree92/VENT_ATS_ModPack",
        ],
    },
    {
        "steam": ["107410"], "name": "Arma 3",
        "places": [
            {"folder": "", "endings": [], "tops": [], "own_folder": True, "what": "the mod's folder, whose name starts with @, with a folder addons inside"},
        ],
        "steps": [
            "Tick the mod under Mods in the Arma 3 Launcher, then press Play.",
            "Many mods also need the mod CBA_A3.",
        ],
        "workshop": True,
        "sources": [
            "https://ace3.acemod.org/wiki/user/installation-guide.html",
        ],
    },
    {
        "steam": ["1888160"], "name": "Armored Core VI: Fires of Rubicon",
        "loader": {"name": "me3", "url": "https://github.com/garyttierney/me3", "needed": "all", "files": []},
        "outside": "AppData, Local, garyttierney, me3, config, profiles (or any folder you choose for me3)",
        "steps": [
            "Install the free program me3.",
            "Put the mod's folders in a folder named mod, and its .dll files in a folder named natives, beside a me3 profile file that lists them.",
            "Start the game by opening that profile, not from Steam.",
        ],
        "copying_works": False,
        "tool": {"name": "me3", "url": "https://github.com/garyttierney/me3"},
        "sources": [
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/creating-mod-profiles.md",
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/installation.md",
        ],
    },
    {
        "steam": ["244210"], "name": "Assetto Corsa",
        "places": [
            {"folder": "", "endings": [], "tops": ["content"], "own_folder": False, "what": "mods that already hold a content folder"},
            {"folder": "content/cars", "endings": [".kn5", ".acd"], "tops": [], "own_folder": True, "what": "cars, one folder each"},
            {"folder": "content/tracks", "endings": [".kn5"], "tops": [], "own_folder": True, "what": "tracks, one folder each"},
        ],
        "steps": [
            "Some cars and tracks need Custom Shaders Patch, which the free program Content Manager installs.",
        ],
        "sources": [
            "https://simracingsetup.com/assetto-corsa/how-to-install-assetto-corsa-mods",
            "https://bloxodes.com/articles/assetto-corsa-how-to-install-mods",
        ],
    },
    {
        "steam": ["602960"], "name": "Barotrauma",
        "places": [
            {"folder": "LocalMods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with filelist.xml directly inside"},
        ],
        "steps": [
            "Switch the mod on in the game's Mods menu and apply.",
            "Leave the folder WorkshopMods alone, Steam fills it.",
        ],
        "workshop": True,
        "sources": [
            "https://xgamingserver.com/docs/barotrauma/install-mods",
            "https://steamcommunity.com/app/602960/discussions/0/6274121610022552851",
        ],
    },
    {
        "steam": ["284160"], "name": "BeamNG.drive",
        "outside": "Local AppData, BeamNG, BeamNG.drive, current, mods",
        "steps": [
            "Leave the mod zipped and put it straight in the mods folder.",
            "If the folder is somewhere else, the game's launcher opens it under Manage User Folder.",
        ],
        "sources": [
            "https://documentation.beamng.com/tutorials/mods/installing-mods",
            "https://documentation.beamng.com/support/userfolder/",
        ],
    },
    {
        "steam": ["620980"], "name": "Beat Saber",
        "places": [
            {"folder": "Plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "the mod's .dll file"},
            {"folder": "Beat Saber_Data/CustomLevels", "endings": [".dat", ".egg"], "tops": [], "own_folder": True, "what": "songs, one folder for each song"},
        ],
        "loader": {"name": "BSIPA", "url": "https://bsmg.wiki/pc-modding.html", "needed": "some", "files": ["IPA.exe"]},
        "steps": [
            "Start the game once before modding it.",
            "Songs work without the loader; mods need BSIPA unpacked into the game's folder and IPA.exe run once.",
            "Mods fit only certain versions of the game, so most people let the free BSManager put them in.",
        ],
        "tool": {"name": "BSManager", "url": "https://github.com/Zagrios/bs-manager"},
        "sources": [
            "https://bsmg.wiki/pc-modding.html",
        ],
    },
    {
        "steam": ["2358720"], "name": "Black Myth: Wukong",
        "places": [
            {"folder": "b1/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods"},
        ],
        "steps": [
            "Some mods only load with the Steam launch option -fileopenlog.",
        ],
        "sources": [
            "https://www.gamepressure.com/download/black-myth-wukong-better-dodgerage-v10-mod/z314f26",
        ],
    },
    {
        "steam": ["629730"], "name": "Blade & Sorcery",
        "places": [
            {"folder": "BladeAndSorcery_Data/StreamingAssets/Mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with manifest.json inside"},
        ],
        "steps": [
            "The mod must be made for your version of the game.",
            "The mod's folder must sit directly in Mods, not inside another folder.",
        ],
        "sources": [
            "https://github.com/ModOrganizer2/modorganizer-basic_games",
        ],
    },
    {
        "steam": ["960090"], "name": "Bloons TD 6",
        "places": [
            {"folder": "Mods", "endings": [".dll"], "tops": [], "own_folder": False, "what": "the mod's .dll file"},
        ],
        "loader": {"name": "MelonLoader", "url": "https://github.com/LavaGang/MelonLoader/releases/latest", "needed": "all", "files": ["MelonLoader"]},
        "online": "The game can recognise somebody who uses mods, so it is safer to keep mods away from its online contests.",
        "steps": [
            "Start the game once after MelonLoader is in, so that it makes the folder Mods; that start takes longer.",
            "Nearly all mods also need Btd6ModHelper.dll in Mods.",
        ],
        "sources": [
            "https://github.com/gurrenm3/BTD-Mod-Helper",
        ],
    },
    {
        "steam": ["49520"], "name": "Borderlands 2",
        "places": [
            {"folder": "sdk_mods", "endings": [".sdkmod"], "tops": [], "own_folder": False, "what": "mods that are one .sdkmod file"},
            {"folder": "sdk_mods", "endings": [], "tops": [], "own_folder": True, "what": "mods that come as a folder in a zip"},
        ],
        "loader": {"name": "Borderlands Python SDK", "url": "https://github.com/bl-sdk/willow2-mod-manager", "needed": "all", "files": ["Binaries/Win32/plugins/pyunrealsdk.dll", "sdk_mods"]},
        "steps": [
            "Unpack the SDK into the game folder; a MODS entry then shows in the main menu.",
            "Restart the game after adding a mod.",
            "An unpacked mod must not sit in a second folder of the same name.",
        ],
        "sources": [
            "https://github.com/bl-sdk/willow2-mod-manager",
        ],
    },
    {
        "steam": ["397540"], "name": "Borderlands 3",
        "places": [
            {"folder": "sdk_mods", "endings": [".sdkmod"], "tops": [], "own_folder": False, "what": "mods that are one .sdkmod file"},
            {"folder": "sdk_mods", "endings": [], "tops": [], "own_folder": True, "what": "mods that come as a folder in a zip"},
        ],
        "loader": {"name": "Borderlands Python SDK", "url": "https://github.com/bl-sdk/oak-mod-manager", "needed": "all", "files": ["sdk_mods"]},
        "steps": [
            "Unpack the SDK into the game folder; a MODS entry then shows in the main menu.",
            "Restart the game after adding a mod.",
            "An unpacked mod must not sit in a second folder of the same name.",
        ],
        "sources": [
            "https://github.com/bl-sdk/oak-mod-manager",
        ],
    },
    {
        "steam": ["333640"], "name": "Caves of Qud",
        "outside": "AppData, LocalLow, Freehold Games, CavesOfQud, Mods (a folder for each mod)",
        "steps": [
            "Start the game once first, so that its folder is there.",
            "Each mod keeps a folder of its own; what that folder is called does not matter.",
        ],
        "workshop": True,
        "sources": [
            "https://wiki.cavesofqud.com/wiki/Modding:Installing_a_mod",
        ],
    },
    {
        "steam": ["255710"], "name": "Cities: Skylines",
        "outside": "AppData, Local, Colossal Order, Cities_Skylines, Addons, Mods (a folder for each mod)",
        "steps": [
            "Switch the mod on in the Content Manager in the game's main menu.",
            "Many mods need the mod Harmony too.",
        ],
        "workshop": True,
        "sources": [
            "https://www.pcgamingwiki.com/wiki/Cities:_Skylines",
            "https://skylines-modding-docs.readthedocs.io/en/master/general/Folder-Structure.html",
        ],
    },
    {
        "steam": ["1903340"], "name": "Clair Obscur: Expedition 33",
        "places": [
            {"folder": "Sandfall/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods; keep files of the same name together"},
        ],
        "loader": {"name": "UE4SS", "url": "https://github.com/UE4SS-RE/RE-UE4SS", "needed": "some", "files": ["Sandfall/Binaries/Win64/dwmapi.dll"]},
        "sources": [
            "https://cyber.sports.ru/games/blogs/3320209.html",
            "https://docs.ue4ss.com/installation-guide.html",
        ],
    },
    {
        "steam": ["870780"], "name": "Control Ultimate Edition",
        "places": [
            {"folder": "", "endings": [], "tops": ["data", "data_pc", "data_packfiles", "plugins"], "own_folder": False, "what": "mods made of loose game files"},
            {"folder": "plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "plugin mods"},
        ],
        "loader": {"name": "Control Plugin Loader", "url": "https://www.nexusmods.com/control/mods/11", "needed": "some", "files": ["xinput1_4.dll"]},
        "steps": [
            "Mods made of loose files also need the Loose Files Loader, which goes into the game's main folder.",
        ],
        "sources": [
            "https://www.gamepressure.com/download/control-control-plugin-loader-v11-mod/zc12d50",
        ],
    },
    {
        "steam": ["1158310"], "name": "Crusader Kings III",
        "outside": "Documents, Paradox Interactive, Crusader Kings III, mod",
        "steps": [
            "Copy both parts: the mod's folder and the small .mod file beside it.",
            "If the launcher does not find the mod, open the .mod file in Notepad and correct the line that says path.",
            "Add the mod to a playset in the game's launcher.",
        ],
        "workshop": True,
        "sources": [
            "https://gamerempire.net/crusader-kings-3-how-to-install-mods/",
        ],
    },
    {
        "steam": ["374320"], "name": "Dark Souls III",
        "loader": {"name": "me3", "url": "https://github.com/garyttierney/me3", "needed": "all", "files": []},
        "outside": "AppData, Local, garyttierney, me3, config, profiles (or any folder you choose for me3)",
        "steps": [
            "Install the free program me3.",
            "Put the mod's folders in a folder named mod, and its .dll files in a folder named natives, beside a me3 profile file that lists them.",
            "Start the game by opening that profile, not from Steam.",
        ],
        "copying_works": False,
        "tool": {"name": "me3", "url": "https://github.com/garyttierney/me3"},
        "sources": [
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/creating-mod-profiles.md",
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/installation.md",
        ],
    },
    {
        "steam": ["262060"], "name": "Darkest Dungeon",
        "places": [
            {"folder": "mods", "endings": [], "tops": ["heroes", "trinkets"], "own_folder": True, "what": "one folder for each mod, with project.xml inside"},
        ],
        "steps": [
            "Switch the mod on for each save, in the list of mods on the screen where you choose the campaign.",
            "Mods without a project.xml are of the older kind that replaces the game's own files; follow their own instructions.",
        ],
        "workshop": True,
        "sources": [
            "https://steamcommunity.com/app/262060/discussions/4/2534848209918512647",
            "https://github.com/Nexus-Mods/vortex-games",
        ],
    },
    {
        "steam": ["1868140"], "name": "Dave the Diver",
        "places": [
            {"folder": "BepInEx/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "the mod's folder with its .dll file"},
        ],
        "loader": {"name": "BepInEx 6", "url": "https://builds.bepinex.dev/projects/bepinex_be", "needed": "all", "files": ["BepInEx"]},
        "steps": [
            "Take exactly the BepInEx 6 build that the mod names, usually the one called Unity IL2CPP win x64.",
            "Start the game once with BepInEx before you add mods; that start takes longer.",
        ],
        "sources": [
            "https://github.com/WhiteMinds/dave-diver-expansion",
            "https://github.com/JoaoPPolli/UpgradeAllDishes",
        ],
    },
    {
        "steam": ["1259420"], "name": "Days Gone",
        "outside": "Local AppData, BendGame, Saved, Paks",
        "steps": [
            "In the game folder, under BendGame/Content, rename the folder sfpaks, or mods do not load.",
            "Give it its old name back before the game updates.",
        ],
        "sources": [
            "https://steamcommunity.com/app/1259420/discussions/0/3041607712744913822",
        ],
    },
    {
        "steam": ["588650"], "name": "Dead Cells",
        "places": [
            {"folder": "coremod/mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with modinfo.json inside"},
        ],
        "loader": {"name": "Dead Cells Core Modding", "url": "https://github.com/dead-cells-core-modding/core", "needed": "some", "files": ["coremod"], "by_hand": True},
        "steps": [
            "This folder is only for mods made for Dead Cells Core Modding; other mods come from the Steam Workshop.",
            "Unpack the loader into a new folder named coremod in the game's folder.",
            "Start the game with the loader's DeadCellsModding.exe; the first start takes longer.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/dead-cells-core-modding/core",
        ],
    },
    {
        "steam": ["1671210"], "name": "Deltarune",
        "steps": [
            "Most mods are .xdelta patch files that change the game's own data.win; copying them does nothing.",
            "Keep a copy of data.win, then apply the patch with Delta Patcher; each chapter has a data.win of its own.",
            "The mod must be made for exactly your version of the game.",
        ],
        "copying_works": False,
        "tool": {"name": "Delta Patcher", "url": "https://github.com/marco-calautti/DeltaPatcher"},
        "sources": [
            "https://allthings.how/deltarune-local-multiplayer-mod-how-to-play-co-op-with-friends/",
            "https://github.com/marco-calautti/DeltaPatcher",
        ],
    },
    {
        "steam": ["601150"], "name": "Devil May Cry 5",
        "places": [
            {"folder": "reframework/autorun", "endings": [".lua"], "tops": [], "own_folder": False, "what": "REFramework scripts"},
            {"folder": "reframework/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "REFramework plugins"},
        ],
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Most mods (looks, models, textures) go in with the free Fluffy Mod Manager: choose the game, drop the mod's zip on its window, then click the mod to switch it on.",
            "Only script mods for REFramework are copied by hand; for those, put REFramework's dinput8.dll in the game's folder first.",
            "After a game update, use Re-read Game Archives in Fluffy Mod Manager before you add mods again.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://raw.githubusercontent.com/wiki/Havens-Night/REEngine-Modding-Documentation/Installing-Mods.md",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["435150"], "name": "Divinity: Original Sin 2 - Definitive Edition",
        "outside": "Documents, Larian Studios, Divinity Original Sin 2 Definitive Edition, Mods",
        "steps": [
            "Switch the mod on in the game's main menu, under Mods.",
            "Use mods made for the Definitive Edition: those for the first edition do not work in it.",
        ],
        "sources": [
            "https://www.gog.com/forum/divinity_original_sin_2/where_do_i_put_the_nexus_mod_customizable_movement_speed_pak_file/post2",
        ],
    },
    {
        "steam": ["322330"], "name": "Don't Starve Together",
        "places": [
            {"folder": "mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with modinfo.lua inside"},
        ],
        "steps": [
            "Switch the mod on in the game's Mods menu; mods for the server are chosen when you make a world.",
        ],
        "workshop": True,
        "sources": [
            "https://dontstarve.wiki.gg/wiki/Mods",
        ],
    },
    {
        "steam": ["379720"], "name": "Doom (2016)",
        "aliases": ["DOOM"],
        "steps": [
            "Its mods must stay zipped, and Add Mod unpacks them. Copy the zip into the folder Mods in the game's folder yourself, then run DOOMModLoader.",
        ],
        "copying_works": False,
        "tool": {"name": "DOOMModLoader", "url": "https://github.com/ZwipZwapZapony/DOOMModLoader"},
        "sources": [
            "https://github.com/ZwipZwapZapony/DOOMModLoader",
        ],
    },
    {
        "steam": ["782330"], "name": "Doom Eternal",
        "online": "Do not use mods that change how the game plays online, because that can count as cheating.",
        "steps": [
            "Its mods must stay zipped, and Add Mod unpacks them. Copy the zip into the folder Mods in the game's folder yourself, then run EternalModInjector.bat there.",
            "Mods from the Mods tab of the game's own launcher install themselves and do not need this.",
        ],
        "copying_works": False,
        "tool": {"name": "EternalModInjector", "url": ""},
        "sources": [
            "https://www.gamepressure.com/download/doom-eternal-eternalmodinjector-eternal-mod-loader/zf12f42",
            "https://steamcommunity.com/app/782330/discussions/0/3952532649329628363",
        ],
    },
    {
        "steam": ["1222690"], "name": "Dragon Age: Inquisition",
        "steps": [
            "Install mods with the free Frosty Mod Manager: add the game, import the mod, then click Apply mods.",
            "Start the game from Frosty Mod Manager each time, or the mods are not used.",
            "Older mods that end in .daimod need another tool, DAI Mod Manager.",
        ],
        "copying_works": False,
        "tool": {"name": "Frosty Mod Manager", "url": "https://github.com/CadeEvs/FrostyToolsuite"},
        "sources": [
            "https://gamertweak.com/frosty-mod-manager-mods",
            "https://github.com/CadeEvs/FrostyToolsuite",
        ],
    },
    {
        "steam": ["17450", "47810"], "name": "Dragon Age: Origins",
        "outside": "Documents, BioWare, Dragon Age, packages, core, override",
        "steps": [
            "Start the game once so that it makes its folders; make the override folder yourself if it is missing.",
            "A mod that comes as a .dazip file is not copied: open DAUpdater.exe in the game's bin_ship folder and drop the file on its window.",
        ],
        "sources": [
            "https://gog.com/forum/dragon_age_origins_ultimate_edition/could_use_a_hand_with_mods",
            "https://www.gog.com/forum/dragon_age_origins_ultimate_edition/cant_find_override_folder_on_this_version",
        ],
    },
    {
        "steam": ["2054970"], "name": "Dragon's Dogma 2",
        "places": [
            {"folder": "reframework/autorun", "endings": [".lua"], "tops": [], "own_folder": False, "what": "REFramework scripts"},
            {"folder": "reframework/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "REFramework plugins"},
        ],
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Most mods (looks, models, textures) go in with the free Fluffy Mod Manager: choose the game, drop the mod's zip on its window, then click the mod to switch it on.",
            "Only script mods for REFramework are copied by hand; for those, put REFramework's dinput8.dll in the game's folder first.",
            "After a game update, use Re-read Game Archives in Fluffy Mod Manager before you add mods again.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://raw.githubusercontent.com/wiki/Havens-Night/REEngine-Modding-Documentation/Installing-Mods.md",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["975370"], "name": "Dwarf Fortress",
        "outside": "AppData, Roaming, Bay 12 Games, Dwarf Fortress, mods (a folder for each mod)",
        "steps": [
            "Choose the mod when you create a new world; it cannot be added to a world that exists.",
        ],
        "workshop": True,
        "sources": [
            "https://dwarffortresswiki.org/index.php/Modding",
        ],
    },
    {
        "steam": ["1245620"], "name": "Elden Ring",
        "loader": {"name": "me3", "url": "https://github.com/garyttierney/me3", "needed": "all", "files": []},
        "outside": "AppData, Local, garyttierney, me3, config, profiles (or any folder you choose for me3)",
        "online": "Playing online with mods is very likely to get you banned, so play offline.",
        "steps": [
            "Install the free program me3.",
            "Put the mod's folders in a folder named mod, and its .dll files in a folder named natives, beside a me3 profile file that lists them.",
            "Start the game by opening that profile, not from Steam.",
        ],
        "copying_works": False,
        "tool": {"name": "me3", "url": "https://github.com/garyttierney/me3"},
        "sources": [
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/creating-mod-profiles.md",
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/installation.md",
        ],
    },
    {
        "steam": ["2622380"], "name": "Elden Ring Nightreign",
        "loader": {"name": "me3", "url": "https://github.com/garyttierney/me3", "needed": "all", "files": []},
        "outside": "AppData, Local, garyttierney, me3, config, profiles (or any folder you choose for me3)",
        "online": "The game uses anti-cheat and mods can get you banned online, so play offline.",
        "steps": [
            "Install the free program me3.",
            "Put the mod's folders in a folder named mod, and its .dll files in a folder named natives, beside a me3 profile file that lists them.",
            "Start the game by opening that profile, not from Steam.",
        ],
        "copying_works": False,
        "tool": {"name": "me3", "url": "https://github.com/garyttierney/me3"},
        "sources": [
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/creating-mod-profiles.md",
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/installation.md",
        ],
    },
    {
        "steam": ["227300"], "name": "Euro Truck Simulator 2",
        "outside": "Documents, Euro Truck Simulator 2, mod",
        "steps": [
            "Copy the .scs file as it is; unpack .rar and .7z downloads first.",
            "Switch the mod on for your profile in the Mod Manager, on the screen where you choose the profile.",
        ],
        "workshop": True,
        "sources": [
            "https://bloxodes.com/articles/euro-truck-simulator-2-how-to-install-mods",
            "https://steamcommunity.com/app/227300/discussions/0/1742266586322817143",
        ],
    },
    {
        "steam": ["236850"], "name": "Europa Universalis IV",
        "outside": "Documents, Paradox Interactive, Europa Universalis IV, mod",
        "steps": [
            "Copy both parts: the mod's folder and the small .mod file beside it.",
            "If the launcher does not find the mod, open the .mod file in Notepad and correct the line that says path.",
            "Add the mod to a playset in the game's launcher.",
        ],
        "workshop": True,
        "sources": [
            "https://steamcommunity.com/workshop/filedetails/discussion/684459310/1750106661723675557",
        ],
    },
    {
        "steam": ["427520"], "name": "Factorio",
        "outside": "AppData, Roaming, Factorio, mods",
        "steps": [
            "Leave the mod as a ZIP file, do not unpack it.",
            "The easiest way is the Mods entry in the game's main menu, which also fetches other mods that a mod needs.",
        ],
        "sources": [
            "https://wiki.factorio.com/Mods",
            "https://wiki.factorio.com/Application_directory",
        ],
    },
    {
        "steam": ["22300", "22370"], "name": "Fallout 3",
        "aliases": ["Fallout 3: Game of the Year Edition"],
        "places": [
            {"folder": "Data", "endings": [".esp", ".esm", ".bsa"], "tops": ["meshes", "textures", "sound", "music", "menus", "fose"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "loader": {"name": "FOSE", "url": "https://fose.silverlock.org/", "needed": "some", "files": ["fose_loader.exe"]},
        "steps": [
            "Tick the new mod in the game's launcher, under Data Files.",
            "For new textures and meshes, run the small tool ArchiveInvalidation Invalidated once.",
            "If a mod needs FOSE, start the game with fose_loader.exe.",
        ],
        "sources": [
            "https://steamcommunity.com/app/22300/discussions/0/3467225783135067102/",
            "https://steamcommunity.com/app/22370/discussions/0/828937546147175081",
        ],
    },
    {
        "steam": ["377160"], "name": "Fallout 4",
        "aliases": ["Fallout 4: Game of the Year Edition"],
        "places": [
            {"folder": "Data", "endings": [".esp", ".esm", ".esl", ".ba2"], "tops": ["meshes", "textures", "sound", "music", "materials", "scripts", "interface", "F4SE"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "loader": {"name": "F4SE", "url": "https://f4se.silverlock.org/", "needed": "some", "files": ["f4se_loader.exe"]},
        "steps": [
            "Switch the new mod on in the game's own mod list.",
            "For loose textures and meshes, make a text file Fallout4Custom.ini in Documents, My Games, Fallout4 with the lines [Archive], bInvalidateOlderFiles=1 and sResourceDataDirsFinal=.",
            "If a mod needs F4SE, start the game with f4se_loader.exe.",
        ],
        "sources": [
            "https://f4se.silverlock.org/f4se_0_07_02_readme.txt",
            "https://f4se.silverlock.org/",
        ],
    },
    {
        "steam": ["22380", "22490"], "name": "Fallout: New Vegas",
        "places": [
            {"folder": "Data", "endings": [".esp", ".esm", ".bsa"], "tops": ["meshes", "textures", "sound", "music", "menus", "NVSE"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "loader": {"name": "xNVSE", "url": "https://github.com/xNVSE/NVSE", "needed": "some", "files": ["nvse_loader.exe"]},
        "steps": [
            "Tick the new mod in the game's launcher, under Data Files.",
            "If a mod needs xNVSE, start the game with nvse_loader.exe.",
        ],
        "sources": [
            "https://steamcommunity.com/app/22380/discussions/0/3288067088103454876/",
            "https://github.com/xNVSE/NVSE",
        ],
    },
    {
        "steam": ["1248130"], "name": "Farming Simulator 22",
        "outside": "Documents, My Games, FarmingSimulator2022, mods",
        "steps": [
            "Leave the mod as a ZIP file, do not unpack it.",
            "Tick the mod when you load or start a farm.",
        ],
        "sources": [
            "https://www.bisecthosting.com/blog/farming-simulator-22-mods-best-how-to-download-install",
            "https://docs.fragnet.net/games/fs22/installing-mods",
        ],
    },
    {
        "steam": ["2300320"], "name": "Farming Simulator 25",
        "outside": "Documents, My Games, FarmingSimulator2025, mods",
        "steps": [
            "Leave the mod as a ZIP file, do not unpack it.",
            "Tick the mod when you load or start a farm.",
        ],
        "sources": [
            "https://bisecthosting.com/blog/farming-simulator-25-mod-guide-best-mods-how-to-install",
            "https://www.pcgamingwiki.com/wiki/Farming_Simulator_25",
        ],
    },
    {
        "steam": ["2909400"], "name": "Final Fantasy VII Rebirth",
        "places": [
            {"folder": "End/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "mod packages"},
        ],
        "loader": {"name": "UE4SS", "url": "https://github.com/UE4SS-RE/RE-UE4SS", "needed": "some", "files": ["End/Binaries/Win64/ue4ss"]},
        "steps": [
            "Script mods need the UE4SS build made for this game, and their name in its file mods.txt.",
        ],
        "sources": [
            "https://gaming-st.com/pc-games/ff7-rebirth-dynamic-weather-mod-install/",
        ],
    },
    {
        "steam": ["1462040"], "name": "Final Fantasy VII Remake Intergrade",
        "places": [
            {"folder": "End/Content/Paks/~mods", "endings": [".pak"], "tops": [], "own_folder": False, "what": "mod packages"},
        ],
        "sources": [
            "https://steamcommunity.com/app/1462040/discussions/0/6266251726413869101",
        ],
    },
    {
        "steam": ["212680"], "name": "FTL: Faster Than Light",
        "steps": [
            "Mods are .ftl files that go into the mods folder of Slipstream, not into the game.",
            "Tick the mods in Slipstream and press Patch; Slipstream needs Java.",
        ],
        "copying_works": False,
        "tool": {"name": "Slipstream Mod Manager", "url": "https://github.com/Vhati/Slipstream-Mod-Manager"},
        "sources": [
            "https://github.com/Vhati/Slipstream-Mod-Manager",
            "https://github.com/Vhati/Slipstream-Mod-Manager/blob/master/skel_win/readme_for_windows.txt",
        ],
    },
    {
        "steam": ["4000"], "name": "Garry's Mod",
        "places": [
            {"folder": "garrysmod/addons", "endings": [], "tops": ["lua", "materials", "models", "maps", "sound", "gamemodes"], "own_folder": True, "what": "addons that come as a folder"},
        ],
        "steps": [
            "Name the folder with small letters, numbers, dashes and underscores only.",
        ],
        "workshop": True,
        "sources": [
            "https://wiki.facepunch.com/gmod/Addons",
            "https://wiki.facepunch.com/gmod/Addon_Creation",
        ],
    },
    {
        "steam": ["3240220"], "name": "Grand Theft Auto V Enhanced",
        "places": [
            {"folder": "", "endings": [".asi"], "tops": ["scripts", "mods"], "own_folder": False, "what": "script mods that end in .asi"},
        ],
        "loader": {"name": "Script Hook V", "url": "https://www.dev-c.com/gtav/scripthookv/", "needed": "some", "files": ["ScriptHookV.dll"], "by_hand": True},
        "online": "Never go into GTA Online with mods, because players can be banned.",
        "steps": [
            "Of the two loader files that come with Script Hook V, this edition uses xinput1_4.dll.",
            "Take mods made for Enhanced. Most mods for Legacy that change .rpf files do not work here.",
        ],
        "sources": [
            "https://gta5modhelp.blogspot.com/2025/03/complete-guide-to-modding-gta-v-enhanced.html",
        ],
    },
    {
        "steam": ["271590"], "name": "Grand Theft Auto V Legacy",
        "aliases": ["Grand Theft Auto V"],
        "places": [
            {"folder": "", "endings": [".asi"], "tops": ["scripts", "mods"], "own_folder": False, "what": "script mods that end in .asi"},
            {"folder": "scripts", "endings": [".dll", ".cs", ".vb"], "tops": [], "own_folder": False, "what": "script mods for Script Hook V .NET"},
        ],
        "loader": {"name": "Script Hook V", "url": "https://www.dev-c.com/gtav/scripthookv/", "needed": "some", "files": ["ScriptHookV.dll"], "by_hand": True},
        "online": "Never go into GTA Online with mods: Script Hook V closes the game there, and players can be banned.",
        "steps": [
            "Mods that change .rpf files are put in with the free tool OpenIV, not by copying.",
        ],
        "sources": [
            "https://gist.github.com/ikt32/d2575960b94180df72e69c4a698eafa5",
            "https://github.com/E66666666/GTAVBasicModdingGuide",
        ],
    },
    {
        "steam": ["12120", "12250"], "name": "Grand Theft Auto: San Andreas",
        "places": [
            {"folder": "modloader", "endings": [], "tops": [], "own_folder": True, "what": "almost any mod, read by Mod Loader without changing the game"},
            {"folder": "cleo", "endings": [".cs"], "tops": [], "own_folder": False, "what": "CLEO script mods"},
        ],
        "loader": {"name": "Mod Loader", "url": "https://github.com/thelink2012/modloader", "needed": "some", "files": ["modloader.asi", "modloader"]},
        "steps": [
            "Mod Loader and CLEO both need an ASI loader; the CLEO 5 download comes with one.",
            "That ASI loader replaces vorbisFile.dll, so keep a copy of the original.",
        ],
        "sources": [
            "https://github.com/thelink2012/modloader",
            "https://www.gamepressure.com/download/grand-theft-auto-san-andreas-mod-loader-v037/zde1b5",
        ],
    },
    {
        "steam": ["219990"], "name": "Grim Dawn",
        "places": [
            {"folder": "mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod"},
        ],
        "steps": [
            "In the game choose Custom Game instead of the main campaign, and pick the mod.",
            "If the mod is not listed, its folder probably sits inside another folder of the same name.",
        ],
        "sources": [
            "https://steamcommunity.com/app/219990/discussions/0/3079890849086106887",
            "https://forums.crateentertainment.com/t/how-to-install-mods/37780",
        ],
    },
    {
        "steam": ["1145360"], "name": "Hades",
        "places": [
            {"folder": "Content/Mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with modfile.txt inside"},
        ],
        "loader": {"name": "Mod Importer", "url": "https://github.com/SGG-Modding/ModImporter", "needed": "all", "files": []},
        "steps": [
            "Make the folder Mods inside Content yourself, and put the Mod Importer into Content.",
            "Run the Mod Importer after every change: only then are the mods really in the game.",
            "Many mods also need the mod ModUtil.",
        ],
        "copying_works": False,
        "tool": {"name": "Mod Importer", "url": "https://github.com/SGG-Modding/ModImporter"},
        "sources": [
            "https://github.com/MagicGonads/sgg-mod-format/wiki/Installing-Mods-%7C-The-Mods-Folder",
            "https://github.com/SGG-Modding/ModImporter",
        ],
    },
    {
        "steam": ["220"], "name": "Half-Life 2",
        "places": [
            {"folder": "hl2/custom", "endings": [], "tops": ["materials", "models", "sound"], "own_folder": True, "what": "mods that come as a folder, one folder each"},
            {"folder": "hl2/custom", "endings": [".vpk"], "tops": [], "own_folder": False, "what": "mods that are .vpk files"},
        ],
        "steps": [
            "Restart the game after adding a mod.",
            "Many mods can also be had from the Steam Workshop.",
        ],
        "sources": [
            "https://www.half-life.com/en/mods",
        ],
    },
    {
        "steam": ["394360"], "name": "Hearts of Iron IV",
        "outside": "Documents, Paradox Interactive, Hearts of Iron IV, mod",
        "steps": [
            "Copy both parts: the mod's folder and the small .mod file beside it.",
            "If the launcher does not find the mod, open the .mod file in Notepad and correct the line that says path.",
            "Add the mod to a playset in the game's launcher.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/Kaiserreich/Kaiserreich-4",
            "https://www.pcgamingwiki.com/wiki/Hearts_of_Iron_IV",
        ],
    },
    {
        "steam": ["990080"], "name": "Hogwarts Legacy",
        "places": [
            {"folder": "Phoenix/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods; keep files of the same name together"},
        ],
        "steps": [
            "The game also has its own mods menu; mods from there install themselves.",
        ],
        "sources": [
            "https://steamcommunity.com/app/990080/discussions/0/599643178892617232",
            "https://upcomer.com/how-to-install-hogwarts-legacy-mods",
        ],
    },
    {
        "steam": ["1151640"], "name": "Horizon Zero Dawn Complete Edition",
        "places": [
            {"folder": "Packed_DX12", "endings": [".bin"], "tops": [], "own_folder": False, "what": "mods packed as .bin files"},
        ],
        "steps": [
            "Use only one mod for the same thing at a time, such as one make-up mod.",
        ],
        "sources": [
            "https://www.gamepressure.com/download/horizon-zero-dawn-complete-edition-aloy-makeup-v10-mod/z9140d0",
            "https://steamcommunity.com/app/1151640/discussions/0/3416556480585850033",
        ],
    },
    {
        "steam": ["274170"], "name": "Hotline Miami 2: Wrong Number",
        "places": [
            {"folder": "", "endings": [".wad"], "tops": [], "own_folder": False, "what": "music mods only: a .wad file that replaces the game's hlm2_music_desktop.wad"},
        ],
        "outside": "Documents, My Games, HotlineMiami2, mods (for .patchwad files, the usual kind)",
        "steps": [
            "Keep a copy of hlm2_music_desktop.wad before a music mod replaces it.",
        ],
        "workshop": True,
        "sources": [
            "https://kosgames.com/hotline-miami-2-wrong-number-how-to-install-mods-40701/",
        ],
    },
    {
        "steam": ["590380"], "name": "Into the Breach",
        "places": [
            {"folder": "mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod"},
        ],
        "loader": {"name": "ITB Mod Loader", "url": "https://github.com/itb-community/ITB-ModLoader", "needed": "all", "files": ["uninstall_modloader.bat"]},
        "steps": [
            "Unpack the mod loader into the game's folder and let it replace files.",
            "Switch mods on or off in the game's menu for mods.",
        ],
        "sources": [
            "https://github.com/itb-community/ITB-ModLoader",
        ],
    },
    {
        "steam": ["220200"], "name": "Kerbal Space Program",
        "places": [
            {"folder": "GameData", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod"},
        ],
        "steps": [
            "Many mods need ModuleManager or other helper mods; the free program CKAN fetches those by itself.",
        ],
        "tool": {"name": "CKAN", "url": "https://github.com/KSP-CKAN/CKAN"},
        "sources": [
            "https://github.com/KSP-RO/RP-1/wiki/How-To-Install-a-Mod-From-Github",
            "https://github.com/MuMech/MechJeb2",
        ],
    },
    {
        "steam": ["379430"], "name": "Kingdom Come: Deliverance",
        "places": [
            {"folder": "Mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with mod.manifest and a Data folder in it"},
        ],
        "steps": [
            "If Mods holds a file named mod_order.txt, add the new mod's name to it.",
        ],
        "sources": [
            "https://www.gamepressure.com/download.asp?ID=66487",
        ],
    },
    {
        "steam": ["1771300"], "name": "Kingdom Come: Deliverance II",
        "places": [
            {"folder": "Mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with a mod.manifest file in it"},
        ],
        "steps": [
            "If Mods holds a file named mod_order.txt, add the new mod to it: mods it does not list are not loaded.",
        ],
        "workshop": True,
        "sources": [
            "https://www.deepsilver.com/games/kingdom-come-deliverance-ii/news/modding-in-kingdom-come-deliverance-2",
        ],
    },
    {
        "steam": ["1627720"], "name": "Lies of P",
        "places": [
            {"folder": "LiesofP/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods"},
        ],
        "steps": [
            "If a mod does not load, end its file name with _P and put it straight in Paks.",
        ],
        "sources": [
            "https://steamcommunity.com/app/1627720/discussions/0/4695657045626939973",
            "https://steamcommunity.com/app/1627720/discussions/0/5966762350812534394",
        ],
    },
    {
        "steam": ["2651280"], "name": "Marvel's Spider-Man 2",
        "steps": [
            "Add the mod to Overstrike, tick it and press Install mods.",
            "Press Install mods again after every change.",
        ],
        "copying_works": False,
        "tool": {"name": "Overstrike", "url": "https://github.com/Tkachov/Overstrike"},
        "sources": [
            "https://vgtimes.ru/files/file63257.html",
            "https://github.com/Tkachov/Overstrike",
        ],
    },
    {
        "steam": ["1817070"], "name": "Marvel's Spider-Man Remastered",
        "steps": [
            "Add the mod to Overstrike, tick it and press Install mods.",
            "Press Install mods again after every change.",
        ],
        "copying_works": False,
        "tool": {"name": "Overstrike", "url": "https://github.com/Tkachov/Overstrike"},
        "sources": [
            "https://github.com/Tkachov/Overstrike/wiki/Quickstart",
            "https://github.com/Tkachov/Overstrike",
        ],
    },
    {
        "steam": ["1817190"], "name": "Marvel's Spider-Man: Miles Morales",
        "steps": [
            "Add the mod to Overstrike, tick it and press Install mods.",
            "Press Install mods again after every change.",
        ],
        "copying_works": False,
        "tool": {"name": "Overstrike", "url": "https://github.com/Tkachov/Overstrike"},
        "sources": [
            "https://github.com/Tkachov/Overstrike/wiki/Quickstart",
            "https://github.com/Tkachov/Overstrike",
        ],
    },
    {
        "steam": ["1328670"], "name": "Mass Effect Legendary Edition",
        "steps": [
            "Install mods with the free ME3Tweaks Mod Manager: drop the download on its window, then apply the mod to the game.",
        ],
        "copying_works": False,
        "tool": {"name": "ME3Tweaks Mod Manager", "url": "https://me3tweaks.com/modmanager/"},
        "sources": [
            "https://me3tweaks.com/modmanager/",
        ],
    },
    {
        "steam": ["287700"], "name": "Metal Gear Solid V: The Phantom Pain",
        "steps": [
            "Open the .mgsv file with SnakeBite and let it install the mod into the game's archives.",
        ],
        "copying_works": False,
        "tool": {"name": "SnakeBite", "url": "https://mgsvmodding.wiki/SnakeBite_Mod_Manager"},
        "sources": [
            "https://mgsvmodding.wiki/SnakeBite_Mod_Manager",
        ],
    },
    {
        "steam": ["2679460"], "name": "Metaphor: ReFantazio",
        "places": [
            {"folder": "", "endings": [".asi", ".ini", ".dll"], "tops": [], "own_folder": False, "what": "single fixes made as an .asi plugin with their own loader"},
        ],
        "steps": [
            "Add the game's program to Reloaded II, drop the mod onto its window and tick it.",
            "Start the game from Reloaded II, or the mods do not load.",
        ],
        "copying_works": False,
        "tool": {"name": "Reloaded II", "url": "https://github.com/Reloaded-Project/Reloaded-II"},
        "sources": [
            "https://github.com/Lyall/MetaphorFix",
            "https://github.com/Reloaded-Project/Reloaded-II",
        ],
    },
    {
        "steam": [], "name": "Minecraft: Java Edition",
        "loader": {"name": "Fabric", "url": "https://fabricmc.net/", "needed": "all", "files": []},
        "outside": "AppData, Roaming, .minecraft, mods",
        "steps": [
            "Some mods need Forge or NeoForge instead of Fabric. Take the one that the mod names, for the same Minecraft version.",
            "Leave the .jar file as it is.",
            "Choose the loader's profile in the Minecraft Launcher before you press Play.",
        ],
        "sources": [
            "https://docs.fabricmc.net/players/installing-mods",
            "https://www.pcgamingwiki.com/wiki/Minecraft:_Java_Edition",
        ],
    },
    {
        "steam": ["1446780"], "name": "Monster Hunter Rise",
        "places": [
            {"folder": "reframework/autorun", "endings": [".lua"], "tops": [], "own_folder": False, "what": "REFramework scripts"},
            {"folder": "reframework/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "REFramework plugins"},
        ],
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Most mods (looks, models, textures) go in with the free Fluffy Mod Manager: choose the game, drop the mod's zip on its window, then click the mod to switch it on.",
            "Only script mods for REFramework are copied by hand; for those, put REFramework's dinput8.dll in the game's folder first.",
            "After a game update, use Re-read Game Archives in Fluffy Mod Manager before you add mods again.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://raw.githubusercontent.com/wiki/Havens-Night/REEngine-Modding-Documentation/Installing-Mods.md",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["2246340"], "name": "Monster Hunter Wilds",
        "places": [
            {"folder": "reframework/autorun", "endings": [".lua"], "tops": [], "own_folder": False, "what": "REFramework scripts"},
            {"folder": "reframework/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "REFramework plugins"},
        ],
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Most mods (looks, models, textures) go in with the free Fluffy Mod Manager: choose the game, drop the mod's zip on its window, then click the mod to switch it on.",
            "Only script mods for REFramework are copied by hand; for those, put REFramework's dinput8.dll in the game's folder first.",
            "After a game update, use Re-read Game Archives in Fluffy Mod Manager before you add mods again.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://raw.githubusercontent.com/wiki/Havens-Night/REEngine-Modding-Documentation/Installing-Mods.md",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["582010"], "name": "Monster Hunter: World",
        "places": [
            {"folder": "nativePC", "endings": [], "tops": [], "own_folder": False, "what": "models, textures and other game files"},
        ],
        "loader": {"name": "Stracker's Loader", "url": "https://www.nexusmods.com/monsterhunterworld/mods/1982", "needed": "all", "files": ["loader.dll"]},
        "steps": [
            "Put the files of Stracker's Loader beside MonsterHunterWorld.exe, not in nativePC, and get its new version after each game update.",
        ],
        "sources": [
            "https://steamcommunity.com/app/582010/discussions/0/3974929535246867308",
            "https://steamcommunity.com/app/582010/discussions/0/7198510808231735245/",
        ],
    },
    {
        "steam": ["261550"], "name": "Mount & Blade II: Bannerlord",
        "places": [
            {"folder": "Modules", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with a SubModule.xml file in it"},
        ],
        "steps": [
            "Tick the mod in the game's launcher, under Mods.",
            "If a mod needs other mods such as Harmony, install those too and keep them above it in the list.",
        ],
        "sources": [
            "https://www.gamepressure.com/mount-blade-ii-bannerlord/mods/z5d3f8",
        ],
    },
    {
        "steam": ["48700"], "name": "Mount & Blade: Warband",
        "places": [
            {"folder": "Modules", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod"},
        ],
        "steps": [
            "Choose the mod in the game's launcher, under Current Module, before you press Play.",
        ],
        "sources": [
            "https://gog.com/forum/mount_blade_series/how_to_install_and_play_mods",
            "https://steamcommunity.com/app/48700/discussions/0/1639793837569126646",
        ],
    },
    {
        "steam": ["275850"], "name": "No Man's Sky",
        "places": [
            {"folder": "GAMEDATA/MODS", "endings": [".mbin", ".exml"], "tops": ["GLOBALS"], "own_folder": True, "what": "mods for game version 5.50 and later, one folder each"},
        ],
        "steps": [
            "Older mods that are a single .pak file no longer work; get a version from after 29 January 2025.",
        ],
        "sources": [
            "https://steamcommunity.com/app/275850/discussions/0/595139710753505669",
        ],
    },
    {
        "steam": ["881100"], "name": "Noita",
        "places": [
            {"folder": "mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with mod.xml directly inside"},
        ],
        "steps": [
            "Tick the mod in the game's Mods menu and restart with the mods on.",
            "Some mods ask for the setting that allows unsafe mods; that gives them full access to the computer, so only do it for mods you trust.",
            "Do not rename a mod's folder.",
        ],
        "workshop": True,
        "sources": [
            "https://noita.wiki.gg/wiki/How_to_install_mods",
            "https://www.pcgamingwiki.com/wiki/Noita",
        ],
    },
    {
        "steam": ["457140"], "name": "Oxygen Not Included",
        "outside": "Documents, Klei, OxygenNotIncluded, mods, Local (a folder for each mod)",
        "steps": [
            "Make the folder Local yourself if it is missing.",
            "Switch the mod on in the game's Mods menu; the game starts again.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/peterhaneve/ONIMods",
        ],
    },
    {
        "steam": ["1623730"], "name": "Palworld",
        "places": [
            {"folder": "Pal/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods"},
            {"folder": "Pal/Content/Paks/LogicMods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "blueprint pak mods, only when the mod's page says so"},
        ],
        "loader": {"name": "UE4SS", "url": "https://github.com/UE4SS-RE/RE-UE4SS", "needed": "some", "files": ["Pal/Binaries/Win64/dwmapi.dll"]},
        "steps": [
            "Script mods need a UE4SS build that fits Palworld, and are switched on in its file mods.txt.",
            "Workshop mods are switched on in the game under Options, Mod Management.",
        ],
        "workshop": True,
        "sources": [
            "https://blog.curseforge.com/where-is-the-palworld-mods-folder-located/",
            "https://blog.curseforge.com/how-to-start-modding-palworld-1-0/",
        ],
    },
    {
        "steam": ["640820"], "name": "Pathfinder: Kingmaker",
        "places": [
            {"folder": "Mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod"},
        ],
        "loader": {"name": "Unity Mod Manager", "url": "https://github.com/newman55/unity-mod-manager", "needed": "all", "files": []},
        "steps": [
            "Install Unity Mod Manager into the game first; it makes the Mods folder.",
        ],
        "sources": [
            "https://gog.com/forum/pathfinder_kingmaker/installing_mods_on_mac_os",
            "https://screenrant.com/pathfinder-kingmaker-best-mods-2020-install/",
        ],
    },
    {
        "steam": ["1184370"], "name": "Pathfinder: Wrath of the Righteous",
        "places": [
            {"folder": "Mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod"},
        ],
        "loader": {"name": "Unity Mod Manager", "url": "https://github.com/newman55/unity-mod-manager", "needed": "all", "files": []},
        "steps": [
            "Install Unity Mod Manager into the game first.",
            "In the game, press Ctrl and F10 to see and switch mods.",
        ],
        "sources": [
            "https://github.com/xADDBx/ToyBox-Wrath",
            "https://github.com/newman55/unity-mod-manager",
        ],
    },
    {
        "steam": ["1118200"], "name": "People Playground",
        "places": [
            {"folder": "Mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, with mod.json directly inside"},
        ],
        "steps": [
            "Switch the mod on in the game's Mods menu.",
        ],
        "workshop": True,
        "sources": [
            "https://steamcommunity.com/app/1118200/discussions/0/3496509339500469770",
        ],
    },
    {
        "steam": ["2161700"], "name": "Persona 3 Reload",
        "steps": [
            "Add P3R.exe to Reloaded II, drop the mod onto its window and tick it.",
            "Start the game from Reloaded II, or the mods do not load.",
        ],
        "copying_works": False,
        "tool": {"name": "Reloaded II", "url": "https://github.com/Reloaded-Project/Reloaded-II"},
        "sources": [
            "https://github.com/AnimatedSwine37/UnrealEssentials",
            "https://github.com/Reloaded-Project/Reloaded-II",
        ],
    },
    {
        "steam": ["1113000"], "name": "Persona 4 Golden",
        "steps": [
            "Add the game's program to Reloaded II, drop the mod onto its window and tick it.",
            "Start the game from Reloaded II, or the mods do not load.",
        ],
        "copying_works": False,
        "tool": {"name": "Reloaded II", "url": "https://github.com/Reloaded-Project/Reloaded-II"},
        "sources": [
            "https://github.com/Sewer56/p5rpc.modloader",
            "https://github.com/Reloaded-Project/Reloaded-II",
        ],
    },
    {
        "steam": ["1687950"], "name": "Persona 5 Royal",
        "steps": [
            "Add P5R.exe to Reloaded II, drop the mod onto its window and tick it.",
            "Start the game from Reloaded II, or the mods do not load.",
        ],
        "copying_works": False,
        "tool": {"name": "Reloaded II", "url": "https://github.com/Reloaded-Project/Reloaded-II"},
        "sources": [
            "https://docs.shrinefox.com/getting-started/persona-5-royal-pc-mod-support",
            "https://github.com/Sewer56/p5rpc.modloader",
        ],
    },
    {
        "steam": ["703080"], "name": "Planet Zoo",
        "places": [
            {"folder": "win64/ovldata", "endings": [], "tops": [], "own_folder": True, "what": "the mod's folder, with its name unchanged"},
        ],
        "loader": {"name": "ACSE", "url": "https://github.com/OpenNaja/ACSE", "needed": "some", "files": ["win64/ovldata/ACSE"], "by_hand": True},
        "steps": [
            "Copy the folder ACSE from the loader's Planet Zoo part into win64/ovldata too.",
            "After a game update, wait for new versions of ACSE and the mods, or the game may crash.",
        ],
        "sources": [
            "https://github.com/OpenNaja/ACSE",
            "https://steamcommunity.com/app/703080/discussions/0/4426562616039947462/",
        ],
    },
    {
        "steam": ["1599600"], "name": "PlateUp!",
        "places": [
            {"folder": "Mods", "endings": [".dll"], "tops": [], "own_folder": True, "what": "one folder for each mod, with its .dll file inside"},
        ],
        "steps": [
            "Many mods also need the mods Harmony and KitchenLib.",
        ],
        "workshop": True,
        "sources": [
            "https://wiki.plateupgame.com/Modding/GettingStarted",
        ],
    },
    {
        "steam": ["108600"], "name": "Project Zomboid",
        "outside": "Your user folder, Zomboid, mods (a folder for each mod)",
        "steps": [
            "Switch the mod on in the game's Mods menu.",
            "Check that the mod is made for your version: mods for version 42 have a folder named 42 inside.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/Kseroten1/zomboid-mods",
            "https://www.pcgamingwiki.com/wiki/Project_Zomboid",
        ],
    },
    {
        "steam": ["1144200"], "name": "Ready or Not",
        "places": [
            {"folder": "ReadyOrNot/Content/Paks", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods, beside the game's own pak files"},
            {"folder": "ReadyOrNot/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "the same pak mods, where Vortex puts them"},
        ],
        "steps": [
            "Put each mod in one of the two folders, never in both.",
            "The game also has its own mod browser (mod.io) in the menu.",
        ],
        "sources": [
            "https://www.itechguides.com/how-to-install-and-manage-mods-in-ready-or-not/",
            "https://gamertweak.com/install-mods-ready-or-not",
        ],
    },
    {
        "steam": ["1174180"], "name": "Red Dead Redemption 2",
        "places": [
            {"folder": "", "endings": [".asi", ".ini"], "tops": ["lml"], "own_folder": False, "what": "script mods, .asi with their .ini files"},
            {"folder": "lml", "endings": [], "tops": [], "own_folder": True, "what": "mods that replace game files, for Lenny's Mod Loader"},
        ],
        "loader": {"name": "Script Hook RDR2", "url": "https://www.dev-c.com/rdr2/scripthookrdr2/", "needed": "some", "files": ["ScriptHookRDR2.dll"], "by_hand": True},
        "online": "Play the story only: Script Hook closes the game when you enter Red Dead Online.",
        "steps": [
            "Mods for the folder lml also need Lenny's Mod Loader. Its file vfs.asi goes into the game's main folder.",
        ],
        "sources": [
            "https://github.com/modcommunity/how-to-install-mods-in-rdr2",
        ],
    },
    {
        "steam": ["883710"], "name": "Resident Evil 2",
        "places": [
            {"folder": "reframework/autorun", "endings": [".lua"], "tops": [], "own_folder": False, "what": "REFramework scripts"},
            {"folder": "reframework/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "REFramework plugins"},
        ],
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Most mods (looks, models, textures) go in with the free Fluffy Mod Manager: choose the game, drop the mod's zip on its window, then click the mod to switch it on.",
            "Only script mods for REFramework are copied by hand; for those, put REFramework's dinput8.dll in the game's folder first.",
            "After a game update, use Re-read Game Archives in Fluffy Mod Manager before you add mods again.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://raw.githubusercontent.com/wiki/Havens-Night/REEngine-Modding-Documentation/Installing-Mods.md",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["952060"], "name": "Resident Evil 3",
        "places": [
            {"folder": "reframework/autorun", "endings": [".lua"], "tops": [], "own_folder": False, "what": "REFramework scripts"},
            {"folder": "reframework/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "REFramework plugins"},
        ],
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Most mods (looks, models, textures) go in with the free Fluffy Mod Manager: choose the game, drop the mod's zip on its window, then click the mod to switch it on.",
            "Only script mods for REFramework are copied by hand; for those, put REFramework's dinput8.dll in the game's folder first.",
            "After a game update, use Re-read Game Archives in Fluffy Mod Manager before you add mods again.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://raw.githubusercontent.com/wiki/Havens-Night/REEngine-Modding-Documentation/Installing-Mods.md",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["2050650"], "name": "Resident Evil 4",
        "places": [
            {"folder": "reframework/autorun", "endings": [".lua"], "tops": [], "own_folder": False, "what": "REFramework scripts"},
            {"folder": "reframework/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "REFramework plugins"},
        ],
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Most mods (looks, models, textures) go in with the free Fluffy Mod Manager: choose the game, drop the mod's zip on its window, then click the mod to switch it on.",
            "Only script mods for REFramework are copied by hand; for those, put REFramework's dinput8.dll in the game's folder first.",
            "After a game update, use Re-read Game Archives in Fluffy Mod Manager before you add mods again.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://raw.githubusercontent.com/wiki/Havens-Night/REEngine-Modding-Documentation/Installing-Mods.md",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["1196590"], "name": "Resident Evil Village",
        "places": [
            {"folder": "reframework/autorun", "endings": [".lua"], "tops": [], "own_folder": False, "what": "REFramework scripts"},
            {"folder": "reframework/plugins", "endings": [".dll"], "tops": [], "own_folder": False, "what": "REFramework plugins"},
        ],
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Most mods (looks, models, textures) go in with the free Fluffy Mod Manager: choose the game, drop the mod's zip on its window, then click the mod to switch it on.",
            "Only script mods for REFramework are copied by hand; for those, put REFramework's dinput8.dll in the game's folder first.",
            "After a game update, use Re-read Game Archives in Fluffy Mod Manager before you add mods again.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://raw.githubusercontent.com/wiki/Havens-Night/REEngine-Modding-Documentation/Installing-Mods.md",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["294100"], "name": "RimWorld",
        "places": [
            {"folder": "Mods", "endings": [], "tops": ["About"], "own_folder": True, "what": "one folder for each mod, with a folder About directly inside it"},
        ],
        "steps": [
            "Switch the mod on in the game's Mods menu.",
            "Never put the same mod in twice, once by hand and once from the Workshop.",
        ],
        "workshop": True,
        "sources": [
            "https://steamcommunity.com/app/294100/discussions/0/3060745474560200142/",
            "https://github.com/Nexus-Mods/vortex-games",
        ],
    },
    {
        "steam": ["1643320"], "name": "S.T.A.L.K.E.R. 2: Heart of Chornobyl",
        "places": [
            {"folder": "Stalker2/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods; subfolders are fine"},
        ],
        "sources": [
            "https://www.gog.com/forum/stalker_series/where_to_install_pak_mods_in_stalker_2",
        ],
    },
    {
        "steam": ["526870"], "name": "Satisfactory",
        "places": [
            {"folder": "FactoryGame/Mods", "endings": [], "tops": [], "own_folder": True, "what": "mods, one folder each"},
            {"folder": "FactoryGame/Mods/GameFeatures", "endings": [], "tops": [], "own_folder": True, "what": "only mods whose .uplugin file has GameFeature set to true"},
        ],
        "loader": {"name": "Satisfactory Mod Loader", "url": "https://docs.ficsit.app/satisfactory-modding/latest/ManualInstallDirections.html", "needed": "some", "files": ["FactoryGame/Mods/SML"], "by_hand": True},
        "steps": [
            "The mod's folder must have exactly the name of its .uplugin file.",
            "Install every other mod it depends on too; the free Satisfactory Mod Manager does this by itself and is what the makers advise.",
        ],
        "tool": {"name": "Satisfactory Mod Manager", "url": "https://github.com/satisfactorymodding/SatisfactoryModManager"},
        "sources": [
            "https://docs.ficsit.app/satisfactory-modding/latest/ManualInstallDirections.html",
            "https://github.com/satisfactorymodding/SatisfactoryModManager",
        ],
    },
    {
        "steam": ["814380"], "name": "Sekiro: Shadows Die Twice",
        "loader": {"name": "me3", "url": "https://github.com/garyttierney/me3", "needed": "all", "files": []},
        "outside": "AppData, Local, garyttierney, me3, config, profiles (or any folder you choose for me3)",
        "steps": [
            "Install the free program me3.",
            "Put the mod's folders in a folder named mod, and its .dll files in a folder named natives, beside a me3 profile file that lists them.",
            "Start the game by opening that profile, not from Steam.",
        ],
        "copying_works": False,
        "tool": {"name": "me3", "url": "https://github.com/garyttierney/me3"},
        "sources": [
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/creating-mod-profiles.md",
            "https://raw.githubusercontent.com/garyttierney/me3/main/docs/user-guide/installation.md",
        ],
    },
    {
        "steam": ["8930"], "name": "Sid Meier's Civilization V",
        "outside": "Documents, My Games, Sid Meier's Civilization 5, MODS (a folder for each mod)",
        "online": "The game switches multiplayer off while mods are running.",
        "steps": [
            "Tick the mod in the game's Mods menu and start the game from there.",
        ],
        "workshop": True,
        "sources": [
            "https://www.pcgamingwiki.com/wiki/Sid_Meier%27s_Civilization_V",
        ],
    },
    {
        "steam": ["289070"], "name": "Sid Meier's Civilization VI",
        "outside": "Documents, My Games, Sid Meier's Civilization VI, Mods (with the Epic edition the folder is named Sid Meier's Civilization VI (Epic))",
        "steps": [
            "Switch the mod on under Additional Content, Mods.",
        ],
        "workshop": True,
        "sources": [
            "https://steamcommunity.com/workshop/filedetails/discussion/1702339134/2243301553216239125",
            "https://www.pcgamingwiki.com/wiki/Sid_Meier%27s_Civilization_VI",
        ],
    },
    {
        "steam": ["1295660"], "name": "Sid Meier's Civilization VII",
        "outside": "AppData, Local, Firaxis Games, Sid Meier's Civilization VII, Mods (a folder for each mod)",
        "steps": [
            "Check that the mod is switched on in the game's list of mods.",
        ],
        "workshop": True,
        "sources": [
            "https://steamcommunity.com/app/1295660/discussions/0/598520671180462543",
            "https://www.windowscentral.com/gaming/best-civilization-7-mods",
        ],
    },
    {
        "steam": ["646570"], "name": "Slay the Spire",
        "places": [
            {"folder": "mods", "endings": [".jar"], "tops": [], "own_folder": False, "what": "the mod's .jar file, not unpacked"},
        ],
        "loader": {"name": "ModTheSpire", "url": "https://github.com/kiooeht/ModTheSpire", "needed": "all", "files": ["ModTheSpire.jar"]},
        "steps": [
            "Put ModTheSpire.jar and MTS.cmd beside desktop-1.0.jar, and make the folder mods.",
            "Most mods also need the mod BaseMod.",
            "Start the game with MTS.cmd and tick the mods.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/kiooeht/ModTheSpire/wiki",
            "https://github.com/kiooeht/ModTheSpire",
        ],
    },
    {
        "steam": ["2868840"], "name": "Slay the Spire 2",
        "places": [
            {"folder": "mods", "endings": [".dll", ".pck", ".json"], "tops": [], "own_folder": False, "what": "the mod's .dll, .pck and .json files, loose or in a folder of their own"},
        ],
        "steps": [
            "Start the game once and allow mods when it asks, or in its settings.",
            "Many mods also need the mod BaseLib.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/Alchyr/BaseLib-StS2",
            "https://github.com/ModOrganizer2/modorganizer-basic_games",
        ],
    },
    {
        "steam": ["1237320"], "name": "Sonic Frontiers",
        "steps": [
            "Drop the mod file onto Hedge Mod Manager and tick it.",
            "Start the game with its Save and Play button.",
        ],
        "copying_works": False,
        "tool": {"name": "Hedge Mod Manager", "url": "https://github.com/hedge-dev/HedgeModManager"},
        "sources": [
            "https://github.com/hedge-dev/HedgeModManager",
            "https://github.com/thesupersonic16/HedgeModManager",
        ],
    },
    {
        "steam": ["71340"], "name": "Sonic Generations",
        "steps": [
            "Drop the mod file onto Hedge Mod Manager and tick it.",
            "Start the game with its Save and Play button.",
        ],
        "copying_works": False,
        "tool": {"name": "Hedge Mod Manager", "url": "https://github.com/hedge-dev/HedgeModManager"},
        "sources": [
            "https://github.com/hedge-dev/HedgeModManager",
            "https://github.com/thesupersonic16/HedgeModManager",
        ],
    },
    {
        "steam": ["584400"], "name": "Sonic Mania",
        "places": [
            {"folder": "mods", "endings": [], "tops": [], "own_folder": True, "what": "mods, one folder each"},
        ],
        "loader": {"name": "Mania Mod Loader", "url": "https://github.com/sonicretro/mania-mod-loader", "needed": "all", "files": ["ManiaModManager.exe"]},
        "steps": [
            "Start ManiaModManager.exe in the game's folder and let it install its loader.",
            "Tick the mod there and choose Save and Play.",
        ],
        "sources": [
            "https://www.techradar.com/how-to/how-to-add-levels-to-sonic-mania-with-mods",
        ],
    },
    {
        "steam": ["244850"], "name": "Space Engineers",
        "outside": "AppData, Roaming, SpaceEngineers, Mods (a folder for each mod, with a folder Data inside)",
        "steps": [
            "The Mods folder in the game's own folder is not used.",
            "Add the mod to each world: Load Game, Edit Settings, Mods.",
        ],
        "workshop": True,
        "sources": [
            "https://www.spaceengineersgame.com/modding/",
            "https://spaceengineers.wiki.gg/wiki/Modding/Tutorials/Creating_And_Uploading_Mods",
        ],
    },
    {
        "steam": ["1172380"], "name": "Star Wars Jedi: Fallen Order",
        "places": [
            {"folder": "SwGame/Content/Paks/~mods", "endings": [".pak"], "tops": [], "own_folder": False, "what": "pak mods"},
            {"folder": "SwGame/Content/Paks", "endings": [".pak"], "tops": [], "own_folder": False, "what": "pak mods whose page asks for this folder"},
        ],
        "sources": [
            "https://screenrant.com/jedi-fallen-order-best-mods-2020-install/",
        ],
    },
    {
        "steam": ["1774580"], "name": "Star Wars Jedi: Survivor",
        "places": [
            {"folder": "SwGame/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods and outfits"},
            {"folder": "SwGame/Content/Paks", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods whose page asks for this folder"},
            {"folder": "SwGame/Content/Paks/LogicMods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "script-like pak mods that need a loader"},
        ],
        "steps": [
            "Mods for LogicMods also need the loader named on their page.",
        ],
        "sources": [
            "https://steamcommunity.com/app/1774580/discussions/0/4036980308295220832",
            "https://steamcommunity.com/app/1774580/discussions/0/3810659494976787606",
        ],
    },
    {
        "steam": ["211820"], "name": "Starbound",
        "places": [
            {"folder": "mods", "endings": [".pak"], "tops": [], "own_folder": False, "what": "a .pak file, or one folder for each mod"},
        ],
        "steps": [
            "Check that the mod's files are not one folder too deep.",
            "On a server, the other players may need the same mods.",
        ],
        "workshop": True,
        "sources": [
            "https://starbounder.org/Guide:Mod_Installation",
            "https://github.com/Nexus-Mods/vortex-games",
        ],
    },
    {
        "steam": ["1716740"], "name": "Starfield",
        "places": [
            {"folder": "Data", "endings": [".esm", ".esp", ".ba2"], "tops": ["meshes", "textures", "materials", "interface", "SFSE"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "loader": {"name": "SFSE", "url": "https://sfse.silverlock.org/", "needed": "some", "files": ["sfse_loader.exe"]},
        "steps": [
            "For loose files, make a text file StarfieldCustom.ini in Documents, My Games, Starfield with the lines [Archive], bInvalidateOlderFiles=1 and sResourceDataDirsFinal=.",
            "If a mod needs SFSE, start the game with sfse_loader.exe (Steam version only).",
        ],
        "sources": [
            "https://github.com/lVlyke/starfield-mod-loader",
            "https://raw.githubusercontent.com/ianpatt/sfse/master/sfse_readme.txt",
        ],
    },
    {
        "steam": ["3489700"], "name": "Stellar Blade",
        "places": [
            {"folder": "SB/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods; keep files of the same name together"},
        ],
        "loader": {"name": "UE4SS", "url": "https://github.com/UE4SS-RE/RE-UE4SS", "needed": "some", "files": ["SB/Binaries/Win64/dwmapi.dll"]},
        "sources": [
            "https://docs.rs/modde-games/0.2.1/src/modde_games/ue4/mod.rs.html",
            "https://playhaven-io.pages.dev/stellar-blade/guides/stellar-blade-pc-mod-installation-guide",
        ],
    },
    {
        "steam": ["281990"], "name": "Stellaris",
        "outside": "Documents, Paradox Interactive, Stellaris, mod",
        "steps": [
            "Copy both parts: the mod's folder and the small .mod file beside it.",
            "If the launcher does not find the mod, open the .mod file in Notepad and correct the line that says path.",
            "Add the mod to a playset in the game's launcher.",
        ],
        "workshop": True,
        "sources": [
            "https://www.pcgamingwiki.com/wiki/Stellaris",
        ],
    },
    {
        "steam": ["1332010"], "name": "Stray",
        "places": [
            {"folder": "Hk_project/Content/Paks", "endings": [".pak"], "tops": [], "own_folder": False, "what": "pak mods, beside the game's own pak files"},
        ],
        "sources": [
            "https://www.techradar.com/how-to/stray-mods",
        ],
    },
    {
        "steam": ["1364780"], "name": "Street Fighter 6",
        "loader": {"name": "REFramework", "url": "https://github.com/praydog/REFramework", "needed": "some", "files": ["dinput8.dll"]},
        "steps": [
            "Drop the mod, still zipped, onto Fluffy Mod Manager and switch it on there.",
            "Some script mods also need REFramework: its dinput8.dll goes in the main game folder.",
        ],
        "copying_works": False,
        "tool": {"name": "Fluffy Mod Manager", "url": "https://www.fluffyquack.com/"},
        "sources": [
            "https://steamcommunity.com/app/1364780/discussions/0/4626981323674806471/",
            "https://github.com/praydog/REFramework",
        ],
    },
    {
        "steam": ["1167630"], "name": "Teardown",
        "outside": "Documents, Teardown, mods (a folder for each mod, with info.txt inside)",
        "steps": [
            "Open Play, Mods in the game and switch the mod on, or play it there if it is a map.",
        ],
        "workshop": True,
        "sources": [
            "https://www.teardowngame.com/modding/",
        ],
    },
    {
        "steam": ["1778820"], "name": "Tekken 8",
        "places": [
            {"folder": "Polaris/Content/Paks/~mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "pak mods; keep files of the same name together"},
            {"folder": "Polaris/Content/Paks/Mods", "endings": [".pak", ".ucas", ".utoc"], "tops": [], "own_folder": False, "what": "the same, when a mod's page asks for this name"},
        ],
        "online": "Looks-only mods are seen by you alone online; stay away from mods that change how the game plays.",
        "steps": [
            "If the game does not read ~mods, remove the mod and add it to the folder Mods instead.",
        ],
        "sources": [
            "https://allthings.how/?p=5445",
            "https://immortalboost.com/blog/tekken/install-mods-pc-guide/",
        ],
    },
    {
        "steam": ["105600", "1281930"], "name": "Terraria",
        "aliases": ["tModLoader"],
        "loader": {"name": "tModLoader", "url": "https://store.steampowered.com/app/1281930/tModLoader/", "needed": "all", "files": []},
        "outside": "Documents, My Games, Terraria, tModLoader, Mods",
        "steps": [
            "Install tModLoader, a free program of its own on Steam, and start that instead of Terraria.",
            "Switch the .tmod files on under Workshop, Manage Mods, and go back so that they load.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/tModLoader/tModLoader/wiki/Basic-tModLoader-Usage-Guide",
            "https://github.com/tModLoader/tModLoader",
        ],
    },
    {
        "steam": ["250900"], "name": "The Binding of Isaac: Rebirth",
        "places": [
            {"folder": "mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, as it comes in the download"},
        ],
        "steps": [
            "Switch the mod on in the game's Mods menu.",
            "With the older Afterbirth+ the folder is Documents, My Games, Binding of Isaac Afterbirth+ Mods instead.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/wofsauge/IsaacDocs",
        ],
    },
    {
        "steam": ["22320"], "name": "The Elder Scrolls III: Morrowind",
        "places": [
            {"folder": "Data Files", "endings": [".esp", ".esm", ".bsa"], "tops": ["meshes", "textures", "icons", "sound", "music"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "steps": [
            "Tick the new plugin in the game's launcher, under Data Files.",
        ],
        "sources": [
            "https://openmw.readthedocs.io/en/stable/reference/modding/mod-install.html",
            "https://steamcommunity.com/app/22320/discussions/0/2952628008350791783",
        ],
    },
    {
        "steam": ["22330", "900883"], "name": "The Elder Scrolls IV: Oblivion",
        "places": [
            {"folder": "Data", "endings": [".esp", ".esm", ".bsa"], "tops": ["meshes", "textures", "sound", "music", "menus", "OBSE"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "loader": {"name": "xOBSE", "url": "https://github.com/llde/xOBSE", "needed": "some", "files": ["obse_1_2_416.dll"]},
        "steps": [
            "Tick the new mod in the game's launcher, under Data Files.",
            "New textures and meshes may need archive invalidation, a setting that a mod manager can switch on.",
        ],
        "sources": [
            "https://github.com/llde/xOBSE",
        ],
    },
    {
        "steam": ["2623190"], "name": "The Elder Scrolls IV: Oblivion Remastered",
        "places": [
            {"folder": "OblivionRemastered/Content/Dev/ObvData/Data", "endings": [".esp", ".esm", ".bsa"], "tops": [], "own_folder": False, "what": "plugins"},
        ],
        "loader": {"name": "OBSE64", "url": "https://github.com/ianpatt/obse64", "needed": "some", "files": ["OblivionRemastered/Binaries/Win64/obse64_loader.exe"]},
        "steps": [
            "Open Plugins.txt in that same Data folder and add the plugin's file name on a line of its own, after the lines already there.",
            "If a mod needs OBSE64, start the game with obse64_loader.exe.",
        ],
        "sources": [
            "https://www.afkmods.com/Unofficial%20Oblivion%20Remastered%20Patch%20Readme.html",
            "https://www.gamepressure.com/newsroom/how-to-install-oblivion-remastered-mods-from-nexus-mods/z67d92",
        ],
    },
    {
        "steam": ["72850"], "name": "The Elder Scrolls V: Skyrim",
        "places": [
            {"folder": "Data", "endings": [".esp", ".esm", ".bsa"], "tops": ["meshes", "textures", "sound", "music", "scripts", "interface", "SKSE"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "loader": {"name": "SKSE", "url": "https://skse.silverlock.org/", "needed": "some", "files": ["skse_loader.exe"]},
        "steps": [
            "Tick the new mod in the game's launcher, under Data Files.",
            "If a mod needs SKSE, start the game with skse_loader.exe.",
        ],
        "sources": [
            "https://skse.silverlock.org/skse_readme.txt",
            "https://www.gamepressure.com/theelderscrollsvskyrim/modding-step-by-step/zca0d7",
        ],
    },
    {
        "steam": ["489830"], "name": "The Elder Scrolls V: Skyrim Special Edition",
        "aliases": ["Skyrim Special Edition"],
        "places": [
            {"folder": "Data", "endings": [".esp", ".esm", ".esl", ".bsa"], "tops": ["meshes", "textures", "sound", "music", "scripts", "interface", "SKSE"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "loader": {"name": "SKSE64", "url": "https://skse.silverlock.org/", "needed": "some", "files": ["skse64_loader.exe"]},
        "steps": [
            "Switch the new mod on in the game's main menu, under Creations.",
            "If a mod needs SKSE64, start the game with skse64_loader.exe.",
        ],
        "sources": [
            "https://raw.githubusercontent.com/ianpatt/skse64/master/skse64_readme.txt",
            "https://www.gamepressure.com/theelderscrollsvskyrim/modding-step-by-step/zca0d7",
        ],
    },
    {
        "steam": ["611670"], "name": "The Elder Scrolls V: Skyrim VR",
        "places": [
            {"folder": "Data", "endings": [".esp", ".esm", ".bsa"], "tops": ["meshes", "textures", "sound", "music", "scripts", "interface", "SKSE"], "own_folder": False, "what": "plugins, textures, meshes and other game files"},
        ],
        "loader": {"name": "SKSEVR", "url": "https://skse.silverlock.org/", "needed": "some", "files": ["sksevr_loader.exe"]},
        "steps": [
            "If a mod needs SKSE, get the VR version of it and start the game with sksevr_loader.exe.",
        ],
        "sources": [
            "https://skse.silverlock.org/",
        ],
    },
    {
        "steam": ["47890"], "name": "The Sims 3",
        "outside": "Documents, Electronic Arts, The Sims 3, Mods, Packages",
        "steps": [
            "The Mods folder is not there at first: it needs a small set-up file named Resource.cfg in Mods, which modding sites offer as the framework.",
            "Unpack the download and copy the .package files while the game is closed.",
        ],
        "sources": [
            "https://www.pcgamingwiki.com/wiki/The_Sims_3",
            "https://modthesims.info/wiki.php?title=Game_Help:Installing_Sims_3_Package_Files",
        ],
    },
    {
        "steam": ["1222670"], "name": "The Sims 4",
        "outside": "Documents, Electronic Arts, The Sims 4, Mods",
        "steps": [
            "In the game open Game Options, Other, switch on custom content and mods, and script mods if you use them; updates switch this off again.",
            "Unpack ZIP files, and keep .ts4script files in Mods itself or at most one folder deeper.",
        ],
        "sources": [
            "https://help.ea.com/en/articles/the-sims/the-sims-4/mods-and-the-sims-4-game-updates/",
            "https://www.pcgamingwiki.com/wiki/The_Sims_4",
        ],
    },
    {
        "steam": ["292030", "499450"], "name": "The Witcher 3: Wild Hunt",
        "aliases": ["The Witcher 3: Wild Hunt - Complete Edition", "The Witcher 3: Wild Hunt - Game of the Year Edition", "The Witcher 3: Wild Hunt - Remastered"],
        "places": [
            {"folder": "Mods", "endings": [], "tops": [], "own_folder": True, "what": "one folder for each mod, its name starting with mod"},
        ],
        "steps": [
            "The game skips folders whose name does not start with mod, so keep the name the mod came with.",
            "If two mods change the same scripts, join them with the free tool Script Merger.",
        ],
        "sources": [
            "https://cdprojektred.atlassian.net/wiki/spaces/W3REDkit/pages/36339714/Managing+mods",
            "https://www.gamepressure.com/thewitcher3/how-to-install-mods/zca0e6",
        ],
    },
    {
        "steam": ["1142710"], "name": "Total War: WARHAMMER III",
        "places": [
            {"folder": "data", "endings": [".pack"], "tops": [], "own_folder": False, "what": "the mod's .pack file, and the picture beside it if there is one"},
        ],
        "steps": [
            "Put the .pack file itself into data, not a folder around it.",
            "Tick the mod in the mod manager of the game's launcher.",
        ],
        "workshop": True,
        "sources": [
            "https://steamcommunity.com/workshop/filedetails/discussion/2789896451/3272436223673100913",
            "https://wiki.totalwar.com/w/Community_hints,_tips_and_tutorials",
        ],
    },
    {
        "steam": ["1794680"], "name": "Vampire Survivors",
        "places": [
            {"folder": "Mods", "endings": [".dll"], "tops": [], "own_folder": False, "what": "the mod's .dll file"},
            {"folder": "UserData", "endings": [], "tops": [], "own_folder": False, "what": "settings and extra files, when a mod says so"},
        ],
        "loader": {"name": "MelonLoader", "url": "https://github.com/LavaGang/MelonLoader/releases/latest", "needed": "all", "files": ["MelonLoader"]},
        "steps": [
            "Start the game once after MelonLoader is in, so that it makes its folders; that start takes longer.",
        ],
        "sources": [
            "https://github.com/nwfistere/bloodlines",
            "https://github.com/LeCloutPanda/Vampire-Survivors-Mods",
        ],
    },
    {
        "steam": ["529340"], "name": "Victoria 3",
        "outside": "Documents, Paradox Interactive, Victoria 3, mod",
        "steps": [
            "Copy the mod's whole folder; make the mod folder yourself if it is missing.",
            "Add the mod to a playset in the game's launcher.",
        ],
        "workshop": True,
        "sources": [
            "https://github.com/Imperia-Development-Victoria-3/Victoria-3-dev-utilities/wiki",
            "https://www.pcgamingwiki.com/wiki/Victoria_3",
        ],
    },
    {
        "steam": ["268500"], "name": "XCOM 2",
        "places": [
            {"folder": "XCom2-WarOfTheChosen/XComGame/Mods", "endings": [], "tops": [], "own_folder": True, "what": "mods for the War of the Chosen expansion"},
            {"folder": "XComGame/Mods", "endings": [], "tops": [], "own_folder": True, "what": "mods for the game without that expansion"},
        ],
        "steps": [
            "Mods for the base game and for War of the Chosen are not the same; use the right folder.",
            "Switch the mod on in the launcher; many people use the free Alternative Mod Launcher.",
        ],
        "tool": {"name": "Alternative Mod Launcher", "url": "https://github.com/X2CommunityCore/xcom2-launcher"},
        "workshop": True,
        "sources": [
            "https://www.gog.com/forum/xcom_2/actually_where_do_mods_go_in_this_version",
            "https://www.pcgamingwiki.com/wiki/XCOM_2",
        ],
    },
)
