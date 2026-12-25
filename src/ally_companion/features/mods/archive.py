"""Safe mod archive inspection, extraction (Zip-Slip protected), and FOMOD XML planning."""

from __future__ import annotations

import contextlib
import os
import posixpath
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...app_command import NO_WINDOW
from ...safety import (
    SafetyViolationError,
    assert_safe_archive_member,
    validate_single_folder_name,
)

MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety limit per archive

_SINGLE_ROOT_INDICATOR_NAMES = frozenset({
    "manifest.json",
    "everest.yaml",
    "everest.yml",
    "init.lua",
    "lovely.toml",
    "modinfo.json",
    "info.json",
})
_SINGLE_ROOT_INDICATOR_SUFFIXES = (
    ".dll",
    ".pak",
    ".archive",
    ".asi",
    ".reds",
    ".xl",
    ".lua",
)
_STRUCTURAL_TOP_FOLDERS = frozenset({
    "fomod",
    "__macosx",
    "bepinex",
    "archive",
    "r6",
    "red4ext",
    "bin",
})


def _local_tag(elem: ET.Element) -> str:
    tag = elem.tag
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _iter_descendants(elem: ET.Element, local_name: str) -> list[ET.Element]:
    return [child for child in elem.iter() if child is not elem and _local_tag(child) == local_name]


def _iter_direct_children(elem: ET.Element, local_name: str) -> list[ET.Element]:
    return [child for child in list(elem) if _local_tag(child) == local_name]


def _child_text(elem: ET.Element, local_name: str) -> str:
    for child in list(elem):
        if _local_tag(child) == local_name:
            return (child.text or "").strip()
    return ""


def _parse_fomod_files_block(container: ET.Element | None) -> list[dict[str, Any]]:
    if container is None:
        return []
    items: list[dict[str, Any]] = []
    for child in list(container):
        tag = _local_tag(child)
        if tag not in ("file", "folder"):
            continue
        source = (child.attrib.get("source") or "").strip()
        if not source:
            continue
        if "destination" in child.attrib:
            destination = (child.attrib.get("destination") or "").strip()
        else:
            destination = source
        try:
            priority = int(child.attrib.get("priority", "0"))
        except ValueError:
            priority = 0
        items.append({
            "source": source,
            "destination": destination,
            "is_folder": tag == "folder",
            "priority": priority,
        })
    return items


def _parse_condition(elem: ET.Element, depth: int = 0) -> list[Any]:
    """Turn a FOMOD rule into ["and"|"or", part, ...], where a part is a rule, ["flag", name, value] or a bool.

    The page works these out too (fomodMet in web/ui.py), so keep both in step.
    """
    if depth > 20:
        raise SafetyViolationError("This mod's options are nested too deeply to read.")
    parts: list[Any] = ["or" if (elem.attrib.get("operator") or "").strip().lower() == "or" else "and"]
    for child in list(elem):
        tag = _local_tag(child)
        if tag == "flagDependency":
            parts.append(["flag", (child.attrib.get("flag") or "").strip(), (child.attrib.get("value") or "").strip()])
        elif tag == "dependencies":
            parts.append(_parse_condition(child, depth + 1))
        elif tag == "fileDependency":
            # Other mods are not looked up. Files meant for one of them are left out, which is the safer guess.
            parts.append((child.attrib.get("state") or "").strip().lower() == "missing")
        else:
            parts.append(True)  # the version of the game or of the mod manager
    return parts


def _condition_met(rule: Any, flags: dict[str, str]) -> bool:
    if isinstance(rule, bool):
        return rule
    if rule[0] == "flag":
        return flags.get(rule[1], "") == rule[2]
    checks = [_condition_met(part, flags) for part in rule[1:]]
    return any(checks) if rule[0] == "or" and checks else all(checks)


def _extract_plugin_type(plugin_elem: ET.Element) -> tuple[str, list[dict[str, Any]]]:
    """Return the option's usual type, and the types it has instead when a rule is met."""
    usual, others = "", []
    for td in _iter_direct_children(plugin_elem, "typeDescriptor"):
        for t_elem in _iter_direct_children(td, "type"):
            usual = usual or (t_elem.attrib.get("name") or "").strip()
        for dep_t in _iter_direct_children(td, "dependencyType"):
            for def_t in _iter_direct_children(dep_t, "defaultType"):
                usual = usual or (def_t.attrib.get("name") or "").strip()
            for pat in _iter_descendants(dep_t, "pattern"):
                rules = _iter_direct_children(pat, "dependencies")
                names = [(t.attrib.get("name") or "").strip() for t in _iter_direct_children(pat, "type")]
                if rules and names and names[0]:
                    others.append({"when": _parse_condition(rules[0]), "type": names[0]})
    return usual or "Optional", others


def _with_current_types(group: dict[str, Any], flags: dict[str, str]) -> dict[str, Any]:
    plugins = []
    for plg in group.get("plugins") or []:
        now = next((o["type"] for o in plg.get("type_rules") or [] if _condition_met(o["when"], flags)), None)
        plugins.append({**plg, "type_descriptor": now} if now else plg)
    return {**group, "plugins": plugins}


