"""Check that a downloaded file was built by this app's own release workflow on GitHub.

GitHub signs a statement for every release: "this workflow, for this version, built the file with this fingerprint".
The release holds that statement as a file. Someone who could only swap files in a release cannot make one.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any

ISSUER = "https://token.actions.githubusercontent.com"
_ISSUER_OID = "1.3.6.1.4.1.57264.1.8"

# Sigstore's public certificate authority, which signs these statements for public repositories. Valid until
# October 2031. From https://github.com/sigstore/root-signing/blob/main/targets/trusted_root.json
AUTHORITY = (
    "MIICGjCCAaGgAwIBAgIUALnViVfnU0brJasmRkHrn/UnfaQwCgYIKoZIzj0EAwMwKjEVMBMGA1UEChMMc2lnc3RvcmUuZGV2MREwDwYDVQQD"
    "EwhzaWdzdG9yZTAeFw0yMjA0MTMyMDA2MTVaFw0zMTEwMDUxMzU2NThaMDcxFTATBgNVBAoTDHNpZ3N0b3JlLmRldjEeMBwGA1UEAxMVc2ln"
    "c3RvcmUtaW50ZXJtZWRpYXRlMHYwEAYHKoZIzj0CAQYFK4EEACIDYgAE8RVS/ysH+NOvuDZyPIZtilgUF9NlarYpAd9HP1vBBH1U5CV77LSS"
    "7s0ZiH4nE7Hv7ptS6LvvR/STk798LVgMzLlJ4HeIfF3tHSaexLcYpSASr1kS0N/RgBJz/9jWCiXno3sweTAOBgNVHQ8BAf8EBAMCAQYwEwYD"
    "VR0lBAwwCgYIKwYBBQUHAwMwEgYDVR0TAQH/BAgwBgEB/wIBADAdBgNVHQ4EFgQU39Ppz1YkEZb5qNjpKFWixi4YZD8wHwYDVR0jBBgwFoAU"
    "WMAeX5FFpWapesyQoZMi0CrFxfowCgYIKoZIzj0EAwMDZwAwZAIwPCsQK4DYiZYDPIaDi5HFKnfxXx6ASSVmERfsynYBiX2X6SJRnZU84/9D"
    "ZdnFvvxmAjBOt6QpBlc4J/0DxvkTCqpclvziL6BCCPnjdlIB3Pu3BxsPmygUY7Ii2zbdCdliiow="
)


def can_check() -> bool:
    """Return True when this copy has the part that checks signatures. A Mac without the app's own Python may not."""
    try:
        import cryptography.x509  # noqa: F401
    except ImportError:
        return False
    return True


def is_built_by(proof: str, *, sha256: str, workflow: str, authority: str = AUTHORITY) -> bool:
    """Return True when ``proof`` shows that ``workflow`` built the file with this SHA-256.

    ``proof`` holds one signed statement per line. Anything unreadable, unknown or signed by someone else does not count.
    """
    return any(_line_is_good(line, sha256, workflow, authority) for line in proof.splitlines() if line.strip())


def _line_is_good(line: str, sha256: str, workflow: str, authority: str) -> bool:
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        bundle: dict[str, Any] = json.loads(line)
        envelope = bundle["dsseEnvelope"]
        leaf = x509.load_der_x509_certificate(base64.b64decode(bundle["verificationMaterial"]["certificate"]["rawBytes"]))
        signer = x509.load_der_x509_certificate(base64.b64decode(authority))
        signer_key, leaf_key = signer.public_key(), leaf.public_key()
        if not isinstance(signer_key, ec.EllipticCurvePublicKey) or not isinstance(leaf_key, ec.EllipticCurvePublicKey):
            return False
        if leaf.issuer != signer.subject or leaf.signature_hash_algorithm is None:
            return False
        signer_key.verify(leaf.signature, leaf.tbs_certificate_bytes, ec.ECDSA(leaf.signature_hash_algorithm))

        # Who asked for the certificate: exactly this workflow, for exactly this version, on GitHub.
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if names.get_values_for_type(x509.UniformResourceIdentifier) != [workflow]:
            return False
        issuer = leaf.extensions.get_extension_for_oid(x509.ObjectIdentifier(_ISSUER_OID)).value
        # The value is a short text with a type byte and a length byte in front.
        if not isinstance(issuer, x509.UnrecognizedExtension) or issuer.value[2:] != ISSUER.encode():
            return False

        kind, payload = envelope["payloadType"].encode(), base64.b64decode(envelope["payload"])
        signed = b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(payload), payload)
        leaf_key.verify(base64.b64decode(envelope["signatures"][0]["sig"]), signed, ec.ECDSA(hashes.SHA256()))

        statement = json.loads(payload)
        return bool(re.fullmatch(r"https://slsa\.dev/provenance/v\d+(\.\d+)?", str(statement["predicateType"]))) and any(
            subject["digest"].get("sha256") == sha256 for subject in statement["subject"]
        )
    except (
        InvalidSignature, UnsupportedAlgorithm, binascii.Error, x509.ExtensionNotFound, x509.DuplicateExtension,
        ValueError, KeyError, IndexError, TypeError, AttributeError,
    ):
        return False
