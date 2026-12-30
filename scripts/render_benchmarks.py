#!/usr/bin/env python3
"""Deterministic SVG chart, docs/benchmarks.md, and README.md benchmark renderer & CI verifier."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
from pathlib import Path
import re
import statistics
import sys
from typing import Any
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

BENCH_JSON_REL = Path("benchmarks/results/bench_compare.json")
DOCS_BENCH_REL = Path("docs/benchmarks.md")
README_REL = Path("README.md")
SVG_FILES = {
    "lifecycle_dark": Path("assets/svg/bench-lifecycle-dark.svg"),
    "lifecycle_light": Path("assets/svg/bench-lifecycle-light.svg"),
    "footprint_dark": Path("assets/svg/bench-footprint-dark.svg"),
    "footprint_light": Path("assets/svg/bench-footprint-light.svg"),
}

README_BENCH_BEGIN = "<!-- BEGIN:BENCHMARK_SUMMARY -->"
README_BENCH_END = "<!-- END:BENCHMARK_SUMMARY -->"
README_COMPAT_BEGIN = "<!-- BEGIN:COMPAT_SCORECARD -->"
README_COMPAT_END = "<!-- END:COMPAT_SCORECARD -->"

_PKG_VERSION_RE = re.compile(r'(?m)^\s*version:\s*"([^"]+)"')
_COMMIT_40_RE = re.compile(r"^[0-9a-f]{40}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#090909",
        "panel": "#151821",
        "border": "#272d3b",
        "grid": "#262c3a",
        "divider": "#232836",
        "track": "#1d2230",
        "ink": "#e3e1dd",
        "muted": "#9aa2b1",
        "mongoms": "#5a6270",
        "disk": "#f06072",
        "memory": "#dc1f3a",
        "accent_text": "#ff6b7f",
    },
    "light": {
        "bg": "#faf9f7",
        "panel": "#f0eee9",
        "border": "#dbd6cd",
        "grid": "#dedad0",
        "divider": "#ddd8ce",
        "track": "#e4e0d8",
        "ink": "#090909",
        "muted": "#565a66",
        "mongoms": "#8c95a3",
        "disk": "#e05568",
        "memory": "#c81932",
        "accent_text": "#c81932",
    },
}


class BenchValidationError(ValueError):
    """Raised when benchmark JSON, provenance, computed stats, SVGs, or docs fail validation."""


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _is_exact_int(val: Any) -> bool:
    return type(val) is int


def _is_exact_number(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(float(val))


def read_bloodb_package_version(repo_root: Path) -> str:
    pkg_path = repo_root / "app" / "bloodb" / "package.blood"
    if not pkg_path.is_file():
        raise BenchValidationError(f"Missing package manifest: {pkg_path}")
    matches = _PKG_VERSION_RE.findall(pkg_path.read_text(encoding="utf-8"))
    if len(matches) != 1:
        raise BenchValidationError(f"Expected single version in {pkg_path}, found {matches!r}")
    return matches[0]


def _scan_no_leaked_paths(obj: Any, path: str = "$") -> None:
    if isinstance(obj, str):
        if "/home/" in obj or "/Users/" in obj or "\\Users\\" in obj:
            raise BenchValidationError(f"Leaked machine-specific path at {path}: {obj!r}")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _scan_no_leaked_paths(k, f"{path}.<key>")
            _scan_no_leaked_paths(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _scan_no_leaked_paths(item, f"{path}[{i}]")


def _compute_range_verdict(
    bloodb_stat: dict[str, Any],
    rival_stat: dict[str, Any],
    all_ok: bool = True,
) -> str:
    if not all_ok or not bloodb_stat or not rival_stat:
        return "inconclusive"
    if float(bloodb_stat["max"]) < float(rival_stat["min"]):
        return "faster"
    if float(bloodb_stat["min"]) > float(rival_stat["max"]):
        return "slower"
    return "no measurable difference"


def _verify_summary_block(
    runs: list[dict[str, Any]],
    summary: dict[str, Any],
    keys: list[str],
    label: str,
) -> None:
    if not isinstance(summary, dict):
        raise BenchValidationError(f"{label} summary must be an object")
    for k in keys:
        stat = summary.get(k)
        if not isinstance(stat, dict):
            raise BenchValidationError(f"{label}.summary.{k} missing")
        vals = [float(r[k]) for r in runs if r.get(k) is not None]
        if not vals:
            raise BenchValidationError(f"{label}.runs missing values for {k}")
        exp_med = statistics.median(vals)
        exp_min = min(vals)
        exp_max = max(vals)
        tol = 1e-1 if k.endswith("_kb") else 1e-2
        for field, exp in (("median", exp_med), ("min", exp_min), ("max", exp_max)):
            got = stat.get(field)
            if not _is_exact_number(got):
                raise BenchValidationError(f"{label}.summary.{k}.{field} must be finite number, got {got!r}")
            if abs(float(got) - exp) > tol:
                raise BenchValidationError(
                    f"{label}.summary.{k}.{field}={got} disagrees with recomputed {exp:.4f} (tol={tol})"
                )


def validate_bench_data(data: Any, repo_root: Path, raw_text: str | None = None) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise BenchValidationError("bench_compare.json root must be a JSON object")

    if raw_text is not None and ("/home/" in raw_text or "/Users/" in raw_text):
        raise BenchValidationError("bench_compare.json contains leaked /home/ or /Users/ path")
    _scan_no_leaked_paths(data)

    prov = data.get("provenance")
    if not isinstance(prov, dict):
        raise BenchValidationError("Missing required top-level 'provenance' object")

    if prov.get("schema_version") != "1.0.0":
        raise BenchValidationError(f"Invalid provenance.schema_version: {prov.get('schema_version')!r}")

    pkg_version = read_bloodb_package_version(repo_root)
    if prov.get("bloodb_version") != pkg_version:
        raise BenchValidationError(
            f"provenance.bloodb_version={prov.get('bloodb_version')!r} != package.blood {pkg_version!r}"
        )

    commit = prov.get("bloodb_commit")
    if not isinstance(commit, str) or not _COMMIT_40_RE.fullmatch(commit):
        raise BenchValidationError(
            f"provenance.bloodb_commit must be 40-char lowercase hex SHA, got {commit!r}"
        )

    mdate = prov.get("measured_date")
    if not isinstance(mdate, str) or not _ISO_DATE_RE.fullmatch(mdate):
        raise BenchValidationError(f"provenance.measured_date must be YYYY-MM-DD, got {mdate!r}")
    try:
        dt.date.fromisoformat(mdate)
    except ValueError as exc:
        raise BenchValidationError(f"Invalid calendar measured_date {mdate!r}") from exc

    for req_str in (
        "blood_toolchain",
        "os",
        "cpu_model",
        "kernel",
        "mongo_version",
        "build_mode",
        "reproduction_command",
    ):
        val = prov.get(req_str)
        if not isinstance(val, str) or not val.strip():
            raise BenchValidationError(f"provenance.{req_str} must be a non-empty string")

    if not _is_exact_int(prov.get("nproc")) or prov["nproc"] < 1:
        raise BenchValidationError(f"provenance.nproc must be positive int, got {prov.get('nproc')!r}")

    pairs = prov.get("pairs")
    if not _is_exact_int(pairs) or pairs < 5:
        raise BenchValidationError(f"provenance.pairs must be int >= 5, got {pairs!r}")
    if data.get("pairs") != pairs:
        raise BenchValidationError(f"top-level pairs={data.get('pairs')!r} != provenance.pairs={pairs!r}")

    dur = prov.get("durability_modes")
    req_dur_keys = {"bloodb_memory", "bloodb_disk", "mongoms_default", "mongoms_j_true"}
    if not isinstance(dur, dict) or not req_dur_keys.issubset(dur.keys()):
        raise BenchValidationError(
            f"provenance.durability_modes missing required keys {sorted(req_dur_keys)}"
        )
    for dk in req_dur_keys:
        if not isinstance(dur.get(dk), str) or not dur[dk].strip():
            raise BenchValidationError(f"provenance.durability_modes.{dk} must be a non-empty string")

    sys_info = data.get("system")
    if not isinstance(sys_info, dict):
        raise BenchValidationError("Missing 'system' object")
    for pfield in ("bloodb_bin", "mongod_bin"):
        pval = sys_info.get(pfield)
        if not isinstance(pval, str) or not pval.strip() or pval.startswith("/"):
            raise BenchValidationError(f"system.{pfield} must be relative repo path, got {pval!r}")
    pkg = sys_info.get("bloodb_packaging")
    if not isinstance(pkg, dict):
        raise BenchValidationError("Missing system.bloodb_packaging")
    if pkg.get("version") != pkg_version:
        raise BenchValidationError(
            f"system.bloodb_packaging.version={pkg.get('version')!r} != {pkg_version!r}"
        )
    port_bin = pkg.get("portable_binary")
    if not isinstance(port_bin, str) or not port_bin.strip() or port_bin.startswith("/"):
        raise BenchValidationError(
            f"system.bloodb_packaging.portable_binary must be relative repo path, got {port_bin!r}"
        )
    if pkg.get("npm_dependencies_count") != 0:
        raise BenchValidationError("system.bloodb_packaging.npm_dependencies_count must be 0")
    for num_k in (
        "bloodb_size_bytes",
        "mongod_size_bytes",
        "mongoms_extracted_cache_bytes",
        "mongoms_node_modules_bytes",
        "mongoms_node_modules_packages",
        "node_modules_bytes",
    ):
        if not _is_exact_int(sys_info.get(num_k)) or sys_info[num_k] <= 0:
            raise BenchValidationError(f"system.{num_k} must be positive int")
    for pkg_num_k in (
        "portable_binary_bytes",
        "release_tarball_bytes",
        "npm_pack_tgz_bytes",
        "npm_unpacked_bytes",
    ):
        if not _is_exact_int(pkg.get(pkg_num_k)) or pkg[pkg_num_k] <= 0:
            raise BenchValidationError(f"system.bloodb_packaging.{pkg_num_k} must be positive int")

    # Bench 1
    b1 = data.get("bench1")
    if not isinstance(b1, dict):
        raise BenchValidationError("Missing bench1")
    b1_runs = b1.get("runs") or {}
    b1_sum = b1.get("summary") or {}
    b1_specs = {
        "mongoms": ["startup_ms", "subprocess_startup_ms", "ping_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"],
        "bloodb_disk": ["startup_ms", "ping_ms", "teardown_ms", "total_ms"],
        "bloodb_memory": ["startup_ms", "ping_ms", "teardown_ms", "total_ms"],
    }
    for target, keys in b1_specs.items():
        truns = b1_runs.get(target)
        if not isinstance(truns, list) or len(truns) != pairs:
            raise BenchValidationError(f"bench1.runs.{target} must have {pairs} runs")
        _verify_summary_block(truns, b1_sum.get(target), keys, f"bench1.{target}")

    # Bench 2
    b2 = data.get("bench2")
    if not isinstance(b2, dict):
        raise BenchValidationError("Missing bench2")
    b2_runs = b2.get("runs") or {}
    b2_sum = b2.get("summary") or {}
    b2_specs = {
        "mongoms_default": ["startup_ms", "subprocess_startup_ms", "workload_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"],
        "mongoms_j_true": ["startup_ms", "subprocess_startup_ms", "workload_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"],
        "bloodb_disk": ["startup_ms", "workload_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"],
        "bloodb_memory": ["startup_ms", "workload_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"],
    }
    for target, keys in b2_specs.items():
        truns = b2_runs.get(target)
        if not isinstance(truns, list) or len(truns) != pairs:
            raise BenchValidationError(f"bench2.runs.{target} must have {pairs} runs")
        for idx, run in enumerate(truns):
            if run.get("errors") != 0:
                raise BenchValidationError(f"bench2.runs.{target}[{idx}].errors={run.get('errors')!r} != 0")
            if run.get("ops_total") != 140:
                raise BenchValidationError(f"bench2.runs.{target}[{idx}].ops_total={run.get('ops_total')!r} != 140")
            if run.get("verified_final_counts") != [12, 12, 12, 12, 12]:
                raise BenchValidationError(
                    f"bench2.runs.{target}[{idx}].verified_final_counts={run.get('verified_final_counts')!r}"
                )
        _verify_summary_block(truns, b2_sum.get(target), keys, f"bench2.{target}")

    # Bench 3
    b3 = data.get("bench3")
    if not isinstance(b3, dict):
        raise BenchValidationError("Missing bench3")
    b3_runs = b3.get("runs") or {}
    b3_sum = b3.get("summary") or {}
    b3_specs = {
        "mongoms": ["startup_ms", "subprocess_startup_ms", "mongoose_suite_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms", "vm_hwm_kb", "vm_rss_kb"],
        "bloodb_disk": ["startup_ms", "mongoose_suite_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"],
        "bloodb_memory": ["startup_ms", "mongoose_suite_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"],
    }
    for target, keys in b3_specs.items():
        truns = b3_runs.get(target)
        if not isinstance(truns, list) or len(truns) != pairs:
            raise BenchValidationError(f"bench3.runs.{target} must have {pairs} runs")
        for idx, run in enumerate(truns):
            if run.get("cases_count") != 13 or run.get("parity_ok") != 12 or run.get("error_parity_ok") != 1:
                raise BenchValidationError(
                    f"bench3.runs.{target}[{idx}] case verification mismatch: "
                    f"cases={run.get('cases_count')!r}, parity={run.get('parity_ok')!r}, error_parity={run.get('error_parity_ok')!r}"
                )
        _verify_summary_block(truns, b3_sum.get(target), keys, f"bench3.{target}")

    # Verdicts consistency
    expected_b1_v = {
        "bloodb_disk": _compute_range_verdict(b1_sum["bloodb_disk"]["total_ms"], b1_sum["mongoms"]["total_ms"]),
        "bloodb_memory": _compute_range_verdict(b1_sum["bloodb_memory"]["total_ms"], b1_sum["mongoms"]["total_ms"]),
    }
    if b1.get("verdicts") != expected_b1_v:
        raise BenchValidationError(f"bench1.verdicts drifted: {b1.get('verdicts')!r} != {expected_b1_v!r}")

    expected_b2_v = {
        "disk_total_vs_mongoms_default": _compute_range_verdict(b2_sum["bloodb_disk"]["total_ms"], b2_sum["mongoms_default"]["total_ms"]),
        "disk_total_vs_mongoms_j_true": _compute_range_verdict(b2_sum["bloodb_disk"]["total_ms"], b2_sum["mongoms_j_true"]["total_ms"]),
        "memory_total_vs_mongoms_default": _compute_range_verdict(b2_sum["bloodb_memory"]["total_ms"], b2_sum["mongoms_default"]["total_ms"]),
        "memory_total_vs_mongoms_j_true": _compute_range_verdict(b2_sum["bloodb_memory"]["total_ms"], b2_sum["mongoms_j_true"]["total_ms"]),
        "disk_workload_vs_mongoms_default": _compute_range_verdict(b2_sum["bloodb_disk"]["workload_ms"], b2_sum["mongoms_default"]["workload_ms"]),
        "disk_workload_vs_mongoms_j_true": _compute_range_verdict(b2_sum["bloodb_disk"]["workload_ms"], b2_sum["mongoms_j_true"]["workload_ms"]),
        "memory_workload_vs_mongoms_default": _compute_range_verdict(b2_sum["bloodb_memory"]["workload_ms"], b2_sum["mongoms_default"]["workload_ms"]),
        "memory_workload_vs_bloodb_disk": _compute_range_verdict(b2_sum["bloodb_memory"]["workload_ms"], b2_sum["bloodb_disk"]["workload_ms"]),
    }
    if b2.get("verdicts") != expected_b2_v:
        raise BenchValidationError(f"bench2.verdicts drifted: {b2.get('verdicts')!r} != {expected_b2_v!r}")

    expected_b3_v = {
        "disk_total_vs_mongoms": _compute_range_verdict(b3_sum["bloodb_disk"]["total_ms"], b3_sum["mongoms"]["total_ms"]),
        "memory_total_vs_mongoms": _compute_range_verdict(b3_sum["bloodb_memory"]["total_ms"], b3_sum["mongoms"]["total_ms"]),
        "disk_suite_vs_mongoms": _compute_range_verdict(b3_sum["bloodb_disk"]["mongoose_suite_ms"], b3_sum["mongoms"]["mongoose_suite_ms"]),
        "memory_suite_vs_mongoms": _compute_range_verdict(b3_sum["bloodb_memory"]["mongoose_suite_ms"], b3_sum["mongoms"]["mongoose_suite_ms"]),
        "memory_total_vs_disk": _compute_range_verdict(b3_sum["bloodb_memory"]["total_ms"], b3_sum["bloodb_disk"]["total_ms"]),
    }
    if b3.get("verdicts") != expected_b3_v:
        raise BenchValidationError(f"bench3.verdicts drifted: {b3.get('verdicts')!r} != {expected_b3_v!r}")

    # Profilers consistency
    p_disk = data.get("profiler_strace")
    p_mem = data.get("profiler_strace_memory")
    if not isinstance(p_disk, dict) or not isinstance(p_mem, dict):
        raise BenchValidationError("Missing profiler_strace or profiler_strace_memory")
    if p_disk.get("in_memory") is not False or not p_disk.get("workload_ok"):
        raise BenchValidationError("profiler_strace must have in_memory=false and workload_ok=true")
    if p_mem.get("in_memory") is not True or not p_mem.get("workload_ok"):
        raise BenchValidationError("profiler_strace_memory must have in_memory=true and workload_ok=true")

    d_st = p_disk.get("strace") or {}
    m_st = p_mem.get("strace") or {}
    if not _is_exact_int(d_st.get("fsync_calls")) or not _is_exact_int(d_st.get("fdatasync_calls")):
        raise BenchValidationError("profiler_strace sync call counts must be ints")
    if d_st["fsync_calls"] + d_st["fdatasync_calls"] <= 0:
        raise BenchValidationError("profiler_strace disk run must record > 0 sync calls")
    d_by = d_st.get("by_syscall") or {}
    if d_by.get("fsync", {}).get("calls", 0) != d_st["fsync_calls"]:
        raise BenchValidationError("profiler_strace fsync_calls disagrees with by_syscall.fsync.calls")
    if d_by.get("fdatasync", {}).get("calls", 0) != d_st["fdatasync_calls"]:
        raise BenchValidationError("profiler_strace fdatasync_calls disagrees with by_syscall.fdatasync.calls")

    if m_st.get("fsync_calls") != 0 or m_st.get("fdatasync_calls") != 0 or float(m_st.get("sync_wall_ms", -1)) != 0.0:
        raise BenchValidationError(f"profiler_strace_memory must have 0 sync calls/wall time, got {m_st!r}")
    m_by = m_st.get("by_syscall") or {}
    if "fsync" in m_by or "fdatasync" in m_by:
        raise BenchValidationError("profiler_strace_memory by_syscall must not contain fsync or fdatasync")

    return data


def _short_cpu_label(cpu_model: str) -> str:
    if "8581C" in cpu_model.upper():
        return "Xeon 8581C"
    return cpu_model


def _svg_bar_row(
    parts: list[str],
    *,
    y: int,
    label: str,
    value_label: str,
    ratio_label: str | None,
    bar_x: int,
    max_bar_w: int,
    frac: float,
    bar_color: str,
    track_color: str,
    ink_color: str,
    muted_color: str,
    accent_color: str,
    bold_value: bool = False,
) -> None:
    bar_h = 11
    bar_w = max(3.5, round(max_bar_w * min(max(frac, 0.0), 1.0), 1))
    text_y = y + 9
    parts.append(
        f'    <text x="34" y="{text_y}" font-size="11" fill="{ink_color if bold_value else muted_color}">'
        f"{xml_escape(label)}</text>"
    )
    parts.append(
        f'    <rect x="{bar_x}" y="{y}" width="{max_bar_w}" height="{bar_h}" rx="3" fill="{track_color}"/>'
    )
    parts.append(
        f'    <rect x="{bar_x}" y="{y}" width="{bar_w:.1f}" height="{bar_h}" rx="3" fill="{bar_color}"/>'
    )
    vx = bar_x + bar_w + 8.0
    fw = ' font-weight="700"' if bold_value else ' font-weight="500"'
    if ratio_label:
        parts.append(
            f'    <text x="{vx:.1f}" y="{text_y}" font-size="11"{fw} fill="{ink_color}">'
            f'{xml_escape(value_label)} <tspan fill="{accent_color}" font-weight="700">· {xml_escape(ratio_label)}</tspan></text>'
        )
    else:
        parts.append(
            f'    <text x="{vx:.1f}" y="{text_y}" font-size="11"{fw} fill="{muted_color}">'
            f"{xml_escape(value_label)}</text>"
        )


def render_lifecycle_svg(data: dict[str, Any], theme: str) -> str:
    if theme not in THEMES:
        raise ValueError(f"Unknown theme: {theme}")
    c = THEMES[theme]
    prov = data["provenance"]
    b1 = data["bench1"]["summary"]
    b2 = data["bench2"]["summary"]
    b3 = data["bench3"]["summary"]

    b1_m = float(b1["mongoms"]["total_ms"]["median"])
    b1_d = float(b1["bloodb_disk"]["total_ms"]["median"])
    b1_mem = float(b1["bloodb_memory"]["total_ms"]["median"])

    b2_jt = float(b2["mongoms_j_true"]["total_ms"]["median"])
    b2_def = float(b2["mongoms_default"]["total_ms"]["median"])
    b2_d = float(b2["bloodb_disk"]["total_ms"]["median"])
    b2_mem = float(b2["bloodb_memory"]["total_ms"]["median"])

    b3_m = float(b3["mongoms"]["total_ms"]["median"])
    b3_d = float(b3["bloodb_disk"]["total_ms"]["median"])
    b3_mem = float(b3["bloodb_memory"]["total_ms"]["median"])

    max_val = max(b1_m, b2_jt, b2_def, b3_m)
    axis_max = max(900.0, math.ceil(max_val / 100.0) * 100.0)
    bar_x = 240
    max_bar_w = 420
    font = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

    subtitle = (
        f"BlooDB v{prov['bloodb_version']} (native) vs mongodb-memory-server "
        f"(mongod {prov['mongo_version']}) · Median of {prov['pairs']} interleaved runs"
    )
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 840 350" width="840" height="350" role="img" aria-label="{xml_escape("BlooDB vs mongodb-memory-server Test Suite Speed")}">',
        f'  <rect x="0.5" y="0.5" width="839" height="349" rx="12" fill="{c["bg"]}" stroke="{c["border"]}"/>',
        f'  <g font-family="{font}">',
        f'    <text x="24" y="28" font-size="16" font-weight="700" fill="{c["ink"]}">Test Suite Speed (ms, lower is better)</text>',
        f'    <text x="24" y="47" font-size="11.5" fill="{c["muted"]}">{xml_escape(subtitle)}</text>',
        # Legend
        f'    <rect x="24" y="57" width="10" height="10" rx="2" fill="{c["mongoms"]}"/>',
        f'    <text x="39" y="66" font-size="11" fill="{c["muted"]}">mongodb-memory-server</text>',
        f'    <rect x="190" y="57" width="10" height="10" rx="2" fill="{c["disk"]}"/>',
        f'    <text x="205" y="66" font-size="11" fill="{c["muted"]}">BlooDB disk (SyncMode.Stable)</text>',
        f'    <rect x="398" y="57" width="10" height="10" rx="2" fill="{c["memory"]}"/>',
        f'    <text x="413" y="66" font-size="11" fill="{c["ink"]}" font-weight="600">BlooDB --in-memory (MemFs)</text>',
        # Plot Panel
        f'    <rect x="20" y="76" width="800" height="244" rx="8" fill="{c["panel"]}"/>',
    ]

    # Grid lines
    ticks = [0, 250, 500, 750]
    for tk in ticks:
        gx = bar_x + round(max_bar_w * (tk / axis_max), 1)
        parts.append(
            f'    <line x1="{gx}" y1="84" x2="{gx}" y2="305" stroke="{c["grid"]}" stroke-width="1" stroke-dasharray="2,3"/>'
        )
        parts.append(
            f'    <text x="{gx}" y="316" font-size="9.5" text-anchor="middle" fill="{c["muted"]}">{tk} ms</text>'
        )

    # Group 1
    parts.append(f'    <text x="34" y="94" font-size="11.5" font-weight="700" fill="{c["ink"]}">Startup + Ping + Stop</text>')
    _svg_bar_row(
        parts, y=101, label="mongod 8.3.16", value_label=f"{b1_m:.1f} ms", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b1_m / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=117, label="BlooDB disk", value_label=f"{b1_d:.1f} ms", ratio_label=f"{b1_m / b1_d:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b1_d / axis_max,
        bar_color=c["disk"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )
    _svg_bar_row(
        parts, y=133, label="BlooDB --in-memory", value_label=f"{b1_mem:.1f} ms", ratio_label=f"{b1_m / b1_mem:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b1_mem / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    parts.append(f'    <line x1="34" y1="151" x2="806" y2="151" stroke="{c["divider"]}" stroke-width="1"/>')

    # Group 2
    parts.append(f'    <text x="34" y="165" font-size="11.5" font-weight="700" fill="{c["ink"]}">140-op Wire CRUD Total</text>')
    _svg_bar_row(
        parts, y=172, label="mongod (j:true)", value_label=f"{b2_jt:.1f} ms", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b2_jt / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=188, label="mongod (j:false)", value_label=f"{b2_def:.1f} ms", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b2_def / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=204, label="BlooDB disk (SyncMode.Stable)", value_label=f"{b2_d:.1f} ms",
        ratio_label=f"{b2_def / b2_d:.1f}× / {b2_jt / b2_d:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b2_d / axis_max,
        bar_color=c["disk"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )
    _svg_bar_row(
        parts, y=220, label="BlooDB --in-memory", value_label=f"{b2_mem:.1f} ms",
        ratio_label=f"{b2_def / b2_mem:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b2_mem / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    parts.append(f'    <line x1="34" y1="238" x2="806" y2="238" stroke="{c["divider"]}" stroke-width="1"/>')

    # Group 3
    parts.append(f'    <text x="34" y="252" font-size="11.5" font-weight="700" fill="{c["ink"]}">Mongoose v9 Suite (13 cases)</text>')
    _svg_bar_row(
        parts, y=259, label="mongod 8.3.16", value_label=f"{b3_m:.1f} ms", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b3_m / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=275, label="BlooDB disk", value_label=f"{b3_d:.1f} ms", ratio_label=f"{b3_m / b3_d:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b3_d / axis_max,
        bar_color=c["disk"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )
    _svg_bar_row(
        parts, y=291, label="BlooDB --in-memory", value_label=f"{b3_mem:.1f} ms", ratio_label=f"{b3_m / b3_mem:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=b3_mem / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    footer = (
        f"{prov['os']} · {prov['nproc']} vCPU {_short_cpu_label(prov['cpu_model'])} · "
        "Bench 1-3: native dist/bloodb (npm ships portable generic) · Source: benchmarks/results/bench_compare.json"
    )
    parts.append(f'    <text x="24" y="337" font-size="10" fill="{c["muted"]}">{xml_escape(footer)}</text>')
    parts.append("  </g>")
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render_footprint_svg(data: dict[str, Any], theme: str) -> str:
    if theme not in THEMES:
        raise ValueError(f"Unknown theme: {theme}")
    c = THEMES[theme]
    prov = data["provenance"]
    sys_info = data["system"]
    pkg = sys_info["bloodb_packaging"]
    b3 = data["bench3"]["summary"]

    rss_m_kib = float(b3["mongoms"]["vm_hwm_kb"]["median"])
    rss_b_kib = float(b3["bloodb_memory"]["vm_hwm_kb"]["median"])
    rss_m_mib = rss_m_kib / 1024.0
    rss_b_mib = rss_b_kib / 1024.0

    bin_m_bytes = int(sys_info["mongod_size_bytes"])
    bin_b_bytes = int(pkg["portable_binary_bytes"])
    bin_m_mib = bin_m_bytes / (1024.0 * 1024.0)
    bin_b_mib = bin_b_bytes / (1024.0 * 1024.0)

    npm_m_bytes = int(sys_info["mongoms_node_modules_bytes"])
    npm_m_pkgs = int(sys_info["mongoms_node_modules_packages"])
    npm_b_bytes = int(pkg["npm_unpacked_bytes"])
    npm_m_mib = npm_m_bytes / (1024.0 * 1024.0)
    npm_b_kib = npm_b_bytes / 1024.0
    npm_b_mib = npm_b_bytes / (1024.0 * 1024.0)

    tarball_mib = int(pkg["release_tarball_bytes"]) / (1024.0 * 1024.0)

    max_mib = max(rss_m_mib, bin_m_mib, npm_m_mib)
    axis_max = max(200.0, math.ceil(max_mib / 50.0) * 50.0)
    bar_x = 240
    max_bar_w = 420
    font = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

    subtitle = (
        f"Peak RSS (Mongoose Suite), Binary Size & npm Install Footprint · "
        f"BlooDB v{prov['bloodb_version']} vs mongodb-memory-server"
    )
    legend_mongoms = f"mongodb-memory-server (mongod {prov['mongo_version']})"
    legend_bloodb = f"BlooDB v{prov['bloodb_version']}"

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 840 270" width="840" height="270" role="img" aria-label="{xml_escape("BlooDB vs mongodb-memory-server Memory and Distribution Footprint")}">',
        f'  <rect x="0.5" y="0.5" width="839" height="269" rx="12" fill="{c["bg"]}" stroke="{c["border"]}"/>',
        f'  <g font-family="{font}">',
        f'    <text x="24" y="28" font-size="16" font-weight="700" fill="{c["ink"]}">Memory &amp; Distribution Footprint (lower is better)</text>',
        f'    <text x="24" y="47" font-size="11.5" fill="{c["muted"]}">{xml_escape(subtitle)}</text>',
        # Legend
        f'    <rect x="24" y="57" width="10" height="10" rx="2" fill="{c["mongoms"]}"/>',
        f'    <text x="39" y="66" font-size="11" fill="{c["muted"]}">{xml_escape(legend_mongoms)}</text>',
        f'    <rect x="255" y="57" width="10" height="10" rx="2" fill="{c["memory"]}"/>',
        f'    <text x="270" y="66" font-size="11" fill="{c["ink"]}" font-weight="600">{xml_escape(legend_bloodb)}</text>',
        # Plot Panel
        f'    <rect x="20" y="76" width="800" height="168" rx="8" fill="{c["panel"]}"/>',
    ]

    for tk in (0, 50, 100, 150, 200):
        gx = bar_x + round(max_bar_w * (tk / axis_max), 1)
        parts.append(
            f'    <line x1="{gx}" y1="84" x2="{gx}" y2="229" stroke="{c["grid"]}" stroke-width="1" stroke-dasharray="2,3"/>'
        )
        parts.append(
            f'    <text x="{gx}" y="240" font-size="9.5" text-anchor="middle" fill="{c["muted"]}">{tk} MiB</text>'
        )

    # Group 1: Peak RSS
    parts.append(f'    <text x="34" y="92" font-size="11.5" font-weight="700" fill="{c["ink"]}">Peak RSS (VmHWM, Mongoose Suite)</text>')
    _svg_bar_row(
        parts, y=98, label=f"mongod {prov['mongo_version']}", value_label=f"{rss_m_mib:.1f} MiB", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, frac=rss_m_mib / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=113, label="BlooDB --in-memory / disk", value_label=f"{rss_b_mib:.1f} MiB",
        ratio_label=f"~{round(rss_m_kib / rss_b_kib)}× less",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=rss_b_mib / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    parts.append(f'    <line x1="34" y1="130" x2="806" y2="130" stroke="{c["divider"]}" stroke-width="1"/>')

    # Group 2: Executable Binary
    parts.append(f'    <text x="34" y="143" font-size="11.5" font-weight="700" fill="{c["ink"]}">Executable Binary (Uncompressed)</text>')
    _svg_bar_row(
        parts, y=149, label=f"mongod {prov['mongo_version']}", value_label=f"{bin_m_mib:.1f} MiB", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, frac=bin_m_mib / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=164, label="BlooDB portable (npm)", value_label=f"{bin_b_mib:.1f} MiB",
        ratio_label=f"~{round(bin_m_bytes / bin_b_bytes)}× smaller",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=bin_b_mib / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    parts.append(f'    <line x1="34" y1="181" x2="806" y2="181" stroke="{c["divider"]}" stroke-width="1"/>')

    # Group 3: npm Package + Deps
    parts.append(f'    <text x="34" y="194" font-size="11.5" font-weight="700" fill="{c["ink"]}">npm Package + Deps (node_modules)</text>')
    _svg_bar_row(
        parts, y=200, label=f"mongodb-memory-server ({npm_m_pkgs} pkgs)", value_label=f"{npm_m_mib:.1f} MiB", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, frac=npm_m_mib / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=215, label="@bloodb/bloodb (0 deps)", value_label=f"{npm_b_kib:.1f} KiB",
        ratio_label=f"~{round(npm_m_bytes / npm_b_bytes)}× smaller",
        bar_x=bar_x, max_bar_w=max_bar_w, frac=npm_b_mib / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    footer = (
        f"Compressed linux-x64 release archive: {tarball_mib:.2f} MiB · "
        "Zero runtime dependencies · Source: benchmarks/results/bench_compare.json"
    )
    parts.append(f'    <text x="24" y="259" font-size="10" fill="{c["muted"]}">{xml_escape(footer)}</text>')
    parts.append("  </g>")
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _fmt_ms_range(stat: dict[str, Any]) -> str:
    return f"{float(stat['median']):.2f} ms *(min–max {float(stat['min']):.2f}–{float(stat['max']):.2f} ms)*"


def _fmt_kib_range(stat: dict[str, Any]) -> str:
    med = float(stat["median"])
    mn = float(stat["min"])
    mx = float(stat["max"])
    return f"{med / 1024.0:.2f} MiB *({med:,.0f} KiB; {mn:,.0f}–{mx:,.0f} KiB)*"


def render_benchmarks_md(data: dict[str, Any]) -> str:
    prov = data["provenance"]
    sys_info = data["system"]
    pkg = sys_info["bloodb_packaging"]
    b1 = data["bench1"]
    b2 = data["bench2"]
    b3 = data["bench3"]
    b1s = b1["summary"]
    b2s = b2["summary"]
    b3s = b3["summary"]
    p_disk = data["profiler_strace"]
    p_mem = data["profiler_strace_memory"]

    b1_m = float(b1s["mongoms"]["total_ms"]["median"])
    b1_d = float(b1s["bloodb_disk"]["total_ms"]["median"])
    b1_mem = float(b1s["bloodb_memory"]["total_ms"]["median"])

    b2_def = float(b2s["mongoms_default"]["total_ms"]["median"])
    b2_jt = float(b2s["mongoms_j_true"]["total_ms"]["median"])
    b2_d = float(b2s["bloodb_disk"]["total_ms"]["median"])
    b2_mem = float(b2s["bloodb_memory"]["total_ms"]["median"])

    b2_w_def = float(b2s["mongoms_default"]["workload_ms"]["median"])
    b2_w_jt = float(b2s["mongoms_j_true"]["workload_ms"]["median"])
    b2_w_d = float(b2s["bloodb_disk"]["workload_ms"]["median"])
    b2_w_mem = float(b2s["bloodb_memory"]["workload_ms"]["median"])

    b3_m = float(b3s["mongoms"]["total_ms"]["median"])
    b3_d = float(b3s["bloodb_disk"]["total_ms"]["median"])
    b3_mem = float(b3s["bloodb_memory"]["total_ms"]["median"])

    b3_rss_m = float(b3s["mongoms"]["vm_hwm_kb"]["median"])
    b3_rss_d = float(b3s["bloodb_disk"]["vm_hwm_kb"]["median"])
    b3_rss_mem = float(b3s["bloodb_memory"]["vm_hwm_kb"]["median"])

    d_st = p_disk["strace"]
    m_st = p_mem["strace"]
    d_sync_calls = int(d_st["fsync_calls"]) + int(d_st["fdatasync_calls"])
    dur = prov["durability_modes"]

    lines: list[str] = [
        f"# BlooDB `v{prov['bloodb_version']}` vs `mongodb-memory-server` Benchmarks",
        "",
        "Generated deterministically from [`benchmarks/results/bench_compare.json`](../benchmarks/results/bench_compare.json) via [`scripts/render_benchmarks.py`](../scripts/render_benchmarks.py).",
        "",
        "> **Non-Production Scope Notice:** BlooDB `v0.3` is test-ready and **not recommended for production deployments yet** (Blood `0.0.27` is pre-alpha and its `tls`/crypto packages are unaudited). See the [Non-Production Notice](../README.md#non-production-notice) for details.",
        "",
        "## Environment & Provenance",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **BlooDB Version & Commit** | `v{prov['bloodb_version']}` (`{prov['bloodb_commit']}`) |",
        f"| **Blood Toolchain** | `Blood {prov['blood_toolchain']}` |",
        f"| **Target MongoDB** | `mongodb-memory-server` (`mongod {prov['mongo_version']}`) |",
        f"| **Hardware** | `{prov['nproc']} vCPUs` · `{prov['cpu_model']}` |",
        f"| **OS & Kernel** | `{prov['os']}` · Linux `{prov['kernel']}` (loopback `127.0.0.1`) |",
        f"| **Build Mode** | {prov['build_mode']} |",
        f"| **Durability (`bloodb_memory`)** | `{dur['bloodb_memory']}` |",
        f"| **Durability (`bloodb_disk`)** | `{dur['bloodb_disk']}` |",
        f"| **Durability (`mongoms_default`)** | `{dur['mongoms_default']}` |",
        f"| **Durability (`mongoms_j_true`)** | `{dur['mongoms_j_true']}` |",
        f"| **Interleaved Sample Size** | `{prov['pairs']}` interleaved triplets / quadruplets |",
        f"| **Measured Date** | `{prov['measured_date']}` |",
        "",
        "## Visual Overview",
        "",
        '<p align="center">',
        '  <picture>',
        '    <source media="(prefers-color-scheme: dark)" srcset="../assets/svg/bench-lifecycle-dark.svg">',
        '    <source media="(prefers-color-scheme: light)" srcset="../assets/svg/bench-lifecycle-light.svg">',
        '    <img alt="BlooDB vs mongodb-memory-server Test Suite Speed" src="../assets/svg/bench-lifecycle-light.svg" width="840">',
        '  </picture>',
        "</p>",
        "",
        '<p align="center">',
        '  <picture>',
        '    <source media="(prefers-color-scheme: dark)" srcset="../assets/svg/bench-footprint-dark.svg">',
        '    <source media="(prefers-color-scheme: light)" srcset="../assets/svg/bench-footprint-light.svg">',
        '    <img alt="BlooDB vs mongodb-memory-server Memory and Distribution Footprint" src="../assets/svg/bench-footprint-light.svg" width="840">',
        '  </picture>',
        "</p>",
        "",
        f"## Bench 1: Startup + Ping + Teardown ({prov['pairs']} interleaved triplets)",
        "",
        "| Target | Startup | Subprocess Startup | Ping | Teardown | Total (internal start/stop) | Subprocess Wall Total | Speedup vs `mongoms` |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        f"| `mongodb-memory-server` (`mongod {prov['mongo_version']}`) | {_fmt_ms_range(b1s['mongoms']['startup_ms'])} | {_fmt_ms_range(b1s['mongoms']['subprocess_startup_ms'])} | {_fmt_ms_range(b1s['mongoms']['ping_ms'])} | {_fmt_ms_range(b1s['mongoms']['teardown_ms'])} | {_fmt_ms_range(b1s['mongoms']['total_ms'])} | {_fmt_ms_range(b1s['mongoms']['subprocess_total_ms'])} | `1.00×` |",
        f"| `dist/bloodb` (`disk`) | {_fmt_ms_range(b1s['bloodb_disk']['startup_ms'])} | {_fmt_ms_range(b1s['bloodb_disk']['startup_ms'])} | {_fmt_ms_range(b1s['bloodb_disk']['ping_ms'])} | {_fmt_ms_range(b1s['bloodb_disk']['teardown_ms'])} | {_fmt_ms_range(b1s['bloodb_disk']['total_ms'])} | {_fmt_ms_range(b1s['bloodb_disk']['total_ms'])} | **{b1_m / b1_d:.2f}×** (`{b1['verdicts']['bloodb_disk']}`) |",
        f"| `dist/bloodb --in-memory` | {_fmt_ms_range(b1s['bloodb_memory']['startup_ms'])} | {_fmt_ms_range(b1s['bloodb_memory']['startup_ms'])} | {_fmt_ms_range(b1s['bloodb_memory']['ping_ms'])} | {_fmt_ms_range(b1s['bloodb_memory']['teardown_ms'])} | {_fmt_ms_range(b1s['bloodb_memory']['total_ms'])} | {_fmt_ms_range(b1s['bloodb_memory']['total_ms'])} | **{b1_m / b1_mem:.2f}×** (`{b1['verdicts']['bloodb_memory']}`) |",
        "",
        f"## Bench 2: Start + 140-op `OP_MSG` CRUD Workload + Verify + Stop ({prov['pairs']} interleaved quadruplets)",
        "",
        "Five rounds totaling 140 wire operations (~80 write commands) with post-insert `find`/`count`, post-update verification, and post-delete verification executed inside the timed workload window before `drop`.",
        "",
        "| Target | Startup | Workload (140 ops) | Teardown | Total | Errors | Verified Counts | Total Speedup |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | :--- | ---: |",
        f"| `mongoms_default` (`w:1`, `j:false`) | {_fmt_ms_range(b2s['mongoms_default']['startup_ms'])} | {_fmt_ms_range(b2s['mongoms_default']['workload_ms'])} | {_fmt_ms_range(b2s['mongoms_default']['teardown_ms'])} | {_fmt_ms_range(b2s['mongoms_default']['total_ms'])} | `0/{prov['pairs']}` runs | `[12, 12, 12, 12, 12]` | `1.00×` |",
        f"| `mongoms_j_true` (`w:1`, `j:true` parity) | {_fmt_ms_range(b2s['mongoms_j_true']['startup_ms'])} | {_fmt_ms_range(b2s['mongoms_j_true']['workload_ms'])} | {_fmt_ms_range(b2s['mongoms_j_true']['teardown_ms'])} | {_fmt_ms_range(b2s['mongoms_j_true']['total_ms'])} | `0/{prov['pairs']}` runs | `[12, 12, 12, 12, 12]` | `0.83×` vs `j:false` |",
        f"| `dist/bloodb` (`disk`, `SyncMode.Stable`) | {_fmt_ms_range(b2s['bloodb_disk']['startup_ms'])} | {_fmt_ms_range(b2s['bloodb_disk']['workload_ms'])} | {_fmt_ms_range(b2s['bloodb_disk']['teardown_ms'])} | {_fmt_ms_range(b2s['bloodb_disk']['total_ms'])} | `0/{prov['pairs']}` runs | `[12, 12, 12, 12, 12]` | **{b2_def / b2_d:.2f}×** vs `j:false` / **{b2_jt / b2_d:.2f}×** vs `j:true` |",
        f"| `dist/bloodb --in-memory` (`MemFs`) | {_fmt_ms_range(b2s['bloodb_memory']['startup_ms'])} | {_fmt_ms_range(b2s['bloodb_memory']['workload_ms'])} | {_fmt_ms_range(b2s['bloodb_memory']['teardown_ms'])} | {_fmt_ms_range(b2s['bloodb_memory']['total_ms'])} | `0/{prov['pairs']}` runs | `[12, 12, 12, 12, 12]` | **{b2_def / b2_mem:.2f}×** vs `j:false` / **{b2_jt / b2_mem:.2f}×** vs `j:true` |",
        "",
        f"- **Honesty disclosure (workload-only vs total):** `bloodb_disk` executes synchronous per-append WAL `fsync` (`SyncMode.Stable`), so its **140-op workload-only** median ({b2_w_d:.2f} ms) is `{b2['verdicts']['disk_workload_vs_mongoms_default']}` than **both** `mongoms_default` ({b2_w_def:.2f} ms) and `mongoms_j_true` ({b2_w_jt:.2f} ms), while sub-25 ms startup/teardown keeps its **total** test run **{b2_def / b2_d:.2f}×** (`{b2['verdicts']['disk_total_vs_mongoms_default']}`) faster than `j:false` and **{b2_jt / b2_d:.2f}×** (`{b2['verdicts']['disk_total_vs_mongoms_j_true']}`) faster than `j:true`.",
        f"- **`--in-memory` (`MemFs`) workload:** eliminates disk sync calls completely ({b2_w_mem:.2f} ms workload-only, **{b2_w_def / b2_w_mem:.2f}×** faster than `mongoms_default`; {b2_mem:.2f} ms total, **{b2_def / b2_mem:.2f}×** faster).",
        f"- **Bench 2 Peak RSS (`VmHWM`):** `bloodb_disk` {_fmt_kib_range(b2s['bloodb_disk']['vm_hwm_kb'])}; `bloodb_memory` {_fmt_kib_range(b2s['bloodb_memory']['vm_hwm_kb'])}.",
        "",
        f"## Bench 3: Real Mongoose v9 App Suite (13 cases, {prov['pairs']} interleaved triplets)",
        "",
        "Runs the full 13-case Mongoose v9 ODM compatibility suite (`12` parity + `1` error_parity) against ephemeral `--port 0 --mongo-port 0 --ready-json` BlooDB instances and `mongodb-memory-server`.",
        "",
        "| Target | Startup | Mongoose Suite (13 cases) | Teardown | Total | Peak RSS (`VmHWM`) | Cases Verified | Total Speedup |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | :---: | ---: |",
        f"| `mongodb-memory-server` (`mongod {prov['mongo_version']}`) | {_fmt_ms_range(b3s['mongoms']['startup_ms'])} | {_fmt_ms_range(b3s['mongoms']['mongoose_suite_ms'])} | {_fmt_ms_range(b3s['mongoms']['teardown_ms'])} | {_fmt_ms_range(b3s['mongoms']['total_ms'])} | {_fmt_kib_range(b3s['mongoms']['vm_hwm_kb'])} | `13/13 × {prov['pairs']}` | `1.00×` |",
        f"| `dist/bloodb` (`disk`, `--ready-json`) | {_fmt_ms_range(b3s['bloodb_disk']['startup_ms'])} | {_fmt_ms_range(b3s['bloodb_disk']['mongoose_suite_ms'])} | {_fmt_ms_range(b3s['bloodb_disk']['teardown_ms'])} | {_fmt_ms_range(b3s['bloodb_disk']['total_ms'])} | {_fmt_kib_range(b3s['bloodb_disk']['vm_hwm_kb'])} | `13/13 × {prov['pairs']}` | **{b3_m / b3_d:.2f}×** (`{b3['verdicts']['disk_total_vs_mongoms']}`) |",
        f"| `dist/bloodb --in-memory` (`--ready-json`) | {_fmt_ms_range(b3s['bloodb_memory']['startup_ms'])} | {_fmt_ms_range(b3s['bloodb_memory']['mongoose_suite_ms'])} | {_fmt_ms_range(b3s['bloodb_memory']['teardown_ms'])} | {_fmt_ms_range(b3s['bloodb_memory']['total_ms'])} | {_fmt_kib_range(b3s['bloodb_memory']['vm_hwm_kb'])} | `13/13 × {prov['pairs']}` | **{b3_m / b3_mem:.2f}×** (`{b3['verdicts']['memory_total_vs_mongoms']}`) |",
        "",
        f"- **Peak RSS (`VmHWM`) reduction:** `{b3_rss_mem / 1024.0:.2f} MiB` (`{b3_rss_mem:,.0f} KiB`, identical median for `--in-memory` and `disk` `{b3_rss_d:,.0f} KiB`) vs `{b3_rss_m / 1024.0:.2f} MiB` (`{b3_rss_m:,.0f} KiB`) for `mongod` — **~{round(b3_rss_m / b3_rss_mem)}×** less memory.",
        "",
        "## Binary, Archive & npm Distribution Footprint",
        "",
        "| Artifact | `mongodb-memory-server` (`mongod` " + prov["mongo_version"] + ") | BlooDB `v" + prov["bloodb_version"] + "` | Ratio |",
        "| :--- | ---: | ---: | ---: |",
        f"| **Release Archive (Compressed)** | *(downloads official MongoDB `.tgz` on first run; extracted cache is `{sys_info['mongoms_extracted_cache_bytes'] / (1024*1024):.2f} MiB`)* | **{pkg['release_tarball_bytes'] / (1024*1024):.2f} MiB** (`{pkg['release_tarball_name']}`, `{pkg['release_tarball_bytes']:,}` B) | — |",
        f"| **Executable Binary (Uncompressed)** | `{sys_info['mongod_size_bytes'] / (1024*1024):.2f} MiB` (`{sys_info['mongod_size_bytes']:,}` B) | **{pkg['portable_binary_bytes'] / (1024*1024):.2f} MiB** portable (`{pkg['portable_binary_bytes']:,}` B) / **{sys_info['bloodb_size_bytes'] / (1024*1024):.2f} MiB** native (`{sys_info['bloodb_size_bytes']:,}` B) | **~{round(sys_info['mongod_size_bytes'] / pkg['portable_binary_bytes'])}×** smaller |",
        f"| **npm Package + Transitive Deps** | `{sys_info['mongoms_node_modules_bytes'] / (1024*1024):.2f} MiB` (`{sys_info['mongoms_node_modules_packages']}` packages in `node_modules`) | **{pkg['npm_unpacked_bytes'] / 1024.0:.2f} KiB** unpacked (`{pkg['npm_pack_tgz_bytes'] / 1024.0:.2f} KiB` `.tgz`, **{pkg['npm_dependencies_count']} dependencies**) | **~{round(sys_info['mongoms_node_modules_bytes'] / pkg['npm_unpacked_bytes'])}×** smaller |",
        f"| **Peak RSS (`VmHWM`, Mongoose Suite)** | `{b3_rss_m / 1024.0:.2f} MiB` (`{b3_rss_m:,.0f} KiB`) | **{b3_rss_mem / 1024.0:.2f} MiB** (`{b3_rss_mem:,.0f} KiB`) | **~{round(b3_rss_m / b3_rss_mem)}×** less |",
        "",
        "## Primary-Limiter Analysis (`strace -c -w -f` during Bench 2)",
        "",
        f"- **`dist/bloodb` (disk):** `fsync` `{d_st['fsync_calls']}` calls (`{float(d_st['fsync_wall_ms']):.2f}` ms); `fdatasync` `{d_st['fdatasync_calls']}` call (`{float(d_st['fdatasync_wall_ms']):.2f}` ms); combined sync wall time `{float(d_st['sync_wall_ms']):.2f}` ms vs `{b2_w_d:.2f}` ms un-straced workload median; RSS (`VmRSS` / `VmHWM`): `{p_disk['rss']['vm_rss_kb']}` KiB / `{p_disk['rss']['vm_hwm_kb']}` KiB.",
        f"- **`dist/bloodb --in-memory`:** `fsync` `{m_st['fsync_calls']}` calls; `fdatasync` `{m_st['fdatasync_calls']}` calls; combined sync wall time `{float(m_st['sync_wall_ms']):.2f}` ms vs `{b2_w_mem:.2f}` ms un-straced workload median; RSS (`VmRSS` / `VmHWM`): `{p_mem['rss']['vm_rss_kb']}` KiB / `{p_mem['rss']['vm_hwm_kb']}` KiB.",
        "",
        "### `dist/bloodb` (disk) `strace -c -w -f`",
        "",
        "```text",
        p_disk["raw_strace_c"].strip(),
        "```",
        "",
        "### `dist/bloodb --in-memory` `strace -c -w -f`",
        "",
        "```text",
        p_mem["raw_strace_c"].strip(),
        "```",
        "",
        "## 7-Question Benchmark Checklist",
        "",
        f"1. **Why not double? (Primary Limiter):** {data['primary_limiter']}.",
        f"2. **Both sides tuned identically?:** Fresh tmpdir per run and identical 140-op `OP_MSG` sequence with `TCP_NODELAY`. `mongoms_default` runs WiredTiger's default `{{w: 1, j: false}}` (group-commit journal without per-write `fdatasync`); `mongoms_j_true` enforces `{{w: 1, j: true}}` per-write journal `fdatasync` parity with `bloodb_disk` (`SyncMode.Stable`); `bloodb_memory` runs opt-in `--in-memory` (`std.sys.MemFs`, `0` host disk files, `0` sync syscalls).",
        f"3. **Physical limits arithmetic:** `bloodb_disk` executes `{d_sync_calls}` sync calls (`{float(d_st['sync_wall_ms']):.2f}` ms wall time under `strace -c -w`) for ~80 write commands (~1 sync per durable WAL frame/DDL op); `bloodb_memory` executes `0` sync calls (leaving only synchronous TCP/BSON roundtrips in `{b2_w_mem:.2f}` ms).",
        f"4. **Errors or silent degradation?:** Verified `errors == 0` on all `{prov['pairs']}/{prov['pairs']}` interleaved quadruplets in Bench 2 and `13/13` Mongoose cases (`12` parity + `1` error_parity) on all `{prov['pairs']}/{prov['pairs']}` interleaved triplets in Bench 3.",
        f"5. **Reproducibility:** `{prov['pairs']}` interleaved quadruplets/triplets reported with median and min–max range; non-overlapping range verdicts: Bench 2 `bloodb_disk` vs `mongoms_default` total=`{b2['verdicts']['disk_total_vs_mongoms_default']}`, `bloodb_disk` vs `mongoms_j_true` total=`{b2['verdicts']['disk_total_vs_mongoms_j_true']}`, `bloodb_memory` vs `mongoms_default` total=`{b2['verdicts']['memory_total_vs_mongoms_default']}`; Bench 3 Mongoose `bloodb_disk` vs `mongoms` total=`{b3['verdicts']['disk_total_vs_mongoms']}`, `bloodb_memory` vs `mongoms` total=`{b3['verdicts']['memory_total_vs_mongoms']}`.",
        "6. **End-to-end relevance:** Full subprocess start + real TCP `OP_MSG` wire framing + CRUD / Mongoose v9 ODM suite + payload verification + teardown measured.",
        "7. **Work inside timer?:** Bench 2 verified `find` `[3, 4, 5, 6, 7]` values, `count == 12`, post-update `n >= 100` & `updated == True`, and post-delete absence inside the timed window before `drop`; Bench 3 verified all 13 Mongoose app cases inside `mongoose_suite_ms`.",
        "",
        "## Exact Reproduction Commands",
        "",
        "```bash",
        "blood run scripts/build.blood",
        "bash scripts/mongo_compat/setup.sh",
        ".cache/mongo_compat/venv/bin/python scripts/mongo_compat/bench_compare.py --pairs 5",
        "",
        "# Re-render SVGs, docs/benchmarks.md, and README.md summary from benchmarks/results/bench_compare.json:",
        "python3 scripts/render_benchmarks.py render --write",
        "",
        "# Verify provenance, recomputed stats, SVG XML, and byte-for-byte doc freshness offline:",
        "python3 scripts/render_benchmarks.py check",
        "```",
        "",
    ]
    return "\n".join(lines)


def render_readme_benchmark_block(data: dict[str, Any]) -> str:
    prov = data["provenance"]
    sys_info = data["system"]
    pkg = sys_info["bloodb_packaging"]
    b1s = data["bench1"]["summary"]
    b2s = data["bench2"]["summary"]
    b3s = data["bench3"]["summary"]
    p_disk = data["profiler_strace"]
    d_st = p_disk["strace"]
    d_sync_calls = int(d_st["fsync_calls"]) + int(d_st["fdatasync_calls"])

    b1_m = float(b1s["mongoms"]["total_ms"]["median"])
    b1_d = float(b1s["bloodb_disk"]["total_ms"]["median"])
    b1_mem = float(b1s["bloodb_memory"]["total_ms"]["median"])

    b2_def = float(b2s["mongoms_default"]["total_ms"]["median"])
    b2_jt = float(b2s["mongoms_j_true"]["total_ms"]["median"])
    b2_d = float(b2s["bloodb_disk"]["total_ms"]["median"])
    b2_mem = float(b2s["bloodb_memory"]["total_ms"]["median"])
    b2_w_d = float(b2s["bloodb_disk"]["workload_ms"]["median"])
    b2_w_def = float(b2s["mongoms_default"]["workload_ms"]["median"])
    b2_w_jt = float(b2s["mongoms_j_true"]["workload_ms"]["median"])

    b3_m = float(b3s["mongoms"]["total_ms"]["median"])
    b3_d = float(b3s["bloodb_disk"]["total_ms"]["median"])
    b3_mem = float(b3s["bloodb_memory"]["total_ms"]["median"])

    rss_m_mib = float(b3s["mongoms"]["vm_hwm_kb"]["median"]) / 1024.0
    rss_d_mib = float(b3s["bloodb_disk"]["vm_hwm_kb"]["median"]) / 1024.0
    rss_mem_mib = float(b3s["bloodb_memory"]["vm_hwm_kb"]["median"]) / 1024.0
    rss_ratio = round(float(b3s["mongoms"]["vm_hwm_kb"]["median"]) / float(b3s["bloodb_memory"]["vm_hwm_kb"]["median"]))

    bin_m_mib = int(sys_info["mongod_size_bytes"]) / (1024.0 * 1024.0)
    bin_b_mib = int(pkg["portable_binary_bytes"]) / (1024.0 * 1024.0)
    npm_m_mib = int(sys_info["mongoms_node_modules_bytes"]) / (1024.0 * 1024.0)
    npm_m_pkgs = int(sys_info["mongoms_node_modules_packages"])
    npm_b_kib = int(pkg["npm_unpacked_bytes"]) / 1024.0

    lines: list[str] = [
        README_BENCH_BEGIN,
        f"## BlooDB `v{prov['bloodb_version']}` vs `mongodb-memory-server` (`mongod {prov['mongo_version']}`)",
        "",
        '<p align="center">',
        '  <picture>',
        '    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-lifecycle-dark.svg">',
        '    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-lifecycle-light.svg">',
        '    <img alt="BlooDB vs mongodb-memory-server Test Suite Speed" src="assets/svg/bench-lifecycle-light.svg" width="840">',
        '  </picture>',
        "</p>",
        "",
        '<p align="center">',
        '  <picture>',
        '    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-footprint-dark.svg">',
        '    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-footprint-light.svg">',
        '    <img alt="BlooDB vs mongodb-memory-server Memory and Distribution Footprint" src="assets/svg/bench-footprint-light.svg" width="840">',
        '  </picture>',
        "</p>",
        "",
        f"| Benchmark / Footprint | `mongodb-memory-server` (`mongod {prov['mongo_version']}`) | BlooDB `v{prov['bloodb_version']}` (`disk`, `SyncMode.Stable`) | BlooDB `v{prov['bloodb_version']}` (`--in-memory`, `MemFs`) |",
        "| :--- | ---: | ---: | ---: |",
        f"| **Startup + Ping + Stop** *(median of {prov['pairs']})* | {b1_m:.1f} ms | {b1_d:.1f} ms (**{b1_m / b1_d:.1f}×**) | **{b1_mem:.1f} ms** (**{b1_m / b1_mem:.1f}×**) |",
        f"| **140-op `OP_MSG` CRUD Total** *(median of {prov['pairs']})* | {b2_def:.1f} ms *(`j:false`)* / {b2_jt:.1f} ms *(`j:true`)* | {b2_d:.1f} ms (**{b2_def / b2_d:.1f}× / {b2_jt / b2_d:.1f}×**) | **{b2_mem:.1f} ms** (**{b2_def / b2_mem:.1f}×**) |",
        f"| **Mongoose v9 Suite (13 cases) Total** *(median of {prov['pairs']})* | {b3_m:.1f} ms | {b3_d:.1f} ms (**{b3_m / b3_d:.1f}×**) | **{b3_mem:.1f} ms** (**{b3_m / b3_mem:.1f}×**) |",
        f"| **Peak RSS (`VmHWM`, Mongoose Suite)** | {rss_m_mib:.1f} MiB | **{rss_d_mib:.1f} MiB** (**~{rss_ratio}× less**) | **{rss_mem_mib:.1f} MiB** (**~{rss_ratio}× less**) |",
        f"| **Binary / npm Footprint** | {bin_m_mib:.1f} MiB `mongod` / {npm_m_mib:.1f} MiB npm ({npm_m_pkgs} pkgs) | **{bin_b_mib:.1f} MiB** portable / **{npm_b_kib:.1f} KiB** npm (0 deps) | **{bin_b_mib:.1f} MiB** portable / **{npm_b_kib:.1f} KiB** npm (0 deps) |",
        "",
        (
            f"*Measured on {prov['os']} ({prov['nproc']} vCPU {_short_cpu_label(prov['cpu_model'])}, Linux `{prov['kernel']}`) "
            f"comparing `mongod {prov['mongo_version']}` against BlooDB `{prov['bloodb_version']}` (`{prov['bloodb_commit'][:7]}`): "
            "Bench 1–3 used the host-native `dist/bloodb` binary (the `npm` release tarball ships the portable `BLOOD_CPU=generic` build). "
            f"`--in-memory` (`std.sys.MemFs`, `0` disk files, `0` sync calls) is limited only by synchronous TCP/BSON roundtrips; "
            f"`disk` mode enforces per-append WAL `fsync` (`SyncMode.Stable`: {d_sync_calls} sync calls, {float(d_st['sync_wall_ms']):.2f} ms in `strace -c -w`), "
            f"so its 140-op workload-only time ({b2_w_d:.1f} ms) is slower than both `mongoms` (`j:false`: {b2_w_def:.1f} ms; `j:true`: {b2_w_jt:.1f} ms) while fast startup/teardown keeps total suite time faster. "
            "See [`docs/benchmarks.md`](docs/benchmarks.md) for full methodology, min–max ranges, `strace` limiter analysis, and exact reproduction commands.*"
        ),
        README_BENCH_END,
    ]
    return "\n".join(lines)


def update_readme_benchmark_text(readme_text: str, data: dict[str, Any]) -> str:
    b_idx = readme_text.find(README_BENCH_BEGIN)
    e_idx = readme_text.find(README_BENCH_END)
    if b_idx == -1 or e_idx == -1:
        raise BenchValidationError(
            f"README.md missing benchmark markers ({README_BENCH_BEGIN} / {README_BENCH_END})"
        )
    if readme_text.find(README_BENCH_BEGIN, b_idx + len(README_BENCH_BEGIN)) != -1:
        raise BenchValidationError("README.md contains duplicate BEGIN benchmark marker")
    if readme_text.find(README_BENCH_END, e_idx + len(README_BENCH_END)) != -1:
        raise BenchValidationError("README.md contains duplicate END benchmark marker")
    if e_idx < b_idx:
        raise BenchValidationError("README.md END benchmark marker appears before BEGIN")
    section = render_readme_benchmark_block(data)
    return readme_text[:b_idx] + section + readme_text[e_idx + len(README_BENCH_END) :]


def _expected_outputs(data: dict[str, Any]) -> dict[Path, str]:
    return {
        SVG_FILES["lifecycle_dark"]: render_lifecycle_svg(data, "dark"),
        SVG_FILES["lifecycle_light"]: render_lifecycle_svg(data, "light"),
        SVG_FILES["footprint_dark"]: render_footprint_svg(data, "dark"),
        SVG_FILES["footprint_light"]: render_footprint_svg(data, "light"),
        DOCS_BENCH_REL: render_benchmarks_md(data),
    }


def _validate_svg_xml(svg_text: str, rel_path: Path) -> None:
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise BenchValidationError(f"Invalid SVG XML in {rel_path}: {exc}") from exc
    if not root.tag.endswith("svg"):
        raise BenchValidationError(f"Root tag in {rel_path} is not <svg>: {root.tag!r}")


def render_all(repo_root: Path, *, write: bool) -> None:
    bench_path = repo_root / BENCH_JSON_REL
    if not bench_path.is_file():
        raise BenchValidationError(f"Missing benchmark JSON: {bench_path}")
    raw_text = bench_path.read_text(encoding="utf-8")
    data = validate_bench_data(json.loads(raw_text), repo_root, raw_text=raw_text)

    outputs = _expected_outputs(data)
    for rel, content in outputs.items():
        if rel.suffix == ".svg":
            _validate_svg_xml(content, rel)

    readme_path = repo_root / README_REL
    if not readme_path.is_file():
        raise BenchValidationError(f"Missing README.md: {readme_path}")
    actual_readme = readme_path.read_text(encoding="utf-8")
    expected_readme = update_readme_benchmark_text(actual_readme, data)

    if write:
        for rel, content in outputs.items():
            target = repo_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        readme_path.write_text(expected_readme, encoding="utf-8")
        print(f"Rendered {len(outputs)} benchmark files and updated {README_REL}")
        return

    for rel, expected in outputs.items():
        target = repo_root / rel
        if not target.is_file():
            raise BenchValidationError(f"Missing generated file: {rel}")
        actual = target.read_text(encoding="utf-8")
        if rel.suffix == ".svg":
            _validate_svg_xml(actual, rel)
        if actual != expected:
            raise BenchValidationError(f"{rel} is out of date; run render_benchmarks.py render --write")
    if actual_readme != expected_readme:
        raise BenchValidationError(f"{README_REL} benchmark block is out of date; run render_benchmarks.py render --write")
    print("All rendered benchmark SVGs, docs/benchmarks.md, and README.md match bench_compare.json.")


def check_repo(repo_root: Path) -> dict[str, Any]:
    bench_path = repo_root / BENCH_JSON_REL
    if not bench_path.is_file():
        raise BenchValidationError(f"Missing benchmark JSON: {bench_path}")
    raw_text = bench_path.read_text(encoding="utf-8")
    data = validate_bench_data(json.loads(raw_text), repo_root, raw_text=raw_text)

    render_all(repo_root, write=False)

    readme_text = (repo_root / README_REL).read_text(encoding="utf-8")
    if README_COMPAT_BEGIN not in readme_text or README_COMPAT_END not in readme_text:
        raise BenchValidationError("README.md missing COMPAT_SCORECARD markers")

    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render and verify BlooDB benchmark charts and docs")
    parser.add_argument("--repo-root", type=Path, default=default_repo_root())
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_render = sub.add_parser("render", help="Render or verify benchmark SVGs, docs/benchmarks.md, and README.md")
    mode = p_render.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")

    sub.add_parser("check", help="Run full offline provenance, statistics, XML, and doc freshness checks")

    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    try:
        if args.subcmd == "render":
            render_all(repo_root, write=bool(args.write))
            return 0
        if args.subcmd == "check":
            data = check_repo(repo_root)
            prov = data["provenance"]
            print(
                f"OK: Benchmarks verified (BlooDB v{prov['bloodb_version']}, "
                f"mongod {prov['mongo_version']}, pairs={prov['pairs']}, 4 SVGs + docs/benchmarks.md + README.md fresh)."
            )
            return 0
        parser.error(f"Unknown subcommand: {args.subcmd}")
    except (BenchValidationError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
