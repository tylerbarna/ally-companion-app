"""Multi-threaded TLS HTTP/1.1 server for Mode A (handheld :8766) and Mode B (bridge :8767)."""

from __future__ import annotations

import collections
import contextlib
import copy
import ipaddress
import os
import queue
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ..config import CompanionConfig, config_dir, load_config
from ..features.capabilities import inspect_capabilities
from ..features.mods.discovery import classify_moddable_games
from ..features.save_picker import load_scan
from ..features.snapshot import collect_overview_snapshot
from ..jobs import JobManager, JobRecord
from ..locks import OperationLockManager
from ..safety import (
    bind_exclusive_http_server,
    lookup_own_addresses,
)
from ..safety import local_iso_now as _now_local_iso
from ..transport import HandheldTransport, LocalWindowsTransport, SshTransport
from ..web.server import _demo_snapshot
from .auth import RequestAuthenticator
from .handlers import ApiError, MobileApiRequestHandler
from .pairing import VALID_PAIRING_ROLES, PairingManager
from .tls import DeferredTlsServerMixin, TlsIdentity, create_tls_server_context, ensure_tls_identity
from .transfers import DEFAULT_CHUNK_SIZE, ChunkedTransferManager

DEFAULT_AGENT_PORT = 8766
DEFAULT_BRIDGE_PORT = 8767
DEFAULT_POWER_DELAY_SECONDS = 2.0
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 15.0
MAX_EVENT_STREAMS_PER_CLIENT = 4
SAVE_LIST_SECONDS = 600.0
PROBE_WAIT_SECONDS = 20.0


def detect_advertised_hosts(bind_host: str = "0.0.0.0") -> list[str]:
    """Return candidate local LAN and Tailscale IP addresses for QR endpoint URLs."""
    clean_bind = (bind_host or "0.0.0.0").strip()
    if clean_bind not in ("", "0.0.0.0", "::"):
        return [clean_bind]

    found: list[str] = []
    seen: set[str] = set()

    def _add(ip_str: str) -> None:
        raw = (ip_str or "").strip()
        if not raw or raw in seen:
            return
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            return
        if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
            return
        seen.add(raw)
        found.append(raw)

    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe_sock:
        probe_sock.connect(("192.0.2.1", 80))
        _add(str(probe_sock.getsockname()[0]))

    if not found:
        for ip_str in lookup_own_addresses():
            _add(ip_str)

    if not found:
        found.append("127.0.0.1")
    return found


