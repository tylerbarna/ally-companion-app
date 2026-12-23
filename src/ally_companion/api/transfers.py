"""Resumable 4 MiB chunked uploads, SHA-256 verification, 24h staging GC, and Range downloads."""

from __future__ import annotations

import collections
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import config_dir
from ..discovery.paths import DiscoveredEnvironment, discover_environment
from ..features.transfers import (
    _build_allowlisted_roots,
    _is_posix_test_root,
    _join_root_subpath,
    _parse_relative_segments,
    _validate_target_within_root,
    pull_file_from_handheld,
    send_file_to_handheld,
)
from ..safety import (
    SAFETY_SPACE_BUFFER_BYTES,
    SafetyViolationError,
    SpaceCheck,
    json_int,
    sha256_file,
    validate_single_folder_name,
    write_all_to_fd,
)
from ..safety import (
    local_iso_now as _now_local_iso,
)
from ..transport.base import HandheldTransport
from .errors import StructuredError

DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024  # 4 MiB
MIN_CHUNK_SIZE = 4096
MAX_CHUNK_SIZE = 16 * 1024 * 1024  # 16 MiB
DEFAULT_MAX_TOTAL_UPLOAD_BYTES = 64 * 1024 * 1024 * 1024  # 64 GiB ceiling
DEFAULT_STAGING_TTL_SECONDS = 24 * 3600  # 24 hours
STREAM_READ_BUFFER_BYTES = 262_144  # 256 KiB
# Longer than any single transfer, because another companion process may still be using the slot.
DOWNLOAD_CACHE_ORPHAN_SECONDS = 24 * 3600
_DOWNLOAD_CACHE_SLOT_PREFIXES = ("upcache_", "local_snap_", "ally_snap_zip_", "ally_dl_", "dl_")

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_UPLOAD_ID_RE = re.compile(r"^up_[0-9a-f]{24}$")
_RANGE_HEADER_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class TransferError(StructuredError):
    """Base structured error for chunked file transfer operations."""


class TransferNotFoundError(TransferError):
    """Raised when an upload_id or downloadable file does not exist (404)."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__("TRANSFER_NOT_FOUND", message, status=404, details=details)


class TransferChecksumMismatchError(TransferError):
    """Raised when a chunk or assembled file fails SHA-256 verification (422)."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__("TRANSFER_CHECKSUM_MISMATCH", message, status=422, details=details)


class InsufficientSpaceError(SafetyViolationError):
    """Raised when destination volume free space fails the 2 GiB safety buffer check."""


class RangeNotSatisfiableError(TransferError):
    """Raised when an HTTP Range header requests bytes outside the file bounds (416)."""

    def __init__(self, file_size: int, range_header: str) -> None:
        super().__init__(
            "SAFETY_VIOLATION",
            f"Requested byte range '{range_header}' is not satisfiable for {file_size}-byte file.",
            status=416,
            details={"file_size": file_size},
        )
        self.file_size = int(file_size)


