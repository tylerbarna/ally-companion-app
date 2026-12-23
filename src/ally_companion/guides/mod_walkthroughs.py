"""Packaged per-game and per-engine modding walkthroughs."""

from __future__ import annotations

import html
from typing import Any

_BACK_UP = "Back up your saves: On the Saves page, choose Find My Saves, tick the game and back it up."

MOD_WALKTHROUGHS: list[dict[str, Any]] = [
    {
        "id": "stardew_valley",
        "adapter": "smapi",
        "title": "Stardew Valley (easy)",
        "template_file": "",
        "steps": [
            _BACK_UP,
            (
                "Install SMAPI: This free program loads the mods. Choose Find Mods and Search, then Install next "
                "to SMAPI."
            ),
            (
                "Tell Steam to use it: The Installed page now shows a line that ends in %command%. On the handheld, "
                "right-click the game in Steam, choose Properties and paste the line into Launch Options. Without "
                "it, Steam starts the game without mods."
            ),
            (
                "Add mods: In Find Mods, open a mod's page and download its .zip file. Nexus "
                "Mods needs a free account. Then choose Add Mod here and pick the file. Don't unzip it. Bigger mods need "
                "helper mods, often Content Patcher. The mod's page lists them under Requirements."
            ),
            (
                "Start the game: A window with text opens first. That is SMAPI, and it lists your mods. If "
                "something is wrong, turn the last mod off on the Installed page."
            ),
        ],
    },
    {
        "id": "balatro",
        "adapter": "balatro",
        "title": "Balatro (easy)",
        "template_file": "balatro.html",
        "steps": [
            _BACK_UP,
            (
                "Install Steamodded: Choose Find Mods and Search, then Install next to Steamodded. It "
                "brings Lovely Injector with it, which loads the mods."
            ),
            "Start the game: The title screen now has a Mods button. That means it works.",
            (
                "Add mods: Choose Install next to any mod from Thunderstore. For one from Nexus Mods, "
                "download it there, then choose Add Mod and pick the file."
            ),
            (
                "Play without mods: Turn single mods off on the Installed page, or remove Lovely Injector "
                "there to turn off all of them."
            ),
        ],
    },
    {
        "id": "cyberpunk_2077",
        "adapter": "cyberpunk",
        "title": "Cyberpunk 2077 (advanced)",
        "template_file": "cyberpunk_2077.html",
        "steps": [
            _BACK_UP,
            (
                "Stop surprise updates: A game update breaks most mods until they are updated too. Open the "
                "menu with three dots, choose Steam Update Settings, then Update Only When Launched. Steam then no "
                "longer updates it in the background."
            ),
            (
                "Add the tools mods need: Many mods need some of these: RED4ext, redscript, Cyber Engine "
                "Tweaks, ArchiveXL, TweakXL and Codeware. A mod's page lists which ones. Find each with Find "
                "Mods, download its newest file and choose Add Mod. Add RED4ext and redscript first, because the others need them."
            ),
            (
                "Start the game once: Check that it reaches the menu before you add more. The first start takes longer."
            ),
            (
                "Add mods a few at a time: Download the .zip or .7z file and choose Add Mod. Some ask you to pick "
                "options first. Start the game after each few, so you know which one caused a problem."
            ),
            (
                "After a game update: Update the tools first, then the mods. If an error about scripts appears "
                "when the game starts, a mod is out of date. Turn off the last ones you added."
            ),
        ],
    },
    {
        "id": "baldurs_gate_3",
        "adapter": "bg3",
        "title": "Baldur's Gate 3",
        "template_file": "baldurs_gate_3.html",
        "steps": [
            _BACK_UP,
            (
                "Try the game's own mods first: Baldur's Gate 3 has a Mod Manager in its main menu. Mods "
                "from there need nothing else."
            ),
            (
                "Add other mods: Download the mod's .zip file and choose Add Mod. The .pak file inside goes into "
                "the Mods folder in %LocalAppData%\\Larian Studios\\Baldur's Gate 3."
            ),
            "Turn them on: Open the Mod Manager in the game and switch the new mods on.",
            (
                "Playing with friends: Everyone needs the same mods. Save your setup under Profiles & Undo, so "
                "you can turn mods off for a game without them and go back later."
            ),
        ],
    },
    {
        "id": "celeste",
        "adapter": "celeste",
        "title": "Celeste",
        "template_file": "celeste.html",
        "steps": [
            _BACK_UP,
            (
                "Get Everest: It loads the mods. Choose Find Mods and Search. Everest is at the top, with a link to its "
                "installer, Olympus. Install Olympus on the handheld, then use it to install Everest."
            ),
            "Add mods: Get them inside Olympus, or download the .zip file and choose Add Mod here.",
            (
                "Start the game: The Everest version shows on the title screen. Save sets of maps under Profiles & "
                "Undo to switch between them."
            ),
        ],
    },
    {
        "id": "hollow_knight",
        "adapter": "hollow-knight",
        "title": "Hollow Knight",
        "template_file": "hollow_knight.html",
        "steps": [
            _BACK_UP,
            (
                "Check the game's version: The main menu shows it. In December 2026, Lumafly's mods needed version "
                "1.5.78, and the newer 1.5.12620 did not start with them. On Steam, look for an older version in the "
                "game's Properties under Betas."
            ),
            (
                "Get Lumafly: This free program sets the game up for mods. Open it on the handheld and choose the "
                "game's folder if it asks."
            ),
            "Add mods: Install them in Lumafly, which also brings the other mods they need.",
            (
                "Start the game: The top left corner of the title screen lists the mods that loaded. If the game does "
                "not start, choose Toggle API in Lumafly to play without mods."
            ),
        ],
    },
    {
        "id": "unity_bepinex",
        "adapter": "bepinex",
        "title": "Games that use BepInEx",
        "template_file": "unity_bepinex.html",
        "steps": [
            _BACK_UP,
            (
                "Install a mod: Choose Find Mods and Search, then Install next to a mod from Thunderstore. "
                "It brings BepInEx in the build your game needs."
            ),
            "Start the game once: BepInEx sets itself up the first time, so this start takes longer.",
            (
                "If something is wrong: Turn the last mod off on the Installed page. The file "
                "BepInEx\\LogOutput.log in the game's folder says what went wrong."
            ),
        ],
    },
]


def _render_fallback_walkthrough_html(title: str, steps: list[str]) -> str:
    items = "".join(f"<li>{html.escape(step)}</li>" for step in steps)
    return (
        f"<details><summary><strong>Example Walkthrough: Modding {html.escape(title)}</strong></summary>"
        f'<ol class="step-list" style="margin-top:10px;">{items}</ol></details>'
    )


def get_mod_guides(adapter: str = "") -> list[dict[str, Any]]:
    """Return packaged modding walkthroughs for the requested adapter."""
    clean_adapter = (adapter or "").strip().lower()
    out: list[dict[str, Any]] = []
    for item in MOD_WALKTHROUGHS:
        if clean_adapter and clean_adapter not in ("all", "generic") and item["adapter"] != clean_adapter:
            continue
        steps_list = list(item["steps"])
        tpl_name = item.get("template_file") or ""
        out.append({
            "id": item["id"],
            "adapter": item["adapter"],
            "title": item["title"],
            "steps": steps_list,
            "template_html": (
                _render_fallback_walkthrough_html(str(item["title"]), steps_list) if tpl_name else ""
            ),
        })
    return out
