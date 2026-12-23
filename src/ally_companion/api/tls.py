"""Self-signed ECDSA P-256 TLS certificate lifecycle and SPKI SHA-256 pinning helpers."""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import hashlib
import ipaddress
import os
import secrets
import socket
import ssl
import threading
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from ..config import config_dir
from ..safety import write_bytes_atomic

DEFAULT_CERT_FILENAME = "agent_cert.pem"
DEFAULT_KEY_FILENAME = "agent_key.pem"
DEFAULT_CERT_VALIDITY_DAYS = 365
DEFAULT_CLOCK_SKEW_LEEWAY_MINUTES = 5
RENEW_BEFORE_EXPIRY_DAYS = 30
TLS_HANDSHAKE_TIMEOUT_SECONDS = 5.0
REQUEST_HEADER_DEADLINE_SECONDS = 15.0
REQUEST_IDLE_TIMEOUT_SECONDS = 30.0
MAX_CONNECTIONS = 128
MAX_CONNECTIONS_PER_ADDRESS = 32


@dataclass(frozen=True)
class TlsIdentity:
    """Represents the active local TLS certificate, private key path, and SPKI pin."""

    cert_path: Path
    key_path: Path
    cert_pem: bytes
    spki_sha256_b64url: str
    not_valid_before: str
    not_valid_after: str
    created: bool = False


def _cert_bounds_utc(cert: x509.Certificate) -> tuple[dt.datetime, dt.datetime]:
    nvb = getattr(cert, "not_valid_before_utc", None)
    nva = getattr(cert, "not_valid_after_utc", None)
    if nvb is None:
        nvb = cert.not_valid_before.replace(tzinfo=dt.timezone.utc)
    if nva is None:
        nva = cert.not_valid_after.replace(tzinfo=dt.timezone.utc)
    return nvb, nva


def compute_spki_sha256_b64url(cert_pem_bytes: bytes | str) -> str:
    """Compute unpadded base64url SHA-256 digest of a PEM certificate's DER SubjectPublicKeyInfo."""
    raw = cert_pem_bytes.encode("utf-8") if isinstance(cert_pem_bytes, str) else cert_pem_bytes
    cert = x509.load_pem_x509_certificate(raw)
    spki_der = cert.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    digest = hashlib.sha256(spki_der).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _build_signed_cert_pem(
    private_key: ec.EllipticCurvePrivateKey,
    *,
    common_name: str = "Ally Companion Local Agent",
    organization: str = "Ally Companion",
    extra_hosts: Iterable[str] | None = None,
    validity_days: int = DEFAULT_CERT_VALIDITY_DAYS,
    skew_leeway_minutes: int = DEFAULT_CLOCK_SKEW_LEEWAY_MINUTES,
) -> bytes:
    clean_cn = (common_name or "Ally Companion Local Agent").strip()[:64]
    clean_org = (organization or "Ally Companion").strip()[:64]
    days = max(1, min(825, int(validity_days)))
    leeway = max(0, int(skew_leeway_minutes))

    now_utc = dt.datetime.now(dt.timezone.utc)
    not_before = now_utc - dt.timedelta(minutes=leeway)
    not_after = now_utc + dt.timedelta(days=days)

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, clean_org),
            x509.NameAttribute(NameOID.COMMON_NAME, clean_cn),
        ]
    )

    dns_seen: set[str] = {"localhost"}
    ip_seen: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = {
        ipaddress.IPv4Address("127.0.0.1"),
        ipaddress.IPv6Address("::1"),
    }
    san_entries: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        x509.IPAddress(ipaddress.IPv6Address("::1")),
    ]

    for raw_host in extra_hosts or ():
        candidate = (raw_host or "").strip().strip("[]")
        if not candidate:
            continue
        try:
            ip_val = ipaddress.ip_address(candidate)
            if ip_val not in ip_seen:
                ip_seen.add(ip_val)
                san_entries.append(x509.IPAddress(ip_val))
        except ValueError:
            low_dns = candidate.lower()
            if low_dns not in dns_seen and all(ord(c) < 128 and not c.isspace() for c in low_dns):
                dns_seen.add(low_dns)
                san_entries.append(x509.DNSName(low_dns))

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=True,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(private_key=private_key, algorithm=hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM)


