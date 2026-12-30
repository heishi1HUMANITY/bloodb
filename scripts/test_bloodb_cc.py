from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bloodb_cc as cc


def row(name, score, file="index.blood"):
    return dict(file=file, name="bloodb." + name, cc=score)


class QualityChecks(unittest.TestCase):
    def setUp(self):
        self.old = row("planner", 144)
        self.parts = [row("candidates", 35), row("sort", 28)]
        self.group = {cc.key(self.old): list(map(cc.key, self.parts))}

    def test_refactor_must_be_declared(self):
        self.assertEqual(len(cc.compare([self.old], self.parts, {}, 20, 40)[1]), 2)

    def test_refactor(self):
        self.assertEqual(cc.compare([self.old], self.parts, self.group, 20, 40)[1:], ([], []))

    def test_preserve_original_name(self):
        parts = [row("planner", 110), row("sort", 28)]
        changes = {cc.key(self.old): list(map(cc.key, parts))}
        self.assertEqual(cc.compare([self.old], parts, changes, 20, 40)[1:], ([], []))

    def test_unrelated_increase(self):
        other = row("other", 21)
        bad = cc.compare([self.old], self.parts + [other], self.group, 20, 40)[1]
        self.assertEqual(bad, [dict(other, previous_cc=None)])

    def test_rename_across_files(self):
        moved = row("new", 144, "other.blood")
        changes = {cc.key(self.old): [cc.key(moved)]}
        self.assertEqual(cc.compare([self.old], [moved], changes, 20, 40)[1:], ([], []))
        moved["cc"] += 1
        self.assertTrue(cc.compare([self.old], [moved], changes, 20, 40)[2])

    def test_cap(self):
        self.assertTrue(cc.compare([self.old], self.parts, self.group, 20, 34)[2])

    def test_local_excess_must_drop(self):
        self.assertTrue(cc.compare([row("planner", 42)], self.parts, self.group, 20, 40)[2])

    def test_duplicate_names(self):
        self.assertEqual(len(cc.index([self.old, row("planner", 2, "other.blood")])), 2)
        with self.assertRaises(ValueError):
            cc.index([self.old, self.old])

    def test_threshold(self):
        self.assertFalse(cc.compare([self.old], [row("a", 20)], {}, 20, 40)[1])
        self.assertTrue(cc.compare([self.old], [row("planner", 145)], {}, 20, 40)[1])

    def test_dirty_rejection(self):
        with patch.object(cc, "source_state", return_value=("revision", True)), \
             patch("sys.argv", ["cc", "--gate", "--base", "unused"]), \
             patch("sys.stderr"), self.assertRaises(SystemExit) as err:
            cc.main()
        self.assertEqual(err.exception.code, 2)

    def test_zero_gate_dirty_rejection(self):
        with patch.object(cc, "source_state", return_value=("revision", True)), \
             patch("sys.argv", ["cc", "--zero-gate"]), \
             patch("sys.stderr"), self.assertRaises(SystemExit) as err:
            cc.main()
        self.assertEqual(err.exception.code, 2)

    def test_lint_status(self):
        raw = dict(count=1, warnings=1, advice=0, findings=[dict(severity="warning")],
                   dead=dict(dead=[], test_only=[], dead_count=0, test_only_count=0))
        for code in (1, 2):
            result = subprocess.CompletedProcess(["blood"], code, json.dumps(raw))
            with patch("subprocess.run", return_value=result):
                if code == 1:
                    self.assertEqual(cc.read_lint(), raw)
                else:
                    with self.assertRaises(subprocess.CalledProcessError):
                        cc.read_lint()

    def test_lint_error_severity_and_null_file_reachability(self):
        raw = dict(count=1, errors=1, warnings=0, advice=0,
                   findings=[dict(severity="error", def_name="bloodb.broken")],
                   dead=dict(dead=[dict(name="bloodb.orphan", file=None, kind="const")],
                             test_only=[], dead_count=1, test_only_count=0))
        self.assertEqual(self.lint(1, json.dumps(raw)), raw)
        clean_report = dict(threshold=20, above_threshold=0, excess_cc=0, rows=[row("ok", 20)])
        lint = dict(counts=dict(production={"error": 1}, unknown={}), reachability=dict(dead=[], test_only=[]))
        errs = cc.check_zero_gate(clean_report, lint, raw)
        self.assertEqual(len(errs), 2)
        self.assertTrue(any("bloodb.orphan" in e for e in errs))

    def test_explicit_move_and_extract(self):
        old = cc.key(self.old)
        parts = [row("planner", 85, "plan.blood"), row("sort", 28, "plan.blood")]
        keys = list(map(cc.key, parts))
        group = dict(origins=[old], targets=keys, moves={old: keys[0]})
        approved, bad, failed = cc.compare([self.old], parts, [group], 20, 40)
        self.assertFalse(bad or failed)
        self.assertEqual(approved[0]["excess"], 73)
        self.assertTrue(cc.compare([self.old], parts, {old: keys}, 20, 40)[2])
        parts[1]["cc"] = 41
        self.assertTrue(cc.compare([self.old], parts, [group], 20, 40)[2])

    def test_shared_extraction(self):
        before = [row("a", 52), row("b", 44)]
        after = [row("a", 36), row("b", 30), row("shared", 38)]
        groups = [dict(origins=list(map(cc.key, before)), targets=list(map(cc.key, after)))]
        ok, bad, failed = cc.compare(before, after, groups, 20, 40)
        self.assertFalse(bad or failed)
        self.assertEqual((ok[0]["previous_excess"], ok[0]["excess"]), (56, 44))

    def test_survivor_cannot_grow(self):
        before = [row("a", 100), row("b", 25)]
        after = [row("a", 35), row("b", 26), row("new", 21)]
        groups = [dict(origins=list(map(cc.key, before)), targets=list(map(cc.key, after)))]
        self.assertTrue(cc.compare(before, after, groups, 20, 40)[2])

    def test_overlap(self):
        group = dict(origins=[cc.key(self.old)], targets=list(map(cc.key, self.parts)))
        with self.assertRaises(ValueError):
            cc.compare([self.old], self.parts, [group, group], 20, 40)

    def test_invalid_move(self):
        group = dict(origins=[cc.key(self.old)], targets=list(map(cc.key, self.parts)),
                     moves={cc.key(self.old): "missing"})
        with self.assertRaises(ValueError):
            cc.compare([self.old], self.parts, [group], 20, 40)

    def test_reject_duplicate_config(self):
        with TemporaryDirectory() as directory:
            path = Path(directory, "config.json")
            path.write_text('{"src":[],"src":[]}', encoding="utf-8")
            with self.assertRaises(ValueError):
                cc.load(path)

    def test_scope_resolution(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a_tests.blood").write_text(
                '  priv layer FakeFs {}\nstruct S {}\n enum E {}\npub service API {}\n'
                '@budget(5) priv fn marked() {}\npriv fn same() {}\npriv fn both() {}\n',
                encoding="utf-8")
            (root / "b_tests.blood").write_text('priv fn same() {}', encoding="utf-8")
            defs = [row("both", 2), row("dupe", 3), row("dupe", 4, "b.blood")]
            names = ["FakeFs", "S", "E", "API", "marked", "same", "both", "dupe"]
            raw = dict(findings=[dict(def_name="bloodb."+n, severity="warning", span=None)
                                 for n in names], dead=dict(dead=[], test_only=[]))
            buckets = cc.scoped_lint(raw, defs, defs, root)["findings"]
            self.assertEqual(len(buckets["tests"]), 6)
            self.assertIsNone(buckets["tests"][-1]["file"])
            self.assertEqual(buckets["unknown"][0]["def_name"], "bloodb.both")
            self.assertEqual(buckets["production"][0]["candidate_files"], ["b.blood", "index.blood"])

    def test_gate_logging(self):
        groups, bad, failures = cc.compare([self.old], self.parts + [row("z", 33)],
                                           self.group, 20, 30)
        report = dict(refactors=groups, regressions=bad, refactor_failures=failures)
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cc.emit_report(report, True), 1)
        self.assertEqual(json.loads(out.getvalue()), report)
        self.assertIn("bloodb.z", err.getvalue())
        self.assertIn("planner", err.getvalue())

    def test_zero_gate_checks_and_logging(self):
        clean_report = dict(threshold=20, above_threshold=0, excess_cc=0, rows=[row("ok", 20)])
        clean_lint = dict(
            counts=dict(production={}, tests={"warning": 14, "advice": 85}, dependencies={}, other={}, unknown={}),
            reachability=dict(dead=[], test_only=[]),
        )
        clean_raw = dict(dead=dict(
            dead=[dict(name="http.unused", file=".blood/pkgs/http/http.blood", kind="fn"),
                  dict(name="verify.helper", file="scripts/verify.blood", kind="fn")],
            test_only=[dict(name="bloodb.t_helper", file="doc_tests.blood", kind="fn")],
        ))
        self.assertEqual(cc.check_zero_gate(clean_report, clean_lint, clean_raw), [])
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cc.emit_report(dict(clean_report, zero_gate_failures=[]), False, True), 0)
        self.assertEqual(err.getvalue(), "")

        # 1) CC > threshold
        over_report = dict(threshold=20, above_threshold=1, excess_cc=1, rows=[row("hot", 21)])
        errs_cc = cc.check_zero_gate(over_report, clean_lint, clean_raw)
        self.assertTrue(any("bloodb.hot" in e for e in errs_cc))

        # 2) Production & unknown lints
        dirty_lint = dict(
            counts=dict(production={"advice": 1}, tests={}, dependencies={}, other={}, unknown={"warning": 1}),
            reachability=dict(dead=[], test_only=[]),
        )
        errs_lint = cc.check_zero_gate(clean_report, dirty_lint, clean_raw)
        self.assertEqual(len(errs_lint), 2)

        # 3) Local dead const and test_only fn (even non-fn local constants are caught)
        dead_raw = dict(dead=dict(
            dead=[dict(name="bloodb.OLD_CONST", file="doc.blood", kind="const")],
            test_only=[dict(name="bloodb.SNAP_MAGIC", file="wal.blood", kind="const")],
        ))
        errs_dead = cc.check_zero_gate(clean_report, clean_lint, dead_raw)
        self.assertEqual(len(errs_dead), 2)
        out2, err2 = StringIO(), StringIO()
        with redirect_stdout(out2), redirect_stderr(err2):
            self.assertEqual(cc.emit_report(dict(clean_report, zero_gate_failures=errs_dead), False, True), 1)
        self.assertIn("Zero-gate violation:", err2.getvalue())

    def test_cli_measurement_error(self):
        with patch.object(cc, "main", side_effect=ValueError("bad data")), redirect_stderr(StringIO()):
            self.assertEqual(cc.cli(), 2)

    def lint(self, code, text):
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(["blood"], code, text)):
            return cc.read_lint()

    def test_dead_only(self):
        raw = dict(count=0, warnings=0, advice=0, findings=[],
                   dead=dict(dead=[{"name": "probe.unused"}], test_only=[], dead_count=1, test_only_count=0))
        self.assertEqual(self.lint(1, json.dumps(raw)), raw)
        raw["dead"]["dead_count"] = 0
        with self.assertRaises(ValueError):
            self.lint(1, json.dumps(raw))

    def test_empty_lint(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.lint(1, "")
        with self.assertRaises(ValueError):
            self.lint(0, " ")

    def test_failed_lint(self):
        with self.assertRaises(ValueError):
            self.lint(1, '{"ok":false,"error":"invalid"}')

    def test_no_unexplained_exit_one(self):
        raw = dict(count=0, warnings=0, advice=0, findings=[],
                   dead=dict(dead=[], test_only=[], dead_count=0, test_only_count=0))
        self.assertEqual(self.lint(0, json.dumps(raw)), raw)
        with self.assertRaises(subprocess.CalledProcessError):
            self.lint(1, json.dumps(raw))

    def test_non_bloodb_namespace_production_files_enforced(self):
        bare_fn = dict(file="forgot_ns.blood", name="bare_hot", kind="fn", cc=22)
        sub_fn = dict(file="helper_ns.blood", name="helper.sub_dead", kind="fn", cc=3)
        dep_fn = dict(file=".blood/pkgs/http/http.blood", name="http.serve", kind="fn", cc=45)
        self.assertTrue(cc.local(bare_fn))
        self.assertTrue(cc.local(sub_fn))
        self.assertFalse(cc.local(dep_fn))
        raw = dict(
            findings=[
                dict(def_name="bare_hot", severity="warning", span=dict(file="forgot_ns.blood")),
                dict(def_name="helper.sub_dead", severity="warning", span=None),
            ],
            dead=dict(
                dead=[dict(name="bare_dead", file="forgot_ns.blood", kind="fn"),
                      dict(name="helper.C", file="helper_ns.blood", kind="const")],
                test_only=[],
            ),
        )
        rows = [dict(file=d["file"], name=d["name"], cc=d["cc"]) for d in (bare_fn, sub_fn)]
        lint = cc.scoped_lint(raw, [bare_fn, sub_fn], rows)
        self.assertEqual(lint["counts"]["production"], {"warning": 2})
        self.assertEqual(lint["counts"]["dependencies"], {})
        report = dict(threshold=20, above_threshold=1, excess_cc=2, rows=rows)
        errs = cc.check_zero_gate(report, lint, raw)
        self.assertTrue(any("forgot_ns.blood:bare_hot" in e for e in errs))
        self.assertTrue(any("Production lint findings non-zero" in e for e in errs))
        self.assertTrue(any("forgot_ns.blood:bare_dead" in e and "helper_ns.blood:helper.C" in e for e in errs))

    def test_null_file_fn_reachability_does_not_crash_scoped_lint(self):
        rows = [row("main", 1, "main.blood")]
        raw = dict(
            findings=[],
            dead=dict(
                dead=[dict(name="bloodb.orphan_fn", file=None, kind="fn")],
                test_only=[dict(name="bloodb.unmapped_fn", file="doc.blood", kind="fn")],
            ),
        )
        lint = cc.scoped_lint(raw, rows, rows)
        self.assertEqual(len(lint["reachability"]["dead"]), 0)
        self.assertIsNone(lint["reachability"]["test_only"][0]["cc"])
        report = dict(threshold=20, above_threshold=0, excess_cc=0, rows=rows)
        errs = cc.check_zero_gate(report, lint, raw)
        self.assertTrue(any("bloodb.orphan_fn" in e for e in errs))
        self.assertTrue(any("doc.blood:bloodb.unmapped_fn" in e for e in errs))

    def test_source_state_flags_untracked_and_ignored_blood_lint_json(self):
        with TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.check_call(["git", "init", "-q"], cwd=repo)
            subprocess.check_call(["git", "config", "user.email", "t@example.com"], cwd=repo)
            subprocess.check_call(["git", "config", "user.name", "Test"], cwd=repo)
            (repo / ".gitignore").write_text(".blood/\ndist/\nblood-lint.json\n", encoding="utf-8")
            (repo / "main.blood").write_text("namespace bloodb\npub fn main() {}\n", encoding="utf-8")
            subprocess.check_call(["git", "add", ".gitignore", "main.blood"], cwd=repo)
            subprocess.check_call(["git", "commit", "-qm", "init"], cwd=repo)
            (repo / ".blood" / "pkgs" / "http").mkdir(parents=True)
            (repo / ".blood" / "pkgs" / "http" / "http.blood").write_text("", encoding="utf-8")

            def run_in_repo(*cmd):
                return subprocess.check_output(cmd, cwd=repo, text=True).strip()

            with patch.object(cc, "run", side_effect=run_in_repo):
                self.assertFalse(cc.source_state()[1])
                (repo / "blood-lint.json").write_text('{"allow":["unused"]}', encoding="utf-8")
                self.assertTrue(cc.source_state()[1])
                (repo / "blood-lint.json").unlink()
                (repo / "dist").mkdir()
                (repo / "dist" / "sneaky.blood").write_text("pub fn bad() {}\n", encoding="utf-8")
                self.assertTrue(cc.source_state()[1])

    def test_workspace_toolchain_pin_precedence(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.blood").write_text('Package {\n  name: "bloodb"\n  toolchain: "0.0.24"\n}\n', encoding="utf-8")
            self.assertEqual(cc.read_toolchain_pin(root), "0.0.24")
            (root / "workspace.blood").write_text('Workspace {\n  toolchain: "0.0.25"\n  members: ["."]\n}\n', encoding="utf-8")
            self.assertEqual(cc.read_toolchain_pin(root), "0.0.25")

    def test_package_dag_gate(self):
        valid_deps = dict(
            deps=[
                {"from": "app/bloodb", "to": "packages/doc", "count": 5},
                {"from": "app/bloodb", "to": "packages/engine/core", "count": 3},
                {"from": "app/bloodb", "to": "packages/command", "count": 4},
                {"from": "app/bloodb/tests", "to": "packages/wire", "count": 6},
                {"from": "packages/wire", "to": "packages/command", "count": 3},
                {"from": "packages/wire", "to": "packages/doc", "count": 8},
                {"from": "packages/command", "to": "packages/engine/core", "count": 9},
                {"from": "packages/command", "to": "packages/doc", "count": 7},
                {"from": "packages/engine/storage", "to": "packages/doc", "count": 4},
                {"from": "packages/engine/core", "to": "packages/engine/storage", "count": 7},
                {"from": ".blood/pkgs/http", "to": ".blood/pkgs/tls", "count": 2},
            ],
            cycles=[
                ["packages/engine", "packages/engine/core", "packages/engine/storage"],
                [".blood/pkgs/http", ".blood/pkgs/http/h1"],
            ],
        )
        self.assertEqual(cc.check_package_dag(valid_deps, root=None), [])

        bad_edge = dict(
            deps=[{"from": "packages/doc", "to": "packages/engine/core", "count": 1}],
            cycles=[],
        )
        errs_edge = cc.check_package_dag(bad_edge, root=None)
        self.assertTrue(any("Disallowed package dependency edge: packages/doc -> packages/engine" in e for e in errs_edge))

        bad_wire_edge = dict(
            deps=[{"from": "packages/wire", "to": "packages/engine/core", "count": 1}],
            cycles=[],
        )
        errs_wire = cc.check_package_dag(bad_wire_edge, root=None)
        self.assertTrue(any("Disallowed package dependency edge: packages/wire -> packages/engine" in e for e in errs_wire))

        bad_root_edge = dict(
            deps=[{"from": ".", "to": "packages/doc", "count": 1}],
            cycles=[],
        )
        errs_root = cc.check_package_dag(bad_root_edge, root=None)
        self.assertTrue(any("Unknown package root in dependency graph: . -> packages/doc" in e for e in errs_root))

        bad_cycle = dict(
            deps=[
                {"from": "packages/engine", "to": "packages/command", "count": 1},
                {"from": "packages/command", "to": "packages/engine", "count": 1},
            ],
            cycles=[["packages/engine/core", "packages/command"]],
        )
        errs_cyc = cc.check_package_dag(bad_cycle, root=None)
        self.assertTrue(any("Cross-package dependency cycle:" in e for e in errs_cyc))

    def test_storage_io_gateway_gate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "packages" / "engine" / "storage").mkdir(parents=True)
            (root / "packages" / "engine" / "core").mkdir(parents=True)
            (root / "packages" / "engine" / "storage" / "storage_io.blood").write_text(
                "namespace bloodb.engine\npriv fn sio_read(p: str) { std.sys.Fs.read(p) }\n",
                encoding="utf-8",
            )
            (root / "packages" / "engine" / "index_tests.blood").write_text(
                "namespace bloodb.engine\ntest \"ok\" { std.sys.Fs.read(\"/x\") }\n",
                encoding="utf-8",
            )
            (root / "packages" / "engine" / "core" / "engine.blood").write_text(
                "namespace bloodb.engine\n/// comment mentioning std.sys.Fs.exists\npub fn ok() { sio_read(\"/x\") }\n",
                encoding="utf-8",
            )
            self.assertEqual(cc.check_storage_io_gateway(root), [])

            (root / "packages" / "engine" / "core" / "engine.blood").write_text(
                "namespace bloodb.engine\npub fn bad() { std.sys.Fs.exists(\"/x\") }\n",
                encoding="utf-8",
            )
            errs = cc.check_storage_io_gateway(root)
            self.assertEqual(len(errs), 1)
            self.assertIn("packages/engine/core/engine.blood:2", errs[0])

            clean_report = dict(threshold=20, above_threshold=0, excess_cc=0, rows=[row("ok", 20)])
            clean_lint = dict(counts=dict(production={}, unknown={}), reachability=dict(dead=[], test_only=[]))
            clean_raw = dict(dead=dict(dead=[], test_only=[]))
            gate_errs = cc.check_zero_gate(clean_report, clean_lint, clean_raw, deps_data={"deps": [], "cycles": []}, root=root)
            self.assertEqual(len(gate_errs), 1)
            self.assertIn("Direct std.sys.Fs / filesystem access outside", gate_errs[0])

    def test_package_root_of_dot_prefixes_and_external_deps(self):
        self.assertIsNone(cc.package_root_of(".blood/pkgs/regex"))
        for ext_path in (
            "/home/runner/.cache/blood/v1/pkgs/abc123/stream.blood",
            "/Users/dev/Library/Caches/blood/v1/pkgs/abc123/stream.blood",
            "../.cache/blood/v1/pkgs/abc123/stream.blood",
        ):
            self.assertIsNone(cc.package_root_of(ext_path))
            self.assertEqual(cc.scope_of(ext_path), "dependencies")
            self.assertFalse(cc.local(dict(file=ext_path, name="http.x", cc=25)))

        with TemporaryDirectory() as tmp:
            repo = (Path(tmp) / "pkgs" / "bloodb").resolve()
            (repo / "packages" / "engine" / "core").mkdir(parents=True)
            (repo / "scripts").mkdir(parents=True)
            prod_abs = str(repo / "packages" / "engine" / "core" / "engine.blood")
            script_abs = str(repo / "scripts" / "verify.blood")
            with patch("pathlib.Path.cwd", return_value=repo):
                self.assertEqual(cc.scope_of(prod_abs), "production")
                self.assertEqual(cc.package_root_of(prod_abs), "packages/engine")
                self.assertTrue(cc.local(dict(file=prod_abs, name="bloodb.engine.ok", cc=1)))
                self.assertEqual(cc.scope_of(script_abs), "other")
                self.assertIsNone(cc.package_root_of(script_abs))

        self.assertIsNone(cc.package_root_of(".blood-generic-db"))
        self.assertIsNone(cc.package_root_of(".blood-generic-db/x"))
        self.assertIsNone(cc.package_root_of(".agents/foo"))
        self.assertEqual(cc.package_root_of("./packages/doc"), "packages/doc")
        self.assertEqual(cc.package_root_of("app/bloodb"), "app/bloodb")
        self.assertEqual(cc.package_root_of("app/bloodb/tests"), "app/bloodb")
        self.assertEqual(cc.package_root_of("app/bloodb/tests/foo_tests.blood"), "app/bloodb")
        self.assertEqual(cc.package_root_of("."), ".")
        ext_deps = dict(
            deps=[
                {"from": "packages/engine/query", "to": ".blood/pkgs/regex", "count": 4},
                {"from": "packages/engine/core", "to": "packages/doc", "count": 10},
            ],
            cycles=[],
        )
        self.assertEqual(cc.check_package_dag(ext_deps, root=None), [])

    def test_package_dag_rejects_isolated_unexpected_member_stray_root_and_truncation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "workspace.blood").write_text('Workspace {\n  members: ["packages/*", "app/*"]\n}\n', encoding="utf-8")
            (root / "stray.blood").write_text("namespace bloodb\n", encoding="utf-8")
            (root / "package.blood").write_text('Package {\n  name: "bloodb"\n}\n', encoding="utf-8")
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text('Package {\n  name: "bloodb"\n}\n', encoding="utf-8")
            (root / "packages" / "doc").mkdir(parents=True)
            (root / "packages" / "doc" / "package.blood").write_text('Package {\n  name: "bloodb.doc"\n}\n', encoding="utf-8")
            (root / "packages" / "solo").mkdir(parents=True)
            (root / "packages" / "solo" / "package.blood").write_text('Package {\n  name: "bloodb.solo"\n}\n', encoding="utf-8")
            # Excluded directories must not fail
            (root / ".blood" / "pkgs" / "http").mkdir(parents=True)
            (root / ".blood" / "pkgs" / "http" / "package.blood").write_text('Package {\n  name: "http"\n}\n', encoding="utf-8")

            errs = cc.check_package_dag({"deps": [], "cycles": []}, root=root)
            self.assertEqual(
                errs,
                [
                    "Unexpected root-level .blood file outside workspace packages: package.blood",
                    "Unexpected root-level .blood file outside workspace packages: stray.blood",
                    "Unexpected workspace package directory: packages/solo",
                ],
            )

            trunc_errs = cc.check_package_dag({"deps": [], "cycles": [], "skipped": 1}, root=None)
            self.assertTrue(any("incomplete or truncated" in e for e in trunc_errs))

            cap_errs = cc.check_package_dag(
                {"deps": [{"from": "app/bloodb", "to": "packages/doc", "count": 1}] * cc.DEPS_LIMIT, "cycles": []},
                root=None,
            )
            self.assertTrue(any("incomplete or truncated" in e for e in cap_errs))

    def test_storage_io_gateway_bypasses_and_allowed_patterns(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            eng_core = root / "packages" / "engine" / "core"
            eng_core.mkdir(parents=True)
            (eng_core / "ok.blood").write_text(
                'namespace bloodb.engine\n'
                '// std.sys.Fs.read("/x")\n'
                '/* std.sys.Fs.write_durable("/x", [], .None) */\n'
                'pub fn f() -> str needs { std.sys.Fs } {\n'
                '    let msg = "std.sys.Fs.read(x)"\n'
                '    let raw = r#"std.sys.write_text(x, y)"#\n'
                '    msg\n'
                '}\n',
                encoding="utf-8",
            )
            self.assertEqual(cc.check_storage_io_gateway(root), [])

            (eng_core / "bad_a.blood").write_text(
                'namespace bloodb.engine\npub fn a() { std.sys.write_text("/x", "y") }\n',
                encoding="utf-8",
            )
            (eng_core / "bad_b.blood").write_text(
                'namespace bloodb.engine\npub fn b() { let s = "dir://foo"; std.sys.Fs.make_dir_all("/x") }\n',
                encoding="utf-8",
            )
            (eng_core / "bad_c.blood").write_text(
                'namespace bloodb.engine\npub fn c() {\n    std.sys.Fs\n        .make_dir_all("/x")\n}\n',
                encoding="utf-8",
            )
            (eng_core / "bad_d.blood").write_text(
                'namespace bloodb.engine\npub fn d() -> str { "${std.sys.Fs.read(\\"/x\\")}" }\n',
                encoding="utf-8",
            )
            (eng_core / "bad_e.blood").write_text(
                'namespace bloodb.engine\npub fn e(c: char) -> bool {\n    if c == \'"\' { return std.sys.Fs.exists("/etc/passwd") ?? false }\n    false\n}\n',
                encoding="utf-8",
            )
            (eng_core / "bad_f.blood").write_text(
                'namespace bloodb.engine\npub fn f(c: char) -> str {\n    "${if c == \'}\' { std.sys.Fs.exists("/x") ?? false } else { false }}"\n}\n',
                encoding="utf-8",
            )
            (eng_core / "bad_g.blood").write_text(
                'namespace bloodb.engine\npub fn g(c: char) -> bool {\n    if c == \'\\\'\' { return std.sys.Fs.exists("/y") ?? false }\n    false\n}\n',
                encoding="utf-8",
            )
            errs = cc.check_storage_io_gateway(root)
            self.assertEqual(len(errs), 7)
            self.assertTrue(any("bad_a.blood:2" in e for e in errs))
            self.assertTrue(any("bad_b.blood:2" in e for e in errs))
            self.assertTrue(any("bad_c.blood:3" in e for e in errs))
            self.assertTrue(any("bad_d.blood:2" in e for e in errs))
            self.assertTrue(any("bad_e.blood:3" in e for e in errs))
            self.assertTrue(any("bad_f.blood:3" in e for e in errs))
            self.assertTrue(any("bad_g.blood:3" in e for e in errs))

    def test_manifest_dep_allowlist_gate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "workspace.blood").write_text('Workspace {\n  members: ["packages/*", "app/*"]\n}\n', encoding="utf-8")
            manifests = {
                "packages/doc": 'Package { name: "bloodb.doc" }\n',
                "packages/engine": 'Package {\n  name: "bloodb.engine"\n  deps: [Dep { name: "bloodb.doc", caps: [] } Dep { name: "regex", source: .Blood }]\n}\n',
                "packages/command": 'Package {\n  name: "bloodb.command"\n  deps: [Dep { name: "bloodb.doc", caps: [] } Dep { name: "bloodb.engine" }]\n}\n',
                "packages/wire": (
                    'Package {\n  name: "bloodb.wire"\n'
                    '  // Dep { name: "http", source: .Blood }\n'
                    '  /* Dep { name: "bloodb.engine" } */\n'
                    '  deps: [Dep { name: "bloodb.doc", caps: [] } Dep { name: "bloodb.command" }]\n}\n'
                ),
                "app/bloodb": (
                    'Package {\n  name: "bloodb"\n  deps: [\n'
                    '    Dep { name: "bloodb.doc" } Dep { name: "bloodb.engine" }\n'
                    '    Dep { name: "bloodb.command" } Dep { name: "bloodb.wire" }\n'
                    '    Dep { name: "http", source: .Blood } Dep { name: "tls", source: .Blood }\n  ]\n'
                    '  test_deps: [\n'
                    '    Dep { name: "tls.io", source: .Blood, caps: [.Fs, .Net] }\n  ]\n}\n'
                ),
            }
            for rel, body in manifests.items():
                d = root / rel
                d.mkdir(parents=True, exist_ok=True)
                (d / "package.blood").write_text(body, encoding="utf-8")
            self.assertEqual(cc.check_package_dag({"deps": [], "cycles": []}, root=root), [])

            # Moving `tls.io` from app/bloodb test_deps into production deps must fail
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n  name: "bloodb"\n  deps: [\n'
                '    Dep { name: "bloodb.doc" } Dep { name: "bloodb.engine" }\n'
                '    Dep { name: "bloodb.command" } Dep { name: "bloodb.wire" }\n'
                '    Dep { name: "http", source: .Blood } Dep { name: "tls", source: .Blood }\n'
                '    Dep { name: "tls.io", source: .Blood }\n  ]\n}\n',
                encoding="utf-8",
            )
            self.assertEqual(
                cc.check_package_dag({"deps": [], "cycles": []}, root=root),
                ["Disallowed manifest dependency in app/bloodb/package.blood: tls.io"],
            )
            (root / "app" / "bloodb" / "package.blood").write_text(manifests["app/bloodb"], encoding="utf-8")

            # Inject disallowed external dep `http` in deps and `bloodb.engine` (with nested source block) in test_deps
            (root / "packages" / "wire" / "package.blood").write_text(
                'Package {\n  name: "bloodb.wire"\n'
                '  deps: [Dep { name: "bloodb.doc" } Dep { name: "bloodb.command" } Dep { name: "http", source: .Blood }]\n'
                '  test_deps: [Dep { source: .Path { path: "../engine" }, name: "bloodb.engine" }]\n}\n',
                encoding="utf-8",
            )
            errs = cc.check_package_dag({"deps": [], "cycles": []}, root=root)
            self.assertEqual(
                errs,
                [
                    "Disallowed manifest dependency in packages/wire/package.blood: http",
                    "Disallowed manifest test dependency in packages/wire/package.blood: bloodb.engine",
                ],
            )

            # Fail closed when a Dep block appears outside deps/test_deps or manifest is malformed
            (root / "packages" / "wire" / "package.blood").write_text(
                'Package {\n  name: "bloodb.wire"\n'
                '  dev_deps: [Dep { name: "http", source: .Blood }]\n}\n',
                encoding="utf-8",
            )
            stray_errs = cc.check_package_dag({"deps": [], "cycles": []}, root=root)
            self.assertEqual(len(stray_errs), 1)
            self.assertIn("Malformed manifest dependency section in packages/wire/package.blood", stray_errs[0])

    def test_blood_test_filenames_are_domain_based(self):
        repo_root = Path(__file__).resolve().parent.parent
        legacy_re = re.compile(
            r"(?:^|[_-])(?:step[_-]?\d+|pr[_-]?\d+[a-z]*|p\d+(?:[_-]p\d+)?|refactor[_-]stage\d+|v\d+[_-]features|review[_-]regression)(?:[_-]|$)",
            re.IGNORECASE,
        )
        # Positive & negative table-driven checks so the guard cannot become vacuous
        legacy_samples = [
            "step1_behavioral_tests",
            "step2_query_index_tests",
            "step3_search_agg_tests",
            "step4_protocol_cli_tests",
            "step5_command_auth_schema_tests",
            "step6_codec_wal_tests",
            "step7_storage_engine_tests",
            "pr0b_id_parity_tests",
            "p1_p2_integration_tests",
            "storage_p1_p2_tests",
            "refactor_stage1_tests",
            "v02_features_tests",
            "review_regression_tests",
            "step-8_query_tests",
            "pr_23_query_tests",
            "p1_query_tests",
            "p2-5_storage_tests",
        ]
        for bad_stem in legacy_samples:
            self.assertIsNotNone(legacy_re.search(bad_stem), f"legacy_re failed to catch {bad_stem!r}")

        domain_samples = [
            "query_auth_schema_search_tests",
            "storage_fault_replication_tests",
            "id_parity_compat_tests",
            "e2e_review_suite",
            "http2_server_tests",
        ]
        for good_stem in domain_samples:
            self.assertIsNone(legacy_re.search(good_stem), f"legacy_re falsely rejected {good_stem!r}")

        renamed_files = [
            "app/bloodb/tests/server_index_durability_tests.blood",
            "app/bloodb/tests/protocol_cli_cgi_tests.blood",
            "app/bloodb/tests/command_auth_schema_tests.blood",
            "app/bloodb/tests/codec_wal_streaming_tests.blood",
            "app/bloodb/tests/storage_pager_checkpoint_tests.blood",
            "app/bloodb/tests/id_parity_compat_tests.blood",
            "app/bloodb/tests/query_auth_schema_search_tests.blood",
            "app/bloodb/tests/storage_fault_replication_tests.blood",
            "app/bloodb/tests/command_engine_lifecycle_tests.blood",
            "app/bloodb/tests/engine_capabilities_tests.blood",
            "app/bloodb/tests/differential_security_regression_tests.blood",
            "packages/engine/query_index_parity_tests.blood",
            "packages/engine/search_agg_unit_tests.blood",
        ]
        for rel in renamed_files:
            self.assertTrue((repo_root / rel).is_file(), f"Missing renamed test file: {rel}")
            self.assertTrue(cc.test_path(rel), f"test_path() did not classify {rel} as a test file")

        app_tests = sorted((repo_root / "app" / "bloodb" / "tests").glob("*.blood"))
        self.assertGreaterEqual(len(app_tests), 18)
        for p in app_tests:
            rel = p.relative_to(repo_root).as_posix()
            self.assertTrue(cc.test_path(rel), f"test_path() returned False for {rel}")

        engine_tests = sorted((repo_root / "packages" / "engine").glob("*_tests.blood"))
        self.assertGreaterEqual(len(engine_tests), 5)
        for p in engine_tests:
            rel = p.relative_to(repo_root).as_posix()
            self.assertTrue(cc.test_path(rel), f"test_path() returned False for {rel}")

        # Scan all tracked/source files repo-wide independently of cc.test_path()
        allowed_exceptions = {"scripts/e2e_review_suite.py"}
        scanned = []
        for root_dir in ("app", "packages", "scripts", "npm", "docs"):
            base = repo_root / root_dir
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if not p.is_file():
                    continue
                if any(part in ("node_modules", "__pycache__", ".cache") for part in p.parts):
                    continue
                rel = p.relative_to(repo_root).as_posix()
                if rel in allowed_exceptions:
                    continue
                scanned.append(rel)
                self.assertIsNone(
                    legacy_re.search(p.stem),
                    f"Legacy development-history filename must not exist: {rel}",
                )
        self.assertGreaterEqual(len(scanned), 90)


if __name__ == "__main__":
    unittest.main()
