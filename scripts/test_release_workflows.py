"""Unit tests for .github/workflows/release-prepare.yml and release-tag.yml."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import release_notes as rn  # noqa: E402
import verify_examples as ve  # noqa: E402

WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
PREPARE_WF_PATH = WORKFLOWS_DIR / "release-prepare.yml"
TAG_WF_PATH = WORKFLOWS_DIR / "release-tag.yml"
BASELINE_WORKFLOW_PATHS = (
    WORKFLOWS_DIR / "ci.yml",
    WORKFLOWS_DIR / "site.yml",
    WORKFLOWS_DIR / "release.yml",
)

SHA_PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)@([0-9a-f]{40})$")


def _load_workflow(path: Path) -> tuple[str, dict[str, object]]:
    text = path.read_text(encoding="utf-8")
    data = ve.validate_yaml_structure(text, str(path))
    return text, data


def _get_on(data: dict[str, object]) -> dict[str, object]:
    on_val = data.get("on", data.get(True))
    assert isinstance(on_val, dict), f"Expected 'on' mapping, got {on_val!r}"
    return on_val


def _is_yaml_false(val: object) -> bool:
    return val is False or (isinstance(val, str) and val.lower() == "false")


def _is_yaml_int(val: object, expected: int) -> bool:
    return (not isinstance(val, bool) and val == expected) or val == str(expected)


def _collect_uses_pins(data: dict[str, object]) -> list[str]:
    pins: list[str] = []
    jobs = data.get("jobs")
    if not isinstance(jobs, dict):
        return pins
    for job_cfg in jobs.values():
        if not isinstance(job_cfg, dict):
            continue
        steps = job_cfg.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if isinstance(step, dict) and isinstance(step.get("uses"), str):
                pins.append(step["uses"].strip())
    return pins


def _collect_baseline_action_shas() -> dict[str, set[str]]:
    mapping: dict[str, set[str]] = {}
    for wf_path in BASELINE_WORKFLOW_PATHS:
        _, wf_data = _load_workflow(wf_path)
        for uses in _collect_uses_pins(wf_data):
            m = SHA_PIN_RE.fullmatch(uses)
            if m:
                mapping.setdefault(m.group(1), set()).add(m.group(2))
    return mapping


class ReleasePrepareWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text, self.data = _load_workflow(PREPARE_WF_PATH)
        self.jobs = self.data["jobs"]
        assert isinstance(self.jobs, dict)
        self.assertEqual(list(self.jobs.keys()), ["prepare-pr"])
        self.job = self.jobs["prepare-pr"]
        assert isinstance(self.job, dict)
        self.steps = self.job["steps"]
        assert isinstance(self.steps, list)

    def test_triggers_inputs_permissions_and_concurrency(self) -> None:
        on_cfg = _get_on(self.data)
        self.assertEqual(
            list(on_cfg.keys()),
            ["workflow_dispatch"],
            "release-prepare.yml must be triggered strictly by workflow_dispatch",
        )
        wd = on_cfg["workflow_dispatch"]
        assert isinstance(wd, dict)
        inputs = wd["inputs"]
        assert isinstance(inputs, dict)
        self.assertEqual(set(inputs.keys()), {"bump", "version", "dry_run"})

        bump = inputs["bump"]
        assert isinstance(bump, dict)
        self.assertEqual(bump.get("type"), "choice")
        self.assertEqual(bump.get("default"), "patch")
        self.assertEqual(bump.get("options"), ["patch", "minor", "major", "explicit"])

        version = inputs["version"]
        assert isinstance(version, dict)
        self.assertEqual(version.get("type"), "string")
        self.assertTrue(_is_yaml_false(version.get("required")))

        dry_run = inputs["dry_run"]
        assert isinstance(dry_run, dict)
        self.assertEqual(dry_run.get("type"), "boolean")
        self.assertTrue(_is_yaml_false(dry_run.get("default")))

        self.assertEqual(self.data.get("permissions"), {"contents": "read"})
        self.assertEqual(
            self.job.get("permissions"),
            {"contents": "write", "issues": "write", "pull-requests": "write"},
        )

        concurrency = self.data.get("concurrency")
        assert isinstance(concurrency, dict)
        self.assertTrue(concurrency.get("group"))
        self.assertTrue(_is_yaml_false(concurrency.get("cancel-in-progress")))

    def test_sha_pinned_actions_match_existing_workflows(self) -> None:
        baseline = _collect_baseline_action_shas()
        pins = _collect_uses_pins(self.data)
        self.assertTrue(pins, "release-prepare.yml must use at least one action")
        for uses in pins:
            m = SHA_PIN_RE.fullmatch(uses)
            self.assertIsNotNone(m, f"Action must be pinned to a 40-hex commit SHA: {uses!r}")
            assert m is not None
            action_name, sha = m.group(1), m.group(2)
            self.assertIn(action_name, baseline, f"Unexpected unaligned action {action_name!r}")
            self.assertIn(
                sha,
                baseline[action_name],
                f"Action {action_name} SHA {sha} does not match existing workflows {baseline[action_name]}",
            )

        checkout_steps = [
            s for s in self.steps if isinstance(s, dict) and str(s.get("uses", "")).startswith("actions/checkout@")
        ]
        self.assertEqual(len(checkout_steps), 1)
        with_cfg = checkout_steps[0].get("with")
        assert isinstance(with_cfg, dict)
        self.assertTrue(_is_yaml_false(with_cfg.get("persist-credentials")))
        self.assertTrue(_is_yaml_int(with_cfg.get("fetch-depth"), 0))

    def test_main_branch_guard_and_pipeline_steps(self) -> None:
        # First step must fail closed if not triggered on refs/heads/main
        first_run = str(self.steps[0].get("run", ""))
        self.assertIn("refs/heads/main", first_run)
        self.assertIn("GITHUB_REF", first_run)
        self.assertIn("exit 1", first_run)

        bump_step = next(
            (s for s in self.steps if "scripts/release.py" in str(s.get("run", "")) and "prepare" in str(s.get("run", ""))),
            None,
        )
        self.assertIsNotNone(bump_step)
        assert bump_step is not None
        bump_run = str(bump_step.get("run", ""))
        self.assertIn("--bump", bump_run)
        self.assertIn("--version", bump_run)
        self.assertIn("python3 scripts/release.py sync", bump_run)

        notes_step = next(
            (s for s in self.steps if "scripts/release_notes.py generate" in str(s.get("run", ""))),
            None,
        )
        self.assertIsNotNone(notes_step)
        assert notes_step is not None
        notes_run = str(notes_step.get("run", ""))
        self.assertIn("--source gh", notes_run)
        self.assertIn("--repo", notes_run)
        self.assertIn("--write", notes_run)
        notes_env = notes_step.get("env")
        assert isinstance(notes_env, dict)
        self.assertEqual(notes_env.get("GH_TOKEN"), "${{ github.token }}")

        checks_step = next(
            (s for s in self.steps if "scripts/build_site.py check" in str(s.get("run", ""))),
            None,
        )
        self.assertIsNotNone(checks_step)
        assert checks_step is not None
        checks_run = str(checks_step.get("run", ""))
        self.assertIn("python3 scripts/build_site.py check", checks_run)
        self.assertIn("python3 scripts/release.py check", checks_run)
        self.assertNotIn("--strict-provenance", checks_run)

    def test_dry_run_and_pr_creation_with_release_note_skip(self) -> None:
        dry_run_step = next(
            (s for s in self.steps if str(s.get("if", "")).strip() == "inputs.dry_run == true"),
            None,
        )
        self.assertIsNotNone(dry_run_step)
        assert dry_run_step is not None
        dry_run_cmd = str(dry_run_step.get("run", ""))
        self.assertIn("git diff --stat", dry_run_cmd)
        self.assertIn("GITHUB_STEP_SUMMARY", dry_run_cmd)
        self.assertNotIn("git push", dry_run_cmd)
        self.assertNotIn("gh pr create", dry_run_cmd)

        pr_step = next(
            (s for s in self.steps if str(s.get("if", "")).strip() == "inputs.dry_run != true"),
            None,
        )
        self.assertIsNotNone(pr_step)
        assert pr_step is not None
        pr_env = pr_step.get("env")
        assert isinstance(pr_env, dict)
        self.assertEqual(
            pr_env.get("GH_TOKEN"),
            "${{ secrets.RELEASE_PREPARE_TOKEN || github.token }}",
        )
        self.assertEqual(
            pr_env.get("USED_RELEASE_PREPARE_TOKEN"),
            "${{ secrets.RELEASE_PREPARE_TOKEN != '' }}",
        )
        pr_run = str(pr_step.get("run", ""))
        self.assertIn("ls-remote --exit-code --heads origin", pr_run)
        self.assertNotIn("--force-with-lease", pr_run)
        self.assertNotIn("push --force", pr_run)
        self.assertNotIn("push -f", pr_run)
        self.assertIn("gh label create \"release-note:skip\"", pr_run)
        self.assertIn("--label \"release-note:skip\"", pr_run)
        self.assertIn("--add-label \"release-note:skip\"", pr_run)
        self.assertIn("echo \"release-note:skip\"", pr_run)
        self.assertIn("compat_coverage.py --update-scorecard", pr_run)
        self.assertIn("verify_version_parity.py --strict-provenance", pr_run)
        self.assertIn("CHANGELOG.md", pr_run)
        self.assertIn("package.lock", pr_run)
        self.assertIn("GITHUB_STEP_SUMMARY", pr_run)
        self.assertIn("RELEASE_PREPARE_TOKEN", pr_run)
        self.assertIn("GITHUB_TOKEN", pr_run)
        self.assertIn("suppresses automatic", pr_run)
        self.assertIn("--allow-empty", pr_run)

        # Verify the trailer emitted into the PR body is recognized by release_notes.is_pr_skipped
        pr_with_trailer = rn.PullRequest(
            number=999,
            title="chore(release): prepare v1.2.3",
            body="## Summary\n\nRelease prep\n\nrelease-note:skip\n",
            labels=(),
        )
        self.assertTrue(rn.is_pr_skipped(pr_with_trailer))

        pr_with_label = rn.PullRequest(
            number=1000,
            title="chore(release): prepare v1.2.3",
            body="## Summary\n",
            labels=("release-note:skip",),
        )
        self.assertTrue(rn.is_pr_skipped(pr_with_label))

    def test_rerun_refuses_to_overwrite_existing_remote_branch(self) -> None:
        """Hermetic git test: rerunning fails closed and preserves maintainer commits on origin/release/vX.Y.Z."""
        pr_step = next(
            (s for s in self.steps if str(s.get("if", "")).strip() == "inputs.dry_run != true"),
            None,
        )
        assert pr_step is not None
        pr_run = str(pr_step.get("run", ""))
        # Replace GitHub-specific extraheader flag only for local file:// remote execution
        local_script = re.sub(
            r'git -c "http\.https://github\.com/\.extraheader=AUTHORIZATION: basic \$\{AUTH_B64\}"',
            "git",
            pr_run,
        )

        with tempfile.TemporaryDirectory(prefix="bloodb_prepare_rerun_") as td:
            root = Path(td)
            origin = root / "origin.git"
            work = root / "work"
            runner_temp = root / "runner_temp"
            runner_temp.mkdir()
            summary_file = root / "step_summary.md"
            fake_bin = root / "bin"
            fake_bin.mkdir()

            # Lightweight gh stub so fresh-branch runs can also verify PR body and summary generation
            gh_stub = fake_bin / "gh"
            gh_stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "if [[ \"$1\" == \"label\" ]]; then\n"
                "  exit 0\n"
                "elif [[ \"$1\" == \"pr\" && \"$2\" == \"list\" ]]; then\n"
                "  exit 0\n"
                "elif [[ \"$1\" == \"pr\" && \"$2\" == \"create\" ]]; then\n"
                "  echo 'https://github.com/owner/repo/pull/123'\n"
                "  exit 0\n"
                "fi\n"
                "echo \"unexpected gh invocation: $*\" >&2\n"
                "exit 1\n",
                encoding="utf-8",
            )
            gh_stub.chmod(0o755)

            subprocess.run(["git", "init", "--bare", str(origin)], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(
                ["git", "clone", str(origin), str(work)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(["git", "config", "user.name", "Maintainer"], cwd=str(work), check=True)
            subprocess.run(["git", "config", "user.email", "maintainer@example.com"], cwd=str(work), check=True)
            subprocess.run(["git", "checkout", "-b", "main"], cwd=str(work), check=True, stderr=subprocess.DEVNULL)

            (work / "CHANGELOG.md").write_text("# Changelog\n\n## [9.9.8]\n", encoding="utf-8")
            subprocess.run(["git", "add", "CHANGELOG.md"], cwd=str(work), check=True)
            subprocess.run(["git", "commit", "-m", "initial main"], cwd=str(work), check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "push", "-u", "origin", "main"], cwd=str(work), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            # Create an existing release/v9.9.9 branch with a maintainer commit on origin before rerun
            subprocess.run(["git", "checkout", "-b", "release/v9.9.9"], cwd=str(work), check=True, stderr=subprocess.DEVNULL)
            (work / "CHANGELOG.md").write_text("# Changelog\n\n## [9.9.9]\n- Maintainer manual edit\n", encoding="utf-8")
            subprocess.run(["git", "add", "CHANGELOG.md"], cwd=str(work), check=True)
            subprocess.run(
                ["git", "commit", "-m", "docs(release): manual CHANGELOG edit and refreshed provenance"],
                cwd=str(work),
                check=True,
                stdout=subprocess.DEVNULL,
            )
            maintainer_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(work), text=True).strip()
            subprocess.run(
                ["git", "push", "origin", "HEAD:refs/heads/release/v9.9.9"],
                cwd=str(work),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            # Simulate a fresh CI checkout of main with uncommitted generated release changes
            subprocess.run(["git", "checkout", "main"], cwd=str(work), check=True, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "branch", "-D", "release/v9.9.9"], cwd=str(work), check=True, stdout=subprocess.DEVNULL)
            (work / "CHANGELOG.md").write_text("# Changelog\n\n## [9.9.9]\n- Automated regeneration\n", encoding="utf-8")

            def _run_prepare_script(branch: str, new_version: str, used_custom_token: bool) -> subprocess.CompletedProcess[str]:
                summary_file.write_text("", encoding="utf-8")
                env = dict(os.environ)
                env.update(
                    {
                        "PATH": f"{fake_bin}:{env.get('PATH', '')}",
                        "GH_TOKEN": "dummy-token",
                        "USED_RELEASE_PREPARE_TOKEN": "true" if used_custom_token else "false",
                        "OLD_VERSION": "9.9.8",
                        "NEW_VERSION": new_version,
                        "BRANCH": branch,
                        "COMPAT_VERSION": "9.9.8",
                        "COMPAT_MATCHES": "false",
                        "PROVENANCE_STATUS": f"STALE (measured at v9.9.8; refresh required before tagging v{new_version})",
                        "GITHUB_REPOSITORY": "owner/repo",
                        "GITHUB_STEP_SUMMARY": str(summary_file),
                        "RUNNER_TEMP": str(runner_temp),
                    }
                )
                return subprocess.run(
                    ["bash", "-c", local_script],
                    cwd=str(work),
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )

            # 1. Rerun against existing origin/release/v9.9.9 must fail closed and preserve maintainer_sha
            res_rerun = _run_prepare_script("release/v9.9.9", "9.9.9", used_custom_token=False)
            self.assertNotEqual(res_rerun.returncode, 0, "Rerun must fail closed when remote release branch exists")
            self.assertIn("already exists on origin", res_rerun.stdout)
            self.assertIn("git push origin --delete", res_rerun.stdout)
            rerun_summary = summary_file.read_text(encoding="utf-8")
            self.assertIn("Branch Already Exists", rerun_summary)
            self.assertIn("release/v9.9.9", rerun_summary)
            self.assertIn("git push origin --delete", rerun_summary)

            remote_sha_after = subprocess.check_output(
                ["git", "--git-dir", str(origin), "rev-parse", "refs/heads/release/v9.9.9"],
                text=True,
            ).strip()
            self.assertEqual(
                remote_sha_after,
                maintainer_sha,
                "Maintainer commit on origin/release/v9.9.9 must remain untouched after rerun",
            )

            # 2. Fresh branch with default GITHUB_TOKEN pushes cleanly and emits explicit CI trigger guidance
            res_default_tok = _run_prepare_script("release/v9.9.10", "9.9.10", used_custom_token=False)
            self.assertEqual(res_default_tok.returncode, 0, msg=res_default_tok.stderr)
            pr_body_default = (runner_temp / "release-pr-body.md").read_text(encoding="utf-8")
            summary_default = summary_file.read_text(encoding="utf-8")
            for text in (pr_body_default, summary_default):
                self.assertIn("default `GITHUB_TOKEN`", text)
                self.assertIn("RELEASE_PREPARE_TOKEN", text)
                self.assertIn("suppresses automatic", text)
                self.assertIn("--allow-empty", text)

            # 3. Fresh branch with RELEASE_PREPARE_TOKEN emits automatic CI trigger status
            subprocess.run(["git", "checkout", "main"], cwd=str(work), check=True, stderr=subprocess.DEVNULL)
            (work / "CHANGELOG.md").write_text("# Changelog\n\n## [9.9.11]\n- Automated\n", encoding="utf-8")
            res_custom_tok = _run_prepare_script("release/v9.9.11", "9.9.11", used_custom_token=True)
            self.assertEqual(res_custom_tok.returncode, 0, msg=res_custom_tok.stderr)
            pr_body_custom = (runner_temp / "release-pr-body.md").read_text(encoding="utf-8")
            summary_custom = summary_file.read_text(encoding="utf-8")
            for text in (pr_body_custom, summary_custom):
                self.assertIn("`RELEASE_PREPARE_TOKEN`", text)
                self.assertIn("triggered automatically", text)
                self.assertNotIn("suppresses automatic", text)


class ReleaseTagWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text, self.data = _load_workflow(TAG_WF_PATH)
        self.jobs = self.data["jobs"]
        assert isinstance(self.jobs, dict)
        self.assertEqual(list(self.jobs.keys()), ["tag-release"])
        self.job = self.jobs["tag-release"]
        assert isinstance(self.job, dict)
        self.steps = self.job["steps"]
        assert isinstance(self.steps, list)

    def test_triggers_permissions_concurrency_and_fork_guards(self) -> None:
        on_cfg = _get_on(self.data)
        self.assertEqual(set(on_cfg.keys()), {"pull_request", "workflow_dispatch"})

        pr_cfg = on_cfg["pull_request"]
        assert isinstance(pr_cfg, dict)
        self.assertEqual(pr_cfg.get("types"), ["closed"])
        self.assertEqual(pr_cfg.get("branches"), ["main"])

        wd_cfg = on_cfg["workflow_dispatch"]
        assert isinstance(wd_cfg, dict)
        inputs = wd_cfg.get("inputs")
        assert isinstance(inputs, dict)
        self.assertIn("version", inputs)
        ver_input = inputs["version"]
        assert isinstance(ver_input, dict)
        self.assertTrue(_is_yaml_false(ver_input.get("required")))

        self.assertEqual(self.data.get("permissions"), {"contents": "read"})
        self.assertEqual(
            self.job.get("permissions"),
            {"contents": "write", "pull-requests": "read"},
        )

        concurrency = self.data.get("concurrency")
        assert isinstance(concurrency, dict)
        self.assertTrue(concurrency.get("group"))
        self.assertTrue(_is_yaml_false(concurrency.get("cancel-in-progress")))

        job_if = str(self.job.get("if", ""))
        self.assertIn("github.event_name == 'workflow_dispatch'", job_if)
        self.assertIn("github.event_name == 'pull_request'", job_if)
        self.assertIn("github.event.pull_request.merged == true", job_if)
        self.assertIn("startsWith(github.event.pull_request.head.ref, 'release/v')", job_if)
        self.assertIn(
            "github.event.pull_request.head.repo.full_name == github.repository",
            job_if,
        )

    def test_sha_pinned_actions_and_merge_commit_checkout(self) -> None:
        baseline = _collect_baseline_action_shas()
        pins = _collect_uses_pins(self.data)
        self.assertTrue(pins)
        for uses in pins:
            m = SHA_PIN_RE.fullmatch(uses)
            self.assertIsNotNone(m, f"Action must be pinned to a 40-hex commit SHA: {uses!r}")
            assert m is not None
            action_name, sha = m.group(1), m.group(2)
            self.assertIn(action_name, baseline)
            self.assertIn(sha, baseline[action_name])

        checkout_steps = [
            s for s in self.steps if isinstance(s, dict) and str(s.get("uses", "")).startswith("actions/checkout@")
        ]
        self.assertEqual(len(checkout_steps), 1)
        with_cfg = checkout_steps[0].get("with")
        assert isinstance(with_cfg, dict)
        self.assertTrue(_is_yaml_false(with_cfg.get("persist-credentials")))
        self.assertTrue(_is_yaml_int(with_cfg.get("fetch-depth"), 0))
        self.assertIn("merge_commit_sha", str(with_cfg.get("ref", "")))

    def test_version_extraction_and_strict_pre_tag_gates_order(self) -> None:
        def _find_step_index(needle: str) -> int:
            for idx, step in enumerate(self.steps):
                if needle in str(step.get("run", "")):
                    return idx
            self.fail(f"Could not find step containing {needle!r} in release-tag.yml")

        meta_idx = _find_step_index("app/bloodb/package.blood")
        vvp_idx = _find_step_index("python3 scripts/verify_version_parity.py --strict-provenance")
        rel_idx = _find_step_index("python3 scripts/release.py check --strict-provenance")
        site_idx = _find_step_index("python3 scripts/build_site.py check")
        notes_idx = _find_step_index("scripts/release_notes.py check")
        tag_idx = _find_step_index("git tag -a")

        for gate_idx in (meta_idx, vvp_idx, rel_idx, site_idx, notes_idx):
            self.assertLess(gate_idx, tag_idx, "All pre-tag gates must run strictly before git tag -a")

        meta_run = str(self.steps[meta_idx].get("run", ""))
        self.assertIn("release/v${VERSION}", meta_run)
        self.assertIn("INPUT_VERSION", meta_run)

        notes_step = self.steps[notes_idx]
        notes_run = str(notes_step.get("run", ""))
        self.assertIn("--version \"$VERSION\"", notes_run)
        self.assertIn("--to-ref \"$TARGET_SHA\"", notes_run)
        self.assertIn("--source gh", notes_run)
        self.assertIn("--repo \"$GITHUB_REPOSITORY\"", notes_run)
        self.assertIn("--changelog CHANGELOG.md", notes_run)
        notes_env = notes_step.get("env")
        assert isinstance(notes_env, dict)
        self.assertEqual(notes_env.get("GH_TOKEN"), "${{ github.token }}")

    def test_idempotent_tag_step_and_token_summary(self) -> None:
        tag_step = next((s for s in self.steps if "git tag -a" in str(s.get("run", ""))), None)
        self.assertIsNotNone(tag_step)
        assert tag_step is not None
        tag_env = tag_step.get("env")
        assert isinstance(tag_env, dict)
        self.assertEqual(
            tag_env.get("TAG_PUSH_TOKEN"),
            "${{ secrets.RELEASE_TAG_TOKEN || github.token }}",
        )
        tag_run = str(tag_step.get("run", ""))
        self.assertIn("ls-remote --tags origin", tag_run)
        self.assertIn("^{}", tag_run)
        self.assertIn("action=noop", tag_run)
        self.assertIn("action=created", tag_run)
        self.assertIn("exit 1", tag_run)

        summary_step = next(
            (s for s in self.steps if "GITHUB_STEP_SUMMARY" in str(s.get("run", ""))),
            None,
        )
        self.assertIsNotNone(summary_step)
        assert summary_step is not None
        summary_run = str(summary_step.get("run", ""))
        self.assertIn("RELEASE_TAG_TOKEN", summary_run)
        self.assertIn("GITHUB_TOKEN", summary_run)
        self.assertIn("gh workflow run release.yml", summary_run)

    def test_idempotent_tag_logic_hermetic_git_behavior(self) -> None:
        """Exercise the exact remote tag idempotency check against a local bare origin."""
        tag_step = next((s for s in self.steps if "git tag -a" in str(s.get("run", ""))), None)
        assert tag_step is not None
        tag_run = str(tag_step.get("run", ""))
        # Replace GitHub-specific extraheader flag only for local file:// remote execution
        local_script = re.sub(
            r'git -c "http\.https://github\.com/\.extraheader=AUTHORIZATION: basic \$\{AUTH_B64\}"',
            "git",
            tag_run,
        )

        with tempfile.TemporaryDirectory(prefix="bloodb_tag_idempotency_") as td:
            root = Path(td)
            origin = root / "origin.git"
            work = root / "work"
            gh_out = root / "github_output.txt"
            subprocess.run(["git", "init", "--bare", str(origin)], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "clone", str(origin), str(work)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(work), check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(work), check=True)

            (work / "file.txt").write_text("v1\n", encoding="utf-8")
            subprocess.run(["git", "add", "file.txt"], cwd=str(work), check=True)
            subprocess.run(["git", "commit", "-m", "commit 1"], cwd=str(work), check=True, stdout=subprocess.DEVNULL)
            sha1 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(work), text=True).strip()

            (work / "file.txt").write_text("v2\n", encoding="utf-8")
            subprocess.run(["git", "add", "file.txt"], cwd=str(work), check=True)
            subprocess.run(["git", "commit", "-m", "commit 2"], cwd=str(work), check=True, stdout=subprocess.DEVNULL)
            sha2 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(work), text=True).strip()

            def _run_tag_script(target_sha: str) -> subprocess.CompletedProcess[str]:
                gh_out.write_text("", encoding="utf-8")
                env = dict(os.environ)
                env.update(
                    {
                        "TAG": "v9.9.9",
                        "VERSION": "9.9.9",
                        "TARGET_SHA": target_sha,
                        "TAG_PUSH_TOKEN": "dummy-token",
                        "USED_RELEASE_TAG_TOKEN": "false",
                        "GITHUB_OUTPUT": str(gh_out),
                    }
                )
                return subprocess.run(
                    ["bash", "-c", local_script],
                    cwd=str(work),
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )

            # 1. First run creates and pushes annotated tag on sha1
            res1 = _run_tag_script(sha1)
            self.assertEqual(res1.returncode, 0, msg=res1.stderr)
            self.assertIn("action=created", gh_out.read_text(encoding="utf-8"))

            # Verify annotated tag object on origin peels to sha1
            tag_type = subprocess.check_output(
                ["git", "--git-dir", str(origin), "cat-file", "-t", "refs/tags/v9.9.9"],
                text=True,
            ).strip()
            self.assertEqual(tag_type, "tag")

            # 2. Second run targeting same sha1 succeeds as no-op
            res2 = _run_tag_script(sha1)
            self.assertEqual(res2.returncode, 0, msg=res2.stderr)
            self.assertIn("action=noop", gh_out.read_text(encoding="utf-8"))

            # 3. Third run targeting different sha2 fails closed
            res3 = _run_tag_script(sha2)
            self.assertNotEqual(res3.returncode, 0)
            self.assertIn("already exists on origin", res3.stderr)


if __name__ == "__main__":
    unittest.main()