def generate_self_signed_tls_cert(
    *,
    common_name: str = "Ally Companion Local Agent",
    organization: str = "Ally Companion",
    extra_hosts: Iterable[str] | None = None,
    validity_days: int = DEFAULT_CERT_VALIDITY_DAYS,
    skew_leeway_minutes: int = DEFAULT_CLOCK_SKEW_LEEWAY_MINUTES,
) -> tuple[bytes, bytes]:
    """Generate a self-signed ECDSA P-256 X.509 certificate and PKCS#8 PEM private key.

    Args:
        common_name: Certificate Subject/Issuer Common Name.
        organization: Certificate Subject/Issuer Organization Name.
        extra_hosts: Optional additional IP addresses or DNS hostnames for SubjectAlternativeName.
        validity_days: Certificate lifetime in days.
        skew_leeway_minutes: Minutes subtracted from ``not_valid_before`` to tolerate minor drift.
    """
    private_key = ec.generate_private_key(ec.SECP256R1())
    cert_pem = _build_signed_cert_pem(
        private_key,
        common_name=common_name,
        organization=organization,
        extra_hosts=extra_hosts,
        validity_days=validity_days,
        skew_leeway_minutes=skew_leeway_minutes,
    )
    key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return cert_pem, key_pem


def _atomic_write_private_file(path: Path, data: bytes) -> None:
    write_bytes_atomic(path, data, mode=0o600, dir_mode=0o700)


def _is_existing_pair_valid(cert_path: Path, key_path: Path) -> TlsIdentity | None:
    if not (cert_path.is_file() and key_path.is_file()):
        return None
    if cert_path.is_symlink() or key_path.is_symlink():
        return None
    try:
        cert_pem = cert_path.read_bytes()
        key_pem = key_path.read_bytes()
        cert = x509.load_pem_x509_certificate(cert_pem)
        priv = serialization.load_pem_private_key(key_pem, password=None)
        cert_spki = cert.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        priv_spki = priv.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        if not secrets.compare_digest(cert_spki, priv_spki):
            return None
        nvb, nva = _cert_bounds_utc(cert)
        now_utc = dt.datetime.now(dt.timezone.utc)
        if now_utc >= nva:
            return None
        for p in (cert_path, key_path):
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
        return TlsIdentity(
            cert_path=cert_path,
            key_path=key_path,
            cert_pem=cert_pem,
            spki_sha256_b64url=compute_spki_sha256_b64url(cert_pem),
            not_valid_before=nvb.astimezone().isoformat(timespec="seconds"),
            not_valid_after=nva.astimezone().isoformat(timespec="seconds"),
            created=False,
        )
    except (OSError, ValueError, TypeError):
        return None


def _extract_existing_san_hosts(cert: x509.Certificate) -> tuple[set[str], set[ipaddress.IPv4Address | ipaddress.IPv6Address]]:
    dns_set: set[str] = set()
    ip_set: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    try:
        san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return dns_set, ip_set
    for name in san_ext.get_values_for_type(x509.DNSName):
        dns_set.add(name.lower())
    for addr in san_ext.get_values_for_type(x509.IPAddress):
        if isinstance(addr, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
            ip_set.add(addr)
    return dns_set, ip_set


def _write_renewed_cert(
    private_key: ec.EllipticCurvePrivateKey,
    cert_path: Path,
    key_path: Path,
    *,
    common_name: str,
    extra_hosts: Iterable[str],
    validity_days: int,
) -> TlsIdentity:
    """Re-sign the certificate with the existing key so every phone's SPKI pin stays valid."""
    cert_pem = _build_signed_cert_pem(
        private_key,
        common_name=common_name,
        extra_hosts=extra_hosts,
        validity_days=validity_days,
    )
    _atomic_write_private_file(cert_path, cert_pem)
    nvb, nva = _cert_bounds_utc(x509.load_pem_x509_certificate(cert_pem))
    return TlsIdentity(
        cert_path=cert_path,
        key_path=key_path,
        cert_pem=cert_pem,
        spki_sha256_b64url=compute_spki_sha256_b64url(cert_pem),
        not_valid_before=nvb.astimezone().isoformat(timespec="seconds"),
        not_valid_after=nva.astimezone().isoformat(timespec="seconds"),
        created=False,
    )


def _load_reusable_private_key(key_path: Path) -> ec.EllipticCurvePrivateKey | None:
    if key_path.is_symlink() or not key_path.is_file():
        return None
    with contextlib.suppress(OSError):
        os.chmod(key_path, 0o600)
    try:
        priv = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError):
        return None
    return priv if isinstance(priv, ec.EllipticCurvePrivateKey) else None


