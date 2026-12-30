#!/usr/bin/env python3
"""Run symmetric MongoDB Wire compatibility suites against Real MongoDB and/or BlooDB."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from compat_coverage import (  # noqa: E402
    CoverageValidationError,
    DEFAULT_CATALOG_REL,
    DEFAULT_COVERAGE_REL,
    DEFAULT_DOCS_REL,
    DEFAULT_README_REL,
    evaluate_catalog,
    read_bloodb_package_version,
    render_compatibility_md,
    update_readme_text,
)
from normalizer import build_diff_report, render_markdown_report  # noqa: E402


def resolve_repo_path(raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (REPO_ROOT / p)


def detect_venv_python() -> str:
    venv_py = REPO_ROOT / ".cache" / "mongo_compat" / "venv" / "bin" / "python"
    if venv_py.is_file() and os.access(venv_py, os.X_OK):
        return str(venv_py)
    return sys.executable


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _kill_proc_group(proc: subprocess.Popen[Any]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def wait_http_health(host: str, port: int, proc: subprocess.Popen[Any], timeout_s: float = 15.0) -> None:
    deadline = time.perf_counter() + timeout_s
    url = f"http://{host}:{port}/health"
    while time.perf_counter() < deadline:
        if proc.poll() is not None:
            stderr = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"BlooDB exited early with code {proc.returncode}: {stderr}")
        try:
            with urllib.request.urlopen(url, timeout=0.5) as resp:
                if resp.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            pass
        time.sleep(0.001)
    raise TimeoutError(f"Timed out waiting for BlooDB /health on {host}:{port}")


def start_mongoms(timeout_s: float = 30.0) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    env = os.environ.copy()
    env.setdefault("MONGOMS_DOWNLOAD_DIR", str(REPO_ROOT / ".cache" / "mongo_compat" / "mongoms"))
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        ["node", str(SCRIPT_DIR / "start_mongoms.mjs")],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert proc.stdout is not None
        ready, _, _ = select.select([proc.stdout], [], [], timeout_s)
        if not ready:
            raise TimeoutError(f"Timed out after {timeout_s}s waiting for start_mongoms.mjs ready line")
        line = proc.stdout.readline()
        if not line:
            stderr = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"start_mongoms.mjs failed to start (rc={proc.poll()}): {stderr}")
        info = json.loads(line)
        info["subprocessStartupMs"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return proc, info
    except Exception:
        _kill_proc_group(proc)
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        raise


def stop_mongoms(proc: subprocess.Popen[str] | None, timeout_s: float = 15.0) -> float | None:
    if proc is None:
        return None
    teardown_ms = None
    try:
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.stdin = None
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
            proc.stdout = None
        proc.wait(timeout=timeout_s)
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass
            proc.stderr = None
        for line in (stderr or "").splitlines():
            line = line.strip()
            if line.startswith("{") and "teardownMs" in line:
                try:
                    teardown_ms = float(json.loads(line)["teardownMs"])
                except (ValueError, KeyError):
                    pass
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            proc.terminate()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            _kill_proc_group(proc)
            proc.wait()
        for stream in (proc.stderr,):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
    return teardown_ms


def start_bloodb(
    bloodb_bin: Path,
    extra_wrapper: list[str] | None = None,
    in_memory: bool = False,
) -> tuple[subprocess.Popen[str], Path, int, int, float]:
    t0 = time.perf_counter()
    http_port = pick_free_port()
    mongo_port = pick_free_port()
    while mongo_port == http_port:
        mongo_port = pick_free_port()
    data_dir = Path(tempfile.mkdtemp(prefix="bloodb_compat_mem_" if in_memory else "bloodb_compat_"))
    cmd = list(extra_wrapper or []) + [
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
    try:
        wait_http_health("127.0.0.1", http_port, proc, timeout_s=15.0)
    except Exception:
        stop_bloodb(proc, data_dir)
        raise
    startup_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return proc, data_dir, http_port, mongo_port, startup_ms


def stop_bloodb(
    proc: subprocess.Popen[str] | None,
    data_dir: Path | None,
    verify_empty: bool = False,
) -> tuple[float | None, str]:
    teardown_ms = None
    stderr_out = ""
    t0 = time.perf_counter()
    if proc is not None:
        if proc.poll() is None:
            proc.terminate()
            try:
                _, stderr_out = proc.communicate(timeout=10.0)
            except subprocess.TimeoutExpired:
                _kill_proc_group(proc)
                _, stderr_out = proc.communicate()
        else:
            _, stderr_out = proc.communicate()
    leftovers: list[str] = []
    if data_dir is not None and data_dir.exists():
        if verify_empty:
            leftovers = [p.name for p in data_dir.iterdir()]
        shutil.rmtree(data_dir, ignore_errors=True)
    if proc is not None or data_dir is not None:
        teardown_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    if leftovers:
        raise RuntimeError(f"bloodb --in-memory created host files in empty temp cwd: {leftovers}")
    return teardown_ms, stderr_out


def run_suite_subprocess(suite: str, uri: str, timeout_ms: int, venv_python: str) -> dict[str, Any]:
    if suite == "pymongo":
        cmd = [venv_python, str(SCRIPT_DIR / "pymongo_suite.py"), "--uri", uri, "--timeout-ms", str(timeout_ms)]
    elif suite == "node_driver":
        cmd = ["node", str(SCRIPT_DIR / "node_driver_suite.mjs"), "--uri", uri, "--timeout-ms", str(timeout_ms)]
    elif suite == "mongoose_app":
        cmd = ["node", str(SCRIPT_DIR / "mongoose_app_suite.mjs"), "--uri", uri, "--timeout-ms", str(timeout_ms)]
    else:
        raise ValueError(f"Unknown suite: {suite}")

    res = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"Suite {suite} failed (rc={res.returncode}):\nstdout={res.stdout}\nstderr={res.stderr}"
        )
    lines = [ln for ln in res.stdout.splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError(f"Suite {suite} produced empty stdout; stderr={res.stderr}")
    return json.loads(lines[-1])


def suite_uri(base_uri: str, suite_or_db: str) -> str:
    """Replace only the URI path with the target database, preserving query and fragment."""
    db = "compat_mongoose_app" if suite_or_db == "mongoose_app" else ("bloodb" if suite_or_db in ("pymongo", "node_driver") else suite_or_db)
    parts = urllib.parse.urlsplit(base_uri)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, f"/{db}", parts.query, parts.fragment))


def run_target_suites(
    target_name: str,
    base_uri: str,
    suites: list[str],
    timeout_ms: int,
    venv_python: str,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    for suite in suites:
        uri = suite_uri(base_uri, suite)
        print(f"[{target_name}] Running suite '{suite}' against {uri}...", file=sys.stderr)
        out = run_suite_subprocess(suite, uri, timeout_ms, venv_python)
        ok_cnt = sum(1 for c in out.get("cases", []) if c.get("ok"))
        total_cnt = len(out.get("cases", []))
        print(
            f"[{target_name}] Finished '{suite}' ({ok_cnt}/{total_cnt} ok, {out.get('elapsed_ms')} ms)",
            file=sys.stderr,
        )
        results[suite] = out
    return results


def print_summary_table(report: dict[str, Any]) -> None:
    overall = report["overall"]
    print("\n=== Compatibility Summary ===")
    header = f"{'Suite':<16} {'Total':>5} {'Match':>5} {'BlooDBErr':>9} {'TypeMis':>7} {'ValMis':>6} {'ErrCode':>7} {'Silent':>6} {'RealErr':>7}"
    print(header)
    print("-" * len(header))
    for sname, sc in report["suites"].items():
        print(
            f"{sname:<16} {sc['total']:>5} {sc['match']:>5} {sc['bloodb_error']:>9} "
            f"{sc['type_mismatch']:>7} {sc['value_mismatch']:>6} {sc['error_code_mismatch']:>7} "
            f"{sc['silent_ignore_violation']:>6} {sc['real_error']:>7}"
        )
    print("-" * len(header))
    print(
        f"{'OVERALL':<16} {overall['total']:>5} {overall['match']:>5} {overall['bloodb_error']:>9} "
        f"{overall['type_mismatch']:>7} {overall['value_mismatch']:>6} {overall['error_code_mismatch']:>7} "
        f"{overall['silent_ignore_violation']:>6} {overall['real_error']:>7}"
    )


def _validate_real_only(real_runs: dict[str, dict[str, Any]]) -> tuple[int, list[tuple[str, str, Any]]]:
    total_cases = 0
    real_errors: list[tuple[str, str, Any]] = []
    for sname, sres in real_runs.items():
        for c in sres.get("cases", []):
            total_cases += 1
            kind = c.get("kind", "parity")
            ok = bool(c.get("ok"))
            err = c.get("error") or {}
            code = err.get("code")
            valid_pos_code = type(code) is int and code > 0
            if kind == "parity" and not ok:
                real_errors.append((sname, c["id"], err))
            elif kind == "error_parity":
                if ok or not valid_pos_code:
                    real_errors.append((sname, c["id"], err if not ok else "unexpectedly succeeded"))
            elif kind == "unsupported_must_error" and not ok:
                if err.get("setup_failed") or not valid_pos_code:
                    real_errors.append((sname, c["id"], err))
    return total_cases, real_errors


def _detect_git_commit() -> str:
    res = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _check_bloodb_sources_clean(repo_root: Path | None = None) -> list[str]:
    root = repo_root or REPO_ROOT
    res = subprocess.run(
        [
            "git",
            "status",
            "--porcelain",
            "--",
            "packages/",
            "app/",
            "scripts/mongo_compat/",
            "workspace.blood",
            "package.lock",
        ],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )
    return [ln for ln in res.stdout.splitlines() if ln.strip()]


def _rebuild_bloodb_from_head(repo_root: Path | None = None) -> None:
    root = repo_root or REPO_ROOT
    env = os.environ.copy()
    if shutil.which("blood", path=env.get("PATH")) is None:
        blood_bin_dir = str(Path.home() / ".blood" / "bin")
        current_path = env.get("PATH", "")
        path_parts = [p for p in current_path.split(os.pathsep) if p]
        if blood_bin_dir not in path_parts:
            env["PATH"] = os.pathsep.join([blood_bin_dir, *path_parts]) if path_parts else blood_bin_dir
    res = subprocess.run(
        ["blood", "run", "scripts/build.blood"],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(
            f"Failed to rebuild dist/bloodb from HEAD via 'blood run scripts/build.blood' (rc={res.returncode})"
            + (f": {detail}" if detail else "")
        )


def _detect_bloodb_binary_version(bloodb_bin: Path) -> str:
    res = subprocess.run(
        [str(bloodb_bin), "--version"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"Failed to run '{bloodb_bin} --version' (rc={res.returncode}): {res.stderr.strip()}"
        )
    out = res.stdout.strip()
    m = re.fullmatch(r"bloodb\s+(\S+)", out)
    if not m:
        raise RuntimeError(f"Unexpected output from '{bloodb_bin} --version': {out!r}")
    return m.group(1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run BlooDB MongoDB Wire compatibility harness")
    parser.add_argument("--target", choices=["both", "real", "bloodb"], default="both")
    parser.add_argument("--suites", default="pymongo,node_driver,mongoose_app")
    parser.add_argument("--bloodb-bin", default="dist/bloodb")
    parser.add_argument("--bloodb-in-memory", action="store_true")
    parser.add_argument("--real-uri", default="")
    parser.add_argument("--timeout-ms", type=int, default=2000)
    parser.add_argument("--out-dir", default=".cache/mongo_compat/reports")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--update-scorecard", action="store_true")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--no-write-docs", action="store_true")
    parser.add_argument("--coverage-out", default="benchmarks/results/compat_coverage.json")
    args = parser.parse_args()

    suites = [s.strip() for s in args.suites.split(",") if s.strip()]
    if not suites:
        parser.error("--suites must not be empty")

    bloodb_bin = resolve_repo_path(args.bloodb_bin)

    if args.update_scorecard:
        if args.target != "both":
            parser.error("--update-scorecard requires --target both")
        if args.real_uri:
            parser.error("--update-scorecard requires managed mongod (cannot be combined with --real-uri)")
        if set(suites) != {"pymongo", "node_driver", "mongoose_app"}:
            parser.error("--update-scorecard requires all suites: pymongo,node_driver,mongoose_app")
        if not args.allow_dirty:
            default_bloodb_bin = (REPO_ROOT / "dist" / "bloodb").resolve()
            if bloodb_bin.resolve() != default_bloodb_bin:
                print(
                    f"ERROR: Refusing --update-scorecard with custom --bloodb-bin ({args.bloodb_bin!r}); "
                    "custom binaries cannot be combined with --update-scorecard without --allow-dirty.",
                    file=sys.stderr,
                )
                return 2
            dirty_lines = _check_bloodb_sources_clean()
            if dirty_lines:
                print(
                    "ERROR: Refusing --update-scorecard while BlooDB source files have uncommitted changes "
                    "(commit BlooDB source edits first so bloodb_commit matches the tested binary, or pass --allow-dirty for local dry-runs):\n  "
                    + "\n  ".join(dirty_lines),
                    file=sys.stderr,
                )
                return 2
            try:
                _rebuild_bloodb_from_head(REPO_ROOT)
            except (FileNotFoundError, subprocess.CalledProcessError, RuntimeError) as exc:
                print(
                    f"ERROR: Failed to rebuild dist/bloodb from clean HEAD before --update-scorecard: {exc}",
                    file=sys.stderr,
                )
                return 2
            post_build_dirty = _check_bloodb_sources_clean()
            if post_build_dirty:
                print(
                    "ERROR: Refusing --update-scorecard because rebuilding dist/bloodb modified tracked files:\n  "
                    + "\n  ".join(post_build_dirty),
                    file=sys.stderr,
                )
                return 2
            if not bloodb_bin.is_file():
                print(f"ERROR: BlooDB binary not found: {bloodb_bin}", file=sys.stderr)
                return 2
            try:
                bin_ver = _detect_bloodb_binary_version(bloodb_bin)
                pkg_ver = read_bloodb_package_version(REPO_ROOT)
            except (RuntimeError, CoverageValidationError) as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
            if bin_ver != pkg_ver:
                print(
                    f"ERROR: Refusing --update-scorecard: {bloodb_bin} reports version {bin_ver!r}, "
                    f"which does not match package.blood version {pkg_ver!r} "
                    "(rebuild dist/bloodb first, or pass --allow-dirty for local dry-runs).",
                    file=sys.stderr,
                )
                return 2

    out_dir = resolve_repo_path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    venv_python = detect_venv_python()

    real_runs: dict[str, dict[str, Any]] = {}
    bloodb_runs: dict[str, dict[str, Any]] = {}
    meta: dict[str, Any] = {
        "target": args.target,
        "suites": suites,
        "timeout_ms": args.timeout_ms,
        "bloodb_bin": str(bloodb_bin),
        "bloodb_in_memory": args.bloodb_in_memory,
        "bloodb_version": read_bloodb_package_version(REPO_ROOT),
        "bloodb_commit": _detect_git_commit(),
        "last_verified_date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
    }

    mongoms_proc = None
    bloodb_proc = None
    bloodb_data: Path | None = None

    try:
        if args.target in ("both", "real"):
            if args.real_uri:
                real_base_uri = args.real_uri
                meta["real_source"] = "external_uri"
            else:
                mongoms_proc, minfo = start_mongoms()
                real_base_uri = minfo["uri"]
                meta["real_mongo_version"] = minfo.get("mongoVersion")
                meta["real_startup_ms"] = minfo.get("startupMs")
            real_runs = run_target_suites("real", real_base_uri, suites, args.timeout_ms, venv_python)
            if mongoms_proc is not None:
                meta["real_teardown_ms"] = stop_mongoms(mongoms_proc)
                mongoms_proc = None

        if args.target in ("both", "bloodb"):
            if not bloodb_bin.is_file():
                raise FileNotFoundError(f"BlooDB binary not found: {bloodb_bin}")
            bloodb_proc, bloodb_data, _, mongo_port, b_startup = start_bloodb(
                bloodb_bin, in_memory=args.bloodb_in_memory
            )
            meta["bloodb_startup_ms"] = b_startup
            bloodb_base_uri = f"mongodb://127.0.0.1:{mongo_port}"
            bloodb_runs = run_target_suites("bloodb", bloodb_base_uri, suites, args.timeout_ms, venv_python)
            b_teardown, _ = stop_bloodb(bloodb_proc, bloodb_data, verify_empty=args.bloodb_in_memory)
            meta["bloodb_teardown_ms"] = b_teardown
            bloodb_proc = None
            bloodb_data = None
    finally:
        stop_mongoms(mongoms_proc)
        stop_bloodb(bloodb_proc, bloodb_data)

    driver_versions: dict[str, str] = {}
    for s in suites:
        ver = (
            (bloodb_runs.get(s) or {}).get("driver_version")
            or (real_runs.get(s) or {}).get("driver_version")
            or "unknown"
        )
        driver_versions[s] = str(ver)
    meta["driver_versions"] = driver_versions

    if args.target == "real":
        total_cases, real_errors = _validate_real_only(real_runs)
        report = {
            "meta": meta,
            "real_runs": real_runs,
            "total_cases": total_cases,
            "real_error_count": len(real_errors),
            "real_errors": real_errors,
        }
        (out_dir / "compat_real_only.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Real-only run complete: total={total_cases}, real_error={len(real_errors)}")
        return 1 if (real_errors or total_cases == 0) else 0

    if args.target == "bloodb":
        total_cases = sum(len(s.get("cases") or []) for s in bloodb_runs.values())
        report = {"meta": meta, "bloodb_runs": bloodb_runs, "total_cases": total_cases}
        (out_dir / "compat_bloodb_only.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"BlooDB-only run complete across {len(bloodb_runs)} suites (total={total_cases}).")
        return 1 if total_cases == 0 else 0

    report = build_diff_report(real_runs, bloodb_runs, meta=meta)
    report["raw"] = {"real": real_runs, "bloodb": bloodb_runs}
    md = render_markdown_report(report)

    json_path = out_dir / "compat_report.json"
    md_path = out_dir / "compat_diff.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_path.write_text(md, encoding="utf-8")

    print_summary_table(report)
    print(f"\nReports written:\n  - {json_path}\n  - {md_path}")

    overall = report["overall"]
    if overall["total"] == 0:
        print("ERROR: zero compatibility cases executed!", file=sys.stderr)
        return 1
    if overall["real_error"] > 0:
        print(f"ERROR: real_error={overall['real_error']} (> 0)!", file=sys.stderr)
        return 1
    if args.strict and len(report["diffs"]) > 0:
        print(f"STRICT FAILURE: {len(report['diffs'])} diffs found.", file=sys.stderr)
        return 1

    if args.update_scorecard:
        try:
            catalog_path = REPO_ROOT / DEFAULT_CATALOG_REL
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            coverage = evaluate_catalog(
                catalog,
                report,
                bloodb_version=meta["bloodb_version"],
                bloodb_commit=meta["bloodb_commit"],
                last_verified_date=meta["last_verified_date"],
                strict=True,
            )
            cov_path = resolve_repo_path(args.coverage_out)
            cov_path.parent.mkdir(parents=True, exist_ok=True)
            cov_path.write_text(json.dumps(coverage, indent=2) + "\n", encoding="utf-8")

            default_cov_path = (REPO_ROOT / DEFAULT_COVERAGE_REL).resolve()
            if not args.no_write_docs and cov_path.resolve() == default_cov_path:
                docs_path = REPO_ROOT / DEFAULT_DOCS_REL
                docs_path.parent.mkdir(parents=True, exist_ok=True)
                docs_path.write_text(render_compatibility_md(coverage), encoding="utf-8")

                readme_path = REPO_ROOT / DEFAULT_README_REL
                readme_path.write_text(
                    update_readme_text(readme_path.read_text(encoding="utf-8"), coverage),
                    encoding="utf-8",
                )
                print(f"Scorecard updated:\n  - {cov_path}\n  - {docs_path}\n  - {readme_path}")
            else:
                print(
                    f"Custom coverage artifact written (repo docs untouched; only {cov_path} written)."
                )
        except CoverageValidationError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
