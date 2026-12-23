"""Out-of-band QR pairing lifecycle, fallback codes, pure-Python QR SVG, and device store."""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import html
import json
import re
import secrets
import threading
import time
import urllib.parse
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import config_dir
from ..safety import local_iso_now as _now_local_iso
from ..safety import write_json_atomic
from .errors import StructuredError

DEFAULT_PAIRING_TTL_SECONDS = 120.0
DEFAULT_PAIRING_MAX_ATTEMPTS = 3
DEFAULT_PAIRING_LOCKOUT_SECONDS = 300.0  # 5-minute cooldown after 3 failed tries
# Wrong guesses are counted per network address so one noisy host cannot lock the owner's phone out. This cap
# bounds all addresses together; the setup code has 40 bits, so it stays far below any useful guess rate.
DEFAULT_PAIRING_MAX_TOTAL_ATTEMPTS = 300
MAX_TRACKED_PAIRING_SOURCES = 1024
FALLBACK_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
VALID_PAIRING_ROLES = ("handheld", "bridge")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def decode_ed25519_pubkey_bytes(pubkey_b64: str) -> bytes:
    """Decode and validate a 32-byte Ed25519 public key from base64 or base64url."""
    cleaned = (pubkey_b64 or "").strip()
    if not cleaned:
        raise PairingError("PAIRING_INVALID", "Missing Ed25519 public key.", status=400)
    padded = cleaned + ("=" * ((4 - (len(cleaned) % 4)) % 4))
    raw: bytes | None = None
    for decoder in (
        lambda s: base64.urlsafe_b64decode(s.encode("ascii")),
        lambda s: base64.b64decode(s.encode("ascii"), validate=True),
    ):
        try:
            cand = decoder(padded)
            if len(cand) == 32:
                raw = cand
                break
        except (ValueError, binascii.Error, UnicodeEncodeError):
            continue
    if raw is None or len(raw) != 32:
        raise PairingError(
            "PAIRING_INVALID",
            "Ed25519 public key must decode to exactly 32 raw bytes.",
            status=400,
        )
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        Ed25519PublicKey.from_public_bytes(raw)
    except ValueError as exc:
        raise PairingError("PAIRING_INVALID", "Invalid Ed25519 public key bytes.", status=400) from exc
    return raw


class PairingError(StructuredError):
    """Structured error raised when pairing fails validation, expiry, or lockout."""

    default_status = 401


def derive_manual_fallback_code(pairing_token: str) -> str:
    """Derive a formatted 8-character manual setup code (ABCD-EFGH) from a pairing token."""
    clean = (pairing_token or "").strip()
    digest = hashlib.sha256(f"allypair-v1-fallback:{clean}".encode()).digest()
    chars = [FALLBACK_CODE_ALPHABET[digest[i] & 0x1F] for i in range(8)]
    return f"{''.join(chars[:4])}-{''.join(chars[4:])}"


def normalize_manual_code(raw: str) -> str:
    """Normalize an 8-character manual setup code to uppercase ABCD-EFGH form if applicable."""
    stripped = re.sub(r"[\s-]+", "", (raw or "").strip()).upper()
    if len(stripped) == 8 and all(ch in FALLBACK_CODE_ALPHABET for ch in stripped):
        return f"{stripped[:4]}-{stripped[4:]}"
    return ""


def build_pairing_uri(
    *,
    device_id: str,
    role: str,
    device_name: str,
    spki_sha256_b64url: str,
    pairing_token: str,
    endpoints: list[str],
) -> str:
    """Build compact ``allypair://v1?...`` QR pairing URI."""
    clean_role = (role or "handheld").strip().lower()
    if clean_role not in VALID_PAIRING_ROLES:
        raise ValueError(f"Unsupported pairing role: {role!r}")
    clean_id = (device_id or "").strip()
    if not clean_id:
        raise ValueError("device_id cannot be empty")
    clean_name = (device_name or "Windows Handheld").strip()
    clean_spki = (spki_sha256_b64url or "").strip()
    clean_tok = (pairing_token or "").strip()
    clean_eps = [ep.strip() for ep in endpoints if ep and ep.strip()]
    if not clean_spki or not clean_tok or not clean_eps:
        raise ValueError("spki_sha256_b64url, pairing_token, and at least one endpoint are required")

    q_id = urllib.parse.quote(clean_id, safe="-_")
    q_role = urllib.parse.quote(clean_role, safe="")
    q_name = urllib.parse.quote(clean_name, safe="")
    q_spki = urllib.parse.quote(clean_spki, safe="-_")
    q_tok = urllib.parse.quote(clean_tok, safe="-_")
    q_ep = ",".join(urllib.parse.quote(ep, safe=":/[]-_.") for ep in clean_eps)
    return (
        f"allypair://v1?id={q_id}&role={q_role}&name={q_name}"
        f"&spki={q_spki}&tok={q_tok}&ep={q_ep}"
    )


