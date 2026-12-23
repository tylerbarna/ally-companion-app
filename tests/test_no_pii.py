"""Structural repository hygiene scanner across every tracked text file (including this test)."""

from __future__ import annotations

import ipaddress
import re
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {
    ".git",
    "__pycache__",
    "dist",
    "build",
    ".venv",
    "venv",
    ".ruff_cache",
    ".pytest_cache",
    "node_modules",
    ".expo",
    "coverage",
}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".ico", ".webp", ".gif"}

_PRIVATE_KEY_RE = re.compile(
    "-----" + r"BEGIN (?:OPENSSH|RSA|EC|DSA|PGP|ENCRYPTED|PRIVATE) PRIVATE KEY-----"
)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]{1,64})"
    + "@"
    + r"([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24})\b"
)
_ALLOWED_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "example.edu",
    "localhost",
    "invalid",
    "test",
    "users.noreply.github.com",
}

_IPV4_RE = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(\s*/\s*\d{1,2})?(?![\d.])")
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_RFC1918_NETS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_ALLOWED_PROD_EXAMPLE_NETS = (
    ipaddress.IPv4Network("192.168.1.0/24"),
    ipaddress.IPv4Network("100.64.0.0/24"),
)
_ALLOWED_TEST_EXAMPLE_NETS = (
    *_ALLOWED_PROD_EXAMPLE_NETS,
    ipaddress.IPv4Network("192.168.10.0/24"),
    ipaddress.IPv4Network("192.168.50.0/24"),
    ipaddress.IPv4Network("100.64.0.0/16"),
    ipaddress.IPv4Network("10.20.30.0/24"),
    ipaddress.IPv4Network("172.16.45.0/24"),
)

_TAILSCALE_NODE_V6_RE = re.compile(
    "fd7a" + r":115c:a1e0:(?:::[0-9a-fA-F]+|[0-9a-fA-F:]*[0-9a-fA-F])(?:/\d{1,3})?",
    re.IGNORECASE,
)
_TAILSCALE_DNS_RE = re.compile(
    r"\b([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)" + r"\.ts" + r"\.net\b",
    re.IGNORECASE,
)
_ALLOWED_TS_PLACEHOLDER_SUFFIXES = ("example", "tailnet")

_POSIX_HOME_RE = re.compile(
    r"(?<![A-Za-z0-9_])/(?:" + "Users" + "|" + "home" + r")/([A-Za-z0-9._'-]+)"
)
_WIN_HOME_RE = re.compile(r"\b[A-Za-z]:\\+" + "Users" + r"\\+([A-Za-z0-9._'-]+)")
_GENERIC_HOME_NAMES = {
    "all users",
    "bad",
    "default",
    "default user",
    "example",
    "player",
    "player's",
    "public",
    "runner",
    "runneradmin",
    "sampleuser",
    "shared",
    "test",
    "testuser",
    "user",
    "username",
}

BANNED_COPY_PHRASES = (
    "-".join(("non", "technical")),  # noqa: FLY002
    "".join(("non", "technical")),  # noqa: FLY002
    " ".join(("not", "knowledgeable", "about", "tech")),  # noqa: FLY002
    " ".join(("for", "beginners")),  # noqa: FLY002
    "".join(("lay", "people")),  # noqa: FLY002
    "".join(("lay", "person")),  # noqa: FLY002
)

BANNED_HOSTING_DOMAINS = (
    ".".join(("github", "io")),  # noqa: FLY002
)


def _is_test_path(rel_posix: str) -> bool:
    return rel_posix.startswith("tests/") or "/__tests__/" in f"/{rel_posix}"


