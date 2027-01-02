"""Unit tests for scripts/verify_examples.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
import urllib.error
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pr  # noqa: E402
import test_package_release as tpr  # noqa: E402
import verify_examples as ve  # noqa: E402


def _make_valid_examples_tree(root: Path) -> None:
    (root / "npm").mkdir(parents=True, exist_ok=True)
    (root / "npm" / "package.json").write_text(
        json.dumps({"name": "@bloodb/bloodb", "version": "0.3.1"}, indent=2) + "\n",
        encoding="utf-8",
    )

    ex = root / "examples"
    (ex / "mongoose").mkdir(parents=True, exist_ok=True)
    (ex / "mongoose" / "package.json").write_text(
        json.dumps(
            {
                "name": "bloodb-example-mongoose",
                "scripts": {"test": "node --test index.test.mjs"},
                "dependencies": {"@bloodb/bloodb": "^0.3.1", "mongoose": "^9.13.0"},
            }
        ),
        encoding="utf-8",
    )

    (ex / "vitest" / "tests").mkdir(parents=True, exist_ok=True)
    (ex / "vitest" / "package.json").write_text(
        json.dumps(
            {
                "name": "bloodb-example-vitest",
                "scripts": {
                    "test": "vitest run",
                    "test:threads": "vitest run --config vitest.config.mjs",
                    "test:forks": "vitest run --config vitest.forks.config.mjs",
                },
                "devDependencies": {"@bloodb/bloodb": "^0.3.1", "mongoose": "^9.13.0", "vitest": "^3.2.4"},
            }
        ),
        encoding="utf-8",
    )
    (ex / "vitest" / "vitest.config.mjs").write_text('export default { test: { pool: "threads" } };\n', encoding="utf-8")
    (ex / "vitest" / "vitest.forks.config.mjs").write_text('export default { test: { pool: "forks" } };\n', encoding="utf-8")

    (ex / "jest" / "tests").mkdir(parents=True, exist_ok=True)
    (ex / "jest" / "package.json").write_text(
        json.dumps(
            {
                "name": "bloodb-example-jest",
                "scripts": {"test": "jest"},
                "devDependencies": {"@bloodb/bloodb": "^0.3.1", "jest": "^29.7.0", "mongoose": "^9.13.0"},
            }
        ),
        encoding="utf-8",
    )
    (ex / "jest" / "jest.config.cjs").write_text("module.exports = { maxWorkers: 2 };\n", encoding="utf-8")

    (ex / "pymongo").mkdir(parents=True, exist_ok=True)
    (ex / "pymongo" / "requirements.txt").write_text("pymongo>=4.10,<5\n", encoding="utf-8")

    (ex / "github-actions").mkdir(parents=True, exist_ok=True)
    (ex / "github-actions" / "package.json").write_text(
        json.dumps(
            {
                "name": "bloodb-example-github-actions",
                "private": True,
                "type": "module",
                "scripts": {"test": "node --test ./index.test.mjs"},
                "devDependencies": {"@bloodb/bloodb": "^0.3.1"},
            }
        ),
        encoding="utf-8",
    )
    (ex / "github-actions" / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    (ex / "github-actions" / "index.test.mjs").write_text("// smoke test\n", encoding="utf-8")
    (ex / "github-actions" / "ci.yml").write_text(
        "name: CI\n"
        "on:\n"
        "  push:\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-24.04\n"
        "    steps:\n"
        "      - run: npm ci\n"
        "      - run: npm test # uses @bloodb/bloodb\n",
        encoding="utf-8",
    )


def _suite_payload(
    *,
    total_suites: int = 1,
    passed_suites: int = 1,
    failed_suites: int = 0,
    pending_suites: int = 0,
    total_tests: int = 4,
    passed_tests: int = 4,
    failed_tests: int = 0,
    pending_tests: int = 0,
    todo_tests: int = 0,
    test_results: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    if test_results is None:
        test_results = [
            {
                "name": "suite_0",
                "status": "passed",
                "assertionResults": [{"status": "passed"} for _ in range(total_tests)],
            }
        ]
    return {
        "success": True,
        "numTotalTestSuites": total_suites,
        "numPassedTestSuites": passed_suites,
        "numFailedTestSuites": failed_suites,
        "numPendingTestSuites": pending_suites,
        "numTotalTests": total_tests,
        "numPassedTests": passed_tests,
        "numFailedTests": failed_tests,
        "numPendingTests": pending_tests,
        "numTodoTests": todo_tests,
        "testResults": test_results,
    }


class VerifyExamplesUnitTests(unittest.TestCase):
    def _assert_job_pins_node_26(
        self,
        workflow_data: dict[str, object],
        workflow_label: str,
        job_name: str,
        setup_node_pin: str,
    ) -> None:
        jobs = workflow_data.get("jobs")
        self.assertIsInstance(jobs, dict, f"{workflow_label}: missing 'jobs' mapping")
        assert isinstance(jobs, dict)
        self.assertIn(job_name, jobs, f"{workflow_label}: missing job '{job_name}'")
        job = jobs[job_name]
        self.assertIsInstance(job, dict, f"{workflow_label}.{job_name}: job must be a mapping")
        assert isinstance(job, dict)
        steps = job.get("steps")
        self.assertIsInstance(steps, list, f"{workflow_label}.{job_name}: missing 'steps' list")
        assert isinstance(steps, list)

        setup_indices: list[int] = []
        node_dependent_indices: list[int] = []
        node_dep_re = re.compile(r"\b(?:node|npm|npx|verify_examples\.py)\b")

        for idx, step in enumerate(steps):
            self.assertIsInstance(step, dict, f"{workflow_label}.{job_name}.steps[{idx}] must be a mapping")
            assert isinstance(step, dict)
            uses = step.get("uses")
            if isinstance(uses, str) and uses.startswith("actions/setup-node"):
                setup_indices.append(idx)
                self.assertEqual(
                    uses,
                    setup_node_pin,
                    f"{workflow_label}.{job_name}.steps[{idx}]: expected SHA-pinned {setup_node_pin}, got {uses!r}",
                )
                with_cfg = step.get("with")
                self.assertIsInstance(
                    with_cfg,
                    dict,
                    f"{workflow_label}.{job_name}.steps[{idx}]: actions/setup-node missing 'with' mapping",
                )
                assert isinstance(with_cfg, dict)
                node_ver = with_cfg.get("node-version")
                self.assertFalse(
                    isinstance(node_ver, bool),
                    f"{workflow_label}.{job_name}.steps[{idx}]: node-version must not be bool",
                )
                self.assertIn(
                    node_ver,
                    (26, "26"),
                    f"{workflow_label}.{job_name}.steps[{idx}]: expected node-version 26, got {node_ver!r}",
                )
                continue

            name = step.get("name")
            run_cmd = step.get("run")
            is_node_dep = (isinstance(run_cmd, str) and bool(node_dep_re.search(run_cmd))) or (
                isinstance(name, str) and "Ensure required system tools" in name
            )
            if is_node_dep:
                node_dependent_indices.append(idx)

        self.assertEqual(
            len(setup_indices),
            1,
            f"{workflow_label}.{job_name}: expected exactly 1 actions/setup-node step, found {len(setup_indices)}",
        )
        self.assertTrue(
            node_dependent_indices,
            f"{workflow_label}.{job_name}: expected at least one Node.js-dependent step to verify ordering",
        )
        setup_idx = setup_indices[0]
        for dep_idx in node_dependent_indices:
            self.assertLess(
                setup_idx,
                dep_idx,
                f"{workflow_label}.{job_name}: actions/setup-node (step {setup_idx}) must run before "
                f"Node.js-dependent step {dep_idx} ({steps[dep_idx].get('name')!r})",
            )

    def test_real_repo_manifests_and_workflows_valid(self) -> None:
        ve.validate_example_manifests(ve.REPO_ROOT)

        setup_node_pin = "actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce"

        ci_text = (ve.REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        ci_data = ve.validate_yaml_structure(ci_text, ".github/workflows/ci.yml")
        for job_name in ("verify", "platform-verify"):
            self._assert_job_pins_node_26(ci_data, ".github/workflows/ci.yml", job_name, setup_node_pin)
        self.assertIn("Run npm package E2E tests", ci_text)
        self.assertIn("Run CI-verified runnable examples (local-pack parity)", ci_text)
        self.assertIn("python3 scripts/verify_examples.py --mode local-pack --binary dist/bloodb.cgi", ci_text)
        self.assertLess(
            ci_text.index("Run npm package E2E tests"),
            ci_text.index("Run CI-verified runnable examples (local-pack parity)"),
        )
        self.assertIn("BLOODB_REQUIRE_MONGOOSE", ci_text)

        release_path = ve.REPO_ROOT / ".github" / "workflows" / "release.yml"
        self.assertTrue(release_path.is_file())
        release_text = release_path.read_text(encoding="utf-8")
        release_data = ve.validate_yaml_structure(release_text, str(release_path))
        for job_name in ("build", "verify-release"):
            self._assert_job_pins_node_26(release_data, ".github/workflows/release.yml", job_name, setup_node_pin)

        smoke_path = ve.REPO_ROOT / ".github" / "workflows" / "examples-smoke.yml"
        self.assertTrue(smoke_path.is_file())
        smoke_text = smoke_path.read_text(encoding="utf-8")
        smoke_data = ve.validate_yaml_structure(smoke_text, str(smoke_path))
        self._assert_job_pins_node_26(smoke_data, ".github/workflows/examples-smoke.yml", "smoke", setup_node_pin)
        self.assertIn("permissions:\n  contents: read", smoke_text)
        self.assertIn("workflow_dispatch:", smoke_text)
        self.assertIn("cron: '0 4 * * 1'", smoke_text)
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", smoke_text)
        self.assertIn("verify_examples.py", smoke_text)
        self.assertIn("--mode published", smoke_text)

        example_ci_path = ve.REPO_ROOT / "examples" / "github-actions" / "ci.yml"
        example_ci_text = example_ci_path.read_text(encoding="utf-8")
        example_ci_data = ve.validate_yaml_structure(example_ci_text, str(example_ci_path))
        self._assert_job_pins_node_26(example_ci_data, "examples/github-actions/ci.yml", "test", setup_node_pin)

    def test_manifest_validation_fails_closed_on_missing_deps_and_bad_configs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_valid_examples_tree(root)
            ve.validate_example_manifests(root)

            # Missing @bloodb/bloodb in mongoose
            pkg_m = root / "examples" / "mongoose" / "package.json"
            orig_m = pkg_m.read_text(encoding="utf-8")
            pkg_m.write_text(json.dumps({"scripts": {"test": "node --test"}, "dependencies": {"mongoose": "^9.13.0"}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                ve.validate_example_manifests(root)
            pkg_m.write_text(orig_m, encoding="utf-8")

            # Missing mongoose in vitest
            pkg_v = root / "examples" / "vitest" / "package.json"
            orig_v = pkg_v.read_text(encoding="utf-8")
            pkg_v.write_text(
                json.dumps(
                    {
                        "scripts": {"test": "vitest run", "test:threads": "x", "test:forks": "y"},
                        "devDependencies": {"@bloodb/bloodb": "^0.3.1", "vitest": "^3.2.4"},
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                ve.validate_example_manifests(root)
            pkg_v.write_text(orig_v, encoding="utf-8")

            # Wrong pool in vitest.config.mjs
            v_cfg = root / "examples" / "vitest" / "vitest.config.mjs"
            orig_v_cfg = v_cfg.read_text(encoding="utf-8")
            v_cfg.write_text('export default { test: { pool: "forks" } };\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                ve.validate_example_manifests(root)
            v_cfg.write_text(orig_v_cfg, encoding="utf-8")

            # Missing maxWorkers: 2 in jest.config.cjs
            j_cfg = root / "examples" / "jest" / "jest.config.cjs"
            orig_j_cfg = j_cfg.read_text(encoding="utf-8")
            j_cfg.write_text("module.exports = { maxWorkers: 1 };\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ve.validate_example_manifests(root)
            j_cfg.write_text(orig_j_cfg, encoding="utf-8")

            # Missing pymongo in requirements.txt
            req = root / "examples" / "pymongo" / "requirements.txt"
            orig_req = req.read_text(encoding="utf-8")
            req.write_text("requests>=2.0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ve.validate_example_manifests(root)
            req.write_text(orig_req, encoding="utf-8")

            # Missing package-lock.json in github-actions
            lock = root / "examples" / "github-actions" / "package-lock.json"
            orig_lock = lock.read_text(encoding="utf-8")
            lock.unlink()
            with self.assertRaises(FileNotFoundError):
                ve.validate_example_manifests(root)
            lock.write_text(orig_lock, encoding="utf-8")

    def test_missing_host_tools_fails_loudly(self) -> None:
        with mock.patch.object(shutil, "which", side_effect=lambda name, path=None: None if name == "npm" else "/usr/bin/" + name):
            with self.assertRaises(RuntimeError) as ctx:
                ve.check_required_host_tools(("mongoose",))
            self.assertIn("npm", str(ctx.exception))

    def test_github_actions_workflow_hardened_yaml_perms_services_and_steps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wf = Path(td) / "ci.yml"

            # Valid inline `on: [push, pull_request]` must be accepted
            wf.write_text(
                "name: CI\n"
                "on: [push, pull_request]\n"
                "permissions:\n"
                "  contents: read\n"
                "jobs:\n"
                "  test:\n"
                "    runs-on: ubuntu-24.04\n"
                "    steps:\n"
                "      - run: npm ci\n"
                "      - run: npm test # @bloodb/bloodb\n",
                encoding="utf-8",
            )
            self.assertTrue(ve.validate_github_actions_workflow(wf)["valid"])

            invalid_cases = [
                # Tabs disallowed
                "name: CI\n\ton:\n",
                # Broken YAML syntax (unclosed quote, unclosed [, invalid {{{)
                (
                    'name: "unclosed quote\n'
                    "on:\n  push: [broken_flow_seq\n"
                    "permissions:\n  contents: read\n"
                    "jobs:\n  test:\n    runs-on: ubuntu-24.04\n"
                    "    steps:\n      - {{{totally invalid yaml @bloodb/bloodb\n"
                ),
                # Unbalanced brackets on list item
                (
                    "name: CI\non: [push]\npermissions:\n  contents: read\n"
                    "jobs:\n  test:\n    steps:\n      - {{{invalid\n      - run: npm ci && npm test # @bloodb/bloodb\n"
                ),
                # Top-level write permission
                (
                    "name: CI\non:\n  push:\npermissions:\n  contents: write\njobs:\n  test:\n"
                    "    steps:\n      - run: npm ci\n      - run: npm test # @bloodb/bloodb\n"
                ),
                # Extra top-level permission scope (even if contents: read is present)
                (
                    "name: CI\non:\n  push:\npermissions:\n  contents: read\n  packages: write\n  id-token: write\n"
                    "jobs:\n  test:\n    steps:\n      - run: npm ci\n      - run: npm test # @bloodb/bloodb\n"
                ),
                # Job-level write escalation
                (
                    "name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n"
                    "    permissions:\n      contents: write\n"
                    "    steps:\n      - run: npm ci\n      - run: npm test # @bloodb/bloodb\n"
                ),
                # Block Docker services disallowed
                (
                    "name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n"
                    "    services:\n      mongo:\n        image: mongo\n"
                    "    steps:\n      - run: npm ci\n      - run: npm test # @bloodb/bloodb\n"
                ),
                # Inline Docker services disallowed
                (
                    "name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n"
                    "    services: { mongo: { image: mongo:8 } }\n"
                    "    steps:\n      - run: npm ci\n      - run: npm test # @bloodb/bloodb\n"
                ),
                # Missing install step
                (
                    "name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n"
                    "    steps:\n      - run: npm test # @bloodb/bloodb\n"
                ),
                # Missing test step
                (
                    "name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n"
                    "    steps:\n      - run: npm ci # @bloodb/bloodb\n"
                ),
                # Missing @bloodb/bloodb reference
                (
                    "name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n"
                    "    steps:\n      - run: npm ci\n      - run: npm test\n"
                ),
            ]
            for idx, bad_yml in enumerate(invalid_cases):
                wf.write_text(bad_yml, encoding="utf-8")
                with self.subTest(case=idx), self.assertRaises(ValueError):
                    ve.validate_github_actions_workflow(wf)

    def test_no_silent_skips_in_all_runner_parsers(self) -> None:
        # 1. node --test TAP
        good_tap = "TAP version 13\nok 1 - test a\n# tests 5\n# pass 5\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n"
        self.assertEqual(ve.parse_node_tap_counts(good_tap, min_tests=5)["pass"], 5)
        for bad_tap in (
            good_tap.replace("# tests 5\n# pass 5", "# tests 0\n# pass 0"),
            good_tap.replace("# skipped 0", "# skipped 1"),
            good_tap.replace("# todo 0", "# todo 1"),
            good_tap.replace("# fail 0", "# fail 1"),
            "TAP version 13\nok 1 - skipped_suite # SKIP\n# tests 1\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n",
            "TAP version 13\nok 1 - todo_case # TODO\n# tests 1\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n",
            "TAP version 13\nnot ok 1 - bad\n# tests 1\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n",
            "TAP version 13\n",
        ):
            with self.assertRaises(ValueError):
                ve.parse_node_tap_counts(bad_tap)
        with self.assertRaises(ValueError):
            ve.parse_node_tap_counts(good_tap, min_tests=6)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 2. Vitest JSON & 3. Jest JSON
            for kind, parser in (("vitest", ve.parse_vitest_json_report), ("jest", ve.parse_jest_json_report)):
                rep = root / f"{kind}.json"
                rep.write_text(json.dumps(_suite_payload(total_suites=2, passed_suites=2, total_tests=4, passed_tests=4, test_results=[
                    {"name": "a", "status": "passed", "assertionResults": [{"status": "passed"}, {"status": "passed"}]},
                    {"name": "b", "status": "passed", "assertionResults": [{"status": "passed"}, {"status": "passed"}]},
                ])), encoding="utf-8")
                self.assertEqual(parser(rep, min_suites=2, min_tests=4), {"suites": 2, "total": 4, "passed": 4})

                with self.assertRaises(ValueError):
                    parser(rep, min_suites=3, min_tests=4)
                with self.assertRaises(ValueError):
                    parser(rep, min_suites=2, min_tests=5)

                bad_payloads = [
                    _suite_payload(total_tests=0, passed_tests=0, test_results=[{"status": "passed", "assertionResults": []}]),
                    _suite_payload(total_tests=4, passed_tests=3, pending_tests=1),
                    _suite_payload(total_tests=4, passed_tests=3, todo_tests=1),
                    # Skipped suite with 2/2 assertions passing in the remaining suite (repro 5!)
                    _suite_payload(
                        total_suites=2,
                        passed_suites=1,
                        pending_suites=1,
                        total_tests=2,
                        passed_tests=2,
                        test_results=[
                            {"name": "users.test.mjs", "status": "passed", "assertionResults": [{"status": "passed"}, {"status": "passed"}]},
                            {"name": "orders.test.mjs", "status": "skipped", "assertionResults": []},
                        ],
                    ),
                    # Assertion count mismatch
                    _suite_payload(
                        total_suites=1,
                        passed_suites=1,
                        total_tests=4,
                        passed_tests=4,
                        test_results=[{"name": "a", "status": "passed", "assertionResults": [{"status": "passed"}]}],
                    ),
                    # Skipped assertion inside passed suite
                    _suite_payload(
                        total_suites=1,
                        passed_suites=1,
                        total_tests=1,
                        passed_tests=1,
                        test_results=[{"name": "a", "status": "passed", "assertionResults": [{"status": "skipped"}]}],
                    ),
                ]
                for bad_payload in bad_payloads:
                    rep.write_text(json.dumps(bad_payload), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        parser(rep)

        # 4. Python unittest
        self.assertEqual(
            ve.parse_unittest_output("test_a ... ok\n\nRan 5 tests in 0.120s\n\nOK\n", min_tests=5),
            {"total": 5, "passed": 5},
        )
        with self.assertRaises(ValueError):
            ve.parse_unittest_output("test_a ... ok\n\nRan 5 tests in 0.120s\n\nOK\n", min_tests=6)
        for bad_ut in (
            "Ran 0 tests in 0.000s\n\nOK\n",
            "Ran 5 tests in 0.120s\n\nOK (skipped=1)\n",
            "test_skip ... skipped 'reason'\n\nRan 2 tests in 0.010s\n\nOK (skipped=1)\nOK\n",
            "test_skip ... skipped 'reason'\n\nRan 2 tests in 0.010s\n\nOK\n",
            "Ran 5 tests in 0.120s\n\nFAILED (failures=1)\n",
            "no summary",
        ):
            with self.assertRaises(ValueError):
                ve.parse_unittest_output(bad_ut)

    def test_leak_detection_catches_temp_dirs_and_kills_processes_first(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work_root = Path(td).resolve()
            tmp_dir = work_root / "tmp"
            tmp_dir.mkdir(parents=True)

            # Clean TMPDIR passes
            ve.assert_clean_run_resources(work_root, tmp_dir, {}, "clean")

            # Leaked bloodb-* temp dir fails
            leaked_dir = tmp_dir / "bloodb-abc123"
            leaked_dir.mkdir()
            with self.assertRaises(AssertionError) as ctx_dir:
                ve.assert_clean_run_resources(work_root, tmp_dir, {}, "leaked-dir")
            self.assertIn("bloodb-abc123", str(ctx_dir.exception))

            # Synthetic ps filtering scoped strictly to work_root
            fake_after = {
                1001: (1, "/other/dir/bloodb serve"),
                1002: (1, f"{work_root}/mongoose/project/node_modules/@bloodb/bloodb/vendor/bloodb-linux-x64 serve"),
            }
            leaked = ve.find_leaked_bloodb_processes(work_root, before_pids={}, after_pids=fake_after)
            self.assertEqual(len(leaked), 1)
            self.assertEqual(leaked[0][0], 1002)

            # Real spawned dummy child (single python process tagged with work_root + bloodb)
            # AND leaked_dir STILL present: assert_clean_run_resources MUST kill the leaked process
            # AND report both process and directory leaks in one AssertionError.
            before = ve.snapshot_processes()
            proc = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)", str(work_root / "bloodb-dummy-leak")],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                with self.assertRaises(AssertionError) as ctx_both:
                    ve.assert_clean_run_resources(work_root, tmp_dir, before, "leaked-both")
                msg = str(ctx_both.exception)
                self.assertIn("Leaked bloodb child processes", msg)
                self.assertIn("bloodb-abc123", msg)
                # Confirm process was actually killed before AssertionError was raised
                proc.wait(timeout=2)
                self.assertIsNotNone(proc.returncode)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)
                leaked_dir.rmdir()

    def test_guarded_run_resources_cleans_up_on_exception_and_preserves_original_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work_root = Path(td).resolve()
            tmp_dir = work_root / "tmp"
            tmp_dir.mkdir(parents=True)

            proc: subprocess.Popen[bytes] | None = None
            try:
                with self.assertRaises(RuntimeError) as ctx:
                    with ve._guarded_run_resources(work_root, tmp_dir, "guarded-err"):
                        proc = subprocess.Popen(
                            [sys.executable, "-c", "import time; time.sleep(30)", str(work_root / "bloodb-guarded-leak")],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        raise RuntimeError("original test failure")
                self.assertIn("original test failure", str(ctx.exception))
                assert proc is not None
                proc.wait(timeout=2)
                self.assertIsNotNone(proc.returncode)
            finally:
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)

    def test_pymongo_read_ready_json_timeout_terminates_without_deadlock(self) -> None:
        pymongo_dir = ve.REPO_ROOT / "examples" / "pymongo"
        fake_pymongo = types.ModuleType("pymongo")
        fake_pymongo.MongoClient = object  # type: ignore[attr-defined]
        fake_pymongo.ReturnDocument = object  # type: ignore[attr-defined]
        fake_coll = types.ModuleType("pymongo.collation")
        fake_coll.Collation = object  # type: ignore[attr-defined]
        fake_err = types.ModuleType("pymongo.errors")
        fake_err.DuplicateKeyError = Exception  # type: ignore[attr-defined]
        fake_err.OperationFailure = Exception  # type: ignore[attr-defined]

        with mock.patch.dict(
            sys.modules,
            {
                "pymongo": fake_pymongo,
                "pymongo.collation": fake_coll,
                "pymongo.errors": fake_err,
            },
        ), mock.patch.object(sys, "path", [str(pymongo_dir), *sys.path]):
            import importlib
            mod = importlib.import_module("test_bloodb_pymongo")
            importlib.reload(mod)

            with tempfile.TemporaryDirectory() as td:
                fake_script = Path(td) / "hang.sh"
                fake_script.write_text("#!/bin/sh\necho 'hanging before ready' >&2\nexec sleep 30\n", encoding="utf-8")
                fake_script.chmod(0o755)
                proc = subprocess.Popen(
                    [str(fake_script)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
                t0 = time.monotonic()
                try:
                    with self.assertRaises(RuntimeError) as ctx:
                        mod._read_ready_json(proc, timeout_sec=0.25)
                    elapsed = time.monotonic() - t0
                    self.assertLess(elapsed, 2.5)
                    self.assertIn("Timed out after 0.25s", str(ctx.exception))
                    self.assertIn("hanging before ready", str(ctx.exception))
                    self.assertIsNotNone(proc.poll())
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)
                    for s in (proc.stdout, proc.stderr):
                        if s is not None:
                            s.close()

    def test_clean_env_strips_blood_and_preserves_proxy_and_tls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            blood_bin_dir = root / ".blood" / "bin"
            blood_bin_dir.mkdir(parents=True)
            (blood_bin_dir / "blood").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (blood_bin_dir / "blood").chmod(0o755)

            home_dir = root / "home"
            tmp_dir = root / "tmp"
            cache_dir = root / "cache"
            fake_env = {
                "PATH": f"{blood_bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
                "BLOODB_BIN": "/should/strip",
                "BLOODB_DOWNLOAD_BASE_URL": "https://evil.example",
                "BLOODB_ALLOW_INSECURE_DOWNLOAD": "1",
                "NODE_AUTH_TOKEN": "secret",
                "npm_config_registry": "https://custom.invalid",
                "NODE_EXTRA_CA_CERTS": "/etc/ssl/certs/ca-certificates.crt",
                "HTTPS_PROXY": "http://proxy.local:8080",
                "NO_PROXY": "127.0.0.1,localhost",
            }
            with mock.patch.dict(os.environ, fake_env, clear=True):
                env = ve.build_clean_env(
                    home_dir,
                    tmp_dir,
                    cache_dir,
                    download_base_url="http://127.0.0.1:45678",
                    allow_insecure=True,
                )

            self.assertNotIn(str(blood_bin_dir), env["PATH"])
            self.assertNotIn("BLOODB_BIN", env)
            self.assertNotIn("NODE_AUTH_TOKEN", env)
            self.assertNotIn("npm_config_registry", env)
            self.assertEqual(env["NODE_EXTRA_CA_CERTS"], "/etc/ssl/certs/ca-certificates.crt")
            self.assertEqual(env["HTTPS_PROXY"], "http://proxy.local:8080")
            self.assertEqual(env["NO_PROXY"], "127.0.0.1,localhost")
            self.assertEqual(env["BLOODB_DOWNLOAD_BASE_URL"], "http://127.0.0.1:45678")
            self.assertEqual(env["BLOODB_ALLOW_INSECURE_DOWNLOAD"], "1")
            self.assertEqual(env["HOME"], str(home_dir))
            self.assertEqual(env["TMPDIR"], str(tmp_dir))

    def test_local_release_http_server_serves_assets_and_records_requests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plat = pr.detect_host_platform()
            fake_bin = tpr._make_fake_binary(root / "bloodb-fake", plat)
            rel_dir = root / "release"
            summary = pr.package_release(fake_bin, "0.3.1", plat, rel_dir)
            tb_name = str(summary["tarball_name"])

            with ve.start_local_release_server(rel_dir) as srv:
                sums = urllib.request.urlopen(f"{srv.base_url}/SHA256SUMS.txt", timeout=5).read()
                self.assertEqual(sums, (rel_dir / "SHA256SUMS.txt").read_bytes())

                tb = urllib.request.urlopen(f"{srv.base_url}/{tb_name}", timeout=5).read()
                self.assertEqual(tb, (rel_dir / tb_name).read_bytes())

                with self.assertRaises(urllib.error.HTTPError) as ctx_404:
                    urllib.request.urlopen(f"{srv.base_url}/missing.tar.gz", timeout=5)
                self.assertEqual(ctx_404.exception.code, 404)

                reqs = srv.snapshot_requests()
                self.assertIn(("/SHA256SUMS.txt", 200), reqs)
                self.assertIn((f"/{tb_name}", 200), reqs)
                self.assertIn(("/missing.tar.gz", 404), reqs)

    @unittest.skipIf(os.name == "nt", "POSIX process groups only")
    def test_run_checked_timeout_kills_process_group_descendants(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            cmd = ["/bin/sh", "-c", "node -e 'setInterval(()=>{},1000)' & echo $!; wait"]
            child_pid: int | None = None
            confirmed_dead = False
            try:
                with self.assertRaises(RuntimeError) as ctx:
                    ve._run_checked(
                        cmd,
                        cwd=cwd,
                        env=os.environ.copy(),
                        label="timeout-descendant-kill",
                        timeout=0.5,
                    )
                msg = str(ctx.exception)
                self.assertIn("timed out after 0.5s", msg)
                self.assertIsInstance(ctx.exception.__cause__, subprocess.TimeoutExpired)

                m = re.search(r"--- stdout ---\n(\d+)\b", msg)
                self.assertIsNotNone(m, f"Expected spawned node child PID in stdout, got:\n{msg}")
                assert m is not None
                child_pid = int(m.group(1))
                self.assertFalse(ve._is_pid_alive(child_pid), f"Descendant PID {child_pid} still alive after timeout")
                confirmed_dead = True
            finally:
                if child_pid is not None and not confirmed_dead:
                    try:
                        os.kill(child_pid, signal.SIGKILL)
                    except OSError:
                        pass

    @unittest.skipIf(os.name == "nt", "POSIX process groups only")
    def test_run_checked_timeout_escalates_to_sigkill_and_reaps_sigterm_ignoring_descendant(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            # Grandchild installs SIG_IGN FIRST, then prints its own PID before exec'ing sleep.
            # Thus once PID appears on stdout, SIGTERM is guaranteed to be ignored, forcing SIGKILL escalation.
            cmd = ["/bin/sh", "-c", "sh -c \"trap '' TERM; echo \\$\\$; exec sleep 60\" & wait"]
            child_pid: int | None = None
            confirmed_dead = False
            sent_signals: list[int] = []
            real_killpg = os.killpg

            def _spy_killpg(pgid: int, sig: int) -> None:
                if sig != 0:
                    sent_signals.append(sig)
                real_killpg(pgid, sig)

            try:
                with mock.patch.object(os, "killpg", side_effect=_spy_killpg):
                    with self.assertRaises(RuntimeError) as ctx:
                        ve._run_checked(
                            cmd,
                            cwd=cwd,
                            env=os.environ.copy(),
                            label="timeout-sigterm-ignore-kill",
                            timeout=0.5,
                        )
                msg = str(ctx.exception)
                self.assertIn("timed out after 0.5s", msg)
                m = re.search(r"--- stdout ---\n(\d+)\b", msg)
                self.assertIsNotNone(m, f"Expected spawned child PID in stdout, got:\n{msg}")
                assert m is not None
                child_pid = int(m.group(1))
                self.assertIn(signal.SIGTERM, sent_signals)
                self.assertIn(signal.SIGKILL, sent_signals)
                self.assertFalse(ve._is_pid_alive(child_pid), f"Descendant PID {child_pid} still alive after SIGKILL")
                confirmed_dead = True
            finally:
                if child_pid is not None and not confirmed_dead:
                    try:
                        os.kill(child_pid, signal.SIGKILL)
                    except OSError:
                        pass

    @unittest.skipIf(os.name == "nt", "POSIX process groups only")
    def test_kill_process_group_escalates_to_sigkill_on_keyboard_interrupt_during_grace_wait(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cmd = ["/bin/sh", "-c", "sh -c \"trap '' TERM; echo \\$\\$; exec sleep 60\" & wait"]
            proc = subprocess.Popen(
                cmd,
                cwd=td,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            child_pid: int | None = None
            confirmed_dead = False
            sent_signals: list[int] = []
            real_killpg = os.killpg
            real_wait_gone = ve._wait_process_group_gone
            wait_calls = 0

            def _spy_killpg(pgid: int, sig: int) -> None:
                if sig != 0:
                    sent_signals.append(sig)
                real_killpg(pgid, sig)

            def _interrupt_first_wait(p: subprocess.Popen[str], timeout_s: float) -> bool:
                nonlocal wait_calls
                wait_calls += 1
                if wait_calls == 1:
                    raise KeyboardInterrupt("simulated SIGINT during SIGTERM grace wait")
                return real_wait_gone(p, timeout_s)

            try:
                assert proc.stdout is not None
                pid_line = proc.stdout.readline().strip()
                self.assertTrue(pid_line.isdigit(), f"Expected child PID line, got {pid_line!r}")
                child_pid = int(pid_line)
                with (
                    mock.patch.object(os, "killpg", side_effect=_spy_killpg),
                    mock.patch.object(ve, "_wait_process_group_gone", side_effect=_interrupt_first_wait),
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        ve._kill_process_group(proc, term_timeout=2.0, kill_timeout=2.0)
                self.assertIn(signal.SIGTERM, sent_signals)
                self.assertIn(signal.SIGKILL, sent_signals)
                self.assertFalse(ve._is_pid_alive(child_pid), f"Descendant PID {child_pid} leaked on KeyboardInterrupt")
                confirmed_dead = True
            finally:
                if not confirmed_dead:
                    ve._kill_process_group(proc, term_timeout=0.1, kill_timeout=1.0)
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass

    def test_read_lockfile_bloodb_version_and_github_actions_npm_ci_selection(self) -> None:
        real_lock = ve.REPO_ROOT / "examples" / "github-actions" / "package-lock.json"
        self.assertEqual(ve.read_lockfile_bloodb_version(real_lock), "0.3.1")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_valid_examples_tree(root)
            lock_path = root / "examples" / "github-actions" / "package-lock.json"

            # Missing entry -> safe None fallback
            self.assertIsNone(ve.read_lockfile_bloodb_version(lock_path))
            # Corrupt JSON -> safe None fallback
            corrupt = root / "corrupt-lock.json"
            corrupt.write_text("{not json", encoding="utf-8")
            self.assertIsNone(ve.read_lockfile_bloodb_version(corrupt))
            # Non-existent file -> safe None fallback
            self.assertIsNone(ve.read_lockfile_bloodb_version(root / "does-not-exist.json"))

            # Lockfile pins 0.3.1 while npm/package.json is bumped to 0.3.2
            (root / "npm" / "package.json").write_text(
                json.dumps({"name": "@bloodb/bloodb", "version": "0.3.2"}, indent=2) + "\n",
                encoding="utf-8",
            )
            lock_path.write_text(
                json.dumps(
                    {
                        "lockfileVersion": 3,
                        "packages": {
                            "node_modules/@bloodb/bloodb": {"version": "0.3.1"},
                        },
                    }
                ),
                encoding="utf-8",
            )

            calls: list[tuple[bool, bool]] = []
            tmp_dir = root / "tmp"
            tmp_dir.mkdir()

            def _fake_install(*args: object, **kwargs: object) -> tuple[Path, Path, Path, Path, dict[str, str]]:
                calls.append((bool(kwargs["use_npm_ci"]), bool(kwargs["rewrite_dep"])))
                return root / "proj", root / "home", tmp_dir, root / "bin", {}

            tap_ok = subprocess.CompletedProcess(
                ["node"],
                0,
                "TAP version 13\nok 1 - a\nok 2 - b\n# tests 2\n# pass 2\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n",
                "",
            )
            with mock.patch.object(ve, "_install_node_example", side_effect=_fake_install), mock.patch.object(
                ve, "_run_checked", return_value=tap_ok
            ):
                res_match = ve.run_github_actions_example(
                    repo_root=root,
                    work_root=root,
                    dep_spec="0.3.1",
                    version="0.3.1",
                    host_platform="linux-x64",
                    server_ctx=None,
                )
                self.assertTrue(res_match["used_npm_ci"])

                res_diff = ve.run_github_actions_example(
                    repo_root=root,
                    work_root=root,
                    dep_spec="0.3.2",
                    version="0.3.2",
                    host_platform="linux-x64",
                    server_ctx=None,
                )
                self.assertFalse(res_diff["used_npm_ci"])

            self.assertEqual(calls, [(True, False), (False, True)])


if __name__ == "__main__":
    unittest.main()
