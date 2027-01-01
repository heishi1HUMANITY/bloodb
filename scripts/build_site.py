#!/usr/bin/env python3
"""Sync and verify generated data, brand SVGs, and WASM runtime assets for site/.

Usage:
  python3 scripts/build_site.py sync [--wasm-src dist/bloodb.wasm] [--build-wasm] [--opt z]
  python3 scripts/build_site.py check
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = REPO_ROOT / "site"

COMPAT_SRC = REPO_ROOT / "benchmarks" / "results" / "compat_coverage.json"
BENCH_SRC = REPO_ROOT / "benchmarks" / "results" / "bench_compare.json"
APP_PKG_SRC = REPO_ROOT / "app" / "bloodb" / "package.blood"
WORKSPACE_SRC = REPO_ROOT / "workspace.blood"
WASM_CLIENT_SRC = REPO_ROOT / "wasm" / "harness" / "bloodb_wasm_client.mjs"

SVG_ASSETS = (
    "logo-dark.svg",
    "logo-light.svg",
    "favicon.svg",
    "icon.svg",
    "bench-lifecycle-dark.svg",
    "bench-lifecycle-light.svg",
    "bench-footprint-dark.svg",
    "bench-footprint-light.svg",
    "compat-scorecard-dark.svg",
    "compat-scorecard-light.svg",
)

_VERSION_RE = re.compile(r'(?m)^\s*version:\s*"([^"]+)"')
_TOOLCHAIN_RE = re.compile(r'(?m)^\s*toolchain:\s*"([^"]+)"')
_SEMVER_RE = re.compile(
    r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?$"
)
_HEX_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _require_semver_str(val: Any, label: str) -> str:
    if not isinstance(val, str) or not _SEMVER_RE.fullmatch(val):
        raise ValueError(f"Invalid SemVer for {label}: {val!r}")
    return val


def _read_version_and_toolchain(repo_root: Path) -> tuple[str, str]:
    app_pkg_path = repo_root / "app" / "bloodb" / "package.blood"
    ws_path = repo_root / "workspace.blood"
    app_pkg = app_pkg_path.read_text(encoding="utf-8")
    ws_text = ws_path.read_text(encoding="utf-8")
    ver_matches = _VERSION_RE.findall(app_pkg)
    if len(ver_matches) != 1 or not ver_matches[0].strip():
        raise ValueError(
            f"Expected exactly 1 version field in {app_pkg_path}, found {len(ver_matches)}"
        )
    tc_matches = _TOOLCHAIN_RE.findall(ws_text)
    if len(tc_matches) != 1 or not tc_matches[0].strip():
        raise ValueError(
            f"Expected exactly 1 toolchain field in {ws_path}, found {len(tc_matches)}"
        )
    version = _require_semver_str(ver_matches[0], str(app_pkg_path))
    toolchain = _require_semver_str(tc_matches[0], str(ws_path))
    return version, toolchain


def _build_compat_payload(compat_raw: dict[str, Any]) -> dict[str, Any]:
    """Produce a clean, deterministic compatibility dashboard payload."""
    compat_ver = _require_semver_str(compat_raw.get("bloodb_version"), "compat_coverage.bloodb_version")
    compat_commit = compat_raw.get("bloodb_commit")
    if not isinstance(compat_commit, str) or not _HEX_COMMIT_RE.fullmatch(compat_commit):
        raise ValueError(f"Invalid compat_coverage.bloodb_commit: {compat_commit!r}")
    target_mongo = compat_raw.get("target_mongodb_version")
    if not isinstance(target_mongo, str) or not target_mongo.strip():
        raise ValueError(f"Invalid compat_coverage.target_mongodb_version: {target_mongo!r}")
    verified_date = compat_raw.get("last_verified_date")
    if not isinstance(verified_date, str) or not _ISO_DATE_RE.fullmatch(verified_date):
        raise ValueError(f"Invalid compat_coverage.last_verified_date: {verified_date!r}")

    features = []
    for feat in compat_raw.get("features", []):
        entry: dict[str, Any] = {
            "id": feat["id"],
            "name": feat["name"],
            "category": feat["category"],
            "core_crud": bool(feat.get("core_crud", False)),
            "status": feat["status"],
            "evidence_count": len(feat.get("evidence_cases", [])),
            "caveats": feat.get("caveats", []),
            "wire_rejection_verified": bool(feat.get("wire_rejection_verified", False)),
        }
        if feat.get("http_alternative"):
            entry["http_alternative"] = feat["http_alternative"]
        if feat.get("wire_rejection_error"):
            entry["wire_rejection_error"] = feat["wire_rejection_error"]
        features.append(entry)

    return {
        "schema_version": compat_raw.get("schema_version", "1.0.0"),
        "bloodb_version": compat_ver,
        "target_mongodb_version": target_mongo,
        "last_verified_date": verified_date,
        "provenance": {
            "bloodb_version": compat_ver,
            "bloodb_commit": compat_commit[:7].lower(),
            "target_mongodb_version": target_mongo,
            "last_verified_date": verified_date,
        },
        "total_catalog_features": compat_raw.get("total_catalog_features", len(features)),
        "driver_versions": compat_raw.get("driver_versions", {}),
        "status_counts": compat_raw.get("status_counts", {}),
        "metrics": compat_raw.get("metrics", {}),
        "categories": compat_raw.get("categories", []),
        "out_of_scope": compat_raw.get("out_of_scope", []),
        "features": features,
    }


def _round2(val: float) -> float:
    return round(float(val), 2)


def _build_bench_payload(bench_raw: dict[str, Any]) -> dict[str, Any]:
    """Extract deterministic benchmark summary metrics for the website."""
    prov = bench_raw["provenance"]
    sys_info = bench_raw["system"]
    b1 = bench_raw["bench1"]["summary"]
    b2 = bench_raw["bench2"]["summary"]
    b3 = bench_raw["bench3"]["summary"]
    pkg = sys_info["bloodb_packaging"]

    def _stat(obj: dict[str, Any]) -> dict[str, float]:
        return {
            "median": _round2(obj["median"]),
            "min": _round2(obj["min"]),
            "max": _round2(obj["max"]),
        }

    rss_mongoms_mib = _round2(b3["mongoms"]["vm_hwm_kb"]["median"] / 1024.0)
    rss_disk_mib = _round2(b3["bloodb_disk"]["vm_hwm_kb"]["median"] / 1024.0)
    rss_mem_mib = _round2(b3["bloodb_memory"]["vm_hwm_kb"]["median"] / 1024.0)

    return {
        "provenance": {
            "bloodb_version": prov["bloodb_version"],
            "bloodb_commit": prov["bloodb_commit"][:7],
            "blood_toolchain": prov["blood_toolchain"],
            "measured_date": prov["measured_date"],
            "os": prov["os"],
            "cpu_model": prov["cpu_model"],
            "nproc": prov["nproc"],
            "kernel": prov["kernel"],
            "mongo_version": prov["mongo_version"],
            "pairs": prov["pairs"],
            "durability_modes": prov["durability_modes"],
            "reproduction_command": prov["reproduction_command"],
        },
        "lifecycle": {
            "mongoms": {
                "startup_ms": _stat(b1["mongoms"]["startup_ms"]),
                "teardown_ms": _stat(b1["mongoms"]["teardown_ms"]),
                "total_ms": _stat(b1["mongoms"]["total_ms"]),
            },
            "bloodb_disk": {
                "startup_ms": _stat(b1["bloodb_disk"]["startup_ms"]),
                "teardown_ms": _stat(b1["bloodb_disk"]["teardown_ms"]),
                "total_ms": _stat(b1["bloodb_disk"]["total_ms"]),
            },
            "bloodb_memory": {
                "startup_ms": _stat(b1["bloodb_memory"]["startup_ms"]),
                "teardown_ms": _stat(b1["bloodb_memory"]["teardown_ms"]),
                "total_ms": _stat(b1["bloodb_memory"]["total_ms"]),
            },
        },
        "crud_140": {
            "mongoms_default": {
                "workload_ms": _stat(b2["mongoms_default"]["workload_ms"]),
                "total_ms": _stat(b2["mongoms_default"]["total_ms"]),
            },
            "mongoms_j_true": {
                "workload_ms": _stat(b2["mongoms_j_true"]["workload_ms"]),
                "total_ms": _stat(b2["mongoms_j_true"]["total_ms"]),
            },
            "bloodb_disk": {
                "workload_ms": _stat(b2["bloodb_disk"]["workload_ms"]),
                "total_ms": _stat(b2["bloodb_disk"]["total_ms"]),
            },
            "bloodb_memory": {
                "workload_ms": _stat(b2["bloodb_memory"]["workload_ms"]),
                "total_ms": _stat(b2["bloodb_memory"]["total_ms"]),
            },
        },
        "mongoose_suite": {
            "cases": 13,
            "mongoms": {
                "suite_ms": _stat(b3["mongoms"]["mongoose_suite_ms"]),
                "total_ms": _stat(b3["mongoms"]["total_ms"]),
                "peak_rss_mib": rss_mongoms_mib,
            },
            "bloodb_disk": {
                "suite_ms": _stat(b3["bloodb_disk"]["mongoose_suite_ms"]),
                "total_ms": _stat(b3["bloodb_disk"]["total_ms"]),
                "peak_rss_mib": rss_disk_mib,
            },
            "bloodb_memory": {
                "suite_ms": _stat(b3["bloodb_memory"]["mongoose_suite_ms"]),
                "total_ms": _stat(b3["bloodb_memory"]["total_ms"]),
                "peak_rss_mib": rss_mem_mib,
            },
        },
        "footprint": {
            "mongod_binary_mib": _round2(sys_info["mongod_size_bytes"] / (1024 * 1024)),
            "bloodb_portable_mib": _round2(pkg["portable_binary_bytes"] / (1024 * 1024)),
            "bloodb_native_mib": _round2(sys_info["bloodb_size_bytes"] / (1024 * 1024)),
            "bloodb_tarball_mib": _round2(pkg["release_tarball_bytes"] / (1024 * 1024)),
            "mongoms_npm_mib": _round2(sys_info["mongoms_node_modules_bytes"] / (1024 * 1024)),
            "mongoms_npm_packages": int(sys_info["mongoms_node_modules_packages"]),
            "bloodb_npm_kib": _round2(pkg["npm_unpacked_bytes"] / 1024.0),
            "bloodb_npm_deps": int(pkg["npm_dependencies_count"]),
            "peak_rss_mongoms_mib": rss_mongoms_mib,
            "peak_rss_bloodb_mib": rss_mem_mib,
        },
    }


def compute_expected_files(repo_root: Path = REPO_ROOT) -> dict[Path, bytes]:
    """Compute exact expected byte contents of all generated/synced files under site/."""
    compat_raw = json.loads((repo_root / "benchmarks" / "results" / "compat_coverage.json").read_text(encoding="utf-8"))
    bench_raw = json.loads((repo_root / "benchmarks" / "results" / "bench_compare.json").read_text(encoding="utf-8"))
    version, toolchain = _read_version_and_toolchain(repo_root)

    compat_payload = _build_compat_payload(compat_raw)
    bench_payload = _build_bench_payload(bench_raw)
    meta_payload = {
        "bloodb_version": version,
        "blood_toolchain": toolchain,
        "compat_bloodb_version": compat_payload["provenance"]["bloodb_version"],
        "compat_verified_date": compat_payload["provenance"]["last_verified_date"],
        "bench_bloodb_version": bench_payload["provenance"]["bloodb_version"],
        "bench_measured_date": bench_payload["provenance"]["measured_date"],
        "repo_url": "https://github.com/heishi1HUMANITY/bloodb",
    }

    expected: dict[Path, bytes] = {
        Path("site/data/compat_coverage.json"): (json.dumps(compat_payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        Path("site/data/bench_summary.json"): (json.dumps(bench_payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        Path("site/data/site_meta.json"): (json.dumps(meta_payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        Path("site/js/bloodb_wasm_client.mjs"): (repo_root / "wasm" / "harness" / "bloodb_wasm_client.mjs").read_bytes(),
    }

    for svg_name in SVG_ASSETS:
        src = repo_root / "assets" / "svg" / svg_name
        expected[Path("site/assets/svg") / svg_name] = src.read_bytes()

    return expected


def sync_site(
    repo_root: Path = REPO_ROOT,
    wasm_src: Path | None = None,
    build_wasm: bool = False,
    opt: str = "z",
) -> list[str]:
    expected = compute_expected_files(repo_root)
    written: list[str] = []
    for rel_path, content in expected.items():
        dst = repo_root / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or dst.read_bytes() != content:
            dst.write_bytes(content)
            written.append(str(rel_path))

    if build_wasm:
        target_wasm = repo_root / "site" / "wasm" / "bloodb.wasm"
        target_wasm.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable,
            str(repo_root / "scripts" / "build_wasm.py"),
            "--opt",
            opt,
            "--wasm-stack-size",
            "1048576",
            "--out",
            str(target_wasm),
        ]
        proc = subprocess.run(cmd, cwd=repo_root, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"build_wasm.py failed with exit code {proc.returncode}")
        written.append("site/wasm/bloodb.wasm")
    elif wasm_src is not None:
        src_path = wasm_src if wasm_src.is_absolute() else (repo_root / wasm_src)
        if not src_path.is_file():
            raise FileNotFoundError(f"WASM binary not found at {src_path}")
        target_wasm = repo_root / "site" / "wasm" / "bloodb.wasm"
        target_wasm.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_path, target_wasm)
        written.append("site/wasm/bloodb.wasm")

    return written


def check_site(repo_root: Path = REPO_ROOT) -> list[str]:
    expected = compute_expected_files(repo_root)
    drifts: list[str] = []
    for rel_path, content in expected.items():
        dst = repo_root / rel_path
        if not dst.is_file():
            drifts.append(f"MISSING: {rel_path}")
        elif dst.read_bytes() != content:
            drifts.append(f"OUT OF SYNC: {rel_path}")
    return drifts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build/sync and verify BlooDB static website assets")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Path to repository root (default: auto-detected).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="Generate/sync site data, SVGs, and optional WASM bundle")
    p_sync.add_argument("--wasm-src", type=Path, default=None, help="Copy an existing bloodb.wasm into site/wasm/bloodb.wasm")
    p_sync.add_argument("--build-wasm", action="store_true", help="Build bloodb.wasm directly into site/wasm/bloodb.wasm")
    p_sync.add_argument("--opt", default="z", choices=("0", "1", "2", "3", "s", "z"), help="WASM optimization level when --build-wasm is set")

    sub.add_parser("check", help="Verify generated site data, SVGs, and WASM client are in sync")

    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    if args.command == "sync":
        written = sync_site(
            repo_root,
            wasm_src=args.wasm_src,
            build_wasm=args.build_wasm,
            opt=args.opt,
        )
        print(f"Synced site assets ({len(written)} updated).")
        for item in written:
            print(f"  - {item}")
        return 0

    drifts = check_site(repo_root)
    if drifts:
        print("Site generated assets are out of sync with repo sources:", file=sys.stderr)
        for d in drifts:
            print(f"  - {d}", file=sys.stderr)
        print("Run: python3 scripts/build_site.py sync", file=sys.stderr)
        return 1
    print("OK: site/data, site/assets/svg, and site/js/bloodb_wasm_client.mjs are in sync.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