def parse_pairing_uri(uri: str) -> dict[str, Any]:
    """Parse and validate an ``allypair://v1?...`` pairing URI."""
    cleaned = (uri or "").strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme != "allypair" or parsed.netloc != "v1":
        raise ValueError(f"Invalid allypair URI scheme or version: {uri!r}")
    params = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)

    def _one(key: str) -> str:
        vals = params.get(key)
        if not vals or not vals[0].strip():
            raise ValueError(f"Missing required allypair URI parameter: {key}")
        return vals[0].strip()

    role = _one("role").lower()
    if role not in VALID_PAIRING_ROLES:
        raise ValueError(f"Invalid role in allypair URI: {role!r}")
    raw_ep = _one("ep")
    endpoints = [urllib.parse.unquote(item.strip()) for item in raw_ep.split(",") if item.strip()]
    if not endpoints:
        raise ValueError("allypair URI contains no endpoints")
    return {
        "version": 1,
        "device_id": _one("id"),
        "role": role,
        "device_name": _one("name"),
        "spki_sha256": _one("spki"),
        "pairing_token": _one("tok"),
        "endpoints": endpoints,
    }


@dataclass(frozen=True)
class PairingSession:
    """Snapshot of an active out-of-band mobile pairing window."""

    device_id: str
    device_name: str
    role: str
    spki_sha256: str
    pairing_token: str
    manual_code: str
    endpoints: list[str]
    uri: str
    ttl_seconds: float
    created_at: str
    expires_at_monotonic: float


# ---------------------------------------------------------------------------
# Pure-Python ISO/IEC 18004 QR Code (Byte Mode, EC Level L, Versions 1..14)
# ---------------------------------------------------------------------------

# (total_codewords, ec_codewords_per_block, num_blocks_group1, data_cw_group1,
#  num_blocks_group2, data_cw_group2) for Versions 1..14 at EC Level L.
_QR_V1_TO_14_LEVEL_L: tuple[tuple[int, int, int, int, int, int], ...] = (
    (26, 7, 1, 19, 0, 0),      # V1:  max 17 bytes
    (44, 10, 1, 34, 0, 0),     # V2:  max 32 bytes
    (70, 15, 1, 55, 0, 0),     # V3:  max 53 bytes
    (100, 20, 1, 80, 0, 0),    # V4:  max 78 bytes
    (134, 26, 1, 108, 0, 0),   # V5:  max 106 bytes
    (172, 18, 2, 68, 0, 0),    # V6:  max 134 bytes
    (196, 20, 2, 78, 0, 0),    # V7:  max 154 bytes
    (242, 24, 2, 97, 0, 0),    # V8:  max 192 bytes
    (292, 30, 2, 116, 0, 0),   # V9:  max 230 bytes
    (346, 18, 2, 68, 2, 69),   # V10: max 271 bytes
    (404, 20, 4, 81, 0, 0),    # V11: max 321 bytes
    (466, 24, 2, 92, 2, 93),   # V12: max 367 bytes
    (532, 26, 4, 107, 0, 0),   # V13: max 425 bytes
    (581, 30, 3, 115, 1, 116), # V14: max 458 bytes
)

_QR_ALIGNMENT_CENTERS: tuple[tuple[int, ...], ...] = (
    (),
    (6, 18),
    (6, 22),
    (6, 26),
    (6, 30),
    (6, 34),
    (6, 22, 38),
    (6, 24, 42),
    (6, 26, 46),
    (6, 28, 50),
    (6, 30, 54),
    (6, 32, 58),
    (6, 34, 62),
    (6, 26, 46, 66),
)


def _gf_tables() -> tuple[list[int], list[int]]:
    exp = [0] * 512
    log = [0] * 256
    val = 1
    for idx in range(255):
        exp[idx] = val
        log[val] = idx
        val <<= 1
        if val & 0x100:
            val ^= 0x11D
    for idx in range(255, 512):
        exp[idx] = exp[idx - 255]
    return exp, log


_GF_EXP, _GF_LOG = _gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for idx in range(degree):
        root = _GF_EXP[idx]
        nxt = [0] * (len(poly) + 1)
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator_poly(ec_len)
    rem = [0] * ec_len
    for byte in data:
        factor = byte ^ rem[0]
        rem = [*rem[1:], 0]
        if factor != 0:
            for j in range(ec_len):
                rem[j] ^= _gf_mul(gen[j + 1], factor)
    return rem


def _bch_format_bits(ec_level_bits: int, mask_id: int) -> int:
    data = ((ec_level_bits & 0x3) << 3) | (mask_id & 0x7)
    rem = data << 10
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    return ((data << 10) | rem) ^ 0x5412


def _bch_version_bits(version: int) -> int:
    rem = version << 12
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= 0x1F25 << shift
    return (version << 12) | rem


