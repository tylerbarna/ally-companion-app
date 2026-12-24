"""Public mod catalog, lenient SMAPI manifest parser, and optional Nexus metadata clients."""

from __future__ import annotations

import contextlib
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ... import __version__
from ...safety import SafetyViolationError, local_iso_now, write_json_atomic

USER_AGENT = f"AllyCompanion/{__version__}"

CURATED_GITHUB_RELEASES: list[dict[str, str]] = [
    {
        "adapter": "smapi",
        "repo": "Pathoschild/SMAPI",
        "asset": r"installer\.zip$",
        "name": "SMAPI (Stardew Modding API)",
        "description": "Lets Stardew Valley load mods.",
        "package": "Pathoschild-SMAPI",
        "setup": "Choose Install. After that, Steam needs one line, which the Installed page shows.",
        "phone_note": "Afterwards Steam needs one line. The Mods page in Ally Companion on your computer shows it.",
    },
    {
        "adapter": "balatro",
        "repo": "ethangreen-dev/lovely-injector",
        "asset": r"windows-msvc\.zip$",
        "package": "Thunderstore-lovely",
        "name": "Lovely Injector",
        "description": "Lets Balatro load mods. Most mods also need Steamodded.",
        "setup": "Choose Add Mod and pick the file. It goes into the game's folder.",
    },
    {
        "adapter": "celeste",
        "repo": "EverestAPI/Everest",
        "site": "https://github.com/EverestAPI/Olympus",
        "name": "Everest",
        "description": "Lets Celeste load mods.",
        "setup": "Get it with Olympus, an installer you run on the handheld.",
    },
    {
        "adapter": "hollow-knight",
        "repo": "TheMulhima/Lumafly",
        "name": "Lumafly",
        "description": "Adds the Modding API, which lets Hollow Knight load mods.",
        "setup": "You run it on the handheld. Read the Setup Guide first: it may need an older version of the game.",
    },
    {
        "adapter": "bepinex",
        "repo": "BepInEx/BepInEx",
        "asset": r"win_x64.*\.zip$",
        "name": "BepInEx",
        "description": "Lets many Unity games load mods.",
        "setup": "Choose Add Mod and pick the file. It goes into the game's folder.",
    },
]

def _strip_jsonc_comments_and_trailing_commas(raw_text: str) -> str:
    """Strip UTF-8 BOM, // and /* */ comments outside JSON strings, and trailing commas before } or ]."""
    src = (raw_text or "").lstrip("\ufeff")
    chars: list[str] = []
    in_string = False
    escape = False
    idx = 0
    length = len(src)

    while idx < length:
        ch = src[idx]
        if in_string:
            if escape:
                chars.append(ch)
                escape = False
            elif ch == "\\":
                chars.append(ch)
                escape = True
            elif ch == '"':
                chars.append(ch)
                in_string = False
            elif ch == "\t":
                chars.append("\\t")
            elif ord(ch) < 32 and ch not in ("\r", "\n"):
                chars.append(" ")
            else:
                chars.append(ch)
            idx += 1
            continue

        if ch == '"':
            in_string = True
            chars.append(ch)
            idx += 1
            continue

        if ch == "/" and idx + 1 < length and src[idx + 1] == "/":
            idx += 2
            while idx < length and src[idx] not in ("\r", "\n"):
                idx += 1
            continue

        if ch == "/" and idx + 1 < length and src[idx + 1] == "*":
            idx += 2
            while idx + 1 < length and not (src[idx] == "*" and src[idx + 1] == "/"):
                idx += 1
            idx = min(length, idx + 2)
            continue

        chars.append(ch)
        idx += 1

    no_comments = "".join(chars)
    # Remove trailing commas outside string literals before closing } or ].
    out: list[str] = []
    in_str = False
    esc = False
    n_len = len(no_comments)
    i = 0
    while i < n_len:
        c = no_comments[i]
        if in_str:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if c == ",":
            j = i + 1
            while j < n_len and no_comments[j] in (" ", "\t", "\r", "\n"):
                j += 1
            if j < n_len and no_comments[j] in ("}", "]"):
                i += 1
                continue
        out.append(c)
        i += 1
    return "".join(out)


