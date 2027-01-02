#!/usr/bin/env python3
"""Unit tests for scripts/release.py and scripts/release_manifest.json."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import release  # noqa: E402
import verify_examples as ve  # noqa: E402
import verify_version_parity as vvp  # noqa: E402


def _write_fake_repo(root: Path, version: str = "0.3.2") -> Path:
    """Create a minimal self-contained repo layout matching release_manifest.json."""
    (root / "app" / "bloodb").mkdir(parents=True, exist_ok=True)
    (root / "app" / "bloodb" / "package.blood").write_text(
        f'Package {{\n    name: "bloodb"\n    version: "{version}"\n}}\n',
        encoding="utf-8",
    )
    (root / "app" / "bloodb" / "server.blood").write_text(
        "namespace bloodb\n/// Server launch configuration for BlooDB.\n",
        encoding="utf-8",
    )
    (root / "workspace.blood").write_text(
        'Workspace {\n    toolchain: "0.0.28"\n}\n',
        encoding="utf-8",
    )

    (root / "packages" / "doc").mkdir(parents=True, exist_ok=True)
    (root / "packages" / "doc" / "doc.blood").write_text(
        f'namespace bloodb.doc\npub const BLOODB_VERSION: str = "{version}"\n',
        encoding="utf-8",
    )

    (root / "npm").mkdir(parents=True, exist_ok=True)
    (root / "npm" / "package.json").write_text(
        json.dumps({"name": "@bloodb/bloodb", "version": version}, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "npm" / "README.md").write_text(
        "- `linux-arm64` (`v0.3.1+`)\n",
        encoding="utf-8",
    )

    (root / "site" / "data").mkdir(parents=True, exist_ok=True)
    (root / "site" / "data" / "site_meta.json").write_text(
        json.dumps({"bloodb_version": version, "blood_toolchain": "0.0.28"}, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "site" / "data" / "bench_summary.json").write_text(
        json.dumps({"provenance": {"bloodb_version": "0.3.1"}}, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "site" / "data" / "compat_coverage.json").write_text(
        json.dumps({"bloodb_version": version}, indent=2) + "\n",
        encoding="utf-8",
    )

    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "architecture.md").write_text(
        f"# BlooDB Architecture\n\nThis document describes the internal architecture of BlooDB (`{version}`).\n",
        encoding="utf-8",
    )
    (root / "docs" / "benchmarks.md").write_text(
        "# BlooDB `v0.3.1` Benchmarks\n",
        encoding="utf-8",
    )
    (root / "docs" / "compatibility.md").write_text(
        f"| **BlooDB Version** | `{version}` |\n",
        encoding="utf-8",
    )
    (root / "docs" / "migration.md").write_text(
        "## Upgrading from v0.3.1 to v0.3.2\n",
        encoding="utf-8",
    )

    (root / "benchmarks" / "results").mkdir(parents=True, exist_ok=True)
    (root / "benchmarks" / "results" / "bench_compare.json").write_text(
        json.dumps({"provenance": {"bloodb_version": "0.3.1"}}, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "benchmarks" / "results" / "compat_coverage.json").write_text(
        json.dumps({"bloodb_version": version}, indent=2) + "\n",
        encoding="utf-8",
    )

    (root / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [0.3.2]\n- Release notes\n\n## [0.3.1]\n- Older release\n",
        encoding="utf-8",
    )
    (root / "SECURITY.md").write_text(
        "| `< 0.3.0` | No |\n",
        encoding="utf-8",
    )

    (root / "README.md").write_text(
        (
            f'<img alt="Version {version}" src="https://img.shields.io/badge/Version-{version}-2a3042">\n'
            "<!-- BEGIN:BENCHMARK_SUMMARY -->\n"
            "BlooDB `v0.3.1` vs mongod 8.3.16\n"
            "<!-- END:BENCHMARK_SUMMARY -->\n"
            "<!-- BEGIN:COMPAT_SCORECARD -->\n"
            f"BlooDB v{version} scorecard\n"
            "<!-- END:COMPAT_SCORECARD -->\n"
            f"python3 scripts/package_release.py -> dist/release/bloodb-v{version}-<platform>.tar.gz\n"
            "See [v0.3.1 -> v0.3.2 Backup & PITR Upgrade Guide](docs/migration.md#upgrading-from-v031-backup--pitr-root-confinement).\n"
        ),
        encoding="utf-8",
    )

    manifest = {
        "schema_version": "1.0.0",
        "version_source": {
            "path": "app/bloodb/package.blood",
            "kind": "regex",
            "rules": [
                {
                    "name": "package_version",
                    "pattern": r'(?m)^(\s*version:\s*")([^"]+)(")',
                    "expected_matches": 1,
                }
            ],
        },
        "synchronized": [
            {
                "path": "packages/doc/doc.blood",
                "kind": "regex",
                "rules": [
                    {
                        "name": "BLOODB_VERSION",
                        "pattern": r'(?m)^(\s*pub\s+const\s+BLOODB_VERSION\s*:\s*str\s*=\s*")([^"]+)(")',
                        "expected_matches": 1,
                    }
                ],
            },
            {"path": "npm/package.json", "kind": "json_field", "field": "version"},
            {"path": "site/data/site_meta.json", "kind": "json_field", "field": "bloodb_version"},
            {
                "path": "README.md",
                "kind": "regex",
                "rules": [
                    {
                        "name": "version_badge_alt",
                        "pattern": r'(alt="Version )([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)(")',
                        "expected_matches": 1,
                    },
                    {
                        "name": "version_badge_src",
                        "pattern": r'(img\.shields\.io/badge/Version-)([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)(-)',
                        "expected_matches": 1,
                    },
                    {
                        "name": "package_release_example",
                        "pattern": r'(dist/release/bloodb-v)([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)(-<platform>\.tar\.gz)',
                        "expected_matches": 1,
                    },
                ],
                "ignore_blocks": [
                    {"begin": "<!-- BEGIN:BENCHMARK_SUMMARY -->", "end": "<!-- END:BENCHMARK_SUMMARY -->"},
                    {"begin": "<!-- BEGIN:COMPAT_SCORECARD -->", "end": "<!-- END:COMPAT_SCORECARD -->"},
                ],
                "allowed_patterns": [
                    {
                        "pattern": r"\[v0\.3\.1 -> v0\.3\.2 Backup & PITR Upgrade Guide\]\(docs/migration\.md#upgrading-from-v031-backup--pitr-root-confinement\)"
                    }
                ],
            },
            {
                "path": "docs/architecture.md",
                "kind": "regex",
                "rules": [
                    {
                        "name": "architecture_header_version",
                        "pattern": r"(internal architecture of BlooDB \(`)([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)(`\))",
                        "expected_matches": 1,
                    }
                ],
            },
        ],
        "generated": [
            {"path": "docs/benchmarks.md"},
            {"path": "docs/compatibility.md"},
            {"path": "site/data/bench_summary.json"},
            {"path": "site/data/compat_coverage.json"},
        ],
        "measured": [
            {"path": "benchmarks/results/bench_compare.json"},
            {"path": "benchmarks/results/compat_coverage.json"},
        ],
        "historical": [
            {"path": "CHANGELOG.md"},
            {"path": "docs/migration.md"},
            {"path": "SECURITY.md"},
            {"path": "npm/README.md"},
        ],
    }

    (root / "scripts").mkdir(parents=True, exist_ok=True)
    manifest_path = root / "scripts" / "release_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


class ReleaseOrchestratorTests(unittest.TestCase):
    def test_semver_parse_compare_and_bump(self) -> None:
        self.assertEqual(release.parse_semver("0.3.2"), (0, 3, 2, ()))
        self.assertEqual(release.parse_semver("1.2.3-rc.1"), (1, 2, 3, ("rc", "1")))
        self.assertEqual(release.compare_semver("0.3.2", "0.3.3"), -1)
        self.assertEqual(release.compare_semver("0.3.2", "0.3.2"), 0)
        self.assertEqual(release.compare_semver("0.3.3", "0.3.2"), 1)
        self.assertEqual(release.compare_semver("0.3.3-rc.1", "0.3.3"), -1)
        self.assertEqual(release.compare_semver("0.3.3-rc.2", "0.3.3-rc.10"), -1)
        self.assertEqual(release.bump_semver("0.3.2", "patch"), "0.3.3")
        self.assertEqual(release.bump_semver("0.3.2", "minor"), "0.4.0")
        self.assertEqual(release.bump_semver("0.3.2", "major"), "1.0.0")
        self.assertEqual(release.bump_semver("0.3.3-rc.1", "patch"), "0.3.3")

        for bad in ("v0.3.2", "0.3", "0.03.2", "0.3.2.1", "abc", " 0.3.2"):
            with self.assertRaises(ValueError):
                release.parse_semver(bad)

    def test_real_repo_status_and_check_pass(self) -> None:
        manifest_path = REPO_ROOT / "scripts" / "release_manifest.json"
        status = release.cmd_status(REPO_ROOT, manifest_path)
        self.assertTrue(status["in_sync"], f"Expected real repo in sync, got: {status}")
        self.assertEqual(status["version_source"], "app/bloodb/package.blood")
        self.assertGreaterEqual(status["manifest_counts"]["synchronized"], 5)

        check = release.cmd_check(REPO_ROOT, manifest_path)
        self.assertTrue(check["ok"], f"Real repo release check failed: {check['errors']}")
        self.assertEqual(check["unmanaged_versions"], [])

    def test_cli_status_json_output(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = release.main(["--json", "status"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["in_sync"])
        self.assertEqual(payload["version_source"], "app/bloodb/package.blood")

    def test_status_reports_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            (root / "npm" / "package.json").write_text(
                json.dumps({"name": "@bloodb/bloodb", "version": "0.3.1"}, indent=2) + "\n",
                encoding="utf-8",
            )
            status = release.cmd_status(root, manifest_path)
            self.assertFalse(status["in_sync"])
            self.assertTrue(any("npm/package.json" in err for err in status["synchronized_errors"]))

    def test_prepare_dry_run_does_not_modify_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            before_pkg = (root / "app" / "bloodb" / "package.blood").read_text(encoding="utf-8")
            before_npm = (root / "npm" / "package.json").read_text(encoding="utf-8")

            res = release.cmd_prepare(root, manifest_path, bump="patch", dry_run=True)
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["current_version"], "0.3.2")
            self.assertEqual(res["target_version"], "0.3.3")
            self.assertIn("app/bloodb/package.blood", res["updated_files"])
            self.assertIn("npm/package.json", res["updated_files"])
            self.assertEqual((root / "app" / "bloodb" / "package.blood").read_text(encoding="utf-8"), before_pkg)
            self.assertEqual((root / "npm" / "package.json").read_text(encoding="utf-8"), before_npm)

    def test_prepare_bump_and_explicit_version_preserve_measured_and_historical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            bench_before = (root / "benchmarks" / "results" / "bench_compare.json").read_bytes()
            compat_before = (root / "benchmarks" / "results" / "compat_coverage.json").read_bytes()
            changelog_before = (root / "CHANGELOG.md").read_bytes()

            res_patch = release.cmd_prepare(root, manifest_path, bump="patch")
            self.assertEqual(res_patch["target_version"], "0.3.3")
            self.assertIn('version: "0.3.3"', (root / "app" / "bloodb" / "package.blood").read_text(encoding="utf-8"))
            self.assertIn('BLOODB_VERSION: str = "0.3.3"', (root / "packages" / "doc" / "doc.blood").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((root / "npm" / "package.json").read_text(encoding="utf-8"))["version"], "0.3.3")
            self.assertEqual(json.loads((root / "site" / "data" / "site_meta.json").read_text(encoding="utf-8"))["bloodb_version"], "0.3.3")
            self.assertIn("Version-0.3.3-", (root / "README.md").read_text(encoding="utf-8"))
            self.assertIn("bloodb-v0.3.3-<platform>.tar.gz", (root / "README.md").read_text(encoding="utf-8"))
            self.assertIn("BlooDB (`0.3.3`)", (root / "docs" / "architecture.md").read_text(encoding="utf-8"))

            # Measured and historical files must never be mutated by prepare
            self.assertEqual((root / "benchmarks" / "results" / "bench_compare.json").read_bytes(), bench_before)
            self.assertEqual((root / "benchmarks" / "results" / "compat_coverage.json").read_bytes(), compat_before)
            self.assertEqual((root / "CHANGELOG.md").read_bytes(), changelog_before)

            # Explicit --version (minor) and --bump major
            res_explicit = release.cmd_prepare(root, manifest_path, version="0.4.0-rc.1")
            self.assertEqual(res_explicit["target_version"], "0.4.0-rc.1")
            res_major = release.cmd_prepare(root, manifest_path, bump="major")
            self.assertEqual(res_major["target_version"], "1.0.0")

    def test_prepare_rejects_invalid_equal_or_downgrade_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            for bad_ver in ("0.3.2", "0.3.1", "0.2.9", "0.3.2-rc.1", "v0.3.3", "not-semver"):
                with self.assertRaises(ValueError, msg=f"Expected rejection for {bad_ver!r}"):
                    release.cmd_prepare(root, manifest_path, version=bad_ver)

    def test_sync_is_idempotent_and_preserves_measured_and_historical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_copy = Path(tmp) / "bloodb"
            shutil.copytree(
                REPO_ROOT,
                repo_copy,
                ignore=shutil.ignore_patterns(".git", "dist", "node_modules", "__pycache__", ".blood"),
            )
            manifest_path = repo_copy / "scripts" / "release_manifest.json"
            bench_file = repo_copy / "benchmarks" / "results" / "bench_compare.json"
            compat_file = repo_copy / "benchmarks" / "results" / "compat_coverage.json"
            changelog_file = repo_copy / "CHANGELOG.md"

            before_hashes = {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in (bench_file, compat_file, changelog_file)
            }

            # Drift a generated file and confirm first sync repairs it, second sync is a no-op
            site_meta = repo_copy / "site" / "data" / "site_meta.json"
            site_meta.write_text('{"bloodb_version": "0.0.0"}\n', encoding="utf-8")

            first = release.cmd_sync(repo_copy, manifest_path)
            self.assertIn("site/data/site_meta.json", first["updated_files"])

            second = release.cmd_sync(repo_copy, manifest_path)
            self.assertEqual(second["updated_files"], [])

            for p in (bench_file, compat_file, changelog_file):
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), before_hashes[p.name])

    def test_check_detects_synchronized_parity_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            (root / "docs" / "architecture.md").write_text(
                "# BlooDB Architecture\n\nThis document describes the internal architecture of BlooDB (`0.3.1`).\n",
                encoding="utf-8",
            )
            res = release.cmd_check(root, manifest_path)
            self.assertFalse(res["ok"])
            self.assertTrue(any("docs/architecture.md" in err for err in res["errors"]))

    def test_check_catches_unmanaged_product_versions_across_surfaces(self) -> None:
        cases = [
            ("docs/guide.md", "Install BlooDB v0.3.2 today.\n", "v0.3.2"),
            ("scripts/helper.sh", 'UA="BlooDB-CI/0.3.2"\n', "0.3.2"),
            ("site/index.html", "<p>Version 0.3.2</p>\n", "0.3.2"),
            ("app/bloodb/server.blood", "/// Server config for BlooDB v0.3.2.\n", "v0.3.2"),
            ("docs/future.md", "Planned for BlooDB 0.4.0 release.\n", "BlooDB 0.4.0"),
        ]
        for rel_path, content, expected_token in cases:
            with self.subTest(rel_path=rel_path):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    manifest_path = _write_fake_repo(root, "0.3.2")
                    target = root / rel_path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")

                    res = release.cmd_check(root, manifest_path)
                    self.assertFalse(res["ok"], f"Expected failure for {rel_path}")
                    matched_paths = [item["path"] for item in res["unmanaged_versions"]]
                    self.assertIn(rel_path, matched_paths)
                    self.assertTrue(
                        any(expected_token in item["match"] for item in res["unmanaged_versions"]),
                        f"Expected {expected_token!r} in {res['unmanaged_versions']}",
                    )

    def test_check_catches_unmanaged_version_outside_managed_rule_in_synchronized_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            readme = root / "README.md"
            readme.write_text(
                readme.read_text(encoding="utf-8") + "\nStray hardcoded v0.3.2 reference.\n",
                encoding="utf-8",
            )
            res = release.cmd_check(root, manifest_path)
            self.assertFalse(res["ok"])
            self.assertTrue(
                any(item["path"] == "README.md" and "0.3.2" in item["match"] for item in res["unmanaged_versions"])
            )

    def test_check_allows_legitimate_non_product_versions_and_exceptions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")

            # Blood toolchain version, MongoDB versions, npm/Node versions, IP addresses
            (root / "docs" / "toolchain_and_deps.md").write_text(
                (
                    "Built with Blood 0.0.28 (previously Blood 0.0.27).\n"
                    "Tested against mongod 8.3.16 and MongoDB wire protocol 7.0.0.\n"
                    "Requires Node.js >=18.18.0, pymongo 4.20.3, mongoose 9.13.7.\n"
                    "Example loopback/private IP: 10.0.3.1 and 127.0.3.2.\n"
                ),
                encoding="utf-8",
            )
            # Test fixtures are exempt
            (root / "scripts" / "test_fixture_example.py").write_text(
                'EXPECTED = "0.3.2"\n',
                encoding="utf-8",
            )
            (root / "app" / "bloodb" / "tests").mkdir(parents=True, exist_ok=True)
            (root / "app" / "bloodb" / "tests" / "sample_tests.blood").write_text(
                '// Fixture referencing v0.3.1 and v0.3.2\n',
                encoding="utf-8",
            )
            (root / "npm" / "test").mkdir(parents=True, exist_ok=True)
            (root / "npm" / "test" / "sample.test.mjs").write_text(
                'const v = "0.3.0";\n',
                encoding="utf-8",
            )

            res = release.cmd_check(root, manifest_path)
            self.assertTrue(res["ok"], f"Unexpected check errors: {res['errors']}")
            self.assertEqual(res["unmanaged_versions"], [])

    def test_prepare_rejects_packaging_incompatible_prerelease_without_modifying_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            before_snapshot = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file()
            }

            with self.assertRaises(ValueError) as ctx:
                release.cmd_prepare(root, manifest_path, version="0.4.1-rc-test.1")
            self.assertIn("package_release.SEMVER_RE", str(ctx.exception))

            after_snapshot = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file()
            }
            self.assertEqual(after_snapshot, before_snapshot)

            # Subsequent valid bump still succeeds cleanly
            res_patch = release.cmd_prepare(root, manifest_path, bump="patch")
            self.assertEqual(res_patch["target_version"], "0.3.3")

    def test_prepare_readback_failure_leaves_all_files_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            # Narrow docs/architecture.md rule so 0.4.0 cannot be read back after substitution
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for entry in manifest["synchronized"]:
                if entry["path"] == "docs/architecture.md":
                    entry["rules"][0]["pattern"] = r"(internal architecture of BlooDB \(`)(0\.3\.[0-9]+)(`\))"
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

            before_snapshot = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file()
            }

            with self.assertRaises(ValueError) as ctx:
                release.cmd_prepare(root, manifest_path, bump="minor")
            self.assertIn("Preflight readback failed", str(ctx.exception))

            after_snapshot = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file()
            }
            self.assertEqual(after_snapshot, before_snapshot)

    def test_check_catches_unmanaged_branded_series_literals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.4.0")
            (root / "site").mkdir(parents=True, exist_ok=True)
            (root / "site" / "index.html").write_text(
                "<strong>BlooDB v0.3 is not recommended for production.</strong>\n",
                encoding="utf-8",
            )
            res = release.cmd_check(root, manifest_path)
            self.assertFalse(res["ok"])
            self.assertTrue(
                any(
                    item["path"] == "site/index.html" and item["match"] == "BlooDB v0.3"
                    for item in res["unmanaged_versions"]
                ),
                f"Expected branded series finding, got: {res['unmanaged_versions']}",
            )

    def test_check_major_bump_filters_non_product_contexts_but_catches_real_product_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "1.0.0")

            # Non-product 1.0.0 contexts (schema/catalog version + private temp npm consumer)
            (root / "scripts" / "schema_helper.py").write_text(
                (
                    'SCHEMA_VERSION = "1.0.0"\n'
                    'meta = {"schema_version": "1.0.0", "catalog_version": "1.0.0"}\n'
                    'pkg = {\n'
                    '    "name": "bloodb-temp-consumer",\n'
                    '    "version": "1.0.0",\n'
                    '    "private": True,\n'
                    '}\n'
                ),
                encoding="utf-8",
            )
            res_ok = release.cmd_check(root, manifest_path)
            self.assertTrue(res_ok["ok"], f"Unexpected check errors: {res_ok['errors']}")
            self.assertEqual(res_ok["unmanaged_versions"], [])

            # Genuine unmanaged BlooDB 1.0.0 references must still be caught
            (root / "docs" / "stray.md").write_text(
                "Download BlooDB 1.0.0 or version 1.0.0.\n",
                encoding="utf-8",
            )
            res_fail = release.cmd_check(root, manifest_path)
            self.assertFalse(res_fail["ok"])
            self.assertTrue(
                any(item["path"] == "docs/stray.md" for item in res_fail["unmanaged_versions"]),
                f"Expected unmanaged finding in docs/stray.md, got: {res_fail['unmanaged_versions']}",
            )

    def test_real_repo_minor_and_major_bump_workflows(self) -> None:
        cur_ssot_ver = vvp.pr.read_package_version(REPO_ROOT)
        expected_compat_ver = json.loads(
            (REPO_ROOT / "benchmarks" / "results" / "compat_coverage.json").read_text(encoding="utf-8")
        )["bloodb_version"]
        expected_bench_ver = json.loads(
            (REPO_ROOT / "benchmarks" / "results" / "bench_compare.json").read_text(encoding="utf-8")
        )["provenance"]["bloodb_version"]

        for bump in ("patch", "minor", "major"):
            expected_ver = release.bump_semver(cur_ssot_ver, bump)
            with self.subTest(bump=bump, expected_ver=expected_ver):
                with tempfile.TemporaryDirectory() as tmp:
                    repo_copy = Path(tmp) / "bloodb"
                    shutil.copytree(
                        REPO_ROOT,
                        repo_copy,
                        ignore=shutil.ignore_patterns(".git", "dist", "node_modules", "__pycache__", ".blood"),
                    )
                    manifest_path = repo_copy / "scripts" / "release_manifest.json"
                    bench_before = (repo_copy / "benchmarks" / "results" / "bench_compare.json").read_bytes()
                    compat_before = (repo_copy / "benchmarks" / "results" / "compat_coverage.json").read_bytes()

                    prep_out = io.StringIO()
                    with mock.patch("sys.stdout", prep_out):
                        rc_prep = release.main(
                            ["--repo-root", str(repo_copy), "prepare", "--bump", bump]
                        )
                    self.assertEqual(rc_prep, 0)
                    self.assertIn("--update-scorecard", prep_out.getvalue())

                    sync_res = release.cmd_sync(repo_copy, manifest_path)
                    self.assertGreaterEqual(sync_res["protected_verified"], 2)

                    # Measured artifacts must remain untouched
                    self.assertEqual(
                        (repo_copy / "benchmarks" / "results" / "bench_compare.json").read_bytes(),
                        bench_before,
                    )
                    self.assertEqual(
                        (repo_copy / "benchmarks" / "results" / "compat_coverage.json").read_bytes(),
                        compat_before,
                    )

                    # Site metadata separates updated product version from measured provenance
                    site_meta = json.loads(
                        (repo_copy / "site" / "data" / "site_meta.json").read_text(encoding="utf-8")
                    )
                    self.assertEqual(site_meta["bloodb_version"], expected_ver)
                    self.assertEqual(site_meta["compat_bloodb_version"], expected_compat_ver)
                    self.assertEqual(site_meta["bench_bloodb_version"], expected_bench_ver)
                    self.assertNotEqual(expected_ver, expected_compat_ver)

                    site_compat = json.loads(
                        (repo_copy / "site" / "data" / "compat_coverage.json").read_text(encoding="utf-8")
                    )
                    self.assertEqual(site_compat["bloodb_version"], expected_compat_ver)
                    self.assertEqual(site_compat["provenance"]["bloodb_version"], expected_compat_ver)

                    # Default check should pass with 0 unmanaged versions and report provenance staleness + hint
                    check_res = release.cmd_check(repo_copy, manifest_path)
                    self.assertEqual(check_res["version"], expected_ver)
                    self.assertEqual(
                        check_res["unmanaged_versions"],
                        [],
                        f"Unexpected unmanaged versions after --bump {bump}: {check_res['unmanaged_versions']}",
                    )
                    self.assertTrue(check_res["ok"], f"Unexpected default check errors: {check_res['errors']}")
                    self.assertEqual(check_res["errors"], [])
                    self.assertEqual(len(check_res["provenance_warnings"]), 1)
                    self.assertIn("benchmarks/results/compat_coverage.json", check_res["provenance_warnings"][0])
                    self.assertTrue(
                        any("--update-scorecard" in h for h in check_res["hints"]),
                        f"Expected --update-scorecard hint, got: {check_res['hints']}",
                    )

                    # Default CLI check exits 0 and prints the provenance notice + hint
                    out_buf = io.StringIO()
                    with mock.patch("sys.stdout", out_buf):
                        rc_check = release.main(["--repo-root", str(repo_copy), "check"])
                    self.assertEqual(rc_check, 0)
                    self.assertIn("[PROVENANCE NOTICE]", out_buf.getvalue())
                    self.assertIn("--update-scorecard", out_buf.getvalue())

                    # Strict provenance gate fails closed until compat_coverage.json is re-verified
                    strict_res = release.cmd_check(repo_copy, manifest_path, strict_provenance=True)
                    self.assertFalse(strict_res["ok"])
                    self.assertEqual(len(strict_res["errors"]), 1)
                    self.assertIn("benchmarks/results/compat_coverage.json", strict_res["errors"][0])
                    self.assertTrue(
                        any("--update-scorecard" in h for h in strict_res["hints"]),
                        f"Expected --update-scorecard hint, got: {strict_res['hints']}",
                    )

                    err_buf = io.StringIO()
                    with mock.patch("sys.stderr", err_buf):
                        rc_strict = release.main(
                            ["--repo-root", str(repo_copy), "check", "--strict-provenance"]
                        )
                    self.assertEqual(rc_strict, 1)
                    self.assertIn("--update-scorecard", err_buf.getvalue())

                    # Verify README / npm/README / site/index.html keep safety wording without stale v0.3 notices
                    readme_text = (repo_copy / "README.md").read_text(encoding="utf-8")
                    self.assertIn(f'alt="Version {expected_ver}"', readme_text)
                    self.assertIn("NOT recommended for production deployments yet", readme_text)
                    self.assertNotIn("BlooDB v0.3 is NOT recommended", readme_text)
                    self.assertNotIn("Status: v0.3 test-ready", readme_text)

                    npm_readme = (repo_copy / "npm" / "README.md").read_text(encoding="utf-8")
                    self.assertIn("`v0.3.1+`", npm_readme)
                    self.assertIn("**not recommended for production**", npm_readme)
                    self.assertNotIn("BlooDB v0.3 is **not recommended", npm_readme)

                    site_html = (repo_copy / "site" / "index.html").read_text(encoding="utf-8")
                    self.assertIn("not recommended for production deployments yet", site_html)
                    self.assertNotIn("BlooDB v0.3 is intended", site_html)
                    self.assertNotIn("v0.3 scope and safety boundaries", site_html)

    def test_release_workflow_tag_path_enforces_strict_provenance(self) -> None:
        release_wf_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
        ci_wf_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"

        release_wf = ve.validate_yaml_structure(
            release_wf_path.read_text(encoding="utf-8"), str(release_wf_path)
        )
        ci_wf = ve.validate_yaml_structure(
            ci_wf_path.read_text(encoding="utf-8"), str(ci_wf_path)
        )

        # Locate parity and tag-verification steps in release.yml prepare job
        prepare_steps = release_wf["jobs"]["prepare"]["steps"]
        release_parity_idx: int | None = None
        release_parity_cmd: str | None = None
        tag_verify_idx: int | None = None
        for idx, step in enumerate(prepare_steps):
            run_cmd = str(step.get("run", ""))
            if "scripts/verify_version_parity.py" in run_cmd:
                release_parity_idx = idx
                release_parity_cmd = run_cmd.strip()
            if "scripts/verify_release.py" in run_cmd:
                tag_verify_idx = idx

        self.assertIsNotNone(
            release_parity_cmd,
            ".github/workflows/release.yml prepare job must run scripts/verify_version_parity.py",
        )
        self.assertIsNotNone(
            tag_verify_idx,
            ".github/workflows/release.yml prepare job must run scripts/verify_release.py",
        )
        assert release_parity_idx is not None and tag_verify_idx is not None
        assert release_parity_cmd is not None
        self.assertLess(
            release_parity_idx,
            tag_verify_idx,
            "Strict provenance parity gate must run before tag resolution/publication",
        )

        release_argv = shlex.split(release_parity_cmd)
        self.assertEqual(release_argv[:2], ["python3", "scripts/verify_version_parity.py"])
        self.assertIn("--strict-provenance", release_argv[2:])
        release_parity_args = release_argv[2:]

        # Ordinary PR checks in ci.yml must remain notice-only (no --strict-provenance)
        ci_steps = ci_wf["jobs"]["verify"]["steps"]
        ci_parity_cmd: str | None = None
        saw_release_check = False
        saw_compat_check = False
        saw_site_check = False
        for step in ci_steps:
            run_cmd = str(step.get("run", "")).strip()
            if run_cmd.startswith("python3 scripts/verify_version_parity.py") and "--binary" not in run_cmd:
                ci_parity_cmd = run_cmd
                self.assertNotIn("--strict-provenance", run_cmd)
            elif run_cmd.startswith("python3 scripts/release.py check"):
                saw_release_check = True
                self.assertNotIn("--strict-provenance", run_cmd)
            elif run_cmd.startswith("python3 scripts/mongo_compat/compat_coverage.py check"):
                saw_compat_check = True
                self.assertNotIn("--strict-provenance", run_cmd)
            elif run_cmd.startswith("python3 scripts/build_site.py check"):
                saw_site_check = True

        self.assertIsNotNone(ci_parity_cmd, ".github/workflows/ci.yml must run static verify_version_parity.py")
        self.assertTrue(saw_release_check, ".github/workflows/ci.yml must run scripts/release.py check")
        self.assertTrue(saw_compat_check, ".github/workflows/ci.yml must run compat_coverage.py check")
        self.assertTrue(saw_site_check, ".github/workflows/ci.yml must run scripts/build_site.py check")
        assert ci_parity_cmd is not None
        ci_parity_args = shlex.split(ci_parity_cmd)[2:]

        # Live repo always passes ordinary CI static parity check (whether provenance is aligned or notice-only)
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(vvp.main(["--repo-root", str(REPO_ROOT), *ci_parity_args]), 0)

        # After `prepare --bump minor` + `sync`, measured files stay untouched:
        # CI's ordinary PR check exits 0 with a provenance notice, while release.yml's tag gate exits 1.
        # Once compat_coverage.json matches the bumped product version and artifacts are re-synced,
        # both ordinary CI (without notice) and release.yml's --strict-provenance gate exit 0.
        with tempfile.TemporaryDirectory() as tmp:
            repo_copy = Path(tmp) / "bloodb"
            shutil.copytree(
                REPO_ROOT,
                repo_copy,
                ignore=shutil.ignore_patterns(".git", "dist", "node_modules", "__pycache__", ".blood"),
            )
            manifest_path = repo_copy / "scripts" / "release_manifest.json"
            compat_before = (repo_copy / "benchmarks" / "results" / "compat_coverage.json").read_bytes()
            bench_before = (repo_copy / "benchmarks" / "results" / "bench_compare.json").read_bytes()

            with mock.patch("sys.stdout", io.StringIO()):
                rc_prep = release.main(["--repo-root", str(repo_copy), "prepare", "--bump", "minor"])
            self.assertEqual(rc_prep, 0)
            release.cmd_sync(repo_copy, manifest_path)

            self.assertEqual(
                (repo_copy / "benchmarks" / "results" / "compat_coverage.json").read_bytes(),
                compat_before,
            )
            self.assertEqual(
                (repo_copy / "benchmarks" / "results" / "bench_compare.json").read_bytes(),
                bench_before,
            )

            ci_out = io.StringIO()
            with mock.patch("sys.stdout", ci_out):
                rc_ci = vvp.main(["--repo-root", str(repo_copy), *ci_parity_args])
            self.assertEqual(rc_ci, 0)
            self.assertIn("[PROVENANCE NOTICE]", ci_out.getvalue())

            rel_err = io.StringIO()
            with mock.patch("sys.stderr", rel_err):
                rc_rel = vvp.main(["--repo-root", str(repo_copy), *release_parity_args])
            self.assertEqual(rc_rel, 1)
            self.assertIn("compat_coverage.json", rel_err.getvalue())

            # Align compat_coverage.json provenance to the bumped product version and re-render/sync
            bumped_ver = vvp.pr.read_package_version(repo_copy)
            compat_path = repo_copy / "benchmarks" / "results" / "compat_coverage.json"
            compat_data = json.loads(compat_path.read_text(encoding="utf-8"))
            compat_data["bloodb_version"] = bumped_ver
            compat_path.write_text(json.dumps(compat_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            subprocess.run(
                [
                    sys.executable,
                    str(repo_copy / "scripts" / "mongo_compat" / "compat_coverage.py"),
                    "--repo-root",
                    str(repo_copy),
                    "render",
                    "--write",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            release.cmd_sync(repo_copy, manifest_path)

            ci_aligned_out = io.StringIO()
            with mock.patch("sys.stdout", ci_aligned_out):
                rc_ci_aligned = vvp.main(["--repo-root", str(repo_copy), *ci_parity_args])
            self.assertEqual(rc_ci_aligned, 0)
            self.assertNotIn("[PROVENANCE NOTICE]", ci_aligned_out.getvalue())

            with mock.patch("sys.stdout", io.StringIO()):
                rc_rel_aligned = vvp.main(["--repo-root", str(repo_copy), *release_parity_args])
            self.assertEqual(rc_rel_aligned, 0)

            with mock.patch("sys.stdout", io.StringIO()):
                rc_release_check_strict = release.main(
                    ["--repo-root", str(repo_copy), "check", "--strict-provenance"]
                )
            self.assertEqual(rc_release_check_strict, 0)

            compat_check_strict = subprocess.run(
                [
                    sys.executable,
                    str(repo_copy / "scripts" / "mongo_compat" / "compat_coverage.py"),
                    "--repo-root",
                    str(repo_copy),
                    "check",
                    "--strict-provenance",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(compat_check_strict.returncode, 0, msg=compat_check_strict.stderr)
            self.assertNotIn("Note: compat_coverage.json was measured on", compat_check_strict.stdout)

    def _add_valid_workflows(self, root: Path) -> None:
        wf_dir = root / ".github" / "workflows"
        wf_dir.mkdir(parents=True, exist_ok=True)
        checkout_sha = "3d3c42e5aac5ba805825da76410c181273ba90b1"
        (wf_dir / "ci.yml").write_text(
            (
                "name: CI\n"
                "on:\n"
                "  pull_request:\n"
                "permissions:\n"
                "  contents: read\n"
                "jobs:\n"
                "  verify:\n"
                "    runs-on: ubuntu-24.04\n"
                "    steps:\n"
                "      - name: Checkout\n"
                f"        uses: actions/checkout@{checkout_sha} # v4.4.0\n"
            ),
            encoding="utf-8",
        )
        (wf_dir / "release.yml").write_text(
            (
                "name: Release\n"
                "on:\n"
                "  push:\n"
                "    tags:\n"
                "      - 'v*'\n"
                "permissions:\n"
                "  contents: read\n"
                "jobs:\n"
                "  publish-npm:\n"
                "    runs-on: ubuntu-24.04\n"
                "    permissions:\n"
                "      contents: read\n"
                "      id-token: write\n"
                "    steps:\n"
                "      - name: Checkout\n"
                f"        uses: actions/checkout@{checkout_sha} # v4.4.0\n"
                "      - name: Publish\n"
                "        run: echo ok\n"
            ),
            encoding="utf-8",
        )

    def test_audit_offline_happy_path_and_json_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            # Align bench_compare.json with SSOT for a clean zero-warning pass
            (root / "benchmarks" / "results" / "bench_compare.json").write_text(
                json.dumps({"provenance": {"bloodb_version": "0.3.2"}}, indent=2) + "\n",
                encoding="utf-8",
            )
            self._add_valid_workflows(root)

            with mock.patch.object(release.build_site, "check_site", return_value=[]):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = release.main(
                        [
                            "--repo-root",
                            str(root),
                            "--manifest",
                            str(manifest_path),
                            "audit",
                            "--json",
                            "--repo",
                            "heishi1HUMANITY/bloodb",
                        ]
                    )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["version"], "0.3.2")
            self.assertEqual(payload["repo"], "heishi1HUMANITY/bloodb")
            self.assertFalse(payload["online"])
            self.assertFalse(payload["strict"])
            self.assertEqual(payload["summary"], {"pass": 5, "warn": 0, "fail": 0, "total": 5})

            expected_ids = [
                "version_parity",
                "provenance_freshness",
                "changelog_integrity",
                "site_sync",
                "workflow_security",
            ]
            self.assertEqual([c["id"] for c in payload["checks"]], expected_ids)
            for chk in payload["checks"]:
                self.assertEqual(chk["scope"], "offline")
                self.assertEqual(chk["status"], "pass")
                self.assertIn("summary", chk)
                self.assertIsInstance(chk["details"], dict)
                self.assertEqual(chk["errors"], [])
                self.assertEqual(chk["warnings"], [])

        # Real repo offline audit passes (with expected bench_compare provenance warning)
        out_buf = io.StringIO()
        with mock.patch("sys.stdout", out_buf):
            rc_real = release.main(["--json", "audit"])
        self.assertEqual(rc_real, 0)
        real_payload = json.loads(out_buf.getvalue())
        self.assertTrue(real_payload["ok"])
        self.assertEqual(real_payload["summary"]["fail"], 0)
        self.assertEqual(real_payload["summary"]["total"], 5)

    def test_audit_strict_fails_on_stale_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            # Default _write_fake_repo has bench_compare.json at 0.3.1 vs SSOT 0.3.2
            self._add_valid_workflows(root)

            with mock.patch.object(release.build_site, "check_site", return_value=[]):
                # Non-strict: warning allowed, exits 0
                out_default = io.StringIO()
                with mock.patch("sys.stdout", out_default):
                    rc_default = release.main(
                        ["--repo-root", str(root), "audit", "--json"]
                    )
                self.assertEqual(rc_default, 0)
                default_data = json.loads(out_default.getvalue())
                self.assertTrue(default_data["ok"])
                prov_default = next(c for c in default_data["checks"] if c["id"] == "provenance_freshness")
                self.assertEqual(prov_default["status"], "warn")
                self.assertTrue(any("bench_compare.json" in w for w in prov_default["warnings"]))

                # Strict: stale provenance fails closed, exits 1
                out_strict = io.StringIO()
                with mock.patch("sys.stdout", out_strict):
                    rc_strict = release.main(
                        ["--repo-root", str(root), "audit", "--strict", "--json"]
                    )
                self.assertEqual(rc_strict, 1)
                strict_data = json.loads(out_strict.getvalue())
                self.assertFalse(strict_data["ok"])
                prov_strict = next(c for c in strict_data["checks"] if c["id"] == "provenance_freshness")
                self.assertEqual(prov_strict["status"], "fail")
                self.assertTrue(any("bench_compare.json" in e for e in prov_strict["errors"]))

    def test_audit_workflow_security_checks(self) -> None:
        checkout_sha = "3d3c42e5aac5ba805825da76410c181273ba90b1"

        # 1. Unpinned action tag fails
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._add_valid_workflows(root)
            (root / ".github" / "workflows" / "ci.yml").write_text(
                (
                    "name: CI\n"
                    "on:\n"
                    "  pull_request:\n"
                    "permissions:\n"
                    "  contents: read\n"
                    "jobs:\n"
                    "  verify:\n"
                    "    runs-on: ubuntu-24.04\n"
                    "    steps:\n"
                    "      - name: Checkout\n"
                    "        uses: actions/checkout@v4\n"
                ),
                encoding="utf-8",
            )
            chk = release._audit_workflow_security(root)
            self.assertEqual(chk["status"], "fail")
            self.assertTrue(any("unpinned action" in e for e in chk["errors"]))

        # 2. Missing top-level permissions fails
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._add_valid_workflows(root)
            (root / ".github" / "workflows" / "ci.yml").write_text(
                (
                    "name: CI\n"
                    "on:\n"
                    "  pull_request:\n"
                    "jobs:\n"
                    "  verify:\n"
                    "    runs-on: ubuntu-24.04\n"
                    "    steps:\n"
                    "      - name: Checkout\n"
                    f"        uses: actions/checkout@{checkout_sha}\n"
                ),
                encoding="utf-8",
            )
            chk = release._audit_workflow_security(root)
            self.assertEqual(chk["status"], "fail")
            self.assertTrue(any("permissions" in e for e in chk["errors"]))

        # 3. release.yml referencing NPM_TOKEN fails
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._add_valid_workflows(root)
            (root / ".github" / "workflows" / "release.yml").write_text(
                (
                    "name: Release\n"
                    "on:\n"
                    "  push:\n"
                    "    tags:\n"
                    "      - 'v*'\n"
                    "permissions:\n"
                    "  contents: read\n"
                    "jobs:\n"
                    "  publish-npm:\n"
                    "    runs-on: ubuntu-24.04\n"
                    "    permissions:\n"
                    "      contents: read\n"
                    "      id-token: write\n"
                    "    steps:\n"
                    "      - name: Publish\n"
                    "        env:\n"
                    "          NODE_AUTH_TOKEN: ${{ secrets.NPM_TOKEN }}\n"
                    "        run: npm publish\n"
                ),
                encoding="utf-8",
            )
            chk = release._audit_workflow_security(root)
            self.assertEqual(chk["status"], "fail")
            self.assertTrue(any("NPM_TOKEN" in e for e in chk["errors"]))

        # 4. release.yml missing id-token: write fails
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._add_valid_workflows(root)
            (root / ".github" / "workflows" / "release.yml").write_text(
                (
                    "name: Release\n"
                    "on:\n"
                    "  push:\n"
                    "    tags:\n"
                    "      - 'v*'\n"
                    "permissions:\n"
                    "  contents: read\n"
                    "jobs:\n"
                    "  publish-npm:\n"
                    "    runs-on: ubuntu-24.04\n"
                    "    permissions:\n"
                    "      contents: read\n"
                    "    steps:\n"
                    "      - name: Checkout\n"
                    f"        uses: actions/checkout@{checkout_sha}\n"
                ),
                encoding="utf-8",
            )
            chk = release._audit_workflow_security(root)
            self.assertEqual(chk["status"], "fail")
            self.assertTrue(any("id-token: write" in e for e in chk["errors"]))

    def test_audit_online_checks_pass_and_drift_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = _write_fake_repo(root, "0.3.2")
            (root / "benchmarks" / "results" / "bench_compare.json").write_text(
                json.dumps({"provenance": {"bloodb_version": "0.3.2"}}, indent=2) + "\n",
                encoding="utf-8",
            )
            self._add_valid_workflows(root)

            good_release = {
                "tagName": "v0.3.2",
                "isDraft": False,
                "isPrerelease": False,
                "url": "https://github.com/heishi1HUMANITY/bloodb/releases/tag/v0.3.2",
                "assets": [
                    {"name": "SHA256SUMS.txt"},
                    {"name": "bloodb-v0.3.2-linux-x64.tar.gz"},
                    {"name": "bloodb-v0.3.2-linux-arm64.tar.gz"},
                    {"name": "bloodb-v0.3.2-darwin-arm64.tar.gz"},
                ],
            }

            # Happy path: all 8 checks pass
            with (
                mock.patch.object(release.build_site, "check_site", return_value=[]),
                mock.patch.object(release, "_query_git_release_tags", return_value=["v0.3.1", "v0.3.2"]),
                mock.patch.object(release, "_fetch_github_release", return_value=good_release),
                mock.patch.object(release, "_fetch_npm_latest_version", return_value="0.3.2"),
            ):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = release.main(
                        [
                            "--repo-root",
                            str(root),
                            "--manifest",
                            str(manifest_path),
                            "audit",
                            "--online",
                            "--json",
                            "--repo",
                            "heishi1HUMANITY/bloodb",
                        ]
                    )
            self.assertEqual(rc, 0)
            ok_data = json.loads(buf.getvalue())
            self.assertTrue(ok_data["ok"])
            self.assertTrue(ok_data["online"])
            self.assertEqual(ok_data["summary"], {"pass": 8, "warn": 0, "fail": 0, "total": 8})

            # Drift & missing asset: missing darwin-arm64 tarball + npm version drift
            missing_asset_release = {
                **good_release,
                "assets": [
                    {"name": "SHA256SUMS.txt"},
                    {"name": "bloodb-v0.3.2-linux-x64.tar.gz"},
                    {"name": "bloodb-v0.3.2-linux-arm64.tar.gz"},
                ],
            }
            with (
                mock.patch.object(release.build_site, "check_site", return_value=[]),
                mock.patch.object(release, "_query_git_release_tags", return_value=["v0.3.1"]),
                mock.patch.object(release, "_fetch_github_release", return_value=missing_asset_release),
                mock.patch.object(release, "_fetch_npm_latest_version", return_value="0.3.1"),
            ):
                buf_fail = io.StringIO()
                with mock.patch("sys.stdout", buf_fail):
                    rc_fail = release.main(
                        [
                            "--repo-root",
                            str(root),
                            "--manifest",
                            str(manifest_path),
                            "audit",
                            "--online",
                            "--json",
                            "--repo",
                            "heishi1HUMANITY/bloodb",
                        ]
                    )
            self.assertEqual(rc_fail, 1)
            fail_data = json.loads(buf_fail.getvalue())
            self.assertFalse(fail_data["ok"])
            by_id = {c["id"]: c for c in fail_data["checks"]}
            self.assertEqual(by_id["online_git_tag"]["status"], "fail")
            self.assertEqual(by_id["online_github_release"]["status"], "fail")
            self.assertIn("bloodb-v0.3.2-darwin-arm64.tar.gz", by_id["online_github_release"]["details"]["missing_assets"])
            self.assertEqual(by_id["online_npm_registry"]["status"], "fail")
            self.assertEqual(by_id["online_npm_registry"]["details"]["published_version"], "0.3.1")

            # Fail closed on online network/gh errors
            with (
                mock.patch.object(release.build_site, "check_site", return_value=[]),
                mock.patch.object(release, "_query_git_release_tags", return_value=["v0.3.2"]),
                mock.patch.object(release, "_fetch_github_release", side_effect=RuntimeError("gh unavailable")),
                mock.patch.object(release, "_fetch_npm_latest_version", side_effect=RuntimeError("network error")),
            ):
                err_res = release.cmd_audit(root, manifest_path, online=True, repo="heishi1HUMANITY/bloodb")
            self.assertFalse(err_res["ok"])
            err_by_id = {c["id"]: c for c in err_res["checks"]}
            self.assertEqual(err_by_id["online_github_release"]["status"], "fail")
            self.assertEqual(err_by_id["online_npm_registry"]["status"], "fail")

            # Stable SSOT marked as prerelease on GitHub Release must fail closed
            prerelease_release = {
                **good_release,
                "tagName": "v0.3.2",
                "isDraft": False,
                "isPrerelease": True,
            }
            with (
                mock.patch.object(release.build_site, "check_site", return_value=[]),
                mock.patch.object(release, "_query_git_release_tags", return_value=["v0.3.2"]),
                mock.patch.object(release, "_fetch_github_release", return_value=prerelease_release),
                mock.patch.object(release, "_fetch_npm_latest_version", return_value="0.3.2"),
            ):
                pre_res = release.cmd_audit(root, manifest_path, online=True, repo="heishi1HUMANITY/bloodb")
            self.assertFalse(pre_res["ok"])
            pre_chk = next(c for c in pre_res["checks"] if c["id"] == "online_github_release")
            self.assertEqual(pre_chk["status"], "fail")
            self.assertTrue(pre_chk["details"]["is_prerelease"])
            self.assertTrue(any("prerelease" in e.lower() for e in pre_chk["errors"]))

            # Mismatched or missing tagName on GitHub Release must fail closed
            for bad_tag in ("v0.3.1", None):
                bad_tag_release = {**good_release}
                if bad_tag is None:
                    bad_tag_release.pop("tagName")
                else:
                    bad_tag_release["tagName"] = bad_tag
                with mock.patch.object(release, "_fetch_github_release", return_value=bad_tag_release):
                    tag_chk = release._audit_online_github_release("heishi1HUMANITY/bloodb", "0.3.2")
                self.assertEqual(tag_chk["status"], "fail")
                self.assertTrue(any("tagName" in e for e in tag_chk["errors"]))

    def test_release_audit_workflow_yaml_permissions_and_pins(self) -> None:
        audit_wf_path = REPO_ROOT / ".github" / "workflows" / "release-audit.yml"
        self.assertTrue(audit_wf_path.is_file(), "Missing .github/workflows/release-audit.yml")
        raw_text = audit_wf_path.read_text(encoding="utf-8")
        wf = ve.validate_yaml_structure(raw_text, str(audit_wf_path))

        # Least-privilege permissions
        self.assertEqual(wf.get("permissions"), {"contents": "read"})

        # Triggers: weekly schedule + workflow_dispatch with online/strict boolean inputs
        on_cfg = wf.get("on", wf.get(True))
        self.assertIsInstance(on_cfg, dict)
        assert isinstance(on_cfg, dict)
        schedules = on_cfg.get("schedule")
        self.assertIsInstance(schedules, list)
        assert isinstance(schedules, list)
        self.assertTrue(any(isinstance(s, dict) and s.get("cron") == "0 6 * * 1" for s in schedules))

        dispatch = on_cfg.get("workflow_dispatch")
        self.assertIsInstance(dispatch, dict)
        assert isinstance(dispatch, dict)
        inputs = dispatch.get("inputs")
        self.assertIsInstance(inputs, dict)
        assert isinstance(inputs, dict)
        self.assertEqual(inputs["online"]["type"], "boolean")
        self.assertIn(inputs["online"]["default"], (True, "true"))
        self.assertEqual(inputs["strict"]["type"], "boolean")
        self.assertIn(inputs["strict"]["default"], (False, "false"))

        # SHA-pinned actions matching ci.yml/release.yml and audit command + step summary
        ci_wf = ve.validate_yaml_structure(
            (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"),
            ".github/workflows/ci.yml",
        )
        ci_checkout = ci_wf["jobs"]["verify"]["steps"][0]["uses"]

        jobs = wf["jobs"]
        self.assertIn("audit", jobs)
        steps = jobs["audit"]["steps"]
        checkout_steps = [s for s in steps if isinstance(s, dict) and "uses" in s]
        self.assertGreaterEqual(len(checkout_steps), 1)
        for step in checkout_steps:
            self.assertTrue(release._is_sha_pinned_action(step["uses"]))
        self.assertEqual(checkout_steps[0]["uses"], ci_checkout)

        run_steps = [s for s in steps if isinstance(s, dict) and "run" in s]
        self.assertTrue(any("scripts/release.py" in s["run"] and "GITHUB_STEP_SUMMARY" in s["run"] for s in run_steps))
        self.assertTrue(
            any(
                isinstance(s.get("env"), dict) and "GH_TOKEN" in s["env"]
                for s in run_steps
            )
        )


if __name__ == "__main__":
    unittest.main()
