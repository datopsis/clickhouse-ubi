import copy
import hashlib
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/lib"))
import archive_lock
import artifact_download
from rpm_lock import read, render


def script(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FETCH = script("download-clickhouse")
PROPOSE = script("propose-archive-lock")
PAYLOAD = b"mock archive bytes"
VERSION = "26.8.2.7"


def entry(package, architecture):
    return {"package": package, "url": archive_lock.url_for(package, VERSION, "stable", architecture),
            "size": len(PAYLOAD), "sha256": hashlib.sha256(PAYLOAD).hexdigest(),
            "sha512": hashlib.sha512(PAYLOAD).hexdigest()}


def fixture_lock():
    return {"schema_version": 1, "version": VERSION, "channel": "stable", "architectures": {
        arch: [entry(package, arch) for package in archive_lock.PACKAGES] for arch in ("amd64", "arm64")}}


class ArchiveDownloadTests(unittest.TestCase):
    def exercise(self, responses, *, body=PAYLOAD, size=None, error=None, bad_sha512=False):
        locked = entry("clickhouse-client", "arm64")
        if size is not None:
            locked["size"] = size
        if bad_sha512:
            locked["sha512"] = "0" * 128
        outcomes = iter(responses)

        def network(command, **kwargs):
            code, status = next(outcomes)
            path = Path(command[command.index("--output") + 1])
            self.assertFalse(path.exists())
            self.assertEqual(command[-1], locked["url"])
            self.assertIn("--proto-redir", command)
            self.assertNotIn("--retry-all-errors", command)
            path.write_bytes(body)
            Path(command[command.index("--dump-header") + 1]).write_text(
                f"HTTP/1.1 200 Connection established\n\nHTTP/2 {status}\nContent-Length: {len(body)}\n\n")
            return subprocess.CompletedProcess(command, code, str(status), "fixture error")

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(artifact_download.subprocess, "run", side_effect=network) as run, \
                patch.object(artifact_download.time, "sleep") as sleep:
            path = Path(directory) / "archive.tgz"
            if error:
                with self.assertRaises(error):
                    FETCH.download_archive(path, locked)
                self.assertFalse(path.exists(), "failed bytes must not be available for extraction")
            else:
                FETCH.download_archive(path, locked)
                self.assertEqual(path.read_bytes(), PAYLOAD)
            self.assertEqual(run.call_count, len(responses))
            self.assertEqual(sleep.call_args_list, [call(1), call(2)][:len(responses) - 1])

    def test_success_after_429(self):
        self.exercise([(22, 429), (0, 200)])

    def test_success_after_5xx(self):
        for status in (500, 502, 503, 504, 599):
            with self.subTest(status=status):
                self.exercise([(22, status), (0, 200)])

    def test_other_4xx_never_retry(self):
        for status in (400, 401, 403, 404, 408, 410):
            with self.subTest(status=status):
                self.exercise([(22, status)], error=subprocess.CalledProcessError)

    def test_fail_after_three_attempts(self):
        for failure in ((22, 429), (22, 503), (7, 0), (28, 0)):
            with self.subTest(failure=failure):
                self.exercise([failure] * 3, error=subprocess.CalledProcessError)

    def test_connection_and_timeout_retries(self):
        for code in artifact_download.TRANSIENT_CURL_ERRORS:
            with self.subTest(code=code):
                self.exercise([(code, 0), (0, 200)])

    def test_hash_mismatch_never_retries(self):
        for responses in ([(0, 200)], [(22, 429), (0, 200)], [(28, 0), (22, 503), (0, 200)]):
            with self.subTest(responses=responses):
                self.exercise(responses, body=b"same length wrong!", error=ValueError)

    def test_locked_size_checked_on_retried_attempt(self):
        self.exercise([(22, 503), (0, 200)], size=len(PAYLOAD) + 1, error=ValueError)

    def test_upstream_sha512_gate_is_preserved(self):
        self.exercise([(0, 200)], bad_sha512=True, error=ValueError)

    def test_fetch_uses_exact_locked_urls_for_both_architectures(self):
        for arch in ("amd64", "arm64"):
            with self.subTest(architecture=arch), tempfile.TemporaryDirectory() as directory, \
                    patch.object(FETCH, "download_archive") as download:
                FETCH.fetch(fixture_lock(), arch, VERSION, "stable", Path(directory))
                self.assertEqual([c.args[1]["url"] for c in download.call_args_list],
                                 [entry(p, arch)["url"] for p in archive_lock.PACKAGES])

    def test_committed_lock_matches_build_and_is_canonical(self):
        path = ROOT / "artifacts/clickhouse-lock.json"
        lock = read(path)
        version, channel = archive_lock.build_settings(ROOT)
        archive_lock.validate(lock, version, channel)
        self.assertEqual(path.read_text(), render(lock))

    def test_invalid_lock_or_build_settings_fail_before_network(self):
        mutations = [lambda lock: lock.update(version="26.8.2.8"),
                     lambda lock: lock["architectures"].pop("arm64"),
                     lambda lock: lock["architectures"]["amd64"][0].update(size=0),
                     lambda lock: lock["architectures"]["amd64"][0].update(size=True),
                     lambda lock: lock["architectures"]["amd64"][0].update(sha256="invalid"),
                     lambda lock: lock["architectures"]["amd64"][0].update(url="https://mirror.test/a.tgz")]
        for mutate in mutations:
            lock = copy.deepcopy(fixture_lock())
            mutate(lock)
            with self.subTest(lock=lock), patch.object(FETCH, "download_archive") as download, \
                    self.assertRaises(ValueError):
                FETCH.fetch(lock, "amd64", VERSION, "stable", Path("unused"))
            download.assert_not_called()


class ArchiveProposalTests(unittest.TestCase):
    def test_exact_bytes_cross_checked_against_sidecar_for_both_arches(self):
        def network(path, url, verify):
            if url.endswith(".sha512"):
                path.write_text(hashlib.sha512(PAYLOAD).hexdigest() + "  " + path.name[:-7] + "\n")
            else:
                path.write_bytes(PAYLOAD)
            verify(path)

        for arch in ("amd64", "arm64"):
            with self.subTest(architecture=arch), patch.object(PROPOSE, "download", side_effect=network):
                proposal = PROPOSE.propose(arch, VERSION, "stable")
                self.assertEqual(proposal["architectures"][arch], [entry(p, arch) for p in archive_lock.PACKAGES])

    def test_sidecar_mismatch_stops_proposal(self):
        def network(path, url, verify):
            if url.endswith(".sha512"):
                path.write_text("0" * 128 + "  " + path.name[:-7] + "\n")
            else:
                path.write_bytes(PAYLOAD)
            verify(path)

        with patch.object(PROPOSE, "download", side_effect=network) as download:
            with self.assertRaisesRegex(ValueError, "upstream SHA-512 mismatch"):
                PROPOSE.propose("amd64", VERSION, "stable")
            self.assertEqual(download.call_count, 2)

    def test_sidecar_rejects_different_filename_or_invalid_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.sha512"
            for text in ("0" * 128 + "  other.tgz", "invalid  expected.tgz", "0" * 128):
                path.write_text(text)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    archive_lock.sha512_sidecar(path, "expected.tgz")