def ensure_tls_identity(
    tls_dir: Path | None = None,
    *,
    common_name: str = "Ally Companion Local Agent",
    extra_hosts: Iterable[str] | None = None,
    validity_days: int = DEFAULT_CERT_VALIDITY_DAYS,
    force_rotate: bool = False,
) -> TlsIdentity:
    """Load the TLS identity, re-signing with the same key for new SANs or renewal, or generate a fresh pair.

    Phones pin the key, not the certificate, so an expired or expiring certificate never changes the key.
    Only ``force_rotate`` or a missing/unreadable key does.
    """
    resolved_dir = Path(tls_dir) if tls_dir is not None else (config_dir() / "tls")
    cert_path = resolved_dir / DEFAULT_CERT_FILENAME
    key_path = resolved_dir / DEFAULT_KEY_FILENAME
    requested_hosts = [str(h).strip() for h in (extra_hosts or ()) if str(h).strip()]

    if not force_rotate:
        existing = _is_existing_pair_valid(cert_path, key_path)
        if existing is not None:
            try:
                existing_cert = x509.load_pem_x509_certificate(existing.cert_pem)
                cur_dns, cur_ips = _extract_existing_san_hosts(existing_cert)
                _, cur_nva = _cert_bounds_utc(existing_cert)
                renew_at = cur_nva - dt.timedelta(days=RENEW_BEFORE_EXPIRY_DAYS)
                needs_new_cert = validity_days > RENEW_BEFORE_EXPIRY_DAYS and (
                    dt.datetime.now(dt.timezone.utc) >= renew_at
                )
                for raw_h in requested_hosts:
                    cand = raw_h.strip("[]")
                    if not cand:
                        continue
                    try:
                        if ipaddress.ip_address(cand) not in cur_ips:
                            needs_new_cert = True
                            break
                    except ValueError:
                        if cand.lower() not in cur_dns:
                            needs_new_cert = True
                            break
                if needs_new_cert:
                    priv = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
                    if isinstance(priv, ec.EllipticCurvePrivateKey):
                        merged_hosts = [
                            *sorted(cur_dns),
                            *(str(ip) for ip in sorted(cur_ips, key=str)),
                            *requested_hosts,
                        ]
                        return _write_renewed_cert(
                            priv,
                            cert_path,
                            key_path,
                            common_name=common_name,
                            extra_hosts=merged_hosts,
                            validity_days=validity_days,
                        )
            except (OSError, ValueError, TypeError):
                pass
            return existing
        reusable_key = _load_reusable_private_key(key_path)
        if reusable_key is not None:
            return _write_renewed_cert(
                reusable_key,
                cert_path,
                key_path,
                common_name=common_name,
                extra_hosts=requested_hosts,
                validity_days=validity_days,
            )

    cert_pem, key_pem = generate_self_signed_tls_cert(
        common_name=common_name,
        extra_hosts=requested_hosts,
        validity_days=validity_days,
    )
    _atomic_write_private_file(key_path, key_pem)
    _atomic_write_private_file(cert_path, cert_pem)

    cert = x509.load_pem_x509_certificate(cert_pem)
    nvb, nva = _cert_bounds_utc(cert)
    return TlsIdentity(
        cert_path=cert_path,
        key_path=key_path,
        cert_pem=cert_pem,
        spki_sha256_b64url=compute_spki_sha256_b64url(cert_pem),
        not_valid_before=nvb.astimezone().isoformat(timespec="seconds"),
        not_valid_after=nva.astimezone().isoformat(timespec="seconds"),
        created=True,
    )


