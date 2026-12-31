from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_benchmarks as rb  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
COMMIT_TEST_SHA = "f0b396f99675e6df160244ee0c59f7062840fb87"


def _stage_temp_repo(tmp_dir: Path, *, include_compat: bool = False) -> Path:
    files_to_copy = [
        Path("app/bloodb/package.blood"),
        Path("workspace.blood"),
        rb.BENCH_JSON_REL,
        rb.DOCS_BENCH_REL,
        rb.README_REL,
        *rb.SVG_FILES.values(),
    ]
    if include_compat:
        files_to_copy.extend(
            [
                Path("benchmarks/results/compat_coverage.json"),
                Path("docs/compatibility.md"),
                Path("assets/svg/compat-scorecard-dark.svg"),
                Path("assets/svg/compat-scorecard-light.svg"),
                Path("scripts/mongo_compat/compat_catalog.json"),
                Path("scripts/mongo_compat/compat_coverage.py"),
                Path("scripts/mongo_compat/normalizer.py"),
                Path("scripts/mongo_compat/pymongo_suite.py"),
                Path("scripts/mongo_compat/node_driver_suite.mjs"),
                Path("scripts/mongo_compat/mongoose_app_suite.mjs"),
            ]
        )
    for rel in files_to_copy:
        src = REPO_ROOT / rel
        dst = tmp_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return tmp_dir


def _write_bench_json(root: Path, data: dict, *, allow_nan: bool = False) -> None:
    jp = root / rb.BENCH_JSON_REL
    jp.write_text(json.dumps(data, indent=2, allow_nan=allow_nan) + "\n", encoding="utf-8")


def _load_bench_json(root: Path) -> dict:
    return json.loads((root / rb.BENCH_JSON_REL).read_text(encoding="utf-8"))


