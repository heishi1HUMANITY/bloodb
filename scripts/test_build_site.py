#!/usr/bin/env python3
"""Unit tests for scripts/build_site.py and generated static site artifacts."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_site  # noqa: E402


class BuildSiteTests(unittest.TestCase):
    def test_site_generated_assets_are_in_sync(self) -> None:
        drifts = build_site.check_site(REPO_ROOT)
        self.assertEqual(drifts, [], f"Site assets out of sync: {drifts}")

    def test_compat_payload_has_all_127_features(self) -> None:
        expected = build_site.compute_expected_files(REPO_ROOT)
        compat = json.loads(expected[Path("site/data/compat_coverage.json")].decode("utf-8"))
        self.assertEqual(compat["total_catalog_features"], 127)
        self.assertEqual(len(compat["features"]), 127)
        self.assertEqual(len(compat["categories"]), 9)
        self.assertEqual(compat["metrics"]["driver_compatibility"]["overall"]["silent_ignore_violations"], 0)

    def test_bench_payload_contains_provenance_and_footprint(self) -> None:
        expected = build_site.compute_expected_files(REPO_ROOT)
        bench = json.loads(expected[Path("site/data/bench_summary.json")].decode("utf-8"))
        self.assertIn("provenance", bench)
        self.assertIn("lifecycle", bench)
        self.assertIn("crud_140", bench)
        self.assertIn("mongoose_suite", bench)
        self.assertIn("footprint", bench)
        self.assertGreater(bench["lifecycle"]["mongoms"]["total_ms"]["median"], bench["lifecycle"]["bloodb_memory"]["total_ms"]["median"])
        self.assertEqual(bench["footprint"]["bloodb_npm_deps"], 0)

    def test_svg_assets_and_wasm_client_synced(self) -> None:
        expected = build_site.compute_expected_files(REPO_ROOT)
        for name in build_site.SVG_ASSETS:
            rel = Path("site/assets/svg") / name
            self.assertIn(rel, expected)
            self.assertTrue((REPO_ROOT / rel).is_file())
        self.assertTrue((REPO_ROOT / "site/js/bloodb_wasm_client.mjs").is_file())

    def test_site_core_files_exist(self) -> None:
        for rel in (
            "site/index.html",
            "site/css/style.css",
            "site/js/app.js",
            "site/js/dashboard.js",
            "site/js/json_exact.mjs",
            "site/js/playground.js",
            "site/js/playground_worker.mjs",
            "site/js/preset_fallbacks.mjs",
            "site/js/presets.mjs",
            "site/README.md",
        ):
            self.assertTrue((REPO_ROOT / rel).is_file(), f"Missing {rel}")

    def test_json_exact_preserves_64bit_integers(self) -> None:
        import subprocess

        script = r"""
import assert from "node:assert/strict";
import {
  formatJsonPreservingNumbers,
  parseJsonForDisplay,
  splitTopLevelCommands,
} from "./site/js/json_exact.mjs";
import { PLAYGROUND_PRESETS } from "./site/js/presets.mjs";
import { PRESET_FALLBACK_STEPS } from "./site/js/preset_fallbacks.mjs";

const raw = '[{"action":"find","collection":"ledger","filter":{"_id":9007199254740993}},{"action":"find","collection":"ledger","filter":{"_id":9007199254740992}}]';
const formatted = formatJsonPreservingNumbers(raw, 2);
assert.ok(formatted.includes("9007199254740993"), "9007199254740993 must be preserved");
assert.ok(formatted.includes("9007199254740992"), "9007199254740992 must be preserved");

const cmds = splitTopLevelCommands(raw);
assert.equal(cmds.length, 2);
assert.equal(cmds[0].action, "find");
assert.ok(cmds[0].rawJson.includes("9007199254740993"));
assert.ok(cmds[1].rawJson.includes("9007199254740992"));

const display = parseJsonForDisplay('{"_id":9007199254740993,"prev":9007199254740992,"safe":42}');
assert.equal(display._id, 9007199254740993n);
assert.equal(display.prev, 9007199254740992n);
assert.equal(display.safe, 42);

for (const preset of PLAYGROUND_PRESETS) {
  const steps = PRESET_FALLBACK_STEPS[preset.id];
  assert.ok(Array.isArray(steps) && steps.length === preset.commands.length, `Fallback steps mismatch for ${preset.id}`);
  for (const step of steps) {
    assert.equal(step.ok, true);
    assert.equal(step.preExecuted, true);
    assert.ok(typeof step.bodyText === "string" && step.bodyText.length > 0);
  }
}
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node check failed:\n{proc.stderr}\n{proc.stdout}")


if __name__ == "__main__":
    unittest.main()
