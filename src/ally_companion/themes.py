"""Themes: every look of the page comes from a few base colors.

``build`` turns base colors into the full set that the page uses. It moves colors that would be hard to read until they
reach the contrast asked for in the accessibility rules (WCAG AA), so a theme that someone makes stays readable too.
The page has no other colors: ``css`` writes the set into the variables at the top of ``ui.py``.
"""

from __future__ import annotations

import colorsys
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

_HEX = re.compile(r"#[0-9a-fA-F]{6}")
WHITE, BLACK = "#ffffff", "#000000"
TEXT, SMALL = 7.0, 4.5  # contrast for normal text, and the least that WCAG AA allows
DRAWN = 0.09  # how much accent color the drawing behind the page has
_STATUS = {
    "light": {"ok": "#117a37", "warn": "#9a6700", "danger": "#c62828"},
    "dark": {"ok": "#3fb950", "warn": "#d29922", "danger": "#f85149"},
}


# --- Colors ------------------------------------------------------------------------------------------------------


def clean_color(value: Any) -> str:
    """Return a color like #1a2b3c in small letters, or an empty string for anything else."""
    text = str(value or "").strip()
    return text.lower() if _HEX.fullmatch(text) else ""


def _parts(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def mix(one: str, other: str, share: float) -> str:
    """Return ``one`` with ``share`` (0 to 1) of ``other`` in it."""
    return "#" + "".join(f"{round(a + (b - a) * share):02x}" for a, b in zip(_parts(one), _parts(other), strict=True))


@lru_cache(maxsize=4096)
def brightness(color: str) -> float:
    linear = [c / 12.92 if (c := part / 255) <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for part in _parts(color)]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(one: str, other: str) -> float:
    low, high = sorted((brightness(one), brightness(other)))
    return (high + 0.05) / (low + 0.05)


def _worst(color: str, behind: Iterable[str]) -> float:
    return min(contrast(color, b) for b in behind)


def readable(color: str, behind: list[str], least: float, *, label_on: str = "") -> str:
    """Move a color towards black or white, as little as possible, until it can be read on every background.

    ``label_on`` is for small labels: they stand on that color with a little of their own color in it.
    """
    end = max((WHITE, BLACK), key=lambda c: _worst(c, behind))
    for step in range(101):
        moved = mix(color, end, step / 100)
        if _worst(moved, [*behind, mix(label_on, moved, 0.11)] if label_on else behind) >= least:
            return moved
    return end


# --- Building a theme --------------------------------------------------------------------------------------------


def build(base: dict[str, Any], *, accent: str = "") -> dict[str, str]:
    """Turn base colors (``bg`` and ``accent``, others are optional) into everything the page needs."""
    bg = clean_color(base.get("bg")) or WHITE
    wanted = clean_color(base.get("text"))
    dark = contrast(WHITE, bg) >= contrast(BLACK, bg)
    ink, paper = (WHITE, BLACK) if dark else (BLACK, WHITE)
    strong = bool(base.get("strong"))
    surface = clean_color(base.get("surface")) or (mix(bg, WHITE, 0.05) if dark else mix(bg, WHITE, 0.75))
    # A background halfway between light and dark, or a surface that is its opposite, leaves no readable text color.
    for _ in range(100):
        if _worst(ink, (bg, surface, mix(surface, ink, 0.07))) >= TEXT:
            break
        bg, surface = mix(bg, paper, 0.05), mix(surface, paper, 0.05)
    surface2 = clean_color(base.get("surface2")) or mix(surface, ink, 0.07)
    if _worst(ink, [surface2]) < TEXT:
        surface2 = mix(surface, ink, 0.07)
    plain = [bg, surface, surface2]
    text = readable(wanted or mix(ink, bg, 0.08), plain, 12.0 if strong else TEXT)
    border = clean_color(base.get("border")) or mix(surface, text, 0.17)
    if strong:
        border = readable(border, plain, SMALL)

    chosen = clean_color(accent)
    own = chosen or clean_color(base.get("accent")) or "#155eef"
    soft = ("" if chosen else clean_color(base.get("accent-soft"))) or mix(surface, own, 0.16)
    least = TEXT if strong else SMALL
    own = readable(own, [*plain, soft, mix(bg, own, DRAWN)], least)
    # Small text also stands on a chosen item and on the drawing behind the page.
    muted = readable(clean_color(base.get("muted")) or mix(text, surface, 0.34), [*plain, soft, mix(bg, own, DRAWN)], least)
    on_accent = max((WHITE, BLACK, mix(own, BLACK, 0.85)), key=lambda c: (contrast(c, own) >= SMALL, c not in (BLACK,), contrast(c, own)))
    built = {
        "scheme": "dark" if dark else "light", "bg": bg, "surface": surface, "surface-2": surface2, "border": border,
        "text": text, "muted": muted, "accent": own, "accent-soft": soft, "on-accent": on_accent,
    }
    for name, usual in _STATUS[built["scheme"]].items():
        color = clean_color(base.get(name)) or usual
        built[name] = readable(color, [*plain, soft], least, label_on=surface)
    return built


def counterpart(base: dict[str, Any]) -> dict[str, str]:
    """Return the light version of dark base colors, or the dark version of light ones, with the same tints."""
    built = build(base)
    levels = {"bg": 0.94, "surface": 0.985, "text": 0.13} if built["scheme"] == "dark" else {"bg": 0.08, "surface": 0.125, "text": 0.93}
    other = {"accent": built["accent"]}
    for key, level in levels.items():
        hue, _, strength = colorsys.rgb_to_hls(*(part / 255 for part in _parts(built[key])))
        other[key] = "#" + "".join(f"{round(part * 255):02x}" for part in colorsys.hls_to_rgb(hue, level, min(strength, 0.45)))
    return other


def phone_colors(base: dict[str, Any]) -> dict[str, str]:
    """Return the same colors under the names that the phone app uses."""
    c = build(base)
    behind = {name: mix(c["surface"], c[name], 0.11) for name in ("ok", "warn", "danger")}
    on_danger = max((WHITE, BLACK), key=lambda color: contrast(color, c["danger"]))
    return {
        "background": c["bg"], "surface": c["surface"], "surfaceElevated": c["surface-2"], "border": c["border"],
        "textPrimary": c["text"], "textSecondary": c["muted"],
        "accent": c["accent"], "accentMuted": c["accent-soft"], "onAccent": c["on-accent"],
        "success": c["ok"], "successBg": behind["ok"], "warning": c["warn"], "warningBg": behind["warn"],
        "danger": c["danger"], "dangerBg": behind["danger"], "onDanger": on_danger,
    }


@dataclass(frozen=True)
class Theme:
    id: str
    name: str
    group: str  # basic | calm | fun
    about: str
    light: dict[str, Any] | None = None
    dark: dict[str, Any] | None = None
    font: str = ""  # mono | serif | round
    corners: str = ""  # sharp | soft
    pattern: str = ""  # a quiet drawing behind the page, see _PATTERNS


def _c(bg: str, surface: str, text: str, accent: str, **more: Any) -> dict[str, Any]:
    return {"bg": bg, "surface": surface, "text": text, "accent": accent, **more}


THEMES: tuple[Theme, ...] = (
    # Basics
    Theme(
        "standard", "Standard", "basic", "Clear and blue, as the app has always looked.",
        _c("#f4f6fb", "#ffffff", "#131922", "#155eef", surface2="#edf1f7", border="#d3dbe6", muted="#4f5d72", **{"accent-soft": "#e8f0ff"}),
        _c("#0d1117", "#161b22", "#edf2f8", "#58a6ff", surface2="#1f2630", border="#30363d", muted="#9aa7b8", **{"accent-soft": "#16263d"}),
    ),
    Theme(
        "graphite", "Graphite", "basic", "Plain grays, nothing that distracts.",
        _c("#f3f3f3", "#ffffff", "#1c1c1c", "#4a4a4a"), _c("#141414", "#1e1e1e", "#ededed", "#c4c4c4"),
    ),
    Theme(
        "paper", "Paper", "basic", "Warm white like a book, easy on the eyes.",
        _c("#f6f1e7", "#fffdf8", "#2c261d", "#8a5a1c"), _c("#1c1813", "#27211a", "#efe6d8", "#dba65a"), font="serif",
    ),
    Theme(
        "true-black", "True Black", "basic", "Black pixels stay off on an OLED screen.",
        dark=_c("#000000", "#0a0a0a", "#f2f2f2", "#6cb2ff", surface2="#171717", border="#2b2b2b"),
    ),
    Theme(
        "high-contrast", "High Contrast", "basic", "The strongest text and lines, for bright sun or tired eyes.",
        _c("#ffffff", "#ffffff", "#000000", "#0033aa", surface2="#eeeeee", border="#000000", strong=True),
        _c("#000000", "#000000", "#ffffff", "#ffe100", surface2="#1a1a1a", border="#ffffff", strong=True),
    ),
    # Calm
    Theme(
        "forest", "Forest", "calm", "Moss, fern and pine.",
        _c("#eef4ec", "#fbfdf9", "#1b2a1d", "#2f7a3d"), _c("#0f1a13", "#17251b", "#e3efe3", "#7ccb83"),
    ),
    Theme(
        "ocean", "Ocean", "calm", "Shallow water by day, deep water at night.",
        _c("#eaf5f8", "#fafeff", "#0f2a35", "#0b7285"), _c("#071a24", "#0e2733", "#dff1f7", "#4fc9e0"),
    ),
    Theme(
        "sunset", "Sunset", "calm", "Orange sky, purple hills.",
        _c("#fff1e8", "#fffaf6", "#3a1f2b", "#c2410c"), _c("#1f1220", "#2c1a2d", "#fbe7de", "#ff9d66"),
    ),
    Theme(
        "lavender", "Lavender", "calm", "Soft purple.",
        _c("#f5f1fb", "#fefcff", "#2a2140", "#6d3fc4"), _c("#181326", "#221b35", "#ece6f9", "#b79bf5"), corners="soft",
    ),
    Theme(
        "blossom", "Blossom", "calm", "Cherry trees in spring.",
        _c("#fdf0f4", "#fffafc", "#3b1a28", "#b8346b"), _c("#23131b", "#301b26", "#fbe6ee", "#f58cb4"), corners="soft",
    ),
    Theme(
        "mint", "Mint", "calm", "Fresh and light.",
        _c("#ebf8f3", "#fbfffd", "#10302a", "#0f766e"), _c("#0b1d1a", "#122a26", "#def5ee", "#5ddcc0"),
    ),
    Theme(
        "frost", "Frost", "calm", "Cold northern blue-gray.",
        _c("#eceff4", "#f9fafc", "#2b3344", "#3f6796"), _c("#242a36", "#2e3542", "#e8edf5", "#8fc1d4"),
    ),
    Theme(
        "canyon", "Canyon", "calm", "Red rock and dust.",
        _c("#f8ede4", "#fffaf5", "#3c2318", "#a8421f"), _c("#21140e", "#2f1e16", "#f6e5d8", "#e98f5f"),
    ),
    Theme(
        "coffee", "Coffee", "calm", "With milk, or without.",
        _c("#f3ebe3", "#fdf9f5", "#33241a", "#7b4a2a"), _c("#1b1410", "#271d17", "#efe2d6", "#cfa07a"),
    ),
    Theme("deep-space", "Deep Space", "calm", "Far away and very quiet.",
        dark=_c("#070914", "#101425", "#e6e9f8", "#8ea2ff"), pattern="stars",
    ),
    # Fun
    Theme("synthwave", "Synthwave", "fun", "Neon pink, an endless grid, 1986.",
        dark=_c("#1a0b2e", "#261343", "#f7e9ff", "#ff5fd2", ok="#3df5c0", warn="#ffd166", danger="#ff6b81"), pattern="grid",
    ),
    Theme("neon-rain", "Neon Rain", "fun", "A wet street in a big city, long after midnight.",
        dark=_c("#0b0c10", "#15171e", "#f4f4e6", "#f5e642", ok="#2ce8d0", danger="#ff4d5e"), corners="sharp", pattern="rain",
    ),
    Theme("pocket", "Pocket", "fun", "Four shades of green, like a handheld from long ago.",
        light=_c("#c4cfa1", "#d3dcb5", "#1f2b10", "#38501c", ok="#24511c", warn="#5a4708", danger="#7a2314"),
        dark=_c("#141c0c", "#1f2b12", "#cfdca6", "#a9c25d"), font="mono", corners="sharp", pattern="pixels",
    ),
    Theme("terminal", "Terminal", "fun", "Green letters on a black screen.",
        dark=_c("#030a05", "#08130b", "#b8f7c5", "#3cf06d", ok="#3cf06d"), font="mono", corners="sharp", pattern="scanlines",
    ),
    Theme("amber", "Amber Terminal", "fun", "The other old computer screen.",
        dark=_c("#0d0700", "#180e02", "#ffd9a0", "#ffb000", warn="#ffd24a"), font="mono", corners="sharp", pattern="scanlines",
    ),
    Theme("arcade", "Arcade", "fun", "Insert coin.",
        dark=_c("#0a0a2a", "#14143d", "#f5f5ff", "#ffd400", ok="#39e75f", danger="#ff5252"), corners="sharp", pattern="pixels",
    ),
    Theme("card-table", "Card Table", "fun", "Green felt, red chips, one more hand.",
        dark=_c("#0f2f24", "#173d30", "#f3f0e3", "#ff8f80", warn="#ffc94d"), corners="soft", pattern="felt",
    ),
    Theme("cozy-farm", "Cozy Farm", "fun", "Wood, hay and a good harvest.",
        _c("#f3e3bf", "#fdf3da", "#43280f", "#2f6f2b"), _c("#1d2618", "#2a3522", "#f4e7c3", "#f0b84a"), font="round",
    ),
    Theme("torchlight", "Torchlight", "fun", "Stone walls and a small flame.",
        dark=_c("#15110e", "#211b17", "#f0e2cd", "#ff9a3c"), font="serif", pattern="felt",
    ),
    Theme("blueprint", "Blueprint", "fun", "White lines on blue paper.",
        dark=_c("#0d2f5e", "#123a71", "#f1f6ff", "#9fd0ff"), font="mono", corners="sharp", pattern="grid",
    ),
    Theme("bubblegum", "Bubblegum", "fun", "Loud, pink and turquoise.",
        _c("#ffe3f3", "#fff7fc", "#3d1033", "#c01883", ok="#0b7568"), _c("#2a0d2b", "#3a153b", "#ffe6f7", "#ff86d0", ok="#4fe3cf"),
        font="round", corners="soft",
    ),
    Theme("comic", "Comic", "fun", "Thick lines and bright paper.",
        _c("#fff6cf", "#ffffff", "#14110a", "#c81e1e", border="#14110a"), _c("#15152b", "#20203c", "#fff8e0", "#ffcf3f", border="#fff8e0"),
        font="round", pattern="dots",
    ),
    Theme("pumpkin", "Pumpkin", "fun", "A little spooky.",
        dark=_c("#160d1c", "#22152b", "#f9e9d6", "#ff8c1a", ok="#8fd14f"), pattern="stars",
    ),
    Theme("snow-day", "Snow Day", "fun", "Fir trees, red mittens, no school.",
        _c("#eef5f2", "#fcfffe", "#17302a", "#b3202e", ok="#17693f"), _c("#0c211c", "#133029", "#eef9f4", "#ff8a8a", ok="#6fdc9a"),
        pattern="stars",
    ),
)
_BY_ID = {theme.id: theme for theme in THEMES}

ACCENTS: tuple[tuple[str, str], ...] = (
    ("Blue", "#2f6fed"), ("Turquoise", "#0e8a94"), ("Green", "#2e8540"), ("Lime", "#6a8a00"), ("Yellow", "#d9a400"),
    ("Orange", "#d9620f"), ("Red", "#cf2e2e"), ("Pink", "#cf2f86"), ("Purple", "#7a45d1"), ("Gray", "#66707d"),
)

# --- What a person chose -----------------------------------------------------------------------------------------

BRIGHTNESS = ("auto", "light", "dark")
TEXT_SIZES = (90, 100, 110, 125, 150)
SPACING = {"compact": ("40px", 0.8), "normal": ("48px", 1.0), "roomy": ("56px", 1.3)}
CORNERS = {"": "14px", "sharp": "3px", "soft": "22px"}
FONTS = {
    "": "system-ui, -apple-system, Segoe UI, Roboto, sans-serif",
    "mono": "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
    "serif": "ui-serif, Charter, Georgia, Cambria, serif",
    "round": "ui-rounded, 'Arial Rounded MT Bold', 'Segoe UI Variable Text', 'Segoe UI', system-ui, sans-serif",
}
TABS = ("overview", "storage", "saves", "playtime", "mods", "emulation", "streaming", "safety", "help")
_OWN_COLORS = ("bg", "surface", "text", "accent", "ok", "warn", "danger")
MAX_OWN_THEMES = 24


def _one_of(value: Any, allowed: Iterable[str], usual: str) -> str:
    return value if isinstance(value, str) and value in allowed else usual


def _own_theme(raw: Any) -> dict[str, Any] | None:
    """Check one home-made theme, also one from a file or a friend's code. Only known fields with safe values stay."""
    if not isinstance(raw, dict):
        return None
    name = " ".join("".join(c for c in str(raw.get("name") or "") if c.isprintable()).split())[:40]
    colors = {key: clean_color(raw.get(key)) for key in _OWN_COLORS}
    ident = str(raw.get("id") or "")
    if not name or not colors["bg"] or not colors["accent"] or not re.fullmatch(r"own-[a-z0-9]{1,16}", ident):
        return None
    look = {
        "font": _one_of(raw.get("font"), FONTS, ""),
        "corners": _one_of(raw.get("corners"), CORNERS, ""),
        "pattern": _one_of(raw.get("pattern"), _PATTERNS, ""),
    }
    return {"id": ident, "name": name, **{k: v for k, v in colors.items() if v}, **{k: v for k, v in look.items() if v}, **({"both": True} if raw.get("both") is True else {})}


def clean_appearance(raw: Any) -> dict[str, Any]:
    """Return a complete choice. Anything unknown or unsafe becomes the standard, so a page can always be drawn."""
    raw = raw if isinstance(raw, dict) else {}
    own: dict[str, dict[str, Any]] = {}
    for item in raw["own_themes"] if isinstance(raw.get("own_themes"), list) else []:
        checked = _own_theme(item)
        if checked and len(own) < MAX_OWN_THEMES:
            own[checked["id"]] = checked
    order = [t for t in raw["tab_order"] if t in TABS] if isinstance(raw.get("tab_order"), list) else []
    order = list(dict.fromkeys(order))
    for at, tab in enumerate(TABS if order else ()):
        if tab not in order:  # a page from a newer version of the app stands behind the one it usually follows
            order.insert(order.index(TABS[at - 1]) + 1 if at else len(order), tab)
    size = raw.get("text_size")
    return {
        "theme": _one_of(raw.get("theme"), {**_BY_ID, **own}, "standard"),
        "brightness": _one_of(raw.get("brightness"), BRIGHTNESS, "auto"),
        "accent": clean_color(raw.get("accent")),
        "text_size": size if isinstance(size, int) and size in TEXT_SIZES else 100,
        "spacing": _one_of(raw.get("spacing"), SPACING, "normal"),
        "decorations": raw.get("decorations") is not False,
        "start_tab": _one_of(raw.get("start_tab"), TABS, "overview"),
        "tab_order": order,
        "own_themes": list(own.values()),
    }


def find_theme(choice: dict[str, Any]) -> Theme:
    """Return the chosen theme. A home-made one becomes a theme like any other."""
    for own in choice["own_themes"]:
        if own["id"] == choice["theme"]:
            return own_as_theme(own)
    return _BY_ID.get(choice["theme"], THEMES[0])


def own_as_theme(own: dict[str, Any]) -> Theme:
    looks = {build(own)["scheme"]: own}
    if own.get("both"):
        looks["light" if "dark" in looks else "dark"] = counterpart(own)
    look = {key: str(own.get(key) or "") for key in ("font", "corners", "pattern")}
    return Theme(own["id"], own["name"], "own", "", **looks, **look)


# --- Writing it for the page -------------------------------------------------------------------------------------

# Drawn from the theme's own colors and so faint that text on top stays readable. They never move.
_FAINT = f"color-mix(in srgb, var(--accent) {DRAWN:.0%}, transparent)"
_DOT = "color-mix(in srgb, var(--text) 30%, transparent)"
_PATTERNS = {
    "": "",
    "grid": f"linear-gradient({_FAINT} 1px, transparent 1px) 0 0 / 32px 32px, linear-gradient(90deg, {_FAINT} 1px, transparent 1px) 0 0 / 32px 32px",
    "dots": f"radial-gradient({_FAINT} 18%, transparent 19%) 0 0 / 16px 16px",
    "pixels": f"conic-gradient({_FAINT} 25%, transparent 0 50%, {_FAINT} 0 75%, transparent 0) 0 0 / 12px 12px",
    "scanlines": f"repeating-linear-gradient({_FAINT} 0 1px, transparent 1px 4px)",
    "rain": f"repeating-linear-gradient(102deg, transparent 0 26px, {_FAINT} 26px 27px)",
    "felt": f"repeating-linear-gradient(45deg, {_FAINT} 0 1px, transparent 1px 5px), repeating-linear-gradient(-45deg, {_FAINT} 0 1px, transparent 1px 5px)",
    "stars": (
        f"radial-gradient(circle at 20px 30px, {_DOT} 1px, transparent 2px) 0 0 / 240px 200px,"
        f" radial-gradient(circle at 90px 110px, {_DOT} 1.5px, transparent 2.5px) 0 0 / 240px 200px,"
        f" radial-gradient(circle at 150px 60px, {_DOT} 1px, transparent 2px) 0 0 / 310px 260px,"
        f" radial-gradient(circle at 200px 170px, {_DOT} 1.5px, transparent 2.5px) 0 0 / 370px 290px"
    ),
}
PATTERN_NAMES = tuple(_PATTERNS)


def _variables(colors: dict[str, str]) -> str:
    return " ".join([f"color-scheme: {colors['scheme']};", *(f"--{k}: {v};" for k, v in colors.items() if k != "scheme")])


def _light_and_dark(theme: Theme) -> tuple[dict[str, Any], dict[str, Any]]:
    light, dark = theme.light or theme.dark, theme.dark or theme.light
    assert light is not None and dark is not None
    return light, dark


def backgrounds(choice: dict[str, Any]) -> tuple[str, str]:
    """Return the page's background on a light and on a dark computer, for what is shown before the page is there."""
    light, dark = _light_and_dark(find_theme(choice))
    if choice["brightness"] != "auto":
        light = dark = dark if choice["brightness"] == "dark" else light
    return build(light, accent=choice["accent"])["bg"], build(dark, accent=choice["accent"])["bg"]


def css(choice: dict[str, Any]) -> str:
    """Return the style rules for a cleaned choice. Every value in them comes from this file or was checked by it."""
    theme, accent = find_theme(choice), choice["accent"]
    light, dark = _light_and_dark(theme)
    first = dark if choice["brightness"] == "dark" else light
    rules = [f":root {{ {_variables(build(first, accent=accent))} }}"]
    if choice["brightness"] == "auto" and light is not dark:
        rules.append(f"@media (prefers-color-scheme: dark) {{ :root {{ {_variables(build(dark, accent=accent))} }} }}")
    tap, room = SPACING[choice["spacing"]]
    rules.append(
        f":root {{ --radius: {CORNERS[theme.corners]}; --radius-small: calc(var(--radius) * 0.72); --tap-target: {tap}; --room: {room};"
        f" --font: {FONTS[theme.font]}; font-size: {choice['text_size']}%; }}"
    )
    if choice["decorations"] and _PATTERNS[theme.pattern]:
        rules.append(f":root {{ --drawing: {_PATTERNS[theme.pattern]}; }}")
        rules.append("@media (forced-colors: active) { :root { --drawing: none; } }")
    return "\n".join(rules)


def describe_appearance(choice: dict[str, Any], *, with_themes: bool = False) -> dict[str, Any]:
    """Return what the page needs to show a cleaned choice, and which of someone's own colors had to move."""
    theme = find_theme(choice)
    own = next((own for own in choice["own_themes"] if own["id"] == theme.id), None)
    built = build(own, accent=choice["accent"]) if own else {}
    shown = {
        "appearance": choice,
        "css": css(choice),
        "only": "" if theme.light and theme.dark else "light" if theme.light else "dark",
        "moved": [k for k in _OWN_COLORS if own and own.get(k) and built[k] != own[k] and not (k == "accent" and choice["accent"])],
    }
    if with_themes:
        shown |= {"themes": gallery(choice["own_themes"]), "accents": [{"name": n, "color": c} for n, c in ACCENTS]}
    return shown


def gallery(own_themes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return every theme with the colors its small picture needs."""
    shown = []
    for theme in (*THEMES, *(own_as_theme(own) for own in own_themes)):
        looks = {kind: build(base) for kind, base in (("light", theme.light), ("dark", theme.dark)) if base}
        shown.append({
            "id": theme.id, "name": theme.name, "group": theme.group, "about": theme.about, "looks": looks,
            "corners": CORNERS[theme.corners], "font": FONTS[theme.font],
        })
    return shown
