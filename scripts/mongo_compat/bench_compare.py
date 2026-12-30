#!/usr/bin/env python3
"""Interleaved startup/lifecycle/OP_MSG/Mongoose benchmarks with j:true parity and strace -c -w profiler."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import re
import select
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = SCRIPT_DIR.parent
REPO_ROOT = SCRIPTS_DIR.parent
for _p in (SCRIPT_DIR, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from package_release import package_release, read_package_version  # noqa: E402
from run_compat import (  # noqa: E402
    pick_free_port,
    resolve_repo_path,
    run_suite_subprocess,
    start_bloodb,
    start_mongoms,
    stop_bloodb,
    stop_mongoms,
    wait_http_health,
)
from wire_bench_client import run_crud_workload, run_ping  # noqa: E402


def dir_size_bytes(path: Path, exclude_names: set[str] | None = None) -> int:
    if not path.exists():
        return 0
    total = 0
    for root, dirs, files in os.walk(path):
        if exclude_names:
            dirs[:] = [d for d in dirs if d not in exclude_names]
        for fn in files:
            fp = Path(root) / fn
            try:
                total += fp.stat().st_size
            except OSError:
                pass
    return total


def _resolve_node_pkg_dir(from_dir: Path, dep_name: str, root_node_modules: Path) -> Path | None:
    cur = from_dir
    while True:
        cand = cur / "node_modules" / dep_name
        if cand.is_dir() and (cand / "package.json").is_file():
            return cand
        if cur == root_node_modules.parent or cur == cur.parent:
            break
        cur = cur.parent
    top = root_node_modules / dep_name
    if top.is_dir() and (top / "package.json").is_file():
        return top
    return None


def measure_npm_dep_tree_bytes(node_modules_dir: Path, root_pkg: str) -> dict[str, int]:
    root_pkg_dir = node_modules_dir / root_pkg
    if not root_pkg_dir.is_dir():
        return {"bytes": 0, "packages": 0}
    seen: set[Path] = set()
    queue: list[Path] = [root_pkg_dir.resolve()]
    total_bytes = 0
    while queue:
        pkg_dir = queue.pop(0)
        if pkg_dir in seen or not pkg_dir.is_dir():
            continue
        seen.add(pkg_dir)
        total_bytes += dir_size_bytes(pkg_dir, exclude_names={"node_modules"})
        pkg_json = pkg_dir / "package.json"
        if not pkg_json.is_file():
            continue
        try:
            meta = json.loads(pkg_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        deps: dict[str, Any] = {}
        for field in ("dependencies", "optionalDependencies"):
            val = meta.get(field)
            if isinstance(val, dict):
                deps.update(val)
        for dep_name in deps:
            dep_dir = _resolve_node_pkg_dir(pkg_dir, dep_name, node_modules_dir)
            if dep_dir is not None:
                queue.append(dep_dir.resolve())
    return {"bytes": total_bytes, "packages": len(seen)}


def measure_bloodb_packaging(bloodb_bin: Path) -> dict[str, Any]:
    portable_bin = REPO_ROOT / "dist" / "bloodb.cgi"
    if not portable_bin.is_file():
        portable_bin = bloodb_bin
    version = read_package_version()
    npm_dir = REPO_ROOT / "npm"
    with tempfile.TemporaryDirectory(prefix="bloodb_bench_pkg_") as td:
        tmp_path = Path(td)
        rel = package_release(
            binary_path=portable_bin,
            version=version,
            platform="linux-x64",
            out_dir=tmp_path / "release",
        )
        npm_pack_bytes = 0
        npm_unpacked_bytes = 0
        if (npm_dir / "package.json").is_file():
            dry_raw = subprocess.check_output(
                ["npm", "pack", "--dry-run", "--json"],
                cwd=str(npm_dir),
                text=True,
            ).strip()
            dry_parsed = json.loads(dry_raw)
            dry_entry = None
            if isinstance(dry_parsed, list) and dry_parsed:
                dry_entry = dry_parsed[0]
            elif isinstance(dry_parsed, dict):
                if "unpackedSize" in dry_parsed:
                    dry_entry = dry_parsed
                elif "bloodb" in dry_parsed and isinstance(dry_parsed["bloodb"], dict):
                    dry_entry = dry_parsed["bloodb"]
                else:
                    for val in dry_parsed.values():
                        if isinstance(val, dict) and "unpackedSize" in val:
                            dry_entry = val
                            break
            if isinstance(dry_entry, dict) and dry_entry.get("unpackedSize") is not None:
                npm_unpacked_bytes = int(dry_entry["unpackedSize"])
            pack_out = subprocess.check_output(
                ["npm", "pack", "--pack-destination", str(tmp_path)],
                cwd=str(npm_dir),
                text=True,
            ).strip().splitlines()[-1]
            tgz_path = tmp_path / pack_out
            if tgz_path.is_file():
                npm_pack_bytes = tgz_path.stat().st_size
                if npm_unpacked_bytes == 0 and isinstance(dry_entry, dict) and dry_entry.get("size") is not None:
                    npm_unpacked_bytes = int(dry_entry["size"])
        return {
            "version": version,
            "portable_binary": str(portable_bin),
            "portable_binary_bytes": int(rel["uncompressed_binary_bytes"]),
            "release_tarball_name": str(rel["tarball_name"]),
            "release_tarball_bytes": int(rel["compressed_bytes"]),
            "release_tarball_sha256": str(rel["sha256"]),
            "npm_pack_tgz_bytes": npm_pack_bytes,
            "npm_unpacked_bytes": npm_unpacked_bytes,
            "npm_dependencies_count": 0,
        }


def start_bloodb_ready_json(
    bloodb_bin: Path,
    in_memory: bool = False,
    timeout_s: float = 15.0,
) -> tuple[subprocess.Popen[str], Path, int, int, float]:
    t0 = time.perf_counter()
    data_dir = Path(tempfile.mkdtemp(prefix="bloodb_b3_mem_" if in_memory else "bloodb_b3_"))
    cmd = [
        str(bloodb_bin.resolve()),
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--mongo-port",
        "0",
        "--ready-json",
    ]
    if in_memory:
        cmd.append("--in-memory")
        proc_cwd = str(data_dir)
    else:
        cmd.extend(["--data", str(data_dir)])
        proc_cwd = str(REPO_ROOT)
    proc = subprocess.Popen(
        cmd,
        cwd=proc_cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert proc.stdout is not None
        ready, _, _ = select.select([proc.stdout], [], [], timeout_s)
        if not ready:
            raise TimeoutError(f"Timed out after {timeout_s}s waiting for bloodb --ready-json")
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError(f"bloodb exited before --ready-json (rc={proc.poll()})")
        info = json.loads(line)
        if not info.get("ready"):
            raise RuntimeError(f"Unexpected --ready-json payload: {info}")
        http_port = int(info["httpPort"])
        mongo_port = int(info["mongoPort"])
        startup_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return proc, data_dir, http_port, mongo_port, startup_ms
    except Exception:
        stop_bloodb(proc, data_dir)
        raise


def verify_mongoose_suite_cases(suite_out: dict[str, Any], target_label: str, run_idx: int) -> tuple[int, int, int]:
    cases = suite_out.get("cases") or []
    if len(cases) != 13:
        raise RuntimeError(f"{target_label} Mongoose run {run_idx}: expected 13 cases, got {len(cases)}")
    parity_ok = 0
    err_parity_ok = 0
    for c in cases:
        kind = c.get("kind")
        ok = bool(c.get("ok"))
        if kind == "parity":
            if not ok:
                raise RuntimeError(f"{target_label} Mongoose parity case failed on run {run_idx}: {c}")
            parity_ok += 1
        elif kind == "error_parity":
            if ok:
                raise RuntimeError(f"{target_label} Mongoose error_parity case unexpectedly succeeded on run {run_idx}: {c}")
            err_parity_ok += 1
        else:
            raise RuntimeError(f"{target_label} Mongoose unexpected case kind on run {run_idx}: {c}")
    if parity_ok != 12 or err_parity_ok != 1:
        raise RuntimeError(
            f"{target_label} Mongoose run {run_idx}: expected 12 parity + 1 error_parity, got {parity_ok} + {err_parity_ok}"
        )
    return len(cases), parity_ok, err_parity_ok


def read_cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def read_proc_rss_kb(pid: int) -> dict[str, int | None]:
    out: dict[str, int | None] = {"vm_rss_kb": None, "vm_hwm_kb": None}
    try:
        text = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.startswith("VmRSS:"):
                out["vm_rss_kb"] = int(line.split()[1])
            elif line.startswith("VmHWM:"):
                out["vm_hwm_kb"] = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return out


def find_child_pid(parent_pid: int) -> int | None:
    try:
        res = subprocess.run(["pgrep", "-P", str(parent_pid)], capture_output=True, text=True, check=False)
        for line in res.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                return int(line)
    except OSError:
        pass
    return None


def _is_mongod_pid(pid: int) -> bool:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    args = [part.decode("utf-8", errors="replace") for part in raw.split(b"\x00") if part]
    if not args:
        return False
    exe_name = Path(args[0]).name
    joined = " ".join(args)
    if "mongo_killer" in joined:
        return False
    return exe_name == "mongod" or "mongod" in exe_name


def resolve_mongod_pid(minfo: dict[str, Any], wrapper_pid: int) -> int | None:
    raw_pid = minfo.get("mongodPid")
    if isinstance(raw_pid, int) and raw_pid > 0:
        if _is_mongod_pid(raw_pid) or Path(f"/proc/{raw_pid}").exists():
            return raw_pid
    try:
        res = subprocess.run(["pgrep", "-P", str(wrapper_pid)], capture_output=True, text=True, check=False)
        for line in res.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                pid = int(line)
                if _is_mongod_pid(pid):
                    return pid
    except OSError:
        pass
    print(f"WARNING: could not resolve mongod PID for wrapper {wrapper_pid} (mongodPid={raw_pid!r})", file=sys.stderr)
    return None


def summarize_metrics(runs: list[dict[str, Any]], keys: list[str]) -> dict[str, dict[str, float]]:
    summary: dict[str, dict[str, float]] = {}
    for k in keys:
        vals = [float(r[k]) for r in runs if r.get(k) is not None]
        if vals:
            summary[k] = {
                "median": round(statistics.median(vals), 3),
                "min": round(min(vals), 3),
                "max": round(max(vals), 3),
            }
    return summary


def fmt_stat(s: dict[str, float] | None, unit: str = "ms") -> str:
    if not s:
        return "n/a"
    return f"{s['median']:.2f} {unit} (min–max {s['min']:.2f}–{s['max']:.2f} {unit})"


def compute_range_verdict(
    bloodb_stat: dict[str, float] | None,
    rival_stat: dict[str, float] | None,
    all_ok: bool = True,
) -> str:
    """Apply Benchmark Checklist Q5: non-overlapping min-max ranges decide faster/slower."""
    if not all_ok or not bloodb_stat or not rival_stat:
        return "inconclusive"
    if bloodb_stat["max"] < rival_stat["min"]:
        return "faster"
    if bloodb_stat["min"] > rival_stat["max"]:
        return "slower"
    return "no measurable difference"


def parse_strace_c(text: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    total_row: dict[str, Any] | None = None
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("% time") or s.startswith("---"):
            continue
        parts = s.split()
        if len(parts) >= 5 and parts[-1] == "total":
            total_row = {
                "pct_time": float(parts[0]),
                "seconds": float(parts[1]),
                "calls": int(parts[3]),
            }
            continue
        if len(parts) >= 5 and re.match(r"^\d+(\.\d+)?$", parts[0]):
            syscall = parts[-1]
            try:
                pct_time = float(parts[0])
                seconds = float(parts[1])
                usecs_per_call = int(float(parts[2]))
                calls = int(parts[3])
                errors = int(parts[4]) if len(parts) >= 6 else 0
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
            except ValueError:
                continue
    by_name = {r["syscall"]: r for r in rows}
    fsync_row = by_name.get("fsync") or {}
    fdatasync_row = by_name.get("fdatasync") or {}
    fsync_ms = round(float(fsync_row.get("seconds", 0.0)) * 1000.0, 3)
    fdatasync_ms = round(float(fdatasync_row.get("seconds", 0.0)) * 1000.0, 3)
    return {
        "rows": rows,
        "by_syscall": by_name,
        "total": total_row,
        "fsync_calls": int(fsync_row.get("calls", 0)),
        "fsync_wall_ms": fsync_ms,
        "fdatasync_calls": int(fdatasync_row.get("calls", 0)),
        "fdatasync_wall_ms": fdatasync_ms,
        "sync_wall_ms": round(fsync_ms + fdatasync_ms, 3),
    }


def run_strace_profiler_pass(bloodb_bin: Path, in_memory: bool = False) -> dict[str, Any]:
    http_port = pick_free_port()
    mongo_port = pick_free_port()
    while mongo_port == http_port:
        mongo_port = pick_free_port()
    data_dir = Path(tempfile.mkdtemp(prefix="bloodb_strace_mem_" if in_memory else "bloodb_strace_"))
    strace_out = Path(tempfile.mkdtemp(prefix="bloodb_strace_log_")) / "strace.txt"
    cmd = [
        "strace",
        "-c",
        "-w",
        "-f",
        "-o",
        str(strace_out),
        str(bloodb_bin.resolve()),
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        str(http_port),
        "--mongo-port",
        str(mongo_port),
    ]
    if in_memory:
        cmd.append("--in-memory")
        proc_cwd = str(data_dir)
    else:
        cmd.extend(["--data", str(data_dir)])
        proc_cwd = str(REPO_ROOT)
    proc = subprocess.Popen(
        cmd,
        cwd=proc_cwd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    rss_info: dict[str, int | None] = {"vm_rss_kb": None, "vm_hwm_kb": None}
    workload_res: dict[str, Any] = {}
    child_pid: int | None = None
    leftovers: list[str] = []
    try:
        wait_http_health("127.0.0.1", http_port, proc, timeout_s=20.0)
        child_pid = find_child_pid(proc.pid)
        workload_res = run_crud_workload("127.0.0.1", mongo_port, db="bloodb", rounds=5, timeout_s=20.0)
        rss_info = read_proc_rss_kb(child_pid or proc.pid)
    finally:
        if child_pid is None:
            child_pid = find_child_pid(proc.pid)
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGTERM)
            except OSError:
                pass
        elif proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.wait()
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass
        if in_memory and data_dir.exists():
            leftovers = [p.name for p in data_dir.iterdir()]
        shutil.rmtree(data_dir, ignore_errors=True)

    raw_strace = strace_out.read_text(encoding="utf-8", errors="replace") if strace_out.exists() else ""
    shutil.rmtree(strace_out.parent, ignore_errors=True)
    if leftovers:
        raise RuntimeError(f"bloodb --in-memory strace pass created host files: {leftovers}")
    parsed = parse_strace_c(raw_strace)
    return {
        "in_memory": in_memory,
        "workload_ok": bool(workload_res.get("ok")),
        "workload_ms": workload_res.get("elapsed_ms"),
        "rss": rss_info,
        "strace": parsed,
        "raw_strace_c": raw_strace,
    }


def _stop_mongoms_timed(proc: subprocess.Popen[str]) -> tuple[float, float]:
    t0 = time.perf_counter()
    internal_tear = stop_mongoms(proc)
    wall_tear = round((time.perf_counter() - t0) * 1000.0, 3)
    return float(internal_tear if internal_tear is not None else wall_tear), wall_tear


def main() -> int:
    parser = argparse.ArgumentParser(description="Run interleaved MongoDB vs BlooDB Wire benchmarks")
    parser.add_argument("--pairs", type=int, default=5, help="Number of interleaved pairs/triplets (default 5)")
    parser.add_argument("--bloodb-bin", default="dist/bloodb")
    parser.add_argument("--out-dir", default=".cache/mongo_compat/reports")
    args = parser.parse_args()
    if args.pairs <= 0:
        parser.error("--pairs must be >= 1")

    bloodb_bin = resolve_repo_path(args.bloodb_bin)
    if not bloodb_bin.is_file():
        raise FileNotFoundError(f"BlooDB binary not found: {bloodb_bin}")
    out_dir = resolve_repo_path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    probe_proc, probe_info = start_mongoms()
    stop_mongoms(probe_proc)

    bloodb_pkg_info = measure_bloodb_packaging(bloodb_bin)
    mongoms_dep_info = measure_npm_dep_tree_bytes(SCRIPT_DIR / "node_modules", "mongodb-memory-server")

    sys_info = {
        "nproc": os.cpu_count(),
        "cpu_model": read_cpu_model(),
        "kernel": platform.release(),
        "loadavg_1_5_15": [round(x, 2) for x in os.getloadavg()],
        "bloodb_bin": str(bloodb_bin),
        "bloodb_size_bytes": bloodb_bin.stat().st_size,
        "bloodb_packaging": bloodb_pkg_info,
        "mongod_bin": probe_info.get("binaryPath"),
        "mongod_size_bytes": probe_info.get("binarySizeBytes"),
        "mongo_version": probe_info.get("mongoVersion"),
        "mongoms_extracted_cache_bytes": dir_size_bytes(REPO_ROOT / ".cache" / "mongo_compat" / "mongoms"),
        "mongoms_node_modules_bytes": mongoms_dep_info["bytes"],
        "mongoms_node_modules_packages": mongoms_dep_info["packages"],
        "node_modules_bytes": dir_size_bytes(SCRIPT_DIR / "node_modules"),
    }

    # ---------------- BENCH 1: Startup + Ping + Teardown (interleaved triplets) ----------------
    print(f"[Bench 1] Startup + Ping + Teardown ({args.pairs} interleaved triplets: mongoms, bloodb_disk, bloodb_memory)...", file=sys.stderr)
    b1_mongoms: list[dict[str, Any]] = []
    b1_bloodb_disk: list[dict[str, Any]] = []
    b1_bloodb_memory: list[dict[str, Any]] = []

    for i in range(args.pairs):
        mp, minfo = start_mongoms()
        try:
            ping = run_ping("127.0.0.1", int(minfo["port"]))
            if not ping["ok"]:
                raise RuntimeError(f"mongoms ping failed on triplet {i}: {ping}")
        finally:
            m_tear, m_wall_tear = _stop_mongoms_timed(mp)
        b1_mongoms.append(
            {
                "triplet": i,
                "startup_ms": float(minfo["startupMs"]),
                "subprocess_startup_ms": float(minfo.get("subprocessStartupMs", minfo["startupMs"])),
                "ping_ms": float(ping["elapsed_ms"]),
                "teardown_ms": m_tear,
                "subprocess_teardown_ms": m_wall_tear,
                "total_ms": round(float(minfo["startupMs"]) + float(ping["elapsed_ms"]) + m_tear, 3),
                "subprocess_total_ms": round(float(minfo.get("subprocessStartupMs", minfo["startupMs"])) + float(ping["elapsed_ms"]) + m_wall_tear, 3),
            }
        )

        bp, bdata, _, b_mport, b_start = start_bloodb(bloodb_bin, in_memory=False)
        try:
            ping_b = run_ping("127.0.0.1", b_mport)
            if not ping_b["ok"]:
                raise RuntimeError(f"bloodb_disk ping failed on triplet {i}: {ping_b}")
        finally:
            b_tear, _ = stop_bloodb(bp, bdata)
        b1_bloodb_disk.append(
            {
                "triplet": i,
                "startup_ms": float(b_start),
                "ping_ms": float(ping_b["elapsed_ms"]),
                "teardown_ms": float(b_tear or 0.0),
                "total_ms": round(float(b_start) + float(ping_b["elapsed_ms"]) + float(b_tear or 0.0), 3),
            }
        )

        bm_p, bm_data, _, bm_mport, bm_start = start_bloodb(bloodb_bin, in_memory=True)
        try:
            ping_bm = run_ping("127.0.0.1", bm_mport)
            if not ping_bm["ok"]:
                raise RuntimeError(f"bloodb_memory ping failed on triplet {i}: {ping_bm}")
        finally:
            bm_tear, _ = stop_bloodb(bm_p, bm_data, verify_empty=True)
        b1_bloodb_memory.append(
            {
                "triplet": i,
                "startup_ms": float(bm_start),
                "ping_ms": float(ping_bm["elapsed_ms"]),
                "teardown_ms": float(bm_tear or 0.0),
                "total_ms": round(float(bm_start) + float(ping_bm["elapsed_ms"]) + float(bm_tear or 0.0), 3),
            }
        )

    # ---------------- BENCH 2: Full Lifecycle + OP_MSG CRUD Workload (interleaved quadruplets) ----------------
    print(f"[Bench 2] Full Lifecycle + OP_MSG CRUD Workload ({args.pairs} interleaved quadruplets: mongoms_default, mongoms_j_true, bloodb_disk, bloodb_memory)...", file=sys.stderr)
    b2_mongoms_default: list[dict[str, Any]] = []
    b2_mongoms_j_true: list[dict[str, Any]] = []
    b2_bloodb_disk: list[dict[str, Any]] = []
    b2_bloodb_memory: list[dict[str, Any]] = []

    for i in range(args.pairs):
        # 1) mongoms_default (WiredTiger w:1, j:false)
        mp, minfo = start_mongoms()
        try:
            w_m = run_crud_workload("127.0.0.1", int(minfo["port"]), db="bloodb", rounds=5, write_concern=None)
            if not w_m["ok"] or len(w_m["errors"]) != 0 or w_m["verified_final_counts"] != [12] * 5:
                raise RuntimeError(f"mongoms_default workload failed on quad {i}: {w_m}")
        finally:
            m_tear, m_wall_tear = _stop_mongoms_timed(mp)
        b2_mongoms_default.append(
            {
                "quad": i,
                "startup_ms": float(minfo["startupMs"]),
                "subprocess_startup_ms": float(minfo.get("subprocessStartupMs", minfo["startupMs"])),
                "workload_ms": float(w_m["elapsed_ms"]),
                "teardown_ms": m_tear,
                "subprocess_teardown_ms": m_wall_tear,
                "total_ms": round(float(minfo["startupMs"]) + float(w_m["elapsed_ms"]) + m_tear, 3),
                "subprocess_total_ms": round(float(minfo.get("subprocessStartupMs", minfo["startupMs"])) + float(w_m["elapsed_ms"]) + m_wall_tear, 3),
                "ops_total": w_m["ops_total"],
                "write_cmds": w_m["write_cmds"],
                "errors": len(w_m["errors"]),
                "verified_final_counts": w_m["verified_final_counts"],
            }
        )

        # 2) mongoms_j_true (WiredTiger w:1, j:true — per-write fdatasync durability parity)
        mp_j, minfo_j = start_mongoms()
        try:
            w_mj = run_crud_workload(
                "127.0.0.1", int(minfo_j["port"]), db="bloodb", rounds=5, write_concern={"w": 1, "j": True}
            )
            if not w_mj["ok"] or len(w_mj["errors"]) != 0 or w_mj["verified_final_counts"] != [12] * 5:
                raise RuntimeError(f"mongoms_j_true workload failed on quad {i}: {w_mj}")
        finally:
            mj_tear, mj_wall_tear = _stop_mongoms_timed(mp_j)
        b2_mongoms_j_true.append(
            {
                "quad": i,
                "startup_ms": float(minfo_j["startupMs"]),
                "subprocess_startup_ms": float(minfo_j.get("subprocessStartupMs", minfo_j["startupMs"])),
                "workload_ms": float(w_mj["elapsed_ms"]),
                "teardown_ms": mj_tear,
                "subprocess_teardown_ms": mj_wall_tear,
                "total_ms": round(float(minfo_j["startupMs"]) + float(w_mj["elapsed_ms"]) + mj_tear, 3),
                "subprocess_total_ms": round(float(minfo_j.get("subprocessStartupMs", minfo_j["startupMs"])) + float(w_mj["elapsed_ms"]) + mj_wall_tear, 3),
                "ops_total": w_mj["ops_total"],
                "write_cmds": w_mj["write_cmds"],
                "errors": len(w_mj["errors"]),
                "verified_final_counts": w_mj["verified_final_counts"],
            }
        )

        # 3) bloodb_disk (SyncMode.Stable WAL fsync)
        bp, bdata, _, b_mport, b_start = start_bloodb(bloodb_bin, in_memory=False)
        rss_b = {"vm_rss_kb": None, "vm_hwm_kb": None}
        try:
            w_b = run_crud_workload("127.0.0.1", b_mport, db="bloodb", rounds=5)
            rss_b = read_proc_rss_kb(bp.pid)
            if not w_b["ok"] or len(w_b["errors"]) != 0 or w_b["verified_final_counts"] != [12] * 5:
                raise RuntimeError(f"bloodb_disk workload failed on quad {i}: {w_b}")
        finally:
            b_tear, _ = stop_bloodb(bp, bdata)
        b2_bloodb_disk.append(
            {
                "quad": i,
                "startup_ms": float(b_start),
                "workload_ms": float(w_b["elapsed_ms"]),
                "teardown_ms": float(b_tear or 0.0),
                "total_ms": round(float(b_start) + float(w_b["elapsed_ms"]) + float(b_tear or 0.0), 3),
                "ops_total": w_b["ops_total"],
                "write_cmds": w_b["write_cmds"],
                "errors": len(w_b["errors"]),
                "verified_final_counts": w_b["verified_final_counts"],
                "vm_rss_kb": rss_b["vm_rss_kb"],
                "vm_hwm_kb": rss_b["vm_hwm_kb"],
            }
        )

        # 4) bloodb_memory (--in-memory via std.sys.MemFs, zero host disk writes)
        bm_p, bm_data, _, bm_mport, bm_start = start_bloodb(bloodb_bin, in_memory=True)
        rss_bm = {"vm_rss_kb": None, "vm_hwm_kb": None}
        try:
            w_bm = run_crud_workload("127.0.0.1", bm_mport, db="bloodb", rounds=5)
            rss_bm = read_proc_rss_kb(bm_p.pid)
            if not w_bm["ok"] or len(w_bm["errors"]) != 0 or w_bm["verified_final_counts"] != [12] * 5:
                raise RuntimeError(f"bloodb_memory workload failed on quad {i}: {w_bm}")
        finally:
            bm_tear, _ = stop_bloodb(bm_p, bm_data, verify_empty=True)
        b2_bloodb_memory.append(
            {
                "quad": i,
                "startup_ms": float(bm_start),
                "workload_ms": float(w_bm["elapsed_ms"]),
                "teardown_ms": float(bm_tear or 0.0),
                "total_ms": round(float(bm_start) + float(w_bm["elapsed_ms"]) + float(bm_tear or 0.0), 3),
                "ops_total": w_bm["ops_total"],
                "write_cmds": w_bm["write_cmds"],
                "errors": len(w_bm["errors"]),
                "verified_final_counts": w_bm["verified_final_counts"],
                "vm_rss_kb": rss_bm["vm_rss_kb"],
                "vm_hwm_kb": rss_bm["vm_hwm_kb"],
            }
        )

    # ---------------- BENCH 3: Real Mongoose App Suite (interleaved triplets) ----------------
    print(f"[Bench 3] Mongoose App Suite ({args.pairs} interleaved triplets: mongoms, bloodb_disk, bloodb_memory)...", file=sys.stderr)
    b3_mongoms: list[dict[str, Any]] = []
    b3_bloodb_disk: list[dict[str, Any]] = []
    b3_bloodb_memory: list[dict[str, Any]] = []

    for i in range(args.pairs):
        # 1) mongodb-memory-server (mongod 8.3.16)
        mp, minfo = start_mongoms()
        rss_m = {"vm_rss_kb": None, "vm_hwm_kb": None}
        try:
            mongod_pid = resolve_mongod_pid(minfo, mp.pid)
            uri = minfo["uri"].rstrip("/") + "/compat_mongoose_app"
            suite_m = run_suite_subprocess("mongoose_app", uri, 2000, sys.executable)
            m_cases, m_parity, m_errp = verify_mongoose_suite_cases(suite_m, "mongoms", i)
            if mongod_pid is not None:
                rss_m = read_proc_rss_kb(mongod_pid)
        finally:
            m_tear, m_wall_tear = _stop_mongoms_timed(mp)
        b3_mongoms.append(
            {
                "triplet": i,
                "startup_ms": float(minfo["startupMs"]),
                "subprocess_startup_ms": float(minfo.get("subprocessStartupMs", minfo["startupMs"])),
                "mongoose_suite_ms": float(suite_m["elapsed_ms"]),
                "teardown_ms": m_tear,
                "subprocess_teardown_ms": m_wall_tear,
                "total_ms": round(float(minfo["startupMs"]) + float(suite_m["elapsed_ms"]) + m_tear, 3),
                "subprocess_total_ms": round(float(minfo.get("subprocessStartupMs", minfo["startupMs"])) + float(suite_m["elapsed_ms"]) + m_wall_tear, 3),
                "vm_rss_kb": rss_m["vm_rss_kb"],
                "vm_hwm_kb": rss_m["vm_hwm_kb"],
                "cases_count": m_cases,
                "parity_ok": m_parity,
                "error_parity_ok": m_errp,
            }
        )

        # 2) dist/bloodb (disk, SyncMode.Stable, --port 0 --mongo-port 0 --ready-json)
        bp, bdata, _, b_mport, b_start = start_bloodb_ready_json(bloodb_bin, in_memory=False)
        rss_b = {"vm_rss_kb": None, "vm_hwm_kb": None}
        try:
            b_uri = f"mongodb://127.0.0.1:{b_mport}/compat_mongoose_app"
            suite_b = run_suite_subprocess("mongoose_app", b_uri, 2000, sys.executable)
            b_cases, b_parity, b_errp = verify_mongoose_suite_cases(suite_b, "bloodb_disk", i)
            rss_b = read_proc_rss_kb(bp.pid)
        finally:
            b_tear, _ = stop_bloodb(bp, bdata)
        b3_bloodb_disk.append(
            {
                "triplet": i,
                "startup_ms": float(b_start),
                "mongoose_suite_ms": float(suite_b["elapsed_ms"]),
                "teardown_ms": float(b_tear or 0.0),
                "total_ms": round(float(b_start) + float(suite_b["elapsed_ms"]) + float(b_tear or 0.0), 3),
                "vm_rss_kb": rss_b["vm_rss_kb"],
                "vm_hwm_kb": rss_b["vm_hwm_kb"],
                "cases_count": b_cases,
                "parity_ok": b_parity,
                "error_parity_ok": b_errp,
            }
        )

        # 3) dist/bloodb --in-memory (MemFs, --port 0 --mongo-port 0 --ready-json)
        bm_p, bm_data, _, bm_mport, bm_start = start_bloodb_ready_json(bloodb_bin, in_memory=True)
        rss_bm = {"vm_rss_kb": None, "vm_hwm_kb": None}
        try:
            bm_uri = f"mongodb://127.0.0.1:{bm_mport}/compat_mongoose_app"
            suite_bm = run_suite_subprocess("mongoose_app", bm_uri, 2000, sys.executable)
            bm_cases, bm_parity, bm_errp = verify_mongoose_suite_cases(suite_bm, "bloodb_memory", i)
            rss_bm = read_proc_rss_kb(bm_p.pid)
        finally:
            bm_tear, _ = stop_bloodb(bm_p, bm_data, verify_empty=True)
        b3_bloodb_memory.append(
            {
                "triplet": i,
                "startup_ms": float(bm_start),
                "mongoose_suite_ms": float(suite_bm["elapsed_ms"]),
                "teardown_ms": float(bm_tear or 0.0),
                "total_ms": round(float(bm_start) + float(suite_bm["elapsed_ms"]) + float(bm_tear or 0.0), 3),
                "vm_rss_kb": rss_bm["vm_rss_kb"],
                "vm_hwm_kb": rss_bm["vm_hwm_kb"],
                "cases_count": bm_cases,
                "parity_ok": bm_parity,
                "error_parity_ok": bm_errp,
            }
        )

    # ---------------- SEPARATE NON-REPORTED PROFILER PASSES (strace -c -w -f) ----------------
    print("[Profiler] Running separate strace -c -w -f passes on BlooDB disk and --in-memory...", file=sys.stderr)
    profiler_disk = run_strace_profiler_pass(bloodb_bin, in_memory=False)
    profiler_memory = run_strace_profiler_pass(bloodb_bin, in_memory=True)
    if not profiler_memory["workload_ok"]:
        raise RuntimeError("bloodb --in-memory strace profiler workload failed")
    if profiler_memory["strace"]["fsync_calls"] != 0 or profiler_memory["strace"]["fdatasync_calls"] != 0:
        raise RuntimeError(
            f"Expected 0 fsync/fdatasync calls in --in-memory mode, got {profiler_memory['strace']}"
        )

    b1_sum = {
        "mongoms": summarize_metrics(b1_mongoms, ["startup_ms", "subprocess_startup_ms", "ping_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"]),
        "bloodb_disk": summarize_metrics(b1_bloodb_disk, ["startup_ms", "ping_ms", "teardown_ms", "total_ms"]),
        "bloodb_memory": summarize_metrics(b1_bloodb_memory, ["startup_ms", "ping_ms", "teardown_ms", "total_ms"]),
    }
    b2_sum = {
        "mongoms_default": summarize_metrics(b2_mongoms_default, ["startup_ms", "subprocess_startup_ms", "workload_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"]),
        "mongoms_j_true": summarize_metrics(b2_mongoms_j_true, ["startup_ms", "subprocess_startup_ms", "workload_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms"]),
        "bloodb_disk": summarize_metrics(b2_bloodb_disk, ["startup_ms", "workload_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"]),
        "bloodb_memory": summarize_metrics(b2_bloodb_memory, ["startup_ms", "workload_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"]),
    }
    b3_sum = {
        "mongoms": summarize_metrics(b3_mongoms, ["startup_ms", "subprocess_startup_ms", "mongoose_suite_ms", "teardown_ms", "subprocess_teardown_ms", "total_ms", "subprocess_total_ms", "vm_hwm_kb", "vm_rss_kb"]),
        "bloodb_disk": summarize_metrics(b3_bloodb_disk, ["startup_ms", "mongoose_suite_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"]),
        "bloodb_memory": summarize_metrics(b3_bloodb_memory, ["startup_ms", "mongoose_suite_ms", "teardown_ms", "total_ms", "vm_hwm_kb", "vm_rss_kb"]),
    }

    all_ok = (
        bool(profiler_disk.get("workload_ok"))
        and bool(profiler_memory.get("workload_ok"))
        and all(r["errors"] == 0 for r in b2_mongoms_default)
        and all(r["errors"] == 0 for r in b2_mongoms_j_true)
        and all(r["errors"] == 0 for r in b2_bloodb_disk)
        and all(r["errors"] == 0 for r in b2_bloodb_memory)
        and all(r["cases_count"] == 13 for r in b3_mongoms)
        and all(r["cases_count"] == 13 for r in b3_bloodb_disk)
        and all(r["cases_count"] == 13 for r in b3_bloodb_memory)
    )
    verdict_b1_disk = compute_range_verdict(b1_sum["bloodb_disk"]["total_ms"], b1_sum["mongoms"]["total_ms"], all_ok=True)
    verdict_b1_memory = compute_range_verdict(b1_sum["bloodb_memory"]["total_ms"], b1_sum["mongoms"]["total_ms"], all_ok=True)
    verdict_disk_vs_default = compute_range_verdict(b2_sum["bloodb_disk"]["total_ms"], b2_sum["mongoms_default"]["total_ms"], all_ok=all_ok)
    verdict_disk_vs_j_true = compute_range_verdict(b2_sum["bloodb_disk"]["total_ms"], b2_sum["mongoms_j_true"]["total_ms"], all_ok=all_ok)
    verdict_mem_vs_default = compute_range_verdict(b2_sum["bloodb_memory"]["total_ms"], b2_sum["mongoms_default"]["total_ms"], all_ok=all_ok)
    verdict_mem_vs_j_true = compute_range_verdict(b2_sum["bloodb_memory"]["total_ms"], b2_sum["mongoms_j_true"]["total_ms"], all_ok=all_ok)
    verdict_disk_workload_vs_default = compute_range_verdict(b2_sum["bloodb_disk"]["workload_ms"], b2_sum["mongoms_default"]["workload_ms"], all_ok=all_ok)
    verdict_disk_workload_vs_j_true = compute_range_verdict(b2_sum["bloodb_disk"]["workload_ms"], b2_sum["mongoms_j_true"]["workload_ms"], all_ok=all_ok)
    verdict_mem_workload_vs_default = compute_range_verdict(b2_sum["bloodb_memory"]["workload_ms"], b2_sum["mongoms_default"]["workload_ms"], all_ok=all_ok)
    verdict_mem_workload_vs_disk = compute_range_verdict(b2_sum["bloodb_memory"]["workload_ms"], b2_sum["bloodb_disk"]["workload_ms"], all_ok=all_ok)

    verdict_b3_disk_vs_mongoms = compute_range_verdict(b3_sum["bloodb_disk"]["total_ms"], b3_sum["mongoms"]["total_ms"], all_ok=all_ok)
    verdict_b3_mem_vs_mongoms = compute_range_verdict(b3_sum["bloodb_memory"]["total_ms"], b3_sum["mongoms"]["total_ms"], all_ok=all_ok)
    verdict_b3_disk_suite_vs_mongoms = compute_range_verdict(b3_sum["bloodb_disk"]["mongoose_suite_ms"], b3_sum["mongoms"]["mongoose_suite_ms"], all_ok=all_ok)
    verdict_b3_mem_suite_vs_mongoms = compute_range_verdict(b3_sum["bloodb_memory"]["mongoose_suite_ms"], b3_sum["mongoms"]["mongoose_suite_ms"], all_ok=all_ok)
    verdict_b3_mem_vs_disk = compute_range_verdict(b3_sum["bloodb_memory"]["total_ms"], b3_sum["bloodb_disk"]["total_ms"], all_ok=all_ok)

    fsync_calls = profiler_disk["strace"]["fsync_calls"]
    fdatasync_calls = profiler_disk["strace"]["fdatasync_calls"]
    fsync_wall_ms = profiler_disk["strace"]["fsync_wall_ms"]
    fdatasync_wall_ms = profiler_disk["strace"]["fdatasync_wall_ms"]
    sync_calls = fsync_calls + fdatasync_calls
    sync_wall_ms = profiler_disk["strace"]["sync_wall_ms"]
    unstraced_disk_med = b2_sum["bloodb_disk"]["workload_ms"]["median"]

    mem_fsync_calls = profiler_memory["strace"]["fsync_calls"]
    mem_fdatasync_calls = profiler_memory["strace"]["fdatasync_calls"]
    mem_sync_calls = mem_fsync_calls + mem_fdatasync_calls
    mem_sync_wall_ms = profiler_memory["strace"]["sync_wall_ms"]
    unstraced_mem_med = b2_sum["bloodb_memory"]["workload_ms"]["median"]

    idle_syscalls = {"futex", "epoll_pwait2", "epoll_pwait", "epoll_wait", "poll", "ppoll", "nanosleep", "clock_nanosleep"}
    active_disk = sorted(
        (r for r in profiler_disk["strace"]["rows"] if r["syscall"] not in idle_syscalls),
        key=lambda r: r["seconds"],
        reverse=True,
    )
    active_mem = sorted(
        (r for r in profiler_memory["strace"]["rows"] if r["syscall"] not in idle_syscalls),
        key=lambda r: r["seconds"],
        reverse=True,
    )
    top_active_disk = active_disk[0] if active_disk else None
    top_active_mem = active_mem[0] if active_mem else None
    top_disk_note = (
        f"; top disk active syscall: {top_active_disk['syscall']} ({top_active_disk['calls']} calls, {top_active_disk['seconds']*1000:.2f} ms)"
        if top_active_disk
        else ""
    )
    top_mem_note = (
        f"; top memory active syscall: {top_active_mem['syscall']} ({top_active_mem['calls']} calls, {top_active_mem['seconds']*1000:.2f} ms)"
        if top_active_mem
        else ""
    )
    primary_limiter = (
        f"disk: synchronous single-connection OP_MSG roundtrips + WAL fsync/fdatasync durability "
        f"({sync_calls} sync calls, {sync_wall_ms:.2f} ms wall time in strace -c -w vs "
        f"{unstraced_disk_med:.2f} ms un-straced workload){top_disk_note}; "
        f"in-memory: pure synchronous single-connection OP_MSG TCP/BSON roundtrips with 0 sync calls "
        f"({unstraced_mem_med:.2f} ms un-straced workload){top_mem_note}"
    )

    speedup_b1_disk = round(b1_sum["mongoms"]["total_ms"]["median"] / b1_sum["bloodb_disk"]["total_ms"]["median"], 2)
    speedup_b1_mem = round(b1_sum["mongoms"]["total_ms"]["median"] / b1_sum["bloodb_memory"]["total_ms"]["median"], 2)
    speedup_b2_disk_vs_default = round(b2_sum["mongoms_default"]["total_ms"]["median"] / b2_sum["bloodb_disk"]["total_ms"]["median"], 2)
    speedup_b2_disk_vs_j_true = round(b2_sum["mongoms_j_true"]["total_ms"]["median"] / b2_sum["bloodb_disk"]["total_ms"]["median"], 2)
    speedup_b2_mem_vs_default = round(b2_sum["mongoms_default"]["total_ms"]["median"] / b2_sum["bloodb_memory"]["total_ms"]["median"], 2)
    speedup_b2_mem_vs_j_true = round(b2_sum["mongoms_j_true"]["total_ms"]["median"] / b2_sum["bloodb_memory"]["total_ms"]["median"], 2)
    speedup_b2_mem_workload_vs_default = round(b2_sum["mongoms_default"]["workload_ms"]["median"] / b2_sum["bloodb_memory"]["workload_ms"]["median"], 2)
    speedup_b3_disk_vs_mongoms = round(b3_sum["mongoms"]["total_ms"]["median"] / b3_sum["bloodb_disk"]["total_ms"]["median"], 2)
    speedup_b3_mem_vs_mongoms = round(b3_sum["mongoms"]["total_ms"]["median"] / b3_sum["bloodb_memory"]["total_ms"]["median"], 2)
    ops_count = b2_bloodb_disk[0]["ops_total"]

    report = {
        "pairs": args.pairs,
        "system": sys_info,
        "bench1": {
            "summary": b1_sum,
            "runs": {"mongoms": b1_mongoms, "bloodb_disk": b1_bloodb_disk, "bloodb_memory": b1_bloodb_memory},
            "verdicts": {"bloodb_disk": verdict_b1_disk, "bloodb_memory": verdict_b1_memory},
        },
        "bench2": {
            "summary": b2_sum,
            "runs": {
                "mongoms_default": b2_mongoms_default,
                "mongoms_j_true": b2_mongoms_j_true,
                "bloodb_disk": b2_bloodb_disk,
                "bloodb_memory": b2_bloodb_memory,
            },
            "verdicts": {
                "disk_total_vs_mongoms_default": verdict_disk_vs_default,
                "disk_total_vs_mongoms_j_true": verdict_disk_vs_j_true,
                "memory_total_vs_mongoms_default": verdict_mem_vs_default,
                "memory_total_vs_mongoms_j_true": verdict_mem_vs_j_true,
                "disk_workload_vs_mongoms_default": verdict_disk_workload_vs_default,
                "disk_workload_vs_mongoms_j_true": verdict_disk_workload_vs_j_true,
                "memory_workload_vs_mongoms_default": verdict_mem_workload_vs_default,
                "memory_workload_vs_bloodb_disk": verdict_mem_workload_vs_disk,
            },
        },
        "bench3": {
            "summary": b3_sum,
            "runs": {"mongoms": b3_mongoms, "bloodb_disk": b3_bloodb_disk, "bloodb_memory": b3_bloodb_memory},
            "verdicts": {
                "disk_total_vs_mongoms": verdict_b3_disk_vs_mongoms,
                "memory_total_vs_mongoms": verdict_b3_mem_vs_mongoms,
                "disk_suite_vs_mongoms": verdict_b3_disk_suite_vs_mongoms,
                "memory_suite_vs_mongoms": verdict_b3_mem_suite_vs_mongoms,
                "memory_total_vs_disk": verdict_b3_mem_vs_disk,
            },
        },
        "profiler_strace": profiler_disk,
        "profiler_strace_memory": profiler_memory,
        "verdict": verdict_disk_vs_j_true,
        "verdict_vs_mongoms_default": verdict_disk_vs_default,
        "verdict_vs_mongoms_j_true": verdict_disk_vs_j_true,
        "verdict_memory_vs_mongoms_default": verdict_mem_vs_default,
        "primary_limiter": primary_limiter,
        "speedup_bench1_x": speedup_b1_disk,
        "speedup_bench1_memory_x": speedup_b1_mem,
        "speedup_bench2_vs_default_x": speedup_b2_disk_vs_default,
        "speedup_bench2_vs_j_true_x": speedup_b2_disk_vs_j_true,
        "speedup_bench2_memory_vs_default_x": speedup_b2_mem_vs_default,
        "speedup_bench2_memory_vs_j_true_x": speedup_b2_mem_vs_j_true,
        "speedup_bench2_memory_workload_vs_default_x": speedup_b2_mem_workload_vs_default,
        "speedup_bench3_disk_vs_mongoms_x": speedup_b3_disk_vs_mongoms,
        "speedup_bench3_memory_vs_mongoms_x": speedup_b3_mem_vs_mongoms,
    }

    pkg_b = sys_info["bloodb_packaging"]
    md_lines = [
        "# MongoDB Wire Lifecycle & OP_MSG Benchmark Summary",
        "",
        f"- **Verdict (`bloodb_disk` Total vs `mongoms_default` j:false)**: `{verdict_disk_vs_default}` ({speedup_b2_disk_vs_default:.2f}x)",
        f"- **Verdict (`bloodb_disk` Total vs `mongoms_j_true` j:true parity)**: `{verdict_disk_vs_j_true}` ({speedup_b2_disk_vs_j_true:.2f}x)",
        f"- **Verdict (`bloodb_memory` Total vs `mongoms_default` j:false)**: `{verdict_mem_vs_default}` ({speedup_b2_mem_vs_default:.2f}x); Workload vs `mongoms_default`: `{verdict_mem_workload_vs_default}` ({speedup_b2_mem_workload_vs_default:.2f}x)",
        f"- **Verdict (Bench 3 Mongoose 13-Case App Suite Total)**: `bloodb_disk` vs `mongoms` `{verdict_b3_disk_vs_mongoms}` ({speedup_b3_disk_vs_mongoms:.2f}x); `bloodb_memory` vs `mongoms` `{verdict_b3_mem_vs_mongoms}` ({speedup_b3_mem_vs_mongoms:.2f}x)",
        (
            f"- **Headline Figure**: Bench 1 ({args.pairs} triplets): "
            f"`mongoms` {fmt_stat(b1_sum['mongoms']['total_ms'])} vs "
            f"`bloodb_disk` {fmt_stat(b1_sum['bloodb_disk']['total_ms'])} (**{speedup_b1_disk:.2f}x**, `{verdict_b1_disk}`) vs "
            f"`bloodb_memory` {fmt_stat(b1_sum['bloodb_memory']['total_ms'])} (**{speedup_b1_mem:.2f}x**, `{verdict_b1_memory}`); "
            f"Bench 2 {ops_count}-op OP_MSG CRUD ({args.pairs} quadruplets): "
            f"`mongoms_default` {fmt_stat(b2_sum['mongoms_default']['total_ms'])}, "
            f"`mongoms_j_true` {fmt_stat(b2_sum['mongoms_j_true']['total_ms'])}, "
            f"`bloodb_disk` {fmt_stat(b2_sum['bloodb_disk']['total_ms'])}, "
            f"`bloodb_memory` {fmt_stat(b2_sum['bloodb_memory']['total_ms'])}; "
            f"Bench 3 Mongoose App Suite ({args.pairs} triplets): "
            f"`mongoms` {fmt_stat(b3_sum['mongoms']['total_ms'])} vs "
            f"`bloodb_disk` {fmt_stat(b3_sum['bloodb_disk']['total_ms'])} (**{speedup_b3_disk_vs_mongoms:.2f}x**) vs "
            f"`bloodb_memory` {fmt_stat(b3_sum['bloodb_memory']['total_ms'])} (**{speedup_b3_mem_vs_mongoms:.2f}x**)."
        ),
        "",
        "## System, Download & Binary Footprint",
        f"- Host: {sys_info['nproc']} vCPUs (`{sys_info['cpu_model']}`), Linux `{sys_info['kernel']}`, load `{sys_info['loadavg_1_5_15']}`",
        f"- `dist/bloodb` (native): {sys_info['bloodb_size_bytes'] / (1024*1024):.2f} MiB ({sys_info['bloodb_size_bytes']} bytes)",
        f"- Portable `bloodb` (`dist/bloodb.cgi`): {pkg_b['portable_binary_bytes'] / (1024*1024):.2f} MiB ({pkg_b['portable_binary_bytes']} bytes); release tarball `{pkg_b['release_tarball_name']}`: {pkg_b['release_tarball_bytes'] / (1024*1024):.2f} MiB ({pkg_b['release_tarball_bytes']} bytes); `npm` package: {pkg_b['npm_unpacked_bytes'] / 1024:.2f} KiB unpacked ({pkg_b['npm_unpacked_bytes']} bytes), {pkg_b['npm_pack_tgz_bytes'] / 1024:.2f} KiB `.tgz` ({pkg_b['npm_pack_tgz_bytes']} bytes, {pkg_b['npm_dependencies_count']} dependencies)",
        f"- `mongod` ({sys_info['mongo_version']}): {sys_info['mongod_size_bytes'] / (1024*1024):.2f} MiB ({sys_info['mongod_size_bytes']} bytes)",
        f"- Extracted `mongod` binary cache (`.cache/mongo_compat/mongoms`): {sys_info['mongoms_extracted_cache_bytes'] / (1024*1024):.2f} MiB; `mongodb-memory-server` transitive `node_modules` ({sys_info['mongoms_node_modules_packages']} packages): {sys_info['mongoms_node_modules_bytes'] / (1024*1024):.2f} MiB; full `mongo_compat/node_modules`: {sys_info['node_modules_bytes'] / (1024*1024):.2f} MiB",
        "",
        f"## Bench 1: Startup + Ping + Teardown ({args.pairs} interleaved triplets)",
        "",
        "| Target | Startup | Subprocess Startup | Ping | Teardown | Total (internal start/stop) | Subprocess Wall Total |",
        "|---|---|---|---|---|---|---|",
        (
            f"| `mongodb-memory-server` | {fmt_stat(b1_sum['mongoms']['startup_ms'])} | "
            f"{fmt_stat(b1_sum['mongoms']['subprocess_startup_ms'])} | {fmt_stat(b1_sum['mongoms']['ping_ms'])} | "
            f"{fmt_stat(b1_sum['mongoms']['teardown_ms'])} | {fmt_stat(b1_sum['mongoms']['total_ms'])} | "
            f"{fmt_stat(b1_sum['mongoms']['subprocess_total_ms'])} |"
        ),
        (
            f"| `dist/bloodb` (`disk`) | {fmt_stat(b1_sum['bloodb_disk']['startup_ms'])} | "
            f"{fmt_stat(b1_sum['bloodb_disk']['startup_ms'])} | {fmt_stat(b1_sum['bloodb_disk']['ping_ms'])} | "
            f"{fmt_stat(b1_sum['bloodb_disk']['teardown_ms'])} | {fmt_stat(b1_sum['bloodb_disk']['total_ms'])} | "
            f"{fmt_stat(b1_sum['bloodb_disk']['total_ms'])} |"
        ),
        (
            f"| `dist/bloodb --in-memory` | {fmt_stat(b1_sum['bloodb_memory']['startup_ms'])} | "
            f"{fmt_stat(b1_sum['bloodb_memory']['startup_ms'])} | {fmt_stat(b1_sum['bloodb_memory']['ping_ms'])} | "
            f"{fmt_stat(b1_sum['bloodb_memory']['teardown_ms'])} | {fmt_stat(b1_sum['bloodb_memory']['total_ms'])} | "
            f"{fmt_stat(b1_sum['bloodb_memory']['total_ms'])} |"
        ),
        "",
        f"## Bench 2: Start + {ops_count}-op OP_MSG CRUD Workload (5 rounds, ~80 write cmds) + Verify + Stop ({args.pairs} interleaved quadruplets)",
        "",
        "| Target | Startup | Workload ({ops_count} ops) | Teardown | Total | Errors | Verified Counts |".format(ops_count=ops_count),
        "|---|---|---|---|---|---|---|",
        (
            f"| `mongoms_default` (`w:1`, `j:false`) | {fmt_stat(b2_sum['mongoms_default']['startup_ms'])} | "
            f"{fmt_stat(b2_sum['mongoms_default']['workload_ms'])} | {fmt_stat(b2_sum['mongoms_default']['teardown_ms'])} | "
            f"{fmt_stat(b2_sum['mongoms_default']['total_ms'])} | 0/{args.pairs} runs | `[12, 12, 12, 12, 12]` |"
        ),
        (
            f"| `mongoms_j_true` (`w:1`, `j:true` parity) | {fmt_stat(b2_sum['mongoms_j_true']['startup_ms'])} | "
            f"{fmt_stat(b2_sum['mongoms_j_true']['workload_ms'])} | {fmt_stat(b2_sum['mongoms_j_true']['teardown_ms'])} | "
            f"{fmt_stat(b2_sum['mongoms_j_true']['total_ms'])} | 0/{args.pairs} runs | `[12, 12, 12, 12, 12]` |"
        ),
        (
            f"| `dist/bloodb` (`disk`, `SyncMode.Stable`) | {fmt_stat(b2_sum['bloodb_disk']['startup_ms'])} | "
            f"{fmt_stat(b2_sum['bloodb_disk']['workload_ms'])} | {fmt_stat(b2_sum['bloodb_disk']['teardown_ms'])} | "
            f"{fmt_stat(b2_sum['bloodb_disk']['total_ms'])} | 0/{args.pairs} runs | `[12, 12, 12, 12, 12]` |"
        ),
        (
            f"| `dist/bloodb --in-memory` (`MemFs`) | {fmt_stat(b2_sum['bloodb_memory']['startup_ms'])} | "
            f"{fmt_stat(b2_sum['bloodb_memory']['workload_ms'])} | {fmt_stat(b2_sum['bloodb_memory']['teardown_ms'])} | "
            f"{fmt_stat(b2_sum['bloodb_memory']['total_ms'])} | 0/{args.pairs} runs | `[12, 12, 12, 12, 12]` |"
        ),
        "",
        f"- Workload-only verdicts (`bloodb_disk`): vs `mongoms_default` `{verdict_disk_workload_vs_default}`; vs `mongoms_j_true` `{verdict_disk_workload_vs_j_true}`.",
        f"- Workload-only verdicts (`bloodb_memory`): vs `mongoms_default` `{verdict_mem_workload_vs_default}`; vs `bloodb_disk` `{verdict_mem_workload_vs_disk}`.",
        f"- BlooDB Disk Peak RSS (`VmHWM` across Bench 2): {fmt_stat(b2_sum['bloodb_disk'].get('vm_hwm_kb'), 'KiB')}",
        f"- BlooDB In-Memory Peak RSS (`VmHWM` across Bench 2): {fmt_stat(b2_sum['bloodb_memory'].get('vm_hwm_kb'), 'KiB')}",
        "",
        f"## Bench 3: Real Mongoose App Suite (13 cases, {args.pairs} interleaved triplets)",
        "",
        "| Target | Startup | Mongoose Suite (13 cases) | Teardown | Total | Peak RSS (`VmHWM`) | Cases Verified |",
        "|---|---|---|---|---|---|---|",
        (
            f"| `mongodb-memory-server` (`mongod {sys_info['mongo_version']}`) | {fmt_stat(b3_sum['mongoms']['startup_ms'])} | "
            f"{fmt_stat(b3_sum['mongoms']['mongoose_suite_ms'])} | {fmt_stat(b3_sum['mongoms']['teardown_ms'])} | "
            f"{fmt_stat(b3_sum['mongoms']['total_ms'])} | {fmt_stat(b3_sum['mongoms'].get('vm_hwm_kb'), 'KiB')} | 13/13 x {args.pairs} |"
        ),
        (
            f"| `dist/bloodb` (`disk`, `--ready-json`) | {fmt_stat(b3_sum['bloodb_disk']['startup_ms'])} | "
            f"{fmt_stat(b3_sum['bloodb_disk']['mongoose_suite_ms'])} | {fmt_stat(b3_sum['bloodb_disk']['teardown_ms'])} | "
            f"{fmt_stat(b3_sum['bloodb_disk']['total_ms'])} | {fmt_stat(b3_sum['bloodb_disk'].get('vm_hwm_kb'), 'KiB')} | 13/13 x {args.pairs} |"
        ),
        (
            f"| `dist/bloodb --in-memory` (`--ready-json`) | {fmt_stat(b3_sum['bloodb_memory']['startup_ms'])} | "
            f"{fmt_stat(b3_sum['bloodb_memory']['mongoose_suite_ms'])} | {fmt_stat(b3_sum['bloodb_memory']['teardown_ms'])} | "
            f"{fmt_stat(b3_sum['bloodb_memory']['total_ms'])} | {fmt_stat(b3_sum['bloodb_memory'].get('vm_hwm_kb'), 'KiB')} | 13/13 x {args.pairs} |"
        ),
        "",
        f"- Bench 3 Total verdicts: `bloodb_disk` vs `mongoms` `{verdict_b3_disk_vs_mongoms}` (**{speedup_b3_disk_vs_mongoms:.2f}x**); `bloodb_memory` vs `mongoms` `{verdict_b3_mem_vs_mongoms}` (**{speedup_b3_mem_vs_mongoms:.2f}x**); `bloodb_memory` vs `bloodb_disk` `{verdict_b3_mem_vs_disk}`.",
        f"- Bench 3 Suite-only verdicts: `bloodb_disk` vs `mongoms` `{verdict_b3_disk_suite_vs_mongoms}`; `bloodb_memory` vs `mongoms` `{verdict_b3_mem_suite_vs_mongoms}`.",
        "",
        "## Separate Profiler Passes (`strace -c -w -f` wall-clock during Bench 2)",
        f"- `dist/bloodb` (disk): `fsync` `{fsync_calls}` calls (`{fsync_wall_ms:.2f}` ms); `fdatasync` `{fdatasync_calls}` calls (`{fdatasync_wall_ms:.2f}` ms); combined sync `{sync_wall_ms:.2f}` ms vs `{unstraced_disk_med:.2f}` ms un-straced median; RSS (`VmRSS` / `VmHWM`): {profiler_disk['rss'].get('vm_rss_kb')} KiB / {profiler_disk['rss'].get('vm_hwm_kb')} KiB",
        f"- `dist/bloodb --in-memory`: `fsync` `{mem_fsync_calls}` calls; `fdatasync` `{mem_fdatasync_calls}` calls; combined sync `{mem_sync_wall_ms:.2f}` ms vs `{unstraced_mem_med:.2f}` ms un-straced median; RSS (`VmRSS` / `VmHWM`): {profiler_memory['rss'].get('vm_rss_kb')} KiB / {profiler_memory['rss'].get('vm_hwm_kb')} KiB",
        "",
        "### `dist/bloodb` (disk) `strace -c -w -f`",
        "```text",
        profiler_disk["raw_strace_c"].strip(),
        "```",
        "",
        "### `dist/bloodb --in-memory` `strace -c -w -f`",
        "```text",
        profiler_memory["raw_strace_c"].strip(),
        "```",
        "",
        "## Benchmark Checklist (7 Mandatory Questions)",
        f"1. **Why not double? (Primary Limiter)**: {primary_limiter}.",
        (
            "2. **Both sides tuned identically?**: Fresh tmpdir per run and identical "
            f"{ops_count}-op `OP_MSG` sequence with `TCP_NODELAY`. `mongoms_default` runs WiredTiger's default "
            "`{w: 1, j: false}` (group-commit journal without per-write `fdatasync`); `mongoms_j_true` enforces "
            "`{w: 1, j: true}` per-write journal `fdatasync` parity with `bloodb_disk` (`SyncMode.Stable`); "
            "`bloodb_memory` runs opt-in `--in-memory` (`std.sys.MemFs`, `0` host disk files, `0` sync syscalls)."
        ),
        (
            f"3. **Physical limits arithmetic**: `bloodb_disk` executes {sync_calls} sync calls ({sync_wall_ms:.2f} ms wall time under `strace -c -w`) "
            f"for ~80 write commands (~1 sync per durable WAL frame/DDL op); `bloodb_memory` executes {mem_sync_calls} sync calls "
            f"(leaving only synchronous TCP/BSON roundtrips in {unstraced_mem_med:.2f} ms)."
        ),
        f"4. **Errors or silent degradation?**: Verified `errors == 0` on all {args.pairs}/{args.pairs} interleaved quadruplets in Bench 2 and 13/13 Mongoose cases (12 parity + 1 error_parity) on all {args.pairs}/{args.pairs} interleaved triplets in Bench 3.",
        (
            f"5. **Reproducibility**: {args.pairs} interleaved quadruplets/triplets reported with median and min–max range; "
            f"non-overlapping range verdicts: Bench 2 `bloodb_disk` vs `mongoms_default` total=`{verdict_disk_vs_default}`, "
            f"`bloodb_disk` vs `mongoms_j_true` total=`{verdict_disk_vs_j_true}`, "
            f"`bloodb_memory` vs `mongoms_default` total=`{verdict_mem_vs_default}`; "
            f"Bench 3 Mongoose `bloodb_disk` vs `mongoms` total=`{verdict_b3_disk_vs_mongoms}`, "
            f"`bloodb_memory` vs `mongoms` total=`{verdict_b3_mem_vs_mongoms}`."
        ),
        "6. **End-to-end relevance**: Full subprocess start + real TCP `OP_MSG` wire framing + CRUD / Mongoose v9 ODM suite + payload verification + teardown measured.",
        "7. **Work inside timer?**: Bench 2 verified `find` `[3, 4, 5, 6, 7]` values, `count == 12`, post-update `n >= 100` & `updated == True`, and post-delete absence inside the timed window before `drop`; Bench 3 verified all 13 Mongoose app cases inside `mongoose_suite_ms`.",
        "",
    ]

    json_path = out_dir / "bench_report.json"
    md_path = out_dir / "bench_summary.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_path.write_text("\n".join(md_lines), encoding="utf-8")

    print("\n" + "\n".join(md_lines[:40]), file=sys.stderr)
    print(f"Benchmark reports written:\n  - {json_path}\n  - {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