def _encode_qr_matrix_stdlib(payload: str) -> list[list[bool]]:
    """Encode a UTF-8 string (up to 458 bytes) into a standard ISO/IEC 18004 QR boolean matrix using stdlib."""
    raw = payload.encode("utf-8")
    version = 0
    spec: tuple[int, int, int, int, int, int] | None = None
    for idx, cand in enumerate(_QR_V1_TO_14_LEVEL_L, start=1):
        _, _, b1, d1, b2, d2 = cand
        total_data_cw = b1 * d1 + b2 * d2
        len_bits = 8 if idx <= 9 else 16
        avail_bytes = (total_data_cw * 8 - 4 - len_bits) // 8
        if len(raw) <= avail_bytes:
            version = idx
            spec = cand
            break
    if spec is None:
        raise ValueError(f"QR payload length ({len(raw)} bytes) exceeds V14-L capacity (458 bytes).")

    _, ec_per_blk, b1, d1, b2, d2 = spec
    total_data_cw = b1 * d1 + b2 * d2
    len_bits = 8 if version <= 9 else 16

    bits: list[int] = [0, 1, 0, 0]  # Byte mode indicator (0100)
    for shift in range(len_bits - 1, -1, -1):
        bits.append((len(raw) >> shift) & 1)
    for byte in raw:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)

    max_data_bits = total_data_cw * 8
    terminator = min(4, max_data_bits - len(bits))
    bits.extend([0] * terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw: list[int] = []
    for i in range(0, len(bits), 8):
        val = 0
        for b in bits[i : i + 8]:
            val = (val << 1) | b
        data_cw.append(val)

    pad_cycle = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_cycle[pad_idx % 2])
        pad_idx += 1

    blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    pos = 0
    for _ in range(b1):
        blk = data_cw[pos : pos + d1]
        pos += d1
        blocks.append(blk)
        ec_blocks.append(_rs_remainder(blk, ec_per_blk))
    for _ in range(b2):
        blk = data_cw[pos : pos + d2]
        pos += d2
        blocks.append(blk)
        ec_blocks.append(_rs_remainder(blk, ec_per_blk))

    interleaved: list[int] = []
    max_blk_len = max(d1, d2)
    for col in range(max_blk_len):
        for blk in blocks:
            if col < len(blk):
                interleaved.append(blk[col])
    for col in range(ec_per_blk):
        for eblk in ec_blocks:
            interleaved.append(eblk[col])

    stream_bits: list[int] = []
    for cw in interleaved:
        for shift in range(7, -1, -1):
            stream_bits.append((cw >> shift) & 1)
    # Remainder bits required by QR spec
    if 2 <= version <= 6:
        stream_bits.extend([0] * 7)
    elif 14 <= version <= 20:
        stream_bits.extend([0] * 3)

    size = 17 + 4 * version
    modules: list[list[bool]] = [[False] * size for _ in range(size)]
    is_func: list[list[bool]] = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, dark: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = dark
            is_func[r][c] = True

    def _place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    on_outer = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    _set_func(top + dr, left + dc, on_outer or in_center)
                else:
                    _set_func(top + dr, left + dc, False)

    _place_finder(0, 0)
    _place_finder(0, size - 7)
    _place_finder(size - 7, 0)

    for idx in range(8, size - 8):
        _set_func(6, idx, idx % 2 == 0)
        _set_func(idx, 6, idx % 2 == 0)

    centers = _QR_ALIGNMENT_CENTERS[version - 1]
    for ar in centers:
        for ac in centers:
            if (ar == 6 and ac == 6) or (ar == 6 and ac == size - 7) or (ar == size - 7 and ac == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    cheb = max(abs(dr), abs(dc))
                    _set_func(ar + dr, ac + dc, cheb != 1)

    # Dark module & format reserve
    _set_func(4 * version + 9, 8, True)
    for i in range(9):
        if not is_func[8][i]:
            _set_func(8, i, False)
        if not is_func[i][8]:
            _set_func(i, 8, False)
    for i in range(8):
        _set_func(8, size - 1 - i, False)
        _set_func(size - 1 - i, 8, False)

    if version >= 7:
        vbits = _bch_version_bits(version)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            r_off = i // 3
            c_off = size - 11 + (i % 3)
            _set_func(r_off, c_off, bit)
            _set_func(c_off, r_off, bit)

    # Zigzag data placement
    bit_idx = 0
    col = size - 1
    upward = True
    while col >= 1:
        if col == 6:
            col -= 1
        row_iter = range(size - 1, -1, -1) if upward else range(size)
        for row in row_iter:
            for dc in (0, -1):
                cc = col + dc
                if not is_func[row][cc]:
                    dark = bool(stream_bits[bit_idx]) if bit_idx < len(stream_bits) else False
                    bit_idx += 1
                    # Apply Mask 0: (row + cc) % 2 == 0
                    if (row + cc) % 2 == 0:
                        dark = not dark
                    modules[row][cc] = dark
        upward = not upward
        col -= 2

    # Write format info bits for EC Level L (01) and Mask 0 (000)
    fbits = _bch_format_bits(0b01, 0)
    for i in range(6):
        _set_func(8, i, bool((fbits >> (14 - i)) & 1))
    _set_func(8, 7, bool((fbits >> 8) & 1))
    _set_func(8, 8, bool((fbits >> 7) & 1))
    _set_func(7, 8, bool((fbits >> 6) & 1))
    for i in range(6):
        _set_func(5 - i, 8, bool((fbits >> (5 - i)) & 1))

    for i in range(7):
        _set_func(size - 1 - i, 8, bool((fbits >> (14 - i)) & 1))
    for i in range(8):
        _set_func(8, size - 8 + i, bool((fbits >> (7 - i)) & 1))

    return modules


def encode_qr_matrix(payload: str) -> list[list[bool]]:
    """Encode a UTF-8 string into an ISO/IEC 18004 QR boolean matrix (prefers segno with stdlib fallback)."""
    try:
        import segno  # type: ignore[import-not-found]
    except ImportError:
        segno = None  # type: ignore[assignment]
    if segno is not None:
        qr = segno.make(payload.encode("utf-8"), error="l", micro=False)
        return [[bool(cell) for cell in row] for row in qr.matrix]
    return _encode_qr_matrix_stdlib(payload)


def _matrix_to_svg_path_d(
    matrix: list[list[bool]],
    *,
    x_offset: int = 0,
    y_offset: int = 0,
    pad: int = 4,
    scale: int = 6,
) -> str:
    n = len(matrix)
    runs: list[str] = []
    for r, row in enumerate(matrix):
        y = y_offset + (r + pad) * scale
        c = 0
        while c < n:
            if not row[c]:
                c += 1
                continue
            run = 1
            while c + run < n and row[c + run]:
                run += 1
            x = x_offset + (c + pad) * scale
            w = run * scale
            runs.append(f"M{x},{y}h{w}v{scale}h-{w}z")
            c += run
    return "".join(runs)


def render_qr_svg(payload: str, *, module_px: int = 6, border_modules: int = 4) -> str:
    """Render an ``allypair://`` URI or text payload as a standalone inline SVG QR code."""
    matrix = encode_qr_matrix(payload)
    n = len(matrix)
    pad = max(2, int(border_modules))
    scale = max(2, int(module_px))
    dim = (n + 2 * pad) * scale
    path_d = _matrix_to_svg_path_d(matrix, pad=pad, scale=scale)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" role="img" aria-label="Ally Companion Pairing QR Code">'
        f'<rect width="{dim}" height="{dim}" fill="#ffffff" rx="8"/>'
        f'<path d="{path_d}" fill="#0f172a"/>'
        "</svg>"
    )