def _enrich_overview_for_mobile_contract(payload: dict[str, Any], *, role: str) -> dict[str, Any]:
    """Ensure mobile Zod OverviewResponseSchema fields are present alongside existing Python keys."""
    hw = dict(payload.get("hardware") or {})
    hw.setdefault("friendly_name", "ASUS ROG Ally X (RC72LA)")
    hw.setdefault("manufacturer", "ASUSTeK COMPUTER INC.")
    hw.setdefault("model_code", str(hw.get("model") or hw.get("device_class") or "RC72LA"))
    hw.setdefault("cpu", "AMD Ryzen Z1 Extreme")
    ram_gb = float(hw.get("total_ram_gb") or 24.0)
    hw.setdefault("ram_total_bytes", round(ram_gb * (1024**3)))
    hw.setdefault("os_caption", "Windows 11 Home")
    hw.setdefault("os_build", "26200")
    hw.setdefault("has_sd_thermal_advisory", bool(hw.get("advisories")))
    payload["hardware"] = hw

    env = dict(payload.get("environment") or {})
    env.setdefault("steam_path", r"C:\Program Files (x86)\Steam")
    env.setdefault("steam_libraries", [str(env["steam_path"])])
    env.setdefault("xbox_roots", [r"C:\XboxGames"])
    env.setdefault("backup_root", r"D:\AllyCompanion")
    emu_roots = list(env.get("emulation_roots") or [])
    env.setdefault("emulation_root", str(emu_roots[0]) if emu_roots else "")
    norm_vols: list[dict[str, Any]] = []
    for raw_v in (env.get("volumes") or []):
        if not isinstance(raw_v, dict):
            continue
        v_copy = dict(raw_v)
        let = str(v_copy.get("letter") or v_copy.get("drive") or "C").rstrip(":").strip().upper() or "C"
        v_copy.setdefault("drive", f"{let}:")
        v_copy.setdefault("filesystem", str(v_copy.get("fs") or "NTFS"))
        v_copy.setdefault("label", str(v_copy.get("label") or ""))
        norm_vols.append(v_copy)
    env["volumes"] = norm_vols
    payload["environment"] = env

    sys_d = dict(payload.get("system") or {})
    # The mobile schema needs concrete values here, so unknown readings fall back to the cautious one and the
    # companion *_known / *_status fields say that it was not measured.
    sys_d["battery_known"] = sys_d.get("battery_percent") is not None
    if not sys_d["battery_known"]:
        sys_d["battery_percent"] = 0
    sys_d.setdefault("on_ac_power", bool(sys_d.get("on_ac", False)))
    for flag, status_key, source_key in (
        ("antivirus_enabled", "antivirus_status", "defender_enabled"),
        ("realtime_protection_enabled", "realtime_protection_status", "realtime_protection"),
    ):
        reading = sys_d.get(source_key)
        sys_d[status_key] = "unknown" if reading is None else ("on" if reading else "off")
        sys_d.setdefault(flag, bool(reading))
    presets_cur = payload.get("presets_current") if isinstance(payload.get("presets_current"), dict) else {}
    default_hib = bool(presets_cur.get("all_schemes_hibernate", payload.get("mode") == "demo"))
    if sys_d.get("fast_startup_enabled") is None:
        sys_d["fast_startup_enabled"] = bool(presets_cur.get("fast_startup_enabled", False))
    else:
        sys_d["fast_startup_enabled"] = bool(sys_d["fast_startup_enabled"])
    if sys_d.get("all_schemes_hibernate") is None:
        sys_d["all_schemes_hibernate"] = default_hib
    else:
        sys_d["all_schemes_hibernate"] = bool(sys_d["all_schemes_hibernate"])
    sys_d.setdefault("sshd_running", str(sys_d.get("sshd_status") or "").strip().lower() == "running")
    sys_d["paired_phones_count"] = int(payload.get("paired_devices_count") or 0)
    payload["system"] = sys_d

    ep_info = dict(payload.get("endpoint_info") or {})
    ep_info.setdefault("mode", "pc_bridge" if role == "bridge" else "handheld_direct")
    ep_info.setdefault("agent_listener_mode", "on_demand")
    payload["endpoint_info"] = ep_info
    return payload