def parse_lenient_manifest_json(raw_text: str) -> dict[str, Any]:
    """Parse SMAPI or JSONC manifest.json files containing UTF-8 BOMs, comments, and trailing commas."""
    cleaned = _strip_jsonc_comments_and_trailing_commas(raw_text).strip()
    if not cleaned:
        raise SafetyViolationError("Mod manifest.json is empty.")
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise SafetyViolationError(f"Invalid mod manifest.json syntax: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SafetyViolationError("Mod manifest.json root must be a JSON object.")

    result = dict(parsed)
    key_lookup = {str(k).lower(): v for k, v in result.items()}
    uid_val = key_lookup.get("uniqueid")
    if uid_val is not None and "UniqueID" not in result:
        result["UniqueID"] = str(uid_val).strip()
    elif isinstance(result.get("UniqueID"), str):
        result["UniqueID"] = result["UniqueID"].strip()

    ver_val = key_lookup.get("version")
    if isinstance(ver_val, dict):
        maj = ver_val.get("MajorVersion", ver_val.get("majorVersion", 0))
        min_v = ver_val.get("MinorVersion", ver_val.get("minorVersion", 0))
        pat = ver_val.get("PatchVersion", ver_val.get("patchVersion", 0))
        pre = ver_val.get("PrereleaseTag", ver_val.get("prereleaseTag", ""))
        ver_str = f"{maj}.{min_v}.{pat}" + (f"-{pre}" if pre else "")
        result["Version"] = ver_str
    elif ver_val is not None and "Version" not in result:
        result["Version"] = str(ver_val).strip()
    elif isinstance(result.get("Version"), str):
        result["Version"] = result["Version"].strip()

    name_val = key_lookup.get("name")
    if name_val is not None and "Name" not in result:
        result["Name"] = str(name_val).strip()

    return result


def _http_get_json(url: str, timeout: int = 12, headers: dict[str, str] | None = None) -> object:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _sanitize_https_url(raw_url: Any) -> str:
    val = str(raw_url or "").strip()
    return val if val.lower().startswith("https://") else ""


def download_mod_file(
    url: str,
    target: Path,
    *,
    max_bytes: int,
    on_progress: Callable[[int, int], None] = lambda _done, _total: None,
    size: int = 0,
    only_from: tuple[str, ...] = (),
) -> None:
    """Download one file. ``on_progress`` may raise to stop. ``only_from`` limits the sites and their subdomains."""

    def check(address: str) -> None:
        host = urllib.parse.urlsplit(address).hostname or ""
        if not _sanitize_https_url(address) or (only_from and not any(host == s or host.endswith(f".{s}") for s in only_from)):
            raise SafetyViolationError("The download address is not secure, so it was not used.")

    check(url)
    request = urllib.request.Request(
        urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]"), headers={"User-Agent": USER_AGENT}
    )
    done = 0
    try:
        with urllib.request.urlopen(request, timeout=30) as resp, target.open("wb") as out:
            check(resp.geturl())
            size = size or int((getattr(resp, "headers", None) or {}).get("Content-Length") or 0)
            if size > max_bytes:
                raise SafetyViolationError("This file is too large to install from here.")
            while chunk := resp.read(256 * 1024):
                done += len(chunk)
                if done > max_bytes:
                    raise SafetyViolationError("This file is too large to install from here.")
                out.write(chunk)
                on_progress(done, size)
    except BaseException as exc:
        target.unlink(missing_ok=True)
        if isinstance(exc, (OSError, http.client.HTTPException)):
            raise SafetyViolationError("The download stopped before it finished. Try again.") from exc
        raise
    if not done or (size and done != size):  # an answer that is cut in its head looks like an empty file
        target.unlink(missing_ok=True)
        raise SafetyViolationError("The download stopped before it finished. Try again.")