def render_pairing_card_svg(session: PairingSession) -> str:
    """Render a self-contained SVG pairing card containing the QR code, fallback code, and pin prefix."""
    matrix = encode_qr_matrix(session.uri)
    n = len(matrix)
    pad = 3
    scale = 5
    qr_dim = (n + 2 * pad) * scale
    card_w = max(360, qr_dim + 64)
    card_h = qr_dim + 150
    qr_x = (card_w - qr_dim) // 2
    qr_y = 24
    path_d = _matrix_to_svg_path_d(matrix, x_offset=qr_x, y_offset=qr_y, pad=pad, scale=scale)

    safe_name = html.escape(session.device_name[:40])
    safe_role = html.escape(session.role.upper())
    safe_code = html.escape(session.manual_code)
    safe_spki = html.escape(session.spki_sha256[:16])
    ep_display = html.escape(session.endpoints[0] if session.endpoints else "")
    text_y = qr_y + qr_dim + 28
    cx = card_w // 2

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {card_w} {card_h}" '
        f'width="{card_w}" height="{card_h}" role="img" '
        f'aria-label="Pair {safe_name} ({safe_code})">'
        f'<rect width="{card_w}" height="{card_h}" rx="16" fill="#0f172a"/>'
        f'<rect x="{qr_x}" y="{qr_y}" width="{qr_dim}" height="{qr_dim}" rx="10" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#0f172a"/>'
        f'<text x="{cx}" y="{text_y}" text-anchor="middle" fill="#f8fafc" '
        f'font-family="system-ui,sans-serif" font-size="15" font-weight="600">'
        f"{safe_name} ({safe_role})</text>"
        f'<text x="{cx}" y="{text_y + 28}" text-anchor="middle" fill="#38bdf8" '
        f'font-family="ui-monospace,monospace" font-size="20" font-weight="700" letter-spacing="2">'
        f"{safe_code}</text>"
        f'<text x="{cx}" y="{text_y + 52}" text-anchor="middle" fill="#94a3b8" '
        f'font-family="ui-monospace,monospace" font-size="11">'
        f"{ep_display} | SPKI {safe_spki}...</text>"
        f'<text x="{cx}" y="{text_y + 72}" text-anchor="middle" fill="#64748b" '
        f'font-family="system-ui,sans-serif" font-size="11">'
        f"Expires in {int(session.ttl_seconds)}s (single-use)</text>"
        "</svg>"
    )