def parse_fomod_xml(xml_text: str) -> dict[str, Any]:
    """Parse FOMOD ModuleConfig.xml install steps, files, flags, and conditional installs."""
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff \t\r\n"))
    except ET.ParseError as exc:
        raise SafetyViolationError(f"Invalid FOMOD ModuleConfig.xml: {exc}") from exc

    module_name = (_child_text(root, "moduleName") or "Mod Installer").strip()
    req_containers = _iter_direct_children(root, "requiredInstallFiles")
    required_install_files = _parse_fomod_files_block(req_containers[0]) if req_containers else []

    steps_out: list[dict[str, Any]] = []
    for step in _iter_descendants(root, "installStep"):
        step_name = step.attrib.get("name", "Options")
        groups_out: list[dict[str, Any]] = []
        for grp in _iter_descendants(step, "group"):
            plugins_out: list[dict[str, Any]] = []
            for plg in _iter_descendants(grp, "plugin"):
                files_blocks = _iter_direct_children(plg, "files")
                plugin_files = _parse_fomod_files_block(files_blocks[0]) if files_blocks else []
                condition_flags: list[dict[str, str]] = []
                for cf_block in _iter_direct_children(plg, "conditionFlags"):
                    for flg in _iter_direct_children(cf_block, "flag"):
                        fname = (flg.attrib.get("name") or "").strip()
                        if fname:
                            condition_flags.append({
                                "name": fname,
                                "value": (flg.text or "").strip(),
                            })
                usual_type, type_rules = _extract_plugin_type(plg)
                plugins_out.append({
                    "name": plg.attrib.get("name", "Option"),
                    "description": _child_text(plg, "description"),
                    "type_descriptor": usual_type,
                    "type_rules": type_rules,
                    "files": plugin_files,
                    "condition_flags": condition_flags,
                })
            groups_out.append({
                "name": grp.attrib.get("name", "Choices"),
                "type": grp.attrib.get("type", "SelectAny"),
                "plugins": plugins_out,
            })
        rules = _iter_direct_children(step, "visible")
        steps_out.append({"name": step_name, "groups": groups_out, "visible": _parse_condition(rules[0]) if rules else True})

    conditional_installs: list[dict[str, Any]] = []
    for cfi in _iter_direct_children(root, "conditionalFileInstalls"):
        for pat in _iter_descendants(cfi, "pattern"):
            dep_blocks = _iter_direct_children(pat, "dependencies")
            files_blocks = _iter_direct_children(pat, "files")
            pat_files = _parse_fomod_files_block(files_blocks[0]) if files_blocks else []
            if pat_files:
                conditional_installs.append({
                    "when": _parse_condition(dep_blocks[0]) if dep_blocks else True,
                    "files": pat_files,
                })

    return {
        "module_name": module_name,
        "required_install_files": required_install_files,
        "steps": steps_out,
        "conditional_file_installs": conditional_installs,
    }


