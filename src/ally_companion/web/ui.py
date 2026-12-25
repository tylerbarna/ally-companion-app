"""Calm, driver-safe HTML/CSS/JS Web Console interface for Ally Companion."""

from __future__ import annotations

import base64
import functools
import html
import json
from typing import Any

from ..guides import get_help_reference, get_mod_guides
from ..guides.emudeck import render_emudeck_steps, render_emulator_table
from ..macos_app import generate_icon_png
from ..themes import clean_appearance, css
from ..updates import GUIDE_PAGE, PAIR_PAGE
from .icons import icon_css


def _render_help_html() -> str:
    sections = get_help_reference()
    parts: list[str] = []
    for s_idx, sec in enumerate(sections):
        sec_title = html.escape(str(sec.get("title") or ""), quote=True)
        sec_summary = html.escape(str(sec.get("summary") or ""), quote=True)
        items_html: list[str] = []
        for i_idx, item in enumerate(sec.get("items") or []):
            q = html.escape(str(item.get("question") or ""), quote=True)
            a = html.escape(str(item.get("answer") or ""), quote=True)
            open_attr = " open" if (s_idx == 0 and i_idx == 0) else ""
            items_html.append(
                f'<details name="help-{s_idx}"{open_attr}>'
                f"<summary>{q}</summary>"
                f'<p class="muted" style="margin:8px 0 0; white-space:pre-line;">{a}</p>'
                "</details>"
            )
        joined_items = "\n".join(items_html)
        parts.append(
            '<article class="card">'
            f"<h2>{sec_title}</h2>"
            f'<p class="muted" style="margin-top:0;">{sec_summary}</p>'
            f"{joined_items}"
            "</article>"
        )
    return "\n".join(parts)


_CONSOLE_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>Ally Companion</title>
<link rel="icon" type="image/png" sizes="256x256" href="__APP_ICON__">
<style>
__ICON_CSS__
</style>
<style id="themeStyle">__THEME_CSS__</style>
<style>
  /* Every color comes from the theme in themeStyle, which themes.py writes. */
  :root { accent-color: var(--accent); }
  *, *::before, *::after { box-sizing: border-box; }
  [hidden] { display: none !important; }
  .name-btn {
    background: none; border: 0; padding: 4px 0; margin: 0; font: inherit; font-weight: 700; color: inherit;
    text-align: start; cursor: pointer; text-decoration: underline dotted; text-underline-offset: 4px;
  }
  .name-btn:hover { color: var(--accent); }
  .cover {
    flex: none; display: inline-grid; place-items: center; inline-size: 68px; block-size: 32px; overflow: hidden;
    border-radius: 6px; background: var(--surface-2); color: var(--muted); font-size: 0.85rem; font-weight: 700;
  }
  .cover img { display: block; inline-size: 100%; block-size: 32px; object-fit: contain; }
  #emuGames .cover { inline-size: 52px; block-size: 44px; }
  #emuGames .cover img { block-size: 44px; }
  .with-cover { display: flex; align-items: center; gap: 12px; }
  .game-select-btn .cover { inline-size: 52px; block-size: 26px; }
  .game-select-btn .cover img { block-size: 26px; }
  #gamesBody td:nth-child(n + 2), #gamesBody .pill { white-space: nowrap; }
  #gamesBody td .row { flex-wrap: nowrap; }
  #gamesBody input[type="checkbox"] { flex: none; }
  @media (max-width: 640px) { #gameFilters > .inline-select { flex: 1 1 140px; min-inline-size: 0; } #gameFilters > input { flex: 1 1 100%; max-inline-size: none !important; } }
  #gamesHead th { padding-block: 4px; }
  #playniteBody fieldset { margin: 0; padding: 12px 14px; border: 1px solid var(--border); border-radius: var(--radius-small); }
  #playniteBody legend { padding-inline: 6px; font-weight: 700; }
  .sort-btn { background: none; border: 0; padding: 6px 0; margin: 0; font: inherit; color: inherit; cursor: pointer; white-space: nowrap; }
  .sort-btn:hover { color: var(--accent); }
  .sort-btn::after { content: "\2195"; opacity: 0.4; margin-inline-start: 5px; }
  th[aria-sort] .sort-btn::after { opacity: 1; }
  th[aria-sort="ascending"] .sort-btn::after { content: "\2191"; }
  th[aria-sort="descending"] .sort-btn::after { content: "\2193"; }
  .game-info-picture { display: block; max-inline-size: 100%; max-block-size: 260px; border-radius: var(--radius-small); margin-inline: auto; }
  .game-info-facts { display: grid; grid-template-columns: max-content 1fr; gap: 6px 16px; margin: 0; }
  .game-info-facts dt { color: var(--muted); }
  .game-info-facts dd { margin: 0; }
  html { scroll-padding-top: 84px; }
  body {
    margin: 0;
    font-family: var(--font);
    background: var(--drawing, none), var(--bg);
    color: var(--text);
    line-height: 1.5;
    overflow-wrap: break-word;
  }
  h1, h2, h3 { text-wrap: balance; }
  p, li { text-wrap: pretty; }
  :where(a, code) { overflow-wrap: anywhere; }
  pre, code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.88rem;
  }

  :where(button, select, textarea, input:not([type="checkbox"], [type="radio"]), .btn) {
    font-family: inherit;
    min-block-size: var(--tap-target);
    min-inline-size: var(--tap-target);
  }
  label.check-label {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    min-block-size: var(--tap-target);
    cursor: pointer;
    font-weight: 500;
  }
  label.check-label input:not(.switch-input) {
    inline-size: 20px;
    block-size: 20px;
  }

  /* Accessible Switch Controls (native HTML switch + styled cross-browser track) */
  label.switch-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    min-block-size: var(--tap-target);
    padding: 8px 0;
    border-bottom: 1px solid var(--border);
    cursor: pointer;
  }
  label.switch-row:last-child { border-bottom: none; }
  label.switch-row.is-disabled { opacity: 0.72; cursor: not-allowed; }
  input[type="checkbox"].switch-input {
    appearance: none;
    -webkit-appearance: none;
    position: relative;
    inline-size: 48px;
    block-size: 28px;
    flex-shrink: 0;
    margin: 0;
    border-radius: 999px;
    border: 2px solid var(--border);
    background: var(--surface-2);
    cursor: pointer;
  }
  input[type="checkbox"].switch-input::before {
    content: "";
    position: absolute;
    inset-block-start: 3px;
    inset-inline-start: 3px;
    inline-size: 18px;
    block-size: 18px;
    border-radius: 50%;
    background: var(--muted);
  }
  input[type="checkbox"].switch-input:checked {
    background: var(--accent);
    border-color: var(--accent);
  }
  input[type="checkbox"].switch-input:checked::before {
    transform: translateX(20px);
    background: var(--on-accent);
  }
  input[type="checkbox"].switch-input:disabled {
    cursor: not-allowed;
    opacity: 0.55;
  }
  @media (prefers-reduced-motion: no-preference) {
    input[type="checkbox"].switch-input,
    input[type="checkbox"].switch-input::before {
      transition: background-color 0.18s ease, border-color 0.18s ease, transform 0.18s ease;
    }
  }
  @media (forced-colors: active) {
    input[type="checkbox"].switch-input:checked::before {
      background: HighlightText;
    }
  }

  .topbar {
    position: sticky;
    top: 0;
    z-index: 20;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 10px 20px;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }
  .brand {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    font-weight: 700;
    font-size: 1.12rem;
  }
  .pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 11px;
    border-radius: 999px;
    font-size: 0.83rem;
    font-weight: 600;
    background: var(--surface-2);
    border: 1px solid var(--border);
  }
  .pill.ok {
    color: var(--ok);
    border-color: color-mix(in srgb, var(--ok) 40%, var(--border));
    background: color-mix(in srgb, var(--ok) 11%, var(--surface));
  }
  .pill.warn {
    color: var(--warn);
    border-color: color-mix(in srgb, var(--warn) 40%, var(--border));
    background: color-mix(in srgb, var(--warn) 11%, var(--surface));
  }
  .pill.danger {
    color: var(--danger);
    border-color: color-mix(in srgb, var(--danger) 40%, var(--border));
    background: color-mix(in srgb, var(--danger) 11%, var(--surface));
  }
  .pill.accent { color: var(--accent); background: var(--accent-soft); }

  .nav-wrap {
    max-width: 1280px;
    margin: 0 auto;
    padding: 12px 20px 0;
  }
  .nav {
    display: flex;
    flex-wrap: nowrap;
    gap: 6px;
    overflow-x: auto;
    scroll-snap-type: inline proximity;
    padding-bottom: 4px;
    scrollbar-width: thin;
  }
  .nav button[role="tab"] {
    position: relative;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    flex: none;
    scroll-snap-align: start;
    background: var(--surface);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
    padding: 10px 13px;
    font-weight: 600;
    font-size: 0.94rem;
    cursor: pointer;
  }
  .nav button[role="tab"][aria-selected="true"] {
    color: var(--accent);
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .nav button[role="tab"][aria-selected="true"]::after {
    content: "";
    position: absolute;
    inset: auto 10px 3px;
    border-block-end: 3px solid var(--accent);
    border-radius: 2px;
  }

  /* All pages next to each other, also in a window that is not full width. */
  @media (max-width: 1260px) { .nav { gap: 4px; } .nav button[role="tab"] { gap: 6px; padding-inline: 10px; font-size: 0.88rem; } }

  main {
    max-width: 1280px;
    margin: 0 auto;
    padding: 16px 20px 56px;
  }
  .panel-inner { display: grid; gap: calc(16px * var(--room)); }
  .grid {
    display: grid;
    gap: calc(16px * var(--room));
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 310px), 1fr));
  }
  /* Playtime. One measure, so one color: the accent, which every theme keeps readable on its cards. */
  .play-filters { display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: end; padding-block: 14px; }
  .play-filters > select { inline-size: auto; flex: 0 1 200px; }
  .play-filters .field input { inline-size: auto; }
  #playCharts { transition: opacity 0.15s ease; }
  #playCharts[aria-busy="true"] { opacity: 0.55; }
  .play-figures { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 230px), 1fr)); gap: 18px 22px; margin: 0; }
  .play-figures > div { display: grid; align-content: start; }
  .play-figures dt { color: var(--muted); font-size: 0.85rem; }
  .play-figures dd { margin: 0; font-size: 1.35rem; font-weight: 700; line-height: 1.3; overflow-wrap: anywhere; }
  .play-figures > div:first-child dd { font-size: 2rem; line-height: 1.1; }
  .play-figures small { color: var(--muted); font-size: 0.85rem; }
  .play-wide { grid-template-columns: repeat(auto-fit, minmax(min(100%, 440px), 1fr)); }
  .play-title { margin: 0 0 2px; }
  .play-about { margin: 0 0 14px; }
  .play-title:has(+ [hidden]) { margin-block-end: 16px; }
  .play-plot { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 6px 8px; font-size: 0.78rem; color: var(--muted); }
  .play-axis { display: flex; flex-direction: column-reverse; justify-content: space-between; margin-block: -0.75em; text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .play-bars { position: relative; display: flex; block-size: 170px; }
  .play-lines { position: absolute; inset: 0; display: flex; flex-direction: column; justify-content: space-between; pointer-events: none; }
  .play-lines i { block-size: 1px; background: var(--border); }
  .play-col { position: relative; flex: 1 1 0; min-inline-size: 0; border-radius: 4px; }
  .play-col i {
    position: absolute; inset: auto 1px 0; margin-inline: auto; max-inline-size: 24px; block-size: var(--v);
    border-radius: 4px 4px 0 0; background: var(--accent);
  }
  .play-col.some i { min-block-size: 2px; }
  .play-col:hover, .play-cell:hover { background: color-mix(in srgb, var(--text) 9%, transparent); }
  .play-ticks { grid-column: 2; display: flex; }
  .play-ticks span { flex: 1 1 0; min-inline-size: 0; display: flex; justify-content: center; text-align: center; white-space: nowrap; }
  .play-ticks.words span { white-space: normal; padding-inline: 2px; line-height: 1.25; }
  .play-heat { display: grid; grid-template-columns: auto repeat(24, minmax(0, 1fr)); gap: 2px; font-size: 0.78rem; color: var(--muted); align-items: center; }
  .play-heat > b { font-weight: 400; padding-inline-end: 6px; }
  .play-heat > small { grid-column: span 6; font-size: inherit; }
  .play-cell { block-size: 24px; border-radius: 4px; background: var(--surface-2); overflow: hidden; }
  .play-cell i { display: block; block-size: 100%; background: var(--accent); opacity: var(--v); }
  .play-scale { display: flex; align-items: center; justify-content: flex-end; gap: 3px; margin-block-start: 10px; font-size: 0.78rem; color: var(--muted); }
  .play-scale .play-cell { inline-size: 18px; block-size: 12px; }
  .play-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; }
  .play-list > li { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 0 12px; align-items: center; }
  .play-list .cover { grid-row: span 2; inline-size: 52px; block-size: 34px; }
  .play-list .name-btn { min-block-size: 0; overflow-wrap: anywhere; }
  .play-list li > span:last-of-type { font-variant-numeric: tabular-nums; }
  .play-track { grid-column: 2 / -1; block-size: 10px; }
  .play-track i { display: block; block-size: 100%; inline-size: max(2px, var(--v)); border-radius: 0 4px 4px 0; background: var(--accent); }
  .play-list li:hover .play-track i, .play-col:hover i, .play-col:focus-visible i { background: color-mix(in srgb, var(--accent) 78%, var(--text)); }
  .play-whens { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 310px), 1fr)); gap: 14px 48px; }
  .play-when { display: grid; align-content: start; grid-template-columns: max-content minmax(0, 1fr) max-content; gap: 6px 14px; margin: 0; align-items: baseline; }
  .play-when dt { color: var(--muted); }
  .play-when dd { margin: 0; overflow-wrap: anywhere; }
  .play-when dd:nth-of-type(even) { color: var(--muted); font-variant-numeric: tabular-nums; text-align: end; }
  .card .play-table { margin-block-start: 14px; padding: 0; border: 0; background: none; }
  .play-table > summary { color: var(--muted); font-size: 0.88rem; font-weight: 400; }
  .play-table .table-wrapper { max-block-size: 320px; overflow-y: auto; margin-block-start: 8px; }
  .play-table table { min-inline-size: 0; }
  .play-table :is(th, td) { padding: 7px 12px; white-space: nowrap; }
  .play-table tbody th { white-space: normal; min-inline-size: 9ch; }
  :is(.play-col, .play-cell):focus-visible { outline: 3px solid var(--accent); outline-offset: 1px; }
  #playTip {
    position: fixed; z-index: 60; inset: 0 auto auto 0; display: grid; max-inline-size: 260px; padding: 8px 11px; pointer-events: none;
    border: 1px solid var(--border); border-radius: var(--radius-small); background: var(--surface); color: var(--text);
    box-shadow: 0 6px 20px rgb(0 0 0 / 0.25); font-size: 0.86rem; line-height: 1.4;
  }
  #playTip span { color: var(--muted); }
  @media (prefers-reduced-motion: no-preference) { .play-col i { transition: block-size 0.25s ease; } .play-track i { transition: inline-size 0.25s ease; } }
  @media (max-width: 640px) { .play-figures { grid-template-columns: repeat(2, minmax(0, 1fr)); } .play-figures > div:first-child { grid-column: 1 / -1; } .play-heat { gap: 1px; } .play-cell { border-radius: 2px; } .play-filters > select { flex: 1 1 130px; } }
  @media (forced-colors: active) {
    .play-col i, .play-track i, .play-cell i { background: CanvasText; forced-color-adjust: none; }
    .play-lines i { background: GrayText; }
    .play-cell { border: 1px solid GrayText; }
  }

  /* Mods workspace */
  .mods-layout {
    display: grid;
    grid-template-columns: 264px minmax(0, 1fr);
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    min-block-size: min(620px, calc(100vh - 230px));
  }
  .mods-games {
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding: 16px 12px;
    border-inline-end: 1px solid var(--border);
    min-inline-size: 0;
  }
  .mods-games h2 { margin: 0; padding-inline: 6px; font-size: 1rem; }
  .mods-game-list {
    display: flex;
    flex-direction: column;
    gap: 2px;
    max-block-size: max(420px, calc(100vh - 330px));
    overflow-y: auto;
  }
  .mods-game-list > * { flex: none; }
  .mods-group { margin: 10px 6px 4px; font-size: 0.8rem; font-weight: 600; color: var(--muted); }
  .mods-group:first-child { margin-block-start: 0; }
  .game-select-btn {
    display: flex;
    align-items: center;
    gap: 10px;
    inline-size: 100%;
    padding: 9px 12px;
    text-align: start;
    font: inherit;
    color: var(--text);
    background: transparent;
    border: 0;
    border-radius: var(--radius-small);
    cursor: pointer;
  }
  .game-select-btn:hover { background: var(--surface-2); }
  .game-select-btn strong { display: block; font-weight: 600; }
  .game-select-btn .muted { font-size: 0.8rem; }
  .game-select-btn[aria-current="true"] { background: var(--accent-soft); color: var(--accent); }
  .mods-games-foot { margin-block-start: auto; display: grid; gap: 6px; }
  .mods-games-foot details { border: 0; padding: 0 6px; background: transparent; }
  .mods-games-foot summary { font-size: 0.86rem; color: var(--muted); }
  .mods-main { display: flex; flex-direction: column; min-inline-size: 0; }
  .mods-head {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
    padding: 16px 20px 12px;
  }
  .mods-head > div:first-child { flex: 1 1 260px; min-inline-size: 0; }
  .mods-head h2 { margin: 0; font-size: 1.3rem; }
  .mods-head .muted { font-size: 0.86rem; }
  .mods-views { display: flex; gap: 22px; padding-inline: 20px; border-block-end: 1px solid var(--border); overflow-x: auto; }
  .mods-views button {
    flex: none;
    min-inline-size: 0;
    padding: 0 1px;
    font: inherit;
    font-weight: 600;
    font-size: 0.93rem;
    color: var(--muted);
    background: transparent;
    border: 0;
    border-block-end: 3px solid transparent;
    border-block-start: 3px solid transparent;
    cursor: pointer;
  }
  .mods-views button:hover { color: var(--text); }
  .mods-views button[aria-current="true"] { color: var(--text); border-block-end-color: var(--accent); }
  .mods-view { padding: 16px 20px 20px; display: grid; gap: 14px; align-content: start; flex: 1; }
  .mods-main.is-dropping .mods-view { outline: 2px dashed var(--accent); outline-offset: -8px; background: var(--accent-soft); }
  .mod-list { display: grid; }
  .mod-row {
    display: flex;
    gap: 14px;
    align-items: center;
    padding: 8px 4px;
    border-block-end: 1px solid var(--border);
  }
  .mod-row:last-child { border-block-end: 0; }
  .mod-row > .grow { flex: 1; min-inline-size: 0; }
  .mod-row.is-off strong { color: var(--muted); font-weight: 500; }
  .mod-row .muted { font-size: 0.84rem; }
  @media (max-width: 640px) {
    #nexusLinksList .mod-row { flex-wrap: wrap; }
    #nexusLinksList .grow { flex-basis: 100%; }
  }
  .mods-empty { display: grid; gap: 10px; justify-items: center; text-align: center; padding: 48px 16px; margin: auto; max-inline-size: 460px; }
  .mods-empty h3 { margin: 0; font-size: 1.08rem; }
  .mods-empty p { margin: 0; }
  .mods-guide { margin: 0; padding: 0; list-style: none; counter-reset: step; display: grid; gap: 16px; max-inline-size: 72ch; }
  .mods-guide li { counter-increment: step; display: grid; grid-template-columns: 30px 1fr; gap: 12px; }
  .mods-guide li::before {
    content: counter(step);
    inline-size: 28px;
    block-size: 28px;
    display: grid;
    place-items: center;
    border-radius: 50%;
    font-size: 0.85rem;
    font-weight: 700;
    color: var(--accent);
    background: var(--accent-soft);
  }
  .mods-guide li > div { min-inline-size: 0; }
  .mods-guide code { overflow-wrap: anywhere; }
  .mods-guide a { color: var(--accent); }
  .mods-subhead { margin: 0; font-size: 1rem; }
  .menu { position: relative; border: 0; padding: 0; background: transparent; }
  .menu > summary { list-style: none; min-block-size: var(--tap-target); padding: 0; }
  .menu > summary::-webkit-details-marker { display: none; }
  .menu-items {
    position: absolute;
    inset-block-start: calc(100% + 6px);
    inset-inline-end: 0;
    z-index: 10;
    display: grid;
    min-inline-size: 230px;
    padding: 6px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.28);
  }
  .menu-items button { justify-content: start; border: 0; background: transparent; }
  .menu-items button:hover { background: var(--surface-2); }
  @media (max-width: 880px) {
    .mods-layout { grid-template-columns: minmax(0, 1fr); }
    .mods-games { border-inline-end: 0; border-block-end: 1px solid var(--border); }
    .mods-game-list { flex-direction: row; overflow: auto hidden; }
    .mods-group { align-self: center; flex: none; margin: 0 6px; }
    .game-select-btn { inline-size: auto; flex: none; }
  }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: calc(18px * var(--room));
    min-inline-size: 0;
  }
  .card h2, .card h3 { margin: 0 0 10px; font-size: 1.08rem; }
  .muted { color: var(--muted); font-size: 0.92rem; }
  .btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    border-radius: var(--radius-small);
    padding: 10px 15px;
    font-weight: 600;
    font-size: 0.92rem;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
    cursor: pointer;
    text-decoration: none;
    font-family: inherit;
  }
  .btn.primary { background: var(--accent); color: var(--on-accent); border-color: var(--accent); }
  .btn.danger { color: var(--danger); border-color: var(--danger); background: transparent; }
  .btn.ghost { background: transparent; border-color: transparent; color: var(--muted); }
  .btn.ghost:hover { background: var(--surface-2); color: var(--text); }
  .btn.compact { min-block-size: var(--tap-target); padding: 8px 13px; font-size: 0.88rem; }
  .btn.filter-pill[aria-pressed="true"] {
    color: var(--accent);
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .btn:disabled { opacity: 0.58; cursor: not-allowed; }
  :where(.btn, button, input, select, textarea, summary, .table-wrapper):focus-visible {
    outline: 3px solid var(--accent);
    outline-offset: 2px;
  }

  .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .row-between { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; }
  .stack { display: grid; gap: calc(12px * var(--room)); }

  /* Feature Setup Card (progressive enable state) */
  .feature-setup-card {
    max-width: 760px;
    margin: 12px auto;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 26px;
    display: grid;
    gap: 16px;
  }
  .prereq-grid {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .spinner {
    display: inline-block;
    inline-size: 16px;
    block-size: 16px;
    border: 2px solid currentColor;
    border-inline-end-color: transparent;
    border-radius: 50%;
    animation: ally-spin 0.75s linear infinite;
  }
  @keyframes ally-spin { to { transform: rotate(360deg); } }
  /* An icon turns only while the app is really working. */
  .btn[aria-busy="true"]::before { --icon: var(--icon-busy); animation: ally-spin 0.9s linear infinite; }
  .btn[aria-busy="true"]:disabled { opacity: 1; cursor: progress; }
  .btn.done::before { --icon: var(--icon-done); }
  .btn.problem::before { --icon: var(--icon-problem); }
  .btn:has(.spinner)::before { display: none; }
  @media (prefers-reduced-motion: reduce) {
    .btn[aria-busy="true"]::before { animation: ally-breathe 1.6s ease-in-out infinite; }
  }
  @keyframes ally-breathe { 50% { opacity: 0.25; } }

  /* Grey lines where an answer will appear. */
  .waiting { display: grid; gap: 12px; inline-size: 100%; }
  .waiting i { display: block; block-size: 0.8em; border-radius: var(--radius-small); background: var(--surface-2); }
  .waiting i:nth-of-type(3n + 2) { inline-size: 82%; }
  @media (forced-colors: active) { .waiting i { background: GrayText; } }
  .waiting i:nth-of-type(3n) { inline-size: 64%; }

  /* Short, and only for people who have not turned motion off in their system. */
  @media (prefers-reduced-motion: no-preference) {
    main > section[role="tabpanel"], .banner { animation: ally-arrive 0.18s ease-out; }
    dialog[open] { animation: ally-open 0.16s ease-out; }
    dialog[open]::backdrop { animation: ally-fade 0.16s ease-out; }
    .btn, .nav button[role="tab"] { transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease, scale 0.08s ease; }
    .btn:not(:disabled):active, .nav button[role="tab"]:active { scale: 0.97; }
    .btn.done::before, .btn.problem::before { animation: ally-pop 0.22s ease-out; }
    .waiting i { animation: ally-breathe 1.6s ease-in-out infinite; }
    .waiting i:nth-of-type(2n) { animation-delay: 0.2s; }
  }
  @keyframes ally-arrive { from { opacity: 0; translate: 0 6px; } }
  @keyframes ally-open { from { opacity: 0; scale: 0.98; } }
  @keyframes ally-fade { from { opacity: 0; } }
  @keyframes ally-pop { from { scale: 0.5; } }

  /* Choosing saves to back up */
  .save-stats { display: flex; flex-wrap: wrap; gap: 8px 22px; margin: 0; }
  .save-stats > div { display: grid; }
  .save-stats dt { order: 1; color: var(--muted); font-size: 0.82rem; }
  .save-stats dd { margin: 0; font-size: 1.25rem; font-weight: 700; font-variant-numeric: tabular-nums; }
  .save-list {
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
    max-block-size: max(340px, calc(100vh - 430px));
    overflow-y: auto;
  }
  .save-row {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto 5.5rem 10.5rem;
    gap: 4px 12px;
    align-items: center;
    min-block-size: var(--tap-target);
    padding: 6px 14px;
    cursor: pointer;
  }
  .save-row:hover { background: var(--surface-2); }
  .save-item + .save-item { border-block-start: 1px solid var(--border); }
  .save-row input { inline-size: 18px; block-size: 18px; margin: 0; }
  .save-name { font-weight: 600; overflow-wrap: anywhere; }
  .save-num { color: var(--muted); font-size: 0.85rem; text-align: end; font-variant-numeric: tabular-nums; }
  .save-backup { display: block; color: var(--muted); font-size: 0.85rem; font-weight: 400; }
  .save-backup.changed { color: var(--warn); }
  .save-parts { padding-block-end: 6px; }
  .save-parts .save-row { padding-inline-start: 94px; min-block-size: 38px; }
  .save-parts .save-name { font-weight: 400; }
  .save-parts .save-when { white-space: nowrap; }
  .save-foot {
    position: sticky;
    inset-block-end: 0;
    display: grid;
    gap: 10px;
    padding-block: 10px;
    background: var(--surface);
  }
  .save-foot progress, #emuQueueBar { inline-size: 100%; accent-color: var(--accent); }
  @media (max-width: 720px) {
    /* The header takes several rows here, so it scrolls away with the page. */
    .topbar { position: static; }
    .save-row { grid-template-columns: auto minmax(0, 1fr) auto; }
    .save-row > .pill { grid-column: 2 / -1; grid-row: 2; justify-self: start; }
    .save-row > .save-when { display: none; }
    .save-row .with-cover { gap: 8px; }
    .save-row .cover { inline-size: 44px; block-size: 24px; }
    .save-row .cover img { block-size: 24px; }
    .save-parts .save-row { padding-inline-start: 66px; }
    /* Several saves of one game can have the same name, so the date is needed here. */
    .save-parts .save-row > .save-when { display: block; grid-column: 2 / -1; grid-row: 2; text-align: start; }
    .save-parts .save-row > .pill { grid-row: 3; }
  }

  /* Media Gallery */
  .media-grid {
    display: grid;
    gap: 14px;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 230px), 1fr));
  }
  .media-tile {
    position: relative;
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
    background: var(--surface-2);
    overflow: hidden;
  }
  .media-tile:has(input:checked) { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
  .media-thumb-box {
    display: flex;
    align-items: center;
    justify-content: center;
    inline-size: 100%;
    aspect-ratio: 16 / 9;
    padding: 0;
    overflow: hidden;
    font: inherit;
    color: var(--muted);
    background: var(--bg);
    border: 0;
    border-block-end: 1px solid var(--border);
    cursor: zoom-in;
  }
  .media-thumb-box.is-clip { cursor: pointer; }
  .media-thumb-box:focus-visible { outline-offset: -3px; }
  .media-thumb-box img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .media-thumb-box:has(img[hidden])::before { content: "Loading..."; }
  .media-select {
    position: absolute;
    inset-block-start: 0;
    inset-inline-start: 0;
    display: grid;
    place-items: center;
    inline-size: var(--tap-target);
    block-size: var(--tap-target);
    cursor: pointer;
  }
  .media-select input { inline-size: 22px; block-size: 22px; margin: 0; box-shadow: 0 0 0 3px rgba(0, 0, 0, 0.4); border-radius: 4px; }
  .icon-btn { inline-size: var(--tap-target); padding: 0; flex: none; }
  .icon-btn svg { inline-size: 20px; block-size: 20px; }
  .media-meta { display: flex; align-items: center; gap: 8px; padding: 6px 6px 6px 12px; font-size: 0.88rem; }
  .media-meta > div { flex: 1; min-inline-size: 0; }
  .media-meta strong { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

  .copy-row { border: 1px solid var(--border); border-radius: 10px; padding: 12px; margin-block-end: 12px; }
  .copy-row.warn { border-inline-start: 4px solid var(--warn); }
  .next-step { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px 16px; padding-block: 12px; border-block-start: 1px solid var(--border); }
  .next-step:first-child { padding-block-start: 0; border-block-start: 0; }
  .next-step:last-child { padding-block-end: 0; }
  .next-step > div { flex: 1 1 280px; }
  #tab-safety.look-open > .panel-inner:not(#lookPage), #tab-safety:not(.look-open) > #lookPage { display: none; }

  /* Look & Feel */
  .theme-grid { display: grid; gap: 10px; grid-template-columns: repeat(auto-fill, minmax(min(100%, 142px), 1fr)); }
  .theme-pick {
    display: grid; gap: 6px; align-content: start; padding: 8px; text-align: start; font: inherit; color: var(--text); cursor: pointer;
    background: var(--surface); border: 2px solid var(--border); border-radius: var(--radius-small);
  }
  .theme-pick:hover { border-color: var(--muted); }
  .theme-pick[aria-pressed="true"] { border-color: var(--accent); background: var(--accent-soft); }
  .theme-pick strong { display: flex; justify-content: space-between; gap: 6px; }
  .theme-pick[aria-pressed="true"] strong::after { content: "\2713" / ""; color: var(--accent); }
  .theme-thumb { display: flex; block-size: 58px; overflow: hidden; border: 1px solid var(--border); border-radius: 8px; }
  .theme-half { flex: 1 1 0; min-inline-size: 0; display: grid; place-items: center; }
  .theme-half > span { display: flex; align-items: center; gap: 4px; padding: 4px 7px; border: 1px solid; font-weight: 700; font-size: 0.86rem; }
  .theme-half i { inline-size: 11px; block-size: 11px; border-radius: 50%; }
  .accent-pick { inline-size: var(--tap-target); padding: 0; border: 2px solid var(--border); border-radius: 50%; cursor: pointer; }
  .accent-pick[aria-pressed="true"] { outline: 3px solid var(--text); outline-offset: 2px; }
  .accent-pick[aria-pressed="true"]::after { content: "\2713" / ""; color: #fff; font-weight: 800; text-shadow: 0 0 3px #000, 0 0 3px #000; }
  input[type="color"] { inline-size: 100%; max-inline-size: 120px; padding: 4px; cursor: pointer; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-small); }
  .look-grid { display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 170px), 1fr)); align-items: end; }
  .theme-editor { display: grid; gap: 14px; padding: 14px; border: 2px solid var(--accent); border-radius: var(--radius-small); }
  .page-order { display: grid; gap: 6px; margin: 0; padding: 0; list-style: none; }
  .page-order li { display: flex; align-items: center; gap: 8px; padding-inline-start: 12px; border: 1px solid var(--border); border-radius: var(--radius-small); }
  .page-order span { flex: 1; }
  @media (forced-colors: active) { .theme-thumb, .accent-pick { forced-color-adjust: none; } }

  /* Capture viewer */
  #mediaViewer {
    inline-size: 100vw;
    block-size: 100dvh;
    max-inline-size: none;
    max-block-size: none;
    padding: 0;
    border: 0;
    border-radius: 0;
    color-scheme: dark;
    /* Always dark, whatever the theme, so that pictures look right. */
    --accent: #58a6ff; --on-accent: #08172b; --text: #edf2f8; --muted: #a9b4c4; --border: #30363d; --surface: #11151c; --surface-2: #232a35;
    color: #edf2f8;
    background: #07090d;
    overflow: hidden;
  }
  .mv-frame { display: flex; flex-direction: column; block-size: 100%; background: #07090d; }
  .mv-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 8px 12px; background: #11151c; }
  .mv-title { flex: 1 1 220px; min-inline-size: 0; }
  .mv-title strong, .mv-title span { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .mv-title span { font-size: 0.84rem; color: #a9b4c4; }
  .mv-bar .btn { color: inherit; background: transparent; border-color: transparent; }
  .mv-bar .btn:hover { background: #232a35; }
  .mv-bar .btn.primary { color: #08172b; background: #58a6ff; }
  #mvZoomLabel { min-inline-size: 66px; font-variant-numeric: tabular-nums; }
  .mv-stage { position: relative; flex: 1; min-block-size: 0; overflow: hidden; touch-action: none; user-select: none; -webkit-user-select: none; }
  .mv-stage.can-pan { cursor: grab; }
  .mv-stage.is-panning { cursor: grabbing; }
  .mv-stage img { position: absolute; inset-block-start: 0; inset-inline-start: 0; max-inline-size: none; transform-origin: 0 0; -webkit-user-drag: none; }
  .mv-note { position: absolute; inset: 0; display: grid; place-content: center; justify-items: center; gap: 12px; padding: 24px; text-align: center; color: #c5cedb; pointer-events: none; }
  .mv-nav { position: absolute; inset-block: 0; margin-block: auto; block-size: 56px; inline-size: 48px; padding: 0; color: #fff; background: rgba(10, 13, 18, 0.66); border: 0; border-radius: var(--radius-small); cursor: pointer; }
  .mv-nav:hover { background: rgba(35, 42, 53, 0.92); }
  .mv-nav svg { inline-size: 24px; block-size: 24px; vertical-align: middle; }
  #mvPrevBtn { inset-inline-start: 12px; }
  #mvNextBtn { inset-inline-end: 12px; }
  @media (max-width: 640px) {
    .mv-title { flex-basis: calc(100% - 60px); }
    #mvCloseBtn { order: 1; }
    .mv-bar .btn:not(#mvCloseBtn) { order: 2; }
    #mvDownloadBtn { margin-inline-start: auto; }
    #mvFullBtn { display: none; }
  }

  .table-wrapper {
    overflow: auto;
    max-inline-size: 100%;
    max-block-size: min(540px, 75vh);
    container-type: inline-size;
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
  }
  table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 0.92rem; }
  thead { position: sticky; inset-block-start: 0; z-index: 1; background: var(--surface-2); }
  th, td { text-align: left; padding: 11px 10px; border-bottom: 1px solid var(--border); vertical-align: middle; }

  .bar { height: 11px; border-radius: 999px; background: var(--surface-2); overflow: hidden; margin: 6px 0; }
  .bar > span { display: block; height: 100%; background: var(--accent); transition: width 0.2s ease; }
  .bar.ok > span { background: var(--ok); }
  .bar.warn > span { background: var(--warn); }

  details {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
    padding: 12px 14px;
  }
  details + details { margin-top: 10px; }
  summary {
    font-weight: 600;
    cursor: pointer;
    padding: 6px 0;
    min-block-size: 36px;
  }

  dialog {
    max-width: 760px;
    width: calc(100% - 28px);
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    padding: 22px;
  }
  dialog:modal { overscroll-behavior: contain; }
  dialog::backdrop {
    background: rgba(0, 0, 0, 0.58);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  label.field { display: grid; gap: 5px; font-weight: 600; font-size: 0.9rem; }
  input:not([type="checkbox"], [type="radio"]), select, textarea {
    padding: 10px 12px;
    border-radius: var(--radius-small);
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    font: inherit;
    inline-size: 100%;
  }
  .inline-select { inline-size: auto; min-inline-size: 160px; }

  .banner {
    padding: 13px 16px;
    border-radius: var(--radius-small);
    margin-bottom: 14px;
    border: 1px solid var(--border);
    background: var(--accent-soft);
    white-space: pre-line;
    overflow-wrap: anywhere;
  }
  /* Stays in view, because the button that caused it may be far down the page. */
  #statusBanner:not([hidden]) {
    position: sticky;
    inset-block-start: calc(var(--topbar-height, 0px) + 10px);
    z-index: 15;
    display: flex;
    gap: 12px;
    align-items: start;
    justify-content: space-between;
    background: color-mix(in srgb, var(--accent) 14%, var(--surface));
    box-shadow: 0 6px 20px rgb(0 0 0 / 0.22);
  }
  @media (max-width: 720px) {
    #statusBanner:not([hidden]) { inset-block-start: 10px; }
  }
  #statusBanner.error { background: color-mix(in srgb, var(--danger) 12%, var(--surface)); }
  #statusBanner > span { max-block-size: 40vh; overflow-y: auto; }
  #statusBanner > button {
    flex: none;
    min-inline-size: 32px;
    min-block-size: 32px;
    margin: -5px -6px -5px 0;
    border: 0;
    border-radius: var(--radius-small);
    background: transparent;
    color: inherit;
    font-size: 1.2rem;
    line-height: 1;
    cursor: pointer;
  }
  .banner.error {
    border-color: var(--danger);
    color: var(--danger);
    background: color-mix(in srgb, var(--danger) 10%, var(--surface));
  }
  .banner.ok {
    border-color: var(--ok);
    background: color-mix(in srgb, var(--ok) 10%, var(--surface));
  }

  .big-code {
    font-size: clamp(1.6rem, 7vw, 2.4rem);
    font-weight: 700;
    letter-spacing: 0.08em;
    font-variant-numeric: tabular-nums;
  }
  .steps-list { margin: 0; padding-left: 22px; display: grid; gap: 8px; }
  .wizard-steps {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 8px;
    margin-bottom: 14px;
  }
  @media (max-width: 640px) {
    .wizard-steps { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  .wiz-step-pill {
    padding: 8px 10px;
    border-radius: var(--radius-small);
    border: 1px solid var(--border);
    background: var(--surface-2);
    font-size: 0.83rem;
    font-weight: 600;
    text-align: center;
  }
  .wiz-step-pill.active {
    border-color: var(--accent);
    background: var(--accent-soft);
    color: var(--accent);
  }

  .guide-pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
  #guideForm label:not(.check-row) { display: grid; gap: 4px; }
  .guide-text { margin: 0; max-block-size: 260px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 0.85rem; padding: 12px; border: 1px solid var(--border); border-radius: var(--radius-small); }
  .guide-place { border: 0; margin: 0; padding: 0; min-inline-size: 0; }
  .guide-place + .guide-place { border-block-start: 1px solid var(--border); padding-block-start: 12px; }
  .place-choices { border: 0; margin: 0; padding: 0; min-inline-size: 0; gap: 8px; }
  .place-choices legend { padding: 0 0 6px; font-weight: 600; }
  .place-choices label, .check-row { display: flex; gap: 10px; align-items: flex-start; }
  .place-choices label { border: 1px solid var(--border); border-radius: var(--radius-small); padding: 10px 12px; cursor: pointer; }
  .place-choices label:has(input:checked) { border-color: var(--accent); }
  .place-choices label > span { min-inline-size: 0; flex: 1; overflow-wrap: anywhere; }
  .place-choices input[type="text"] { inline-size: 100%; margin-block-start: 6px; }
  .place-preview { border-radius: var(--radius-small); background: var(--surface-2); padding: 10px 12px; overflow-wrap: anywhere; min-block-size: 5.5em; }
  .choice-card {
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
    padding: 14px;
    background: var(--surface-2);
    display: grid;
    gap: 6px;
    cursor: pointer;
    inline-size: 100%;
    font: inherit;
    color: inherit;
    text-align: start;
  }
  button.choice-card:hover:not(.is-disabled) { border-color: var(--accent); }
  .choice-card.selected {
    border: 2px solid var(--accent);
    background: var(--accent-soft);
  }
  .choice-card.is-disabled {
    opacity: 0.64;
    cursor: not-allowed;
  }
  .stick-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 12px;
  }
  .kv-list {
    display: grid;
    gap: 8px;
    font-size: 0.93rem;
  }
  .kv-row {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 2px 10px;
    border-bottom: 1px solid var(--border);
    padding-bottom: 6px;
  }
  .kv-row:last-child { border-bottom: none; padding-bottom: 0; }
  .travel-check-row {
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
    padding: 14px;
    background: var(--surface-2);
    display: grid;
    gap: 8px;
  }
  .rescue-proc-row {
    border: 1px solid var(--border);
    border-radius: var(--radius-small);
    padding: 14px;
    background: var(--surface-2);
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }
  .rescue-proc-row.hung {
    border-color: var(--danger);
    background: color-mix(in srgb, var(--danger) 8%, var(--surface-2));
  }
  ul.clean { padding-left: 20px; margin: 6px 0 0; display: grid; gap: 6px; }
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <span>Ally Companion</span>
    <span class="pill" id="modeBadge">Checking...</span>
    <span class="pill accent" id="handheldProfileBadge" hidden>Windows Handheld</span>
    <span class="pill" id="syncStatusPill" hidden>Synced</span>
    <select id="topDeviceSelect" class="inline-select" aria-label="Active handheld device" hidden></select>
  </div>
  <div class="row">
    <button class="btn primary compact" id="topUpdateBtn" type="button" hidden>Update Ready</button>
    <button class="btn compact" id="syncNowBtn" type="button" title="Makes this app's settings the same on this computer and the handheld.">Sync Now</button>
    <button class="btn compact" id="openMobilePairBtn" type="button">Pair Mobile Phone</button>
    <button class="btn compact" id="gamepadNavBtn" type="button" aria-pressed="false">Gamepad Nav: Off</button>
    <button class="btn compact" id="openSetupBtn" type="button">Setup Wizard</button>
    <button class="btn compact" id="refreshBtn" type="button">Refresh</button>
  </div>
</header>

<div class="nav-wrap">
  <nav class="nav" role="tablist" aria-label="Companion Sections">
    <button role="tab" type="button" id="tabbtn-overview" aria-selected="true" data-tab="overview">Overview</button>
    <button role="tab" type="button" id="tabbtn-storage" aria-selected="false" data-tab="storage">Storage &amp; Captures</button>
    <button role="tab" type="button" id="tabbtn-saves" aria-selected="false" data-tab="saves">Saves</button>
    <button role="tab" type="button" id="tabbtn-playtime" aria-selected="false" data-tab="playtime">Playtime</button>
    <button role="tab" type="button" id="tabbtn-mods" aria-selected="false" data-tab="mods">Mods</button>
    <button role="tab" type="button" id="tabbtn-emulation" aria-selected="false" data-tab="emulation">Emulation</button>
    <button role="tab" type="button" id="tabbtn-streaming" aria-selected="false" data-tab="streaming">Streaming</button>
    <button role="tab" type="button" id="tabbtn-safety" aria-selected="false" data-tab="safety">Health &amp; Settings</button>
    <button role="tab" type="button" id="tabbtn-help" aria-selected="false" data-tab="help">Guides &amp; Help</button>
  </nav>
</div>

<main>
  <div id="firstRunBanner" class="banner" style="white-space:normal;" hidden>
    <div class="row-between">
      <div>
        <strong id="firstRunTitle">Connect your handheld</strong>
        <span class="muted" id="firstRunText">The Setup Wizard takes you through it step by step and ends with your first save backup.</span>
      </div>
      <button class="btn primary" id="bannerOpenWizardBtn" type="button">Open Setup Wizard</button>
    </div>
  </div>

  <div id="previewBanner" class="banner" style="white-space:normal;" hidden>
    <div class="row-between">
      <div>
        <strong>This is Preview Mode.</strong>
        <span class="muted">The handheld, games and saves are made up, and your settings are not changed. Only the Setup Wizard is real.</span>
      </div>
      <button class="btn" id="leavePreviewBtn" type="button">Leave Preview Mode</button>
    </div>
  </div>

  <div id="jobProgressBanner" class="banner" style="white-space:normal;" hidden>
    <div class="row-between">
      <div>
        <strong id="jobTitleText">Background Transfer</strong>
        <div id="jobDetailText" class="muted">Running...</div>
      </div>
      <button class="btn danger compact" id="cancelJobBtn" type="button">Stop</button>
    </div>
    <div class="bar"><span id="jobProgressBar" style="width:0%"></span></div>
  </div>

  <div id="statusBanner" class="banner" role="status" aria-live="polite" hidden></div>

  <!-- TAB 1: OVERVIEW -->
  <section id="tab-overview" role="tabpanel" aria-labelledby="tabbtn-overview">
    <div class="panel-inner">
      <div id="headsUpBanner" class="banner" style="margin:0;" hidden></div>
      <article class="card" id="nextStepsCard" aria-labelledby="nextStepsTitle" hidden>
        <h2 id="nextStepsTitle" tabindex="-1">What to Do Next</h2>
        <div id="nextStepsList" class="stack" style="gap:0;"></div>
      </article>
      <div class="grid">
        <article class="card">
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Your Handheld</h2>
            <button class="btn compact" id="overviewWakeBtn" type="button" hidden>Wake Up</button>
          </div>
          <div id="profileBadgesRow" class="row" style="margin-bottom:10px;"></div>
          <div id="deviceSummary" class="kv-list muted"><div class="waiting"><span>Loading device details...</span><i aria-hidden="true"></i><i aria-hidden="true"></i><i aria-hidden="true"></i><i aria-hidden="true"></i></div></div>
          <div id="profileAdvisoryBox" class="muted" style="margin-top:8px; font-size:0.86rem;" hidden></div>
          <div id="handheldAppStatusRow" class="row-between" style="margin-top:10px; padding-top:8px; border-top:1px solid var(--border);" hidden>
            <div id="handheldAppStatusText" class="muted" style="font-size:0.86rem;">Checking the app on the handheld...</div>
            <button class="btn compact" id="overviewDeployLocalAppBtn" type="button">Install on Handheld</button>
          </div>
        </article>

        <article class="card">
          <h2>Storage Drives</h2>
          <div id="driveBars" class="stack muted"><div class="waiting"><span>Checking drives...</span><i aria-hidden="true"></i><i aria-hidden="true"></i><i aria-hidden="true"></i></div></div>
        </article>

        <article class="card">
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Windows &amp; Hardware</h2>
          </div>
          <div id="securitySummary" class="kv-list muted"><div class="waiting"><span>Checking Windows Security, BIOS, and graphics driver versions...</span><i aria-hidden="true"></i><i aria-hidden="true"></i><i aria-hidden="true"></i><i aria-hidden="true"></i></div></div>
          <p class="muted" style="margin:10px 0 0; font-size:0.84rem;">
            For information only. Ally Companion never changes drivers, BIOS or Windows security. Get those updates from Windows Update or your handheld's maker.
          </p>
        </article>
      </div>

      <article class="card" id="quickActionsCard">
        <div class="row-between" style="margin-bottom:10px;">
          <h2 style="margin:0;">Quick Actions</h2>
          
        </div>
        <div class="row">
          <button class="btn" type="button" id="openTravelCheckBtn">Travel &amp; Flight Check</button>
          <button class="btn" type="button" id="openRescueBtn">Unstick Frozen Game</button>
          <button class="btn" type="button" data-icon="save" data-jump-tab="saves">Back Up Game Saves</button>
          <button class="btn" type="button" data-icon="hard-drive" data-jump-tab="storage">Move Games or Get Screenshots</button>
          <button class="btn" type="button" data-icon="battery-charging" data-jump-tab="safety">Battery &amp; Startup Apps</button>
        </div>
      </article>
    </div>
  </section>

  <!-- TAB 2: STORAGE & CAPTURES -->
  <section id="tab-storage" role="tabpanel" aria-labelledby="tabbtn-storage" hidden>
    <div class="panel-inner">
      <article class="card">
        <div class="row-between" style="margin-bottom:12px;">
          <div>
            <h2>Installed Games</h2>
            <p class="muted" style="margin:0;">Move Steam games between drives. Cold Archive stores a game on the other drive and hides it from Steam until you restore it. You see the details before anything happens, and the original is removed only after the copy checks out. Xbox games have to stay on an NTFS drive. Choose a game's name to read about it.</p>
            <p class="muted" style="margin:6px 0 0;">Need room? Choose a column title to sort, and tick games to see how much space they take up.</p>
          </div>
          <div class="row">
            <button class="btn" id="closeSteamBtn" type="button">Close Steam</button>
          </div>
        </div>
        <div class="row" id="gameFilters" style="margin-bottom:12px;">
          <input id="gameSearchInput" type="search" placeholder="Search games" aria-label="Filter games" style="max-inline-size:280px;">
          <select id="gameDriveFilter" class="inline-select" aria-label="Filter by current drive">
            <option value="">All Drives</option>
          </select>
          <select id="gameStoreFilter" class="inline-select" aria-label="Filter by store"><option value="">All Stores</option></select>
          <select id="gameSavesFilter" class="inline-select" aria-label="Filter by where the saves are">
            <option value="">All Saves</option>
            <option value="cloud">Saved online</option>
            <option value="backed_up">Backed up</option>
            <option value="neither">Not backed up</option>
            <option value="unknown">Unknown</option>
          </select>
          <select id="gameIdleFilter" class="inline-select" aria-label="Filter by when a game was last played">
            <option value="">Any Time</option>
            <option value="1">Not for 1 month</option>
            <option value="3">Not for 3 months</option>
            <option value="6">Not for 6 months</option>
            <option value="12">Not for 1 year</option>
          </select>
          <label class="row" style="font-weight:600;">
            <span>Move to</span>
            <select id="destDriveSelect" class="inline-select" aria-label="Destination drive for Steam moves"></select>
          </label>
        </div>
        <div id="gamePickBar" class="banner stack" style="gap:8px; margin-bottom:12px;" hidden>
          <div id="gamePickText" role="status"></div>
          <div class="row">
            <button class="btn compact" id="backUpPickedBtn" type="button">Back Up Their Saves</button>
            <button class="btn compact" id="clearGamePickBtn" type="button">Clear Selection</button>
          </div>
        </div>
        <p id="gameFactsNote" class="muted" role="status" style="margin:0 0 10px;" hidden></p>
        <div class="table-wrapper" tabindex="0" role="region" aria-label="Installed games across stores">
          <table>
            <thead><tr id="gamesHead">
              <th scope="col" aria-sort="ascending"><button class="sort-btn" type="button" data-game-sort="name">Game</button></th>
              <th scope="col"><button class="sort-btn" type="button" data-game-sort="store">Store</button></th>
              <th scope="col"><button class="sort-btn" type="button" data-game-sort="drive">Drive</button></th>
              <th scope="col"><button class="sort-btn" type="button" data-game-sort="size">Size</button></th>
              <th scope="col"><button class="sort-btn" type="button" data-game-sort="last">Last Played</button></th>
              <th scope="col"><button class="sort-btn" type="button" data-game-sort="time">Time Played</button></th>
              <th scope="col"><button class="sort-btn" type="button" data-game-sort="saves">Saves</button></th>
              <th scope="col">Actions</th></tr></thead>
            <tbody id="gamesBody"></tbody>
          </table>
        </div>
      </article>

      <article class="card" id="mediaGalleryCard">
        <div class="row-between" style="margin-bottom:10px;">
          <div>
            <h2 style="margin:0;">Screenshots &amp; Gameplay Clips</h2>
            <p class="muted" style="margin:2px 0 0;">Open a screenshot to zoom and pan. Downloads go to your Pictures folder, sorted by game.</p>
          </div>
          <div class="row">
            <button class="btn compact" id="clearMediaSelectionBtn" type="button" hidden>Clear Selection</button>
            <button class="btn compact" id="refreshMediaBtn" type="button">Refresh</button>
            <button class="btn primary compact" id="exportMediaBtn" type="button">Download All</button>
          </div>
        </div>
        <div class="row-between" style="margin-bottom:12px;">
          <div class="row" id="mediaSourcePills" role="group" aria-label="Filter captures by source">
            <button class="btn compact filter-pill" type="button" data-media-source="all" aria-pressed="true">All</button>
            <button class="btn compact filter-pill" type="button" data-media-source="steam" aria-pressed="false">Steam</button>
            <button class="btn compact filter-pill" type="button" data-media-source="windows_screenshots" aria-pressed="false">Screenshots</button>
            <button class="btn compact filter-pill" type="button" data-media-source="game_bar" aria-pressed="false">Game Bar</button>
          </div>
          <span id="mediaCountLabel" class="muted" role="status">Not loaded yet.</span>
        </div>
        <div id="mediaProgress" class="stack" style="gap:6px; margin-bottom:12px;" hidden>
          <div class="row-between"><strong id="mediaProgressText" role="status"></strong><button class="btn compact" id="mediaStopBtn" type="button">Stop</button></div>
          <progress id="mediaProgressBar" max="100" style="inline-size:100%;accent-color:var(--accent);" aria-label="Download progress"></progress>
        </div>
        <div id="mediaExportResultBox" class="banner ok" hidden></div>
        <div id="mediaGalleryGrid" class="media-grid"></div>
        <div class="row" style="justify-content:center; margin-top:12px;"><button class="btn" id="moreMediaBtn" type="button" hidden>Show More</button></div>
      </article>

      <div class="grid">
        <article class="card">
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Send or Get Files</h2>
            <button class="btn compact" id="refreshTransferBtn" type="button">Show Files</button>
          </div>
          <p class="muted" style="margin-top:0;">Copy a file to the handheld, or download one from it. Up to 4 GB each. For retro games, use the Emulation tab.</p>
          <div class="stack">
            <div class="row">
              <label class="field" style="flex:1 1 200px;">Folder on the handheld
                <select id="transferRootSelect">
                  <option value="inbox">Ally Companion Inbox</option>
                  <option value="downloads">Downloads</option>
                  <option value="screenshots">Screenshots</option>
                  <option value="emulation_roms">Emulation games</option>
                  <option value="save_backups">Save backups (download only)</option>
                </select>
              </label>
              <label class="field" style="flex:1 1 180px;">Subfolder (optional)
                <input id="transferRelDirInput" type="text" placeholder="e.g. gba or captures">
              </label>
            </div>
            <div class="row">
              <input id="transferFileInput" type="file" aria-label="Choose file to upload to handheld" style="flex:1 1 220px;">
              <label class="check-label"><input id="transferOverwriteChk" type="checkbox"> Replace if it exists</label>
              <button class="btn primary" id="uploadFileBtn" type="button">Send File</button>
            </div>
            <div id="transferProgressText" class="muted" style="overflow-wrap:anywhere;" hidden></div>
            <div class="row" id="transferProgressRow" hidden>
              <progress id="transferProgressBar" max="100" style="flex:1 1 200px;" aria-label="Progress"></progress>
              <button class="btn compact" id="transferStopBtn" type="button">Stop</button>
            </div>
            <div class="table-wrapper" tabindex="0" role="region" aria-label="Remote folder contents" style="max-block-size:240px;">
              <table>
                <thead><tr><th scope="col">Name</th><th scope="col">Size</th><th scope="col">Download</th></tr></thead>
                <tbody id="transferEntriesBody"><tr><td colspan="3" class="muted">Choose Show Files to see what's in this folder.</td></tr></tbody>
              </table>
            </div>
          </div>
        </article>

        <article class="card">
          <h2>Free Up Space</h2>
          <p class="muted" style="margin-top:0;">
            Finds leftover graphics files from Steam games you've uninstalled, and old temporary uploads. Installed games aren't touched.
          </p>
          <div class="row">
            <button class="btn" id="scanCachesBtn" type="button">Look for Leftovers</button>
            <button class="btn primary" id="cleanCachesBtn" type="button" disabled>Delete Leftovers</button>
          </div>
          <div id="cleanerResultsBox" class="stack muted" style="margin-top:12px;">Look first. Nothing is deleted until you confirm.</div>
        </article>
      </div>

      <article class="card">
        <h2>Convert a Memory Card to NTFS</h2>
        <p class="muted" style="margin-top:0;">
          NTFS is the drive format Xbox games need, and it copes better if the handheld loses power. This backs up everything on the card, checks the backup, erases and reformats the card, then puts your files back and checks them. Your main drive can't be chosen. Keep the charger plugged in. A full card can take hours.
        </p>
        <div class="row" style="margin-bottom:10px;">
          <label class="field" style="flex:0 1 180px;">Memory card
            <select id="sdFormatDriveSelect" class="inline-select" aria-label="Target secondary drive for NTFS conversion">
              <option value="D">D:</option>
            </select>
          </label>
          <label class="field" style="flex:1 1 200px;">Card name (optional)
            <input id="sdFormatLabelInput" type="text" maxlength="32" placeholder="Keep the current name">
          </label>
          <button class="btn" id="previewSdNtfsBtn" type="button" style="align-self:end;">Check the Card</button>
        </div>
        <div id="sdNtfsPreviewBox" class="stack muted" style="overflow-wrap:anywhere;"></div>
        <div id="sdNtfsConfirmRow" class="row" style="margin-top:10px;" hidden>
          <input id="sdFormatConfirmInput" type="text" placeholder="Type FORMAT-D-TO-NTFS to confirm" aria-label="Type FORMAT-D-TO-NTFS to allow the card to be erased" style="flex:1 1 240px;">
          <button class="btn danger" id="runSdNtfsBtn" type="button">Erase and Convert Card</button>
        </div>
        <div class="row-between" style="margin-top:16px;">
          <span class="muted">Did a conversion stop partway? This copies your saved files back. It never erases anything.</span>
          <button class="btn compact" id="resumeSdRestoreBtn" type="button">Finish Restoring Card</button>
        </div>
      </article>
    </div>
  </section>

  <!-- TAB 3: SAVES (Capability-Gated: saves) -->
  <section id="tab-saves" role="tabpanel" aria-labelledby="tabbtn-saves" hidden>
    <div id="capSetup-saves" hidden></div>
    <div id="capWorkspace-saves" class="panel-inner">
      <article class="card stack">
        <div class="row-between">
          <h2 style="margin:0;">Back Up Your Saves</h2>
          <button class="btn compact" id="findSavesBtn" type="button" hidden>Check Again</button>
        </div>
        <p class="muted" id="saveIntro" style="margin:0;">Finds the saves of your PC games and emulators, and shows which ones Steam or Xbox already keep online. Then you choose what to back up.</p>
        <label class="check-label"><input id="lookAtStartChk" type="checkbox"> Look for changed saves each time the app opens, and offer a backup on the Overview</label>
        <dl class="save-stats" id="saveStats" hidden></dl>
        <div class="row" id="saveTools" hidden>
          <input id="saveSearchInput" type="search" placeholder="Search games" aria-label="Search games" style="flex:1 1 180px;">
          <button class="btn compact filter-pill" type="button" data-save-filter="all" aria-pressed="true">All</button>
          <button class="btn compact filter-pill" type="button" data-save-filter="offline" aria-pressed="false">Not fully online</button>
          <button class="btn compact filter-pill" type="button" data-save-filter="online" aria-pressed="false">Online</button>
          <button class="btn compact" type="button" id="saveToggleShownBtn">Untick all</button>
          <label class="check-label"><input type="checkbox" id="saveAdvancedChk"> Choose single saves</label>
        </div>
        <div class="save-list" id="saveList" role="group" aria-label="Games to back up" hidden></div>
        <div class="save-foot">
          <div id="saveProgress" class="stack" style="gap:6px;" hidden>
            <div class="row-between"><strong id="saveProgressText" role="status"></strong><button class="btn compact" id="saveStopBtn" type="button">Stop</button></div>
            <progress id="saveProgressBar" max="100" aria-label="Progress"></progress>
          </div>
          <div class="row"><button class="btn primary" id="backupSavesBtn" type="button">Find My Saves</button><span class="muted" id="saveFootNote"></span></div>
        </div>
      </article>

      <article class="card stack" id="autoCard">
        <div class="row-between"><h2 style="margin:0;">Automatic Backups</h2><span class="pill" id="autoPill"></span></div>
        <p class="muted" id="autoIntro" style="margin:0;" role="status">Reading the settings...</p>
        <div class="stack" id="autoControls" hidden>
          <div class="row"><button class="btn primary" id="autoGamesBtn" type="button">Choose Games</button><button class="btn" id="autoNowBtn" type="button">Back Up These Now</button></div>
          <div id="autoQueue" class="stack" style="gap:6px;" hidden></div>
          <div class="row" style="align-items:end;">
            <label class="field" style="flex:1 1 200px;">How often
              <select id="autoEverySelect"><option value="open">Each time the app opens</option><option value="3h">Every 3 hours</option><option value="12h">Every 12 hours</option><option value="day">Once a day</option><option value="week">Once a week</option></select>
            </label>
            <label class="field" style="flex:1 1 160px;">Most space on the handheld (GB)
              <input id="autoLimitInput" type="number" min="0" max="100000" step="0.5" placeholder="No limit">
            </label>
            <label class="field" style="flex:1 1 220px;">When that is not enough
              <select id="autoDeleteSelect"><option value="warn">Only tell me</option><option value="remove">Remove the oldest automatic backups</option></select>
            </label>
          </div>
          <div class="row">
            <label class="check-label"><input id="autoModsChk" type="checkbox"> Back up a game's saves before its mods change, and keep that backup</label>
            <select id="autoModsDaysSelect" style="inline-size:auto;" aria-label="How long to keep the backup from before a mod change"><option value="1">for 1 day</option><option value="7">for 7 days</option><option value="30">for 30 days</option><option value="0">forever</option></select>
          </div>
          <div class="row" id="autoHereRow" style="align-items:end;" hidden>
            <label class="field" style="flex:1 1 200px;">Most space for the copies on this computer (GB)
              <input id="autoHereLimitInput" type="number" min="0" max="100000" step="0.5" placeholder="No limit">
            </label>
            <label class="field" style="flex:1 1 220px;">When that is not enough
              <select id="autoHereDeleteSelect"><option value="warn">Only tell me</option><option value="remove">Remove the oldest automatic copies here</option></select>
            </label>
          </div>
          <p class="muted" style="margin:0;">Only your chosen games are backed up, and only when their saves changed and no game is running. Ally Companion has to be open on this computer or on the handheld. Your saves themselves are only read. The newest good backup of each game always stays, and so do backups you made yourself.</p>
        </div>
      </article>

      <div class="grid">
        <article class="card">
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Cloud Save Check</h2>
            <span class="pill accent">Read-Only</span>
          </div>
          <p class="muted" style="margin-top:0;">Before you take the handheld offline, check that Steam and Xbox have finished uploading your saves.</p>
          <button class="btn" id="cloudSyncCheckBtn" type="button">Check Cloud Saves</button>
          <div id="cloudSyncBox" class="stack muted" style="margin-top:12px;"></div>
        </article>
      </div>

      <article class="card">
        <div class="row-between"><h2 style="margin:0;" id="yourBackupsTitle" tabindex="-1">Your Backups</h2><button class="btn compact" id="refreshSnapshotsBtn" type="button">Refresh</button></div>
        <p class="muted" style="margin-top:0;">Restoring a backup first checks that no game is running and that the backup is undamaged, then saves a copy of your current saves so you can go back.</p>
        <div id="copyRow" class="copy-row" hidden>
          <div class="row-between">
            <div><strong id="copyTitle" role="status"></strong><div id="copyText" class="muted"></div></div>
            <div class="row">
              <button class="btn compact" id="copyBackBtn" type="button" hidden>Copy Back to the Handheld</button>
              <button class="btn compact" id="copyHereBtn" type="button">Copy to This Computer</button>
            </div>
          </div>
          <label class="check-label" style="margin-top:8px;"><input id="copyAlwaysChk" type="checkbox"> Copy every new backup to this computer by itself</label>
        </div>
        <div id="snapshotProgressText" class="muted" style="overflow-wrap:anywhere;" hidden></div>
        <div class="row" id="snapshotProgressRow" style="margin-block:8px;" hidden>
          <progress id="snapshotProgressBar" max="100" style="flex:1 1 200px;" aria-label="Progress"></progress>
          <button class="btn compact" id="snapshotStopBtn" type="button">Stop</button>
        </div>
        <div class="table-wrapper" tabindex="0" role="region" aria-label="Save backup snapshots">
          <table>
            <thead><tr><th scope="col">Backup</th><th scope="col">Made on</th><th scope="col">Games / Files</th><th scope="col">Size</th><th scope="col" id="copyColumn">On this computer</th><th scope="col">Actions</th></tr></thead>
            <tbody id="snapshotsBody"><tr><td colspan="6" class="muted">Reading your backups...</td></tr></tbody>
          </table>
        </div>
      </article>
    </div>
  </section>

  <!-- TAB: PLAYTIME (can be hidden) -->
  <section id="tab-playtime" role="tabpanel" aria-labelledby="tabbtn-playtime" hidden>
    <div id="capSetup-playtime" hidden></div>
    <div id="capWorkspace-playtime" class="panel-inner">
      <article class="card stack">
        <div class="row-between"><h2 style="margin:0;">Playtime</h2><span class="pill" id="playPill">Checking</span></div>
        <p class="muted" id="playIntro" style="margin:0;" role="status">Asking the handheld...</p>
        <div class="stack" id="playAbout" hidden>
          <p style="margin:0;">See how long you play each game, at which times and on which days. Playtime is off until you turn it on.</p>
          <ul class="muted" style="margin:0; padding-inline-start:20px; display:grid; gap:6px;">
            <li>A small helper on the handheld looks every 30 seconds which of your installed games is running, or once a minute while you play. It does so also while Ally Companion is closed, and gives way to your games. Time asleep or in hibernation does not count.</li>
            <li>It notes the name of the game and when you played it. That stays on the handheld, and the computers that manage it keep a copy. Nothing is sent anywhere else.</li>
            <li>You can turn it off from any of these computers, and delete what was noted.</li>
          </ul>
        </div>
        <div class="row"><button class="btn primary" id="playOnBtn" type="button" hidden>Turn On Playtime</button><button class="btn" id="playOffBtn" type="button" hidden>Turn Off</button><button class="btn danger" id="playDeleteBtn" type="button" hidden>Delete Play Time</button><button class="btn" id="playniteBtn" type="button">Import From Playnite</button></div>
      </article>

      <div id="playStats" class="panel-inner" hidden>
        <div class="card play-filters" role="group" aria-label="What the charts show">
          <div class="row" style="gap:6px;" role="group" aria-label="Time range" id="playRanges">
            <button class="btn compact filter-pill" type="button" data-play-range="today" aria-pressed="false">Today</button>
            <button class="btn compact filter-pill" type="button" data-play-range="7d" aria-pressed="false">7 days</button>
            <button class="btn compact filter-pill" type="button" data-play-range="30d" aria-pressed="true">30 days</button>
            <button class="btn compact filter-pill" type="button" data-play-range="month" aria-pressed="false">This month</button>
            <button class="btn compact filter-pill" type="button" data-play-range="year" aria-pressed="false">This year</button>
            <button class="btn compact filter-pill" type="button" data-play-range="all" aria-pressed="false">All time</button>
            <button class="btn compact filter-pill" type="button" data-play-range="custom" aria-pressed="false">Choose days</button>
          </div>
          <div class="row" id="playDays" hidden>
            <label class="field">From <input type="date" id="playFrom" min="2000-01-01" max="2099-12-31"></label>
            <label class="field">To <input type="date" id="playTo" min="2000-01-01" max="2099-12-31"></label>
          </div>
          <select id="playGame" aria-label="Game"></select>
          <select id="playStore" aria-label="Store"></select>
        </div>
        <p class="muted" id="playNotes" style="margin:0;" hidden></p>
        <article class="card" id="playEmpty" hidden><strong>No play time in this range.</strong><div class="muted">Choose a longer time, or all games.</div></article>
        <div id="playCharts" class="panel-inner">
          <dl class="card play-figures" id="playFigures"></dl>
          <article class="card" id="playChart-days"></article>
          <div class="grid play-wide">
            <article class="card" id="playChart-games"></article>
            <article class="card" id="playChart-week"></article>
          </div>
          <div class="grid">
            <article class="card" id="playChart-hours"></article>
            <article class="card" id="playChart-weekdays"></article>
            <article class="card" id="playChart-lengths"></article>
          </div>
          <article class="card" id="playChart-favorites"></article>
        </div>
      </div>
    </div>
  </section>
  <div id="playTip" hidden></div>

  <!-- TAB 4: MODS (Capability-Gated: mods) -->
  <section id="tab-mods" role="tabpanel" aria-labelledby="tabbtn-mods" hidden>
    <article class="card" id="nexusLinksCard" style="margin-block-end:16px;" hidden>
      <h2 style="margin:0 0 4px;">Sent from Nexus Mods</h2>
      <div id="nexusLinksList" class="mod-list"></div>
    </article>
    <div id="capSetup-mods" hidden></div>
    <div id="capWorkspace-mods" class="panel-inner">
      <div class="mods-layout">
        <aside class="mods-games" aria-label="Games you can mod">
          <h2>Games</h2>
          <input id="modGameSearchInput" type="search" placeholder="Search games" aria-label="Search games" hidden>
          <div id="modGamesSidebar" class="mods-game-list"></div>
          <div class="mods-games-foot">
            <details>
              <summary id="excludedSummary">Locked or hidden (0)</summary>
              <div id="excludedList" class="stack muted" style="margin-top:6px;"></div>
            </details>
            <button class="btn compact" id="openCustomGameBtn" type="button">Add a Game Folder</button>
          </div>
        </aside>

        <div class="mods-main" id="modsMain">
          <div class="mods-head">
            <div>
              <h2 id="selectedModGameTitle">Choose a game</h2>
              <div id="selectedModGameMeta" class="muted"></div>
            </div>
            <div class="row" id="modGameActions" hidden>
              <input id="modArchiveInput" type="file" accept=".zip,.7z" aria-label="Choose a mod file" hidden>
              <button class="btn" id="checkModUpdatesBtn" type="button">Check for Updates</button>
              <button class="btn primary" id="uploadModArchiveBtn" type="button">Add Mod</button>
              <details class="menu" id="modGameMenu">
                <summary class="btn icon-btn" aria-label="More options"><svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="19" cy="12" r="2"/></svg></summary>
                <div class="menu-items">
                  <button class="btn compact" id="checkPatchGuardBtn" type="button" hidden>Steam Update Settings</button>
                  <button class="btn compact" id="hideSelectedGameBtn" type="button">Hide This Game</button>
                </div>
              </details>
            </div>
          </div>

          <div class="mods-views" id="modViewButtons" role="group" aria-label="Mod views">
            <button type="button" data-mod-view="installed" aria-current="true">Installed <span id="modCountLabel"></span></button>
            <button type="button" data-mod-view="find" aria-current="false">Find Mods</button>
            <button type="button" data-mod-view="history" aria-current="false">Profiles &amp; Undo</button>
            <button type="button" data-mod-view="guide" aria-current="false">Setup Guide</button>
          </div>

          <div class="mods-view" id="modView-installed">
            <div id="patchGuardBox" class="banner" style="margin:0;" hidden></div>
            <input id="modFilterInput" type="search" placeholder="Filter installed mods" aria-label="Filter installed mods" hidden>
            <div id="vortexNotice" class="banner" style="margin:0; white-space:normal;" hidden><strong>Vortex also looks after this game's mods.</strong> <span>Use only one of the two for a game, or they undo each other's changes. To move the game here, choose <strong>Purge Mods</strong> for it in Vortex, then add its mods here.</span></div>
            <div id="modLoaderNotice" class="banner" style="margin:0; white-space:normal;" hidden></div>
            <div id="installedModsBody" class="mod-list"></div>
          </div>

          <div class="mods-view" id="modView-find" hidden>
            <form class="row" id="catalogForm">
              <input id="catalogQueryInput" type="search" placeholder="Mod name, or leave empty for popular mods" aria-label="Search mods" style="flex:1 1 220px;">
              <button class="btn" id="searchCatalogBtn" type="submit">Search</button>
            </form>
            <div id="catalogNote" class="muted" role="status"></div>
            <div id="catalogResultsBox" class="mod-list"></div>
            <details id="nexusOptionalDetails">
              <summary>
                <span>Nexus Mods</span>
                <span id="nexusOptionalStatusPill" class="pill" style="margin-left:8px;">Optional</span>
              </summary>
              <div class="stack" style="margin-top:10px;">
                <p class="muted" style="margin:0;">You don't need any of this to add mods: choose Manual Download on Nexus Mods, then Add Mod here. To skip that step, turn on download links and save your free key. The site's Mod Manager Download button then sends the mod straight to this page.</p>
                <div class="row-between">
                  <div>
                    <strong>Mod Manager Download links</strong>
                    <div id="nxmHandlerStatusText" class="muted" style="font-size:0.85rem;">Off.</div>
                  </div>
                  <button class="btn compact" id="toggleNxmBridgeBtn" type="button">Turn On</button>
                </div>
                <div class="grid">
                  <div class="stack">
                    <label class="field" for="modsNexusKeyInput">Your key
                      <input id="modsNexusKeyInput" type="password" autocomplete="off" placeholder="Paste your key">
                    </label>
                    <div id="modsNexusKeyNote" class="muted" style="font-size:0.84rem;">Not saved yet.</div>
                    <div class="muted" style="font-size:0.84rem;">Sign in and copy the Personal API Key from <a href="https://www.nexusmods.com/users/myaccount?tab=api" target="_blank" rel="noopener">your Nexus Mods account</a>.</div>
                    <div class="row">
                      <button class="btn compact" id="modsSaveNexusKeyBtn" type="button">Save Key</button>
                      <button class="btn compact" id="modsClearNexusKeyBtn" type="button">Clear Key</button>
                    </div>
                  </div>
                  <div class="stack">
                    <label class="field" for="nexusLookupInput">Mod link or number
                      <input id="nexusLookupInput" type="text" placeholder="https://www.nexusmods.com/stardewvalley/mods/541">
                    </label>
                    <div class="row">
                      <input id="nexusDomainInput" type="text" placeholder="Game name on Nexus" aria-label="Game name on Nexus" style="flex:1 1 150px;">
                      <button class="btn compact" id="runNexusLookupBtn" type="button">Look Up</button>
                    </div>
                    <div id="nexusLookupResultBox" class="stack muted" style="font-size:0.88rem;"></div>
                  </div>
                </div>
              </div>
            </details>
          </div>

          <div class="mods-view" id="modView-history" hidden>
            <h3 class="mods-subhead">Profiles</h3>
            <p class="muted" style="margin:0;">A profile remembers which mods are on, so you can switch between setups.</p>
            <div id="modProfilesBox" class="mod-list"></div>
            <form class="row" id="modProfileForm">
              <input id="modProfileNameInput" type="text" placeholder="Name for the current setup" aria-label="Profile name" style="flex:0 1 300px;">
              <button class="btn" id="saveModProfileBtn" type="submit">Save Current Setup</button>
            </form>
            <h3 class="mods-subhead" style="margin-top:10px;">Recent changes</h3>
            <p class="muted" style="margin:0;">Files are backed up before a mod is added over them or removed. Changes to every game are listed.</p>
            <div id="modRollbacksBox" class="mod-list"></div>
          </div>

          <div class="mods-view" id="modView-guide" hidden>
            <div id="modGuidesContainer" class="stack"></div>
            <div class="stack" id="guideFetchBox">
              <h3 class="mods-subhead" style="margin-top:10px;">New guides</h3>
              <label class="check-label"><input id="guideFetchSwitch" type="checkbox"> Get new and corrected guides once a day</label>
              <div class="row"><button class="btn" id="guideFetchBtn" type="button">Get New Guides</button><span class="muted" id="guideFetchText" role="status"></span></div>
              <p class="muted" style="margin:0;">They come from this app's page on GitHub, after someone has looked at them. The app sends nothing about you or your games.</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 5: EMULATION (Capability-Gated: emulation) -->
  <section id="tab-emulation" role="tabpanel" aria-labelledby="tabbtn-emulation" hidden>
    <div id="capSetup-emulation" hidden></div>
    <div id="capWorkspace-emulation" class="panel-inner">
      <div class="mods-layout">
        <aside class="mods-games" aria-label="Consoles">
          <h2>Consoles</h2>
          <div class="mods-game-list" id="emuSystemList"></div>
        </aside>
        <div class="mods-main" id="emuMain">
          <div class="mods-head">
            <div>
              <h2 id="emuHeading">Your games</h2>
              <div class="muted" id="emuMeta"></div>
            </div>
            <div class="row">
              <button class="btn" id="emuRefreshBtn" type="button">Refresh</button>
              <button class="btn primary" id="emuAddBtn" type="button">Add Games</button>
              <details class="menu" id="emuMenu">
                <summary class="btn icon-btn" aria-label="More options">&#8943;</summary>
                <div class="menu-items">
                  <button class="btn" type="button" data-launch-app="es_de">Open ES-DE on Handheld</button>
                  <button class="btn" type="button" data-launch-app="emudeck">Open EmuDeck on Handheld</button>
                  <button class="btn" type="button" data-launch-app="steam_bigpicture">Open Steam Big Picture</button>
                  <button class="btn" id="backupEmudeckSavesBtn" type="button">Back Up Emulator Saves</button>
                  <button class="btn" id="runEmudeckAuditBtn" type="button">Check for Problems</button>
                  <button class="btn" id="emuFolderBtn" type="button">Change Folder</button>
                </div>
              </details>
            </div>
          </div>
          <div class="mods-views" id="emuViewButtons">
            <button type="button" data-emu-view="games" aria-current="true">Games <span id="emuCountLabel"></span></button>
            <button type="button" data-emu-view="bios" aria-current="false">System Files</button>
            <button type="button" data-emu-view="guide" aria-current="false">Setup Guide</button>
          </div>
          <div class="mods-view" id="emuView-games">
            <div id="emuQueue" class="stack" role="status" hidden></div>
            <input id="emuFilterInput" type="search" placeholder="Search games" aria-label="Search games" hidden>
            <div id="emuGames" class="mod-list"></div>
          </div>
          <div class="mods-view" id="emuView-bios" hidden>
            <p class="muted" style="margin:0;">Some consoles need a system file, called a BIOS, copied from your own console. Drag it onto this page or choose Add Games, then pick System File.</p>
            <div id="emuBiosList" class="mod-list"></div>
            <p class="muted" style="margin:0;">This checks file names and sizes. It can't tell whether a file is damaged. PlayStation 3 and Switch system files are added inside their own emulators.</p>
          </div>
          <div class="mods-view" id="emuView-guide" hidden>
            __EMU_GUIDE__
            <h3 class="mods-subhead">Which emulator runs what</h3>
            <div class="table-wrapper" style="max-inline-size:560px;">__EMU_TABLE__</div>
            <p class="muted" style="margin:0;" id="emuInstalled"></p>
          </div>
        </div>
      </div>
      <input id="emuFileInput" type="file" multiple hidden>
    </div>
  </section>

  <!-- TAB 6: STREAMING (Capability-Gated: streaming) -->
  <section id="tab-streaming" role="tabpanel" aria-labelledby="tabbtn-streaming" hidden>
    <div id="capSetup-streaming" hidden></div>
    <div id="capWorkspace-streaming" class="panel-inner">
      <div class="grid" id="streamingGrid"></div>
      <div id="streamingInstallNote" class="muted" role="status" aria-live="polite" hidden></div>

      <article class="card">
        <div class="row-between" style="margin-bottom:8px;">
          <div>
            <h2 style="margin:0;">Check Your Gaming PC</h2>
            <p class="muted" style="margin:2px 0 0;">See whether the handheld can reach Sunshine on your gaming PC before you open Moonlight.</p>
          </div>
        </div>
        <div class="row">
          <input id="sunshineHostProbeInput" type="text" placeholder="PC address, such as 192.168.1.20" aria-label="Gaming PC address" style="max-inline-size:340px;">
          <button class="btn compact" id="probeSunshineBtn" type="button">Check PC</button>
          <span id="sunshineProbeStatus" class="muted"></span>
        </div>
      </article>

      <div class="grid">
        <article class="card">
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Controller Layouts</h2>
            <div class="row">
              <button class="btn compact" id="inspectControllerBtn" type="button">Show</button>
              <button class="btn primary compact" id="backupControllerBtn" type="button">Back Up Layouts</button>
            </div>
          </div>
          <p class="muted" style="margin-top:0;">Backs up your Steam button layouts and the ones saved by your handheld's control app.</p>
          <div id="controllerProfilesBox" class="stack muted">Choose Show to see your layouts and backups.</div>
        </article>

        <article class="card">
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Controller Test</h2>
            <div class="row">
              
              <button class="btn compact" id="toggleGamepadTesterBtn" type="button" aria-pressed="false">Start Test</button>
            </div>
          </div>
          <p class="muted" style="margin-top:0;">Check the sticks, triggers and buttons of the controller on this device. Start the test, then press any button.</p>
          <div id="gamepadTesterBox" class="stick-grid muted">Not running.</div>
        </article>
      </div>
    </div>
  </section>

  <!-- TAB 7: HEALTH & SETTINGS -->
  <section id="tab-safety" role="tabpanel" aria-labelledby="tabbtn-safety" hidden>
    <div class="panel-inner">
      <div class="grid">
        <article class="card" id="batteryHealthCard">
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Battery &amp; Sleep</h2>
            <div class="row">
              <span id="bagSafetyPill" class="pill">Inspecting...</span>
              <button class="btn compact" id="refreshBatteryBtn" type="button">Check Battery</button>
            </div>
          </div>
          <div id="batteryHealthBox" class="stack muted">
            <div>Choose Check Battery to see how the battery is holding up and what last woke the handheld.</div>
          </div>
          <div class="row" style="margin-top:12px;">
            <button class="btn primary compact" id="applyBagSafeGuardBtn" type="button">Stop It Waking in a Bag</button>
          </div>
        </article>

        <article class="card" id="startupDietCard">
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Startup Apps</h2>
            <div class="row">
              <button class="btn compact" id="refreshStartupBtn" type="button">Refresh</button>
              <button class="btn compact" id="restoreStartupBtn" type="button" disabled>Restore Original Startup Apps</button>
            </div>
          </div>
          <p class="muted" style="margin-top:0;">Turn off apps you don't need when Windows starts, for a faster start and longer battery life. Nothing is uninstalled, and you can turn them back on. Security and control apps are locked on.</p>
          <div id="startupAppsBox" class="stack muted">Choose Refresh to see them.</div>
        </article>
      </div>

      <div class="grid">
        <article class="card">
          <h2>Power Settings</h2>
          <p class="muted" style="margin-top:0;">Optional Windows settings that help on a handheld. You can undo them at any time.</p>
          <div id="presetList" class="stack"></div>
          <div style="margin-top:14px;">
            <button class="btn danger" id="restoreDefaultsBtn" type="button">Restore Saved Power Settings</button>
          </div>
        </article>

        <article class="card">
          <h2>Tabs &amp; Features</h2>
          <p class="muted" style="margin-top:0;">Turn off the ones you don't use. Your choice also applies on your other paired devices.</p>
          <div id="visibleTabsListBox" class="stack"></div>
        </article>
      </div>

      <div class="grid">
        <article class="card" id="computersCard" hidden>
          <div class="row-between" style="margin-bottom:8px;">
            <h2 style="margin:0;">Your Computers</h2>
            <button class="btn compact" id="refreshComputersBtn" type="button">Refresh</button>
          </div>
          <p class="muted" style="margin-top:0;">These computers can manage this handheld. You can use several, such as a laptop and a desktop.</p>
          <div id="computersBox" class="stack"></div>
          <details style="margin-top:12px;">
            <summary>Add another computer</summary>
            <ol class="muted" style="margin:8px 0 0; padding-left:20px; display:grid; gap:6px;">
              <li>Install Ally Companion on the other computer.</li>
              <li>Open its <strong>Setup Wizard</strong> and pair the handheld as you did here. Its PIN way needs no USB drive.</li>
              <li>That's all. This computer stays connected.</li>
            </ol>
            <p class="muted" style="margin:8px 0 0;">Your settings for games and folders are the same on all of them. The look, the Nexus key and copies of save backups belong to each computer.</p>
          </details>
        </article>

        <article class="card">
          <h2>Your Handhelds</h2>
          <p class="muted" style="margin-top:0;">Have more than one handheld? Add each one here and switch between them at the top of the page.</p>
          <div id="devicesListBox" class="stack" style="margin-bottom:12px;"></div>
          <details id="deviceProfileDetails">
            <summary>Add a handheld</summary>
            <div class="stack" style="margin-top:10px;">
              <input id="devEditIdInput" type="hidden" value="">
              <label class="field">Display Name <input id="devNameInput" type="text" placeholder="Living Room ROG Ally X"></label>
              <label class="field">Where is it?
                <select id="devModeSelect">
                  <option value="remote_ssh">A handheld on my network</option>
                  <option value="local_handheld">This device</option>
                </select>
              </label>
              <label class="field">Handheld address <input id="devHostInput" type="text" placeholder="192.168.1.45"></label>
              <label class="field">Windows Account Name <input id="devUserInput" type="text" placeholder="Account folder in C:\Users\"></label>
              <label class="field">MAC address (optional) <span class="muted" style="font-weight:400;">Lets you wake it from here. On the handheld, it is in Settings, Network &amp; internet, Wi-Fi, Hardware properties.</span> <input id="devMacInput" type="text" placeholder="AA:BB:CC:DD:EE:FF"></label>
              <div class="row">
                <button class="btn primary" id="saveDeviceProfileBtn" type="button">Save Handheld</button>
                <button class="btn" id="resetDeviceProfileFormBtn" type="button">Clear Form</button>
              </div>
            </div>
          </details>
        </article>

        <article class="card" id="tailscaleOptionalCard">
          <div class="row-between" style="margin-bottom:6px;">
            <h2 style="margin:0;">Use It Away From Home (Optional)</h2>
            <span id="tailscaleStatusPill" class="pill">Optional</span>
          </div>
          <p class="muted" style="margin-top:0;">At home you don't need this. Tailscale is a free app that lets your computer and handheld reach each other securely from anywhere.</p>
          <div id="tailscalePrereqsBox" class="prereq-grid" style="margin-bottom:10px;"></div>
          <div class="row">
            <button class="btn compact" id="installTailscaleBtn" type="button">Install Tailscale</button>
            <button class="btn compact" id="refreshTailscaleBtn" type="button">Check Status</button>
            <button class="btn ghost compact" id="hideTailscaleCardBtn" type="button">Hide Card</button>
          </div>
          <div id="tailscaleFeedbackBox" class="muted" style="margin-top:8px;" hidden></div>
          <details style="margin-top:10px;">
            <summary>How to set up Tailscale</summary>
            <ol id="tailscaleWalkthroughList" class="muted" style="margin:8px 0 0; padding-left:20px; display:grid; gap:6px;"></ol>
          </details>
        </article>
      </div>

      <article class="card" id="lookEntryCard">
        <div class="row-between">
          <div>
            <h2 style="margin:0 0 4px;">Look &amp; Feel</h2>
            <p class="muted" style="margin:0;">Themes, colors, text size, and the order of the pages.</p>
          </div>
          <button class="btn" id="openLookBtn" type="button">Change the Look</button>
        </div>
      </article>

      <article class="card" id="updatesCard">
        <div class="row-between">
          <div>
            <h2 style="margin:0 0 4px;">Get Updates</h2>
            <p id="updatesCardText" class="muted" style="margin:0;" role="status">Checking this version...</p>
          </div>
          <div class="row"><button class="btn" id="checkUpdatesBtn" type="button">Check for a New Version</button><button class="btn" id="earlierBtn" type="button">Earlier Versions</button></div>
        </div>
        <label class="check-label" style="margin-top:10px;"><input id="updateCheckSwitch" type="checkbox"> Look for a new version once a day</label>
        <p class="muted" style="margin:8px 0 0;">Nothing is installed without asking you. The check asks GitHub for the newest version and sends nothing about you or your games.</p>
      </article>

      <article class="card">
        <h2 style="margin:0 0 4px;">Game Info</h2>
        <p class="muted" style="margin:0 0 10px;">Choose a game's name on Storage &amp; Captures or Emulation to see its picture, a short description and when it came out.</p>
        <label class="check-label"><input id="gameInfoSwitch" type="checkbox"> Look games up on Steam's store and Wikipedia</label>
        <p class="muted" style="margin:8px 0 0;">Off unless you turn it on. It sends only the name or Steam number of the game you open. Turning it off removes what was saved.</p>
      </article>

      <article class="card">
        <div class="row-between">
          <div>
            <h2 style="margin:0 0 4px;">Settings Backup &amp; Nexus Mods</h2>
            <p class="muted" style="margin:0;">Save your Ally Companion settings to a file, or load them on another computer. Keys and passwords are left out.</p>
          </div>
          <div class="row">
            <button class="btn" id="exportConfigBtn" type="button">Export Settings</button>
            <label class="btn" for="importConfigFileInput" style="cursor:pointer;">Import Settings<input id="importConfigFileInput" type="file" accept=".json" hidden></label>
          </div>
        </div>
        <details style="margin-top:12px;">
          <summary>Nexus Mods key (optional)</summary>
          <div class="stack" style="margin-top:10px;">
            <label class="field">Personal Nexus Mods API Key
              <input id="settingsNexusKeyInput" type="password" autocomplete="off" placeholder="Leave blank unless using Nexus metadata lookup">
              <span id="nexusKeyMaskNote" class="muted" style="font-weight:400; font-size:0.84rem;">Not saved yet. You can find and add mods without it.</span>
            </label>
            <div class="row">
              <button class="btn compact" id="saveNexusKeyBtn" type="button">Save Key</button>
              <button class="btn compact" id="clearNexusKeyBtn" type="button">Clear Key</button>
            </div>
          </div>
        </details>
      </article>

      <details class="card">
        <summary>Technical details and removing remote access</summary>
        <div class="grid" style="margin-top:14px; align-items:start;">
          <div class="stack">
            <strong>Hardware and Windows</strong>
            <div id="detailedHardwareReadonlyTable" class="kv-list muted">Connect to see the details.</div>
          </div>
          <div class="stack">
            <strong>What Ally Companion won't touch</strong>
            <ul class="muted clean">
              <li>Drivers, BIOS, video memory, fans and power limits.</li>
              <li>Windows security, and how Windows updates drivers.</li>
              <li>Windows system folders, and the control app from the maker of your handheld.</li>
            </ul>
            <strong style="margin-top:8px;">Remove remote access</strong>
            <span class="muted">After this, no computer you paired can connect to the handheld until you pair it again. Your games and saves stay. To remove only one of several, use <strong>Your Computers</strong> on this page.</span>
            <ol class="step-list" style="margin:0;">
              <li>On the handheld, open Ally Companion, find this same page and copy the line below.</li>
              <li>Press and hold the handheld's Start button (or right-click it) and choose <strong>Terminal (Admin)</strong>.</li>
              <li>Paste the line there and press Enter.</li>
            </ol>
            <div class="row-between" style="align-items:center;">
              <code id="removeRemoteLine" style="overflow-wrap:anywhere; user-select:all; flex:1 1 220px;">foreach ($f in "AllyCompanion\app", "Programs\Ally Companion\_internal") { $s = "$env:LOCALAPPDATA\$f\setup\Undo-Handheld-Remote.ps1"; if (Test-Path $s) { powershell -ExecutionPolicy Bypass -File $s; break } }</code>
              <button class="btn compact" id="copyRemoveRemoteBtn" type="button">Copy</button>
            </div>
            <span class="muted">Did you let phones connect to the handheld directly, with Setup-Handheld-Mobile? Then also run Undo-Handheld-Mobile.ps1 from the same folder.</span>
          </div>
        </div>
      </details>
    </div>
    <div id="lookPage" class="panel-inner">
      <article class="card stack" id="lookCard">
        <button class="btn compact" id="closeLookBtn" type="button" style="justify-self:start;">&larr; Health &amp; Settings</button>
        <div class="row-between">
          <h2 style="margin:0;" id="lookTitle" tabindex="-1">Look &amp; Feel</h2>
          <div class="row">
            <button class="btn" id="newThemeBtn" type="button">Make Your Own Theme</button>
            <button class="btn" id="resetLookBtn" type="button">Reset</button>
          </div>
        </div>
        <p class="muted" style="margin:0;">Every choice shows at once and stays after a restart. It belongs to this computer, so your other devices keep their own look. Export Settings takes it along.</p>
        <form id="themeEditor" class="theme-editor" hidden>
          <h3 id="themeEditorTitle" style="margin:0;" tabindex="-1">Your own theme</h3>
          <p class="muted" style="margin:0;">The whole page shows your theme while you change it. Nothing is kept until you choose Save Theme.</p>
          <label class="field">Name <input id="ownName" type="text" maxlength="40" autocomplete="off"></label>
          <div class="look-grid" id="ownColors"></div>
          <div class="look-grid">
            <label class="field">Letters <select id="ownFont"><option value="">Standard</option><option value="round">Round</option><option value="serif">Like a book</option><option value="mono">Like a typewriter</option></select></label>
            <label class="field">Corners <select id="ownCorners"><option value="">Standard</option><option value="sharp">Sharp</option><option value="soft">Very round</option></select></label>
            <label class="field">Background drawing <select id="ownPattern"><option value="">None</option><option value="stars">Stars</option><option value="dots">Dots</option><option value="grid">Grid</option><option value="pixels">Pixels</option><option value="scanlines">Lines of an old screen</option><option value="rain">Rain</option><option value="felt">Cloth</option></select></label>
          </div>
          <label class="check-label"><input id="ownBoth" type="checkbox"> Also make a matching light or dark version, so that the theme can follow this computer</label>
          <div class="row" aria-hidden="true"><span class="pill ok">All good</span><span class="pill warn">Take a look</span><span class="pill danger">Problem</span><span class="pill accent">Chosen</span><span class="muted">Small text looks like this.</span></div>
          <p id="ownNote" class="muted" style="margin:0;" role="status"></p>
          <div class="row">
            <button class="btn primary" type="submit">Save Theme</button>
            <button class="btn" id="cancelThemeBtn" type="button">Cancel</button>
            <button class="btn" id="randomThemeBtn" type="button">Surprise Me</button>
          </div>
          <details>
            <summary>Share this theme, or use one from someone else</summary>
            <div class="stack" style="margin-top:10px;">
              <label class="field">Theme code <textarea id="themeCode" rows="4" spellcheck="false"></textarea></label>
              <div class="row"><button class="btn compact" id="copyThemeCodeBtn" type="button">Copy Code</button><button class="btn compact" id="useThemeCodeBtn" type="button">Use This Code</button></div>
            </div>
          </details>
        </form>
        <div id="themeGallery" class="stack"></div>
        <div class="look-grid">
          <label class="field">Light or dark <select id="lookBrightness"><option value="auto">Match my computer</option><option value="light">Light</option><option value="dark">Dark</option></select></label>
          <label class="field">Text size <select id="lookTextSize"><option value="90">Small</option><option value="100">Normal</option><option value="110">Large</option><option value="125">Larger</option><option value="150">Largest</option></select></label>
          <label class="field">Spacing <select id="lookSpacing"><option value="compact">Compact</option><option value="normal">Normal</option><option value="roomy">Roomy</option></select></label>
          <label class="field">Page to start with <select id="lookStart"></select></label>
        </div>
        <p id="lookOnly" class="muted" style="margin:0;" role="status"></p>
        <div class="stack" role="group" aria-labelledby="accentTitle">
          <strong id="accentTitle">Accent color</strong>
          <div id="accentRow" class="row"></div>
        </div>
        <label class="check-label"><input id="lookDecorations" type="checkbox"> Show the quiet drawing behind the page, for themes that have one</label>
        <details>
          <summary>Order of the pages</summary>
          <ol id="pageOrder" class="page-order" style="margin-top:10px;"></ol>
          <p class="muted" style="margin:8px 0 0;">To hide a page you don't use, see Tabs &amp; Features.</p>
        </details>
      </article>
    </div>
  </section>

  <!-- TAB 8: HELP -->
  <section id="tab-help" role="tabpanel" aria-labelledby="tabbtn-help" hidden>
    <div class="panel-inner">
      <article class="card">
        <div class="row-between">
          <div style="flex:1 1 320px;">
            <h2 style="margin:0 0 4px;">Something Doesn't Work?</h2>
            <p class="muted" style="margin:0;">Look at the answers below first. If they don't help, tell us about it. The app puts together what helps to find the cause.</p>
          </div>
          <button class="btn" id="reportBtn" type="button">Details for a Problem Report</button>
        </div>
      </article>
      __HELP_CARDS_HTML__
    </div>
  </section>
</main>

<!-- DIALOG: TRAVEL & FLIGHT CHECK -->
<dialog id="travelDialog" closedby="any" aria-labelledby="travelDialogTitle">
  <div class="stack">
    <div class="row-between">
      <div class="row">
        <h1 id="travelDialogTitle" style="margin:0; font-size:1.25rem;">Travel &amp; Flight Check</h1>
        <span id="travelScoreBadge" class="pill">Checking...</span>
      </div>
      <div class="row">
        <button class="btn compact" id="refreshTravelBtn" type="button">Re-Check</button>
        <form method="dialog" style="margin:0;"><button class="btn compact" value="cancel" type="submit">Close</button></form>
      </div>
    </div>
    <p class="muted" style="margin:0;">Checks the battery, sleep settings, free space, Steam offline login, latest save backup, and anything still running in the background. It changes nothing.</p>
    <div id="travelChecksContainer" class="stack">
      <div class="muted">Checking...</div>
    </div>
    <div class="row-between" style="padding-top:8px; border-top:1px solid var(--border);">
      <span id="travelCheckedAtLabel" class="muted" style="font-size:0.84rem;"></span>
      <div class="row">
        <button class="btn compact" id="travelApplyWakeGuardBtn" type="button">Stop It Waking in a Bag</button>
        <button class="btn compact" id="travelBackupSavesBtn" type="button">Back Up Saves</button>
        <button class="btn primary compact" id="travelHibernateNowBtn" type="button">Hibernate Now</button>
      </div>
    </div>
  </div>
</dialog>

<!-- DIALOG: UNSTICK FROZEN GAME -->
<dialog id="rescueDialog" closedby="any" aria-labelledby="rescueDialogTitle">
  <div class="stack">
    <div class="row-between">
      <h1 id="rescueDialogTitle" style="margin:0; font-size:1.25rem;">Unstick Frozen Game</h1>
      <div class="row">
        <button class="btn compact" id="refreshRescueBtn" type="button">Refresh List</button>
        <form method="dialog" style="margin:0;"><button class="btn compact" value="cancel" type="submit">Close</button></form>
      </div>
    </div>
    <p class="muted" style="margin:0;">Choose the game that's stuck. Try Close Gracefully first. Force Close loses anything you haven't saved. Windows itself can't be closed from here.</p>
    <div id="rescueFeedbackBanner" class="banner" hidden></div>
    <div id="rescueProcessesContainer" class="stack">
      <div class="muted">Looking for running games...</div>
    </div>
  </div>
</dialog>

<!-- DIALOG: ADD GAMES -->
<dialog id="emuAddDialog" aria-labelledby="emuAddTitle">
  <div class="stack">
    <h1 id="emuAddTitle" style="margin:0; font-size:1.25rem;">Add games to the handheld</h1>
    <p class="muted" style="margin:0;">Check the console for each file. Files already on the handheld are never replaced.</p>
    <div id="emuAddList" class="mod-list" style="max-block-size:50vh; overflow:auto;"></div>
    <div id="emuAddNote" class="muted" role="status"></div>
    <div class="row" style="justify-content:flex-end;">
      <button class="btn" id="emuAddCancelBtn" type="button">Cancel</button>
      <button class="btn primary" id="emuAddStartBtn" type="button">Copy to Handheld</button>
    </div>
  </div>
</dialog>

<!-- DIALOG: EMULATION FOLDER -->
<dialog id="emuFolderDialog" aria-labelledby="emuFolderTitle">
  <div class="stack">
    <h1 id="emuFolderTitle" style="margin:0; font-size:1.25rem;">Emulation folder</h1>
    <label class="field">Folder on the handheld
      <input id="emuCustomRootInput" type="text" placeholder="D:\Emulation">
    </label>
    <p class="muted" style="margin:0;">This is the folder that contains <code>roms</code>. If it has no <code>roms</code> folder yet, one is created.</p>
    <div class="row" style="justify-content:flex-end;">
      <button class="btn" id="emuFolderCancelBtn" type="button">Cancel</button>
      <button class="btn primary" id="saveEmuRootBtn" type="button">Save Folder</button>
    </div>
  </div>
</dialog>

<!-- DIALOG: STEP-BY-STEP SETUP WIZARD -->
<dialog id="setupDialog" aria-labelledby="wizardDialogTitle">
  <div class="stack">
    <div class="row-between">
      <h1 id="wizardDialogTitle" style="margin:0; font-size:1.25rem;">Setup Wizard</h1>
      <form method="dialog" style="margin:0;"><button class="btn compact" value="cancel" type="submit">Close</button></form>
    </div>

    <div class="wizard-steps" aria-label="Setup Wizard Progress">
      <div class="wiz-step-pill active" data-wiz-pill="1">1. This Device</div>
      <div class="wiz-step-pill" data-wiz-pill="2">2. Connect</div>
      <div class="wiz-step-pill" data-wiz-pill="3">3. Check</div>
      <div class="wiz-step-pill" data-wiz-pill="4">4. First Backup</div>
    </div>

    <div id="wizStep1" class="stack">
      <strong>Which device is this?</strong>
      <div class="stack" id="wizModeChoices">
        <button class="choice-card" type="button" data-choice-mode="remote_ssh">
          <strong>This is my computer</strong>
          <span class="muted">A Windows PC or a Mac. You look after your handheld from here, over your home Wi-Fi.</span>
        </button>
        <button class="choice-card" type="button" id="wizChoiceLocalCard" data-choice-mode="local_handheld">
          <span class="row-between">
            <strong>This is my handheld</strong>
            <span class="pill" id="wizChoiceLocalBadge" hidden>Windows Handheld Only</span>
          </span>
          <span class="muted" id="wizChoiceLocalSub">For example a ROG Ally, a Legion Go or an MSI Claw. You can connect it to your computer or use it on its own.</span>
        </button>
        <button class="choice-card" type="button" data-choice-mode="demo">
          <strong>Just look around</strong>
          <span class="muted">See the app with made-up data. Nothing is connected or changed.</span>
        </button>
      </div>
      <div id="wizMacAppBox" class="card" style="padding:12px; background:var(--surface-2);" hidden>
        <div class="row-between">
          <div>
            <strong>Add Ally Companion to your Mac's Applications</strong>
            <div class="muted" id="wizInstallMacAppStatus" style="font-size:0.86rem;">Then open it with Command + Space, like any other app.</div>
          </div>
          <button class="btn compact" id="wizInstallMacAppBtn" type="button">Add to Applications</button>
        </div>
      </div>

      <label class="field" hidden>Mode Select
        <select id="cfgMode">
          <option value="remote_ssh">Manage Handheld From This PC or Mac</option>
          <option value="local_handheld">Run Directly on This Windows Handheld</option>
        </select>
      </label>
    </div>

    <div id="wizStep2" class="stack" hidden>
      <div id="preflightSummaryBox" class="card" style="padding:12px; background:var(--surface-2);">Checking this computer...</div>

      <div id="remoteFields" class="stack">
        <div id="findHandheld" class="stack">
          <strong>Do this on your handheld</strong>
          <ol class="muted steps-list">
            <li>Turn it on and connect it to the same home Wi-Fi as this computer.</li>
            <li>Open a browser there, such as Edge, and go to <strong style="overflow-wrap:anywhere;">__GUIDE_PAGE__</strong>. Choose <strong>Download for Windows</strong>.</li>
            <li>Open the file you downloaded, <strong>Ally-Companion-Setup.exe</strong>. If a blue window says <strong>Windows protected your PC</strong>, choose <strong>More info</strong>, then <strong>Run anyway</strong>.</li>
            <li>Go through the installer. At the end, Ally Companion opens on the handheld.</li>
            <li>There, choose <strong>This is my handheld</strong>, then <strong>Connect It to My Computer</strong>.</li>
          </ol>
          <div class="card stack" id="foundHandhelds" style="padding:12px;" role="status" aria-live="polite"></div>
          <details id="notFoundHelp" hidden>
            <summary>My handheld doesn't show up</summary>
            <ul class="muted" style="margin:8px 0 0; padding-left:20px; display:grid; gap:6px;">
              <li>The handheld has to say <strong>Waiting for your computer</strong>. Look at its screen.</li>
              <li>Both have to be on the same Wi-Fi at home, not on a guest network.</li>
              <li>If you use a VPN on one of them, turn it off for now.</li>
              <li>Some Wi-Fi routers don't let devices see each other. Then open <strong>Other ways to connect</strong> below and type the address that the handheld shows.</li>
            </ul>
          </details>
        </div>
        <div class="card stack" id="pinPairVerifyBox" style="padding:16px; justify-items:center; text-align:center;" tabindex="-1" hidden>
          <span id="pinPairAsk">Your handheld now shows three codes. Tap this one there:</span>
          <code class="big-code" id="pinPairVerifyCode"></code>
          <span class="muted" id="pinPairStatus" role="status">If the handheld doesn't show this code, choose Cancel here and None of these there.</span>
          <strong id="pinPairTimeLeft" role="timer"></strong>
          <div class="row" style="justify-content:center;">
            <button class="btn primary" id="pinPairMatchBtn" type="button">I Tapped It</button>
            <button class="btn" id="pinPairAgainBtn" type="button">New Code</button>
            <button class="btn" id="pinPairCancelBtn" type="button">Cancel</button>
          </div>
        </div>

        <details id="otherWays">
          <summary>Other ways to connect</summary>
          <div class="stack" style="margin-top:8px;">
        <details id="pinPairing">
          <summary>Type the address of the handheld</summary>
          <div class="stack" style="margin-top:8px;">
            <span class="muted">The handheld shows its address while it waits for your computer. The PIN is only for the older pairing file, <strong>Pair-This-Handheld.zip</strong> from <span style="overflow-wrap:anywhere;">__PAIR_PAGE__</span>, which shows one.</span>
            <div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));">
              <label class="field">Handheld address
                <input id="pinPairHostInput" type="text" placeholder="192.168.1.45" autocomplete="off">
              </label>
              <label class="field">PIN, if it shows one
                <input id="pinPairCodeInput" type="text" inputmode="numeric" maxlength="7" placeholder="6 numbers" autocomplete="off">
              </label>
            </div>
            <div><button class="btn compact" id="connectByAddressBtn" type="button">Connect</button></div>
          </div>
        </details>

        <details id="usbPairing">
          <summary>No internet on the handheld, or connected before? Use a USB drive</summary>
          <div class="stack" style="margin-top:8px;">
            <ol class="muted" style="margin:0; padding-left:20px;">
              <li>Download the pairing file made for this computer: <button class="btn compact" id="wizDownloadZipBtn" type="button">Download Pair-This-Handheld.zip</button></li>
              <li>Copy it to your handheld with a USB drive or a cloud folder such as OneDrive. Extract it there and double-click <strong><code>1-Double-Click-To-Pair-Handheld.cmd</code></strong>.</li>
              <li>Wait for <strong>Pairing setup succeeded!</strong> and leave that window open. It shows the two details to type below. If it says <strong>Do this first</strong>, do that before you connect.</li>
            </ol>
            <div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));">
              <label class="field">Handheld address
                <input id="cfgHost" placeholder="192.168.1.45" autocomplete="off">
              </label>
              <label class="field">Windows Account Name on the handheld
                <input id="cfgUser" placeholder="Shown in the pairing window" autocomplete="off">
              </label>
            </div>
            <div id="discoveredPeersBox" class="stack" hidden></div>
          </div>
        </details>

        <details>
          <summary>Advanced</summary>
          <div class="stack" style="margin-top:8px;">
            <label class="row" style="font-size:0.9rem; font-weight:600;">
              <input id="wizInstallLocalAppChk" type="checkbox" checked>
              <span>Also install Ally Companion on the handheld and keep both in sync</span>
            </label>
            <label class="field">Pairing key file on this computer
              <input id="cfgKey" placeholder="%USERPROFILE%\.ssh\id_ed25519_ally_companion">
            </label>
            <div class="muted" id="keyFingerprintLabel">The private key never leaves this computer.</div>
          </div>
        </details>
          </div>
        </details>
      </div>

      <div id="handheldFields" class="stack" hidden>
        <div id="handheldChoice" class="stack">
          <strong>How do you want to use this handheld?</strong>
          <button class="choice-card" type="button" id="connectToComputerBtn">
            <strong>Connect It to My Computer</strong>
            <span class="muted">Back up saves, add mods and get screenshots from your Windows PC or Mac. You can still use the app here too.</span>
          </button>
          <button class="choice-card" type="button" id="useOnItsOwnBtn">
            <strong>Use It on Its Own</strong>
            <span class="muted">No computer needed, and nothing can connect to this handheld. You can still connect a computer later.</span>
          </button>
        </div>
        <div id="handheldHome" class="stack" hidden>
          <strong>Are you at home?</strong>
          <span>Windows treats your network <strong id="handheldHomeName"></strong> as a public one, so your computer can't reach this handheld. If it is your own network at home, Ally Companion can tell Windows so.</span>
          <span class="muted">Choose No in a hotel, a café, at school or at work, because others there could try to reach this handheld.</span>
          <div class="row">
            <button class="btn primary" id="handheldHomeYesBtn" type="button">Yes, This Is My Home</button>
            <button class="btn" id="handheldHomeNoBtn" type="button">No</button>
          </div>
        </div>
        <div id="handheldWaiting" class="card stack" style="padding:16px;" hidden>
          <div role="status" aria-live="polite" class="stack" id="handheldStage"></div>
          <div class="row"><button class="btn" id="handheldStopBtn" type="button">Cancel</button></div>
        </div>
      </div>
    </div>

    <div id="wizStep3" class="stack" hidden>
      <strong>Connection Test</strong>
      <div id="wizTestResultBox" class="card muted" style="background:var(--surface-2);">Connecting...</div>
    </div>

    <div id="wizStep4" class="stack" hidden>
      <strong>Back up your saves</strong>
      <p class="muted" style="margin:0;">You are connected. Next, back up your game saves. You choose the games before anything is copied. You can also have the power button turn the handheld fully off, so it stays off in a bag.</p>
      <div class="row">
        <button class="btn primary" id="wizBackupNowBtn" type="button">Find My Saves</button>
        <button class="btn" id="wizHibernatePresetBtn" type="button">Change the Power Button</button>
        <button class="btn" id="wizDeployLocalAppBtn" type="button">Update App on Handheld</button>
      </div>
      <div id="wizStep4Status" class="muted"></div>
    </div>

    <div id="setupError" class="banner error" role="alert" hidden></div>

    <div class="row-between" style="margin-top:4px;">
      <button class="btn" id="wizBackBtn" type="button" hidden>Back</button>
      <div class="row" style="margin-left:auto;">
        <button class="btn primary" id="wizNextBtn" type="button">Next Step</button>
      </div>
    </div>
  </div>
</dialog>

<!-- DIALOG: CAPTURE VIEWER -->
<dialog id="mediaViewer" aria-labelledby="mvTitle">
  <div class="mv-frame" id="mvFrame">
    <div class="mv-bar">
      <div class="mv-title"><strong id="mvTitle"></strong><span id="mvMeta" role="status"></span></div>
      <button class="btn icon-btn" id="mvZoomOutBtn" type="button" aria-label="Zoom out" title="Zoom out (-)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14"/></svg></button>
      <button class="btn" id="mvZoomLabel" type="button" title="Actual size (1)">100%</button>
      <button class="btn icon-btn" id="mvZoomInBtn" type="button" aria-label="Zoom in" title="Zoom in (+)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M12 5v14"/></svg></button>
      <button class="btn" id="mvFitBtn" type="button" title="Fit to window (0)">Fit</button>
      <button class="btn" id="mvFullBtn" type="button" title="Full screen (F)" aria-pressed="false">Full Screen</button>
      <button class="btn primary" id="mvDownloadBtn" type="button" title="Download (D)">Download</button>
      <button class="btn icon-btn" id="mvCloseBtn" type="button" autofocus aria-label="Close" title="Close (Esc)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
    </div>
    <div class="mv-stage" id="mvStage">
      <img id="mvImg" alt="" draggable="false" hidden>
      <div class="mv-note" id="mvNote" hidden></div>
      <button class="mv-nav" id="mvPrevBtn" type="button" aria-label="Previous capture"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>
      <button class="mv-nav" id="mvNextBtn" type="button" aria-label="Next capture"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg></button>
    </div>
  </div>
</dialog>

<!-- DIALOG: FOMOD WIZARD -->
<dialog id="fomodDialog" aria-labelledby="fomodDialogTitle">
  <div class="stack">
    <div class="row-between">
      <h1 id="fomodDialogTitle" style="margin:0; font-size:1.2rem;">Choose Mod Options</h1>
      <form method="dialog" style="margin:0;"><button class="btn compact" value="cancel" type="submit">Cancel</button></form>
    </div>
    <div id="fomodStepIndicator" class="muted"></div>
    <div id="fomodGroupsContainer" class="stack"></div>
    <div class="row-between">
      <button class="btn" id="fomodPrevBtn" type="button">Previous</button>
      <button class="btn primary" id="fomodNextInstallBtn" type="button">Next</button>
    </div>
  </div>
</dialog>

<!-- DIALOG: WHICH FOLDER A MOD GOES INTO -->
<dialog id="placeDialog" aria-labelledby="placeTitle">
  <form class="stack" id="placeForm">
    <h1 id="placeTitle" style="margin:0; font-size:1.2rem;"></h1>
    <p class="muted" id="placeIntro" style="margin:0;"></p>
    <fieldset class="stack place-choices" id="placeChoices"></fieldset>
    <label class="check-row"><input id="placeOwnChk" type="checkbox"> <span id="placeOwnText"></span></label>
    <div id="placePreview" class="place-preview" role="status"></div>
    <div id="placeNotes" class="stack"></div>
    <label class="check-row" id="placeRisk" hidden><input id="placeRiskChk" type="checkbox"> <span id="placeRiskText"></span></label>
    <div class="row" style="justify-content:flex-end;">
      <button class="btn" id="placeCancelBtn" type="button">Cancel</button>
      <button class="btn primary" id="placeAddBtn" type="submit">Add Mod</button>
    </div>
  </form>
</dialog>

<!-- DIALOG: A GUIDE OF ONE'S OWN -->
<dialog id="guideDialog" aria-labelledby="guideTitle">
  <form class="stack" id="guideForm" novalidate>
    <h1 id="guideTitle" style="margin:0; font-size:1.2rem;"></h1>
    <p class="muted" style="margin:0;">Fill in what the mod's page says. The app then suggests this folder and shows these steps for the game. You can leave out what you don't know.</p>
    <label>How are most mods added?
      <select id="guideHow">
        <option value="inside">Copied into the game's folder</option>
        <option value="outside">Copied to another place, such as Documents</option>
        <option value="tool">With a mod tool of their own</option>
        <option value="workshop">Only through the Steam Workshop</option>
      </select>
    </label>
    <div class="stack" data-guide-for="inside">
      <div id="guidePlaces" class="stack"></div>
      <div><button class="btn compact" id="guideMorePlacesBtn" type="button">Add Another Folder</button></div>
    </div>
    <label data-guide-for="outside">Which place?
      <input id="guideOutside" type="text" autocomplete="off" placeholder="Documents, My Games, the game's name, Mods">
    </label>
    <div class="guide-pair" data-guide-for="tool">
      <label>Name of the tool <input id="guideToolName" type="text" autocomplete="off"></label>
      <label>Its page <input id="guideToolUrl" type="url" autocomplete="off" placeholder="https://"></label>
    </div>
    <details id="guideMore"><summary>More details: loader, other steps, warnings</summary><div class="stack" style="margin-block-start:12px;">
    <div class="guide-pair">
      <label>Loader the mods need, if any <input id="guideLoaderName" type="text" autocomplete="off" placeholder="BepInEx, for example"></label>
      <label>The loader's page <input id="guideLoaderUrl" type="url" autocomplete="off" placeholder="https://"></label>
    </div>
    <label class="check-row"><input id="guideLoaderAll" type="checkbox"> <span>Every mod needs this loader</span></label>
    <label class="check-row"><input id="guideWorkshop" type="checkbox"> <span>The game has mods on the Steam Workshop too</span></label>
    <label>Other steps, one on each line <textarea id="guideSteps" rows="3" placeholder="Switch the mod on in the game's Mods menu."></textarea></label>
    <label>Warning about playing online, if there is one <input id="guideOnline" type="text" autocomplete="off"></label>
    </div></details>
    <label>Where does this come from? <input id="guideSource" type="url" autocomplete="off" placeholder="https://"><span class="muted">A link to the page that says so. You only need it to share the guide.</span></label>
    <label class="check-row"><input id="guideTried" type="checkbox"> <span>I added a mod this way, and it worked in the game</span></label>
    <div id="guideProblems" class="banner error" role="alert" hidden></div>
    <div class="row" style="justify-content:flex-end;">
      <button class="btn danger" id="guideRemoveBtn" type="button" hidden style="margin-inline-end:auto;">Remove My Guide</button>
      <button class="btn" id="guideCancelBtn" type="button">Cancel</button>
      <button class="btn" id="guideShareBtn" type="button">Save and Share...</button>
      <button class="btn primary" type="submit">Save</button>
    </div>
  </form>
</dialog>

<!-- DIALOG: SHARE A GUIDE -->
<dialog id="guideShareDialog" aria-labelledby="guideShareTitle">
  <div class="stack">
    <h1 id="guideShareTitle" style="margin:0; font-size:1.2rem;">Share this guide</h1>
    <p style="margin:0;">The guide passed the app's checks. This is all that will be public:</p>
    <pre id="guideShareText" class="guide-text" tabindex="0"></pre>
    <ol class="mods-guide">
      <li><div>Open GitHub and sign in. An account is free. Your GitHub name will be public with the guide.</div></li>
      <li><div>If GitHub offers <strong>Fork this repository</strong>, choose it. That makes a copy of your own to work in.</div></li>
      <li><div>The guide is filled in for you. If the large box is empty or shows an older guide, choose <strong>Copy</strong> here and replace everything in the box with it. The file's name is <code id="guideShareFile"></code>.</div></li>
      <li><div>Choose <strong>Commit changes</strong> or <strong>Propose changes</strong>, then <strong>Create pull request</strong>.</div></li>
      <li id="guideChangesStep" hidden><div>The next page asks what this is for. Choose <strong>Copy What Changed</strong> and replace the text there with it:
        <pre id="guideChangesText" class="guide-text" tabindex="0" style="margin:8px 0;"></pre>
        <button class="btn" id="guideCopyChangesBtn" type="button">Copy What Changed</button></div></li>
      <li><div>Choose <strong>Create pull request</strong> once more to send it.</div></li>
    </ol>
    <p class="muted" style="margin:0;">GitHub runs the same checks again, and then someone looks at it. If it is accepted, others get it with the next version, or sooner if they turned on new guides. The app tells them that guides come from the community and may need adjusting on their computer.</p>
    <div class="row" style="justify-content:flex-end;">
      <button class="btn" id="guideShareCloseBtn" type="button">Close</button>
      <button class="btn" id="guideCopyBtn" type="button">Copy</button>
      <a class="btn primary" id="guideShareLink" href="https://github.com/tylerbarna/ally-companion-app" target="_blank" rel="noopener">Open GitHub</a>
    </div>
  </div>
</dialog>

<!-- DIALOG: ADD CUSTOM MODDABLE GAME FOLDER -->
<dialog id="playniteDialog" aria-labelledby="playniteTitle">
  <div class="stack">
    <h1 id="playniteTitle" style="margin:0; font-size:1.25rem;">Import from Playnite</h1>
    <div class="muted">If you used Playnite, you can bring your play time along. In Playnite, export your sessions with the GameActivity add-on, or copy the files from its data folder. Then choose the CSV or JSON files here. Playnite itself is not opened or changed. What you import stays on this computer.</div>
    <div id="playniteBody" class="stack" role="status"></div>
    <div id="playniteImports" class="stack"></div>
    <div class="row" style="justify-content:flex-end;">
      <button class="btn" id="playniteCloseBtn" type="button">Close</button>
      <button class="btn" id="playniteFilesBtn" type="button">Choose Files</button>
      <button class="btn primary" id="playniteAddBtn" type="button" hidden>Import</button>
    </div>
    <input id="playniteInput" type="file" multiple accept=".csv,.json,.txt" hidden>
  </div>
</dialog>
<dialog id="customGameDialog" aria-labelledby="customGameTitle">
  <div class="stack">
    <h1 id="customGameTitle" style="margin:0; font-size:1.2rem;">Add a Game Folder</h1>
    <label class="field">Name of the game <input id="customGameNameInput" type="text" placeholder="My Game"></label>
    <label class="field">Its folder on the handheld <input id="customGameDirInput" type="text" placeholder="D:\Games\MyGame"></label>
    <label class="field">How its mods are added
      <select id="customGameAdapterSelect">
        <option value="generic">I choose the folder (most games)</option>
        <option value="smapi">Stardew Valley (SMAPI)</option>
        <option value="bepinex">Unity / BepInEx</option>
        <option value="cyberpunk">Cyberpunk 2077</option>
        <option value="balatro">Balatro (Lovely)</option>
        <option value="celeste">Celeste (Everest)</option>
        <option value="hollow-knight">Hollow Knight (Lumafly)</option>
        <option value="bg3">Baldur's Gate 3 (.pak)</option>
      </select>
    </label>
    <div class="row" style="justify-content:flex-end;">
      <form method="dialog" style="margin:0;"><button class="btn" value="cancel" type="submit">Cancel</button></form>
      <button class="btn primary" id="saveCustomGameBtn" type="button">Add Game Folder</button>
    </div>
  </div>
</dialog>

<!-- DIALOG: PHONE COMPANION (Progressive Enable -> Live Countdown QR) -->
<dialog id="mobilePairDialog" closedby="any" aria-labelledby="mobilePairTitle">
  <div class="stack">
    <div class="row-between">
      <h1 id="mobilePairTitle" style="margin:0; font-size:1.22rem;">Phone App</h1>
      <form method="dialog" style="margin:0;"><button class="btn compact" value="cancel" type="submit">Close</button></form>
    </div>

    <div id="mobilePairSetupView" class="stack" hidden>
      <div class="card stack" style="background:var(--surface-2);">
        <p style="margin:0;">
          Use your iPhone or Android phone to check the battery, back up saves, close a frozen game, and get screenshots. No account needed. Phones can't connect until you turn this on.
        </p>
        <div class="row">
          <button class="btn primary" id="enablePhoneCompanionBtn" type="button">Turn On Phone Pairing</button>
        </div>
        <div id="mobileSetupFeedback" class="muted" aria-live="polite"></div>
        <details>
          <summary>Step-by-step instructions</summary>
          <ol class="muted" style="margin:8px 0 0; padding-left:20px; display:grid; gap:6px;">
            <li>Choose <strong>Turn On Phone Pairing</strong>. A QR code appears.</li>
            <li>Open the Ally Companion app on your phone, on the same Wi-Fi, and scan the code within two minutes.</li>
            <li>You can remove a phone or turn this off here at any time.</li>
          </ol>
        </details>
      </div>
    </div>

    <div id="mobilePairActiveView" class="stack">
      <p class="muted" style="margin:0;">
        Open the Ally Companion app on your phone, on the same Wi-Fi, and scan this code. It works once and expires after two minutes.
      </p>
      <div id="mobilePairQrBox" class="card stack" style="background:var(--surface-2); justify-items:center; text-align:center;">
        <div class="muted">Making a code...</div>
      </div>
      <div class="row-between">
        <strong>Paired Phones</strong>
        <div class="row">
          <button class="btn compact" id="refreshMobileQrBtn" type="button">New Code</button>
          <button class="btn danger compact" id="revokeAllPhonesBtn" type="button" hidden>Remove All Phones</button>
          <button class="btn danger compact" id="rotateMobileTlsBtn" type="button">Reset Security</button>
          <button class="btn compact" id="disablePhoneCompanionBtn" type="button">Turn Off</button>
        </div>
      </div>
      <div id="mobilePairedDevicesBox" class="stack muted">Loading paired devices...</div>
    </div>
  </div>
</dialog>

<!-- DIALOG: CONFIRM ACTION -->
<dialog id="restoreDialog" aria-labelledby="restoreTitle">
  <div class="stack">
    <h2 id="restoreTitle" style="margin:0;">Restore saves</h2>
    <p id="restoreIntro" style="margin:0;"></p>
    <input id="restoreSearchInput" type="search" placeholder="Search games" aria-label="Search games">
    <div class="save-list" id="restoreList" role="group" aria-label="Games to restore" style="max-block-size:min(45vh,420px);"></div>
    <p class="muted" id="restoreNotes" style="margin:0; white-space:pre-line;" hidden></p>
    <p id="restoreMods" class="banner" style="margin:0; white-space:normal; overflow-wrap:anywhere;" role="status" hidden></p>
    <div class="row" id="restoreBusy" role="status" hidden><span class="spinner" aria-hidden="true"></span><span>Setting your current saves aside, then restoring. Keep the handheld on.</span></div>
    <div class="row-between">
      <button class="btn" id="restoreCancelBtn" type="button">Cancel</button>
      <button class="btn primary" id="restoreGoBtn" type="button">Restore</button>
    </div>
  </div>
</dialog>

<dialog id="autoGamesDialog" aria-labelledby="autoGamesTitle">
  <div class="stack">
    <h2 id="autoGamesTitle" style="margin:0;">Back up by itself</h2>
    <p style="margin:0;">Tick the games whose saves should be backed up automatically. Games that are not online need it most.</p>
    <div class="row"><input id="autoSearchInput" type="search" placeholder="Search games" aria-label="Search games" style="flex:1 1 180px;"><button class="btn compact" id="autoOfflineBtn" type="button">Tick games not fully online</button></div>
    <div class="save-list" id="autoGamesList" role="group" aria-label="Games to back up automatically" style="max-block-size:min(45vh,420px);"></div>
    <div class="row-between"><button class="btn" id="autoGamesCancelBtn" type="button">Cancel</button><button class="btn primary" id="autoGamesSaveBtn" type="button">Save</button></div>
  </div>
</dialog>

<dialog id="noBackupDialog" aria-labelledby="noBackupTitle">
  <div class="stack">
    <h2 id="noBackupTitle" style="margin:0;">The saves were not backed up</h2>
    <p id="noBackupText" style="margin:0; overflow-wrap:anywhere;"></p>
    <p style="margin:0;">Nothing was changed yet. Change the mods without a backup of the saves?</p>
    <div class="row-between"><button class="btn" id="noBackupCancelBtn" type="button">Cancel</button><button class="btn danger" id="noBackupGoBtn" type="button">Go On Without a Backup</button></div>
  </div>
</dialog>

<dialog id="gameInfoDialog" closedby="any" aria-labelledby="gameInfoTitle">
  <div class="stack">
    <div class="row-between" style="flex-wrap:nowrap;">
      <h2 id="gameInfoTitle" style="margin:0; overflow-wrap:anywhere;"></h2>
      <button class="btn compact" id="gameInfoCloseBtn" type="button">Close</button>
    </div>
    <div id="gameInfoBody" class="stack"></div>
  </div>
</dialog>

<dialog id="earlierDialog" aria-labelledby="earlierTitle">
  <div class="stack">
    <h2 id="earlierTitle" style="margin:0;">Go back to an earlier version</h2>
    <p id="earlierIntro" style="margin:0;"></p>
    <div id="earlierList" class="stack" role="radiogroup" aria-labelledby="earlierTitle" style="max-block-size:45vh; overflow:auto;"></div>
    <p id="earlierKeeps" class="muted" style="margin:0;">A copy of your settings is made first. Pairing, backups and what newer versions stored all stay. Features that the earlier version does not have pause until you update again. If it does not start, this version comes back by itself.</p>
    <div class="row-between"><button class="btn" id="earlierCancelBtn" type="button">Cancel</button><button class="btn primary" id="earlierGoBtn" type="button" disabled>Go Back</button></div>
  </div>
</dialog>

<!-- DIALOG: GET UPDATES -->
<dialog id="updateDialog" aria-labelledby="updateTitle">
  <div class="stack">
    <h1 id="updateTitle" style="margin:0; font-size:1.25rem;">Get Updates</h1>
    <p id="updateIntro" style="margin:0;"></p>
    <div id="updateNews" class="stack" style="max-block-size:40vh; overflow:auto; padding:10px 12px; border:1px solid var(--border); border-radius:10px;" tabindex="0" role="region" aria-label="What is new"></div>
    <p id="updateOrigin" class="muted" style="margin:0;" hidden>This copy cannot check GitHub's signed record of who built the new version, because a free part (cryptography) is missing. It does check that the download is the file on the app's own page.</p>
    <p id="updateKeeps" class="muted" style="margin:0;">Your settings, paired devices and backups stay. If the new version does not start, this one comes back by itself.</p>
    <div id="updateProgress" class="stack" hidden>
      <div id="updateProgressText" role="status">Starting...</div>
      <div class="bar"><span id="updateProgressBar" style="width:0%"></span></div>
    </div>
    <div class="row" style="justify-content:flex-end;">
      <button class="btn" id="updateLaterBtn" type="button" autofocus>Not Now</button>
      <button class="btn danger" id="updateStopBtn" type="button" hidden>Stop</button>
      <button class="btn primary" id="updateGoBtn" type="button">Update Now</button>
    </div>
  </div>
</dialog>

<dialog id="reportDialog" closedby="any" aria-labelledby="reportTitle">
  <div class="stack">
    <h1 id="reportTitle" style="margin:0; font-size:1.2rem;">Details for a Problem Report</h1>
    <p class="muted" style="margin:0;">Nothing has been sent. The app took out names, addresses and keys, but everyone can read a report, so look it over. You can change the text here.</p>
    <p class="muted" style="margin:0;"><strong>Open the Form</strong> takes this text to a form on GitHub. Say there what happened, then submit it. You need a free GitHub account.</p>
    <textarea id="reportText" rows="14" spellcheck="false" aria-label="Details to copy" style="width:100%; font-family:ui-monospace, monospace; font-size:0.86rem;"></textarea>
    <div class="row" style="justify-content:flex-end;">
      <form method="dialog" style="margin:0;"><button class="btn" value="cancel" type="submit">Close</button></form>
      <button class="btn" id="reportCopyBtn" type="button">Copy</button>
      <a class="btn primary" id="reportFormLink" href="https://github.com/tylerbarna/ally-companion-app/issues/new?template=problem.yml" target="_blank" rel="noopener noreferrer">Open the Form</a>
    </div>
  </div>
</dialog>

<dialog id="confirmDialog" aria-labelledby="confirmTitle">
  <div class="stack">
    <h1 id="confirmTitle" style="margin:0; font-size:1.2rem;">Confirm Action</h1>
    <pre id="confirmBody" style="white-space:pre-wrap; margin:0; font-family:inherit;"></pre>
    <label class="check-label" id="confirmExtra" hidden><input id="confirmExtraChk" type="checkbox"> <span id="confirmExtraText"></span></label>
    <div class="row" style="justify-content:flex-end;">
      <button class="btn" id="confirmCancel" type="button" autofocus>Cancel</button>
      <button class="btn primary" id="confirmProceed" type="button">Confirm</button>
    </div>
  </div>
</dialog>

<script nonce="__CSP_NONCE__">
const TOKEN = __SAFE_TOKEN_JSON__;
const AUTO_OPEN_WIZARD = __AUTO_WIZ_JS__;
const PACKAGED_MOD_GUIDES = __PACKAGED_MOD_GUIDES__;

let stateCache = null;
let preflightCache = null;
let selectedModGameId = "";
let activeModView = "installed";
let installedMods = [];
let installedModDir = "";
let modUpdates = new Map();
let activeJobId = "";
let jobPollTimer = null;
let wizardStep = 1;
let wizardConnected = false;
let wizardChosenMode = "remote_ssh";
let fomodSession = null;
let confirmActionFn = null;
let gamepadNavEnabled = false;
let gamepadTesterEnabled = false;
let gamepadRafId = 0;
let lastPadStepAt = 0;
let lastPadButtons = [];
let wizardAutoShown = false;
let mediaItemsCache = [];
let mediaTotals = null; // every capture on the handheld, also when more exist than were listed
let mediaShown = 60;
let activeMediaSource = "all";
const thumbDataUrlCache = new Map();
const selectedMediaIds = new Set();
let mediaAutoLoaded = false;
let emuLibrary = null;
let emuSystem = "";
let mobileQrTimer = null;
let mobileQrExpiresAtMs = 0;
let healthTabLoadedOnce = false;
let activeDeviceCacheKey = "";

/* Progressive light-dismiss fallback for dialog[closedby="any"] */
if (typeof HTMLDialogElement !== "undefined" && !("closedBy" in HTMLDialogElement.prototype)) {
  const isOutsideDialog = (ev, dlg) => {
    const r = dlg.getBoundingClientRect();
    return ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom;
  };
  document.querySelectorAll('dialog[closedby="any"]').forEach((dlg) => {
    let pressedOutside = false;
    dlg.addEventListener("pointerdown", (ev) => { pressedOutside = isOutsideDialog(ev, dlg); });
    dlg.addEventListener("pointerup", (ev) => {
      if (pressedOutside && isOutsideDialog(ev, dlg)) dlg.close();
      pressedOutside = false;
    });
  });
}

function esc(val) {
  return String(val ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function safeHttpsUrl(rawUrl) {
  const clean = String(rawUrl || "").trim();
  return clean.toLowerCase().startsWith("https://") ? clean : "#";
}

function fmtGib(bytesVal) {
  const b = Number(bytesVal || 0);
  if (b <= 0) return "0.00 GiB";
  if (b < 1024) return "under 1 KiB";
  if (b < 1024 ** 2) return (b / 1024).toFixed(1) + " KiB";
  if (b < 1024 ** 3) return (b / (1024 ** 2)).toFixed(1) + " MiB";
  return (b / (1024 ** 3)).toFixed(2) + " GiB";
}

function fmtWhFromMwh(mwhVal) {
  const n = Number(mwhVal);
  if (!Number.isFinite(n) || n <= 0) return null;
  return (n / 1000).toFixed(1) + " Wh";
}

function fmtLocalTime(isoStr) {
  if (!isoStr) return "-";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  try {
    return d.toLocaleString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
      timeZoneName: "short"
    });
  } catch (_) {
    return d.toLocaleString();
  }
}

/* The browser's own words for this ("Failed to fetch", "Load failed") do not say what to do. */
async function askApp(path, opts) {
  try {
    return await fetch(path, opts);
  } catch (err) {
    if (err.name === "AbortError") throw err;
    throw new Error("Ally Companion stopped answering. If you closed it, open it again.");
  }
}

async function api(path, opts = {}) {
  const headers = { "X-Ally-Token": TOKEN, ...(opts.headers || {}) };
  const fetchOpts = { ...opts, headers };
  if (opts.body && typeof opts.body === "object" && !(opts.body instanceof Blob) && !(opts.body instanceof ArrayBuffer)) {
    headers["Content-Type"] = "application/json";
    fetchOpts.body = JSON.stringify(opts.body);
  }
  const res = await askApp(path, fetchOpts);
  const raw = await res.text();
  let data = {};
  if (raw) {
    try { data = JSON.parse(raw); }
    catch (_) { data = { error: raw.slice(0, 260) }; }
  }
  if (!res.ok) {
    const err = new Error(data.error || `Something went wrong in the app (error ${res.status}). Try again.`);
    err.data = data;
    throw err;
  }
  return data;
}

const RESULT_LISTS = [
  ["skipped_files", "Could not be read"],
  ["skipped_links", "Links not included"],
  ["skipped_games", "Not restored"],
  ["files_to_remove", "Will be removed"],
  ["kept_files", "Kept because they changed since"],
  ["leftover_files", "Older disabled files kept"],
  ["skipped_mods", "Mods left as they were"],
  ["missing_mods", "Mods no longer installed"],
  ["unsupported_items", "Save backups not copied"],
];

/* Lists what an operation left out or wants noticed, one plain-text line each, skipping what `shown` already says. */
function resultNotes(out, shown = "") {
  if (!out || typeof out !== "object") return "";
  const lines = [];
  const said = (t) => `${shown}\n${lines.join("\n")}`.includes(t);
  const listOf = (v) => Array.isArray(v) ? v : [];
  for (const w of [out.warning, ...listOf(out.warnings)]) {
    if (w && !said(String(w))) lines.push(String(w));
  }
  for (const [key, label] of RESULT_LISTS) {
    const items = listOf(out[key]).map((i) => {
      if (!i || typeof i !== "object") return { name: String(i), reason: "" };
      return { name: String(i.path || i.name || i.mod || "unnamed item"), reason: String(i.reason || i.kind || "").replace(/_/g, " ") };
    }).filter((i) => !said(i.name));
    if (!items.length) continue;
    const text = items.slice(0, 20).map((i) => i.reason ? `${i.name} (${i.reason})` : i.name).join("; ");
    lines.push(`${label}: ${text}${items.length > 20 ? `; and ${items.length - 20} more` : ""}.`);
  }
  if (Number(out.failed_count) > 0) lines.push(`${Number(out.failed_count) === 1 ? "1 folder" : `${Number(out.failed_count)} folders`} could not be removed, perhaps because something is using them.`);
  if (out.source_cleanup_incomplete) lines.push("The copy is complete, but some of the original files could not be deleted and still take up space.");
  if (out.remote_config_quarantined) lines.push(`The handheld's settings file was damaged. It was set aside as ${out.remote_config_quarantined}.`);
  return lines.map((l) => `\n${l}`).join("");
}

function showResult(msg, ...results) {
  let text = msg;
  for (const r of results) text += resultNotes(r, text);
  showBanner(text, text !== msg);
}

function showError(err) {
  showBanner(err.message + resultNotes(err.data, err.message), true);
}

let refreshProblemShown = false; // so that a later refresh clears its own error, and nothing else
const shownErrors = []; // for a problem report: the last few errors, the newest last
function showBanner(msg, isError = false) {
  if (msg && isError && shownErrors[shownErrors.length - 1] !== String(msg)) shownErrors.splice(0, Math.max(0, shownErrors.push(String(msg)) - 5));
  refreshProblemShown = false;
  const b = document.getElementById("statusBanner");
  b.innerHTML = msg ? `<span>${esc(msg)}</span><button type="button" data-close-banner aria-label="Close this message">×</button>` : "";
  b.classList.toggle("error", Boolean(isError));
  b.hidden = !msg;
  showInDialog(isError ? msg : "");
}
/* The page behind an open dialog is covered, so an error is also shown inside the dialog. */
function showInDialog(msg) {
  document.querySelectorAll(".dialog-message").forEach((m) => m.remove());
  const dlg = msg && [...document.querySelectorAll("dialog[open]")].pop();
  const box = dlg && dlg.querySelector(":scope > .stack");
  if (!box) return;
  const note = Object.assign(document.createElement("div"), { className: "banner error dialog-message", textContent: msg });
  note.setAttribute("role", "alert");
  box.insertBefore(note, box.lastElementChild); // above its buttons
  note.scrollIntoView({ block: "nearest" });
}
document.addEventListener("close", (e) => { if (e.target.matches("dialog")) showInDialog(""); }, true);
document.addEventListener("click", (e) => { if (e.target.closest("dialog button")) showInDialog(""); }, true);
document.getElementById("statusBanner").addEventListener("click", (e) => {
  if (e.target.closest("[data-close-banner]")) showBanner("");
});
if (typeof ResizeObserver === "function") {
  const bar = document.querySelector(".topbar");
  new ResizeObserver(() => document.documentElement.style.setProperty("--topbar-height", `${bar.offsetHeight}px`)).observe(bar);
}

function getCapState(capId) {
  const caps = (stateCache && stateCache.capabilities && stateCache.capabilities.capabilities) || {};
  return (caps[capId] && caps[capId].state) || "ready";
}

/* The themes have a page of their own inside Health & Settings. */
function showLookPage(open) {
  document.getElementById("tab-safety").classList.toggle("look-open", open);
  if (!open && ownDraft) document.getElementById("cancelThemeBtn").click(); // leaves a theme that was not saved
}
document.getElementById("openLookBtn").addEventListener("click", () => { showLookPage(true); window.scrollTo(0, 0); document.getElementById("lookTitle").focus(); });
document.getElementById("closeLookBtn").addEventListener("click", () => { showLookPage(false); document.getElementById("openLookBtn").focus(); });

function switchTab(tabName) {
  const targetBtn = document.getElementById("tabbtn-" + tabName);
  if (targetBtn && targetBtn.hidden) {
    const tabTitle = (targetBtn.textContent || tabName).trim();
    showBanner(
      `${tabTitle} tab is currently hidden. Re-enable it anytime in Health & Settings -> Tabs & Features.`
    );
    tabName = "overview";
  }
  document.querySelectorAll('.nav button[role="tab"]').forEach((b) => {
    const active = b.dataset.tab === tabName;
    b.setAttribute("aria-selected", active ? "true" : "false");
    if (active && typeof b.scrollIntoView === "function") {
      b.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  });
  document.querySelectorAll('main > section[role="tabpanel"]').forEach((panel) => {
    panel.hidden = panel.id !== ("tab-" + tabName);
  });
  if (tabName === "saves" && getCapState("saves") === "ready") {
    openSavesPage();
  }
  if (tabName === "playtime") openPlaytime();
  if (tabName === "storage" && !mediaAutoLoaded && stateCache && stateCache.connection && stateCache.connection.ok) {
    loadMediaGallery();
  }
  if (tabName === "storage") loadGameFacts();
  if (tabName === "emulation" && getCapState("emulation") === "ready" && !emuLibrary) {
    loadEmuLibrary();
  }
  if (tabName === "mods" && getCapState("mods") === "ready") {
    showModView(activeModView);
  }
  if (tabName === "safety") showLookPage(false);
  if (tabName === "safety" && !lookInfo) showLook(null).catch(showError);
  if (tabName === "safety") showComputers();
  if (tabName === "safety" && !healthTabLoadedOnce) {
    healthTabLoadedOnce = true;
    loadBatteryHealth(true);
    loadStartupApps(true);
  }
}

document.querySelector(".nav").addEventListener("click", (e) => {
  const btn = e.target.closest('button[role="tab"]');
  if (btn && btn.dataset.tab) switchTab(btn.dataset.tab);
});

document.querySelector(".nav").addEventListener("keydown", (e) => {
  if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
  const tabs = Array.from(document.querySelectorAll('.nav button[role="tab"]:not([hidden])'));
  const curIdx = tabs.indexOf(document.activeElement);
  if (curIdx === -1 || !tabs.length) return;
  e.preventDefault();
  const nextIdx = (curIdx + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
  tabs[nextIdx].focus();
  switchTab(tabs[nextIdx].dataset.tab);
});

document.addEventListener("click", (e) => {
  const jump = e.target.closest("button[data-jump-tab]");
  if (jump) switchTab(jump.dataset.jumpTab);
});

const confirmDlg = document.getElementById("confirmDialog");
confirmDlg.addEventListener("close", () => { confirmDlg.returnValue = ""; });
document.getElementById("confirmCancel").addEventListener("click", () => {
  confirmActionFn = null;
  confirmDlg.close();
});
document.getElementById("confirmProceed").addEventListener("click", async () => {
  const btn = document.getElementById("confirmProceed");
  const fn = confirmActionFn;
  if (!fn) { confirmDlg.close(); return; }
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner" aria-hidden="true"></span><span>Working...</span>`;
  try {
    await fn();
    confirmActionFn = null;
    confirmDlg.close();
    await refreshAll(true);
  } catch (err) {
    showError(err);
    confirmActionFn = null;
    confirmDlg.close();
  } finally {
    btn.disabled = false;
  }
});

/* The button says what it does, such as "Move" or "Delete". */
function openConfirm(title, action, bodyText, onConfirm, extraChoice = "") {
  document.getElementById("confirmExtra").hidden = !extraChoice;
  document.getElementById("confirmExtraText").textContent = extraChoice;
  document.getElementById("confirmExtraChk").checked = false;
  document.getElementById("confirmTitle").textContent = title;
  document.getElementById("confirmProceed").textContent = action;
  document.getElementById("confirmBody").textContent = bodyText;
  confirmActionFn = onConfirm;
  confirmDlg.showModal();
}

function getSelectedDestDrive() {
  const sel = document.getElementById("destDriveSelect");
  return (sel && sel.value) ? sel.value : "D";
}

function trackBackgroundJob(job) {
  if (!job || !job.job_id) return;
  activeJobId = job.job_id;
  updateJobBanner(job);
  if (jobPollTimer) clearInterval(jobPollTimer);
  jobPollTimer = setInterval(async () => {
    try {
      const res = await api("/api/jobs");
      const found = (res.jobs || []).find((j) => j.job_id === activeJobId);
      if (found) {
        updateJobBanner(found);
        if (["completed", "failed", "cancelled"].includes(found.status)) {
          clearInterval(jobPollTimer);
          jobPollTimer = null;
          if (found.status === "completed") {
            showResult(found.message || "Done.", found.result);
            await refreshAll(true);
          } else if (found.status === "failed") {
            showBanner(found.error || "That did not work. Try again.", true);
          } else {
            showBanner(found.message || "Stopped.");
          }
        }
      }
    } catch (_) {}
  }, 900);
}

const JOB_NAMES = { steam_move: "Moving a game", steam_archive: "Archiving a game", steam_restore_archive: "Bringing back a game", sd_ntfs_migrate: "Converting the memory card", sd_restore_resume: "Restoring the memory card", "emulation.add_game": "Copying a game", "transfer.send": "Sending a file", "saves.find": "Finding your saves", "saves.backup": "Backing up saves", "setup.mac_app": "Installing the Mac app", "mods.nexus_download": "Getting a mod from Nexus Mods", "mods.thunderstore_download": "Getting a mod from Thunderstore", "mods.install": "Adding mods", "media.export": "Downloading captures", "sync.mirror_saves": "Syncing your saves", "sync.copy_saves": "Copying your backups", "app.update": "Updating Ally Companion" };

/* Long jobs that keep going when the page is closed. The banner picks them up again when it is reopened. */
const LONG_JOBS = ["steam_move", "steam_archive", "steam_restore_archive", "sd_ntfs_migrate", "sd_restore_resume", "transfer.send", "sync.mirror_saves", "sync.copy_saves"];
let sendJobId = ""; // set while the Send File card shows its own progress
let fetchJobId = ""; // set while a file is downloaded from the handheld
let jobPace = null; // where this job's copying stood when first seen, to work out the time left

function jobAmountText(job, now = Date.now()) {
  const done = Number(job.bytes_done || 0);
  const total = Number(job.bytes_total || 0);
  if (!done || total < 1024 ** 3) return "";
  const step = (String(job.message || "").match(/^Step \d/) || [""])[0]; // each step copies everything once more
  if (!jobPace || jobPace.id !== job.job_id || jobPace.step !== step || done < jobPace.done) jobPace = { id: job.job_id, step, at: now, done };
  const text = `${(done / 1024 ** 3).toFixed(1)} of ${(total / 1024 ** 3).toFixed(1)} GiB`;
  const seconds = (now - jobPace.at) / 1000;
  if (seconds < 10 || done <= jobPace.done || done >= total) return text;
  const minutes = Math.ceil(((total - done) * seconds) / (done - jobPace.done) / 60);
  return `${text} · about ${minutes < 90 ? `${minutes} min` : `${Math.round(minutes / 60)} hours`} left${step ? " in this step" : ""}`;
}

function updateJobBanner(job) {
  const banner = document.getElementById("jobProgressBanner");
  if (!job || ["completed", "failed", "cancelled"].includes(job.status)) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  document.getElementById("jobTitleText").textContent = JOB_NAMES[job.job_type] || "Working";
  const pct = Math.max(0, Math.min(100, Number(job.progress_pct || 0)));
  document.getElementById("jobDetailText").textContent = [job.message || "Working...", `${pct.toFixed(0)}%`, jobAmountText(job)].filter(Boolean).join(" · ");
  document.getElementById("jobProgressBar").style.width = `${pct}%`;
  // Once the card is erased, stopping would leave it without your files.
  document.getElementById("cancelJobBtn").hidden = /^stage[23]_/.test(job.stage || "");
}

document.getElementById("cancelJobBtn").addEventListener("click", async () => {
  if (!activeJobId) return;
  try {
    await api("/api/jobs/cancel", { method: "POST", body: { job_id: activeJobId } });
    showBanner("Stopping...");
  } catch (err) {
    showBanner(err.message, true);
  }
});

/* --- Progressive Feature Setup Cards & Workspace Visibility --- */
function renderPrereqPills(prereqs) {
  return (prereqs || []).map((p) => {
    const ok = Boolean(p.ok);
    const opt = Boolean(p.optional);
    const cls = ok ? "ok" : (opt ? "" : "warn");
    const prefix = ok ? "✓ " : (opt ? "Optional: " : "• ");
    return `<span class="pill ${cls}" title="${esc(p.detail || "")}">${prefix}${esc(p.label)}</span>`;
  }).join("");
}

/* True until a handheld has been read at least once. Until then the page must not say what is or isn't on it. */
function nothingReadYet(data) {
  return Boolean(data) && data.mode !== "demo" && !(data.connection && data.connection.ok) && !data.is_offline_cache;
}
function hasHandheld(data) {
  const cfg = (data && data.config) || {};
  return Boolean(cfg.host) || cfg.mode === "local_handheld";
}
/* An address alone does not mean that the handheld was ever connected: it may be mistyped, or setup was stopped halfway. */
function setupUnfinished(data) {
  return nothingReadYet(data) && ((data && data.config) || {}).mode !== "local_handheld";
}
function connectFirstCard(cap, data) {
  const known = hasHandheld(data);
  return `
    <article class="feature-setup-card">
      <h2 style="margin:0; font-size:1.25rem;">${esc(cap.title)}</h2>
      <p style="margin:0; font-size:0.98rem;">${esc(cap.overview || "")}</p>
      <div><strong>${known ? "Not connected to the handheld." : "Connect your handheld first."}</strong> ${known ? "Wake it up, then choose Refresh. If that does not help, the Overview tab says what to check." : "Then this page shows what is ready and what is still needed."}</div>
      <div class="row"><button class="btn primary" type="button" data-connect-first="${known ? "refresh" : "wizard"}">${known ? "Refresh" : "Open Setup Wizard"}</button>${known && setupUnfinished(data) ? `<button class="btn" type="button" data-connect-first="wizard">Open Setup Wizard</button>` : ""}</div>
    </article>`;
}

function renderFeatureSetupCard(cap) {
  if (!cap) return "";
  const capId = String(cap.id || "");
  const prereqsHtml = renderPrereqPills(cap.prerequisites || []);
  const stepsHtml = (cap.walkthrough_steps || []).map((s) => `<li>${esc(s)}</li>`).join("");

  let actionsHtml = "";
  if (capId === "saves") {
    actionsHtml = `
      <div class="row">
        <button class="btn primary" type="button" data-cap-setup="${esc(capId)}" data-cap-action="install_ludusavi">Set Up Save Backups</button>
      </div>`;
  } else if (capId === "mods") {
    actionsHtml = `
      <div class="row">
        <button class="btn primary" type="button" data-cap-setup="${esc(capId)}" data-cap-action="enable_mods_workspace">Turn On Mods</button>
        <button class="btn" type="button" data-open-custom-game="1">Locate Existing Game Folder</button>
      </div>`;
  } else if (capId === "emulation") {
    const suggestedEmu = ((cap.details && cap.details.emulation_roots && cap.details.emulation_roots[0]) || "D:\\Emulation");
    actionsHtml = `
      <div class="row">
        <button class="btn" type="button" data-cap-setup="${esc(capId)}" data-cap-action="install_retroarch">Install Only RetroArch</button>
        <button class="btn" type="button" data-emu-recheck>I've Installed EmuDeck</button>
      </div>
      <div class="row">
        <input type="text" id="setupEmuFolderInput" value="${esc(suggestedEmu)}" aria-label="Existing emulation folder path" style="max-inline-size:320px;">
        <button class="btn" type="button" data-cap-setup="${esc(capId)}" data-cap-action="set_custom_emulation_root">Locate Existing Folder</button>
      </div>`;
  } else if (capId === "streaming") {
    const savedHost = (cap.details && cap.details.pc_streaming_host) || "";
    actionsHtml = `
      <div class="row">
        <button class="btn primary" type="button" data-cap-setup="${esc(capId)}" data-cap-action="install_moonlight">Install Moonlight</button>
        <button class="btn" type="button" data-cap-setup="${esc(capId)}" data-cap-action="install_chiaki">Install chiaki-ng</button>
      </div>
      <div class="row">
        <input type="text" id="setupSunshineHostInput" value="${esc(savedHost)}" placeholder="Gaming PC address (optional), such as 192.168.1.20" aria-label="Gaming PC address" style="max-inline-size:320px;">
        <button class="btn" type="button" data-cap-setup="${esc(capId)}" data-cap-action="probe_sunshine_host">Check PC</button>
      </div>`;
  }

  const prereqDetailsHtml = (cap.prerequisites || []).map((p) =>
    `<div class="muted" style="font-size:0.86rem;"><strong>${p.ok ? "Ready" : (p.optional ? "Optional" : "Remaining")}:</strong> ${esc(p.detail || p.label)}</div>`
  ).join("");

  return `
    <article class="feature-setup-card">
      <div class="row-between">
        <div>
          <span class="pill accent">${esc(cap.tool_label || "Optional Feature")}</span>
          <h2 style="margin:8px 0 0; font-size:1.25rem;">${esc(cap.title)}</h2>
        </div>
        <button class="btn ghost compact" type="button" data-cap-hide="${esc(capId)}">Hide this tab</button>
      </div>
      <p style="margin:0; font-size:0.98rem;">${esc(cap.overview || "")}</p>
      <div class="prereq-grid" aria-label="Prerequisites">${prereqsHtml}</div>
      <div class="stack" style="gap:4px;">${prereqDetailsHtml}</div>
      ${actionsHtml}
      <div id="capFeedback-${esc(capId)}" class="muted" role="status" aria-live="polite" hidden></div>
      <details>
        <summary>Step-by-step instructions</summary>
        ${capId === "emulation"
          ? `<div style="margin-top:14px;">${document.getElementById("emuView-guide").querySelector("ol").outerHTML}</div>`
          : `<ol class="muted" style="margin:8px 0 0; padding-left:20px; display:grid; gap:6px;">${stepsHtml}</ol>`}
      </details>
    </article>`;
}

async function executeCapabilitySetup(capId, actionId, params = null, triggerBtn = null, feedbackEl = null) {
  const fb = feedbackEl || document.getElementById("capFeedback-" + capId);
  const origHtml = triggerBtn ? triggerBtn.innerHTML : "";
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.innerHTML = `<span class="spinner" aria-hidden="true"></span><span>Working...</span>`;
  }
  if (fb) {
    fb.hidden = false;
    fb.textContent = actionId === "probe_sunshine_host" ? "The handheld is looking for your PC..." : "Setting it up. Keep the handheld awake.";
  }
  try {
    const body = { capability_id: capId, action_id: actionId };
    if (params && Object.keys(params).length) body.params = params;
    const res = await api("/api/capabilities/setup", { method: "POST", body }).finally(() => {
      // Before the refresh below, which may give the button a new label.
      if (triggerBtn) triggerBtn.innerHTML = origHtml;
    });
    const msg = [res.message, res.next_step].filter(Boolean).join(" ");
    if (fb) fb.textContent = msg;
    showBanner(res.message || "Done.");
    await refreshAll(true);
    if (capId === "saves" && getCapState("saves") === "ready") {
      await loadSnapshots();
    }
    return res;
  } catch (err) {
    if (fb) fb.textContent = err.message;
    showBanner(err.message, true);
    throw err;
  } finally {
    if (triggerBtn) triggerBtn.disabled = false;
  }
}

document.addEventListener("click", async (e) => {
  const connectFirst = e.target.closest("button[data-connect-first]");
  if (connectFirst) {
    if (connectFirst.dataset.connectFirst === "wizard") openWizard();
    else refreshAll(true);
    return;
  }
  const customOpen = e.target.closest("button[data-open-custom-game]");
  if (customOpen) {
    document.getElementById("customGameDialog").showModal();
    return;
  }
  const hideBtn = e.target.closest("button[data-cap-hide]");
  if (hideBtn) {
    const capId = hideBtn.dataset.capHide;
    await executeCapabilitySetup(capId, "hide_capability", null, hideBtn).catch(() => {});
    return;
  }
  const setupBtn = e.target.closest("button[data-cap-setup]");
  if (setupBtn) {
    const capId = setupBtn.dataset.capSetup;
    const actId = setupBtn.dataset.capAction;
    let params = null;
    if (capId === "emulation" && actId === "set_custom_emulation_root") {
      const inp = document.getElementById("setupEmuFolderInput");
      params = { path: (inp ? inp.value.trim() : "D:\\Emulation"), create_dirs: true };
    } else if (capId === "streaming" && actId === "probe_sunshine_host") {
      const inp = document.getElementById("setupSunshineHostInput");
      params = { host: (inp ? inp.value.trim() : "") };
    }
    const note = setupBtn.closest("#streamingGrid") ? document.getElementById("streamingInstallNote") : null;
    await executeCapabilitySetup(capId, actId, params, setupBtn, note).catch(() => {});
  }
});

/* A page that someone hides stays until its running task is over, because only that page shows how far it is. */
const pageBusy = (page) => Boolean({ saves: saveJobId, mods: nexusBusy || packageBusy }[page]);
function hideUnusedPages() {
  document.querySelectorAll('.nav [data-capability-state="hidden"]').forEach((btn) => {
    if (btn.getAttribute("aria-selected") !== "true") btn.hidden = !pageBusy(btn.dataset.tab);
  });
}

function renderCapabilitiesAndTabs(data) {
  const capsMap = (data.capabilities && data.capabilities.capabilities) || {};
  const tabCaps = ["saves", "playtime", "mods", "emulation", "streaming"];

  tabCaps.forEach((capId) => {
    const cap = capsMap[capId];
    const tabBtn = document.getElementById("tabbtn-" + capId);
    const setupWrap = document.getElementById("capSetup-" + capId);
    const workWrap = document.getElementById("capWorkspace-" + capId);
    if (!cap || !tabBtn) return;

    const st = cap.state || "ready";
    tabBtn.dataset.capabilityState = st;
    tabBtn.hidden = st === "hidden" && !pageBusy(capId);
    if (tabBtn.hidden && tabBtn.getAttribute("aria-selected") === "true") {
      switchTab("overview");
    }

    if (setupWrap && workWrap) {
      if (st === "needs_setup" || nothingReadYet(data)) {
        setupWrap.hidden = false;
        workWrap.hidden = true;
        setupWrap.innerHTML = nothingReadYet(data) ? connectFirstCard(cap, data) : renderFeatureSetupCard(cap);
      } else {
        setupWrap.hidden = true;
        workWrap.hidden = false;
        setupWrap.innerHTML = "";
      }
    }
  });

  // Phone Companion topbar button visibility
  const phoneCap = capsMap.phone_companion;
  const pairPhoneBtn = document.getElementById("openMobilePairBtn");
  if (pairPhoneBtn && phoneCap) {
    pairPhoneBtn.hidden = phoneCap.state === "hidden";
  }

  // Optional Tailscale card in Health & Settings
  const tsCap = capsMap.remote_tailscale;
  const tsCard = document.getElementById("tailscaleOptionalCard");
  if (tsCard && tsCap) {
    tsCard.hidden = tsCap.state === "hidden";
    const tsPill = document.getElementById("tailscaleStatusPill");
    const tsDet = tsCap.details || {};
    if (tsPill) {
      tsPill.textContent = tsCap.state === "ready"
        ? (tsDet.tailscale_ip ? `Connected (${tsDet.tailscale_ip})` : "Active")
        : (tsDet.tailscale_installed ? "Installed, not signed in" : "Optional");
      tsPill.className = "pill " + (tsCap.state === "ready" ? "ok" : "");
    }
    const tsPrereqs = document.getElementById("tailscalePrereqsBox");
    if (tsPrereqs) tsPrereqs.innerHTML = renderPrereqPills(tsCap.prerequisites || []);
    const tsWalk = document.getElementById("tailscaleWalkthroughList");
    document.getElementById("installTailscaleBtn").hidden = Boolean(tsDet.tailscale_installed);
    if (tsWalk) {
      tsWalk.innerHTML = (tsCap.walkthrough_steps || []).map((s) => `<li>${esc(s)}</li>`).join("");
    }
  }

  // Visible Workspace Tabs switches in Health & Settings
  const ordered = (data.capabilities && data.capabilities.ordered) || [];
  const visBox = document.getElementById("visibleTabsListBox");
  if (visBox && ordered.length) {
    visBox.innerHTML = ordered.map((cap) => {
      const visible = cap.state !== "hidden";
      const stateBadge = cap.state === "ready"
        ? `<span class="pill ok">Ready</span>`
        : (cap.state === "hidden" ? `<span class="pill">Hidden</span>` : nothingReadYet(data) && cap.id !== "phone_companion" ? `<span class="pill">Not checked yet</span>` : `<span class="pill warn">Not set up</span>`);
      return `<label class="switch-row">
        <div>
          <div class="row"><strong>${esc(cap.title)}</strong>${stateBadge}</div>
          <div class="muted" style="font-size:0.84rem;">${esc(cap.tool_label || "")}</div>
        </div>
        <input class="switch-input" type="checkbox" switch data-toggle-cap-vis="${esc(cap.id)}" ${visible ? "checked" : ""} aria-label="Show ${esc(cap.title)}">
      </label>`;
    }).join("");
  }

  // Optional Nexus Mods card inside Mods tab: keep collapsed unless configured
  const modsCap = capsMap.mods;
  const nxSub = (modsCap && modsCap.sub_capabilities && modsCap.sub_capabilities.nexus) || {};
  const cfg = data.config || {};
  const nxConnected = Boolean(nxSub.connected || cfg.nexus_api_key_configured || cfg.nxm_handler_registered);
  const nxDetails = document.getElementById("nexusOptionalDetails");
  const nxPill = document.getElementById("nexusOptionalStatusPill");
  const nxBtn = document.getElementById("toggleNxmBridgeBtn");
  const nxHandlerTxt = document.getElementById("nxmHandlerStatusText");
  if (nxPill) {
    nxPill.textContent = nxConnected ? "Connected" : "Optional";
    nxPill.className = "pill " + (nxConnected ? "ok" : "");
  }
  if (nxDetails && !nxDetails.dataset.userToggled) {
    nxDetails.open = nxConnected;
  }
  // The handheld's own setting says nothing about the computer this window is on.
  document.getElementById("gameInfoSwitch").checked = Boolean(cfg.game_info_enabled);
  const nxmOn = Boolean(cfg.nxm_handler_registered || (cfg.mode === "local_handheld" && nxSub.nxm_handler_registered));
  if (nxBtn) {
    nxBtn.textContent = nxmOn ? "Turn Off" : "Turn On";
    nxBtn.dataset.nxmRegistered = nxmOn ? "1" : "0";
  }
  if (nxHandlerTxt) {
    nxHandlerTxt.textContent = nxmOn
      ? "On. Mods you choose on Nexus Mods wait for you at the top of this page."
      : "Off. The Mod Manager Download button on Nexus Mods does nothing here yet.";
  }
}

document.getElementById("nexusOptionalDetails").addEventListener("toggle", () => {
  document.getElementById("nexusOptionalDetails").dataset.userToggled = "1";
});

document.getElementById("visibleTabsListBox").addEventListener("change", async (e) => {
  const inp = e.target.closest("input[data-toggle-cap-vis]");
  if (!inp) return;
  const capId = inp.dataset.toggleCapVis;
  const show = Boolean(inp.checked);
  inp.disabled = true;
  try {
    await executeCapabilitySetup(capId, show ? "show_capability" : "hide_capability");
  } catch (_) {
    inp.checked = !show;
  } finally {
    inp.disabled = false;
  }
});

document.getElementById("installTailscaleBtn").addEventListener("click", async (e) => {
  const fb = document.getElementById("tailscaleFeedbackBox");
  await executeCapabilitySetup("remote_tailscale", "install_tailscale", null, e.currentTarget, fb).catch(() => {});
});
document.getElementById("refreshTailscaleBtn").addEventListener("click", async (e) => {
  const fb = document.getElementById("tailscaleFeedbackBox");
  await executeCapabilitySetup("remote_tailscale", "refresh_tailscale_status", null, e.currentTarget, fb).catch(() => {});
});
document.getElementById("hideTailscaleCardBtn").addEventListener("click", async (e) => {
  await executeCapabilitySetup("remote_tailscale", "hide_capability", null, e.currentTarget).catch(() => {});
});

/* --- Look & Feel. The app works out the colors (themes.py), the page only shows them. --- */
let look = __APPEARANCE_JSON__;
let lookInfo = null;    // themes and accent colors to choose from, once the card was opened
let ownDraft = null;    // the theme in the editor
let lookAsk = 0;
const OWN_COLOR_NAMES = { bg: "Background", surface: "Cards", text: "Text", accent: "Accent", ok: "All good", warn: "Take a look", danger: "Problem" };
const THEME_GROUPS = { own: "Your own", basic: "Basics", calm: "Calm", fun: "Fun" };

function pageTabs() { return [...document.querySelectorAll('.nav button[role="tab"]')]; }

function orderPages() {
  const nav = document.querySelector(".nav");
  for (const tab of look.tab_order) nav.append(document.getElementById("tabbtn-" + tab));
}

/* Show a look. Only with "save" is it kept. The answer to an older question never replaces a newer look. */
async function showLook(wanted, { save = false } = {}) {
  const ask = ++lookAsk;
  const res = await api("/api/appearance", { method: "POST", body: { appearance: wanted, save, themes: save || !lookInfo } });
  if (res.themes) lookInfo = res;
  if (ask !== lookAsk) return res;
  if (save || !wanted) look = res.appearance;
  document.getElementById("themeStyle").textContent = res.css;
  if (save || !wanted) { orderPages(); renderLookCard(res); }
  return res;
}

/* One after the other, so that two quick choices are both kept. */
let lookQueue = Promise.resolve();
function setLook(changes) {
  lookQueue = lookQueue.then(() => showLook({ ...look, ...changes }, { save: true })).then(() => { if (ownDraft) tryDraft(); }, (err) => { renderLookCard(lookInfo); showError(err); });
  return lookQueue;
}

function themeThumb(theme) {
  return `<span class="theme-thumb" aria-hidden="true">${Object.values(theme.looks).map((c) =>
    `<span class="theme-half" style="background:${c.bg}; font-family:${esc(theme.font)};"><span style="background:${c.surface}; color:${c.text}; border-color:${c.border}; border-radius:calc(${theme.corners} / 2);">Aa<i style="background:${c.accent};"></i><i style="background:${c.ok};"></i></span></span>`).join("")}</span>`;
}

function renderLookCard(res) {
  if (!lookInfo) return;
  const active = document.activeElement;
  const again = active && active.closest("#lookCard") && ["theme", "accent", "move"].map((k) => active.dataset[k] !== undefined && `#lookCard [data-${k}="${active.dataset[k]}"]`).find(Boolean);
  document.getElementById("themeGallery").innerHTML = Object.entries(THEME_GROUPS).map(([group, title]) => {
    const themes = lookInfo.themes.filter((t) => t.group === group);
    return !themes.length ? "" : `<div class="stack" role="group" aria-label="${title}"><h3 style="margin:0;">${title}</h3><div class="theme-grid">${themes.map((t) =>
      `<div class="stack" style="gap:4px;"><button type="button" class="theme-pick" data-theme="${esc(t.id)}" aria-pressed="${t.id === look.theme}">${themeThumb(t)}<strong>${esc(t.name)}</strong>${t.about ? `<span class="muted">${esc(t.about)}</span>` : ""}</button>${
        group === "own" ? `<div class="row"><button class="btn compact" type="button" data-edit-theme="${esc(t.id)}" aria-label="Change ${esc(t.name)}">Change</button><button class="btn compact" type="button" data-delete-theme="${esc(t.id)}" aria-label="Delete ${esc(t.name)}">Delete</button></div>` : ""}</div>`).join("")}</div></div>`;
  }).join("");
  const listed = lookInfo.accents.some((a) => a.color === look.accent);
  document.getElementById("accentRow").innerHTML = `<button type="button" class="btn filter-pill" data-accent="" aria-pressed="${!look.accent}">From the theme</button>` +
    lookInfo.accents.map((a) => `<button type="button" class="accent-pick" data-accent="${a.color}" style="background:${a.color};" aria-label="${a.name}" title="${a.name}" aria-pressed="${a.color === look.accent}"></button>`).join("") +
    `<label class="field" style="grid-auto-flow:column; align-items:center;">Another color${look.accent && !listed ? " (in use)" : ""} <input type="color" id="ownAccent" value="${look.accent || "#2f6fed"}" style="inline-size:64px;"></label>`;
  document.getElementById("lookBrightness").value = look.brightness;
  document.getElementById("lookBrightness").disabled = Boolean(res.only);
  document.getElementById("lookOnly").textContent = res.only ? `This theme is always ${res.only}.` : "";
  document.getElementById("lookOnly").hidden = !res.only;
  document.getElementById("lookTextSize").value = String(look.text_size);
  document.getElementById("lookSpacing").value = look.spacing;
  document.getElementById("lookDecorations").checked = look.decorations;
  const tabs = pageTabs();
  const title = (b) => `${esc(b.textContent.trim())}${b.hidden ? " (hidden)" : ""}`;
  document.getElementById("lookStart").innerHTML = tabs.map((b) => `<option value="${b.dataset.tab}">${title(b)}</option>`).join("");
  document.getElementById("lookStart").value = look.start_tab;
  document.getElementById("pageOrder").innerHTML = tabs.map((b, i) => `<li><span>${title(b)}</span>${[["up", "↑", -1, i === 0], ["down", "↓", 1, i === tabs.length - 1]].map(([word, sign, by, off]) =>
    `<button type="button" class="btn ghost icon-btn" data-move="${b.dataset.tab} ${by}" aria-label="Move ${esc(b.textContent.trim())} ${word}"${off ? " disabled" : ""}>${sign}</button>`).join("")}</li>`).join("");
  if (again) {
    const el = document.querySelector(again);
    if (el && el.disabled) el.parentElement.querySelector("button:not([disabled])").focus();
    else if (el) el.focus({ preventScroll: true });
  }
}

/* The editor works on a copy. Until it is saved, closing it brings the old look back. */
function draftLook(shown = ownDraft) {
  return { ...look, theme: ownDraft.id, accent: "", own_themes: [...look.own_themes.filter((t) => t.id !== ownDraft.id), shown].slice(-24) };
}

function fillThemeEditor() {
  document.getElementById("ownName").value = ownDraft.name;
  document.getElementById("ownColors").innerHTML = Object.entries(OWN_COLOR_NAMES).map(([key, name]) => `<label class="field">${name} <input type="color" data-own-color="${key}" value="${ownDraft[key]}"></label>`).join("");
  for (const key of ["Font", "Corners", "Pattern"]) document.getElementById("own" + key).value = ownDraft[key.toLowerCase()] || "";
  document.getElementById("ownBoth").checked = Boolean(ownDraft.both);
}

let tryTimer = 0;
function tryDraft() {
  clearTimeout(tryTimer);
  tryTimer = setTimeout(async () => {
    if (!ownDraft) return;
    const { id, ...shared } = ownDraft;
    document.getElementById("themeCode").value = JSON.stringify(shared);
    try {
      // While you change colors the page shows exactly these, not the version made from them.
      const res = await showLook(draftLook({ ...ownDraft, both: false }));
      if (!ownDraft) return;
      const moved = res.moved.map((k) => OWN_COLOR_NAMES[k]);
      document.getElementById("ownNote").textContent = moved.length ? `Changed a little so that everything stays easy to read: ${moved.join(", ")}.` : "Everything is easy to read with these colors.";
    } catch (err) { showError(err); }
  }, 80);
}

/* A new theme starts from the one in use, in the brightness that is on the screen now. */
function openThemeEditor(own) {
  const base = lookInfo.themes.find((t) => t.id === (own ? own.id : look.theme)) || lookInfo.themes[0];
  const dark = look.brightness === "dark" || (look.brightness === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
  const colors = (dark ? base.looks.dark : base.looks.light) || Object.values(base.looks)[0];
  const start = {};
  for (const key of Object.keys(OWN_COLOR_NAMES)) start[key] = colors[key];
  ownDraft = own ? { ...start, ...own } : { ...start, id: "own-" + Date.now().toString(36), name: `My ${base.name}`.slice(0, 40) };
  document.getElementById("themeEditorTitle").textContent = own ? `Change ${own.name}` : "Your own theme";
  document.getElementById("themeEditor").hidden = false;
  document.getElementById("themeEditorTitle").focus();
  fillThemeEditor();
  tryDraft();
}

function closeThemeEditor() {
  clearTimeout(tryTimer);
  ownDraft = null;
  document.getElementById("themeEditor").hidden = true;
  document.getElementById("newThemeBtn").focus();
}

document.getElementById("newThemeBtn").addEventListener("click", () => {
  if (look.own_themes.length >= 24) showBanner("You have 24 themes of your own. Delete one to make another.", true);
  else if (lookInfo) openThemeEditor(null);
});
document.getElementById("cancelThemeBtn").addEventListener("click", () => { closeThemeEditor(); showLook(null).catch(showError); });
document.getElementById("themeEditor").addEventListener("input", (e) => {
  if (!ownDraft) return;
  if (e.target.dataset.ownColor) ownDraft[e.target.dataset.ownColor] = e.target.value;
  else if (e.target.id === "ownName") ownDraft.name = e.target.value;
  else if (e.target.id === "ownBoth") ownDraft.both = e.target.checked;
  else if (["ownFont", "ownCorners", "ownPattern"].includes(e.target.id)) ownDraft[e.target.id.slice(3).toLowerCase()] = e.target.value;
  else return;
  if (ownDraft.name.trim()) tryDraft();
});
document.getElementById("themeEditor").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!ownDraft.name.trim()) { showBanner("Give your theme a name first.", true); document.getElementById("ownName").focus(); return; }
  clearTimeout(tryTimer);
  try {
    await showLook(draftLook(), { save: true });
    showBanner(`${ownDraft.name.trim()} is saved and in use.`);
    closeThemeEditor();
  } catch (err) { showError(err); }
});
document.getElementById("randomThemeBtn").addEventListener("click", () => {
  const any = (list) => list[Math.floor(Math.random() * list.length)];
  const hue = Math.random() * 360, dark = Math.random() < 0.6;
  const color = (h, s, l) => {
    const part = (n) => { const k = (n + h / 30) % 12; return Math.round(255 * (l - s * Math.min(l, 1 - l) * Math.max(-1, Math.min(k - 3, 9 - k, 1)))).toString(16).padStart(2, "0"); };
    return `#${part(0)}${part(8)}${part(4)}`;
  };
  Object.assign(ownDraft, {
    bg: color(hue, 0.45, dark ? 0.08 : 0.93), surface: color(hue, 0.4, dark ? 0.13 : 0.98), text: color(hue, 0.3, dark ? 0.93 : 0.12),
    accent: color((hue + any([30, 120, 150, 180, 210])) % 360, 0.85, dark ? 0.66 : 0.4),
    ok: dark ? "#3fb950" : "#117a37", warn: dark ? "#d29922" : "#9a6700", danger: dark ? "#f85149" : "#c62828",
    font: any(["", "", "round", "serif", "mono"]), corners: any(["", "sharp", "soft"]), pattern: any(["", "stars", "dots", "grid", "pixels", "rain", "felt"]),
  });
  fillThemeEditor();
  tryDraft();
});
document.getElementById("copyThemeCodeBtn").addEventListener("click", async () => {
  const box = document.getElementById("themeCode");
  try { await navigator.clipboard.writeText(box.value); showBanner("Theme code copied."); }
  catch (_) { box.select(); showBanner("Press Ctrl+C or Command+C to copy the code.", true); }
});
document.getElementById("useThemeCodeBtn").addEventListener("click", async () => {
  try {
    const given = JSON.parse(document.getElementById("themeCode").value);
    // The app checks the code. What it does not know or trust is left out.
    const id = "own-code";
    const res = await api("/api/appearance", { method: "POST", body: { appearance: { theme: id, own_themes: [{ ...given, id }] }, themes: true } });
    const theme = res.appearance.own_themes[0];
    if (!theme) throw new Error();
    const colors = Object.values(res.themes.find((t) => t.id === id).looks)[0];
    const start = {};
    for (const key of Object.keys(OWN_COLOR_NAMES)) start[key] = colors[key];
    ownDraft = { ...start, ...theme, id: ownDraft.id };
    showBanner("");
    fillThemeEditor();
    tryDraft();
  } catch (_) { showBanner("That is not a theme code. Copy all of it and try again.", true); }
});
document.getElementById("resetLookBtn").addEventListener("click", async () => {
  if (ownDraft) closeThemeEditor();
  await setLook({ theme: "standard", brightness: "auto", accent: "", text_size: 100, spacing: "normal", decorations: true, start_tab: "overview", tab_order: pageTabs().map((b) => b.dataset.tab).sort((a, b) => ALL_PAGES.indexOf(a) - ALL_PAGES.indexOf(b)) });
  showBanner("Everything looks as it did at first. Themes you made are still there.");
});
document.getElementById("lookCard").addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  const own = (id) => look.own_themes.find((t) => t.id === id);
  if (btn.dataset.theme !== undefined || btn.dataset.accent !== undefined) {
    if (ownDraft) closeThemeEditor();
    setLook(btn.dataset.theme !== undefined ? { theme: btn.dataset.theme } : { accent: btn.dataset.accent });
  } else if (btn.dataset.editTheme) openThemeEditor(own(btn.dataset.editTheme));
  else if (btn.dataset.deleteTheme) {
    const id = btn.dataset.deleteTheme;
    openConfirm(`Delete ${own(id).name}?`, "Delete", "The theme is removed from this computer. You can't undo this.", async () => {
      if (ownDraft) closeThemeEditor();
      await showLook({ ...look, theme: look.theme === id ? "standard" : look.theme, own_themes: look.own_themes.filter((t) => t.id !== id) }, { save: true });
    });
  } else if (btn.dataset.move) {
    const [tab, by] = btn.dataset.move.split(" ");
    const order = pageTabs().map((b) => b.dataset.tab);
    const from = order.indexOf(tab);
    order.splice(from + Number(by), 0, order.splice(from, 1)[0]);
    setLook({ tab_order: order });
  }
});
document.getElementById("lookCard").addEventListener("change", (e) => {
  const el = e.target;
  if (el.id === "lookBrightness") setLook({ brightness: el.value });
  else if (el.id === "lookTextSize") setLook({ text_size: Number(el.value) });
  else if (el.id === "lookSpacing") setLook({ spacing: el.value });
  else if (el.id === "lookStart") setLook({ start_tab: el.value });
  else if (el.id === "lookDecorations") setLook({ decorations: el.checked });
  else if (el.id === "ownAccent") setLook({ accent: el.value });
});
/* --- Games Table & Mods Sidebar --- */
const STORE_NAMES = { steam: "Steam", steam_archived: "Cold Archive", xbox: "Xbox", epic: "Epic Games", gog: "GOG", emulation: "Emulation", custom: "Added by you" };

function byGameName(a, b) {
  return String(a.name || "").localeCompare(String(b.name || ""), undefined, { numeric: true, sensitivity: "base" });
}

/* --- Covers: a letter first, then the picture the handheld already has. Nothing comes from the internet. --- */
const covers = new Map();
const coversAsked = new Set();
let coversLoading = false;
const coverKey = (g) => `${String(g.store || "").replace(/_archived$/, "")}:${g.id || ""}`;
function coverBox(g) {
  const letter = String(g.name || "").match(/[\p{L}\p{N}]/u);
  return `<span class="cover" data-cover="${esc(coverKey(g))}" aria-hidden="true">${esc(letter ? letter[0].toUpperCase() : "")}</span>`;
}
/* Save backups know a game only by its name. */
function gameByName(name) {
  const plain = (s) => String(s || "").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
  return ((stateCache && stateCache.all_games) || []).find((g) => plain(g.name) === plain(name)) || { name };
}
/* The handheld keeps the saves of all emulators under one name. */
const saveTitle = (name) => String(name || "").replace(/^EmuDeck Saves/, "Emulator saves");
/* Emulated games have covers when ES-DE downloaded them. Asks for a screenful at a time, only for the rows on the page. */
let romCoversLoading = false;
async function loadRomCovers() {
  if (romCoversLoading) return;
  romCoversLoading = true;
  try {
    for (;;) {
      const lib = emuLibrary;
      const keys = Array.from(document.querySelectorAll('#emuGames [data-cover^="rom:"]'), (box) => box.dataset.cover)
        .filter((key) => !coversAsked.has(key)).slice(0, 40);
      if (!lib || !keys.length) break;
      const res = await api("/api/emulation/covers?" + keys.map((key) => "game=" + encodeURIComponent(key.slice(4))).join("&"));
      if (emuLibrary !== lib) continue; // another handheld, or a fresh list
      Object.entries(res.covers || {}).forEach(([key, pic]) => covers.set(key, pic));
      showCovers();
      if (!res.complete) break; // the handheld did not answer; the letters stay
      keys.forEach((key) => coversAsked.add(key));
    }
  } catch (_) {
    /* The letters stay; opening the list again tries again. */
  } finally {
    romCoversLoading = false;
  }
}
function showCovers() {
  document.querySelectorAll("[data-cover]").forEach((box) => {
    const pic = covers.get(box.dataset.cover);
    if (!pic || box.firstElementChild) return;
    const img = document.createElement("img");
    img.alt = "";
    img.decoding = "sync";
    img.src = `data:image/${pic.startsWith("iVBOR") ? "png" : "jpeg"};base64,${pic}`;
    box.replaceChildren(img);
  });
}
async function loadCovers() {
  const keys = ((stateCache && stateCache.all_games) || []).map(coverKey);
  if (coversLoading || keys.every((k) => coversAsked.has(k))) return;
  const device = computeDeviceCacheKey(stateCache);
  coversLoading = true;
  try {
    const res = await api("/api/covers");
    if (computeDeviceCacheKey(stateCache) !== device) return;
    Object.entries(res.covers || {}).forEach(([key, pic]) => covers.set(key, pic));
    if (res.complete) keys.forEach((k) => coversAsked.add(k));
    showCovers();
  } catch (_) {
    /* The letters stay; the next refresh tries again. */
  } finally {
    coversLoading = false;
    if (computeDeviceCacheKey(stateCache) !== device) loadCovers(); // another handheld was chosen meanwhile
  }
}

/* --- What is known about each installed game besides its size: it comes a moment after the list, and unknown stays unknown --- */
const GAME_FACTS_MAX_AGE = 5 * 60 * 1000;
let gameFacts = null; // key -> last played, time played and where the saves are; null until the handheld has answered
let gameFactsNotes = [];
let gameFactsAt = 0;
let gameFactsLoading = false;
let gameSort = { by: "name", down: false };
const gamePick = new Set();
const gameKey = (g) => `${g.store}:${g.id || ""}:${g.drive || ""}`;
const factsOf = (g) => (gameFacts && gameFacts[gameKey(g)]) || {};
const listedGames = () => (stateCache && (stateCache.all_games || stateCache.games)) || [];
const SAVE_PLACES = { cloud: ["ok", "✓ Online", 0], backed_up: ["ok", "✓ Backed up", 1], neither: ["warn", "! Not backed up", 2] };

function forgetGameFacts() {
  gameFacts = null;
  gameFactsNotes = [];
  gameFactsAt = 0;
  gamePick.clear();
}

async function loadGameFacts(fresh = false) {
  const games = listedGames();
  if (gameFactsLoading || !games.length || document.getElementById("tab-storage").hidden || !(stateCache.connection && stateCache.connection.ok)) return;
  if (!fresh && gameFacts && Date.now() - gameFactsAt < GAME_FACTS_MAX_AGE && games.every((g) => gameFacts[gameKey(g)])) return;
  const device = computeDeviceCacheKey(stateCache);
  gameFactsLoading = true;
  try {
    const res = await api("/api/storage/facts");
    if (computeDeviceCacheKey(stateCache) !== device) return;
    gameFacts = res.games || {};
    gameFactsNotes = res.notes || [];
  } catch (err) {
    if (computeDeviceCacheKey(stateCache) !== device) return;
    gameFacts = gameFacts || {};
    gameFactsNotes = [`When you last played your games could not be read. ${err.message}`];
  } finally {
    gameFactsLoading = false;
    if (computeDeviceCacheKey(stateCache) !== device) loadGameFacts(); // another handheld was chosen meanwhile
  }
  gameFactsAt = Date.now();
  renderGamesTable();
}

function gameSortValue(g) {
  const facts = factsOf(g);
  switch (gameSort.by) {
    case "store": return STORE_NAMES[g.store] || g.store || null;
    case "drive": return g.drive || null;
    case "size": return Number(g.size_bytes) || null;
    case "last": return facts.last_played ?? null;
    case "time": return facts.play_seconds ?? null;
    case "saves": return (SAVE_PLACES[facts.save_state] || [])[2] ?? null;
    default: return null; // by name
  }
}

/* What is unknown comes last in both directions. */
function compareGames(a, b) {
  const down = gameSort.down ? -1 : 1;
  if (gameSort.by === "name") return down * byGameName(a, b);
  const [x, y] = [gameSortValue(a), gameSortValue(b)];
  if (x === null || y === null) return (x === null) - (y === null) || byGameName(a, b);
  return down * (typeof x === "string" ? x.localeCompare(y) : x - y) || byGameName(a, b);
}

function monthsAgo(months) {
  const day = new Date();
  const date = day.getDate();
  day.setMonth(day.getMonth() - months);
  if (day.getDate() !== date) day.setDate(0); // there is no 31st of June
  return day.getTime() / 1000;
}

const sentenceList = (names) => names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : names.join("");
/* Saves that are listed on the Saves page, but not known to be anywhere else. */
const canBackUp = (g) => Boolean(factsOf(g).save_name) && !["cloud", "backed_up"].includes(factsOf(g).save_state);

function renderGamePick() {
  const picked = listedGames().filter((g) => gamePick.has(gameKey(g)));
  document.getElementById("gamePickBar").hidden = !picked.length;
  if (!picked.length) return;
  const byDrive = new Map();
  picked.forEach((g) => { if (g.size_bytes) byDrive.set(g.drive || "?", (byDrive.get(g.drive || "?") || 0) + Number(g.size_bytes)); });
  const room = sentenceList([...byDrive].sort().map(([drive, bytes]) => `${fmtGib(bytes)} on drive ${drive}`));
  const noSize = picked.filter((g) => !g.size_bytes).length;
  const risky = picked.filter((g) => !["cloud", "backed_up"].includes(factsOf(g).save_state));
  const stores = new Set(picked.map((g) => g.store));
  const how = [
    stores.has("steam") ? "For a Steam game, open Steam on the handheld, right-click the game and choose Manage, then Uninstall." : "",
    stores.has("xbox") ? "For an Xbox game, open Installed apps in Windows Settings on the handheld." : "",
    stores.has("epic") || stores.has("gog") ? "For an Epic or GOG game, use its own launcher." : "",
  ].filter(Boolean).join(" ");
  const lines = [
    `<strong>${picked.length === 1 ? "1 game" : `${picked.length} games`} chosen.</strong>${room ? ` Uninstalling ${picked.length === 1 ? "it" : "them"} frees ${esc(room)}.` : ""}${noSize ? ` The size of ${noSize === 1 ? "1 game is" : `${noSize} games is`} unknown.` : ""}`,
    risky.length && gameFacts ? `Check the saves of ${esc(sentenceList(risky.map((g) => g.name)))} first. They are not known to be saved anywhere else.` : "",
    `<span class="muted">${how}</span>`,
  ];
  document.getElementById("gamePickText").innerHTML = lines.filter(Boolean).map((line) => `<div>${line}</div>`).join("");
  document.getElementById("backUpPickedBtn").hidden = !picked.some(canBackUp);
}

function renderGamesTable() {
  if (!stateCache) return;
  const env = stateCache.environment || {};
  const vols = env.volumes || [];
  const nonC = vols.filter((v) => String(v.letter || "").toUpperCase() !== "C");
  const targetDrive = getSelectedDestDrive();
  const query = (document.getElementById("gameSearchInput").value || "").trim().toLowerCase();
  const driveFilter = (document.getElementById("gameDriveFilter").value || "").trim().toUpperCase();

  const allGames = listedGames();
  const storeFilter = document.getElementById("gameStoreFilter").value;
  const savesFilter = document.getElementById("gameSavesFilter").value;
  const idle = Number(document.getElementById("gameIdleFilter").value);
  const idleSince = idle ? monthsAgo(idle) : 0;
  const present = new Set(allGames.map(gameKey));
  gamePick.forEach((key) => { if (!present.has(key)) gamePick.delete(key); });
  let noDate = 0; // left out because nobody knows when they were played, which is not the same as long ago
  const filtered = allGames.filter((g) => {
    if (storeFilter && g.store !== storeFilter) return false;
    if (savesFilter && (factsOf(g).save_state || "unknown") !== savesFilter) return false;
    if (driveFilter && String(g.drive || "").toUpperCase() !== driveFilter) return false;
    if (query && !String(g.name || "").toLowerCase().includes(query) && !String(g.store || "").toLowerCase().includes(query)) return false;
    if (idle && !factsOf(g).last_played) { noDate += 1; return false; }
    return !idle || factsOf(g).last_played < idleSince;
  }).sort(compareGames);
  document.querySelectorAll("#gamesHead th").forEach((th) => {
    const mine = th.firstElementChild && th.firstElementChild.dataset.gameSort === gameSort.by;
    if (mine) th.setAttribute("aria-sort", gameSort.down ? "descending" : "ascending");
    else th.removeAttribute("aria-sort");
  });
  const note = document.getElementById("gameFactsNote");
  const notes = [...gameFactsNotes, noDate && gameFacts ? `${noDate === 1 ? "1 game is" : `${noDate} games are`} not shown because it is unknown when ${noDate === 1 ? "it was" : "they were"} last played.` : ""].filter(Boolean).join(" ");
  if (note.textContent !== notes) note.textContent = notes;
  note.hidden = !notes;
  const unknown = gameFacts || !(stateCache.connection && stateCache.connection.ok) ? '<span class="muted">Unknown</span>' : '<span class="muted">Reading...</span>';
  const from = (source) => ({ steam: "Noted by Steam", playnite: "Imported from Playnite", both: "Counted by Playtime and imported from Playnite" })[source] || "Counted by Playtime";

  document.getElementById("gamesBody").innerHTML = filtered.map((g) => {
    const sz = g.size_bytes ? fmtGib(g.size_bytes) : '<span class="muted">Unknown</span>';
    const facts = factsOf(g);
    const last = facts.last_played ? `<span title="${from(facts.last_played_from)}">${fmtDay(facts.last_played)}</span>` : unknown;
    const played = Number.isFinite(facts.play_seconds) ? `<span title="${from(facts.play_seconds_from)}">${fmtPlay(facts.play_seconds)}</span>` : unknown;
    const place = SAVE_PLACES[facts.save_state];
    const saves = place ? `<span class="pill ${place[0]}" title="${esc(facts.save_detail)}">${place[1]}</span>` : facts.save_detail ? `<span class="muted" title="${esc(facts.save_detail)}">Unknown</span>` : unknown;
    const key = gameKey(g);
    const store = String(g.store || "steam");
    let storeBadge = `<span class="pill">${esc(STORE_NAMES[store] || store)}</span>`;
    if (store === "xbox") storeBadge = `<span class="pill warn">Xbox</span>`;
    else if (store === "steam_archived") storeBadge = `<span class="pill accent">Cold Archive</span>`;

    let actions = "";
    if (store === "steam_archived") {
      actions = `<button class="btn compact" type="button" data-restore-archive-appid="${esc(g.id)}">Restore to C:</button>`;
    } else if (store !== "steam" || !g.can_move_to_sd) {
      actions = `<span class="pill warn">Stays on ${esc(g.drive || "C")}:</span>`;
    } else {
      const btns = [];
      if (nonC.length && String(g.drive || "").toUpperCase() !== targetDrive.toUpperCase()) {
        btns.push(`<button class="btn compact" type="button" data-move-appid="${esc(g.id)}">Move to ${esc(targetDrive)}:</button>`);
        btns.push(`<button class="btn compact" type="button" data-archive-appid="${esc(g.id)}">Cold Archive</button>`);
      } else if (nonC.length) {
        btns.push(`<span class="pill ok">On ${esc(targetDrive)}:</span>`);
        btns.push(`<button class="btn compact" type="button" data-move-c-appid="${esc(g.id)}">Move to C:</button>`);
      } else {
        btns.push(`<span class="muted">No second drive to move to</span>`);
      }
      actions = `<div class="row">${btns.join("")}</div>`;
    }
    const tick = `<input type="checkbox" data-pick-game="${esc(key)}" aria-label="Choose ${esc(g.name)}"${gamePick.has(key) ? " checked" : ""}${store === "steam_archived" ? ` disabled title="Restore it to Steam first to uninstall it."` : ""}>`;
    return `<tr><td><div class="with-cover">${tick}${coverBox(g)}<button class="name-btn" type="button" data-info-name="${esc(g.name)}" data-info-store="${esc(store)}" data-info-id="${esc(g.id)}">${esc(g.name)}</button></div></td><td>${storeBadge}</td><td>${esc(g.drive || "?")}: (${esc(g.filesystem || "")})</td><td>${sz}</td><td>${last}</td><td>${played}</td><td>${saves}</td><td>${actions}</td></tr>`;
  }).join("") || `<tr><td colspan="8" class="muted">${nothingReadYet(stateCache) ? "Your games show here once the handheld is connected." : allGames.length ? "No matching games found." : "No games were found. If some are installed, choose Refresh."}</td></tr>`;
  showCovers();
  renderGamePick();
}

function inferNexusDomainForGame(game) {
  if (!game) return "";
  const n = String(game.name || "").toLowerCase();
  if (n.includes("stardew")) return "stardewvalley";
  if (n.includes("cyberpunk")) return "cyberpunk2077";
  if (n.includes("baldur")) return "baldursgate3";
  if (n.includes("silksong")) return "hollowknightsilksong";
  if (n.includes("hollow knight")) return "hollowknight";
  if (n.includes("skyrim")) return n.includes("special edition") ? "skyrimspecialedition" : "skyrim";
  if (n.includes("witcher 3")) return "witcher3";
  if (n.includes("celeste")) return "celeste";
  if (n.includes("balatro")) return "balatro";
  return n.replace(/[^a-z0-9]+/g, "");
}

const MOD_KIND_LABELS = {
  smapi: "SMAPI mods",
  cyberpunk: "RED4ext and archive mods",
  balatro: "Lovely mods",
  celeste: "Everest mods",
  "hollow-knight": "Lumafly mods",
  bg3: ".pak mods",
  bepinex: "BepInEx mods",
};
function modKindLabel(adapter) {
  return MOD_KIND_LABELS[String(adapter || "").toLowerCase()] || "Mods folder";
}

/* For any other game the person chooses the folder that a mod's files go into. */
function hasKnownModTool(g) {
  return Boolean(MOD_KIND_LABELS[String(g.adapter || "").toLowerCase()]);
}

/* Games with their own mod tools come first; soundtracks are Steam entries with nothing to mod. */
function moddableGames(data) {
  const known = (g) => (hasKnownModTool(g) ? 0 : g.mod_rules ? 1 : 2);
  return ((data && data.games) || [])
    .filter((g) => !/\bsoundtrack\b/i.test(String(g.name || "")))
    .sort((a, b) => known(a) - known(b) || byGameName(a, b));
}

function renderModsSidebar() {
  if (!stateCache) return;
  renderNexusLinks();
  const q = (document.getElementById("modGameSearchInput").value || "").trim().toLowerCase();
  const games = moddableGames(stateCache).filter((g) => !q || String(g.name || "").toLowerCase().includes(q));
  if (!selectedModGameId && games.length) {
    selectedModGameId = String(games[0].id || games[0].name);
  }
  document.getElementById("modGameSearchInput").hidden = (stateCache.games || []).length < 8;
  const row = (g) => {
    const gid = String(g.id || g.name);
    const twice = games.filter((o) => byGameName(o, g) === 0).length > 1;
    const kind = [MOD_KIND_LABELS[String(g.adapter || "").toLowerCase()] || (g.mod_rules || {}).kind, twice ? STORE_NAMES[g.store] || g.store : ""].filter(Boolean).join(" · ");
    return `<button class="game-select-btn" type="button" data-select-mod-game="${esc(gid)}" aria-current="${gid === selectedModGameId}">
      ${coverBox(g)}<span><strong>${esc(g.name)}</strong>${kind ? `<span class="muted">${esc(kind)}</span>` : ""}</span>
    </button>`;
  };
  const withTools = games.filter(hasKnownModTool);
  const inArchive = games.filter((g) => !hasKnownModTool(g) && g.mod_rules);
  const others = games.filter((g) => !hasKnownModTool(g) && !g.mod_rules);
  const group = (title, list) => list.length ? `<div class="mods-group">${title}</div>${list.map(row).join("")}` : "";
  document.getElementById("modGamesSidebar").innerHTML = (group("Known mod tools", withTools) + group("With a mod guide", inArchive) + group("Other games", others)) || `<div class="muted" style="padding:0 6px;">${q ? "No games match." : "No games you can mod were found."}</div>`;
  showCovers();

  const excl = stateCache.excluded || [];
  document.getElementById("excludedSummary").textContent = `Locked or hidden (${excl.length})`;
  document.getElementById("excludedList").innerHTML = excl.map((e) => {
    const actionEl = e.anti_cheat_unknown
      ? `<button class="btn compact" type="button" data-check-again>Try Again</button>`
      : e.anti_cheat_protected
      ? `<span class="pill warn">Anti-cheat</span>`
      : `<button class="btn compact" type="button" data-unexclude-name="${esc(e.name)}">Restore</button>`;
    return `<div class="row-between"><span><strong>${esc(e.name)}</strong><br><span style="font-size:0.82rem;">${esc(e.exclude_reason)}</span></span>${actionEl}</div>`;
  }).join("") || "<span>None</span>";

  const selected = (stateCache.games || []).find((g) => String(g.id || g.name) === selectedModGameId);
  if (selected) {
    document.getElementById("selectedModGameTitle").innerHTML = `<button class="name-btn" type="button" data-info-name="${esc(selected.name)}" data-info-store="${esc(selected.store || "")}" data-info-id="${esc(selected.id || "")}">${esc(selected.name)}</button>`;
    document.getElementById("selectedModGameMeta").textContent = selected.install_dir || modKindLabel(selected.adapter);
    document.getElementById("modGameActions").hidden = false;
    document.getElementById("modViewButtons").hidden = false;
    document.getElementById("checkPatchGuardBtn").hidden = selected.store !== "steam";
    const domInp = document.getElementById("nexusDomainInput");
    if (domInp && !domInp.value) domInp.value = inferNexusDomainForGame(selected);
  } else {
    document.getElementById("selectedModGameTitle").textContent = "No game selected";
    document.getElementById("selectedModGameMeta").textContent = "Install a supported game on the handheld, or add its folder. Online games with anti-cheat stay locked.";
    document.getElementById("modGameActions").hidden = true;
    document.getElementById("modViewButtons").hidden = true;
    installedMods = [];
    document.getElementById("installedModsBody").innerHTML = "";
  }
}

/* What the archive says about a game: steps with a title, and a link where something has to be downloaded. */
const RULE_SOURCES = { thunderstore: "From Thunderstore's list of games and their mod loaders.", "mod-organizer": "From Mod Organizer's list of games.", steam: "From Steam's list of games with a Workshop.", guides: "Put together from public guides for this game.", community: "Shared by another player and looked over before it was added.", own: "This is your own guide." };
function hostOf(url) {
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch (_) { return ""; }
}
const GUIDE_NOTE = "Guides come from the community and public pages. Not every one was tried, and your game's version, store or folders may need something different. If the mod's own page says something else, follow that.";
function ruleSteps(rules) {
  return `<ol class="mods-guide">${rules.steps.map((s) => `<li><div>${s.title ? `<strong>${esc(s.title)}</strong><div class="muted">${esc(s.text)}</div>` : esc(s.text)}${
    s.url ? `<a href="${esc(safeHttpsUrl(s.url))}" target="_blank" rel="noopener">${esc(s.link)}</a> <span class="muted">(${esc(hostOf(s.url))})</span>` : ""}</div></li>`).join("")}</ol>
    <p class="muted" style="margin:0;">${esc(RULE_SOURCES[rules.source] || "")} ${rules.source === "own" ? "" : esc(GUIDE_NOTE)}</p>`;
}

function renderModGuides() {
  const selected = (stateCache && stateCache.games || []).find((g) => String(g.id || g.name) === selectedModGameId);
  const activeAdapter = selected ? String(selected.adapter || "").toLowerCase() : "";
  const stepList = (g) => `<ol class="mods-guide">${(g.steps || []).map((s) => {
    const cutAt = String(s).indexOf(": ");
    return cutAt > 0 && cutAt < 48
      ? `<li><div><strong>${esc(s.slice(0, cutAt))}</strong><div class="muted">${esc(s.slice(cutAt + 2))}</div></div></li>`
      : `<li><div>${esc(s)}</div></li>`;
  }).join("")}</ol>`;
  const mine = PACKAGED_MOD_GUIDES.find((g) => g.adapter === activeAdapter);
  const rules = selected && !hasKnownModTool(selected) ? selected.mod_rules : null;
  const others = PACKAGED_MOD_GUIDES.filter((g) => g !== mine);
  document.getElementById("modGuidesContainer").innerHTML =
    (rules ? ruleSteps(rules) : mine ? stepList(mine) : `<p class="muted" style="margin:0;">There is no guide for this game, because the app does not know how its mods work. The mod's own page says which folder its files belong in. Add Mod asks you for that folder, suggests likely ones, and shows where each file goes.</p>`)
    + (selected && activeAdapter === "generic" ? `<div class="row"><button class="btn" type="button" data-guide-edit>${rules ? (rules.source === "own" ? "Change or Share My Guide" : "Change This Guide") : "Make a Guide"}</button></div>` : "")
    + `<details><summary>Guides for other games</summary><div class="stack" style="margin-top:10px;">${
      others.map((g) => `<details><summary>${esc(g.title)}</summary>${stepList(g)}</details>`).join("")
    }</div></details>`;
}

function computeDeviceCacheKey(data) {
  if (!data) return "";
  const mode = String(data.mode || "");
  if (mode === "demo") return "demo";
  const cfg = data.config || {};
  return `${mode}:${cfg.active_device_id || ""}:${cfg.host || ""}`;
}

function resetActiveDeviceSubcaches(nextData = null) {
  computersFor = "";
  document.getElementById("computersBox").innerHTML = "";
  healthTabLoadedOnce = false;
  mediaItemsCache = [];
  mediaTotals = null;
  mediaShown = MEDIA_PAGE;
  activeMediaSource = "all";
  thumbDataUrlCache.clear();
  covers.clear();
  coversAsked.clear();
  forgetGameFacts();
  selectedMediaIds.clear();
  mediaAutoLoaded = false;
  emuLibrary = null;
  emuSystem = "";
  leftovers = [];
  showLeftovers(LEFTOVERS_INTRO);
  installedMods = [];
  modUpdates = new Map();
  forgetSaves();
  forgetPlaytime();
  syncMediaSelection();
  const mGrid = document.getElementById("mediaGalleryGrid");
  if (mGrid) mGrid.innerHTML = "";
  const mCount = document.getElementById("mediaCountLabel");
  if (mCount) mCount.textContent = "Not loaded yet.";
  document.querySelectorAll("#mediaSourcePills button[data-media-source]").forEach((b) => {
    const src = (b.dataset && b.dataset.mediaSource) || b.getAttribute("data-media-source") || "";
    b.setAttribute("aria-pressed", src === "all" ? "true" : "false");
  });
  const mExp = document.getElementById("mediaExportResultBox");
  if (mExp) { mExp.hidden = true; mExp.textContent = ""; }
  const bagPill = document.getElementById("bagSafetyPill");
  if (bagPill) {
    bagPill.textContent = "Inspecting...";
    bagPill.className = "pill";
  }
  const bBox = document.getElementById("batteryHealthBox");
  if (bBox) {
    bBox.innerHTML = "<div>Choose Check Battery to see how the battery is holding up and what last woke the handheld.</div>";
  }
  const sBox = document.getElementById("startupAppsBox");
  if (sBox) sBox.innerHTML = "Choose Refresh to see them.";
  const restoreSBtn = document.getElementById("restoreStartupBtn");
  if (restoreSBtn) restoreSBtn.disabled = true;

  const nextGames = (nextData && Array.isArray(nextData.games)) ? nextData.games : [];
  if (selectedModGameId && !nextGames.some((g) => String(g.id || g.name) === selectedModGameId)) {
    selectedModGameId = nextGames.length ? String(nextGames[0].id || nextGames[0].name) : "";
  }

  const safetyPanel = document.getElementById("tab-safety");
  if (safetyPanel && !safetyPanel.hidden) {
    healthTabLoadedOnce = true;
    loadBatteryHealth(true);
    loadStartupApps(true);
  }
}

function renderState(data) {
  const nextDeviceKey = computeDeviceCacheKey(data);
  if (activeDeviceCacheKey && nextDeviceKey && nextDeviceKey !== activeDeviceCacheKey) {
    resetActiveDeviceSubcaches(data);
  } else if (
    selectedModGameId
    && Array.isArray(data.games)
    && !data.games.some((g) => String(g.id || g.name) === selectedModGameId)
  ) {
    const first = moddableGames(data)[0];
    selectedModGameId = first ? String(first.id || first.name) : "";
  }
  activeDeviceCacheKey = nextDeviceKey;
  stateCache = data;
  const hw = data.hardware || {};
  const env = data.environment || {};
  const sys = data.system || {};
  const cfg = data.config || {};
  if (typeof cfg.can_run_local_handheld_mode === "boolean") {
    syncHostPlatformModeControls(cfg.can_run_local_handheld_mode, preflightCache && preflightCache.host_os);
  }
  const hp = data.handheld_profile || hw.handheld_profile || null;

  const connected = data.mode === "demo" || Boolean(data.connection && data.connection.ok);
  const isLocalHandheld = data.mode === "local_handheld" || (data.mode !== "demo" && cfg.mode === "local_handheld");
  const syncBtn = document.getElementById("syncNowBtn");
  if (syncBtn) syncBtn.hidden = isLocalHandheld;
  const hhRow = document.getElementById("handheldAppStatusRow");
  if (hhRow && (!connected || isLocalHandheld)) hhRow.hidden = true;
  const unfinished = setupUnfinished(data);
  document.getElementById("overviewWakeBtn").hidden = connected || isLocalHandheld || Boolean(data.is_connecting) || !hasHandheld(data);
  const isOfflineCache = Boolean(data.is_offline_cache);
  const badge = document.getElementById("modeBadge");
  badge.textContent = data.mode === "demo" ? "Preview Mode" : (connected ? "Connected" : data.is_connecting ? "Connecting..." : (isOfflineCache ? "Asleep or offline" : hasHandheld(data) ? "Not connected" : "Needs Setup"));
  badge.className = "pill " + (data.mode === "demo" ? "accent" : (connected ? "ok" : (isOfflineCache || hasHandheld(data) ? "accent" : "warn")));

  // Detected Handheld Model Profile badges
  const topProfileBadge = document.getElementById("handheldProfileBadge");
  const profileRow = document.getElementById("profileBadgesRow");
  const profileAdvBox = document.getElementById("profileAdvisoryBox");
  if (hp && hp.display_name) {
    if (topProfileBadge) {
      topProfileBadge.hidden = !headerExtras(data).model;
      topProfileBadge.textContent = hp.display_name;
    }
    if (profileRow) {
      const pills = [];
      if (hp.oem_control_app) pills.push(`<span class="pill">${esc(hp.oem_control_app)}</span>`);
      if (hp.supports_xbox_fse_native) pills.push(`<span class="pill ok">Xbox FSE Native</span>`);
      if (hp.nominal_battery_wh) pills.push(`<span class="pill">${esc(hp.nominal_battery_wh)} Wh Spec</span>`);
      profileRow.innerHTML = pills.join("");
    }
    const advisories = [...(hp.advisories || []), ...(hw.advisories || [])];
    const uniqueAdv = Array.from(new Set(advisories.filter(Boolean)));
    if (profileAdvBox) {
      profileAdvBox.hidden = uniqueAdv.length === 0;
      profileAdvBox.textContent = uniqueAdv.join(" ");
    }
  } else {
    if (topProfileBadge) topProfileBadge.hidden = true;
    if (profileRow) profileRow.innerHTML = "";
    if (profileAdvBox) profileAdvBox.hidden = true;
  }

  const syncPill = document.getElementById("syncStatusPill");
  const syncInfo = data.sync_status || null;
  if (syncPill && headerExtras(data).sync) {
    syncPill.hidden = false;
    syncPill.textContent = syncInfo.label;
    syncPill.className = "pill " + (syncInfo.state === "synced" ? "ok" : (syncInfo.state === "offline_cached" ? "accent" : ""));
  } else if (syncPill) {
    syncPill.hidden = true;
  }

  const unconfigured = data.mode !== "demo" && !connected && !cfg.host && cfg.mode !== "local_handheld";
  document.getElementById("firstRunBanner").hidden = !unfinished || Boolean(data.is_connecting);
  document.getElementById("firstRunTitle").textContent = unconfigured ? "Connect your handheld" : "Finish connecting your handheld";
  document.getElementById("firstRunText").textContent = unconfigured
    ? "The Setup Wizard takes you through it step by step and ends with your first save backup."
    : "The Setup Wizard goes on where you stopped. If this handheld was connected before, wake it and choose Refresh.";
  document.getElementById("previewBanner").hidden = data.mode !== "demo";
  document.getElementById("quickActionsCard").hidden = unfinished; // none of them works without a handheld
  isConnected = connected;
  showComputers();
  document.getElementById("lookAtStartChk").checked = Boolean(cfg.look_for_saves_at_start);
  renderNextSteps();
  if ((AUTO_OPEN_WIZARD || unconfigured) && !wizardAutoShown && data.mode !== "demo") {
    wizardAutoShown = true;
    openWizard();
  }
  if (AUTO_OPEN_WIZARD && !wizardAutoShown && data.mode === "demo") {
    wizardAutoShown = true;
    openWizard();
  }

  const devices = cfg.devices || [];
  const topSel = document.getElementById("topDeviceSelect");
  if (headerExtras(data).menu) {
    topSel.hidden = false;
    topSel.innerHTML = devices.map((d) =>
      `<option value="${esc(d.id)}" ${d.id === cfg.active_device_id ? "selected" : ""}>${esc(d.name || d.host || d.id)}</option>`
    ).join("");
  } else {
    topSel.hidden = true;
  }

  const displayDevice = (hp && hp.display_name) || hw.friendly_name || "Windows Handheld";
  document.getElementById("deviceSummary").innerHTML =
    `<div class="kv-row"><span>Model</span><strong>${esc(displayDevice)}</strong></div>` +
    `<div class="kv-row"><span>Memory &amp; Windows</span><strong>${esc(sys.installed_ram_gb || hw.total_ram_gb || "?")} GB${hw.os_caption ? " · " + esc(hw.os_caption) : ""}</strong></div>` +
    `<div class="kv-row"><span>Battery</span><strong>${sys.battery_percent != null ? esc(sys.battery_percent) + "%" : "Unknown"} ${sys.on_ac ? "(plugged in)" : ""}</strong></div>` +
    `<div class="kv-row"><span>Backups go to</span><strong>${esc(env.backup_root || "Auto")}</strong></div>`;

  const diskStatus = sys.disk_health_summary || "Unknown";
  const secRowsHtml =
    `<div class="kv-row"><span>BIOS version</span><strong>${esc(sys.bios_version || "Unknown")}</strong></div>` +
    `<div class="kv-row"><span>Graphics driver</span><strong>${esc(sys.gpu_driver_version || sys.gpu_name || "Unknown")}</strong></div>` +
    `<div class="kv-row"><span>Windows Security</span><strong>${sys.defender_enabled === true ? "On" : (sys.defender_enabled === false ? "Off" : "Unknown")}</strong></div>` +
    `<div class="kv-row"><span>Drive health</span><strong>${esc(diskStatus)}</strong></div>`;
  document.getElementById("securitySummary").innerHTML = secRowsHtml;

  const detTable = document.getElementById("detailedHardwareReadonlyTable");
  if (detTable) {
    detTable.innerHTML =
      `<div class="kv-row"><span>Model</span><strong>${esc(displayDevice)} (${esc((hp && hp.family_id) || "windows")})</strong></div>` +
      `<div class="kv-row"><span>Maker's control app</span><strong>${esc((hp && hp.oem_control_app) || "None found")}</strong></div>` +
      `<div class="kv-row"><span>Graphics chip</span><strong>${esc(sys.gpu_name || "Unknown")}</strong></div>` +
      `<div class="kv-row"><span>Smart App Control</span><strong>${esc(sys.smart_app_control || "Unknown")}</strong></div>` +
      `<div class="kv-row"><span>Remote connection service (SSH)</span><strong>${esc(sys.sshd_status || "Not used")}</strong></div>` +
      secRowsHtml;
  }

  const vols = env.volumes || [];
  document.getElementById("driveBars").innerHTML = vols.map((v) => {
    const tot = v.total_bytes || 1;
    const free = v.free_bytes || 0;
    const usedPct = Math.max(0, Math.min(100, Math.round(((tot - free) / tot) * 100)));
    return `<div><div class="row-between"><strong>${esc(v.letter)}: (${esc(v.fs || "Volume")})</strong><span>${fmtGib(free)} free of ${fmtGib(tot)}</span></div><div class="bar"><span style="width:${usedPct}%"></span></div></div>`;
  }).join("") || "<span class='muted'>No drives reported yet.</span>";
  if (nothingReadYet(data)) {
    const wait = (what) => `<span class="muted">${hasHandheld(data) ? "Wake the handheld and choose Refresh" : "Connect your handheld"} to see ${what}.</span>`;
    document.getElementById("deviceSummary").innerHTML = wait("its model, memory and battery");
    document.getElementById("driveBars").innerHTML = wait("its drives and free space");
    document.getElementById("securitySummary").innerHTML = wait("this");
    if (detTable) detTable.innerHTML = wait("this");
  }

  const driveFilter = document.getElementById("gameDriveFilter");
  const curFilter = driveFilter.value;
  driveFilter.innerHTML = '<option value="">All Drives</option>' + vols.map((v) => `<option value="${esc(v.letter)}">${esc(v.letter)}: (${esc(v.fs || "")})</option>`).join("");
  driveFilter.value = curFilter;

  const driveSel = document.getElementById("destDriveSelect");
  const prevDrive = driveSel.value;
  const nonC = vols.filter((v) => String(v.letter || "").toUpperCase() !== "C");
  if (nonC.length) {
    driveSel.innerHTML = nonC.map((v) => `<option value="${esc(v.letter)}">${esc(v.letter)}: (${esc(v.fs || "Drive")})</option>`).join("");
    if (nonC.some((v) => v.letter === prevDrive)) driveSel.value = prevDrive;
    driveSel.disabled = false;
  } else {
    driveSel.innerHTML = '<option value="">No secondary drive</option>';
    driveSel.disabled = true;
  }

  const sdSel = document.getElementById("sdFormatDriveSelect");
  if (sdSel) {
    const prevSd = sdSel.value || "D";
    if (nonC.length) {
      sdSel.innerHTML = nonC.map((v) => `<option value="${esc(v.letter)}">${esc(v.letter)}: (${esc(v.fs || "Drive")})</option>`).join("");
      if (nonC.some((v) => v.letter === prevSd)) sdSel.value = prevSd;
    } else {
      sdSel.innerHTML = '<option value="D">D: (Insert microSD)</option>';
    }
  }

  const storeSel = document.getElementById("gameStoreFilter");
  const prevStore = storeSel.value;
  const stores = [...new Set(listedGames().map((g) => String(g.store || "steam")))].map((s) => [s, STORE_NAMES[s] || s]).sort((a, b) => a[1].localeCompare(b[1]));
  storeSel.innerHTML = '<option value="">All Stores</option>' + stores.map(([s, name]) => `<option value="${esc(s)}">${esc(name)}</option>`).join("");
  storeSel.value = stores.some(([s]) => s === prevStore) ? prevStore : "";

  renderGamesTable();
  renderModsSidebar();
  renderCapabilitiesAndTabs(data);
  loadCovers();
  loadGameFacts();

  // Emulation workspace summary
  const detected = (data.streaming && data.streaming.detected) || {};
  const emuRoots = env.emulation_roots || [];
  const emuInp = document.getElementById("emuCustomRootInput");
  if (emuInp && !emuInp.value) {
    emuInp.value = cfg.custom_emulation_root || emuRoots[0] || "D:\\Emulation";
  }

  // Streaming cards
  const sunInp = document.getElementById("sunshineHostProbeInput");
  if (sunInp && !sunInp.value && cfg.pc_streaming_host) {
    sunInp.value = cfg.pc_streaming_host;
  }
  const streamCards = [
    {
      title: "Xbox Remote Play",
      body: "Stream from your Xbox console or Cloud Gaming using the built-in <strong>Xbox</strong> app, <strong>Greenlight</strong>, or <strong>Better xCloud</strong>. Set Control Mode to <strong>Gamepad</strong> first.",
      status: detected.xbox_app_installed ? "Xbox app installed" : (detected.greenlight ? "Greenlight installed" : "Not found"),
      launches: [
        { id: "xbox_app", label: "Open Xbox App" },
        { id: "greenlight", label: "Open Greenlight", installed: Boolean(detected.greenlight) },
      ],
    },
    {
      title: "PC Game Streaming (Sunshine + Moonlight)",
      body: "Run <strong>Sunshine</strong> on your gaming PC and <strong>Moonlight</strong> on your handheld. Best on your home Wi-Fi.",
      status: detected.moonlight ? "Moonlight installed" : "Not installed",
      launches: [{ id: "moonlight", label: "Open Moonlight", installed: Boolean(detected.moonlight) }],
      install: detected.moonlight ? null : { id: "install_moonlight", label: "Install Moonlight" },
    },
    {
      title: "PlayStation Remote Play",
      body: "Use <strong>chiaki-ng</strong>, which works with the handheld's own controls. Sony's <strong>PlayStation Remote Play</strong> app needs a PlayStation controller connected.",
      status: detected.chiaki_ng ? "chiaki-ng installed" : (detected.ps_remote_play ? "PlayStation app installed" : "Not installed"),
      launches: [{ id: "chiaki_ng", label: "Open chiaki-ng", installed: Boolean(detected.chiaki_ng) }],
      install: detected.chiaki_ng ? null : { id: "install_chiaki", label: "Install chiaki-ng" },
    },
  ];
  document.getElementById("streamingGrid").innerHTML = streamCards.map((c) => {
    const launchBtns = (c.launches || []).filter((l) => l.installed !== false).map((l) =>
      `<button class="btn compact" type="button" data-launch-app="${esc(l.id)}">${esc(l.label)}</button>`
    ).join("") + (c.install ? `<button class="btn compact" type="button" data-cap-setup="streaming" data-cap-action="${esc(c.install.id)}">${esc(c.install.label)}</button>` : "");
    return `<article class="card stack"><div class="row-between"><h2 style="margin:0;">${esc(c.title)}</h2><span class="pill">${esc(c.status)}</span></div><p class="muted" style="margin:0;">${c.body}</p><div class="row">${launchBtns}</div></article>`;
  }).join("");

  // Reversible Windows Power Presets
  const presets = data.presets || {};
  const pCur = data.presets_current || {};
  const renderPresetRow = ([id, meta]) => {
    const isOn = presetIsOn(id, pCur);
    const stateBadge = isOn ? `<span class="pill ok">On</span>` : nothingReadYet(data) ? "" : `<span class="pill">Off</span>`;
    const adminBadge = meta.requires_admin ? `<span class="pill warn">Needs administrator</span>` : "";
    return `<div class="row-between" style="border-bottom:1px solid var(--border); padding-bottom:10px;">
      <div style="flex:1 1 240px;">
        <div class="row"><strong>${esc(meta.title)}</strong>${adminBadge}${stateBadge}</div>
        <div class="muted">${esc(meta.summary)}</div>
      </div>
      ${isOn || nothingReadYet(data) ? "" : `<button class="btn compact" type="button" data-preset-id="${esc(id)}">Turn On</button>`}
    </div>`;
  };
  const entries = Object.entries(presets);
  const recommendedHtml = entries.filter(([, m]) => m.category !== "advanced").map(renderPresetRow).join("");
  const advancedEntries = entries.filter(([, m]) => m.category === "advanced");
  const advancedHtml = advancedEntries.length
    ? `<details style="margin-top:6px;"><summary>Advanced Boot Options</summary><div class="stack" style="margin-top:10px;">${advancedEntries.map(renderPresetRow).join("")}</div></details>`
    : "";
  document.getElementById("presetList").innerHTML = recommendedHtml + advancedHtml;

  document.getElementById("devicesListBox").innerHTML = devices.map((d) => {
    const isAct = cfg.active_device_id ? d.id === cfg.active_device_id : (d.host || "") === (cfg.host || "");
    const wakeBtn = d.mac_address ? `<button class="btn compact" type="button" data-wake-mac="${esc(d.mac_address)}">Wake</button>` : "";
    return `<div class="row-between" style="border-bottom:1px solid var(--border); padding-bottom:8px;">
      <div><strong>${esc(d.name)}</strong> <span class="muted">(${esc(d.mode === "local_handheld" ? "Local" : (d.host || "No host"))})</span> ${isAct ? '<span class="pill ok">Active</span>' : ""}</div>
      <div class="row">
        ${!isAct ? `<button class="btn compact" type="button" data-select-device="${esc(d.id)}">Switch</button>` : ""}
        <button class="btn compact" type="button" data-edit-device="${esc(d.id)}">Edit</button>
        ${wakeBtn}
        <button class="btn compact" type="button" data-remove-device="${esc(d.id)}">Remove</button>
      </div>
    </div>`;
  }).join("") || '<div class="muted">None added yet. The handheld from setup is in use.</div>';

  const maskMsg = cfg.nexus_api_key_configured
    ? `Saved: ${cfg.nexus_api_key_masked}`
    : "Not saved yet. You can find and add mods without it.";
  document.getElementById("nexusKeyMaskNote").textContent = maskMsg;
  const modsKeyNote = document.getElementById("modsNexusKeyNote");
  if (modsKeyNote) modsKeyNote.textContent = maskMsg;
}

/* What the header shows beside the connection label. Each fact is said once. */
function headerExtras(data) {
  const menu = ((data.config || {}).devices || []).length > 1;
  const sync = data.sync_status || {};
  return {
    menu,
    model: !menu, // the menu already names the handheld
    sync: Boolean(sync.label) && ["synced", "offline_cached", "connecting"].includes(sync.state),
  };
}

async function refreshHandheldAppStatus() {
  const row = document.getElementById("handheldAppStatusRow");
  const txt = document.getElementById("handheldAppStatusText");
  const btn = document.getElementById("overviewDeployLocalAppBtn");
  if (!row || !stateCache) return;
  const cfg = stateCache.config || {};
  const connected = stateCache.mode === "demo" || Boolean(stateCache.connection && stateCache.connection.ok);
  const isLocalHandheld = stateCache.mode === "local_handheld" || (stateCache.mode !== "demo" && cfg.mode === "local_handheld");
  if (!connected || isLocalHandheld) {
    row.hidden = true;
    return;
  }
  row.hidden = false;
  delete btn.dataset.older;
  try {
    const st = await api("/api/setup/handheld-app-status");
    if (st.installed && st.up_to_date) {
      txt.innerHTML = `App on the handheld: <strong>v${esc(st.installed_version || st.expected_version || "")}</strong> <span class="pill ok">Up to date</span>`;
      btn.textContent = "Reinstall";
      btn.hidden = st.installed_by === "setup"; // its own installer repairs that one
      return st;
    } else if (st.newer_on_handheld) {
      txt.innerHTML = `App on the handheld: <strong>v${esc(st.installed_version)}</strong> <span class="pill warn">Newer than this computer</span>`;
      btn.textContent = `Put v${st.expected_version} on Handheld`;
      btn.dataset.older = st.installed_version;
      btn.hidden = false;
      return st;
    } else if (st.installed) {
      txt.innerHTML = `App on the handheld: <strong>v${esc(st.installed_version || "?")}</strong> <span class="pill warn">${st.expected_version && st.expected_version !== st.installed_version ? `Update v${esc(st.expected_version)} ready` : "Newer version ready"}</span>`;
      btn.textContent = "Update on Handheld";
    } else {
      txt.innerHTML = `App on the handheld: <span class="pill">Not installed</span>`;
      btn.textContent = "Install on Handheld";
    }
    btn.hidden = false;
    return st;
  } catch (_err) {
    txt.textContent = "App on the handheld: Status unavailable";
    btn.textContent = "Install on Handheld";
    btn.hidden = false;
  }
  return null;
}

/* --- Get Updates --- */
const updateDlg = document.getElementById("updateDialog");
let updateInfo = null;
let updateJobId = "";
let updateBack = ""; // the earlier version that was chosen, while going back

/* Release notes are short lists. Anything else in them is shown as plain text. */
function newsHtml(news) {
  let out = "";
  let items = [];
  const endList = () => {
    if (items.length) out += `<ul class="clean" style="margin:0;">${items.join("")}</ul>`;
    items = [];
  };
  for (const raw of String(news || "").split(/\r?\n/)) {
    const line = raw.trim().replace(/\*\*|`/g, "");
    const item = line.match(/^[-*]\s+(.*)/);
    if (item) items.push(`<li>${esc(item[1])}</li>`);
    else if (line) {
      endList();
      const title = line.match(/^#+\s+(.*)/);
      out += title ? `<strong>${esc(title[1])}</strong>` : `<div>${esc(line)}</div>`;
    }
  }
  endList();
  return out;
}

function showUpdateInfo(info) {
  updateInfo = info;
  const checked = info.checked_at ? ` Checked ${fmtAgo(info.checked_at)}.` : "";
  const left = !info.available && info.left_version && info.left_version === info.newest;
  document.getElementById("updatesCardText").textContent = left
    ? `You have version ${info.version}. You went back from version ${info.newest}, so the app does not offer it by itself.${checked}`
    : info.available
    ? `You have version ${info.version}. Version ${info.newest} is ready.`
    : `You have version ${info.version}${info.newest ? ", the newest one" : ""}.${checked}`;
  document.getElementById("checkUpdatesBtn").textContent = left ? `Update to ${info.newest} Again` : info.available ? "See What Is New" : "Check for a New Version";
  document.getElementById("updateCheckSwitch").checked = Boolean(info.check_enabled);
  document.getElementById("topUpdateBtn").hidden = !info.available;
}

async function loadUpdateInfo() {
  let info = await api("/api/updates");
  // "finishing": this is the first start after an update, and its result is written a moment after the page loads.
  for (let i = 0; (info.checking || info.finishing) && i < 10; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, info.finishing ? 700 : 2000));
    info = await api("/api/updates");
  }
  showUpdateInfo(info);
  return info;
}

function openUpdateDialog(info) {
  const size = info.size ? ` The download is ${Math.max(1, Math.round(info.size / 1e6))} MB.` : "";
  document.getElementById("updateTitle").textContent = `Version ${info.newest} is ready`;
  document.getElementById("updateIntro").textContent = info.can_update
    ? `You have version ${info.version}.${size} Ally Companion closes for a moment and opens again by itself.`
    : `This copy cannot update itself. ${info.problem} You can download the new version instead and install it over this one.`;
  document.getElementById("updateNews").innerHTML = newsHtml(info.news);
  document.getElementById("updateNews").hidden = !info.news;
  document.getElementById("updateKeeps").hidden = !info.can_update;
  document.getElementById("updateOrigin").hidden = !info.can_update || info.checks_origin !== false;
  document.getElementById("updateProgress").hidden = true;
  setUpdateButtons("ask");
  updateBack = "";
  const go = document.getElementById("updateGoBtn");
  go.dataset.does = info.can_update ? "install" : "page";
  go.textContent = info.can_update ? "Update Now" : "Open the Download Page";
  if (!updateDlg.open) updateDlg.showModal();
}

/* "ask" before the yes, "working" while it can still be stopped, "closing" once files are being replaced. */
function setUpdateButtons(step) {
  document.getElementById("updateLaterBtn").hidden = step !== "ask";
  document.getElementById("updateGoBtn").hidden = step !== "ask";
  document.getElementById("updateStopBtn").hidden = step !== "working";
  document.getElementById("updateStopBtn").disabled = false;
}
updateDlg.addEventListener("cancel", (e) => { if (updateJobId) e.preventDefault(); });
document.getElementById("updateLaterBtn").addEventListener("click", () => updateDlg.close());
document.getElementById("topUpdateBtn").addEventListener("click", () => openUpdateDialog(updateInfo));
document.getElementById("updateStopBtn").addEventListener("click", async (e) => {
  e.currentTarget.disabled = true;
  try {
    await api("/api/jobs/cancel", { method: "POST", body: { job_id: updateJobId } });
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("checkUpdatesBtn").addEventListener("click", async (e) => {
  if (updateInfo && (updateInfo.available || (updateInfo.left_version && updateInfo.left_version === updateInfo.newest))) {
    openUpdateDialog(updateInfo);
    return;
  }
  const btn = e.currentTarget;
  btn.disabled = true;
  document.getElementById("updatesCardText").textContent = "Asking GitHub for the newest version...";
  try {
    const info = await api("/api/updates/check", { method: "POST", body: {} });
    showUpdateInfo(info);
    if (info.available) openUpdateDialog(info);
    else showBanner(info.newest ? `You have the newest version, ${info.version}.` : "No version has been published yet.");
  } catch (err) {
    if (updateInfo) showUpdateInfo(updateInfo);
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("updateCheckSwitch").addEventListener("change", async (e) => {
  const box = e.currentTarget;
  try {
    await api("/api/updates/switch", { method: "POST", body: { on: box.checked } });
  } catch (err) {
    box.checked = !box.checked;
    showBanner(err.message, true);
  }
});

document.getElementById("updateGoBtn").addEventListener("click", async (e) => {
  if (e.currentTarget.dataset.does === "page") {
    window.open(safeHttpsUrl(updateInfo.download_page), "_blank", "noopener");
    return;
  }
  const text = document.getElementById("updateProgressText");
  const bar = document.getElementById("updateProgressBar");
  text.textContent = "Starting...";
  bar.style.width = "0%";
  document.getElementById("updateProgress").hidden = false;
  setUpdateButtons("working");
  let closing = false;
  const show = (job) => {
    const pct = Math.max(0, Math.min(100, Number(job.progress_pct || 0)));
    const amount = job.stage === "downloading" && job.bytes_total && pct < 100 ? ` ${pct.toFixed(0)}%` : "";
    text.textContent = (job.message || "Working...") + amount;
    bar.style.width = `${pct}%`;
    if (job.stage === "replacing") {
      closing = true;
      setUpdateButtons("closing");
    }
  };
  try {
    const started = await api(updateBack ? "/api/updates/go-back" : "/api/updates/install", { method: "POST", body: { version: updateBack || updateInfo.newest } });
    updateJobId = started.job.job_id;
    const job = await followJob(updateJobId, show);
    if (job.status === "completed" && job.result && job.result.closing) {
      closing = true;
      setUpdateButtons("closing");
      text.textContent = "Installing. Ally Companion closes now and opens again by itself.";
      return; // the window closes
    }
    updateDlg.close();
    showBanner(job.status === "cancelled" ? "It was stopped. Nothing was changed." : job.message || "Done.");
  } catch (err) {
    if (closing) return; // the app has closed, as it should
    document.getElementById("updateProgress").hidden = true;
    setUpdateButtons("ask");
    showBanner(err.message, true);
  }
  updateJobId = "";
});

/* Going back uses the same dialog for the progress as an update. */
const earlierDlg = document.getElementById("earlierDialog");
document.getElementById("earlierBtn").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    const res = await api("/api/updates/earlier", { method: "POST", body: {} });
    const none = `There is no earlier version to go back to. Versions before ${res.oldest} would remove settings that newer ones stored.`;
    document.getElementById("earlierIntro").textContent = !res.can_update ? `This copy cannot change its own version. ${res.problem}` : res.versions.length ? `You have version ${res.version}. Choose the version to go back to.` : none;
    const rows = res.can_update ? res.versions : [];
    document.getElementById("earlierList").innerHTML = rows.map((v) => `<div style="border:1px solid var(--border);border-radius:10px;padding:10px 12px;"><label class="check-label"><input type="radio" name="earlierVersion" value="${esc(v.version)}"> <span><strong>Version ${esc(v.version)}</strong>${v.date ? ` <span class="muted">${esc(fmtDay(new Date(`${v.date}T12:00:00`).getTime() / 1000))}</span>` : ""}</span></label>${v.news ? `<details><summary>What was new in it</summary>${newsHtml(v.news)}</details>` : ""}</div>`).join("");
    document.getElementById("earlierKeeps").hidden = !rows.length;
    document.getElementById("earlierGoBtn").hidden = !rows.length;
    document.getElementById("earlierGoBtn").disabled = true;
    document.getElementById("earlierGoBtn").textContent = "Go Back";
    document.getElementById("earlierCancelBtn").textContent = rows.length ? "Cancel" : "Close";
    earlierDlg.showModal();
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});
document.getElementById("earlierList").addEventListener("change", (e) => {
  if (e.target.name !== "earlierVersion") return;
  document.getElementById("earlierGoBtn").disabled = false;
  document.getElementById("earlierGoBtn").textContent = `Go Back to ${e.target.value}`;
});
document.getElementById("earlierCancelBtn").addEventListener("click", () => earlierDlg.close());
document.getElementById("earlierGoBtn").addEventListener("click", () => {
  const chosen = earlierDlg.querySelector("input[name=earlierVersion]:checked");
  if (!chosen) return;
  earlierDlg.close();
  document.getElementById("updateTitle").textContent = `Going back to version ${chosen.value}`;
  document.getElementById("updateIntro").textContent = "Ally Companion closes for a moment and opens again by itself.";
  for (const id of ["updateNews", "updateKeeps", "updateOrigin"]) document.getElementById(id).hidden = true;
  updateBack = chosen.value;
  const go = document.getElementById("updateGoBtn");
  go.dataset.does = "install";
  go.textContent = "Try Again";
  updateDlg.showModal();
  go.click();
});

/* The first window after an update says how it went, and offers to bring the handheld along. */
async function showLastUpdate(info) {
  const last = info.last_result;
  if (!last) return;
  showBanner(last.message, !last.ok);
  api("/api/updates/seen", { method: "POST", body: {} }).catch(() => {});
  if (!last.ok) return;
  const st = await refreshHandheldAppStatus();
  if (!st || !st.installed || !st.update_available) return;
  openConfirm("Update the handheld too?", "Update Handheld",
    `This computer now has version ${info.version}. The app on your handheld is version ${st.installed_version || "unknown"}. Close it there first. Its settings, saves and games stay.`,
    async () => {
      confirmDlg.close();
      document.getElementById("overviewDeployLocalAppBtn").click();
    },
  );
}

const waiting = (text, lines = 4) =>
  `<div class="waiting" role="status"><span class="muted">${text}</span>${'<i aria-hidden="true"></i>'.repeat(lines)}</div>`;

/* The icon of a button turns while its work runs, also when two of them run at once. */
const turning = new Map();
const outcomes = new Map();
async function turn(id, work) {
  const btn = document.getElementById(id);
  turning.set(id, (turning.get(id) || 0) + 1);
  clearTimeout(outcomes.get(id));
  btn.classList.remove("done", "problem");
  btn.setAttribute("aria-busy", "true");
  const started = Date.now();
  try {
    return await work();
  } finally {
    // Shorter than this looks like a flicker. Nothing waits for it.
    setTimeout(() => {
      turning.set(id, turning.get(id) - 1);
      if (!turning.get(id)) btn.removeAttribute("aria-busy");
    }, Math.max(0, 500 - (Date.now() - started)));
  }
}

function showOutcome(id, ok) {
  const btn = document.getElementById(id);
  clearTimeout(outcomes.get(id));
  outcomes.set(id, setTimeout(() => {
    if (turning.get(id)) return; // the later reading will say how it went
    btn.classList.add(ok ? "done" : "problem");
    outcomes.set(id, setTimeout(() => btn.classList.remove("done", "problem"), 1800));
  }, 520));
}

async function refreshAll(force = false) {
  const ok = await turn("refreshBtn", () => readEverything(force));
  if (force) showOutcome("refreshBtn", ok);
}

async function readEverything(force) {
  const refreshBtn = document.getElementById("refreshBtn");
  refreshBtn.disabled = true;
  try {
    const data = await api(force ? "/api/overview?force=1" : "/api/overview");
    renderState(data);
    const unfinished = (data.jobs || []).find((j) => ["queued", "running"].includes(j.status) && LONG_JOBS.includes(j.job_type));
    if (unfinished && !jobPollTimer && !(sendJobId && unfinished.job_type === "transfer.send")) trackBackgroundJob(unfinished);
    if (refreshProblemShown) showBanner("");
    refreshProblemShown = false;
    const headsUp = document.getElementById("headsUpBanner");
    // Before setup, the banner above it already says what to do.
    headsUp.hidden = !data.warnings?.length || (nothingReadYet(data) && !hasHandheld(data));
    headsUp.textContent = data.warnings?.length ? "Heads up: " + data.warnings.join(" ") : "";
    if (isConnected && getCapState("saves") === "ready" && !saveJobId) readForNextSteps();
    await refreshHandheldAppStatus();
    if (selectedModGameId && getCapState("mods") === "ready") {
      loadInstalledModsForSelected();
    }
    return isConnected;
  } catch (err) {
    showBanner(err.message, true);
    refreshProblemShown = true;
    if (stateCache && stateCache.is_connecting) document.getElementById("modeBadge").textContent = "Not connected";
    return false;
  } finally {
    refreshBtn.disabled = false;
  }
}

/* --- Wave C: Travel & Flight Readiness Check Dialog --- */
const travelDlg = document.getElementById("travelDialog");
travelDlg.addEventListener("close", () => { travelDlg.returnValue = ""; });

function renderTravelActionBtn(fixCode) {
  if (!fixCode) return "";
  if (fixCode === "apply_preset:hibernate_on_power_button") {
    return `<button class="btn compact" type="button" data-travel-fix="hibernate_preset">Fix the Power Button</button>`;
  }
  if (fixCode === "disable_battery_wake_timers") {
    return `<button class="btn compact" type="button" data-travel-fix="wake_guard">Stop It Waking in a Bag</button>`;
  }
  if (fixCode === "run_save_backup") {
    return `<button class="btn compact" type="button" data-travel-fix="backup_saves">Back Up Saves</button>`;
  }
  if (fixCode === "open_storage_manager") {
    return `<button class="btn compact" type="button" data-travel-fix="open_storage">Open Storage &amp; Captures</button>`;
  }
  return "";
}

async function loadTravelReadiness() {
  const box = document.getElementById("travelChecksContainer");
  const scoreBadge = document.getElementById("travelScoreBadge");
  const checkedAt = document.getElementById("travelCheckedAtLabel");
  box.innerHTML = `<div class="muted"><span class="spinner" aria-hidden="true"></span> Checking...</div>`;
  try {
    const res = await api("/api/travel");
    const statusCls = res.overall_status === "ready" ? "ok" : (res.overall_status === "action_needed" ? "danger" : "warn");
    const statusText = res.overall_status === "ready" ? "Ready for Travel" : (res.overall_status === "action_needed" ? "Fix Before You Go" : "Worth a Look");
    scoreBadge.className = `pill ${statusCls}`;
    scoreBadge.textContent = `${res.score_passed}/${res.score_total} · ${statusText}`;
    checkedAt.textContent = res.checked_at ? `Checked ${fmtLocalTime(res.checked_at)}` : "";

    box.innerHTML = (res.checks || []).map((c) => {
      const cCls = c.status === "ready" ? "ok" : (c.status === "action_needed" ? "danger" : "warn");
      const cLbl = c.status === "ready" ? "✓ Ready" : (c.status === "action_needed" ? "Fix This" : "Worth a Look");
      const fixBtn = renderTravelActionBtn(c.quick_fix_action);
      return `<div class="travel-check-row">
        <div class="row-between">
          <strong>${esc(c.title)}</strong>
          <div class="row">${fixBtn}<span class="pill ${cCls}">${cLbl}</span></div>
        </div>
        <div class="muted">${esc(c.detail)}</div>
      </div>`;
    }).join("");
  } catch (err) {
    scoreBadge.className = "pill warn";
    scoreBadge.textContent = "Unavailable";
    box.innerHTML = `<div class="muted">${esc(err.message)}</div>`;
  }
}

document.getElementById("openTravelCheckBtn").addEventListener("click", () => {
  travelDlg.showModal();
  loadTravelReadiness();
});
document.getElementById("refreshTravelBtn").addEventListener("click", () => turn("refreshTravelBtn", loadTravelReadiness));

async function triggerHibernateHandheldForBag() {
  try {
    const prev = await api("/api/power/action", {
      method: "POST",
      body: { action: "hibernate", dry_run: true },
    });
    if (prev.can_proceed === false) {
      showBanner(prev.summary || "Wait for the active background operation to complete before hibernating.", true);
      return;
    }
    if (travelDlg.open) travelDlg.close();
    openConfirm(
      "Turn the handheld off for travel?", "Hibernate",
      `${prev.summary || "Saves what is open and turns the handheld fully off, so it can't wake up or get hot in a bag."}\n\nTo play again, press its power button.`,
      async () => {
        const out = await api("/api/power/action", {
          method: "POST",
          body: { action: "hibernate", dry_run: false, confirm_disconnect: true },
        });
        showBanner(out.summary || "Hibernate requested. Wait for confirmation before bagging the handheld.");
        trackBackgroundJob(out.job);
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  }
}

document.getElementById("travelApplyWakeGuardBtn").addEventListener("click", () => {
  travelDlg.close();
  previewPreset("bag_safe_wake_guard");
});
document.getElementById("travelBackupSavesBtn").addEventListener("click", () => {
  travelDlg.close();
  chooseSavesToBackUp();
});
document.getElementById("travelHibernateNowBtn").addEventListener("click", triggerHibernateHandheldForBag);

document.getElementById("travelChecksContainer").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-travel-fix]");
  if (!btn) return;
  const act = btn.dataset.travelFix;
  travelDlg.close();
  if (act === "hibernate_preset") previewPreset("hibernate_on_power_button");
  else if (act === "wake_guard") previewPreset("bag_safe_wake_guard");
  else if (act === "backup_saves") {
    chooseSavesToBackUp();
  } else if (act === "open_storage") {
    switchTab("storage");
  }
});

/* --- Wave C: Unstick Frozen Game Rescue Dialog --- */
const rescueDlg = document.getElementById("rescueDialog");
rescueDlg.addEventListener("close", () => { rescueDlg.returnValue = ""; });

function showRescueFeedback(msg, isError = false) {
  const b = document.getElementById("rescueFeedbackBanner");
  b.textContent = msg || "";
  b.className = "banner " + (isError ? "error" : "ok");
  b.hidden = !msg;
}

async function loadRescueProcesses() {
  const box = document.getElementById("rescueProcessesContainer");
  box.innerHTML = `<div class="muted"><span class="spinner" aria-hidden="true"></span> Looking for running games...</div>`;
  try {
    const res = await api("/api/rescue/processes");
    const procs = res.processes || [];
    if (!procs.length) {
      box.innerHTML = `<div class="card muted" style="background:var(--surface-2);">No active user-session games or launchers detected right now.</div>`;
      return;
    }
    box.innerHTML = procs.map((p) => {
      const hung = !p.responding;
      const statePill = hung
        ? `<span class="pill danger">Not Responding</span>`
        : `<span class="pill ok">Running</span>`;
      const title = p.window_title ? `${p.window_title} (${p.process_name})` : p.process_name;
      return `<div class="rescue-proc-row${hung ? " hung" : ""}">
        <div>
          <div class="row"><strong>${esc(title)}</strong>${statePill}</div>
          <div class="muted" style="font-size:0.84rem;" title="Process number ${esc(p.pid)}">Uses ${fmtGib(Number(p.memory_mb || 0) * 1024 ** 2)} of memory</div>
        </div>
        <div class="row">
          <button class="btn compact" type="button" data-rescue-pid="${esc(p.pid)}" data-rescue-name="${esc(p.process_name)}" data-rescue-force="0">Close Gracefully</button>
          <button class="btn danger compact" type="button" data-rescue-pid="${esc(p.pid)}" data-rescue-name="${esc(p.process_name)}" data-rescue-force="1">Force Close</button>
        </div>
      </div>`;
    }).join("");
  } catch (err) {
    box.innerHTML = `<div class="muted">${esc(err.message)}</div>`;
  }
}

document.getElementById("openRescueBtn").addEventListener("click", () => {
  showRescueFeedback("");
  rescueDlg.showModal();
  loadRescueProcesses();
});
document.getElementById("refreshRescueBtn").addEventListener("click", () => {
  showRescueFeedback("");
  turn("refreshRescueBtn", loadRescueProcesses);
});

function confirmForceClose(btn, pid, procName, reason = "") {
  openConfirm(
    `Force Close ${procName}?`, "Force Close",
    `${reason ? `${reason}\n\n` : ""}This ends it immediately. Unsaved progress will be lost.`,
    () => closeRescueProcess(btn, pid, procName, true)
  );
}

document.getElementById("rescueProcessesContainer").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-rescue-pid]");
  if (!btn) return;
  const pid = Number(btn.dataset.rescuePid);
  const procName = btn.dataset.rescueName;
  if (btn.dataset.rescueForce === "1") confirmForceClose(btn, pid, procName);
  else closeRescueProcess(btn, pid, procName, false);
});

async function closeRescueProcess(btn, pid, procName, force) {
  btn.disabled = true;
  try {
    const out = await api("/api/rescue/close", {
      method: "POST",
      body: { pid, process_name: procName, force },
    });
    const methodNote = out.already_exited ? "already exited" : (out.forced ? "force-closed" : "closed gracefully");
    showRescueFeedback(`Closed ${out.process_name || procName} (PID ${pid}, ${methodNote}).`);
    await loadRescueProcesses();
  } catch (err) {
    btn.disabled = false;
    if (err.data && err.data.still_running && !force) {
      showRescueFeedback(err.message, true);
      confirmForceClose(btn, pid, procName, err.message);
      return;
    }
    showRescueFeedback(err.message, true);
  }
}

/* --- Wave C: Media Hub (Screenshots & Gameplay Clips Gallery) --- */
function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("Failed decoding thumbnail image."));
    reader.readAsDataURL(blob);
  });
}

async function fetchMediaImage(mediaId, full = false) {
  const res = await askApp(`/api/media/thumbnail?id=${encodeURIComponent(mediaId)}${full ? "&size=full" : ""}`, {
    headers: { "X-Ally-Token": TOKEN },
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(data.error || `Something went wrong in the app (error ${res.status}). Try again.`);
  }
  return res.blob();
}

/* Gallery tiles keep a small copy, so a page of full-size screenshots does not stay in memory. */
async function shrinkToDataUrl(blob) {
  if (typeof createImageBitmap !== "function") return blobToDataUrl(blob);
  const bmp = await createImageBitmap(blob);
  const ratio = Math.min(1, 560 / bmp.width);
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(bmp.width * ratio));
  canvas.height = Math.max(1, Math.round(bmp.height * ratio));
  canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
  bmp.close();
  return canvas.toDataURL("image/jpeg", 0.84);
}

async function hydrateMediaThumbnail(imgEl, mediaId) {
  if (!imgEl || !mediaId) return;
  if (!thumbDataUrlCache.has(mediaId)) {
    try {
      const dataUrl = await shrinkToDataUrl(await fetchMediaImage(mediaId));
      if (!dataUrl.startsWith("data:image/")) throw new Error("Not an image.");
      if (mediaItemsCache.some((it) => it.media_id === mediaId)) thumbDataUrlCache.set(mediaId, dataUrl);
      imgEl.src = dataUrl;
    } catch (_) {
      const box = imgEl.parentElement;
      if (box) box.textContent = "No preview. Open to view.";
      return;
    }
  }
  imgEl.src = thumbDataUrlCache.get(mediaId) || imgEl.src;
  imgEl.hidden = false;
}

/* The handheld makes the previews small and sends a screenful at a time, what was scrolled to last first. */
const THUMB_BATCH = 12;
const thumbQueue = [];
let thumbsLoading = 0;
function pumpThumbQueue() {
  while (thumbsLoading < 2 && thumbQueue.length) {
    const batch = [];
    while (batch.length < THUMB_BATCH && thumbQueue.length) {
      const img = thumbQueue.pop();
      if (img.isConnected !== false) batch.push(img);
    }
    if (!batch.length) return;
    thumbsLoading += 1;
    loadThumbBatch(batch).finally(() => { thumbsLoading -= 1; pumpThumbQueue(); });
  }
}
async function loadThumbBatch(imgs) {
  const need = imgs.map((img) => img.dataset.thumbId).filter((id) => !thumbDataUrlCache.has(id));
  if (need.length) {
    try {
      const res = await api(`/api/media/previews?ids=${need.join(",")}`);
      Object.entries(res.previews || {}).forEach(([id, jpeg]) => {
        if (mediaItemsCache.some((it) => it.media_id === id)) thumbDataUrlCache.set(id, `data:image/jpeg;base64,${jpeg}`);
      });
    } catch (_) {
      imgs.forEach((img) => { if (img.parentElement) img.parentElement.textContent = "No preview. Open to view."; });
      return;
    }
  }
  // A picture the handheld could not make small is fetched whole.
  for (const img of imgs) if (img.isConnected !== false) await hydrateMediaThumbnail(img, img.dataset.thumbId);
}
const thumbObserver = typeof IntersectionObserver === "function"
  ? new IntersectionObserver((entries) => {
    entries.filter((en) => en.isIntersecting).reverse().forEach((en) => {
      thumbObserver.unobserve(en.target);
      const img = en.target.querySelector("img[data-thumb-id]");
      if (img) thumbQueue.push(img);
    });
    pumpThumbQueue();
  }, { rootMargin: "200px" })
  : null;

const MEDIA_PAGE = 60;
let mediaJobId = "";

/* Counts what is on the handheld, not what this page has loaded. */
function mediaCountText(source, items, totals) {
  const known = !totals ? null : source === "all" ? { count: totals.total_count, bytes: totals.total_bytes } : (totals.by_source || {})[source];
  const count = Math.max(items.length, known ? known.count : 0);
  if (!count) return "No captures";
  const bytes = known && known.count >= items.length ? known.bytes : items.reduce((sum, it) => sum + Number(it.size_bytes || 0), 0);
  return `${count} ${count === 1 ? "capture" : "captures"} (${fmtGib(bytes)})` + (count > items.length ? `, newest ${items.length} listed` : "");
}

function visibleMediaItems() {
  return mediaItemsCache.filter((it) => activeMediaSource === "all" || it.source === activeMediaSource);
}

function syncMediaSelection() {
  const n = selectedMediaIds.size;
  document.getElementById("clearMediaSelectionBtn").hidden = !n;
  const btn = document.getElementById("exportMediaBtn");
  btn.textContent = n ? `Download ${n} Selected` : "Download All";
  btn.disabled = Boolean(mediaJobId);
  document.getElementById("mediaProgress").hidden = !mediaJobId;
}

const DOWNLOAD_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11M7 11l5 5 5-5M5 20h14"/></svg>';

function renderMediaGallery() {
  const grid = document.getElementById("mediaGalleryGrid");
  const countLbl = document.getElementById("mediaCountLabel");
  const filtered = visibleMediaItems();
  syncMediaSelection();
  const moreBtn = document.getElementById("moreMediaBtn");
  moreBtn.hidden = filtered.length <= mediaShown;
  moreBtn.textContent = `Show ${Math.min(MEDIA_PAGE, filtered.length - mediaShown)} More`;
  if (!mediaItemsCache.length) {
    countLbl.textContent = "No captures loaded yet.";
    grid.innerHTML = "";
    return;
  }
  countLbl.textContent = mediaCountText(activeMediaSource, filtered, mediaTotals);

  if (!filtered.length) {
    grid.innerHTML = `<div class="muted">No captures from this source.</div>`;
    return;
  }

  grid.innerHTML = filtered.slice(0, mediaShown).map((it) => {
    const id = esc(it.media_id);
    const title = it.game_name || it.title || it.source_label || "Handheld Capture";
    const label = `${title}, ${fmtLocalTime(it.captured_at)}`;
    const isClip = it.kind === "clip";
    const thumbInner = isClip
      ? `<span>Video clip (${esc(it.extension || ".mp4")})</span>`
      : `<img data-thumb-id="${id}" alt="" hidden>`;
    return `<article class="media-tile">
      <button class="media-thumb-box${isClip ? " is-clip" : ""}" type="button" data-media-open="${id}" aria-label="Open ${esc(label)}">${thumbInner}</button>
      <label class="media-select"><input type="checkbox" data-media-select="${id}" aria-label="Select ${esc(label)}"${selectedMediaIds.has(it.media_id) ? " checked" : ""}></label>
      <div class="media-meta">
        <div><strong>${esc(title)}</strong><span class="muted">${esc(fmtLocalTime(it.captured_at))} · ${fmtGib(it.size_bytes)}</span></div>
        <button class="btn ghost icon-btn" type="button" data-media-download="${id}" aria-label="Download ${esc(label)}" title="Download">${DOWNLOAD_ICON}</button>
      </div>
    </article>`;
  }).join("");

  thumbQueue.length = 0;
  if (thumbObserver) thumbObserver.disconnect();
  grid.querySelectorAll("img[data-thumb-id]").forEach((imgEl) => {
    // The image has no size until it loads, so its frame is what gets watched.
    if (thumbObserver && !thumbDataUrlCache.has(imgEl.dataset.thumbId)) thumbObserver.observe(imgEl.parentElement);
    else hydrateMediaThumbnail(imgEl, imgEl.dataset.thumbId);
  });
}

/* Saves one capture on this computer and returns a sentence saying where. */
async function downloadCapture(mediaId) {
  const res = await api("/api/media/export", { method: "POST", body: { remote_paths: [mediaId] } });
  if (res.preview) return captureResultText(res);
  const done = [...(res.exported || []), ...(res.skipped || [])];
  const where = (done[0] && done[0].local_path) || res.dest_dir;
  return res.exported_count ? `Saved to ${where}` : `Already saved at ${where}`;
}

function captureResultText(out) {
  if (out.preview) return "Preview Mode: nothing was saved. With a handheld connected, this goes to your Pictures folder.";
  const saved = out.exported_count || 0;
  const had = out.skipped_count || 0;
  const text = saved ? `Saved ${saved} ${saved === 1 ? "capture" : "captures"} to ${out.dest_dir}.` : "";
  if (out.stopped) return `Stopped. ${text || "Nothing was saved."} Choose Download again to get the rest.`;
  if (!saved) return had ? `Nothing new. ${had === 1 ? "It is" : `All ${had} are`} already in ${out.dest_dir}.` : "There is nothing to download.";
  return text + (had ? ` ${had} ${had === 1 ? "was" : "were"} already there.` : "");
}

/* Saves many captures in the background, with progress. */
async function downloadManyCaptures(body) {
  const text = document.getElementById("mediaProgressText");
  const bar = document.getElementById("mediaProgressBar");
  const stop = document.getElementById("mediaStopBtn");
  text.textContent = "Looking for new captures...";
  bar.removeAttribute("value"); // moves without a number until there is one
  stop.disabled = true;
  mediaJobId = "starting";
  syncMediaSelection();
  try {
    mediaJobId = (await api("/api/media/export", { method: "POST", body: { ...body, background: true } })).job.job_id;
    stop.disabled = false;
    const job = await followJob(mediaJobId, (j) => {
      if (stop.disabled) return; // already stopping
      if (j.progress_pct) bar.value = j.progress_pct;
      const size = j.bytes_total ? ` (${fmtGib(j.bytes_done)} of ${fmtGib(j.bytes_total)})` : "";
      text.textContent = (j.message || "Working") + (size || "...");
    });
    return job.result || { stopped: true };
  } finally {
    mediaJobId = "";
    syncMediaSelection();
  }
}

document.getElementById("mediaStopBtn").addEventListener("click", (e) => {
  e.currentTarget.disabled = true;
  document.getElementById("mediaProgressText").textContent = "Stopping...";
  api("/api/jobs/cancel", { method: "POST", body: { job_id: mediaJobId } }).catch((err) => showBanner(err.message, true));
});

document.getElementById("mediaGalleryGrid").addEventListener("change", (e) => {
  const box = e.target.closest("input[data-media-select]");
  if (!box) return;
  if (box.checked) selectedMediaIds.add(box.dataset.mediaSelect);
  else selectedMediaIds.delete(box.dataset.mediaSelect);
  syncMediaSelection();
});

document.getElementById("mediaGalleryGrid").addEventListener("click", async (e) => {
  const open = e.target.closest("button[data-media-open]");
  if (open) { openMediaViewer(open.dataset.mediaOpen); return; }
  const dl = e.target.closest("button[data-media-download]");
  if (!dl) return;
  dl.disabled = true;
  dl.innerHTML = '<span class="spinner"></span>';
  try {
    showBanner(await downloadCapture(dl.dataset.mediaDownload));
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    dl.disabled = false;
    dl.innerHTML = DOWNLOAD_ICON;
  }
});

document.getElementById("clearMediaSelectionBtn").addEventListener("click", () => {
  selectedMediaIds.clear();
  renderMediaGallery();
});

/* --- Capture viewer: zoom, pan, step through, download --- */
const mediaViewer = document.getElementById("mediaViewer");
const mvStage = document.getElementById("mvStage");
const mvImg = document.getElementById("mvImg");
const mv = { items: [], index: 0, w: 0, h: 0, scale: 1, fit: 1, x: 0, y: 0, request: 0, pointers: new Map() };

function mvApply() {
  const sw = mvStage.clientWidth;
  const sh = mvStage.clientHeight;
  const w = mv.w * mv.scale;
  const h = mv.h * mv.scale;
  // Centered while it fits, otherwise the edges cannot be dragged past the window.
  mv.x = w <= sw ? (sw - w) / 2 : Math.min(0, Math.max(sw - w, mv.x));
  mv.y = h <= sh ? (sh - h) / 2 : Math.min(0, Math.max(sh - h, mv.y));
  mvImg.style.transform = `translate(${mv.x}px, ${mv.y}px) scale(${mv.scale})`;
  mvImg.style.imageRendering = mv.scale * (window.devicePixelRatio || 1) >= 4 ? "pixelated" : "auto";
  mvStage.classList.toggle("can-pan", w > sw + 1 || h > sh + 1);
  document.getElementById("mvZoomLabel").textContent = mv.w ? `${Math.round(mv.scale * (window.devicePixelRatio || 1) * 100)}%` : "-";
}

function mvMeasure() {
  if (!mv.w) return;
  const wasFit = mv.scale <= mv.fit * 1.001;
  mv.fit = Math.min(mvStage.clientWidth / mv.w, mvStage.clientHeight / mv.h);
  if (wasFit || mv.scale < mv.fit) mv.scale = mv.fit;
  mvApply();
}

function mvZoomTo(scale, px = mvStage.clientWidth / 2, py = mvStage.clientHeight / 2) {
  if (!mv.w) return;
  const next = Math.min(Math.max(8, mv.fit * 8), Math.max(mv.fit, scale));
  mv.x = px - ((px - mv.x) * next) / mv.scale;
  mv.y = py - ((py - mv.y) * next) / mv.scale;
  mv.scale = next;
  mvApply();
}

function mvPoint(e) {
  const r = mvStage.getBoundingClientRect();
  return { x: e.clientX - r.left, y: e.clientY - r.top };
}

function mvSay(text) {
  const note = document.getElementById("mvNote");
  note.textContent = text;
  note.hidden = !text;
}

async function mvShow(index) {
  const it = mv.items[index];
  if (!it) return;
  mv.index = index;
  mv.w = mv.h = 0;
  mv.pointers.clear();
  mvImg.hidden = true;
  const request = ++mv.request;
  const title = it.game_name || it.title || it.source_label || "Handheld Capture";
  document.getElementById("mvTitle").textContent = title;
  document.getElementById("mvMeta").textContent = `${index + 1} of ${mv.items.length} · ${fmtLocalTime(it.captured_at)} · ${fmtGib(it.size_bytes)}`;
  document.getElementById("mvPrevBtn").disabled = index === 0;
  document.getElementById("mvNextBtn").disabled = index === mv.items.length - 1;
  document.getElementById("mvPrevBtn").hidden = document.getElementById("mvNextBtn").hidden = mv.items.length < 2;
  const isClip = it.kind === "clip";
  ["mvZoomOutBtn", "mvZoomLabel", "mvZoomInBtn", "mvFitBtn"].forEach((id) => { document.getElementById(id).disabled = isClip; });
  mvApply();
  if (isClip) {
    mvSay("Clips cannot be played here. Download this one to watch it.");
    return;
  }
  mvImg.alt = `${title} screenshot`;
  const meta = document.getElementById("mvMeta");
  const caption = meta.textContent;
  const put = async (dataUrl) => {
    const probe = new Image();
    probe.src = dataUrl;
    await probe.decode();
    if (request !== mv.request) return;
    // Same size on screen, so any zooming done on the preview carries over to the sharp image.
    mv.scale = mv.w ? (mv.scale * mv.w) / probe.naturalWidth : 0;
    mv.w = probe.naturalWidth;
    mv.h = probe.naturalHeight;
    mv.fit = Math.min(mvStage.clientWidth / mv.w, mvStage.clientHeight / mv.h);
    mvImg.src = dataUrl;
    mvImg.hidden = false;
    mvSay("");
    mvMeasure();
  };
  try {
    if (thumbDataUrlCache.has(it.media_id)) await put(thumbDataUrlCache.get(it.media_id));
    else mvSay("Loading full-size screenshot...");
    if (request !== mv.request) return;
    meta.textContent = `${caption} · Loading full size...`;
    await put(await blobToDataUrl(await fetchMediaImage(it.media_id, true)));
    if (request === mv.request && meta.textContent.endsWith("Loading full size...")) meta.textContent = caption;
  } catch (err) {
    if (request === mv.request && mv.w) { meta.textContent = `Showing a small preview. ${err.message}`; return; }
    if (request === mv.request) mvSay(`Could not open this screenshot. ${err.message}`);
  }
}

function openMediaViewer(mediaId) {
  mv.items = visibleMediaItems();
  mediaViewer.showModal();
  mvShow(Math.max(0, mv.items.findIndex((it) => it.media_id === mediaId)));
}

async function mvDownload() {
  const it = mv.items[mv.index];
  const btn = document.getElementById("mvDownloadBtn");
  if (!it || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "Downloading...";
  let msg;
  try {
    msg = await downloadCapture(it.media_id);
  } catch (err) {
    msg = `Download failed. ${err.message}`;
  }
  if (mv.items[mv.index] === it) document.getElementById("mvMeta").textContent = msg;
  else showBanner(msg);
  btn.disabled = false;
  btn.textContent = "Download";
}

function mvToggleFullScreen() {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.getElementById("mvFrame").requestFullscreen().catch(() => {});
}

document.getElementById("mvZoomInBtn").addEventListener("click", () => mvZoomTo(mv.scale * 1.4));
document.getElementById("mvZoomOutBtn").addEventListener("click", () => mvZoomTo(mv.scale / 1.4));
document.getElementById("mvZoomLabel").addEventListener("click", () => mvZoomTo(1 / (window.devicePixelRatio || 1)));
document.getElementById("mvFitBtn").addEventListener("click", () => mvZoomTo(mv.fit));
document.getElementById("mvPrevBtn").addEventListener("click", () => mvShow(mv.index - 1));
document.getElementById("mvNextBtn").addEventListener("click", () => mvShow(mv.index + 1));
document.getElementById("mvDownloadBtn").addEventListener("click", mvDownload);
document.getElementById("mvCloseBtn").addEventListener("click", () => mediaViewer.close());
document.getElementById("mvFullBtn").hidden = !document.fullscreenEnabled;
document.getElementById("mvFullBtn").addEventListener("click", mvToggleFullScreen);
document.addEventListener("fullscreenchange", () => {
  document.getElementById("mvFullBtn").setAttribute("aria-pressed", document.fullscreenElement ? "true" : "false");
});
mediaViewer.addEventListener("close", () => {
  mv.request += 1;
  if (document.fullscreenElement) document.exitFullscreen();
  mvImg.removeAttribute("src");
  mvImg.hidden = true;
});

mvStage.addEventListener("wheel", (e) => {
  e.preventDefault();
  const lines = e.deltaMode === 1 ? 16 : 1;
  const pt = mvPoint(e);
  // Trackpad pinches arrive as small ctrl+wheel steps, so they need a stronger response.
  mvZoomTo(mv.scale * Math.exp(-e.deltaY * lines * (e.ctrlKey ? 0.012 : 0.0018)), pt.x, pt.y);
}, { passive: false });

mvStage.addEventListener("dblclick", (e) => {
  if (e.target.closest("button")) return;
  const pt = mvPoint(e);
  if (mv.scale > mv.fit * 1.01) mvZoomTo(mv.fit);
  else mvZoomTo(Math.max(1 / (window.devicePixelRatio || 1), mv.fit * 2.5), pt.x, pt.y);
});

mvStage.addEventListener("pointerdown", (e) => {
  if (e.button !== 0 || e.target.closest("button")) return;
  mvStage.setPointerCapture(e.pointerId);
  mv.pointers.set(e.pointerId, mvPoint(e));
  mvStage.classList.add("is-panning");
});
mvStage.addEventListener("pointermove", (e) => {
  const prev = mv.pointers.get(e.pointerId);
  if (!prev) return;
  const now = mvPoint(e);
  const other = [...mv.pointers.entries()].find(([id]) => id !== e.pointerId);
  mv.pointers.set(e.pointerId, now);
  if (other) {
    const o = other[1];
    const before = Math.hypot(prev.x - o.x, prev.y - o.y);
    if (before > 0) mvZoomTo((mv.scale * Math.hypot(now.x - o.x, now.y - o.y)) / before, (now.x + o.x) / 2, (now.y + o.y) / 2);
    return;
  }
  mv.x += now.x - prev.x;
  mv.y += now.y - prev.y;
  mvApply();
});
["pointerup", "pointercancel"].forEach((name) => mvStage.addEventListener(name, (e) => {
  mv.pointers.delete(e.pointerId);
  if (!mv.pointers.size) mvStage.classList.remove("is-panning");
}));

mediaViewer.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const zoomed = mv.w && mv.scale > mv.fit * 1.01;
  const pan = (dx, dy) => { mv.x += dx; mv.y += dy; mvApply(); };
  const keys = {
    ArrowLeft: () => (zoomed ? pan(80, 0) : mvShow(mv.index - 1)),
    ArrowRight: () => (zoomed ? pan(-80, 0) : mvShow(mv.index + 1)),
    ArrowUp: () => pan(0, 80),
    ArrowDown: () => pan(0, -80),
    "+": () => mvZoomTo(mv.scale * 1.4),
    "=": () => mvZoomTo(mv.scale * 1.4),
    "-": () => mvZoomTo(mv.scale / 1.4),
    0: () => mvZoomTo(mv.fit),
    1: () => mvZoomTo(1 / (window.devicePixelRatio || 1)),
    f: mvToggleFullScreen,
    d: mvDownload,
  };
  const act = keys[e.key.length === 1 ? e.key.toLowerCase() : e.key];
  if (!act) return;
  e.preventDefault();
  act();
});
if (typeof ResizeObserver === "function") new ResizeObserver(mvMeasure).observe(mvStage);

async function loadMediaGallery() {
  const btn = document.getElementById("refreshMediaBtn");
  const countLbl = document.getElementById("mediaCountLabel");
  btn.disabled = true;
  countLbl.textContent = "Looking for captures on the handheld...";
  mediaAutoLoaded = true;
  try {
    const res = await api("/api/media?limit=1000&kind=all");
    mediaItemsCache = res.items || [];
    mediaTotals = res;
    for (const id of [...selectedMediaIds]) {
      if (!mediaItemsCache.some((it) => it.media_id === id)) selectedMediaIds.delete(id);
    }
    renderMediaGallery();
    if (!mediaItemsCache.length) {
      countLbl.textContent = "No screenshots or clips found on the handheld.";
    }
  } catch (err) {
    countLbl.textContent = err.message;
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

document.getElementById("refreshMediaBtn").addEventListener("click", () => turn("refreshMediaBtn", loadMediaGallery));

document.getElementById("moreMediaBtn").addEventListener("click", () => {
  const firstNew = mediaShown;
  mediaShown += MEDIA_PAGE;
  renderMediaGallery();
  document.querySelectorAll("#mediaGalleryGrid [data-media-open]")[firstNew]?.focus({ preventScroll: true });
});

document.getElementById("mediaSourcePills").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-media-source]");
  if (!btn) return;
  activeMediaSource = btn.dataset.mediaSource || "all";
  mediaShown = MEDIA_PAGE;
  document.querySelectorAll("#mediaSourcePills button[data-media-source]").forEach((b) => {
    b.setAttribute("aria-pressed", b === btn ? "true" : "false");
  });
  if (!mediaItemsCache.length) {
    loadMediaGallery();
  } else {
    renderMediaGallery();
  }
});

document.getElementById("exportMediaBtn").addEventListener("click", async () => {
  if (mediaJobId) return;
  const box = document.getElementById("mediaExportResultBox");
  box.hidden = true;
  const chosen = [...selectedMediaIds];
  try {
    const out = await downloadManyCaptures(chosen.length ? { remote_paths: chosen } : { source: activeMediaSource });
    const msg = captureResultText(out);
    if (!out.stopped) chosen.forEach((id) => selectedMediaIds.delete(id));
    if (mediaItemsCache.length) renderMediaGallery();
    else await loadMediaGallery();
    box.textContent = msg;
    box.hidden = false;
    showBanner(msg);
  } catch (err) {
    showBanner(err.message.replace(/[.\s]*$/, ".") + (nothingReadYet(stateCache) ? "" : " Captures already saved are kept. Choose Download again to get the rest."), true);
  }
});

/* --- Wave C: Battery Health & Bag-Safe Sleep Card + Startup Apps Diet Card --- */
async function loadBatteryHealth(silent = false) {
  const btn = document.getElementById("refreshBatteryBtn");
  const pill = document.getElementById("bagSafetyPill");
  const box = document.getElementById("batteryHealthBox");
  btn.disabled = true;
  try {
    const res = await api("/api/battery");
    const protectedBag = res.bag_safety_status === "protected";
    pill.textContent = protectedBag ? "Safe in a Bag" : "May Wake in a Bag";
    pill.className = "pill " + (protectedBag ? "ok" : "warn");

    const designWh = fmtWhFromMwh(res.design_capacity_mwh);
    const fullWh = fmtWhFromMwh(res.full_charge_capacity_mwh);
    const healthPct = res.health_pct != null ? Number(res.health_pct) : null;
    const barPct = healthPct != null ? Math.max(0, Math.min(100, Math.round(healthPct))) : 0;
    const barCls = (healthPct == null || healthPct >= 85) ? "ok" : "warn";

    const capLine = (fullWh && designWh)
      ? `${healthPct != null ? `Holds ${healthPct.toFixed(0)}% of what it did when new` : `${fullWh} of ${designWh}`}${res.cycle_count != null ? ` · ${esc(res.cycle_count)} charge cycles` : ""}`
      : "Windows didn't report battery health";

    const careHtml = res.calibration_note
      ? `<div class="banner" style="margin:4px 0 0; font-size:0.86rem;">${esc(res.calibration_note)}</div>`
      : "";

    const timers = res.wake_timers || [];
    const nextWake = timers.length ? (timers[0].expires_raw ? `at ${esc(timers[0].expires_raw)}` : "soon") : "";
    const timersHtml = timers.length
      ? `<div class="banner${protectedBag ? "" : " error"}" style="margin:4px 0 0; font-size:0.86rem; white-space:normal;">
          <strong>Windows plans to wake the handheld ${nextWake}.</strong>
          ${protectedBag ? "Your settings block this on battery, so it stays asleep in a bag. It can still happen while plugged in." : "This can happen in a bag. Choose Stop It Waking in a Bag below."}
          <details style="margin-top:6px;"><summary>What asked for it</summary>
            <ul class="clean">${timers.map((t) => `<li style="overflow-wrap:anywhere;">${esc(t.reason || t.owner || "A scheduled task")} (${esc(t.expires_raw || "soon")})</li>`).join("")}</ul>
          </details>
        </div>`
      : "";
    document.getElementById("applyBagSafeGuardBtn").hidden = protectedBag;

    const lastWakeSummary = (res.last_wake && res.last_wake.summary) || "Windows has no record of it waking by itself.";

    box.innerHTML =
      `<div class="kv-list">
        <div class="kv-row"><span>Charge now</span><strong>${res.estimated_charge_remaining != null ? esc(res.estimated_charge_remaining) + "%" : "N/A"} · ${esc(res.battery_status_label || "")}</strong></div>
        <div class="kv-row"><span>Battery health</span><strong>${esc(capLine)}</strong></div>
      </div>` +
      (healthPct != null ? `<div class="bar ${barCls}"><span style="width:${barPct}%"></span></div>` : "") +
      careHtml +
      `<div class="card" style="padding:12px; background:var(--surface-2);">
        <strong>Why did my handheld wake up?</strong>
        <div class="muted" style="margin-top:4px;">Last time: <strong>${esc(lastWakeSummary)}</strong></div>
        <div class="muted" style="margin-top:4px;">In a bag: ${esc(res.bag_safety_explanation || "")}</div>
      </div>` +
      timersHtml;
  } catch (err) {
    pill.textContent = "Unavailable";
    pill.className = "pill";
    if (!silent) showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

document.getElementById("refreshBatteryBtn").addEventListener("click", () => turn("refreshBatteryBtn", () => loadBatteryHealth(false)));
document.getElementById("applyBagSafeGuardBtn").addEventListener("click", () => previewPreset("bag_safe_wake_guard"));

async function loadStartupApps(silent = false) {
  const btn = document.getElementById("refreshStartupBtn");
  const restoreBtn = document.getElementById("restoreStartupBtn");
  const box = document.getElementById("startupAppsBox");
  btn.disabled = true;
  try {
    const res = await api("/api/startup");
    const apps = res.apps || [];
    restoreBtn.disabled = !res.has_backup;
    if (!apps.length) {
      box.innerHTML = `<div>No optional startup apps found.</div>`;
      return;
    }
    box.innerHTML = apps.map((app) => {
      const prot = Boolean(app.protected);
      const rec = Boolean(app.recommended_trim);
      const badges = [];
      if (prot) badges.push(`<span class="pill accent">Always on</span>`);
      else if (rec && app.enabled) badges.push(`<span class="pill warn">OK to turn off</span>`);
      return `<label class="switch-row${prot ? " is-disabled" : ""}">
        <div>
          <div class="row"><strong>${esc(app.display_name || app.name)}</strong>${badges.join("")}</div>
          <div class="muted" style="font-size:0.83rem;">${esc(app.note || app.description || "")}</div>
        </div>
        <input class="switch-input" type="checkbox" switch data-startup-name="${esc(app.name)}" ${app.enabled ? "checked" : ""} ${prot ? "disabled" : ""} aria-label="Launch ${esc(app.display_name || app.name)} at Windows sign-in">
      </label>`;
    }).join("");
  } catch (err) {
    if (!silent) showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

document.getElementById("refreshStartupBtn").addEventListener("click", () => turn("refreshStartupBtn", () => loadStartupApps(false)));

document.getElementById("startupAppsBox").addEventListener("change", async (e) => {
  const inp = e.target.closest("input[data-startup-name]");
  if (!inp) return;
  const name = inp.dataset.startupName;
  const enabled = Boolean(inp.checked);
  inp.disabled = true;
  try {
    await api("/api/startup/toggle", { method: "POST", body: { name, enabled } });
    showBanner(`${name} ${enabled ? "will" : "won't"} start with Windows.`);
    await loadStartupApps(true);
  } catch (err) {
    inp.checked = !enabled;
    showBanner(err.message, true);
    inp.disabled = false;
  }
});

document.getElementById("restoreStartupBtn").addEventListener("click", () => {
  openConfirm(
    "Restore Original Startup Apps?", "Restore",
    "Puts every startup app back the way it was before you changed anything here.",
    async () => {
      const out = await api("/api/startup/restore", { method: "POST", body: {} });
      showBanner(out.restored_count ? "Your startup apps are back the way they were." : "Nothing to put back. No startup apps were changed here.");
      await loadStartupApps(true);
    }
  );
});

/* --- Step-by-Step Setup Wizard --- */
const setupDlg = document.getElementById("setupDialog");
setupDlg.addEventListener("close", () => { setupDlg.returnValue = ""; });

let hostCanRunLocalHandheld = true;

function syncHostPlatformModeControls(canLocal, hostOs = "", macAppInstalled = false) {
  hostCanRunLocalHandheld = canLocal !== false;
  const localCard = document.getElementById("wizChoiceLocalCard");
  const localBadge = document.getElementById("wizChoiceLocalBadge");
  const localSub = document.getElementById("wizChoiceLocalSub");
  if (localCard) {
    localCard.classList.toggle("is-disabled", !hostCanRunLocalHandheld);
    localCard.setAttribute("aria-disabled", hostCanRunLocalHandheld ? "false" : "true");
  }
  if (localBadge) {
    localBadge.hidden = hostCanRunLocalHandheld;
  }
  if (localSub) {
    localSub.textContent = hostCanRunLocalHandheld
      ? "For example a ROG Ally, a Legion Go or an MSI Claw. You can connect it to your computer or use it on its own."
      : "Choose this in the app on the handheld. This is a Mac.";
  }
  ["cfgMode", "devModeSelect"].forEach((selId) => {
    const sel = document.getElementById(selId);
    if (!sel) return;
    const opt = sel.querySelector('option[value="local_handheld"]');
    if (opt) opt.disabled = !hostCanRunLocalHandheld;
    if (!hostCanRunLocalHandheld && sel.value === "local_handheld") {
      sel.value = "remote_ssh";
    }
  });
  if (!hostCanRunLocalHandheld && wizardChosenMode === "local_handheld") {
    wizardChosenMode = "remote_ssh";
    document.querySelectorAll("#wizModeChoices .choice-card").forEach((c) => {
      c.classList.toggle("selected", c.dataset.choiceMode === "remote_ssh");
    });
  }
  const macBox = document.getElementById("wizMacAppBox");
  const macStatus = document.getElementById("wizInstallMacAppStatus");
  if (macBox) {
    // Someone who opened the installed app has nothing left to install.
    macBox.hidden = hostOs !== "macOS" || Boolean(preflightCache && preflightCache.running_as_mac_app);
    if (hostOs === "macOS" && macStatus && macAppInstalled && !macStatus.dataset.installedNow) {
      macStatus.textContent = "Already installed. Open it with Command + Space, like any other app.";
      document.getElementById("wizInstallMacAppBtn").textContent = "Install Again";
    }
  }
}

function renderWizardStep() {
  for (let i = 1; i <= 4; i++) {
    document.getElementById("wizStep" + i).hidden = (i !== wizardStep);
  }
  document.querySelectorAll("[data-wiz-pill]").forEach((el) => {
    el.classList.toggle("active", Number(el.dataset.wizPill) === wizardStep);
  });
  document.getElementById("wizBackBtn").hidden = wizardStep === 1;
  const next = document.getElementById("wizNextBtn");
  next.textContent = wizardStep === 4 ? "Finish Setup"
    : wizardStep === 3 && !wizardConnected ? "Try Again"
      : wizardStep === 2 ? "Connect" : "Next Step";
  // Step 1 goes on with the card that is chosen, and step 2 with the handheld that is found. Only the USB way needs a button.
  next.hidden = wizardStep === 1 || (wizardStep === 2 && !(wizardChosenMode === "remote_ssh" && usbWayIsOpen()));
  document.getElementById("remoteFields").hidden = wizardChosenMode !== "remote_ssh";
  document.getElementById("handheldFields").hidden = wizardChosenMode !== "local_handheld";
  renderPreflightBox();
  document.getElementById("wizDeployLocalAppBtn").hidden = wizardChosenMode === "local_handheld";
  if (wizardStep === 2 && wizardChosenMode === "remote_ssh") lookForHandheld();
}

function renderPreflightBox() {
  document.getElementById("preflightSummaryBox").hidden = wizardChosenMode !== "remote_ssh" || preflightCache?.openssh?.ready !== false;
}
const usbWayIsOpen = () => document.getElementById("otherWays").open && document.getElementById("usbPairing").open;

/* --- On the computer: find the handheld --- */
let lookingForHandheld = 0;
let connectingHandheld = false;
const FINDING_HELP_AFTER = 25; // seconds without a handheld

async function lookForHandheld() {
  const mine = ++lookingForHandheld;
  const box = document.getElementById("foundHandhelds");
  const help = document.getElementById("notFoundHelp");
  const began = Date.now();
  let shown = "";
  const show = (html) => { if (html !== shown) { shown = html; box.innerHTML = html; } };
  help.hidden = true;
  show(`<div><span class="spinner" aria-hidden="true"></span> Looking for your handheld. It appears here by itself.</div>`);
  while (mine === lookingForHandheld && setupDlg.open && wizardStep === 2 && wizardChosenMode === "remote_ssh") {
    if (!connectingHandheld) {
      try {
        const { found } = await api("/api/connect/look");
        if (mine !== lookingForHandheld) return;
        show(found.length
          ? `<strong>Found:</strong>` + found.map((one) => `<div class="row-between"><span><strong>${esc(one.name)}</strong> <span class="muted">${esc(one.address)}</span></span>`
            + `<button class="btn primary" type="button" data-found-address="${esc(one.address)}" data-found-pin="${one.needs_pin ? "1" : ""}">Connect</button></div>`).join("")
          : `<div><span class="spinner" aria-hidden="true"></span> Looking for your handheld. It appears here by itself.</div>`);
        help.hidden = found.length > 0 || Date.now() - began < FINDING_HELP_AFTER * 1000;
      } catch (err) {
        show(`<div>Could not look for your handheld. ${esc(err.message)}</div>`);
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}

document.getElementById("foundHandhelds").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-found-address]");
  if (!btn) return;
  if (btn.dataset.foundPin) {
    // The older pairing file is open there. It wants the PIN it shows.
    document.getElementById("otherWays").open = true;
    document.getElementById("pinPairing").open = true;
    document.getElementById("pinPairHostInput").value = btn.dataset.foundAddress;
    document.getElementById("pinPairCodeInput").focus();
    return;
  }
  connectToHandheld(btn.dataset.foundAddress, "", btn);
});
document.getElementById("connectByAddressBtn").addEventListener("click", (e) => {
  const host = document.getElementById("pinPairHostInput").value.trim().replace(/^\w+:\/\//, "").replace(/\/+$/, "");
  const problem = addressProblem(host);
  if (problem) { showSetupError(problem); return; }
  connectToHandheld(host, document.getElementById("pinPairCodeInput").value.replace(/\s/g, ""), e.currentTarget);
});

function showSetupError(text) {
  const errEl = document.getElementById("setupError");
  errEl.textContent = text;
  errEl.hidden = !text;
}

async function connectToHandheld(host, pin, btn) {
  const backBtn = document.getElementById("wizBackBtn");
  showSetupError("");
  connectingHandheld = btn.disabled = backBtn.disabled = true;
  try {
    await pairWithHandheld(host, pin);
  } catch (err) {
    if (wizardStep === 3) {
      wizardStep = 2;
      renderWizardStep();
    }
    showSetupError(err.message);
  } finally {
    connectingHandheld = btn.disabled = backBtn.disabled = false;
  }
}

/* --- On the handheld: let a computer connect --- */
let watchingHandheld = 0;
let startingHandheld = false;
let handheldNetworks = [];

function showHandheldPart(part) {
  for (const id of ["handheldChoice", "handheldHome", "handheldWaiting"]) document.getElementById(id).hidden = id !== part;
  document.getElementById("wizBackBtn").hidden = wizardStep === 1 || part === "handheldWaiting"; // Cancel is there
}

function handheldStageHtml(now) {
  const spin = `<span class="spinner" aria-hidden="true"></span> `;
  const problem = now.problem ? `<div class="banner error">${esc(now.problem)}</div>` : "";
  const address = (now.addresses || [])[0];
  return {
    permission: `<strong>${spin}Windows asks for your permission now. Choose Yes.</strong>
      <span class="muted">Ally Companion needs it once, to let your computer in. The question names Windows PowerShell, the part of Windows that does the setup. If you don't see it, look for a blinking shield at the bottom of the screen and tap it.</span>`,
    opening: `<strong>${spin}Getting this handheld ready...</strong>`,
    waiting: `${problem}<strong>${spin}Waiting for your computer</strong>
      <ol class="muted steps-list">
        <li>Go to your computer and open Ally Companion. If it isn't installed there yet, get it from <strong style="overflow-wrap:anywhere;">__GUIDE_PAGE__</strong>.</li>
        <li>In the <strong>Setup Wizard</strong> there, choose <strong>This is my computer</strong>.</li>
        <li>After a moment it shows <strong>${esc(now.name || "this handheld")}</strong>. Choose <strong>Connect</strong> next to it.</li>
      </ol>
      <span class="muted">Leave this open, and keep the screen on.${address ? ` If your computer asks for an address, type ${esc(address)}.` : ""}</span>`,
    choose: `<strong>Tap the code that your computer shows</strong><span class="muted">A window with three codes is open in front of this one.</span>`,
    replace: `<strong>There is one more question</strong><span class="muted">Answer it in the window in front of this one.</span>`,
    setting_up: `<strong>${spin}Setting up the connection...</strong>
      <span class="muted">Windows may have to download its part for remote access first. That can take several minutes. Leave this window open, and keep the handheld plugged in and turned on.</span>`,
    connected: `<strong>Connected</strong><span>Go on at your computer. You can close this window.</span>`,
  }[now.stage] || `${problem || `<strong>Not connected yet</strong>`}<div><button class="btn primary" type="button" data-handheld-again>Try Again</button></div>`;
}

async function watchHandheld() {
  const mine = ++watchingHandheld;
  const box = document.getElementById("handheldStage");
  const stop = document.getElementById("handheldStopBtn");
  let shown = "";
  showHandheldPart("handheldWaiting");
  while (mine === watchingHandheld && setupDlg.open) {
    let now;
    try {
      now = await api("/api/connect/handheld");
    } catch (err) {
      now = { stage: "stopped", problem: err.message };
    }
    if (mine !== watchingHandheld) return;
    const html = handheldStageHtml(now);
    if (html !== shown) { shown = html; box.innerHTML = html; }
    stop.textContent = now.stage === "connected" ? "Finish" : "Cancel";
    stop.hidden = now.stage === "setting_up"; // Windows is at work, and stopping halfway would leave it half done
    if (now.stage === "connected" && setupUnfinished(stateCache)) {
      // The app is of use here too, so it does not ask the same questions again the next time.
      await api("/api/config", { method: "POST", body: { mode: "local_handheld" } }).catch(() => {});
    }
    if (now.stage === "connected" || now.stage === "stopped" || now.stage === "off") return;
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
}

async function startHandheldSide(home) {
  if (startingHandheld) return; // a second tap would make Windows ask twice
  showSetupError("");
  startingHandheld = true;
  try {
    await api("/api/connect/handheld/start", { method: "POST", body: { home } });
  } catch (err) {
    showHandheldPart("handheldChoice");
    showSetupError(err.message);
    return;
  } finally {
    startingHandheld = false;
  }
  if (stateCache && stateCache.mode === "demo") refreshAll(true).catch(() => {}); // the start has ended Preview Mode
  await watchHandheld();
}

async function askAboutHomeThenStart(btn) {
  showSetupError("");
  btn.disabled = true;
  try {
    handheldNetworks = (await api("/api/connect/networks")).networks;
  } catch (err) {
    showSetupError(err.message);
    return;
  } finally {
    btn.disabled = false;
  }
  if (!handheldNetworks.length) {
    showSetupError("This handheld isn't connected to a network. Connect it to your home Wi-Fi, then try again.");
    return;
  }
  const open = handheldNetworks.filter((n) => n.public);
  if (open.length < handheldNetworks.length) {
    startHandheldSide([]);
    return;
  }
  document.getElementById("handheldHomeName").textContent = open[0].name;
  showHandheldPart("handheldHome");
}

function stopHandheldSide() {
  watchingHandheld++;
  api("/api/connect/handheld/stop", { method: "POST", body: {} }).catch(() => {});
}

document.getElementById("connectToComputerBtn").addEventListener("click", (e) => askAboutHomeThenStart(e.currentTarget));
document.getElementById("handheldHomeYesBtn").addEventListener("click", () => {
  startHandheldSide(handheldNetworks.filter((n) => n.public).slice(0, 1).map((n) => n.index));
});
document.getElementById("handheldHomeNoBtn").addEventListener("click", () => {
  showHandheldPart("handheldChoice");
  showSetupError("Nothing was changed. Connect this handheld to your Wi-Fi at home, then try again.");
});
document.getElementById("handheldStage").addEventListener("click", (e) => {
  if (e.target.closest("[data-handheld-again]")) askAboutHomeThenStart(e.target);
});
document.getElementById("handheldStopBtn").addEventListener("click", (e) => {
  const finished = e.currentTarget.textContent === "Finish";
  stopHandheldSide();
  if (finished) { setupDlg.close(); refreshAll(true); } else showHandheldPart("handheldChoice");
});
setupDlg.addEventListener("close", () => {
  lookingForHandheld++;
  if (!document.getElementById("handheldWaiting").hidden) {
    stopHandheldSide();
    showHandheldPart("handheldChoice");
  }
});
document.getElementById("useOnItsOwnBtn").addEventListener("click", async () => {
  showSetupError("");
  wizardStep = 3;
  renderWizardStep();
  try {
    await saveWizardConfigAndTest();
  } catch (err) {
    showSetupError(err.message);
  }
});

async function loadPreflightIntoWizard() {
  try {
    const pf = await api("/api/setup/preflight");
    preflightCache = pf;
    syncHostPlatformModeControls(pf.can_run_local_handheld_mode, pf.host_os || "", Boolean(pf.macos_app_installed));
    // The likely answer is marked. Nothing is chosen for the person.
    document.querySelectorAll("#wizModeChoices .choice-card").forEach((c) => {
      c.classList.toggle("selected", c.dataset.choiceMode === (pf.looks_like_handheld ? "local_handheld" : "remote_ssh"));
    });
    const keyInfo = pf.pairing_key || {};
    document.getElementById("preflightSummaryBox").innerHTML =
      pf.openssh?.ready
        ? ""
        : `<strong>This computer is missing a Windows part called OpenSSH Client.</strong><div class="muted">Open Settings, search for "Optional features", choose View features, and add OpenSSH Client. Then close and reopen Ally Companion.</div>`;
    renderPreflightBox();
    if (keyInfo.fingerprint) {
      document.getElementById("keyFingerprintLabel").textContent = "Key Fingerprint: " + keyInfo.fingerprint;
    }
    if (!document.getElementById("cfgKey").value && keyInfo.key_path_hint) {
      document.getElementById("cfgKey").value = keyInfo.key_path_hint;
    }
    const peers = pf.network?.tailscale_peers || [];
    const peersBox = document.getElementById("discoveredPeersBox");
    if (peers.length) {
      peersBox.hidden = false;
      peersBox.innerHTML = `<strong style="font-size:0.88rem;">Or pick it from your Tailscale devices:</strong><div class="row">` +
        peers.map((p) => `<button class="btn compact" type="button" data-pick-peer-ip="${esc(p.ip)}">${esc(p.hostname)} (${esc(p.ip)})</button>`).join("") +
        `</div>`;
    } else {
      peersBox.hidden = true;
    }
  } catch (err) {
    document.getElementById("preflightSummaryBox").textContent = "Could not check this computer. " + err.message;
  }
}

const presetIsOn = (id, now) => Boolean({ hibernate_on_power_button: now.all_schemes_hibernate,
  bag_safe_wake_guard: now.bag_safe_wake_guard_enabled, disable_fast_startup: now.fast_startup_enabled === false }[id]);

function openWizard() {
  const errEl = document.getElementById("setupError");
  errEl.textContent = "";
  errEl.hidden = true;
  const cfg = (stateCache && stateCache.config) || {};
  if (typeof cfg.can_run_local_handheld_mode === "boolean") {
    syncHostPlatformModeControls(
      cfg.can_run_local_handheld_mode,
      (preflightCache && preflightCache.host_os) || "",
      Boolean(preflightCache && preflightCache.macos_app_installed)
    );
  }
  wizardChosenMode = stateCache?.mode === "demo"
    ? "remote_ssh"
    : ((cfg.mode === "local_handheld" && hostCanRunLocalHandheld) ? "local_handheld" : "remote_ssh");
  document.getElementById("cfgMode").value = wizardChosenMode === "local_handheld" ? "local_handheld" : "remote_ssh";
  document.getElementById("cfgHost").value = cfg.host || "";
  document.getElementById("cfgUser").value = cfg.ssh_user || "";
  document.getElementById("cfgKey").value = cfg.ssh_key || "";
  document.getElementById("pinPairHostInput").value = cfg.host || "";
  document.getElementById("otherWays").open = false;
  document.getElementById("pinPairing").open = false;
  document.getElementById("usbPairing").open = false;
  showHandheldPart("handheldChoice");
  // Someone who typed an address but never got connected goes on there.
  wizardStep = wizardChosenMode === "remote_ssh" && cfg.host && setupUnfinished(stateCache) ? 2 : 1;
  setupDlg.showModal(); // first, because looking for the handheld ends when this is closed
  renderWizardStep();
  loadPreflightIntoWizard();
}

document.getElementById("openSetupBtn").addEventListener("click", openWizard);
document.getElementById("bannerOpenWizardBtn").addEventListener("click", openWizard);
document.getElementById("leavePreviewBtn").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    await api("/api/setup/demo-mode", { method: "POST", body: { enabled: false } });
    switchTab("overview");
    await refreshAll(true);
    if (setupUnfinished(stateCache) && !document.querySelector("dialog[open]")) openWizard();
  } catch (err) {
    showBanner(err.message);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("wizModeChoices").addEventListener("click", (e) => {
  const card = e.target.closest(".choice-card[data-choice-mode]");
  if (!card || card.disabled) return;
  if (card.dataset.choiceMode === "local_handheld" && !hostCanRunLocalHandheld) {
    const errEl = document.getElementById("setupError");
    errEl.textContent = "Open Ally Companion on the handheld and choose this there. Here, choose This is my computer.";
    errEl.hidden = false;
    return;
  }
  const errEl = document.getElementById("setupError");
  if (errEl) errEl.hidden = true;
  wizardChosenMode = card.dataset.choiceMode;
  if (wizardChosenMode !== "demo") {
    document.getElementById("cfgMode").value = wizardChosenMode;
  }
  goOnFromFirstStep(card);
});

async function goOnFromFirstStep(card) {
  card.disabled = true;
  try {
    if (wizardChosenMode === "demo") {
      await api("/api/setup/demo-mode", { method: "POST", body: { enabled: true } });
      setupDlg.close();
      await refreshAll(true);
      return;
    }
    wizardStep = 2;
    renderWizardStep();
    showHandheldPart("handheldChoice");
  } catch (err) {
    showSetupError(err.message);
  } finally {
    card.disabled = false;
  }
}

const installMacAppBtn = document.getElementById("wizInstallMacAppBtn");
if (installMacAppBtn) {
  installMacAppBtn.addEventListener("click", async () => {
    const statusEl = document.getElementById("wizInstallMacAppStatus");
    installMacAppBtn.disabled = true;
    if (statusEl) statusEl.textContent = "Building the app...";
    try {
      let res = await api("/api/setup/install-mac-app", { method: "POST", body: {} });
      if (res.job) {
        const done = await followJob(res.job.job_id, (job) => { if (statusEl && job.message) statusEl.textContent = job.message; });
        res = done.result || {};
      }
      if (statusEl) {
        statusEl.dataset.installedNow = "1";
        statusEl.textContent = res.message || "Ally Companion is installed.";
      }
      showBanner(res.message || "Ally Companion is installed.");
    } catch (err) {
      if (statusEl) statusEl.textContent = err.message;
      const errEl = document.getElementById("setupError");
      if (errEl) {
        errEl.textContent = err.message;
        errEl.hidden = false;
      }
    } finally {
      installMacAppBtn.disabled = false;
    }
  });
}

document.getElementById("discoveredPeersBox").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-pick-peer-ip]");
  if (btn) {
    document.getElementById("cfgHost").value = btn.dataset.pickPeerIp;
  }
});

document.getElementById("wizDownloadZipBtn").addEventListener("click", async () => {
  const btn = document.getElementById("wizDownloadZipBtn");
  btn.disabled = true;
  try {
    const incLocal = document.getElementById("wizInstallLocalAppChk")?.checked !== false ? "1" : "0";
    const res = await askApp(`/api/setup/bootstrap-bundle?include_local_app=${incLocal}`, { headers: { "X-Ally-Token": TOKEN } });
    if (!res.ok) {
      const errObj = await res.json().catch(() => ({}));
      throw new Error(errObj.error || `Something went wrong in the app (error ${res.status}). Try again.`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "Pair-This-Handheld.zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    await loadPreflightIntoWizard();
  } catch (err) {
    const errEl = document.getElementById("setupError");
    errEl.textContent = err.message;
    errEl.hidden = false;
  } finally {
    btn.disabled = false;
  }
});

/* What is wrong with a typed address, or "" when it is worth trying. */
function addressProblem(host) {
  if (!host) return "Type the handheld's address. The handheld shows it while it waits for your computer.";
  if (/^[\d.]+$/.test(host) && !(/^\d+(\.\d+){3}$/.test(host) && host.split(".").every((n) => Number(n) <= 255))) {
    return "That address is not complete. It has four numbers with dots between them, like 192.168.1.45.";
  }
  if (!/^[\w.:%-]+$/.test(host)) return "That does not look like an address. It should look like 192.168.1.45.";
  return "";
}

function setWizardBusy(text) {
  document.getElementById("wizTestResultBox").innerHTML =
    `<div role="status"><span class="spinner" aria-hidden="true"></span> ${esc(text)}</div>`;
}

async function maybeProvisionLocalAppAndSyncFromWizard() {
  const chk = document.getElementById("wizInstallLocalAppChk");
  if (wizardChosenMode !== "remote_ssh" || (chk && !chk.checked)) {
    return "";
  }
  const notes = [];
  try {
    const st = await api("/api/setup/handheld-app-status");
    if (!st.installed || !st.up_to_date) {
      setWizardBusy("Connected. Installing Ally Companion on the handheld. This can take a minute...");
      const dep = await api("/api/setup/deploy-handheld-app", {
        method: "POST",
        body: { create_shortcuts: true },
      });
      notes.push(`Ally Companion is now installed on the handheld too.${resultNotes(dep)}`);
    } else {
      notes.push("Ally Companion on the handheld is up to date.");
    }
  } catch (err) {
    notes.push(`Ally Companion was not installed on the handheld. You can still use it from here. ${err.message}`);
  }
  try {
    setWizardBusy("Connected. Copying your settings to the handheld...");
    await api("/api/sync/run", { method: "POST", body: { mirror_saves: false } });
  } catch (err) {
    notes.push(`Your settings were not copied. Choose Sync Now later to try again. ${err.message}`);
  }
  return notes.join("\n");
}

/* Shows the comparison code. Gives the result once both sides approved, null if cancelled, or "again" for a new code. */
async function confirmPinPairing(started) {
  const withPin = started.needs_pin;
  const box = document.getElementById("pinPairVerifyBox");
  const status = document.getElementById("pinPairStatus");
  const matchBtn = document.getElementById("pinPairMatchBtn");
  const cancelBtn = document.getElementById("pinPairCancelBtn");
  const againBtn = document.getElementById("pinPairAgainBtn");
  const body = { pairing_id: started.pairing_id };
  const initialText = status.textContent;
  const drop = () => api("/api/setup/pin-pair/cancel", { method: "POST", body }).catch(() => {}); // it may be over already
  let tappedThere = false;
  let over = false;
  againBtn.hidden = withPin; // that window gives out new PINs itself
  document.getElementById("pinPairAsk").textContent = withPin
    ? "Does your handheld show exactly this code? If so, type yes there:"
    : "Your handheld now shows three codes. Tap this one there:";
  if (withPin) status.textContent = "If the codes differ, choose Cancel.";
  matchBtn.textContent = withPin ? "Codes Match" : "I Tapped It";
  document.getElementById("findHandheld").hidden = document.getElementById("otherWays").hidden = true;
  document.getElementById("pinPairVerifyCode").textContent = started.verification_code;
  const timeLeft = document.getElementById("pinPairTimeLeft");
  const until = Date.now() + started.seconds * 1000;
  const showTimeLeft = () => {
    const left = Math.max(0, Math.ceil((until - Date.now()) / 1000));
    timeLeft.textContent = left
      ? `Time left: ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`
      : withPin ? "This code has run out. Choose Cancel, then connect again." : "This code has run out. Choose New Code.";
  };
  showTimeLeft();
  timeLeft.hidden = false;
  const clock = setInterval(showTimeLeft, 500);
  matchBtn.disabled = false;
  box.hidden = false;
  box.scrollIntoView({ block: "nearest" });
  matchBtn.focus({ preventScroll: true });
  try {
    const chosen = await new Promise((resolve, reject) => {
      matchBtn.onclick = () => resolve("match");
      cancelBtn.onclick = () => resolve("cancel");
      againBtn.onclick = () => resolve("again");
      // A no on the handheld is known here at once.
      const ask = async () => {
        while (true) {
          await new Promise((next) => setTimeout(next, 1500));
          if (over || matchBtn.disabled) return;
          try {
            const now = await api("/api/setup/pin-pair/status", { method: "POST", body });
            tappedThere = now.status === "applying" || now.status === "done";
            timeLeft.hidden = againBtn.hidden = tappedThere;
            if (tappedThere) status.textContent = "Your handheld says that you tapped a code. If it was this one, choose the button here too.";
          } catch (err) {
            if (over || !/ in time/.test(err.message)) { reject(err); return; }
            clearInterval(clock);
            timeLeft.textContent = "This code has run out. Choose New Code.";
            matchBtn.disabled = true;
            againBtn.focus({ preventScroll: true });
            return;
          }
        }
      };
      if (!withPin) ask();
    });
    if (chosen !== "match") {
      matchBtn.disabled = againBtn.disabled = true;
      await drop();
      if (chosen === "again") return "again";
      if (tappedThere) showSetupError("Cancelled on this computer. A code was tapped on the handheld already, so it may still let this computer in. To take that back, see \"How to undo anything\" in Troubleshooting.");
      return null;
    }
    matchBtn.disabled = true;
    let instead = "";
    cancelBtn.onclick = () => { instead = "cancel"; };
    againBtn.onclick = () => { instead = "again"; };
    let out = await api("/api/setup/pin-pair/confirm", { method: "POST", body });
    const deadline = Date.now() + 10 * 60 * 1000;
    while (out.status !== "paired") {
      if (instead) {
        await drop();
        return instead === "again" ? "again" : null;
      }
      if (Date.now() > deadline) throw new Error("The handheld did not finish pairing. Check its screen and try again.");
      if (out.status === "applying") timeLeft.hidden = againBtn.hidden = true;
      cancelBtn.hidden = out.status === "applying"; // the handheld finishes that in any case
      status.textContent = out.status === "applying"
        ? "Approved. The handheld is setting up secure access. This can take a few minutes."
        : withPin ? "Waiting for approval on the handheld..." : "Waiting for you to tap the code on the handheld...";
      await new Promise((resolve) => setTimeout(resolve, 1500));
      out = await api("/api/setup/pin-pair/status", { method: "POST", body });
    }
    return out;
  } finally {
    over = true;
    clearInterval(clock);
    status.textContent = initialText;
    cancelBtn.hidden = againBtn.disabled = false;
    matchBtn.onclick = cancelBtn.onclick = againBtn.onclick = null;
  }
}

/* The button at the bottom belongs to the USB way, so it is only there while that is open. */
for (const id of ["usbPairing", "otherWays"]) {
  document.getElementById(id).addEventListener("toggle", () => {
    if (wizardStep === 2) document.getElementById("wizNextBtn").hidden = !usbWayIsOpen();
    document.getElementById("findHandheld").hidden = usbWayIsOpen();
  });
}

/* The code on both screens proves that nobody is in between. The older pairing file also wants its PIN. */
async function pairWithHandheld(host, pin) {
  let res;
  try {
    do {
      res = await confirmPinPairing(await api("/api/setup/pin-pair", { method: "POST", body: { host, pin } }));
    } while (res === "again");
  } finally {
    document.getElementById("pinPairVerifyBox").hidden = true;
    document.getElementById("findHandheld").hidden = document.getElementById("otherWays").hidden = false;
  }
  if (!res) return;
  document.getElementById("pinPairCodeInput").value = "";
  document.getElementById("cfgHost").value = res.host || host;
  document.getElementById("cfgUser").value = res.ssh_user || "";
  wizardStep = 3;
  wizardConnected = Boolean(res.ok);
  renderWizardStep();
  const syncNote = res.ok ? await maybeProvisionLocalAppAndSyncFromWizard() : "";
  document.getElementById("wizTestResultBox").innerHTML =
    `<strong>Paired with ${esc(res.device_name || res.host)}</strong>` + (res.ok
      ? `<div class="muted" style="white-space:pre-line;">${esc(syncNote)}</div>`
      : `<div class="muted">It is paired, but did not answer yet. Wait a minute, then choose Try Again. If it still does not answer, open Settings on the handheld, go to the properties of your Wi-Fi network, and choose Private network.</div>`);
  await refreshAll(true);
}

async function saveWizardConfigAndTest() {
  const errEl = document.getElementById("setupError");
  errEl.textContent = "";
  errEl.hidden = true;
  if (wizardChosenMode === "demo") {
    await api("/api/setup/demo-mode", { method: "POST", body: { enabled: true } });
    await refreshAll(true);
    return true;
  }
  const host = document.getElementById("cfgHost").value.trim().replace(/^\w+:\/\//, "").replace(/\/+$/, "");
  const problem = wizardChosenMode === "remote_ssh" ? addressProblem(host) : "";
  if (problem) throw new Error(problem);
  setWizardBusy("Connecting...");
  await api("/api/setup/demo-mode", { method: "POST", body: { enabled: false } });
  await api("/api/config", {
    method: "POST",
    body: {
      mode: document.getElementById("cfgMode").value,
      host,
      ssh_user: document.getElementById("cfgUser").value.trim(),
      ssh_key: document.getElementById("cfgKey").value,
    },
  });
  wizardConnected = false;
  const testOut = await api("/api/setup/test-connection", { method: "POST", body: {} });
  wizardConnected = Boolean(testOut.ok);
  const syncNote = testOut.ok ? await maybeProvisionLocalAppAndSyncFromWizard() : "";
  document.getElementById("wizTestResultBox").innerHTML = testOut.ok
    ? `<strong>Connected to ${esc(testOut.friendly_name || testOut.target || "Handheld")}</strong><div class="muted">${esc(testOut.summary || "")}</div>${syncNote ? `<div class="muted" style="margin-top:4px; white-space:pre-line;">${esc(syncNote)}</div>` : ""}`
    : `<strong>Not connected yet</strong><div>${esc(testOut.message || "The handheld did not answer.")}</div>`
      + ((testOut.tips || []).length ? `<ul style="margin:8px 0 0; padding-left:20px;">${testOut.tips.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : "")
      + (testOut.detail ? `<details style="margin-top:8px; font-size:0.85rem;"><summary>Technical details</summary><div style="white-space:pre-wrap; overflow-wrap:anywhere;">${esc(testOut.detail)}</div></details>` : "");
  if (wizardStep === 3) renderWizardStep();
  const refreshed = refreshAll(true);
  if (testOut.ok) {
    // The first look at the games and drives can take a while, and Next Step waits for it.
    document.getElementById("wizTestResultBox").insertAdjacentHTML("beforeend",
      `<div class="muted" id="wizReadingNote" role="status" style="margin-top:4px;"><span class="spinner" aria-hidden="true"></span> Looking at your games and drives. The first time can take a minute.</div>`);
    document.getElementById("firstRunBanner").hidden = true;
    const badge = document.getElementById("modeBadge");
    if (badge.textContent !== "Connected") {
      badge.textContent = "Connecting...";
      badge.className = "pill accent";
    }
    try {
      await refreshed;
    } finally {
      document.getElementById("wizReadingNote")?.remove();
      // Still "Connecting..." means that the reading failed; the message on the page says why.
      if (badge.textContent === "Connecting...") badge.textContent = "Not connected";
    }
  }
  return Boolean(testOut.ok);
}

document.getElementById("wizBackBtn").addEventListener("click", () => {
  if (wizardStep > 1) {
    if (wizardStep === 2 && !document.getElementById("handheldWaiting").hidden) stopHandheldSide();
    wizardStep -= 1;
    showHandheldPart("handheldChoice");
    showSetupError("");
    renderWizardStep();
  }
});

document.getElementById("wizNextBtn").addEventListener("click", async () => {
  const btn = document.getElementById("wizNextBtn");
  const errEl = document.getElementById("setupError");
  errEl.hidden = true;
  const backBtn = document.getElementById("wizBackBtn");
  if (wizardStep === 2) {
    btn.disabled = true;
    backBtn.disabled = true;
    try {
      wizardConnected = false;
      wizardStep = 3;
      renderWizardStep();
      await saveWizardConfigAndTest();
    } catch (err) {
      if (wizardStep === 3) {
        wizardStep = 2;
        renderWizardStep();
      }
      errEl.textContent = err.message;
      errEl.hidden = false;
    } finally {
      btn.disabled = false;
      backBtn.disabled = false;
    }
    return;
  }
  if (wizardStep === 3) {
    if (!wizardConnected) {
      btn.disabled = true;
      backBtn.disabled = true;
      try {
        await saveWizardConfigAndTest();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.hidden = false;
      } finally {
        btn.disabled = false;
        backBtn.disabled = false;
      }
      return;
    }
    wizardStep = 4;
    renderWizardStep();
    return;
  }
  setupDlg.close();
});

document.getElementById("wizBackupNowBtn").addEventListener("click", async () => {
  setupDlg.close();
  chooseSavesToBackUp();
});
document.getElementById("wizHibernatePresetBtn").addEventListener("click", async () => {
  setupDlg.close();
  previewPreset("hibernate_on_power_button");
});
const handheldAppInstalled = (res) => res.preview ? "Preview Mode: nothing was installed."
  : `Ally Companion ${res.version || ""} is installed on the handheld. Open it from the Start menu there.`;
document.getElementById("wizDeployLocalAppBtn").addEventListener("click", async () => {
  const btn = document.getElementById("wizDeployLocalAppBtn");
  const statusEl = document.getElementById("wizStep4Status");
  btn.disabled = true;
  statusEl.textContent = "Installing Ally Companion on the handheld...";
  try {
    const res = await api("/api/setup/deploy-handheld-app", { method: "POST", body: { create_shortcuts: true } });
    statusEl.textContent = handheldAppInstalled(res) + resultNotes(res);
  } catch (err) {
    statusEl.textContent = "Ally Companion could not be installed on the handheld. " + err.message;
  } finally {
    btn.disabled = false;
  }
});

/* --- Topbar Device Switcher & Wake --- */
document.getElementById("topDeviceSelect").addEventListener("change", async (e) => {
  try {
    await api("/api/devices/select", { method: "POST", body: { device_id: e.target.value } });
    await refreshAll(true);
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("overviewDeployLocalAppBtn").addEventListener("click", () => {
  const { older } = document.getElementById("overviewDeployLocalAppBtn").dataset;
  if (!older) {
    deployHandheldApp(false);
    return;
  }
  openConfirm("Go back on the handheld too?", "Go Back There",
    `The app on your handheld is version ${older}, which is newer than the one here. Close it there first. Its settings, saves and games stay. Another computer that manages it may offer the newer version again.`,
    async () => {
      confirmDlg.close();
      deployHandheldApp(true);
    },
  );
});
async function deployHandheldApp(older) {
  const btn = document.getElementById("overviewDeployLocalAppBtn");
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner" aria-hidden="true"></span><span>Installing...</span>`;
  try {
    const res = await api("/api/setup/deploy-handheld-app", { method: "POST", body: { create_shortcuts: true, allow_older: older } });
    showResult(handheldAppInstalled(res), res);
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    await refreshHandheldAppStatus(); // gives the button its label back
    btn.disabled = false;
  }
}

let reportAnswers = {};
/* The address of the form on GitHub with this text filled in. GitHub refuses very long ones. Then the middle is left out: the
   start says what is in use, and the end is the newest message. */
function reportFormUrl(text, answers) {
  const query = (more) => new URLSearchParams([["template", "problem.yml"],
    ...Object.entries(answers).filter(([k, v]) => v && (k === "where" || text.includes(v))), // what the person took out stays out
    ["more", more]]).toString().replace(/\+/g, "%20");
  const letters = Array.from(text.trim().replace(/```/g, "'''"));
  // As a code block, because GitHub would hide words such as <name>.
  const part = (n) => n >= letters.length ? letters.join("") : `${letters.slice(0, n / 2).join("")}\n(This part did not fit.)\n${letters.slice(-n / 2).join("")}`;
  const block = (n) => letters.length ? `\`\`\`text\n${part(n)}\n\`\`\`` : "";
  let n = letters.length;
  while (n > 2 && query(block(n)).length > 4400) n = Math.floor(n * 0.9);
  return `https://github.com/tylerbarna/ally-companion-app/issues/new?${query(block(n))}`;
}
document.getElementById("reportFormLink").addEventListener("click", (e) => {
  e.currentTarget.href = reportFormUrl(document.getElementById("reportText").value, reportAnswers);
});
document.getElementById("reportBtn").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    const res = await api("/api/problem-report", { method: "POST", body: { messages: shownErrors, connected: isConnected } });
    document.getElementById("reportText").value = res.report;
    reportAnswers = res.form || {};
    document.getElementById("reportCopyBtn").textContent = "Copy";
    document.getElementById("reportDialog").showModal();
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});
document.getElementById("reportText").addEventListener("input", () => { document.getElementById("reportCopyBtn").textContent = "Copy"; });
document.getElementById("reportCopyBtn").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const box = document.getElementById("reportText");
  try {
    await navigator.clipboard.writeText(box.value);
    btn.textContent = "Copied";
  } catch (_) {
    box.focus();
    box.select();
    showBanner("Could not copy it. The text is selected, so you can copy it yourself.", true);
  }
});

document.getElementById("copyRemoveRemoteBtn").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  try {
    await navigator.clipboard.writeText(document.getElementById("removeRemoteLine").textContent);
    btn.textContent = "Copied";
  } catch (_) {
    showBanner("Could not copy it. Select the line and copy it yourself.", true);
  }
});

const WAKE_SENT = "Wake-up signal sent. If the handheld does not answer within a minute, press its power button.";
document.getElementById("overviewWakeBtn").addEventListener("click", async () => {
  const cfg = (stateCache && stateCache.config) || {};
  const active = (cfg.devices || []).find((d) => d.id === cfg.active_device_id);
  const mac = active && active.mac_address ? active.mac_address : "";
  if (!mac) {
    switchTab("safety");
    showBanner("To wake the handheld from here, enter its MAC address under Your Handhelds on this page.");
    return;
  }
  try {
    await api("/api/devices/wake", { method: "POST", body: { mac_address: mac } });
    showBanner(WAKE_SENT);
  } catch (err) {
    showBanner(err.message, true);
  }
});

/* --- Storage, Cold Archive, File Transfers, Cleaner & microSD NTFS --- */
document.getElementById("destDriveSelect").addEventListener("change", renderGamesTable);
document.getElementById("gameSearchInput").addEventListener("input", renderGamesTable);
document.getElementById("gameDriveFilter").addEventListener("change", renderGamesTable);
for (const id of ["gameStoreFilter", "gameSavesFilter", "gameIdleFilter"]) document.getElementById(id).addEventListener("change", renderGamesTable);
document.getElementById("gamesHead").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-game-sort]");
  if (!btn) return;
  const by = btn.dataset.gameSort;
  gameSort = { by, down: gameSort.by === by ? !gameSort.down : by === "size" }; // the largest first, but the longest unplayed first
  renderGamesTable();
});
document.getElementById("clearGamePickBtn").addEventListener("click", () => {
  gamePick.clear();
  renderGamesTable();
  document.getElementById("gameSearchInput").focus({ preventScroll: true }); // the button is gone
});
document.getElementById("backUpPickedBtn").addEventListener("click", () => {
  const games = listedGames().filter((g) => gamePick.has(gameKey(g)) && canBackUp(g));
  backUpSavesOf(games.map((g) => factsOf(g).save_name));
});

/* Backs up the saves of these games now, without changing what is ticked on the Saves page. Says whether it worked. */
async function backUpSavesOf(names, before = "") {
  const btn = document.getElementById("backUpPickedBtn");
  btn.disabled = true;
  try {
    const { job } = await api("/api/saves/backup-chosen", { method: "POST", body: { games: names, remember: false } });
    activeJobId = job.job_id;
    updateJobBanner(job);
    const ended = await followJob(job.job_id, updateJobBanner);
    const out = ended.result || {};
    if (ended.status === "cancelled") { showBanner(`The backup was stopped.${before}`); return false; }
    if (!out.ok) throw new Error(out.error || "Some saves could not be backed up.");
    if (!before) showResult(`The saves of ${sentenceList(names)} are backed up.`, out);
    return true;
  } catch (err) {
    showBanner(`${err.message}${before}`, true);
    return false;
  } finally {
    btn.disabled = false;
    updateJobBanner(null);
    loadGameFacts(true);
  }
}

/* The extra choice in the question before a game is moved or archived, if its saves are not known to be anywhere else. */
function saveQuestion(appid) {
  const game = listedGames().find((g) => g.store === "steam" && String(g.id) === String(appid));
  const name = game && canBackUp(game) ? factsOf(game).save_name : "";
  return { name, text: name ? "Back up its saves first. No other copy of them is known." : "" };
}

/* Runs `work` at once, or after the backup if that was ticked. The question closes meanwhile, so that Stop can be reached. */
async function afterSaveBackup(name, work) {
  if (!name || !document.getElementById("confirmExtraChk").checked) { await work(); return; }
  setTimeout(async () => {
    if (!(await backUpSavesOf([name], " The game was not touched."))) return;
    try { await work(); } catch (err) { showError(err); }
  }, 0);
}

document.getElementById("closeSteamBtn").addEventListener("click", async () => {
  const btn = document.getElementById("closeSteamBtn");
  btn.disabled = true;
  try {
    const res = await api("/api/storage/close-steam", { method: "POST", body: {} });
    showBanner(res.closed ? "Steam is closed." : (res.message || "Steam is still closing."));
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

async function previewMove(appid, overrideDest = "") {
  const destDrive = overrideDest || getSelectedDestDrive();
  if (!destDrive) {
    showBanner("No destination drive selected.", true);
    return;
  }
  try {
    const preview = await api("/api/storage/move", { method: "POST", body: { appid, dest_drive: destDrive, dry_run: true } });
    const saves = saveQuestion(appid);
    const adv = (preview.advisories || []).length ? ("\n\nNotes:\n- " + preview.advisories.join("\n- ")) : "";
    openConfirm(
      `Move ${preview.game} to ${destDrive}:?`, "Move",
      `From: ${preview.from}\nTo: ${preview.to}\nSize: ${preview.size_gb} GiB\n\nWhat happens:\n- ` + (preview.safety_steps || []).join("\n- ") + adv,
      () => afterSaveBackup(saves.name, async () => {
        const res = await api("/api/storage/move", { method: "POST", body: { appid, dest_drive: destDrive, dry_run: false, async_job: true } });
        if (res.job) trackBackgroundJob(res.job);
        else showResult(`Moved ${preview.game}.`, res);
      }),
      saves.text
    );
  } catch (err) {
    showBanner(err.message, true);
  }
}

async function previewColdArchive(appid) {
  const destDrive = getSelectedDestDrive();
  try {
    const prev = await api("/api/storage/archive", { method: "POST", body: { appid, archive_drive: destDrive, dry_run: true } });
    const saves = saveQuestion(appid);
    openConfirm(
      `Cold Archive ${prev.game}?`, "Archive",
      `From: ${prev.from}\nTo: ${prev.to}\nSize: ${prev.size_gb} GiB\n\nWhat happens:\n- ` + (prev.safety_steps || []).join("\n- "),
      () => afterSaveBackup(saves.name, async () => {
        trackBackgroundJob((await api("/api/storage/archive", { method: "POST", body: { appid, archive_drive: destDrive, dry_run: false, async_job: true } })).job);
      }),
      saves.text
    );
  } catch (err) {
    showBanner(err.message, true);
  }
}

/* --- Game info: looked up only after the person turns it on, one game at a time --- */
let gameInfoAsk = 0; // a slow answer for one game must not appear under another

function gameInfoHtml(info) {
  if (!info) return `<p style="margin:0;">Nothing was found that clearly matches this name.</p>`;
  const facts = (info.facts || []).map((f) => `<dt>${esc(f.label)}</dt><dd>${esc(f.value)}</dd>`).join("");
  return (info.image ? `<img class="game-info-picture" src="${esc(info.image)}" alt="Picture of ${esc(info.name)}">` : "") +
    `<p style="margin:0;">${esc(info.summary || "There is no description.")}</p>` +
    (facts ? `<dl class="game-info-facts">${facts}</dl>` : "") +
    `<div class="row-between"><span class="muted">From ${esc(info.source)}: ${esc(info.name)}</span>
      <a class="btn compact" href="${esc(safeHttpsUrl(info.url))}" target="_blank" rel="noopener">Open on ${esc(info.source)}</a></div>`;
}

async function showGameInfo(game) {
  const ask = ++gameInfoAsk;
  const dialog = document.getElementById("gameInfoDialog");
  const body = document.getElementById("gameInfoBody");
  document.getElementById("gameInfoTitle").textContent = game.name;
  body.innerHTML = `<div class="row" role="status"><span class="spinner" aria-hidden="true"></span><span>Looking...</span></div>`;
  if (!dialog.open) dialog.showModal();
  const button = (label, primary, action) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = primary ? "btn primary" : "btn";
    b.textContent = label;
    b.addEventListener("click", action);
    return b;
  };
  try {
    const res = await api("/api/game-info", { method: "POST", body: game });
    if (ask !== gameInfoAsk) return;
    if (res.enabled) { body.innerHTML = gameInfoHtml(res.info); return; }
    body.innerHTML = `<p style="margin:0;">See a picture, a short description and when it came out?</p>
      <p class="muted" style="margin:0;">Ally Companion looks the game up on Steam's store (store.steampowered.com), or on Wikipedia (en.wikipedia.org) if Steam doesn't have it. Retro games are looked up only on Wikipedia. It sends only the name or Steam number of the game you open. You can turn this off in Health &amp; Settings.</p>
      <div class="row"></div>`;
    body.lastElementChild.append(
      button("Turn On", true, async (e) => {
        e.currentTarget.disabled = true;
        if (await switchGameInfo(true)) showGameInfo(game);
        else dialog.close();
      }),
      button("Not Now", false, () => dialog.close()));
  } catch (err) {
    if (ask !== gameInfoAsk) return;
    body.innerHTML = `<p style="margin:0;" role="alert">${esc(err.message)}</p><div class="row"></div>`;
    body.lastElementChild.append(button("Try Again", true, () => showGameInfo(game)));
  }
}

async function switchGameInfo(on) {
  const box = document.getElementById("gameInfoSwitch");
  try {
    box.checked = (await api("/api/game-info/switch", { method: "POST", body: { on } })).enabled;
    return true;
  } catch (err) {
    box.checked = !on;
    showBanner(err.message, true);
    return false;
  }
}

document.getElementById("gameInfoSwitch").addEventListener("change", (e) => switchGameInfo(e.currentTarget.checked));
document.getElementById("gameInfoCloseBtn").addEventListener("click", () => document.getElementById("gameInfoDialog").close());
document.getElementById("gameInfoDialog").addEventListener("close", () => { gameInfoAsk += 1; });
document.addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-info-name]");
  if (btn) showGameInfo({ name: btn.dataset.infoName, store: btn.dataset.infoStore || "", id: btn.dataset.infoId || "", system: btn.dataset.infoSystem || "" });
});

async function previewRestoreArchive(appid) {
  try {
    const prev = await api("/api/storage/restore-archive", { method: "POST", body: { appid, dest_drive: "C", dry_run: true } });
    openConfirm(
      `Restore ${prev.game} to Steam?`, "Restore",
      `From: ${prev.from}\nTo: ${prev.to}\nSize: ${prev.size_gb} GiB\n\nWhat happens:\n- ` + (prev.safety_steps || []).join("\n- "),
      async () => {
        trackBackgroundJob((await api("/api/storage/restore-archive", { method: "POST", body: { appid, dest_drive: "C", dry_run: false, async_job: true } })).job);
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  }
}

document.getElementById("gamesBody").addEventListener("click", (e) => {
  const moveBtn = e.target.closest("button[data-move-appid]");
  if (moveBtn) { previewMove(moveBtn.dataset.moveAppid); return; }
  const moveCBtn = e.target.closest("button[data-move-c-appid]");
  if (moveCBtn) { previewMove(moveCBtn.dataset.moveCAppid, "C"); return; }
  const archBtn = e.target.closest("button[data-archive-appid]");
  if (archBtn) { previewColdArchive(archBtn.dataset.archiveAppid); return; }
  const restBtn = e.target.closest("button[data-restore-archive-appid]");
  if (restBtn) { previewRestoreArchive(restBtn.dataset.restoreArchiveAppid); }
});
document.getElementById("gamesBody").addEventListener("change", (e) => {
  const box = e.target.closest("input[data-pick-game]");
  if (!box) return;
  if (box.checked) gamePick.add(box.dataset.pickGame);
  else gamePick.delete(box.dataset.pickGame);
  renderGamePick();
});

async function browseTransferFolder() {
  const rootId = document.getElementById("transferRootSelect").value;
  const relDir = document.getElementById("transferRelDirInput").value.trim();
  try {
    const res = await api(`/api/transfer/list?root_id=${encodeURIComponent(rootId)}&rel_path=${encodeURIComponent(relDir)}`);
    const entries = res.entries || [];
    document.getElementById("transferEntriesBody").innerHTML = entries.map((ent) => {
      if (ent.is_dir) {
        return `<tr><td><strong>[Folder] ${esc(ent.name)}</strong></td><td>-</td><td><button class="btn compact" type="button" data-browse-rel="${esc(ent.rel_path)}">Open</button></td></tr>`;
      }
      return `<tr><td>${esc(ent.name)}</td><td>${fmtGib(ent.size_bytes)}</td><td><button class="btn compact" type="button" data-dl-root="${esc(rootId)}" data-dl-rel="${esc(ent.rel_path)}" data-dl-name="${esc(ent.name)}">Download</button></td></tr>`;
    }).join("") || '<tr><td colspan="3" class="muted">This folder is empty.</td></tr>';
  } catch (err) {
    showBanner(err.message, true);
  }
}

document.getElementById("refreshTransferBtn").addEventListener("click", browseTransferFolder);
document.getElementById("transferRootSelect").addEventListener("change", browseTransferFolder);

document.getElementById("transferEntriesBody").addEventListener("click", async (e) => {
  const openBtn = e.target.closest("button[data-browse-rel]");
  if (openBtn) {
    document.getElementById("transferRelDirInput").value = openBtn.dataset.browseRel;
    await browseTransferFolder();
    return;
  }
  const dlBtn = e.target.closest("button[data-dl-rel]");
  if (dlBtn) {
    fetchFromHandheld(dlBtn, "transfer", dlBtn.dataset.dlRoot, dlBtn.dataset.dlRel, dlBtn.dataset.dlName || "download.bin");
  }
});

function fileProgressText(verb, name, job) {
  if (job.progress_pct >= 100) return `Checking the copy of ${name}...`;
  if (!job.bytes_done) return `${verb} ${name}...`;
  const amount = jobAmountText(job) || `${fmtGib(job.bytes_done)} of ${fmtGib(job.bytes_total)}`;
  return `${verb} ${name} · ${Math.floor(job.progress_pct)}% · ${amount}`;
}

function isFileBusy() {
  if (!sendJobId && !fetchJobId) return false;
  showBanner("Another file is still being copied. Wait for it, or choose Stop first.", true);
  return true;
}

/* The handheld's file is copied to this computer first, with progress. Then the browser saves it like any download.
   `card` names the progress line to use: "transfer" or "snapshot". */
async function fetchFromHandheld(btn, card, rootId, relPath, name) {
  if (isFileBusy()) return;
  const text = document.getElementById(`${card}ProgressText`);
  const row = document.getElementById(`${card}ProgressRow`);
  const bar = document.getElementById(`${card}ProgressBar`);
  const stop = document.getElementById(`${card}StopBtn`);
  btn.disabled = stop.disabled = true;
  text.hidden = row.hidden = false;
  text.textContent = `Downloading ${name}...`;
  bar.removeAttribute("value");
  row.scrollIntoView({ block: "nearest" });
  fetchJobId = "starting";
  showBanner("");
  let ending = "";
  try {
    fetchJobId = (await api("/api/transfer/fetch", { method: "POST", body: { root_id: rootId, rel_path: relPath } })).job.job_id;
    stop.disabled = false;
    const job = await followJob(fetchJobId, (j) => {
      if (stop.disabled) return; // already stopping
      if (j.progress_pct) bar.value = j.progress_pct;
      text.textContent = fileProgressText("Downloading", name, j);
    });
    if (job.status === "cancelled") {
      ending = `Stopped. ${name} was not downloaded.`;
    } else {
      const a = document.createElement("a");
      a.href = `/api/transfer/ready?ticket=${encodeURIComponent(job.result.ticket)}`;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      ending = `${name} is ready. If you are not asked where to save it, look in your Downloads folder.`;
    }
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    fetchJobId = "";
    btn.disabled = false;
    row.hidden = true;
    text.textContent = ending;
    text.hidden = !ending;
  }
}

document.getElementById("uploadFileBtn").addEventListener("click", async () => {
  const fileInp = document.getElementById("transferFileInput");
  const file = fileInp.files && fileInp.files[0];
  if (!file) { showBanner("Choose a file to send first.", true); return; }
  if (isFileBusy()) return;
  if (file.size > 4 * 1024 ** 3) { showBanner(`${file.name} is too big. Files can be up to 4 GB.`, true); return; }
  if (document.getElementById("transferRootSelect").value === "save_backups") {
    showBanner("Save backups are download only. Choose another folder.", true);
    return;
  }
  const text = document.getElementById("transferProgressText");
  const row = document.getElementById("transferProgressRow");
  const bar = document.getElementById("transferProgressBar");
  const stop = document.getElementById("transferStopBtn");
  const btn = document.getElementById("uploadFileBtn");
  btn.disabled = true;
  stop.disabled = true;
  text.hidden = false;
  row.hidden = false;
  text.textContent = `Preparing ${file.name}...`;
  bar.removeAttribute("value"); // moves without a number until there is one
  sendJobId = "starting";
  showBanner(""); // a message about the last file would be confusing now
  let ending = "";
  try {
    const res = await api("/api/transfer/upload", {
      method: "POST",
      headers: {
        "X-Background": "1",
        "X-Root-Id": document.getElementById("transferRootSelect").value,
        "X-File-Name": encodeURIComponent(file.name),
        "X-Rel-Dir": encodeURIComponent(document.getElementById("transferRelDirInput").value.trim()),
        "X-Overwrite": document.getElementById("transferOverwriteChk").checked ? "1" : "0",
        "Content-Type": "application/octet-stream",
      },
      body: file,
    });
    sendJobId = res.job.job_id;
    stop.disabled = false;
    const job = await followJob(sendJobId, (j) => {
      if (stop.disabled) return; // already stopping
      if (j.progress_pct) bar.value = j.progress_pct;
      text.textContent = fileProgressText("Sending", file.name, j);
    });
    if (job.status === "cancelled") {
      ending = `Stopped. ${file.name} was not sent.`;
    } else {
      ending = `Saved to ${job.result.remote_path}.`;
      showBanner(`Sent ${file.name}. The copy was checked.`);
      await browseTransferFolder();
    }
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    sendJobId = "";
    btn.disabled = false;
    row.hidden = true;
    text.textContent = ending;
    text.hidden = !ending;
  }
});

["transfer", "snapshot"].forEach((card) => document.getElementById(`${card}StopBtn`).addEventListener("click", (e) => {
  e.currentTarget.disabled = true;
  document.getElementById(`${card}ProgressText`).textContent = "Stopping...";
  api("/api/jobs/cancel", { method: "POST", body: { job_id: sendJobId || fetchJobId } }).catch((err) => showBanner(err.message, true));
}));

const LEFTOVERS_INTRO = "Look first. Nothing is deleted until you confirm.";
let leftovers = [];
function showLeftovers(text) {
  document.getElementById("cleanCachesBtn").disabled = true;
  document.getElementById("cleanerResultsBox").textContent = text;
}
document.getElementById("scanCachesBtn").addEventListener("click", async () => {
  const btn = document.getElementById("scanCachesBtn");
  const device = computeDeviceCacheKey(stateCache);
  btn.disabled = true;
  showLeftovers("Looking...");
  try {
    const res = await api("/api/storage/clean-caches", { method: "POST", body: { dry_run: true } });
    if (computeDeviceCacheKey(stateCache) !== device) return; // another handheld was chosen meanwhile
    const items = leftovers = res.items || [];
    document.getElementById("cleanCachesBtn").disabled = items.length === 0;
    document.getElementById("cleanerResultsBox").innerHTML = items.length
      ? `<strong>${fmtGib(res.reclaimable_bytes)} can be freed</strong>` +
        items.map((it) => `<div class="row-between" style="flex-wrap:nowrap; align-items:baseline; gap:12px;" title="${esc(it.path)}"><span>${it.kind === "expired_staging" ? "Old temporary upload" : `Graphics files of a removed Steam game (number ${esc(it.appid)})`}, on ${esc(String(it.path).slice(0, 2))}</span><span style="white-space:nowrap;">${fmtGib(it.bytes)}</span></div>`).join("")
      : "No leftovers found.";
  } catch (err) {
    showLeftovers(LEFTOVERS_INTRO);
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("cleanCachesBtn").addEventListener("click", () => {
  openConfirm(
    "Delete these leftovers?", "Delete",
    "Deletes only the folders listed: graphics files from uninstalled Steam games, and temporary uploads older than a day.",
    async () => {
      const res = await api("/api/storage/clean-caches", { method: "POST", body: { dry_run: false, paths: leftovers.map((it) => it.path) } });
      const failed = !res.failed_count ? "" : ` ${res.failed_count === 1 ? "1 folder" : `${res.failed_count} folders`} could not be deleted. Close Steam on the handheld, then look again.`;
      const said = `Freed ${fmtGib(res.freed_bytes)}.${failed}`;
      showLeftovers(said);
      showResult(said, res);
    }
  );
});

/* --- Choosing saves to back up --- */
let saveScan = null;
let lastBackups = null; // game name -> when it was last backed up; null until the handheld has answered
let saveListLoading = null;
let saveListAsked = false; // the app has said whether it knows the saves of this handheld
let backupsInfo = null; // what /api/saves/snapshots said last
let isConnected = false;
let savesOf = 0; // goes up when another handheld is chosen, so a late answer from the last one is dropped
const SAVE_INTRO = document.getElementById("saveIntro").textContent;
let saveJobId = "";
let saveFilter = "all";
const savePick = new Set();
const savePartPick = new Map(); // game name -> ids of the single saves chosen for it
const CLOUD_PILLS = { steam: ["ok", "✓"], xbox: ["ok", "✓"], old: ["warn", "!"], part: ["warn", "!"], none: ["", "–"] };

function cloudPill(cloud) {
  const [cls, mark] = CLOUD_PILLS[cloud.state] || CLOUD_PILLS.none;
  return `<span class="pill ${cls}" title="${esc(cloud.detail)}"><span aria-hidden="true">${mark}</span>${esc(cloud.label)}</span>`;
}

function fmtDay(epoch) {
  return epoch ? new Date(epoch * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "";
}

function fmtTime(epoch) {
  return new Date(epoch * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

function fmtAgo(epoch) {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - epoch) / 60));
  if (mins < 2) return "just now";
  if (mins < 60) return `${mins} minutes ago`;
  if (mins < 60 * 24) return mins < 120 ? "1 hour ago" : `${Math.floor(mins / 60)} hours ago`;
  return fmtDay(epoch);
}

function openSavesPage() {
  loadSnapshots();
  loadAuto(true);
  if (!saveScan) loadSaveList();
}

/* Another handheld has other saves and backups. */
function forgetSaves() {
  savesOf += 1;
  saveScan = null;
  lastBackups = null;
  backupsInfo = null;
  saveListLoading = null;
  saveListAsked = false;
  savePick.clear();
  savePartPick.clear();
  document.getElementById("saveIntro").textContent = SAVE_INTRO;
  document.getElementById("snapshotsBody").innerHTML = `<tr><td colspan="6">${waiting("Reading your backups...")}</td></tr>`;
  document.getElementById("copyRow").hidden = true;
  auto = null;
  autoAsked += 1;
  document.getElementById("autoControls").hidden = true;
  document.getElementById("autoIntro").textContent = "Reading the settings...";
  updateSaveButtons();
  // After the page has taken in the new handheld.
  if (!document.getElementById("tab-saves").hidden) Promise.resolve().then(openSavesPage);
}

function loadSaveList(quiet = false) {
  if (saveListLoading) return saveListLoading;
  const asked = savesOf;
  const loading = api("/api/saves/list").then((res) => {
    if (asked !== savesOf) return;
    saveListAsked = true;
    if (res.scan) useSaveScan(res.scan);
    renderNextSteps();
  }).catch((err) => { if (!quiet) showBanner(err.message, true); }).finally(() => { if (saveListLoading === loading) saveListLoading = null; });
  saveListLoading = loading;
  return loading;
}

function useSaveScan(scan) {
  // A search can end while someone is choosing, so what they changed in the list stays changed.
  const changed = new Map((saveScan ? saveScan.games : [])
    .filter((g) => savePartPick.has(g.name) || savePick.has(g.name) !== Boolean(g.selected))
    .map((g) => [g.name, savePartPick.get(g.name) || savePick.has(g.name)]));
  saveScan = scan;
  savePick.clear();
  savePartPick.clear();
  scan.games.forEach((g) => {
    const mine = changed.get(g.name);
    const parts = mine instanceof Set ? new Set((g.saves || []).map((s) => s.id).filter((id) => mine.has(id))) : null;
    if (parts && parts.size) savePartPick.set(g.name, parts);
    else if (typeof mine === "boolean" ? mine : g.selected) savePick.add(g.name);
  });
  renderSaveList();
}

function shownSaveGames() {
  const q = document.getElementById("saveSearchInput").value.trim().toLowerCase();
  return saveScan.games.filter((g) => {
    const online = ["steam", "xbox"].includes(g.cloud.state);
    return (!q || saveTitle(g.name).toLowerCase().includes(q)) && (saveFilter === "all" || (saveFilter === "online") === online);
  });
}

function pickedSaveBytes() {
  return saveScan.games.reduce((sum, g) => {
    if (savePick.has(g.name)) return sum + g.bytes;
    const ids = savePartPick.get(g.name);
    return ids ? sum + g.saves.filter((s) => ids.has(s.id)).reduce((n, s) => n + s.bytes, 0) : sum;
  }, 0);
}

function renderSaveList() {
  if (!saveScan) return;
  const games = saveScan.games;
  const single = document.getElementById("saveAdvancedChk").checked;
  const offline = games.filter((g) => !["steam", "xbox"].includes(g.cloud.state)).length;
  const stats = [[games.length, "games with saves"], [games.length - offline, "saved online by Steam or Xbox"], [offline, "not fully online"], [fmtGib(games.reduce((n, g) => n + g.bytes, 0)), "in total"]];
  document.getElementById("saveStats").innerHTML = stats.map(([v, k]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("");
  document.getElementById("saveIntro").textContent = `Tick the games to back up. Last checked ${fmtAgo(saveScan.scanned_at)}.`;
  const shown = shownSaveGames();
  document.getElementById("saveList").innerHTML = shown.map((g) => {
    const ids = savePartPick.get(g.name);
    const parts = single && g.saves.length > 1 ? `<div class="save-parts">${g.saves.map((s) => `
      <label class="save-row" title="${esc([s.folder, s.file].filter(Boolean).join("/"))}"><input type="checkbox" data-save-part="${esc(s.id)}" data-save-of="${esc(g.name)}"${savePick.has(g.name) || (ids && ids.has(s.id)) ? " checked" : ""}>
        <span class="save-name">${esc(s.label)}</span>${cloudPill(s.cloud)}<span class="save-num">${fmtGib(s.bytes)}</span><span class="save-num save-when">${s.modified ? `${fmtDay(s.modified)}, ${fmtTime(s.modified)}` : ""}</span></label>`).join("")}</div>` : "";
    const note = g.files === 0 ? "Kept in the Windows registry" : g.settings_only ? "Settings only" : "";
    return `<div class="save-item"><label class="save-row"><span class="with-cover"><input type="checkbox" data-save-game="${esc(g.name)}"${savePick.has(g.name) ? " checked" : ""}>${coverBox({ ...gameByName(g.name), name: g.name })}</span>
      <span class="save-name">${esc(saveTitle(g.name))}${note ? ` <span class="muted" style="font-weight:400;">${note}</span>` : ""}<span class="save-backup" data-backup-of="${esc(g.name)}"></span></span>${cloudPill(g.cloud)}<span class="save-num">${g.files ? fmtGib(g.bytes) : ""}</span><span class="save-num save-when">${g.modified ? `Saved ${fmtDay(g.modified)}` : ""}</span></label>${parts}</div>`;
  }).join("") || '<p class="muted" style="padding:14px;margin:0;">No games match.</p>';
  document.querySelectorAll("#saveList [data-save-game]").forEach((box) => {
    box.indeterminate = !box.checked && savePartPick.has(box.dataset.saveGame);
  });
  showCovers();
  showLastBackups();
  document.getElementById("saveToggleShownBtn").textContent = shown.length && shown.every((g) => savePick.has(g.name)) ? "Untick all" : "Tick all";
  updateSaveButtons();
}

/* Ludusavi leaves a backup alone when nothing changed, so an old date can still be a complete backup. */
function lastBackupText(game, last) {
  if (!last) return "Not backed up yet";
  const when = fmtAgo(last.at);
  if (last.single_saves) return `Only some of its saves backed up (${when})`;
  // File systems round times differently, so allow two seconds.
  if (game.modified > last.at + 2) return `Changed since the last backup (${when})`;
  return `Backed up ${when}${game.modified ? ", no newer changes found" : ""}`;
}

function showLastBackups() {
  if (!lastBackups || !saveScan) return;
  const games = new Map(saveScan.games.map((g) => [g.name, g]));
  document.querySelectorAll("#saveList [data-backup-of]").forEach((el) => {
    el.textContent = lastBackupText(games.get(el.dataset.backupOf), lastBackups[el.dataset.backupOf]);
    el.classList.toggle("changed", el.textContent.startsWith("Changed"));
  });
}

function updateSaveButtons() {
  const busy = Boolean(saveJobId);
  const main = document.getElementById("backupSavesBtn");
  const n = savePick.size + savePartPick.size;
  main.textContent = saveScan ? (n ? `Back Up ${n} ${n === 1 ? "Game" : "Games"}` : "Back Up") : "Find My Saves";
  main.disabled = busy || Boolean(saveScan && !n);
  document.getElementById("findSavesBtn").disabled = busy;
  document.getElementById("saveFootNote").textContent = busy ? "" : saveScan ? (n ? fmtGib(pickedSaveBytes()) : "Tick at least one game.") : "This takes about a minute. Nothing is changed.";
  document.getElementById("saveProgress").hidden = !busy;
  for (const id of ["findSavesBtn", "saveStats", "saveTools", "saveList"]) document.getElementById(id).hidden = !saveScan;
}

/* Follow a background job to its end. A missed answer or two is not the end of the job. */
async function followJob(jobId, onUpdate) {
  let missed = 0;
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 600));
    let job;
    try {
      job = ((await api("/api/jobs")).jobs || []).find((j) => j.job_id === jobId);
      missed = 0;
    } catch (err) {
      missed += 1;
      if (missed > 4) throw err;
      continue;
    }
    if (!job) throw new Error("The work was interrupted.");
    if (job.status === "failed") throw new Error(job.error || "It did not work.");
    if (job.status === "completed" || job.status === "cancelled") return job;
    onUpdate(job);
  }
}

async function runSaveJob(path, body, startText, onUpdate) {
  const bar = document.getElementById("saveProgressBar");
  const text = document.getElementById("saveProgressText");
  text.textContent = startText;
  bar.removeAttribute("value"); // moves without a number until there is one
  const stop = document.getElementById("saveStopBtn");
  stop.disabled = false;
  saveJobId = "starting";
  updateSaveButtons();
  try {
    saveJobId = (await api(path, { method: "POST", body })).job.job_id;
    return await followJob(saveJobId, (job) => onUpdate(job, bar, text));
  } finally {
    saveJobId = "";
    updateSaveButtons();
    hideUnusedPages();
  }
}

/* Opens the Saves page with the list of saves. Starting the backup is always the person's own click there. */
async function chooseSavesToBackUp() {
  switchTab("saves");
  if (getCapState("saves") !== "ready" || saveJobId) return;
  if (!saveScan) await loadSaveList();
  if (!saveScan) await findMySaves();
}

async function findMySaves() {
  if (saveJobId) return;
  const started = Date.now();
  const usual = saveScan && saveScan.seconds ? saveScan.seconds : 50;
  document.getElementById("saveStopBtn").hidden = true;
  try {
    await runSaveJob("/api/saves/find", {}, "Looking for saves...", (_job, _bar, text) => {
      const secs = Math.round((Date.now() - started) / 1000);
      text.textContent = secs > usual + 15 ? `Still looking for saves (${secs} seconds)...` : `Looking for saves (${secs} of about ${usual} seconds)...`;
    });
    gameFactsAt = 0;
    await loadSaveList();
  } catch (err) {
    showBanner(err.message, true);
  }
}

async function backUpChosenSaves() {
  const parts = Object.fromEntries([...savePartPick].map(([name, ids]) => [name, [...ids]]));
  document.getElementById("saveStopBtn").hidden = false;
  try {
    const job = await runSaveJob("/api/saves/backup-chosen", { games: [...savePick], parts }, "Starting the backup...", (j, bar, text) => {
      bar.value = j.progress_pct;
      if (j.message) text.textContent = /^(Copying|Comparing) /.test(j.message) ? j.message : `Backing up ${j.message}`;
    });
    const out = job.result || {};
    if (job.status === "cancelled") showBanner("The backup was stopped. Games that were already copied are kept.");
    else if (!out.ok) showBanner(out.error || "Some saves could not be backed up.", true);
    else showResult(`${out.games_saved === 1 ? "1 game" : `${out.games_saved} games`} backed up to ${out.backup_dir}${out.copied_here ? " and copied to this computer" : ""}.${out.copy_problem ? ` The copy to this computer is not complete: ${out.copy_problem}` : ""}`, out);
  } catch (err) {
    showBanner(err.message, true);
  }
  await loadSnapshots();
}

document.getElementById("findSavesBtn").addEventListener("click", () => turn("findSavesBtn", findMySaves));
document.getElementById("backupSavesBtn").addEventListener("click", async () => {
  if (saveJobId) return;
  if (saveScan) await backUpChosenSaves();
  else await chooseSavesToBackUp();
});
document.getElementById("saveStopBtn").addEventListener("click", (e) => {
  e.currentTarget.disabled = true;
  document.getElementById("saveProgressText").textContent = "Stopping after this step...";
  api("/api/jobs/cancel", { method: "POST", body: { job_id: saveJobId } }).catch((err) => showBanner(err.message, true));
});
document.getElementById("saveSearchInput").addEventListener("input", renderSaveList);
document.getElementById("saveAdvancedChk").addEventListener("change", (e) => {
  if (!e.currentTarget.checked) savePartPick.clear();
  renderSaveList();
});
document.getElementById("saveTools").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-save-filter]");
  if (!btn) return;
  saveFilter = btn.dataset.saveFilter;
  document.querySelectorAll("[data-save-filter]").forEach((b) => b.setAttribute("aria-pressed", b === btn ? "true" : "false"));
  renderSaveList();
});
document.getElementById("saveToggleShownBtn").addEventListener("click", () => {
  const shown = shownSaveGames();
  const all = shown.every((g) => savePick.has(g.name));
  shown.forEach((g) => {
    savePartPick.delete(g.name);
    if (all) savePick.delete(g.name); else savePick.add(g.name);
  });
  renderSaveList();
});
document.getElementById("saveList").addEventListener("change", (e) => {
  const box = e.target;
  const list = document.getElementById("saveList");
  const at = list.scrollTop;
  if (box.dataset.saveGame) {
    savePartPick.delete(box.dataset.saveGame);
    if (box.checked) savePick.add(box.dataset.saveGame); else savePick.delete(box.dataset.saveGame);
  } else if (box.dataset.savePart) {
    const game = saveScan.games.find((g) => g.name === box.dataset.saveOf);
    const ids = savePick.has(game.name) ? new Set(game.saves.map((s) => s.id)) : new Set(savePartPick.get(game.name) || []);
    if (box.checked) ids.add(box.dataset.savePart); else ids.delete(box.dataset.savePart);
    savePick.delete(game.name);
    savePartPick.delete(game.name);
    if (ids.size === game.saves.length) savePick.add(game.name);
    else if (ids.size) savePartPick.set(game.name, ids);
  }
  const same = box.dataset.saveGame ? `[data-save-game="${CSS.escape(box.dataset.saveGame)}"]` : `[data-save-part="${CSS.escape(box.dataset.savePart || "")}"]`;
  renderSaveList();
  list.scrollTop = at;
  const again = list.querySelector(same);
  if (again) again.focus({ preventScroll: true });
});

/* --- Saves, Snapshots & Cloud Sync --- */
/* --- Automatic backups. The settings belong to the handheld, so every computer shows the same ones. --- */
let auto = null;
let autoAsked = 0;
let autoTimer = null;
const autoPick = new Set();
const AUTO_STATES = { waiting: "Waiting", running: "Backing up", done: "Backed up", nothing: "Nothing to do", later: "Later", missing: "No saves found", skipped: "Skipped", failed: "Not backed up" };
const names3 = (list) => `${list.slice(0, 3).map(saveTitle).join(", ")}${list.length > 3 ? ` and ${list.length - 3} more` : ""}`;

async function loadAuto(fresh = false) {
  if (getCapState("saves") !== "ready") return;
  const asked = ++autoAsked;
  try {
    const res = await api(`/api/saves/auto${fresh ? "?fresh=1" : ""}`);
    if (asked === autoAsked) useAuto(res);
  } catch (err) {
    if (asked === autoAsked) document.getElementById("autoIntro").textContent = err.message;
  }
}

function useAuto(res) {
  const wasRunning = auto && auto.running;
  auto = res;
  renderAuto();
  clearTimeout(autoTimer);
  if (auto.running) autoTimer = setTimeout(loadAuto, 1200);
  else if (wasRunning) loadSnapshots(true);
}

function autoIntro() {
  if (!auto.known) return `The handheld did not answer, so it is not known whether automatic backups are on. ${auto.problem}`;
  const s = auto.settings;
  const by = auto.changed_by && auto.changed_at ? ` Last changed on ${auto.changed_by}, ${fmtAgo(auto.changed_at)}.` : "";
  const off = auto.reachable ? "" : " The handheld does not answer right now. Changes need a connection.";
  const clean = auto.cleanup;
  const full = !clean ? "" : clean.removed.length ? ` ${clean.removed.length === 1 ? "1 old automatic backup was" : `${clean.removed.length} old automatic backups were`} removed.`
    : clean.still_over_by ? ` The automatic backups use more than your limit: ${fmtGib(clean.total_bytes)}.` : clean.over_limit ? ` The automatic backups use ${fmtGib(clean.total_bytes)}, which is more than your limit. Nothing was removed.` : "";
  const alone = clean ? [...new Set(clean.left_alone.map((c) => c.why))] : [];
  const note = (clean && clean.note ? ` ${clean.note}` : "") + (alone.length ? ` The app leaves ${clean.left_alone.length === 1 ? "1 automatic backup" : `${clean.left_alone.length} automatic backups`} alone: ${alone.slice(0, 2).join("; ")}.` : "")
    + (auto.run_problem ? ` The last try did not work: ${auto.run_problem}` : auto.reachable && auto.problem ? ` ${auto.problem}` : "");
  return (s.games.length ? `${names3(s.games)}.` : "No game is chosen, so nothing is backed up by itself.") + full + note + by + off;
}

function renderAuto() {
  const pill = document.getElementById("autoPill");
  const on = Boolean(auto.known && auto.settings.games.length);
  pill.textContent = !auto.known ? "Not known" : on ? `On for ${auto.settings.games.length} ${auto.settings.games.length === 1 ? "game" : "games"}` : "Off";
  pill.className = `pill ${on ? "ok" : ""}`;
  document.getElementById("autoIntro").textContent = autoIntro();
  document.getElementById("autoControls").hidden = !auto.known;
  if (!auto.known) return;
  const s = auto.settings;
  const set = (id, value) => { const el = document.getElementById(id); if (document.activeElement !== el || el.tagName === "SELECT") el.value = value; };
  set("autoEverySelect", s.every);
  set("autoLimitInput", s.limit_mb ? s.limit_mb / 1000 : "");
  set("autoDeleteSelect", s.may_delete ? "remove" : "warn");
  set("autoModsDaysSelect", String(s.mods_keep_days));
  document.getElementById("autoModsChk").checked = s.before_mods;
  document.getElementById("autoModsDaysSelect").disabled = !s.before_mods || !auto.reachable;
  for (const id of ["autoGamesBtn", "autoEverySelect", "autoLimitInput", "autoDeleteSelect", "autoModsChk"]) document.getElementById(id).disabled = !auto.reachable;
  document.getElementById("autoNowBtn").disabled = !auto.reachable || !on || auto.running;
  document.getElementById("autoGamesBtn").classList.toggle("primary", !on);
  const here = auto.here;
  document.getElementById("autoHereRow").hidden = !here || !here.always;
  if (here) {
    set("autoHereLimitInput", here.limit_mb ? here.limit_mb / 1000 : "");
    set("autoHereDeleteSelect", here.may_delete ? "remove" : "warn");
  }
  const box = document.getElementById("autoQueue");
  const queue = auto.running ? auto.queue : auto.queue.filter((q) => ["failed", "missing", "later", "done", "skipped"].includes(q.state) && !(q.state === "later" && q.why.startsWith("It is backed up when")));
  box.hidden = !queue.length;
  const hadFocus = box.contains(document.activeElement);
  box.innerHTML = queue.map((q) => `<div class="row-between"><span style="min-width:0;overflow-wrap:anywhere;"><strong>${esc(saveTitle(q.game))}</strong>${q.why ? `<br><span class="muted">${esc(q.why)}</span>` : ""}</span><span class="row"><span class="pill ${q.state === "done" ? "ok" : ["failed", "missing"].includes(q.state) ? "warn" : ""}">${q.state === "running" ? '<span class="spinner" aria-hidden="true"></span>' : ""}${AUTO_STATES[q.state] || ""}</span>${auto.running && q.state === "waiting" ? `<button class="btn compact" type="button" data-auto-skip="${esc(q.game)}" aria-label="Skip ${esc(saveTitle(q.game))}">Skip</button>` : ""}</span></div>`).join("");
  if (hadFocus) (box.querySelector("button") || document.getElementById("autoGamesBtn")).focus();
}

function autoPlanText(plan, where) {
  const n = plan.could_delete.length;
  return (n ? `With this choice, ${n === 1 ? "1 automatic backup is" : `${n} automatic backups are`} removed ${where} at the next run (${fmtGib(plan.frees_bytes)}): ${names3([...new Set(plan.could_delete.map((c) => c.game))])}.` : `Right now nothing would be removed ${where}. The automatic backups use ${fmtGib(plan.total_bytes)}.`)
    + (plan.note ? `\n\n${plan.note}` : "")
    + "\n\nLater, the oldest automatic backups are removed whenever they use more than your limit. A removed backup can't be brought back. Your saves, the newest good backup of each game, backups you keep forever and backups you made yourself always stay.";
}

async function changeAuto(changes, here = false, confirmed = false) {
  try {
    const res = await api("/api/saves/auto", { method: "POST", body: { changes, here, confirmed } });
    if (res.confirm) {
      openConfirm("Remove old automatic backups?", "Allow", autoPlanText(res.confirm, here ? "from this computer" : "from the handheld"), () => changeAuto(changes, here, true));
      confirmDlg.addEventListener("close", () => renderAuto(), { once: true });
    } else {
      autoAsked += 1;
      useAuto(res);
    }
  } catch (err) {
    showBanner(err.message, true);
    renderAuto();
  }
}

const gbToMb = (el) => Math.max(0, Math.round((Number(el.value) || 0) * 1000));
document.getElementById("autoEverySelect").addEventListener("change", (e) => changeAuto({ every: e.target.value }));
document.getElementById("autoLimitInput").addEventListener("change", (e) => changeAuto({ limit_mb: gbToMb(e.target) }));
document.getElementById("autoDeleteSelect").addEventListener("change", (e) => changeAuto({ may_delete: e.target.value === "remove" }));
document.getElementById("autoModsChk").addEventListener("change", (e) => changeAuto({ before_mods: e.target.checked }));
document.getElementById("autoModsDaysSelect").addEventListener("change", (e) => changeAuto({ mods_keep_days: Number(e.target.value) }));
document.getElementById("autoHereLimitInput").addEventListener("change", (e) => changeAuto({ limit_mb: gbToMb(e.target) }, true));
document.getElementById("autoHereDeleteSelect").addEventListener("change", (e) => changeAuto({ may_delete: e.target.value === "remove" }, true));
document.getElementById("autoNowBtn").addEventListener("click", async (e) => {
  e.currentTarget.disabled = true;
  try {
    await api("/api/saves/auto/run", { method: "POST", body: { games: auto.settings.games } });
  } catch (err) {
    showBanner(err.message, true);
  }
  await loadAuto();
});
document.getElementById("autoQueue").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-auto-skip]");
  if (!btn) return;
  btn.disabled = true;
  const game = btn.dataset.autoSkip;
  try {
    const res = await api("/api/saves/auto/skip", { method: "POST", body: { game } });
    const now = res.queue.find((q) => q.game === game);
    if (now && now.state !== "waiting" && now.state !== "skipped") showBanner(`The backup of ${saveTitle(game)} had already started, so it is finished.`);
  } catch (err) {
    showBanner(err.message, true);
  }
});

const autoDlg = document.getElementById("autoGamesDialog");
function renderAutoGames() {
  const q = document.getElementById("autoSearchInput").value.trim().toLowerCase();
  const known = new Set(saveScan.games.map((g) => g.name));
  const gone = [...autoPick].filter((name) => !known.has(name)).map((name) => ({ name, cloud: null }));
  document.getElementById("autoGamesList").innerHTML = [...saveScan.games.filter((g) => !g.settings_only), ...gone].filter((g) => saveTitle(g.name).toLowerCase().includes(q)).map((g) =>
    `<div class="save-item"><label class="save-row" style="grid-template-columns:auto minmax(0,1fr) auto;"><span class="with-cover"><input type="checkbox" data-auto-game="${esc(g.name)}"${autoPick.has(g.name) ? " checked" : ""}${g.files === 0 ? " disabled" : ""}>${coverBox({ ...gameByName(g.name), name: g.name })}</span><span class="save-name">${esc(saveTitle(g.name))}${g.files === 0 ? ' <span class="muted" style="font-weight:400;">Kept in the Windows registry. Use Back Up for it.</span>' : ""}</span>${g.cloud ? cloudPill(g.cloud) : '<span class="muted">Not found last time</span>'}</label></div>`
  ).join("") || '<p class="muted" style="padding:14px;margin:0;">No games match.</p>';
  showCovers();
  document.getElementById("autoGamesSaveBtn").textContent = autoPick.size ? `Save ${autoPick.size} ${autoPick.size === 1 ? "Game" : "Games"}` : "Save, None Chosen";
}
document.getElementById("autoGamesBtn").addEventListener("click", async () => {
  if (!saveScan) await loadSaveList();
  if (!saveScan) {
    showBanner("The app looks for your saves first. Then you can choose the games.");
    await chooseSavesToBackUp();
  }
  if (!saveScan) return;
  autoPick.clear();
  auto.settings.games.forEach((name) => autoPick.add(name));
  document.getElementById("autoSearchInput").value = "";
  renderAutoGames();
  autoDlg.showModal();
});
document.getElementById("autoSearchInput").addEventListener("input", renderAutoGames);
document.getElementById("autoOfflineBtn").addEventListener("click", () => {
  saveScan.games.filter((g) => g.files && !g.settings_only && !["steam", "xbox"].includes(g.cloud.state)).forEach((g) => autoPick.add(g.name));
  renderAutoGames();
});
document.getElementById("autoGamesList").addEventListener("change", (e) => {
  const name = e.target.dataset.autoGame;
  if (e.target.checked) autoPick.add(name); else autoPick.delete(name);
  document.getElementById("autoGamesSaveBtn").textContent = autoPick.size ? `Save ${autoPick.size} ${autoPick.size === 1 ? "Game" : "Games"}` : "Save, None Chosen";
});
document.getElementById("autoGamesCancelBtn").addEventListener("click", () => autoDlg.close());
document.getElementById("autoGamesSaveBtn").addEventListener("click", async () => {
  autoDlg.close();
  await changeAuto({ games: [...autoPick] });
});

/* Changes mods. If the saves could not be backed up first, nothing was changed yet and the person decides. */
const noBackupDlg = document.getElementById("noBackupDialog");
async function changeMods(path, opts) {
  try {
    return await api(path, opts);
  } catch (err) {
    if (!err.data || !err.data.backup_failed) throw err;
    document.getElementById("noBackupText").textContent = err.message;
    noBackupDlg.returnValue = "";
    noBackupDlg.showModal();
    await new Promise((resolve) => noBackupDlg.addEventListener("close", resolve, { once: true }));
    if (noBackupDlg.returnValue !== "go") throw new Error("Stopped. No mod was changed.");
    return api(path, { ...opts, body: { ...opts.body, without_backup: true } });
  }
}
document.getElementById("noBackupCancelBtn").addEventListener("click", () => noBackupDlg.close(""));
document.getElementById("noBackupGoBtn").addEventListener("click", () => noBackupDlg.close("go"));

/* --- Import from Playnite: files, then questions and a preview, then one click --- */
let playniteFound = null;
let playniteName = "";
let playniteAnswers = {};
let playniteChoices = {};
const playniteDlg = document.getElementById("playniteDialog");
const PLAYNITE_FIELDS = [["name", "Name of the game"], ["session", "Day and time it was played"], ["time", "How long"]];
const plural = (n, one, many = `${one}s`) => `${Number(n).toLocaleString()} ${n === 1 ? one : many}`;

function showPlayniteImports(imports) {
  document.getElementById("playniteImports").innerHTML = imports.length ? `<h2 style="margin:0; font-size:1rem;">Imported before</h2>` + imports.map((i) =>
    `<div class="row-between"><span>${fmtDay(i.at)}: ${plural(i.sessions, "session")} of ${plural(i.games, "game")}, ${fmtPlay(i.seconds)}</span>
     <button class="btn compact" type="button" data-playnite-undo="${esc(i.id)}">Undo</button></div>`).join("") : "";
}

function playniteQuestionHtml(q, n) {
  if (q.kind === "columns") {
    const options = (chosen) => `<option value="">Not in this file</option>` + q.columns.map((c, at) => `<option value="${at}"${chosen === at ? " selected" : ""}>${esc(c || `Column ${at + 1}`)}</option>`).join("");
    return `<fieldset class="stack" data-playnite-question="${n}"><legend>${esc(q.file)}</legend><div>${esc(q.text)}</div>
      ${PLAYNITE_FIELDS.map(([field, label]) => `<label class="field">${label} <select data-field="${field}">${options(q.guess[field])}</select></label>`).join("")}
      ${q.sample.length ? `<div class="muted">The first line says: ${esc(q.sample[0].join(" | "))}</div>` : ""}</fieldset>`;
  }
  const choice = { here: "The same time zone as this computer", utc: "UTC", day_first: "The day", month_first: "The month" };
  return `<fieldset class="stack" data-playnite-question="${n}"><legend>${esc(q.kind === "time_zone" ? "Time zone" : q.file)}</legend><div>${esc(q.text)}</div>
    <div class="muted">For example: ${esc(q.example)}</div>
    <select aria-label="${esc(q.text)}"><option value="">Choose</option>${q.options.map((o) => `<option value="${o}">${choice[o]}</option>`).join("")}</select></fieldset>`;
}

function renderPlaynite() {
  const body = document.getElementById("playniteBody");
  const add = document.getElementById("playniteAddBtn");
  const found = playniteFound;
  document.getElementById("playniteFilesBtn").textContent = found ? "Choose Other Files" : "Choose Files";
  add.hidden = !found;
  if (!found) { body.innerHTML = ""; return; }
  const s = found.summary;
  const asks = found.questions.length;
  const unsure = found.games.filter((g) => g.match === "unsure" && (g.sessions || g.total_seconds));
  const totals = found.games.filter((g) => !g.sessions && g.total_seconds).length;
  const renamed = found.games.filter((g) => g.installed && g.installed.name !== g.name && (g.sessions || g.total_seconds));
  add.textContent = asks ? "Continue" : "Import";
  add.disabled = !asks && !s.sessions && !totals;
  body.innerHTML = [
    ...found.problems.map((p) => `<div class="banner error"><span>${esc(p.file)}: ${esc(p.text)}</span></div>`),
    ...found.questions.map(playniteQuestionHtml),
    asks ? "" : s.sessions ? `<div><strong>${plural(s.sessions, "new session")} of ${plural(found.games.filter((g) => g.sessions).length, "game")}</strong>, ${s.hours.toLocaleString()} hours, from ${esc(fmtDay(Date.parse(`${s.first_day}T12:00`) / 1000))} to ${esc(fmtDay(Date.parse(`${s.last_day}T12:00`) / 1000))}.</div>` : `<div><strong>No new sessions were found.</strong></div>`,
    !asks && totals ? `<div class="muted">For ${plural(totals, "game")} there is only a total, not when it was played. It shows in Installed Games, but not in the charts.</div>` : "",
    asks || !unsure.length ? "" : `<div>Which games are these?</div>` + unsure.map((g) => `<label class="field">${esc(g.name)} <select data-playnite-game="${esc(g.key)}"><option value="">Choose</option>
      ${g.candidates.map((c) => `<option value="${esc(c.key)}"${playniteChoices[g.key] === c.key ? " selected" : ""}>${esc(c.name)} (${esc(STORE_NAMES[c.store] || c.store)})</option>`).join("")}
      <option value="own"${playniteChoices[g.key] === "own" ? " selected" : ""}>Another game, not installed here</option><option value="skip"${playniteChoices[g.key] === "skip" ? " selected" : ""}>Leave it out</option></select></label>`).join(""),
    asks || !renamed.length ? "" : `<details><summary>${plural(renamed.length, "game")} with another name on the handheld</summary><ul class="clean">${renamed.map((g) => `<li>${esc(g.name)} is added to <strong>${esc(g.installed.name)}</strong></li>`).join("")}</ul></details>`,
    found.left_out.length ? `<details><summary>${plural(s.left_out, "session")} left out</summary><ul class="clean">${found.left_out.map((l) => `<li>${l.count.toLocaleString()}: ${esc(l.text)} <span class="muted">${esc(l.examples.slice(0, 3).map((e) => [e.game, e.when].filter(Boolean).join(", ")).filter(Boolean).join("; "))}</span></li>`).join("")}</ul></details>` : "",
  ].join("");
}

async function withPlaynite(work) {
  const buttons = ["playniteFilesBtn", "playniteAddBtn"].map((id) => document.getElementById(id));
  buttons.forEach((b) => { b.disabled = true; });
  showBanner("");
  try { await work(); } catch (err) { showBanner(err.message, true); } finally {
    buttons.forEach((b) => { b.disabled = false; });
    if (playniteFound) document.getElementById("playniteAddBtn").disabled = !playniteFound.questions.length && !playniteFound.summary.sessions && !playniteFound.games.some((g) => g.total_seconds);
  }
}

async function startPlaynite() {
  const started = await api("/api/playnite/start", { method: "POST", body: {} });
  playniteName = started.name;
  return started;
}

async function lookAtPlaynite() {
  document.getElementById("playniteBody").innerHTML = `<div class="row"><span class="spinner" aria-hidden="true"></span><span>Reading the files...</span></div>`;
  try { playniteFound = await api("/api/playnite/look", { method: "POST", body: { name: playniteName, answers: playniteAnswers } }); } catch (err) { playniteFound = null; throw err; } finally { renderPlaynite(); }
}

document.getElementById("playniteBtn").addEventListener("click", () => withPlaynite(async () => {
  showPlayniteImports((await startPlaynite()).imports);
  playniteFound = null;
  renderPlaynite();
  playniteDlg.showModal();
}));
document.getElementById("playniteCloseBtn").addEventListener("click", () => playniteDlg.close());
playniteDlg.addEventListener("close", () => { playniteFound = null; api("/api/playnite/leave", { method: "POST", body: { name: playniteName } }).catch(() => {}); });
document.getElementById("playniteFilesBtn").addEventListener("click", () => document.getElementById("playniteInput").click());
document.getElementById("playniteInput").addEventListener("change", (e) => {
  const files = [...e.target.files];
  e.target.value = "";
  if (files.length) withPlaynite(async () => {
    playniteAnswers = {};
    playniteChoices = {};
    await startPlaynite();
    for (const [n, file] of files.entries()) {
      document.getElementById("playniteBody").textContent = `Reading file ${n + 1} of ${files.length}...`;
      await api("/api/playnite/file", { method: "POST", headers: { "X-Import-Name": playniteName, "X-File-Name": encodeURIComponent(file.name), "Content-Type": "application/octet-stream" }, body: file });
    }
    await lookAtPlaynite();
  });
});
document.getElementById("playniteBody").addEventListener("change", (e) => {
  if (e.target.dataset.playniteGame) playniteChoices[e.target.dataset.playniteGame] = e.target.value;
});
document.getElementById("playniteAddBtn").addEventListener("click", () => withPlaynite(async () => {
  if (!playniteFound) return;
  if (playniteFound.questions.length) {
    for (const [n, q] of playniteFound.questions.entries()) {
      const box = document.querySelector(`[data-playnite-question="${n}"]`);
      const where = q.kind === "time_zone" ? q.where : q.file;
      const value = q.kind === "columns"
        ? Object.fromEntries([...box.querySelectorAll("select")].map((s) => [s.dataset.field, s.value === "" ? null : Number(s.value)]))
        : box.querySelector("select").value;
      if (!value) { box.querySelector("select").focus(); throw new Error("Answer each question first."); }
      playniteAnswers[q.kind] = { ...playniteAnswers[q.kind], [where]: value };
    }
    await lookAtPlaynite();
    return;
  }
  const out = await api("/api/playnite/add", { method: "POST", body: { name: playniteName, choices: Object.fromEntries(Object.entries(playniteChoices).filter(([, v]) => v)) } });
  playniteFound = null;
  renderPlaynite();
  document.getElementById("playniteBody").innerHTML = `<div class="banner ok"><span>${out.added ? `${plural(out.added, "session")} added.` : "The totals were added."}</span></div>`;
  showPlayniteImports(out.imports);
  await loadPlaytime("");
  gameFactsAt = 0;
}));
document.getElementById("playniteImports").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-playnite-undo]");
  if (btn) withPlaynite(async () => {
    showPlayniteImports((await api("/api/playnite/undo", { method: "POST", body: { id: btn.dataset.playniteUndo } })).imports);
    document.getElementById("playniteBody").innerHTML = `<div class="banner ok"><span>The import was undone.</span></div>`;
    await loadPlaytime("");
    gameFactsAt = 0;
  });
});

/* --- Playtime. The handheld counts, the app adds up, and this part only draws. --- */
let play = null;
let playAsked = 0;
let playTimer = null;
let playDim = null;
const playPick = { preset: "30d", start: "", end: "", game: "", store: "" };
const playTips = new WeakMap(); // what the small window next to a bar says
const playDrawn = new Map();    // what each chart shows now, so that an answer without news changes nothing
const PLAY_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const PLAY_TIMES = ["Night, 0 to 6", "Morning, 6 to 12", "Afternoon, 12 to 18", "Evening, 18 to 24"];

function make(tag, className = "", text = "") {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== "") el.textContent = text;
  return el;
}

function fmtPlay(seconds) {
  const mins = Math.round(seconds / 60);
  if (!seconds) return "0 min";
  if (mins < 1) return "under 1 min";
  if (mins < 60) return `${mins} min`;
  const rest = mins % 60;
  return `${Math.floor(mins / 60).toLocaleString()} h${rest && mins < 6000 ? ` ${rest} min` : ""}`;
}
const times = (n) => (n === 1 ? "once" : `${n.toLocaleString()} times`);
const dayOf = (iso) => new Date(`${iso}T12:00:00`);
const fmtDate = (iso, how = { weekday: "short", month: "short", day: "numeric", year: "numeric" }) => dayOf(iso).toLocaleDateString(undefined, how);
const fmtHour = (h) => new Date(2026, 0, 1, h).toLocaleTimeString(undefined, { hour: "numeric" });

const playOpen = () => !document.hidden && document.getElementById("tabbtn-playtime").getAttribute("aria-selected") === "true" && document.getElementById("capSetup-playtime").hidden;

async function openPlaytime() {
  if (!play) await loadPlaytime("");
  loadPlaytime("fresh=1");
}

function forgetPlaytime() {
  play = null;
  playAsked += 1;
  playPick.game = "";
  playPick.store = "";
  clearTimeout(playTimer);
  document.getElementById("playStats").hidden = true;
  document.getElementById("playAbout").hidden = true;
  for (const id of ["playOnBtn", "playOffBtn", "playDeleteBtn"]) document.getElementById(id).hidden = true;
  document.getElementById("playPill").textContent = "Checking";
  document.getElementById("playPill").className = "pill";
  document.getElementById("playIntro").textContent = "Asking the handheld...";
  if (playOpen()) openPlaytime();
}

/* "ask" is empty for what the app knows already. The charts stay as they are until the answer is there. */
async function loadPlaytime(ask) {
  const asked = ++playAsked;
  const query = new URLSearchParams({ preset: playPick.preset, utc_offset: String(-new Date().getTimezoneOffset()) });
  if (playPick.preset === "custom") { query.set("start", playPick.start); query.set("end", playPick.end); }
  if (playPick.game) query.set("game", playPick.game);
  if (playPick.store) query.set("store", playPick.store);
  clearTimeout(playTimer);
  try {
    const res = await api(`/api/playtime?${query}${ask && `&${ask}`}`);
    if (asked === playAsked) { play = res; renderPlaytime(); }
    else if (ask && play) return loadPlaytime(""); // someone chose another range meanwhile, but the handheld has said something new
  } catch (err) {
    if (asked === playAsked) document.getElementById("playIntro").textContent = err.message;
  } finally {
    if (asked === playAsked) {
      clearTimeout(playDim);
      document.getElementById("playCharts").removeAttribute("aria-busy");
      // Each question starts programs on the handheld, so it is asked rarely while someone plays there.
      const pause = play && play.playing && play.playing.length ? 5 : 1;
      if (playOpen()) playTimer = setTimeout(() => { if (playOpen()) loadPlaytime("fresh=1"); }, pause * 60000);
    }
  }
}
document.addEventListener("visibilitychange", () => { if (playOpen()) loadPlaytime("fresh=1"); });

function choosePlaytime(changes) {
  Object.assign(playPick, changes);
  document.querySelectorAll("[data-play-range]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.playRange === playPick.preset)));
  const custom = playPick.preset === "custom";
  document.getElementById("playDays").hidden = !custom;
  if (custom && !playPick.start && play && play.stats) { // begin with the days that are shown now
    playPick.start = play.stats.range.first_day;
    playPick.end = play.stats.range.last_day;
  }
  document.getElementById("playFrom").value = playPick.start;
  document.getElementById("playTo").value = playPick.end;
  if (custom && !(playPick.start && playPick.end)) return;
  clearTimeout(playDim);
  playDim = setTimeout(() => document.getElementById("playCharts").setAttribute("aria-busy", "true"), 200);
  loadPlaytime("");
}

function playIntro() {
  const more = play.note ? ` ${play.note}` : "";
  if (play.working) return "Working on the handheld. Keep it awake.";
  if (!play.asked && !play.known) return `Asking the handheld...${more}`;
  if (!play.reachable) {
    return `It is not known whether play time is being counted right now. ${play.problem}${play.stats ? ` The charts show what was known ${fmtAgo(play.fetched_at)}.` : ""}${more}`;
  }
  if (play.on && !play.running) return play.problem + more;
  if (play.on) return `${play.playing.length ? `You are playing ${play.playing.join(" and ")} right now.` : "Play time is counted on the handheld, also while this app is closed."}${more}`;
  return `Play time is not being counted.${play.stats ? " What was counted before is still here." : ""}${more}`;
}

function renderPlaytime() {
  const counting = play.on && play.running;
  const pill = document.getElementById("playPill");
  pill.textContent = !play.asked && !play.known ? "Checking" : !play.reachable ? "Not known" : counting ? "On" : play.on ? "Not counting" : "Off";
  pill.className = `pill ${!play.reachable ? "" : counting ? "ok" : play.on ? "warn" : ""}`;
  const intro = playIntro();
  if (document.getElementById("playIntro").textContent !== intro) document.getElementById("playIntro").textContent = intro;
  document.getElementById("playAbout").hidden = play.on || (!play.asked && !play.known);
  const free = play.reachable && !play.working;
  const on = document.getElementById("playOnBtn");
  on.hidden = !play.known || (play.on && play.reachable && play.running && !play.outdated) || (play.on && !play.reachable);
  on.textContent = play.on ? (play.running ? "Update the Helper" : "Start Again") : "Turn On Playtime";
  const off = document.getElementById("playOffBtn");
  off.hidden = !play.on;
  const del = document.getElementById("playDeleteBtn");
  del.hidden = !play.known || play.on || !play.stats;
  for (const btn of [on, off, del]) btn.disabled = !free;
  document.getElementById("playStats").hidden = !play.stats;
  if (play.stats) drawPlaytime(play.stats);
}

function fillSelect(id, all, options, value) {
  const el = document.getElementById(id);
  const wanted = JSON.stringify(options);
  if (el.dataset.options !== wanted) {
    el.replaceChildren(new Option(all, ""), ...options.map(([v, text]) => new Option(text, v)));
    el.dataset.options = wanted;
  }
  if (document.activeElement !== el) el.value = value;
}

function drawPlaytime(s) {
  // The same name from two stores is two games here, so the store is said too.
  const names = play.games.map((g) => g.game);
  fillSelect("playGame", "All games", play.games.map((g) => [g.key, names.filter((n) => n === g.game).length > 1 ? `${g.game} (${STORE_NAMES[g.store] || g.store || "other"})` : g.game]), playPick.game);
  fillSelect("playStore", "All stores", play.stores.map((store) => [store, STORE_NAMES[store] || store || "Other"]), playPick.store);
  document.getElementById("playStore").hidden = play.stores.length < 2;
  const notes = [];
  const c = s.coverage;
  if (play.imported) notes.push("Some of this was imported from Playnite.");
  if (c && c.share < 0.98) {
    notes.push(c.since && c.since > s.range.from && c.since < s.range.until ? `Counting began on ${fmtDay(c.since)}.` : c.seconds ? `Play time was counted during ${Math.max(1, Math.floor(c.share * 100))}% of this time.` : "Play time was not counted during this time.");
  }
  if (s.overlap_note) notes.push(s.overlap_note);
  const box = document.getElementById("playNotes");
  box.textContent = notes.join(" ");
  box.hidden = !notes.length;
  document.getElementById("playEmpty").hidden = Boolean(s.sessions);
  document.getElementById("playCharts").hidden = !s.sessions;
  if (!s.sessions) return;
  drawFigures(s);
  drawDays(s);
  drawGames(s);
  drawWeek(s);
  drawColumns("hours", "Time of Day", "All days together", s.by_hour.map((v, h) => ({
    value: v, tick: fmtHour(h), label: `${fmtHour(h)} to ${fmtHour(h + 1)}`,
  })), "Time");
  drawColumns("weekdays", "Days of the Week", "All weeks together", s.by_weekday.map((v, d) => ({ value: v, tick: PLAY_DAYS[d].slice(0, 3), label: PLAY_DAYS[d] })), "Day");
  drawColumns("lengths", "How Long You Play at a Time", `${times(s.sessions)} in all`.replace("once in", "Once in"), s.session_lengths.map(({ from_minutes: a, to_minutes: b, sessions }) => {
    const unit = (m) => (m < 60 ? m : m / 60);
    const text = !a ? `under ${b} min` : !b ? `over ${unit(a)} h` : b < 60 || a < 60 ? `${a}–${b} min` : `${unit(a)}–${unit(b)} h`;
    return { value: sessions, tick: text, label: text };
  }), "Length", { counts: true });
  drawFavorites(s);
}

function drawFigures(s) {
  const before = s.previous;
  let change = "";
  if (before && (before.tracked_share === undefined || before.tracked_share >= 0.9)) {
    const than = s.range.preset === "today" ? "yesterday until this time" : `the ${s.range.days === 1 ? "day" : `${s.range.days} days`} before`;
    change = !before.seconds ? `Nothing ${s.range.preset === "today" ? "" : "in "}${than}` : Math.abs(before.difference_seconds) < 60 ? `As much as ${than}` : `${fmtPlay(Math.abs(before.difference_seconds))} ${before.difference_seconds > 0 ? "more" : "less"} than ${than}`;
  }
  const longest = s.games.map((g) => ({ ...g.longest, game: g.game })).reduce((a, b) => (b.seconds > a.seconds ? b : a));
  const days = (n) => `${n.toLocaleString()} ${n === 1 ? "day" : "days"}`;
  const figures = [
    ["Played", fmtPlay(s.total_seconds), change],
    ["Days played", s.days_played.toLocaleString(), `of ${days(s.range.days)}`],
    ["Average at a time", fmtPlay(s.games_seconds / s.sessions), `Played ${times(s.sessions)}`],
    ["Longest at a time", fmtPlay(longest.seconds), `${longest.game}, ${fmtDate(longest.date, { month: "short", day: "numeric" })}`],
    ["Most in one day", fmtPlay(s.busiest_day.seconds), fmtDate(s.busiest_day.date)],
    ["Days in a row", days(s.streaks.current_days), `Longest ever: ${days(s.streaks.longest_days)}`],
    ["First played", fmtDate(s.first_session.date, { month: "short", day: "numeric", year: "numeric" }), s.first_session.game],
    ["Last played", fmtAgo(s.last_session.end), s.last_session.game],
  ];
  const box = document.getElementById("playFigures");
  while (box.children.length < figures.length) { const tile = make("div"); tile.append(make("dt"), make("dd"), make("small")); box.append(tile); }
  figures.forEach((texts, i) => texts.forEach((text, n) => { const el = box.children[i].children[n]; if (el.textContent !== text) el.textContent = text; }));
}

/* The frame around a chart: its title, and the same numbers as a table. "draw" is only called when there is something new. */
function playChart(name, title, about, data, draw, head, rows) {
  const card = document.getElementById(`playChart-${name}`);
  if (!card.children.length) {
    const table = make("details", "play-table");
    table.append(make("summary", "", "Show as table"));
    const wrap = make("div", "table-wrapper");
    wrap.tabIndex = 0;
    wrap.setAttribute("role", "region");
    wrap.append(make("table"));
    table.append(wrap);
    card.append(make("h2", "play-title"), make("p", "muted play-about"), make("div", "play-body"), table);
  }
  const now = JSON.stringify([title, about, data, card.clientWidth]);
  if (playDrawn.get(name) === now) return;
  playDrawn.set(name, now);
  const [heading, text, body, details] = card.children;
  heading.textContent = title;
  text.textContent = about;
  text.hidden = !about;
  draw(body);
  details.querySelector(".table-wrapper").setAttribute("aria-label", title);
  const tr = (cells, tag) => { const row = make("tr"); row.append(...cells.map((cell, i) => { const el = make(i ? tag : "th", "", String(cell)); if (tag === "th" || !i) el.scope = tag === "th" ? "col" : "row"; return el; })); return row; };
  const thead = make("thead"); thead.append(tr(head, "th"));
  const tbody = make("tbody"); tbody.append(...rows().map((cells) => tr(cells, "td")));
  details.querySelector("table").replaceChildren(thead, tbody);
}

/* Keeps the elements that are there, so that nothing flickers and the focus stays. */
function keepChildren(box, count, create) {
  while (box.children.length > count) box.lastElementChild.remove();
  while (box.children.length < count) box.append(create());
  return [...box.children];
}
function playMark(el, tip, focusable) {
  playTips.set(el, tip);
  el.setAttribute("role", "img");
  el.setAttribute("aria-label", [tip.label, tip.value, ...(tip.more || [])].join(", "));
  if (focusable && !el.hasAttribute("tabindex")) el.tabIndex = -1;
}
/* One stop for the Tab key in each chart. The arrow keys go from bar to bar. */
function oneTabStop(marks) {
  if (marks.length && !marks.some((m) => m.tabIndex === 0)) marks[0].tabIndex = 0;
}

/* Round steps, at most four of them. */
function playScale(most, counts) {
  const H = 3600;
  const steps = counts ? [1, 2, 5] : [300, 600, 900, 1800, H, 2 * H, 3 * H, 5 * H, 10 * H, 20 * H, 50 * H];
  let step = steps.find((one) => most <= one * 4);
  for (let by = 10 * (counts ? 1 : 10 * H); !step; by *= 10) step = [1, 2, 5].map((n) => n * by).find((one) => most <= one * 4);
  const parts = Math.max(1, Math.ceil(most / step));
  const text = (v) => (counts || !v ? v.toLocaleString() : step < H ? `${v / 60} min` : `${(v / H).toLocaleString()} h`);
  return { top: step * parts, texts: Array.from({ length: parts + 1 }, (_, i) => text(i * step)) };
}

function drawColumns(name, title, about, items, first, { counts = false } = {}) {
  const say = (v) => (counts ? times(v) : fmtPlay(v));
  playChart(name, title, about, items, (body) => {
    if (!body.children.length) {
      const plot = make("div", "play-plot");
      const bars = make("div", "play-bars");
      bars.append(make("div", "play-lines"), Object.assign(make("div"), { style: "display:flex; flex:1; min-inline-size:0; position:relative;" }));
      plot.append(make("div", "play-axis"), bars, make("div", "play-ticks"));
      plot.firstChild.setAttribute("aria-hidden", "true");
      plot.lastChild.setAttribute("aria-hidden", "true");
      body.append(plot);
    }
    const [axis, bars, ticks] = body.firstChild.children;
    const scale = playScale(Math.max(...items.map((i) => i.value)), counts);
    axis.replaceChildren(...scale.texts.map((text) => make("span", "", text)));
    keepChildren(bars.firstChild, scale.texts.length, () => make("i"));
    bars.lastChild.setAttribute("role", "group");
    bars.lastChild.setAttribute("aria-label", title);
    const marks = keepChildren(bars.lastChild, items.length, () => { const col = make("span", "play-col"); col.append(make("i")); return col; });
    marks.forEach((col, i) => {
      col.classList.toggle("some", items[i].value > 0);
      col.style.setProperty("--v", `${(100 * items[i].value) / scale.top}%`);
      playMark(col, { label: items[i].label, value: say(items[i].value) }, true);
    });
    oneTabStop(marks);
    // Few names stand below each bar, on two lines if they have to. Of many days only as many are named as fit.
    const words = items.length <= 7;
    let every = words ? 1 : Math.ceil(items.length / Math.max(2, Math.floor((bars.clientWidth || 600) / 62)));
    if (name === "hours") every = [1, 2, 3, 6, 12].find((n) => n >= every);
    ticks.classList.toggle("words", words);
    ticks.replaceChildren(...items.map((item, i) => make("span", "", i % every === 0 && (words || i <= items.length - every / 2) ? item.tick : "")));
  }, [first, counts ? "How often" : "Played"], () => items.map((i) => [i.label, say(i.value)]));
}

function drawDays(s) {
  const card = document.getElementById("playChart-days");
  card.hidden = s.by_day.length < 2;
  if (card.hidden) return;
  const n = s.by_day.length;
  const [unit, keyOf] = n <= 31 ? ["day", (d) => d] : n <= 183 ? ["week", (d) => { const at = dayOf(d); at.setDate(at.getDate() - ((at.getDay() + 6) % 7)); return `${at.getFullYear()}-${String(at.getMonth() + 1).padStart(2, "0")}-${String(at.getDate()).padStart(2, "0")}`; }]
    : n <= 1100 ? ["month", (d) => `${d.slice(0, 7)}-01`] : ["year", (d) => `${d.slice(0, 4)}-01-01`];
  const sums = new Map();
  for (const { date, seconds } of s.by_day) sums.set(keyOf(date), (sums.get(keyOf(date)) || 0) + seconds);
  const tick = { day: { month: "short", day: "numeric" }, week: { month: "short", day: "numeric" }, month: { month: "short", year: "2-digit" }, year: { year: "numeric" } }[unit];
  const label = { day: (d) => fmtDate(d), week: (d) => `Week from ${fmtDate(d, { month: "short", day: "numeric", year: "numeric" })}`, month: (d) => fmtDate(d, { month: "long", year: "numeric" }), year: (d) => d.slice(0, 4) }[unit];
  drawColumns("days", `Play Time per ${unit[0].toUpperCase()}${unit.slice(1)}`, "", [...sums].map(([d, value]) => ({ value, tick: fmtDate(d, tick), label: label(d) })), unit[0].toUpperCase() + unit.slice(1));
}

function drawGames(s) {
  const shown = s.games.slice(0, 8);
  const most = shown[0].seconds;
  playChart("games", "Most Played Games", s.games.length > shown.length ? `The first ${shown.length} of ${s.games.length}. The table has all of them.` : "Choose a game to see only that one.", s.games, (body) => {
    if (!body.children.length) body.append(make("ol", "play-list"));
    const rows = keepChildren(body.firstChild, shown.length, () => {
      const li = make("li");
      const track = make("div", "play-track");
      track.append(make("i"));
      li.append(make("span", "cover"), Object.assign(make("button", "name-btn"), { type: "button" }), make("span"), track);
      return li;
    });
    rows.forEach((li, i) => {
      const g = shown[i];
      const [cover, name, value, track] = li.children;
      const box = make("div");
      box.innerHTML = coverBox({ store: g.store, id: g.store_id, name: g.game });
      if (cover.dataset.cover !== box.firstChild.dataset.cover) cover.replaceWith(box.firstChild);
      name.textContent = g.game;
      name.dataset.playGame = g.key;
      value.textContent = fmtPlay(g.seconds);
      track.style.setProperty("--v", `${(100 * g.seconds) / most}%`);
      const tip = { label: g.game, value: fmtPlay(g.seconds), more: [`${Math.round(g.share * 100)}% of your play time`, `Played ${times(g.sessions)}, ${fmtPlay(g.average_seconds)} on average`, `Longest: ${fmtPlay(g.longest.seconds)}`, `Last played ${fmtAgo(g.last_played)}`] };
      playTips.set(li, tip);
      name.setAttribute("aria-label", [tip.label, tip.value, ...tip.more].join(", "));
    });
    showCovers();
  }, ["Game", "Played", "Share", "How often", "Average", "Longest", "Last played"], () => s.games.map((g) => [g.game, fmtPlay(g.seconds), `${Math.round(g.share * 100)}%`, g.sessions.toLocaleString(), fmtPlay(g.average_seconds), fmtPlay(g.longest.seconds), fmtDay(g.last_played)]));
}

function drawWeek(s) {
  const grid = s.by_weekday_hour;
  const most = Math.max(...grid.flat());
  const shade = (v) => (v ? 0.18 + (0.82 * v) / most : 0);
  playChart("week", "When You Play", "The stronger the color, the more play time.", grid, (body) => {
    if (!body.children.length) {
      const heat = make("div", "play-heat");
      heat.setAttribute("role", "group");
      heat.setAttribute("aria-label", "Play time for each day of the week and hour");
      const cell = () => { const el = make("span", "play-cell"); el.append(make("i")); return el; };
      PLAY_DAYS.forEach((day) => { const b = make("b", "", day.slice(0, 3)); b.setAttribute("aria-hidden", "true"); heat.append(b, ...Array.from({ length: 24 }, cell)); });
      const corner = make("b"); corner.setAttribute("aria-hidden", "true");
      heat.append(corner, ...[0, 6, 12, 18].map((h) => { const el = make("small", "", fmtHour(h)); el.setAttribute("aria-hidden", "true"); return el; }));
      const scale = make("div", "play-scale");
      scale.setAttribute("aria-hidden", "true");
      scale.append(make("span", "", "0"), ...[0, 0.18, 0.45, 0.72, 1].map((v) => { const el = cell(); el.style.setProperty("--v", v); return el; }), make("span"));
      body.append(heat, scale);
    }
    const marks = [...body.querySelectorAll(".play-heat .play-cell")];
    marks.forEach((el, i) => {
      const [d, h] = [Math.floor(i / 24), i % 24];
      el.style.setProperty("--v", shade(grid[d][h]));
      playMark(el, { label: `${PLAY_DAYS[d]}, ${fmtHour(h)} to ${fmtHour(h + 1)}`, value: fmtPlay(grid[d][h]) }, true);
    });
    oneTabStop(marks);
    body.lastChild.lastChild.textContent = fmtPlay(most);
  }, ["Time", ...PLAY_DAYS], () => Array.from({ length: 24 }, (_, h) => [fmtHour(h), ...grid.map((row) => (row[h] ? fmtPlay(row[h]) : "–"))]));
}

function drawFavorites(s) {
  const rows = [...PLAY_TIMES.map((name, i) => [name, s.favorite_by_time[i]]), ...PLAY_DAYS.map((name, i) => [name, s.favorite_by_weekday[i]])];
  const texts = rows.map(([name, g]) => [name, g ? g.game : "Nothing", g ? fmtPlay(g.seconds) : ""]);
  const card = document.getElementById("playChart-favorites");
  const now = JSON.stringify(texts);
  if (playDrawn.get("favorites") === now) return;
  playDrawn.set("favorites", now);
  const lists = make("div", "play-whens");
  for (const part of [texts.slice(0, 4), texts.slice(4)]) {
    const list = make("dl", "play-when");
    part.forEach(([name, game, time]) => list.append(make("dt", "", name), make("dd", "", game), make("dd", "", time)));
    lists.append(list);
  }
  card.replaceChildren(make("h2", "play-title", "What You Play When"), make("p", "muted play-about", "The most played game at each time of day and on each day of the week"), lists);
}

/* The small window next to a bar, for the mouse, the finger and the keyboard. */
const playTip = document.getElementById("playTip");
const tipFor = (el) => { const mark = el.closest && el.closest("#playCharts .play-col, #playCharts .play-heat .play-cell, #playCharts .play-list > li"); return mark && playTips.has(mark) ? mark : null; };
function showPlayTip(mark) {
  if (!mark) { playTip.hidden = true; return; }
  const { label, value, more = [] } = playTips.get(mark);
  playTip.replaceChildren(make("strong", "", value), make("span", "", label), ...more.map((line) => make("span", "", line)));
  playTip.hidden = false;
  const at = mark.getBoundingClientRect();
  const x = Math.min(Math.max(8, at.left + at.width / 2 - playTip.offsetWidth / 2), innerWidth - playTip.offsetWidth - 8);
  const above = at.top - playTip.offsetHeight - 8;
  playTip.style.translate = `${x}px ${above > 8 ? above : at.bottom + 8}px`;
}
const playCharts = document.getElementById("playCharts");
playCharts.addEventListener("pointerover", (e) => showPlayTip(tipFor(e.target)));
playCharts.addEventListener("pointerleave", () => showPlayTip(null));
playCharts.addEventListener("focusin", (e) => showPlayTip(tipFor(e.target)));
playCharts.addEventListener("focusout", () => showPlayTip(null));
window.addEventListener("scroll", () => showPlayTip(null), { passive: true });
playCharts.addEventListener("keydown", (e) => {
  if (e.key === "Escape") showPlayTip(null);
  const mark = e.target.matches(".play-col, .play-cell") && e.target;
  if (!mark) return;
  const marks = [...mark.parentElement.querySelectorAll(".play-col, .play-cell")];
  const row = mark.matches(".play-cell") ? 24 : 0;
  const by = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: row, ArrowUp: -row, Home: -marks.indexOf(mark), End: marks.length - 1 - marks.indexOf(mark) }[e.key];
  const next = by && marks[marks.indexOf(mark) + by];
  if (by) e.preventDefault();
  if (!next) return;
  mark.tabIndex = -1;
  next.tabIndex = 0;
  next.focus();
});
playCharts.addEventListener("click", (e) => {
  const name = e.target.closest("[data-play-game]");
  if (!name) return;
  document.getElementById("playGame").value = name.dataset.playGame;
  choosePlaytime({ game: name.dataset.playGame });
});
document.getElementById("playRanges").addEventListener("click", (e) => { const b = e.target.closest("[data-play-range]"); if (b) choosePlaytime({ preset: b.dataset.playRange }); });
document.getElementById("playGame").addEventListener("change", (e) => choosePlaytime({ game: e.target.value }));
document.getElementById("playStore").addEventListener("change", (e) => choosePlaytime({ store: e.target.value }));
/* The day that was not touched moves along, so that the first day is never after the last. */
document.getElementById("playFrom").addEventListener("change", (e) => { if (e.target.value) choosePlaytime({ start: e.target.value, end: playPick.end < e.target.value ? e.target.value : playPick.end }); });
document.getElementById("playTo").addEventListener("change", (e) => { if (e.target.value) choosePlaytime({ end: e.target.value, start: playPick.start > e.target.value ? e.target.value : playPick.start }); });
let playResize = null;
window.addEventListener("resize", () => { clearTimeout(playResize); playResize = setTimeout(() => { if (play && play.stats && playOpen()) drawPlaytime(play.stats); }, 150); });

async function switchPlaytime(on, deleteData = false) {
  const { job } = await api(`/api/playtime/${on ? "on" : "off"}`, { method: "POST", body: { delete_data: deleteData } });
  play.working = true;
  renderPlaytime();
  try {
    await followJob(job.job_id, () => {});
  } finally {
    await loadPlaytime("fresh=1&now=1");
  }
}
document.getElementById("playOnBtn").addEventListener("click", async () => {
  try {
    await turn("playOnBtn", () => switchPlaytime(true));
    showBanner(play && play.on && play.running ? "Playtime is on. The first numbers show after you have played for a few minutes." : "");
  } catch (err) {
    showBanner(err.message, true);
  }
});
document.getElementById("playOffBtn").addEventListener("click", () => openConfirm(
  "Turn Playtime off?", "Turn Off",
  "The helper is removed from the handheld and nothing is counted any more. What was counted so far stays, unless you choose to delete it.",
  () => switchPlaytime(false, document.getElementById("confirmExtraChk").checked),
  "Also delete the play time counted so far, on the handheld and on this computer. This can't be undone",
));
document.getElementById("playDeleteBtn").addEventListener("click", () => openConfirm(
  "Delete the play time?", "Delete",
  "Everything counted so far is deleted on the handheld and on this computer. This can't be undone. Other computers that manage this handheld keep their copy until you delete it there too. What you imported from Playnite stays until you undo it under Import from Playnite.",
  () => switchPlaytime(false, true),
));

const BACKUP_KINDS = { automatic: "Automatic backup", ludusavi: "Your games", chosen_saves: "Single saves you picked", native_folders: "Your save folders", emudeck_zip: "Emulator saves", zip_archive: "Backup file", pre_restore: "Safety copy from before a restore" };

const COPY_WORDS = { yes: "Yes", different: "A different one", no: "No" };

/* The backups are on the handheld itself, so without a copy they are lost together with it. */
function renderCopyRow() {
  const copies = backupsInfo && backupsInfo.copies;
  const states = copies ? Object.values(copies.state) : [];
  const row = document.getElementById("copyRow");
  row.hidden = !copies || (!states.length && !copies.only_here);
  if (row.hidden) return;
  const missing = states.filter((state) => state !== "yes").length;
  row.classList.toggle("warn", missing > 0);
  document.getElementById("copyTitle").textContent = !missing ? (states.length ? "✓ These backups are also on this computer." : "The handheld has no backups, but this computer does.")
    : missing === states.length && !states.includes("different") ? "These backups are only on the handheld." : "Some backups are not on this computer yet.";
  document.getElementById("copyText").textContent = (missing ? "If the handheld breaks or gets lost, you would lose them too. " : "")
    + (copies.only_here ? `${copies.only_here === 1 ? "1 backup is" : `${copies.only_here} backups are`} only on this computer.` : "");
  document.getElementById("copyRow").title = copies.folder ? `Kept in ${copies.folder}` : "";
  document.getElementById("copyHereBtn").hidden = !missing;
  document.getElementById("copyHereBtn").classList.toggle("primary", missing > 0);
  document.getElementById("copyBackBtn").hidden = !copies.only_here;
  document.getElementById("copyAlwaysChk").checked = Boolean(copies.always);
}

let copyRunning = false;
async function copyBackups(direction) {
  if (copyRunning) return;
  copyRunning = true;
  const buttons = ["copyHereBtn", "copyBackBtn"].map((id) => document.getElementById(id));
  buttons.forEach((b) => { b.disabled = true; });
  renderNextSteps();
  try {
    const { job } = await api("/api/saves/copy", { method: "POST", body: { direction } });
    trackBackgroundJob(job); // the bar at the top shows how far it is, and how it ended
    await followJob(job.job_id, () => {});
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    copyRunning = false;
    buttons.forEach((b) => { b.disabled = false; });
    renderNextSteps();
    await loadSnapshots(true);
  }
}
document.getElementById("copyHereBtn").addEventListener("click", () => copyBackups("to_computer"));
document.getElementById("copyBackBtn").addEventListener("click", () => copyBackups("to_handheld"));
document.getElementById("copyAlwaysChk").addEventListener("change", async (e) => {
  const box = e.currentTarget;
  box.disabled = true;
  try {
    const res = await api("/api/saves/copy-always", { method: "POST", body: { on: box.checked } });
    if (backupsInfo && backupsInfo.copies) backupsInfo.copies.always = res.always;
    loadAuto();
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    box.disabled = false;
    renderCopyRow();
  }
});

/* The Overview: at most a few things that are worth doing now, the most important first. */
function nextSteps() {
  const steps = [];
  const lookedDaysAgo = saveScan ? (Date.now() / 1000 - saveScan.scanned_at) / 86400 : 0;
  if (getCapState("saves") === "ready" && savesNotRead) {
    steps.push({ title: "Your saves could not be read", text: "Check that the handheld is awake, then try again.", button: "Try Again", icon: "refresh-cw", act: readForNextSteps });
  } else if (getCapState("saves") === "ready") {
    if (!saveListAsked || !lastBackups) return null;
    if (!saveScan) {
      steps.push({ title: "Find out which saves are safe", text: "Some games keep their saves online. Others keep them only on the handheld.", button: "Find My Saves", icon: "save", act: chooseSavesToBackUp });
    } else {
      const open = saveScan.games.filter((g) => !g.settings_only && !lastBackupText(g, lastBackups[g.name]).startsWith("Backed up"));
      const offline = open.filter((g) => !["steam", "xbox"].includes(g.cloud.state));
      const names = (offline.length ? offline : open).slice(0, 3).map((g) => saveTitle(g.name)).join(", ");
      if (open.length) steps.push({
        title: open.length === 1 ? "1 game has no up-to-date backup" : `${open.length} games have no up-to-date backup`,
        text: offline.length ? `Not safe online either: ${names}${offline.length > 3 ? ` and ${offline.length - 3} more` : ""}.` : `Steam or Xbox has them online: ${names}${open.length > 3 ? ` and ${open.length - 3} more` : ""}.`,
        button: "Back Up Saves", icon: "save", act: chooseSavesToBackUp,
      });
      else if (lookedDaysAgo >= 3) steps.push({ title: "Look for new saves", text: `The app last looked ${fmtAgo(saveScan.scanned_at)}. Saves that changed since then have no backup yet.`, button: "Check Again", icon: "refresh-cw", act: () => { switchTab("saves"); findMySaves(); } });
    }
    const copies = backupsInfo && backupsInfo.copies;
    if (copies && Object.values(copies.state).some((state) => state !== "yes")) {
      steps.push({ title: "Keep a copy of your backups on this computer", text: "They are on the handheld itself. If it breaks or gets lost, you would lose them too.", button: "Copy to This Computer", icon: "monitor-down", act: () => copyBackups("to_computer"), busy: copyRunning });
    }
  }
  for (const v of ((stateCache && stateCache.environment) || {}).volumes || []) {
    if (v.total_bytes && v.free_bytes < v.total_bytes * 0.1 && v.free_bytes < 50 * 1024 ** 3) {
      steps.push({ title: `${v.letter}: is almost full`, text: `${fmtGib(v.free_bytes)} free. Move or pack away games you aren't playing.`, button: "Make Room", icon: "hard-drive", act: () => switchTab("storage") });
    }
  }
  return steps;
}

let shownSteps = [];
function renderNextSteps() {
  const card = document.getElementById("nextStepsCard");
  card.hidden = !isConnected;
  if (!isConnected) return;
  const steps = nextSteps();
  shownSteps = steps || [];
  const list = document.getElementById("nextStepsList");
  const hadFocus = document.activeElement?.closest?.("#nextStepsList");
  document.getElementById("nextStepsList").innerHTML = !steps ? waiting("Looking at your saves...", 2)
    : steps.map((step, i) => `<div class="next-step"><div><strong>${esc(step.title)}</strong><div class="muted">${esc(step.text)}</div></div><button class="btn${i ? "" : " primary"}" type="button" data-next-step="${i}" data-icon="${step.icon}"${step.busy ? ' disabled aria-busy="true"' : ""}>${esc(step.button)}</button></div>`).join("")
      || `<p style="margin:0;">✓ Nothing to do right now.${getCapState("saves") === "ready" && saveScan && saveScan.games.length ? ` Your saves were backed up when the app last looked, ${fmtAgo(saveScan.scanned_at)}.` : ""}</p>`;
  // The list was made anew, so the keyboard would start at the top of the page again.
  if (hadFocus) (list.querySelector("button:not(:disabled)") || document.getElementById("nextStepsTitle")).focus();
}

let savesNotRead = false;
/* Quiet: the Overview itself says when it did not work. */
async function readForNextSteps() {
  savesNotRead = false;
  renderNextSteps();
  const read = await Promise.all([loadSnapshots(true), saveScan || loadSaveList(true)]);
  savesNotRead = !read[0] || !(saveScan || saveListAsked);
  renderNextSteps();
  const cfg = stateCache.config;
  if (lookAtStart && !savesNotRead && cfg.look_for_saves_at_start && !cfg.looked_for_saves) findMySaves(); // only reads, and the list above changes when it is done
  lookAtStart = lookAtStart && savesNotRead;
}

let lookAtStart = true; // once for each time the app is opened, also when the page is loaded again
document.getElementById("lookAtStartChk").addEventListener("change", async (e) => {
  const box = e.currentTarget;
  box.disabled = true;
  try {
    const res = await api("/api/saves/look-at-start", { method: "POST", body: { on: box.checked } });
    stateCache.config.look_for_saves_at_start = res.on;
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    box.checked = Boolean(stateCache.config.look_for_saves_at_start);
    box.disabled = false;
  }
});
document.getElementById("nextStepsList").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-next-step]");
  if (btn && shownSteps[btn.dataset.nextStep]) shownSteps[btn.dataset.nextStep].act();
});

async function deleteBackup(btn) {
  const name = btn.dataset.deleteSnap;
  btn.disabled = true;
  try {
    const look = await api("/api/saves/delete", { method: "POST", body: { snapshot_id: name, dry_run: true } });
    const only = look.only_backup_of.map(saveTitle);
    const copied = Boolean(backupsInfo && backupsInfo.copies && backupsInfo.copies.state[name] === "yes");
    openConfirm("Delete this backup?", "Delete",
      `${btn.dataset.deleteWhat}, made ${btn.dataset.deleteWhen}. It is deleted from the handheld and can't be brought back${copied ? " from there" : ""}. Your games and the saves in them stay as they are.`
        + (only.length ? `\n\nIt is the only complete backup on the handheld of: ${only.slice(0, 8).join(", ")}${only.length > 8 ? ` and ${only.length - 8} more` : ""}.` : ""),
      async () => {
        const res = await api("/api/saves/delete", { method: "POST", body: { snapshot_id: name, dry_run: false, also_here: copied && document.getElementById("confirmExtraChk").checked } });
        showBanner(["The backup was deleted.", ...(res.warnings || [])].join(" "));
        await loadSnapshots();
        confirmDlg.addEventListener("close", () => document.getElementById("yourBackupsTitle").focus(), { once: true });
      }, copied ? "Also delete the copy on this computer" : "");
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

function autoKeepText(s) {
  const why = s.reason === "mods" ? "before a mod change" : "";
  const keep = s.forever ? "kept forever" : s.keep_until ? `kept until ${fmtDay(s.keep_until)}` : "";
  const text = [why, keep].filter(Boolean).join(", ");
  return text ? `(${text})` : "";
}

async function loadSnapshots(quiet = false) {
  gameFactsAt = 0; // the list of games says which saves are backed up
  if (getCapState("saves") !== "ready") return;
  const asked = savesOf;
  try {
    const res = await api("/api/saves/snapshots");
    if (asked !== savesOf) return;
    const snaps = res.snapshots || [];
    lastBackups = res.last_backups || null;
    backupsInfo = res;
    showLastBackups();
    renderCopyRow();
    renderNextSteps();
    const copyState = res.copies ? res.copies.state : null;
    document.getElementById("copyColumn").hidden = !copyState;
    document.getElementById("snapshotsBody").innerHTML = snaps.map((s) => {
      const isZip = String(s.snapshot_id || "").toLowerCase().endsWith(".zip");
      const dlBtn = isZip
        ? `<button class="btn compact" type="button" data-dl-snap="${esc(s.snapshot_id)}">Download</button>`
        : "";
      const restBtn = `<button class="btn compact" type="button" data-restore-snap="${esc(s.snapshot_id)}" data-restore-when="${esc(fmtLocalTime(s.created_at))}">Restore</button>`;
      const kind = BACKUP_KINDS[s.kind] || s.kind;
      const delBtn = s.kind === "ludusavi" ? "" : `<button class="btn compact" type="button" data-delete-snap="${esc(s.snapshot_id)}" data-delete-what="${esc(kind)}" data-delete-when="${esc(fmtLocalTime(s.created_at))}">Delete</button>`;
      const names = s.games || [];
      return `<tr>
        <td title="${esc(s.snapshot_id)}"><strong>${esc(BACKUP_KINDS[s.kind] || s.kind)}</strong>${s.kind === "automatic" ? ` <span class="muted">${esc(autoKeepText(s))}</span>` : ""}<br><span class="muted" style="font-size:0.8rem;">${esc(names.slice(0, 3).map(saveTitle).join(", "))}${names.length > 3 ? ` and ${names.length - 3} more` : ""}</span></td>
        <td>${esc(fmtLocalTime(s.created_at))}</td>
        <td>${esc(s.game_count)} ${Number(s.game_count) === 1 ? "game" : "games"} · ${esc(s.file_count)} files</td>
        <td>${fmtGib(s.size_bytes)}</td>
        ${copyState ? `<td>${COPY_WORDS[copyState[s.snapshot_id]] || "No"}</td>` : ""}
        <td><div class="row">${restBtn}${dlBtn}${s.kind === "automatic" ? `<button class="btn compact" type="button" data-keep-snap="${esc(s.snapshot_id)}" data-keep="${s.forever ? "" : "1"}">${s.forever ? "Don't Keep Forever" : "Keep Forever"}</button>` : ""}${delBtn}</div></td>
      </tr>`;
    }).join("") || '<tr><td colspan="6" class="muted">No backups yet. Choose your games above to make the first one.</td></tr>';
    return true;
  } catch (err) {
    if (!quiet) showBanner(err.message, true);
  }
}

document.getElementById("refreshSnapshotsBtn").addEventListener("click", () => turn("refreshSnapshotsBtn", loadSnapshots));

/* Restoring: nothing is ticked at first, because a restore replaces newer saves. */
const restoreDlg = document.getElementById("restoreDialog");
let restoreInfo = null;

async function openRestore(snapId, when) {
  const prev = await api("/api/saves/restore", { method: "POST", body: { snapshot_id: snapId, dry_run: true } });
  const games = new Map();
  for (const t of prev.targets || []) {
    const g = games.get(t.label) || { files: 0, places: [] };
    g.files += Number(t.files || 0);
    g.places.push(t.target_path);
    games.set(t.label, g);
  }
  restoreInfo = { snapId, games, picked: new Set(games.size === 1 ? games.keys() : []), busy: false };
  document.getElementById("restoreIntro").textContent = `Tick the games to put back to how they were on ${when}. Newer saves of those games are replaced, but a copy of them is kept first, so you can go back.`;
  const notes = document.getElementById("restoreNotes");
  notes.textContent = resultNotes(prev).trim();
  notes.hidden = !notes.textContent;
  const search = document.getElementById("restoreSearchInput");
  search.value = "";
  search.hidden = games.size < 8;
  renderRestore();
  restoreDlg.showModal();
  const modsEl = document.getElementById("restoreMods");
  modsEl.hidden = true;
  const snap = ((backupsInfo && backupsInfo.snapshots) || []).find((s) => s.snapshot_id === snapId);
  if (!snap || !Array.isArray(snap.mods)) return;
  // Only a hint, so a restore does not wait for it.
  const { changed } = await api("/api/saves/auto/mods", { method: "POST", body: { snapshot_id: snapId } }).catch(() => ({}));
  if (!changed || !restoreInfo || restoreInfo.snapId !== snapId) return;
  const parts = [["Not on now", changed.missing], ["New since then", changed.added], ["Another version now", changed.other_version]].filter(([, list]) => list.length);
  modsEl.textContent = `Your mods have changed since this backup. ${parts.map(([what, list]) => `${what}: ${names3(list)}.`).join(" ")} A save may need the mods it was made with.`;
  modsEl.hidden = !parts.length;
}

function renderRestore() {
  const { games, picked, busy } = restoreInfo;
  const q = document.getElementById("restoreSearchInput").value.trim().toLowerCase();
  document.getElementById("restoreList").innerHTML = [...games].filter(([name]) => saveTitle(name).toLowerCase().includes(q)).map(([name, g]) =>
    `<div class="save-item"><label class="save-row" style="grid-template-columns:auto minmax(0,1fr) auto;" title="${esc(g.places.join("\n"))}"><span class="with-cover"><input type="checkbox" data-restore-game="${esc(name)}"${picked.has(name) ? " checked" : ""}${busy ? " disabled" : ""}>${coverBox({ ...gameByName(name), name: saveTitle(name) })}</span><span class="save-name">${esc(saveTitle(name))}</span><span class="save-num">${g.files} ${g.files === 1 ? "file" : "files"}</span></label></div>`
  ).join("") || '<p class="muted" style="padding:14px;margin:0;">No games match.</p>';
  showCovers();
  updateRestoreButtons();
}

function updateRestoreButtons() {
  const { picked, busy } = restoreInfo;
  const go = document.getElementById("restoreGoBtn");
  go.textContent = busy ? "Restoring..." : picked.size ? `Restore ${picked.size} ${picked.size === 1 ? "Game" : "Games"}` : "Restore";
  go.disabled = busy || !picked.size;
  document.getElementById("restoreCancelBtn").disabled = busy;
  document.getElementById("restoreBusy").hidden = !busy;
}

document.getElementById("restoreSearchInput").addEventListener("input", renderRestore);
document.getElementById("restoreList").addEventListener("change", (e) => {
  const name = e.target.dataset.restoreGame;
  if (e.target.checked) restoreInfo.picked.add(name); else restoreInfo.picked.delete(name);
  updateRestoreButtons();
});
document.getElementById("restoreCancelBtn").addEventListener("click", () => restoreDlg.close());
restoreDlg.addEventListener("cancel", (e) => { if (restoreInfo.busy) e.preventDefault(); });
document.getElementById("restoreGoBtn").addEventListener("click", async () => {
  restoreInfo.busy = true;
  renderRestore();
  const names = [...restoreInfo.picked];
  try {
    const out = await api("/api/saves/restore", { method: "POST", body: { snapshot_id: restoreInfo.snapId, games: names, dry_run: false } });
    const removed = (out.removed_files || []).length;
    showResult(`${names.length === 1 ? saveTitle(names[0]) : `${names.length} games`} restored (${out.restored_files} files). Your earlier saves are in the list below as "Safety copy from before a restore".` + (removed ? ` Removed ${removed} file(s) that the earlier restore had added.` : ""), out);
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    restoreInfo.busy = false;
    restoreDlg.close();
    await loadSnapshots();
  }
});

document.getElementById("snapshotsBody").addEventListener("click", async (e) => {
  const restBtn = e.target.closest("button[data-restore-snap]");
  if (restBtn) {
    restBtn.disabled = true;
    restBtn.textContent = "Opening...";
    try {
      await openRestore(restBtn.dataset.restoreSnap, restBtn.dataset.restoreWhen);
    } catch (err) {
      showBanner(err.message, true);
    } finally {
      restBtn.disabled = false;
      restBtn.textContent = "Restore";
    }
    return;
  }
  const delBtn = e.target.closest("button[data-delete-snap]");
  if (delBtn) { await deleteBackup(delBtn); return; }
  const keepBtn = e.target.closest("button[data-keep-snap]");
  if (keepBtn) {
    keepBtn.disabled = true;
    try {
      await api("/api/saves/auto/keep", { method: "POST", body: { snapshot_id: keepBtn.dataset.keepSnap, forever: Boolean(keepBtn.dataset.keep) } });
      await loadSnapshots();
    } catch (err) {
      showBanner(err.message, true);
      keepBtn.disabled = false;
    }
    return;
  }
  const dlBtn = e.target.closest("button[data-dl-snap]");
  if (dlBtn) {
    fetchFromHandheld(dlBtn, "snapshot", "save_backups", dlBtn.dataset.dlSnap, dlBtn.dataset.dlSnap);
  }
});

document.getElementById("cloudSyncCheckBtn").addEventListener("click", async () => {
  const btn = document.getElementById("cloudSyncCheckBtn");
  btn.disabled = true;
  try {
    const res = await api("/api/saves/cloud-check");
    const sc = res.steam_cloud || {};
    const xc = res.xbox_cloud || {};
    const adv = (res.advisories || []).map((a) => `<div class="pill warn">${esc(a)}</div>`).join("");
    document.getElementById("cloudSyncBox").innerHTML =
      `<div>Steam Cloud: <strong>${sc.all_synced ? "Everything is uploaded" : (Number(sc.pending_count) === 1 ? "1 file is still uploading" : `${Number(sc.pending_count || 0)} files are still uploading`)}</strong></div>` +
      `<div>Xbox save service: <strong>${esc(xc.gaming_services_state || "Unknown")}</strong></div>` + adv;
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

/* --- Mods Workspace, Optional Nexus Card & Multi-Step FOMOD Wizard --- */
function getSelectedGameObj() {
  return ((stateCache && stateCache.games) || []).find((g) => String(g.id || g.name) === selectedModGameId) || null;
}

function modBody(g, extra) {
  return { game_id: g.id || "", game_name: g.name, install_dir: g.install_dir || "", adapter: g.adapter || "generic", ...extra };
}

const TRASH_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13M10 11v5M14 11v5"/></svg>';

function renderInstalledMods() {
  const on = installedMods.filter((m) => m.enabled).length;
  document.getElementById("modCountLabel").textContent = installedMods.length ? `(${installedMods.length})` : "";
  const filterEl = document.getElementById("modFilterInput");
  filterEl.hidden = installedMods.length < 8;
  const q = filterEl.hidden ? "" : (filterEl.value || "").trim().toLowerCase();
  const shown = installedMods.filter((m) => !q || String(m.name).toLowerCase().includes(q));
  const box = document.getElementById("installedModsBody");
  const g = getSelectedGameObj();
  const isOther = Boolean(g) && !hasKnownModTool(g);
  if (!installedMods.length && isOther && g.mod_rules) {
    box.innerHTML = `<div class="mods-empty" style="text-align:start;">
      <h3>How mods work for ${esc(g.name)}</h3>
      ${ruleSteps(g.mod_rules)}
      <div class="row" style="margin-block-start:12px;">${g.mod_rules.can_add ? '<button class="btn primary" type="button" data-mod-add>Add Mod</button>' : ""}<button class="btn" type="button" data-mod-goto="find">Find Mods</button><button class="btn" type="button" data-guide-edit>Change This Guide</button></div>
    </div>`;
    return;
  }
  if (!installedMods.length && isOther) {
    box.innerHTML = `<div class="mods-empty">
      <h3>No mods installed</h3>
      <p class="muted">Download a mod and choose Add Mod, or drop the .zip or .7z file here. The app suggests folders of the game for its files, and you choose one. If a mod replaces files of the game, they come back when you turn it off.</p>
      <div class="row"><button class="btn primary" type="button" data-mod-add>Add Mod</button><button class="btn" type="button" data-mod-goto="find">Find Mods</button><button class="btn" type="button" data-guide-edit>Make a Guide</button></div>
    </div>`;
    return;
  }
  if (!installedMods.length) {
    box.innerHTML = `<div class="mods-empty">
      <h3>No mods installed</h3>
      <p class="muted">Drop a .zip or .7z file here, or choose Add Mod. You see what will change before anything is copied to the handheld.</p>
      <div class="row"><button class="btn primary" type="button" data-mod-add>Add Mod</button><button class="btn" type="button" data-mod-goto="guide">Read the Setup Guide</button></div>
    </div>`;
    return;
  }
  box.innerHTML = shown.map((m) => {
    const up = modUpdates.get(String(m.unique_id || "").toLowerCase()); // a folder is often named differently from its mod
    const details = [m.version ? `Version ${m.version}` : "", m.file_count ? countFiles(m.file_count) : "",
      m.placed ? (m.folder ? `In ${m.folder}` : "In the game's main folder") : "", m.problem || "", m.unfinished ? "A change was cut off. Use the switch to finish it" : ""].filter(Boolean).join(" · ");
    return `<div class="mod-row${m.enabled ? "" : " is-off"}">
      <input class="switch-input" type="checkbox" role="switch" data-mod-toggle="${esc(m.name)}" aria-label="${esc(m.name)}"${m.enabled ? " checked" : ""}>
      <div class="grow"><strong>${esc(m.name)}</strong>${details ? `<div class="muted">${esc(details)}</div>` : ""}</div>
      ${up ? `<a class="btn compact" href="${esc(safeHttpsUrl(up.suggested_update_url))}" target="_blank" rel="noopener">Get ${esc(up.suggested_update_version)}</a>` : ""}
      <button class="btn ghost icon-btn" type="button" data-mod-remove="${esc(m.name)}" aria-label="Remove ${esc(m.name)}" title="Remove">${TRASH_ICON}</button>
    </div>`;
  }).join("") + (shown.length
    ? `<div class="muted" style="padding:12px 4px 0;">${on} of ${installedMods.length} turned on. Changes take effect the next time you start the game.${isOther ? " The app cannot tell whether this game uses them, so check in the game." : ""}</div>`
    : `<div class="muted">No installed mods match.</div>`);
}

let installedModLoader = null;
function renderModLoaderNotice(g) {
  const box = document.getElementById("modLoaderNotice");
  const startLine = (installedModLoader && installedModLoader.installed && installedModLoader.start_line) || "";
  box.hidden = !installedModLoader || (installedModLoader.installed && !startLine);
  if (box.hidden) return;
  const name = esc(installedModLoader.name);
  if (startLine) {
    box.innerHTML = `<strong>One more step: Steam is not set to start ${esc(g.name)} with mods.</strong>
      <div style="margin:6px 0;">On the handheld, open Steam, right-click the game and choose Properties. Paste this line into Launch Options:</div>
      <div class="row-between"><code style="overflow-wrap:anywhere; user-select:all; flex:1 1 240px;">${esc(startLine)}</code><button class="btn compact" type="button">Copy</button></div>
      <div class="muted" style="margin-top:6px;">Already done? Steam saves it when it closes, so this note stays until then.</div>`;
    box.querySelector("button").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      try {
        await navigator.clipboard.writeText(startLine);
        btn.textContent = "Copied";
      } catch (_) {
        showBanner("Could not copy it. Select the line and copy it yourself.", true);
      }
    });
    return;
  }
  if (installedModLoader.page_url) { // a game from the archive
    if (!installedModLoader.needed_by_all && !installedMods.length) { box.hidden = true; return; } // the steps on the page say it
    box.innerHTML = `<div class="row-between"><div><strong>${installedModLoader.needed_by_all ? `Mods for ${esc(g.name)} need ${name}.` : `Some mods for ${esc(g.name)} need ${name}.`}</strong> It is not in the game's folder yet. ${installedModLoader.can_be_added ? "Download it, then choose Add Mod and pick the file." : "Its page says how to install it."} The page is on ${esc(hostOf(installedModLoader.page_url))}.</div>
      <a class="btn compact" href="${esc(safeHttpsUrl(installedModLoader.page_url))}" target="_blank" rel="noopener" title="${esc(hostOf(installedModLoader.page_url))}">Get ${name}</a></div>`;
    return;
  }
  const isOff = installedMods.some((m) => !m.enabled && m.name === installedModLoader.name);
  const stuck = installedModLoader.steam_wants_it
    ? ` Steam is still set to start the game with it, so the game may not start. ${isOff ? "Turn it on again" : `Get ${name}`}, or clear Launch Options in the game's Properties in Steam.` : "";
  if (isOff) {
    box.innerHTML = `<strong>${name} is turned off, so mods do nothing.</strong>${stuck}`;
    return;
  }
  box.innerHTML = `<div class="row-between"><div><strong>${esc(g.name)} needs ${name} first.</strong> Mods do nothing without it, and it is not in the game's folder yet.${stuck}</div>
    <button class="btn compact" type="button">Get ${name}</button></div>`;
  box.querySelector("button").addEventListener("click", () => { showModView("find"); searchModCatalog(true); });
}

async function loadInstalledModsForSelected() {
  loadGuideStatus();
  const g = getSelectedGameObj();
  if (!g) return;
  const gid = selectedModGameId;
  const body = document.getElementById("installedModsBody");
  if (stateCache && stateCache.is_offline_cache) {
    body.innerHTML = `<div class="mods-empty"><p class="muted">${stateCache.is_connecting ? "Connecting to the handheld..." : "Wake the handheld and choose Refresh to see its mods."}</p></div>`;
    return;
  }
  if (!installedMods.length) body.innerHTML = waiting("Reading the installed mods...", 6);
  try {
    const qs = `game_id=${encodeURIComponent(g.id || "")}&install_dir=${encodeURIComponent(g.install_dir || "")}&adapter=${encodeURIComponent(g.adapter || "generic")}&game=${encodeURIComponent(g.name || "")}&steam=${encodeURIComponent(g.store === "steam" ? g.id : "")}`;
    const res = await api(`/api/mods/installed?${qs}`);
    if (gid !== selectedModGameId) return;
    installedMods = res.mods || [];
    installedModDir = res.mod_dir || "";
    installedModLoader = res.loader || null;
    renderModLoaderNotice(g);
    document.getElementById("vortexNotice").hidden = !res.vortex;
    if (activeModView === "find") { // the rows say what is installed
      if (catalogShownFor === gid) renderCatalog();
      else searchModCatalog();
    }
    document.getElementById("selectedModGameMeta").textContent = (hasKnownModTool(g) ? installedModDir : "") || g.install_dir || "";
    renderInstalledMods();
  } catch (err) {
    if (gid !== selectedModGameId) return;
    document.getElementById("installedModsBody").innerHTML = `<div class="mods-empty"><h3>Could not read the installed mods</h3><p class="muted">${esc(err.message)}</p><button class="btn" type="button" data-mod-retry>Try Again</button></div>`;
  }
}

function showModView(view) {
  activeModView = view;
  document.querySelectorAll("#modViewButtons button[data-mod-view]").forEach((b) => {
    b.setAttribute("aria-current", b.dataset.modView === view ? "true" : "false");
  });
  ["installed", "find", "history", "guide"].forEach((name) => {
    document.getElementById("modView-" + name).hidden = name !== view;
  });
  if (!getSelectedGameObj()) return;
  if (view === "find") searchModCatalog();
  else if (view === "history") loadModProfilesAndRollbacks();
  else if (view === "guide") renderModGuides();
  loadInstalledModsForSelected();
}

document.getElementById("modViewButtons").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-mod-view]");
  if (btn) showModView(btn.dataset.modView);
});
document.getElementById("modFilterInput").addEventListener("input", renderInstalledMods);
document.addEventListener("click", (e) => {
  const menu = document.getElementById("modGameMenu");
  if (menu.open && (!menu.contains(e.target) || e.target.closest(".menu-items button"))) menu.open = false;
});
document.getElementById("modGameMenu").addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  e.currentTarget.open = false;
  e.currentTarget.querySelector("summary").focus();
});

document.getElementById("modGameSearchInput").addEventListener("input", renderModsSidebar);

document.getElementById("modGamesSidebar").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-select-mod-game]");
  if (!btn) return;
  selectedModGameId = btn.dataset.selectModGame;
  document.getElementById("patchGuardBox").hidden = true;
  document.getElementById("modLoaderNotice").hidden = true;
  document.getElementById("vortexNotice").hidden = true;
  installedModLoader = null;
  document.getElementById("catalogQueryInput").value = "";
  const sel = getSelectedGameObj();
  const domInp = document.getElementById("nexusDomainInput");
  if (domInp && sel) domInp.value = inferNexusDomainForGame(sel);
  modUpdates = new Map();
  installedMods = [];
  document.getElementById("modFilterInput").value = "";
  document.getElementById("modCountLabel").textContent = "";
  document.getElementById("installedModsBody").innerHTML = waiting("Loading mods...", 6);
  document.getElementById("catalogQueryInput").value = "";
  renderModsSidebar();
  showModView(activeModView);
});

document.getElementById("hideSelectedGameBtn").addEventListener("click", async () => {
  const g = getSelectedGameObj();
  if (!g) return;
  const btn = document.getElementById("hideSelectedGameBtn");
  btn.disabled = true;
  try {
    await api("/api/mods/exclude", { method: "POST", body: { name: g.name } });
    selectedModGameId = "";
    await refreshAll(true);
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("excludedList").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-unexclude-name], button[data-check-again]");
  if (!btn) return;
  btn.disabled = true;
  if ("checkAgain" in btn.dataset) {
    await refreshAll(true);
    btn.disabled = false;
    return;
  }
  try {
    await api("/api/mods/unexclude", { method: "POST", body: { name: btn.dataset.unexcludeName } });
    await refreshAll(true);
  } catch (err) {
    showBanner(err.message, true);
    btn.disabled = false;
  }
});

const customGameDlg = document.getElementById("customGameDialog");
customGameDlg.addEventListener("close", () => { customGameDlg.returnValue = ""; });
document.getElementById("openCustomGameBtn").addEventListener("click", () => customGameDlg.showModal());
document.getElementById("saveCustomGameBtn").addEventListener("click", async () => {
  const btn = document.getElementById("saveCustomGameBtn");
  btn.disabled = true;
  try {
    const name = document.getElementById("customGameNameInput").value;
    const install_dir = document.getElementById("customGameDirInput").value;
    const adapter = document.getElementById("customGameAdapterSelect").value;
    if (getCapState("mods") !== "ready") {
      await executeCapabilitySetup("mods", "locate_custom_game_dir", { name, install_dir, adapter });
    } else {
      await api("/api/mods/custom-add", {
        method: "POST",
        body: { name, install_dir, adapter },
      });
      await refreshAll(true);
    }
    customGameDlg.close();
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("toggleNxmBridgeBtn").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const unregister = btn.dataset.nxmRegistered === "1";
  await executeCapabilitySetup("mods", "register_nxm_bridge", { unregister }, btn).catch(() => {});
});

async function saveNexusKeyFromInput(inputId) {
  const inp = document.getElementById(inputId);
  const val = (inp ? inp.value : "").trim();
  if (!val) { showBanner("Paste a personal API key first, or click Clear Key.", true); return; }
  try {
    await api("/api/config", { method: "POST", body: { nexus_api_key: val } });
    if (inp) inp.value = "";
    showBanner("Saved personal Nexus API key locally.");
    await refreshAll(true);
  } catch (err) {
    showBanner(err.message, true);
  }
}

async function clearStoredNexusKey(btn) {
  if (btn) btn.disabled = true;
  try {
    await api("/api/config", { method: "POST", body: { clear_nexus_key: true } });
    document.getElementById("settingsNexusKeyInput").value = "";
    document.getElementById("modsNexusKeyInput").value = "";
    showBanner("Cleared personal Nexus API key.");
    await refreshAll(true);
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

document.getElementById("modsSaveNexusKeyBtn").addEventListener("click", () => saveNexusKeyFromInput("modsNexusKeyInput"));
document.getElementById("modsClearNexusKeyBtn").addEventListener("click", (e) => clearStoredNexusKey(e.currentTarget));

document.getElementById("runNexusLookupBtn").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const rawLookup = document.getElementById("nexusLookupInput").value.trim();
  const domainFallback = document.getElementById("nexusDomainInput").value.trim().toLowerCase();
  const box = document.getElementById("nexusLookupResultBox");
  if (!rawLookup) { showBanner("Enter a Nexus Mod URL or numeric mod ID.", true); return; }
  btn.disabled = true;
  try {
    const lowLookup = rawLookup.toLowerCase();
    const isUrlLike = lowLookup.startsWith("https://")
      || lowLookup.startsWith("http://")
      || lowLookup.startsWith("nexusmods.com/")
      || lowLookup.startsWith("www.nexusmods.com/")
      || /^[a-z0-9-]+\.nexusmods\.com\//.test(lowLookup);
    const normalizedUrl = (isUrlLike && !lowLookup.startsWith("http://") && !lowLookup.startsWith("https://"))
      ? `https://${rawLookup}`
      : rawLookup;
    const qs = isUrlLike
      ? `url=${encodeURIComponent(normalizedUrl)}`
      : `domain=${encodeURIComponent(domainFallback)}&mod_id=${encodeURIComponent(rawLookup)}`;
    const res = await api(`/api/mods/nexus-lookup?${qs}`);
    const m = res.mod || {};
    box.innerHTML = `<div class="card" style="padding:10px; background:var(--surface-2);">
      <div class="row-between"><strong>${esc(m.name || "Mod #" + m.mod_id)}</strong>${m.version ? `<span class="pill">${esc(m.version)}</span>` : ""}</div>
      <div class="muted" style="font-size:0.82rem;">By ${esc(m.author || "Unknown")} · ${esc(m.summary || "")}</div>
      <div style="margin-top:6px;"><a class="btn compact" href="${esc(safeHttpsUrl(m.mod_url))}" target="_blank" rel="noopener">Open on Nexus Mods</a></div>
    </div>`;
  } catch (err) {
    box.textContent = err.message;
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("installedModsBody").addEventListener("change", async (e) => {
  const g = getSelectedGameObj();
  const sw = e.target.closest("input[data-mod-toggle]");
  if (!sw || !g) return;
  sw.disabled = true;
  try {
    await changeMods("/api/mods/toggle", {
      method: "POST",
      body: modBody(g, { mod_name: sw.dataset.modToggle, action: sw.checked ? "enable" : "disable" }),
    });
  } catch (err) {
    showBanner(err.message, true);
  }
  // Always show what is really on the handheld, also after a failure.
  await loadInstalledModsForSelected();
  const again = [...document.querySelectorAll("#installedModsBody input[data-mod-toggle]")].find((el) => el.dataset.modToggle === sw.dataset.modToggle);
  if (again) again.focus();
});

document.getElementById("installedModsBody").addEventListener("click", (e) => {
  if (e.target.closest("[data-mod-add]")) { document.getElementById("modArchiveInput").click(); return; }
  if (e.target.closest("[data-mod-retry]")) { loadInstalledModsForSelected(); return; }
  const goto = e.target.closest("[data-mod-goto]");
  if (goto) { showModView(goto.dataset.modGoto); return; }
  const g = getSelectedGameObj();
  const rem = e.target.closest("button[data-mod-remove]");
  if (!g || !rem) return;
  const modName = rem.dataset.modRemove;
  openConfirm(
    `Remove ${modName}?`, "Remove",
    "Its files are backed up first. You can bring it back from Profiles & Undo.",
    async () => {
      await changeMods("/api/mods/toggle", { method: "POST", body: modBody(g, { mod_name: modName, action: "remove" }) });
      showBanner(`Removed ${modName}. You can undo this from Profiles & Undo.`);
      await loadInstalledModsForSelected();
    }
  );
});

const fomodDlg = document.getElementById("fomodDialog");
fomodDlg.addEventListener("close", () => { fomodDlg.returnValue = ""; });

function computeDefaultFomodGroupSelection(grp) {
  const plugins = (grp.plugins || []).filter((p) => p.type_descriptor !== "NotUsable");
  const isAll = grp.type === "SelectAll";
  if (isAll) return plugins.map((p) => p.name);
  const reqNames = plugins.filter((p) => p.type_descriptor === "Required").map((p) => p.name);
  const recNames = plugins.filter((p) => p.type_descriptor === "Recommended").map((p) => p.name);
  if (grp.type === "SelectExactlyOne") {
    const pick = reqNames[0] || recNames[0] || (plugins[0] && plugins[0].name);
    return pick ? [pick] : [];
  }
  if (grp.type === "SelectAtMostOne") {
    const pick = reqNames[0] || recNames[0];
    return pick ? [pick] : [];
  }
  if (grp.type === "SelectAtLeastOne") {
    const merged = Array.from(new Set([...reqNames, ...recNames]));
    if (merged.length > 0) return merged;
    return plugins[0] ? [plugins[0].name] : [];
  }
  return Array.from(new Set([...reqNames, ...recNames]));
}

/* A step can depend on earlier answers. The app works these rules out again when it adds the mod (_condition_met). */
function fomodMet(rule, flags) {
  if (typeof rule === "boolean") return rule;
  const [kind, ...parts] = rule;
  if (kind === "flag") return (flags[parts[0]] || "") === parts[1];
  return kind === "or" && parts.length ? parts.some((p) => fomodMet(p, flags)) : parts.every((p) => fomodMet(p, flags));
}

function fomodFlagsBefore(index) {
  const flags = {};
  fomodSession.fomod.steps.slice(0, index).forEach((step, i) => {
    if (!fomodMet(step.visible, flags)) return;
    const chosen = {};
    step.groups.forEach((g, gIdx) => g.plugins.forEach((p) => {
      if ((fomodSession.selections[`${i}:${gIdx}`] || []).includes(p.name)) p.condition_flags.forEach((f) => { chosen[f.name] = f.value; });
    }));
    Object.assign(flags, chosen);
  });
  return flags;
}

/* The next step to show from here, or -1. direction is 1 or -1. */
function nextFomodStep(from, direction) {
  const steps = fomodSession.fomod.steps;
  for (let i = from + direction; i >= 0 && i < steps.length; i += direction) {
    if (fomodMet(steps[i].visible, fomodFlagsBefore(i))) return i;
  }
  return -1;
}

function fomodGroupsNow() {
  const flags = fomodFlagsBefore(fomodSession.stepIndex);
  return fomodSession.fomod.steps[fomodSession.stepIndex].groups.map((g) => ({ ...g, plugins: g.plugins.map((p) => {
    const rule = p.type_rules.find((r) => fomodMet(r.when, flags));
    return rule ? { ...p, type_descriptor: rule.type } : p;
  }) }));
}

const FOMOD_HINTS = { SelectExactlyOne: "Choose one", SelectAtMostOne: "Choose one, or none", SelectAtLeastOne: "Choose at least one", SelectAny: "Choose any you like", SelectAll: "All of these are added" };
const FOMOD_TYPES = { Required: "Needed", Recommended: "Recommended", NotUsable: "Does not fit your other choices" };

/* The last button depends on what is chosen here, because that can add or skip a step. */
function labelFomodButton() {
  document.getElementById("fomodNextInstallBtn").textContent = nextFomodStep(fomodSession.stepIndex, 1) >= 0 ? "Next Step" : fomodSession.choosesFolder ? "Choose Folder" : "Add Mod";
}

function renderFomodStep() {
  if (!fomodSession) return;
  const step = fomodSession.fomod.steps[fomodSession.stepIndex];
  const groups = fomodGroupsNow();
  let count = 1;
  for (let i = nextFomodStep(fomodSession.stepIndex, -1); i >= 0; i = nextFomodStep(i, -1)) count += 1;
  document.getElementById("fomodDialogTitle").textContent = fomodSession.fomod.module_name || "Choose Mod Options";
  document.getElementById("fomodStepIndicator").textContent = `Step ${count}: ${step.name}`;
  document.getElementById("fomodPrevBtn").disabled = count === 1;

  document.getElementById("fomodGroupsContainer").innerHTML = groups.map((grp, gIdx) => {
    const key = `${fomodSession.stepIndex}:${gIdx}`;
    if (!(key in fomodSession.selections)) {
      fomodSession.selections[key] = computeDefaultFomodGroupSelection(grp);
    }
    const usable = grp.plugins.filter((p) => p.type_descriptor !== "NotUsable").map((p) => p.name);
    let saved = fomodSession.selections[key].filter((name) => usable.includes(name));
    if (!saved.length && grp.type === "SelectExactlyOne") saved = computeDefaultFomodGroupSelection(grp);
    const isSingle = grp.type === "SelectExactlyOne" || grp.type === "SelectAtMostOne";
    const isAtMostOne = grp.type === "SelectAtMostOne";
    const isAll = grp.type === "SelectAll";
    const hasRequired = isAll || (grp.plugins || []).some((p) => p.type_descriptor === "Required");
    const noneOptionHtml = (isAtMostOne && !hasRequired)
      ? `<label class="check-label" style="align-items:flex-start;">
        <input type="radio" name="fomod_${key}" value="" ${saved.length === 0 ? "checked" : ""} data-fomod-key="${esc(key)}">
        <span><strong>None</strong></span>
      </label>`
      : "";
    const pluginsHtml = (grp.plugins || []).map((plg) => {
      const req = isAll || plg.type_descriptor === "Required";
      const checked = req || saved.includes(plg.name);
      const type = FOMOD_TYPES[plg.type_descriptor];
      const inputType = isSingle ? "radio" : "checkbox";
      return `<label class="check-label" style="align-items:flex-start;">
        <input type="${inputType}" name="fomod_${key}" value="${esc(plg.name)}" ${checked ? "checked" : ""} ${req || plg.type_descriptor === "NotUsable" ? "disabled" : ""} data-fomod-key="${esc(key)}">
        <span><strong>${esc(plg.name)}</strong>${type ? ` <span class="pill" style="font-size:0.75rem;">${type}</span>` : ""}${plg.description ? `<br><span class="muted">${esc(plg.description)}</span>` : ""}</span>
      </label>`;
    }).join("");
    return `<div class="card" style="padding:12px; background:var(--surface-2);"><strong>${esc(grp.name)}</strong> <span class="muted">${FOMOD_HINTS[grp.type] || ""}</span><div class="stack" style="margin-top:8px;">${noneOptionHtml}${pluginsHtml}</div></div>`;
  }).join("");
  collectCurrentFomodStepSelections();
  labelFomodButton();
}
document.getElementById("fomodGroupsContainer").addEventListener("change", () => { collectCurrentFomodStepSelections(); labelFomodButton(); });

function collectCurrentFomodStepSelections() {
  if (!fomodSession) return;
  const steps = fomodSession.fomod.steps || [];
  const step = steps[fomodSession.stepIndex];
  if (!step) return;
  (step.groups || []).forEach((_grp, gIdx) => {
    const key = `${fomodSession.stepIndex}:${gIdx}`;
    const inputs = Array.from(document.querySelectorAll(`input[data-fomod-key="${key}"]`));
    fomodSession.selections[key] = inputs.filter((inp) => inp.checked && inp.value !== "").map((inp) => inp.value);
  });
}

function validateCurrentFomodStepSelections() {
  if (!fomodSession) return true;
  const groups = fomodGroupsNow();
  for (let gIdx = 0; gIdx < groups.length; gIdx++) {
    const grp = groups[gIdx];
    if (!grp.plugins.some((p) => p.type_descriptor !== "NotUsable")) continue;
    const key = `${fomodSession.stepIndex}:${gIdx}`;
    const chosen = fomodSession.selections[key] || [];
    if (grp.type === "SelectAtLeastOne" && chosen.length < 1) {
      showBanner(`Choose at least one option under "${grp.name}".`, true);
      return false;
    }
    if (grp.type === "SelectExactlyOne" && chosen.length !== 1) {
      showBanner(`Choose an option under "${grp.name}".`, true);
      return false;
    }
  }
  return true;
}

document.getElementById("fomodPrevBtn").addEventListener("click", () => {
  if (!fomodSession) return;
  collectCurrentFomodStepSelections();
  const before = nextFomodStep(fomodSession.stepIndex, -1);
  if (before < 0) return;
  fomodSession.stepIndex = before;
  renderFomodStep();
});

document.getElementById("fomodNextInstallBtn").addEventListener("click", async () => {
  if (!fomodSession) return;
  collectCurrentFomodStepSelections();
  if (!validateCurrentFomodStepSelections()) return;
  const after = nextFomodStep(fomodSession.stepIndex, 1);
  if (after >= 0) {
    fomodSession.stepIndex = after;
    renderFomodStep();
    return;
  }
  const btn = document.getElementById("fomodNextInstallBtn");
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner" aria-hidden="true"></span><span>${fomodSession.choosesFolder ? "Looking..." : "Adding..."}</span>`;
  try {
    const { afterInstall } = fomodSession;
    if (fomodSession.choosesFolder) {
      const { game, selections, stage_id } = fomodSession;
      const found = await api("/api/mods/places", { method: "POST", body: modBody(game, { stage_id, fomod_selections: selections }) });
      fomodDlg.close();
      fomodSession = null;
      openPlaceDialog({ ...found, stage_id }, game, selections, afterInstall);
      return;
    }
    const res = await changeMods("/api/mods/install-staged", {
      method: "POST",
      body: {
        stage_id: fomodSession.stage_id,
        game_id: fomodSession.game.id || "",
        game_name: fomodSession.game.name,
        install_dir: fomodSession.game.install_dir || "",
        adapter: fomodSession.game.adapter || "generic",
        fomod_selections: fomodSession.selections,
        dry_run: false,
      },
    });
    fomodDlg.close();
    fomodSession = null;
    showResult(`Added ${res.mod_name} (${countFiles(res.installed_files)}).`, res);
    await afterInstall();
    await loadInstalledModsForSelected();
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
    if (fomodSession) labelFomodButton();
  }
});

document.getElementById("uploadModArchiveBtn").addEventListener("click", () => document.getElementById("modArchiveInput").click());
document.getElementById("modArchiveInput").addEventListener("change", (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = "";
  addModArchive(file);
});

const modsMain = document.getElementById("modsMain");
const isFileDrag = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
modsMain.addEventListener("dragover", (e) => {
  if (!isFileDrag(e) || !getSelectedGameObj()) return;
  e.preventDefault();
  modsMain.classList.add("is-dropping");
});
modsMain.addEventListener("dragleave", (e) => {
  if (!modsMain.contains(e.relatedTarget)) modsMain.classList.remove("is-dropping");
});
modsMain.addEventListener("drop", (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault();
  modsMain.classList.remove("is-dropping");
  addModArchive(e.dataTransfer.files[0]);
});

async function addModArchive(file) {
  const g = getSelectedGameObj();
  const btn = document.getElementById("uploadModArchiveBtn");
  if (!g || !file || btn.disabled) return;
  if (!/\.(zip|7z)$/i.test(file.name)) { showBanner("Choose a .zip or .7z file. Unpack any other kind on this computer first, then make a .zip of the folder.", true); return; }
  btn.textContent = "Checking File...";
  btn.disabled = true;
  try {
    const res = await askApp("/api/mods/stage", {
      method: "POST",
      headers: {
        "X-Ally-Token": TOKEN,
        "X-File-Name": encodeURIComponent(file.name),
        "X-Game-Id": encodeURIComponent(g.id || ""),
        "X-Game-Name": encodeURIComponent(g.name),
        "X-Install-Dir": encodeURIComponent(g.install_dir || ""),
        "X-Adapter": encodeURIComponent(g.adapter || "generic"),
        "Content-Type": "application/octet-stream",
      },
      body: file,
    });
    const staged = await res.json();
    if (!res.ok) throw new Error(staged.error || `Something went wrong in the app (error ${res.status}). Try again.`);
    reviewStagedMod(staged, g);
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Add Mod";
  }
}

/* A game the app has no rules for: the person chooses the folder, and sees where each file would go. */
const placeDlg = document.getElementById("placeDialog");
let placeSession = null; // { staged, game, selections, afterInstall, asked, timer }

function openPlaceDialog(staged, game, selections, afterInstall) {
  placeSession = { staged, game, selections, afterInstall, asked: 0, timer: 0 };
  document.getElementById("placeTitle").textContent = `Add ${staged.mod_name} to ${game.name}`;
  document.getElementById("placeIntro").textContent = staged.has_rules
    ? "The first folder is where this kind of mod usually goes. It comes from a community guide and may be different on your handheld. If the mod's own page says something else, choose that."
    : "The app does not know how mods work for this game. The mod's own page says which folder its files belong in.";
  const row = (value, title, why, checked, extra = "") => `<label><input type="radio" name="placeFolder" value="${value}"${checked ? " checked" : ""}>
    <span><strong>${title}</strong>${why ? `<span class="muted" style="display:block;">${why}</span>` : ""}${extra}</span></label>`;
  const options = staged.suggestions.map((s, i) => row(i, s.folder ? esc(s.folder) : "The game's main folder", esc(s.why) + (s.exists ? "" : " It will be made."), i === 0));
  options.push(row("other", "Another folder", "", !options.length,
    `<input id="placeOtherInput" type="text" list="placeFolders" autocomplete="off" spellcheck="false" aria-label="Another folder in the game's folder" placeholder="${esc(staged.folders.find((f) => f.includes("/")) || staged.folders[0] || "Data")}">
     <datalist id="placeFolders">${staged.folders.map((f) => `<option value="${esc(f)}"></option>`).join("")}</datalist>
     <span class="muted" style="display:block; margin-block-start:4px;">Type to search. Leave it empty for the game's main folder.</span>`));
  document.getElementById("placeChoices").innerHTML = `<legend>Where do its files go?</legend>${options.join("")}`;
  document.getElementById("placeOwnText").textContent = `Keep them together in a folder named ${staged.own_folder_name}`;
  document.getElementById("placeOwnChk").checked = Boolean((staged.suggestions[0] || {}).own_folder);
  document.getElementById("placeNotes").innerHTML = staged.notes.map((n) => `<div class="banner">${esc(n)}</div>`).join("");
  document.getElementById("placeRisk").hidden = !staged.known_anti_cheat;
  document.getElementById("placeRiskChk").checked = false;
  document.getElementById("placeRiskText").textContent = `${game.name} is known to use anti-cheat protection. Mods can get your account banned. I want to add it anyway.`;
  placeDlg.showModal();
  previewPlace();
}

function placeBody(extra) {
  const { staged, game, selections } = placeSession;
  const chosen = document.querySelector('input[name="placeFolder"]:checked').value;
  return modBody(game, {
    stage_id: staged.stage_id, fomod_selections: selections,
    folder: chosen === "other" ? document.getElementById("placeOtherInput").value.trim() : staged.suggestions[Number(chosen)].folder,
    own_folder: document.getElementById("placeOwnChk").checked, accept_anti_cheat: document.getElementById("placeRiskChk").checked, ...extra,
  });
}

/* Add Mod stays off until the preview on screen belongs to what is chosen. */
function previewPlace(wait = 0) {
  if (!placeSession) return;
  const session = placeSession;
  const asked = ++session.asked;
  const box = document.getElementById("placePreview");
  const addBtn = document.getElementById("placeAddBtn");
  addBtn.disabled = true;
  clearTimeout(session.timer);
  session.timer = setTimeout(async () => {
    box.innerHTML = '<span class="muted">Checking...</span>';
    let plan;
    try {
      plan = await api("/api/mods/install-staged", { method: "POST", body: placeBody({ dry_run: true }) });
    } catch (err) {
      if (session === placeSession && asked === session.asked) box.innerHTML = `<strong>${esc(err.message)}</strong>`;
      return;
    }
    if (session !== placeSession || asked !== session.asked) return;
    const few = (list) => list.slice(0, 4).map((f) => `<div><code>${esc(f)}</code></div>`).join("") + (list.length > 4 ? `<div class="muted">and ${(list.length - 4).toLocaleString()} more</div>` : "");
    const swapped = plan.replaced_files;
    box.innerHTML = `<div><strong>${countFiles(plan.file_count)} (${fmtGib(plan.total_bytes)})</strong>${plan.updates ? ", in place of the version you have" : ""}</div>${few(plan.planned_files)}
      <div style="margin-block-start:8px;">${swapped.length
        ? `<strong>Replaces ${countFiles(swapped.length)} of the game.</strong> They come back when you turn the mod off or remove it, unless the game has changed them since.${few(swapped)}`
        : "Replaces none of the game's files."}</div>
      <div class="muted" style="margin-block-start:8px;">In the wrong folder, a mod usually does nothing, but it can also stop the game from starting. If that happens, turn the mod off here.</div>`;
    addBtn.disabled = session.staged.known_anti_cheat && !document.getElementById("placeRiskChk").checked;
  }, wait);
}

document.getElementById("placeForm").addEventListener("input", (e) => {
  if (!placeSession) return;
  if (e.target.id === "placeOtherInput") document.querySelector('input[name="placeFolder"][value="other"]').checked = true;
  if (e.target.name === "placeFolder" && e.target.value !== "other") {
    document.getElementById("placeOwnChk").checked = Boolean(placeSession.staged.suggestions[Number(e.target.value)].own_folder);
  }
  previewPlace(e.target.type === "text" ? 400 : 0);
});
document.getElementById("placeCancelBtn").addEventListener("click", () => placeDlg.close());
placeDlg.addEventListener("close", () => { placeSession = null; });
document.getElementById("placeForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.getElementById("placeAddBtn");
  if (!placeSession || btn.disabled) return;
  const { afterInstall } = placeSession;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner" aria-hidden="true"></span><span>Adding...</span>';
  try {
    const out = await changeMods("/api/mods/install-staged", { method: "POST", body: placeBody({ dry_run: false }) });
    placeDlg.close();
    showResult(`Added ${out.mod_name} (${countFiles(out.installed_files)}). Start the game to check that it works.`, out);
    await afterInstall();
    await loadInstalledModsForSelected();
  } catch (err) {
    showBanner(err.message, true);
    previewPlace(); // turns the button on again if it can work
  } finally {
    btn.textContent = "Add Mod";
  }
});

/* Guides that people write. The form keeps what it has no field for, so that changing one line loses nothing else. */
const guideDlg = document.getElementById("guideDialog");
let guideSession = null; // { game, base }
const guideGame = (g) => ({ game: g.name, steam: g.store === "steam" ? String(g.id || "") : "", store: g.store || "" });
const guideField = (id) => document.getElementById(id);

function guidePlaceRow(p = {}) {
  const row = document.createElement("fieldset");
  row.className = "stack guide-place";
  row.innerHTML = `<div class="guide-pair">
      <label>Folder inside the game's folder <input type="text" data-place="folder" autocomplete="off" spellcheck="false" placeholder="Leave empty for the main folder"></label>
      <label>What goes there? <input type="text" data-place="what" autocomplete="off" placeholder="mods ending in .pak"></label>
    </div>
    <label class="check-row"><input type="checkbox" data-place="own_folder"> <span>Each mod needs a folder of its own in it</span></label>`;
  row.querySelector('[data-place="folder"]').value = p.folder || "";
  row.querySelector('[data-place="what"]').value = p.what || "";
  row.querySelector('[data-place="own_folder"]').checked = Boolean(p.own_folder);
  row.kept = p;
  document.getElementById("guidePlaces").append(row);
  document.getElementById("guideMorePlacesBtn").hidden = document.getElementById("guidePlaces").children.length >= 6;
  return row;
}

function showGuideFields() {
  const how = guideField("guideHow").value;
  document.querySelectorAll("[data-guide-for]").forEach((el) => { el.hidden = el.dataset.guideFor !== how; });
}

async function openGuideDialog() {
  const g = getSelectedGameObj();
  if (!g) return;
  try {
    const who = guideGame(g);
    const res = await api(`/api/mods/guide-form?game=${encodeURIComponent(who.game)}&steam=${encodeURIComponent(who.steam)}`);
    const base = res.guide || {};
    guideSession = { game: g, base };
    const tool = base.tool || {};
    const loader = base.loader || {};
    const placed = installedMods.find((m) => m.placed);
    guideField("guideTitle").textContent = `Guide for ${g.name}`;
    guideField("guideHow").value = base.copying_works === false ? "tool" : (base.places || []).length ? "inside" : base.outside ? "outside" : base.workshop ? "workshop" : "inside";
    document.getElementById("guidePlaces").innerHTML = "";
    ((base.places || []).length ? base.places : [placed ? { folder: placed.folder || "" } : {}]).forEach(guidePlaceRow);
    guideField("guideOutside").value = base.outside || "";
    guideField("guideToolName").value = tool.name || "";
    guideField("guideToolUrl").value = tool.url || "";
    guideField("guideLoaderName").value = loader.name || "";
    guideField("guideLoaderUrl").value = loader.url || "";
    guideField("guideLoaderAll").checked = loader.needed ? loader.needed === "all" : true;
    guideField("guideWorkshop").checked = Boolean(base.workshop);
    guideField("guideSteps").value = (base.steps || []).join("\n");
    guideField("guideOnline").value = base.online || "";
    guideField("guideSource").value = (base.sources || [])[0] || "";
    guideField("guideTried").checked = Boolean(base.tried);
    guideField("guideRemoveBtn").hidden = !res.own;
    guideField("guideProblems").hidden = true;
    guideField("guideMore").open = Boolean(loader.name || base.online || (base.steps || []).length || base.workshop);
    showGuideFields();
    guideDlg.showModal();
  } catch (err) {
    showBanner(err.message, true);
  }
}

function guideFromForm() {
  const { game, base } = guideSession;
  const text = (id) => guideField(id).value.trim();
  const how = guideField("guideHow").value;
  const who = guideGame(game);
  const guide = { format: 1, name: game.name, steam: (base.steam || []).length ? base.steam : (/^\d+$/.test(who.steam) ? [who.steam] : []) };
  // A guide can have both a folder and another place. What the choice above hides stays, unless it would contradict the choice.
  if (how === "inside" || (how === "tool" && (base.places || []).length)) {
    guide.places = [...document.getElementById("guidePlaces").children].map((row) => ({
      ...row.kept, folder: row.querySelector('[data-place="folder"]').value.trim(), what: row.querySelector('[data-place="what"]').value.trim(),
      own_folder: row.querySelector('[data-place="own_folder"]').checked,
    })).filter((p, i) => i === 0 || p.folder || p.what);
  }
  if (how !== "workshop" && text("guideOutside")) guide.outside = text("guideOutside");
  if (how === "tool") Object.assign(guide, { copying_works: false, tool: { name: text("guideToolName"), url: text("guideToolUrl") } });
  if (text("guideLoaderName") || text("guideLoaderUrl")) {
    const same = base.loader && base.loader.name === text("guideLoaderName") ? base.loader : { by_hand: true };
    guide.loader = { ...same, name: text("guideLoaderName"), url: text("guideLoaderUrl"), needed: guideField("guideLoaderAll").checked ? "all" : "some" };
  }
  guide.workshop = how === "workshop" || guideField("guideWorkshop").checked;
  guide.steps = guideField("guideSteps").value.split("\n").map((s) => s.trim()).filter(Boolean);
  if (text("guideOnline")) guide.online = text("guideOnline");
  guide.sources = [text("guideSource"), ...(base.sources || []).slice(1)].filter(Boolean);
  guide.tried = guideField("guideTried").checked;
  return guide;
}

function guideAnswer(res) {
  const box = guideField("guideProblems");
  box.hidden = res.ok;
  if (!res.ok) {
    box.innerHTML = `<div><strong>This needs a change first:</strong><ul style="margin:6px 0 0; padding-inline-start:20px;">${res.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul></div>`;
    box.scrollIntoView({ block: "nearest" });
  }
  return res.ok;
}

function useNewRules(game, res) {
  game.mod_rules = res.mod_rules || null;
  renderModsSidebar();
  renderModGuides();
  renderInstalledMods();
}

async function saveGuide(share) {
  if (!guideSession) return;
  const { game } = guideSession;
  const body = { guide: guideFromForm(), ...guideGame(game) };
  const btns = guideDlg.querySelectorAll("button");
  btns.forEach((b) => { b.disabled = true; });
  try {
    const saved = await api("/api/mods/guide-save", { method: "POST", body });
    if (!guideAnswer(saved)) return;
    if (!saved.preview) useNewRules(game, saved);
    if (share) {
      const out = await api("/api/mods/guide-share", { method: "POST", body });
      if (!guideAnswer(out)) return;
      guideField("guideShareText").textContent = out.text;
      guideField("guideShareLink").href = safeHttpsUrl(out.url);
      guideField("guideShareFile").textContent = out.file;
      guideField("guideCopyBtn").textContent = "Copy";
      guideField("guideCopyChangesBtn").textContent = "Copy What Changed";
      guideField("guideChangesText").textContent = out.changes;
      guideField("guideChangesStep").hidden = !out.changes;
      guideField("guideShareTitle").textContent = out.changes ? "Share your correction" : "Share this guide";
      guideDlg.close();
      guideField("guideShareDialog").showModal();
      return;
    }
    guideDlg.close();
    showBanner(saved.preview ? "The guide is fine. Preview Mode doesn't keep it." : `Saved your guide for ${game.name}. Add Mod now suggests what it says.`);
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btns.forEach((b) => { b.disabled = false; });
  }
}

document.addEventListener("click", (e) => { if (e.target.closest("[data-guide-edit]")) openGuideDialog(); });
guideField("guideHow").addEventListener("change", showGuideFields);
guideField("guideMorePlacesBtn").addEventListener("click", () => guidePlaceRow().querySelector("input").focus());
guideField("guideCancelBtn").addEventListener("click", () => guideDlg.close());
guideDlg.addEventListener("close", () => { guideSession = null; });
guideField("guideForm").addEventListener("submit", (e) => { e.preventDefault(); saveGuide(false); });
guideField("guideShareBtn").addEventListener("click", () => saveGuide(true));
guideField("guideShareCloseBtn").addEventListener("click", () => guideField("guideShareDialog").close());
for (const [btnId, textId] of [["guideCopyBtn", "guideShareText"], ["guideCopyChangesBtn", "guideChangesText"]]) {
  guideField(btnId).addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    try {
      await navigator.clipboard.writeText(guideField(textId).textContent);
      btn.textContent = "Copied";
    } catch (_) {
      getSelection().selectAllChildren(guideField(textId));
      showBanner("Could not copy it. The text is selected, so you can copy it yourself.", true);
    }
  });
}
guideField("guideRemoveBtn").addEventListener("click", () => {
  if (!guideSession) return;
  const { game } = guideSession;
  guideDlg.close();
  openConfirm(`Remove your guide for ${game.name}?`, "Remove", "Your mods stay as they are. If the app has a guide of its own for this game, it is used again.", async () => {
    useNewRules(game, await api("/api/mods/guide-remove", { method: "POST", body: guideGame(game) }));
    showBanner(`Removed your guide for ${game.name}.`);
  });
});

function showGuideStatus(s) {
  guideField("guideFetchSwitch").checked = s.enabled;
  guideField("guideFetchText").textContent = s.checked_at ? `${s.fetched ? `${s.fetched} new since this version. ` : ""}Last checked ${new Date(s.checked_at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}.` : "";
}
async function fetchGuides(quiet) {
  const btn = guideField("guideFetchBtn");
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "Getting Guides...";
  try {
    const res = await api("/api/mods/guide-fetch", { method: "POST", body: {} });
    showGuideStatus(await api("/api/mods/guide-status"));
    if (res.new) await refreshAll(true);
    if (!quiet) showBanner(res.preview ? "Preview Mode does not look for guides." : res.new ? `${res.new === 1 ? "1 guide is" : `${res.new} guides are`} new or corrected.` : "You have the newest guides.");
  } catch (err) {
    if (!quiet) showBanner(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Get New Guides";
  }
}
let guideStatusAsked = false;
async function loadGuideStatus() {
  if (guideStatusAsked || !stateCache) return;
  guideStatusAsked = true;
  try {
    const s = await api("/api/mods/guide-status");
    showGuideStatus(s);
    if (s.due) fetchGuides(true);
  } catch (_) {
    guideStatusAsked = false; // asked again the next time the page opens
  }
}
guideField("guideFetchBtn").addEventListener("click", () => fetchGuides(false));
guideField("guideFetchSwitch").addEventListener("change", async (e) => {
  const box = e.currentTarget;
  try {
    await api("/api/mods/guide-switch", { method: "POST", body: { on: box.checked } });
    if (box.checked) fetchGuides(true);
  } catch (err) {
    box.checked = !box.checked;
    showBanner(err.message, true);
  }
});

const countFiles = (n) => Number(n) === 1 ? "1 file" : `${Number(n || 0).toLocaleString()} files`;

/* Ask before installing a file that has been checked, with its own questions when it has any. */
function reviewStagedMod(staged, g, afterInstall = async () => {}) {
  fomodSession = {
    stage_id: staged.stage_id,
    fomod: staged.fomod || { steps: [] },
    game: g,
    selections: {},
    afterInstall,
  };
  fomodSession.choosesFolder = Boolean(staged.choose_folder);
  fomodSession.stepIndex = nextFomodStep(-1, 1);
  if (fomodSession.stepIndex >= 0) {
    renderFomodStep();
    fomodDlg.showModal();
  } else if (staged.choose_folder) {
    openPlaceDialog(staged, g, null, afterInstall);
  } else {
    openConfirm(
      `Add ${staged.mod_name} to ${g.name}?`, "Add Mod",
      `File: ${staged.archive}\nGoes to: ${staged.target_mod_dir}\nContains: ${countFiles(staged.file_count)} (${fmtGib(staged.total_bytes)})\n\n${staged.warning ? `${staged.warning}\n\n` : ""}Any files it replaces are backed up first.`,
      async () => {
        const out = await changeMods("/api/mods/install-staged", {
          method: "POST",
          body: {
            stage_id: staged.stage_id,
            game_id: g.id || "",
            game_name: g.name,
            install_dir: g.install_dir || "",
            adapter: g.adapter || "generic",
            dry_run: false,
          },
        });
        showResult(`Added ${out.mod_name} (${countFiles(out.installed_files)}).`, out);
        await afterInstall();
        await loadInstalledModsForSelected();
      }
    );
  }
}

/* Mods chosen with "Mod Manager Download" on the Nexus Mods site wait here until they are installed. */
let nexusLinks = { links: [], has_key: false };
let nexusSeen = null;
let nexusBusy = null; // { id, jobId, pct, text } while one is downloading
const nexusMods = new Map();

async function loadNexusLinks() {
  try {
    nexusLinks = await api("/api/mods/nexus-links");
  } catch (_) {
    return; // asked again shortly
  }
  const mark = (l) => `${l.id} ${l.received_at}`;
  const justNow = (l) => Date.now() - Date.parse(l.received_at) < 120000;
  const fresh = nexusLinks.links.filter((l) => !l.expired && (nexusSeen ? !nexusSeen.has(mark(l)) : justNow(l)));
  nexusSeen = new Set(nexusLinks.links.map(mark));
  renderNexusLinks();
  // In Preview Mode the waiting mod is made up, so nobody has just chosen it.
  if (fresh.length && !nexusLinks.preview && !document.querySelector("dialog[open]")) {
    switchTab("mods");
    document.getElementById("nexusLinksCard").scrollIntoView({ block: "center" });
  }
  if (!nexusLinks.has_key) return;
  for (const l of nexusLinks.links) {
    const key = `${l.domain} ${l.mod_id}`;
    if (l.name || nexusMods.has(key)) continue;
    nexusMods.set(key, null); // asked once, whatever the answer
    try {
      nexusMods.set(key, (await api(`/api/mods/nexus-lookup?domain=${encodeURIComponent(l.domain)}&mod_id=${l.mod_id}`)).mod);
      renderNexusLinks();
    } catch (_) {}
  }
}

function nexusLinkGame(link) {
  return ((stateCache && stateCache.games) || []).find((g) => inferNexusDomainForGame(g) === link.domain) || null;
}

function renderNexusLinks() {
  document.getElementById("nexusLinksCard").hidden = !nexusLinks.links.length;
  const html = nexusLinks.links.map((l) => {
    const about = nexusMods.get(`${l.domain} ${l.mod_id}`) || {};
    const game = nexusLinkGame(l);
    const locked = !game && ((stateCache && stateCache.excluded) || []).find((g) => inferNexusDomainForGame(g) === l.domain);
    const target = game || getSelectedGameObj();
    const busy = nexusBusy && nexusBusy.id === l.id;
    let note = game ? `For ${game.name}.` : `For "${l.domain}" on Nexus Mods. No game here has that name, so choose the right one below first.`;
    let main = target ? `<button class="btn compact${game ? " primary" : ""}" type="button" data-nexus-install="${esc(l.id)}"${nexusBusy ? " disabled" : ""}>${game ? "Install" : `Install to ${esc(target.name)}`}</button>` : "";
    if (l.expired) {
      note = "This link has expired. Choose Mod Manager Download on Nexus Mods again.";
      main = "";
    } else if (locked) {
      note = `${locked.name} is locked or hidden here, so its mods cannot be installed.`;
      main = "";
    } else if (!nexusLinks.has_key) {
      note += " Save your free Nexus Mods key to download it here.";
      main = '<button class="btn compact primary" type="button" data-nexus-key>Add Key</button>';
    }
    if (busy) {
      note = nexusBusy.text;
      main = '<button class="btn compact" type="button" data-nexus-stop>Stop</button>';
    }
    return `<div class="mod-row">
      <div class="grow"><strong>${esc(about.name || l.name || `Mod number ${l.mod_id}`)}</strong>${about.version ? ` <span class="muted">${esc(about.version)}</span>` : ""}
        <div class="muted"${busy ? ' role="status"' : ""}>${esc(note)}</div>
        ${busy ? `<progress max="100"${nexusBusy.pct ? ` value="${nexusBusy.pct}"` : ""} style="inline-size:100%;accent-color:var(--accent);" aria-label="Download progress"></progress>` : ""}</div>
      ${main}${busy ? "" : `<button class="btn compact" type="button" data-nexus-remove="${esc(l.id)}">Remove</button>`}
    </div>`;
  }).join("");
  const list = document.getElementById("nexusLinksList");
  if (list.dataset.html === html) return; // redrawing would take the keyboard focus away
  list.dataset.html = html;
  list.innerHTML = html;
}

async function installNexusLink(id) {
  const link = nexusLinks.links.find((l) => l.id === id);
  const g = link && (nexusLinkGame(link) || getSelectedGameObj());
  if (!g || nexusBusy) return;
  nexusBusy = { id, jobId: "", pct: 0, text: "Starting..." };
  renderNexusLinks();
  try {
    nexusBusy.jobId = (await api("/api/mods/nexus-links/download", { method: "POST", body: modBody(g, { id }) })).job.job_id;
    const job = await followJob(nexusBusy.jobId, (j) => {
      Object.assign(nexusBusy, { pct: Math.round(Number(j.progress_pct || 0)), text: `${j.message || "Working"}...` });
      renderNexusLinks();
    });
    if (job.status === "cancelled") { showBanner("Stopped. Nothing was installed."); return; }
    const gid = String(g.id || g.name);
    if (gid !== selectedModGameId) document.querySelector(`button[data-select-mod-game="${CSS.escape(gid)}"]`)?.click();
    reviewStagedMod(job.result, g, () => removeNexusLink(id));
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    nexusBusy = null;
    renderNexusLinks();
    hideUnusedPages();
  }
}

async function removeNexusLink(id) {
  await api("/api/mods/nexus-links/remove", { method: "POST", body: { id } });
  await loadNexusLinks();
}

document.getElementById("nexusLinksList").addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  if (btn.dataset.nexusInstall) installNexusLink(btn.dataset.nexusInstall);
  else if (btn.dataset.nexusRemove) removeNexusLink(btn.dataset.nexusRemove).catch((err) => showBanner(err.message, true));
  else if ("nexusStop" in btn.dataset && nexusBusy) {
    btn.disabled = true;
    api("/api/jobs/cancel", { method: "POST", body: { job_id: nexusBusy.jobId } }).catch((err) => showBanner(err.message, true));
  } else if ("nexusKey" in btn.dataset) {
    const inp = document.getElementById("settingsNexusKeyInput");
    switchTab("safety");
    inp.closest("details").open = true;
    inp.scrollIntoView({ block: "center" });
    inp.focus();
  }
});
loadNexusLinks();
document.addEventListener("visibilitychange", () => { if (!document.hidden) loadNexusLinks(); });
// A link can arrive while this window is open beside the browser.
setInterval(() => { if (!document.hidden && !nexusBusy) loadNexusLinks(); }, 4000);

const MOD_SITE_NAMES = { nexus: "Nexus Mods", thunderstore: "Thunderstore", github: "Mod loader" };
let catalogShownFor = "";
let catalogRows = [];
let packageBusy = null; // { package, jobId, pct, text } while one is downloaded or added

function isPackageAdded(pkg) {
  const plain = (s) => String(s).toLowerCase().replace(/[^a-z0-9]/g, "");
  const names = [plain(pkg), plain(pkg.slice(pkg.lastIndexOf("-") + 1))];
  return installedMods.some((m) => names.includes(plain(m.name)));
}

function renderCatalog() {
  const html = catalogRows.map((it) => {
    const downloads = it.downloads ? ` · ${new Intl.NumberFormat(undefined, { notation: "compact" }).format(it.downloads)} downloads` : "";
    const isReady = it.is_loader && installedModLoader && installedModLoader.installed;
    const busy = packageBusy && it.package && packageBusy.package === it.package ? packageBusy : null;
    const canInstall = it.package && !isReady;
    const isAdded = canInstall && isPackageAdded(it.package);
    const pageLabel = it.is_file && !canInstall ? "Download" : "Open Page";
    return `<div class="mod-row">
      <div class="grow"><strong>${esc(it.name)}</strong>${it.version ? ` <span class="muted">${esc(it.version)}</span>` : ""}${isReady || isAdded ? ' <span class="pill ok">Installed</span>' : ""}
        <div class="muted">${esc(it.description || "")}${it.setup && !isReady && !canInstall ? ` ${esc(it.setup)}` : ""}</div>
        ${busy
          ? `<div class="muted" role="status">${esc(busy.text)}</div><progress max="100"${busy.pct ? ` value="${busy.pct}"` : ""} style="inline-size:100%;accent-color:var(--accent);" aria-label="Progress"></progress>`
          : `<div class="muted" style="font-size:0.84rem;">${esc(MOD_SITE_NAMES[it.source] || "")}${downloads}</div>`}</div>
      ${busy ? '<button class="btn compact" type="button" data-package-stop>Stop</button>'
        : canInstall ? `<button class="btn compact${isAdded ? "" : " primary"}" type="button" data-package-install="${esc(it.package)}"${packageBusy ? " disabled" : ""} aria-label="${isAdded ? "Install again" : "Install"}: ${esc(it.name)}">${isAdded ? "Install Again" : "Install"}</button>` : ""}
      ${busy ? "" : `<a class="btn compact" href="${esc(safeHttpsUrl(it.page_url))}" target="_blank" rel="noopener" aria-label="${pageLabel} for ${esc(it.name)}">${pageLabel}</a>`}
    </div>`;
  }).join("");
  const box = document.getElementById("catalogResultsBox");
  if (box.dataset.html !== html || !box.innerHTML) box.innerHTML = html; // redrawing takes the keyboard focus away
  box.dataset.html = html;
}

async function followPackageJob(path, body) {
  const started = await changeMods(path, { method: "POST", body });
  packageBusy.jobId = started.job.job_id;
  return followJob(packageBusy.jobId, (j) => {
    Object.assign(packageBusy, { pct: Math.round(Number(j.progress_pct || 0)), text: `${j.message || "Working"}...` });
    renderCatalog();
  });
}

async function withPackageBusy(pkg, text, work) {
  packageBusy = { package: pkg, jobId: "", pct: 0, text };
  renderCatalog();
  try {
    return await work();
  } catch (err) {
    showBanner(err.message, true);
    return null;
  } finally {
    packageBusy = null;
    renderCatalog();
    hideUnusedPages();
  }
}

async function installPackage(pkg) {
  const g = getSelectedGameObj();
  if (!g || packageBusy) return;
  const job = await withPackageBusy(pkg, "Starting...", () => followPackageJob("/api/mods/thunderstore/download", modBody(g, { package: pkg })));
  if (!job) return;
  if (job.status === "cancelled") { showBanner("Stopped. Nothing was installed."); return; }
  const { mods, turned_off: off } = job.result;
  const chosen = mods[mods.length - 1];
  const others = mods.slice(0, -1).map((m) => `• ${m.title}`);
  const replaced = mods.reduce((n, m) => n + Number(m.overwrite_count || 0), 0);
  openConfirm(`Add ${chosen.title} to ${g.name}?`, "Install", [
    others.length ? `It needs ${others.length === 1 ? "this mod" : "these mods"} too, so ${others.length === 1 ? "it is" : "they are"} added first:\n${others.join("\n")}` : "",
    off.length ? `It also needs ${off.join(" and ")}, which you have turned off. Turn it on before you play.` : "",
    `Size: ${fmtGib(mods.reduce((n, m) => n + Number(m.total_bytes || 0), 0))}`,
    replaced ? `${replaced} files are replaced. They are backed up first.` : "No existing files are replaced.",
  ].filter(Boolean).join("\n\n"), async () => { addPackages(pkg, g, mods); });
}

async function addPackages(pkg, g, mods) {
  const job = await withPackageBusy(pkg, "Starting...", () => followPackageJob("/api/mods/install-set", modBody(g, {
    mods: mods.map((m) => ({ stage_id: m.stage_id, title: m.title })),
  })));
  if (!job) return;
  const { added, error, stopped } = job.result || { added: [], stopped: true };
  const done = added.length ? `Added ${added.join(", ")} to ${g.name}.` : "Nothing was added.";
  await loadInstalledModsForSelected();
  renderCatalog();
  const shown = getSelectedGameObj();
  const oneMore = Boolean(shown && shown.id === g.id && installedModLoader && installedModLoader.installed && installedModLoader.start_line);
  if (oneMore && added.includes(installedModLoader.name)) showModView("installed"); // the line for Steam is there
  const next = error || stopped ? "" : oneMore ? "One more step is left, in the blue box under Installed." : "Start the game to use it.";
  showBanner([error || (stopped ? "Stopped." : ""), done, next].filter(Boolean).join(" "), Boolean(error));
}

document.getElementById("catalogResultsBox").addEventListener("click", (e) => {
  const add = e.target.closest("[data-package-install]");
  if (add) installPackage(add.dataset.packageInstall);
  const stop = e.target.closest("[data-package-stop]");
  if (stop && packageBusy && packageBusy.jobId) {
    stop.disabled = true;
    api("/api/jobs/cancel", { method: "POST", body: { job_id: packageBusy.jobId } }).catch((err) => showBanner(err.message, true));
  }
});

// Opening the page stays offline. Only the Search button asks other sites.
async function searchModCatalog(online = false) {
  const g = getSelectedGameObj();
  if (!g || (!online && catalogShownFor === selectedModGameId)) return;
  const box = document.getElementById("catalogResultsBox");
  const note = document.getElementById("catalogNote");
  const btn = document.getElementById("searchCatalogBtn");
  const q = document.getElementById("catalogQueryInput").value.trim();
  const gid = selectedModGameId;
  btn.disabled = true;
  note.innerHTML = online ? '<span class="spinner" aria-hidden="true"></span> Searching Nexus Mods and Thunderstore...' : "Search looks on Nexus Mods and Thunderstore. Both are free.";
  if (!online) { catalogRows = []; renderCatalog(); }
  try {
    const res = await api(`/api/mods/catalog?adapter=${encodeURIComponent(g.adapter || "generic")}&game=${encodeURIComponent(g.name || "")}&steam=${encodeURIComponent(g.store === "steam" ? g.id : "")}&q=${encodeURIComponent(q)}&live=${online ? "1" : "0"}`);
    if (gid !== selectedModGameId) return;
    const rows = res.results || [];
    const missed = res.unreachable || [];
    catalogShownFor = online ? gid : "";
    if (online) {
      const linksOn = document.getElementById("toggleNxmBridgeBtn").textContent === "Turn Off";
      const howTo = [
        rows.some((it) => it.package && !it.is_loader) ? "Install adds a mod for you, with the other mods it needs." : "",
        rows.some((it) => it.source === "nexus") ? `On Nexus Mods, sign in with a free account and choose ${linksOn ? "Mod Manager Download. The mod then shows up on this page." : "Manual Download."}` : "",
        rows.some((it) => it.source === "thunderstore" && !it.package) ? "On Thunderstore, choose Manual Download." : "",
        !hasKnownModTool(g) ? "Then choose Add Mod and pick the file. The mod's page says which folder of the game it belongs in."
          : rows.some((it) => !it.package) ? "Then choose Add Mod and pick the file you downloaded." : "",
      ];
      note.textContent = [missed.length ? `${missed.join(" and ")} did not answer, so some mods may be missing. Try again in a moment.` : "", ...howTo].filter(Boolean).join(" ");
    }
    catalogRows = rows;
    renderCatalog();
    if (online && !rows.length) box.innerHTML = `<div class="mods-empty"><h3>Nothing found</h3><p class="muted">${missed.length ? "" : q ? "Try a shorter name." : "Neither site has mods for this game."}</p></div>`;
  } catch (err) {
    note.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}
document.getElementById("catalogForm").addEventListener("submit", (e) => {
  e.preventDefault();
  searchModCatalog(true);
});

document.getElementById("checkModUpdatesBtn").addEventListener("click", async () => {
  const g = getSelectedGameObj();
  if (!g) return;
  const btn = document.getElementById("checkModUpdatesBtn");
  const gid = selectedModGameId;
  btn.disabled = true;
  btn.textContent = "Checking...";
  try {
    const res = await api("/api/mods/update-check", { method: "POST", body: modBody(g, { live: true }) });
    if (gid !== selectedModGameId) return;
    const ups = (res.installed_updates || []).filter((u) => u && u.suggested_update_version);
    modUpdates = new Map(ups.map((u) => [String(u.id).toLowerCase(), u]));
    showModView("installed");
    showBanner(res.summary || (ups.length ? `Updates found: ${ups.map((u) => `${u.name || u.id} ${u.suggested_update_version}`).join(", ")}.` : "No updates found."));
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Check for Updates";
  }
});

document.getElementById("checkPatchGuardBtn").addEventListener("click", async () => {
  const g = getSelectedGameObj();
  if (!g || g.store !== "steam") return;
  try {
    const res = await api("/api/mods/patch-guard", {
      method: "POST",
      body: { appid: g.id, install_dir: g.install_dir || "", adapter: g.adapter || "generic" },
    });
    const box = document.getElementById("patchGuardBox");
    showModView("installed");
    box.hidden = false;
    const toggleTarget = !res.update_on_launch_only;
    box.innerHTML = `<div class="row-between">
      <div><strong>${res.warning ? "The game changed since your mods were set up" : "The game has not changed since your mods were set up"}</strong><div class="muted">${esc(res.warning || `Steam build ${res.current_buildid || "unknown"}`)}</div></div>
      ${res.acf_path ? `<button class="btn compact" type="button" id="toggleSteamAutoUpdateBtn" data-acf="${esc(res.acf_path)}" data-enable="${toggleTarget ? "1" : "0"}">${res.update_on_launch_only ? "Update Automatically" : "Update Only When Launched"}</button>` : ""}
    </div>`;
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("patchGuardBox").addEventListener("click", async (e) => {
  const btn = e.target.closest("#toggleSteamAutoUpdateBtn");
  if (!btn) return;
  try {
    const enable = btn.dataset.enable === "1";
    await api("/api/mods/patch-guard", {
      method: "POST",
      body: { acf_path: btn.dataset.acf, set_update_on_launch: true, enable, dry_run: false },
    });
    showBanner(enable ? "Steam now updates this game only when you start it." : "Steam updates this game automatically again.");
    document.getElementById("checkPatchGuardBtn").click();
  } catch (err) {
    showBanner(err.message, true);
  }
});

async function loadModProfilesAndRollbacks() {
  const g = getSelectedGameObj();
  try {
    const profRes = await api(`/api/mods/profiles?game_id=${encodeURIComponent(g?.id || "")}&game_name=${encodeURIComponent(g?.name || "")}`);
    const profs = profRes.profiles || [];
    document.getElementById("modProfilesBox").innerHTML = profs.map((p) =>
      `<div class="mod-row"><div class="grow"><strong>${esc(p.profile_name)}</strong><div class="muted">${(p.enabled_mods || []).length} mods on</div></div><button class="btn compact" type="button" data-apply-mod-profile="${esc(p.profile_name)}">Use</button></div>`
    ).join("");

    const bakRes = await api("/api/mods/backups");
    const baks = (bakRes.backups || []).slice(0, 10);
    const verbs = { install: "Added", remove: "Removed", rollback: "Undid", enable: "Turned on", disable: "Turned off" };
    document.getElementById("modRollbacksBox").innerHTML = baks.map((b) =>
      `<div class="mod-row"><div class="grow"><strong>${esc(`${verbs[b.action] || "Changed"} ${b.mod_name || "files"}`)}</strong><div class="muted">${esc([b.game_name, fmtLocalTime(b.created_at), `${Number(b.file_count || 0)} files`].filter(Boolean).join(" · "))}</div></div><button class="btn compact" type="button" data-rollback-id="${esc(b.backup_id)}" data-rollback-game="${esc(b.game_name || "")}">Undo</button></div>`
    ).join("") || '<div class="muted">Nothing to undo yet.</div>';
  } catch (err) {
    showBanner(err.message, true);
  }
}

document.getElementById("modProfileForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const g = getSelectedGameObj();
  if (!g) return;
  const name = document.getElementById("modProfileNameInput").value.trim();
  if (!name) { showBanner("Enter a profile name first.", true); return; }
  try {
    await api("/api/mods/profile-save", {
      method: "POST",
      body: { game_id: g.id || "", game_name: g.name, install_dir: g.install_dir || "", adapter: g.adapter || "generic", profile_name: name },
    });
    showBanner(`Saved '${name}'.`);
    document.getElementById("modProfileNameInput").value = "";
    await loadModProfilesAndRollbacks();
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("modProfilesBox").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-apply-mod-profile]");
  const g = getSelectedGameObj();
  if (!btn || !g) return;
  const pName = btn.dataset.applyModProfile;
  btn.disabled = true;
  try {
    const prev = await api("/api/mods/profile-apply", {
      method: "POST",
      body: { game_id: g.id || "", game_name: g.name, install_dir: g.install_dir || "", adapter: g.adapter || "generic", profile_name: pName, dry_run: true },
    });
    openConfirm(
      `Switch to '${pName}'?`, "Switch",
      `Turns on: ${(prev.to_enable || []).join(", ") || "nothing"}\nTurns off: ${(prev.to_disable || []).join(", ") || "nothing"}\n${resultNotes(prev)}`,
      async () => {
        const out = await changeMods("/api/mods/profile-apply", {
          method: "POST",
          body: { game_id: g.id || "", game_name: g.name, install_dir: g.install_dir || "", adapter: g.adapter || "generic", profile_name: pName, dry_run: false },
        });
        showResult(`Switched to '${pName}'.`, out);
        await loadInstalledModsForSelected();
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("modRollbacksBox").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-rollback-id]");
  if (!btn) return;
  const bid = btn.dataset.rollbackId;
  btn.disabled = true;
  try {
    const prev = await api("/api/mods/rollback", { method: "POST", body: { backup_id: bid, dry_run: true } });
    openConfirm(
      "Undo this change?", "Undo",
      `Puts ${prev.file_count} files back the way they were. This also gets a backup, so you can undo it.`,
      async () => {
        const out = await changeMods("/api/mods/rollback", { method: "POST", body: { backup_id: bid, game_name: btn.dataset.rollbackGame, dry_run: false } });
        showResult(`Put ${out.restored_count} files back.`, out);
        await loadInstalledModsForSelected();
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

/* --- Emulation, Streaming, Sunshine Probe, Controller Profiles & Gamepad Tester --- */
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-launch-app]");
  if (!btn) return;
  btn.disabled = true;
  try {
    await api("/api/streaming/launch", { method: "POST", body: { app_id: btn.dataset.launchApp } });
    showBanner(`${btn.textContent.replace(/^Open | on Handheld$/g, "")} is opening on the handheld.`);
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("saveEmuRootBtn").addEventListener("click", async (e) => {
  const val = document.getElementById("emuCustomRootInput").value.trim();
  if (!val) { showBanner("Enter an emulation folder first.", true); return; }
  const done = await executeCapabilitySetup("emulation", "set_custom_emulation_root", { path: val, create_dirs: true }, e.currentTarget).catch(() => null);
  document.getElementById("emuFolderDialog").close();
  if (done) await loadEmuLibrary();
});
document.getElementById("emuFolderBtn").addEventListener("click", () => {
  if (emuLibrary && emuLibrary.root) document.getElementById("emuCustomRootInput").value = emuLibrary.root;
  document.getElementById("emuFolderDialog").showModal();
});
document.getElementById("emuFolderCancelBtn").addEventListener("click", () => document.getElementById("emuFolderDialog").close());

/* --- Emulated games: library, system files and adding games --- */
const EMU_ROWS_AT_ONCE = 200;
let emuShown = EMU_ROWS_AT_ONCE;
let emuAdding = false;
let emuPending = [];

async function loadEmuLibrary() {
  const btn = document.getElementById("emuRefreshBtn");
  btn.disabled = true;
  if (!emuLibrary) document.getElementById("emuGames").innerHTML = waiting("Reading the games on the handheld...", 6);
  try {
    emuLibrary = await api("/api/emulation/library");
    if (emuSystem && !emuLibrary.systems.some((s) => s.id === emuSystem && s.count)) emuSystem = "";
    renderEmuLibrary();
  } catch (err) {
    document.getElementById("emuGames").innerHTML = `<div class="mods-empty"><h3>Could not read the games</h3><p class="muted">${esc(err.message)}</p><button class="btn" type="button" data-emu-retry>Try Again</button></div>`;
  } finally {
    btn.disabled = false;
  }
}

function renderEmuLibrary() {
  if (!emuLibrary) return;
  const lib = emuLibrary;
  const withGames = lib.systems.filter((s) => s.count);
  const sysBtn = (id, name, count, bytes) => `<button class="game-select-btn" type="button" data-emu-system="${esc(id)}" aria-current="${id === emuSystem}">
      <strong>${esc(name)}</strong><span class="muted">${count === 1 ? "1 game" : `${count} games`}${bytes ? ` · ${fmtGib(bytes)}` : ""}</span></button>`;
  document.getElementById("emuSystemList").innerHTML = sysBtn("", "All consoles", lib.total_games, lib.total_bytes) +
    withGames.map((s) => sysBtn(s.id, s.name, s.count, s.bytes)).join("");
  const cur = lib.systems.find((s) => s.id === emuSystem);
  document.getElementById("emuHeading").textContent = cur ? cur.name : "Your games";
  document.getElementById("emuMeta").textContent = [lib.root, lib.free_bytes ? `${fmtGib(lib.free_bytes)} free` : ""].filter(Boolean).join(" · ");
  document.getElementById("emuCountLabel").textContent = `(${cur ? cur.count : lib.total_games})`;
  document.getElementById("emuBiosList").innerHTML = lib.bios.map((b) => {
    const has = lib.systems.some((s) => s.id === b.system && s.count);
    return `<div class="mod-row"><div class="grow"><strong>${esc(b.name)}</strong><div class="muted">${esc(b.hint)}</div></div>
      <span class="pill ${b.found ? "ok" : (has ? "warn" : "")}">${b.found ? "Found" : (has ? "Missing" : "Not added")}</span></div>`;
  }).join("");
  document.getElementById("emuInstalled").textContent = lib.emulators.length ? `Installed by EmuDeck on this handheld: ${lib.emulators.join(", ")}.` : "";
  renderEmuGames();
}

function renderEmuGames() {
  const lib = emuLibrary;
  if (!lib) return;
  const box = document.getElementById("emuGames");
  const filter = document.getElementById("emuFilterInput");
  const inSystem = lib.games.filter((g) => !emuSystem || g.system === emuSystem);
  filter.hidden = inSystem.length < 8;
  const q = filter.hidden ? "" : filter.value.trim().toLowerCase();
  const shown = inSystem.filter((g) => !q || g.title.toLowerCase().includes(q) || g.file.toLowerCase().includes(q));
  if (!lib.games.length) {
    box.innerHTML = `<div class="mods-empty"><h3>No games yet</h3>
      <p class="muted">${lib.root ? "Drag game files here, or choose Add Games. They are copied to the right console folder on the handheld." : "No emulation folder was found on the handheld. The setup guide shows how to install EmuDeck."}</p>
      <div class="row">${lib.root ? `<button class="btn primary" type="button" data-emu-add>Add Games</button>` : ""}<button class="btn" type="button" data-emu-goto="guide">Read the Setup Guide</button></div></div>`;
    return;
  }
  const names = new Map(lib.systems.map((s) => [s.id, s.name]));
  const other = lib.other_folders.map((o) => `${o.count === 1 ? "1 more game is" : `${o.count} more games are`} in ${o.path}, which EmuDeck isn't using.`);
  box.innerHTML = (shown.slice(0, emuShown).map((g) => `<div class="mod-row">${coverBox({ store: "rom", id: `${g.system}/${g.file}`, name: g.title })}<div class="grow"><button class="name-btn" type="button" data-info-name="${esc(g.title)}" data-info-system="${esc(g.system)}">${esc(g.title)}</button>
      <div class="muted" style="overflow-wrap:anywhere;">${emuSystem ? "" : `${esc(names.get(g.system) || g.system)} · `}${esc(g.file)}</div></div>
      <span class="muted" style="white-space:nowrap;">${fmtGib(g.bytes)}</span></div>`).join("") || `<div class="muted">No games match.</div>`) +
    (shown.length > emuShown ? `<div style="padding:12px 4px;"><button class="btn" type="button" data-emu-more>Show More (${shown.length - emuShown} left)</button></div>` : "") +
    (lib.truncated ? `<div class="muted">Only the first ${lib.games.length} games are listed.</div>` : "") +
    other.map((o) => `<div class="muted" style="padding:12px 4px 0;">${esc(o)}</div>`).join("");
  showCovers();
  loadRomCovers();
}

function showEmuView(view) {
  document.querySelectorAll("#emuViewButtons button[data-emu-view]").forEach((b) => b.setAttribute("aria-current", b.dataset.emuView === view ? "true" : "false"));
  ["games", "bios", "guide"].forEach((name) => { document.getElementById("emuView-" + name).hidden = name !== view; });
}

document.getElementById("emuViewButtons").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-emu-view]");
  if (btn) showEmuView(btn.dataset.emuView);
});
document.getElementById("emuSystemList").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-emu-system]");
  if (!btn) return;
  emuSystem = btn.dataset.emuSystem;
  emuShown = EMU_ROWS_AT_ONCE;
  document.getElementById("emuFilterInput").value = "";
  showEmuView("games");
  renderEmuLibrary();
});
document.getElementById("emuFilterInput").addEventListener("input", () => { emuShown = EMU_ROWS_AT_ONCE; renderEmuGames(); });
document.getElementById("emuRefreshBtn").addEventListener("click", () => {
  coversAsked.forEach((key) => { if (key.startsWith("rom:") && !covers.has(key)) coversAsked.delete(key); });
  turn("emuRefreshBtn", loadEmuLibrary);
});
document.getElementById("emuAddBtn").addEventListener("click", () => document.getElementById("emuFileInput").click());
document.getElementById("emuGames").addEventListener("click", (e) => {
  if (e.target.closest("[data-emu-more]")) { emuShown += EMU_ROWS_AT_ONCE; renderEmuGames(); }
  else if (e.target.closest("[data-emu-retry]")) loadEmuLibrary();
  else if (e.target.closest("[data-emu-add]")) document.getElementById("emuFileInput").click();
  else if (e.target.closest("[data-emu-goto]")) showEmuView("guide");
});
document.addEventListener("click", (e) => {
  const menu = document.getElementById("emuMenu");
  if (menu.open && (!menu.contains(e.target) || e.target.closest(".menu-items button"))) menu.open = false;
});
document.getElementById("emuFileInput").addEventListener("change", (e) => {
  const files = Array.from(e.target.files || []);
  e.target.value = "";
  openEmuAdd(files);
});

// On the setup card, which is shown until an emulation folder is found.
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-emu-recheck]");
  if (!btn) return;
  btn.disabled = true;
  await refreshAll(true);
  btn.disabled = false;
  if (getCapState("emulation") !== "ready") showBanner("EmuDeck was not found yet. Finish its setup on the handheld, then try again.", true);
  else if (!emuLibrary) loadEmuLibrary();
});

const emuMain = document.getElementById("emuMain");
emuMain.addEventListener("dragover", (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault();
  emuMain.classList.add("is-dropping");
});
emuMain.addEventListener("dragleave", (e) => { if (!emuMain.contains(e.relatedTarget)) emuMain.classList.remove("is-dropping"); });
emuMain.addEventListener("drop", (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault();
  emuMain.classList.remove("is-dropping");
  openEmuAdd(Array.from(e.dataTransfer.files));
});

// File types that belong to one console. Anything else, such as .zip or .iso, is for the person to choose.
const EMU_TYPE_HINTS = {
  ".nes": ["nes"], ".sfc": ["snes"], ".smc": ["snes"], ".gb": ["gb"], ".gbc": ["gbc"], ".gba": ["gba"],
  ".z64": ["n64"], ".n64": ["n64"], ".v64": ["n64"], ".nds": ["nds"], ".3ds": ["n3ds"], ".cci": ["n3ds"], ".cxi": ["n3ds"],
  ".nsp": ["switch"], ".xci": ["switch"], ".wbfs": ["wii"], ".wua": ["wiiu"], ".wux": ["wiiu"], ".md": ["genesis", "megadrive"],
  ".gen": ["genesis", "megadrive"], ".smd": ["genesis", "megadrive"], ".sms": ["mastersystem"], ".gg": ["gamegear"],
  ".pce": ["tg16", "pcengine"], ".a26": ["atari2600"], ".gdi": ["dreamcast"], ".cso": ["psp"],
};
const fileExt = (name) => (name.includes(".") ? name.slice(name.lastIndexOf(".")).toLowerCase() : "");
const fileStem = (name) => (name.includes(".") ? name.slice(0, name.lastIndexOf(".")) : name).toLowerCase();
const looksLikeBios = (name) => /^(scph.*|bios_cd_[uej]|sega_101|mpr-17933|saturn_bios|dc_boot|dc_flash|syscard\d)\.(bin|pce)$/i.test(name);

function emuChoices(name) {
  const ext = fileExt(name);
  return emuLibrary.systems.filter((s) => s.accepts_uploads && s.extensions.includes(ext));
}

function emuAlreadyThere(item) {
  const name = item.file.name.toLowerCase();
  return Boolean(item.system) && emuLibrary.games.some((g) => g.system === item.system && g.file.toLowerCase() === name);
}

function emuGuess(name) {
  if (looksLikeBios(name)) return "bios";
  const choices = emuChoices(name);
  if (emuSystem && choices.some((s) => s.id === emuSystem)) return emuSystem;
  const hint = (EMU_TYPE_HINTS[fileExt(name)] || []).find((id) => choices.some((s) => s.id === id));
  return hint || (choices.length === 1 ? choices[0].id : "");
}

async function openEmuAdd(files) {
  if (!files.length) return;
  if (emuAdding) { showBanner("Wait until the current games are copied, then add more.", true); return; }
  if (!emuLibrary) await loadEmuLibrary();
  if (!emuLibrary || !emuLibrary.root) { showBanner("No emulation folder was found on the handheld. Follow the setup guide first.", true); showEmuView("guide"); return; }
  emuPending = files.map((file) => ({ file, system: emuGuess(file.name) }));
  renderEmuAdd();
  document.getElementById("emuAddDialog").showModal();
}

function renderEmuAdd() {
  const used = new Set(emuLibrary.systems.filter((s) => s.count).map((s) => s.id));
  document.getElementById("emuAddList").innerHTML = emuPending.map((item, i) => {
    const choices = emuChoices(item.file.name);
    const opt = (s) => `<option value="${esc(s.id)}"${s.id === item.system ? " selected" : ""}>${esc(s.name)}</option>`;
    const group = (label, list) => (list.length ? `<optgroup label="${label}">${list.map(opt).join("")}</optgroup>` : "");
    const biosOk = [".bin", ".rom", ".zip", ".dat", ".img", ".pce"].includes(fileExt(item.file.name));
    const picker = choices.length || biosOk
      ? `<select data-emu-pick="${i}" aria-label="Console for ${esc(item.file.name)}" style="max-inline-size:240px;"><option value="">Choose a console</option>
          ${biosOk ? `<option value="bios"${item.system === "bios" ? " selected" : ""}>System File (BIOS)</option>` : ""}
          ${group("Consoles with games", choices.filter((s) => used.has(s.id)))}${group("All consoles", choices.filter((s) => !used.has(s.id)))}</select>`
      : `<span class="muted">No console uses this file type</span>`;
    return `<div class="mod-row"><div class="grow"><strong style="overflow-wrap:anywhere;">${esc(item.file.name)}</strong><div class="muted">${fmtGib(item.file.size)}${emuAlreadyThere(item) ? " · Already on the handheld" : ""}</div></div>${picker}</div>`;
  }).join("");
  const there = emuPending.filter(emuAlreadyThere).length;
  const ready = emuPending.filter((i) => i.system && !emuAlreadyThere(i));
  const bytes = ready.reduce((n, i) => n + i.file.size, 0);
  const left = emuPending.length - ready.length - there;
  const biggest = Math.max(0, ...ready.map((i) => i.file.size));
  const noRoomHere = emuLibrary.computer_free_bytes != null && biggest + 1024 ** 3 > emuLibrary.computer_free_bytes;
  const loneBin = emuPending.some((i) => fileExt(i.file.name) === ".cue" && !emuPending.some((o) => o !== i && fileExt(o.file.name) === ".bin"));
  // The handheld keeps 2 GB free, so check that here before anything is sent.
  const tooBig = emuLibrary.free_bytes != null && bytes + 2 * 1024 ** 3 > emuLibrary.free_bytes;
  document.getElementById("emuAddNote").textContent = [
    tooBig ? "There isn't enough free space on the handheld for these files." : "",
    noRoomHere ? "This computer is low on space. It needs room for a temporary copy of the largest file, plus 1 GB." : "",
    there ? `${there === 1 ? "1 file is" : `${there} files are`} already on the handheld and will be skipped.` : "",
    left ? `${left === 1 ? "1 file has" : `${left} files have`} no console and will be skipped.` : "",
    loneBin ? "A .cue file needs its .bin files too. Add them together." : "",
  ].filter(Boolean).join(" ");
  const start = document.getElementById("emuAddStartBtn");
  start.disabled = !ready.length || tooBig || noRoomHere;
  start.textContent = ready.length ? `Copy ${ready.length === 1 ? "1 File" : `${ready.length} Files`}` : "Copy to Handheld";
}

document.getElementById("emuAddList").addEventListener("change", (e) => {
  const sel = e.target.closest("select[data-emu-pick]");
  if (!sel) return;
  const item = emuPending[Number(sel.dataset.emuPick)];
  item.system = sel.value;
  // Disc games come as several files with one name, so they go to the same console.
  emuPending.forEach((o) => {
    if (o !== item && !o.system && sel.value && fileStem(o.file.name) === fileStem(item.file.name) && emuChoices(o.file.name).some((s) => s.id === sel.value)) o.system = sel.value;
  });
  renderEmuAdd();
  document.querySelector(`select[data-emu-pick="${sel.dataset.emuPick}"]`).focus();
});
document.getElementById("emuAddCancelBtn").addEventListener("click", () => document.getElementById("emuAddDialog").close());
document.getElementById("emuAddStartBtn").addEventListener("click", () => {
  document.getElementById("emuAddDialog").close();
  copyEmuGames(emuPending.filter((i) => i.system && !emuAlreadyThere(i)));
});

async function copyEmuGames(items) {
  const box = document.getElementById("emuQueue");
  const addBtn = document.getElementById("emuAddBtn");
  let stop = false;
  let jobId = "";
  const allBytes = items.reduce((n, i) => n + i.file.size, 0);
  let doneBytes = 0;
  let firstMove = null;
  const failed = [];
  let copied = 0;
  emuAdding = true;
  addBtn.disabled = true;
  showEmuView("games");
  box.hidden = false;
  box.innerHTML = `<div class="card stack" style="padding:14px;"><div class="row-between"><strong id="emuQueueText"></strong><button class="btn compact" id="emuStopBtn" type="button">Stop</button></div>
    <progress id="emuQueueBar" max="100" value="0" style="inline-size:100%;" aria-label="Copy progress"></progress>
    <div class="muted" id="emuQueueNote">Keep this window open and the handheld plugged in, so it doesn't go to sleep.</div></div>`;
  const text = document.getElementById("emuQueueText");
  const bar = document.getElementById("emuQueueBar");
  document.getElementById("emuStopBtn").addEventListener("click", (e) => {
    stop = true;
    e.currentTarget.disabled = true;
    if (jobId) api("/api/jobs/cancel", { method: "POST", body: { job_id: jobId } }).catch(() => {});
  });
  for (const [i, item] of items.entries()) {
    if (stop) break;
    const label = `${item.file.name}${items.length > 1 ? ` (${i + 1} of ${items.length})` : ""}`;
    text.textContent = `Preparing ${label}...`;
    bar.value = 0;
    jobId = "";
    try {
      const res = await api("/api/emulation/add-game", {
        method: "POST",
        headers: { "X-File-Name": encodeURIComponent(item.file.name), "X-System": item.system, "Content-Type": "application/octet-stream" },
        body: item.file,
      });
      jobId = res.job.job_id;
      if (stop) await api("/api/jobs/cancel", { method: "POST", body: { job_id: jobId } });
      for (;;) {
        await new Promise((resolve) => setTimeout(resolve, 700));
        const job = ((await api("/api/jobs")).jobs || []).find((j) => j.job_id === jobId);
        if (!job) throw new Error("The copy was interrupted.");
        text.textContent = job.progress_pct >= 100 ? `Checking ${label}...` : `Copying ${label}: ${Math.floor(job.progress_pct)}%`;
        bar.value = job.progress_pct;
        const sent = doneBytes + Number(job.bytes_done || 0);
        if (!firstMove && job.bytes_done > 0) firstMove = { at: Date.now(), sent };
        const secs = firstMove ? (Date.now() - firstMove.at) / 1000 : 0;
        if (secs > 5 && sent > firstMove.sent) {
          const left = (allBytes - sent) / ((sent - firstMove.sent) / secs);
          document.getElementById("emuQueueNote").textContent = `${left < 60 ? "Less than a minute" : `About ${Math.ceil(left / 60)} min`} left. Keep this window open and the handheld plugged in.`;
        }
        if (job.status === "completed") { copied += 1; break; }
        if (job.status === "failed") throw new Error(job.error || "The copy failed.");
        if (job.status === "cancelled") { stop = true; break; }
      }
    } catch (err) {
      failed.push(`${item.file.name}: ${err.message}`);
    }
    doneBytes += item.file.size;
  }
  emuAdding = false;
  addBtn.disabled = false;
  const summary = `${copied === 1 ? "1 file" : `${copied} files`} copied${stop ? ", then stopped" : ""}.`;
  box.innerHTML = `<div class="card stack" style="padding:14px;"><div class="row-between"><strong>${summary}</strong><button class="btn compact" id="emuQueueCloseBtn" type="button">Close</button></div>
    ${copied ? `<div class="muted">New games show in ES-DE the next time it opens. For Steam, use Steam ROM Manager in EmuDeck.</div>` : ""}
    ${failed.map((f) => `<div style="color:var(--danger);">${esc(f)}</div>`).join("")}</div>`;
  document.getElementById("emuQueueCloseBtn").addEventListener("click", () => { box.hidden = true; });
  await loadEmuLibrary();
}

document.getElementById("probeSunshineBtn").addEventListener("click", async (e) => {
  const val = document.getElementById("sunshineHostProbeInput").value.trim();
  const statusEl = document.getElementById("sunshineProbeStatus");
  if (!val) { showBanner("Type your gaming PC's address first.", true); return; }
  await executeCapabilitySetup("streaming", "probe_sunshine_host", { host: val }, e.currentTarget, statusEl).catch(() => {});
});

document.getElementById("runEmudeckAuditBtn").addEventListener("click", async () => {
  try {
    const res = await api("/api/emudeck/audit");
    const warnings = res.warnings || [];
    showBanner(warnings.length ? warnings.join(" ") : "No problems found in the emulation folders.", warnings.length > 0);
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("backupEmudeckSavesBtn").addEventListener("click", async () => {
  try {
    const prev = await api("/api/emudeck/backup-saves", { method: "POST", body: { dry_run: true } });
    openConfirm(
      "Back Up Emulator Saves?", "Back Up",
      `Copies ${prev.files === 1 ? "1 file" : `${prev.files} files`} (${fmtGib(prev.bytes)}) to ${prev.backup_dir}.\n${resultNotes(prev)}`,
      async () => {
        const out = await api("/api/emudeck/backup-saves", { method: "POST", body: { dry_run: false } });
        showResult("Your emulator saves are backed up.", out);
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  }
});

async function loadControllerProfiles() {
  try {
    const res = await api("/api/controller/status");
    const suites = res.oem_suites || {};
    const detectedSuites = Object.entries(suites).filter(([, v]) => v).map(([k]) => k).join(", ") || "none found";
    const archivesHtml = (res.archives || []).map((a) =>
      `<div class="row-between"><span><strong>${esc(a.archive_name)}</strong> (${Number(a.total_files || 0)} files)</span><button class="btn compact" type="button" data-restore-ctrl="${esc(a.archive_name)}">Restore</button></div>`
    ).join("");
    document.getElementById("controllerProfilesBox").innerHTML =
      `<div>Control app: <strong>${esc(detectedSuites)}</strong> · Layout files found: <strong>${esc(res.total_files ?? 0)}</strong></div>` +
      (archivesHtml || "<div class='muted'>No backups yet.</div>");
  } catch (err) {
    showBanner(err.message, true);
  }
}

document.getElementById("inspectControllerBtn").addEventListener("click", loadControllerProfiles);

document.getElementById("backupControllerBtn").addEventListener("click", async () => {
  try {
    const prev = await api("/api/controller/backup", { method: "POST", body: { dry_run: true } });
    openConfirm(
      "Back Up Controller Layouts?", "Back Up",
      `Copies ${prev.total_files === 1 ? "1 file" : `${prev.total_files} files`} (${fmtGib(prev.total_bytes)}) to ${prev.backup_dir}. Your controller keeps working as it does now.`,
      async () => {
        const out = await api("/api/controller/backup", { method: "POST", body: { dry_run: false } });
        showBanner("Your controller layouts are backed up.");
        await loadControllerProfiles();
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("controllerProfilesBox").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-restore-ctrl]");
  if (!btn) return;
  const arc = btn.dataset.restoreCtrl;
  btn.disabled = true;
  try {
    const prev = await api("/api/controller/restore", { method: "POST", body: { archive_name: arc, dry_run: true } });
    openConfirm(
      "Restore these controller layouts?", "Restore",
      `Puts ${prev.file_count === 1 ? "1 file" : `${prev.file_count} files`} back. Your current layouts are backed up first, so you can go back.`,
      async () => {
        const out = await api("/api/controller/restore", { method: "POST", body: { archive_name: arc, dry_run: false } });
        showBanner("Your controller layouts are restored.");
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

/* --- Gamepad D-Pad Focus Mode & Read-Only Gamepad Tester --- */
function syncGamepadLoop() {
  if (!gamepadNavEnabled && !gamepadTesterEnabled) {
    if (gamepadRafId) { cancelAnimationFrame(gamepadRafId); gamepadRafId = 0; }
    return;
  }
  if (!gamepadRafId) gamepadRafId = requestAnimationFrame(pollGamepads);
}

function pollGamepads(ts) {
  gamepadRafId = 0;
  const pads = (typeof navigator.getGamepads === "function") ? Array.from(navigator.getGamepads() || []).filter(Boolean) : [];
  const pad = pads[0];

  if (gamepadTesterEnabled) {
    const box = document.getElementById("gamepadTesterBox");
    if (!pad) {
      box.innerHTML = "<div>No controller yet. Press A or move a stick.</div>";
    } else {
      const ax = (i) => Number(pad.axes[i] || 0).toFixed(2);
      const lt = Math.round(Number(pad.buttons[6]?.value || 0) * 100);
      const rt = Math.round(Number(pad.buttons[7]?.value || 0) * 100);
      const pressed = pad.buttons.map((b, idx) => b.pressed ? `B${idx}` : "").filter(Boolean).join(", ") || "None";
      box.innerHTML =
        `<div><strong>${esc(pad.id)}</strong><div class="muted">Pressed: ${esc(pressed)}</div></div>` +
        `<div><strong>Left Stick:</strong> ${ax(0)}, ${ax(1)}<br><strong>Right Stick:</strong> ${ax(2)}, ${ax(3)}</div>` +
        `<div><strong>Triggers:</strong> LT ${lt}% · RT ${rt}%<div class="bar"><span style="width:${Math.max(lt, rt)}%"></span></div></div>`;
    }
  }

  if (gamepadNavEnabled && pad) {
    const b = (idx) => Boolean(pad.buttons[idx] && pad.buttons[idx].pressed);
    const edge = (idx) => b(idx) && !lastPadButtons[idx];
    const openDlg = document.querySelector("dialog[open]");
    const scopeRoot = openDlg || document;
    const focusables = Array.from(scopeRoot.querySelectorAll('button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), summary'))
      .filter((el) => el.offsetParent !== null);
    if (ts - lastPadStepAt > 170) {
      const dir = (b(13) || b(15) || Number(pad.axes[1] || 0) > 0.6) ? 1 : ((b(12) || b(14) || Number(pad.axes[1] || 0) < -0.6) ? -1 : 0);
      if (dir !== 0 && focusables.length) {
        lastPadStepAt = ts;
        const idx = focusables.indexOf(document.activeElement);
        const next = focusables[(idx + dir + focusables.length) % focusables.length];
        next.focus();
      }
    }
    if (edge(0) && document.activeElement && typeof document.activeElement.click === "function") {
      document.activeElement.click();
    }
    if (edge(1) && openDlg) {
      openDlg.close();
    }
    lastPadButtons = pad.buttons.map((btn) => Boolean(btn && btn.pressed));
  }

  syncGamepadLoop();
}

document.getElementById("gamepadNavBtn").addEventListener("click", () => {
  gamepadNavEnabled = !gamepadNavEnabled;
  const btn = document.getElementById("gamepadNavBtn");
  btn.setAttribute("aria-pressed", gamepadNavEnabled ? "true" : "false");
  btn.textContent = gamepadNavEnabled ? "Gamepad Nav: On" : "Gamepad Nav: Off";
  syncGamepadLoop();
});

document.getElementById("toggleGamepadTesterBtn").addEventListener("click", () => {
  gamepadTesterEnabled = !gamepadTesterEnabled;
  const btn = document.getElementById("toggleGamepadTesterBtn");
  btn.setAttribute("aria-pressed", gamepadTesterEnabled ? "true" : "false");
  btn.textContent = gamepadTesterEnabled ? "Stop Test" : "Start Test";
  syncGamepadLoop();
});

/* --- Health & Settings: Presets, Devices, Config Import/Export --- */
async function previewPreset(presetId) {
  if (presetIsOn(presetId, (stateCache && stateCache.presets_current) || {})) { showBanner("This is already on."); return; }
  try {
    const prev = await api("/api/presets/apply", { method: "POST", body: { preset_id: presetId, dry_run: true } });
    openConfirm(
      "Change this Windows setting?", "Turn On",
      `${prev.summary}\n\nTo undo it later, choose Restore Saved Power Settings.\n${resultNotes(prev, prev.summary)}`,
      async () => {
        const res = await api("/api/presets/apply", { method: "POST", body: { preset_id: presetId, dry_run: false } });
        if (!res.ok) throw new Error(res.output || "Failed to update setting.");
        showResult(res.output || "Setting updated.", res);
        if (healthTabLoadedOnce) await loadBatteryHealth(true);
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  }
}

document.getElementById("presetList").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-preset-id]");
  if (btn) previewPreset(btn.dataset.presetId);
});

document.getElementById("restoreDefaultsBtn").addEventListener("click", async () => {
  try {
    const prev = await api("/api/presets/apply", { method: "POST", body: { preset_id: "restore_windows_defaults", dry_run: true } });
    if (prev.has_backup === false || prev.backup_readable === false) { showBanner(prev.summary); return; }
    openConfirm("Restore Saved Power Settings?", "Restore", `${prev.summary}\n${resultNotes(prev, prev.summary)}`, async () => {
      const res = await api("/api/presets/apply", { method: "POST", body: { preset_id: "restore_windows_defaults", dry_run: false } });
      if (!res.ok) throw new Error(res.output || "Could not restore the saved power settings.");
      showResult(res.output || "Restored the power settings Ally Companion had saved.", res);
      if (healthTabLoadedOnce) await loadBatteryHealth(true);
    });
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("saveDeviceProfileBtn").addEventListener("click", async () => {
  try {
    const editId = (document.getElementById("devEditIdInput").value || "").trim();
    const payload = {
      name: document.getElementById("devNameInput").value,
      mode: document.getElementById("devModeSelect").value,
      host: document.getElementById("devHostInput").value,
      ssh_user: document.getElementById("devUserInput").value,
      mac_address: document.getElementById("devMacInput").value,
      activate: true,
    };
    if (editId) payload.id = editId;
    await api("/api/devices/upsert", {
      method: "POST",
      body: payload,
    });
    document.getElementById("devEditIdInput").value = "";
    showBanner("Saved handheld device profile.");
    await refreshAll(true);
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("resetDeviceProfileFormBtn").addEventListener("click", () => {
  document.getElementById("devEditIdInput").value = "";
  document.getElementById("devNameInput").value = "";
  document.getElementById("devModeSelect").value = "remote_ssh";
  document.getElementById("devHostInput").value = "";
  document.getElementById("devUserInput").value = "";
  document.getElementById("devMacInput").value = "";
});

document.getElementById("devicesListBox").addEventListener("click", async (e) => {
  const editBtn = e.target.closest("button[data-edit-device]");
  if (editBtn) {
    const devs = (stateCache && stateCache.config && stateCache.config.devices) || [];
    const found = devs.find((d) => d && d.id === editBtn.dataset.editDevice);
    if (found) {
      document.getElementById("devEditIdInput").value = found.id || "";
      document.getElementById("devNameInput").value = found.name || "";
      document.getElementById("devModeSelect").value = found.mode === "local_handheld" ? "local_handheld" : "remote_ssh";
      document.getElementById("devHostInput").value = found.host || "";
      document.getElementById("devUserInput").value = found.ssh_user || "";
      document.getElementById("devMacInput").value = found.mac_address || "";
      const detailsEl = document.getElementById("deviceProfileDetails");
      if (detailsEl) detailsEl.open = true;
      document.getElementById("devNameInput").focus();
    }
    return;
  }
  const selBtn = e.target.closest("button[data-select-device]");
  if (selBtn) {
    selBtn.disabled = true;
    try {
      await api("/api/devices/select", { method: "POST", body: { device_id: selBtn.dataset.selectDevice } });
      await refreshAll(true);
    } catch (err) {
      showBanner(err.message, true);
    } finally {
      selBtn.disabled = false;
    }
    return;
  }
  const wakeBtn = e.target.closest("button[data-wake-mac]");
  if (wakeBtn) {
    try {
      await api("/api/devices/wake", { method: "POST", body: { mac_address: wakeBtn.dataset.wakeMac } });
      showBanner(WAKE_SENT);
    } catch (err) {
      showBanner(err.message, true);
    }
    return;
  }
  const remBtn = e.target.closest("button[data-remove-device]");
  if (remBtn) {
    remBtn.disabled = true;
    try {
      await api("/api/devices/remove", { method: "POST", body: { device_id: remBtn.dataset.removeDevice } });
      await refreshAll(true);
    } catch (err) {
      showBanner(err.message, true);
    } finally {
      remBtn.disabled = false;
    }
  }
});

document.getElementById("saveNexusKeyBtn").addEventListener("click", () => saveNexusKeyFromInput("settingsNexusKeyInput"));
document.getElementById("clearNexusKeyBtn").addEventListener("click", (e) => clearStoredNexusKey(e.currentTarget));

document.getElementById("exportConfigBtn").addEventListener("click", async () => {
  try {
    const cfg = await api("/api/config/export");
    const blob = new Blob([JSON.stringify(cfg, null, 2) + "\n"], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "Ally Companion settings.json";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("importConfigFileInput").addEventListener("change", async (e) => {
  const f = e.target.files && e.target.files[0];
  if (!f) return;
  try {
    const text = await f.text();
    openConfirm("Load these settings?", "Load Settings",
      `${f.name} replaces the settings of this app, including which handheld it uses. Your games, saves and mods are not touched. To keep a copy of the current settings, use Export Settings first.`,
      async () => {
        await api("/api/config/import", { method: "POST", body: { raw_json: text } });
        await showLook(null);
        showBanner("Settings loaded. If the handheld does not connect, open the Setup Wizard and pair this computer.");
      });
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    e.target.value = "";
  }
});

document.getElementById("syncNowBtn").addEventListener("click", async () => {
  const btn = document.getElementById("syncNowBtn");
  btn.disabled = true;
  try {
    const res = await turn("syncNowBtn", async () => {
      const made = await api("/api/sync/run", { method: "POST", body: { mirror_saves: false } });
      await refreshAll(true);
      return made;
    });
    showResult("Your settings now match on this computer and the handheld.", res.preferences);
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("previewSdNtfsBtn").addEventListener("click", async () => {
  const btn = document.getElementById("previewSdNtfsBtn");
  const drive = (document.getElementById("sdFormatDriveSelect").value || "D").trim().toUpperCase();
  const label = document.getElementById("sdFormatLabelInput").value.trim();
  const box = document.getElementById("sdNtfsPreviewBox");
  const confirmRow = document.getElementById("sdNtfsConfirmRow");
  const confirmInp = document.getElementById("sdFormatConfirmInput");
  btn.disabled = true;
  try {
    const prev = await api("/api/storage/migrate-sd-ntfs", {
      method: "POST",
      body: { drive_letter: drive, volume_label: label, dry_run: true },
    });
    const reqTok = prev.required_confirm_token || `FORMAT-${drive}-TO-NTFS`;
    if (prev.can_proceed === false) {
      confirmRow.hidden = true;
      box.innerHTML = `<strong>${esc(prev.drive_letter)}: can't be converted yet</strong><ul class="clean">${(prev.warnings || []).map((w) => `<li>${esc(w)}</li>`).join("")}</ul><div>Then choose Check the Card again.</div>`;
      return;
    }
    const stepsHtml = (prev.safety_steps || []).map((s) => `<li>${esc(s)}</li>`).join("");
    const holds = prev.used_files ? `It holds ${prev.used_files === 1 ? "1 file" : `${Number(prev.used_files).toLocaleString()} files`} (${fmtGib(prev.used_bytes)}).` : "It is empty.";
    box.innerHTML =
      `<div><strong>Ready to convert ${esc(prev.drive_letter)}: from ${esc(prev.source_fs)} to NTFS.</strong> ${holds} What happens:</div>` +
      `<ol style="margin:0;padding-inline-start:22px;">${stepsHtml}</ol>` +
      (prev.warnings || []).map((w) => `<div class="pill warn">${esc(w)}</div>`).join("") +
      `<div>You can stop until step 3. After that, keep the charger plugged in until it is done.</div>` +
      `<div>To go ahead, type <code>${esc(reqTok)}</code> below.</div>`;
    confirmInp.placeholder = `Type ${reqTok} to confirm`;
    confirmInp.dataset.expectedToken = reqTok;
    confirmInp.value = "";
    confirmRow.hidden = false;
  } catch (err) {
    confirmRow.hidden = true;
    box.textContent = err.message;
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("sdFormatDriveSelect").addEventListener("change", () => {
  const confirmRow = document.getElementById("sdNtfsConfirmRow");
  const confirmInp = document.getElementById("sdFormatConfirmInput");
  const box = document.getElementById("sdNtfsPreviewBox");
  if (confirmRow) confirmRow.hidden = true;
  if (confirmInp) {
    confirmInp.value = "";
    delete confirmInp.dataset.expectedToken;
  }
  if (box) box.textContent = "";
});

document.getElementById("resumeSdRestoreBtn").addEventListener("click", async () => {
  const btn = document.getElementById("resumeSdRestoreBtn");
  const drive = (document.getElementById("sdFormatDriveSelect").value || "D").trim().toUpperCase();
  btn.disabled = true;
  try {
    const prev = await api("/api/storage/resume-sd-restore", {
      method: "POST",
      body: { drive_letter: drive, dry_run: true },
    });
    const others = (prev.other_backups || []).length;
    openConfirm(
      `Finish Restoring ${prev.drive_letter}:?`, "Restore",
      `Copies ${prev.files === 1 ? "1 file" : `${Number(prev.files).toLocaleString()} files`} (${fmtGib(prev.bytes)}) back to ${prev.drive_letter}: and checks them. Nothing is erased, and files already on the card are not replaced.\n\nBackup: ${prev.staging_path}\nMade: ${fmtLocalTime(prev.created_at)}` +
        (others ? `\n${others === 1 ? "One older backup" : `${others} older backups`} of this card stay where they are.` : "") +
        "\n\nKeep the handheld plugged in until this finishes.",
      async () => {
        const res = await api("/api/storage/resume-sd-restore", {
          method: "POST",
          body: { drive_letter: drive, staging_path: prev.staging_path, dry_run: false },
        });
        trackBackgroundJob(res.job);
      }
    );
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("runSdNtfsBtn").addEventListener("click", async () => {
  const btn = document.getElementById("runSdNtfsBtn");
  const drive = (document.getElementById("sdFormatDriveSelect").value || "D").trim().toUpperCase();
  const label = document.getElementById("sdFormatLabelInput").value.trim();
  const confirmInp = document.getElementById("sdFormatConfirmInput");
  const typed = confirmInp.value.trim();
  const expected = confirmInp.dataset.expectedToken || `FORMAT-${drive}-TO-NTFS`;
  if (typed !== expected) {
    showBanner(`Type ${expected} in the box first. This is a safety check, because the card will be erased.`, true);
    return;
  }
  btn.disabled = true;
  try {
    const res = await api("/api/storage/migrate-sd-ntfs", {
      method: "POST",
      body: {
        drive_letter: drive,
        volume_label: label,
        confirm_token: typed,
        dry_run: false,
        async_job: true,
      },
    });
    document.getElementById("sdNtfsConfirmRow").hidden = true;
    confirmInp.value = "";
    if (res.job) {
      trackBackgroundJob(res.job);
    } else {
      showBanner(`Converted ${drive}: to NTFS and put your files back. Every file was checked.`);
      await refreshAll(true);
    }
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

/* --- Progressive Phone Companion Modal (Enable First -> Live Countdown QR -> Turn Off) --- */
const mobilePairDlg = document.getElementById("mobilePairDialog");

function stopMobileQrCountdown() {
  if (mobileQrTimer) {
    clearInterval(mobileQrTimer);
    mobileQrTimer = null;
  }
}

mobilePairDlg.addEventListener("close", () => {
  mobilePairDlg.returnValue = "";
  stopMobileQrCountdown();
});

function renderMobilePairedDevices(devices) {
  const box = document.getElementById("mobilePairedDevicesBox");
  const list = devices || [];
  document.getElementById("revokeAllPhonesBtn").hidden = !list.length;
  if (!list.length) {
    box.innerHTML = "<div>No phones are paired yet.</div>";
    return;
  }
  box.innerHTML = list.map((d) =>
    `<div class="row-between" style="border-bottom:1px solid var(--border); padding-bottom:8px;">
      <div><strong>${esc(d.client_name || "Mobile Phone")}</strong> <span class="pill">${esc(d.platform || "mobile")}</span><br><span style="font-size:0.8rem;">Paired: ${esc(fmtLocalTime(d.paired_at))}</span></div>
      <button class="btn danger compact" type="button" data-revoke-mobile-id="${esc(d.client_id)}">Remove</button>
    </div>`
  ).join("");
}

function startMobileQrCountdown(ttlSec) {
  stopMobileQrCountdown();
  mobileQrExpiresAtMs = Date.now() + Math.max(1, Number(ttlSec || 120)) * 1000;
  const tick = () => {
    const el = document.getElementById("mobileQrCountdownSpan");
    if (!el) { stopMobileQrCountdown(); return; }
    const rem = Math.max(0, Math.ceil((mobileQrExpiresAtMs - Date.now()) / 1000));
    if (rem <= 0) {
      el.textContent = "expired, choose New Code";
      stopMobileQrCountdown();
    } else {
      el.textContent = `expires in ${rem}s`;
    }
  };
  tick();
  mobileQrTimer = setInterval(tick, 1000);
}

async function startMobileQrSession() {
  const qrBox = document.getElementById("mobilePairQrBox");
  stopMobileQrCountdown();
  qrBox.innerHTML = '<div class="muted"><span class="spinner" aria-hidden="true"></span> Making a code...</div>';
  try {
    const res = await api("/api/mobile/pair-start", { method: "POST", body: {} });
    const svgB64 = btoa(unescape(encodeURIComponent(res.qr_svg || "")));
    const ttl = Math.round(res.ttl_seconds || 120);
    qrBox.innerHTML =
      `<img src="data:image/svg+xml;base64,${svgB64}" alt="QR code for pairing a phone" style="max-inline-size:320px; width:100%; border-radius:10px; background:#fff; padding:6px;">` +
      `<div style="font-size:0.9rem;">Or type this code: <strong><code>${esc(res.manual_code)}</code></strong> (<span id="mobileQrCountdownSpan">expires in ${esc(ttl)}s</span>)</div>` +
      `<details class="muted" style="font-size:0.8rem; word-break:break-all;"><summary>Technical details</summary>Address: <code>${esc((res.endpoints || []).join(", "))}</code><br>Security fingerprint: <code>${esc(res.spki_sha256)}</code></details>`;
    startMobileQrCountdown(ttl);
    renderMobilePairedDevices(res.devices || []);
  } catch (err) {
    qrBox.innerHTML = `<div class="muted">Could not make a code. ${esc(err.message)}</div>`;
  }
}

function syncMobileDialogViews() {
  const phoneCap = (stateCache && stateCache.capabilities && stateCache.capabilities.capabilities && stateCache.capabilities.capabilities.phone_companion) || null;
  const isReady = phoneCap ? phoneCap.state === "ready" : false;
  const setupView = document.getElementById("mobilePairSetupView");
  const activeView = document.getElementById("mobilePairActiveView");
  const fbEl = document.getElementById("mobileSetupFeedback");
  if (fbEl) fbEl.textContent = "";
  if (isReady) {
    setupView.hidden = true;
    activeView.hidden = false;
    startMobileQrSession();
  } else {
    stopMobileQrCountdown();
    setupView.hidden = false;
    activeView.hidden = true;
  }
}

document.getElementById("openMobilePairBtn").addEventListener("click", () => {
  mobilePairDlg.showModal();
  syncMobileDialogViews();
});

document.getElementById("enablePhoneCompanionBtn").addEventListener("click", async (e) => {
  const fb = document.getElementById("mobileSetupFeedback");
  try {
    await executeCapabilitySetup("phone_companion", "enable_phone_companion", null, e.currentTarget, fb);
    syncMobileDialogViews();
  } catch (_) {}
});

document.getElementById("disablePhoneCompanionBtn").addEventListener("click", async (e) => {
  try {
    stopMobileQrCountdown();
    await executeCapabilitySetup("phone_companion", "disable_phone_companion", null, e.currentTarget);
    syncMobileDialogViews();
  } catch (_) {}
});

document.getElementById("refreshMobileQrBtn").addEventListener("click", startMobileQrSession);

document.getElementById("rotateMobileTlsBtn").addEventListener("click", () => {
  mobilePairDlg.close();
  openConfirm(
    "Reset Phone Security?", "Reset",
    "Every paired phone will be removed and must be paired again with a new QR code. Do this if someone else may have used this computer.",
    async () => {
      const res = await api("/api/mobile/rotate-tls", { method: "POST", body: {} });
      showBanner(`Phone security was reset. Phones to pair again: ${Number(res.revoked_count || 0)}.`);
    }
  );
});

document.getElementById("revokeAllPhonesBtn").addEventListener("click", async () => {
  try {
    const res = await api("/api/mobile/revoke", { method: "POST", body: { revoke_all: true } });
    renderMobilePairedDevices(res.devices || []);
    showBanner(`Phones removed: ${res.revoked_count || 0}.`);
  } catch (err) {
    showBanner(err.message, true);
  }
});

document.getElementById("mobilePairedDevicesBox").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-revoke-mobile-id]");
  if (!btn) return;
  btn.disabled = true;
  try {
    const res = await api("/api/mobile/revoke", { method: "POST", body: { client_id: btn.dataset.revokeMobileId } });
    renderMobilePairedDevices(res.devices || []);
    showBanner("The phone was removed. It can no longer connect.");
  } catch (err) {
    showBanner(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

function resolveUrlRequestedTab() {
  const validTabs = new Set(["overview", "storage", "saves", "playtime", "mods", "emulation", "streaming", "safety", "help"]);
  try {
    if (typeof location === "undefined" || !location) return "";
    const params = new URLSearchParams(location.search || "");
    const qTab = (params.get("tab") || "").trim().toLowerCase();
    if (validTabs.has(qTab)) return qTab;
    const rawHash = (location.hash || "").replace(/^#/, "").trim().toLowerCase();
    const cleanHash = rawHash.startsWith("tab-") ? rawHash.slice(4) : rawHash;
    if (validTabs.has(cleanHash)) return cleanHash;
  } catch (_) {}
  return "";
}

if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("hashchange", () => {
    const hashTab = resolveUrlRequestedTab();
    if (hashTab) switchTab(hashTab);
  });
}

document.getElementById("refreshBtn").addEventListener("click", () => refreshAll(true));
renderModGuides();
const ALL_PAGES = pageTabs().map((b) => b.dataset.tab);  // the order for Reset
orderPages();
const initialRequestedTab = resolveUrlRequestedTab() || look.start_tab;
if (initialRequestedTab) {
  switchTab(initialRequestedTab);
}
/* The computers that may sign in to the handheld. */
let computersFor = ""; // the handheld whose list is shown
const thisHandheld = () => `${stateCache.config.active_device_id || ""}:${stateCache.config.host || ""}`;
function showComputers() {
  const card = document.getElementById("computersCard");
  const mode = stateCache && stateCache.mode;
  card.hidden = !(isConnected && (mode === "remote_ssh" || mode === "demo"));
  if (card.hidden) computersFor = "";
  else if (!document.getElementById("tab-safety").hidden && computersFor !== thisHandheld()) loadComputers();
}
async function loadComputers() {
  const box = document.getElementById("computersBox");
  const device = thisHandheld();
  if (computersFor !== device || !box.children.length) box.innerHTML = waiting("Asking the handheld...", 3);
  try {
    const answer = await api("/api/computers");
    if (thisHandheld() !== device || (stateCache.mode !== "demo" && answer.device !== device)) return; // another one was chosen meanwhile
    box.innerHTML = answer.computers.map((c) => {
      const name = c.name || (c.from_app ? (c.comment.includes("macos") ? "A Mac" : c.comment.includes("windows") ? "A Windows PC" : "A computer") : "Another key");
      const seen = c.last_seen ? `Last used ${fmtAgo(c.last_seen)}. ` : "";
      const more = c.this_one ? "You are using it now" : !c.from_app ? `${seen}Added by hand, not by Ally Companion${c.comment ? `: ${c.comment}` : ""}`
        : seen || "Its name appears once it uses this version of the app";
      return `<div class="row-between"><div><strong>${esc(name)}</strong><div class="muted">${esc(more)}</div></div>${c.can_remove
        ? `<button class="btn compact danger" type="button" data-remove-computer="${esc(c.fingerprint)}" data-device="${esc(answer.device || "")}" data-name="${esc(name)}">Remove</button>` : ""}</div>`;
    }).join("") || '<p class="muted" style="margin:0;">The handheld keeps no list that the app can read.</p>';
    computersFor = device;
  } catch (err) {
    if (thisHandheld() !== device) return;
    computersFor = "";
    box.innerHTML = `<p class="muted" style="margin:0;">${esc(err.message)}</p>`;
  }
}
document.getElementById("refreshComputersBtn").addEventListener("click", () => turn("refreshComputersBtn", loadComputers));
document.getElementById("computersBox").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-remove-computer]");
  if (!btn) return;
  openConfirm(
    `Remove ${btn.dataset.name}?`, "Remove",
    "It can't manage this handheld any more until you pair it again. Your games, saves and backups stay as they are, and your other computers stay connected.",
    async () => {
      await api("/api/computers/remove", { method: "POST", body: { fingerprint: btn.dataset.removeComputer, device: btn.dataset.device } });
      await loadComputers();
      // The button that was pressed is gone.
      confirmDlg.addEventListener("close", () => document.getElementById("refreshComputersBtn").focus(), { once: true });
    },
  );
});

/* Tell the app when this window opens and closes, so closing it also quits the app. */
const PAGE_ID = `${Date.now()}-${Math.random()}`;
const notePage = (open) => api("/api/page", { method: "POST", body: { id: PAGE_ID, open }, keepalive: true }).catch(() => {});
window.addEventListener("pagehide", () => notePage(false));
window.addEventListener("pageshow", () => notePage(true));

/* Reading the handheld takes a few seconds, so show how it looked last time until the live answer arrives. */
api("/api/overview?cached=1").then((res) => {
  if (!stateCache && res.snapshot) renderState(res.snapshot);
}).catch(() => {});
refreshAll(false).then(() => {
  // Open the tab again so it can load what it skipped while there was no connection.
  const openTab = document.querySelector('.nav button[role="tab"][aria-selected="true"]');
  switchTab(resolveUrlRequestedTab() || (openTab && openTab.dataset.tab) || "overview");
  // Last, so that nothing else on the page waits for it.
  loadUpdateInfo().then(showLastUpdate).catch(() => {});
});
</script>
</body>
</html>
"""


@functools.cache
def app_icon() -> str:
    """The app's icon inside the page. A browser window without one shows the browser's own globe in the taskbar."""
    return "data:image/png;base64," + base64.b64encode(generate_icon_png(256)).decode("ascii")


def render_console_html(
    token: str, *, auto_open_wizard: bool = False, csp_nonce: str = "", appearance: dict[str, Any] | None = None
) -> str:
    """Render the single-page localhost Web Console HTML with embedded CSPRNG token.

    ``csp_nonce`` must match the nonce in the response's Content-Security-Policy, or the script will not run.
    """
    safe_token_json = json.dumps(str(token)).replace("</", "<\\/")
    help_cards_html = _render_help_html()
    packaged_guides_json = json.dumps(get_mod_guides()).replace("</", "<\\/")
    look = clean_appearance(appearance)
    look_json = json.dumps(look).replace("<", "\\u003c")  # a theme can have any name
    auto_wiz_js = "true" if auto_open_wizard else "false"
    return (
        _CONSOLE_HTML_TEMPLATE.replace("__CSP_NONCE__", html.escape(csp_nonce, quote=True))
        .replace("__SAFE_TOKEN_JSON__", safe_token_json)
        .replace("__AUTO_WIZ_JS__", auto_wiz_js)
        .replace("__PACKAGED_MOD_GUIDES__", packaged_guides_json)
        .replace("__HELP_CARDS_HTML__", help_cards_html)
        .replace("__EMU_GUIDE__", render_emudeck_steps("mods-guide"))
        .replace("__EMU_TABLE__", render_emulator_table())
        .replace("__PAIR_PAGE__", PAIR_PAGE)
        .replace("__GUIDE_PAGE__", GUIDE_PAGE)
        .replace("__APP_ICON__", app_icon())
        .replace("__ICON_CSS__", icon_css())
        .replace("__THEME_CSS__", css(look))
        .replace("__APPEARANCE_JSON__", look_json)  # last, so that nothing in it is taken for a placeholder
    )
