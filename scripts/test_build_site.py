#!/usr/bin/env python3
"""Unit tests for scripts/build_site.py and generated static site artifacts."""

from __future__ import annotations

import json
from pathlib import Path
import re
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

    def test_read_version_and_toolchain_fails_closed_when_missing(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app" / "bloodb").mkdir(parents=True, exist_ok=True)
            (root / "app" / "bloodb" / "package.blood").write_text('Package { name: "bloodb" }\n', encoding="utf-8")
            (root / "workspace.blood").write_text('Workspace { toolchain: "0.0.28" }\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                build_site._read_version_and_toolchain(root)

            (root / "app" / "bloodb" / "package.blood").write_text('Package { version: "0.3.2" }\n', encoding="utf-8")
            (root / "workspace.blood").write_text("Workspace {}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                build_site._read_version_and_toolchain(root)

            # Invalid SemVer version or toolchain must also fail closed
            (root / "app" / "bloodb" / "package.blood").write_text('Package { version: "v0.3.2" }\n', encoding="utf-8")
            (root / "workspace.blood").write_text('Workspace { toolchain: "0.0.28" }\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                build_site._read_version_and_toolchain(root)

            (root / "app" / "bloodb" / "package.blood").write_text('Package { version: "0.3.2" }\n', encoding="utf-8")
            (root / "workspace.blood").write_text('Workspace { toolchain: "not-semver" }\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                build_site._read_version_and_toolchain(root)

    def test_build_compat_payload_fails_closed_on_invalid_provenance(self) -> None:
        base = {
            "schema_version": "1.0.0",
            "bloodb_version": "0.3.2",
            "bloodb_commit": "3b743fb4f0660749a5ce0930af16381b08d94715",
            "target_mongodb_version": "8.3.16",
            "last_verified_date": "2026-12-30",
            "features": [],
        }
        payload = build_site._build_compat_payload(base)
        self.assertEqual(payload["provenance"]["bloodb_version"], "0.3.2")
        self.assertEqual(payload["provenance"]["bloodb_commit"], "3b743fb")
        self.assertEqual(payload["provenance"]["last_verified_date"], "2026-12-30")

        for field, bad_val in (
            ("bloodb_version", ""),
            ("bloodb_version", "v0.3.2"),
            ("bloodb_commit", "not-hex"),
            ("target_mongodb_version", ""),
            ("last_verified_date", "2026/12/30"),
        ):
            bad = dict(base)
            bad[field] = bad_val
            with self.assertRaises(ValueError, msg=f"Expected failure for {field}={bad_val!r}"):
                build_site._build_compat_payload(bad)

    def test_site_meta_separates_product_version_from_measured_provenance_and_sync_is_idempotent(self) -> None:
        import shutil
        import tempfile

        expected = build_site.compute_expected_files(REPO_ROOT)
        meta = json.loads(expected[Path("site/data/site_meta.json")].decode("utf-8"))
        compat = json.loads(expected[Path("site/data/compat_coverage.json")].decode("utf-8"))
        self.assertIn("compat_bloodb_version", meta)
        self.assertIn("bench_bloodb_version", meta)
        self.assertEqual(compat["provenance"]["bloodb_version"], meta["compat_bloodb_version"])

        with tempfile.TemporaryDirectory() as tmp:
            repo_copy = Path(tmp) / "bloodb"
            shutil.copytree(
                REPO_ROOT,
                repo_copy,
                ignore=shutil.ignore_patterns(".git", "dist", "node_modules", "__pycache__", ".blood"),
            )
            # Read current product and measured provenance versions before mutating package.blood
            cur_ver, _ = build_site._read_version_and_toolchain(repo_copy)
            expected_compat_ver = json.loads(
                (repo_copy / "benchmarks" / "results" / "compat_coverage.json").read_text(encoding="utf-8")
            )["bloodb_version"]
            expected_bench_ver = json.loads(
                (repo_copy / "benchmarks" / "results" / "bench_compare.json").read_text(encoding="utf-8")
            )["provenance"]["bloodb_version"]
            maj_s, min_s, _pat_s = cur_ver.split("-", 1)[0].split(".")
            minor_num = int(min_s) + 1
            bumped_ver = f"{int(maj_s)}.{minor_num}.0"
            while bumped_ver in {cur_ver, expected_compat_ver, expected_bench_ver}:
                minor_num += 1
                bumped_ver = f"{int(maj_s)}.{minor_num}.0"

            # Bump product version only; measured compat/bench provenance must remain unchanged
            pkg_path = repo_copy / "app" / "bloodb" / "package.blood"
            old_pkg_text = pkg_path.read_text(encoding="utf-8")
            new_pkg_text, sub_count = re.subn(
                r'(?m)^(\s*version:\s*")([^"]+)(")',
                rf"\g<1>{bumped_ver}\3",
                old_pkg_text,
                count=1,
            )
            self.assertEqual(sub_count, 1)
            self.assertNotEqual(new_pkg_text, old_pkg_text)
            pkg_path.write_text(new_pkg_text, encoding="utf-8")
            self.assertEqual(build_site._read_version_and_toolchain(repo_copy)[0], bumped_ver)

            # Check must detect drift before sync
            self.assertEqual(build_site.main(["--repo-root", str(repo_copy), "check"]), 1)

            first_written = build_site.sync_site(repo_copy)
            self.assertIn("site/data/site_meta.json", first_written)
            # Second sync must be strictly idempotent
            self.assertEqual(build_site.sync_site(repo_copy), [])
            self.assertEqual(build_site.main(["--repo-root", str(repo_copy), "check"]), 0)

            updated_meta = json.loads(
                (repo_copy / "site" / "data" / "site_meta.json").read_text(encoding="utf-8")
            )
            self.assertEqual(updated_meta["bloodb_version"], bumped_ver)
            self.assertEqual(updated_meta["compat_bloodb_version"], expected_compat_ver)
            self.assertEqual(updated_meta["bench_bloodb_version"], expected_bench_ver)
            self.assertNotEqual(updated_meta["bloodb_version"], updated_meta["compat_bloodb_version"])
            self.assertNotEqual(updated_meta["bloodb_version"], updated_meta["bench_bloodb_version"])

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

    def test_hero_comparison_ratio_and_boundary_cases(self) -> None:
        import subprocess

        script = r"""
import assert from "node:assert/strict";
import { computeHeroComparison } from "./site/js/dashboard.js";

// Independent expected outputs (do not duplicate implementation formulas)
const cases = [
  {
    name: "current-json-medians",
    baseline: 519.37,
    bloodb: 4.47,
    mult: "116×",
    dir: "faster",
    title: "faster lifecycle",
    mongoPct: 100,
    bloodbPctApprox: (4.47 / 519.37) * 100,
  },
  {
    name: "2.5x-faster-fractional",
    baseline: 100,
    bloodb: 40,
    mult: "2.5×",
    dir: "faster",
    title: "faster lifecycle",
    mongoPct: 100,
    bloodbPctApprox: 40,
  },
  {
    name: "exact-tie-comparable",
    baseline: 100,
    bloodb: 100,
    mult: "~1.0×",
    dir: "comparable",
    title: "comparable lifecycle",
    mongoPct: 100,
    bloodbPctApprox: 100,
  },
  {
    name: "within-5pct-comparable",
    baseline: 100,
    bloodb: 102,
    mult: "~1.0×",
    dir: "comparable",
    title: "comparable lifecycle",
    mongoPct: (100 / 102) * 100,
    bloodbPctApprox: 100,
  },
  {
    name: "2x-slower",
    baseline: 100,
    bloodb: 200,
    mult: "2.0×",
    dir: "slower",
    title: "slower lifecycle",
    mongoPct: 50,
    bloodbPctApprox: 100,
  },
  {
    name: "10x-slower",
    baseline: 10,
    bloodb: 100,
    mult: "10×",
    dir: "slower",
    title: "slower lifecycle",
    mongoPct: 10,
    bloodbPctApprox: 100,
  },
  // Boundary cases: 1.05, 0.95, 10, and exact .5 rounding (JS Math.round half-up)
  {
    name: "boundary-1.05-faster",
    baseline: 105,
    bloodb: 100,
    mult: "1.1×",
    dir: "faster",
    title: "faster lifecycle",
    mongoPct: 100,
    bloodbPctApprox: (100 / 105) * 100,
  },
  {
    name: "boundary-below-1.05-comparable",
    baseline: 104.9,
    bloodb: 100,
    mult: "~1.0×",
    dir: "comparable",
    title: "comparable lifecycle",
    mongoPct: 100,
    bloodbPctApprox: (100 / 104.9) * 100,
  },
  {
    name: "boundary-0.95-slower",
    baseline: 95,
    bloodb: 100,
    mult: "1.1×",
    dir: "slower",
    title: "slower lifecycle",
    mongoPct: 95,
    bloodbPctApprox: 100,
  },
  {
    name: "boundary-above-0.95-comparable",
    baseline: 95.1,
    bloodb: 100,
    mult: "~1.0×",
    dir: "comparable",
    title: "comparable lifecycle",
    mongoPct: 95.1,
    bloodbPctApprox: 100,
  },
  {
    name: "boundary-9.94-decimal",
    baseline: 99.4,
    bloodb: 10,
    mult: "9.9×",
    dir: "faster",
    title: "faster lifecycle",
    mongoPct: 100,
    bloodbPctApprox: (10 / 99.4) * 100,
  },
  {
    name: "boundary-9.95-rounds-to-10x",
    baseline: 99.5,
    bloodb: 10,
    mult: "10×",
    dir: "faster",
    title: "faster lifecycle",
    mongoPct: 100,
    bloodbPctApprox: (10 / 99.5) * 100,
  },
  {
    name: "half-up-10.5-faster",
    baseline: 105,
    bloodb: 10,
    mult: "11×",
    dir: "faster",
    title: "faster lifecycle",
    mongoPct: 100,
    bloodbPctApprox: (10 / 105) * 100,
  },
  {
    name: "half-up-11.5-faster",
    baseline: 115,
    bloodb: 10,
    mult: "12×",
    dir: "faster",
    title: "faster lifecycle",
    mongoPct: 100,
    bloodbPctApprox: (10 / 115) * 100,
  },
  {
    name: "half-up-10.5-slower",
    baseline: 10,
    bloodb: 105,
    mult: "11×",
    dir: "slower",
    title: "slower lifecycle",
    mongoPct: (10 / 105) * 100,
    bloodbPctApprox: 100,
  },
];

for (const c of cases) {
  const got = computeHeroComparison(c.baseline, c.bloodb);
  assert.ok(got, `Expected valid result for ${c.name}`);
  assert.equal(got.multDisplay, c.mult, `${c.name}: multDisplay`);
  assert.equal(got.direction, c.dir, `${c.name}: direction`);
  assert.equal(got.directionTitle, c.title, `${c.name}: directionTitle`);
  assert.ok(Math.abs(got.mongoPct - c.mongoPct) < 1e-6, `${c.name}: mongoPct`);
  assert.ok(Math.abs(got.bloodbPct - c.bloodbPctApprox) < 1e-6, `${c.name}: bloodbPct`);
}
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Hero ratio unit tests failed:\n{proc.stderr}\n{proc.stdout}")


if __name__ == "__main__":
    unittest.main()
