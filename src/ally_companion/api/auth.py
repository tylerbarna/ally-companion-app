"""Per-request Ed25519 authentication, timestamp skew check, replay LRU, and IP rate limiting."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .errors import StructuredError
from .pairing import PairingError, PairingManager, decode_ed25519_pubkey_bytes

DEFAULT_MAX_SKEW_MS = 30_000
DEFAULT_NONCE_TTL_SECONDS = 60.0
DEFAULT_NONCE_CACHE_MAX_ENTRIES = 4096
DEFAULT_IP_FAILURE_CAPACITY = 10.0
DEFAULT_IP_FAILURE_WINDOW_SECONDS = 60.0
DEFAULT_IP_COOLDOWN_SECONDS = 300.0
DEFAULT_AUTH_RATE_PER_MINUTE = 120.0
DEFAULT_AUTH_BURST_CAPACITY = 30.0

CONFIRMED_CANONICAL_LINE = "X-Ally-User-Confirmed:true"

_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


def _default_wall_ms() -> int:
    return int(time.time() * 1000)


class AuthError(StructuredError):
    """Structured error raised on authentication, replay, rate-limit, or confirmation failures."""

    default_status = 401


@dataclass(frozen=True)
class AuthenticatedClient:
    """Verified mobile client identity for a single HTTP request."""

    client_id: str
    client_name: str
    platform: str
    user_confirmed: bool
    has_confirm_key: bool = False
    confirmation_verified: bool = False


def sha256_hex(body: bytes) -> str:
    """Return lowercase 64-character SHA-256 hex digest of raw request body bytes."""
    return hashlib.sha256(body).hexdigest()


def build_canonical_string(
    method: str,
    raw_path_and_query: str,
    timestamp_ms: int | str,
    nonce: str,
    body_sha256_hex: str,
    *,
    user_confirmed: bool = False,
) -> bytes:
    """Build the exact UTF-8 bytes signed for a request.

    A request sent with ``X-Ally-User-Confirmed: true`` signs one extra trailing line, so the header can be
    neither added to nor stripped from a request in transit.
    """
    verb = (method or "GET").strip().upper()
    target = (raw_path_and_query or "/").strip()
    ts_str = str(timestamp_ms).strip()
    clean_nonce = (nonce or "").strip()
    clean_hash = (body_sha256_hex or "").strip().lower()
    joined = f"{verb}\n{target}\n{ts_str}\n{clean_nonce}\n{clean_hash}"
    if user_confirmed:
        joined += f"\n{CONFIRMED_CANONICAL_LINE}"
    return joined.encode("utf-8")


def sign_canonical_ed25519(
    private_key: Ed25519PrivateKey,
    *,
    method: str,
    raw_path_and_query: str,
    timestamp_ms: int | str,
    nonce: str,
    body: bytes = b"",
    user_confirmed: bool = False,
) -> str:
    """Sign a request using an Ed25519PrivateKey and return unpadded base64url signature.

    The same call produces ``X-Ally-Signature`` (device key) and, with ``user_confirmed=True`` and the
    biometric-gated confirm key, ``X-Ally-Confirm-Signature``.
    """
    canonical = build_canonical_string(
        method=method,
        raw_path_and_query=raw_path_and_query,
        timestamp_ms=timestamp_ms,
        nonce=nonce,
        body_sha256_hex=sha256_hex(body),
        user_confirmed=user_confirmed,
    )
    sig = private_key.sign(canonical)
    return base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")


def _decode_signature_bytes(sig_b64: str) -> bytes:
    cleaned = (sig_b64 or "").strip()
    if not cleaned:
        raise AuthError("AUTH_INVALID_SIGNATURE", "Empty Ed25519 signature header.", status=401)
    padded = cleaned + ("=" * ((4 - (len(cleaned) % 4)) % 4))
    for decoder in (
        lambda s: base64.urlsafe_b64decode(s.encode("ascii")),
        lambda s: base64.b64decode(s.encode("ascii"), validate=True),
    ):
        try:
            raw = decoder(padded)
            if len(raw) == 64:
                return raw
        except (ValueError, binascii.Error, UnicodeEncodeError):
            continue
    raise AuthError("AUTH_INVALID_SIGNATURE", "Malformed Ed25519 signature encoding.", status=401)


def _confirm_signature_is_valid(confirm_key_b64: str, sig_b64: str, canonical: bytes) -> bool:
    """Verify the confirm key's signature over the same (confirmed) canonical bytes; False on any problem."""
    if not (confirm_key_b64 and sig_b64):
        return False
    try:
        raw_pub = decode_ed25519_pubkey_bytes(confirm_key_b64)
        Ed25519PublicKey.from_public_bytes(raw_pub).verify(_decode_signature_bytes(sig_b64), canonical)
    except (InvalidSignature, AuthError, PairingError, ValueError):
        return False
    return True


