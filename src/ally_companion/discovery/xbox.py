"""Tell Xbox games apart from the add-ons and save folders stored beside them."""

from __future__ import annotations

# Costumes, soundtracks and other add-ons get their own folder next to the games. Their manifest names
# no application to start. A folder without a readable manifest is kept, so no game goes missing.
XBOX_ADDON_REMOTE_SNIPPET = r"""
import os

def ally_xbox_is_addon(folder):
    '''Return True for an Xbox folder that holds an add-on or saves rather than a game.'''
    content = os.path.join(folder, "Content")
    if os.path.basename(os.path.normpath(folder)).lower() == "gamesave" and not os.path.isdir(content):
        return True
    try:
        with open(os.path.join(content, "appxmanifest.xml"), "r", encoding="utf-8-sig", errors="replace") as fh:
            manifest = fh.read(1048576)
    except OSError:
        return False
    return "<Package" in manifest and "<Application " not in manifest
"""