def rotate_tls_identity(
    tls_dir: Path | None = None,
    *,
    common_name: str = "Ally Companion Local Agent",
    extra_hosts: Iterable[str] | None = None,
    validity_days: int = DEFAULT_CERT_VALIDITY_DAYS,
) -> TlsIdentity:
    """Atomically rotate the self-signed ECDSA P-256 certificate and private key."""
    return ensure_tls_identity(
        tls_dir=tls_dir,
        common_name=common_name,
        extra_hosts=extra_hosts,
        validity_days=validity_days,
        force_rotate=True,
    )


def create_tls_server_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    """Create a hardened TLS 1.2+ server SSLContext for the local mobile API."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if hasattr(ssl, "OP_NO_COMPRESSION"):
        ctx.options |= ssl.OP_NO_COMPRESSION
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return ctx


class DeferredTlsServerMixin:
    """TLS for a ``ThreadingHTTPServer`` whose accept loop never waits on a client.

    The handshake runs in the connection's own thread under a total deadline, and connections are capped
    overall and per address, so a silent or slow host cannot keep other clients out.
    """

    _ssl_context: ssl.SSLContext
    handshake_timeout_seconds = TLS_HANDSHAKE_TIMEOUT_SECONDS
    header_deadline_seconds = REQUEST_HEADER_DEADLINE_SECONDS
    max_connections = MAX_CONNECTIONS
    max_connections_per_address = MAX_CONNECTIONS_PER_ADDRESS

    def init_tls(self, ssl_context: ssl.SSLContext) -> None:
        """Call before the server socket starts accepting."""
        self._ctx_lock = threading.RLock()
        self._ssl_context = ssl_context
        self._conn_lock = threading.Lock()
        self._conn_counts: Counter[str] = Counter()

    def get_ssl_context(self) -> ssl.SSLContext:
        with self._ctx_lock:
            return self._ssl_context

    def set_ssl_context(self, new_ctx: ssl.SSLContext) -> None:
        with self._ctx_lock:
            self._ssl_context = new_ctx

    def get_request(self) -> tuple[ssl.SSLSocket, Any]:
        newsock, addr = self.socket.accept()  # type: ignore[attr-defined]
        try:
            newsock.settimeout(self.handshake_timeout_seconds)
            tls_sock = self.get_ssl_context().wrap_socket(
                newsock,
                server_side=True,
                do_handshake_on_connect=False,
            )
        except (OSError, ValueError) as exc:
            with contextlib.suppress(OSError):
                newsock.close()
            raise OSError(str(exc)) from exc
        return tls_sock, addr

    def _admit(self, address: str) -> bool:
        with self._conn_lock:
            if sum(self._conn_counts.values()) >= self.max_connections:
                return False
            if self._conn_counts[address] >= self.max_connections_per_address:
                return False
            self._conn_counts[address] += 1
            return True

    def _discharge(self, address: str) -> None:
        with self._conn_lock:
            self._conn_counts[address] -= 1
            if self._conn_counts[address] <= 0:
                del self._conn_counts[address]

    def process_request(self, request: Any, client_address: Any) -> None:
        address = str(client_address[0])
        if not self._admit(address):
            self.shutdown_request(request)  # type: ignore[attr-defined]
            return
        try:
            super().process_request(request, client_address)  # type: ignore[misc]
        except BaseException:
            self._discharge(address)
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            try:
                request.do_handshake()
                request.settimeout(REQUEST_IDLE_TIMEOUT_SECONDS)
            except (OSError, ValueError):
                self.shutdown_request(request)  # type: ignore[attr-defined]
                return

            def _abort() -> None:
                # The raw socket call, because SSLSocket.shutdown() would drop TLS state in use by the reader.
                with contextlib.suppress(OSError):
                    socket.socket.shutdown(request, socket.SHUT_RDWR)

            timer = threading.Timer(self.header_deadline_seconds, _abort)
            timer.daemon = True
            request.ally_header_timer = timer
            timer.start()
            try:
                super().process_request_thread(request, client_address)  # type: ignore[misc]
            finally:
                timer.cancel()
        finally:
            self._discharge(str(client_address[0]))


def cancel_header_deadline(handler: Any) -> None:
    """Stop the header watchdog once a request handler has parsed the request line and headers."""
    timer = getattr(handler.connection, "ally_header_timer", None)
    if timer is not None:
        timer.cancel()
