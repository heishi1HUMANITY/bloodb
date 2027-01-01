#!/usr/bin/env python3
"""Unit tests for scripts/release.py and scripts/release_manifest.json."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import release  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