@dataclass
class DownloadResponsePlan:
    """Prepared HTTP download response (200 full or 206 Partial Content) with verified SHA-256."""

    status: int
    filename: str
    file_size: int
    start: int
    end: int
    content_length: int
    file_sha256: str
    content_range: str | None
    local_file: Path
    cleanup_dir: Path | None = None

    def iter_chunks(self, read_size: int = STREAM_READ_BUFFER_BYTES) -> Iterator[bytes]:
        step = max(4096, int(read_size))
        remaining = self.content_length
        try:
            with self.local_file.open("rb") as fh:
                if self.start > 0:
                    fh.seek(self.start)
                while remaining > 0:
                    chunk = fh.read(min(step, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
        finally:
            self.close()

    def close(self) -> None:
        if self.cleanup_dir is not None:
            shutil.rmtree(self.cleanup_dir, ignore_errors=True)
            self.cleanup_dir = None


def parse_http_byte_range(range_header: str | None, file_size: int) -> tuple[int, int, int] | None:
    """Parse single-range ``Range: bytes=start-end`` header.

    Returns ``None`` if no ``Range`` header is supplied, or ``(start, end_inclusive, length)``
    for ``206 Partial Content``. Raises ``RangeNotSatisfiableError`` if invalid/out of bounds.
    """
    cleaned = (range_header or "").strip()
    if not cleaned:
        return None
    match = _RANGE_HEADER_RE.fullmatch(cleaned)
    if not match or file_size <= 0:
        raise RangeNotSatisfiableError(file_size, cleaned)

    raw_start, raw_end = match.group(1), match.group(2)
    if not raw_start and not raw_end:
        raise RangeNotSatisfiableError(file_size, cleaned)

    if not raw_start:
        suffix_len = int(raw_end)
        if suffix_len <= 0:
            raise RangeNotSatisfiableError(file_size, cleaned)
        start = max(0, file_size - suffix_len)
        end = file_size - 1
    else:
        start = int(raw_start)
        if start >= file_size:
            raise RangeNotSatisfiableError(file_size, cleaned)
        if raw_end:
            end = min(file_size - 1, int(raw_end))
        else:
            end = file_size - 1

    if start > end or start < 0:
        raise RangeNotSatisfiableError(file_size, cleaned)
    return start, end, (end - start + 1)


def _nearest_existing_parent(path: Path) -> Path | None:
    cur = path
    while True:
        if cur.exists():
            return cur
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent


def _assert_no_symlink_ancestors(target: Path, stop_at: Path) -> None:
    resolved_stop = stop_at.resolve() if stop_at.exists() else stop_at
    cur = target
    while True:
        if cur.is_symlink():
            raise SafetyViolationError(f"Symlink path blocked inside transfer root: {cur}")
        if cur.exists():
            resolved_cur = cur.resolve()
            if (
                stop_at.exists()
                and resolved_cur != resolved_stop
                and resolved_stop not in resolved_cur.parents
            ):
                raise SafetyViolationError(f"Path escaped allowlisted transfer root: {target}")
        if cur == stop_at or cur.parent == cur:
            break
        cur = cur.parent


class ChunkedTransferManager:
    """Manages resumable 4 MiB chunked uploads in <backup_root>/.ally_staging/<upload_id>/."""

    def __init__(
        self,
        *,
        transport_factory: Callable[[], HandheldTransport | None] | None = None,
        preferred_data_root_fn: Callable[[], str] | None = None,
        local_demo_root: Path | None = None,
        bridge_staging_root: Path | None = None,
        default_chunk_size: int = DEFAULT_CHUNK_SIZE,
        safety_buffer_bytes: int = SAFETY_SPACE_BUFFER_BYTES,
        staging_ttl_seconds: float = DEFAULT_STAGING_TTL_SECONDS,
        max_total_upload_bytes: int = DEFAULT_MAX_TOTAL_UPLOAD_BYTES,
        wall_time_fn: Callable[[], float] = time.time,
    ) -> None:
        self._transport_factory = transport_factory
        self._preferred_data_root_fn = preferred_data_root_fn
        self._local_demo_root = local_demo_root
        self._bridge_staging_root = bridge_staging_root
        self.default_chunk_size = max(MIN_CHUNK_SIZE, min(MAX_CHUNK_SIZE, int(default_chunk_size)))
        self.safety_buffer_bytes = max(0, int(safety_buffer_bytes))
        self.staging_ttl_seconds = max(60.0, float(staging_ttl_seconds))
        self.max_total_upload_bytes = max(1024 * 1024, int(max_total_upload_bytes))
        self._wall_time = wall_time_fn

        self._guard = threading.RLock()
        self._upload_locks: dict[str, threading.RLock] = {}
        self._idempotency_map: dict[tuple[str, str, str, int, str], str] = {}
        self._completed_uploads: collections.OrderedDict[str, dict[str, Any]] = (
            collections.OrderedDict()
        )
        self._bridge_download_cache: collections.OrderedDict[
            tuple[Any, ...], tuple[Path, str, float]
        ] = collections.OrderedDict()
        self._known_staging_bases: set[Path] = set()

    def _upload_lock(self, upload_id: str) -> threading.RLock:
        with self._guard:
            lk = self._upload_locks.get(upload_id)
            if lk is None:
                lk = threading.RLock()
                self._upload_locks[upload_id] = lk
            return lk

    def _build_demo_environment(self) -> DiscoveredEnvironment:
        base = self._local_demo_root or (config_dir() / "demo_handheld")
        backup_root = base / "AllyCompanion"
        user_prof = base / "Users" / "Player"
        emu_root = base / "Emulation"
        for sub in (
            backup_root / "Inbox",
            backup_root / "Saves",
            user_prof / "Downloads",
            user_prof / "Pictures" / "Screenshots",
            emu_root / "roms",
        ):
            sub.mkdir(parents=True, exist_ok=True)
        try:
            usage = shutil.disk_usage(base)
            free_b, total_b = int(usage.free), int(usage.total)
        except OSError:
            free_b, total_b = 200 * 1024**3, 512 * 1024**3
        return DiscoveredEnvironment(
            username="Player",
            steam_path=str(base / "Steam"),
            steam_libraries=[str(base / "Steam")],
            xbox_roots=[],
            emulation_roots=[str(emu_root)],
            volumes=[
                {
                    "letter": "D",
                    "root": str(base),
                    "fs": "NTFS",
                    "label": "Data",
                    "free_bytes": free_b,
                    "total_bytes": total_b,
                }
            ],
            backup_root=str(backup_root),
            user_profile=str(user_prof),
        )

    def _discover_env_and_roots(
        self,
        transport_override: HandheldTransport | None = None,
        *,
        preferred_data_root: str | None = None,
    ) -> tuple[HandheldTransport | None, DiscoveredEnvironment, dict[str, dict[str, Any]], bool]:
        """Return (transport, env, allowlisted_roots, is_local_filesystem)."""
        tx = transport_override or (
            self._transport_factory() if self._transport_factory is not None else None
        )
        if tx is None:
            env = self._build_demo_environment()
            return None, env, _build_allowlisted_roots(env), True

        pref = (
            preferred_data_root
            if (preferred_data_root is not None and preferred_data_root.strip())
            else (self._preferred_data_root_fn() if self._preferred_data_root_fn else "")
        )
        env = discover_environment(tx, preferred_data_root=pref)
        roots = _build_allowlisted_roots(env)
        is_local = (
            getattr(tx, "mode_name", "") == "local_handheld"
            or _is_posix_test_root(env.backup_root)
            or (os.name == "nt" and getattr(tx, "mode_name", "") != "remote_ssh")
        )
        return tx, env, roots, is_local

    def _resolve_staging_base(self, env: DiscoveredEnvironment, is_local: bool) -> Path:
        if is_local and env.backup_root.strip():
            base = Path(env.backup_root) / ".ally_staging"
        elif self._bridge_staging_root is not None:
            base = Path(self._bridge_staging_root) / ".ally_staging"
        else:
            base = config_dir() / "staging" / ".ally_staging"
        base.mkdir(parents=True, exist_ok=True)
        with self._guard:
            self._known_staging_bases.add(base)
        return base

    def _find_staging_dir(self, upload_id: str) -> Path:
        clean_id = (upload_id or "").strip()
        if not _UPLOAD_ID_RE.fullmatch(clean_id):
            raise TransferNotFoundError(f"Unknown or malformed upload_id: {upload_id!r}")

        candidates: list[Path] = []
        with self._guard:
            candidates.extend(self._known_staging_bases)

        if not candidates:
            _, env, _, is_local = self._discover_env_and_roots()
            candidates.append(self._resolve_staging_base(env, is_local))

        for base in candidates:
            cand = base / clean_id
            if (cand / "meta.json").is_file() and not cand.is_symlink():
                return cand
        raise TransferNotFoundError("The file you were sending is no longer there. Send it again.")

    def _write_meta_atomic(self, staging_dir: Path, meta: dict[str, Any]) -> None:
        staging_dir.mkdir(parents=True, exist_ok=True)
        meta_path = staging_dir / "meta.json"
        tmp_path = staging_dir / f".meta.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        raw = (json.dumps(meta, indent=2) + "\n").encode("utf-8")
        fd = os.open(str(tmp_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            write_all_to_fd(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, meta_path)

    def _read_meta(self, staging_dir: Path) -> dict[str, Any]:
        meta_path = staging_dir / "meta.json"
        try:
            parsed = json.loads(meta_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise TransferNotFoundError("Upload metadata not found.") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise TransferError(
                "SAFETY_VIOLATION",
                f"Corrupted upload staging metadata: {exc}",
                status=400,
            ) from exc
        if not isinstance(parsed, dict):
            raise TransferError("SAFETY_VIOLATION", "Invalid upload metadata root.", status=400)
        return parsed

    def purge_expired_staging(self, *, max_age_seconds: float | None = None) -> int:
        """Delete orphaned .ally_staging/<upload_id> directories older than 24 hours."""
        ttl = self.staging_ttl_seconds if max_age_seconds is None else max(0.0, float(max_age_seconds))
        now = self._wall_time()
        bases: set[Path] = set()
        with self._guard:
            bases.update(self._known_staging_bases)
        if not bases:
            if self._bridge_staging_root is not None:
                bases.add(Path(self._bridge_staging_root) / ".ally_staging")
            bases.add(config_dir() / "staging" / ".ally_staging")
            with contextlib.suppress(Exception):
                tx_peek = self._transport_factory() if self._transport_factory is not None else None
                if tx_peek is None or getattr(tx_peek, "mode_name", "") != "remote_ssh":
                    _, env, _, is_local = self._discover_env_and_roots(tx_peek)
                    bases.add(self._resolve_staging_base(env, is_local))

        purged = 0
        for base in bases:
            if not base.is_dir() or base.is_symlink():
                continue
            try:
                children = list(base.iterdir())
            except OSError:
                continue
            for child in children:
                if not child.is_dir() or child.is_symlink():
                    continue
                if not _UPLOAD_ID_RE.fullmatch(child.name):
                    continue
                updated_ts: float | None = None
                meta_file = child / "meta.json"
                if meta_file.is_file():
                    with contextlib.suppress(OSError, json.JSONDecodeError, ValueError, TypeError):
                        mdata = json.loads(meta_file.read_text(encoding="utf-8"))
                        if isinstance(mdata, dict) and mdata.get("updated_at_epoch") is not None:
                            updated_ts = float(mdata["updated_at_epoch"])
                if updated_ts is None:
                    with contextlib.suppress(OSError):
                        updated_ts = float(child.stat().st_mtime)
                if updated_ts is not None and (now - updated_ts) > ttl:
                    shutil.rmtree(child, ignore_errors=True)
                    with self._guard:
                        self._upload_locks.pop(child.name, None)
                    purged += 1
        return purged

    def init_upload(
        self,
        *,
        root: str,
        rel_path: str,
        total_bytes: int,
        sha256: str,
        chunk_size: int | None = None,
        overwrite: bool = False,
        idempotency_key: str = "",
        transport_override: HandheldTransport | None = None,
        preferred_data_root: str | None = None,
    ) -> dict[str, Any]:
        """Initialize or resume a 4 MiB chunked upload after allowlist, filename, and 2 GiB buffer checks."""
        clean_root_id = (root or "").strip()
        if not clean_root_id:
            raise SafetyViolationError("Upload root cannot be empty.")

        try:
            size_b = int(total_bytes)
        except (TypeError, ValueError) as exc:
            raise SafetyViolationError("total_bytes must be a non-negative integer.") from exc
        if size_b < 0 or size_b > self.max_total_upload_bytes:
            raise SafetyViolationError(
                f"total_bytes ({size_b}) is outside allowed bounds (0..{self.max_total_upload_bytes})."
            )

        clean_sha = (sha256 or "").strip().lower()
        if not _SHA256_HEX_RE.fullmatch(clean_sha):
            raise SafetyViolationError("sha256 must be a 64-character hexadecimal SHA-256 digest.")

        if chunk_size is None or int(chunk_size) == 0:
            eff_chunk = self.default_chunk_size
        else:
            eff_chunk = int(chunk_size)
            if eff_chunk < MIN_CHUNK_SIZE or eff_chunk > MAX_CHUNK_SIZE:
                raise SafetyViolationError(
                    f"chunk_size must be between {MIN_CHUNK_SIZE} and {MAX_CHUNK_SIZE} bytes."
                )

        segments = _parse_relative_segments(rel_path, allow_empty=False, label="upload path")
        clean_rel = "/".join(segments)

        _, env, roots_map, is_local = self._discover_env_and_roots(
            transport_override,
            preferred_data_root=preferred_data_root,
        )
        if clean_root_id not in roots_map:
            allowed_str = ", ".join(sorted(roots_map)) or "none"
            raise SafetyViolationError(
                f"Transfer root {clean_root_id!r} is not in the allowlist ({allowed_str})."
            )
        root_meta = roots_map[clean_root_id]
        if not root_meta["writable"]:
            raise SafetyViolationError(
                "Files cannot be sent to this folder. Choose another one."
            )

        target_path_str = _validate_target_within_root(
            _join_root_subpath(root_meta["path"], *segments),
            root_meta["path"],
        )

        clean_idem = (idempotency_key or "").strip()[:128]
        idem_tuple = (clean_idem, clean_root_id, clean_rel, size_b, clean_sha)
        if clean_idem:
            with self._guard:
                existing_id = self._idempotency_map.get(idem_tuple)
            if existing_id:
                with contextlib.suppress(TransferNotFoundError):
                    st = self.get_status(existing_id)
                    return {
                        "upload_id": st["upload_id"],
                        "chunk_size": st["chunk_size"],
                        "total_chunks": st["total_chunks"],
                        "received_chunks": st["received_chunks"],
                        "resumed": True,
                    }

        staging_base = self._resolve_staging_base(env, is_local)
        self.purge_expired_staging()
        with self._guard:
            self._prune_bridge_download_cache_unlocked()

        avail_bytes: int | None = (
            int(root_meta["free_bytes"]) if root_meta.get("free_bytes") is not None else None
        )
        if avail_bytes is None:
            norm_target = os.path.normpath(target_path_str)
            best_len = -1
            for vol in env.volumes:
                v_root = str(vol.get("root") or "").strip()
                if not v_root or vol.get("free_bytes") is None:
                    continue
                norm_v = os.path.normpath(v_root)
                if (
                    norm_target == norm_v
                    or norm_target.startswith(norm_v.rstrip("/\\") + os.sep)
                ) and len(norm_v) > best_len:
                    best_len = len(norm_v)
                    avail_bytes = int(vol["free_bytes"])
        if is_local:
            target_p = Path(target_path_str)
            root_p = Path(root_meta["path"])
            _assert_no_symlink_ancestors(target_p, root_p)
            if target_p.is_symlink() or target_p.is_dir():
                raise SafetyViolationError(
                    f"Cannot overwrite directory or symlink at {target_path_str}."
                )
            if target_p.exists() and not overwrite:
                raise SafetyViolationError(
                    f"{segments[-1]} is already in {root_meta.get('label') or clean_root_id}. "
                    "Rename the file, or remove the one on the handheld first."
                )
            if avail_bytes is None:
                existing_parent = _nearest_existing_parent(target_p) or staging_base
                with contextlib.suppress(OSError):
                    avail_bytes = int(shutil.disk_usage(existing_parent).free)

        if avail_bytes is not None:
            space = SpaceCheck(
                required_bytes=size_b,
                buffer_bytes=self.safety_buffer_bytes,
                available_bytes=max(0, avail_bytes),
            )
            if not space.ok:
                need_gib = (space.required_bytes + space.buffer_bytes) / (1024**3)
                avail_gib = space.available_bytes / (1024**3)
                raise InsufficientSpaceError(
                    f"There is not enough free space for this file. It needs {need_gib:.2f} GiB, "
                    f"and {avail_gib:.2f} GiB is free."
                )

        if not is_local:
            with contextlib.suppress(OSError):
                bridge_free = int(shutil.disk_usage(staging_base).free)
                b_space = SpaceCheck(
                    required_bytes=size_b,
                    buffer_bytes=self.safety_buffer_bytes,
                    available_bytes=max(0, bridge_free),
                )
                if not b_space.ok:
                    raise InsufficientSpaceError(
                        "There is not enough free space on the computer to pass this file on."
                    )

        total_chunks = 0 if size_b == 0 else math.ceil(size_b / eff_chunk)
        upload_id = f"up_{secrets.token_hex(12)}"
        staging_dir = staging_base / upload_id
        staging_dir.mkdir(parents=True, exist_ok=False)
        data_part = staging_dir / "data.part"
        fd = os.open(str(data_part), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)

        now_epoch = self._wall_time()
        meta: dict[str, Any] = {
            "upload_id": upload_id,
            "root": clean_root_id,
            "root_path": root_meta["path"],
            "rel_path": clean_rel,
            "target_path": target_path_str,
            "is_local": is_local,
            "total_bytes": size_b,
            "expected_sha256": clean_sha,
            "chunk_size": eff_chunk,
            "total_chunks": total_chunks,
            "received_chunks": [],
            "overwrite": bool(overwrite),
            "preferred_data_root": (
                preferred_data_root
                if (preferred_data_root is not None and preferred_data_root.strip())
                else ""
            ),
            "idempotency_key": clean_idem,
            "created_at": _now_local_iso(),
            "created_at_epoch": now_epoch,
            "updated_at_epoch": now_epoch,
        }
        self._write_meta_atomic(staging_dir, meta)

        if clean_idem:
            with self._guard:
                self._idempotency_map[idem_tuple] = upload_id

        return {
            "upload_id": upload_id,
            "chunk_size": eff_chunk,
            "total_chunks": total_chunks,
            "received_chunks": [],
        }

    def get_status(self, upload_id: str) -> dict[str, Any]:
        """Return current upload metadata and sorted received_chunks list for resume."""
        staging_dir = self._find_staging_dir(upload_id)
        with self._upload_lock(staging_dir.name):
            meta = self._read_meta(staging_dir)
            received = sorted({int(i) for i in (meta.get("received_chunks") or [])})
            chunk_sz = int(meta["chunk_size"])
            total_b = int(meta["total_bytes"])
            total_c = int(meta["total_chunks"])
            rec_bytes = 0
            for idx in received:
                if idx == total_c - 1 and total_c > 0:
                    rec_bytes += total_b - (total_c - 1) * chunk_sz
                else:
                    rec_bytes += chunk_sz
            return {
                "upload_id": str(meta["upload_id"]),
                "root": str(meta["root"]),
                "rel_path": str(meta["rel_path"]),
                "total_bytes": total_b,
                "sha256": str(meta["expected_sha256"]),
                "chunk_size": chunk_sz,
                "total_chunks": total_c,
                "received_chunks": received,
                "received_bytes": max(0, min(total_b, rec_bytes)),
                "created_at": str(meta.get("created_at") or ""),
            }

    def put_chunk(
        self,
        upload_id: str,
        index: int,
        chunk_bytes: bytes,
        *,
        expected_chunk_sha256: str,
    ) -> dict[str, Any]:
        """Verify X-Chunk-Sha256 and write a chunk at its exact offset inside data.part."""
        staging_dir = self._find_staging_dir(upload_id)
        clean_expected = (expected_chunk_sha256 or "").strip().lower()
        if not _SHA256_HEX_RE.fullmatch(clean_expected):
            raise TransferChecksumMismatchError(
                "Missing or malformed X-Chunk-Sha256 header (expected 64 hex characters)."
            )

        actual_sha = hashlib.sha256(chunk_bytes).hexdigest().lower()
        if not secrets.compare_digest(actual_sha, clean_expected):
            raise TransferChecksumMismatchError(
                f"Chunk {index} SHA-256 mismatch: expected {clean_expected}, got {actual_sha}.",
                details={"index": index, "expected": clean_expected, "actual": actual_sha},
            )

        with self._upload_lock(staging_dir.name):
            meta = self._read_meta(staging_dir)
            total_chunks = int(meta["total_chunks"])
            total_bytes = int(meta["total_bytes"])
            chunk_size = int(meta["chunk_size"])

            if total_bytes == 0:
                if index != 0 or len(chunk_bytes) != 0:
                    raise SafetyViolationError("Zero-byte upload accepts no non-empty chunks.")
                return {"index": 0, "received": True, "bytes": 0, "sha256": actual_sha}

            if index < 0 or index >= total_chunks:
                raise SafetyViolationError(
                    f"Chunk index {index} out of range (expected 0..{total_chunks - 1})."
                )

            expected_len = (
                total_bytes - (total_chunks - 1) * chunk_size
                if index == total_chunks - 1
                else chunk_size
            )
            if len(chunk_bytes) != expected_len:
                raise SafetyViolationError(
                    f"Chunk {index} length mismatch: expected {expected_len} bytes, "
                    f"received {len(chunk_bytes)} bytes."
                )

            data_part = staging_dir / "data.part"
            if not data_part.is_file() or data_part.is_symlink():
                raise TransferNotFoundError("Staging data.part file is missing.")

            offset = index * chunk_size
            with data_part.open("r+b") as fh:
                fh.seek(offset)
                fh.write(chunk_bytes)
                fh.flush()

            received_set = {int(i) for i in (meta.get("received_chunks") or [])}
            received_set.add(int(index))
            meta["received_chunks"] = sorted(received_set)
            meta["updated_at_epoch"] = self._wall_time()
            self._write_meta_atomic(staging_dir, meta)

        return {
            "index": int(index),
            "received": True,
            "bytes": len(chunk_bytes),
            "sha256": actual_sha,
        }

    def complete_upload(
        self,
        upload_id: str,
        *,
        transport_override: HandheldTransport | None = None,
        preferred_data_root: str | None = None,
    ) -> dict[str, Any]:
        """Verify all chunks received + full-file SHA-256 and atomically move into target root."""
        staging_dir = self._find_staging_dir(upload_id)
        with self._upload_lock(staging_dir.name):
            meta = self._read_meta(staging_dir)
            total_chunks = int(meta["total_chunks"])
            total_bytes = int(meta["total_bytes"])
            expected_sha = str(meta["expected_sha256"]).lower()
            received = {int(i) for i in (meta.get("received_chunks") or [])}

            missing = [idx for idx in range(total_chunks) if idx not in received]
            if missing:
                raise SafetyViolationError(
                    f"Cannot complete upload {upload_id}: missing {len(missing)} chunk(s) "
                    f"(first missing: {missing[0]})."
                )

            data_part = staging_dir / "data.part"
            push_dir = staging_dir / "push"
            if not data_part.exists() and push_dir.is_dir() and not push_dir.is_symlink():
                # The app stopped while an earlier attempt was sending the file; pick it up again.
                stranded = [p for p in push_dir.iterdir() if p.is_file() and not p.is_symlink()]
                if len(stranded) == 1:
                    os.replace(stranded[0], data_part)
            if not data_part.is_file() or data_part.is_symlink():
                raise TransferNotFoundError("Staging payload file is missing.")

            actual_size = int(data_part.stat().st_size)
            if actual_size != total_bytes:
                raise TransferChecksumMismatchError(
                    "The file did not arrive complete, so it was not kept. Send it again."
                )

            actual_sha = sha256_file(data_part).lower()
            if not secrets.compare_digest(actual_sha, expected_sha):
                raise TransferChecksumMismatchError(
                    "The file was damaged on the way, so it was not kept. Send it again.",
                    details={"expected": expected_sha, "actual": actual_sha},
                )

            root_id = str(meta["root"])
            rel_path = str(meta["rel_path"])
            overwrite = bool(meta.get("overwrite", False))
            is_local = bool(meta.get("is_local", True))
            target_path_str = str(meta["target_path"])
            root_path_str = str(meta["root_path"])

            if is_local:
                target_p = Path(target_path_str)
                root_p = Path(root_path_str)
                _assert_no_symlink_ancestors(target_p, root_p)
                if target_p.is_symlink() or target_p.is_dir():
                    raise SafetyViolationError(
                        f"Refusing to overwrite symlink or directory at {target_p}."
                    )
                if target_p.exists() and not overwrite:
                    raise SafetyViolationError(
                        f"{rel_path} is already there. Rename the file, or remove the one on the handheld first."
                    )
                target_p.parent.mkdir(parents=True, exist_ok=True)
                _assert_no_symlink_ancestors(target_p, root_p)
                try:
                    os.replace(data_part, target_p)
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        raise
                    same_dir_tmp = target_p.with_name(
                        f".{target_p.name}.ally_stage.{os.getpid()}.{secrets.token_hex(4)}.tmp"
                    )
                    try:
                        shutil.copy2(data_part, same_dir_tmp)
                        if sha256_file(same_dir_tmp).lower() != expected_sha:
                            raise TransferChecksumMismatchError(
                                "The file was damaged while it was being saved, so it was not kept. Send it again."
                            ) from None
                        os.replace(same_dir_tmp, target_p)
                        data_part.unlink(missing_ok=True)
                    except BaseException:
                        same_dir_tmp.unlink(missing_ok=True)
                        raise
                final_path = str(target_p)
            else:
                tx = transport_override or (
                    self._transport_factory() if self._transport_factory else None
                )
                if tx is None:
                    raise SafetyViolationError("No handheld transport available for bridge upload.")
                segments = _parse_relative_segments(rel_path, allow_empty=False)
                leaf_name = validate_single_folder_name(segments[-1], "upload filename")
                rel_dir = "/".join(segments[:-1])
                # Its own folder, so an upload named like our metadata file cannot replace it.
                push_dir.mkdir(exist_ok=True)
                named_src = push_dir / leaf_name
                meta_pref = str(meta.get("preferred_data_root") or "").strip()
                pref = (
                    preferred_data_root
                    if (preferred_data_root is not None and preferred_data_root.strip())
                    else (meta_pref or (self._preferred_data_root_fn() if self._preferred_data_root_fn else ""))
                )
                os.replace(data_part, named_src)
                try:
                    push_res = send_file_to_handheld(
                        tx,
                        local_path=named_src,
                        root_id=root_id,
                        rel_dir=rel_dir,
                        overwrite=overwrite,
                        preferred_data_root=pref,
                        safety_buffer_bytes=self.safety_buffer_bytes,
                    )
                except BaseException:
                    # Keep the verified upload where a retry looks for it.
                    os.replace(named_src, data_part)
                    raise
                final_path = str(push_res["remote_path"])
                local_cache_path = ""
                if root_id == "inbox":
                    cache_dir = self._resolve_bridge_download_cache_dir()
                    cache_slot = cache_dir / f"upcache_{meta['upload_id']}"
                    cache_slot.mkdir(parents=True, exist_ok=True)
                    cached_copy = cache_slot / leaf_name
                    with contextlib.suppress(OSError):
                        shutil.copy2(named_src, cached_copy)
                        if sha256_file(cached_copy).lower() == expected_sha:
                            local_cache_path = str(cached_copy)
                            with self._guard:
                                self._prune_bridge_download_cache_unlocked()
                                self._bridge_download_cache[("upload_cache", str(meta["upload_id"]))] = (
                                    cached_copy,
                                    expected_sha,
                                    self._wall_time(),
                                )
                        else:
                            cached_copy.unlink(missing_ok=True)
                            with contextlib.suppress(OSError):
                                cache_slot.rmdir()

            shutil.rmtree(staging_dir, ignore_errors=True)
            record = {
                "ok": True,
                "upload_id": str(meta["upload_id"]),
                "root": root_id,
                "rel_path": rel_path,
                "path": final_path,
                "local_cache_path": "" if is_local else local_cache_path,
                "is_local": is_local,
                "sha256": expected_sha,
                "bytes": total_bytes,
            }
            with self._guard:
                self._upload_locks.pop(staging_dir.name, None)
                self._completed_uploads[str(meta["upload_id"])] = record
                while len(self._completed_uploads) > 256:
                    self._completed_uploads.popitem(last=False)

        self.purge_expired_staging()
        return dict(record)

    def get_completed_upload(self, upload_id: str) -> dict[str, Any] | None:
        """Look up a recently completed upload record by upload_id (used by mod installer)."""
        with self._guard:
            rec = self._completed_uploads.get((upload_id or "").strip())
            return dict(rec) if rec is not None else None

    def _resolve_bridge_download_cache_dir(self) -> Path:
        base = (
            Path(self._bridge_staging_root)
            if self._bridge_staging_root is not None
            else (config_dir() / "staging")
        ) / ".ally_dl_cache"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _prune_bridge_download_cache_unlocked(self, *, max_entries: int = 12, ttl_s: float = 300.0) -> None:
        now = self._wall_time()
        cache_root = self._resolve_bridge_download_cache_dir()

        def _unlink_entry(entry_path: Path) -> None:
            try:
                entry_path.unlink(missing_ok=True)
            except OSError:
                return  # still being streamed on Windows; the orphan sweep removes it later
            parent_d = entry_path.parent
            if parent_d != cache_root:
                with contextlib.suppress(OSError):
                    parent_d.rmdir()

        expired_keys = [
            k
            for k, (p, _sha, ts) in self._bridge_download_cache.items()
            if (now - ts) > ttl_s or not p.is_file()
        ]
        for k in expired_keys:
            p, _, _ = self._bridge_download_cache.pop(k)
            _unlink_entry(p)
        while len(self._bridge_download_cache) > max_entries:
            _, (old_p, _, _) = self._bridge_download_cache.popitem(last=False)
            _unlink_entry(old_p)
        self._sweep_orphaned_download_cache(cache_root)

    def _sweep_orphaned_download_cache(self, cache_root: Path) -> None:
        """Remove cached copies of saves and ROMs left behind by an earlier run of the app."""
        tracked = {p.parent for p, _, _ in self._bridge_download_cache.values()}
        now = self._wall_time()
        try:
            slots = list(cache_root.iterdir())
        except OSError:
            return
        for slot in slots:
            if slot in tracked or slot.is_symlink() or not slot.is_dir():
                continue
            if not slot.name.startswith(_DOWNLOAD_CACHE_SLOT_PREFIXES):
                continue
            with contextlib.suppress(OSError):
                if now - slot.stat().st_mtime > DOWNLOAD_CACHE_ORPHAN_SECONDS:
                    shutil.rmtree(slot, ignore_errors=True)

    def _build_local_directory_snapshot_zip(
        self,
        saves_root: Path,
        requested_zip_name: str,
        *,
        staging_parent: Path | None = None,
    ) -> tuple[Path, str, Path] | None:
        """Synthesize an on-demand .zip when downloading a directory-backed save snapshot."""
        if not requested_zip_name.lower().endswith(".zip"):
            return None
        stem = requested_zip_name[:-4]
        if not stem:
            return None
        validate_single_folder_name(stem, "save snapshot ID")

        source_roots: list[tuple[Path, Path]] = []
        if stem == "ludusavi_latest":
            if not saves_root.is_dir() or saves_root.is_symlink():
                return None
            source_dirs = [
                child
                for child in sorted(saves_root.iterdir(), key=lambda c: c.name)
                if child.is_dir()
                and not child.is_symlink()
                and (child / "mapping.yaml").is_file()
                and not (child / "mapping.yaml").is_symlink()
            ]
            if not source_dirs:
                return None
            for gdir in source_dirs:
                _assert_no_symlink_ancestors(gdir, saves_root)
                source_roots.append((gdir, saves_root))
        else:
            snap_dir = saves_root / stem
            if not snap_dir.is_dir() or snap_dir.is_symlink():
                return None
            _assert_no_symlink_ancestors(snap_dir, saves_root)
            if not (snap_dir / "snapshot_manifest.json").is_file() and not (snap_dir / "mapping.yaml").is_file():
                return None
            source_roots.append((snap_dir, snap_dir))

        if staging_parent is not None:
            staging_parent.mkdir(parents=True, exist_ok=True)
            tmp_dir = Path(tempfile.mkdtemp(prefix="ally_snap_zip_", dir=str(staging_parent)))
        else:
            tmp_dir = Path(tempfile.mkdtemp(prefix="ally_snap_zip_"))
        zip_out = tmp_dir / requested_zip_name
        try:
            with zipfile.ZipFile(zip_out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for walk_root, rel_base in source_roots:
                    for dirpath, dirnames, filenames in os.walk(walk_root, followlinks=False):
                        dp = Path(dirpath)
                        dirnames[:] = [dn for dn in sorted(dirnames) if not (dp / dn).is_symlink()]
                        for fn in sorted(filenames):
                            fp = dp / fn
                            if fp.is_symlink() or not fp.is_file():
                                continue
                            zf.write(fp, arcname=fp.relative_to(rel_base).as_posix())
            return zip_out, sha256_file(zip_out).lower(), tmp_dir
        except BaseException:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise

    def _probe_or_synthesize_remote_download(
        self,
        tx: HandheldTransport,
        *,
        root_id: str,
        root_path: str,
        target_str: str,
        segments: list[str],
    ) -> tuple[int, int, str]:
        """Probe remote file (size, mtime_ns), or synthesize an archive if a directory save snapshot is requested."""
        probe_py = r"""
import json, os, sys, tempfile, zipfile

root_p = %s
target_p = %s
is_save_snap_req = %s
snap_stem = %s

def _is_link(p):
    try:
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

real_root = os.path.normcase(os.path.realpath(root_p)) if os.path.exists(root_p) else os.path.normcase(os.path.abspath(root_p))

if os.path.exists(target_p):
    if _is_link(target_p) or not os.path.isfile(target_p):
        print(json.dumps({"ok": False, "code": "SAFETY", "error": "Download target must be a regular non-symlink file."}))
        sys.exit(0)
    real_t = os.path.normcase(os.path.realpath(target_p))
    if os.path.commonpath([real_root, real_t]) != real_root:
        print(json.dumps({"ok": False, "code": "SAFETY", "error": "Download source escaped allowlisted transfer root."}))
        sys.exit(0)
    st = os.stat(target_p)
    print(json.dumps({"ok": True, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns), "rel_override": ""}))
    sys.exit(0)

if is_save_snap_req and snap_stem:
    snap_dir = os.path.join(root_p, snap_stem)
    if snap_stem == "ludusavi_latest" and os.path.isdir(root_p) and not _is_link(root_p):
        gdirs = [
            os.path.join(root_p, name)
            for name in sorted(os.listdir(root_p))
            if os.path.isdir(os.path.join(root_p, name))
            and not _is_link(os.path.join(root_p, name))
            and os.path.isfile(os.path.join(root_p, name, "mapping.yaml"))
        ]
        if gdirs:
            max_mt = max(int(os.stat(os.path.join(g, "mapping.yaml")).st_mtime_ns) for g in gdirs)
            print(json.dumps({"ok": True, "synthesize_dir": "ludusavi_latest", "size": -1, "mtime_ns": max_mt, "rel_override": ""}))
            sys.exit(0)
    elif os.path.isdir(snap_dir) and not _is_link(snap_dir):
        real_sd = os.path.normcase(os.path.realpath(snap_dir))
        if os.path.commonpath([real_root, real_sd]) == real_root:
            mf = os.path.join(snap_dir, "snapshot_manifest.json")
            if os.path.isfile(mf) and not _is_link(mf):
                st = os.stat(mf)
                print(json.dumps({"ok": True, "synthesize_dir": snap_stem, "size": -1, "mtime_ns": int(st.st_mtime_ns), "rel_override": ""}))
                sys.exit(0)

print(json.dumps({"ok": False, "code": "NOT_FOUND", "error": "File not found"}))
""" % (  # noqa: UP031
            json.dumps(root_path),
            json.dumps(target_str),
            repr(bool(root_id == "save_backups" and len(segments) == 1 and segments[0].lower().endswith(".zip"))),
            json.dumps(segments[0][:-4] if (len(segments) == 1 and segments[0].lower().endswith(".zip")) else ""),
        )
        res = tx.run_python(probe_py, timeout=25)
        if not res.ok or not res.stdout.strip():
            raise SafetyViolationError((res.stderr or "Could not verify remote download target.").strip())
        parsed = json.loads(res.stdout)
        if not parsed.get("ok"):
            if parsed.get("code") == "NOT_FOUND":
                raise TransferNotFoundError(f"File not found: {'/'.join(segments)}")
            raise SafetyViolationError(str(parsed.get("error") or "Invalid remote download target."))
        synth_name = str(parsed.get("synthesize_dir") or "")
        return (
            -1 if synth_name else json_int(parsed.get("size"), "file size"),
            json_int(parsed.get("mtime_ns"), "file time"),
            synth_name,
        )

    def _pull_remote_directory_snapshot_zip(
        self,
        tx: HandheldTransport,
        *,
        saves_root_path: str,
        synth_dir_name: str,
        dest_zip_path: Path,
    ) -> str:
        """Build a temporary .zip of a remote directory snapshot on the handheld, download it, and unlink remote temp."""
        zip_py = r"""
import hashlib, json, os, sys, tempfile, zipfile

root_p = %s
synth_name = %s

def _is_link(p):
    try:
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

fd, tmp_zip = tempfile.mkstemp(prefix="ally_snap_", suffix=".zip")
os.close(fd)
try:
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if synth_name == "ludusavi_latest":
            for name in sorted(os.listdir(root_p)):
                gdir = os.path.join(root_p, name)
                if not os.path.isdir(gdir) or _is_link(gdir) or not os.path.isfile(os.path.join(gdir, "mapping.yaml")):
                    continue
                for dp, dns, fns in os.walk(gdir):
                    dns[:] = [d for d in sorted(dns) if not _is_link(os.path.join(dp, d))]
                    for fn in sorted(fns):
                        fp = os.path.join(dp, fn)
                        if not _is_link(fp) and os.path.isfile(fp):
                            arc = os.path.relpath(fp, root_p).replace("\\", "/")
                            zf.write(fp, arcname=arc)
        else:
            sdir = os.path.join(root_p, synth_name)
            for dp, dns, fns in os.walk(sdir):
                dns[:] = [d for d in sorted(dns) if not _is_link(os.path.join(dp, d))]
                for fn in sorted(fns):
                    fp = os.path.join(dp, fn)
                    if not _is_link(fp) and os.path.isfile(fp):
                        arc = os.path.relpath(fp, sdir).replace("\\", "/")
                        zf.write(fp, arcname=arc)
    h = hashlib.sha256()
    with open(tmp_zip, "rb") as rfh:
        while True:
            b = rfh.read(65536)
            if not b:
                break
            h.update(b)
    print(json.dumps({"ok": True, "tmp_zip": tmp_zip, "sha256": h.hexdigest()}))
except Exception as exc:
    try:
        os.unlink(tmp_zip)
    except OSError:
        pass
    print(json.dumps({"ok": False, "error": str(exc)}))
""" % (json.dumps(saves_root_path), json.dumps(synth_dir_name))  # noqa: UP031
        zres = tx.run_python(zip_py, timeout=120)
        if not zres.ok or not zres.stdout.strip():
            raise SafetyViolationError((zres.stderr or "The backup could not be packed for download.").strip())
        zinfo = json.loads(zres.stdout)
        if not zinfo.get("ok"):
            raise SafetyViolationError(str(zinfo.get("error") or "Failed creating remote save snapshot zip."))
        remote_tmp = str(zinfo["tmp_zip"])
        expected_sha = str(zinfo["sha256"]).lower()
        try:
            tx.download_file(remote_tmp, dest_zip_path)
        finally:
            tx.run_python(
                f"import os\ntry:\n os.unlink({json.dumps(remote_tmp)})\nexcept OSError:\n pass\n",
                timeout=15,
            )
        actual_sha = sha256_file(dest_zip_path).lower()
        if actual_sha != expected_sha:
            dest_zip_path.unlink(missing_ok=True)
            raise TransferChecksumMismatchError(
                "The backup was damaged on the way, so it was not kept. Download it again."
            )
        return actual_sha

    def prepare_download(
        self,
        *,
        root: str,
        rel_path: str,
        range_header: str | None = None,
        transport_override: HandheldTransport | None = None,
        preferred_data_root: str | None = None,
    ) -> DownloadResponsePlan:
        """Validate allowlisted download path, compute full SHA-256, and resolve HTTP Range slice."""
        clean_root_id = (root or "").strip()
        if not clean_root_id:
            raise SafetyViolationError("Download root cannot be empty.")
        segments = _parse_relative_segments(rel_path, allow_empty=False, label="download path")

        tx, _, roots_map, is_local = self._discover_env_and_roots(
            transport_override,
            preferred_data_root=preferred_data_root,
        )
        if clean_root_id not in roots_map:
            allowed_str = ", ".join(sorted(roots_map)) or "none"
            raise SafetyViolationError(
                f"Transfer root {clean_root_id!r} is not in the allowlist ({allowed_str})."
            )
        root_meta = roots_map[clean_root_id]
        target_str = _validate_target_within_root(
            _join_root_subpath(root_meta["path"], *segments),
            root_meta["path"],
        )

        cleanup_dir: Path | None = None
        if is_local:
            local_file = Path(target_str)
            root_p = Path(root_meta["path"])
            if not local_file.exists():
                if clean_root_id == "save_backups" and len(segments) == 1 and segments[0].lower().endswith(".zip"):
                    cache_dir = self._resolve_bridge_download_cache_dir()
                    synth = self._build_local_directory_snapshot_zip(
                        root_p,
                        segments[0],
                        staging_parent=cache_dir,
                    )
                    if synth is not None:
                        zip_file, zip_sha, synth_tmp = synth
                        try:
                            cache_slot = cache_dir / f"local_snap_{zip_sha[:24]}"
                            cache_slot.mkdir(parents=True, exist_ok=True)
                            cached_dest = cache_slot / segments[0]
                            if not cached_dest.is_file():
                                os.replace(zip_file, cached_dest)
                        finally:
                            shutil.rmtree(synth_tmp, ignore_errors=True)
                        with self._guard:
                            self._prune_bridge_download_cache_unlocked()
                            self._bridge_download_cache[("local_snap", str(root_p), segments[0], zip_sha)] = (
                                cached_dest,
                                zip_sha,
                                self._wall_time(),
                            )
                        local_file = cached_dest
                        full_sha = zip_sha
                    else:
                        raise TransferNotFoundError(f"File not found: {rel_path}")
                else:
                    raise TransferNotFoundError(f"File not found: {rel_path}")
            else:
                _assert_no_symlink_ancestors(local_file, root_p)
                if local_file.is_symlink() or not local_file.is_file():
                    raise SafetyViolationError("Download target must be a regular non-symlink file.")
                full_sha = sha256_file(local_file).lower()
        else:
            if tx is None:
                raise SafetyViolationError("No handheld transport available for bridge download.")
            rel_norm = "/".join(segments)
            remote_size, remote_mtime_ns, synth_dir = self._probe_or_synthesize_remote_download(
                tx,
                root_id=clean_root_id,
                root_path=root_meta["path"],
                target_str=target_str,
                segments=segments,
            )
            cache_key = (
                id(tx),
                root_meta["path"],
                rel_norm,
                remote_size,
                remote_mtime_ns,
                synth_dir,
            )
            cached_hit: tuple[Path, str] | None = None
            with self._guard:
                self._prune_bridge_download_cache_unlocked()
                existing = self._bridge_download_cache.get(cache_key)
                if existing is not None and existing[0].is_file():
                    self._bridge_download_cache.move_to_end(cache_key)
                    self._bridge_download_cache[cache_key] = (existing[0], existing[1], self._wall_time())
                    cached_hit = (existing[0], existing[1])

            if cached_hit is not None:
                local_file, full_sha = cached_hit
            else:
                cache_dir = self._resolve_bridge_download_cache_dir()
                tmp_dir = Path(tempfile.mkdtemp(prefix="ally_dl_", dir=str(cache_dir)))
                pref = (
                    preferred_data_root
                    if (preferred_data_root is not None and preferred_data_root.strip())
                    else (self._preferred_data_root_fn() if self._preferred_data_root_fn else "")
                )
                try:
                    if synth_dir:
                        staged_p = tmp_dir / segments[-1]
                        full_sha = self._pull_remote_directory_snapshot_zip(
                            tx,
                            saves_root_path=root_meta["path"],
                            synth_dir_name=synth_dir,
                            dest_zip_path=staged_p,
                        )
                    else:
                        pulled = pull_file_from_handheld(
                            tx,
                            root_id=clean_root_id,
                            rel_path=rel_norm,
                            local_dest=tmp_dir,
                            preferred_data_root=pref,
                            overwrite=True,
                        )
                        staged_p = Path(pulled["local_path"])
                        full_sha = str(pulled["sha256"]).lower()
                    cache_slot = cache_dir / f"dl_{secrets.token_hex(8)}"
                    cache_slot.mkdir(parents=True, exist_ok=True)
                    cached_dest = cache_slot / segments[-1]
                    os.replace(staged_p, cached_dest)
                except FileNotFoundError as exc:
                    raise TransferNotFoundError(f"File not found: {rel_path}") from exc
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)

                with self._guard:
                    self._prune_bridge_download_cache_unlocked()
                    self._bridge_download_cache[cache_key] = (
                        cached_dest,
                        full_sha,
                        self._wall_time(),
                    )
                local_file = cached_dest

        try:
            file_size = int(local_file.stat().st_size)
            byte_range = parse_http_byte_range(range_header, file_size)
        except BaseException:
            if cleanup_dir is not None:
                shutil.rmtree(cleanup_dir, ignore_errors=True)
            raise

        leaf_name = segments[-1]
        if byte_range is None:
            end_idx = max(0, file_size - 1)
            return DownloadResponsePlan(
                status=200,
                filename=leaf_name,
                file_size=file_size,
                start=0,
                end=end_idx,
                content_length=file_size,
                file_sha256=full_sha,
                content_range=None,
                local_file=local_file,
                cleanup_dir=cleanup_dir,
            )

        start, end, length = byte_range
        return DownloadResponsePlan(
            status=206,
            filename=leaf_name,
            file_size=file_size,
            start=start,
            end=end,
            content_length=length,
            file_sha256=full_sha,
            content_range=f"bytes {start}-{end}/{file_size}",
            local_file=local_file,
            cleanup_dir=cleanup_dir,
        )
