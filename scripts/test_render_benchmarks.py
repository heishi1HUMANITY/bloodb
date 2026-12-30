from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_benchmarks as rb  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent


def _stage_temp_repo(tmp_dir: Path) -> Path:
    files_to_copy = [
        Path("app/bloodb/package.blood"),
        rb.BENCH_JSON_REL,
        rb.DOCS_BENCH_REL,
        rb.README_REL,
        *rb.SVG_FILES.values(),
    ]
    for rel in files_to_copy:
        src = REPO_ROOT / rel
        dst = tmp_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return tmp_dir


class RenderBenchmarksTests(unittest.TestCase):
    def test_repo_freshness_check_passes(self) -> None:
        data = rb.check_repo(REPO_ROOT)
        self.assertEqual(data["provenance"]["bloodb_version"], "0.3.1")
        self.assertEqual(data["provenance"]["pairs"], 5)

    def test_cli_check_and_render_check_pass(self) -> None:
        for argv in (["--repo-root", str(REPO_ROOT), "check"], ["--repo-root", str(REPO_ROOT), "render", "--check"]):
            out = StringIO()
            err = StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = rb.main(argv)
            self.assertEqual(rc, 0, msg=f"CLI {argv} failed: {err.getvalue()}")

    def test_deterministic_rendering_identical_bytes(self) -> None:
        raw_text = (REPO_ROOT / rb.BENCH_JSON_REL).read_text(encoding="utf-8")
        data = json.loads(raw_text)
        readme_text = (REPO_ROOT / rb.README_REL).read_text(encoding="utf-8")

        for theme in ("dark", "light"):
            self.assertEqual(rb.render_lifecycle_svg(data, theme), rb.render_lifecycle_svg(data, theme))
            self.assertEqual(rb.render_footprint_svg(data, theme), rb.render_footprint_svg(data, theme))

        self.assertEqual(rb.render_benchmarks_md(data), rb.render_benchmarks_md(data))
        self.assertEqual(
            rb.update_readme_benchmark_text(readme_text, data),
            rb.update_readme_benchmark_text(readme_text, data),
        )

    def test_svg_xml_validity_key_labels_and_vi_colors(self) -> None:
        for name, rel in rb.SVG_FILES.items():
            svg_text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            root = ET.fromstring(svg_text)
            self.assertTrue(root.tag.endswith("svg"), msg=f"{rel} root tag invalid: {root.tag}")
            self.assertIn("0.3.1", svg_text)
            self.assertIn("8.3.16", svg_text)
            if "dark" in name:
                for token in ("#090909", "#151821", "#e3e1dd", "#dc1f3a"):
                    self.assertIn(token, svg_text)
            else:
                for token in ("#faf9f7", "#f0eee9", "#090909", "#c81932"):
                    self.assertIn(token, svg_text)

        lc_dark = (REPO_ROOT / rb.SVG_FILES["lifecycle_dark"]).read_text(encoding="utf-8")
        self.assertIn("519.4 ms", lc_dark)
        self.assertIn("102.2 ms", lc_dark)

        fp_dark = (REPO_ROOT / rb.SVG_FILES["footprint_dark"]).read_text(encoding="utf-8")
        self.assertIn("185.5 MiB", fp_dark)
        self.assertIn("7.3 MiB", fp_dark)

    def test_render_write_roundtrip_on_temp_repo(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            (root / rb.SVG_FILES["lifecycle_dark"]).write_text("<svg/>", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError):
                rb.check_repo(root)

            rb.render_all(root, write=True)
            data = rb.check_repo(root)
            self.assertEqual(data["provenance"]["bloodb_version"], "0.3.1")

    def test_tampered_summary_median_fails(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            jp = root / rb.BENCH_JSON_REL
            data = json.loads(jp.read_text(encoding="utf-8"))
            data["bench3"]["summary"]["bloodb_memory"]["total_ms"]["median"] += 0.5
            jp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("disagrees with recomputed", str(ctx.exception))

    def test_tampered_svg_and_docs_fail(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            svg_p = root / rb.SVG_FILES["footprint_light"]
            svg_p.write_text(svg_p.read_text(encoding="utf-8") + "<!-- drift -->", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("out of date", str(ctx.exception))

        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            doc_p = root / rb.DOCS_BENCH_REL
            doc_p.write_text(doc_p.read_text(encoding="utf-8") + "\nextra\n", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("out of date", str(ctx.exception))

        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            rdm_p = root / rb.README_REL
            rdm_p.write_text(
                rdm_p.read_text(encoding="utf-8").replace("519.4 ms", "999.9 ms"),
                encoding="utf-8",
            )
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("README.md benchmark block is out of date", str(ctx.exception))

    def test_missing_or_mismatched_provenance_fields_fail(self) -> None:
        for missing_key in ("os", "build_mode", "durability_modes", "mongo_version"):
            with TemporaryDirectory() as tmp:
                root = _stage_temp_repo(Path(tmp))
                jp = root / rb.BENCH_JSON_REL
                data = json.loads(jp.read_text(encoding="utf-8"))
                del data["provenance"][missing_key]
                jp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                with self.assertRaises(rb.BenchValidationError):
                    rb.check_repo(root)

        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            jp = root / rb.BENCH_JSON_REL
            data = json.loads(jp.read_text(encoding="utf-8"))
            data["provenance"]["bloodb_version"] = "0.9.9"
            jp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("package.blood", str(ctx.exception))

    def test_leaked_home_path_fails(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            jp = root / rb.BENCH_JSON_REL
            data = json.loads(jp.read_text(encoding="utf-8"))
            data["system"]["bloodb_bin"] = "/home/dev/bloodb/dist/bloodb"
            jp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("leaked", str(ctx.exception).lower())

    def test_nonzero_bench2_errors_and_wrong_bench3_cases_fail(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            jp = root / rb.BENCH_JSON_REL
            data = json.loads(jp.read_text(encoding="utf-8"))
            data["bench2"]["runs"]["bloodb_disk"][0]["errors"] = 1
            jp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("errors", str(ctx.exception))

        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            jp = root / rb.BENCH_JSON_REL
            data = json.loads(jp.read_text(encoding="utf-8"))
            data["bench3"]["runs"]["bloodb_memory"][0]["cases_count"] = 12
            jp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("case verification mismatch", str(ctx.exception))

    def test_nonzero_memory_sync_calls_fail(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _stage_temp_repo(Path(tmp))
            jp = root / rb.BENCH_JSON_REL
            data = json.loads(jp.read_text(encoding="utf-8"))
            data["profiler_strace_memory"]["strace"]["fsync_calls"] = 1
            jp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            with self.assertRaises(rb.BenchValidationError) as ctx:
                rb.check_repo(root)
            self.assertIn("profiler_strace_memory", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
