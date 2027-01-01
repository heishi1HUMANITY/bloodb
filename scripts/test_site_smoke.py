#!/usr/bin/env python3
"""Unit tests for scripts/site_smoke.py."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import site_smoke  # noqa: E402


class SiteSmokeUnitTests(unittest.TestCase):
    def test_extract_html_inspection_filters_external_and_parses_srcset(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
  <meta name="bloodb-wasm-url" content="./wasm/bloodb.wasm">
  <link rel="stylesheet" href="./css/style.css?v=1">
  <link rel="icon" href="/assets/svg/favicon.svg">
</head>
<body>
  <main id="main-content">
    <a href="https://example.com/docs">External</a>
    <a href="#playground">Anchor</a>
    <a href="mailto:test@example.com">Mail</a>
    <picture>
      <source srcset="./assets/svg/logo-light.svg 1x, ./assets/svg/logo-dark.svg 2x">
      <img src="./assets/svg/icon.svg" alt="icon">
    </picture>
  </main>
  <script type="module" src="./js/app.js"></script>
</body>
</html>
"""
        ids, refs, wasm_url = site_smoke.extract_html_inspection(html)
        self.assertIn("main-content", ids)
        self.assertEqual(wasm_url, "./wasm/bloodb.wasm")
        self.assertEqual(
            refs,
            {
                "/css/style.css",
                "/assets/svg/favicon.svg",
                "/assets/svg/logo-light.svg",
                "/assets/svg/logo-dark.svg",
                "/assets/svg/icon.svg",
                "/js/app.js",
            },
        )

    def test_extract_js_local_refs_finds_imports_and_worker_urls(self) -> None:
        js = """
import { initDashboards } from "./dashboard.js";
import "./side_effect.mjs";
const w = new Worker(new URL("./playground_worker.mjs", import.meta.url), { type: "module" });
const ext = "https://example.com/foo.js";
"""
        refs = site_smoke.extract_js_local_refs(js, "/js/app.js")
        self.assertEqual(
            refs,
            {
                "/js/dashboard.js",
                "/js/side_effect.mjs",
                "/js/playground_worker.mjs",
            },
        )

    def test_real_site_passes_smoke_check(self) -> None:
        summary = site_smoke.run_site_smoke(REPO_ROOT / "site", require_wasm=False)
        self.assertTrue(summary["ok"])
        self.assertGreaterEqual(summary["localRefsChecked"], 10)
        self.assertEqual(summary["svgAssetsVerified"], 10)
        self.assertEqual(summary["playground"]["presetsVerified"], 6)
        self.assertIn(summary["wasm"]["mode"], ("static-fallback", "live-wasm"))

    def _copy_site_fixture(self, tmp: str) -> Path:
        dst = Path(tmp) / "site"
        shutil.copytree(REPO_ROOT / "site", dst, ignore=shutil.ignore_patterns("*.wasm"))
        return dst

    def test_detects_broken_local_asset_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site_dir = self._copy_site_fixture(tmp)
            index_path = site_dir / "index.html"
            html = index_path.read_text(encoding="utf-8")
            index_path.write_text(
                html.replace("</body>", '<script src="./js/does_not_exist.js"></script></body>'),
                encoding="utf-8",
            )
            with self.assertRaises(site_smoke.SiteSmokeError) as ctx:
                site_smoke.run_site_smoke(site_dir, require_wasm=False)
            self.assertIn("/js/does_not_exist.js", str(ctx.exception))

    def test_detects_malformed_svg_and_json_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site_dir = self._copy_site_fixture(tmp)
            (site_dir / "assets" / "svg" / "icon.svg").write_text("<svg><unclosed></svg>", encoding="utf-8")
            (site_dir / "data" / "site_meta.json").write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(site_smoke.SiteSmokeError) as ctx:
                site_smoke.run_site_smoke(site_dir, require_wasm=False)
            msg = str(ctx.exception)
            self.assertIn("/assets/svg/icon.svg", msg)
            self.assertIn("/data/site_meta.json", msg)

    def test_require_wasm_fails_when_wasm_absent_or_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site_dir = self._copy_site_fixture(tmp)
            with self.assertRaises(site_smoke.SiteSmokeError) as ctx:
                site_smoke.run_site_smoke(site_dir, require_wasm=True)
            self.assertIn("/wasm/bloodb.wasm", str(ctx.exception))

            wasm_file = site_dir / "wasm" / "bloodb.wasm"
            wasm_file.parent.mkdir(parents=True, exist_ok=True)
            wasm_file.write_bytes(b"NOT_A_WASM_BINARY")
            with self.assertRaises(site_smoke.SiteSmokeError) as ctx2:
                site_smoke.run_site_smoke(site_dir, require_wasm=True)
            self.assertIn("invalid WebAssembly magic header", str(ctx2.exception))

    def test_detects_missing_required_html_landmark(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site_dir = self._copy_site_fixture(tmp)
            index_path = site_dir / "index.html"
            html = index_path.read_text(encoding="utf-8").replace('id="pg-fallback-banner"', 'id="other-banner"')
            index_path.write_text(html, encoding="utf-8")
            with self.assertRaises(site_smoke.SiteSmokeError) as ctx:
                site_smoke.run_site_smoke(site_dir, require_wasm=False)
            self.assertIn("pg-fallback-banner", str(ctx.exception))

    def test_detects_compat_feature_count_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site_dir = self._copy_site_fixture(tmp)
            compat_path = site_dir / "data" / "compat_coverage.json"
            payload = json.loads(compat_path.read_text(encoding="utf-8"))
            payload["total_catalog_features"] = 999
            compat_path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(site_smoke.SiteSmokeError) as ctx:
                site_smoke.run_site_smoke(site_dir, require_wasm=False)
            self.assertIn("total_catalog_features", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
