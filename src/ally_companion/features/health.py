"""Read-only handheld health, thermal, security, and settings audit."""

from __future__ import annotations

from ..transport.base import HandheldTransport
from .snapshot import collect_overview_snapshot


def run_health_audit(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    mode_hint: str = "",
    timeout: int = 30,
) -> dict:
    """Collect a strictly read-only single-round-trip snapshot of device health and settings."""
    snap = collect_overview_snapshot(
        transport,
        preferred_data_root=preferred_data_root,
        mode_hint=mode_hint,
        timeout=timeout,
    )
    return {
        "hardware": snap["hardware"],
        "environment": snap["environment"],
        "system": snap["system"],
        "warnings": snap["warnings"],
    }
