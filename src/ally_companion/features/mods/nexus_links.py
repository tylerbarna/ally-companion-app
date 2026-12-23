"""Links from the "Mod Manager Download" button on Nexus Mods: the waiting list, and fetching the file.

A link holds a one-time download token for the person who clicked it. It stays in the queue file, and the
browser only ever sees an id.
"""

from __future__ import annotations

import contextlib
import json
import time
import urllib.error
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...config import config_dir
from ...safety import SafetyViolationError, validate_single_folder_name, write_json_atomic
from .sources import _http_get_json, _sanitize_https_url, download_mod_file, parse_nxm_uri

API = "https://api.nexusmods.com/v1/games"
ASK_AGAIN = "This download link has expired. Choose Mod Manager Download on Nexus Mods again."


def _queue_file(queue_dir: Path | None) -> Path:
    return (queue_dir if queue_dir is not None else config_dir()) / "nxm_queue.json"


def _read(queue_dir: Path | None) -> list[dict[str, Any]]:
    """Return the usable rows, each with the parts of its link."""
    path = _queue_file(queue_dir)
    rows: Any = []
    if path.is_file() and not path.is_symlink():
        with contextlib.suppress(OSError, ValueError):
            rows = json.loads(path.read_text(encoding="utf-8"))
    good = []
    for row in rows if isinstance(rows, list) else []:
        with contextlib.suppress(SafetyViolationError, AttributeError):
            link = parse_nxm_uri(str(row.get("uri") or ""))
            good.append({**link, "id": f"{link['domain']}-{link['mod_id']}-{link['file_id']}", "row": row})
    return good


def _is_expired(link: dict[str, Any]) -> bool:
    return bool(link["expires"] and link["expires"] <= time.time())


def waiting_links(queue_dir: Path | None = None) -> list[dict[str, Any]]:
    """List the links that wait to be installed, newest first, without their download tokens."""
    return [
        {
            "id": link["id"],
            "domain": link["domain"],
            "mod_id": link["mod_id"],
            "received_at": str(link["row"].get("received_at") or ""),
            "expired": _is_expired(link),
        }
        for link in reversed(_read(queue_dir))
    ]


def remove_link(link_id: str, queue_dir: Path | None = None) -> None:
    kept = [link["row"] for link in _read(queue_dir) if link["id"] != link_id]
    write_json_atomic(_queue_file(queue_dir), kept, mode=0o600)


def _ask_nexus(path: str, api_key: str) -> Any:
    try:
        return _http_get_json(f"{API}/{path}", timeout=20, headers={"apikey": api_key})
    except urllib.error.HTTPError as exc:
        raise SafetyViolationError({
            400: ASK_AGAIN,
            401: "Nexus Mods did not accept your key. Save it again under Nexus Mods.",
            403: ASK_AGAIN + " Use the same Nexus Mods account that your key belongs to.",
            404: "This file is no longer on Nexus Mods.",
            410: ASK_AGAIN,
            429: "Nexus Mods has had too many requests from your account. Try again in an hour.",
        }.get(exc.code, f"Nexus Mods is having a problem (error {exc.code}). Try again later.")) from exc
    except (OSError, ValueError) as exc:
        raise SafetyViolationError("Could not reach Nexus Mods. Check your internet connection.") from exc


def download_link(
    link_id: str,
    api_key: str,
    folder: Path,
    *,
    max_bytes: int,
    on_progress: Callable[[int, int], None] = lambda _done, _total: None,
    queue_dir: Path | None = None,
) -> Path:
    """Download the file behind a waiting link into folder. ``on_progress`` may raise to stop."""
    link = next((item for item in _read(queue_dir) if item["id"] == link_id), None)
    if link is None:
        raise SafetyViolationError("That download is no longer in the list.")
    if not api_key:
        raise SafetyViolationError("Save your Nexus Mods key first. It is free with a Nexus Mods account.")
    if _is_expired(link):
        raise SafetyViolationError(ASK_AGAIN)

    base = f"{link['domain']}/mods/{link['mod_id']}/files/{link['file_id']}"
    info = _ask_nexus(f"{base}.json", api_key)
    info = info if isinstance(info, dict) else {}
    name = validate_single_folder_name(str(info.get("file_name") or ""), "file name from Nexus Mods")
    if not name.lower().endswith((".zip", ".7z")):
        raise SafetyViolationError(
            f"{name} is not a .zip or .7z file, so it cannot be installed here. Look for another version of the mod."
        )
    size = int(info.get("size_in_bytes") or 0)
    if size > max_bytes:
        raise SafetyViolationError("This file is too large to install from here.")

    token = {k: link[k] for k in ("key", "expires", "user_id") if link[k]}
    places = _ask_nexus(f"{base}/download_link.json" + (f"?{urllib.parse.urlencode(token)}" if token else ""), api_key)
    urls = [_sanitize_https_url(p.get("URI")) for p in places if isinstance(p, dict)] if isinstance(places, list) else []
    url = next((u for u in urls if u), "")
    if not url:
        raise SafetyViolationError("Nexus Mods did not give a download address. Try again later.")

    target = folder / name
    # The key is for the Nexus Mods API only, so it is not sent to the server that holds the file.
    download_mod_file(url, target, max_bytes=max_bytes, on_progress=on_progress, size=size)
    return target