class PairingManager:
    """Manages single-use 256-bit pairing tokens, lockout policy, and 0o600 paired_devices.json."""

    def __init__(
        self,
        *,
        devices_path: Path | None = None,
        device_id: str = "",
        device_name: str = "Windows Handheld",
        role: str = "handheld",
        ttl_seconds: float = DEFAULT_PAIRING_TTL_SECONDS,
        max_attempts: int = DEFAULT_PAIRING_MAX_ATTEMPTS,
        lockout_seconds: float = DEFAULT_PAIRING_LOCKOUT_SECONDS,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        clean_role = (role or "handheld").strip().lower()
        if clean_role not in VALID_PAIRING_ROLES:
            raise ValueError(f"Invalid role: {role!r}")
        self._explicit_devices_path = devices_path
        self.role = clean_role
        self.device_name = (device_name or "Windows Handheld").strip()
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self.max_attempts = max(1, int(max_attempts))
        self.lockout_seconds = max(1.0, float(lockout_seconds))
        self._clock = clock_fn
        self._uses_custom_clock = clock_fn is not time.monotonic
        self._lock = threading.RLock()

        self._active_session: PairingSession | None = None
        self._failed_attempts: int = 0
        self._source_failures: OrderedDict[str, tuple[int, float]] = OrderedDict()
        self._locked_until: float = 0.0
        self._consumed_tokens: set[str] = set()
        self._consumed_token_hashes: list[str] = []
        self._revocation_callbacks: list[Callable[[str], None]] = []

        self._device_id = (device_id or "").strip()
        self._devices: dict[str, dict[str, Any]] = {}
        self._last_store_stat: tuple[int, int, int] | None = None
        self._load_store()
        if not self._device_id:
            self._device_id = str(uuid.uuid4())
            self._save_store()

    @property
    def devices_path(self) -> Path:
        if self._explicit_devices_path is not None:
            return self._explicit_devices_path
        return config_dir() / "paired_devices.json"

    @property
    def pending_session_path(self) -> Path:
        dp = self.devices_path
        return dp.with_name(f".{dp.stem}.pending_session.json")

    @staticmethod
    def _hash_pairing_secret(secret: str) -> str:
        return hashlib.sha256(f"allypair-v1-pending:{secret}".encode()).hexdigest()

    def _read_pending_state_unlocked(self) -> dict[str, Any]:
        p = self.pending_session_path
        if not p.is_file() or p.is_symlink():
            return {}
        try:
            parsed = json.loads(p.read_text(encoding="utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_pending_state_unlocked(self, payload: dict[str, Any]) -> None:
        write_json_atomic(self.pending_session_path, payload, mode=0o600)

    @property
    def device_id(self) -> str:
        return self._device_id

    def add_revocation_listener(self, callback: Callable[[str], None]) -> None:
        """Register a listener invoked immediately when a paired client_id is revoked."""
        with self._lock:
            self._revocation_callbacks.append(callback)

    def remove_revocation_listener(self, callback: Callable[[str], None]) -> None:
        """Unregister a previously registered revocation listener callback."""
        with self._lock, contextlib.suppress(ValueError):
            self._revocation_callbacks.remove(callback)

    def _load_store(self) -> None:
        path = self.devices_path
        if not path.is_file() or path.is_symlink():
            if self._last_store_stat is not None:
                self._devices.clear()
                self._last_store_stat = None
            return
        try:
            st = path.stat()
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        if not self._device_id and isinstance(raw.get("device_id"), str) and raw["device_id"].strip():
            self._device_id = raw["device_id"].strip()
        items = raw.get("devices")
        if isinstance(items, list):
            refreshed: dict[str, dict[str, Any]] = {}
            for entry in items:
                if isinstance(entry, dict) and entry.get("client_id"):
                    cid = str(entry["client_id"])
                    refreshed[cid] = dict(entry)
            self._devices = refreshed
        self._last_store_stat = (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))

    def _reload_store_if_changed_unlocked(self) -> None:
        path = self.devices_path
        try:
            if path.is_symlink():
                return
            st = path.stat()
        except FileNotFoundError:
            if self._last_store_stat is not None:
                self._devices.clear()
                self._last_store_stat = None
            return
        except OSError:
            return
        sig = (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))
        if sig != self._last_store_stat:
            self._load_store()

    def _save_store(self) -> None:
        path = self.devices_path
        payload = {
            "version": 1,
            "device_id": self._device_id,
            "role": self.role,
            "updated_at": _now_local_iso(),
            "devices": list(self._devices.values()),
        }
        write_json_atomic(path, payload, mode=0o600)
        with contextlib.suppress(OSError):
            st = path.stat()
            self._last_store_stat = (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))

    def is_locked(self) -> bool:
        with self._lock:
            return self._clock() < self._locked_until

    def has_active_session(self) -> bool:
        with self._lock:
            now = self._clock()
            if now < self._locked_until:
                return False
            if self._active_session is not None and now <= self._active_session.expires_at_monotonic:
                return True
            if not self._uses_custom_clock:
                wall_now = time.time()
                disk_pending = self._read_pending_state_unlocked()
                disk_locked_until = float(disk_pending.get("locked_until_epoch") or 0.0) if disk_pending else 0.0
                if wall_now < disk_locked_until:
                    return False
                disk_active = disk_pending.get("active") if isinstance(disk_pending.get("active"), dict) else None
                if disk_active is not None:
                    d_exp = float(disk_active.get("expires_at_epoch") or 0.0)
                    return wall_now <= d_exp
            return False

    def start_pairing(
        self,
        *,
        spki_sha256_b64url: str,
        endpoints: list[str],
        ttl_seconds: float | None = None,
        clear_lockout: bool = False,
    ) -> PairingSession:
        """Create a single-use 256-bit pairing token and QR URI valid for ttl_seconds."""
        with self._lock:
            now = self._clock()
            if clear_lockout:
                self._locked_until = 0.0
            if now < self._locked_until:
                rem = round(self._locked_until - now, 1)
                raise PairingError(
                    "PAIRING_LOCKED",
                    f"Too many wrong codes. Wait {rem} seconds, then try again.",
                    status=429,
                    details={"retry_after_seconds": rem},
                )

            eff_ttl = max(1.0, float(ttl_seconds)) if ttl_seconds is not None else self.ttl_seconds
            raw_token = secrets.token_bytes(32)  # 256-bit CSPRNG token
            token_b64 = _b64url_encode(raw_token)
            manual_code = derive_manual_fallback_code(token_b64)
            clean_eps = [ep.strip() for ep in endpoints if ep and ep.strip()] or ["https://127.0.0.1:8766"]
            uri = build_pairing_uri(
                device_id=self._device_id,
                role=self.role,
                device_name=self.device_name,
                spki_sha256_b64url=spki_sha256_b64url,
                pairing_token=token_b64,
                endpoints=clean_eps,
            )
            session = PairingSession(
                device_id=self._device_id,
                device_name=self.device_name,
                role=self.role,
                spki_sha256=spki_sha256_b64url,
                pairing_token=token_b64,
                manual_code=manual_code,
                endpoints=clean_eps,
                uri=uri,
                ttl_seconds=eff_ttl,
                created_at=_now_local_iso(),
                expires_at_monotonic=now + eff_ttl,
            )
            self._active_session = session
            self._failed_attempts = 0
            if not self._uses_custom_clock:
                prior_pending = self._read_pending_state_unlocked()
                consumed_list = [
                    str(h) for h in (prior_pending.get("consumed_hashes") or self._consumed_token_hashes) if str(h)
                ][-64:]
                self._consumed_token_hashes = consumed_list
                with contextlib.suppress(OSError):
                    self._write_pending_state_unlocked(
                        {
                            "version": 1,
                            "active": {
                                "device_id": self._device_id,
                                "device_name": self.device_name,
                                "role": self.role,
                                "spki_sha256": spki_sha256_b64url,
                                "token_sha256": self._hash_pairing_secret(token_b64),
                                "manual_code_sha256": self._hash_pairing_secret(manual_code),
                                "endpoints": list(clean_eps),
                                "ttl_seconds": eff_ttl,
                                "created_at": session.created_at,
                                "expires_at_epoch": time.time() + eff_ttl,
                            },
                            "failed_attempts": 0,
                            "locked_until_epoch": 0.0,
                            "consumed_hashes": consumed_list,
                        }
                    )
            return session

    def complete_pairing(
        self,
        *,
        pairing_token: str,
        client_name: str,
        platform: str,
        ed25519_pubkey_b64: str,
        confirm_pubkey_b64: str = "",
        client_source: str = "",
    ) -> dict[str, Any]:
        """Validate single-use pairing token (or 8-char manual code) and register Ed25519 device.

        ``client_source`` (the caller's IP address) scopes the three-strike lockout to that address.
        ``confirm_pubkey_b64`` is the phone's second, biometric-gated key used to approve risky actions.
        """
        with self._lock:
            self._reload_store_if_changed_unlocked()
            now = self._clock()
            wall_now = time.time()
            disk_pending = {} if self._uses_custom_clock else self._read_pending_state_unlocked()
            disk_locked_until = float(disk_pending.get("locked_until_epoch") or 0.0) if disk_pending else 0.0

            if now < self._locked_until or (not self._uses_custom_clock and wall_now < disk_locked_until):
                rem = round(
                    max(
                        self._locked_until - now,
                        0.0 if self._uses_custom_clock else (disk_locked_until - wall_now),
                    ),
                    1,
                )
                raise PairingError(
                    "PAIRING_LOCKED",
                    f"Too many wrong codes. Wait {rem} seconds, then try again.",
                    status=429,
                    details={"retry_after_seconds": rem},
                )

            source = (client_source or "").strip()
            src_failures, src_locked_until = self._source_failures.get(source, (0, 0.0))
            if source and now < src_locked_until:
                raise self._source_locked_error(src_locked_until - now)

            supplied = (pairing_token or "").strip()
            if not supplied:
                raise PairingError("PAIRING_INVALID", "Pairing token is required.", status=401)

            norm_code = normalize_manual_code(supplied)
            supplied_hash = self._hash_pairing_secret(supplied)
            norm_code_hash = self._hash_pairing_secret(norm_code) if norm_code else ""
            disk_consumed = {str(h) for h in (disk_pending.get("consumed_hashes") or []) if str(h)}

            if (
                supplied in self._consumed_tokens
                or (norm_code and norm_code in self._consumed_tokens)
                or supplied_hash in disk_consumed
                or (norm_code_hash and norm_code_hash in disk_consumed)
            ):
                raise PairingError(
                    "PAIRING_EXPIRED",
                    "This code has already been used. Make a new one.",
                    status=401,
                )

            session = self._active_session
            disk_active = disk_pending.get("active") if isinstance(disk_pending.get("active"), dict) else None

            # Use local in-memory session when valid, or fall back to cross-process pending session from disk
            use_disk_session = False
            if session is not None and now <= session.expires_at_monotonic:
                token_matched = secrets.compare_digest(supplied, session.pairing_token)
                code_matched = bool(norm_code) and secrets.compare_digest(norm_code, session.manual_code)
                if not (token_matched or code_matched) and disk_active is not None and not self._uses_custom_clock:
                    # Another process (such as Web Console pair-start) may have minted a newer QR session
                    d_exp = float(disk_active.get("expires_at_epoch") or 0.0)
                    if wall_now <= d_exp:
                        d_tok_ok = secrets.compare_digest(supplied_hash, str(disk_active.get("token_sha256") or ""))
                        d_code_ok = bool(norm_code_hash) and secrets.compare_digest(
                            norm_code_hash, str(disk_active.get("manual_code_sha256") or "")
                        )
                        if d_tok_ok or d_code_ok:
                            use_disk_session = True
                            token_matched = d_tok_ok
                            code_matched = d_code_ok
            elif disk_active is not None and not self._uses_custom_clock:
                d_exp = float(disk_active.get("expires_at_epoch") or 0.0)
                if wall_now > d_exp:
                    self._active_session = None
                    disk_pending["active"] = None
                    with contextlib.suppress(OSError):
                        self._write_pending_state_unlocked(disk_pending)
                    raise PairingError(
                        "PAIRING_EXPIRED",
                        "The 120-second pairing QR code has expired. Generate a fresh QR code.",
                        status=401,
                    )
                use_disk_session = True
                token_matched = secrets.compare_digest(supplied_hash, str(disk_active.get("token_sha256") or ""))
                code_matched = bool(norm_code_hash) and secrets.compare_digest(
                    norm_code_hash, str(disk_active.get("manual_code_sha256") or "")
                )
            else:
                if session is not None and now > session.expires_at_monotonic:
                    self._active_session = None
                    raise PairingError(
                        "PAIRING_EXPIRED",
                        "The 120-second pairing QR code has expired. Generate a fresh QR code.",
                        status=401,
                    )
                raise PairingError(
                    "PAIRING_EXPIRED",
                    "Pairing is not open. Choose Pair Mobile Phone on the handheld or computer first.",
                    status=401,
                )

            if not (token_matched or code_matched):
                eff_failures = max(
                    self._failed_attempts,
                    int(disk_pending.get("failed_attempts") or 0) if not self._uses_custom_clock else 0,
                ) + 1
                self._failed_attempts = eff_failures
                attempt_limit = DEFAULT_PAIRING_MAX_TOTAL_ATTEMPTS if source else self.max_attempts
                if source:
                    src_failures += 1
                    src_locked = src_failures >= self.max_attempts
                    self._source_failures[source] = (
                        0 if src_locked else src_failures,
                        now + self.lockout_seconds if src_locked else 0.0,
                    )
                    self._source_failures.move_to_end(source)
                    while len(self._source_failures) > MAX_TRACKED_PAIRING_SOURCES:
                        self._source_failures.popitem(last=False)
                    remaining_tries = max(0, self.max_attempts - src_failures)
                else:
                    src_locked = False
                    remaining_tries = max(0, self.max_attempts - eff_failures)
                if eff_failures >= attempt_limit:
                    self._active_session = None
                    self._locked_until = now + self.lockout_seconds
                    if not self._uses_custom_clock:
                        disk_pending["active"] = None
                        disk_pending["failed_attempts"] = eff_failures
                        disk_pending["locked_until_epoch"] = wall_now + self.lockout_seconds
                        with contextlib.suppress(OSError):
                            self._write_pending_state_unlocked(disk_pending)
                    raise PairingError(
                        "PAIRING_LOCKED",
                        "Too many wrong codes. Wait 5 minutes, then make a new one.",
                        status=429,
                        details={
                            "attempts_remaining": 0,
                            "retry_after_seconds": self.lockout_seconds,
                        },
                    )
                if not self._uses_custom_clock and disk_pending:
                    disk_pending["failed_attempts"] = eff_failures
                    with contextlib.suppress(OSError):
                        self._write_pending_state_unlocked(disk_pending)
                if src_locked:
                    raise self._source_locked_error(self.lockout_seconds)
                raise PairingError(
                    "PAIRING_INVALID",
                    "That code is not right. Check it, or make a new one.",
                    status=401,
                    details={"attempts_remaining": remaining_tries},
                )

            raw_pubkey = decode_ed25519_pubkey_bytes(ed25519_pubkey_b64)
            norm_pubkey_b64 = _b64url_encode(raw_pubkey)
            norm_confirm_b64 = ""
            if (confirm_pubkey_b64 or "").strip():
                raw_confirm = decode_ed25519_pubkey_bytes(confirm_pubkey_b64)
                if raw_confirm == raw_pubkey:
                    raise PairingError(
                        "PAIRING_INVALID",
                        "The confirmation key must be different from the device key.",
                        status=400,
                    )
                norm_confirm_b64 = _b64url_encode(raw_confirm)

            clean_client_name = re.sub(r"[\x00-\x1f\x7f]+", "", (client_name or "").strip())[:64]
            if not clean_client_name:
                clean_client_name = "Mobile Phone"
            clean_platform = re.sub(r"[^a-zA-Z0-9._-]+", "", (platform or "mobile").strip().lower())[:24]
            if not clean_platform:
                clean_platform = "mobile"

            # Single-use invalidation immediately upon successful verification
            if use_disk_session and disk_active is not None:
                tok_h = str(disk_active.get("token_sha256") or supplied_hash)
                code_h = str(disk_active.get("manual_code_sha256") or norm_code_hash)
                sess_spki = str(disk_active.get("spki_sha256") or "")
                sess_endpoints = [str(x) for x in (disk_active.get("endpoints") or []) if str(x)]
                sess_dev_name = str(disk_active.get("device_name") or self.device_name)
                sess_role = str(disk_active.get("role") or self.role)
            else:
                assert session is not None
                self._consumed_tokens.add(session.pairing_token)
                self._consumed_tokens.add(session.manual_code)
                tok_h = self._hash_pairing_secret(session.pairing_token)
                code_h = self._hash_pairing_secret(session.manual_code)
                sess_spki = session.spki_sha256
                sess_endpoints = list(session.endpoints)
                sess_dev_name = self.device_name
                sess_role = self.role

            self._consumed_tokens.add(supplied)
            if norm_code:
                self._consumed_tokens.add(norm_code)
            self._active_session = None
            self._failed_attempts = 0
            self._source_failures.pop(source, None)

            if not self._uses_custom_clock:
                new_consumed = list(dict.fromkeys([*disk_consumed, *self._consumed_token_hashes, tok_h, code_h]))
                new_consumed = [h for h in new_consumed if h][-64:]
                self._consumed_token_hashes = new_consumed
                with contextlib.suppress(OSError):
                    self._write_pending_state_unlocked(
                        {
                            "version": 1,
                            "active": None,
                            "failed_attempts": 0,
                            "locked_until_epoch": 0.0,
                            "consumed_hashes": new_consumed,
                        }
                    )

            client_id = str(uuid.uuid4())
            now_iso = _now_local_iso()
            record = {
                "client_id": client_id,
                "client_name": clean_client_name,
                "platform": clean_platform,
                "pubkey_b64": norm_pubkey_b64,
                "confirm_pubkey_b64": norm_confirm_b64,
                "paired_at": now_iso,
                "last_seen_at": now_iso,
                "revoked": False,
                "revoked_at": None,
            }
            self._devices[client_id] = record
            self._save_store()

            return {
                "client_id": client_id,
                "device_id": self._device_id,
                "device_name": sess_dev_name,
                "role": sess_role,
                "spki_sha256": sess_spki,
                "endpoints": sess_endpoints,
            }

    def _source_locked_error(self, remaining_seconds: float) -> PairingError:
        rem = round(max(0.0, remaining_seconds), 1)
        return PairingError(
            "PAIRING_LOCKED",
            f"Too many wrong codes. Wait {rem} seconds, then try again.",
            status=429,
            details={"attempts_remaining": 0, "retry_after_seconds": rem},
        )

    def get_device(self, client_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._reload_store_if_changed_unlocked()
            entry = self._devices.get((client_id or "").strip())
            return dict(entry) if entry is not None else None

    def list_devices(self, *, include_revoked: bool = False) -> list[dict[str, Any]]:
        """Return paired devices (excluding public key material unless requested via get_device)."""
        with self._lock:
            self._load_store()
            out: list[dict[str, Any]] = []
            for entry in self._devices.values():
                if not include_revoked and entry.get("revoked"):
                    continue
                out.append(
                    {
                        "client_id": entry["client_id"],
                        "client_name": entry.get("client_name", "Mobile Phone"),
                        "platform": entry.get("platform", "mobile"),
                        "paired_at": entry.get("paired_at", ""),
                        "last_seen_at": entry.get("last_seen_at", ""),
                        "revoked": bool(entry.get("revoked", False)),
                        "revoked_at": entry.get("revoked_at"),
                        "confirmation_ready": bool(entry.get("confirm_pubkey_b64")),
                    }
                )
            return out

    def touch_device(self, client_id: str, *, persist: bool = False) -> None:
        """Update in-memory last_seen_at timestamp for an authenticated client."""
        with self._lock:
            self._reload_store_if_changed_unlocked()
            entry = self._devices.get((client_id or "").strip())
            if entry is not None and not entry.get("revoked"):
                entry["last_seen_at"] = _now_local_iso()
                if persist:
                    self._save_store()

    def revoke_device(self, client_id: str) -> bool:
        """Instantly mark a paired client_id revoked, persist to disk, and notify active streams."""
        target = (client_id or "").strip()
        if not target:
            return False
        callbacks: list[Callable[[str], None]] = []
        with self._lock:
            self._load_store()
            entry = self._devices.get(target)
            if entry is None:
                return False
            already_revoked = bool(entry.get("revoked", False))
            entry["revoked"] = True
            entry["revoked_at"] = entry.get("revoked_at") or _now_local_iso()
            self._save_store()
            callbacks = list(self._revocation_callbacks)

        for cb in callbacks:
            with contextlib.suppress(Exception):
                cb(target)
        return not already_revoked

    def revoke_all(self) -> int:
        """Instantly revoke all active paired devices and persist paired_devices.json."""
        revoked_ids: list[str] = []
        callbacks: list[Callable[[str], None]] = []
        with self._lock:
            self._load_store()
            now_iso = _now_local_iso()
            for cid, entry in self._devices.items():
                if not entry.get("revoked"):
                    entry["revoked"] = True
                    entry["revoked_at"] = now_iso
                    revoked_ids.append(cid)
            if revoked_ids:
                self._save_store()
            callbacks = list(self._revocation_callbacks)

        for cid in revoked_ids:
            for cb in callbacks:
                with contextlib.suppress(Exception):
                    cb(cid)
        return len(revoked_ids)
