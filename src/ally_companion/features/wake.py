"""RFC1918/broadcast-validated Wake-on-LAN Magic Packet sender."""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Any

from ..safety import SafetyViolationError

_COLON_OR_DASH_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?:([:-])[0-9A-Fa-f]{2})(?:\1[0-9A-Fa-f]{2}){4}$")
_DOT_MAC_RE = re.compile(r"^[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}$")

_ALLOWED_WOL_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("127.0.0.0/8"),
)
_LIMITED_BROADCAST = ipaddress.IPv4Address("255.255.255.255")


def normalize_mac_address(mac_address: str) -> tuple[str, bytes]:
    """Validate a 6-octet Ethernet MAC address and return canonical AA:BB:CC:DD:EE:FF + raw 6 bytes."""
    cleaned = (mac_address or "").strip()
    if not (_COLON_OR_DASH_MAC_RE.fullmatch(cleaned) or _DOT_MAC_RE.fullmatch(cleaned)):
        raise SafetyViolationError(
            f"Invalid MAC address '{mac_address}'. Use standard format AA:BB:CC:DD:EE:FF."
        )
    hex_digits = re.sub(r"[^0-9A-Fa-f]", "", cleaned).upper()
    raw_bytes = bytes.fromhex(hex_digits)
    if raw_bytes == b"\x00" * 6 or raw_bytes == b"\xff" * 6:
        raise SafetyViolationError(f"All-zero and broadcast MAC addresses cannot be woken: {mac_address}")
    canonical = ":".join(hex_digits[i : i + 2] for i in range(0, 12, 2))
    return canonical, raw_bytes


def validate_wol_target_ip(broadcast_ip: str) -> str:
    """Restrict Wake-on-LAN UDP targets to 255.255.255.255, RFC1918 private LANs, or local loopback."""
    cleaned = (broadcast_ip or "").strip()
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise SafetyViolationError(
            f"Invalid Wake-on-LAN destination IPv4 address: {broadcast_ip!r}"
        ) from exc

    if not isinstance(addr, ipaddress.IPv4Address):
        raise SafetyViolationError("Wake-on-LAN destination must be an IPv4 broadcast or private LAN address.")

    if addr == _LIMITED_BROADCAST or any(addr in net for net in _ALLOWED_WOL_NETWORKS):
        return str(addr)

    raise SafetyViolationError(
        f"Blocked non-private Wake-on-LAN destination '{addr}'. "
        "Only 255.255.255.255 or private LAN broadcast addresses (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16) are allowed."
    )


def build_magic_packet(mac_address: str) -> bytes:
    """Construct a 102-byte Wake-on-LAN Magic Packet (6x 0xFF sync stream + 16x 6-byte target MAC)."""
    _canonical, mac_bytes = normalize_mac_address(mac_address)
    return (b"\xff" * 6) + (mac_bytes * 16)


def send_wake_on_lan(
    mac_address: str,
    broadcast_ip: str = "255.255.255.255",
    port: int = 9,
) -> dict[str, Any]:
    """Validate MAC and private/broadcast IPv4 target and transmit a 102-byte Wake-on-LAN magic packet.

    Args:
        mac_address: Target NIC MAC address (``AA:BB:CC:DD:EE:FF`` or ``AA-BB-CC-DD-EE-FF``).
        broadcast_ip: Local subnet broadcast IPv4 address or ``255.255.255.255``.
        port: Destination UDP port (standard Wake-on-LAN default is ``9``).
    """
    canonical_mac, _ = normalize_mac_address(mac_address)
    safe_ip = validate_wol_target_ip(broadcast_ip)
    if isinstance(port, bool):
        raise SafetyViolationError(f"Invalid Wake-on-LAN UDP port: {port!r}")
    try:
        clean_port = int(port)
    except (TypeError, ValueError) as exc:
        raise SafetyViolationError(f"Invalid Wake-on-LAN UDP port: {port!r}") from exc
    if not (1 <= clean_port <= 65535):
        raise SafetyViolationError(f"Wake-on-LAN UDP port must be between 1 and 65535 (got {clean_port}).")

    packet = build_magic_packet(canonical_mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sent = sock.sendto(packet, (safe_ip, clean_port))

    return {
        "ok": True,
        "mac_address": canonical_mac,
        "broadcast_ip": safe_ip,
        "port": clean_port,
        "bytes_sent": sent,
    }
