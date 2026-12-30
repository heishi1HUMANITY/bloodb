#!/usr/bin/env python3
"""Hermetic verification harness for BlooDB runnable examples."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from typing import Iterator

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pkg_rel  # noqa: E402

REPO_ROOT = pkg_rel.REPO_ROOT
EXAMPLES_DIR = REPO_ROOT / "examples"
NPM_DIR = REPO_ROOT / "npm"
ALL_EXAMPLES = ("mongoose", "vitest", "jest", "pymongo", "github-actions")
NODE_EXAMPLES = ("mongoose", "vitest", "jest")

STRIPPED_ENV_VARS = frozenset(
    {
        "NODE_AUTH_TOKEN",
        "BLOODB_BIN",
        "BLOODB_SKIP_DOWNLOAD",
        "BLOODB_DOWNLOAD_BASE_URL",
        "BLOODB_ALLOW_INSECURE_DOWNLOAD",
        "GATEWAY_INTERFACE",
        "BLOODB_DATA_DIR",
        "BLOODB_API_KEY",
    }
)


def read_npm_version(repo_root: Path = REPO_ROOT) -> str:
    pkg_path = repo_root / "npm" / "package.json"
    if not pkg_path.is_file():
        raise FileNotFoundError(f"npm/package.json not found: {pkg_path}")
    data = json.loads(pkg_path.read_text(encoding="utf-8"))
    ver = data.get("version")
    if not isinstance(ver, str) or not ver.strip():
        raise ValueError(f"Missing version in {pkg_path}")
    return pkg_rel._normalize_clean_version(ver.strip())


def build_clean_env(
    home_dir: Path,
    tmp_dir: Path,
    cache_dir: Path,
    *,
    download_base_url: str | None = None,
    allow_insecure: bool = False,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    raw_path = os.environ.get("PATH", "")
    kept_segments: list[str] = []
    for seg in raw_path.split(os.pathsep):
        if not seg:
            continue
        seg_path = Path(seg)
        if ".blood" in seg or seg_path.name == "blood":
            continue
        if (seg_path / "blood").exists():
            continue
        kept_segments.append(seg)

    env: dict[str, str] = {}
    for k, v in os.environ.items():
        if k.lower().startswith("npm_config_"):
            continue
        if k in STRIPPED_ENV_VARS:
            continue
        env[k] = v

    stripped_path = os.pathsep.join(kept_segments)
    if shutil.which("blood", path=stripped_path) is not None:
        raise RuntimeError("Failed to strip 'blood' from verification PATH")

    env["PATH"] = stripped_path
    env["HOME"] = str(home_dir)
    env["TMPDIR"] = str(tmp_dir)
    env["npm_config_cache"] = str(cache_dir)
    env["npm_config_userconfig"] = "/dev/null"
    env["npm_config_update_notifier"] = "false"
    env["npm_config_audit"] = "false"
    env["npm_config_fund"] = "false"
    if download_base_url:
        env["BLOODB_DOWNLOAD_BASE_URL"] = download_base_url
    if allow_insecure:
        env["BLOODB_ALLOW_INSECURE_DOWNLOAD"] = "1"
    if extra_env:
        env.update(extra_env)
    return env


def check_required_host_tools(examples: tuple[str, ...]) -> None:
    missing: list[str] = []
    for tool in ("node", "npm", "python3", "ps"):
        if shutil.which(tool) is None:
            missing.append(tool)
    if missing:
        raise RuntimeError(f"Missing required host tools: {', '.join(missing)}")

    if "pymongo" in examples:
        venv_check = subprocess.run(
            [sys.executable, "-m", "venv", "--help"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if venv_check.returncode != 0:
            raise RuntimeError(
                f"Python venv module is required for pymongo verification: {venv_check.stderr.strip()}"
            )


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def validate_yaml_structure(text: str, label: str) -> None:
    if not text.strip():
        raise ValueError(f"YAML file is empty: {label}")
    if "\t" in text:
        raise ValueError(f"YAML file must not contain tab indentation: {label}")

    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        yaml = None

    if yaml is not None:
        parsed = yaml.safe_load(text)
        if not isinstance(parsed, dict):
            raise ValueError(f"YAML top-level must be a mapping in {label}")
        return

    # Zero-dependency fallback structural YAML validation
    top_keys: set[str] = set()
    block_scalar_indent: int | None = None
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        if block_scalar_indent is not None:
            if not raw_line.strip():
                continue
            cur_indent = len(raw_line) - len(raw_line.lstrip(" "))
            if cur_indent > block_scalar_indent:
                continue
            block_scalar_indent = None

        stripped = _strip_yaml_comment(raw_line).rstrip()
        if not stripped:
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        content = stripped.lstrip(" ")
        if content.startswith("- "):
            # Sequence item can also start a mapping like `- run: |`
            item_rest = content[2:].lstrip(" ")
            if ":" in item_rest:
                _, val_part = item_rest.split(":", 1)
                if re.match(r"^[|>][+-]?\d*$", val_part.strip()):
                    block_scalar_indent = indent
            continue
        if ":" not in content:
            raise ValueError(f"Malformed YAML line {lineno} in {label}: {raw_line!r}")
        key_part, val_part = content.split(":", 1)
        key_part = key_part.strip()
        if not key_part:
            raise ValueError(f"Empty YAML key at line {lineno} in {label}")
        if indent == 0:
            top_keys.add(key_part)
        if re.match(r"^[|>][+-]?\d*$", val_part.strip()):
            block_scalar_indent = indent

    if not top_keys:
        raise ValueError(f"No top-level YAML keys found in {label}")


def validate_github_actions_workflow(workflow_path: Path) -> dict[str, object]:
    if workflow_path.is_symlink():
        raise ValueError(f"Workflow file must not be a symlink: {workflow_path}")
    if not workflow_path.is_file():
        raise FileNotFoundError(f"Workflow file not found: {workflow_path}")

    text = workflow_path.read_text(encoding="utf-8")
    validate_yaml_structure(text, str(workflow_path))

    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        yaml = None

    if yaml is not None:
        data = yaml.safe_load(text)
        # Note: PyYAML (YAML 1.1) parses unquoted `on:` as boolean True
        has_on = ("on" in data) or (True in data)
        if not has_on:
            raise ValueError(f"Workflow missing 'on' triggers: {workflow_path}")
        perms = data.get("permissions")
        if not isinstance(perms, dict) or perms.get("contents") != "read":
            raise ValueError(f"Workflow must declare 'permissions: contents: read': {workflow_path}")
        jobs = data.get("jobs")
        if not isinstance(jobs, dict) or not jobs:
            raise ValueError(f"Workflow missing 'jobs': {workflow_path}")
        for job_name, job_cfg in jobs.items():
            if not isinstance(job_cfg, dict):
                raise ValueError(f"Invalid job '{job_name}' in {workflow_path}")
            if "services" in job_cfg:
                raise ValueError(f"Workflow job '{job_name}' must not require Docker 'services': {workflow_path}")
            steps = job_cfg.get("steps")
            if not isinstance(steps, list) or not steps:
                raise ValueError(f"Workflow job '{job_name}' must define non-empty 'steps': {workflow_path}")
    else:
        if not re.search(r"(?m)^on:\s*$", text):
            raise ValueError(f"Workflow missing 'on:' triggers: {workflow_path}")
        if not re.search(r"(?ms)^permissions:\s*\n\s+contents:\s*read\b", text):
            raise ValueError(f"Workflow must declare 'permissions: contents: read': {workflow_path}")
        if not re.search(r"(?m)^jobs:\s*$", text):
            raise ValueError(f"Workflow missing 'jobs:': {workflow_path}")
        if re.search(r"(?m)^\s+services:\s*$", text):
            raise ValueError(f"Workflow must not require Docker 'services': {workflow_path}")
        if not re.search(r"(?m)^\s+steps:\s*$", text):
            raise ValueError(f"Workflow missing 'steps:': {workflow_path}")

    if "@bloodb/bloodb" not in text:
        raise ValueError(f"Workflow must reference '@bloodb/bloodb': {workflow_path}")

    return {"workflow": str(workflow_path), "valid": True}


def validate_example_manifests(repo_root: Path = REPO_ROOT) -> None:
    examples_root = repo_root / "examples"
    if not examples_root.is_dir():
        raise FileNotFoundError(f"examples directory not found: {examples_root}")

    for name in ("mongoose", "vitest", "jest"):
        pkg_path = examples_root / name / "package.json"
        if not pkg_path.is_file():
            raise FileNotFoundError(f"Missing {pkg_path}")
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        deps: dict[str, object] = {}
        for section in ("dependencies", "devDependencies"):
            sec = pkg.get(section)
            if isinstance(sec, dict):
                deps.update(sec)
        for req_dep in ("@bloodb/bloodb", "mongoose"):
            if req_dep not in deps:
                raise ValueError(f"{pkg_path} missing required dependency '{req_dep}'")
        scripts = pkg.get("scripts")
        if not isinstance(scripts, dict) or "test" not in scripts:
            raise ValueError(f"{pkg_path} missing 'scripts.test'")
        if name == "vitest":
            if "vitest" not in deps:
                raise ValueError(f"{pkg_path} missing required dependency 'vitest'")
            for req_script in ("test:threads", "test:forks"):
                if req_script not in scripts:
                    raise ValueError(f"{pkg_path} missing script '{req_script}'")
            threads_cfg = (examples_root / "vitest" / "vitest.config.mjs").read_text(encoding="utf-8")
            forks_cfg = (examples_root / "vitest" / "vitest.forks.config.mjs").read_text(encoding="utf-8")
            if not re.search(r'pool\s*:\s*["\']threads["\']', threads_cfg):
                raise ValueError("examples/vitest/vitest.config.mjs must configure pool: 'threads'")
            if not re.search(r'pool\s*:\s*["\']forks["\']', forks_cfg):
                raise ValueError("examples/vitest/vitest.forks.config.mjs must configure pool: 'forks'")
        if name == "jest":
            if "jest" not in deps:
                raise ValueError(f"{pkg_path} missing required dependency 'jest'")
            jest_cfg = (examples_root / "jest" / "jest.config.cjs").read_text(encoding="utf-8")
            if not re.search(r"maxWorkers\s*:\s*2\b", jest_cfg):
                raise ValueError("examples/jest/jest.config.cjs must configure maxWorkers: 2")

    req_txt = examples_root / "pymongo" / "requirements.txt"
    if not req_txt.is_file():
        raise FileNotFoundError(f"Missing {req_txt}")
    req_lines = [ln.strip() for ln in req_txt.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not any(re.match(r"^pymongo(?:[<>=!~].*)?$", ln) for ln in req_lines):
        raise ValueError(f"{req_txt} must pin 'pymongo'")

    validate_github_actions_workflow(examples_root / "github-actions" / "ci.yml")


class _ReleaseServerContext:
    def __init__(self, release_dir: Path, port: int, server: socketserver.TCPServer, requests_log: list[tuple[str, int]], lock: threading.Lock):
        self.release_dir = release_dir
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self._server = server
        self._requests_log = requests_log
        self._lock = lock

    def snapshot_requests(self) -> list[tuple[str, int]]:
        with self._lock:
            return list(self._requests_log)

    def clear_requests(self) -> None:
        with self._lock:
            self._requests_log.clear()


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


@contextmanager
def start_local_release_server(release_dir: Path) -> Iterator[_ReleaseServerContext]:
    sums_path = release_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        raise FileNotFoundError(f"SHA256SUMS.txt missing in {release_dir}")

    files: dict[str, tuple[bytes, str]] = {
        "/SHA256SUMS.txt": (sums_path.read_bytes(), "text/plain; charset=utf-8")
    }
    for entry in release_dir.iterdir():
        if entry.is_file() and entry.name.endswith(".tar.gz"):
            files[f"/{entry.name}"] = (entry.read_bytes(), "application/gzip")

    requests_log: list[tuple[str, int]] = []
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            req_path = self.path.split("?", 1)[0]
            item = files.get(req_path)
            if item is not None:
                body, ctype = item
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                status = 200
            else:
                self.send_response(404)
                self.end_headers()
                status = 404
            with lock:
                requests_log.append((req_path, status))

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield _ReleaseServerContext(release_dir, port, server, requests_log, lock)
    finally:
        server.shutdown()
        server.server_close()


def _parse_ps_output(ps_stdout: str) -> list[tuple[int, int, str]]:
    procs: list[tuple[int, int, str]] = []
    for raw_line in ps_stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = re.match(r"^(\d+)\s+(\d+)\s+(.*)$", line)
        if not m:
            continue
        procs.append((int(m.group(1)), int(m.group(2)), m.group(3)))
    return procs


def snapshot_processes() -> dict[int, tuple[int, str]]:
    proc = subprocess.run(
        ["ps", "-e", "-ww", "-o", "pid=,ppid=,args="],
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ps failed (exit {proc.returncode}): {proc.stderr.strip()}")
    return {pid: (ppid, args) for pid, ppid, args in _parse_ps_output(proc.stdout)}


def _proc_environ_contains(pid: int, marker: str) -> bool:
    env_path = Path(f"/proc/{pid}/environ")
    try:
        raw = env_path.read_bytes()
    except OSError:
        return False
    return marker.encode("utf-8") in raw


def find_leaked_bloodb_processes(
    work_root: Path,
    before_pids: dict[int, tuple[int, str]] | None = None,
    after_pids: dict[int, tuple[int, str]] | None = None,
) -> list[tuple[int, int, str]]:
    after = after_pids if after_pids is not None else snapshot_processes()
    before_set = set(before_pids.keys()) if before_pids is not None else set()
    marker = str(work_root)
    leaked: list[tuple[int, int, str]] = []
    for pid, (ppid, args) in after.items():
        if pid == os.getpid():
            continue
        if "bloodb" not in args:
            continue
        if marker in args:
            leaked.append((pid, ppid, args))
            continue
        if pid not in before_set and _proc_environ_contains(pid, marker):
            leaked.append((pid, ppid, args))
    return leaked


def find_leaked_temp_dirs(tmp_dir: Path) -> list[Path]:
    if not tmp_dir.is_dir():
        return []
    return sorted(p for p in tmp_dir.iterdir() if p.name.startswith("bloodb-"))


def assert_clean_run_resources(work_root: Path, tmp_dir: Path, before_pids: dict[int, tuple[int, str]], label: str) -> None:
    leaked_dirs = find_leaked_temp_dirs(tmp_dir)
    if leaked_dirs:
        raise AssertionError(
            f"[{label}] Leaked bloodb-* temp directories in {tmp_dir}: {[p.name for p in leaked_dirs]}"
        )
    # Give OS a short moment to reap just-exited worker children if needed
    leaked_procs = find_leaked_bloodb_processes(work_root, before_pids=before_pids)
    if leaked_procs:
        time.sleep(0.2)
        leaked_procs = find_leaked_bloodb_processes(work_root, before_pids=before_pids)
    if leaked_procs:
        for pid, _, _ in leaked_procs:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        raise AssertionError(f"[{label}] Leaked bloodb child processes: {leaked_procs}")


def parse_node_tap_counts(output: str) -> dict[str, int]:
    fields = ("tests", "pass", "fail", "cancelled", "skipped", "todo")
    counts: dict[str, int] = {}
    for field in fields:
        matches = re.findall(rf"(?m)^#\s+{field}\s+(\d+)\s*$", output)
        if not matches:
            raise ValueError(f"Missing TAP summary line '# {field} <N>' in node --test output")
        counts[field] = int(matches[-1])

    if counts["tests"] <= 0:
        raise ValueError(f"Expected > 0 tests in node --test run, got {counts['tests']}")
    if counts["fail"] != 0 or counts["cancelled"] != 0:
        raise ValueError(f"node --test reported failures/cancellations: {counts}")
    if counts["skipped"] != 0 or counts["todo"] != 0:
        raise ValueError(f"Silent skip/todo detected in node --test output: {counts}")
    if counts["pass"] != counts["tests"]:
        raise ValueError(f"Not all node --test cases passed: {counts}")
    return counts


def parse_vitest_json_report(report_path: Path) -> dict[str, int]:
    if not report_path.is_file():
        raise FileNotFoundError(f"Vitest JSON report not found: {report_path}")
    data = json.loads(report_path.read_text(encoding="utf-8"))
    if not data.get("success"):
        raise ValueError(f"Vitest reported failure: {report_path}")
    total = int(data.get("numTotalTests", 0))
    passed = int(data.get("numPassedTests", 0))
    failed = int(data.get("numFailedTests", 0))
    pending = int(data.get("numPendingTests", 0))
    todo = int(data.get("numTodoTests", 0))
    if total <= 0:
        raise ValueError(f"Vitest executed 0 tests (report={report_path})")
    if failed != 0 or pending != 0 or todo != 0 or passed != total:
        raise ValueError(
            f"Vitest test count/skip violation: total={total}, passed={passed}, failed={failed}, pending={pending}, todo={todo}"
        )
    for suite in data.get("testResults", []):
        for assertion in suite.get("assertionResults", []):
            if assertion.get("status") != "passed":
                raise ValueError(f"Non-passed Vitest assertion: {assertion}")
    return {"total": total, "passed": passed}


def parse_jest_json_report(report_path: Path) -> dict[str, int]:
    if not report_path.is_file():
        raise FileNotFoundError(f"Jest JSON report not found: {report_path}")
    data = json.loads(report_path.read_text(encoding="utf-8"))
    if not data.get("success"):
        raise ValueError(f"Jest reported failure: {report_path}")
    total = int(data.get("numTotalTests", 0))
    passed = int(data.get("numPassedTests", 0))
    failed = int(data.get("numFailedTests", 0))
    pending = int(data.get("numPendingTests", 0))
    todo = int(data.get("numTodoTests", 0))
    if total <= 0:
        raise ValueError(f"Jest executed 0 tests (report={report_path})")
    if failed != 0 or pending != 0 or todo != 0 or passed != total:
        raise ValueError(
            f"Jest test count/skip violation: total={total}, passed={passed}, failed={failed}, pending={pending}, todo={todo}"
        )
    for suite in data.get("testResults", []):
        for assertion in suite.get("assertionResults", []):
            if assertion.get("status") != "passed":
                raise ValueError(f"Non-passed Jest assertion: {assertion}")
    return {"total": total, "passed": passed}


def parse_unittest_output(output: str) -> dict[str, int]:
    m = re.search(r"(?m)^Ran (\d+) tests? in ", output)
    if not m:
        raise ValueError("Missing 'Ran <N> tests in ...' summary in unittest output")
    count = int(m.group(1))
    if count <= 0:
        raise ValueError(f"Expected > 0 unittest cases, got {count}")
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    if not lines or lines[-1] != "OK":
        raise ValueError(f"Expected final unittest line 'OK' with 0 skips, got {lines[-1:]!r}")
    return {"total": count, "passed": count}


def _copy_example_tree(src_dir: Path, dst_dir: Path) -> None:
    shutil.copytree(
        src_dir,
        dst_dir,
        ignore=shutil.ignore_patterns("node_modules", ".venv", "__pycache__", "*.pyc"),
    )


def _rewrite_package_json_bloodb_dep(pkg_json_path: Path, spec: str) -> None:
    pkg = json.loads(pkg_json_path.read_text(encoding="utf-8"))
    replaced = False
    for section in ("dependencies", "devDependencies"):
        sec = pkg.get(section)
        if isinstance(sec, dict) and "@bloodb/bloodb" in sec:
            sec["@bloodb/bloodb"] = spec
            replaced = True
    if not replaced:
        raise ValueError(f"Could not find '@bloodb/bloodb' dependency in {pkg_json_path}")
    pkg_json_path.write_text(json.dumps(pkg, indent=2) + "\n", encoding="utf-8")


def _locate_downloaded_binary(proj_dir: Path, home_dir: Path, version: str, host_platform: str) -> Path:
    candidates = [
        proj_dir / "node_modules" / "@bloodb" / "bloodb" / "vendor" / f"bloodb-{host_platform}",
        home_dir / ".cache" / "bloodb" / f"v{version}" / f"bloodb-{host_platform}",
    ]
    for cand in candidates:
        if not cand.is_symlink() and cand.is_file() and os.access(cand, os.X_OK):
            return cand
    raise RuntimeError(
        f"Downloaded bloodb binary not found or not executable in {[str(c) for c in candidates]}"
    )


def _run_checked(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    label: str,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"[{label}] Command {' '.join(cmd)} failed (exit {proc.returncode}):\n"
            f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
        )
    return proc


def _install_node_example(
    ex_name: str,
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
) -> tuple[Path, Path, Path, Path, dict[str, str]]:
    ex_root = work_root / ex_name
    proj_dir = ex_root / "project"
    home_dir = ex_root / "home"
    cache_dir = ex_root / "npm-cache"
    tmp_dir = ex_root / "tmpdir"
    home_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    _copy_example_tree(repo_root / "examples" / ex_name, proj_dir)
    _rewrite_package_json_bloodb_dep(proj_dir / "package.json", dep_spec)

    env = build_clean_env(
        home_dir,
        tmp_dir,
        cache_dir,
        download_base_url=server_ctx.base_url if server_ctx is not None else None,
        allow_insecure=server_ctx is not None,
    )

    if server_ctx is not None:
        server_ctx.clear_requests()

    _run_checked(
        ["npm", "install", "--no-audit", "--no-fund"],
        cwd=proj_dir,
        env=env,
        label=f"{ex_name}:npm-install",
    )

    # Works identically for npm 10/11 (postinstall ran) and npm 12 (lazy-downloads on first run)
    ver_proc = _run_checked(
        ["npx", "--no-install", "bloodb", "--version"],
        cwd=proj_dir,
        env=env,
        label=f"{ex_name}:cli-version",
    )
    got_ver = ver_proc.stdout.strip()
    expected_ver = f"bloodb {version}"
    if got_ver != expected_ver:
        raise AssertionError(f"[{ex_name}] Expected '{expected_ver}', got {got_ver!r}")

    bin_path = _locate_downloaded_binary(proj_dir, home_dir, version, host_platform)

    if server_ctx is not None:
        reqs = server_ctx.snapshot_requests()
        expected_tarball = f"/bloodb-v{version}-{host_platform}.tar.gz"
        if ("/SHA256SUMS.txt", 200) not in reqs or (expected_tarball, 200) not in reqs:
            raise AssertionError(
                f"[{ex_name}] Binary download did not come from local release HTTP server; requests={reqs}"
            )

    return proj_dir, home_dir, tmp_dir, bin_path, env


def _run_worker_lifecycle_probe(
    ex_name: str,
    *,
    runner: str,
    work_root: Path,
    proj_dir: Path,
    tmp_dir: Path,
    env: dict[str, str],
) -> None:
    """Verify auto temp-dir cleanup and zero process leaks for Vitest threads/forks and Jest maxWorkers=2."""
    tests_dir = proj_dir / "tests"
    ext = "cjs" if runner == "jest" else "mjs"
    probe_a = tests_dir / f"_lifecycle_probe_a.test.{ext}"
    probe_b = tests_dir / f"_lifecycle_probe_b.test.{ext}"

    def _make_probe_js(is_cjs: bool, runner_kind: str, db_suffix: str) -> str:
        if is_cjs:
            return (
                'const fs = require("node:fs");\n'
                'const path = require("node:path");\n'
                'const { start } = require("@bloodb/bloodb");\n'
                f'describe("lifecycle {db_suffix}", () => {{\n'
                '  let db;\n'
                '  beforeAll(async () => {\n'
                '    db = await start({ inMemory: false });\n'
                '  });\n'
                '  afterAll(async () => {\n'
                '    if (db) await db.stop();\n'
                '  });\n'
                '  test("creates auto temp dir inside TMPDIR and responds on /health", async () => {\n'
                '    expect(db.storageMode).toBe("disk");\n'
                '    expect(fs.existsSync(db.dataDir)).toBe(true);\n'
                '    expect(path.basename(db.dataDir).startsWith("bloodb-")).toBe(true);\n'
                '    const res = await fetch(db.httpUrl + "/health").then((r) => r.json());\n'
                '    expect(res.ok).toBe(true);\n'
                '  });\n'
                '});\n'
            )
        return (
            'import fs from "node:fs";\n'
            'import path from "node:path";\n'
            'import { afterAll, beforeAll, describe, expect, it } from "vitest";\n'
            'import { start } from "@bloodb/bloodb";\n'
            f'describe("lifecycle {runner_kind} {db_suffix}", () => {{\n'
            '  let db;\n'
            '  beforeAll(async () => {\n'
            '    db = await start({ inMemory: false });\n'
            '  });\n'
            '  afterAll(async () => {\n'
            '    if (db) await db.stop();\n'
            '  });\n'
            '  it("creates auto temp dir inside TMPDIR and responds on /health", async () => {\n'
            '    expect(db.storageMode).toBe("disk");\n'
            '    expect(fs.existsSync(db.dataDir)).toBe(true);\n'
            '    expect(path.basename(db.dataDir).startsWith("bloodb-")).toBe(true);\n'
            '    const res = await fetch(db.httpUrl + "/health").then((r) => r.json());\n'
            '    expect(res.ok).toBe(true);\n'
            '  });\n'
            '});\n'
        )

    is_cjs = runner == "jest"
    probe_a.write_text(_make_probe_js(is_cjs, runner, "a"), encoding="utf-8")
    probe_b.write_text(_make_probe_js(is_cjs, runner, "b"), encoding="utf-8")

    before_pids = snapshot_processes()
    try:
        if runner == "vitest-threads":
            report = proj_dir / "probe-vitest-threads.json"
            _run_checked(
                [
                    "npx",
                    "--no-install",
                    "vitest",
                    "run",
                    "--config",
                    "vitest.config.mjs",
                    "_lifecycle_probe_",
                    "--reporter=json",
                    "--outputFile",
                    str(report),
                ],
                cwd=proj_dir,
                env=env,
                label=f"{ex_name}:lifecycle-threads",
            )
            parse_vitest_json_report(report)
        elif runner == "vitest-forks":
            report = proj_dir / "probe-vitest-forks.json"
            _run_checked(
                [
                    "npx",
                    "--no-install",
                    "vitest",
                    "run",
                    "--config",
                    "vitest.forks.config.mjs",
                    "_lifecycle_probe_",
                    "--reporter=json",
                    "--outputFile",
                    str(report),
                ],
                cwd=proj_dir,
                env=env,
                label=f"{ex_name}:lifecycle-forks",
            )
            parse_vitest_json_report(report)
        elif runner == "jest":
            report = proj_dir / "probe-jest.json"
            _run_checked(
                [
                    "npx",
                    "--no-install",
                    "jest",
                    "--maxWorkers=2",
                    "--testPathPattern=_lifecycle_probe_",
                    "--json",
                    "--outputFile",
                    str(report),
                ],
                cwd=proj_dir,
                env=env,
                label=f"{ex_name}:lifecycle-jest",
            )
            parse_jest_json_report(report)
        else:
            raise ValueError(f"Unknown lifecycle probe runner: {runner}")

        assert_clean_run_resources(work_root, tmp_dir, before_pids, f"{ex_name}:lifecycle-{runner}")
    finally:
        probe_a.unlink(missing_ok=True)
        probe_b.unlink(missing_ok=True)


def run_mongoose_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
) -> tuple[dict[str, object], Path]:
    proj_dir, _, tmp_dir, bin_path, env = _install_node_example(
        "mongoose",
        repo_root=repo_root,
        work_root=work_root,
        dep_spec=dep_spec,
        version=version,
        host_platform=host_platform,
        server_ctx=server_ctx,
    )
    before_pids = snapshot_processes()
    proc = _run_checked(
        ["node", "--test", "--test-reporter=tap", "index.test.mjs"],
        cwd=proj_dir,
        env=env,
        label="mongoose:test",
    )
    counts = parse_node_tap_counts(proc.stdout)
    assert_clean_run_resources(work_root, tmp_dir, before_pids, "mongoose")
    return {"example": "mongoose", "counts": counts}, bin_path


def run_vitest_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
) -> dict[str, object]:
    proj_dir, _, tmp_dir, _, env = _install_node_example(
        "vitest",
        repo_root=repo_root,
        work_root=work_root,
        dep_spec=dep_spec,
        version=version,
        host_platform=host_platform,
        server_ctx=server_ctx,
    )

    threads_report = proj_dir / "vitest-threads-report.json"
    before_pids = snapshot_processes()
    _run_checked(
        [
            "npm",
            "run",
            "test:threads",
            "--",
            "--reporter=verbose",
            "--reporter=json",
            "--outputFile",
            str(threads_report),
        ],
        cwd=proj_dir,
        env=env,
        label="vitest:threads",
    )
    threads_counts = parse_vitest_json_report(threads_report)
    assert_clean_run_resources(work_root, tmp_dir, before_pids, "vitest:threads")

    forks_report = proj_dir / "vitest-forks-report.json"
    before_pids_forks = snapshot_processes()
    _run_checked(
        [
            "npm",
            "run",
            "test:forks",
            "--",
            "--reporter=verbose",
            "--reporter=json",
            "--outputFile",
            str(forks_report),
        ],
        cwd=proj_dir,
        env=env,
        label="vitest:forks",
    )
    forks_counts = parse_vitest_json_report(forks_report)
    assert_clean_run_resources(work_root, tmp_dir, before_pids_forks, "vitest:forks")

    _run_worker_lifecycle_probe("vitest", runner="vitest-threads", work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)
    _run_worker_lifecycle_probe("vitest", runner="vitest-forks", work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)

    return {"example": "vitest", "threads": threads_counts, "forks": forks_counts}


def run_jest_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
) -> dict[str, object]:
    proj_dir, _, tmp_dir, _, env = _install_node_example(
        "jest",
        repo_root=repo_root,
        work_root=work_root,
        dep_spec=dep_spec,
        version=version,
        host_platform=host_platform,
        server_ctx=server_ctx,
    )

    jest_report = proj_dir / "jest-report.json"
    before_pids = snapshot_processes()
    _run_checked(
        ["npm", "test", "--", "--json", "--outputFile", str(jest_report)],
        cwd=proj_dir,
        env=env,
        label="jest:test",
    )
    counts = parse_jest_json_report(jest_report)
    assert_clean_run_resources(work_root, tmp_dir, before_pids, "jest")

    _run_worker_lifecycle_probe("jest", runner="jest", work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)

    return {"example": "jest", "counts": counts}


def run_pymongo_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
    extracted_binary: Path | None,
) -> dict[str, object]:
    if extracted_binary is None:
        # Install @bloodb/bloodb into an isolated consumer dir to obtain the packaged binary
        ex_root = work_root / "pymongo-pkg-bootstrap"
        proj_dir = ex_root / "project"
        home_dir = ex_root / "home"
        cache_dir = ex_root / "npm-cache"
        tmp_dir = ex_root / "tmpdir"
        proj_dir.mkdir(parents=True, exist_ok=True)
        home_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        (proj_dir / "package.json").write_text(
            json.dumps(
                {
                    "name": "bloodb-pymongo-bootstrap",
                    "version": "1.0.0",
                    "private": True,
                    "dependencies": {"@bloodb/bloodb": dep_spec},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        boot_env = build_clean_env(
            home_dir,
            tmp_dir,
            cache_dir,
            download_base_url=server_ctx.base_url if server_ctx is not None else None,
            allow_insecure=server_ctx is not None,
        )
        if server_ctx is not None:
            server_ctx.clear_requests()
        _run_checked(["npm", "install", "--no-audit", "--no-fund"], cwd=proj_dir, env=boot_env, label="pymongo:npm-bootstrap")
        ver_proc = _run_checked(
            ["npx", "--no-install", "bloodb", "--version"],
            cwd=proj_dir,
            env=boot_env,
            label="pymongo:cli-version",
        )
        if ver_proc.stdout.strip() != f"bloodb {version}":
            raise AssertionError(f"[pymongo] Expected 'bloodb {version}', got {ver_proc.stdout.strip()!r}")
        extracted_binary = _locate_downloaded_binary(proj_dir, home_dir, version, host_platform)
        if server_ctx is not None:
            reqs = server_ctx.snapshot_requests()
            expected_tarball = f"/bloodb-v{version}-{host_platform}.tar.gz"
            if ("/SHA256SUMS.txt", 200) not in reqs or (expected_tarball, 200) not in reqs:
                raise AssertionError(
                    f"[pymongo] Binary download did not come from local release HTTP server; requests={reqs}"
                )

    py_root = work_root / "pymongo"
    proj_dir = py_root / "project"
    venv_dir = py_root / "venv"
    home_dir = py_root / "home"
    cache_dir = py_root / "npm-cache"
    tmp_dir = py_root / "tmpdir"
    home_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    _copy_example_tree(repo_root / "examples" / "pymongo", proj_dir)

    py_env = build_clean_env(
        home_dir,
        tmp_dir,
        cache_dir,
        extra_env={"BLOODB_BIN": str(extracted_binary)},
    )
    _run_checked([sys.executable, "-m", "venv", str(venv_dir)], cwd=proj_dir, env=py_env, label="pymongo:venv")
    venv_python = venv_dir / "bin" / "python"
    _run_checked(
        [str(venv_python), "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", "requirements.txt"],
        cwd=proj_dir,
        env=py_env,
        label="pymongo:pip-install",
    )

    before_pids = snapshot_processes()
    proc = _run_checked(
        [str(venv_python), "-m", "unittest", "-v", "test_bloodb_pymongo.py"],
        cwd=proj_dir,
        env=py_env,
        label="pymongo:unittest",
    )
    combined = f"{proc.stdout}\n{proc.stderr}"
    counts = parse_unittest_output(combined)
    assert_clean_run_resources(work_root, tmp_dir, before_pids, "pymongo")
    return {"example": "pymongo", "counts": counts, "binary": str(extracted_binary)}


def verify_examples(
    *,
    mode: str = "local-pack",
    binary_path: Path | None = None,
    version: str | None = None,
    examples: tuple[str, ...] = ALL_EXAMPLES,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    if mode not in ("local-pack", "published"):
        raise ValueError(f"Unsupported mode: {mode!r}")

    unknown = [e for e in examples if e not in ALL_EXAMPLES]
    if unknown:
        raise ValueError(f"Unknown example names: {unknown}")
    if not examples:
        raise ValueError("Examples list must not be empty")

    check_required_host_tools(examples)
    validate_example_manifests(repo_root)

    clean_version = pkg_rel._normalize_clean_version(version.strip() if version and version.strip() else read_npm_version(repo_root))
    host_platform = pkg_rel.detect_host_platform()

    results: list[dict[str, object]] = []

    with tempfile.TemporaryDirectory(prefix="bloodb-verify-examples-") as td:
        work_root = Path(td).resolve()

        if mode == "local-pack":
            resolved_binary = (binary_path if binary_path is not None else (repo_root / "dist" / "bloodb.cgi")).resolve()
            if not resolved_binary.is_file() or not os.access(resolved_binary, os.X_OK):
                raise FileNotFoundError(
                    f"Portable bloodb binary not found or not executable: {resolved_binary}"
                )

            release_dir = work_root / "release"
            pack_dir = work_root / "npm-pack"
            pack_dir.mkdir(parents=True, exist_ok=True)

            pkg_rel.package_release(resolved_binary, clean_version, host_platform, release_dir)

            pack_home = work_root / "pack-home"
            pack_tmp = work_root / "pack-tmp"
            pack_cache = work_root / "pack-cache"
            pack_home.mkdir(parents=True, exist_ok=True)
            pack_tmp.mkdir(parents=True, exist_ok=True)
            pack_cache.mkdir(parents=True, exist_ok=True)
            pack_env = build_clean_env(pack_home, pack_tmp, pack_cache)
            pack_proc = _run_checked(
                ["npm", "pack", "--pack-destination", str(pack_dir), "--no-json"],
                cwd=repo_root / "npm",
                env=pack_env,
                label="npm-pack",
            )
            tgz_name = pack_proc.stdout.strip().splitlines()[-1].strip()
            packed_tgz = pack_dir / tgz_name
            if not packed_tgz.is_file():
                raise FileNotFoundError(f"npm pack did not produce expected tarball: {packed_tgz}")
            dep_spec = f"file:{packed_tgz}"

            with start_local_release_server(release_dir) as server_ctx:
                extracted_bin: Path | None = None
                if "mongoose" in examples:
                    res, extracted_bin = run_mongoose_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=server_ctx,
                    )
                    results.append(res)
                if "vitest" in examples:
                    results.append(
                        run_vitest_example(
                            repo_root=repo_root,
                            work_root=work_root,
                            dep_spec=dep_spec,
                            version=clean_version,
                            host_platform=host_platform,
                            server_ctx=server_ctx,
                        )
                    )
                if "jest" in examples:
                    results.append(
                        run_jest_example(
                            repo_root=repo_root,
                            work_root=work_root,
                            dep_spec=dep_spec,
                            version=clean_version,
                            host_platform=host_platform,
                            server_ctx=server_ctx,
                        )
                    )
                if "pymongo" in examples:
                    results.append(
                        run_pymongo_example(
                            repo_root=repo_root,
                            work_root=work_root,
                            dep_spec=dep_spec,
                            version=clean_version,
                            host_platform=host_platform,
                            server_ctx=server_ctx,
                            extracted_binary=extracted_bin,
                        )
                    )
        else:
            dep_spec = clean_version
            extracted_bin = None
            if "mongoose" in examples:
                res, extracted_bin = run_mongoose_example(
                    repo_root=repo_root,
                    work_root=work_root,
                    dep_spec=dep_spec,
                    version=clean_version,
                    host_platform=host_platform,
                    server_ctx=None,
                )
                results.append(res)
            if "vitest" in examples:
                results.append(
                    run_vitest_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=None,
                    )
                )
            if "jest" in examples:
                results.append(
                    run_jest_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=None,
                    )
                )
            if "pymongo" in examples:
                results.append(
                    run_pymongo_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=None,
                        extracted_binary=extracted_bin,
                    )
                )

        if "github-actions" in examples:
            gha_summary = validate_github_actions_workflow(repo_root / "examples" / "github-actions" / "ci.yml")
            results.append({"example": "github-actions", **gha_summary})

    return {
        "mode": mode,
        "version": clean_version,
        "platform": host_platform,
        "examples": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermetically verify BlooDB runnable examples")
    parser.add_argument(
        "--mode",
        choices=("local-pack", "published"),
        default="local-pack",
        help="Verification mode: local-pack (CI parity) or published (live npm smoke)",
    )
    parser.add_argument(
        "--binary",
        default=None,
        help="Path to portable bloodb binary for --mode local-pack (default: dist/bloodb.cgi)",
    )
    parser.add_argument(
        "--version",
        default="",
        help="Target @bloodb/bloodb version (default: read from npm/package.json)",
    )
    parser.add_argument(
        "--examples",
        default=",".join(ALL_EXAMPLES),
        help=f"Comma-separated subset of examples (default: {','.join(ALL_EXAMPLES)})",
    )
    args = parser.parse_args()

    selected = tuple(part.strip() for part in args.examples.split(",") if part.strip())
    binary_path = pkg_rel.resolve_cli_path(args.binary, "dist/bloodb.cgi") if args.mode == "local-pack" else None

    summary = verify_examples(
        mode=args.mode,
        binary_path=binary_path,
        version=args.version or None,
        examples=selected,
        repo_root=REPO_ROOT,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
