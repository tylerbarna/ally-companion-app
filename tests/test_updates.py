"""Get Updates: every way it can go wrong must leave a version that works, and nothing is replaced without a check."""

from __future__ import annotations

import base64
import datetime
import functools
import hashlib
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion import __main__ as app_main
from ally_companion import __version__, build_proof, update_helper, updates
from ally_companion.config import CompanionConfig, load_config
from ally_companion.jobs import JobCancelledError
from ally_companion.locks import OperationLockedError, OperationLockManager
from ally_companion.macos_app import build_macos_app_bundle
from ally_companion.sync import NEVER_SYNCED_CONFIG_FIELDS
from ally_companion.updates import Install, UpdateError
from ally_companion.web import server as web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
NEW = "99.1.0"
ZIP_PREFIX = "ally-companion-app/"


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@functools.cache
def _repo_files() -> dict[str, bytes]:
    files = {}
    for folder in ("src", "launchers", "setup", "docs"):
        for path in (REPO_ROOT / folder).rglob("*"):
            parts = path.relative_to(REPO_ROOT).parts
            if path.is_file() and not any(p == "__pycache__" or p.startswith(".") or p.endswith(".egg-info") for p in parts):
                files["/".join(parts)] = path.read_bytes()
    for name in ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "pyproject.toml"):
        files[name] = (REPO_ROOT / name).read_bytes()
    return files


def _app_files(version: str, *, broken: bool = False) -> dict[str, bytes]:
    """The real app's files, as a release of the given version would hold them."""
    start = "raise SystemExit(3)\n" if broken else ""
    init = f'"""App."""\n\n__version__ = "{version}"\n{start}'.encode()
    return {**_repo_files(), "src/ally_companion/__init__.py": init}