@dataclass
class MobileServerState:
    """Shared runtime state for an Ally Companion mobile TLS server instance."""

    role: str
    bind_host: str
    port: int
    config: CompanionConfig
    tls_identity: TlsIdentity
    pairing_manager: PairingManager
    authenticator: RequestAuthenticator
    lock_manager: OperationLockManager
    job_manager: JobManager
    transfer_manager: ChunkedTransferManager
    demo_mode: bool = False
    cache_ttl_seconds: float = 10.0
    power_delay_seconds: float = DEFAULT_POWER_DELAY_SECONDS
    heartbeat_interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS
    transport_override: HandheldTransport | None = None
    handheld_transports: dict[str, HandheldTransport] = field(default_factory=dict)
    bridge_staging_dir: Path | None = None
    power_action_hook: Callable[[str, HandheldTransport | None], None] | None = None
    shutdown_event: threading.Event = field(default_factory=threading.Event)

    config_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _cache_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _save_lists: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)
    _cached_overviews: dict[str, tuple[float, dict[str, Any]]] = field(
        default_factory=dict, repr=False
    )
    _audit_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _audit_log: collections.deque[dict[str, Any]] = field(
        default_factory=lambda: collections.deque(maxlen=50), repr=False
    )
    _idem_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _idempotent_jobs: collections.OrderedDict[tuple[str, str, str], str] = field(
        default_factory=collections.OrderedDict, repr=False
    )
    _event_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _extra_subscribers: list[queue.Queue[dict[str, Any]]] = field(default_factory=list, repr=False)
    _probe_cache_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _probe_cache: dict[str, tuple[float, bool]] = field(default_factory=dict, repr=False)
    _probes_in_flight: dict[str, threading.Event] = field(default_factory=dict, repr=False)
    _sse_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _sse_counts: collections.Counter[str] = field(default_factory=collections.Counter, repr=False)

    def advertised_endpoints(self) -> list[str]:
        hosts = detect_advertised_hosts(self.bind_host)
        urls: list[str] = []
        for h in hosts:
            host_fmt = f"[{h}]" if ":" in h and not h.startswith("[") else h
            urls.append(f"https://{host_fmt}:{self.port}")
        return urls

    def get_bridge_staging_dir(self) -> Path:
        base = self.bridge_staging_dir or (config_dir() / "staging")
        base.mkdir(parents=True, exist_ok=True)
        return base

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._cached_overviews.clear()
        with self._probe_cache_lock:
            self._probe_cache.clear()

    def probe_handheld_reachable(
        self,
        handheld_id: str | None = None,
        *,
        ttl_seconds: float = 3.0,
    ) -> bool:
        """Probe whether the active handheld is awake when running in PC Bridge mode.

        Unauthenticated callers reach this through ``/ping``, so each configured handheld gets at most one probe
        at a time, and an unknown ID is neither probed nor remembered.
        """
        if self.role != "bridge" or self.demo_mode:
            return True
        cache_key = "__default__"
        if handheld_id:
            known = self._known_handheld_key(handheld_id)
            if known is None:
                return False
            cache_key = known
        now = time.monotonic()
        with self._probe_cache_lock:
            cached = self._probe_cache.get(cache_key)
            if cached is not None and (now - cached[0]) < max(0.25, float(ttl_seconds)):
                return cached[1]
            in_flight = self._probes_in_flight.get(cache_key)
            if in_flight is None:
                done = self._probes_in_flight[cache_key] = threading.Event()
        if in_flight is not None:
            in_flight.wait(timeout=PROBE_WAIT_SECONDS)
            with self._probe_cache_lock:
                cached = self._probe_cache.get(cache_key)
            return bool(cached and cached[1])
        reachable = False
        try:
            reachable = self._probe_handheld_once(handheld_id)
        finally:
            with self._probe_cache_lock:
                self._probe_cache[cache_key] = (time.monotonic(), reachable)
                self._probes_in_flight.pop(cache_key, None)
            done.set()
        return reachable

    def config_snapshot(self) -> CompanionConfig:
        """Return a private copy of the settings, so handheld calls never run under ``config_lock``."""
        with self.config_lock:
            return copy.deepcopy(self.config)

    def left_out_saves(self, handheld_id: str | None) -> list[str]:
        """Name the games a person unticked for this handheld on the Saves page of this computer or handheld."""
        cfg = self.config_snapshot()
        if handheld_id:
            cfg.active_device_id = handheld_id
        return load_scan(cfg)["skip"]

    def remember_save_list(self, handheld_id: str | None, found: dict[str, Any]) -> None:
        self._save_lists[self._save_list_key(handheld_id)] = (time.monotonic(), found)

    def recent_save_list(self, handheld_id: str | None) -> dict[str, Any] | None:
        """Return the list of a backup preview, as long as it can still be the one a person just confirmed."""
        made, found = self._save_lists.get(self._save_list_key(handheld_id), (0.0, None))
        return found if found is not None and time.monotonic() - made < SAVE_LIST_SECONDS else None

    def _save_list_key(self, handheld_id: str | None) -> str:
        with self.config_lock:
            return (handheld_id or self.config.active_device_id or self.config.host).lower()

    def _known_handheld_key(self, handheld_id: str) -> str | None:
        wanted = handheld_id.lower()
        with self.config_lock:
            configured = [str(d.get("id") or "") for d in self.config.get_devices()]
        return next((k for k in (*configured, *self.handheld_transports) if k and k.lower() == wanted), None)

    def _probe_handheld_once(self, handheld_id: str | None) -> bool:
        try:
            tx, _ = self.resolve_transport(handheld_id)
            if tx is None:
                return True
            return bool(tx.probe().get("ok"))
        except Exception:  # noqa: BLE001
            return False

    @contextlib.contextmanager
    def event_stream_slot(self, client_id: str) -> Iterator[None]:
        """Limit how many long-lived event streams one phone can hold open."""
        with self._sse_lock:
            if self._sse_counts[client_id] >= MAX_EVENT_STREAMS_PER_CLIENT:
                raise ApiError(
                    "RATE_LIMITED",
                    "Too many event streams are open from this phone. Close one and retry.",
                    status=429,
                )
            self._sse_counts[client_id] += 1
        try:
            yield
        finally:
            with self._sse_lock:
                self._sse_counts[client_id] -= 1
                if self._sse_counts[client_id] <= 0:
                    del self._sse_counts[client_id]

    def record_audit(
        self,
        initiator: str,
        action: str,
        outcome: str,
        details: dict[str, Any] | None = None,
        *,
        summary: str = "",
    ) -> None:
        raw_outcome = (outcome or "ok").strip()
        low = raw_outcome.lower()
        if low in ("ok", "completed", "scheduled"):
            norm_outcome = "ok"
        elif low == "preview":
            norm_outcome = "preview"
        elif low == "blocked":
            norm_outcome = "blocked"
        else:
            norm_outcome = "failed"

        eff_summary = summary.strip()
        if not eff_summary:
            if ":" in raw_outcome:
                eff_summary = f"{action}: {raw_outcome.split(':', 1)[1].strip()}"
            else:
                eff_summary = f"{action} ({raw_outcome})"

        entry: dict[str, Any] = {
            "timestamp": _now_local_iso(),
            "initiator": initiator,
            "action": action,
            "outcome": norm_outcome,
            "summary": eff_summary,
        }
        if details:
            entry["details"] = details
        with self._audit_lock:
            self._audit_log.appendleft(entry)

    def get_audit_log(self) -> list[dict[str, Any]]:
        with self._audit_lock:
            return list(self._audit_log)

    def lookup_idempotent_job(
        self,
        client_id: str,
        job_type: str,
        idempotency_key: str,
    ) -> JobRecord | None:
        with self._idem_lock:
            jid = self._idempotent_jobs.get((client_id, job_type, idempotency_key))
        if not jid:
            return None
        return self.job_manager.get(jid)

    def record_idempotent_job(
        self,
        client_id: str,
        job_type: str,
        idempotency_key: str,
        job_id: str,
    ) -> None:
        with self._idem_lock:
            key = (client_id, job_type, idempotency_key)
            self._idempotent_jobs[key] = job_id
            self._idempotent_jobs.move_to_end(key)
            while len(self._idempotent_jobs) > 512:
                self._idempotent_jobs.popitem(last=False)

    def publish_event(self, event_name: str, data: dict[str, Any]) -> None:
        payload = {"event": event_name, **data, "timestamp": _now_local_iso()}
        with self._event_lock:
            targets = list(self._extra_subscribers)
        for q in targets:
            try:
                q.put_nowait(payload)
            except queue.Full:
                with contextlib.suppress(queue.Empty):
                    q.get_nowait()
                with contextlib.suppress(queue.Full):
                    q.put_nowait(payload)

    @contextlib.contextmanager
    def subscribe_events(self, *, job_id: str | None = None) -> Iterator[queue.Queue[dict[str, Any]]]:
        """Multiplex JobManager events and lock/system events onto a single queue."""
        merged_q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=256)
        stop_ev = threading.Event()
        with self._event_lock:
            self._extra_subscribers.append(merged_q)

        with self.job_manager.subscription(job_id=job_id) as job_q:

            def _pump_jobs() -> None:
                while not stop_ev.is_set() and not self.shutdown_event.is_set():
                    try:
                        ev = job_q.get(timeout=0.25)
                        with contextlib.suppress(queue.Full):
                            merged_q.put_nowait(ev)
                    except queue.Empty:
                        continue

            pump = threading.Thread(target=_pump_jobs, name="ally-sse-pump", daemon=True)
            pump.start()
            try:
                yield merged_q
            finally:
                stop_ev.set()
                with self._event_lock:
                    self._extra_subscribers = [
                        q for q in self._extra_subscribers if q is not merged_q
                    ]

    def resolve_transport(
        self,
        handheld_id: str | None = None,
    ) -> tuple[HandheldTransport | None, str]:
        """Resolve active HandheldTransport and preferred data_root for direct or bridge calls."""
        if handheld_id:
            with self.config_lock:
                custom_emu = self.config.custom_emulation_root
                devices = self.config.get_devices()
                matched = next(
                    (d for d in devices if str(d.get("id") or "").lower() == handheld_id.lower()),
                    None,
                )
                fallback_root = self.config.data_root
                preset_tx = next(
                    (v for k, v in self.handheld_transports.items() if k.lower() == handheld_id.lower()),
                    None,
                )
            if preset_tx is not None:
                d_root = (
                    str(matched.get("data_root") or "")
                    if matched is not None
                    else fallback_root
                )
                with contextlib.suppress(AttributeError, TypeError):
                    preset_tx._ally_custom_emulation_root = custom_emu  # type: ignore[attr-defined]
                return preset_tx, d_root
            if matched is None:
                raise ApiError(
                    "HANDHELD_UNREACHABLE",
                    f"Handheld profile {handheld_id!r} is not configured on this bridge.",
                    status=404,
                )
            d_mode = str(matched.get("mode") or "remote_ssh")
            d_root = str(matched.get("data_root") or "")
            tx_h: HandheldTransport
            if d_mode == "local_handheld":
                tx_h = LocalWindowsTransport()
            else:
                tx_h = SshTransport(
                    host=str(matched.get("host") or ""),
                    ssh_user=str(matched.get("ssh_user") or ""),
                    ssh_key=str(matched.get("ssh_key") or ""),
                    port=int(matched.get("port") or 22),
                )
            with contextlib.suppress(AttributeError, TypeError):
                tx_h._ally_custom_emulation_root = custom_emu  # type: ignore[attr-defined]
            return tx_h, d_root

        if self.transport_override is not None:
            with self.config_lock:
                override_root = self.config.data_root
                override_emu = self.config.custom_emulation_root
            with contextlib.suppress(AttributeError, TypeError):
                self.transport_override._ally_custom_emulation_root = override_emu  # type: ignore[attr-defined]
            return self.transport_override, override_root

        if self.handheld_transports:
            with self.config_lock:
                active_id = str(self.config.active_device_id or "").strip()
                active_root = self.config.data_root
                active_emu = self.config.custom_emulation_root
                active_preset = (
                    next(
                        (v for k, v in self.handheld_transports.items() if k.lower() == active_id.lower()),
                        None,
                    )
                    if active_id
                    else None
                ) or next(iter(self.handheld_transports.values()), None)
            if active_preset is not None:
                with contextlib.suppress(AttributeError, TypeError):
                    active_preset._ally_custom_emulation_root = active_emu  # type: ignore[attr-defined]
                return active_preset, active_root

        if self.demo_mode:
            return None, ""

        with self.config_lock:
            mode = self.config.resolved_mode()
            host = self.config.host
            user = self.config.ssh_user
            key = self.config.ssh_key
            port = self.config.port
            data_root = self.config.data_root
            custom_emu = self.config.custom_emulation_root

        tx: HandheldTransport
        if mode == "local_handheld" or (self.role == "handheld" and not host.strip()):
            tx = LocalWindowsTransport()
        else:
            tx = SshTransport(host=host, ssh_user=user, ssh_key=key, port=port)
        with contextlib.suppress(AttributeError, TypeError):
            tx._ally_custom_emulation_root = custom_emu  # type: ignore[attr-defined]
        return tx, data_root

    def collect_overview(
        self,
        *,
        handheld_id: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        cache_key = handheld_id or "__default__"
        if not force:
            with self._cache_lock:
                cached_pair = self._cached_overviews.get(cache_key)
                if cached_pair is not None and (time.monotonic() - cached_pair[0]) < self.cache_ttl_seconds:
                    snap_copy = dict(cached_pair[1])
                    snap_copy["active_lock"] = self.lock_manager.current_lock()
                    snap_copy["paired_devices_count"] = len(self.pairing_manager.list_devices())
                    return _enrich_overview_for_mobile_contract(snap_copy, role=self.role)

        tx, data_root = self.resolve_transport(handheld_id)
        if tx is None:
            demo = _demo_snapshot()
            demo_caps = inspect_capabilities(None, self.config_snapshot(), snapshot=demo)
            payload = {
                "api_version": 1,
                "generated_at": _now_local_iso(),
                "device_id": self.pairing_manager.device_id,
                "device_name": self.pairing_manager.device_name,
                "role": self.role,
                "mode": "demo",
                "handheld_profile": demo.get("handheld_profile"),
                "capabilities": demo_caps,
                "hardware": demo["hardware"],
                "environment": demo["environment"],
                "system": demo["system"],
                "warnings": demo["warnings"],
                "games": demo["games"],
                "excluded": demo["excluded"],
                "active_lock": self.lock_manager.current_lock(),
                "paired_devices_count": len(self.pairing_manager.list_devices()),
                "endpoint_info": {
                    "role": self.role,
                    "port": self.port,
                    "spki_sha256": self.tls_identity.spki_sha256_b64url,
                },
            }
            return _enrich_overview_for_mobile_contract(payload, role=self.role)

        probe = tx.probe()
        if not probe.get("ok"):
            raise ApiError(
                "HANDHELD_UNREACHABLE",
                str(probe.get("message") or "The handheld is asleep or not on Wi-Fi."),
                status=503,
                details={"probe": probe},
            )

        with self.config_lock:
            excluded_games = list(self.config.excluded_games or [])
            custom_targets = list(self.config.custom_mod_targets or [])
            mode_hint = "local_handheld" if self.role == "handheld" else self.config.resolved_mode()
        cfg_for_snap = self.config_snapshot()

        snap = collect_overview_snapshot(
            tx,
            preferred_data_root=data_root,
            user_excluded=excluded_games,
            mode_hint=mode_hint,
            config=cfg_for_snap,
        )
        if custom_targets:
            reclassified = classify_moddable_games(
                list(snap.get("games") or []) + list(snap.get("excluded") or []),
                user_excluded=excluded_games,
                custom_targets=custom_targets,
            )
            snap["games"] = reclassified["active"]
            snap["excluded"] = reclassified["excluded"]
            snap["capabilities"] = inspect_capabilities(None, cfg_for_snap, snapshot=snap)

        payload = {
            "api_version": 1,
            "generated_at": _now_local_iso(),
            "device_id": self.pairing_manager.device_id,
            "device_name": self.pairing_manager.device_name,
            "role": self.role,
            "mode": snap["mode"],
            "handheld_profile": snap.get("handheld_profile"),
            "capabilities": snap.get("capabilities"),
            "hardware": snap["hardware"],
            "environment": snap["environment"],
            "system": snap["system"],
            "presets_current": snap.get("presets_current"),
            "warnings": snap["warnings"],
            "games": snap["games"],
            "excluded": snap["excluded"],
            "active_lock": self.lock_manager.current_lock(),
            "paired_devices_count": len(self.pairing_manager.list_devices()),
            "endpoint_info": {
                "role": self.role,
                "port": self.port,
                "spki_sha256": self.tls_identity.spki_sha256_b64url,
            },
        }
        payload = _enrich_overview_for_mobile_contract(payload, role=self.role)
        with self._cache_lock:
            self._cached_overviews[cache_key] = (time.monotonic(), dict(payload))
        return payload

    def build_heartbeat_payload(self) -> dict[str, Any]:
        battery_pct: int | None = None
        on_ac: bool | None = None
        with self._cache_lock:
            cached = self._cached_overviews.get("__default__")
            if cached is not None:
                sys_d = cached[1].get("system") or {}
                if sys_d.get("battery_percent") is not None:
                    battery_pct = int(sys_d["battery_percent"]) if sys_d.get("battery_known", True) else None
                if sys_d.get("on_ac_power") is not None:
                    on_ac = bool(sys_d["on_ac_power"])
                elif sys_d.get("on_ac") is not None:
                    on_ac = bool(sys_d["on_ac"])
        battery_known = battery_pct is not None
        if battery_pct is None:
            battery_pct = 82 if self.demo_mode else 0
        if on_ac is None:
            on_ac = False
        safe_batt = max(0, min(100, int(battery_pct)))
        return {
            "event": "system.heartbeat",
            "device_id": self.pairing_manager.device_id,
            "battery_percent": safe_batt,
            "battery_known": battery_known or self.demo_mode,
            "on_ac": bool(on_ac),
            "on_ac_power": bool(on_ac),
            "active_lock": self.lock_manager.current_lock(),
            "timestamp": _now_local_iso(),
        }


class MobileTLSHTTPServer(DeferredTlsServerMixin, ThreadingHTTPServer):
    """Multi-threaded HTTPS server supporting live SSLContext hot-rotation and clean TLS errors."""

    request_queue_size = 64
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        bind_exclusive_http_server(self)

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        ssl_context: ssl.SSLContext,
        mobile_state: MobileServerState,
    ) -> None:
        self.init_tls(ssl_context)
        self.mobile_state = mobile_state
        super().__init__(server_address, handler_cls)

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, BrokenPipeError, ConnectionResetError, TimeoutError, OSError)):
            return
        super().handle_error(request, client_address)


