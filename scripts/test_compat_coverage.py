from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import re
import sys
import unittest
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "mongo_compat"))
import compat_coverage as cc  # noqa: E402


SVG_NS = "{http://www.w3.org/2000/svg}"


def _relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(fg: str, bg: str) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


class CompatCoverageAccessibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.coverage = json.loads((REPO_ROOT / cc.DEFAULT_COVERAGE_REL).read_text(encoding="utf-8"))

    def test_wcag_aa_contrast_ratios_for_compat_themes(self) -> None:
        text_tokens = ("ink", "muted", "verified_text", "fail_closed_text", "diff_red")
        bar_tokens = ("verified", "partial", "http_only", "fail_closed", "unverified", "not_impl", "diff_red")

        for theme, pal in cc.COMPAT_THEMES.items():
            for tk in text_tokens:
                for surf in ("bg", "panel", "card"):
                    ratio = _contrast_ratio(pal[tk], pal[surf])
                    self.assertGreaterEqual(
                        ratio,
                        4.5,
                        msg=f"COMPAT_THEMES[{theme!r}] text {tk} ({pal[tk]}) on {surf} ({pal[surf]}) = {ratio:.2f}:1 < 4.5:1",
                    )
            for bk in bar_tokens:
                for surf in ("bg", "panel", "card", "track"):
                    ratio = _contrast_ratio(pal[bk], pal[surf])
                    self.assertGreaterEqual(
                        ratio,
                        3.0,
                        msg=f"COMPAT_THEMES[{theme!r}] bar/swatch {bk} ({pal[bk]}) on {surf} ({pal[surf]}) = {ratio:.2f}:1 < 3.0:1",
                    )

    def test_stacked_segment_separators_and_narrow_segment_widths(self) -> None:
        for theme in ("dark", "light"):
            pal = cc.COMPAT_THEMES[theme]
            svg_path = REPO_ROOT / cc.SVG_COMPAT_FILES[theme]
            root = ET.fromstring(svg_path.read_text(encoding="utf-8"))

            clip_groups = {
                el.get("clip-path"): list(el)
                for el in root.iter()
                if el.tag == f"{SVG_NS}g" and el.get("clip-path")
            }
            sep_lines = [
                el
                for el in root.iter()
                if el.tag == f"{SVG_NS}line"
                and el.get("x1") == el.get("x2")
                and el.get("stroke") == pal["panel"]
            ]

            expected_boundaries: set[tuple[str, str]] = set()
            for idx, cat in enumerate(self.coverage["categories"]):
                segs = clip_groups.get(f"url(#compat-bar-{idx})", [])
                nonzero_count = sum(
                    1 for st_key, _ in cc._SVG_STATUS_SEGMENTS if int(cat["counts"][st_key]) > 0
                )
                self.assertEqual(len(segs), nonzero_count)
                for seg in segs:
                    self.assertGreater(float(seg.get("width", "0")), 0.0)
                    seg_fill = seg.get("fill", "")
                    self.assertGreaterEqual(
                        _contrast_ratio(seg_fill, pal["panel"]),
                        3.0,
                        msg=f"{theme} segment fill {seg_fill} vs separator {pal['panel']} < 3.0:1",
                    )
                for seg_i in range(1, len(segs)):
                    expected_boundaries.add((segs[seg_i].get("x", ""), segs[seg_i].get("y", "")))

            actual_boundaries = {(ln.get("x1", ""), ln.get("y1", "")) for ln in sep_lines}
            self.assertEqual(actual_boundaries, expected_boundaries)
            self.assertGreater(len(actual_boundaries), 0)

        # Narrow 1-feature category edge case: verify non-negative widths and valid XML
        narrow_cov = copy.deepcopy(self.coverage)
        narrow_cov["categories"] = [
            {
                "id": "narrow_cat",
                "title": "Narrow 1-Feature Mix",
                "counts": {
                    "supported_verified": 1,
                    "supported_partial": 1,
                    "supported_http_only": 1,
                    "fail_closed_unsupported": 1,
                    "unverified": 1,
                    "not_implemented": 1000,
                    "total": 1005,
                },
            }
        ]
        for theme in ("dark", "light"):
            svg_txt = cc.render_compat_svg(narrow_cov, theme)
            cc._validate_svg_xml(svg_txt, f"narrow_{theme}")
            root = ET.fromstring(svg_txt)
            segs = next(
                list(el)
                for el in root.iter()
                if el.tag == f"{SVG_NS}g" and el.get("clip-path") == "url(#compat-bar-0)"
            )
            self.assertEqual(len(segs), 6)
            for seg in segs:
                self.assertGreaterEqual(float(seg.get("width", "0")), 2.0)

    def test_svg_title_desc_aria_labelledby_and_xml_escaping(self) -> None:
        sc = self.coverage["status_counts"]
        ov = self.coverage["metrics"]["driver_compatibility"]["overall"]
        ccc = self.coverage["metrics"]["core_crud_coverage"]
        erc = self.coverage["metrics"]["explicit_rejection_coverage"]

        for theme in ("dark", "light"):
            svg_path = REPO_ROOT / cc.SVG_COMPAT_FILES[theme]
            root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
            self.assertEqual(root.get("role"), "img")
            self.assertEqual(root.get("aria-labelledby"), "compat-scorecard-title compat-scorecard-desc")
            title_el = root.find(f"{SVG_NS}title")
            desc_el = root.find(f"{SVG_NS}desc")
            self.assertIsNotNone(title_el, msg=f"{svg_path} missing <title>")
            self.assertIsNotNone(desc_el, msg=f"{svg_path} missing <desc>")
            assert title_el is not None and desc_el is not None
            self.assertEqual(title_el.get("id"), "compat-scorecard-title")
            self.assertEqual(desc_el.get("id"), "compat-scorecard-desc")
            self.assertEqual(title_el.text, "BlooDB MongoDB Wire Compatibility Scorecard")
            desc_text = desc_el.text or ""
            for expected in (
                f"{ov['match']}/{ov['total']}",
                f"{ccc['numerator']}/{ccc['denominator']}",
                f"{sc['supported_verified']} verified",
                f"{sc['supported_http_only']} HTTP-only",
                f"{sc['fail_closed_unsupported']} fail-closed",
                f"{erc['numerator']}/{erc['denominator']}",
                f"{sc['unverified']} unverified",
                f"{sc['not_implemented']} not implemented",
            ):
                self.assertIn(expected, desc_text)

        # Verify XML special characters in metadata fields are safely escaped
        esc_cov = copy.deepcopy(self.coverage)
        esc_cov["target_mongodb_version"] = '8.3 <alpha> & "beta"'
        svg_txt = cc.render_compat_svg(esc_cov, "light")
        cc._validate_svg_xml(svg_txt, "xml_escape_test")
        root = ET.fromstring(svg_txt)
        desc_el = root.find(f"{SVG_NS}desc")
        assert desc_el is not None
        self.assertIn('8.3 <alpha> & "beta"', desc_el.text or "")

    def test_readme_and_docs_alt_text_and_breakdown_parity(self) -> None:
        readme_text = (REPO_ROOT / cc.DEFAULT_README_REL).read_text(encoding="utf-8")
        docs_text = (REPO_ROOT / cc.DEFAULT_DOCS_REL).read_text(encoding="utf-8")

        expected_alt = f'alt="{cc._svg_esc(cc._compat_scorecard_img_alt(self.coverage))}"'
        self.assertIn(expected_alt, readme_text)
        self.assertIn(expected_alt, docs_text)

        b_idx = readme_text.index(cc.README_BEGIN)
        e_idx = readme_text.index(cc.README_END)
        compat_block = readme_text[b_idx : e_idx + len(cc.README_END)]

        # 6-state status breakdown parity
        sc = self.coverage["status_counts"]
        total_f = self.coverage["total_catalog_features"]
        for st in cc.VALID_STATUSES:
            cnt = sc[st]
            self.assertIn(f"| `{st}` | {cnt} | {cc._pct(cnt, total_f):.2f}% |", compat_block)

        # 9-category coverage table parity
        self.assertEqual(len(self.coverage["categories"]), 9)
        for cat in self.coverage["categories"]:
            c = cat["counts"]
            expected_row = (
                f"| {cc._md_esc(cat['title'])} (`{cat['id']}`) | {c['supported_verified']} | "
                f"{c['supported_partial']} | {c['supported_http_only']} | "
                f"{c['fail_closed_unsupported']} | {c['unverified']} | "
                f"{c['not_implemented']} | **{c['total']}** |"
            )
            self.assertIn(expected_row, compat_block)

    def test_verify_freshness_separates_measured_provenance_from_product_version(self) -> None:
        import shutil
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo_copy = Path(tmp) / "bloodb"
            shutil.copytree(
                REPO_ROOT,
                repo_copy,
                ignore=shutil.ignore_patterns(".git", "dist", "node_modules", "__pycache__", ".blood"),
            )
            expected_compat_ver = json.loads(
                (repo_copy / cc.DEFAULT_COVERAGE_REL).read_text(encoding="utf-8")
            )["bloodb_version"]
            pkg_path = repo_copy / "app" / "bloodb" / "package.blood"
            old_pkg_text = pkg_path.read_text(encoding="utf-8")
            ver_match = re.search(r'(?m)^\s*version:\s*"([^"]+)"', old_pkg_text)
            self.assertIsNotNone(ver_match)
            assert ver_match is not None
            cur_ver = ver_match.group(1)
            maj_s, min_s, _pat_s = cur_ver.split("-", 1)[0].split(".")
            minor_num = int(min_s) + 1
            bumped_ver = f"{int(maj_s)}.{minor_num}.0"
            while bumped_ver in {cur_ver, expected_compat_ver}:
                minor_num += 1
                bumped_ver = f"{int(maj_s)}.{minor_num}.0"

            new_pkg_text, sub_count = re.subn(
                r'(?m)^(\s*version:\s*")([^"]+)(")',
                rf"\g<1>{bumped_ver}\3",
                old_pkg_text,
                count=1,
            )
            self.assertEqual(sub_count, 1)
            self.assertNotEqual(new_pkg_text, old_pkg_text)
            pkg_path.write_text(new_pkg_text, encoding="utf-8")

            # Default check passes because compat_coverage.json and rendered docs match the measured run
            cov = cc.verify_freshness(repo_copy)
            self.assertEqual(cov["bloodb_version"], expected_compat_ver)
            self.assertNotEqual(cov["bloodb_version"], bumped_ver)
            self.assertEqual(cc.main(["--repo-root", str(repo_copy), "check"]), 0)

            # Strict provenance gate fails closed when measured version lags package.blood
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(repo_copy, require_current_version=True)
            self.assertEqual(
                cc.main(["--repo-root", str(repo_copy), "check", "--strict-provenance"]),
                1,
            )

            # Once compat_coverage.json is aligned to package.blood and rendered, strict provenance passes
            cov_path = repo_copy / cc.DEFAULT_COVERAGE_REL
            aligned_cov = json.loads(cov_path.read_text(encoding="utf-8"))
            aligned_cov["bloodb_version"] = bumped_ver
            cov_path.write_text(json.dumps(aligned_cov, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cc.main(["--repo-root", str(repo_copy), "render", "--write"]), 0)
            strict_cov = cc.verify_freshness(repo_copy, require_current_version=True)
            self.assertEqual(strict_cov["bloodb_version"], bumped_ver)
            strict_out = io.StringIO()
            with contextlib.redirect_stdout(strict_out):
                self.assertEqual(
                    cc.main(["--repo-root", str(repo_copy), "check", "--strict-provenance"]),
                    0,
                )
            self.assertIn(f"measured BlooDB v{bumped_ver}", strict_out.getvalue())
            self.assertNotIn("Note: compat_coverage.json was measured on", strict_out.getvalue())

            # Invalid SemVer in compat_coverage.json still fails closed in default mode
            bad_cov = json.loads(cov_path.read_text(encoding="utf-8"))
            bad_cov["bloodb_version"] = "not-semver"
            cov_path.write_text(json.dumps(bad_cov, indent=2) + "\n", encoding="utf-8")
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(repo_copy)


if __name__ == "__main__":
    unittest.main()