def _write(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _tree(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


class _GitHub:
    """Stands in for GitHub's release pages."""

    def __init__(self) -> None:
        self.tag = f"v{NEW}"
        self.files: dict[str, bytes] = {}
        self.sums: dict[str, str] = {}
        self.answer = 200
        self.headers: dict[str, str] = {}
        self.extra: dict[str, Any] = {}
        self.cut_after: int | None = None
        self.redirect = ""
        self.on_file: Callable[[], None] = lambda: None
        self.seen: list[tuple[str, dict[str, str]]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                outer.seen.append((self.path, dict(self.headers.items())))
                outer._serve(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def publish(self, name: str, data: bytes) -> None:
        self.files[name] = data
        self.sums[name] = hashlib.sha256(data).hexdigest()

    def _serve(self, to: BaseHTTPRequestHandler) -> None:
        def send(code: int, data: bytes, headers: dict[str, str] | None = None) -> None:
            to.send_response(code)
            to.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                to.send_header(key, value)
            to.end_headers()
            to.wfile.write(data)

        sums = "".join(f"{digest}  {name}\n" for name, digest in self.sums.items()).encode()
        if to.path in (f"/repos/{updates.REPO}/releases/latest", f"/repos/{updates.REPO}/releases/tags/{self.tag}"):
            if self.answer != 200:
                send(self.answer, b"{}", self.headers)
                return
            assets = [{"name": n, "size": len(d)} for n, d in {**self.files, "SHA256SUMS.txt": sums}.items()]
            body = f"- Something new.\n{updates.END_OF_NEWS}\nTechnical part."
            send(200, json.dumps({"tag_name": self.tag, "body": body, "assets": assets, **self.extra}).encode())
            return
        name = to.path.removeprefix(f"/{updates.REPO}/releases/download/{self.tag}/")
        if name == "SHA256SUMS.txt":
            send(200, sums)
        elif name in self.files:
            self.on_file()
            if self.redirect:
                send(302, b"", {"Location": self.redirect})
                return
            data = self.files[name]
            to.send_response(200)
            to.send_header("Content-Length", str(len(data)))
            to.end_headers()
            to.wfile.write(data if self.cut_after is None else data[: self.cut_after])
        else:
            send(404, b"")


class _UpdateCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.settings = self.tmp / "settings"
        self.settings.mkdir()
        self.github = _GitHub()
        self.addCleanup(self.github.close)
        env = {"ALLY_COMPANION_CONFIG_DIR": str(self.settings), "ALLY_COMPANION_UPDATE_SERVER": self.github.url}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def folder_install(self, *, broken: bool = False) -> Install:
        """An app folder as someone unpacked it, and a newer release of it."""
        root = self.tmp / "Ally Companion folder"
        _write(root, _app_files(__version__))
        (root / "my notes.txt").write_text("mine", encoding="utf-8")
        new = _app_files(NEW, broken=broken)
        self.github.publish(updates.SOURCE_ASSET, _zip({ZIP_PREFIX + k: v for k, v in new.items()}))
        return updates.find_install(root / "src" / "ally_companion")


class CheckingTests(_UpdateCase):
    def test_versions_are_compared_by_number_and_test_versions_come_first(self) -> None:
        order = ["0.1.0", "1.0.0", "1.0.9", "1.0.10", "1.1.0.dev1", "1.1.0.dev2", "1.1.0", "2.0.0"]
        for older, newer in itertools.pairwise(order):
            self.assertTrue(updates.is_newer(newer, older), (newer, older))
            self.assertFalse(updates.is_newer(older, newer), (newer, older))
        for odd in ("", "latest", "1.0", "1.0.0-rc1", "1.0.0; rm", None):
            self.assertFalse(updates.is_newer(odd, "0.0.1"))  # type: ignore[arg-type]

    def test_a_newer_version_is_found_with_its_news_in_plain_words(self) -> None:
        self.github.publish(updates.SOURCE_ASSET, b"x")
        updates.check_now()
        now = updates.status()
        self.assertEqual((now["newest"], now["available"], now["news"]), (NEW, True, "- Something new."))

    def test_the_same_or_an_older_release_is_not_offered(self) -> None:
        for version in (__version__, "0.0.1"):
            self.github.tag = f"v{version}"
            updates.check_now()
            self.assertFalse(updates.status()["available"])
            with self.assertRaisesRegex(UpdateError, "already have the newest"):
                updates.prepare(self.folder_install())

    def test_no_release_yet_and_unfinished_releases_are_not_offered(self) -> None:
        self.github.answer = 404
        updates.check_now()
        self.assertEqual((updates.status()["newest"], updates.status()["available"]), ("", False))
        self.github.answer = 200
        for extra in ({"draft": True}, {"prerelease": True}, {"tag_name": "nightly"}, {"tag_name": "v99.0.0.dev1"}):
            self.github.extra = extra
            self.assertIsNone(updates.newest_release(), extra)

    def test_too_many_requests_says_when_to_try_again(self) -> None:
        self.github.answer, self.github.headers = 403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 600)}
        with self.assertRaisesRegex(UpdateError, r"too many requests.*after \d\d:\d\d"):
            updates.check_now()
        self.github.answer, self.github.headers = 429, {}
        with self.assertRaisesRegex(UpdateError, "Try again in an hour"):
            updates.check_now()

    def test_without_internet_it_says_so_and_a_quiet_check_says_nothing(self) -> None:
        self.github.close()
        with self.assertRaisesRegex(UpdateError, "Check your internet connection"):
            updates.check_now()
        updates.check_now(quiet=True)
        self.github = _GitHub()  # for the clean-up

    def test_a_failed_check_keeps_what_was_known(self) -> None:
        updates.check_now()
        self.github.answer = 500
        updates.check_now(quiet=True)
        self.assertEqual(updates.status()["newest"], NEW)

    def test_quiet_checks_are_a_day_apart_even_when_they_fail(self) -> None:
        self.assertTrue(updates.check_is_due())
        self.github.answer = 500
        updates.check_now(quiet=True)
        self.assertFalse(updates.check_is_due())
        self.assertTrue(updates.check_is_due(time.time() + 24 * 3600 + 5))
        self.assertTrue(updates.check_is_due(time.time() - 3600), "a clock that was set back")

    def test_github_learns_nothing_about_the_person_or_the_version(self) -> None:
        updates.check_now()
        path, headers = self.github.seen[0]
        self.assertEqual(path, f"/repos/{updates.REPO}/releases/latest")
        self.assertEqual({k.lower() for k in headers}, {"accept-encoding", "host", "user-agent", "accept", "connection"})
        self.assertEqual(headers["User-Agent"], "Ally-Companion")

    def test_only_github_over_https_is_contacted(self) -> None:
        with mock.patch.dict(os.environ, {"ALLY_COMPANION_UPDATE_SERVER": "http://192.0.2.1:80"}):
            self.assertEqual(updates._test_server(), "")
            self.assertTrue(updates._allowed(f"https://github.com/{updates.REPO}/releases"))
            self.assertTrue(updates._allowed("https://release-assets.githubusercontent.com/x"))
            for bad in ("http://github.com/x", "https://github.com.example.com/x", "https://evilgithubusercontent.com/", "file:///etc/hosts"):
                self.assertFalse(updates._allowed(bad), bad)


def _signed_statement(
    sha256: str, workflow: str, *, issuer: str = build_proof.ISSUER, predicate: str = "https://slsa.dev/provenance/v1"
) -> tuple[str, str]:
    """Make a statement the way GitHub does, with an authority of our own. Returns the statement and the authority."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    ca_key, leaf_key = ec.generate_private_key(ec.SECP384R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sigstore-intermediate")])
    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)

    def cert(subject: x509.Name, key: Any) -> x509.CertificateBuilder:
        return (
            x509.CertificateBuilder().subject_name(subject).issuer_name(ca_name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(start)
            .not_valid_after(start + datetime.timedelta(minutes=10))
        )

    raw = [
        base64.b64encode(made.public_bytes(serialization.Encoding.DER)).decode()
        for made in (
            cert(ca_name, ca_key).sign(ca_key, hashes.SHA384()),
            cert(x509.Name([]), leaf_key)
            .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(workflow)]), critical=True)
            .add_extension(
                x509.UnrecognizedExtension(
                    x509.ObjectIdentifier("1.3.6.1.4.1.57264.1.8"), bytes([12, len(issuer)]) + issuer.encode()
                ),
                critical=False,
            )
            .sign(ca_key, hashes.SHA384()),
        )
    ]
    payload = json.dumps({"predicateType": predicate, "subject": [{"name": "x", "digest": {"sha256": sha256}}]}).encode()
    kind = b"application/vnd.in-toto+json"
    signature = leaf_key.sign(b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(payload), payload), ec.ECDSA(hashes.SHA256()))
    return json.dumps({
        "verificationMaterial": {"certificate": {"rawBytes": raw[1]}},
        "dsseEnvelope": {
            "payloadType": kind.decode(), "payload": base64.b64encode(payload).decode(),
            "signatures": [{"sig": base64.b64encode(signature).decode()}],
        },
    }), raw[0]


@unittest.skipUnless(build_proof.can_check(), "needs the part that checks signatures")
class BuildProofTests(_UpdateCase):
    WORKFLOW = f"https://github.com/{updates.REPO}/.github/workflows/release.yml@refs/tags/v{NEW}"

    def test_only_our_own_workflow_for_this_version_and_this_file_counts(self) -> None:
        good = "a" * 64
        proof, authority = _signed_statement(good, self.WORKFLOW)

        def check(text: str = proof, **changes: str) -> bool:
            return build_proof.is_built_by(text, **{"sha256": good, "workflow": self.WORKFLOW, "authority": authority, **changes})

        self.assertTrue(check())
        self.assertTrue(check("{}\nnot json\n" + proof))
        self.assertFalse(check(sha256="b" * 64))
        self.assertFalse(check(workflow=self.WORKFLOW.replace(NEW, "99.0.0")))
        self.assertFalse(check(authority=build_proof.AUTHORITY), "signed by someone else")
        self.assertFalse(check(authority=_signed_statement(good, self.WORKFLOW)[1]), "same name, other key")
        edited = json.loads(proof)
        payload = base64.b64decode(edited["dsseEnvelope"]["payload"]).replace(b"a" * 64, b"b" * 64)
        edited["dsseEnvelope"]["payload"] = base64.b64encode(payload).decode()
        self.assertFalse(check(json.dumps(edited), sha256="b" * 64))
        for changes in ({"issuer": "https://example.com"}, {"predicate": "https://example.com/other"}):
            other, other_authority = _signed_statement(good, self.WORKFLOW, **changes)
            self.assertFalse(check(other, authority=other_authority), changes)
        for text in ("", "[]", "null", '{"dsseEnvelope": {}}'):
            self.assertFalse(check(text))

    def test_an_update_with_a_wrong_or_missing_proof_is_refused(self) -> None:
        install = self.folder_install()
        digest = self.github.sums[updates.SOURCE_ASSET]
        proof, authority = _signed_statement(digest, self.WORKFLOW)
        self.github.files[updates.PROOF_ASSET] = _signed_statement("b" * 64, self.WORKFLOW)[0].encode()
        with self.assertRaisesRegex(UpdateError, "could not prove"):
            updates.prepare(install)
        self.assertFalse(install.work_dir.exists())
        self.github.files[updates.PROOF_ASSET] = proof.encode()
        with mock.patch.object(build_proof.is_built_by, "__kwdefaults__", {"authority": authority}):
            self.assertEqual(updates.prepare(install)["version"], NEW)
        with mock.patch.object(updates, "_test_server", return_value=""), self.assertRaisesRegex(UpdateError, "no proof"):
            updates._check_build_proof({"version": NEW, "files": {}}, digest)


class ReleaseNotesTests(unittest.TestCase):
    def test_every_release_starts_with_what_is_new_and_the_app_stops_there(self) -> None:
        workflow = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn('packaging/changes.py "$GITHUB_REF_NAME"', workflow)
        script = str(REPO_ROOT / "packaging" / "changes.py")
        out = subprocess.run([sys.executable, script, "v1.0.0"], capture_output=True, text=True, check=True).stdout
        self.assertTrue(out.rstrip().endswith(updates.END_OF_NEWS))
        self.assertIn("first public version", out)
        self.assertNotEqual(subprocess.run([sys.executable, script, "v98.0.0"], capture_output=True, check=False).returncode, 0)


class FindingTheInstallTests(_UpdateCase):
    def test_every_way_the_app_is_installed(self) -> None:
        def pkg(root: Path) -> Path:
            _write(root, {"src/ally_companion/__init__.py": b"", "launchers/x": b""})
            return root / "src" / "ally_companion"

        exe = self.tmp / "win" / "AllyCompanion.exe"
        _write(exe.parent, {exe.name: b""})
        self.assertEqual(updates.find_install(frozen_exe=exe).kind, "windows_portable")
        _write(exe.parent, {"unins000.exe": b""})
        self.assertEqual(updates.find_install(frozen_exe=exe).asset, updates.INSTALLER_ASSET)

        with mock.patch.object(updates, "_installed_for_everyone", return_value=True):
            self.assertIn("everyone", updates.find_install(frozen_exe=exe).problem)

        app = self.tmp / "Apps" / "Ally Companion.app"
        mac = updates.find_install(pkg(app / "Contents" / "Resources" / "app"))
        self.assertEqual((mac.kind, mac.root, mac.work_dir.parent), ("mac_app", app, app.parent))
        self.assertEqual(updates.find_install(pkg(self.tmp / "plain")).kind, "folder")
        _write(self.tmp / "hand", {"installed_version.json": b"{}"})
        self.assertEqual(updates.find_install(pkg(self.tmp / "hand")).kind, "handheld")
        (self.tmp / "dev" / ".git").mkdir(parents=True)
        dev = updates.find_install(pkg(self.tmp / "dev"))
        self.assertEqual((dev.kind, bool(dev.problem)), ("other", True))
        self.assertIn("another way", updates.find_install(self.tmp / "site-packages" / "ally_companion").problem)

    def test_an_app_opened_from_the_downloads_folder_is_moved_first(self) -> None:
        payload = self.tmp / "AppTranslocation" / "X" / "d" / "Ally Companion.app" / "Contents" / "Resources" / "app"
        self.assertIn("Applications folder", updates.find_install(payload / "src" / "ally_companion").problem)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs Unix folder rights")
    def test_a_folder_that_may_not_be_changed_says_so_before_downloading(self) -> None:
        install = self.folder_install()
        install.root.chmod(0o500)
        self.addCleanup(install.root.chmod, 0o700)
        locked = updates.find_install(install.root / "src" / "ally_companion")
        self.assertIn("not allowed to change", locked.problem)
        self.assertFalse(updates.status(locked)["can_update"])
        with self.assertRaisesRegex(UpdateError, "not allowed"):
            updates.prepare(locked)
        self.assertEqual(self.github.seen, [])


class PreparingTests(_UpdateCase):
    def _refused(self, install: Install, words: str, **kwargs: Any) -> None:
        before = _tree(install.root)
        with self.assertRaisesRegex(UpdateError, words):
            updates.prepare(install, **kwargs)
        self.assertEqual(_tree(install.root), before, "the version in use was touched")
        self.assertFalse(install.work_dir.exists(), "something was left behind")

    def test_a_folder_copy_is_laid_ready_without_touching_the_one_in_use(self) -> None:
        install = self.folder_install()
        before = _tree(install.root)
        said: list[dict[str, Any]] = []
        ready = updates.prepare(install, say=lambda **now: said.append(now))
        self.assertEqual(ready["version"], NEW)
        self.assertEqual({k: v for k, v in _tree(install.root).items() if not k.startswith(".ally")}, before)
        self.assertEqual(updates.version_in(install.work_dir / "new" / "src" / "ally_companion"), NEW)
        self.assertEqual(said[-2]["bytes_done"], len(self.github.files[updates.SOURCE_ASSET]))

    def test_a_download_that_is_not_what_was_published_is_refused(self) -> None:
        install = self.folder_install()
        self.github.sums[updates.SOURCE_ASSET] = "0" * 64
        self._refused(install, "damaged or is not the file")
        del self.github.sums[updates.SOURCE_ASSET]
        self._refused(install, "no way to check")

    def test_a_cut_download_changes_nothing_and_trying_again_works(self) -> None:
        install = self.folder_install()
        for cut in (0, 10, len(self.github.files[updates.SOURCE_ASSET]) - 1):
            self.github.cut_after = cut
            self._refused(install, "connection was lost|did not arrive complete")
        self.github.cut_after = None
        self.assertEqual(updates.prepare(install)["version"], NEW)

    def test_a_second_window_cannot_start_over_in_the_middle(self) -> None:
        install = self.folder_install()
        refused: list[str] = []

        def again() -> None:
            self.github.on_file = lambda: None
            with self.assertRaises(UpdateError) as caught:
                updates.prepare(install)
            refused.append(str(caught.exception))

        self.github.on_file = again
        self.assertEqual(updates.prepare(install)["version"], NEW)
        self.assertIn("already being installed", refused[0])

    def test_an_app_that_was_closed_during_the_download_clears_up_at_the_next_start(self) -> None:
        install = self.folder_install()
        before = _tree(install.root)
        updates.prepare(install)  # laid ready, and then the app ended
        plan = install.work_dir / "plan.json"
        plan.write_text(json.dumps({**json.loads(plan.read_text(encoding="utf-8")), "helper_pid": 0}), encoding="utf-8")
        with mock.patch.object(update_helper, "find_install", return_value=install):
            update_helper.note_starting()
        self.assertTrue(update_helper._wait(lambda: not list(install.root.glob(".ally*")), 10))
        self.assertEqual(_tree(install.root), before)

    def test_stop_during_the_download(self) -> None:
        install = self.folder_install()

        def stop() -> None:
            if any(updates.SOURCE_ASSET in path for path, _ in self.github.seen):
                raise JobCancelledError("Stopped.")

        before = _tree(install.root)
        with self.assertRaises(JobCancelledError):
            updates.prepare(install, stop=stop)
        self.assertEqual(_tree(install.root), before)

    def test_a_full_drive_is_noticed_first(self) -> None:
        install = self.folder_install()
        with mock.patch.object(updates.shutil, "disk_usage", return_value=mock.Mock(free=1000)):
            self._refused(install, "not enough free space")
        with mock.patch.object(updates.os, "fsync", side_effect=OSError(28, "No space left on device")):
            self._refused(install, "drive is full")

    def test_another_website_and_a_changed_release_are_refused(self) -> None:
        install = self.folder_install()
        self.github.redirect = "http://127.0.0.1:9/elsewhere"
        self._refused(install, "another website")
        self.github.redirect = ""
        self._refused(install, "came out in the meantime", accepted_version="99.0.0")

    def test_a_wrong_version_inside_or_a_file_outside_is_refused(self) -> None:
        install = self.folder_install()
        self.github.publish(updates.SOURCE_ASSET, _zip({ZIP_PREFIX + k: v for k, v in _app_files("0.0.1").items()}))
        self._refused(install, "not the version it should be")
        for name in ("../outside.txt", "/outside.txt", ZIP_PREFIX + "../../outside.txt", "C:/outside.txt", "other/file"):
            self.github.publish(updates.SOURCE_ASSET, _zip({name: b"x"}))
            self._refused(install, "does not belong")
        self.github.publish(updates.SOURCE_ASSET, b"not a zip")
        self._refused(install, "damaged")

    def test_a_release_without_a_file_for_this_computer(self) -> None:
        install = self.folder_install()
        del self.github.files[updates.SOURCE_ASSET]
        self._refused(install, "not ready to download")

    def test_the_portable_windows_folder(self) -> None:
        root = self.tmp / "portable"
        _write(root, {"AllyCompanion.exe": b"old", "_internal/base.dll": b"old"})
        version_file = f'__version__ = "{NEW}"\n'.encode()
        self.github.publish(
            updates.PORTABLE_ASSET,
            _zip({"AllyCompanion.exe": b"new", "_internal\\src\\ally_companion\\__init__.py": version_file}),
        )
        install = updates.find_install(frozen_exe=root / "AllyCompanion.exe")
        with mock.patch.object(updates, "_check_signature"):
            updates.prepare(install)
        self.assertEqual((install.work_dir / "new" / "AllyCompanion.exe").read_bytes(), b"new")

    def test_the_handheld_copy_is_the_one_a_computer_would_have_sent(self) -> None:
        from ally_companion.provisioning import build_clean_handheld_app_zip_bytes

        self.folder_install()
        hand = self.tmp / "hand"
        _write(hand, {**_app_files(__version__), "installed_version.json": b'{"mode": "local_handheld", "version": "0"}'})
        install = updates.find_install(hand / "src" / "ally_companion")
        updates.prepare(install)
        record = json.loads((install.work_dir / "new" / "installed_version.json").read_text(encoding="utf-8"))
        source = self.tmp / "released"
        _write(source, _app_files(NEW))
        expected = hashlib.sha256(build_clean_handheld_app_zip_bytes(source)).hexdigest()
        self.assertEqual((record["version"], record["mode"], record["bundle_sha256"]), (NEW, "local_handheld", expected))

    @unittest.skipUnless(sys.platform == "darwin", "Mac only")
    def test_a_mac_app_keeps_its_seal_and_a_changed_one_is_refused(self) -> None:
        released = self.tmp / "released"
        _write(released, _app_files(NEW))
        made = self.tmp / "made"
        build_macos_app_bundle(made, repo_root=released)
        packed = self.tmp / "app.zip"

        def pack() -> None:
            packed.unlink(missing_ok=True)
            subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(made / "Ally Companion.app"), str(packed)], check=True)
            self.github.publish(updates.MAC_ASSET, packed.read_bytes())

        pack()
        apps = self.tmp / "Applications"
        build_macos_app_bundle(apps, repo_root=REPO_ROOT)
        install = updates.find_install(apps / "Ally Companion.app" / "Contents" / "Resources" / "app" / "src" / "ally_companion")
        updates.prepare(install)
        launcher = install.work_dir / "new" / "Ally Companion.app" / "Contents" / "MacOS" / "AllyCompanionLauncher"
        self.assertTrue(os.access(launcher, os.X_OK))
        shutil.rmtree(install.work_dir)
        with (made / "Ally Companion.app" / "Contents" / "Resources" / "app" / "README.md").open("a") as fh:
            fh.write("changed")
        pack()
        self._refused(install, "changed by someone")


# What the new version does when it opens, without its window: it runs from the files that were put in place.
_wait_for_real = update_helper._wait  # also while a test replaces it
_OPEN = "from ally_companion import update_helper as h; import sys, time; h.note_starting(); {then}; time.sleep(60)"


class ReplacingTests(_UpdateCase):
    def setUp(self) -> None:
        super().setUp()
        # The real list of programs that Windows runs at sign-in is not for tests.
        patcher = mock.patch.object(update_helper, "_set_run_once")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _open(self, then: str) -> Callable[[str, Path], subprocess.Popen[bytes]]:
        def start(_kind: str, root: Path) -> subprocess.Popen[bytes]:
            self.opened.append(updates.version_in(root / "src" / "ally_companion"))
            env = {**update_helper._clean_env(), "PYTHONPATH": str(root / "src")}
            code = _OPEN.format(then=then)
            proc = subprocess.Popen([sys.executable, "-c", code], cwd=root, env=env, stderr=subprocess.DEVNULL)
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            self.running.append(proc)
            return proc

        self.opened: list[str] = []
        self.running: list[subprocess.Popen[bytes]] = []
        return start

    def _ready(self, *, broken: bool = False, app_pid: int = 0) -> tuple[Install, Path]:
        install = self.folder_install(broken=broken)
        (self.settings / "config.json").write_text('{"host": "192.0.2.7"}', encoding="utf-8")
        self.before = _tree(install.root)
        updates.prepare(install)
        plan = install.work_dir / "plan.json"
        plan.write_text(json.dumps({
            "kind": install.kind, "root": str(install.root), "old": __version__, "new": NEW,
            "app_pid": app_pid, "helper_pid": 0, "state": "ready", "at": time.time(),
        }), encoding="utf-8")
        return install, plan

    def _close_opened(self) -> None:
        for proc in self.running:
            proc.kill()
            proc.wait()

    def _now(self, install: Install) -> dict[str, str]:
        return {k: v for k, v in _tree(install.root).items() if not k.startswith(updates.WORK_DIR_NAME)}

    def test_an_update_goes_through_and_keeps_everything_else(self) -> None:
        install, plan = self._ready()
        # The helper is this test's own process, so the new version cannot clear up before it is over.
        self.assertEqual(update_helper.finish_update(plan, open_it=self._open("h.confirm_started()"), start_seconds=60), 0)
        self.assertEqual(self.opened, [NEW])
        self.assertEqual((install.root / "my notes.txt").read_text(encoding="utf-8"), "mine")
        self.assertEqual(json.loads((self.settings / "config.json").read_text(encoding="utf-8"))["host"], "192.0.2.7")
        result = updates.status()["last_result"]
        self.assertEqual((result["ok"], result["from"], result["to"]), (True, __version__, NEW))

    def test_a_version_that_does_not_start_is_taken_back(self) -> None:
        install, plan = self._ready(broken=True)
        self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass"), start_seconds=60), 1)
        self.assertEqual(self.opened, [NEW, __version__])
        self.assertEqual(self._now(install), self.before)
        self.assertRegex(updates.status()["last_result"]["message"], "did not start properly, so version .* was put back")

    def test_an_app_that_never_shows_up_is_given_up_long_before_the_time_limit(self) -> None:
        # Like "open" on a Mac, which says all is well, and like Windows' message that a program could not start.
        for code in ("pass", "import time; time.sleep(50)"):
            install, plan = self._ready()
            opened: list[subprocess.Popen[bytes]] = []

            def nothing(
                _kind: str, root: Path, code: str = code, opened: list[subprocess.Popen[bytes]] = opened
            ) -> subprocess.Popen[bytes]:
                opened.append(subprocess.Popen([sys.executable, "-c", code], cwd=root))
                self.addCleanup(opened[-1].wait)
                self.addCleanup(opened[-1].kill)
                return opened[-1]

            began = time.monotonic()
            with mock.patch.multiple(update_helper, FIRST_SIGN_SECONDS=1, STUCK_SECONDS=1):
                self.assertEqual(update_helper.finish_update(plan, open_it=nothing, start_seconds=60), 1)
            self.assertLess(time.monotonic() - began, 20)
            self.assertIsNotNone(opened[0].poll())
            self.assertEqual(self._now(install), self.before)
            for proc in opened:
                proc.kill()
                proc.wait()
            shutil.rmtree(install.root)

    def test_a_version_that_never_shows_its_page_is_closed_and_taken_back(self) -> None:
        install, plan = self._ready()
        change = f"open({str(self.settings / 'config.json')!r}, 'w').write('{{}}')"
        opener = self._open("pass")
        opens = [self._open(change), opener]
        self.opened = []
        started: list[subprocess.Popen[bytes]] = []

        def start(kind: str, root: Path) -> subprocess.Popen[bytes]:
            # Only the new version damages the settings. The old one, opened again after it, does not.
            started.append(opens[len(started)](kind, root))
            return started[-1]

        self.assertEqual(update_helper.finish_update(plan, open_it=start, start_seconds=4), 1)
        self.assertIsNotNone(started[0].poll(), "the version that failed is still running")
        self.assertEqual(self.opened, [NEW, __version__])
        self.assertEqual(self._now(install), self.before)
        self.assertEqual(json.loads((self.settings / "config.json").read_text(encoding="utf-8"))["host"], "192.0.2.7")

    def test_nothing_is_replaced_while_the_app_is_still_open(self) -> None:
        install, plan = self._ready(app_pid=os.getpid())
        self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass"), close_seconds=0.3), 1)
        self.assertEqual((self.opened, self._now(install)), ([], self.before))
        self.assertIn("did not close", updates.status()["last_result"]["message"])

    def test_a_file_that_cannot_be_replaced_brings_the_old_version_back(self) -> None:
        real = update_helper._move
        for fail_at in range(1, 8):
            with self.subTest(fail_at=fail_at):
                install, plan = self._ready()
                count = 0

                def move(source: Path, target: Path, seconds: float = 0) -> None:
                    nonlocal count
                    count += 1
                    if count == fail_at:  # noqa: B023
                        raise PermissionError(13, "in use", str(source))
                    real(source, target, seconds)

                with mock.patch.object(update_helper, "_move", side_effect=move):
                    self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass")), 1)
                self.assertEqual(self.opened, [__version__])
                self.assertEqual(self._now(install), self.before)
                self._close_opened()
                shutil.rmtree(install.root)

    def _replace_part_of_it(self, install: Install, *, with_code: bool) -> None:
        """Leave the files as a power cut would: some new, some old, and maybe one that is nowhere."""
        work, parts = install.work_dir, update_helper._parts(install.work_dir / "new")
        code = parts.index(Path("src/ally_companion"))
        for part in parts if with_code else parts[:code]:
            (work / "previous" / part).parent.mkdir(parents=True, exist_ok=True)
            (install.root / part).rename(work / "previous" / part)
            if part.name != "docs" or not with_code:
                (work / "new" / part).rename(install.root / part)
        plan = json.loads((work / "plan.json").read_text(encoding="utf-8"))
        (work / "plan.json").write_text(json.dumps({**plan, "state": "replacing"}), encoding="utf-8")

    def test_the_next_sign_in_undoes_a_cut_off_replacement_even_when_the_app_cannot_start(self) -> None:
        for with_code in (False, True):
            with self.subTest(with_code=with_code):
                install, plan = self._ready()
                self._replace_part_of_it(install, with_code=with_code)
                self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass")), 1)
                self.assertEqual((self.opened, self._now(install)), ([__version__], self.before))
                self.assertIn("was interrupted", updates.status()["last_result"]["message"])
                self._close_opened()
                shutil.rmtree(install.root)

    def test_a_version_installed_by_hand_after_a_cut_off_update_is_left_alone(self) -> None:
        install, plan = self._ready()
        self._replace_part_of_it(install, with_code=True)
        _write(install.root, _app_files("99.2.0"))
        by_hand = self._now(install)
        self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass")), 0)
        self.assertEqual((self.opened, self._now(install)), ([], by_hand))
        plan.write_text(json.dumps({**json.loads(plan.read_text(encoding="utf-8")), "state": "replacing", "helper_pid": 0}), encoding="utf-8")
        with mock.patch.object(update_helper, "__version__", "99.2.0"):
            update_helper._clear_up(install)
        self.assertEqual(self._now(install), by_hand)
        self.assertFalse(install.work_dir.exists())

    def test_windows_watches_over_it_until_the_new_version_has_shown_its_page(self) -> None:
        _install, plan = self._ready()
        asked: list[Any] = []
        opener = self._open("h.confirm_started()")

        def start(kind: str, root: Path) -> subprocess.Popen[bytes]:
            asked.append("opened")
            return opener(kind, root)

        with mock.patch.object(update_helper, "_set_run_once", side_effect=asked.append):
            update_helper.finish_update(plan, open_it=start, start_seconds=60)
        self.assertEqual([a if a in (None, "opened") else a[-1] for a in asked], [update_helper.HELPER_ARGUMENT, "opened", None])

    def test_windows_goes_on_watching_when_the_old_version_could_not_be_put_back(self) -> None:
        install, plan = self._ready(broken=True)
        asked: list[Any] = []
        with (
            mock.patch.object(update_helper, "_set_run_once", side_effect=asked.append),
            mock.patch.object(update_helper._Replacement, "put_old_back", side_effect=PermissionError(13, "in use")),
        ):
            self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass"), start_seconds=60), 1)
        self.assertNotIn(None, asked)
        self.assertEqual(json.loads(plan.read_text(encoding="utf-8"))["state"], "replacing")
        kept = _tree(install.work_dir / "previous")
        with (
            mock.patch.object(update_helper, "work_is_in_use", return_value=False),
            self.assertRaisesRegex(UpdateError, "still being tidied up"),
        ):
            updates.prepare(install)
        self.assertEqual(_tree(install.work_dir / "previous"), kept)

    def test_the_command_for_windows_fits_its_limit_of_260_characters(self) -> None:
        user = "\\".join(["C:", "Users", "x" * 20])  # the longest name Windows allows
        work = Path(user + r"\AppData\Local\AllyCompanion\app\.ally-companion-update")
        python = user + r"\AppData\Local\Programs\Python\Python312\pythonw.exe"
        with mock.patch.object(update_helper, "_python", return_value=python):
            self.assertLess(len(subprocess.list2cmdline(update_helper._helper_command(work))), 260)
        with mock.patch.object(update_helper.sys, "frozen", True, create=True):
            self.assertLess(len(subprocess.list2cmdline(update_helper._helper_command(work))), 260)

    def _restarted_while_the_new_version_was_opening(self, *, broken: bool) -> tuple[Install, Path]:
        install, plan = self._ready(broken=broken)
        with mock.patch.object(update_helper, "_opens_well", side_effect=SystemExit), self.assertRaises(SystemExit):
            update_helper.finish_update(plan, open_it=self._open("pass"))
        self.assertEqual(json.loads(plan.read_text(encoding="utf-8"))["state"], "starting")
        before_the_restart = json.dumps({"pid": os.getpid()})
        (install.work_dir / "started.json").write_text(before_the_restart, encoding="utf-8")
        return install, plan

    def test_a_restart_before_the_new_version_was_seen_gives_it_one_more_chance(self) -> None:
        install, plan = self._restarted_while_the_new_version_was_opening(broken=False)
        opener = self._open("h.confirm_started()")
        self.assertEqual(update_helper.finish_update(plan, open_it=opener, start_seconds=60), 0)
        self.assertEqual(self.opened, [NEW])
        self._close_opened()
        shutil.rmtree(install.root)
        install, plan = self._restarted_while_the_new_version_was_opening(broken=True)
        (self.settings / "config.json").write_text('{"host": "changed"}', encoding="utf-8")
        self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass"), start_seconds=60), 1)
        self.assertEqual((self.opened, self._now(install)), ([NEW, __version__], self.before))
        self.assertIn("192.0.2.7", (self.settings / "config.json").read_text(encoding="utf-8"))
        self.assertIn("changed", (self.settings / "config.json.before-going-back").read_text(encoding="utf-8"))

    def test_the_new_version_does_not_tidy_up_while_the_helper_of_the_sign_in_waits_for_it(self) -> None:
        install, plan = self._restarted_while_the_new_version_was_opening(broken=False)
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait()
        for name in ("plan.json", "going-back.json"):  # as after a real restart, much later
            old = json.loads((install.work_dir / name).read_text(encoding="utf-8"))
            (install.work_dir / name).write_text(json.dumps({**old, "helper_pid": ended.pid, "at": time.time() - 90000}), encoding="utf-8")
        opener, seen = self._open("h.confirm_started()"), []

        def start(kind: str, root: Path) -> subprocess.Popen[bytes]:
            seen.append(update_helper.work_is_in_use(install.work_dir))
            going_back = json.loads((install.work_dir / "going-back.json").read_text(encoding="utf-8"))
            seen.append(going_back["helper_pid"] == os.getpid())
            return opener(kind, root)

        self.assertEqual(update_helper.finish_update(plan, open_it=start, start_seconds=60), 0)
        self.assertEqual((seen, self.opened), ([True, True], [NEW]))

    def test_windows_is_asked_again_before_anything_else_after_a_restart(self) -> None:
        _install, plan = self._restarted_while_the_new_version_was_opening(broken=False)
        order: list[str] = []
        with (
            mock.patch.object(update_helper, "_set_run_once", side_effect=lambda c: order.append("asked" if c else "over")),
            mock.patch.object(update_helper, "_hold_other_tasks", side_effect=lambda _s: order.append("waited")),
        ):
            update_helper.finish_update(plan, open_it=self._open("h.confirm_started()"), start_seconds=60)
        self.assertEqual(order, ["asked", "waited", "over"])

    def test_an_update_that_was_over_is_not_done_again_at_the_next_sign_in(self) -> None:
        for broken in (False, True):
            with self.subTest(broken=broken):
                install, plan = self._ready(broken=broken)
                opener = self._open("h.confirm_started()")
                update_helper.finish_update(plan, open_it=opener, start_seconds=60)
                self._close_opened()
                after, self.opened = self._now(install), []
                with mock.patch.object(update_helper, "_set_run_once") as asked:
                    self.assertEqual(update_helper.finish_update(plan, open_it=opener, start_seconds=60), 0)
                asked.assert_called_once_with(None)
                self.assertEqual((self.opened, self._now(install)), ([], after))
                shutil.rmtree(install.root)

    def test_going_back_leaves_program_files_that_this_run_did_not_replace(self) -> None:
        root, work = self.tmp / "Installed", self.tmp / "Installed" / updates.WORK_DIR_NAME
        _write(root, {"AllyCompanion.exe": b"good", "_internal/a.dll": b"good"})
        _write(work, {"previous/AllyCompanion.exe": b"older", "previous/_internal/a.dll": b"older"})
        plan = {"kind": "windows_installer", "root": str(root), "old": __version__, "new": NEW}
        replacement = update_helper._Replacement(plan, work)
        with mock.patch.object(update_helper, "_set_listed_version"):
            with self.assertRaises(OSError):
                replacement.put_new_in()
            replacement.put_old_back()
        self.assertEqual((root / "AllyCompanion.exe").read_bytes(), b"good")
        self.assertEqual((root / "_internal/a.dll").read_bytes(), b"good")

    def test_a_damaged_copy_of_the_settings_never_replaces_good_ones(self) -> None:
        for damaged in (b"", bytes(200), b"[]"):
            with self.subTest(damaged=damaged[:4]):
                install, plan = self._restarted_while_the_new_version_was_opening(broken=True)
                (install.work_dir / "settings-before.json").write_bytes(damaged)
                self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass"), start_seconds=60), 1)
                self.assertIn("192.0.2.7", (self.settings / "config.json").read_text(encoding="utf-8"))
                self._close_opened()
                shutil.rmtree(install.root)

    def test_nothing_is_replaced_while_another_window_is_open(self) -> None:
        install, plan = self._ready()
        code = "import time; from ally_companion import update_helper as h; h.note_open_window(); print('open', flush=True); time.sleep(60)"
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
        window = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE)
        self.addCleanup(window.wait)
        self.addCleanup(window.kill)
        assert window.stdout is not None
        self.addCleanup(window.stdout.close)
        window.stdout.readline()
        self.assertTrue(update_helper.other_windows())
        with self.assertRaisesRegex(UpdateError, "open in another window"):
            update_helper.refuse_when_open_twice(install)
        self.assertEqual(update_helper.finish_update(plan, open_it=self._open("pass")), 1)
        self.assertEqual((self.opened, self._now(install)), ([__version__], self.before))
        window.kill()
        window.wait()
        with mock.patch.dict(update_helper._my_windows, clear=True):
            update_helper.note_open_window()
            mine = dict(update_helper._my_windows)
            update_helper.refuse_when_open_twice(install)  # its own window does not count, nor does one that crashed
            self.assertEqual([str(p) for p in (self.settings / "open-windows").iterdir()], list(mine))
            for fd in mine.values():
                os.close(fd)

    def test_the_old_version_stays_until_the_new_one_has_shown_its_page(self) -> None:
        """Also when going back failed, or the helper ended before it could write down that it opens the new version."""
        install, _plan = self._ready()
        self._replace_part_of_it(install, with_code=True)
        kept = _tree(install.work_dir / "previous")
        with (
            mock.patch.object(update_helper, "__version__", NEW),
            mock.patch.object(update_helper, "find_install", return_value=install),
        ):
            update_helper.note_starting()
            time.sleep(1)
            self.assertEqual(_tree(install.work_dir / "previous"), kept)
            update_helper.confirm_started()
            self.assertTrue(update_helper._wait(lambda: not install.work_dir.exists(), 20))

    def test_a_full_drive_does_not_stop_going_back(self) -> None:
        full = OSError(28, "No space left on device")
        real_write, real_move = update_helper.write_json_atomic, update_helper._move
        for when in ("while replacing", "while starting"):
            with self.subTest(when):
                install, plan = self._ready(broken=when == "while starting")
                drive = {"moves": 0, "full": False}

                def move(source: Path, target: Path, seconds: float = 0, *, when: str = when, drive: dict[str, Any] = drive) -> None:
                    drive["moves"] += 1
                    if when == "while replacing" and drive["moves"] == 6:
                        drive["full"] = True
                        raise full
                    real_move(source, target, seconds)

                def write(path: Path, data: Any, *, drive: dict[str, Any] = drive, **more: Any) -> Any:
                    if drive["full"]:
                        raise full
                    return real_write(path, data, **more)

                opener = self._open("pass")

                def start(kind: str, root: Path, opener: Any = opener, drive: dict[str, Any] = drive) -> subprocess.Popen[bytes]:
                    drive["full"] = True
                    return opener(kind, root)

                with (
                    mock.patch.object(update_helper, "_move", side_effect=move),
                    mock.patch.object(update_helper, "write_json_atomic", side_effect=write),
                    mock.patch.object(update_helper, "save_result", side_effect=full),
                ):
                    self.assertEqual(update_helper.finish_update(plan, open_it=start, start_seconds=60), 1)
                self.assertEqual(self.opened[-1], __version__)
                self.assertEqual(self._now(install), self.before)
                self._close_opened()
                shutil.rmtree(install.root)

    def test_settings_that_cannot_be_put_back_stay_whole_and_come_back_later(self) -> None:
        install, plan = self._ready()
        config = self.settings / "config.json"
        changed = json.dumps({"host": "changed", "more": "x" * 9000})
        opener = self._open(f"open({str(config)!r}, 'w').write({changed!r}); raise SystemExit(3)")
        real = update_helper.write_bytes_atomic

        def write(path: Path, data: bytes) -> Path:
            if path.parent == self.settings:
                raise OSError(28, "No space left on device")
            return real(path, data)

        with mock.patch.object(update_helper, "write_bytes_atomic", side_effect=write):
            self.assertEqual(update_helper.finish_update(plan, open_it=opener, start_seconds=60), 1)
        self.assertIn('"changed"', config.read_text(encoding="utf-8"))
        json.loads(config.read_text(encoding="utf-8"))
        self.assertIn("Your earlier settings could not be put back yet", updates.status()["last_result"]["message"])
        self._close_opened()
        plan.write_text(json.dumps({**json.loads(plan.read_text(encoding="utf-8")), "helper_pid": 0}), encoding="utf-8")
        update_helper._clear_up(install)
        self.assertIn("192.0.2.7", config.read_text(encoding="utf-8"))
        self.assertEqual(self._now(install), self.before)
        self.assertFalse(install.work_dir.exists())

    def test_files_a_person_added_inside_the_apps_folders_are_kept(self) -> None:
        install, plan = self._ready()
        mine = {"docs/my own.txt": b"mine", "docs/sub/more.txt": b"more", "launchers/mine.cmd": b"x"}
        _write(install.root, mine)
        self.assertEqual(update_helper.finish_update(plan, open_it=self._open("h.confirm_started()"), start_seconds=60), 0)
        self._close_opened()
        plan.write_text(json.dumps({**json.loads(plan.read_text(encoding="utf-8")), "helper_pid": 0}), encoding="utf-8")
        with mock.patch.object(update_helper, "__version__", NEW):
            update_helper._clear_up(install)
        self.assertFalse(install.work_dir.exists())
        for name, data in mine.items():
            self.assertEqual((install.root / name).read_bytes(), data)
        self.assertEqual(updates.version_in(install.root / "src" / "ally_companion"), NEW)

    def test_an_old_version_is_removed_even_when_the_app_was_closed_too_early(self) -> None:
        install = self.folder_install()
        before = _tree(install.root)
        rest = install.work_dir.with_name(f"{updates.WORK_DIR_NAME}-old-4321")
        _write(rest, {"plan.json": b"{}", "previous/src/a.py": b"old"})
        with mock.patch.object(update_helper, "find_install", return_value=install):
            update_helper.note_starting()
        self.assertTrue(update_helper._wait(lambda: not rest.exists(), 20))
        self.assertEqual(_tree(install.root), before)
        # The Windows uninstaller has to know the same name.
        script = (REPO_ROOT / "packaging" / "windows_installer.iss").read_text(encoding="utf-8")
        self.assertIn(f'[UninstallDelete]\nType: filesandordirs; Name: "{{app}}\\{updates.WORK_DIR_NAME}-old-*"\n', script)

    def test_clearing_up_waits_until_windows_lets_go_of_the_helper(self) -> None:
        install, plan = self._ready()
        plan.write_text(json.dumps({**json.loads(plan.read_text(encoding="utf-8")), "state": "done"}), encoding="utf-8")
        real, tries = Path.rename, []

        def rename(path: Path, target: Path) -> Path:
            tries.append(path)
            if len(tries) < 3:
                raise PermissionError(13, "in use")
            return real(path, target)

        with mock.patch.object(Path, "rename", rename):
            update_helper._clear_up(install)
        self.assertEqual(len(tries), 3)
        self.assertFalse(install.work_dir.exists())

    def test_no_other_task_runs_while_files_are_replaced(self) -> None:
        install, plan = self._ready()
        locks = OperationLockManager()
        opener = self._open("h.confirm_started()")
        seen: list[bool] = []

        def start(kind: str, root: Path) -> subprocess.Popen[bytes]:
            seen.append(locks.is_locked())
            return opener(kind, root)

        with locks.acquire("saves.restore"):
            self.assertEqual(update_helper.finish_update(plan, open_it=start, close_seconds=0.3), 1)
        self.assertEqual((self.opened, self._now(install)), ([__version__], self.before))
        self.assertIn("Another task was still running, so nothing was changed", updates.status()["last_result"]["message"])
        self._close_opened()
        shutil.rmtree(install.root)
        _install, plan = self._ready()
        seen.clear()
        self.assertEqual(update_helper.finish_update(plan, open_it=start, start_seconds=60), 0)
        self.assertEqual(seen, [True])
        self.assertFalse(locks.is_locked())

    @unittest.skipUnless(sys.platform == "darwin", "macOS exchanges two folders in one step")
    def test_a_mac_app_is_never_missing(self) -> None:
        app = self.tmp / "Applications" / "Ally Companion.app"
        work = app.parent / updates.WORK_DIR_NAME
        for works in (True, False):
            with self.subTest(works=works):
                _write(app, {"version": b"old"})
                _write(work / "new" / "Ally Companion.app", {"version": b"new"})
                plan = work / "plan.json"
                plan.write_text(json.dumps({
                    "kind": "mac_app", "root": str(app), "old": __version__, "new": NEW, "app_pid": 0, "state": "ready", "at": 0,
                }), encoding="utf-8")
                found: list[bytes] = []

                def start(_kind: str, root: Path, works: bool = works, found: list[bytes] = found) -> subprocess.Popen[bytes]:
                    found.append((root / "version").read_bytes())
                    if works:
                        (work / "confirmed.json").write_text(json.dumps({"version": NEW}), encoding="utf-8")
                    done = subprocess.Popen([sys.executable, "-c", "raise SystemExit(3)"])
                    self.addCleanup(done.wait)
                    return done

                with mock.patch.object(update_helper, "_move", side_effect=AssertionError("not in one step")):
                    code = update_helper.finish_update(plan, open_it=start, start_seconds=20)
                self.assertEqual((code, found), (0, [b"new"]) if works else (1, [b"new", b"old"]))
                shutil.rmtree(app.parent)

    def test_a_mac_app_comes_back_after_the_mac_went_off_while_a_broken_version_was_opening(self) -> None:
        app = self.tmp / "Applications" / "Ally Companion.app"
        work = app.parent / updates.WORK_DIR_NAME
        inside = "Contents/Resources/app/src/ally_companion/__init__.py"
        old, new = (f'__version__ = "{v}"\n'.encode() for v in (__version__, NEW))
        # macOS exchanges the two in one step. On a drive that cannot, the old one waits in "previous".
        for waiting in ("new/Ally Companion.app", "previous/Ally Companion.app"):
            with self.subTest(waiting=waiting):
                _write(app, {inside: new})
                _write(work / waiting, {inside: old})
                plan = work / "plan.json"
                plan.write_text(json.dumps({
                    "kind": "mac_app", "root": str(app), "old": __version__, "new": NEW, "app_pid": 0, "state": "starting", "at": 0,
                }), encoding="utf-8")
                with mock.patch.object(update_helper, "_opens_well", return_value=False):
                    code = update_helper.finish_update(plan, open_it=mock.Mock())
                self.assertEqual((code, (app / inside).read_bytes()), (1, old))
                self.assertRegex(updates.status()["last_result"]["message"], f"version {__version__} was put back")
                shutil.rmtree(app.parent)

    def test_a_mac_app_that_is_gone_is_not_said_to_be_back(self) -> None:
        app = self.tmp / "Applications" / "Ally Companion.app"
        _write(app, {"Contents/Resources/app/src/ally_companion/__init__.py": f'__version__ = "{NEW}"\n'.encode()})
        plan = app.parent / updates.WORK_DIR_NAME / "plan.json"
        _write(plan.parent, {"plan.json": json.dumps({
            "kind": "mac_app", "root": str(app), "old": __version__, "new": NEW, "app_pid": 0, "state": "starting", "at": 0,
        }).encode()})
        with mock.patch.object(update_helper, "_opens_well", return_value=False):
            self.assertEqual(update_helper.finish_update(plan, open_it=mock.Mock()), 1)
        self.assertIn("could not be put back completely", updates.status()["last_result"]["message"])

    @unittest.skipIf(os.name == "nt", "Windows starts the helper itself at the next sign-in")
    def test_the_mac_launchers_go_on_with_an_update_that_was_cut_off(self) -> None:
        text = (REPO_ROOT / "launchers" / "Launch Ally Companion.command").read_text(encoding="utf-8")
        build_macos_app_bundle(self.tmp / "made", repo_root=REPO_ROOT)
        inside = (self.tmp / "made/Ally Companion.app/Contents/MacOS/AllyCompanionLauncher").read_text(encoding="utf-8")
        start, end = "finish_cut_off_update() {", "\n}\n"
        function = start + text.partition(start)[2].partition(end)[0] + end
        self.assertIn(function, inside)
        work = self.tmp / "It's (mine) + more" / updates.WORK_DIR_NAME

        def launch(state: str, helper: str, env: dict[str, str] | None = None) -> tuple[int, str]:
            code = f"import json, os, pathlib\nwork = pathlib.Path(__file__).parents[2]\n(work / 'ran').write_text(str(os.environ.get('PYTHONPATH')))\n{helper}"
            _write(work, {"helper/ally_companion/__main__.py": code.encode(), "plan.json": json.dumps({"state": state}, indent=2).encode()})
            (work / "ran").unlink(missing_ok=True)
            done = subprocess.run(
                ["bash", "-c", f'set -euo pipefail\n{function}if finish_cut_off_update "$1" "$2"; then exit 0; fi\nexit 9', "x", str(work), sys.executable],
                env={**os.environ, "PYTHONPATH": "/the/new/version", **(env or {})}, check=False, timeout=60, capture_output=True,
            )
            return done.returncode, (work / "ran").read_text() if (work / "ran").exists() else "not run"

        over = "(work / 'plan.json').write_text(json.dumps({'state': 'done'}))"
        self.assertEqual(launch("starting", over), (0, "None"))
        self.assertEqual(launch("replacing", over), (0, "None"))
        self.assertEqual(launch("starting", "raise SystemExit(1)"), (9, "None"))  # then the app opens as always
        self.assertEqual(launch("done", over), (9, "not run"))
        self.assertEqual(launch("starting", over, {"ALLY_COMPANION_UPDATE_RESUMED": "1"}), (9, "not run"))
        at_work = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(work / "helper/ally_companion/__main__.py")])
        self.addCleanup(at_work.wait)
        self.addCleanup(at_work.kill)
        self.assertEqual(launch("starting", over), (9, "not run"))

    def test_new_files_are_on_the_drive_before_the_new_version_opens(self) -> None:
        install, plan = self._ready()
        written: list[str] = []
        opener = self._open("h.confirm_started()")

        def start(kind: str, root: Path) -> subprocess.Popen[bytes]:
            written.append("opened")
            return opener(kind, root)

        real = update_helper._write_out
        with mock.patch.object(update_helper, "_write_out", side_effect=lambda p: (written.append(p.name), real(p))):
            self.assertEqual(update_helper.finish_update(plan, open_it=start, start_seconds=60), 0)
        self.assertEqual(written[-1], "opened")
        self.assertIn("ally_companion", written)
        self.assertTrue((install.root / "launchers").name in written)

    def test_a_program_that_works_in_the_src_folder_does_not_stop_an_update(self) -> None:
        """The phone server on a handheld does, and Windows does not rename such a folder."""
        install, plan = self._ready()
        server = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=install.root / "src")
        self.addCleanup(server.wait)
        self.addCleanup(server.kill)
        with mock.patch.object(update_helper, "_RETRY_SECONDS", 1):
            self.assertEqual(update_helper.finish_update(plan, open_it=self._open("h.confirm_started()"), start_seconds=60), 0)
        self.assertEqual(updates.version_in(install.root / "src" / "ally_companion"), NEW)

    def test_a_power_cut_halfway_is_repaired_at_the_next_start(self) -> None:
        for running, expected in ((__version__, "old"), (NEW, "new")):
            with self.subTest(running=running):
                install, _plan = self._ready()
                work = install.work_dir
                self._replace_part_of_it(install, with_code=expected == "new")
                with mock.patch.object(update_helper, "__version__", running):
                    update_helper._clear_up(install)
                wanted = self.before if expected == "old" else {**self.before, **{
                    k: hashlib.sha256(v).hexdigest() for k, v in _app_files(NEW).items()}}
                self.assertEqual(self._now(install), wanted)
                self.assertFalse(work.exists())
                shutil.rmtree(install.root)

    def test_clearing_up_never_touches_an_update_that_was_started_again(self) -> None:
        install, plan = self._ready()
        plan.write_text(json.dumps({**json.loads(plan.read_text(encoding="utf-8")), "helper_pid": os.getpid()}), encoding="utf-8")
        clearing = threading.Thread(target=update_helper._clear_up, args=(install,))
        clearing.start()
        time.sleep(0.5)  # it now waits for the first update's helper
        shutil.rmtree(install.work_dir)
        updates.prepare(install)
        clearing.join(20)
        self.assertEqual(updates.version_in(install.work_dir / "new" / "src" / "ally_companion"), NEW)

    def test_the_real_helper_process_does_the_work(self) -> None:
        """Start the helper the way the app does, from its own copy. The new version ends at once, so it goes back."""
        install = self.folder_install(broken=True)
        # Stands in for the app, so that no window opens here: it only leaves a note that it was started.
        main = install.root / "src" / "ally_companion" / "__main__.py"
        main.write_text(f"import sys\nopen({str(self.tmp / 'opened')!r}, 'w').write(' '.join(sys.argv[1:]))\n", encoding="utf-8")
        before = _tree(install.root)
        updates.prepare(install)
        with mock.patch.object(update_helper.os, "getpid", return_value=0):  # no app to wait for
            pid = update_helper.start_helper(install, NEW)
        self.assertTrue(update_helper._wait((self.tmp / "opened").is_file, 60))
        self.assertTrue(update_helper._wait(lambda: not update_helper.is_running(pid), 30))
        self.assertEqual((self.tmp / "opened").read_text(encoding="utf-8"), "web --app")
        self.assertRegex(updates.status()["last_result"]["message"], "was put back")
        self.assertEqual(self._now(install), before)


class InTheAppTests(_UpdateCase):
    def setUp(self) -> None:
        super().setUp()
        self.server, self.state = web_server.create_server(port=0, cfg=CompanionConfig())
        self.addCleanup(self.server.server_close)
        self.install = self.folder_install()
        for target in (updates, update_helper):
            patcher = mock.patch.object(target, "find_install", return_value=self.install)
            patcher.start()
            self.addCleanup(patcher.stop)
        # A quiet check that is still under way would write into the settings of the next test.
        self.addCleanup(lambda: _wait_for_real(lambda: not self.state._update_check.locked(), 20))

    def _install(self) -> Any:
        return self.state.job_manager.submit(
            "app.update", lambda rep: web_server.install_update(self.state, NEW, rep), needs_lock=False
        )

    def _until(self, job: Any, stage: str) -> Any:
        _wait_for_real(lambda: self.state.job_manager.get(job.job_id).stage == stage, 20)
        return self.state.job_manager.get(job.job_id)

    def test_it_waits_for_a_running_task_then_closes_and_lets_nothing_new_start(self) -> None:
        closed = threading.Event()
        self.state.quit_app = closed.set
        lease = self.state.lock_manager.acquire("saves.backup")
        with mock.patch.object(web_server, "start_helper", return_value=1) as helper:
            job = self._install()
            waiting = self._until(job, "waiting")
            self.assertIn("backing up saves", waiting.message)
            helper.assert_not_called()
            lease.release()
            self.assertEqual(self._until(job, "completed").result["version"], NEW)
            helper.assert_called_once()
        with self.assertRaisesRegex(OperationLockedError, "closing to update"):
            self.state.job_manager.submit("saves.backup", lambda: None)
        self.assertTrue(self.state.lock_manager.is_locked())
        self.assertTrue(closed.wait(10))
        self.state.lock_manager.release()

    def test_stop_while_waiting_leaves_nothing_behind(self) -> None:
        self.state.quit_app = lambda: None
        lease = self.state.lock_manager.acquire("saves.backup")
        self.addCleanup(lease.release)
        with mock.patch.object(web_server, "start_helper") as helper:
            job = self._install()
            self._until(job, "waiting")
            self.state.job_manager.cancel(job.job_id)
            self.assertEqual(self._until(job, "cancelled").status, "cancelled")
            helper.assert_not_called()
        self.assertFalse(self.install.work_dir.exists())

    def test_a_second_open_window_is_named_instead_of_a_failed_update(self) -> None:
        self.state.quit_app = lambda: self.fail("the app closed")
        packaged = Install("windows_portable", self.install.root, updates.PORTABLE_ASSET)
        with (
            mock.patch.object(updates, "find_install", return_value=packaged),
            mock.patch.object(update_helper, "_programs_in", return_value=[1]),
            mock.patch.object(update_helper, "_wait", side_effect=lambda done, _seconds: done()),
        ):
            job = self._until(self._install(), "failed")
        self.assertIn("open in another window", job.error)
        self.assertEqual(self.github.seen, [])

    def test_the_first_page_after_an_update_knows_that_the_result_is_still_coming(self) -> None:
        self.assertFalse(self.state.update_status()["finishing"])
        self.install.work_dir.mkdir()
        (self.install.work_dir / "plan.json").write_text('{"state": "starting"}', encoding="utf-8")
        self.assertTrue(self.state.update_status()["finishing"])

    def test_when_the_helper_cannot_start_the_app_goes_on(self) -> None:
        self.state.quit_app = lambda: self.fail("the app closed")
        with mock.patch.object(web_server, "start_helper", side_effect=OSError(13, "blocked")):
            job = self._until(self._install(), "failed")
        self.assertIn("Nothing was changed", job.error)
        self.assertFalse(self.state.lock_manager.is_locked())
        self.assertFalse(self.state.closing_for_update)
        self._until(self.state.job_manager.submit("saves.backup", lambda: None), "completed")
        # The job lets go of its lock just after that, and Windows deletes no file that is open.
        self.assertTrue(_wait_for_real(lambda: not self.state.lock_manager.is_locked(), 20))

    def test_the_quiet_check_runs_once_a_day_and_can_be_turned_off(self) -> None:
        self.state.config.update_check_enabled = False
        self.state.update_status()
        time.sleep(0.2)
        self.assertEqual(self.github.seen, [])
        self.state.config.update_check_enabled = True
        self.state.update_status()
        self.assertTrue(update_helper._wait(lambda: self.state.update_status()["available"], 10))
        for _ in range(3):
            self.state.update_status()
        self.assertEqual(len(self.github.seen), 1)

    def test_preview_mode_contacts_nobody(self) -> None:
        self.state.demo_mode = True
        self.assertFalse(self.state.update_status()["available"])
        self.state.demo_update_found = True
        self.assertTrue(self.state.update_status()["available"])
        self.assertEqual(self.github.seen, [])

    def test_the_setting_is_kept_and_stays_on_this_computer(self) -> None:
        path = self.settings / "config.json"
        path.write_text('{"mode": "remote_ssh", "update_check_enabled": false}', encoding="utf-8")
        self.assertFalse(load_config().update_check_enabled)
        path.write_text('{"mode": "remote_ssh"}', encoding="utf-8")
        self.assertTrue(load_config().update_check_enabled)
        self.assertIn("update_check_enabled", NEVER_SYNCED_CONFIG_FIELDS)


class OpenedFromPowerShell7Tests(unittest.TestCase):
    """PowerShell 7 passes the list of its own commands on, and Windows' PowerShell cannot load them."""

    def test_the_app_does_not_pass_that_list_on(self) -> None:
        with mock.patch.dict(os.environ, {"PSModulePath": "newer"}), mock.patch.object(app_main, "_main", return_value=0):
            self.assertEqual(app_main.main([]), 0)
            self.assertNotIn("PSModulePath", os.environ)

    @unittest.skipUnless(os.name == "nt", "needs Windows' own PowerShell")
    def test_the_signature_of_a_download_is_still_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "Microsoft.PowerShell.Security"
            module.mkdir()
            (module / "Microsoft.PowerShell.Security.psd1").write_text(
                '@{ GUID="A94C8C7E-9810-47C0-B8AF-65089C13A35A"; ModuleVersion="7.0.0.0"; CompatiblePSEditions=@("Core");'
                ' PowerShellVersion="3.0"; CmdletsToExport="Get-AuthenticodeSignature"; TypesToProcess="Security.types.ps1xml";'
                ' NestedModules="Microsoft.PowerShell.Security.dll" }', encoding="utf-8")
            (module / "Security.types.ps1xml").write_text(
                "<Types><Type><Name>System.Security.AccessControl.ObjectSecurity</Name><Members><ScriptProperty>"
                "<Name>AuditToString</Name><GetScriptBlock>1</GetScriptBlock></ScriptProperty></Members></Type></Types>",
                encoding="utf-8")
            new = Path(tmp) / updates.INSTALLER_ASSET
            shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "notepad.exe", new)
            install = Install("windows_installer", Path(tmp), updates.INSTALLER_ASSET, "")
            with mock.patch.dict(os.environ, {"PSModulePath": tmp}):
                with self.assertRaisesRegex(UpdateError, "Windows could not check"):
                    updates._check_signature(install, new)
                with mock.patch.object(app_main, "_main", side_effect=lambda _argv: updates._check_signature(install, new)):
                    app_main.main([])


if __name__ == "__main__":
    unittest.main()