def create_mobile_server(
    *,
    role: str = "handheld",
    bind_host: str = "0.0.0.0",
    port: int | None = None,
    demo: bool = False,
    cfg: CompanionConfig | None = None,
    device_name: str = "",
    tls_dir: Path | None = None,
    devices_path: Path | None = None,
    lock_manager: OperationLockManager | None = None,
    job_manager: JobManager | None = None,
    pairing_manager: PairingManager | None = None,
    authenticator: RequestAuthenticator | None = None,
    transfer_manager: ChunkedTransferManager | None = None,
    transport_override: HandheldTransport | None = None,
    handheld_transports: dict[str, HandheldTransport] | None = None,
    local_demo_root: Path | None = None,
    bridge_staging_dir: Path | None = None,
    default_chunk_size: int = DEFAULT_CHUNK_SIZE,
    power_delay_seconds: float = DEFAULT_POWER_DELAY_SECONDS,
    heartbeat_interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    power_action_hook: Callable[[str, HandheldTransport | None], None] | None = None,
    config_lock: threading.RLock | None = None,
) -> tuple[MobileTLSHTTPServer, MobileServerState]:
    """Construct a bound MobileTLSHTTPServer and MobileServerState ready for serve_forever()."""
    clean_role = (role or "handheld").strip().lower()
    if clean_role not in VALID_PAIRING_ROLES:
        raise ValueError(f"Unsupported server role: {role!r}")

    eff_port = (
        int(port)
        if port is not None
        else (DEFAULT_AGENT_PORT if clean_role == "handheld" else DEFAULT_BRIDGE_PORT)
    )
    active_cfg = cfg if cfg is not None else load_config()
    eff_name = (
        device_name.strip()
        or active_cfg.host.strip()
        or (socket.gethostname() if not demo else "Ally Companion Preview")
    )

    adv_hosts = detect_advertised_hosts(bind_host)
    tls_id = ensure_tls_identity(
        tls_dir=tls_dir,
        common_name=f"Ally Companion ({clean_role})",
        extra_hosts=adv_hosts,
    )
    ssl_ctx = create_tls_server_context(tls_id.cert_path, tls_id.key_path)

    eff_lock = lock_manager if lock_manager is not None else OperationLockManager()
    eff_jobs = job_manager if job_manager is not None else JobManager(lock_manager=eff_lock)
    eff_pair = (
        pairing_manager
        if pairing_manager is not None
        else PairingManager(
            devices_path=devices_path,
            device_name=eff_name,
            role=clean_role,
        )
    )
    eff_auth = authenticator if authenticator is not None else RequestAuthenticator(eff_pair)

    state_holder: list[MobileServerState] = []

    def _tx_factory() -> HandheldTransport | None:
        if not state_holder:
            return transport_override
        tx, _ = state_holder[0].resolve_transport(None)
        return tx

    def _pref_root() -> str:
        if not state_holder:
            return active_cfg.data_root
        with state_holder[0].config_lock:
            return state_holder[0].config.data_root

    eff_transfers = (
        transfer_manager
        if transfer_manager is not None
        else ChunkedTransferManager(
            transport_factory=_tx_factory,
            preferred_data_root_fn=_pref_root,
            local_demo_root=local_demo_root,
            bridge_staging_root=bridge_staging_dir,
            default_chunk_size=default_chunk_size,
        )
    )

    state = MobileServerState(
        role=clean_role,
        bind_host=bind_host,
        port=eff_port,
        config=active_cfg,
        config_lock=config_lock if config_lock is not None else threading.RLock(),
        tls_identity=tls_id,
        pairing_manager=eff_pair,
        authenticator=eff_auth,
        lock_manager=eff_lock,
        job_manager=eff_jobs,
        transfer_manager=eff_transfers,
        demo_mode=bool(demo),
        power_delay_seconds=power_delay_seconds,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        transport_override=transport_override,
        handheld_transports=dict(handheld_transports or {}),
        bridge_staging_dir=bridge_staging_dir,
        power_action_hook=power_action_hook,
    )
    state_holder.append(state)

    server = MobileTLSHTTPServer(
        (bind_host, eff_port),
        MobileApiRequestHandler,
        ssl_context=ssl_ctx,
        mobile_state=state,
    )
    # Update port when ephemeral port=0 is used in unit tests
    state.port = int(server.server_address[1])
    with contextlib.suppress(Exception):
        eff_transfers.purge_expired_staging()
    return server, state