def scan_text_for_hygiene_violations(text: str, rel_posix: str) -> list[str]:
    """Return all structural secret, PII, endpoint, path, or copy violations in text."""
    issues: list[str] = []

    if _PRIVATE_KEY_RE.search(text):
        issues.append(f"Private key block found in {rel_posix}")

    if Path(rel_posix).name != "package-lock.json":
        for match in _EMAIL_RE.finditer(text):
            domain = match.group(2).lower()
            allowed_domain = domain in _ALLOWED_EMAIL_DOMAINS or domain.endswith(
                (".example.com", ".example.org", ".example.net")
            )
            if not allowed_domain:
                issues.append(f"Non-example email address '{match.group(0)}' in {rel_posix}")

    allowed_nets = _ALLOWED_TEST_EXAMPLE_NETS if _is_test_path(rel_posix) else _ALLOWED_PROD_EXAMPLE_NETS
    for match in _IPV4_RE.finditer(text):
        ip_raw = match.group(1)
        cidr_raw = (match.group(2) or "").replace(" ", "")
        try:
            addr = ipaddress.IPv4Address(ip_raw)
        except ipaddress.AddressValueError:
            continue
        is_priv_or_cgnat = addr in _CGNAT_NET or any(addr in net for net in _RFC1918_NETS)
        if not is_priv_or_cgnat:
            continue
        if cidr_raw:
            try:
                net_obj = ipaddress.IPv4Network(f"{ip_raw}{cidr_raw}", strict=True)
                if net_obj.prefixlen <= 28:
                    continue
            except ValueError:
                pass
            issues.append(f"Host-specific private/CGNAT CIDR '{ip_raw}{cidr_raw}' in {rel_posix}")
            continue
        if not any(addr in net for net in allowed_nets):
            issues.append(f"Non-example private/CGNAT node IP '{ip_raw}' in {rel_posix}")

    for match in _TAILSCALE_NODE_V6_RE.finditer(text):
        issues.append(f"Tailscale node IPv6 address '{match.group(0)}' in {rel_posix}")

    for match in _TAILSCALE_DNS_RE.finditer(text):
        prefix = match.group(1).lower()
        is_placeholder = any(
            prefix == suf or prefix.endswith(f".{suf}")
            for suf in _ALLOWED_TS_PLACEHOLDER_SUFFIXES
        )
        if not is_placeholder:
            issues.append(f"Non-example Tailscale MagicDNS host '{match.group(0)}' in {rel_posix}")

    for home_re in (_POSIX_HOME_RE, _WIN_HOME_RE):
        for match in home_re.finditer(text):
            acct = match.group(1).strip().lower()
            if acct not in _GENERIC_HOME_NAMES:
                issues.append(f"Hardcoded OS home directory '{match.group(0)}' in {rel_posix}")

    low = text.lower()
    for phrase in BANNED_COPY_PHRASES:
        if phrase in low:
            issues.append(f"Disallowed copy phrase '{phrase}' in {rel_posix}")
    for host_dom in BANNED_HOSTING_DOMAINS:
        if host_dom in low:
            issues.append(f"Disallowed personal hosting domain '{host_dom}' in {rel_posix}")

    return issues


def _iter_repository_files(root: Path) -> list[Path]:
    git_dir = root / ".git"
    if git_dir.exists():
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            tracked = [
                root / raw.decode("utf-8", errors="surrogateescape")
                for raw in proc.stdout.split(b"\x00")
                if raw
            ]
            return [p for p in tracked if p.is_file()]
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        files.append(path)
    return files


class TestRepositoryHygiene(unittest.TestCase):
    def test_every_tracked_file_including_this_scanner_is_clean(self) -> None:
        files = _iter_repository_files(REPO_ROOT)
        self_resolved = Path(__file__).resolve()
        saw_self = False
        scanned = 0
        all_issues: list[str] = []

        for path in files:
            if path.resolve() == self_resolved:
                saw_self = True
            if path.suffix.lower() in BINARY_SUFFIXES:
                continue
            scanned += 1
            rel_posix = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")
            all_issues.extend(scan_text_for_hygiene_violations(text, rel_posix))

        self.assertTrue(saw_self, "Hygiene scanner must inspect itself without self-exemption")
        self.assertGreater(scanned, 40)
        self.assertEqual(all_issues, [], "\n".join(all_issues))

    def test_scanner_catches_synthetic_violations_across_all_categories(self) -> None:
        probes = [
            ("-----" + "BEGIN OPENSSH PRIVATE KEY-----\nabc", "src/sample.py"),
            ("contact " + "owner" + "@" + "personal-domain.io", "docs/note.md"),
            ("host = 10." + "0.0.42", "src/config.py"),
            ("ts = 100." + "88.12.9", "tests/test_sample.py"),
            ("v6 = " + "fd7a" + ":115c:a1e0::1234:5678", "src/net.py"),
            ("dns = " + "handheld.tail99ab" + ".ts" + ".net", "src/net.py"),
            ("p1 = /" + "Users" + "/jane_doe/Projects", "src/path.py"),
            ("p2 = /" + "home" + "/john_smith/.ssh", "src/path.py"),
            ("p3 = C:\\" + "Users" + "\\realperson\\Desktop", "src/path.py"),
            ("copy = built " + BANNED_COPY_PHRASES[3], "README.md"),
            ("site = https://sample." + BANNED_HOSTING_DOMAINS[0], "README.md"),
        ]
        for sample_text, rel_path in probes:
            with self.subTest(rel_path=rel_path, sample=sample_text[:24]):
                found = scan_text_for_hygiene_violations(sample_text, rel_path)
                self.assertGreaterEqual(len(found), 1, f"Scanner missed probe: {sample_text!r}")


if __name__ == "__main__":
    unittest.main()