def require_user_confirmation(client: AuthenticatedClient) -> None:
    """Raise 403 unless this request carries a valid signature from the phone's biometric-gated confirm key."""
    if not client.has_confirm_key:
        raise AuthError(
            "CONFIRMATION_KEY_REQUIRED",
            "This phone was paired before confirmation keys were required. Remove it, then pair it again "
            "from the PC or handheld to approve this kind of action.",
            status=403,
        )
    if not client.confirmation_verified:
        raise AuthError(
            "CONFIRMATION_REQUIRED",
            "Confirm this on your phone with Face ID, your fingerprint or your screen lock.",
            status=403,
        )


class SlidingNonceCache:
    """Bounded 60-second sliding LRU replay cache keyed by (client_id, nonce)."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_NONCE_TTL_SECONDS,
        max_entries: int = DEFAULT_NONCE_CACHE_MAX_ENTRIES,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self.max_entries = max(16, int(max_entries))
        self._clock = clock_fn
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], float] = OrderedDict()

    def _evict_expired_unlocked(self, now: float) -> None:
        while self._entries:
            oldest_key, expires_at = next(iter(self._entries.items()))
            if expires_at <= now:
                self._entries.pop(oldest_key, None)
            else:
                break

    def contains(self, client_id: str, nonce: str) -> bool:
        key = (client_id, nonce)
        with self._lock:
            now = self._clock()
            self._evict_expired_unlocked(now)
            exp = self._entries.get(key)
            if exp is None:
                return False
            if exp <= now:
                self._entries.pop(key, None)
                return False
            return True

    def check_and_record(self, client_id: str, nonce: str) -> bool:
        """Return True and record nonce if fresh; return False if replayed within TTL."""
        key = (client_id, nonce)
        with self._lock:
            now = self._clock()
            self._evict_expired_unlocked(now)
            exp = self._entries.get(key)
            if exp is not None and exp > now:
                return False
            self._entries[key] = now + self.ttl_seconds
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
            return True


@dataclass
class _BucketState:
    tokens: float
    last_ts: float
    blocked_until: float = 0.0


class IpAuthFailureLimiter:
    """Per-IP token bucket that triggers a cooldown after repeated authentication failures."""

    def __init__(
        self,
        *,
        capacity: float = DEFAULT_IP_FAILURE_CAPACITY,
        window_seconds: float = DEFAULT_IP_FAILURE_WINDOW_SECONDS,
        cooldown_seconds: float = DEFAULT_IP_COOLDOWN_SECONDS,
        clock_fn: Callable[[], float] = time.monotonic,
        max_tracked_ips: int = 2048,
    ) -> None:
        self.capacity = max(1.0, float(capacity))
        self.window_seconds = max(1.0, float(window_seconds))
        self.cooldown_seconds = max(1.0, float(cooldown_seconds))
        self.refill_per_sec = self.capacity / self.window_seconds
        self._clock = clock_fn
        self._max_tracked = max(32, int(max_tracked_ips))
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, _BucketState] = OrderedDict()

    def _get_bucket_unlocked(self, ip: str, now: float) -> _BucketState:
        clean_ip = (ip or "unknown").strip() or "unknown"
        st = self._buckets.get(clean_ip)
        if st is None:
            st = _BucketState(tokens=self.capacity, last_ts=now)
            self._buckets[clean_ip] = st
            while len(self._buckets) > self._max_tracked:
                self._buckets.popitem(last=False)
            return st
        elapsed = max(0.0, now - st.last_ts)
        st.tokens = min(self.capacity, st.tokens + elapsed * self.refill_per_sec)
        st.last_ts = now
        self._buckets.move_to_end(clean_ip)
        return st

    def assert_allowed(self, ip: str) -> None:
        """Raise 429 RATE_LIMITED if the client IP is currently in auth-failure cooldown."""
        with self._lock:
            now = self._clock()
            st = self._get_bucket_unlocked(ip, now)
            if now < st.blocked_until:
                rem = round(st.blocked_until - now, 1)
                raise AuthError(
                    "RATE_LIMITED",
                    f"Too many failed tries from this phone. Wait {rem} seconds, then try again.",
                    status=429,
                    details={"retry_after_seconds": rem},
                )

    def record_failure(self, ip: str) -> bool:
        """Consume one failure token for IP; return True if IP has entered cooldown."""
        with self._lock:
            now = self._clock()
            st = self._get_bucket_unlocked(ip, now)
            st.tokens -= 1.0
            if st.tokens <= 0.0:
                st.tokens = 0.0
                st.blocked_until = now + self.cooldown_seconds
                return True
            return False


class ClientRequestRateLimiter:
    """Token-bucket rate limiter for authenticated non-streaming REST calls."""

    def __init__(
        self,
        *,
        rate_per_minute: float = DEFAULT_AUTH_RATE_PER_MINUTE,
        burst_capacity: float = DEFAULT_AUTH_BURST_CAPACITY,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rate_per_sec = max(0.1, float(rate_per_minute)) / 60.0
        self.burst_capacity = max(1.0, float(burst_capacity))
        self._clock = clock_fn
        self._lock = threading.Lock()
        self._buckets: dict[str, _BucketState] = {}

    def assert_allowed(self, client_id: str) -> None:
        with self._lock:
            now = self._clock()
            st = self._buckets.get(client_id)
            if st is None:
                self._buckets[client_id] = _BucketState(
                    tokens=self.burst_capacity - 1.0,
                    last_ts=now,
                )
                return
            elapsed = max(0.0, now - st.last_ts)
            st.tokens = min(self.burst_capacity, st.tokens + elapsed * self.rate_per_sec)
            st.last_ts = now
            if st.tokens < 1.0:
                retry_s = round((1.0 - st.tokens) / self.rate_per_sec, 2)
                raise AuthError(
                    "RATE_LIMITED",
                    "Too many requests at once. Wait a moment, then try again.",
                    status=429,
                    details={"retry_after_seconds": retry_s},
                )
            st.tokens -= 1.0


def _get_header_ci(headers: Mapping[str, str], name: str) -> str:
    direct = headers.get(name)
    if direct is not None:
        return str(direct).strip()
    needle = name.lower()
    for k, v in headers.items():
        if k.lower() == needle:
            return str(v).strip()
    return ""


class RequestAuthenticator:
    """Verifies Ed25519 request signatures, clock skew, nonce replay, revocation, and biometric gate."""

    def __init__(
        self,
        pairing_manager: PairingManager,
        *,
        max_skew_ms: int = DEFAULT_MAX_SKEW_MS,
        nonce_ttl_seconds: float = DEFAULT_NONCE_TTL_SECONDS,
        nonce_max_entries: int = DEFAULT_NONCE_CACHE_MAX_ENTRIES,
        ip_failure_capacity: float = DEFAULT_IP_FAILURE_CAPACITY,
        ip_failure_window_seconds: float = DEFAULT_IP_FAILURE_WINDOW_SECONDS,
        ip_cooldown_seconds: float = DEFAULT_IP_COOLDOWN_SECONDS,
        request_rate_per_minute: float = DEFAULT_AUTH_RATE_PER_MINUTE,
        request_burst_capacity: float = DEFAULT_AUTH_BURST_CAPACITY,
        wall_ms_fn: Callable[[], int] = _default_wall_ms,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.pairing_manager = pairing_manager
        self.max_skew_ms = max(1_000, int(max_skew_ms))
        self._wall_ms = wall_ms_fn
        self.nonce_cache = SlidingNonceCache(
            ttl_seconds=nonce_ttl_seconds,
            max_entries=nonce_max_entries,
            clock_fn=monotonic_fn,
        )
        self.ip_limiter = IpAuthFailureLimiter(
            capacity=ip_failure_capacity,
            window_seconds=ip_failure_window_seconds,
            cooldown_seconds=ip_cooldown_seconds,
            clock_fn=monotonic_fn,
        )
        self.client_limiter = ClientRequestRateLimiter(
            rate_per_minute=request_rate_per_minute,
            burst_capacity=request_burst_capacity,
            clock_fn=monotonic_fn,
        )

    def precheck_headers(
        self,
        *,
        headers: Mapping[str, str],
        client_ip: str = "127.0.0.1",
    ) -> tuple[dict[str, Any], int, str, bytes]:
        """Validate IP cooldown, header presence, revocation, skew, and replay before reading large bodies."""
        self.ip_limiter.assert_allowed(client_ip)

        client_id = _get_header_ci(headers, "X-Ally-Client-Id")
        raw_ts = _get_header_ci(headers, "X-Ally-Timestamp")
        nonce = _get_header_ci(headers, "X-Ally-Nonce")
        raw_sig = _get_header_ci(headers, "X-Ally-Signature")

        if not (client_id and raw_ts and nonce and raw_sig):
            self.ip_limiter.record_failure(client_ip)
            raise AuthError(
                "AUTH_MISSING",
                "Missing required Ed25519 authentication headers.",
                status=401,
            )

        if not _NONCE_RE.fullmatch(nonce):
            self.ip_limiter.record_failure(client_ip)
            raise AuthError(
                "AUTH_INVALID_SIGNATURE",
                "Invalid X-Ally-Nonce format (expected 16-128 hex/url-safe characters).",
                status=401,
            )

        device = self.pairing_manager.get_device(client_id)
        if device is None or bool(device.get("revoked", False)):
            self.ip_limiter.record_failure(client_ip)
            raise AuthError(
                "AUTH_REVOKED",
                "This phone is not paired any more. Pair it again in Settings.",
                status=401,
            )

        server_now_ms = self._wall_ms()
        try:
            ts_ms = int(raw_ts)
        except ValueError as exc:
            self.ip_limiter.record_failure(client_ip)
            raise AuthError(
                "AUTH_TIMESTAMP_SKEW",
                "X-Ally-Timestamp must be an integer Unix epoch millisecond timestamp.",
                status=401,
                details={"server_time_ms": server_now_ms, "max_skew_ms": self.max_skew_ms},
            ) from exc

        if abs(server_now_ms - ts_ms) > self.max_skew_ms:
            self.ip_limiter.record_failure(client_ip)
            raise AuthError(
                "AUTH_TIMESTAMP_SKEW",
                "The clocks on this phone and the other device do not match. Set both to automatic time, then try again.",
                status=401,
                details={
                    "server_time_ms": server_now_ms,
                    "client_time_ms": ts_ms,
                    "max_skew_ms": self.max_skew_ms,
                },
            )

        if self.nonce_cache.contains(client_id, nonce):
            self.ip_limiter.record_failure(client_ip)
            raise AuthError(
                "AUTH_REPLAY_DETECTED",
                "Duplicate request nonce detected within the 60-second replay window.",
                status=401,
            )

        try:
            sig_bytes = _decode_signature_bytes(raw_sig)
        except AuthError:
            self.ip_limiter.record_failure(client_ip)
            raise

        return device, ts_ms, nonce, sig_bytes

    def verify_request(
        self,
        *,
        method: str,
        raw_path_and_query: str,
        headers: Mapping[str, str],
        body: bytes = b"",
        body_sha256_hex: str | None = None,
        client_ip: str = "127.0.0.1",
        high_risk: bool = False,
        exempt_rate_limit: bool = False,
    ) -> AuthenticatedClient:
        """Verify Ed25519 signature, replay cache, rate limits, and optional biometric confirmation."""
        device, ts_ms, nonce, sig_bytes = self.precheck_headers(
            headers=headers,
            client_ip=client_ip,
        )
        client_id = str(device["client_id"])
        digest_hex = (body_sha256_hex or sha256_hex(body)).lower()
        confirmed_hdr = _get_header_ci(headers, "X-Ally-User-Confirmed").lower() == "true"
        canonical = build_canonical_string(
            method=method,
            raw_path_and_query=raw_path_and_query,
            timestamp_ms=ts_ms,
            nonce=nonce,
            body_sha256_hex=digest_hex,
            user_confirmed=confirmed_hdr,
        )

        try:
            raw_pub = decode_ed25519_pubkey_bytes(str(device.get("pubkey_b64") or ""))
            pubkey = Ed25519PublicKey.from_public_bytes(raw_pub)
            pubkey.verify(sig_bytes, canonical)
        except (InvalidSignature, Exception) as exc:
            self.ip_limiter.record_failure(client_ip)
            raise AuthError(
                "AUTH_INVALID_SIGNATURE",
                "Ed25519 request signature verification failed.",
                status=401,
            ) from exc

        if not self.nonce_cache.check_and_record(client_id, nonce):
            self.ip_limiter.record_failure(client_ip)
            raise AuthError(
                "AUTH_REPLAY_DETECTED",
                "Duplicate request nonce detected within the 60-second replay window.",
                status=401,
            )

        if not exempt_rate_limit:
            self.client_limiter.assert_allowed(client_id)

        confirm_key_b64 = str(device.get("confirm_pubkey_b64") or "")
        client = AuthenticatedClient(
            client_id=client_id,
            client_name=str(device.get("client_name") or "Mobile Phone"),
            platform=str(device.get("platform") or "mobile"),
            user_confirmed=confirmed_hdr,
            has_confirm_key=bool(confirm_key_b64),
            confirmation_verified=confirmed_hdr
            and _confirm_signature_is_valid(
                confirm_key_b64,
                _get_header_ci(headers, "X-Ally-Confirm-Signature"),
                canonical,
            ),
        )
        if high_risk:
            require_user_confirmation(client)
        self.pairing_manager.touch_device(client_id)
        return client
