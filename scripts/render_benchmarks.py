#!/usr/bin/env python3
"""Deterministic SVG chart, docs/benchmarks.md, and README.md benchmark importer, renderer & CI verifier."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
from pathlib import Path, PurePosixPath
import re
import statistics
import subprocess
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

README_HERO_BEGIN = "<!-- BEGIN:BENCHMARK_HERO -->"
README_HERO_END = "<!-- END:BENCHMARK_HERO -->"
README_BENCH_BEGIN = "<!-- BEGIN:BENCHMARK_SUMMARY -->"
README_BENCH_END = "<!-- END:BENCHMARK_SUMMARY -->"
README_COMPAT_BEGIN = "<!-- BEGIN:COMPAT_SCORECARD -->"
README_COMPAT_END = "<!-- END:COMPAT_SCORECARD -->"

_PKG_VERSION_RE = re.compile(r'(?m)^\s*version:\s*"([^"]+)"')
_TOOLCHAIN_RE = re.compile(r'(?m)^\s*toolchain:\s*"([^"]+)"')
_SEMVER_RE = re.compile(
    r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_COMMIT_40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_64_RE = re.compile(r"^[0-9a-f]{64}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_STRACE_PCT_RE = re.compile(r"^\d+(?:\.\d+)?$")
SUPPORTED_BENCH_PLATFORMS = ("linux-x64", "linux-arm64", "darwin-arm64")

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#090909",
        "panel": "#151821",
        "border": "#384152",
        "grid": "#2c3344",
        "divider": "#2c3344",
        "track": "#10131b",
        "ink": "#e3e1dd",
        "muted": "#9aa2b1",
        "mongoms": "#7c8596",
        "disk": "#f06072",
        "memory": "#dc1f3a",
        "accent_text": "#ff6b7f",
    },
    "light": {
        "bg": "#faf9f7",
        "panel": "#f0eee9",
        "border": "#c2bcb2",
        "grid": "#d6d1c7",
        "divider": "#d6d1c7",
        "track": "#e6e2da",
        "ink": "#090909",
        "muted": "#565a66",
        "mongoms": "#626b7a",
        "disk": "#d13b52",
        "memory": "#c81932",
        "accent_text": "#c81932",
    },
}


def _attr_esc(val: str) -> str:
    return xml_escape(val, {'"': "&quot;"})


class BenchValidationError(ValueError):
    """Raised when benchmark JSON, provenance, computed stats, SVGs, or docs fail validation."""


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _reject_json_constant(const: str) -> Any:
    raise BenchValidationError(f"Non-standard JSON constant not allowed: {const}")


def _loads_strict_json(raw_text: str) -> Any:
    return json.loads(raw_text, parse_constant=_reject_json_constant)


def _is_exact_int(val: Any) -> bool:
    return type(val) is int


def _is_exact_number(val: Any) -> bool:
    if type(val) is int:
        return True
    if type(val) is float:
        return math.isfinite(val)
    return False


def _require_dict(val: Any, label: str) -> dict[str, Any]:
    if not isinstance(val, dict):
        raise BenchValidationError(f"{label} must be a JSON object")
    return val


def _require_nonempty_str(obj: dict[str, Any], key: str, label: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise BenchValidationError(f"{label}.{key} must be a non-empty string")
    return val


def _require_safe_metadata_str(obj: dict[str, Any], key: str, label: str) -> str:
    val = _require_nonempty_str(obj, key, label)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
        raise BenchValidationError(f"{label}.{key} must be a single-line string without control characters, got {val!r}")
    if any(bad in val for bad in ("<!--", "-->", "<", ">", "|", "`", "*", "[", "]", "~")):
        raise BenchValidationError(f"{label}.{key} contains forbidden Markdown/HTML characters, got {val!r}")
    return val


def _extract_tarball_platform(data: dict[str, Any]) -> str:
    prov = data["provenance"]
    pkg = data["system"]["bloodb_packaging"]
    prefix = f"bloodb-v{prov['bloodb_version']}-"
    tarball_name = str(pkg["release_tarball_name"])
    if tarball_name.startswith(prefix) and tarball_name.endswith(".tar.gz"):
        plat = tarball_name[len(prefix):-len(".tar.gz")]
        if plat in SUPPORTED_BENCH_PLATFORMS:
            return plat
    raise BenchValidationError(
        f"Cannot derive supported platform from release_tarball_name={tarball_name!r} "
        f"(expected prefix {prefix!r} and platform in {list(SUPPORTED_BENCH_PLATFORMS)})"
    )


def _require_semver(obj: dict[str, Any], key: str, label: str) -> str:
    val = _require_nonempty_str(obj, key, label)
    if not _SEMVER_RE.fullmatch(val):
        raise BenchValidationError(f"{label}.{key} must be a valid semver string, got {val!r}")
    return val


def _require_pos_int(obj: dict[str, Any], key: str, label: str) -> int:
    val = obj.get(key)
    if not _is_exact_int(val) or val <= 0:
        raise BenchValidationError(f"{label}.{key} must be a positive int, got {val!r}")
    return val


def _require_nonneg_int(obj: dict[str, Any], key: str, label: str) -> int:
    val = obj.get(key)
    if not _is_exact_int(val) or val < 0:
        raise BenchValidationError(f"{label}.{key} must be a non-negative int, got {val!r}")
    return val


def _require_pos_num(obj: dict[str, Any], key: str, label: str) -> float:
    val = obj.get(key)
    if not _is_exact_number(val) or float(val) <= 0.0:
        raise BenchValidationError(f"{label}.{key} must be a finite positive number, got {val!r}")
    return float(val)


def _require_nonneg_num(obj: dict[str, Any], key: str, label: str) -> float:
    val = obj.get(key)
    if not _is_exact_number(val) or float(val) < 0.0:
        raise BenchValidationError(f"{label}.{key} must be a finite non-negative number, got {val!r}")
    return float(val)


def read_bloodb_package_version(repo_root: Path) -> str:
    pkg_path = repo_root / "app" / "bloodb" / "package.blood"
    if not pkg_path.is_file():
        raise BenchValidationError(f"Missing package manifest: {pkg_path}")
    matches = _PKG_VERSION_RE.findall(pkg_path.read_text(encoding="utf-8"))
    if len(matches) != 1:
        raise BenchValidationError(f"Expected single version in {pkg_path}, found {matches!r}")
    return matches[0]


def read_blood_toolchain(repo_root: Path) -> str:
    ws_path = repo_root / "workspace.blood"
    if not ws_path.is_file():
        raise BenchValidationError(f"Missing workspace manifest: {ws_path}")
    matches = _TOOLCHAIN_RE.findall(ws_path.read_text(encoding="utf-8"))
    if len(matches) != 1:
        raise BenchValidationError(f"Expected single toolchain in {ws_path}, found {matches!r}")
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


def _validate_repo_relative_path(val: Any, label: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise BenchValidationError(f"{label} must be a non-empty relative POSIX path, got {val!r}")
    if val != val.strip():
        raise BenchValidationError(f"{label} must not have leading/trailing whitespace: {val!r}")
    if val.startswith("/") or val.startswith("\\") or "\\" in val or _WIN_DRIVE_RE.match(val):
        raise BenchValidationError(f"{label} must be a relative POSIX path (no leading slash/drive), got {val!r}")
    if "/home/" in val or "/Users/" in val:
        raise BenchValidationError(f"Leaked machine-specific path in {label}: {val!r}")
    parts = val.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise BenchValidationError(f"{label} contains non-canonical or traversal segment: {val!r}")
    if PurePosixPath(val).as_posix() != val:
        raise BenchValidationError(f"{label} must be canonical relative POSIX path, got {val!r}")
    return val


def _sanitize_repo_path(raw_path: Any, repo_root: Path, label: str) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise BenchValidationError(f"{label} must be a non-empty path, got {raw_path!r}")
    raw = raw_path.strip().replace("\\", "/")
    p = Path(raw)
    if p.is_absolute():
        repo_res = repo_root.resolve()
        rel_str: str | None = None
        try:
            rel_str = p.relative_to(repo_root).as_posix()
        except ValueError:
            try:
                rel_str = p.resolve().relative_to(repo_res).as_posix()
            except ValueError:
                rel_str = None
        if rel_str is None:
            for marker in ("/.cache/mongo_compat/", "/dist/"):
                idx = raw.rfind(marker)
                if idx != -1:
                    rel_str = raw[idx + 1 :]
                    break
        if rel_str is None:
            raise BenchValidationError(
                f"Cannot sanitize {label} path {raw_path!r} into a repo-relative path under {repo_root}"
            )
        raw = rel_str
    return _validate_repo_relative_path(raw, label)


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
    runs: Any,
    summary: Any,
    keys: list[str],
    label: str,
    pairs: int,
) -> dict[str, dict[str, Any]]:
    summary_d = _require_dict(summary, f"{label}.summary")
    if not isinstance(runs, list) or len(runs) != pairs:
        raise BenchValidationError(f"{label}.runs must be a list of {pairs} objects")
    for idx, r in enumerate(runs):
        if not isinstance(r, dict):
            raise BenchValidationError(f"{label}.runs[{idx}] must be a JSON object, got {type(r).__name__}")

    for k in keys:
        stat = _require_dict(summary_d.get(k), f"{label}.summary.{k}")
        vals: list[float] = []
        for idx, r in enumerate(runs):
            raw_v = r.get(k)
            if not _is_exact_number(raw_v) or float(raw_v) <= 0.0:
                raise BenchValidationError(
                    f"{label}.runs[{idx}].{k} must be a finite positive number, got {raw_v!r}"
                )
            vals.append(float(raw_v))
        if len(vals) != pairs:
            raise BenchValidationError(f"{label}.runs has {len(vals)}/{pairs} values for {k}")

        exp_med = statistics.median(vals)
        exp_min = min(vals)
        exp_max = max(vals)
        tol = 1e-1 if k.endswith("_kb") else 1e-2
        for field, exp in (("median", exp_med), ("min", exp_min), ("max", exp_max)):
            got = stat.get(field)
            if not _is_exact_number(got) or float(got) <= 0.0:
                raise BenchValidationError(
                    f"{label}.summary.{k}.{field} must be a finite positive number, got {got!r}"
                )
            if abs(float(got) - exp) > tol:
                raise BenchValidationError(
                    f"{label}.summary.{k}.{field}={got} disagrees with recomputed {exp:.4f} (tol={tol})"
                )
    return summary_d


def _validate_run_ids(runs: list[dict[str, Any]], id_field: str, pairs: int, label: str) -> None:
    ids = [r.get(id_field) for r in runs]
    if not all(_is_exact_int(x) for x in ids):
        raise BenchValidationError(f"{label}.runs '{id_field}' must be exact integers, got {ids!r}")
    if ids != list(range(pairs)):
        raise BenchValidationError(
            f"{label}.runs '{id_field}' must be consecutive unique IDs {list(range(pairs))}, got {ids!r}"
        )


def _validate_component_sums(
    runs: list[dict[str, Any]],
    mid_key: str,
    label: str,
    *,
    has_subprocess: bool,
) -> None:
    tol = 0.02
    for idx, r in enumerate(runs):
        exp_total = float(r["startup_ms"]) + float(r[mid_key]) + float(r["teardown_ms"])
        got_total = float(r["total_ms"])
        if abs(got_total - exp_total) > tol:
            raise BenchValidationError(
                f"{label}.runs[{idx}].total_ms={got_total:.3f} != "
                f"startup_ms+({mid_key})+teardown_ms={exp_total:.3f} (tol={tol})"
            )
        if has_subprocess:
            exp_sub = float(r["subprocess_startup_ms"]) + float(r[mid_key]) + float(r["subprocess_teardown_ms"])
            got_sub = float(r["subprocess_total_ms"])
            if abs(got_sub - exp_sub) > tol:
                raise BenchValidationError(
                    f"{label}.runs[{idx}].subprocess_total_ms={got_sub:.3f} != "
                    f"subprocess_startup_ms+({mid_key})+subprocess_teardown_ms={exp_sub:.3f} (tol={tol})"
                )


def _parse_raw_strace_c_table(raw_text: str, label: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    total_row: dict[str, Any] | None = None
    for line in raw_text.splitlines():
        s = line.strip()
        if not s or s.startswith("% time") or s.startswith("---"):
            continue
        parts = s.split()
        if len(parts) >= 5 and parts[-1] == "total":
            try:
                tot_pct = float(parts[0])
                tot_sec = float(parts[1])
                tot_usecs = float(parts[2])
                tot_calls = int(parts[3])
                tot_errors = int(parts[4]) if len(parts) >= 6 else 0
            except ValueError as exc:
                raise BenchValidationError(f"{label}.raw_strace_c invalid total row: {s!r}") from exc
            if not (
                math.isfinite(tot_pct)
                and tot_pct >= 0.0
                and math.isfinite(tot_sec)
                and tot_sec >= 0.0
                and math.isfinite(tot_usecs)
                and tot_usecs >= 0.0
                and tot_calls >= 0
                and tot_errors >= 0
            ):
                raise BenchValidationError(f"{label}.raw_strace_c non-finite or negative total row: {s!r}")
            total_row = {
                "pct_time": tot_pct,
                "seconds": tot_sec,
                "calls": tot_calls,
            }
            continue
        if len(parts) >= 5 and _STRACE_PCT_RE.fullmatch(parts[0]):
            syscall = parts[-1]
            try:
                pct_time = float(parts[0])
                seconds = float(parts[1])
                usecs_f = float(parts[2])
                calls = int(parts[3])
                errors = int(parts[4]) if len(parts) >= 6 else 0
            except ValueError as exc:
                raise BenchValidationError(f"{label}.raw_strace_c invalid syscall row: {s!r}") from exc
            if not (
                math.isfinite(pct_time)
                and pct_time >= 0.0
                and math.isfinite(seconds)
                and seconds >= 0.0
                and math.isfinite(usecs_f)
                and usecs_f >= 0.0
                and calls >= 0
                and errors >= 0
            ):
                raise BenchValidationError(f"{label}.raw_strace_c non-finite or negative syscall row: {s!r}")
            usecs_per_call = int(usecs_f)
            rows.append(
                {
                    "syscall": syscall,
                    "pct_time": pct_time,
                    "seconds": seconds,
                    "usecs_per_call": usecs_per_call,
                    "calls": calls,
                    "errors": errors,
                }
            )
    if not rows or total_row is None:
        raise BenchValidationError(f"{label}.raw_strace_c missing syscall rows or total summary")
    return rows, total_row


def _validate_profiler_block(prof: Any, label: str, *, expect_in_memory: bool) -> dict[str, Any]:
    p = _require_dict(prof, label)
    if type(p.get("in_memory")) is not bool or p.get("in_memory") is not expect_in_memory:
        raise BenchValidationError(f"{label}.in_memory must be boolean {expect_in_memory!r}")
    if type(p.get("workload_ok")) is not bool or p.get("workload_ok") is not True:
        raise BenchValidationError(f"{label}.workload_ok must be boolean True, got {p.get('workload_ok')!r}")
    _require_pos_num(p, "workload_ms", label)

    rss = _require_dict(p.get("rss"), f"{label}.rss")
    _require_pos_int(rss, "vm_rss_kb", f"{label}.rss")
    _require_pos_int(rss, "vm_hwm_kb", f"{label}.rss")

    raw = _require_nonempty_str(p, "raw_strace_c", label)
    parsed_rows, parsed_total = _parse_raw_strace_c_table(raw, label)
    parsed_by_sys = {r["syscall"]: r for r in parsed_rows}

    st = _require_dict(p.get("strace"), f"{label}.strace")
    st_rows = st.get("rows")
    if not isinstance(st_rows, list) or len(st_rows) != len(parsed_rows):
        raise BenchValidationError(
            f"{label}.strace.rows length ({len(st_rows) if isinstance(st_rows, list) else type(st_rows).__name__}) "
            f"disagrees with raw_strace_c ({len(parsed_rows)})"
        )
    for idx, (got_r, exp_r) in enumerate(zip(st_rows, parsed_rows)):
        rd = _require_dict(got_r, f"{label}.strace.rows[{idx}]")
        if rd.get("syscall") != exp_r["syscall"]:
            raise BenchValidationError(
                f"{label}.strace.rows[{idx}].syscall={rd.get('syscall')!r} != raw_strace_c {exp_r['syscall']!r}"
            )
        for int_k in ("calls", "errors", "usecs_per_call"):
            gv = rd.get(int_k)
            if not _is_exact_int(gv) or gv != exp_r[int_k]:
                raise BenchValidationError(
                    f"{label}.strace.rows[{idx}].{int_k}={gv!r} != raw_strace_c {exp_r[int_k]!r}"
                )
        for num_k in ("pct_time", "seconds"):
            gv = rd.get(num_k)
            if not _is_exact_number(gv) or abs(float(gv) - exp_r[num_k]) > 1e-6:
                raise BenchValidationError(
                    f"{label}.strace.rows[{idx}].{num_k}={gv!r} != raw_strace_c {exp_r[num_k]!r}"
                )

    st_by = _require_dict(st.get("by_syscall"), f"{label}.strace.by_syscall")
    if set(st_by.keys()) != set(parsed_by_sys.keys()):
        raise BenchValidationError(f"{label}.strace.by_syscall keys disagree with raw_strace_c")
    for sname, exp_r in parsed_by_sys.items():
        sd = _require_dict(st_by.get(sname), f"{label}.strace.by_syscall.{sname}")
        if sd.get("syscall") != sname:
            raise BenchValidationError(f"{label}.strace.by_syscall.{sname}.syscall mismatch")
        for int_k in ("calls", "errors", "usecs_per_call"):
            gv = sd.get(int_k)
            if not _is_exact_int(gv) or gv != exp_r[int_k]:
                raise BenchValidationError(
                    f"{label}.strace.by_syscall.{sname}.{int_k}={gv!r} != {exp_r[int_k]!r}"
                )
        for num_k in ("pct_time", "seconds"):
            gv = sd.get(num_k)
            if not _is_exact_number(gv) or abs(float(gv) - exp_r[num_k]) > 1e-6:
                raise BenchValidationError(
                    f"{label}.strace.by_syscall.{sname}.{num_k}={gv!r} != {exp_r[num_k]!r}"
                )

    st_total = _require_dict(st.get("total"), f"{label}.strace.total")
    if not _is_exact_int(st_total.get("calls")) or st_total["calls"] != parsed_total["calls"]:
        raise BenchValidationError(
            f"{label}.strace.total.calls={st_total.get('calls')!r} != raw_strace_c {parsed_total['calls']!r}"
        )
    for num_k in ("pct_time", "seconds"):
        gv = st_total.get(num_k)
        if not _is_exact_number(gv) or abs(float(gv) - parsed_total[num_k]) > 1e-6:
            raise BenchValidationError(
                f"{label}.strace.total.{num_k}={gv!r} != raw_strace_c {parsed_total[num_k]!r}"
            )

    fsync_calls = _require_nonneg_int(st, "fsync_calls", f"{label}.strace")
    fdatasync_calls = _require_nonneg_int(st, "fdatasync_calls", f"{label}.strace")
    fsync_wall_ms = _require_nonneg_num(st, "fsync_wall_ms", f"{label}.strace")
    fdatasync_wall_ms = _require_nonneg_num(st, "fdatasync_wall_ms", f"{label}.strace")
    sync_wall_ms = _require_nonneg_num(st, "sync_wall_ms", f"{label}.strace")

    raw_fsync = parsed_by_sys.get("fsync", {})
    raw_fdatasync = parsed_by_sys.get("fdatasync", {})
    exp_fsync_calls = int(raw_fsync.get("calls", 0))
    exp_fdatasync_calls = int(raw_fdatasync.get("calls", 0))
    exp_fsync_ms = float(raw_fsync.get("seconds", 0.0)) * 1000.0
    exp_fdatasync_ms = float(raw_fdatasync.get("seconds", 0.0)) * 1000.0

    if fsync_calls != exp_fsync_calls:
        raise BenchValidationError(
            f"{label}.strace.fsync_calls={fsync_calls} disagrees with raw_strace_c/by_syscall ({exp_fsync_calls})"
        )
    if fdatasync_calls != exp_fdatasync_calls:
        raise BenchValidationError(
            f"{label}.strace.fdatasync_calls={fdatasync_calls} disagrees with raw_strace_c/by_syscall ({exp_fdatasync_calls})"
        )
    if abs(fsync_wall_ms - exp_fsync_ms) > 0.05:
        raise BenchValidationError(
            f"{label}.strace.fsync_wall_ms={fsync_wall_ms} disagrees with by_syscall.fsync.seconds*1000 ({exp_fsync_ms:.3f})"
        )
    if abs(fdatasync_wall_ms - exp_fdatasync_ms) > 0.05:
        raise BenchValidationError(
            f"{label}.strace.fdatasync_wall_ms={fdatasync_wall_ms} disagrees with by_syscall.fdatasync.seconds*1000 ({exp_fdatasync_ms:.3f})"
        )
    if abs(sync_wall_ms - (fsync_wall_ms + fdatasync_wall_ms)) > 0.05:
        raise BenchValidationError(
            f"{label}.strace.sync_wall_ms={sync_wall_ms} != fsync_wall_ms+fdatasync_wall_ms ({fsync_wall_ms + fdatasync_wall_ms:.3f})"
        )

    if expect_in_memory:
        if (
            fsync_calls != 0
            or fdatasync_calls != 0
            or fsync_wall_ms != 0.0
            or fdatasync_wall_ms != 0.0
            or sync_wall_ms != 0.0
        ):
            raise BenchValidationError(f"{label} must have 0 sync calls/wall time, got {st!r}")
        if "fsync" in st_by or "fdatasync" in st_by or "fsync" in parsed_by_sys or "fdatasync" in parsed_by_sys:
            raise BenchValidationError(f"{label} must not contain fsync or fdatasync rows")
    else:
        if fsync_calls + fdatasync_calls <= 0:
            raise BenchValidationError(f"{label} disk run must record > 0 sync calls")

    return p


def validate_bench_data(data: Any, repo_root: Path, raw_text: str | None = None) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise BenchValidationError("bench_compare.json root must be a JSON object")

    if raw_text is not None and ("/home/" in raw_text or "/Users/" in raw_text or "\\Users\\" in raw_text):
        raise BenchValidationError("bench_compare.json contains leaked /home/ or /Users/ path")
    _scan_no_leaked_paths(data)

    prov = _require_dict(data.get("provenance"), "provenance")
    if prov.get("schema_version") != "1.0.0":
        raise BenchValidationError(f"Invalid provenance.schema_version: {prov.get('schema_version')!r}")

    measured_version = _require_semver(prov, "bloodb_version", "provenance")
    _require_semver(prov, "blood_toolchain", "provenance")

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
        "os",
        "cpu_model",
        "kernel",
        "mongo_version",
        "build_mode",
        "reproduction_command",
    ):
        _require_safe_metadata_str(prov, req_str, "provenance")

    prov_nproc = _require_pos_int(prov, "nproc", "provenance")
    pairs = prov.get("pairs")
    if not _is_exact_int(pairs) or pairs < 5:
        raise BenchValidationError(f"provenance.pairs must be int >= 5, got {pairs!r}")
    if not _is_exact_int(data.get("pairs")) or data.get("pairs") != pairs:
        raise BenchValidationError(f"top-level pairs={data.get('pairs')!r} != provenance.pairs={pairs!r}")

    dur = _require_dict(prov.get("durability_modes"), "provenance.durability_modes")
    req_dur_keys = {"bloodb_memory", "bloodb_disk", "mongoms_default", "mongoms_j_true"}
    if not req_dur_keys.issubset(dur.keys()):
        raise BenchValidationError(
            f"provenance.durability_modes missing required keys {sorted(req_dur_keys)}"
        )
    for dk in req_dur_keys:
        _require_safe_metadata_str(dur, dk, "provenance.durability_modes")

    sys_info = _require_dict(data.get("system"), "system")
    _validate_repo_relative_path(sys_info.get("bloodb_bin"), "system.bloodb_bin")
    _validate_repo_relative_path(sys_info.get("mongod_bin"), "system.mongod_bin")

    # Cross-check duplicated provenance vs system fields
    if sys_info.get("mongo_version") != prov["mongo_version"]:
        raise BenchValidationError(
            f"system.mongo_version={sys_info.get('mongo_version')!r} != provenance.mongo_version={prov['mongo_version']!r}"
        )
    if not _is_exact_int(sys_info.get("nproc")) or sys_info.get("nproc") != prov_nproc:
        raise BenchValidationError(
            f"system.nproc={sys_info.get('nproc')!r} != provenance.nproc={prov_nproc!r}"
        )
    if sys_info.get("cpu_model") != prov["cpu_model"]:
        raise BenchValidationError(
            f"system.cpu_model={sys_info.get('cpu_model')!r} != provenance.cpu_model={prov['cpu_model']!r}"
        )
    if sys_info.get("kernel") != prov["kernel"]:
        raise BenchValidationError(
            f"system.kernel={sys_info.get('kernel')!r} != provenance.kernel={prov['kernel']!r}"
        )
    loadavg = sys_info.get("loadavg_1_5_15")
    if (
        not isinstance(loadavg, list)
        or len(loadavg) != 3
        or not all(_is_exact_number(v) and float(v) >= 0.0 for v in loadavg)
    ):
        raise BenchValidationError(
            f"system.loadavg_1_5_15 must be a list of 3 finite non-negative numbers, got {loadavg!r}"
        )

    pkg = _require_dict(sys_info.get("bloodb_packaging"), "system.bloodb_packaging")
    pkg_ver = _require_semver(pkg, "version", "system.bloodb_packaging")
    if pkg_ver != measured_version:
        raise BenchValidationError(
            f"system.bloodb_packaging.version={pkg_ver!r} != provenance.bloodb_version={measured_version!r}"
        )
    _validate_repo_relative_path(pkg.get("portable_binary"), "system.bloodb_packaging.portable_binary")
    tarball_name = _require_nonempty_str(pkg, "release_tarball_name", "system.bloodb_packaging")
    expected_tarballs = {f"bloodb-v{measured_version}-{plat}.tar.gz" for plat in SUPPORTED_BENCH_PLATFORMS}
    if tarball_name not in expected_tarballs:
        raise BenchValidationError(
            f"system.bloodb_packaging.release_tarball_name={tarball_name!r} "
            f"must be one of {sorted(expected_tarballs)}"
        )
    sha = _require_nonempty_str(pkg, "release_tarball_sha256", "system.bloodb_packaging")
    if not _SHA256_64_RE.fullmatch(sha):
        raise BenchValidationError(f"system.bloodb_packaging.release_tarball_sha256 must be 64-hex sha256, got {sha!r}")

    npm_deps = pkg.get("npm_dependencies_count")
    if not _is_exact_int(npm_deps) or npm_deps != 0:
        raise BenchValidationError(
            f"system.bloodb_packaging.npm_dependencies_count must be exact int 0, got {npm_deps!r}"
        )

    for num_k in (
        "bloodb_size_bytes",
        "mongod_size_bytes",
        "mongoms_extracted_cache_bytes",
        "mongoms_node_modules_bytes",
        "mongoms_node_modules_packages",
        "node_modules_bytes",
    ):
        _require_pos_int(sys_info, num_k, "system")
    for pkg_num_k in (
        "portable_binary_bytes",
        "release_tarball_bytes",
        "npm_pack_tgz_bytes",
        "npm_unpacked_bytes",
    ):
        _require_pos_int(pkg, pkg_num_k, "system.bloodb_packaging")

    # Bench 1
    b1 = _require_dict(data.get("bench1"), "bench1")
    b1_runs = _require_dict(b1.get("runs"), "bench1.runs")
    b1_sum_raw = _require_dict(b1.get("summary"), "bench1.summary")
    b1_specs = {
        "mongoms": ["startup_ms", "subprocess_startup_ms", "ping_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"],
        "bloodb_disk": ["startup_ms", "ping_ms", "teardown_ms", "total_ms"],
        "bloodb_memory": ["startup_ms", "ping_ms", "teardown_ms", "total_ms"],
    }
    b1_sum: dict[str, dict[str, Any]] = {}
    for target, keys in b1_specs.items():
        truns = b1_runs.get(target)
        b1_sum[target] = _verify_summary_block(truns, b1_sum_raw.get(target), keys, f"bench1.{target}", pairs)
        _validate_run_ids(truns, "triplet", pairs, f"bench1.{target}")
        _validate_component_sums(truns, "ping_ms", f"bench1.{target}", has_subprocess=("subprocess_total_ms" in keys))

    # Bench 2
    b2 = _require_dict(data.get("bench2"), "bench2")
    b2_runs = _require_dict(b2.get("runs"), "bench2.runs")
    b2_sum_raw = _require_dict(b2.get("summary"), "bench2.summary")
    b2_specs = {
        "mongoms_default": ["startup_ms", "subprocess_startup_ms", "workload_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"],
        "mongoms_j_true": ["startup_ms", "subprocess_startup_ms", "workload_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"],
        "bloodb_disk": ["startup_ms", "workload_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"],
        "bloodb_memory": ["startup_ms", "workload_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"],
    }
    b2_sum: dict[str, dict[str, Any]] = {}
    for target, keys in b2_specs.items():
        truns = b2_runs.get(target)
        b2_sum[target] = _verify_summary_block(truns, b2_sum_raw.get(target), keys, f"bench2.{target}", pairs)
        _validate_run_ids(truns, "quad", pairs, f"bench2.{target}")
        _validate_component_sums(truns, "workload_ms", f"bench2.{target}", has_subprocess=("subprocess_total_ms" in keys))
        for idx, run in enumerate(truns):
            errs = run.get("errors")
            if not _is_exact_int(errs) or errs != 0:
                raise BenchValidationError(f"bench2.runs.{target}[{idx}].errors={errs!r} != exact int 0")
            ops = run.get("ops_total")
            if not _is_exact_int(ops) or ops != 140:
                raise BenchValidationError(f"bench2.runs.{target}[{idx}].ops_total={ops!r} != exact int 140")
            wcmds = run.get("write_cmds")
            if not _is_exact_int(wcmds) or wcmds <= 0:
                raise BenchValidationError(f"bench2.runs.{target}[{idx}].write_cmds={wcmds!r} must be positive int")
            vfc = run.get("verified_final_counts")
            if not isinstance(vfc, list) or len(vfc) != 5 or not all(_is_exact_int(x) and x == 12 for x in vfc):
                raise BenchValidationError(f"bench2.runs.{target}[{idx}].verified_final_counts={vfc!r}")

    # Bench 3
    b3 = _require_dict(data.get("bench3"), "bench3")
    b3_runs = _require_dict(b3.get("runs"), "bench3.runs")
    b3_sum_raw = _require_dict(b3.get("summary"), "bench3.summary")
    b3_specs = {
        "mongoms": ["startup_ms", "subprocess_startup_ms", "mongoose_suite_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms", "vm_hwm_kb", "vm_rss_kb"],
        "bloodb_disk": ["startup_ms", "mongoose_suite_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"],
        "bloodb_memory": ["startup_ms", "mongoose_suite_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"],
    }
    b3_sum: dict[str, dict[str, Any]] = {}
    for target, keys in b3_specs.items():
        truns = b3_runs.get(target)
        b3_sum[target] = _verify_summary_block(truns, b3_sum_raw.get(target), keys, f"bench3.{target}", pairs)
        _validate_run_ids(truns, "triplet", pairs, f"bench3.{target}")
        _validate_component_sums(truns, "mongoose_suite_ms", f"bench3.{target}", has_subprocess=("subprocess_total_ms" in keys))
        for idx, run in enumerate(truns):
            cc = run.get("cases_count")
            po = run.get("parity_ok")
            eo = run.get("error_parity_ok")
            if (
                not _is_exact_int(cc)
                or cc != 13
                or not _is_exact_int(po)
                or po != 12
                or not _is_exact_int(eo)
                or eo != 1
            ):
                raise BenchValidationError(
                    f"bench3.runs.{target}[{idx}] case verification mismatch: "
                    f"cases={cc!r}, parity={po!r}, error_parity={eo!r}"
                )

    # Verdicts consistency (nested)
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

    # Top-level verdict* and speedup_* reconciliation
    expected_top_verdicts = {
        "verdict": expected_b2_v["disk_total_vs_mongoms_j_true"],
        "verdict_vs_mongoms_default": expected_b2_v["disk_total_vs_mongoms_default"],
        "verdict_vs_mongoms_j_true": expected_b2_v["disk_total_vs_mongoms_j_true"],
        "verdict_memory_vs_mongoms_default": expected_b2_v["memory_total_vs_mongoms_default"],
    }
    for vk, exp_vv in expected_top_verdicts.items():
        if data.get(vk) != exp_vv:
            raise BenchValidationError(f"top-level {vk}={data.get(vk)!r} != {exp_vv!r}")

    expected_speedups = {
        "speedup_bench1_x": round(float(b1_sum["mongoms"]["total_ms"]["median"]) / float(b1_sum["bloodb_disk"]["total_ms"]["median"]), 2),
        "speedup_bench1_memory_x": round(float(b1_sum["mongoms"]["total_ms"]["median"]) / float(b1_sum["bloodb_memory"]["total_ms"]["median"]), 2),
        "speedup_bench2_vs_default_x": round(float(b2_sum["mongoms_default"]["total_ms"]["median"]) / float(b2_sum["bloodb_disk"]["total_ms"]["median"]), 2),
        "speedup_bench2_vs_j_true_x": round(float(b2_sum["mongoms_j_true"]["total_ms"]["median"]) / float(b2_sum["bloodb_disk"]["total_ms"]["median"]), 2),
        "speedup_bench2_memory_vs_default_x": round(float(b2_sum["mongoms_default"]["total_ms"]["median"]) / float(b2_sum["bloodb_memory"]["total_ms"]["median"]), 2),
        "speedup_bench2_memory_vs_j_true_x": round(float(b2_sum["mongoms_j_true"]["total_ms"]["median"]) / float(b2_sum["bloodb_memory"]["total_ms"]["median"]), 2),
        "speedup_bench2_memory_workload_vs_default_x": round(float(b2_sum["mongoms_default"]["workload_ms"]["median"]) / float(b2_sum["bloodb_memory"]["workload_ms"]["median"]), 2),
        "speedup_bench3_disk_vs_mongoms_x": round(float(b3_sum["mongoms"]["total_ms"]["median"]) / float(b3_sum["bloodb_disk"]["total_ms"]["median"]), 2),
        "speedup_bench3_memory_vs_mongoms_x": round(float(b3_sum["mongoms"]["total_ms"]["median"]) / float(b3_sum["bloodb_memory"]["total_ms"]["median"]), 2),
    }
    for sk, exp_sv in expected_speedups.items():
        got_sv = data.get(sk)
        if not _is_exact_number(got_sv) or float(got_sv) <= 0.0:
            raise BenchValidationError(f"top-level {sk} must be finite positive number, got {got_sv!r}")
        if abs(float(got_sv) - exp_sv) > 1e-6:
            raise BenchValidationError(f"top-level {sk}={got_sv!r} != recomputed {exp_sv!r}")

    # Profilers & primary_limiter consistency
    p_disk = _validate_profiler_block(data.get("profiler_strace"), "profiler_strace", expect_in_memory=False)
    _validate_profiler_block(data.get("profiler_strace_memory"), "profiler_strace_memory", expect_in_memory=True)

    d_st = p_disk["strace"]
    d_sync_calls = int(d_st["fsync_calls"]) + int(d_st["fdatasync_calls"])
    primary_limiter = _require_nonempty_str(data, "primary_limiter", "root")
    if (
        "disk:" not in primary_limiter
        or "in-memory:" not in primary_limiter
        or f"{d_sync_calls} sync calls" not in primary_limiter
        or f"{float(d_st['sync_wall_ms']):.2f} ms" not in primary_limiter
        or "0 sync calls" not in primary_limiter
    ):
        raise BenchValidationError(
            "primary_limiter inconsistent with profiler_strace sync counts/wall time or missing 0 sync calls note"
        )

    return data


def _short_cpu_label(cpu_model: str) -> str:
    if "8581C" in cpu_model.upper():
        return "Xeon 8581C"
    return cpu_model


def _nice_axis(max_val: float, min_axis_max: float) -> tuple[float, list[int]]:
    target = max(max_val, min_axis_max)
    raw_step = target / 4.0
    exp = math.floor(math.log10(max(raw_step, 1e-9)))
    mag = 10.0 ** exp
    norm = raw_step / mag
    nice = 10.0 * mag
    for mult in (1.0, 2.0, 2.5, 5.0, 10.0):
        if norm <= mult + 1e-12:
            nice = mult * mag
            break
    step = max(1, int(round(nice)))
    top = int(math.ceil(target / step) * step)
    if top < target:
        top += step
    ticks = list(range(0, top + 1, step))
    return float(top), ticks


def _svg_bar_row(
    parts: list[str],
    *,
    y: int,
    label: str,
    value_label: str,
    ratio_label: str | None,
    bar_x: int,
    max_bar_w: int,
    value_x: int,
    frac: float,
    bar_color: str,
    track_color: str,
    ink_color: str,
    muted_color: str,
    accent_color: str,
    bold_value: bool = False,
    value_font_size: str = "10.5",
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
    fw = ' font-weight="700"' if bold_value else ' font-weight="500"'
    if ratio_label:
        parts.append(
            f'    <text x="{value_x}" y="{text_y}" font-size="{value_font_size}"{fw} fill="{ink_color}">'
            f'{xml_escape(value_label)} <tspan fill="{accent_color}" font-weight="700">· {xml_escape(ratio_label)}</tspan></text>'
        )
    else:
        parts.append(
            f'    <text x="{value_x}" y="{text_y}" font-size="{value_font_size}"{fw} fill="{muted_color}">'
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

    max_val = max(b1_m, b1_d, b1_mem, b2_jt, b2_def, b2_d, b2_mem, b3_m, b3_d, b3_mem)
    axis_max, ticks = _nice_axis(max_val, 900.0)
    bar_x = 240
    max_bar_w = 340
    value_x = bar_x + max_bar_w + 12
    font = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

    mongo_ver = prov["mongo_version"]
    blood_tc = prov["blood_toolchain"]
    subtitle = (
        f"BlooDB v{prov['bloodb_version']} (Blood {blood_tc}) vs mongodb-memory-server "
        f"(mongod {mongo_ver}) · Median of {prov['pairs']} runs"
    )
    chart_title = "BlooDB vs mongodb-memory-server Test Suite Speed"
    chart_desc = (
        f"Median of {prov['pairs']} interleaved runs comparing BlooDB v{prov['bloodb_version']} (Blood {blood_tc}) "
        f"against mongodb-memory-server (mongod {mongo_ver}). "
        f"Startup + Ping + Stop: mongod {b1_m:.1f} ms, BlooDB disk {b1_d:.1f} ms ({b1_m / b1_d:.1f}×), "
        f"BlooDB --in-memory {b1_mem:.1f} ms ({b1_m / b1_mem:.1f}×). "
        f"140-op Wire CRUD Total: mongod j:true {b2_jt:.1f} ms, mongod j:false {b2_def:.1f} ms, "
        f"BlooDB disk {b2_d:.1f} ms ({b2_jt / b2_d:.1f}× vs j:true, {b2_def / b2_d:.1f}× vs j:false), "
        f"BlooDB --in-memory {b2_mem:.1f} ms ({b2_def / b2_mem:.1f}× vs j:false). "
        f"Mongoose v9 Suite (13 cases): mongod {b3_m:.1f} ms, BlooDB disk {b3_d:.1f} ms ({b3_m / b3_d:.1f}×), "
        f"BlooDB --in-memory {b3_mem:.1f} ms ({b3_m / b3_mem:.1f}×)."
    )
    parts: list[str] = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 840 350" width="840" height="350" role="img" aria-labelledby="bench-lifecycle-title bench-lifecycle-desc">',
        f'  <title id="bench-lifecycle-title">{xml_escape(chart_title)}</title>',
        f'  <desc id="bench-lifecycle-desc">{xml_escape(chart_desc)}</desc>',
        f'  <rect x="0.5" y="0.5" width="839" height="349" rx="12" fill="{c["bg"]}" stroke="{c["border"]}"/>',
        f'  <g font-family="{font}">',
        f'    <text x="24" y="28" font-size="16" font-weight="700" fill="{c["ink"]}">Test Suite Speed (ms, lower is better)</text>',
        f'    <text x="24" y="47" font-size="11.5" fill="{c["muted"]}">{xml_escape(subtitle)}</text>',
        # Legend
        f'    <rect x="24" y="57" width="10" height="10" rx="2" fill="{c["mongoms"]}"/>',
        f'    <text x="39" y="66" font-size="11" fill="{c["muted"]}">mongodb-memory-server</text>',
        f'    <rect x="200" y="57" width="10" height="10" rx="2" fill="{c["disk"]}"/>',
        f'    <text x="215" y="66" font-size="11" fill="{c["muted"]}">BlooDB disk (SyncMode.Stable)</text>',
        f'    <rect x="415" y="57" width="10" height="10" rx="2" fill="{c["memory"]}"/>',
        f'    <text x="430" y="66" font-size="11" fill="{c["ink"]}" font-weight="600">BlooDB --in-memory (MemFs)</text>',
        # Plot Panel
        f'    <rect x="20" y="76" width="800" height="244" rx="8" fill="{c["panel"]}"/>',
    ]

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
        parts, y=101, label=f"mongod {mongo_ver}", value_label=f"{b1_m:.1f} ms", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b1_m / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=117, label="BlooDB disk", value_label=f"{b1_d:.1f} ms", ratio_label=f"{b1_m / b1_d:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b1_d / axis_max,
        bar_color=c["disk"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )
    _svg_bar_row(
        parts, y=133, label="BlooDB --in-memory", value_label=f"{b1_mem:.1f} ms", ratio_label=f"{b1_m / b1_mem:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b1_mem / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    parts.append(f'    <line x1="34" y1="151" x2="806" y2="151" stroke="{c["divider"]}" stroke-width="1"/>')

    # Group 2 (Row 1 = j:true, Row 2 = j:false; ratios match row order)
    parts.append(f'    <text x="34" y="165" font-size="11.5" font-weight="700" fill="{c["ink"]}">140-op Wire CRUD Total</text>')
    _svg_bar_row(
        parts, y=172, label=f"mongod {mongo_ver} (j:true)", value_label=f"{b2_jt:.1f} ms", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b2_jt / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=188, label=f"mongod {mongo_ver} (j:false)", value_label=f"{b2_def:.1f} ms", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b2_def / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=204, label="BlooDB disk (SyncMode.Stable)", value_label=f"{b2_d:.1f} ms",
        ratio_label=f"{b2_jt / b2_d:.1f}× vs j:true · {b2_def / b2_d:.1f}× vs j:false",
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b2_d / axis_max,
        bar_color=c["disk"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True, value_font_size="10",
    )
    _svg_bar_row(
        parts, y=220, label="BlooDB --in-memory", value_label=f"{b2_mem:.1f} ms",
        ratio_label=f"{b2_def / b2_mem:.1f}× vs j:false",
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b2_mem / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    parts.append(f'    <line x1="34" y1="238" x2="806" y2="238" stroke="{c["divider"]}" stroke-width="1"/>')

    # Group 3
    parts.append(f'    <text x="34" y="252" font-size="11.5" font-weight="700" fill="{c["ink"]}">Mongoose v9 Suite (13 cases)</text>')
    _svg_bar_row(
        parts, y=259, label=f"mongod {mongo_ver}", value_label=f"{b3_m:.1f} ms", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b3_m / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=275, label="BlooDB disk", value_label=f"{b3_d:.1f} ms", ratio_label=f"{b3_m / b3_d:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b3_d / axis_max,
        bar_color=c["disk"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )
    _svg_bar_row(
        parts, y=291, label="BlooDB --in-memory", value_label=f"{b3_mem:.1f} ms", ratio_label=f"{b3_m / b3_mem:.1f}×",
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=b3_mem / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    tarball_plat = _extract_tarball_platform(data)
    footer = (
        f"{prov['os']} ({tarball_plat}) · {prov['nproc']} vCPU {_short_cpu_label(prov['cpu_model'])} · "
        "Bench 1-3: native dist/bloodb · Source: benchmarks/results/bench_compare.json"
    )
    parts.append(f'    <text x="24" y="337" font-size="10" fill="{c["muted"]}">{xml_escape(footer)}</text>')
    parts.append("  </g>")
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _fmt_footprint_ratio(
    baseline_val: float,
    bloodb_val: float,
    *,
    less_word: str = "less",
    more_word: str = "more",
) -> str:
    """Format baseline/bloodb memory or size ratio without ever emitting `~0× less`."""
    if baseline_val <= 0 or bloodb_val <= 0:
        raise BenchValidationError(
            f"Footprint ratio inputs must be positive, got baseline={baseline_val!r}, bloodb={bloodb_val!r}"
        )
    ratio = baseline_val / bloodb_val
    if abs(ratio - 1.0) < 0.005:
        return "~1× (equal)"
    if ratio > 1.0:
        if ratio >= 10.0:
            return f"~{round(ratio)}× {less_word}"
        return f"{ratio:.1f}× {less_word}"
    inv = bloodb_val / baseline_val
    if inv >= 10.0:
        return f"~{round(inv)}× {more_word}"
    return f"{inv:.1f}× {more_word}"


def render_footprint_svg(data: dict[str, Any], theme: str) -> str:
    if theme not in THEMES:
        raise ValueError(f"Unknown theme: {theme}")
    c = THEMES[theme]
    prov = data["provenance"]
    sys_info = data["system"]
    pkg = sys_info["bloodb_packaging"]
    b3 = data["bench3"]["summary"]

    rss_m_kib = float(b3["mongoms"]["vm_hwm_kb"]["median"])
    rss_d_kib = float(b3["bloodb_disk"]["vm_hwm_kb"]["median"])
    rss_mem_kib = float(b3["bloodb_memory"]["vm_hwm_kb"]["median"])
    rss_m_mib = rss_m_kib / 1024.0
    rss_d_mib = rss_d_kib / 1024.0
    rss_mem_mib = rss_mem_kib / 1024.0
    rss_identical = abs(rss_d_kib - rss_mem_kib) < 1e-6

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

    max_mib = max(rss_m_mib, rss_d_mib, rss_mem_mib, bin_m_mib, bin_b_mib, npm_m_mib, npm_b_mib)
    axis_max, ticks = _nice_axis(max_mib, 200.0)

    bar_x = 268
    max_bar_w = 380
    value_x = bar_x + max_bar_w + 12
    font = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

    mongo_ver = prov["mongo_version"]
    blood_tc = prov["blood_toolchain"]
    subtitle = (
        f"Peak RSS, Binary Size & npm Footprint · "
        f"BlooDB v{prov['bloodb_version']} (Blood {blood_tc}) vs mongodb-memory-server"
    )
    legend_mongoms = f"mongodb-memory-server (mongod {mongo_ver})"
    legend_bloodb = f"BlooDB v{prov['bloodb_version']}" if rss_identical else f"BlooDB v{prov['bloodb_version']} (--in-memory)"

    extra_y = 0 if rss_identical else 15
    svg_h = 270 + extra_y
    panel_h = 168 + extra_y
    grid_y2 = 229 + extra_y
    tick_y = 240 + extra_y
    footer_y = 259 + extra_y

    rss_mem_ratio = _fmt_footprint_ratio(rss_m_kib, rss_mem_kib, less_word="less", more_word="more")
    bin_ratio = _fmt_footprint_ratio(bin_m_bytes, bin_b_bytes, less_word="smaller", more_word="larger")
    npm_ratio = _fmt_footprint_ratio(npm_m_bytes, npm_b_bytes, less_word="smaller", more_word="larger")
    if rss_identical:
        rss_desc = f"Peak RSS (Mongoose Suite): mongod {rss_m_mib:.1f} MiB, BlooDB {rss_mem_mib:.1f} MiB ({rss_mem_ratio})."
    else:
        rss_d_ratio = _fmt_footprint_ratio(rss_m_kib, rss_d_kib, less_word="less", more_word="more")
        rss_desc = (
            f"Peak RSS (Mongoose Suite): mongod {rss_m_mib:.1f} MiB, "
            f"BlooDB disk {rss_d_mib:.1f} MiB ({rss_d_ratio}), "
            f"BlooDB --in-memory {rss_mem_mib:.1f} MiB ({rss_mem_ratio})."
        )
    fp_title = "BlooDB vs mongodb-memory-server Memory and Distribution Footprint"
    fp_desc = (
        f"BlooDB v{prov['bloodb_version']} (Blood {blood_tc}) vs mongodb-memory-server (mongod {mongo_ver}). "
        f"{rss_desc} "
        f"Binary Size (Uncompressed): mongod {bin_m_mib:.1f} MiB, BlooDB portable {bin_b_mib:.1f} MiB ({bin_ratio}). "
        f"npm Package + Deps: mongodb-memory-server {npm_m_mib:.1f} MiB ({npm_m_pkgs} pkgs), "
        f"@bloodb/bloodb {npm_b_kib:.1f} KiB (0 deps, {npm_ratio})."
    )
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 840 {svg_h}" width="840" height="{svg_h}" role="img" aria-labelledby="bench-footprint-title bench-footprint-desc">',
        f'  <title id="bench-footprint-title">{xml_escape(fp_title)}</title>',
        f'  <desc id="bench-footprint-desc">{xml_escape(fp_desc)}</desc>',
        f'  <rect x="0.5" y="0.5" width="839" height="{svg_h - 1}" rx="12" fill="{c["bg"]}" stroke="{c["border"]}"/>',
        f'  <g font-family="{font}">',
        f'    <text x="24" y="28" font-size="16" font-weight="700" fill="{c["ink"]}">Memory &amp; Distribution Footprint (lower is better)</text>',
        f'    <text x="24" y="47" font-size="11.5" fill="{c["muted"]}">{xml_escape(subtitle)}</text>',
        # Legend (generous spacing for DejaVu Sans metrics)
        f'    <rect x="24" y="57" width="10" height="10" rx="2" fill="{c["mongoms"]}"/>',
        f'    <text x="39" y="66" font-size="11" fill="{c["muted"]}">{xml_escape(legend_mongoms)}</text>',
        f'    <rect x="320" y="57" width="10" height="10" rx="2" fill="{c["memory"]}"/>',
        f'    <text x="335" y="66" font-size="11" fill="{c["ink"]}" font-weight="600">{xml_escape(legend_bloodb)}</text>',
    ]
    if not rss_identical:
        parts.extend([
            f'    <rect x="540" y="57" width="10" height="10" rx="2" fill="{c["disk"]}"/>',
            f'    <text x="555" y="66" font-size="11" fill="{c["muted"]}">{xml_escape(f"BlooDB v{prov["bloodb_version"]} (disk)")}</text>',
        ])
    parts.append(
        f'    <rect x="20" y="76" width="800" height="{panel_h}" rx="8" fill="{c["panel"]}"/>'
    )

    for tk in ticks:
        gx = bar_x + round(max_bar_w * (tk / axis_max), 1)
        parts.append(
            f'    <line x1="{gx}" y1="84" x2="{gx}" y2="{grid_y2}" stroke="{c["grid"]}" stroke-width="1" stroke-dasharray="2,3"/>'
        )
        parts.append(
            f'    <text x="{gx}" y="{tick_y}" font-size="9.5" text-anchor="middle" fill="{c["muted"]}">{tk} MiB</text>'
        )

    # Group 1: Peak RSS (left headers fit cleanly at x <= 220, well left of bar_x=268)
    parts.append(f'    <text x="34" y="92" font-size="11.5" font-weight="700" fill="{c["ink"]}">Peak RSS (Mongoose Suite)</text>')
    _svg_bar_row(
        parts, y=98, label=f"mongod {mongo_ver}", value_label=f"{rss_m_mib:.1f} MiB", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=rss_m_mib / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    if rss_identical:
        _svg_bar_row(
            parts, y=113, label="BlooDB (--in-memory / disk)", value_label=f"{rss_mem_mib:.1f} MiB",
            ratio_label=_fmt_footprint_ratio(rss_m_kib, rss_mem_kib, less_word="less", more_word="more"),
            bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=rss_mem_mib / axis_max,
            bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
            bold_value=True,
        )
    else:
        _svg_bar_row(
            parts, y=113, label="BlooDB (disk)", value_label=f"{rss_d_mib:.1f} MiB",
            ratio_label=_fmt_footprint_ratio(rss_m_kib, rss_d_kib, less_word="less", more_word="more"),
            bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=rss_d_mib / axis_max,
            bar_color=c["disk"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
            bold_value=True,
        )
        _svg_bar_row(
            parts, y=128, label="BlooDB (--in-memory)", value_label=f"{rss_mem_mib:.1f} MiB",
            ratio_label=_fmt_footprint_ratio(rss_m_kib, rss_mem_kib, less_word="less", more_word="more"),
            bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=rss_mem_mib / axis_max,
            bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
            bold_value=True,
        )

    parts.append(f'    <line x1="34" y1="{130 + extra_y}" x2="806" y2="{130 + extra_y}" stroke="{c["divider"]}" stroke-width="1"/>')

    # Group 2: Binary Size
    parts.append(f'    <text x="34" y="{143 + extra_y}" font-size="11.5" font-weight="700" fill="{c["ink"]}">Binary Size (Uncompressed)</text>')
    _svg_bar_row(
        parts, y=149 + extra_y, label=f"mongod {mongo_ver}", value_label=f"{bin_m_mib:.1f} MiB", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=bin_m_mib / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=164 + extra_y, label="BlooDB portable (npm)", value_label=f"{bin_b_mib:.1f} MiB",
        ratio_label=_fmt_footprint_ratio(bin_m_bytes, bin_b_bytes, less_word="smaller", more_word="larger"),
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=bin_b_mib / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    parts.append(f'    <line x1="34" y1="{181 + extra_y}" x2="806" y2="{181 + extra_y}" stroke="{c["divider"]}" stroke-width="1"/>')

    # Group 3: npm Package + Deps
    parts.append(f'    <text x="34" y="{194 + extra_y}" font-size="11.5" font-weight="700" fill="{c["ink"]}">npm Package + Deps</text>')
    _svg_bar_row(
        parts, y=200 + extra_y, label=f"mongodb-memory-server ({npm_m_pkgs} pkgs)", value_label=f"{npm_m_mib:.1f} MiB", ratio_label=None,
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=npm_m_mib / axis_max,
        bar_color=c["mongoms"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
    )
    _svg_bar_row(
        parts, y=215 + extra_y, label="@bloodb/bloodb (0 deps)", value_label=f"{npm_b_kib:.1f} KiB",
        ratio_label=_fmt_footprint_ratio(npm_m_bytes, npm_b_bytes, less_word="smaller", more_word="larger"),
        bar_x=bar_x, max_bar_w=max_bar_w, value_x=value_x, frac=npm_b_mib / axis_max,
        bar_color=c["memory"], track_color=c["track"], ink_color=c["ink"], muted_color=c["muted"], accent_color=c["accent_text"],
        bold_value=True,
    )

    tarball_plat = _extract_tarball_platform(data)
    footer = (
        f"Compressed {tarball_plat} release archive: {tarball_mib:.2f} MiB · "
        f"Blood {prov['blood_toolchain']} · Zero runtime deps · Source: benchmarks/results/bench_compare.json"
    )
    parts.append(f'    <text x="24" y="{footer_y}" font-size="10" fill="{c["muted"]}">{xml_escape(footer)}</text>')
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


def _verdict_phrase(verdict: str) -> str:
    if verdict == "faster":
        return "faster than"
    if verdict == "slower":
        return "slower than"
    if verdict == "no measurable difference":
        return "overlapping in min–max range with"
    return "inconclusive vs"


def _lifecycle_img_alt(data: dict[str, Any]) -> str:
    prov = data["provenance"]
    b1s = data["bench1"]["summary"]
    b2s = data["bench2"]["summary"]
    b3s = data["bench3"]["summary"]
    b1_m = float(b1s["mongoms"]["total_ms"]["median"])
    b1_d = float(b1s["bloodb_disk"]["total_ms"]["median"])
    b1_mem = float(b1s["bloodb_memory"]["total_ms"]["median"])
    b2_def = float(b2s["mongoms_default"]["total_ms"]["median"])
    b2_mem = float(b2s["bloodb_memory"]["total_ms"]["median"])
    b3_m = float(b3s["mongoms"]["total_ms"]["median"])
    b3_mem = float(b3s["bloodb_memory"]["total_ms"]["median"])
    return (
        f"BlooDB v{prov['bloodb_version']} vs mongodb-memory-server (mongod {prov['mongo_version']}) Test Suite Speed: "
        f"Startup + Ping + Stop {b1_mem:.1f} ms in-memory ({b1_m / b1_mem:.1f}×) and {b1_d:.1f} ms disk ({b1_m / b1_d:.1f}×) vs {b1_m:.1f} ms mongod; "
        f"140-op Wire CRUD {b2_mem:.1f} ms in-memory ({b2_def / b2_mem:.1f}×) vs {b2_def:.1f} ms mongod j:false; "
        f"Mongoose v9 suite {b3_mem:.1f} ms in-memory ({b3_m / b3_mem:.1f}×) vs {b3_m:.1f} ms mongod"
    )


def _footprint_img_alt(data: dict[str, Any]) -> str:
    prov = data["provenance"]
    sys_info = data["system"]
    pkg = sys_info["bloodb_packaging"]
    b3s = data["bench3"]["summary"]
    rss_m_kib = float(b3s["mongoms"]["vm_hwm_kb"]["median"])
    rss_mem_kib = float(b3s["bloodb_memory"]["vm_hwm_kb"]["median"])
    bin_m_bytes = int(sys_info["mongod_size_bytes"])
    bin_b_bytes = int(pkg["portable_binary_bytes"])
    npm_m_bytes = int(sys_info["mongoms_node_modules_bytes"])
    npm_b_bytes = int(pkg["npm_unpacked_bytes"])
    rss_ratio = _fmt_footprint_ratio(rss_m_kib, rss_mem_kib, less_word="less", more_word="more")
    bin_ratio = _fmt_footprint_ratio(bin_m_bytes, bin_b_bytes, less_word="smaller", more_word="larger")
    npm_ratio = _fmt_footprint_ratio(npm_m_bytes, npm_b_bytes, less_word="smaller", more_word="larger")
    return (
        f"BlooDB v{prov['bloodb_version']} vs mongodb-memory-server (mongod {prov['mongo_version']}) Memory and Distribution Footprint: "
        f"Peak RSS {rss_mem_kib / 1024.0:.1f} MiB vs {rss_m_kib / 1024.0:.1f} MiB ({rss_ratio}); "
        f"binary {bin_b_bytes / (1024.0 * 1024.0):.1f} MiB vs {bin_m_bytes / (1024.0 * 1024.0):.1f} MiB ({bin_ratio}); "
        f"npm {npm_b_bytes / 1024.0:.1f} KiB (0 deps) vs {npm_m_bytes / (1024.0 * 1024.0):.1f} MiB ({npm_ratio})"
    )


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

    b2_d_start = float(b2s["bloodb_disk"]["startup_ms"]["median"])
    b2_d_tear = float(b2s["bloodb_disk"]["teardown_ms"]["median"])

    b3_m = float(b3s["mongoms"]["total_ms"]["median"])
    b3_d = float(b3s["bloodb_disk"]["total_ms"]["median"])
    b3_mem = float(b3s["bloodb_memory"]["total_ms"]["median"])

    b3_rss_m = float(b3s["mongoms"]["vm_hwm_kb"]["median"])
    b3_rss_d = float(b3s["bloodb_disk"]["vm_hwm_kb"]["median"])
    b3_rss_mem = float(b3s["bloodb_memory"]["vm_hwm_kb"]["median"])
    rss_d_ratio_txt = _fmt_footprint_ratio(b3_rss_m, b3_rss_d, less_word="less", more_word="more")
    rss_m_ratio_txt = _fmt_footprint_ratio(b3_rss_m, b3_rss_mem, less_word="less", more_word="more")
    bin_ratio_txt = _fmt_footprint_ratio(
        sys_info["mongod_size_bytes"], pkg["portable_binary_bytes"], less_word="smaller", more_word="larger"
    )
    npm_ratio_txt = _fmt_footprint_ratio(
        sys_info["mongoms_node_modules_bytes"], pkg["npm_unpacked_bytes"], less_word="smaller", more_word="larger"
    )
    rss_identical = abs(b3_rss_d - b3_rss_mem) < 1e-6

    d_st = p_disk["strace"]
    m_st = p_mem["strace"]
    d_sync_calls = int(d_st["fsync_calls"]) + int(d_st["fdatasync_calls"])
    dur = prov["durability_modes"]

    v_dw_def = b2["verdicts"]["disk_workload_vs_mongoms_default"]
    v_dw_jt = b2["verdicts"]["disk_workload_vs_mongoms_j_true"]
    v_dt_def = b2["verdicts"]["disk_total_vs_mongoms_default"]
    v_dt_jt = b2["verdicts"]["disk_total_vs_mongoms_j_true"]
    v_mw_def = b2["verdicts"]["memory_workload_vs_mongoms_default"]
    v_mt_def = b2["verdicts"]["memory_total_vs_mongoms_default"]
    v_mt_jt = b2["verdicts"]["memory_total_vs_mongoms_j_true"]

    if rss_identical:
        rss_summary_line = (
            f"- **Peak RSS (`VmHWM`):** `{b3_rss_mem / 1024.0:.2f} MiB` (`{b3_rss_mem:,.0f} KiB`, "
            f"identical median for `--in-memory` and `disk` `{b3_rss_d:,.0f} KiB`) vs `{b3_rss_m / 1024.0:.2f} MiB` "
            f"(`{b3_rss_m:,.0f} KiB`) for `mongod` (**{rss_m_ratio_txt}**)."
        )
        rss_table_cell = f"**{b3_rss_mem / 1024.0:.2f} MiB** (`{b3_rss_mem:,.0f} KiB`)"
        rss_ratio_cell = f"**{rss_m_ratio_txt}**"
    else:
        rss_summary_line = (
            f"- **Peak RSS (`VmHWM`):** `--in-memory` `{b3_rss_mem / 1024.0:.2f} MiB` (`{b3_rss_mem:,.0f} KiB`, "
            f"**{rss_m_ratio_txt}**) and `disk` `{b3_rss_d / 1024.0:.2f} MiB` (`{b3_rss_d:,.0f} KiB`, "
            f"**{rss_d_ratio_txt}**) vs `{b3_rss_m / 1024.0:.2f} MiB` (`{b3_rss_m:,.0f} KiB`) for `mongod`."
        )
        rss_table_cell = (
            f"**--in-memory {b3_rss_mem / 1024.0:.2f} MiB** (`{b3_rss_mem:,.0f} KiB`) / "
            f"**disk {b3_rss_d / 1024.0:.2f} MiB** (`{b3_rss_d:,.0f} KiB`)"
        )
        rss_ratio_cell = f"**{rss_m_ratio_txt}** / **{rss_d_ratio_txt}**"

    lines: list[str] = [
        f"# BlooDB `v{prov['bloodb_version']}` vs `mongodb-memory-server` Benchmarks",
        "",
        "Generated deterministically from [`benchmarks/results/bench_compare.json`](../benchmarks/results/bench_compare.json) via [`scripts/render_benchmarks.py`](../scripts/render_benchmarks.py).",
        "",
        f"> **Non-Production Scope Notice:** BlooDB `v0.3` is test-ready and **not recommended for production deployments yet** (benchmark measured on Blood `{prov['blood_toolchain']}`; Blood is pre-alpha and its `tls`/crypto packages are unaudited). See the [Non-Production Notice](../README.md#non-production-notice) for details.",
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
        f'    <img alt="{_attr_esc(_lifecycle_img_alt(data))}" src="../assets/svg/bench-lifecycle-light.svg" width="840">',
        '  </picture>',
        "</p>",
        "",
        '<p align="center">',
        '  <picture>',
        '    <source media="(prefers-color-scheme: dark)" srcset="../assets/svg/bench-footprint-dark.svg">',
        '    <source media="(prefers-color-scheme: light)" srcset="../assets/svg/bench-footprint-light.svg">',
        f'    <img alt="{_attr_esc(_footprint_img_alt(data))}" src="../assets/svg/bench-footprint-light.svg" width="840">',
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
        "Five rounds totaling 140 wire operations (~80 write commands) with post-insert `find`/`count`, post-update verification, and post-delete verification executed inside the timed workload window before `drop`. `mongoms_j_true` requests `{w: 1, j: true}` on `insert`, `update`, and `delete` writes (while `drop` commands use default write concern).",
        "",
        "| Target | Startup | Workload (140 ops) | Teardown | Total | Errors | Verified Counts | Total Speedup |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | :--- | ---: |",
        f"| `mongoms_default` (`w:1`, `j:false`) | {_fmt_ms_range(b2s['mongoms_default']['startup_ms'])} | {_fmt_ms_range(b2s['mongoms_default']['workload_ms'])} | {_fmt_ms_range(b2s['mongoms_default']['teardown_ms'])} | {_fmt_ms_range(b2s['mongoms_default']['total_ms'])} | `0/{prov['pairs']}` runs | `[12, 12, 12, 12, 12]` | `1.00×` |",
        f"| `mongoms_j_true` (`w:1`, `j:true` on CRUD writes) | {_fmt_ms_range(b2s['mongoms_j_true']['startup_ms'])} | {_fmt_ms_range(b2s['mongoms_j_true']['workload_ms'])} | {_fmt_ms_range(b2s['mongoms_j_true']['teardown_ms'])} | {_fmt_ms_range(b2s['mongoms_j_true']['total_ms'])} | `0/{prov['pairs']}` runs | `[12, 12, 12, 12, 12]` | `{b2_def / b2_jt:.2f}×` vs `j:false` |",
        f"| `dist/bloodb` (`disk`, `SyncMode.Stable`) | {_fmt_ms_range(b2s['bloodb_disk']['startup_ms'])} | {_fmt_ms_range(b2s['bloodb_disk']['workload_ms'])} | {_fmt_ms_range(b2s['bloodb_disk']['teardown_ms'])} | {_fmt_ms_range(b2s['bloodb_disk']['total_ms'])} | `0/{prov['pairs']}` runs | `[12, 12, 12, 12, 12]` | **{b2_jt / b2_d:.2f}×** vs `j:true` / **{b2_def / b2_d:.2f}×** vs `j:false` |",
        f"| `dist/bloodb --in-memory` (`MemFs`) | {_fmt_ms_range(b2s['bloodb_memory']['startup_ms'])} | {_fmt_ms_range(b2s['bloodb_memory']['workload_ms'])} | {_fmt_ms_range(b2s['bloodb_memory']['teardown_ms'])} | {_fmt_ms_range(b2s['bloodb_memory']['total_ms'])} | `0/{prov['pairs']}` runs | `[12, 12, 12, 12, 12]` | **{b2_def / b2_mem:.2f}×** vs `j:false` / **{b2_jt / b2_mem:.2f}×** vs `j:true` |",
        "",
        f"- **Honesty disclosure (workload-only vs total):** `bloodb_disk` executes synchronous per-append WAL `fsync` (`SyncMode.Stable`), so its **140-op workload-only** median ({b2_w_d:.2f} ms) is {_verdict_phrase(v_dw_def)} (`{v_dw_def}`) `mongoms_default` ({b2_w_def:.2f} ms) and {_verdict_phrase(v_dw_jt)} (`{v_dw_jt}`) `mongoms_j_true` ({b2_w_jt:.2f} ms), while {b2_d_start:.2f} ms startup + {b2_d_tear:.2f} ms teardown yields a **total** test run of **{b2_def / b2_d:.2f}×** (`{v_dt_def}`) vs `j:false` and **{b2_jt / b2_d:.2f}×** (`{v_dt_jt}`) vs `j:true`.",
        f"- **`--in-memory` (`MemFs`) workload:** eliminates host disk files and sync syscalls (`0` `fsync`/`fdatasync` calls observed under `strace -c -w -f`), leaving synchronous TCP/BSON roundtrips and single-connection request execution as the observed bottleneck ({b2_w_mem:.2f} ms workload-only, **{b2_w_def / b2_w_mem:.2f}×** (`{v_mw_def}`) vs `mongoms_default`; {b2_mem:.2f} ms total, **{b2_def / b2_mem:.2f}×** (`{v_mt_def}`) vs `j:false` and **{b2_jt / b2_mem:.2f}×** (`{v_mt_jt}`) vs `j:true`).",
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
        rss_summary_line,
        "",
        "## Binary, Archive & npm Distribution Footprint",
        "",
        "| Artifact | `mongodb-memory-server` (`mongod` " + prov["mongo_version"] + ") | BlooDB `v" + prov["bloodb_version"] + "` | Ratio |",
        "| :--- | ---: | ---: | ---: |",
        f"| **Release Archive (Compressed)** | *(downloads official MongoDB `.tgz` on first run; extracted cache is `{sys_info['mongoms_extracted_cache_bytes'] / (1024*1024):.2f} MiB`)* | **{pkg['release_tarball_bytes'] / (1024*1024):.2f} MiB** (`{pkg['release_tarball_name']}`, `{pkg['release_tarball_bytes']:,}` B) | — |",
        f"| **Executable Binary (Uncompressed)** | `{sys_info['mongod_size_bytes'] / (1024*1024):.2f} MiB` (`{sys_info['mongod_size_bytes']:,}` B) | **{pkg['portable_binary_bytes'] / (1024*1024):.2f} MiB** portable (`{pkg['portable_binary_bytes']:,}` B) / **{sys_info['bloodb_size_bytes'] / (1024*1024):.2f} MiB** native (`{sys_info['bloodb_size_bytes']:,}` B) | **{bin_ratio_txt}** |",
        f"| **npm Package + Transitive Deps** | `{sys_info['mongoms_node_modules_bytes'] / (1024*1024):.2f} MiB` (`{sys_info['mongoms_node_modules_packages']}` packages in `node_modules`) | **{pkg['npm_unpacked_bytes'] / 1024.0:.2f} KiB** unpacked (`{pkg['npm_pack_tgz_bytes'] / 1024.0:.2f} KiB` `.tgz`, **{pkg['npm_dependencies_count']} dependencies**) | **{npm_ratio_txt}** |",
        f"| **Peak RSS (`VmHWM`, Mongoose Suite)** | `{b3_rss_m / 1024.0:.2f} MiB` (`{b3_rss_m:,.0f} KiB`) | {rss_table_cell} | {rss_ratio_cell} |",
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
        f"2. **Both sides tuned identically?:** Fresh tmpdir per run and identical 140-op `OP_MSG` sequence with `TCP_NODELAY`. `mongoms_default` uses WiredTiger's default write concern (`{{w: 1, j: false}}`); `mongoms_j_true` requests `{{w: 1, j: true}}` on `insert`, `update`, and `delete` writes (while `drop` commands use default write concern). `strace -c -w -f` profiling is performed on `bloodb` only: `bloodb_disk` runs `SyncMode.Stable` (`{d_sync_calls}` sync calls observed), and `bloodb_memory` runs opt-in `--in-memory` (`std.sys.MemFs`, `0` host disk files, `0` `fsync`/`fdatasync` calls observed).",
        f"3. **Physical limits arithmetic:** `bloodb_disk` executes `{d_sync_calls}` sync calls (`{float(d_st['sync_wall_ms']):.2f}` ms wall time under `strace -c -w`) for ~80 write commands (~1 sync per durable WAL frame/DDL op); `bloodb_memory` executes `0` sync calls (leaving synchronous TCP/BSON roundtrips and single-connection request execution as the observed bottleneck in `{b2_w_mem:.2f}` ms).",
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
        "# Import raw bench_report.json, normalize paths, attach provenance, and re-render all SVGs & docs:",
        "python3 scripts/render_benchmarks.py import --report .cache/mongo_compat/reports/bench_report.json --write",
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
    b2 = data["bench2"]
    b2s = b2["summary"]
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

    rss_m_kib = float(b3s["mongoms"]["vm_hwm_kb"]["median"])
    rss_d_kib = float(b3s["bloodb_disk"]["vm_hwm_kb"]["median"])
    rss_mem_kib = float(b3s["bloodb_memory"]["vm_hwm_kb"]["median"])
    rss_m_mib = rss_m_kib / 1024.0
    rss_d_mib = rss_d_kib / 1024.0
    rss_mem_mib = rss_mem_kib / 1024.0
    rss_d_ratio_txt = _fmt_footprint_ratio(rss_m_kib, rss_d_kib, less_word="less", more_word="more")
    rss_m_ratio_txt = _fmt_footprint_ratio(rss_m_kib, rss_mem_kib, less_word="less", more_word="more")

    bin_m_mib = int(sys_info["mongod_size_bytes"]) / (1024.0 * 1024.0)
    bin_b_mib = int(pkg["portable_binary_bytes"]) / (1024.0 * 1024.0)
    tarball_plat = _extract_tarball_platform(data)
    bin_native_mib = int(sys_info["bloodb_size_bytes"]) / (1024.0 * 1024.0)
    tarball_mib = int(pkg["release_tarball_bytes"]) / (1024.0 * 1024.0)
    npm_m_mib = int(sys_info["mongoms_node_modules_bytes"]) / (1024.0 * 1024.0)
    npm_m_pkgs = int(sys_info["mongoms_node_modules_packages"])
    npm_b_kib = int(pkg["npm_unpacked_bytes"]) / 1024.0

    v_dw_def = b2["verdicts"]["disk_workload_vs_mongoms_default"]
    v_dw_jt = b2["verdicts"]["disk_workload_vs_mongoms_j_true"]
    v_dt_def = b2["verdicts"]["disk_total_vs_mongoms_default"]
    v_dt_jt = b2["verdicts"]["disk_total_vs_mongoms_j_true"]

    lines: list[str] = [
        README_BENCH_BEGIN,
        f"## BlooDB `v{prov['bloodb_version']}` vs `mongodb-memory-server` (`mongod {prov['mongo_version']}`)",
        "",
        '<p align="center">',
        '  <picture>',
        '    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-lifecycle-dark.svg">',
        '    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-lifecycle-light.svg">',
        f'    <img alt="{_attr_esc(_lifecycle_img_alt(data))}" src="assets/svg/bench-lifecycle-light.svg" width="840">',
        '  </picture>',
        "</p>",
        "",
        '<p align="center">',
        '  <picture>',
        '    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-footprint-dark.svg">',
        '    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-footprint-light.svg">',
        f'    <img alt="{_attr_esc(_footprint_img_alt(data))}" src="assets/svg/bench-footprint-light.svg" width="840">',
        '  </picture>',
        "</p>",
        "",
        f"| Benchmark / Footprint | `mongodb-memory-server` (`mongod {prov['mongo_version']}`) | BlooDB `v{prov['bloodb_version']}` (`disk`, `SyncMode.Stable`) | BlooDB `v{prov['bloodb_version']}` (`--in-memory`, `MemFs`) |",
        "| :--- | ---: | ---: | ---: |",
        f"| **Startup + Ping + Stop** *(median of {prov['pairs']})* | {b1_m:.1f} ms | {b1_d:.1f} ms (**{b1_m / b1_d:.1f}×**) | **{b1_mem:.1f} ms** (**{b1_m / b1_mem:.1f}×**) |",
        f"| **140-op `OP_MSG` CRUD Total** *(median of {prov['pairs']})* | {b2_jt:.1f} ms *(`j:true`)* / {b2_def:.1f} ms *(`j:false`)* | {b2_d:.1f} ms (**{b2_jt / b2_d:.1f}× vs `j:true` · {b2_def / b2_d:.1f}× vs `j:false`**) | **{b2_mem:.1f} ms** (**{b2_def / b2_mem:.1f}× vs `j:false`**) |",
        f"| **Mongoose v9 Suite (13 cases) Total** *(median of {prov['pairs']})* | {b3_m:.1f} ms | {b3_d:.1f} ms (**{b3_m / b3_d:.1f}×**) | **{b3_mem:.1f} ms** (**{b3_m / b3_mem:.1f}×**) |",
        f"| **Peak RSS (`VmHWM`, Mongoose Suite)** | {rss_m_mib:.1f} MiB | **{rss_d_mib:.1f} MiB** (**{rss_d_ratio_txt}**) | **{rss_mem_mib:.1f} MiB** (**{rss_m_ratio_txt}**) |",
        f"| **Binary / npm Footprint** | {bin_m_mib:.1f} MiB `mongod` / {npm_m_mib:.1f} MiB npm ({npm_m_pkgs} pkgs) | **{bin_b_mib:.2f} MiB** portable ({bin_native_mib:.2f} MiB native, {tarball_mib:.2f} MiB `{tarball_plat}` `.tar.gz`) / **{npm_b_kib:.1f} KiB** npm (0 deps) | **{bin_b_mib:.2f} MiB** portable ({bin_native_mib:.2f} MiB native, {tarball_mib:.2f} MiB `{tarball_plat}` `.tar.gz`) / **{npm_b_kib:.1f} KiB** npm (0 deps) |",
        "",
        (
            f"*Measured on {prov['measured_date']} on {prov['os']} ({prov['nproc']} vCPU {_short_cpu_label(prov['cpu_model'])}, Linux `{prov['kernel']}`) "
            f"comparing `mongod {prov['mongo_version']}` against BlooDB `v{prov['bloodb_version']}` (`{prov['bloodb_commit'][:7]}`, Blood `{prov['blood_toolchain']}`): "
            "Bench 1–3 used the host-native `dist/bloodb` binary (the `npm` release tarball ships the portable `BLOOD_CPU=generic` build). "
            "`--in-memory` (`std.sys.MemFs`) eliminates host disk files and sync syscalls (`0` `fsync`/`fdatasync` calls observed under `strace -c -w -f`), "
            "leaving synchronous TCP/BSON roundtrips and single-connection request execution as the observed bottleneck; "
            f"`disk` mode enforces per-append WAL `fsync` (`SyncMode.Stable`: {d_sync_calls} sync calls, {float(d_st['sync_wall_ms']):.2f} ms in `strace -c -w`), "
            f"so its 140-op workload-only time ({b2_w_d:.1f} ms) is {_verdict_phrase(v_dw_def)} `mongoms` `j:false` ({b2_w_def:.1f} ms) and "
            f"{_verdict_phrase(v_dw_jt)} `j:true` ({b2_w_jt:.1f} ms; `{v_dw_def}` / `{v_dw_jt}`), while total suite time is `{v_dt_def}` vs `j:false` and `{v_dt_jt}` vs `j:true`. "
            "See [`docs/benchmarks.md`](docs/benchmarks.md) for full methodology, min–max ranges, `strace` limiter analysis, and exact reproduction commands.*"
        ),
        README_BENCH_END,
    ]
    return "\n".join(lines)


def render_readme_hero_line(data: dict[str, Any]) -> str:
    b1s = data["bench1"]["summary"]
    pkg = data["system"]["bloodb_packaging"]
    startup_ms = float(b1s["bloodb_memory"]["startup_ms"]["median"])
    bin_b_mib = int(pkg["portable_binary_bytes"]) / (1024.0 * 1024.0)
    npm_deps = int(pkg["npm_dependencies_count"])
    deps_label = "Zero npm deps" if npm_deps == 0 else f"{npm_deps} npm deps"
    return (
        f"{README_HERO_BEGIN}"
        f"{startup_ms:.1f} ms in-memory startup · ~{bin_b_mib:.1f} MiB binary · {deps_label} · No Docker"
        f"{README_HERO_END}"
    )


def _find_marker_pair(readme_text: str, begin: str, end: str, label: str) -> tuple[int, int]:
    b_idx = readme_text.find(begin)
    e_idx = readme_text.find(end)
    if b_idx == -1 or e_idx == -1:
        raise BenchValidationError(f"README.md missing {label} markers ({begin} / {end})")
    if readme_text.find(begin, b_idx + len(begin)) != -1:
        raise BenchValidationError(f"README.md contains duplicate BEGIN {label} marker")
    if readme_text.find(end, e_idx + len(end)) != -1:
        raise BenchValidationError(f"README.md contains duplicate END {label} marker")
    if e_idx < b_idx:
        raise BenchValidationError(f"README.md END {label} marker appears before BEGIN")
    return b_idx, e_idx


def _assert_disjoint_marker_pairs(
    readme_text: str,
) -> tuple[tuple[int, int], tuple[int, int], tuple[int, int]]:
    hero_pair = _find_marker_pair(readme_text, README_HERO_BEGIN, README_HERO_END, "BENCHMARK_HERO")
    bench_pair = _find_marker_pair(readme_text, README_BENCH_BEGIN, README_BENCH_END, "BENCHMARK_SUMMARY")
    compat_pair = _find_marker_pair(readme_text, README_COMPAT_BEGIN, README_COMPAT_END, "COMPAT_SCORECARD")
    spans = [
        ("BENCHMARK_HERO", hero_pair[0], hero_pair[1] + len(README_HERO_END)),
        ("BENCHMARK_SUMMARY", bench_pair[0], bench_pair[1] + len(README_BENCH_END)),
        ("COMPAT_SCORECARD", compat_pair[0], compat_pair[1] + len(README_COMPAT_END)),
    ]
    for i in range(len(spans)):
        for j in range(i + 1, len(spans)):
            la, a0, a1 = spans[i]
            lb, b0, b1 = spans[j]
            if not (a1 <= b0 or b1 <= a0):
                raise BenchValidationError(
                    f"README.md {la} and {lb} marker blocks must be strictly disjoint"
                )
    return hero_pair, bench_pair, compat_pair


def update_readme_benchmark_text(readme_text: str, data: dict[str, Any]) -> str:
    hero_pair, bench_pair, _ = _assert_disjoint_marker_pairs(readme_text)
    replacements = [
        (hero_pair[0], hero_pair[1] + len(README_HERO_END), render_readme_hero_line(data)),
        (bench_pair[0], bench_pair[1] + len(README_BENCH_END), render_readme_benchmark_block(data)),
    ]
    updated = readme_text
    for start, end, content in sorted(replacements, key=lambda r: r[0], reverse=True):
        updated = updated[:start] + content + updated[end:]
    return updated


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
    data = validate_bench_data(_loads_strict_json(raw_text), repo_root, raw_text=raw_text)

    outputs = _expected_outputs(data)
    for rel, content in outputs.items():
        if rel.suffix == ".svg":
            _validate_svg_xml(content, rel)

    readme_path = repo_root / README_REL
    if not readme_path.is_file():
        raise BenchValidationError(f"Missing README.md: {readme_path}")
    actual_readme = readme_path.read_text(encoding="utf-8")
    _assert_disjoint_marker_pairs(actual_readme)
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
    data = validate_bench_data(_loads_strict_json(raw_text), repo_root, raw_text=raw_text)

    render_all(repo_root, write=False)
    return data


def _detect_host_os_label() -> str:
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        vals: dict[str, str] = {}
        for line in os_release.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
        if vals.get("NAME") and vals.get("VERSION_ID"):
            return f"{vals['NAME']} {vals['VERSION_ID']}"
        if vals.get("PRETTY_NAME"):
            return vals["PRETTY_NAME"]
    return f"{sys.platform}"


def _detect_git_commit(repo_root: Path) -> str:
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            text=True,
            stderr=subprocess.PIPE,
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise BenchValidationError(
            "Unable to resolve git HEAD SHA; pass --bloodb-commit <40-char-sha>"
        ) from exc
    if not _COMMIT_40_RE.fullmatch(sha):
        raise BenchValidationError(f"Resolved git HEAD is not a 40-char SHA: {sha!r}")
    return sha


def _normalize_optional_cli_str(val: str | None, flag_name: str) -> str | None:
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise BenchValidationError(f"{flag_name} must be a non-empty string when provided, got {val!r}")
    return val.strip()


def import_bench_report(
    repo_root: Path,
    *,
    report_path: Path,
    out_path: Path,
    write_rendered: bool,
    bloodb_version: str | None = None,
    blood_toolchain: str | None = None,
    bloodb_commit: str | None = None,
    measured_date: str | None = None,
    os_label: str | None = None,
) -> dict[str, Any]:
    if not report_path.is_file():
        raise BenchValidationError(f"Missing raw benchmark report: {report_path}")
    raw_report_text = report_path.read_text(encoding="utf-8")
    raw_report = _require_dict(_loads_strict_json(raw_report_text), "raw_report")

    cli_bloodb_version = _normalize_optional_cli_str(bloodb_version, "--bloodb-version")
    cli_blood_toolchain = _normalize_optional_cli_str(blood_toolchain, "--blood-toolchain")
    cli_bloodb_commit = _normalize_optional_cli_str(bloodb_commit, "--bloodb-commit")
    cli_measured_date = _normalize_optional_cli_str(measured_date, "--measured-date")
    cli_os_label = _normalize_optional_cli_str(os_label, "--os")

    # Deep copy via JSON roundtrip so input dict isn't mutated in place
    normalized: dict[str, Any] = _loads_strict_json(json.dumps(raw_report))
    sys_info = _require_dict(normalized.get("system"), "raw_report.system")
    sys_info["bloodb_bin"] = _sanitize_repo_path(sys_info.get("bloodb_bin"), repo_root, "system.bloodb_bin")
    sys_info["mongod_bin"] = _sanitize_repo_path(sys_info.get("mongod_bin"), repo_root, "system.mongod_bin")
    pkg = _require_dict(sys_info.get("bloodb_packaging"), "raw_report.system.bloodb_packaging")
    pkg["portable_binary"] = _sanitize_repo_path(
        pkg.get("portable_binary"), repo_root, "system.bloodb_packaging.portable_binary"
    )

    if "provenance" in normalized:
        existing_prov = _require_dict(normalized.get("provenance"), "raw_report.provenance")
        provenance = dict(existing_prov)
        for field, cli_val, flag_name in (
            ("bloodb_version", cli_bloodb_version, "--bloodb-version"),
            ("blood_toolchain", cli_blood_toolchain, "--blood-toolchain"),
            ("bloodb_commit", cli_bloodb_commit, "--bloodb-commit"),
            ("measured_date", cli_measured_date, "--measured-date"),
            ("os", cli_os_label, "--os"),
        ):
            existing_val = _require_nonempty_str(existing_prov, field, "raw_report.provenance")
            if cli_val is not None and cli_val != existing_val:
                raise BenchValidationError(
                    f"{flag_name}={cli_val!r} conflicts with existing raw_report.provenance.{field}={existing_val!r}"
                )
    else:
        pairs = normalized.get("pairs")
        if not _is_exact_int(pairs) or pairs < 5:
            raise BenchValidationError(f"raw_report.pairs must be exact int >= 5, got {pairs!r}")

        current_product_version = read_bloodb_package_version(repo_root)
        if cli_bloodb_version is not None:
            resolved_bloodb_version = cli_bloodb_version
        elif isinstance(pkg.get("version"), str) and pkg["version"].strip():
            resolved_bloodb_version = pkg["version"].strip()
        else:
            resolved_bloodb_version = current_product_version

        has_any_cli_prov = any(
            v is not None
            for v in (
                cli_bloodb_version,
                cli_blood_toolchain,
                cli_bloodb_commit,
                cli_measured_date,
                cli_os_label,
            )
        )
        if resolved_bloodb_version != current_product_version or has_any_cli_prov:
            missing_flags = [
                flag
                for flag, val in (
                    ("--blood-toolchain", cli_blood_toolchain),
                    ("--bloodb-commit", cli_bloodb_commit),
                    ("--measured-date", cli_measured_date),
                    ("--os", cli_os_label),
                )
                if val is None
            ]
            if missing_flags:
                raise BenchValidationError(
                    f"Importing raw report without provenance for BlooDB v{resolved_bloodb_version} "
                    f"(with explicit provenance overrides or differing from repo v{current_product_version}) "
                    f"requires explicit {', '.join(missing_flags)} to avoid fabricating hybrid provenance"
                )
            assert cli_blood_toolchain is not None
            assert cli_bloodb_commit is not None
            assert cli_measured_date is not None
            assert cli_os_label is not None
            resolved_blood_toolchain = cli_blood_toolchain
            commit = cli_bloodb_commit
            mdate = cli_measured_date
            resolved_os = cli_os_label
        else:
            resolved_blood_toolchain = read_blood_toolchain(repo_root)
            commit = _detect_git_commit(repo_root)
            mdate = dt.datetime.now(dt.timezone.utc).date().isoformat()
            resolved_os = _detect_host_os_label()

        if not _COMMIT_40_RE.fullmatch(commit):
            raise BenchValidationError(f"--bloodb-commit must be 40-char lowercase hex SHA, got {commit!r}")
        if not _ISO_DATE_RE.fullmatch(mdate):
            raise BenchValidationError(f"--measured-date must be YYYY-MM-DD, got {mdate!r}")
        try:
            dt.date.fromisoformat(mdate)
        except ValueError as exc:
            raise BenchValidationError(f"Invalid calendar --measured-date {mdate!r}") from exc
        if not resolved_os:
            raise BenchValidationError("--os must be a non-empty string")

        cpu_model = _require_nonempty_str(sys_info, "cpu_model", "raw_report.system")
        kernel = _require_nonempty_str(sys_info, "kernel", "raw_report.system")
        mongo_version = _require_nonempty_str(sys_info, "mongo_version", "raw_report.system")
        nproc = _require_pos_int(sys_info, "nproc", "raw_report.system")

        provenance = {
            "schema_version": "1.0.0",
            "bloodb_version": resolved_bloodb_version,
            "bloodb_commit": commit,
            "blood_toolchain": resolved_blood_toolchain,
            "measured_date": mdate,
            "os": resolved_os,
            "cpu_model": cpu_model,
            "nproc": nproc,
            "kernel": kernel,
            "mongo_version": mongo_version,
            "build_mode": "host-native (dist/bloodb) for Bench 1-3; npm release tarball ships portable BLOOD_CPU=generic (dist/bloodb.cgi)",
            "durability_modes": {
                "bloodb_memory": "--in-memory (std.sys.MemFs, 0 host disk files, 0 sync calls)",
                "bloodb_disk": "disk (SyncMode.Stable per-append WAL fsync)",
                "mongoms_default": "WiredTiger {w:1, j:false}",
                "mongoms_j_true": "WiredTiger with {w:1, j:true} write concern requested on CRUD writes (drop uses default write concern; strace profiled on bloodb only)",
            },
            "pairs": pairs,
            "reproduction_command": (
                f"blood run scripts/build.blood && bash scripts/mongo_compat/setup.sh && "
                f".cache/mongo_compat/venv/bin/python scripts/mongo_compat/bench_compare.py --pairs {pairs} && "
                "python3 scripts/render_benchmarks.py import --report .cache/mongo_compat/reports/bench_report.json --write"
            ),
        }

    if write_rendered and out_path.resolve() != (repo_root / BENCH_JSON_REL).resolve():
        raise BenchValidationError(
            f"--write cannot be combined with custom --out={out_path}; "
            f"render reads {repo_root / BENCH_JSON_REL}"
        )

    assembled: dict[str, Any] = {"provenance": provenance}
    for k, v in normalized.items():
        if k != "provenance":
            assembled[k] = v

    serialized = json.dumps(assembled, indent=2) + "\n"
    validated = validate_bench_data(_loads_strict_json(serialized), repo_root, raw_text=serialized)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(serialized, encoding="utf-8")
    print(f"Imported and validated benchmark artifact: {out_path}")

    if write_rendered:
        render_all(repo_root, write=True)

    return validated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import, render, and verify BlooDB benchmark charts and docs")
    parser.add_argument("--repo-root", type=Path, default=default_repo_root())
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_import = sub.add_parser("import", help="Import raw bench_compare.py JSON report into sanitized bench_compare.json")
    p_import.add_argument("--report", type=Path, required=True, help="Path to raw bench_report.json")
    p_import.add_argument("--out", type=Path, default=BENCH_JSON_REL, help="Output path (default: benchmarks/results/bench_compare.json)")
    p_import.add_argument("--write", action="store_true", help="Also render SVGs, docs/benchmarks.md, and README.md")
    p_import.add_argument("--bloodb-version", default=None, help="Measured BlooDB semver (defaults to raw report packaging version, then package.blood)")
    p_import.add_argument("--blood-toolchain", default=None, help="Measured Blood toolchain semver (defaults to workspace.blood for current-version raw reports)")
    p_import.add_argument("--bloodb-commit", default=None, help="40-char git commit SHA (defaults to git rev-parse HEAD for current-version raw reports)")
    p_import.add_argument("--measured-date", default=None, help="YYYY-MM-DD date (defaults to today UTC for current-version raw reports)")
    p_import.add_argument("--os", dest="os_label", default=None, help="OS label (defaults to /etc/os-release for current-version raw reports)")

    p_render = sub.add_parser("render", help="Render or verify benchmark SVGs, docs/benchmarks.md, and README.md")
    mode = p_render.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")

    sub.add_parser("check", help="Run full offline provenance, statistics, SVG XML, and doc freshness checks")

    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    try:
        if args.subcmd == "import":
            report_p = args.report if args.report.is_absolute() else (
                args.report if args.report.exists() else repo_root / args.report
            )
            out_p = args.out if args.out.is_absolute() else (repo_root / args.out)
            import_bench_report(
                repo_root,
                report_path=report_p,
                out_path=out_p,
                write_rendered=bool(args.write),
                bloodb_version=args.bloodb_version,
                blood_toolchain=args.blood_toolchain,
                bloodb_commit=args.bloodb_commit,
                measured_date=args.measured_date,
                os_label=args.os_label,
            )
            return 0
        if args.subcmd == "render":
            render_all(repo_root, write=bool(args.write))
            return 0
        if args.subcmd == "check":
            data = check_repo(repo_root)
            prov = data["provenance"]
            print(
                f"OK: Benchmarks verified (measured BlooDB v{prov['bloodb_version']}, "
                f"Blood {prov['blood_toolchain']}, mongod {prov['mongo_version']}, "
                f"pairs={prov['pairs']}, 4 SVGs + docs/benchmarks.md + README.md fresh)."
            )
            return 0
        parser.error(f"Unknown subcommand: {args.subcmd}")
    except (BenchValidationError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