def _slugify_fomod_token(raw: str, fallback: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", (raw or "")).strip("_").lower()
    return slug or fallback


def _lookup_group_selection(
    selections: dict[str, Any] | None,
    step_name: str,
    step_idx: int,
    group_name: str,
    group_idx: int,
) -> list[str] | None:
    if not selections:
        return None

    s_label = step_name or f"Step {step_idx + 1}"
    g_label = group_name or f"Group {group_idx + 1}"
    step_id_exact = f"step_{step_idx}_{_slugify_fomod_token(s_label, str(step_idx))}"
    step_id_prefix = f"step_{step_idx}_"
    group_id_exact = f"group_{step_idx}_{group_idx}_{_slugify_fomod_token(g_label, str(group_idx))}"
    group_id_prefix = f"group_{step_idx}_{group_idx}_"
    idx_key = f"{step_idx}:{group_idx}"
    short_group_id = f"group_{step_idx}_{group_idx}"

    def _match_in_mapping(mapping: dict[str, Any]) -> tuple[bool, Any]:
        for exact_k in (group_name, group_id_exact, idx_key, short_group_id):
            if exact_k and exact_k in mapping and not isinstance(mapping[exact_k], dict):
                return True, mapping[exact_k]
        for cand_k, cand_v in mapping.items():
            if isinstance(cand_v, dict):
                continue
            ks = str(cand_k)
            if ks.startswith(group_id_prefix):
                return True, cand_v
        return False, None

    found = False
    raw_choice: Any = None
    for s_key in (step_name, step_id_exact):
        if s_key and s_key in selections and isinstance(selections[s_key], dict):
            found, raw_choice = _match_in_mapping(selections[s_key])
            if found:
                break
    if not found:
        for cand_sk, cand_sv in selections.items():
            if isinstance(cand_sv, dict) and str(cand_sk).startswith(step_id_prefix):
                found, raw_choice = _match_in_mapping(cand_sv)
                if found:
                    break
    if not found:
        found, raw_choice = _match_in_mapping(selections)

    if not found or raw_choice is None:
        return None
    if isinstance(raw_choice, str):
        return [raw_choice] if raw_choice.strip() else []
    if isinstance(raw_choice, (list, tuple, set)):
        return [str(x) for x in raw_choice if str(x).strip()]
    return None


def _select_group_plugins(
    group: dict[str, Any],
    explicit_names: list[str] | None,
) -> list[dict[str, Any]]:
    plugins: list[dict[str, Any]] = list(group.get("plugins") or [])
    if not plugins:
        return []
    gtype = (group.get("type") or "SelectAny").strip()
    if gtype == "SelectAll":
        return plugins

    usable = [p for p in plugins if p.get("type_descriptor") != "NotUsable"]
    required = [p for p in plugins if p.get("type_descriptor") == "Required"]
    recommended = [p for p in plugins if p.get("type_descriptor") == "Recommended"]

    if explicit_names is not None:
        wanted = {n.strip() for n in explicit_names if n and n.strip()}
        wanted_low = {w.lower() for w in wanted}

        def _plugin_matches(p_idx: int, plg: dict[str, Any]) -> bool:
            pname = str(plg.get("name") or "").strip()
            pid = str(plg.get("id") or "").strip()
            syn_id = f"option_{p_idx}_{_slugify_fomod_token(pname, str(p_idx))}"
            for tok in (pname, pid, syn_id, f"opt_{p_idx}"):
                if tok and (tok in wanted or tok.lower() in wanted_low):
                    return True
            return False

        explicit_matches = [p for idx, p in enumerate(plugins) if _plugin_matches(idx, p) and p in usable]
        chosen = list(explicit_matches)
        for req_p in required:
            if req_p not in chosen:
                chosen.append(req_p)
        if gtype in ("SelectExactlyOne", "SelectAtLeastOne") and not chosen:
            fallback = required[:1] or recommended[:1] or usable[:1]
            return fallback
        if gtype in ("SelectExactlyOne", "SelectAtMostOne") and len(chosen) > 1:
            return (explicit_matches[:1] or chosen[:1])
        return chosen

    if gtype == "SelectExactlyOne":
        return (required[:1] or recommended[:1] or usable[:1])
    if gtype == "SelectAtLeastOne":
        picks = required + [p for p in recommended if p not in required]
        return picks if picks else usable[:1]
    if gtype == "SelectAtMostOne":
        return (required[:1] or recommended[:1])
    # SelectAny
    return required + [p for p in recommended if p not in required]


def _resolve_fomod_file_entries(
    file_specs: list[dict[str, Any]],
    safe_members: list[str],
    base_prefix: str,
) -> list[tuple[int, str, str]]:
    """Expand FOMOD <file> and <folder> directives into (priority, archive_member, relative_dest_path)."""
    resolved: list[tuple[int, str, str]] = []
    rel_map: list[tuple[str, str, str]] = []
    prefix_low = base_prefix.lower()
    for member in safe_members:
        if prefix_low and member.lower().startswith(prefix_low):
            rel = member[len(base_prefix):]
        else:
            rel = member
        if not rel or rel.lower().startswith("fomod/"):
            continue
        rel_map.append((member, rel, rel.lower()))

    for spec in file_specs:
        raw_src = str(spec.get("source") or "").strip()
        raw_dst = str(spec.get("destination") or "").strip()
        is_folder = bool(spec.get("is_folder", False))
        priority = int(spec.get("priority") or 0)

        src_clean = raw_src.replace("\\", "/").strip()
        while src_clean.startswith("./"):
            src_clean = src_clean[2:].lstrip("/")
        if src_clean in ("", "."):
            if not is_folder:
                raise SafetyViolationError("FOMOD <file> directive cannot have an empty source path.")
            src_norm = ""
        else:
            src_norm = assert_safe_archive_member(src_clean).rstrip("/")

        dst_slash = raw_dst.replace("\\", "/").strip()
        dst_trailing_dir = dst_slash.endswith("/") or dst_slash in (".", "./")
        while dst_slash.startswith("./"):
            dst_slash = dst_slash[2:]
        if dst_slash in ("", ".", "/"):
            dst_norm = ""
        else:
            dst_norm = assert_safe_archive_member(dst_slash.rstrip("/"))

        if is_folder:
            src_prefix_low = f"{src_norm.lower()}/" if src_norm else ""
            for orig_member, rel_member, rel_low in rel_map:
                if src_prefix_low:
                    if not rel_low.startswith(src_prefix_low):
                        continue
                    sub_rel = rel_member[len(src_prefix_low):]
                else:
                    sub_rel = rel_member
                if not sub_rel:
                    continue
                target_rel = f"{dst_norm}/{sub_rel}" if dst_norm else sub_rel
                safe_dest = assert_safe_archive_member(target_rel)
                resolved.append((priority, orig_member, safe_dest))
        else:
            src_low = src_norm.lower()
            matched_orig = ""
            matched_rel = ""
            for orig_member, rel_member, rel_low in rel_map:
                if rel_low == src_low:
                    matched_orig = orig_member
                    matched_rel = rel_member
                    break
            if not matched_orig:
                continue
            leaf_name = posixpath.basename(matched_rel)
            if not dst_norm:
                target_rel = leaf_name
            elif dst_trailing_dir:
                target_rel = f"{dst_norm}/{leaf_name}"
            else:
                target_rel = dst_norm
            safe_dest = assert_safe_archive_member(target_rel)
            resolved.append((priority, matched_orig, safe_dest))

    return resolved


def is_macos_archive_clutter(member_path: str) -> bool:
    """Return True for macOS Finder metadata entries (__MACOSX/, .DS_Store, and AppleDouble ._* forks)."""
    norm = (member_path or "").replace("\\", "/").strip().strip("/")
    if not norm:
        return True
    low = norm.lower()
    base = posixpath.basename(norm)
    return (
        low == "__macosx"
        or low.startswith("__macosx/")
        or "/__macosx/" in low
        or base.lower() == ".ds_store"
        or base.startswith("._")
    )


def plan_fomod_install(
    xml_text: str,
    archive_members: list[str],
    selections: dict[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """Resolve FOMOD required files, plugin selections, and condition flags into safe (member, dest) pairs."""
    parsed = parse_fomod_xml(xml_text)
    safe_members: list[str] = []
    for raw_member in archive_members:
        if not raw_member or raw_member.endswith(("/", "\\")):
            continue
        checked = assert_safe_archive_member(raw_member)
        if is_macos_archive_clutter(checked):
            continue
        safe_members.append(checked)

    base_prefix = ""
    for member in safe_members:
        low = member.lower()
        if low == "fomod/moduleconfig.xml":
            base_prefix = ""
            break
        if low.endswith("/fomod/moduleconfig.xml"):
            base_prefix = member[: -len("fomod/moduleconfig.xml")]
            break

    staged_entries: list[tuple[int, int, str, str]] = []
    seq = 0

    for prio, member, dest in _resolve_fomod_file_entries(
        parsed.get("required_install_files") or [],
        safe_members,
        base_prefix,
    ):
        staged_entries.append((prio, seq, member, dest))
        seq += 1

    active_flags: dict[str, str] = {}
    for s_idx, step in enumerate(parsed.get("steps") or []):
        if not _condition_met(step["visible"], active_flags):
            continue  # not asked, so nothing from it is added, not even its usual choice
        s_name = str(step.get("name") or "")
        for g_idx, grp in enumerate([_with_current_types(g, active_flags) for g in step.get("groups") or []]):
            g_name = str(grp.get("name") or "")
            explicit = _lookup_group_selection(selections, s_name, s_idx, g_name, g_idx)
            chosen_plugins = _select_group_plugins(grp, explicit)
            for plg in chosen_plugins:
                for prio, member, dest in _resolve_fomod_file_entries(
                    plg.get("files") or [],
                    safe_members,
                    base_prefix,
                ):
                    staged_entries.append((prio, seq, member, dest))
                    seq += 1
                for flg in plg.get("condition_flags") or []:
                    fname = str(flg.get("name") or "").strip()
                    if fname:
                        active_flags[fname] = str(flg.get("value") or "")

    for pat in parsed.get("conditional_file_installs") or []:
        if _condition_met(pat["when"], active_flags):
            for prio, member, dest in _resolve_fomod_file_entries(
                pat.get("files") or [],
                safe_members,
                base_prefix,
            ):
                staged_entries.append((prio, seq, member, dest))
                seq += 1

    # Sort by FOMOD priority then install sequence so higher-priority or later choices win cleanly.
    staged_entries.sort(key=lambda item: (item[0], item[1]))
    by_dest_lower: dict[str, tuple[str, str]] = {}
    order_keys: list[str] = []
    for _prio, _seq, member, dest in staged_entries:
        dkey = dest.lower()
        if dkey not in by_dest_lower:
            order_keys.append(dkey)
        by_dest_lower[dkey] = (member, dest)

    return [by_dest_lower[k] for k in order_keys]


def detect_single_mod_root_prefix(members: list[str], adapter: str = "generic") -> str:
    """Return <ModFolder> when all archive files sit inside a single top-level mod folder, else ''."""
    _ = adapter
    cleaned: list[str] = []
    for raw in members:
        if not raw or raw.endswith(("/", "\\")):
            continue
        norm = assert_safe_archive_member(raw)
        if is_macos_archive_clutter(norm):
            continue
        cleaned.append(norm)

    if not cleaned:
        return ""

    top_candidates: list[str] = []
    for m in cleaned:
        if "/" not in m:
            return ""
        top_seg = m.split("/", 1)[0]
        top_candidates.append(top_seg)

    canonical_top = top_candidates[0]
    if any(seg.lower() != canonical_top.lower() for seg in top_candidates):
        return ""
    if canonical_top.lower() in _STRUCTURAL_TOP_FOLDERS:
        return ""

    validate_single_folder_name(canonical_top, "mod root folder")

    for m in cleaned:
        sub = m[len(canonical_top) + 1:]
        sub_low = sub.lower()
        base_low = posixpath.basename(sub_low)
        if (
            base_low in _SINGLE_ROOT_INDICATOR_NAMES
            or base_low.endswith(_SINGLE_ROOT_INDICATOR_SUFFIXES)
            or (sub_low.startswith("lovely/") and base_low.endswith(".toml"))
        ):
            return canonical_top
    return ""


def inspect_zip_archive(archive_path: Path, *, max_bytes: int = MAX_UNCOMPRESSED_BYTES) -> dict[str, Any]:
    """Inspect a .zip mod archive and reject traversal, symlinks, or oversized payloads."""
    archive_p = Path(archive_path)
    if not archive_p.is_file():
        raise SafetyViolationError(f"The mod file is no longer there: {archive_p.name}. Choose it again.")
    members: list[str] = []
    total_size = 0
    has_fomod = False
    try:
        with zipfile.ZipFile(archive_p, "r") as zf:
            for info in zf.infolist():
                mode_type = (info.external_attr >> 16) & 0o170000
                if mode_type == 0o120000:
                    raise SafetyViolationError(
                        f"This mod file contains a link instead of a normal file ({info.filename}), so it was not installed."
                    )
                safe_rel = assert_safe_archive_member(info.filename)
                total_size += max(0, int(info.file_size))
                if total_size > max_bytes:
                    raise SafetyViolationError("Archive exceeds the 2 GiB extracted size safety cap.")
                if not info.is_dir() and not is_macos_archive_clutter(safe_rel):
                    members.append(safe_rel)
                    low_rel = safe_rel.lower()
                    if low_rel == "fomod/moduleconfig.xml" or low_rel.endswith("/fomod/moduleconfig.xml"):
                        has_fomod = True
    except zipfile.BadZipFile as exc:
        raise SafetyViolationError(f"{archive_p.name} is damaged or not complete. Download it again.") from exc
    return {
        "format": "zip",
        "file_count": len(members),
        "total_bytes": total_size,
        "has_fomod": has_fomod,
        "members": members,
    }


def safe_extract_zip(
    archive_path: Path,
    dest_dir: Path,
    *,
    max_bytes: int = MAX_UNCOMPRESSED_BYTES,
) -> list[Path]:
    """Safely extract a validated zip archive into dest_dir via atomic staged .tmp swaps."""
    import contextlib
    import os
    import stat

    archive_p = Path(archive_path)
    dest_p = Path(dest_dir)
    inspect_zip_archive(archive_p, max_bytes=max_bytes)
    dest_p.mkdir(parents=True, exist_ok=True)
    root_resolved = dest_p.resolve()
    pid = os.getpid()
    staged_pairs: list[tuple[Path, Path]] = []
    prior_snapshots: list[tuple[Path, bytes | None, int | None]] = []
    actual_total = 0

    try:
        with zipfile.ZipFile(archive_p, "r") as zf:
            for idx, info in enumerate(zf.infolist()):
                if info.is_dir():
                    continue
                rel = assert_safe_archive_member(info.filename)
                if is_macos_archive_clutter(rel):
                    continue
                out_path = (root_resolved / rel).resolve()
                if out_path != root_resolved and root_resolved not in out_path.parents:
                    raise SafetyViolationError(f"Extraction escaped target folder: {rel}")
                if out_path.is_symlink() or (out_path.exists() and out_path.is_dir()):
                    raise SafetyViolationError(f"{rel} is a folder or a link, so it can't be replaced.")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_out = out_path.with_name(f".{out_path.name}.ally_zip.{pid}.{idx}.tmp")
                staged_pairs.append((tmp_out, out_path))
                with zf.open(info, "r") as src, tmp_out.open("wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        actual_total += len(chunk)
                        if actual_total > max_bytes:
                            raise SafetyViolationError("This mod is larger than 2 GiB when unpacked, which is more than this app installs.")
                        dst.write(chunk)

        written: list[Path] = []
        for tmp_out, out_path in staged_pairs:
            prev_bytes = out_path.read_bytes() if out_path.is_file() else None
            prev_mode = out_path.stat().st_mode if prev_bytes is not None else None
            prior_snapshots.append((out_path, prev_bytes, prev_mode))
            if prev_bytes is not None:
                with contextlib.suppress(OSError):
                    if out_path.stat().st_nlink > 1:
                        try:
                            out_path.unlink()
                        except PermissionError:
                            os.chmod(out_path, stat.S_IWRITE | stat.S_IRUSR)
                            out_path.unlink()
                    else:
                        os.chmod(out_path, stat.S_IWRITE | stat.S_IRUSR)
            os.replace(tmp_out, out_path)
            written.append(out_path)
        return written
    except BaseException:
        for tmp_out, _ in staged_pairs:
            with contextlib.suppress(OSError):
                if tmp_out.exists():
                    os.chmod(tmp_out, stat.S_IWRITE | stat.S_IRUSR)
                tmp_out.unlink(missing_ok=True)
        for rb_idx, (out_path, prev_bytes, prev_mode) in enumerate(reversed(prior_snapshots)):
            with contextlib.suppress(OSError):
                if out_path.exists():
                    os.chmod(out_path, stat.S_IWRITE | stat.S_IRUSR)
                if prev_bytes is None:
                    out_path.unlink(missing_ok=True)
                else:
                    rb_tmp = out_path.with_name(f".{out_path.name}.ally_zip_rb.{pid}.{rb_idx}.tmp")
                    rb_tmp.write_bytes(prev_bytes)
                    os.replace(rb_tmp, out_path)
                    if prev_mode is not None:
                        os.chmod(out_path, prev_mode)
        raise


class _UnpackerFailedError(Exception):
    """This program could not read the file. Another one may be able to."""


def _find_7z_unpackers() -> list[tuple[str, str]]:
    """The programs here that can open .7z files, best first, as (kind, path).

    No single one opens every file: py7zr, for example, cannot read the BCJ2 kind that some 7-Zip settings make.
    """
    found: list[tuple[str, str]] = []
    with contextlib.suppress(ImportError):
        import py7zr  # type: ignore[import-not-found]  # noqa: F401

        found.append(("py7zr", ""))
    # The 7-Zip installer does not add itself to PATH.
    folders = [os.path.join(os.environ[k], "7-Zip") for k in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)") if os.environ.get(k)]
    seven = shutil.which("7z") or shutil.which("7zz") or shutil.which("7z", path=os.pathsep.join(folders))
    if seven:
        found.append(("7z", seven))
    # Windows has its own bsdtar, but another tar can come before it in PATH.
    windows = os.environ.get("SystemRoot", "")
    system_tar = shutil.which("tar", path=os.path.join(windows, "System32")) if windows else None
    for tar in dict.fromkeys((shutil.which("bsdtar"), system_tar, shutil.which("tar"))):
        if not tar:
            continue
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            ver = subprocess.run([tar, "--version"], capture_output=True, text=True, timeout=5, check=False, creationflags=NO_WINDOW)
            if re.search("bsdtar|libarchive", f"{ver.stdout} {ver.stderr}".lower()):
                found.append(("bsdtar", tar))
                break
    return found


def _with_7z_unpacker(archive_p: Path, work: Callable[[str, str], Any]) -> Any:
    """Run ``work(kind, path)`` with each program until one can read the file."""
    unpackers = _find_7z_unpackers()
    for kind, exe in unpackers:
        try:
            return work(kind, exe)
        except _UnpackerFailedError:
            continue
    if any(kind == "7z" for kind, _ in unpackers):
        raise SafetyViolationError(f"{archive_p.name} is damaged or not complete. Download it again.")
    raise SafetyViolationError(
        f"{archive_p.name} could not be opened. Download it again. If that does not help, install the free 7-Zip"
        " from 7-zip.org on this computer, or get the mod as a .zip file."
        if sys.platform == "win32"
        else f"{archive_p.name} could not be opened. Download it again. If that does not help, get the mod as a .zip file."
    )


def _parse_7z_slt_listing(raw_output: str, *, max_bytes: int) -> tuple[list[str], int, bool]:
    lines = raw_output.splitlines()
    in_entries = False
    blocks: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for raw_line in lines:
        stripped = raw_line.strip()
        if not in_entries:
            if stripped.startswith("----------"):
                in_entries = True
            continue
        if not stripped:
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        if "=" in raw_line:
            k, v = raw_line.split("=", 1)
            cur[k.strip().lower()] = v.strip()
    if cur:
        blocks.append(cur)

    members: list[str] = []
    total_bytes = 0
    has_fomod = False
    for blk in blocks:
        raw_path = blk.get("path", "")
        if not raw_path:
            continue
        sym = blk.get("symbolic link", "")
        # Windows letters, a Unix mode, or both: "A", "AL" (L is a link), "A lrw-rw-rw-", "D drwxr-xr-x".
        kinds: set[str] = set()
        for part in blk.get("attributes", "").split():
            kinds.update(part[0] if len(part) >= 10 else part.lower())
        mode = blk.get("mode", "")
        method = blk.get("method", "").lower()
        if (
            sym
            or mode.startswith("l")
            or "l" in kinds
            or "symboliclink" in method
        ):
            raise SafetyViolationError(f"This mod file contains a link instead of a normal file ({raw_path}), so it was not installed.")
        safe_rel = assert_safe_archive_member(raw_path)
        try:
            sz = max(0, int(blk.get("size") or 0))
        except ValueError:
            sz = 0
        total_bytes += sz
        if total_bytes > max_bytes:
            raise SafetyViolationError("Archive exceeds the 2 GiB extracted size safety cap.")
        is_dir = blk.get("folder") == "+" or "d" in kinds or mode.startswith("d")
        if not is_dir and not is_macos_archive_clutter(safe_rel):
            members.append(safe_rel)
            low_rel = safe_rel.lower()
            if low_rel == "fomod/moduleconfig.xml" or low_rel.endswith("/fomod/moduleconfig.xml"):
                has_fomod = True
    return members, total_bytes, has_fomod


def _inspect_7z_archive(
    archive_p: Path,
    *,
    max_bytes: int = MAX_UNCOMPRESSED_BYTES,
    timeout: int = 60,
) -> dict[str, Any]:
    return _with_7z_unpacker(
        archive_p, lambda kind, exe: _inspect_7z_with(kind, exe, archive_p, max_bytes=max_bytes, timeout=timeout)
    )


def _inspect_7z_with(backend: str, exe: str, archive_p: Path, *, max_bytes: int, timeout: int) -> dict[str, Any]:
    if backend == "py7zr":
        import py7zr  # type: ignore[import-not-found]

        members: list[str] = []
        total_size = 0
        has_fomod = False
        try:
            with py7zr.SevenZipFile(archive_p, mode="r") as szf:
                for info in szf.list():
                    if getattr(info, "is_symlink", False) or getattr(info, "is_junction", False):
                        raise SafetyViolationError(
                            f"This mod file contains a link instead of a normal file ({info.filename}), so it was not installed."
                        )
                    safe_rel = assert_safe_archive_member(info.filename)
                    sz = max(0, int(getattr(info, "uncompressed", 0) or 0))
                    total_size += sz
                    if total_size > max_bytes:
                        raise SafetyViolationError("Archive exceeds the 2 GiB extracted size safety cap.")
                    if not getattr(info, "is_directory", False) and not is_macos_archive_clutter(safe_rel):
                        members.append(safe_rel)
                        low_rel = safe_rel.lower()
                        if low_rel == "fomod/moduleconfig.xml" or low_rel.endswith("/fomod/moduleconfig.xml"):
                            has_fomod = True
        except SafetyViolationError:
            raise
        except Exception as exc:
            raise _UnpackerFailedError from exc
        return {
            "format": "7z",
            "file_count": len(members),
            "total_bytes": total_size,
            "has_fomod": has_fomod,
            "members": members,
        }

    if backend == "7z":
        proc = subprocess.run(
            [exe, "l", "-slt", str(archive_p)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False, creationflags=NO_WINDOW,
        )
        if proc.returncode != 0:
            raise _UnpackerFailedError
        members, total_size, has_fomod = _parse_7z_slt_listing(proc.stdout, max_bytes=max_bytes)
        return {
            "format": "7z",
            "file_count": len(members),
            "total_bytes": total_size,
            "has_fomod": has_fomod,
            "members": members,
        }

    # backend == "bsdtar"
    tf_proc = subprocess.run(
        [exe, "-tf", str(archive_p)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False, creationflags=NO_WINDOW,
    )
    tvf_proc = subprocess.run(
        [exe, "-tvf", str(archive_p)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False, creationflags=NO_WINDOW,
    )
    if tf_proc.returncode != 0 or tvf_proc.returncode != 0:
        raise _UnpackerFailedError

    raw_names = [ln for ln in tf_proc.stdout.splitlines() if ln.strip()]
    verbose_lines = [ln for ln in tvf_proc.stdout.splitlines() if ln.strip()]
    if len(raw_names) != len(verbose_lines):
        raise _UnpackerFailedError

    members = []
    total_size = 0
    has_fomod = False
    for raw_name, vline in zip(raw_names, verbose_lines, strict=True):
        mode_ch = vline[0]
        if mode_ch not in ("-", "d"):
            raise SafetyViolationError(f"This mod file contains a link instead of a normal file ({raw_name}), so it was not installed.")
        safe_rel = assert_safe_archive_member(raw_name)
        vparts = vline.split()
        if len(vparts) >= 5:
            try:
                sz = max(0, int(vparts[4]))
            except ValueError:
                sz = 0
        else:
            sz = 0
        total_size += sz
        if total_size > max_bytes:
            raise SafetyViolationError("Archive exceeds the 2 GiB extracted size safety cap.")
        is_dir = mode_ch == "d" or raw_name.endswith(("/", "\\"))
        if not is_dir and not is_macos_archive_clutter(safe_rel):
            members.append(safe_rel)
            low_rel = safe_rel.lower()
            if low_rel == "fomod/moduleconfig.xml" or low_rel.endswith("/fomod/moduleconfig.xml"):
                has_fomod = True

    return {
        "format": "7z",
        "file_count": len(members),
        "total_bytes": total_size,
        "has_fomod": has_fomod,
        "members": members,
    }


def inspect_mod_archive(
    archive_path: str | Path,
    *,
    max_bytes: int = MAX_UNCOMPRESSED_BYTES,
    timeout: int = 60,
) -> dict[str, Any]:
    """Inspect a .zip or .7z mod archive, validating every member path, symlink state, and size cap."""
    archive_p = Path(archive_path)
    if not archive_p.is_file():
        raise SafetyViolationError(f"The mod file is no longer there: {archive_p.name}. Choose it again.")
    suffix = archive_p.suffix.lower()
    if suffix == ".zip":
        return inspect_zip_archive(archive_p, max_bytes=max_bytes)
    if suffix == ".7z":
        return _inspect_7z_archive(archive_p, max_bytes=max_bytes, timeout=timeout)
    raise SafetyViolationError(
        f"{archive_p.name} is not a kind of mod file this app can open. It opens .zip and .7z files. Unpack other kinds first, then make a .zip of the folder."
    )


def extract_mod_archive_to_staging(
    archive_path: str | Path,
    dest_dir: str | Path,
    *,
    max_bytes: int = MAX_UNCOMPRESSED_BYTES,
    timeout: int = 120,
) -> list[Path]:
    """Validate and extract a .zip or .7z archive into dest_dir with post-extraction symlink/cap verification."""
    archive_p = Path(archive_path)
    dest_p = Path(dest_dir)
    suffix = archive_p.suffix.lower()
    if suffix == ".zip":
        return safe_extract_zip(archive_p, dest_p, max_bytes=max_bytes)
    if suffix != ".7z":
        raise SafetyViolationError(
            f"{archive_p.name} is not a kind of mod file this app can open. It opens .zip and .7z files. Unpack other kinds first, then make a .zip of the folder."
        )

    def unpack(kind: str, exe: str) -> list[Path]:
        # The same program checks and unpacks, because two programs can read a tricky file differently.
        _inspect_7z_with(kind, exe, archive_p, max_bytes=max_bytes, timeout=timeout)
        return _extract_7z_with(kind, exe, archive_p, dest_p, max_bytes=max_bytes, timeout=timeout)

    return _with_7z_unpacker(archive_p, unpack)


def _extract_7z_with(
    backend: str, exe: str, archive_p: Path, dest_p: Path, *, max_bytes: int, timeout: int
) -> list[Path]:
    dest_p.mkdir(parents=True, exist_ok=True)
    root_resolved = dest_p.resolve()

    try:
        if backend == "py7zr":
            import py7zr  # type: ignore[import-not-found]

            try:
                with py7zr.SevenZipFile(archive_p, mode="r") as szf:
                    szf.extractall(path=dest_p)
            except OSError:
                raise  # such as a full disk, where another program does not help
            except Exception as exc:
                raise _UnpackerFailedError from exc
        elif backend == "7z":
            proc = subprocess.run(
                [exe, "x", "-y", f"-o{dest_p}", str(archive_p)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False, creationflags=NO_WINDOW,
            )
            if proc.returncode != 0:
                raise _UnpackerFailedError
        else:
            proc = subprocess.run(
                [
                    exe,
                    "--no-same-owner",
                    "--no-same-permissions",
                    "-xf",
                    str(archive_p),
                    "-C",
                    str(dest_p),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False, creationflags=NO_WINDOW,
            )
            if proc.returncode != 0:
                raise _UnpackerFailedError

        written: list[Path] = []
        clutter_files: list[Path] = []
        clutter_dirs: list[Path] = []
        actual_total = 0
        for dirpath, dirnames, filenames in os.walk(dest_p, followlinks=False):
            cur_dir = Path(dirpath)
            for dname in dirnames:
                dp = cur_dir / dname
                if dp.is_symlink():
                    raise SafetyViolationError(f"This mod file contains a link instead of a normal file ({dname}), so it was not installed.")
                if dname.lower() == "__macosx":
                    clutter_dirs.append(dp)
            for fname in sorted(filenames):
                fp = cur_dir / fname
                if fp.is_symlink():
                    raise SafetyViolationError(f"This mod file contains a link instead of a normal file ({fname}), so it was not installed.")
                resolved_fp = fp.resolve()
                if resolved_fp != root_resolved and root_resolved not in resolved_fp.parents:
                    raise SafetyViolationError(f"Extracted file escaped staging folder: {fname}")
                rel_str = resolved_fp.relative_to(root_resolved).as_posix()
                assert_safe_archive_member(rel_str)
                actual_total += int(resolved_fp.stat().st_size)
                if actual_total > max_bytes:
                    raise SafetyViolationError("This mod is larger than 2 GiB when unpacked, which is more than this app installs.")
                if is_macos_archive_clutter(rel_str):
                    clutter_files.append(resolved_fp)
                else:
                    written.append(resolved_fp)
        for cfp in clutter_files:
            cfp.unlink(missing_ok=True)
        for cdp in clutter_dirs:
            shutil.rmtree(cdp, ignore_errors=True)
        return written
    except BaseException:
        shutil.rmtree(dest_p, ignore_errors=True)
        raise


def read_fomod_xml_from_archive(
    archive_path: str | Path,
    *,
    max_bytes: int = MAX_UNCOMPRESSED_BYTES,
    max_xml_bytes: int = 16 * 1024 * 1024,
    timeout: int = 60,
) -> str:
    """Read fomod/ModuleConfig.xml text from a validated .zip or .7z archive, or return '' if absent."""
    archive_p = Path(archive_path)
    summary = inspect_mod_archive(archive_p, max_bytes=max_bytes, timeout=timeout)
    if not summary.get("has_fomod"):
        return ""

    fomod_member = next(
        (m for m in summary["members"] if m.lower().endswith("fomod/moduleconfig.xml")),
        "",
    )
    if not fomod_member:
        return ""

    if archive_p.suffix.lower() == ".zip":
        with zipfile.ZipFile(archive_p, "r") as zf:
            for info in zf.infolist():
                if not info.is_dir() and assert_safe_archive_member(info.filename) == fomod_member:
                    with zf.open(info) as xml_fh:
                        raw = xml_fh.read(max_xml_bytes + 1)
                    if len(raw) > max_xml_bytes:
                        raise SafetyViolationError("FOMOD ModuleConfig.xml exceeds XML size safety cap.")
                    return raw.decode("utf-8-sig", errors="replace")
        return ""

    import tempfile

    with tempfile.TemporaryDirectory() as tmp_dir:
        extracted = extract_mod_archive_to_staging(
            archive_p,
            Path(tmp_dir) / "stage",
            max_bytes=max_bytes,
            timeout=timeout,
        )
        root_p = (Path(tmp_dir) / "stage").resolve()
        for fp in extracted:
            rel = fp.relative_to(root_p).as_posix()
            if rel.lower() == fomod_member.lower():
                if fp.stat().st_size > max_xml_bytes:
                    raise SafetyViolationError("FOMOD ModuleConfig.xml exceeds XML size safety cap.")
                return fp.read_text(encoding="utf-8-sig", errors="replace")
    return ""
