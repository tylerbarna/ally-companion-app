"""Mobile companion TLS API, Ed25519 authentication, QR pairing, and resumable transfers.

Submodules that depend on the optional ``cryptography`` package (``auth``, ``handlers``,
``server``, ``tls``) are loaded lazily via PEP 562 ``__getattr__`` so stdlib-only flows
can import ``ally_companion`` and ``ally_companion.api.pairing`` without third-party wheels.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .auth import (
        AuthenticatedClient,
        AuthError,
        ClientRequestRateLimiter,
        IpAuthFailureLimiter,
        RequestAuthenticator,
        SlidingNonceCache,
        build_canonical_string,
        sha256_hex,
        sign_canonical_ed25519,
    )
    from .handlers import ApiError, MobileApiRequestHandler, classify_safety_error
    from .pairing import (
        DEFAULT_PAIRING_LOCKOUT_SECONDS,
        DEFAULT_PAIRING_MAX_ATTEMPTS,
        DEFAULT_PAIRING_TTL_SECONDS,
        PairingError,
        PairingManager,
        PairingSession,
        build_pairing_uri,
        derive_manual_fallback_code,
        encode_qr_matrix,
        parse_pairing_uri,
        render_pairing_card_svg,
        render_qr_svg,
    )
    from .server import (
        DEFAULT_AGENT_PORT,
        DEFAULT_BRIDGE_PORT,
        MobileServerState,
        MobileTLSHTTPServer,
        create_mobile_server,
    )
    from .tls import (
        TlsIdentity,
        compute_spki_sha256_b64url,
        create_tls_server_context,
        ensure_tls_identity,
        generate_self_signed_tls_cert,
        rotate_tls_identity,
    )
    from .transfers import (
        DEFAULT_CHUNK_SIZE,
        DEFAULT_STAGING_TTL_SECONDS,
        ChunkedTransferManager,
        DownloadResponsePlan,
        InsufficientSpaceError,
        RangeNotSatisfiableError,
        TransferChecksumMismatchError,
        TransferError,
        TransferNotFoundError,
        parse_http_byte_range,
    )

_SUBMODULE_EXPORTS: dict[str, str] = {
    "AuthenticatedClient": ".auth",
    "AuthError": ".auth",
    "ClientRequestRateLimiter": ".auth",
    "IpAuthFailureLimiter": ".auth",
    "RequestAuthenticator": ".auth",
    "SlidingNonceCache": ".auth",
    "build_canonical_string": ".auth",
    "sha256_hex": ".auth",
    "sign_canonical_ed25519": ".auth",
    "ApiError": ".handlers",
    "MobileApiRequestHandler": ".handlers",
    "classify_safety_error": ".handlers",
    "DEFAULT_PAIRING_LOCKOUT_SECONDS": ".pairing",
    "DEFAULT_PAIRING_MAX_ATTEMPTS": ".pairing",
    "DEFAULT_PAIRING_TTL_SECONDS": ".pairing",
    "PairingError": ".pairing",
    "PairingManager": ".pairing",
    "PairingSession": ".pairing",
    "build_pairing_uri": ".pairing",
    "derive_manual_fallback_code": ".pairing",
    "encode_qr_matrix": ".pairing",
    "parse_pairing_uri": ".pairing",
    "render_pairing_card_svg": ".pairing",
    "render_qr_svg": ".pairing",
    "DEFAULT_AGENT_PORT": ".server",
    "DEFAULT_BRIDGE_PORT": ".server",
    "MobileServerState": ".server",
    "MobileTLSHTTPServer": ".server",
    "create_mobile_server": ".server",
    "TlsIdentity": ".tls",
    "compute_spki_sha256_b64url": ".tls",
    "create_tls_server_context": ".tls",
    "ensure_tls_identity": ".tls",
    "generate_self_signed_tls_cert": ".tls",
    "rotate_tls_identity": ".tls",
    "DEFAULT_CHUNK_SIZE": ".transfers",
    "DEFAULT_STAGING_TTL_SECONDS": ".transfers",
    "ChunkedTransferManager": ".transfers",
    "DownloadResponsePlan": ".transfers",
    "InsufficientSpaceError": ".transfers",
    "RangeNotSatisfiableError": ".transfers",
    "TransferChecksumMismatchError": ".transfers",
    "TransferError": ".transfers",
    "TransferNotFoundError": ".transfers",
    "parse_http_byte_range": ".transfers",
}


def __getattr__(name: str) -> Any:
    mod_rel = _SUBMODULE_EXPORTS.get(name)
    if mod_rel is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    mod = importlib.import_module(mod_rel, __name__)
    val = getattr(mod, name)
    globals()[name] = val
    return val

__all__ = [
    "DEFAULT_AGENT_PORT",
    "DEFAULT_BRIDGE_PORT",
    "DEFAULT_CHUNK_SIZE",
    "DEFAULT_PAIRING_LOCKOUT_SECONDS",
    "DEFAULT_PAIRING_MAX_ATTEMPTS",
    "DEFAULT_PAIRING_TTL_SECONDS",
    "DEFAULT_STAGING_TTL_SECONDS",
    "ApiError",
    "AuthError",
    "AuthenticatedClient",
    "ChunkedTransferManager",
    "ClientRequestRateLimiter",
    "DownloadResponsePlan",
    "InsufficientSpaceError",
    "IpAuthFailureLimiter",
    "MobileApiRequestHandler",
    "MobileServerState",
    "MobileTLSHTTPServer",
    "PairingError",
    "PairingManager",
    "PairingSession",
    "RangeNotSatisfiableError",
    "RequestAuthenticator",
    "SlidingNonceCache",
    "TlsIdentity",
    "TransferChecksumMismatchError",
    "TransferError",
    "TransferNotFoundError",
    "build_canonical_string",
    "build_pairing_uri",
    "classify_safety_error",
    "compute_spki_sha256_b64url",
    "create_mobile_server",
    "create_tls_server_context",
    "derive_manual_fallback_code",
    "encode_qr_matrix",
    "ensure_tls_identity",
    "generate_self_signed_tls_cert",
    "parse_http_byte_range",
    "parse_pairing_uri",
    "render_pairing_card_svg",
    "render_qr_svg",
    "rotate_tls_identity",
    "sha256_hex",
    "sign_canonical_ed25519",
]
