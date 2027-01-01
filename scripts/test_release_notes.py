"""Unit tests for scripts/release_notes.py."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pr  # noqa: E402
import release_notes as rn  # noqa: E402


SAMPLE_CHANGELOG = """# Changelog

All notable changes are documented in this file.

## [Unreleased]

## [1.1.0] - 2026-11-15

### Features
- Added structured query planner ([#10](https://github.com/example/repo/pull/10))

## [1.0.0] - 2026-10-01

### Features
- Initial release ([#1](https://github.com/example/repo/pull/1))

[unreleased]: https://github.com/example/repo/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/example/repo/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/example/repo/releases/tag/v1.0.0
"""


class ReleaseNotesTests(unittest.TestCase):
    def _run_cli(
        self,
        *cli_args: str,
        input_text: str | None = None,
        expect_returncode: int | None = 0,
    ) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "release_notes.py"), *cli_args],
            input=input_text,
            text=True,
            capture_output=True,
            check=False,
        )
        if expect_returncode is not None:
            self.assertEqual(
                proc.returncode,
                expect_returncode,
                f"release_notes.py {' '.join(cli_args)} exited with {proc.returncode} "
                f"(expected {expect_returncode})\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
        return proc

    def test_argparse_help_formatting_top_level_and_subcommands(self):
        # Directly format top-level help (catches unescaped '%' on all Python versions,
        # including Python 3.12 where argparse formats help lazily and 3.14+/3.15 where it is eager).
        parser = rn._build_parser()
        top_help = parser.format_help()
        self.assertIn("100% PR coverage", top_help)

        # Verify CLI --help succeeds for top-level and every subcommand.
        proc_top = self._run_cli("--help")
        self.assertIn("100% PR coverage", proc_top.stdout)
        for subcmd in ("generate", "extract", "check"):
            with self.subTest(subcommand=subcmd):
                proc_sub = self._run_cli(subcmd, "--help")
                self.assertIn(f" {subcmd} ", proc_sub.stdout)

    def test_categorization_conventional_commits_and_labels(self):
        cases = [
            (rn.PullRequest(1, "feat: add streaming backup"), "Features"),
            (rn.PullRequest(2, "fix(wal): handle torn EOF frame"), "Bug Fixes"),
            (rn.PullRequest(3, "perf(pager): cache decoded pages"), "Performance"),
            (rn.PullRequest(4, "docs: expand CLI reference"), "Documentation"),
            (rn.PullRequest(5, "chore(ci): update workflow cache key"), "Maintenance"),
            (rn.PullRequest(6, "feat(wire): support $regex options"), "Compatibility"),
            (rn.PullRequest(7, "compat: align ObjectId sorting"), "Compatibility"),
            (rn.PullRequest(8, "Update README wording", labels=("docs",)), "Documentation"),
            (rn.PullRequest(9, "Harden token parser", labels=("security",)), "Security"),
            (rn.PullRequest(10, "Misc cleanup without prefix"), "Maintenance"),
            # Labels override conventional prefix
            (rn.PullRequest(11, "chore: tune index scan", labels=("performance",)), "Performance"),
            # Breaking markers take highest priority
            (rn.PullRequest(12, "feat!: drop legacy format"), "Breaking Changes"),
            (rn.PullRequest(13, "fix: tighten auth", labels=("breaking-change",)), "Breaking Changes"),
            (rn.PullRequest(14, "refactor: change flag", body="BREAKING CHANGE: old flag removed"), "Breaking Changes"),
        ]
        for pr_obj, expected in cases:
            with self.subTest(pr=pr_obj.number, title=pr_obj.title):
                self.assertEqual(rn.categorize_pr(pr_obj), expected)

    def test_parse_prs_payload_gh_and_fixture_formats_and_validation(self):
        gh_payload = [
            {
                "number": 42,
                "title": "feat: add export flag",
                "body": "Details",
                "labels": [{"name": "enhancement"}],
                "url": "https://github.com/example/repo/pull/42",
                "author": {"login": "alice"},
                "mergedAt": "2026-12-01T00:00:00Z",
                "mergeCommit": {"oid": "abc123"},
            }
        ]
        parsed = rn.parse_prs_payload(gh_payload, repo="example/repo")
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].number, 42)
        self.assertEqual(parsed[0].labels, ("enhancement",))
        self.assertEqual(parsed[0].author, "alice")
        self.assertEqual(parsed[0].commit_sha, "abc123")

        obj_payload = {
            "prs": [
                {"number": 43, "title": "fix: guard null pointer", "labels": ["bug"]},
            ]
        }
        parsed_obj = rn.parse_prs_payload(obj_payload, repo="example/repo")
        self.assertEqual(parsed_obj[0].url, "https://github.com/example/repo/pull/43")
        self.assertEqual(parsed_obj[0].labels, ("bug",))

        # Duplicate PR number fails closed
        with self.assertRaisesRegex(ValueError, "Duplicate PR number #43"):
            rn.parse_prs_payload(
                [{"number": 43, "title": "a"}, {"number": 43, "title": "b"}],
                repo="example/repo",
            )

        # Invalid number or empty title fails closed
        with self.assertRaises(ValueError):
            rn.parse_prs_payload([{"number": 0, "title": "a"}])
        with self.assertRaises(ValueError):
            rn.parse_prs_payload([{"number": 1, "title": "   "}])

    def test_pr_coverage_enforcement_including_release_note_skip(self):
        prs = [
            rn.PullRequest(101, "feat: add snapshot command"),
            rn.PullRequest(102, "fix: prevent duplicate index key"),
            rn.PullRequest(103, "chore: bump lint config", labels=("release-note:skip",)),
            rn.PullRequest(104, "ci: tweak runner timeout", body="Internal CI tweak.\n\nrelease-note:skip\n"),
        ]
        notes_complete = (
            "### Features\n"
            "- Add snapshot command ([#101](https://github.com/example/repo/pull/101))\n\n"
            "### Bug Fixes\n"
            "- Prevent duplicate index key (#102)\n"
        )
        covered, skipped, uncovered = rn.check_pr_coverage(prs, notes_complete)
        self.assertEqual(covered, [101, 102])
        self.assertEqual(skipped, [103, 104])
        self.assertEqual(uncovered, [])

        # Missing #102 fails coverage check
        notes_missing = "### Features\n- Add snapshot command (#101)\n"
        covered2, skipped2, uncovered2 = rn.check_pr_coverage(prs, notes_missing)
        self.assertEqual(covered2, [101])
        self.assertEqual(skipped2, [103, 104])
        self.assertEqual([p.number for p in uncovered2], [102])

        # Word boundary check: #1020 must NOT satisfy coverage for #102
        notes_collision = "### Features\n- Add snapshot command (#101)\n- Other (#1020)\n"
        _, _, uncovered3 = rn.check_pr_coverage(prs, notes_collision)
        self.assertEqual([p.number for p in uncovered3], [102])

    def test_breaking_change_migration_requirements_pass_and_fail(self):
        with tempfile.TemporaryDirectory() as td:
            mig_doc = Path(td) / "migration.md"
            mig_doc.write_text(
                "# Migration Guide\n\n"
                "## Upgrading from v1.1: Backup & Root Confinement\n\n"
                "Configure `--backup-dir` before upgrading (see #204).\n",
                encoding="utf-8",
            )

            # 1. Pass: PR body has ## Migration section
            pr_body_section = rn.PullRequest(
                201,
                "feat!: require explicit config flag",
                body="Summary.\n\n## Migration\nPass `--config /path/to/file` on startup.\n",
            )
            self.assertEqual(rn.check_breaking_migrations([pr_body_section], mig_doc), [])

            # 2. Pass: PR body has Migration: field
            pr_body_field = rn.PullRequest(
                202,
                "refactor: remove legacy endpoint",
                labels=("breaking-change",),
                body="Migration: Switch clients from `/old` to `/v2/api`.",
            )
            self.assertEqual(rn.check_breaking_migrations([pr_body_field], mig_doc), [])

            # 3. Pass: PR body references docs/migration.md with valid GitHub anchor
            pr_doc_anchor = rn.PullRequest(
                203,
                "feat: enforce backup root",
                labels=("breaking",),
                body="BREAKING CHANGE: backup root is mandatory.\nSee docs/migration.md#upgrading-from-v11-backup--root-confinement.",
            )
            self.assertEqual(rn.check_breaking_migrations([pr_doc_anchor], mig_doc), [])

            # 4. Pass: docs/migration.md directly references PR #204
            pr_doc_backref = rn.PullRequest(
                204,
                "fix!: tighten root confinement",
                body="Enforces strict path validation.",
            )
            self.assertEqual(rn.check_breaking_migrations([pr_doc_backref], mig_doc), [])

            # 5. Fail: Breaking PR with no migration notes (even with BREAKING CHANGE footer)
            pr_missing = rn.PullRequest(
                205,
                "feat: drop v1 protocol",
                body="BREAKING CHANGE: v1 wire framing removed.",
            )
            errs = rn.check_breaking_migrations([pr_missing], mig_doc)
            self.assertEqual(len(errs), 1)
            self.assertIn("#205", errs[0])
            self.assertIn("missing migration notes", errs[0])

            # 6. Fail: Placeholder migration notes (TBD / N/A)
            pr_placeholder = rn.PullRequest(
                206,
                "feat!: rename CLI option",
                body="## Migration\nTBD\n",
            )
            errs_ph = rn.check_breaking_migrations([pr_placeholder], mig_doc)
            self.assertEqual(len(errs_ph), 1)
            self.assertIn("#206", errs_ph[0])

            # 7. Fail: Broken anchor in docs/migration.md
            pr_bad_anchor = rn.PullRequest(
                207,
                "feat!: change storage layout",
                body="See docs/migration.md#nonexistent-anchor for details.",
            )
            errs_anchor = rn.check_breaking_migrations([pr_bad_anchor], mig_doc)
            self.assertEqual(len(errs_anchor), 1)
            self.assertIn("missing anchor", errs_anchor[0])

            # 8. Fail: Breaking PR cannot be skipped with release-note:skip
            pr_breaking_skip = rn.PullRequest(
                208,
                "feat!: break API",
                labels=("breaking", "release-note:skip"),
                body="## Migration\nUpgrade clients.",
            )
            errs_skip = rn.check_breaking_migrations([pr_breaking_skip], mig_doc)
            self.assertEqual(len(errs_skip), 1)
            self.assertIn("cannot be excluded", errs_skip[0])

    def test_idempotent_changelog_insertion_and_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            changelog = root / "CHANGELOG.md"
            changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")
            prs_file = root / "prs.json"
            prs_file.write_text(
                json.dumps(
                    [
                        {
                            "number": 50,
                            "title": "feat(cli): add --format json",
                            "labels": [{"name": "feat"}],
                            "url": "https://github.com/example/repo/pull/50",
                        },
                        {
                            "number": 51,
                            "title": "fix: avoid empty cursor batch",
                            "url": "https://github.com/example/repo/pull/51",
                        },
                        {
                            "number": 52,
                            "title": "chore: update CI cache",
                            "labels": [{"name": "release-note:skip"}],
                        },
                    ]
                ),
                encoding="utf-8",
            )

            # 1. --dry-run does not modify CHANGELOG.md
            proc_dry = self._run_cli(
                "--repo-root",
                str(root),
                "generate",
                "--version",
                "1.2.0",
                "--date",
                "2026-12-15",
                "--from-tag",
                "v1.1.0",
                "--repo",
                "example/repo",
                "--prs-json",
                str(prs_file),
                "--write",
                "--dry-run",
                "--json",
            )
            dry_res = json.loads(proc_dry.stdout)
            self.assertTrue(dry_res["dry_run"])
            self.assertFalse(dry_res["wrote_changelog"])
            self.assertTrue(dry_res["changelog_changed"])
            self.assertEqual(changelog.read_text(encoding="utf-8"), SAMPLE_CHANGELOG)

            # 2. First --write inserts section and updates compare links
            proc_write1 = self._run_cli(
                "--repo-root",
                str(root),
                "generate",
                "--version",
                "1.2.0",
                "--date",
                "2026-12-15",
                "--from-tag",
                "v1.1.0",
                "--repo",
                "example/repo",
                "--prs-json",
                str(prs_file),
                "--write",
                "--json",
            )
            write1_res = json.loads(proc_write1.stdout)
            self.assertTrue(write1_res["wrote_changelog"])
            self.assertTrue(write1_res["changelog_changed"])
            after_first = changelog.read_text(encoding="utf-8")
            self.assertEqual(after_first.count("## [1.2.0] - 2026-12-15"), 1)
            self.assertIn("[unreleased]: https://github.com/example/repo/compare/v1.2.0...HEAD", after_first)
            self.assertIn("[1.2.0]: https://github.com/example/repo/compare/v1.1.0...v1.2.0", after_first)
            self.assertIn("#50", after_first)
            self.assertIn("#51", after_first)
            self.assertNotIn("#52", after_first)

            # 3. Second --write is byte-for-byte idempotent (no duplicate section or ref link)
            proc_write2 = self._run_cli(
                "--repo-root",
                str(root),
                "generate",
                "--version",
                "1.2.0",
                "--date",
                "2026-12-15",
                "--from-tag",
                "v1.1.0",
                "--repo",
                "example/repo",
                "--prs-json",
                str(prs_file),
                "--write",
                "--json",
            )
            write2_res = json.loads(proc_write2.stdout)
            self.assertFalse(write2_res["changelog_changed"])
            self.assertEqual(changelog.read_text(encoding="utf-8"), after_first)

            # 4. `check --version 1.2.0` passes with 100% PR coverage
            proc_chk = self._run_cli(
                "--repo-root",
                str(root),
                "check",
                "--version",
                "1.2.0",
                "--prs-json",
                str(prs_file),
                "--json",
            )
            chk_res = json.loads(proc_chk.stdout)
            self.assertTrue(chk_res["ok"])
            self.assertEqual(chk_res["covered_prs"], [50, 51])
            self.assertEqual(chk_res["skipped_prs"], [52])
            self.assertEqual(chk_res["uncovered_prs"], [])

            # 5. Adding an uncovered PR to prs.json causes `check` to fail closed
            prs_with_uncovered = json.loads(prs_file.read_text(encoding="utf-8"))
            prs_with_uncovered.append({"number": 53, "title": "feat: undocumented feature"})
            prs_file.write_text(json.dumps(prs_with_uncovered), encoding="utf-8")
            proc_fail = self._run_cli(
                "--repo-root",
                str(root),
                "check",
                "--version",
                "1.2.0",
                "--prs-json",
                str(prs_file),
                "--json",
                expect_returncode=1,
            )
            fail_res = json.loads(proc_fail.stdout)
            self.assertFalse(fail_res["ok"])
            self.assertEqual([u["number"] for u in fail_res["uncovered_prs"]], [53])

    def test_extract_version_present_missing_empty_prerelease_and_v_prefix(self):
        changelog_text = """# Changelog

## [Unreleased]

## [2.0.0-rc.1] - 2027-01-01

### Features
- Release candidate feature ([#99](https://github.com/example/repo/pull/99))

## [v1.2.0] - 2026-12-20

### Bug Fixes
- Fixed edge case ([#88](https://github.com/example/repo/pull/88))

## [1.2.01] - 2026-12-19

### Features
- Should not collide with 1.2.0

## [1.1.0] - 2026-12-10

<!-- placeholder only -->

## [1.0.0] - 2026-10-01

### Features
- First stable release ([#1](https://github.com/example/repo/pull/1))

[unreleased]: https://github.com/example/repo/compare/v2.0.0-rc.1...HEAD
[1.0.0]: https://github.com/example/repo/releases/tag/v1.0.0
"""
        # v-prefix and bare version both match ## [v1.2.0]
        body_120 = rn.extract_version_notes(changelog_text, "1.2.0")
        self.assertEqual(body_120, "### Bug Fixes\n- Fixed edge case ([#88](https://github.com/example/repo/pull/88))\n")
        self.assertEqual(rn.extract_version_notes(changelog_text, "v1.2.0"), body_120)

        # Prerelease with and without v-prefix
        body_rc = rn.extract_version_notes(changelog_text, "v2.0.0-rc.1")
        self.assertIn("Release candidate feature", body_rc)
        self.assertEqual(rn.extract_version_notes(changelog_text, "2.0.0-rc.1"), body_rc)

        # Final section stops before trailing reference links
        body_100 = rn.extract_version_notes(changelog_text, "1.0.0")
        self.assertIn("First stable release", body_100)
        self.assertNotIn("[unreleased]:", body_100)
        self.assertNotIn("[1.0.0]:", body_100)

        # --include-heading preserves heading line
        with_heading = rn.extract_version_notes(changelog_text, "1.0.0", include_heading=True)
        self.assertTrue(with_heading.startswith("## [1.0.0] - 2026-10-01\n\n### Features"))

        # Missing version fails closed
        with self.assertRaisesRegex(ValueError, "not found"):
            rn.extract_version_notes(changelog_text, "9.9.9")

        # Empty / comment-only section fails closed
        with self.assertRaisesRegex(ValueError, "is empty"):
            rn.extract_version_notes(changelog_text, "1.1.0")

        # Duplicate sections fail closed
        dup_changelog = "## [1.0.0] - 2026-10-01\n- a\n\n## [1.0.0] - 2026-10-02\n- b\n"
        with self.assertRaisesRegex(ValueError, "Duplicate sections"):
            rn.extract_version_notes(dup_changelog, "1.0.0")

        # Invalid SemVer fails closed
        with self.assertRaisesRegex(ValueError, "Invalid SemVer"):
            rn.extract_version_notes(changelog_text, "not-a-version")

    def test_extract_cli_against_repo_changelog_for_current_ssot_version(self):
        current_ver = pr.read_package_version(rn.REPO_ROOT)
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "notes.md"
            proc = self._run_cli(
                "extract",
                "--version",
                f"v{current_ver}",
                "--output",
                str(out_file),
            )
            self.assertEqual(proc.stdout, "")
            notes = out_file.read_text(encoding="utf-8")
            self.assertTrue(notes.strip())
            self.assertIn("### ", notes)
            self.assertNotIn("[unreleased]:", notes)

    def test_local_git_discovery_and_stdin_prs_json(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)

            (repo / "README.md").write_text("# Test\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "chore: initial commit (#1)"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "tag", "v1.0.0"], cwd=str(repo), check=True)

            (repo / "a.txt").write_text("a\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(
                ["git", "commit", "-m", "feat(core): add offline parser (#2)"],
                cwd=str(repo),
                check=True,
                stdout=subprocess.DEVNULL,
            )

            (repo / "b.txt").write_text("b\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(
                ["git", "commit", "-m", "chore: internal ci tweak (#3)\n\nrelease-note:skip"],
                cwd=str(repo),
                check=True,
                stdout=subprocess.DEVNULL,
            )

            prev = rn.detect_previous_tag(repo)
            self.assertEqual(prev, "v1.0.0")

            proc = self._run_cli(
                "--repo-root",
                str(repo),
                "generate",
                "--version",
                "1.1.0",
                "--date",
                "2026-12-30",
                "--source",
                "git",
                "--repo",
                "example/repo",
            )
            self.assertIn("## [1.1.0] - 2026-12-30", proc.stdout)
            self.assertIn("### Features", proc.stdout)
            self.assertIn("#2", proc.stdout)
            self.assertNotIn("#3", proc.stdout)
            self.assertNotIn("#1", proc.stdout)

            # Stdin `--prs-json -` support
            stdin_payload = json.dumps([{"number": 77, "title": "fix: stdin test"}])
            proc_stdin = self._run_cli(
                "--repo-root",
                str(repo),
                "generate",
                "--version",
                "1.1.0",
                "--date",
                "2026-12-30",
                "--prs-json",
                "-",
                input_text=stdin_payload,
            )
            self.assertIn("### Bug Fixes", proc_stdin.stdout)
            self.assertIn("#77", proc_stdin.stdout)

    def test_check_requires_notes_input_and_never_marks_covered_without_notes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            changelog = root / "CHANGELOG.md"
            changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")
            prs_file = root / "prs.json"
            prs_file.write_text(
                json.dumps(
                    [
                        {"number": 50, "title": "feat: add export"},
                        {"number": 51, "title": "chore: internal", "labels": ["release-note:skip"]},
                    ]
                ),
                encoding="utf-8",
            )

            # 1. Neither --version nor --notes-file fails closed
            proc_neither = self._run_cli(
                "--repo-root",
                str(root),
                "check",
                "--prs-json",
                str(prs_file),
                expect_returncode=1,
            )
            self.assertIn("requires a notes input", proc_neither.stderr)

            # 2. Missing --notes-file fails closed and reports covered_prs == []
            proc_missing = self._run_cli(
                "--repo-root",
                str(root),
                "check",
                "--notes-file",
                str(root / "does-not-exist.md"),
                "--prs-json",
                str(prs_file),
                "--json",
                expect_returncode=1,
            )
            res_missing = json.loads(proc_missing.stdout)
            self.assertFalse(res_missing["ok"])
            self.assertEqual(res_missing["covered_prs"], [])
            self.assertEqual(res_missing["skipped_prs"], [51])

            # 3. Empty --notes-file fails closed and reports covered_prs == []
            empty_notes = root / "empty.md"
            empty_notes.write_text("   \n", encoding="utf-8")
            proc_empty = self._run_cli(
                "--repo-root",
                str(root),
                "check",
                "--notes-file",
                str(empty_notes),
                "--prs-json",
                str(prs_file),
                "--json",
                expect_returncode=1,
            )
            res_empty = json.loads(proc_empty.stdout)
            self.assertFalse(res_empty["ok"])
            self.assertEqual(res_empty["covered_prs"], [])

            # 4. Missing CHANGELOG version fails closed and reports covered_prs == []
            proc_missing_ver = self._run_cli(
                "--repo-root",
                str(root),
                "check",
                "--version",
                "9.9.9",
                "--prs-json",
                str(prs_file),
                "--json",
                expect_returncode=1,
            )
            res_missing_ver = json.loads(proc_missing_ver.stdout)
            self.assertFalse(res_missing_ver["ok"])
            self.assertEqual(res_missing_ver["covered_prs"], [])

            # 5. Valid --notes-file passes coverage check
            valid_notes = root / "notes.md"
            valid_notes.write_text("### Features\n- Add export (#50)\n", encoding="utf-8")
            proc_ok = self._run_cli(
                "--repo-root",
                str(root),
                "check",
                "--notes-file",
                str(valid_notes),
                "--prs-json",
                str(prs_file),
                "--json",
                expect_returncode=0,
            )
            res_ok = json.loads(proc_ok.stdout)
            self.assertTrue(res_ok["ok"])
            self.assertEqual(res_ok["covered_prs"], [50])
            self.assertEqual(res_ok["skipped_prs"], [51])

    def test_gh_metadata_authoritative_labels_release_prep_skip_and_lookup_errors(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)

            (repo / "README.md").write_text("# Test\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "chore: initial (#1)"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "tag", "v1.0.0"], cwd=str(repo), check=True)

            (repo / "feature.txt").write_text("f\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(
                ["git", "commit", "-m", "feat: add strict mode (#10)"],
                cwd=str(repo),
                check=True,
                stdout=subprocess.DEVNULL,
            )

            # Release preparation PR updates CHANGELOG.md covering #10 (not itself)
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [1.1.0] - 2026-12-30\n\n### Breaking Changes\n- Add strict mode (#10)\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(
                ["git", "commit", "-m", "chore(release): prepare v1.1.0 (#11)"],
                cwd=str(repo),
                check=True,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(["git", "tag", "v1.1.0"], cwd=str(repo), check=True)

            real_run = subprocess.run

            def make_fake_run(pr_responses: dict[int, tuple[int, str, str]]):
                def _fake_run(cmd, *args, **kwargs):
                    if isinstance(cmd, list) and cmd and cmd[0] == "gh":
                        pr_num = int(cmd[3])
                        rc, out, err = pr_responses[pr_num]
                        return subprocess.CompletedProcess(cmd, rc, out, err)
                    return real_run(cmd, *args, **kwargs)
                return _fake_run

            def run_main_capture(argv: list[str]) -> tuple[int, str, str]:
                out_buf, err_buf = io.StringIO(), io.StringIO()
                with mock.patch.object(sys, "stdout", out_buf), mock.patch.object(sys, "stderr", err_buf):
                    rc = rn.main(argv)
                return rc, out_buf.getvalue(), err_buf.getvalue()

            base_argv = [
                "--repo-root",
                str(repo),
                "check",
                "--version",
                "1.1.0",
                "--to-ref",
                "v1.1.0",
                "--repo",
                "example/repo",
                "--json",
            ]

            # 1. Authoritative GitHub `breaking-change` label caught even though git commit had no `!:`
            responses_missing_mig = {
                10: (
                    0,
                    json.dumps({"number": 10, "title": "feat: add strict mode", "body": "", "labels": [{"name": "breaking-change"}]}),
                    "",
                ),
                11: (
                    0,
                    json.dumps({"number": 11, "title": "chore(release): prepare v1.1.0", "body": "", "labels": [{"name": "release-note:skip"}]}),
                    "",
                ),
            }
            with mock.patch.object(rn.shutil, "which", return_value="/usr/bin/gh"), \
                 mock.patch.object(rn.subprocess, "run", side_effect=make_fake_run(responses_missing_mig)):
                rc, out, _ = run_main_capture([*base_argv, "--source", "gh"])
                self.assertEqual(rc, 1)
                report = json.loads(out)
                self.assertFalse(report["ok"])
                self.assertTrue(any("missing migration notes" in e and "#10" in e for e in report["errors"]))

            # 2. Release-prep PR (#11) without release-note:skip fails coverage check
            responses_unskipped_prep = {
                10: (
                    0,
                    json.dumps({
                        "number": 10,
                        "title": "feat: add strict mode",
                        "body": "## Migration\nEnable --strict.",
                        "labels": [{"name": "breaking-change"}],
                    }),
                    "",
                ),
                11: (
                    0,
                    json.dumps({"number": 11, "title": "chore(release): prepare v1.1.0", "body": "", "labels": []}),
                    "",
                ),
            }
            with mock.patch.object(rn.shutil, "which", return_value="/usr/bin/gh"), \
                 mock.patch.object(rn.subprocess, "run", side_effect=make_fake_run(responses_unskipped_prep)):
                rc, out, _ = run_main_capture([*base_argv, "--source", "gh"])
                self.assertEqual(rc, 1)
                report = json.loads(out)
                self.assertFalse(report["ok"])
                self.assertEqual([u["number"] for u in report["uncovered_prs"]], [11])

            # 3. Release-prep PR (#11) accounted for via explicit release-note:skip label passes
            responses_pass = {
                10: responses_unskipped_prep[10],
                11: (
                    0,
                    json.dumps({
                        "number": 11,
                        "title": "chore(release): prepare v1.1.0",
                        "body": "Release preparation.",
                        "labels": [{"name": "release-note:skip"}],
                    }),
                    "",
                ),
            }
            with mock.patch.object(rn.shutil, "which", return_value="/usr/bin/gh"), \
                 mock.patch.object(rn.subprocess, "run", side_effect=make_fake_run(responses_pass)):
                rc, out, _ = run_main_capture([*base_argv, "--source", "gh"])
                self.assertEqual(rc, 0)
                report = json.loads(out)
                self.assertTrue(report["ok"])
                self.assertEqual(report["from_tag"], "v1.0.0")
                self.assertEqual(report["covered_prs"], [10])
                self.assertEqual(report["skipped_prs"], [11])
                self.assertEqual(report["uncovered_prs"], [])

            # 4. Lookup error in `gh pr view` fails closed for BOTH `--source gh` AND `--source auto`
            responses_err = {
                10: (1, "", "HTTP 403: API rate limit exceeded"),
                11: responses_pass[11],
            }
            with mock.patch.object(rn.shutil, "which", return_value="/usr/bin/gh"), \
                 mock.patch.object(rn.subprocess, "run", side_effect=make_fake_run(responses_err)):
                for src in ("gh", "auto"):
                    with self.subTest(source=src):
                        rc, _, err = run_main_capture([*base_argv, "--source", src])
                        self.assertEqual(rc, 1)
                        self.assertIn("gh pr view #10 failed", err)

            # 5. Malformed JSON or mismatched PR number fails closed
            responses_bad_json = {10: (0, "{not-json", ""), 11: responses_pass[11]}
            with mock.patch.object(rn.shutil, "which", return_value="/usr/bin/gh"), \
                 mock.patch.object(rn.subprocess, "run", side_effect=make_fake_run(responses_bad_json)):
                rc, _, err = run_main_capture([*base_argv, "--source", "gh"])
                self.assertEqual(rc, 1)
                self.assertIn("invalid JSON", err)

            responses_mismatch = {
                10: (0, json.dumps({"number": 999, "title": "wrong pr", "body": "", "labels": []}), ""),
                11: responses_pass[11],
            }
            with mock.patch.object(rn.shutil, "which", return_value="/usr/bin/gh"), \
                 mock.patch.object(rn.subprocess, "run", side_effect=make_fake_run(responses_mismatch)):
                rc, _, err = run_main_capture([*base_argv, "--source", "gh"])
                self.assertEqual(rc, 1)
                self.assertIn("mismatched PR number", err)

            # 6. Missing `gh` binary fails closed for `--source gh`
            with mock.patch.object(rn.shutil, "which", return_value=None):
                rc, _, err = run_main_capture([*base_argv, "--source", "gh"])
                self.assertEqual(rc, 1)
                self.assertIn("not found in PATH", err)

    def test_release_workflow_runs_check_with_gh_source_before_publish(self):
        workflow_path = rn.REPO_ROOT / ".github" / "workflows" / "release.yml"
        workflow_text = workflow_path.read_text(encoding="utf-8")
        # Extract the prepare job block (between `  prepare:` and `  build:`)
        start = workflow_text.index("  prepare:")
        end = workflow_text.index("  build:", start)
        prepare_block = workflow_text[start:end]

        self.assertIn("pull-requests: read", prepare_block)
        self.assertIn("GH_TOKEN: ${{ github.token }}", prepare_block)
        self.assertIn("scripts/release_notes.py check", prepare_block)
        self.assertIn('--version "$RELEASE_VERSION"', prepare_block)
        self.assertIn('--to-ref "$TAG_COMMIT"', prepare_block)
        self.assertIn("--source gh", prepare_block)


if __name__ == "__main__":
    unittest.main()
