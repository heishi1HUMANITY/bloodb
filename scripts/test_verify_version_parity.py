#!/usr/bin/env python3
"""Unit tests for scripts/verify_version_parity.py."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import verify_version_parity as vvp  # noqa: E402


def _write_fake_repo(
    root: Path,
    pkg_ver: str = "0.3.1",
    doc_ver: str = "0.3.1",
    npm_ver: str = "0.3.1",
    compat_ver: str = "0.3.1",
) -> None:
    (root / "app" / "bloodb").mkdir(parents=True, exist_ok=True)
    (root / "packages" / "doc").mkdir(parents=True, exist_ok=True)
    (root / "npm").mkdir(parents=True, exist_ok=True)
    (root / "benchmarks" / "results").mkdir(parents=True, exist_ok=True)

    (root / "app" / "bloodb" / "package.blood").write_text(
        f'Package {{\n    name: "bloodb"\n    version: "{pkg_ver}"\n}}\n',
        encoding="utf-8",
    )
    (root / "packages" / "doc" / "doc.blood").write_text(
        f'namespace bloodb.doc\n\npub const BLOODB_VERSION: str = "{doc_ver}"\n',
        encoding="utf-8",
    )
    (root / "npm" / "package.json").write_text(
        json.dumps({"name": "@bloodb/bloodb", "version": npm_ver}) + "\n",
        encoding="utf-8",
    )
    (root / "benchmarks" / "results" / "compat_coverage.json").write_text(
        json.dumps({"schema_version": "1.0.0", "bloodb_version": compat_ver}) + "\n",
        encoding="utf-8",
    )


class TestVerifyVersionParity(unittest.TestCase):
    def test_matching_manifests_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root, "0.3.2", "0.3.2", "0.3.2", "0.3.2")
            res = vvp.check_static_parity(root)
            self.assertEqual(res["version"], "0.3.2")
            self.assertEqual(res["sources"]["app/bloodb/package.blood"], "0.3.2")
            self.assertEqual(res["sources"]["packages/doc/doc.blood"], "0.3.2")
            self.assertEqual(res["sources"]["npm/package.json"], "0.3.2")
            self.assertNotIn("benchmarks/results/compat_coverage.json", res["sources"])
            compat_prov = res["provenance"]["benchmarks/results/compat_coverage.json"]
            self.assertEqual(compat_prov["bloodb_version"], "0.3.2")
            self.assertTrue(compat_prov["matches_product_version"])
            self.assertEqual(res["provenance_warnings"], [])
            self.assertEqual(vvp.main(["--repo-root", str(root)]), 0)
            self.assertEqual(vvp.main(["--repo-root", str(root), "--strict-provenance"]), 0)

    def test_mismatch_in_doc_blood_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root, pkg_ver="0.3.2", doc_ver="0.3.1", npm_ver="0.3.2", compat_ver="0.3.2")
            with self.assertRaisesRegex(ValueError, r"packages/doc/doc\.blood"):
                vvp.check_static_parity(root)
            self.assertEqual(vvp.main(["--repo-root", str(root)]), 1)

    def test_mismatch_in_npm_package_json_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root, pkg_ver="0.3.2", doc_ver="0.3.2", npm_ver="0.3.1", compat_ver="0.3.2")
            with self.assertRaisesRegex(ValueError, r"npm/package\.json"):
                vvp.check_static_parity(root)

    def test_older_compat_coverage_provenance_warns_by_default_and_fails_strict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root, pkg_ver="0.3.2", doc_ver="0.3.2", npm_ver="0.3.2", compat_ver="0.3.1")
            res = vvp.check_static_parity(root)
            self.assertEqual(res["version"], "0.3.2")
            compat_prov = res["provenance"]["benchmarks/results/compat_coverage.json"]
            self.assertEqual(compat_prov["bloodb_version"], "0.3.1")
            self.assertFalse(compat_prov["matches_product_version"])
            self.assertEqual(len(res["provenance_warnings"]), 1)
            self.assertIn("compat_coverage.json", res["provenance_warnings"][0])
            self.assertEqual(vvp.main(["--repo-root", str(root)]), 0)

            with self.assertRaisesRegex(ValueError, r"compat_coverage\.json"):
                vvp.check_static_parity(root, strict_provenance=True)
            self.assertEqual(vvp.main(["--repo-root", str(root), "--strict-provenance"]), 1)

    def test_malformed_package_blood_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n}\n', encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, r"Could not find version"):
                vvp.check_static_parity(root)

    def test_invalid_semver_in_package_blood_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root, pkg_ver="v0.3.1")
            with self.assertRaisesRegex(ValueError, r"Invalid version"):
                vvp.check_static_parity(root)

    def test_missing_or_duplicate_doc_constant_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root)
            doc_path = root / "packages" / "doc" / "doc.blood"
            doc_path.write_text("namespace bloodb.doc\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"Expected exactly 1 pub const BLOODB_VERSION"):
                vvp.check_static_parity(root)

            doc_path.write_text(
                'namespace bloodb.doc\npub const BLOODB_VERSION: str = "0.3.1"\npub const BLOODB_VERSION: str = "0.3.1"\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, r"Expected exactly 1 pub const BLOODB_VERSION"):
                vvp.check_static_parity(root)

    def test_malformed_json_manifests_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root)
            (root / "npm" / "package.json").write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"Malformed JSON"):
                vvp.check_static_parity(root)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_fake_repo(root)
            (root / "benchmarks" / "results" / "compat_coverage.json").write_text(
                '{"bloodb_version": 123}\n', encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, r"Invalid bloodb_version"):
                vvp.check_static_parity(root)

    def test_repo_static_parity_passes(self) -> None:
        res = vvp.check_static_parity(vvp.REPO_ROOT)
        self.assertRegex(res["version"], r"^[0-9]+\.[0-9]+\.[0-9]+")

    def _spawn_python(self, code: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def _cleanup_proc(self, proc: subprocess.Popen[str]) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

    def test_read_ready_json_line_times_out_on_partial_line_while_child_alive(self) -> None:
        proc = self._spawn_python(
            'import sys, time; sys.stdout.write("{\\"ready\\":"); sys.stdout.flush(); time.sleep(5)'
        )
        try:
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                vvp._read_ready_json_line(proc, timeout=0.1)
            elapsed = time.monotonic() - start
            self.assertIsNone(proc.poll(), "Helper should time out before the child exits")
            self.assertLess(elapsed, 2.0)
        finally:
            self._cleanup_proc(proc)

    def test_read_ready_json_line_times_out_on_delayed_complete_line(self) -> None:
        proc = self._spawn_python(
            'import sys, time; time.sleep(0.5); print("{}", flush=True)'
        )
        try:
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                vvp._read_ready_json_line(proc, timeout=0.05)
            elapsed = time.monotonic() - start
            self.assertIsNone(proc.poll(), "Helper should time out before delayed line is emitted")
            self.assertLess(elapsed, 0.4)
        finally:
            self._cleanup_proc(proc)

    def test_read_ready_json_line_valid_and_early_exit(self) -> None:
        proc = self._spawn_python(
            'print(\'{"ready": true, "version": "0.3.1"}\', flush=True)'
        )
        try:
            doc = vvp._read_ready_json_line(proc, timeout=2.0)
            self.assertEqual(doc, {"ready": True, "version": "0.3.1"})
        finally:
            self._cleanup_proc(proc)

        err_proc = self._spawn_python(
            'import sys; sys.stderr.write("startup boom\\n"); sys.exit(2)'
        )
        try:
            with self.assertRaisesRegex(ValueError, r"exited early \(2\).*startup boom"):
                vvp._read_ready_json_line(err_proc, timeout=2.0)
        finally:
            self._cleanup_proc(err_proc)


if __name__ == "__main__":
    unittest.main()