def fetch_github_latest_release(owner_repo: str, *, timeout: int = 12) -> dict[str, Any]:
    """Fetch latest stable GitHub Release metadata for a mod or loader."""
    slug = owner_repo.strip().strip("/")
    data = _http_get_json(f"https://api.github.com/repos/{slug}/releases/latest", timeout=timeout)
    if not isinstance(data, dict):
        return {}
    assets = [
        {
            "name": a.get("name", ""),
            "url": _sanitize_https_url(a.get("browser_download_url", "")),
            "size": a.get("size", 0),
        }
        for a in data.get("assets", [])
    ]
    return {
        "repo": slug,
        "tag": data.get("tag_name", ""),
        "name": data.get("name", ""),
        "published_at": data.get("published_at", ""),
        "assets": assets,
    }


def search_smapi_mods(
    mods_query: list[str] | list[dict[str, Any]],
    *,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """Check official SMAPI.io compatibility and update status for installed Stardew mods.

    Accepts either ``list[str]`` (UniqueIDs compared from ``0.0.1``) or ``list[dict]`` entries with
    ``{"id": uid, "installedVersion": ver}`` (or ``UniqueID``/``Version`` keys).
    """
    normalized_mods: list[dict[str, str]] = []
    installed_by_id: dict[str, str] = {}
    for item in mods_query:
        if isinstance(item, str):
            uid = item.strip()
            ver = "0.0.1"
        elif isinstance(item, dict):
            uid = str(item.get("id") or item.get("UniqueID") or item.get("UniqueId") or "").strip()
            ver = str(
                item.get("installedVersion")
                or item.get("version")
                or item.get("Version")
                or "0.0.1"
            ).strip()
        else:
            continue
        if not uid:
            continue
        normalized_mods.append({"id": uid, "installedVersion": ver})
        installed_by_id[uid.lower()] = ver

    if not normalized_mods:
        return []

    payload = json.dumps({"mods": normalized_mods}).encode("utf-8")
    req = urllib.request.Request(
        "https://smapi.io/api/v3.0/mods",
        data=payload,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not isinstance(data, list):
        return []

    enriched: list[dict[str, Any]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        out_item = dict(entry)
        eid = str(out_item.get("id") or "").strip()
        meta_obj = out_item.get("metadata") if isinstance(out_item.get("metadata"), dict) else {}
        disp_name = str(out_item.get("name") or meta_obj.get("name") or eid).strip()
        if disp_name:
            out_item["name"] = disp_name
        inst_ver = installed_by_id.get(eid.lower(), "")
        if inst_ver:
            out_item.setdefault("installedVersion", inst_ver)
            out_item["installed_version"] = inst_ver
        suggested = out_item.get("suggestedUpdate")
        if isinstance(suggested, dict) and suggested.get("version"):
            sug_ver = str(suggested["version"]).strip()
            sug_url = _sanitize_https_url(suggested.get("url"))
            has_upd = bool(sug_ver and sug_ver != inst_ver)
            out_item["has_update"] = has_upd
            if has_upd:
                out_item["suggested_update_version"] = sug_ver
                out_item["latest_version"] = sug_ver
                out_item["suggested_update_url"] = sug_url
            else:
                out_item.setdefault("suggested_update_version", "")
                out_item.setdefault("suggested_update_url", "")
        else:
            out_item.setdefault("has_update", False)
            out_item.setdefault("suggested_update_version", "")
            out_item.setdefault("suggested_update_url", "")
        enriched.append(out_item)
    return enriched


def check_nexus_api_key(api_key: str, *, timeout: int = 12) -> dict[str, Any]:
    """Validate an optional user-supplied Nexus Mods personal API key in read-only mode."""
    cleaned = (api_key or "").strip()
    if not cleaned:
        return {
            "configured": False,
            "valid": False,
            "message": "No Nexus Mods API key configured (optional; manual zip/7z installs work without a key).",
        }
    try:
        data = _http_get_json(
            "https://api.nexusmods.com/v1/users/validate.json",
            timeout=timeout,
            headers={"apikey": cleaned},
        )
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return {"configured": True, "valid": False, "message": "Nexus Mods rejected the supplied API key."}
        return {"configured": True, "valid": False, "message": f"Nexus Mods returned HTTP {exc.code}."}
    except OSError:
        return {"configured": True, "valid": False, "message": "Could not reach Nexus Mods to verify API key."}

    if not isinstance(data, dict):
        return {"configured": True, "valid": False, "message": "Unexpected response from Nexus Mods."}
    return {
        "configured": True,
        "valid": True,
        "name": str(data.get("name") or ""),
        "is_premium": bool(data.get("is_premium", False)),
    }


def fetch_nexus_mod_info(
    domain: str,
    mod_id: int | str,
    api_key: str,
    *,
    timeout: int = 12,
) -> dict[str, Any]:
    """Fetch read-only mod metadata from Nexus Mods REST v1 when a user supplies an API key."""
    clean_domain = (domain or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{2,64}", clean_domain):
        raise SafetyViolationError(f"Invalid Nexus game domain: {domain!r}")
    clean_id = str(mod_id or "").strip()
    if not re.fullmatch(r"\d{1,12}", clean_id):
        raise SafetyViolationError(f"Invalid Nexus mod ID: {mod_id!r}")
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise SafetyViolationError("A Nexus Mods API key is required for direct Nexus metadata lookup.")

    url = f"https://api.nexusmods.com/v1/games/{clean_domain}/mods/{clean_id}.json"
    try:
        data = _http_get_json(url, timeout=timeout, headers={"apikey": clean_key})
    except urllib.error.HTTPError as exc:
        raise SafetyViolationError(f"Nexus Mods metadata request failed with HTTP {exc.code}.") from exc
    except OSError as exc:
        raise SafetyViolationError("Could not connect to Nexus Mods API.") from exc

    if not isinstance(data, dict):
        return {}
    return {
        "domain": clean_domain,
        "mod_id": int(clean_id),
        "name": str(data.get("name") or ""),
        "summary": str(data.get("summary") or ""),
        "version": str(data.get("version") or ""),
        "author": str(data.get("author") or ""),
        "updated_time": str(data.get("updated_time") or ""),
        "endorsement_count": int(data.get("endorsement_count") or 0),
        "mod_url": f"https://www.nexusmods.com/{clean_domain}/mods/{clean_id}",
    }


def curated_loaders(adapter: str, query: str = "", *, live: bool = False, timeout: int = 12) -> list[dict[str, Any]]:
    """Return the mod loaders for one mod tool. ``live`` adds the newest version and its Windows file."""
    clean_adapter, q = adapter, query.strip().lower()
    results: list[dict[str, Any]] = []
    for item in CURATED_GITHUB_RELEASES:
        if clean_adapter not in ("", "all", "generic") and item["adapter"] != clean_adapter:
            continue
        if q and q not in item["name"].lower() and q not in item["description"].lower() and q not in item["repo"].lower():
            continue
        entry: dict[str, Any] = {
            "source": "github",
            "adapter": item["adapter"],
            "name": item["name"],
            "repo": item["repo"],
            "description": item["description"],
            "setup": item["setup"],
            "package": item.get("package", ""),
            **({"phone_note": item["phone_note"]} if "phone_note" in item else {}),
            "version": "",
            "download_url": item.get("site") or f"https://github.com/{item['repo']}/releases/latest",
        }
        if live:
            try:
                rel = fetch_github_latest_release(item["repo"], timeout=timeout)
                if rel.get("tag"):
                    entry["version"] = str(rel["tag"])
                # The first file of a release is often the one for a Mac or Linux.
                for asset in rel.get("assets") or []:
                    url = _sanitize_https_url(asset.get("url"))
                    if url and item.get("asset") and re.search(item["asset"], str(asset.get("name") or "")):
                        entry.update(download_url=url, is_file=True)
                        break
            except OSError:
                pass
        results.append(entry)
    return results


_BAD_LINK = "This Nexus link is not complete. On the mod's page, choose Mod Manager Download again."
_NXM_DOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_NXM_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_MAX_NXM_QUEUE_ENTRIES = 50


def parse_nxm_uri(raw_uri: str) -> dict[str, Any]:
    """Validate and parse a Nexus Mods ``nxm://<domain>/mods/<mod_id>/files/<file_id>`` URI."""
    cleaned = (raw_uri or "").strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        cleaned = cleaned[1:-1].strip()
    if not cleaned or any(ord(ch) < 32 for ch in cleaned):
        raise SafetyViolationError(_BAD_LINK)

    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "nxm":
        raise SafetyViolationError(_BAD_LINK)

    domain = (parsed.netloc or "").strip().lower()
    if not _NXM_DOMAIN_RE.fullmatch(domain):
        raise SafetyViolationError(_BAD_LINK)

    path_parts = [seg for seg in (parsed.path or "").split("/") if seg]
    if len(path_parts) != 4 or path_parts[0].lower() != "mods" or path_parts[2].lower() != "files":
        raise SafetyViolationError(_BAD_LINK)
    if not path_parts[1].isdigit() or not path_parts[3].isdigit():
        raise SafetyViolationError(_BAD_LINK)
    mod_id = int(path_parts[1])
    file_id = int(path_parts[3])
    if mod_id <= 0 or file_id <= 0:
        raise SafetyViolationError(_BAD_LINK)

    qmap = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
    dl_key = ""
    if qmap.get("key"):
        cand_key = qmap["key"][0].strip()
        if not _NXM_KEY_RE.fullmatch(cand_key):
            raise SafetyViolationError(_BAD_LINK)
        dl_key = cand_key

    expires: int | None = None
    if qmap.get("expires"):
        cand_exp = qmap["expires"][0].strip()
        if not cand_exp.isdigit() or int(cand_exp) <= 0:
            raise SafetyViolationError(_BAD_LINK)
        expires = int(cand_exp)

    user_id: int | None = None
    if qmap.get("user_id"):
        cand_uid = qmap["user_id"][0].strip()
        if not cand_uid.isdigit() or int(cand_uid) <= 0:
            raise SafetyViolationError(_BAD_LINK)
        user_id = int(cand_uid)

    canonical_query_items: list[tuple[str, str]] = []
    if dl_key:
        canonical_query_items.append(("key", dl_key))
    if expires is not None:
        canonical_query_items.append(("expires", str(expires)))
    if user_id is not None:
        canonical_query_items.append(("user_id", str(user_id)))
    canonical_uri = f"nxm://{domain}/mods/{mod_id}/files/{file_id}"
    if canonical_query_items:
        canonical_uri += "?" + urllib.parse.urlencode(canonical_query_items)

    return {
        "uri": canonical_uri,
        "domain": domain,
        "mod_id": mod_id,
        "file_id": file_id,
        "key": dl_key,
        "expires": expires,
        "user_id": user_id,
    }


def stage_nxm_uri(raw_uri: str, *, queue_dir: Path | None = None) -> dict[str, Any]:
    """Validate an ``nxm://`` URI and atomically append/update it in ``nxm_queue.json``."""
    from ...config import config_dir

    info = parse_nxm_uri(raw_uri)
    target_dir = queue_dir if queue_dir is not None else config_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    queue_file = target_dir / "nxm_queue.json"

    existing: list[dict[str, Any]] = []
    if queue_file.is_file() and not queue_file.is_symlink():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            loaded = json.loads(queue_file.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                existing = [row for row in loaded if isinstance(row, dict)]

    now_iso = local_iso_now()
    deduped = [
        row
        for row in existing
        if not (
            row.get("domain") == info["domain"]
            and row.get("mod_id") == info["mod_id"]
            and row.get("file_id") == info["file_id"]
        )
    ]
    deduped.append({
        "uri": info["uri"],
        "domain": info["domain"],
        "mod_id": info["mod_id"],
        "file_id": info["file_id"],
        "has_download_token": bool(info["key"]),
        "expires": info["expires"],
        "received_at": now_iso,
    })
    bounded = deduped[-_MAX_NXM_QUEUE_ENTRIES:]
    write_json_atomic(queue_file, bounded, mode=0o600)

    return {
        "ok": True,
        "staged": True,
        "domain": info["domain"],
        "mod_id": info["mod_id"],
        "file_id": info["file_id"],
        "has_download_token": bool(info["key"]),
        "expires": info["expires"],
        "received_at": now_iso,
        "queue_path": str(queue_file),
        "queued_count": len(bounded),
    }
