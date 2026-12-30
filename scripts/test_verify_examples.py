"""Unit tests for scripts/verify_examples.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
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
        "      - run: npm test # uses @bloodb/bloodb\n",
        encoding="utf-8",
    )


class VerifyExamplesUnitTests(unittest.TestCase):
    def test_real_repo_manifests_and_workflows_valid(self) -> None:
        ve.validate_example_manifests(ve.REPO_ROOT)

        ci_text = (ve.REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("Run npm package E2E tests", ci_text)
        self.assertIn("Run CI-verified runnable examples (local-pack parity)", ci_text)
        self.assertIn("python3 scripts/verify_examples.py --mode local-pack --binary dist/bloodb.cgi", ci_text)
        self.assertLess(
            ci_text.index("Run npm package E2E tests"),
            ci_text.index("Run CI-verified runnable examples (local-pack parity)"),
        )

        smoke_path = ve.REPO_ROOT / ".github" / "workflows" / "examples-smoke.yml"
        self.assertTrue(smoke_path.is_file())
        smoke_text = smoke_path.read_text(encoding="utf-8")
        ve.validate_yaml_structure(smoke_text, str(smoke_path))
        self.assertIn("permissions:\n  contents: read", smoke_text)
        self.assertIn("workflow_dispatch:", smoke_text)
        self.assertIn("cron: '0 4 * * 1'", smoke_text)
        self.assertIn("actions/checkout@11d5960a326750d5838078e36cf38b85af677262", smoke_text)
        self.assertIn("verify_examples.py", smoke_text)
        self.assertIn("--mode published", smoke_text)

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

    def test_missing_host_tools_fails_loudly(self) -> None:
        with mock.patch.object(shutil, "which", side_effect=lambda name, path=None: None if name == "npm" else "/usr/bin/" + name):
            with self.assertRaises(RuntimeError) as ctx:
                ve.check_required_host_tools(("mongoose",))
            self.assertIn("npm", str(ctx.exception))

    def test_github_actions_workflow_rejects_bad_yaml_services_and_write_perms(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wf = Path(td) / "ci.yml"

            # Tabs disallowed
            wf.write_text("name: CI\n\ton:\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ve.validate_github_actions_workflow(wf)

            # Write permissions disallowed
            wf.write_text(
                "name: CI\non:\n  push:\npermissions:\n  contents: write\njobs:\n  test:\n    steps:\n      - run: npm test # @bloodb/bloodb\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                ve.validate_github_actions_workflow(wf)

            # Docker services disallowed
            wf.write_text(
                "name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n    services:\n      mongo:\n        image: mongo\n    steps:\n      - run: npm test # @bloodb/bloodb\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                ve.validate_github_actions_workflow(wf)

            # Missing @bloodb/bloodb reference
            wf.write_text(
                "name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n    steps:\n      - run: npm test\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                ve.validate_github_actions_workflow(wf)

    def test_no_silent_skips_in_all_runner_parsers(self) -> None:
        # 1. node --test TAP
        good_tap = "TAP version 13\n# tests 5\n# pass 5\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n"
        self.assertEqual(ve.parse_node_tap_counts(good_tap)["pass"], 5)
        for bad_tap in (
            good_tap.replace("# tests 5\n# pass 5", "# tests 0\n# pass 0"),
            good_tap.replace("# skipped 0", "# skipped 1"),
            good_tap.replace("# todo 0", "# todo 1"),
            good_tap.replace("# fail 0", "# fail 1"),
            "TAP version 13\n",
        ):
            with self.assertRaises(ValueError):
                ve.parse_node_tap_counts(bad_tap)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 2. Vitest JSON
            v_rep = root / "vitest.json"
            v_rep.write_text(
                json.dumps(
                    {
                        "success": True,
                        "numTotalTests": 4,
                        "numPassedTests": 4,
                        "numFailedTests": 0,
                        "numPendingTests": 0,
                        "numTodoTests": 0,
                        "testResults": [{"assertionResults": [{"status": "passed"}]}],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(ve.parse_vitest_json_report(v_rep), {"total": 4, "passed": 4})

            for bad_payload in (
                {"success": True, "numTotalTests": 0, "numPassedTests": 0, "numFailedTests": 0, "numPendingTests": 0, "numTodoTests": 0},
                {"success": True, "numTotalTests": 4, "numPassedTests": 3, "numFailedTests": 0, "numPendingTests": 1, "numTodoTests": 0},
                {"success": True, "numTotalTests": 4, "numPassedTests": 3, "numFailedTests": 0, "numPendingTests": 0, "numTodoTests": 1},
                {
                    "success": True,
                    "numTotalTests": 4,
                    "numPassedTests": 4,
                    "numFailedTests": 0,
                    "numPendingTests": 0,
                    "numTodoTests": 0,
                    "testResults": [{"assertionResults": [{"status": "skipped"}]}],
                },
            ):
                v_rep.write_text(json.dumps(bad_payload), encoding="utf-8")
                with self.assertRaises(ValueError):
                    ve.parse_vitest_json_report(v_rep)

            # 3. Jest JSON
            j_rep = root / "jest.json"
            j_rep.write_text(
                json.dumps(
                    {
                        "success": True,
                        "numTotalTests": 4,
                        "numPassedTests": 4,
                        "numFailedTests": 0,
                        "numPendingTests": 0,
                        "numTodoTests": 0,
                        "testResults": [{"assertionResults": [{"status": "passed"}]}],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(ve.parse_jest_json_report(j_rep), {"total": 4, "passed": 4})
            j_rep.write_text(
                json.dumps(
                    {
                        "success": True,
                        "numTotalTests": 4,
                        "numPassedTests": 3,
                        "numFailedTests": 0,
                        "numPendingTests": 1,
                        "numTodoTests": 0,
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                ve.parse_jest_json_report(j_rep)

        # 4. Python unittest
        self.assertEqual(ve.parse_unittest_output("test_a ... ok\n\nRan 5 tests in 0.120s\n\nOK\n"), {"total": 5, "passed": 5})
        for bad_ut in (
            "Ran 0 tests in 0.000s\n\nOK\n",
            "Ran 5 tests in 0.120s\n\nOK (skipped=1)\n",
            "Ran 5 tests in 0.120s\n\nFAILED (failures=1)\n",
            "no summary",
        ):
            with self.assertRaises(ValueError):
                ve.parse_unittest_output(bad_ut)

    def test_leak_detection_catches_temp_dirs_and_processes(self) -> None:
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
            leaked_dir.rmdir()

            # Synthetic ps filtering scoped strictly to work_root
            fake_after = {
                1001: (1, "/other/dir/bloodb serve"),
                1002: (1, f"{work_root}/mongoose/project/node_modules/@bloodb/bloodb/vendor/bloodb-linux-x64 serve"),
            }
            leaked = ve.find_leaked_bloodb_processes(work_root, before_pids={}, after_pids=fake_after)
            self.assertEqual(len(leaked), 1)
            self.assertEqual(leaked[0][0], 1002)

            # Real spawned dummy child tagged with work_root + bloodb is caught and cleaned up
            dummy_bin = work_root / "bloodb-dummy-leak"
            dummy_bin.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
            dummy_bin.chmod(0o755)
            before = ve.snapshot_processes()
            proc = subprocess.Popen([str(dummy_bin)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                with self.assertRaises(AssertionError) as ctx_proc:
                    ve.assert_clean_run_resources(work_root, tmp_dir, before, "leaked-proc")
                self.assertIn("Leaked bloodb child processes", str(ctx_proc.exception))
            finally:
                try:
                    proc.kill()
                except OSError:
                    pass
                proc.wait(timeout=2)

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


if __name__ == "__main__":
    unittest.main()