class RenderBenchmarksTests(unittest.TestCase):
    def test_repo_freshness_check_passes(self) -> None:
        data = rb.check_repo(REPO_ROOT)
        self.assertEqual(data["provenance"]["bloodb_version"], rb.read_bloodb_package_version(REPO_ROOT))
        self.assertGreaterEqual(data["provenance"]["pairs"], 5)
        readme_text = (REPO_ROOT / rb.README_REL).read_text(encoding="utf-8")
        self.assertIn("<strong>Drop-in MongoDB-compatible test database</strong>", readme_text)
        self.assertIn(rb.render_readme_hero_line(data), readme_text)

    def test_cli_check_and_render_check_pass(self) -> None:
        for argv in (["--repo-root", str(REPO_ROOT), "check"], ["--repo-root", str(REPO_ROOT), "render", "--check"]):
            out = StringIO()
            err = StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = rb.main(argv)
            self.assertEqual(rc, 0, msg=f"CLI {argv} failed: {err.getvalue()}")

    def test_deterministic_rendering_identical_bytes(self) -> None:
        raw_text = (REPO_ROOT / rb.BENCH_JSON_REL).read_text(encoding="utf-8")
        data = rb._loads_strict_json(raw_text)
        readme_text = (REPO_ROOT / rb.README_REL).read_text(encoding="utf-8")

        for theme in ("dark", "light"):
            self.assertEqual(rb.render_lifecycle_svg(data, theme), rb.render_lifecycle_svg(data, theme))
            self.assertEqual(rb.render_footprint_svg(data, theme), rb.render_footprint_svg(data, theme))

        self.assertEqual(rb.render_benchmarks_md(data), rb.render_benchmarks_md(data))
        self.assertEqual(
            rb.update_readme_benchmark_text(readme_text, data),
            rb.update_readme_benchmark_text(readme_text, data),
        )

    def test_independent_stats_and_both_svg_themes(self) -> None:
        data = _load_bench_json(REPO_ROOT)
        prov = data["provenance"]
        b1_runs = data["bench1"]["runs"]
        b2_runs = data["bench2"]["runs"]
        b3_runs = data["bench3"]["runs"]

        # Independently compute medians from raw runs (not hardcoded constants)
        b1_m_med = statistics.median([float(r["total_ms"]) for r in b1_runs["mongoms"]])
        b1_mem_med = statistics.median([float(r["total_ms"]) for r in b1_runs["bloodb_memory"]])
        b2_jt_med = statistics.median([float(r["total_ms"]) for r in b2_runs["mongoms_j_true"]])
        b2_def_med = statistics.median([float(r["total_ms"]) for r in b2_runs["mongoms_default"]])
        b2_d_med = statistics.median([float(r["total_ms"]) for r in b2_runs["bloodb_disk"]])
        b3_m_med = statistics.median([float(r["total_ms"]) for r in b3_runs["mongoms"]])
        b3_mem_med = statistics.median([float(r["total_ms"]) for r in b3_runs["bloodb_memory"]])
        rss_m_mib = statistics.median([float(r["vm_hwm_kb"]) for r in b3_runs["mongoms"]]) / 1024.0
        bin_b_mib = int(data["system"]["bloodb_packaging"]["portable_binary_bytes"]) / (1024.0 * 1024.0)

        for theme in ("dark", "light"):
            lc_svg = (REPO_ROOT / rb.SVG_FILES[f"lifecycle_{theme}"]).read_text(encoding="utf-8")
            fp_svg = (REPO_ROOT / rb.SVG_FILES[f"footprint_{theme}"]).read_text(encoding="utf-8")
            for svg_text, rel in ((lc_svg, rb.SVG_FILES[f"lifecycle_{theme}"]), (fp_svg, rb.SVG_FILES[f"footprint_{theme}"])):
                root = ET.fromstring(svg_text)
                self.assertTrue(root.tag.endswith("svg"), msg=f"{rel} invalid root: {root.tag}")
                self.assertIn(prov["bloodb_version"], svg_text)
                self.assertIn(prov["mongo_version"], svg_text)
                for hex_tok in (rb.THEMES[theme]["bg"], rb.THEMES[theme]["panel"], rb.THEMES[theme]["ink"], rb.THEMES[theme]["memory"]):
                    self.assertIn(hex_tok, svg_text)

            self.assertIn(f"{b1_m_med:.1f} ms", lc_svg)
            self.assertIn(f"{b1_mem_med:.1f} ms", lc_svg)
            self.assertIn(f"{b2_d_med:.1f} ms", lc_svg)
            self.assertIn(f"{b2_jt_med / b2_d_med:.1f}× vs j:true · {b2_def_med / b2_d_med:.1f}× vs j:false", lc_svg)
            self.assertIn(f"{b3_m_med:.1f} ms", lc_svg)
            self.assertIn(f"{b3_mem_med:.1f} ms", lc_svg)

            self.assertIn(f"{rss_m_mib:.1f} MiB", fp_svg)
            self.assertIn(f"{bin_b_mib:.1f} MiB", fp_svg)

    def test_mutated_fixture_dynamic_labels_ratios_wording_and_axis(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            d = _load_bench_json(root)

            # Change mongo_version, invert Bench 2 bloodb_disk ranking (> mongod), diverge disk vs memory RSS,
            # and adjust mongoms_j_true total to test dynamic 0.50x ratio and dynamic axis ticks.
            d["provenance"]["mongo_version"] = "9.0.1"
            d["system"]["mongo_version"] = "9.0.1"

            for r in d["bench2"]["runs"]["mongoms_j_true"]:
                r["workload_ms"] = round(1458.44 - float(r["startup_ms"]) - float(r["teardown_ms"]), 3)
                r["total_ms"] = round(float(r["startup_ms"]) + float(r["workload_ms"]) + float(r["teardown_ms"]), 3)
                r["subprocess_total_ms"] = round(float(r["subprocess_startup_ms"]) + float(r["workload_ms"]) + float(r["subprocess_teardown_ms"]), 3)
            for k in ("workload_ms", "total_ms", "subprocess_total_ms"):
                vals = [float(r[k]) for r in d["bench2"]["runs"]["mongoms_j_true"]]
                d["bench2"]["summary"]["mongoms_j_true"][k] = {
                    "median": round(statistics.median(vals), 3),
                    "min": round(min(vals), 3),
                    "max": round(max(vals), 3),
                }

            for r in d["bench2"]["runs"]["bloodb_disk"]:
                r["workload_ms"] = round(1800.0 - float(r["startup_ms"]) - float(r["teardown_ms"]), 3)
                r["total_ms"] = round(float(r["startup_ms"]) + float(r["workload_ms"]) + float(r["teardown_ms"]), 3)
            for k in ("workload_ms", "total_ms"):
                vals = [float(r[k]) for r in d["bench2"]["runs"]["bloodb_disk"]]
                d["bench2"]["summary"]["bloodb_disk"][k] = {
                    "median": round(statistics.median(vals), 3),
                    "min": round(min(vals), 3),
                    "max": round(max(vals), 3),
                }

            for r in d["bench3"]["runs"]["bloodb_disk"]:
                r["vm_hwm_kb"] = 75120
            d["bench3"]["summary"]["bloodb_disk"]["vm_hwm_kb"] = {"median": 75120.0, "min": 75120.0, "max": 75120.0}

            d["bench2"]["verdicts"]["disk_total_vs_mongoms_default"] = "slower"
            d["bench2"]["verdicts"]["disk_total_vs_mongoms_j_true"] = "slower"
            d["bench2"]["verdicts"]["memory_total_vs_mongoms_j_true"] = "faster"
            d["verdict"] = "slower"
            d["verdict_vs_mongoms_default"] = "slower"
            d["verdict_vs_mongoms_j_true"] = "slower"
            b2_def_med = d["bench2"]["summary"]["mongoms_default"]["total_ms"]["median"]
            b2_jt_med = d["bench2"]["summary"]["mongoms_j_true"]["total_ms"]["median"]
            b2_mem_med = d["bench2"]["summary"]["bloodb_memory"]["total_ms"]["median"]
            d["speedup_bench2_vs_default_x"] = round(b2_def_med / 1800.0, 2)
            d["speedup_bench2_vs_j_true_x"] = round(b2_jt_med / 1800.0, 2)
            d["speedup_bench2_memory_vs_j_true_x"] = round(b2_jt_med / b2_mem_med, 2)

            _write_bench_json(root, d)
            rb.render_all(root, write=True)
            rb.check_repo(root)

            for theme in ("dark", "light"):
                lc_svg = (root / rb.SVG_FILES[f"lifecycle_{theme}"]).read_text(encoding="utf-8")
                fp_svg = (root / rb.SVG_FILES[f"footprint_{theme}"]).read_text(encoding="utf-8")
                self.assertIn("mongod 9.0.1", lc_svg)
                self.assertNotIn("mongod 8.3.16", lc_svg)
                self.assertIn("2000 ms", lc_svg)
                self.assertIn("1800.0 ms", lc_svg)
                self.assertNotIn('width="340.0"', lc_svg)  # 1800/2000 = 0.9 -> 306.0, not clamped to max_bar_w=340

                self.assertIn("mongod 9.0.1", fp_svg)
                self.assertNotIn("mongod 8.3.16", fp_svg)
                self.assertIn("BlooDB (disk)", fp_svg)
                self.assertIn("73.4 MiB", fp_svg)
                self.assertIn("2.5× less", fp_svg)
                self.assertIn("~25× less", fp_svg)

            docs_md = (root / rb.DOCS_BENCH_REL).read_text(encoding="utf-8")
            readme_md = (root / rb.README_REL).read_text(encoding="utf-8")
            self.assertIn("`0.50×` vs `j:false`", docs_md)
            self.assertNotIn("`0.83×` vs `j:false`", docs_md)
            self.assertIn("75,120", docs_md)
            self.assertIn("2.5× less", docs_md)
            self.assertIn("**73.4 MiB** (**2.5× less**)", readme_md)
            self.assertIn("**7.3 MiB** (**~25× less**)", readme_md)
            self.assertIn("while total suite time is `slower` vs `j:false`", readme_md)

    def test_import_subcommand_sanitizes_paths_and_renders(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            raw_report = _load_bench_json(root)
            del raw_report["provenance"]
            raw_report["system"]["bloodb_bin"] = "/home/runner/work/bloodb/dist/bloodb"
            raw_report["system"]["bloodb_packaging"]["portable_binary"] = "/home/runner/work/bloodb/dist/bloodb.cgi"
            raw_report["system"]["mongod_bin"] = "/home/runner/work/bloodb/.cache/mongo_compat/mongoms/mongod-x64-ubuntu-8.3.16"
            raw_report_path = root / "raw_report.json"
            raw_report_path.write_text(json.dumps(raw_report, indent=2), encoding="utf-8")

            # Remove rendered outputs first to verify --write recreates them cleanly
            (root / rb.BENCH_JSON_REL).unlink()
            (root / rb.SVG_FILES["lifecycle_dark"]).unlink()

            out = StringIO()
            err = StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = rb.main([
                    "--repo-root", str(root),
                    "import",
                    "--report", str(raw_report_path),
                    "--bloodb-commit", COMMIT_TEST_SHA,
                    "--measured-date", "2026-12-30",
                    "--os", "Ubuntu 24.04",
                    "--write",
                ])
            self.assertEqual(rc, 0, msg=err.getvalue())

            imported = _load_bench_json(root)
            self.assertEqual(imported["system"]["bloodb_bin"], "dist/bloodb")
            self.assertEqual(imported["system"]["bloodb_packaging"]["portable_binary"], "dist/bloodb.cgi")
            self.assertEqual(
                imported["system"]["mongod_bin"],
                ".cache/mongo_compat/mongoms/mongod-x64-ubuntu-8.3.16",
            )
            self.assertEqual(imported["provenance"]["bloodb_commit"], COMMIT_TEST_SHA)
            self.assertEqual(imported["provenance"]["blood_toolchain"], rb.read_blood_toolchain(root))
            rb.check_repo(root)

    def test_compat_and_bench_render_interoperate_in_both_orders(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp), include_compat=True)
            orig_readme = (root / rb.README_REL).read_text(encoding="utf-8")
            compat_script = str(REPO_ROOT / "scripts/mongo_compat/compat_coverage.py")
            bench_script = str(REPO_ROOT / "scripts/render_benchmarks.py")

            for seq in (
                [[compat_script, "render", "--write"], [bench_script, "render", "--write"]],
                [[bench_script, "render", "--write"], [compat_script, "render", "--write"]],
            ):
                for script, *args in seq:
                    res = subprocess.run(
                        [sys.executable, script, "--repo-root", str(root), *args],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(res.returncode, 0, msg=res.stderr)
                for chk_script in (compat_script, bench_script):
                    res = subprocess.run(
                        [sys.executable, chk_script, "--repo-root", str(root), "check"],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(res.returncode, 0, msg=res.stderr)
                self.assertEqual((root / rb.README_REL).read_text(encoding="utf-8"), orig_readme)

    def test_render_write_roundtrip_on_temp_repo(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            (root / rb.SVG_FILES["lifecycle_dark"]).write_text("<svg/>", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError):
                rb.check_repo(root)

            rb.render_all(root, write=True)
            data = rb.check_repo(root)
            self.assertEqual(data["provenance"]["bloodb_version"], rb.read_bloodb_package_version(root))

    def test_rejects_nan_infinity_null_bool_negative_zero(self) -> None:
        def _mutate_nan3(d: dict) -> None:
            for i in range(3):
                d["bench3"]["runs"]["bloodb_memory"][i]["total_ms"] = float("nan")
            d["bench3"]["summary"]["bloodb_memory"]["total_ms"] = {"median": 0.1, "min": 0.1, "max": 0.1}

        def _mutate_inf(d: dict) -> None:
            d["bench1"]["runs"]["bloodb_disk"][0]["ping_ms"] = float("inf")

        def _mutate_null(d: dict) -> None:
            for i in range(4):
                d["bench3"]["runs"]["bloodb_memory"][i]["total_ms"] = None
            d["bench3"]["runs"]["bloodb_memory"][4]["total_ms"] = 1.0
            d["bench3"]["summary"]["bloodb_memory"]["total_ms"] = {"median": 1.0, "min": 1.0, "max": 1.0}

        def _mutate_bool(d: dict) -> None:
            d["system"]["bloodb_packaging"]["npm_dependencies_count"] = False

        def _mutate_bool_run(d: dict) -> None:
            d["bench3"]["runs"]["bloodb_disk"][0]["error_parity_ok"] = True

        def _mutate_neg(d: dict) -> None:
            for r in d["bench1"]["runs"]["bloodb_memory"]:
                r["total_ms"] = -10.0
            d["bench1"]["summary"]["bloodb_memory"]["total_ms"] = {"median": -10.0, "min": -10.0, "max": -10.0}

        def _mutate_zero(d: dict) -> None:
            for r in d["bench1"]["runs"]["bloodb_memory"]:
                r["total_ms"] = 0.0
            d["bench1"]["summary"]["bloodb_memory"]["total_ms"] = {"median": 0.0, "min": 0.0, "max": 0.0}

        for name, mut, allow_nan in (
            ("nan3", _mutate_nan3, True),
            ("inf", _mutate_inf, True),
            ("null4", _mutate_null, False),
            ("bool_npm", _mutate_bool, False),
            ("bool_err_parity", _mutate_bool_run, False),
            ("neg", _mutate_neg, False),
            ("zero", _mutate_zero, False),
        ):
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                root = _stage_temp_repo(Path(tmp))
                d = _load_bench_json(root)
                before = json.dumps(d)
                mut(d)
                self.assertNotEqual(json.dumps(d, allow_nan=True), before)
                _write_bench_json(root, d, allow_nan=allow_nan)
                with self.assertRaises(rb.BenchValidationError):
                    rb.check_repo(root)

    def test_rejects_run_id_workload_component_sum_and_toplevel_tampers(self) -> None:
        cases = [
            ("dup_run_id", lambda d: d["bench1"]["runs"]["mongoms"][1].__setitem__("triplet", 0)),
            ("zero_write_cmds", lambda d: d["bench2"]["runs"]["bloodb_disk"][0].__setitem__("write_cmds", 0)),
            ("wrong_ops_total", lambda d: d["bench2"]["runs"]["bloodb_disk"][0].__setitem__("ops_total", 139)),
            ("bool_verified_count", lambda d: d["bench2"]["runs"]["bloodb_disk"][0].__setitem__("verified_final_counts", [True, 12, 12, 12, 12])),
            ("component_sum_mismatch", lambda d: d["bench2"]["runs"]["bloodb_disk"][0].__setitem__("workload_ms", d["bench2"]["runs"]["bloodb_disk"][0]["workload_ms"] + 0.05)),
            ("toplevel_speedup_tamper", lambda d: d.__setitem__("speedup_bench1_memory_x", 99999.0)),
            ("toplevel_verdict_tamper", lambda d: d.__setitem__("verdict", "bogus")),
            ("sys_vs_prov_mongo_ver", lambda d: d["system"].__setitem__("mongo_version", "1.0.0")),
            ("sys_vs_prov_nproc", lambda d: d["system"].__setitem__("nproc", 99)),
            ("sys_vs_prov_cpu", lambda d: d["system"].__setitem__("cpu_model", "Fake CPU")),
            ("sys_vs_prov_kernel", lambda d: d["system"].__setitem__("kernel", "0.0.0")),
            ("path_traversal", lambda d: d["system"].__setitem__("bloodb_bin", "../dist/bloodb")),
            ("leading_slash_path", lambda d: d["system"]["bloodb_packaging"].__setitem__("portable_binary", "/usr/bin/bloodb")),
            ("win_drive_path", lambda d: d["system"].__setitem__("mongod_bin", "C:/mongod")),
            ("non_dict_run", lambda d: d["bench1"]["runs"]["mongoms"].__setitem__(0, None)),
            ("missing_primary_limiter", lambda d: d.pop("primary_limiter")),
        ]
        for name, mut in cases:
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                root = _stage_temp_repo(Path(tmp))
                d = _load_bench_json(root)
                before = json.dumps(d)
                mut(d)
                self.assertNotEqual(json.dumps(d), before)
                _write_bench_json(root, d)
                out = StringIO()
                err = StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = rb.main(["--repo-root", str(root), "check"])
                self.assertEqual(rc, 1, msg=f"{name} unexpectedly passed")
                self.assertNotIn("Traceback", err.getvalue())
                self.assertIn("ERROR:", err.getvalue())

    def test_rejects_strace_and_limiter_tampers(self) -> None:
        cases = [
            (
                "strace_wall_ms_tamper",
                lambda d: d["profiler_strace"]["strace"].update(
                    {"fsync_wall_ms": 0.01, "fdatasync_wall_ms": 0.0, "sync_wall_ms": 0.01}
                ),
            ),
            (
                "strace_calls_vs_raw",
                lambda d: (
                    d["profiler_strace"]["strace"].__setitem__("fsync_calls", 1),
                    d["profiler_strace"]["strace"]["by_syscall"]["fsync"].__setitem__("calls", 1),
                ),
            ),
            (
                "strace_mem_has_fsync_raw",
                lambda d: d["profiler_strace_memory"].__setitem__(
                    "raw_strace_c",
                    d["profiler_strace_memory"]["raw_strace_c"].replace(
                        "------ -----------",
                        "  1.00    0.001000         100         1           fsync\n------ -----------",
                        1,
                    ),
                ),
            ),
            (
                "workload_ok_string_false",
                lambda d: d["profiler_strace_memory"].__setitem__("workload_ok", "false"),
            ),
            (
                "negative_profiler_rss",
                lambda d: d["profiler_strace"]["rss"].__setitem__("vm_hwm_kb", -999),
            ),
            (
                "fabricated_primary_limiter",
                lambda d: d.__setitem__("primary_limiter", "FAKE: 0 sync calls"),
            ),
        ]
        for name, mut in cases:
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                root = _stage_temp_repo(Path(tmp))
                d = _load_bench_json(root)
                before = json.dumps(d)
                mut(d)
                self.assertNotEqual(json.dumps(d), before)
                _write_bench_json(root, d)
                with self.assertRaises(rb.BenchValidationError):
                    rb.check_repo(root)

    def test_readme_marker_validation_across_all_modes(self) -> None:
        mutations = [
            (
                "swapped_compat",
                lambda t: t.replace(rb.README_COMPAT_BEGIN, "TMP_END")
                .replace(rb.README_COMPAT_END, rb.README_COMPAT_BEGIN)
                .replace("TMP_END", rb.README_COMPAT_END),
            ),
            (
                "dup_compat_begin",
                lambda t: t.replace(rb.README_COMPAT_BEGIN, f"{rb.README_COMPAT_BEGIN}\n{rb.README_COMPAT_BEGIN}"),
            ),
            (
                "missing_compat",
                lambda t: t.replace(rb.README_COMPAT_BEGIN, "").replace(rb.README_COMPAT_END, ""),
            ),
            (
                "overlapping_markers",
                lambda t: t.replace(rb.README_COMPAT_BEGIN, "").replace(
                    rb.README_BENCH_END, f"{rb.README_COMPAT_BEGIN}\n{rb.README_BENCH_END}"
                ),
            ),
            (
                "swapped_bench",
                lambda t: t.replace(rb.README_BENCH_BEGIN, "TMP_END")
                .replace(rb.README_BENCH_END, rb.README_BENCH_BEGIN)
                .replace("TMP_END", rb.README_BENCH_END),
            ),
            (
                "missing_hero",
                lambda t: t.replace(rb.README_HERO_BEGIN, "").replace(rb.README_HERO_END, ""),
            ),
            (
                "dup_hero_begin",
                lambda t: t.replace(rb.README_HERO_BEGIN, f"{rb.README_HERO_BEGIN}{rb.README_HERO_BEGIN}"),
            ),
            (
                "swapped_hero",
                lambda t: t.replace(rb.README_HERO_BEGIN, "TMP_END")
                .replace(rb.README_HERO_END, rb.README_HERO_BEGIN)
                .replace("TMP_END", rb.README_HERO_END),
            ),
            (
                "overlapping_hero_bench",
                lambda t: t.replace(rb.README_HERO_END, "").replace(
                    rb.README_BENCH_BEGIN, f"{rb.README_BENCH_BEGIN}{rb.README_HERO_END}"
                ),
            ),
        ]
        for name, mut in mutations:
            for argv in (["check"], ["render", "--check"], ["render", "--write"]):
                with self.subTest(name=name, argv=argv), TemporaryDirectory() as tmp:
                    root = _stage_temp_repo(Path(tmp))
                    rdm = root / rb.README_REL
                    orig = rdm.read_text(encoding="utf-8")
                    mutated = mut(orig)
                    self.assertNotEqual(mutated, orig)
                    rdm.write_text(mutated, encoding="utf-8")
                    out = StringIO()
                    err = StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        rc = rb.main(["--repo-root", str(root), *argv])
                    self.assertEqual(rc, 1, msg=f"{name} {argv} unexpectedly passed")
                    self.assertIn("ERROR:", err.getvalue())
                    # Ensure render --write did not overwrite README on marker error
                    self.assertEqual(rdm.read_text(encoding="utf-8"), mutated)

    def test_round2_strace_and_loadavg_tampering_rejected(self) -> None:
        def _set_strace_nan_row(d: dict[str, Any]) -> None:
            d["profiler_strace"]["raw_strace_c"] = d["profiler_strace"]["raw_strace_c"].replace(
                "0.407171", "NaN", 1
            )

        def _set_strace_nan_total(d: dict[str, Any]) -> None:
            lines = d["profiler_strace"]["raw_strace_c"].splitlines()
            for i, ln in enumerate(lines):
                if ln.strip().endswith("total"):
                    parts = ln.split()
                    parts[2] = "NaN"
                    lines[i] = " ".join(parts)
                    break
            d["profiler_strace"]["raw_strace_c"] = "\n".join(lines)

        def _null_by_syscall_field(field: str):
            def _mut(d: dict[str, Any]) -> None:
                d["profiler_strace"]["strace"]["by_syscall"]["fsync"][field] = None
            return _mut

        def _null_total_pct(d: dict[str, Any]) -> None:
            d["profiler_strace"]["strace"]["total"]["pct_time"] = None

        def _bad_loadavg(val: Any):
            def _mut(d: dict[str, Any]) -> None:
                d["system"]["loadavg_1_5_15"] = val
            return _mut

        cases = [
            ("strace_nan_row", _set_strace_nan_row),
            ("strace_nan_total", _set_strace_nan_total),
            ("by_syscall_errors_none", _null_by_syscall_field("errors")),
            ("by_syscall_usecs_none", _null_by_syscall_field("usecs_per_call")),
            ("by_syscall_pct_none", _null_by_syscall_field("pct_time")),
            ("total_pct_none", _null_total_pct),
            ("loadavg_contains_none", _bad_loadavg([0.1, None, 0.2])),
            ("loadavg_wrong_len", _bad_loadavg([0.1, 0.2])),
            ("loadavg_negative", _bad_loadavg([0.1, -0.5, 0.2])),
            ("loadavg_bool", _bad_loadavg([True, 0.1, 0.2])),
        ]
        for name, mut in cases:
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                root = _stage_temp_repo(Path(tmp))
                d = _load_bench_json(root)
                mut(d)
                _write_bench_json(root, d)
                with self.assertRaises(rb.BenchValidationError):
                    rb.check_repo(root)

    def test_footprint_ratio_handles_larger_and_equal_rss(self) -> None:
        self.assertEqual(rb._fmt_footprint_ratio(189964, 7488), "~25× less")
        self.assertEqual(rb._fmt_footprint_ratio(189964, 500000), "2.6× more")
        self.assertEqual(rb._fmt_footprint_ratio(189964, 189964), "~1× (equal)")
        self.assertEqual(
            rb._fmt_footprint_ratio(100, 1200, less_word="smaller", more_word="larger"),
            "~12× larger",
        )

        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            d = _load_bench_json(root)
            baseline_rss = float(d["bench3"]["summary"]["mongoms"]["vm_hwm_kb"]["median"])
            # Make disk RSS 500000 KiB (> baseline) and memory RSS equal to baseline.
            for r in d["bench3"]["runs"]["bloodb_disk"]:
                r["vm_hwm_kb"] = 500000
            d["bench3"]["summary"]["bloodb_disk"]["vm_hwm_kb"] = {
                "min": 500000.0,
                "median": 500000.0,
                "max": 500000.0,
            }
            for r in d["bench3"]["runs"]["bloodb_memory"]:
                r["vm_hwm_kb"] = int(baseline_rss)
            d["bench3"]["summary"]["bloodb_memory"]["vm_hwm_kb"] = {
                "min": float(int(baseline_rss)),
                "median": float(int(baseline_rss)),
                "max": float(int(baseline_rss)),
            }
            _write_bench_json(root, d)
            rb.render_all(root, write=True)
            rb.check_repo(root)

            for theme in ("dark", "light"):
                fp_svg = (root / rb.SVG_FILES[f"footprint_{theme}"]).read_text(encoding="utf-8")
                self.assertIn("2.6× more", fp_svg)
                self.assertIn("~1× (equal)", fp_svg)
                self.assertNotIn("~0× less", fp_svg)

            docs_md = (root / rb.DOCS_BENCH_REL).read_text(encoding="utf-8")
            readme_md = (root / rb.README_REL).read_text(encoding="utf-8")
            self.assertIn("2.6× more", docs_md)
            self.assertIn("~1× (equal)", docs_md)
            self.assertNotIn("~0× less", docs_md)
            self.assertIn("2.6× more", readme_md)
            self.assertIn("~1× (equal)", readme_md)
            self.assertNotIn("~0× less", readme_md)

    def test_benchmark_hero_auto_sync_and_tamper_detection(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            rdm = root / rb.README_REL
            orig = rdm.read_text(encoding="utf-8")

            # 1. Tampering hero text inside markers fails check & render --check, then render --write repairs it
            tampered = orig.replace("2.9 ms in-memory startup", "9.9 ms in-memory startup", 1)
            self.assertNotEqual(tampered, orig)
            rdm.write_text(tampered, encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError):
                rb.check_repo(root)
            with self.assertRaises(rb.BenchValidationError):
                rb.render_all(root, write=False)
            rb.render_all(root, write=True)
            self.assertEqual(rdm.read_text(encoding="utf-8"), orig)

            # 2. Mutating bench1 startup_ms, portable_binary_bytes, and npm_dependencies_count auto-updates hero
            d = _load_bench_json(root)
            for r in d["bench1"]["runs"]["bloodb_memory"]:
                r["startup_ms"] = 1.44
                r["total_ms"] = round(float(r["startup_ms"]) + float(r["ping_ms"]) + float(r["teardown_ms"]), 3)
            for k in ("startup_ms", "total_ms"):
                vals = [float(r[k]) for r in d["bench1"]["runs"]["bloodb_memory"]]
                d["bench1"]["summary"]["bloodb_memory"][k] = {
                    "min": min(vals),
                    "median": statistics.median(vals),
                    "max": max(vals),
                }
            b1_m_med = float(d["bench1"]["summary"]["mongoms"]["total_ms"]["median"])
            b1_mem_med = float(d["bench1"]["summary"]["bloodb_memory"]["total_ms"]["median"])
            d["speedup_bench1_memory_x"] = round(b1_m_med / b1_mem_med, 2)
            d["system"]["bloodb_packaging"]["portable_binary_bytes"] = int(5.2 * 1024 * 1024)
            _write_bench_json(root, d)

            rb.render_all(root, write=True)
            rb.check_repo(root)
            updated_rdm = rdm.read_text(encoding="utf-8")
            self.assertIn(
                f"{rb.README_HERO_BEGIN}1.4 ms in-memory startup · ~5.2 MiB binary · Zero npm deps · No Docker{rb.README_HERO_END}",
                updated_rdm,
            )

    @staticmethod
    def _relative_luminance(hex_color: str) -> float:
        h = hex_color.lstrip("#")
        r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
        def _lin(c: float) -> float:
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)

    @classmethod
    def _contrast_ratio(cls, fg: str, bg: str) -> float:
        l1 = cls._relative_luminance(fg)
        l2 = cls._relative_luminance(bg)
        hi, lo = max(l1, l2), min(l1, l2)
        return (hi + 0.05) / (lo + 0.05)

    def test_wcag_aa_contrast_ratios_for_all_themes(self) -> None:
        text_tokens = ("ink", "muted", "accent_text")
        bar_tokens = ("mongoms", "disk", "memory")
        for theme, pal in rb.THEMES.items():
            for tk in text_tokens:
                for surf in ("bg", "panel"):
                    ratio = self._contrast_ratio(pal[tk], pal[surf])
                    self.assertGreaterEqual(
                        ratio,
                        4.5,
                        msg=f"THEMES[{theme!r}] text {tk} ({pal[tk]}) on {surf} ({pal[surf]}) = {ratio:.2f}:1 < 4.5:1",
                    )
            for bk in bar_tokens:
                for surf in ("bg", "panel", "track"):
                    ratio = self._contrast_ratio(pal[bk], pal[surf])
                    self.assertGreaterEqual(
                        ratio,
                        3.0,
                        msg=f"THEMES[{theme!r}] bar/swatch {bk} ({pal[bk]}) on {surf} ({pal[surf]}) = {ratio:.2f}:1 < 3.0:1",
                    )

    def test_svg_accessibility_metadata_and_enriched_img_alts(self) -> None:
        data = _load_bench_json(REPO_ROOT)
        b1_mem = float(data["bench1"]["summary"]["bloodb_memory"]["total_ms"]["median"])
        b3_m = float(data["bench3"]["summary"]["mongoms"]["total_ms"]["median"])
        rss_m_mib = float(data["bench3"]["summary"]["mongoms"]["vm_hwm_kb"]["median"]) / 1024.0
        rss_mem_mib = float(data["bench3"]["summary"]["bloodb_memory"]["vm_hwm_kb"]["median"]) / 1024.0

        svg_ns = "{http://www.w3.org/2000/svg}"
        for kind, expected_id_prefix, expected_substrs in (
            ("lifecycle", "bench-lifecycle", (f"{b1_mem:.1f} ms", f"{b3_m:.1f} ms")),
            ("footprint", "bench-footprint", (f"{rss_m_mib:.1f} MiB", f"{rss_mem_mib:.1f} MiB")),
        ):
            for theme in ("dark", "light"):
                svg_path = REPO_ROOT / rb.SVG_FILES[f"{kind}_{theme}"]
                root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
                self.assertEqual(root.get("role"), "img")
                title_el = root.find(f"{svg_ns}title")
                desc_el = root.find(f"{svg_ns}desc")
                self.assertIsNotNone(title_el, msg=f"{svg_path} missing <title>")
                self.assertIsNotNone(desc_el, msg=f"{svg_path} missing <desc>")
                assert title_el is not None and desc_el is not None
                self.assertTrue((title_el.text or "").strip())
                self.assertTrue((desc_el.text or "").strip())
                self.assertEqual(title_el.get("id"), f"{expected_id_prefix}-title")
                self.assertEqual(desc_el.get("id"), f"{expected_id_prefix}-desc")
                self.assertEqual(
                    root.get("aria-labelledby"),
                    f"{expected_id_prefix}-title {expected_id_prefix}-desc",
                )
                for sub in expected_substrs:
                    self.assertIn(sub, desc_el.text or "", msg=f"{svg_path} <desc> missing {sub!r}")

        for md_path in (REPO_ROOT / rb.DOCS_BENCH_REL, REPO_ROOT / rb.README_REL):
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn(f'alt="{rb._attr_esc(rb._lifecycle_img_alt(data))}"', md_text)
            self.assertIn(f'alt="{rb._attr_esc(rb._footprint_img_alt(data))}"', md_text)
            self.assertIn(f"{b1_mem:.1f} ms in-memory", md_text)
            self.assertIn(f"Peak RSS {rss_mem_mib:.1f} MiB", md_text)


if __name__ == "__main__":
    unittest.main()
