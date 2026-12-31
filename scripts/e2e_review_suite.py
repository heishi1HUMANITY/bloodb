#!/usr/bin/env python3
"""Opaque-box 4-tier E2E regression & scenario suite for BlooDB (ChatGPT review remediation).

Usage:
    python3 scripts/e2e_review_suite.py [BINARY] [--tier 1|2|3|4|all]
        [--list] [--filter SUBSTR] [--fail-fast] [--timeout SEC] [--verbose]

Requirements:
    - Python 3.9+ standard library only (zero third-party packages).
    - Hermetic: strips BLOODB_*, GATEWAY_INTERFACE, REQUEST_METHOD, etc. from child env.
    - Isolated: every test runs inside a fresh tempfile.TemporaryDirectory and never
      touches existing databases.
    - Opaque-box: validates observable CLI, REPL shell, HTTP, SSE, CGI, replication,
      backup/PITR, and documented on-disk contracts from README.md, AGENTS.md, and SECURITY.md.

Exit code:
    0 iff all executed tests pass (explicitly justified platform-only skips allowed).
    1 if one or more tests fail (or binary missing when executing tests).
    2 on invalid CLI arguments.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from typing import Any, Callable, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BINARY = Path("dist/bloodb")
DEFAULT_TIMEOUT = 30.0

STRIP_ENV_EXACT = {
    "GATEWAY_INTERFACE",
    "REQUEST_METHOD",
    "SCRIPT_FILENAME",
    "CONTENT_LENGTH",
    "CONTENT_TYPE",
    "HTTP_ACCEPT",
    "HTTP_X_API_KEY",
    "HTTP_AUTHORIZATION",
    "QUERY_STRING",
}

SHELL_PROMPT_RE = re.compile(r"bloodb(?: \[[^\]]*\])?> ")
TOKEN_RE = re.compile(r"^\d+:\d+$")


class SkipTest(Exception):
    """Raised only for explicitly justified platform-only skips (e.g. uid=0 chmod bypass)."""


class AssertionFailure(AssertionError):
    """Test assertion failure."""


def make_clean_env() -> Dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("BLOODB_") and k not in STRIP_ENV_EXACT
    }


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def shell_replies(output: str) -> List[Dict[str, Any]]:
    decoder = json.JSONDecoder()
    parts = SHELL_PROMPT_RE.split(output)
    responses: List[Dict[str, Any]] = []
    for part in parts[1:]:
        stripped = part.lstrip()
        if not stripped:
            continue
        obj, end = decoder.raw_decode(stripped)
        if stripped[end:].strip():
            raise ValueError(f"Unexpected trailing text after shell JSON reply: {stripped!r}")
        responses.append(obj)
    return responses


def parse_sse_events(body: str) -> List[Dict[str, str]]:
    events: List[Dict[str, str]] = []
    norm = body.replace("\r\n", "\n")
    for block in norm.split("\n\n"):
        if not block.strip():
            continue
        ev: Dict[str, str] = {"event": "message", "id": "", "data": ""}
        data_lines: List[str] = []
        for line in block.split("\n"):
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                ev["event"] = line[6:].strip()
            elif line.startswith("id:"):
                ev["id"] = line[3:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        ev["data"] = "\n".join(data_lines)
        events.append(ev)
    return events


def parse_prom_metric(text: str, name: str) -> Optional[float]:
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) >= 2 and parts[0] == name:
            try:
                return float(parts[1])
            except ValueError:
                return None
    return None


def verify_backup_manifest(bk_dir: Path) -> Dict[str, Any]:
    manifest_path = bk_dir / "backup_manifest.json"
    if not manifest_path.is_file():
        raise AssertionFailure(f"Missing backup_manifest.json in {bk_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("version") != "BlooDB-Backup-1":
        raise AssertionFailure(f"Unexpected backup manifest version: {manifest}")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise AssertionFailure(f"Backup manifest 'files' empty: {manifest}")
    for entry in files:
        p = bk_dir / entry["path"]
        if not p.is_file():
            raise AssertionFailure(f"Backup file missing: {p}")
        data = p.read_bytes()
        if len(data) != entry["bytes"]:
            raise AssertionFailure(f"Backup size mismatch for {p}: {len(data)} != {entry['bytes']}")
        got = hashlib.sha256(data).hexdigest()
        if got != entry["sha256"]:
            raise AssertionFailure(f"Backup SHA-256 mismatch for {p}: {got} != {entry['sha256']}")
    return manifest


def sort_wal_segments(arch_dir: Path) -> List[Path]:
    segs = list(arch_dir.glob("*.wal"))

    def key_fn(p: Path) -> Tuple[int, int, str]:
        m = re.match(r"^seg_(\d+)_(\d+)\.wal$", p.name)
        if m:
            return (int(m.group(1)), int(m.group(2)), p.name)
        return (10**18, 10**18, p.name)

    return sorted(segs, key=key_fn)


def metric_value(metrics_doc: Dict[str, Any], camel: str, snake: str) -> Optional[int]:
    if camel in metrics_doc and isinstance(metrics_doc[camel], (int, float)):
        return int(metrics_doc[camel])
    if snake in metrics_doc and isinstance(metrics_doc[snake], (int, float)):
        return int(metrics_doc[snake])
    return None


def make_incompressible_b64(seed: int, raw_bytes: int) -> str:
    return base64.b64encode(random.Random(seed).randbytes(raw_bytes)).decode("ascii")


def compact_json_sha256(obj: Any) -> str:
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def canonical_doc_list(docs: List[Dict[str, Any]]) -> List[str]:
    return sorted(json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False) for d in docs)


def doc_multiset_key(d: Dict[str, Any]) -> str:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class ServerHandle:
    """Managed BlooDB HTTP server subprocess with clean teardown."""

    def __init__(
        self,
        binary: Path,
        db_dir: Path,
        env: Dict[str, str],
        log_path: Path,
        api_key: Optional[str] = None,
        replica_of: Optional[str] = None,
        backup_dir: Optional[Path] = None,
        timeout: float = 10.0,
    ) -> None:
        self.binary = binary
        self.db_dir = db_dir
        self.env = env
        self.log_path = log_path
        self.api_key = api_key
        self.replica_of = replica_of
        self.backup_dir = backup_dir
        self.timeout = timeout
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.proc: Optional[subprocess.Popen[str]] = None
        self._log_file: Optional[Any] = None

    def __enter__(self) -> "ServerHandle":
        cmd = [
            str(self.binary),
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--data",
            str(self.db_dir),
        ]
        if self.api_key is not None:
            cmd.extend(["--api-key", self.api_key])
        if self.replica_of is not None:
            cmd.extend(["--replica-of", self.replica_of])
        if self.backup_dir is not None:
            cmd.extend(["--backup-dir", str(self.backup_dir)])
        self._log_file = open(self.log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            cmd,
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            text=True,
            env=self.env,
            cwd=self.db_dir.parent,
        )
        deadline = time.monotonic() + self.timeout
        last_err: Optional[Exception] = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self._close_log()
                tail = self.log_tail()
                raise AssertionFailure(f"Server exited early (rc={self.proc.returncode}):\n{tail}")
            try:
                st, body = self.get("/health", timeout=1.0)
                if st == 200 and json.loads(body).get("ok"):
                    return self
            except Exception as exc:
                last_err = exc
            time.sleep(0.1)
        self.stop()
        raise AssertionFailure(f"Server failed to become healthy ({last_err}):\n{self.log_tail()}")

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _close_log(self) -> None:
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGTERM)
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5.0)
            except Exception:
                pass
        self._close_log()

    def log_tail(self, limit: int = 2000) -> str:
        try:
            txt = self.log_path.read_text(encoding="utf-8", errors="replace")
            return txt[-limit:]
        except OSError:
            return "<no server log>"

    def get(
        self,
        path: str,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 10.0,
    ) -> Tuple[int, str]:
        req = urllib.request.Request(self.base_url + path, headers=headers or {}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(resp.status), resp.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            return int(err.code), err.read().decode("utf-8")

    def post_raw(
        self,
        path: str,
        payload: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 15.0,
    ) -> Tuple[int, str]:
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, headers=hdrs, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(resp.status), resp.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            return int(err.code), err.read().decode("utf-8")

    def post(
        self,
        path: str,
        payload: Dict[str, Any],
        key: Optional[str] = None,
        timeout: float = 15.0,
    ) -> Tuple[int, Dict[str, Any]]:
        hdrs = {"X-API-Key": key} if key is not None else {}
        st, txt = self.post_raw(path, payload, hdrs, timeout=timeout)
        return st, json.loads(txt)

    def api(
        self,
        payload: Dict[str, Any],
        key: Optional[str] = None,
        timeout: float = 15.0,
    ) -> Tuple[int, Dict[str, Any]]:
        return self.post("/api", payload, key=key, timeout=timeout)


class MockPrimaryServer:
    """Thread-safe configurable HTTP mock primary serving GET /repl/wal."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handler_fn: Callable[[int, int], Tuple[int, Dict[str, Any]]] = lambda f, l: (
            200,
            {"ok": True, "result": {"fromLsn": f, "lastLsn": 0, "batchLastLsn": 0, "frames": []}},
        )
        self.requests: List[Tuple[int, int]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/repl/wal":
                    self.send_response(404)
                    self.end_headers()
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                from_lsn = int(qs.get("fromLsn", ["0"])[0])
                limit = int(qs.get("limit", ["500"])[0])
                with outer._lock:
                    outer.requests.append((from_lsn, limit))
                    fn = outer._handler_fn
                status, body_obj = fn(from_lsn, limit)
                data = json.dumps(body_obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.httpd.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "MockPrimaryServer":
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=3.0)

    def set_pull_response(self, pull_result: Dict[str, Any], status: int = 200) -> None:
        with self._lock:
            self._handler_fn = lambda _f, _l: (status, {"ok": status == 200, "result": pull_result})

    def set_handler(self, fn: Callable[[int, int], Tuple[int, Dict[str, Any]]]) -> None:
        with self._lock:
            self._handler_fn = fn

    def request_count(self) -> int:
        with self._lock:
            return len(self.requests)

    def wait_for_requests(self, min_count: int, timeout: float = 6.0) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            cnt = self.request_count()
            if cnt >= min_count:
                return cnt
            time.sleep(0.1)
        raise AssertionFailure(f"Mock primary only saw {self.request_count()} requests (wanted >= {min_count})")


class TestContext:
    """Isolated temp-dir test harness wrapping CLI, REPL shell, HTTP server, and CGI."""

    def __init__(self, binary: Path, root: Path, timeout: float) -> None:
        self.binary = binary
        self.root = root
        self.db = root / "db"
        self.timeout = timeout
        self.env = make_clean_env()

    def assert_eq(self, got: Any, expected: Any, msg: str = "") -> None:
        if got != expected:
            prefix = f"{msg}: " if msg else ""
            raise AssertionFailure(f"{prefix}expected {expected!r}, got {got!r}")

    def assert_true(self, cond: Any, msg: str = "") -> None:
        if not cond:
            raise AssertionFailure(msg or f"Expected truthy value, got {cond!r}")

    def assert_in(self, item: Any, container: Any, msg: str = "") -> None:
        if item not in container:
            prefix = f"{msg}: " if msg else ""
            raise AssertionFailure(f"{prefix}{item!r} not found in {container!r}")

    def assert_count_eq(self, actual: List[Any], expected: List[Any], msg: str = "") -> None:
        sa = sorted(actual, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
        se = sorted(expected, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
        self.assert_eq(sa, se, msg)

    def run_cli(
        self,
        *args: Any,
        stdin: Optional[str] = None,
        allow_codes: Tuple[int, ...] = (0, 1),
        env_override: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> subprocess.CompletedProcess[str]:
        p = subprocess.run(
            [str(self.binary), *(str(a) for a in args)],
            input=stdin,
            text=True,
            capture_output=True,
            cwd=self.root,
            env=self.env if env_override is None else env_override,
            timeout=self.timeout if timeout is None else timeout,
        )
        if p.returncode not in allow_codes:
            raise AssertionFailure(
                f"CLI {args} exited {p.returncode} (allowed {allow_codes})\n"
                f"stdout: {p.stdout[-1000:]}\nstderr: {p.stderr[-1000:]}"
            )
        return p

    def raw(self, req: Dict[str, Any], db: Optional[Path] = None, timeout: Optional[float] = None) -> Dict[str, Any]:
        target = self.db if db is None else db
        p = self.run_cli("query", "--data", target, json.dumps(req), timeout=timeout)
        if not p.stdout.strip():
            raise AssertionFailure(f"Empty stdout from query {req!r}; stderr={p.stderr!r}")
        return json.loads(p.stdout)

    def q(
        self,
        action: str,
        col: Optional[str] = "items",
        db: Optional[Path] = None,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        req: Dict[str, Any] = {"action": action, **kwargs}
        if col is not None and "collection" not in req:
            req["collection"] = col
        r = self.raw(req, db=db, timeout=timeout)
        if not r.get("ok"):
            raise AssertionFailure(f"Command {action} failed unexpectedly: {r!r}")
        return r["result"]

    def q_fail(
        self,
        action: str,
        col: Optional[str] = "items",
        db: Optional[Path] = None,
        codes: Optional[Tuple[str, ...]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        req: Dict[str, Any] = {"action": action, **kwargs}
        if col is not None and "collection" not in req:
            req["collection"] = col
        r = self.raw(req, db=db)
        if r.get("ok"):
            raise AssertionFailure(f"Expected failure for {action} {kwargs}, got OK: {r!r}")
        if codes is not None and r.get("code") not in codes:
            raise AssertionFailure(f"Expected error code in {codes} for {action}, got {r!r}")
        return r

    def shell(self, cmds: List[Dict[str, Any]], db: Optional[Path] = None) -> List[Dict[str, Any]]:
        target = self.db if db is None else db
        payload = "".join(json.dumps(c) + "\n" for c in cmds) + "exit\n"
        p = self.run_cli("shell", "--data", target, stdin=payload)
        replies = shell_replies(p.stdout)
        self.assert_eq(len(replies), len(cmds), f"shell reply count mismatch; raw={p.stdout[-1000:]!r}")
        return replies

    def server(
        self,
        db: Optional[Path] = None,
        api_key: Optional[str] = None,
        replica_of: Optional[str] = None,
        backup_dir: Optional[Path] = None,
        extra_env: Optional[Dict[str, str]] = None,
        name: str = "srv",
    ) -> ServerHandle:
        target = self.db if db is None else db
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        return ServerHandle(
            binary=self.binary,
            db_dir=target,
            env=env,
            log_path=self.root / f"{name}.log",
            api_key=api_key,
            replica_of=replica_of,
            backup_dir=backup_dir,
            timeout=max(10.0, self.timeout / 2.0),
        )

    def cgi_call(
        self,
        method: str = "POST",
        payload: Optional[Dict[str, Any]] = None,
        accept: str = "application/json",
        db: Optional[Path] = None,
        api_key: Optional[str] = None,
        extra_env: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, str], bytes]:
        target = self.db if db is None else db
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        env = dict(self.env)
        env.update(
            {
                "BLOODB_DATA_DIR": str(target),
                "GATEWAY_INTERFACE": "CGI/1.1",
                "REQUEST_METHOD": method,
                "HTTP_ACCEPT": accept,
            }
        )
        if payload is not None:
            env["CONTENT_LENGTH"] = str(len(body))
            env["CONTENT_TYPE"] = "application/json"
        if api_key is not None:
            env["HTTP_X_API_KEY"] = api_key
        if extra_env:
            env.update(extra_env)
        p = subprocess.run(
            [str(self.binary)],
            input=body,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=self.root,
            timeout=self.timeout,
        )
        if p.returncode != 0:
            raise AssertionFailure(f"CGI exited {p.returncode}: stderr={p.stderr!r}")
        if b"\r\n\r\n" not in p.stdout:
            raise AssertionFailure(f"Malformed CGI response (missing CRLFCRLF): {p.stdout[:300]!r}")
        hdr_raw, out_body = p.stdout.split(b"\r\n\r\n", 1)
        hdrs: Dict[str, str] = {}
        for line in hdr_raw.decode("utf-8", errors="replace").split("\r\n"):
            if ":" in line:
                k, v = line.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        status = int(hdrs["status"].split()[0])
        return status, hdrs, out_body

    def require_non_root(self, reason: str) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            raise SkipTest(f"uid=0 bypasses chmod permission checks: {reason}")


def op(action: str, col: str = "items", **kwargs: Any) -> Dict[str, Any]:
    return {"action": action, "collection": col, **kwargs}


# ---------------------------------------------------------------------------
# Test Registry
# ---------------------------------------------------------------------------

class TestSpec:
    def __init__(
        self,
        name: str,
        tier: int,
        area: str,
        features: List[int],
        desc: str,
        fn: Callable[[TestContext], None],
    ) -> None:
        self.name = name
        self.tier = tier
        self.area = area
        self.features = features
        self.desc = desc
        self.fn = fn


TESTS: List[TestSpec] = []


def register(
    tier: int,
    area: str,
    features: List[int],
    desc: str,
) -> Callable[[Callable[[TestContext], None]], Callable[[TestContext], None]]:
    def deco(fn: Callable[[TestContext], None]) -> Callable[[TestContext], None]:
        TESTS.append(TestSpec(fn.__name__, tier, area, features, desc, fn))
        return fn

    return deco


# ===========================================================================
# TIER 1 — FEATURE COVERAGE (12 areas × >=5 isolated tests)
# ===========================================================================

# --- Area 1: Checkpoint + Page Cache Consistency (Feature #1) ---

@register(1, "checkpoint_cache", [1], "Update v=1->v=2 across repeated in-process checkpoints")
def t1_cp_cache_update_twice_in_process(ctx: TestContext) -> None:
    cp = {"action": "checkpoint"}
    rd = op("findOne", filter={"_id": "a"})
    cmds = [
        op("insertOne", document={"_id": "a", "v": 1}),
        cp,
        rd,
        op("updateOne", filter={"_id": "a"}, update={"$set": {"v": 2}}),
        cp,
        rd,
        cp,
    ]
    replies = ctx.shell(cmds)
    for r in replies:
        ctx.assert_true(r.get("ok"), f"shell cmd failed: {r}")
    ctx.assert_eq(replies[2]["result"]["document"]["v"], 1)
    live = replies[5]["result"]["document"]["v"]
    reopened = ctx.q("findOne", filter={"_id": "a"})["document"]["v"]
    ctx.assert_eq((live, reopened), (2, 2), "in-process / reopened value rolled back")


@register(1, "checkpoint_cache", [1], "Three sequential update generations in one shell session")
def t1_cp_cache_three_generations_same_shell(ctx: TestContext) -> None:
    cp = {"action": "checkpoint"}
    rd = op("findOne", filter={"_id": "acct"})
    cmds = [
        op("insertOne", document={"_id": "acct", "bal": 100}),
        cp,
        rd,
        op("updateOne", filter={"_id": "acct"}, update={"$set": {"bal": 200}}),
        cp,
        rd,
        op("updateOne", filter={"_id": "acct"}, update={"$set": {"bal": 300}}),
        cp,
        rd,
        cp,
    ]
    replies = ctx.shell(cmds)
    for r in replies:
        ctx.assert_true(r.get("ok"), f"shell cmd failed: {r}")
    ctx.assert_eq(replies[2]["result"]["document"]["bal"], 100)
    ctx.assert_eq(replies[5]["result"]["document"]["bal"], 200)
    ctx.assert_eq(replies[8]["result"]["document"]["bal"], 300)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "acct"})["document"]["bal"], 300)


@register(1, "checkpoint_cache", [1], "Inserts between checkpoints stay visible in-process and on reopen")
def t1_cp_cache_insert_after_cp_visible_across_cps(ctx: TestContext) -> None:
    cp = {"action": "checkpoint"}
    rd_all = op("find", sort={"_id": 1})
    cmds = [
        op("insertOne", document={"_id": "a", "v": 1}),
        cp,
        rd_all,
        op("insertOne", document={"_id": "b", "v": 2}),
        cp,
        rd_all,
        op("insertOne", document={"_id": "c", "v": 3}),
        cp,
        rd_all,
    ]
    replies = ctx.shell(cmds)
    for r in replies:
        ctx.assert_true(r.get("ok"), f"shell cmd failed: {r}")
    ctx.assert_eq([d["_id"] for d in replies[2]["result"]["documents"]], ["a"])
    ctx.assert_eq([d["_id"] for d in replies[5]["result"]["documents"]], ["a", "b"])
    ctx.assert_eq([d["_id"] for d in replies[8]["result"]["documents"]], ["a", "b", "c"])
    reopened = [d["_id"] for d in ctx.q("find", sort={"_id": 1})["documents"]]
    ctx.assert_eq(reopened, ["a", "b", "c"])


@register(1, "checkpoint_cache", [1], "Deletes between checkpoints never resurrect from page cache")
def t1_cp_cache_delete_after_cp_not_resurrected(ctx: TestContext) -> None:
    cp = {"action": "checkpoint"}
    rd_all = op("find", sort={"_id": 1})
    cmds = [
        op("insertMany", documents=[{"_id": "a", "v": 1}, {"_id": "b", "v": 2}]),
        cp,
        rd_all,
        op("deleteOne", filter={"_id": "a"}),
        cp,
        rd_all,
        cp,
    ]
    replies = ctx.shell(cmds)
    for r in replies:
        ctx.assert_true(r.get("ok"), f"shell cmd failed: {r}")
    ctx.assert_eq([d["_id"] for d in replies[2]["result"]["documents"]], ["a", "b"])
    ctx.assert_eq([d["_id"] for d in replies[5]["result"]["documents"]], ["b"])
    reopened = [d["_id"] for d in ctx.q("find", sort={"_id": 1})["documents"]]
    ctx.assert_eq(reopened, ["b"])


@register(1, "checkpoint_cache", [1], "Multi-page cache invalidation across checkpoints")
def t1_cp_cache_multipage_eviction_and_reload(ctx: TestContext) -> None:
    pad = "x" * 700
    docs = [{"_id": f"d{i:02d}", "n": i, "pad": pad} for i in range(45)]
    cp = {"action": "checkpoint"}
    cmds = [
        op("insertMany", documents=docs),
        cp,
        op("find", sort={"_id": 1}),
        op("updateOne", filter={"_id": "d00"}, update={"$set": {"n": 1000}}),
        op("updateOne", filter={"_id": "d44"}, update={"$set": {"n": 2000}}),
        cp,
        op("findOne", filter={"_id": "d00"}),
        op("findOne", filter={"_id": "d44"}),
        cp,
    ]
    replies = ctx.shell(cmds)
    for r in replies:
        ctx.assert_true(r.get("ok"), f"shell cmd failed: {r}")
    ctx.assert_eq(len(replies[2]["result"]["documents"]), 45)
    ctx.assert_eq(replies[6]["result"]["document"]["n"], 1000)
    ctx.assert_eq(replies[7]["result"]["document"]["n"], 2000)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "d00"})["document"]["n"], 1000)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "d44"})["document"]["n"], 2000)


@register(1, "checkpoint_cache", [1], "Secondary index lookup stays consistent across repeated checkpoints")
def t1_cp_cache_index_lookup_and_scan_agree_across_cps(ctx: TestContext) -> None:
    cp = {"action": "checkpoint"}
    cmds = [
        op("createIndex", key={"tag": 1}),
        op("insertMany", documents=[{"_id": "1", "tag": "alpha"}, {"_id": "2", "tag": "beta"}]),
        cp,
        op("find", filter={"tag": "alpha"}, sort={"_id": 1}),
        op("updateOne", filter={"_id": "1"}, update={"$set": {"tag": "gamma"}}),
        cp,
        op("find", filter={"tag": "alpha"}, sort={"_id": 1}),
        op("find", filter={"tag": "gamma"}, sort={"_id": 1}),
        cp,
    ]
    replies = ctx.shell(cmds)
    for r in replies:
        ctx.assert_true(r.get("ok"), f"shell cmd failed: {r}")
    ctx.assert_eq([d["_id"] for d in replies[3]["result"]["documents"]], ["1"])
    ctx.assert_eq(replies[6]["result"]["documents"], [])
    ctx.assert_eq([d["_id"] for d in replies[7]["result"]["documents"]], ["1"])
    ctx.assert_eq(ctx.q("find", filter={"tag": "alpha"})["documents"], [])
    ctx.assert_eq([d["_id"] for d in ctx.q("find", filter={"tag": "gamma"})["documents"]], ["1"])


# --- Area 2: Atomic Generational Checkpoint & Crash Simulation (Feature #2) ---

@register(1, "atomic_checkpoint", [2], "Overlay new pages/ + wal_archive/ onto pre-checkpoint copy (WAL intact)")
def t1_atomic_cp_overlay_with_wal_intact(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "v": "v1"})
    ctx.q("checkpoint", col=None)
    big_val = "".join(f"{x:04x}" for x in range(1000))
    ctx.q("updateOne", filter={"_id": "a"}, update={"$set": {"v": big_val}})
    before = ctx.root / "interrupted"
    shutil.copytree(ctx.db, before)
    ctx.q("checkpoint", col=None)
    for name in ("pages", "wal_archive"):
        src = ctx.db / name
        if src.exists():
            shutil.copytree(src, before / name, dirs_exist_ok=True)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "a"}, db=before)["document"]["v"], big_val)


@register(1, "atomic_checkpoint", [2], "Crash right after snapshot.bdb switch before WAL truncation")
def t1_atomic_cp_overlay_with_newer_wal_frames(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "v": 1})
    ctx.q("checkpoint", col=None)
    ctx.q("updateOne", filter={"_id": "a"}, update={"$set": {"v": 2}})
    crashed = ctx.root / "crashed_before_truncate"
    shutil.copytree(ctx.db, crashed)
    ctx.q("checkpoint", col=None)
    # Simulate snapshot.bdb + pages/ + wal_archive/ updated while old wal.log was not yet truncated.
    shutil.copy2(ctx.db / "snapshot.bdb", crashed / "snapshot.bdb")
    for name in ("pages", "wal_archive"):
        if (ctx.db / name).exists():
            shutil.copytree(ctx.db / name, crashed / name, dirs_exist_ok=True)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "a"}, db=crashed)["document"]["v"], 2)
    ctx.q("insertOne", document={"_id": "b", "v": 3}, db=crashed)
    ctx.assert_eq(ctx.q("count", db=crashed)["count"], 2)


@register(1, "atomic_checkpoint", [2], "Crash after snapshot switch with both pre-cp and newer post-cp WAL frames")
def t1_atomic_cp_crash_after_snap_with_post_cp_wal(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "v": 1})
    ctx.q("checkpoint", col=None)
    ctx.q("insertOne", document={"_id": "b", "v": 2})
    wal_fork = ctx.root / "wal_fork"
    shutil.copytree(ctx.db, wal_fork)
    ctx.q("checkpoint", col=None)
    # Add a strictly newer frame on wal_fork so wal.log holds [LSN_b, LSN_c].
    ctx.q("insertOne", document={"_id": "c", "v": 3}, db=wal_fork)
    # Overlay gen2 snapshot + pages + archive onto wal_fork while keeping wal_fork's wal.log.
    shutil.copy2(ctx.db / "snapshot.bdb", wal_fork / "snapshot.bdb")
    for name in ("pages", "wal_archive"):
        if (ctx.db / name).exists():
            shutil.copytree(ctx.db / name, wal_fork / name, dirs_exist_ok=True)
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1}, db=wal_fork)["documents"]]
    ctx.assert_eq(ids, ["a", "b", "c"])


@register(1, "atomic_checkpoint", [2], "Old generational and orphan page files are GC'd on checkpoint")
def t1_atomic_cp_orphan_page_files_gc_on_checkpoint(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "v": 1})
    ctx.q("checkpoint", col=None)
    gen1_files = {p.name for p in (ctx.db / "pages").glob("*.pages")}
    ctx.assert_true(len(gen1_files) >= 1, "expected at least one .pages file after checkpoint 1")
    orphan = ctx.db / "pages" / "items.000000000099.pages"
    orphan.write_bytes(b"ORPHAN_PAGE_DATA")
    ctx.q("updateOne", filter={"_id": "a"}, update={"$set": {"v": 2}})
    ctx.q("checkpoint", col=None)
    remaining = {p.name for p in (ctx.db / "pages").glob("*.pages")}
    ctx.assert_true("items.000000000099.pages" not in remaining, f"orphan not GC'd on checkpoint: {remaining}")
    # If generational filenames are used, old gen files should be gone after switching.
    if any(re.search(r"\.\d{12}\.pages$", n) for n in gen1_files):
        still_old = gen1_files & remaining
        ctx.assert_eq(still_old, set(), f"old generation page files leaked: {still_old}")
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "a"})["document"]["v"], 2)


@register(1, "atomic_checkpoint", [2], "Orphan page file from crashed pre-switch checkpoint is GC'd on recovery")
def t1_atomic_cp_orphan_gc_on_recovery(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "v": 1})
    ctx.q("checkpoint", col=None)
    orphan = ctx.db / "pages" / "items.000000000099.pages"
    orphan.write_bytes(b"UNREFERENCED_PRE_SWITCH_GEN")
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "a"})["document"]["v"], 1)
    # Trigger recovery/write without explicit checkpoint.
    ctx.q("insertOne", document={"_id": "b", "v": 2})
    ctx.assert_true(not orphan.exists(), f"orphan {orphan.name} was not GC'd on recovery write")
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1})["documents"]]
    ctx.assert_eq(ids, ["a", "b"])


@register(1, "atomic_checkpoint", [2, 19], "Differential checkpoint preserves unmodified cold collection pages")
def t1_atomic_cp_differential_unmodified_col(ctx: TestContext) -> None:
    ctx.q("insertOne", col="cold", document={"_id": "c1", "val": "frozen"})
    ctx.q("insertOne", col="hot", document={"_id": "h1", "val": 1})
    ctx.q("checkpoint", col=None)
    cold_before = {p.name: p.read_bytes() for p in (ctx.db / "pages").glob("cold*.pages")}
    ctx.assert_true(bool(cold_before), "expected cold collection .pages file after cp1")
    ctx.q("updateOne", col="hot", filter={"_id": "h1"}, update={"$set": {"val": 2}})
    ctx.q("checkpoint", col=None)
    cold_after = {p.name: p.read_bytes() for p in (ctx.db / "pages").glob("cold*.pages")}
    ctx.assert_eq(cold_after, cold_before, "unmodified cold collection pages should be carried forward")
    ctx.assert_eq(ctx.q("findOne", col="cold", filter={"_id": "c1"})["document"]["val"], "frozen")
    ctx.assert_eq(ctx.q("findOne", col="hot", filter={"_id": "h1"})["document"]["val"], 2)


@register(1, "atomic_checkpoint", [2], "P0-1: deleted snapshot.bdb fails closed without GC or WAL truncation and allows PITR recovery")
def t1_p01_missing_snapshot_preserves_data_and_pitr(ctx: TestContext) -> None:
    ctx.q("createIndex", key={"email": 1}, unique=True)
    ctx.q("insertMany", documents=[
        {"_id": "u1", "email": "a@example.com", "bal": 100},
        {"_id": "u2", "email": "b@example.com", "bal": 200},
    ])
    ctx.q("checkpoint", col=None)
    snap_path = ctx.db / "snapshot.bdb"
    orig_snap = snap_path.read_bytes()
    ctx.assert_eq(orig_snap[:8], b"BLOODB03")
    pages_before = {p.name: p.read_bytes() for p in (ctx.db / "pages").iterdir() if p.is_file()}
    ctx.assert_true(any(n.endswith(".pages") for n in pages_before), "expected .pages file")
    ctx.assert_true(any(n.endswith(".idx") for n in pages_before), "expected .idx sidecar")
    arch_before = {p.name: p.read_bytes() for p in (ctx.db / "wal_archive").iterdir() if p.is_file()}
    ctx.assert_true(bool(arch_before), "expected archived WAL segment")

    # Add post-checkpoint write + 15B torn tail + orphan page file, then remove snapshot.bdb.
    ctx.q("insertOne", document={"_id": "u3", "email": "c@example.com", "bal": 300})
    wal_path = ctx.db / "wal.log"
    wal_raw = wal_path.read_bytes()
    wal_torn = wal_raw + wal_raw[:15]
    wal_path.write_bytes(wal_torn)
    orphan = ctx.db / "pages" / "items.000000000099.pages"
    orphan.write_bytes(b"KEEP_ME_ON_CORRUPT")
    pages_with_orphan = dict(pages_before)
    pages_with_orphan[orphan.name] = b"KEEP_ME_ON_CORRUPT"
    snap_path.unlink()

    for action, kwargs in (
        ("find", {}),
        ("findOne", {"filter": {"_id": "u1"}}),
        ("stats", {"col": None}),
        ("insertOne", {"document": {"_id": "u4", "email": "d@example.com", "bal": 400}}),
        ("checkpoint", {"col": None}),
    ):
        ctx.q_fail(action, codes=("CORRUPT_STORAGE",), **kwargs)

    pages_after = {p.name: p.read_bytes() for p in (ctx.db / "pages").iterdir() if p.is_file()}
    ctx.assert_eq(pages_after, pages_with_orphan)
    arch_after = {p.name: p.read_bytes() for p in (ctx.db / "wal_archive").iterdir() if p.is_file()}
    ctx.assert_eq(arch_after, arch_before)
    ctx.assert_eq(wal_path.read_bytes(), wal_torn)

    # Restore from wal_archive + wal.log via PITR into a fresh directory.
    restored = ctx.root / "p01_restored"
    ctx.run_cli("pitr", "--data", ctx.db, "--dest", restored, allow_codes=(0,))
    ctx.assert_eq(ctx.q("count", db=restored)["count"], 3)


@register(1, "atomic_checkpoint", [2], "P0-2: BLOODB03 header+payload checksum catches gen/last_lsn/plen flips and reads legacy BLOODB02")
def t1_p02_bloodb03_header_checksum_and_v2_compat(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a1", "bal": 100})
    ctx.q("insertOne", document={"_id": "a2", "bal": 200})
    ctx.q("checkpoint", col=None)
    snap_path = ctx.db / "snapshot.bdb"
    orig = snap_path.read_bytes()
    ctx.assert_eq(orig[:8], b"BLOODB03")
    gen, last_lsn, plen = struct.unpack_from("<QQQ", orig, 8)
    ctx.assert_eq(gen, 1)
    ctx.assert_eq(last_lsn, 2)
    ctx.assert_eq(plen, len(orig) - 64)

    # Commit LSN 3 + 15B torn tail + orphan page file.
    ctx.q("insertOne", document={"_id": "a3", "bal": 300})
    wal_path = ctx.db / "wal.log"
    wal_raw = wal_path.read_bytes()
    wal_torn = wal_raw + wal_raw[:15]
    wal_path.write_bytes(wal_torn)
    orphan = ctx.db / "pages" / "items.000000000077.pages"
    orphan.write_bytes(b"KEEP_ORPHAN")
    pages_before = {p.name: p.read_bytes() for p in (ctx.db / "pages").iterdir() if p.is_file()}

    # Mutate header last_lsn 2 -> 3, gen bit 63, plen bit 63, and magic downgrade 3 -> 2.
    forged_lsn = bytearray(orig)
    struct.pack_into("<Q", forged_lsn, 16, 3)
    forged_gen = bytearray(orig)
    forged_gen[15] ^= 0x80
    forged_plen = bytearray(orig)
    forged_plen[31] ^= 0x80
    downgraded = bytearray(orig)
    downgraded[7] = ord("2")
    for label, blob in (
        ("last_lsn 2->3", forged_lsn),
        ("gen bit63", forged_gen),
        ("plen bit63", forged_plen),
        ("magic downgrade", downgraded),
    ):
        snap_path.write_bytes(bytes(blob))
        ctx.q_fail("find", codes=("CORRUPT_STORAGE",))
        ctx.q_fail("insertOne", codes=("CORRUPT_STORAGE",), document={"_id": "a4"})
        ctx.q_fail("checkpoint", codes=("CORRUPT_STORAGE",), col=None)
        ctx.assert_eq(wal_path.read_bytes(), wal_torn, f"WAL truncated on {label}")
        pages_after = {p.name: p.read_bytes() for p in (ctx.db / "pages").iterdir() if p.is_file()}
        ctx.assert_eq(pages_after, pages_before, f"pages GC'd on {label}")

    # Rewrite as genuine legacy BLOODB02 (payload-only SHA-256), verify read + LSN 3 replay + upgrade to BLOODB03 + GC on writer.
    payload = orig[64:]
    v2_snap = b"BLOODB02" + orig[8:32] + hashlib.sha256(payload).digest() + payload
    snap_path.write_bytes(v2_snap)
    ctx.assert_eq(ctx.q("count")["count"], 3)
    ctx.q("checkpoint", col=None)
    ctx.assert_true(not orphan.exists(), "orphan should be GC'd once valid snapshot is restored and checkpoint runs")
    ctx.assert_eq(snap_path.read_bytes()[:8], b"BLOODB03")


@register(1, "atomic_checkpoint", [2, 5], "P0-3: chmod 0200 unreadable wal.log fails closed IO_ERROR without truncating or dropping committed writes")
def t1_p03_unreadable_wal_never_truncated_on_checkpoint(ctx: TestContext) -> None:
    ctx.require_non_root("chmod 0200 read denial requires non-root")
    ctx.q("insertOne", document={"_id": "a1", "bal": 100})
    ctx.q("checkpoint", col=None)
    ctx.q("insertOne", document={"_id": "a2", "bal": 200})
    wal_path = ctx.db / "wal.log"
    snap_path = ctx.db / "snapshot.bdb"
    wal_before = wal_path.read_bytes()
    snap_before = snap_path.read_bytes()
    ctx.assert_true(len(wal_before) > 0, "expected uncheckpointed wal.log bytes")

    os.chmod(wal_path, 0o200)
    try:
        for action, kwargs in (
            ("find", {}),
            ("insertOne", {"document": {"_id": "a3", "bal": 300}}),
            ("checkpoint", {"col": None}),
        ):
            ctx.q_fail(action, codes=("IO_ERROR",), **kwargs)
        p_pitr = ctx.run_cli("pitr", "--data", ctx.db, "--dest", ctx.root / "p03_pitr_out", allow_codes=(1,))
        ctx.assert_in("IO_ERROR", p_pitr.stdout)
        ctx.assert_true(not (ctx.root / "p03_pitr_out").exists(), "failed PITR must not create destDir")
    finally:
        os.chmod(wal_path, 0o644)

    ctx.assert_eq(wal_path.read_bytes(), wal_before)
    ctx.assert_eq(snap_path.read_bytes(), snap_before)
    docs = ctx.q("find", sort={"_id": 1})["documents"]
    ctx.assert_eq([d["_id"] for d in docs], ["a1", "a2"])


@register(1, "wal_integrity_and_pitr", [4, 20], "P0-4: PITR and backup reject populated/same/symlink/missing-src dests and leave dest uncreated on error")
def t1_p04_pitr_and_backup_dest_safety_and_atomic_validation(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "s1", "v": 1})
    ctx.q("checkpoint", col=None)
    ctx.q("insertOne", document={"_id": "s2", "v": 2})

    existing = ctx.root / "existing_db"
    ctx.q("createIndex", col="keep", key={"v": 1}, db=existing)
    ctx.q("insertOne", col="keep", document={"_id": "k1", "v": 10}, db=existing)
    ctx.q("checkpoint", col=None, db=existing)
    ctx.q("insertOne", col="keep", document={"_id": "k2", "v": 20}, db=existing)
    ex_snap = (existing / "snapshot.bdb").read_bytes()
    ex_wal = (existing / "wal.log").read_bytes()
    ex_pages = {p.name: p.read_bytes() for p in (existing / "pages").iterdir() if p.is_file()}

    # Existing populated DB must be rejected by CLI pitr, RPC restorePitr, and backup without modifying any files.
    p_ex = ctx.run_cli("pitr", "--data", ctx.db, "--dest", existing, allow_codes=(1,))
    ctx.assert_in("VALIDATION_FAILED", p_ex.stdout)
    ctx.q_fail("restorePitr", col=None, codes=("VALIDATION_FAILED",), destDir=str(existing))
    ctx.q_fail("backup", col=None, codes=("VALIDATION_FAILED",), destDir=str(existing))
    ctx.assert_eq((existing / "snapshot.bdb").read_bytes(), ex_snap)
    ctx.assert_eq((existing / "wal.log").read_bytes(), ex_wal)
    ctx.assert_eq({p.name: p.read_bytes() for p in (existing / "pages").iterdir() if p.is_file()}, ex_pages)
    ctx.assert_eq(ctx.q("count", col="keep", db=existing)["count"], 2)

    # Same directory, dot alias, reserved subdirs, and symlink destination must be rejected.
    sym_dest = ctx.root / "sym_to_src"
    sym_dest.symlink_to(ctx.db)
    for bad in (str(ctx.db), f"{ctx.db}/.", str(ctx.db / "pages"), str(ctx.db / "wal_archive" / "sub"), str(sym_dest)):
        ctx.q_fail("restorePitr", col=None, codes=("VALIDATION_FAILED",), destDir=bad)
        ctx.q_fail("backup", col=None, codes=("VALIDATION_FAILED",), destDir=bad)

    # Nonexistent sourceDir (including --lsn 0) and unreachable targetLsn must not create destDir.
    missing_src = ctx.root / "does_not_exist_src"
    missing_dst = ctx.root / "must_not_exist_1"
    p_ns = ctx.run_cli("pitr", "--data", missing_src, "--dest", missing_dst, allow_codes=(1,))
    ctx.assert_in("NOT_FOUND", p_ns.stdout)
    p_ns0 = ctx.run_cli("pitr", "--data", missing_src, "--dest", missing_dst, "--lsn", "0", allow_codes=(1,))
    ctx.assert_in("NOT_FOUND", p_ns0.stdout)
    ctx.assert_true(not missing_dst.exists(), "missing source PITR must not create destDir")

    unreached_dst = ctx.root / "must_not_exist_2"
    p_ur = ctx.run_cli("pitr", "--data", ctx.db, "--dest", unreached_dst, "--lsn", "999", allow_codes=(1,))
    ctx.assert_in("CORRUPT_STORAGE", p_ur.stdout)
    ctx.assert_true(not unreached_dst.exists(), "unreachable targetLsn PITR must not create destDir")

    # Both an existing empty directory and a brand-new directory must succeed.
    empty_dst = ctx.root / "empty_ok"
    empty_dst.mkdir()
    ctx.run_cli("pitr", "--data", ctx.db, "--dest", empty_dst, allow_codes=(0,))
    ctx.assert_eq(ctx.q("count", db=empty_dst)["count"], 2)

    fresh_dst = ctx.root / "fresh_ok"
    ctx.run_cli("pitr", "--data", ctx.db, "--dest", fresh_dst, "--lsn", "1", allow_codes=(0,))
    ctx.assert_eq(ctx.q("count", db=fresh_dst)["count"], 1)

    # Concurrent multi-process PITR against the same destination: exactly 1 succeeds, 3 fail VALIDATION_FAILED.
    conc_pitr_dst = ctx.root / "conc_pitr_dst"
    def run_pitr_once(_idx: int) -> Tuple[int, str]:
        p = ctx.run_cli("pitr", "--data", ctx.db, "--dest", conc_pitr_dst, allow_codes=(0, 1))
        return p.returncode, p.stdout

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        pitr_results = list(ex.map(run_pitr_once, range(4)))
    pitr_ok = [r for r in pitr_results if r[0] == 0]
    pitr_fail = [r for r in pitr_results if r[0] != 0]
    ctx.assert_eq(len(pitr_ok), 1, f"expected exactly 1 concurrent PITR success, got {pitr_results}")
    ctx.assert_eq(len(pitr_fail), 3, f"expected 3 concurrent PITR rejections, got {pitr_results}")
    for _, out in pitr_fail:
        ctx.assert_in("VALIDATION_FAILED", out)
    ctx.assert_eq(ctx.q("count", db=conc_pitr_dst)["count"], 2)

    # Concurrent multi-process backup against the same destination: exactly 1 succeeds, 3 fail VALIDATION_FAILED.
    conc_bk_dst = ctx.root / "conc_bk_dst"
    def run_bk_once(_idx: int) -> Tuple[int, str]:
        p = ctx.run_cli("backup", "--data", ctx.db, "--dest", conc_bk_dst, allow_codes=(0, 1))
        return p.returncode, p.stdout

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        bk_results = list(ex.map(run_bk_once, range(4)))
    bk_ok = [r for r in bk_results if r[0] == 0]
    bk_fail = [r for r in bk_results if r[0] != 0]
    ctx.assert_eq(len(bk_ok), 1, f"expected exactly 1 concurrent backup success, got {bk_results}")
    ctx.assert_eq(len(bk_fail), 3, f"expected 3 concurrent backup rejections, got {bk_results}")
    for _, out in bk_fail:
        ctx.assert_in("VALIDATION_FAILED", out)
    verify_backup_manifest(conc_bk_dst)

    # Concurrent PITR vs Engine writer+checkpoint on the same destination: writer commits are never lost or corrupted.
    for rnd in range(5):
        race_db = ctx.root / f"conc_race_db_{rnd}"
        barrier = threading.Barrier(2)

        def race_pitr() -> Tuple[int, str]:
            barrier.wait(timeout=10.0)
            p = ctx.run_cli("pitr", "--data", ctx.db, "--dest", race_db, allow_codes=(0, 1))
            return p.returncode, p.stdout

        def race_writer() -> None:
            barrier.wait(timeout=10.0)
            ctx.q("insertOne", document={"_id": "w1", "owner": "writer"}, db=race_db)
            ctx.q("checkpoint", col=None, db=race_db)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            fp = ex.submit(race_pitr)
            fw = ex.submit(race_writer)
            pr_rc, pr_out = fp.result()
            fw.result()
        if pr_rc != 0:
            ctx.assert_in("VALIDATION_FAILED", pr_out)
        wdoc = ctx.q("findOne", filter={"_id": "w1"}, db=race_db)["document"]
        ctx.assert_eq(wdoc["owner"], "writer")
        expected_cnt = 3 if pr_rc == 0 else 1
        ctx.assert_eq(ctx.q("count", db=race_db)["count"], expected_cnt)


@register(1, "wal_integrity_and_pitr", [4, 20], "P0-5: PITR and backup resolve intermediate symlinks + '..' and write strictly to the validated locked path")
def t1_p05_pitr_and_backup_intermediate_symlink_dotdot_safety(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a1", "owner": "procA"})
    ctx.q("checkpoint", col=None)
    ctx.q("insertOne", document={"_id": "a2", "owner": "procA"})

    real_container = ctx.root / "real_container"
    real_sub = real_container / "sub"
    real_sub.mkdir(parents=True)
    real_victim = real_container / "victim_db"
    ctx.q("insertOne", col="b_keep", document={"_id": "b1", "owner": "procB"}, db=real_victim)
    ctx.q("checkpoint", col=None, db=real_victim)
    ctx.q("insertOne", col="b_keep", document={"_id": "b2", "owner": "procB"}, db=real_victim)
    v_snap = (real_victim / "snapshot.bdb").read_bytes()
    v_wal = (real_victim / "wal.log").read_bytes()
    v_pages = {p.name: p.read_bytes() for p in (real_victim / "pages").iterdir() if p.is_file()}

    # Decoy directory at lexical normalize(link/../victim_db) is empty.
    decoy_victim = ctx.root / "victim_db"
    decoy_victim.mkdir()

    link_abs = ctx.root / "link_abs"
    link_rel = ctx.root / "link_rel"
    link_abs.symlink_to(real_sub)
    link_rel.symlink_to("real_container/sub")

    for bad_victim in (f"{link_abs}/../victim_db", f"{link_rel}/../victim_db"):
        p_pitr = ctx.run_cli("pitr", "--data", ctx.db, "--dest", bad_victim, allow_codes=(1,))
        ctx.assert_in("VALIDATION_FAILED", p_pitr.stdout)
        ctx.q_fail("restorePitr", col=None, codes=("VALIDATION_FAILED",), destDir=bad_victim)
        p_bk = ctx.run_cli("backup", "--data", ctx.db, "--dest", bad_victim, allow_codes=(1,))
        ctx.assert_in("VALIDATION_FAILED", p_bk.stdout)
        ctx.q_fail("backup", col=None, codes=("VALIDATION_FAILED",), destDir=bad_victim)

    ctx.assert_eq((real_victim / "snapshot.bdb").read_bytes(), v_snap)
    ctx.assert_eq((real_victim / "wal.log").read_bytes(), v_wal)
    ctx.assert_eq({p.name: p.read_bytes() for p in (real_victim / "pages").iterdir() if p.is_file()}, v_pages)
    ctx.assert_eq(ctx.q("count", col="b_keep", db=real_victim)["count"], 2)
    ctx.assert_eq(list(decoy_victim.iterdir()), [], "decoy dir must remain untouched with no lock file")

    # Source-aliasing, trailing symlink, and missing component before '..' must all fail VALIDATION_FAILED.
    link_src_pages = ctx.root / "link_to_src_pages"
    link_src_pages.symlink_to(ctx.db / "pages")
    empty_leaf = real_container / "empty_leaf"
    empty_leaf.mkdir()
    sym_leaf = real_container / "sym_leaf"
    sym_leaf.symlink_to(empty_leaf)
    for bad in (
        f"{link_src_pages}/..",
        f"{link_src_pages}/../wal_archive/sub",
        f"{link_abs}/../sym_leaf",
        f"{link_abs}/../sym_leaf/",
        f"{ctx.root}/missing_dir/../out",
    ):
        ctx.q_fail("restorePitr", col=None, codes=("VALIDATION_FAILED",), destDir=bad)
        ctx.q_fail("backup", col=None, codes=("VALIDATION_FAILED",), destDir=bad)
    ctx.assert_true(not (ctx.root / "out").exists(), "missing_dir/../out must not create lexical sibling")
    ctx.assert_eq(list(empty_leaf.iterdir()), [])

    # Valid PITR/backup via intermediate symlink + '..' when lexical normalize paths hold populated DBs.
    decoy_pitr = ctx.root / "fresh_pitr"
    decoy_bk = ctx.root / "fresh_bk"
    for d in (decoy_pitr, decoy_bk):
        ctx.q("insertOne", col="keep", document={"_id": "k1", "owner": "decoy"}, db=d)
        ctx.q("checkpoint", col=None, db=d)

    real_fresh_pitr = real_container / "fresh_pitr"
    real_fresh_bk = real_container / "fresh_bk"
    ctx.run_cli("pitr", "--data", ctx.db, "--dest", f"{link_abs}/../fresh_pitr", allow_codes=(0,))
    ctx.run_cli("backup", "--data", ctx.db, "--dest", f"{link_rel}/../fresh_bk", allow_codes=(0,))

    ctx.assert_eq(ctx.q("count", db=real_fresh_pitr)["count"], 2)
    verify_backup_manifest(real_fresh_bk)
    ctx.assert_eq(ctx.q("count", col="keep", db=decoy_pitr)["count"], 1)
    ctx.assert_eq(ctx.q("count", col="keep", db=decoy_bk)["count"], 1)


# --- Area 3: Upsert _id Duplicate Check & _id Immutability (Feature #13) ---

@register(1, "upsert_id_safety", [13], "updateOne upsert with non-matching filter on existing _id fails DUPLICATE_KEY")
def t1_upsert_updateone_conflicting_id_version_mismatch(ctx: TestContext) -> None:
    original = {"_id": "user1", "version": 2, "balance": 10000}
    ctx.q("insertOne", document=original)
    r = ctx.q_fail(
        "updateOne",
        codes=("DUPLICATE_KEY",),
        filter={"_id": "user1", "version": 1},
        update={"$set": {"name": "Alice"}},
        upsert=True,
    )
    ctx.assert_eq(r.get("code"), "DUPLICATE_KEY")
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "user1"})["document"], original)


@register(1, "upsert_id_safety", [13], "updateMany upsert with non-matching filter on existing _id fails DUPLICATE_KEY")
def t1_upsert_updatemany_conflicting_id(ctx: TestContext) -> None:
    original = {"_id": "u1", "version": 5, "note": "keep"}
    ctx.q("insertOne", document=original)
    ctx.q_fail(
        "updateMany",
        codes=("DUPLICATE_KEY",),
        filter={"_id": "u1", "version": 1},
        update={"$set": {"note": "corrupted"}},
        upsert=True,
    )
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "u1"})["document"], original)


@register(1, "upsert_id_safety", [13], "findOneAndUpdate upsert with conflicting _id fails DUPLICATE_KEY")
def t1_upsert_findoneandupdate_conflicting_id(ctx: TestContext) -> None:
    original = {"_id": "u1", "version": 3, "bal": 500}
    ctx.q("insertOne", document=original)
    ctx.q_fail(
        "findOneAndUpdate",
        codes=("DUPLICATE_KEY",),
        filter={"_id": "u1", "version": 1},
        update={"$set": {"bal": 999}},
        upsert=True,
        returnDocument="after",
    )
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "u1"})["document"], original)


@register(1, "upsert_id_safety", [13], "Upsert with {_id: {$eq: ...}} inserts when absent and rejects conflict")
def t1_upsert_eq_operator_id_conflict(ctx: TestContext) -> None:
    # Absent case should insert with explicit _id.
    res = ctx.q(
        "updateOne",
        filter={"_id": {"$eq": "b"}, "version": 1},
        update={"$set": {"name": "Bob"}},
        upsert=True,
    )
    ctx.assert_eq(res.get("upsertedId"), "b")
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "b"})["document"]["name"], "Bob")
    # Existing _id with mismatched version must fail DUPLICATE_KEY.
    original = {"_id": "a", "version": 2, "keep": True}
    ctx.q("insertOne", document=original)
    ctx.q_fail(
        "updateOne",
        codes=("DUPLICATE_KEY",),
        filter={"_id": {"$eq": "a"}, "version": 1},
        update={"$set": {"keep": False}},
        upsert=True,
    )
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "a"})["document"], original)


@register(1, "upsert_id_safety", [13], "$setOnInsert._id works when absent and rejects duplicate when present")
def t1_upsert_setoninsert_id_conflict_and_new(ctx: TestContext) -> None:
    ctx.q(
        "updateOne",
        filter={"email": "new@example.com"},
        update={"$setOnInsert": {"_id": "z", "role": "guest"}},
        upsert=True,
    )
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "z"})["document"]["email"], "new@example.com")
    original = {"_id": "a", "email": "real@example.com"}
    ctx.q("insertOne", document=original)
    ctx.q_fail(
        "updateOne",
        codes=("DUPLICATE_KEY",),
        filter={"email": "other@example.com"},
        update={"$setOnInsert": {"_id": "a", "role": "attacker"}},
        upsert=True,
    )
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "a"})["document"], original)


@register(1, "upsert_id_safety", [13], "$inc on _id is rejected on both existing doc and upsert")
def t1_upsert_inc_id_rejected(ctx: TestContext) -> None:
    original = {"_id": 1, "n": 10}
    ctx.q("insertOne", document=original)
    ctx.q_fail("updateOne", filter={"_id": 1}, update={"$inc": {"_id": 1}})
    ctx.q_fail("updateOne", filter={"n": 999}, update={"$inc": {"_id": 1}}, upsert=True)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": 1})["document"], original)


@register(1, "upsert_id_safety", [13], "_id immutability enforced across all update operators")
def t1_upsert_id_immutability_across_operators(ctx: TestContext) -> None:
    original = {"_id": 10, "val": 1}
    ctx.q("insertOne", document=original)
    bad_updates = [
        {"$set": {"_id": 20}},
        {"$set": {"_id.sub": 1}},
        {"$unset": {"_id": ""}},
        {"$rename": {"_id": "oldId"}},
        {"$mul": {"_id": 2}},
        {"$min": {"_id": 0}},
        {"$max": {"_id": 99}},
        {"$push": {"_id": 1}},
        {"$addToSet": {"_id": 1}},
        {"$pop": {"_id": 1}},
        {"$pull": {"_id": 1}},
        {"$pullAll": {"_id": [1]}},
        {"$currentDate": {"_id": True}},
    ]
    for upd in bad_updates:
        ctx.q_fail("updateOne", filter={"_id": 10}, update=upd)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": 10})["document"], original)


# --- Area 4: Partial & Standard TTL Indexes (Features #14, #17) ---

@register(1, "ttl_and_partial_ttl", [14], "Partial TTL deletes only expired docs matching partialFilterExpression")
def t1_partial_ttl_preserves_permanent_docs(ctx: TestContext) -> None:
    ctx.q(
        "createIndex",
        key={"created": 1},
        expireAfterSeconds=60,
        partialFilterExpression={"temporary": True},
    )
    old = {"$date": "2020-01-01T00:00:00Z"}
    future = {"$date": "2099-01-01T00:00:00Z"}
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "perm_old", "temporary": False, "created": old},
            {"_id": "temp_old", "temporary": True, "created": old},
            {"_id": "temp_fresh", "temporary": True, "created": future},
            {"_id": "no_flag_old", "created": old},
        ],
    )
    res = ctx.q("sweepTtl", col=None)
    ctx.assert_eq(res["deletedCount"], 1)
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1})["documents"]]
    ctx.assert_eq(ids, ["no_flag_old", "perm_old", "temp_fresh"])


@register(1, "ttl_and_partial_ttl", [14], "Standard TTL deletes only expired DateTime docs")
def t1_standard_ttl_deletes_only_expired(ctx: TestContext) -> None:
    ctx.q("createIndex", key={"created": 1}, expireAfterSeconds=60)
    old = {"$date": "2020-01-01T00:00:00Z"}
    future = {"$date": "2099-01-01T00:00:00Z"}
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "exp", "created": old},
            {"_id": "fresh", "created": future},
            {"_id": "missing"},
            {"_id": "str_bad", "created": "not-a-date"},
            {"_id": "int_val", "created": 12345},
        ],
    )
    ctx.q("sweepTtl", col=None)
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1})["documents"]]
    ctx.assert_eq(ids, ["fresh", "int_val", "missing", "str_bad"])


@register(1, "ttl_and_partial_ttl", [14], "Compound TTL index rejected on createIndex")
def t1_ttl_compound_index_rejected(ctx: TestContext) -> None:
    ctx.q_fail(
        "createIndex",
        codes=("INVALID_QUERY", "VALIDATION_FAILED"),
        key={"createdAt": 1, "kind": 1},
        expireAfterSeconds=60,
    )


@register(1, "ttl_and_partial_ttl", [14], "Huge expireAfterSeconds does not overflow or delete docs")
def t1_ttl_huge_expire_after_seconds_no_overflow(ctx: TestContext) -> None:
    r = ctx.raw(
        op(
            "createIndex",
            key={"created": 1},
            expireAfterSeconds=999999999999999,
        )
    )
    ctx.q("insertOne", document={"_id": "keep", "created": {"$date": "2020-01-01T00:00:00Z"}})
    if r.get("ok"):
        sw = ctx.q("sweepTtl", col=None)
        ctx.assert_eq(sw["deletedCount"], 0, "huge expireAfterSeconds overflowed and deleted doc")
    ctx.assert_eq([d["_id"] for d in ctx.q("find")["documents"]], ["keep"])


@register(1, "ttl_and_partial_ttl", [14], "TTL works on nested dot-path date fields and preserves array/non-expired docs")
def t1_ttl_nested_and_array_dates(ctx: TestContext) -> None:
    ctx.q(
        "createIndex",
        key={"meta.created": 1},
        expireAfterSeconds=60,
        partialFilterExpression={"meta.ephemeral": True},
    )
    old = {"$date": "2020-01-01T00:00:00Z"}
    future = {"$date": "2099-01-01T00:00:00Z"}
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "nested_exp", "meta": {"ephemeral": True, "created": old}},
            {"_id": "nested_keep", "meta": {"ephemeral": False, "created": old}},
            {"_id": "nested_fresh", "meta": {"ephemeral": True, "created": future}},
            {"_id": "arr_dates", "meta": {"ephemeral": True, "created": [future, future]}},
        ],
    )
    ctx.q("sweepTtl", col=None)
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1})["documents"]]
    ctx.assert_eq(ids, ["arr_dates", "nested_fresh", "nested_keep"])


@register(1, "ttl_and_partial_ttl", [14, 17], "Descending TTL index ({created: -1}) expires old docs cleanly")
def t1_ttl_descending_index_order(ctx: TestContext) -> None:
    ctx.q("createIndex", key={"created": -1}, expireAfterSeconds=60)
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "old", "created": {"$date": "2020-01-01T00:00:00Z"}},
            {"_id": "fresh", "created": {"$date": "2099-01-01T00:00:00Z"}},
        ],
    )
    ctx.q("sweepTtl", col=None)
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1})["documents"]]
    ctx.assert_eq(ids, ["fresh"])


@register(1, "ttl_and_partial_ttl", [14, 17], "Raw ISO-8601 string TTL and live HTTP background ticker sweep")
def t1_ttl_iso8601_string_and_background_ticker(ctx: TestContext) -> None:
    ctx.q("createIndex", key={"created": 1}, expireAfterSeconds=60)
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "iso_old", "created": "2020-01-01T00:00:00Z"},
            {"_id": "iso_fresh", "created": "2099-01-01T00:00:00Z"},
        ],
    )
    with ctx.server(name="ttl_srv") as srv:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st, r = srv.api(op("find", sort={"_id": 1}))
            ctx.assert_eq(st, 200)
            ids = [d["_id"] for d in r["result"]["documents"]]
            if ids == ["iso_fresh"]:
                return
            time.sleep(0.2)
        raise AssertionFailure(f"Background TTL ticker did not sweep iso_old; remaining={ids}")


# --- Area 5: Group Commit Serializability & Conflicts (Feature #8) ---

@register(1, "group_commit", [8], "Two $inc batches in groupCommit never lose an update")
def t1_group_commit_two_inc_batches_serializable(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "n": 0})
    inc = op("updateOne", filter={"_id": "a"}, update={"$inc": {"n": 1}})
    r = ctx.raw({"action": "groupCommit", "batches": [{"ops": [inc]}, {"ops": [inc]}]})
    n = ctx.q("findOne", filter={"_id": "a"})["document"]["n"]
    if r.get("ok"):
        ctx.assert_eq((r["result"]["committedBatches"], n), (2, 2))
    else:
        ctx.assert_eq((r.get("code"), n), ("TX_CONFLICT", 0), f"unexpected failure: {r}")


@register(1, "group_commit", [8], "Five $inc batches in groupCommit produce 10 or atomic conflict")
def t1_group_commit_five_inc_batches(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "n": 0})
    inc = op("updateOne", filter={"_id": "a"}, update={"$inc": {"n": 2}})
    r = ctx.raw({"action": "groupCommit", "batches": [{"ops": [inc]} for _ in range(5)]})
    n = ctx.q("findOne", filter={"_id": "a"})["document"]["n"]
    if r.get("ok"):
        ctx.assert_eq((r["result"]["committedBatches"], n), (5, 10))
    else:
        ctx.assert_eq((r.get("code"), n), ("TX_CONFLICT", 0), f"unexpected failure: {r}")


@register(1, "group_commit", [8], "Duplicate _id across two groupCommit batches fails cleanly without overwrite")
def t1_group_commit_duplicate_id_across_batches(ctx: TestContext) -> None:
    r = ctx.raw(
        {
            "action": "groupCommit",
            "batches": [
                {"ops": [op("insertOne", document={"_id": "dup", "from": 1})]},
                {"ops": [op("insertOne", document={"_id": "dup", "from": 2})]},
            ],
        }
    )
    ctx.assert_true(not r.get("ok"), f"duplicate _id across groupCommit batches must fail: {r}")
    ctx.assert_in(r.get("code"), ("DUPLICATE_KEY", "TX_CONFLICT"), f"unexpected error: {r}")
    ctx.assert_eq(ctx.q("count")["count"], 0, "failed groupCommit must not partially commit")


@register(1, "group_commit", [8], "Forbidden nested control actions rejected inside groupCommit")
def t1_group_commit_forbidden_nested_actions(ctx: TestContext) -> None:
    for bad in (
        {"action": "checkpoint"},
        {"action": "groupCommit", "batches": []},
        {"action": "beginTransaction"},
        {"action": "commitTransaction", "txId": "tx_none"},
        {"action": "abortTransaction", "txId": "tx_none"},
        {"action": "transaction", "ops": []},
    ):
        r = ctx.raw({"action": "groupCommit", "batches": [{"ops": [bad]}]})
        ctx.assert_true(not r.get("ok"), f"nested {bad['action']} should be rejected: {r}")
        ctx.assert_eq(r.get("code"), "INVALID_QUERY", f"bad code for nested {bad['action']}: {r}")


@register(1, "group_commit", [8, 9], "In-process readLsn sees distinct MVCC pre-images across 2 groupCommit batches")
def t1_group_commit_read_lsn_after_two_batches(ctx: TestContext) -> None:
    with ctx.server(name="gc_mvcc") as srv:
        st, r0 = srv.api(op("insertOne", document={"_id": "k", "n": 0}))
        ctx.assert_eq(st, 200)
        lsn0 = r0["result"]["lsn"]
        st, rg = srv.api(
            {
                "action": "groupCommit",
                "batches": [
                    {"ops": [op("updateOne", filter={"_id": "k"}, update={"$inc": {"n": 10}})]},
                    {"ops": [op("updateOne", filter={"_id": "k"}, update={"$inc": {"n": 20}})]},
                ],
            }
        )
        ctx.assert_eq(st, 200, f"groupCommit failed: {rg}")
        lsns = rg["result"]["lsns"]
        ctx.assert_eq(len(lsns), 2)
        ctx.assert_eq(srv.api(op("findOne", filter={"_id": "k"}))[1]["result"]["document"]["n"], 30)
        ctx.assert_eq(srv.api(op("findOne", filter={"_id": "k"}, readLsn=lsn0))[1]["result"]["document"]["n"], 0)
        ctx.assert_eq(srv.api(op("findOne", filter={"_id": "k"}, readLsn=lsns[0]))[1]["result"]["document"]["n"], 10)
        ctx.assert_eq(srv.api(op("findOne", filter={"_id": "k"}, readLsn=lsns[1]))[1]["result"]["document"]["n"], 30)


# --- Area 6: Snapshot Isolation & DDL Conflicts (Features #9, #10, #11) ---

@register(1, "snapshot_isolation_and_ddl", [9], "In-process Snapshot Isolation preserves repeatable read")
def t1_si_in_process_repeatable_read(ctx: TestContext) -> None:
    with ctx.server(name="si_srv") as srv:
        st, _ = srv.api(op("insertOne", document={"_id": "a", "bal": 100}))
        ctx.assert_eq(st, 200)
        st, bt = srv.api({"action": "beginTransaction"})
        ctx.assert_eq(st, 200)
        tid = bt["result"]["txId"]
        st, r1 = srv.api(op("findOne", txId=tid, filter={"_id": "a"}))
        ctx.assert_eq((st, r1["result"]["document"]["bal"]), (200, 100))
        # Concurrent committed update outside txA.
        st, _ = srv.api(op("updateOne", filter={"_id": "a"}, update={"$set": {"bal": 200}}))
        ctx.assert_eq(st, 200)
        # Repeat read inside txA must still see snapshot value 100.
        st, r2 = srv.api(op("findOne", txId=tid, filter={"_id": "a"}))
        ctx.assert_eq(st, 200, f"in-process repeatable read failed: {r2}")
        ctx.assert_eq(r2["result"]["document"]["bal"], 100, "Snapshot Isolation violated: saw uncommitted/newer 200")
        srv.api({"action": "abortTransaction", "txId": tid})


@register(1, "snapshot_isolation_and_ddl", [9], "In-process SI prevents read-write anomaly and aborts conflicting commit")
def t1_si_in_process_update_sees_own_snapshot_and_conflicts_on_commit(ctx: TestContext) -> None:
    with ctx.server(name="si_rw") as srv:
        srv.api(op("insertMany", documents=[{"_id": "a", "v": 100}, {"_id": "b", "v": 100}]))
        tid = srv.api({"action": "beginTransaction"})[1]["result"]["txId"]
        ctx.assert_eq(srv.api(op("findOne", txId=tid, filter={"_id": "a"}))[1]["result"]["document"]["v"], 100)
        # Outside tx modifies a.
        ctx.assert_eq(srv.api(op("updateOne", filter={"_id": "a"}, update={"$set": {"v": 200}}))[0], 200)
        # txA still sees a=100, stages update to b.
        st, ra = srv.api(op("findOne", txId=tid, filter={"_id": "a"}))
        ctx.assert_eq((st, ra["result"]["document"]["v"]), (200, 100))
        ctx.assert_eq(srv.api(op("updateOne", txId=tid, filter={"_id": "b"}, update={"$set": {"v": 150}}))[0], 200)
        st, cr = srv.api({"action": "commitTransaction", "txId": tid})
        ctx.assert_eq((st, cr.get("code")), (409, "TX_CONFLICT"))
        ctx.assert_eq(srv.api(op("findOne", filter={"_id": "b"}))[1]["result"]["document"]["v"], 100)


@register(1, "snapshot_isolation_and_ddl", [10], "DropCol conflicts with pending tx write and prevents resurrection")
def t1_ddl_drop_collection_conflict_no_resurrection(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "n": 0})
    tx = ctx.q("beginTransaction", col=None)["txId"]
    ctx.q("updateOne", txId=tx, filter={"_id": "a"}, update={"$inc": {"n": 1}})
    ctx.q("dropCollection")
    r = ctx.raw({"action": "commitTransaction", "txId": tx})
    ctx.assert_eq((r.get("code"), ctx.q("listCollections", col=None)["collections"]), ("TX_CONFLICT", []))


@register(1, "snapshot_isolation_and_ddl", [10], "DropCol + recreate collection conflicts with pending tx commit")
def t1_ddl_drop_and_recreate_conflict(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "v": 1})
    tx = ctx.q("beginTransaction", col=None)["txId"]
    ctx.q("updateOne", txId=tx, filter={"_id": "a"}, update={"$set": {"v": 2}})
    ctx.q("dropCollection")
    ctx.q("insertOne", document={"_id": "a", "v": 99})
    r = ctx.raw({"action": "commitTransaction", "txId": tx})
    ctx.assert_eq(r.get("code"), "TX_CONFLICT", f"drop+recreate must conflict: {r}")
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "a"})["document"]["v"], 99)


@register(1, "snapshot_isolation_and_ddl", [9, 10], "MVCC readLsn before DropCol restores pre-drop documents in-process")
def t1_mvcc_read_lsn_before_drop_col(ctx: TestContext) -> None:
    with ctx.server(name="mvcc_drop") as srv:
        st, ins = srv.api(op("insertOne", document={"_id": "a", "v": 42}))
        ctx.assert_eq(st, 200)
        lsn_before = ins["result"]["lsn"]
        st, _ = srv.api(op("dropCollection"))
        ctx.assert_eq(st, 200)
        st, cur = srv.api(op("find"))
        ctx.assert_eq((st, cur["result"]["documents"]), (200, []))
        st, old = srv.api(op("find", readLsn=lsn_before))
        ctx.assert_eq(st, 200, f"readLsn before dropCollection failed: {old}")
        ctx.assert_eq(old["result"]["documents"], [{"_id": "a", "v": 42}])


@register(1, "snapshot_isolation_and_ddl", [9], "Cross-process CLI replays WAL for snapshot and fails TX_CONFLICT after checkpoint")
def t1_cli_cross_process_tx_conflict_without_undo(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "n": 100})
    tx = ctx.q("beginTransaction", col=None)["txId"]
    ctx.q("updateOne", filter={"_id": "a"}, update={"$set": {"n": 200}})
    # Uncheckpointed cold CLI replays wal.log MVCC pre-images and returns the exact snapshot.
    r_wal = ctx.raw(op("findOne", txId=tx, filter={"_id": "a"}))
    ctx.assert_true(r_wal.get("ok"), f"uncheckpointed cold CLI snapshot read failed: {r_wal}")
    ctx.assert_eq(r_wal["result"]["document"]["n"], 100)
    # After checkpoint truncates wal.log, undo history is unavailable in a cold CLI process.
    ctx.q("checkpoint", col=None)
    staging = ctx.db / "tx_staging" / f"{tx}.json"
    r_read = ctx.raw(op("findOne", txId=tx, filter={"_id": "a"}))
    ctx.assert_eq(r_read.get("code"), "TX_CONFLICT", f"stale cross-process tx read must fail TX_CONFLICT: {r_read}")
    ctx.assert_true(staging.exists(), f"tx_staging file must be preserved on failed snapshot read: {staging}")
    r_commit = ctx.raw({"action": "commitTransaction", "txId": tx})
    ctx.assert_eq(r_commit.get("code"), "TX_CONFLICT", f"stale cross-process tx commit must fail TX_CONFLICT: {r_commit}")


# --- Area 7: WAL Integrity & PITR Continuity (Features #4, #5, #7) ---

@register(1, "wal_integrity_and_pitr", [5], "Complete final WAL frame with corrupted payload byte fails closed")
def t1_wal_corrupt_full_final_frame_fails_closed(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "v": 1})
    ctx.q("checkpoint", col=None)
    ctx.q("insertOne", document={"_id": "b", "v": 2})
    wal = ctx.db / "wal.log"
    data = bytearray(wal.read_bytes())
    ctx.assert_true(len(data) > 64, "expected complete WAL frame > 64 bytes")
    data[-1] ^= 0x01
    wal.write_bytes(bytes(data))
    r = ctx.raw(op("find"))
    ctx.assert_true(not r.get("ok"), f"corrupt full final WAL frame must fail closed: {r}")
    ctx.assert_eq(r.get("code"), "CORRUPT_STORAGE")


@register(1, "wal_integrity_and_pitr", [5], "WAL frame header bit-flip (timestamp_ms byte 20) fails closed")
def t1_wal_header_bitflip_fails_closed(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "v": 1})
    ctx.q("checkpoint", col=None)
    ctx.q("insertOne", document={"_id": "b", "v": 2})
    wal = ctx.db / "wal.log"
    data = bytearray(wal.read_bytes())
    ctx.assert_true(len(data) > 64, "expected complete WAL frame > 64 bytes")
    # Flip bit in timestamp_ms header field [20..28] (BW3L header authentication).
    data[20] ^= 0x04
    wal.write_bytes(bytes(data))
    r = ctx.raw(op("find"))
    ctx.assert_true(not r.get("ok"), f"WAL header bit-flip must fail closed (BW3L auth): {r}")
    ctx.assert_eq(r.get("code"), "CORRUPT_STORAGE")


@register(1, "wal_integrity_and_pitr", [5], "Synthetic short torn tail at EOF recovers cleanly (BW4L, BW3L, and BW2L)")
def t1_wal_short_torn_tail_recovers(ctx: TestContext) -> None:
    for magic in (b"BW4L", b"BW3L", b"BW2L"):
        sub = ctx.root / f"torn_{magic.decode().lower()}"
        ctx.q("insertOne", document={"_id": "a", "v": 1}, db=sub)
        ctx.q("checkpoint", col=None, db=sub)
        ctx.q("insertOne", document={"_id": "b", "v": 2}, db=sub)
        wal = sub / "wal.log"
        orig_len = wal.stat().st_size
        with open(wal, "ab") as f:
            f.write(magic + b"\xde\xad\xbe\xef" + b"\x11" * 9)
        st_ro = ctx.q("stats", col=None, db=sub)
        ctx.assert_eq(st_ro["recoveredTornBytes"], 0, f"{magic!r} read-only stats must not truncate wal.log")
        ctx.assert_eq(wal.stat().st_size, orig_len + 17, "read-only stats must leave torn tail intact")
        # Trigger writer recovery via shell so in-process recoveredTornBytes is observable without modifying docs.
        replies = ctx.shell(
            [op("deleteOne", filter={"_id": "__nonexistent__"}), {"action": "stats"}],
            db=sub,
        )
        ctx.assert_true(replies[0].get("ok"), f"writer recovery failed: {replies[0]}")
        st = replies[1]["result"]
        ctx.assert_eq(st["recoveredTornBytes"], 17, f"{magic!r} torn tail bytes mismatch")
        ctx.assert_eq(wal.stat().st_size, orig_len, "torn tail should be truncated")
        ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1}, db=sub)["documents"]]
        ctx.assert_eq(ids, ["a", "b"])


@register(1, "wal_integrity_and_pitr", [5], "Interior WAL frame corruption before a valid frame fails closed")
def t1_wal_interior_corruption_fails_closed(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a"})
    ctx.q("checkpoint", col=None)
    ctx.q("insertOne", document={"_id": "b"})
    frame1_end = (ctx.db / "wal.log").stat().st_size
    ctx.q("insertOne", document={"_id": "c"})
    data = bytearray((ctx.db / "wal.log").read_bytes())
    ctx.assert_true(frame1_end > 64 and len(data) > frame1_end + 64)
    data[frame1_end - 1] ^= 0xFF
    (ctx.db / "wal.log").write_bytes(bytes(data))
    r = ctx.raw(op("find"))
    ctx.assert_true(not r.get("ok"), f"interior corruption must fail closed: {r}")
    ctx.assert_eq(r.get("code"), "CORRUPT_STORAGE")


@register(1, "wal_integrity_and_pitr", [4], "Missing first or middle wal_archive/*.wal segment fails PITR closed")
def t1_pitr_missing_first_or_middle_archive_fails_closed(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a"})
    ctx.q("checkpoint", col=None)
    ctx.q("insertOne", document={"_id": "b"})
    ctx.q("checkpoint", col=None)
    target = ctx.q("insertOne", document={"_id": "c"})["lsn"]
    ctx.q("checkpoint", col=None)
    segs = sort_wal_segments(ctx.db / "wal_archive")
    ctx.assert_eq(len(segs), 3, f"expected 3 archive segments, got {[s.name for s in segs]}")
    # Missing FIRST segment:
    held0 = ctx.root / "held0.wal"
    segs[0].rename(held0)
    r0 = ctx.raw({"action": "restorePitr", "destDir": str(ctx.root / "rest0"), "targetLsn": target})
    ctx.assert_true(not r0.get("ok"), f"missing first segment should fail PITR: {r0}")
    ctx.assert_in(r0.get("code"), ("CORRUPT_STORAGE", "IO_ERROR"))
    held0.rename(segs[0])
    # Missing MIDDLE segment:
    held1 = ctx.root / "held1.wal"
    segs[1].rename(held1)
    r1 = ctx.raw({"action": "restorePitr", "destDir": str(ctx.root / "rest1"), "targetLsn": target})
    ctx.assert_true(not r1.get("ok"), f"missing middle segment should fail PITR: {r1}")
    ctx.assert_in(r1.get("code"), ("CORRUPT_STORAGE", "IO_ERROR"))
    held1.rename(segs[1])
    # Complete chain succeeds:
    dest_ok = ctx.root / "rest_ok"
    ctx.q("restorePitr", col=None, destDir=str(dest_ok), targetLsn=target)
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1}, db=dest_ok)["documents"]]
    ctx.assert_eq(ids, ["a", "b", "c"])


@register(1, "wal_integrity_and_pitr", [4], "PITR with unreached targetLsn fails closed instead of partial success")
def t1_pitr_unreached_target_lsn_and_ts_fails_closed(ctx: TestContext) -> None:
    l1 = ctx.q("insertOne", document={"_id": "a"})["lsn"]
    l2 = ctx.q("insertOne", document={"_id": "b"})["lsn"]
    r = ctx.raw({"action": "restorePitr", "destDir": str(ctx.root / "unreached"), "targetLsn": l2 + 100})
    ctx.assert_true(not r.get("ok"), f"unreached targetLsn must fail closed: {r}")
    ctx.assert_in(r.get("code"), ("CORRUPT_STORAGE", "INVALID_QUERY", "NOT_FOUND", "IO_ERROR"))
    # Valid earlier targetLsn restores exactly [a].
    dest_l1 = ctx.root / "at_l1"
    ctx.q("restorePitr", col=None, destDir=str(dest_l1), targetLsn=l1)
    ctx.assert_eq([d["_id"] for d in ctx.q("find", db=dest_l1)["documents"]], ["a"])


# --- Area 8: Replication LSN Gap Rejection & Hardening (Feature #6) ---

def _capture_primary_pull(
    ctx: TestContext, docs: List[Dict[str, Any]]
) -> Tuple[str, List[Dict[str, Any]], Dict[int, Optional[str]]]:
    pdb = ctx.root / "prim_src"
    for d in docs:
        ctx.q("insertOne", document=d, db=pdb)
    pulled = ctx.q("replPull", col=None, db=pdb, fromLsn=0, limit=100)
    frames = pulled["frames"]
    ctx.assert_eq(len(frames), len(docs))
    db_id = pulled["dbId"]
    base_digests: Dict[int, Optional[str]] = {0: None}
    for fr in frames:
        flsn = int(fr["lsn"])
        p_at = ctx.q("replPull", col=None, db=pdb, fromLsn=flsn, limit=1)
        base_digests[flsn] = p_at.get("baseDigest")
    return db_id, frames, base_digests


@register(1, "replication_hardening", [6], "Live primary->replica streaming sync, 403 read-only guard, and replPromote")
def t1_repl_normal_sync_and_readonly_and_promote(ctx: TestContext) -> None:
    pdb = ctx.root / "prim"
    rdb = ctx.root / "repl"
    with ctx.server(db=pdb, name="prim") as prim, ctx.server(db=rdb, replica_of=prim.base_url, name="repl") as repl:
        st, _ = prim.api(op("insertOne", document={"_id": "m1", "v": 10}))
        ctx.assert_eq(st, 200)
        st, pst = prim.api({"action": "stats"})
        target_lsn = pst["result"]["lastLsn"]
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            _, rst = repl.api({"action": "stats"})
            if rst["result"]["lastLsn"] == target_lsn and rst["result"]["totalDocuments"] == 1:
                break
            time.sleep(0.15)
        else:
            raise AssertionFailure(f"Replica failed to sync to LSN {target_lsn}: {rst}")
        st, err = repl.api(op("insertOne", document={"_id": "bad"}))
        ctx.assert_eq((st, err.get("code")), (403, "REPLICA_READ_ONLY"))
        st, pr = repl.api({"action": "replPromote"})
        ctx.assert_eq(st, 200)
        st, ok_w = repl.api(op("insertOne", document={"_id": "m2", "v": 20}))
        ctx.assert_eq(st, 200)


@register(1, "replication_hardening", [6], "Replica rejects LSN gap without advancing lastLsn and recovers when gap filled")
def t1_repl_rejects_lsn_gap(ctx: TestContext) -> None:
    db_id, frames, base_digests = _capture_primary_pull(ctx, [{"_id": "f1"}, {"_id": "f2"}, {"_id": "f3"}])
    lsn0 = frames[0]["lsn"]
    with MockPrimaryServer() as mock:
        mock.set_pull_response({
            "dbId": db_id, "baseDigest": None,
            "fromLsn": 0, "lastLsn": lsn0, "batchLastLsn": lsn0, "hasMore": False, "frames": [frames[0]],
        })
        with ctx.server(db=ctx.root / "repl", replica_of=mock.url, name="repl_gap") as repl:
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if repl.api({"action": "stats"})[1]["result"]["lastLsn"] == lsn0:
                    break
                time.sleep(0.15)
            else:
                raise AssertionFailure("Replica did not apply valid frame 1")
            before_reqs = mock.request_count()
            # Serve gapped frame 3 (skipping frame 2).
            mock.set_pull_response({
                "dbId": db_id, "baseDigest": base_digests[lsn0],
                "fromLsn": lsn0, "lastLsn": frames[2]["lsn"], "batchLastLsn": frames[2]["lsn"], "hasMore": False,
                "frames": [frames[2]],
            })
            mock.wait_for_requests(before_reqs + 2, timeout=6.0)
            time.sleep(0.3)
            st_after = repl.api({"action": "stats"})[1]["result"]
            ctx.assert_eq(st_after["lastLsn"], lsn0, f"replica advanced across LSN gap: {st_after}")
            ctx.assert_eq(st_after["totalDocuments"], 1)
            met = repl.api({"action": "metrics"})[1]["result"]
            re_cnt = metric_value(met, "replErrorsTotal", "repl_errors_total")
            if re_cnt is not None:
                ctx.assert_true(re_cnt >= 1, f"expected replErrorsTotal >= 1 after gap rejection: {met}")
            # Now fill the gap with [frame2, frame3] and ensure replica converges.
            mock.set_pull_response({
                "dbId": db_id, "baseDigest": base_digests[lsn0],
                "fromLsn": lsn0, "lastLsn": frames[2]["lsn"], "batchLastLsn": frames[2]["lsn"], "hasMore": False,
                "frames": frames[1:],
            })
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                cur = repl.api({"action": "stats"})[1]["result"]
                if cur["lastLsn"] == frames[2]["lsn"] and cur["totalDocuments"] == 3:
                    return
                time.sleep(0.15)
            raise AssertionFailure(f"Replica failed to recover after gap was filled: {cur}")


@register(1, "replication_hardening", [6], "Replica rejects frame missing sha256 field")
def t1_repl_rejects_omitted_sha256(ctx: TestContext) -> None:
    db_id, frames, _ = _capture_primary_pull(ctx, [{"_id": "f1"}])
    no_sha = {k: v for k, v in frames[0].items() if k != "sha256"}
    with MockPrimaryServer() as mock:
        mock.set_pull_response({
            "dbId": db_id, "baseDigest": None,
            "fromLsn": 0, "lastLsn": no_sha["lsn"], "batchLastLsn": no_sha["lsn"], "hasMore": False,
            "frames": [no_sha],
        })
        with ctx.server(db=ctx.root / "repl", replica_of=mock.url, name="repl_nosha") as repl:
            mock.wait_for_requests(2, timeout=6.0)
            time.sleep(0.3)
            st_doc = repl.api({"action": "stats"})[1]["result"]
            ctx.assert_eq(st_doc["lastLsn"], 0, f"replica accepted frame without sha256: {st_doc}")
            ctx.assert_eq(st_doc["totalDocuments"], 0)


@register(1, "replication_hardening", [6], "Replica rejects frame with mismatched sha256 digest")
def t1_repl_rejects_bad_sha256(ctx: TestContext) -> None:
    db_id, frames, _ = _capture_primary_pull(ctx, [{"_id": "f1"}])
    bad = dict(frames[0])
    s = bad["sha256"]
    bad["sha256"] = ("0" if s[0] != "0" else "1") + s[1:]
    with MockPrimaryServer() as mock:
        mock.set_pull_response({
            "dbId": db_id, "baseDigest": None,
            "fromLsn": 0, "lastLsn": bad["lsn"], "batchLastLsn": bad["lsn"], "hasMore": False,
            "frames": [bad],
        })
        with ctx.server(db=ctx.root / "repl", replica_of=mock.url, name="repl_badsha") as repl:
            mock.wait_for_requests(2, timeout=6.0)
            time.sleep(0.3)
            st_doc = repl.api({"action": "stats"})[1]["result"]
            ctx.assert_eq(st_doc["lastLsn"], 0, f"replica accepted frame with bad sha256: {st_doc}")
            ctx.assert_eq(st_doc["totalDocuments"], 0)


@register(1, "replication_hardening", [6], "Replica rejects corrupt raw WAL frame without wedging subsequent valid sync")
def t1_repl_invalid_op_does_not_wedge(ctx: TestContext) -> None:
    db_id, frames, base_digests = _capture_primary_pull(ctx, [{"_id": "f1"}, {"_id": "f2"}])
    lsn0 = frames[0]["lsn"]
    corrupt_raw = b"BAD!corrupt_wal_frame_payload"
    bogus_frame = {
        "lsn": frames[1]["lsn"],
        "txId": frames[1]["txId"],
        "timestampMs": frames[1]["timestampMs"],
        "rawFrameB64": base64.b64encode(corrupt_raw).decode("ascii"),
        "sha256": hashlib.sha256(corrupt_raw).hexdigest(),
    }
    with MockPrimaryServer() as mock:
        mock.set_pull_response({
            "dbId": db_id, "baseDigest": None,
            "fromLsn": 0, "lastLsn": lsn0, "batchLastLsn": lsn0, "hasMore": False, "frames": [frames[0]],
        })
        with ctx.server(db=ctx.root / "repl", replica_of=mock.url, name="repl_bogus") as repl:
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if repl.api({"action": "stats"})[1]["result"]["lastLsn"] == lsn0:
                    break
                time.sleep(0.15)
            else:
                raise AssertionFailure("Replica did not apply frame 1")
            reqs = mock.request_count()
            mock.set_pull_response({
                "dbId": db_id, "baseDigest": base_digests[lsn0],
                "fromLsn": lsn0, "lastLsn": frames[1]["lsn"], "batchLastLsn": frames[1]["lsn"], "hasMore": False,
                "frames": [bogus_frame],
            })
            mock.wait_for_requests(reqs + 2, timeout=6.0)
            time.sleep(0.3)
            ctx.assert_eq(repl.api({"action": "stats"})[1]["result"]["lastLsn"], lsn0)
            # Restore valid frame 2 -> replica must advance cleanly (not wedged).
            mock.set_pull_response({
                "dbId": db_id, "baseDigest": base_digests[lsn0],
                "fromLsn": lsn0, "lastLsn": frames[1]["lsn"], "batchLastLsn": frames[1]["lsn"], "hasMore": False,
                "frames": [frames[1]],
            })
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                cur = repl.api({"action": "stats"})[1]["result"]
                if cur["lastLsn"] == frames[1]["lsn"] and cur["totalDocuments"] == 2:
                    return
                time.sleep(0.15)
            raise AssertionFailure(f"Replica stayed wedged after corrupt frame: {cur}")


# --- Area 9: Change Stream resumeToken (Feature #16) ---

@register(1, "change_stream_resume_token", [16], "insertMany 150 docs -> watch limit 100 -> resume via resumeToken")
def t1_watch_insertmany_150_resume_token(ctx: TestContext) -> None:
    expected = [f"e{i:03d}" for i in range(150)]
    ctx.q("insertMany", documents=[{"_id": eid, "i": i} for i, eid in enumerate(expected)])
    first = ctx.q("watch", col=None, sinceLsn=0, limit=100)
    ctx.assert_eq(len(first["events"]), 100)
    tok = first.get("resumeToken")
    ctx.assert_true(isinstance(tok, str) and TOKEN_RE.match(tok), f"expected resumeToken 'lsn:op', got {tok!r}")
    ctx.assert_true(isinstance(first.get("resumeLsn"), int), f"resumeLsn must stay int: {first}")
    second = ctx.q("watch", col=None, resumeToken=tok, limit=100)
    ctx.assert_eq(len(second["events"]), 50)
    seen = [ev["fullDocument"]["_id"] for ev in first["events"] + second["events"]]
    ctx.assert_count_eq(seen, expected)


@register(1, "change_stream_resume_token", [16], "insertMany 150 docs -> resume via sinceLsn + sinceOpIndex")
def t1_watch_insertmany_resume_via_since_op_index(ctx: TestContext) -> None:
    expected = [f"e{i:03d}" for i in range(150)]
    ctx.q("insertMany", documents=[{"_id": eid} for eid in expected])
    first = ctx.q("watch", col=None, sinceLsn=0, limit=100)
    ctx.assert_eq(len(first["events"]), 100)
    ctx.assert_true(isinstance(first.get("resumeOpIndex"), int), f"missing int resumeOpIndex: {first}")
    second = ctx.q(
        "watch",
        col=None,
        sinceLsn=first["resumeLsn"],
        sinceOpIndex=first["resumeOpIndex"],
        limit=100,
    )
    ctx.assert_eq(len(second["events"]), 50)
    seen = [ev["fullDocument"]["_id"] for ev in first["events"] + second["events"]]
    ctx.assert_count_eq(seen, expected)


@register(1, "change_stream_resume_token", [16], "String sinceLsn 'lsn:op' resumes mid-frame; integer skips whole frame")
def t1_watch_string_since_lsn_token_and_legacy_int(ctx: TestContext) -> None:
    ctx.q("insertMany", documents=[{"_id": f"k{i}"} for i in range(5)])
    l2 = ctx.q("insertOne", document={"_id": "next"})["lsn"]
    first = ctx.q("watch", col=None, sinceLsn=0, limit=2)
    ctx.assert_eq(len(first["events"]), 2)
    tok = first["resumeToken"]
    rest = ctx.q("watch", col=None, sinceLsn=tok, limit=10)
    ctx.assert_count_eq(
        [ev["fullDocument"]["_id"] for ev in first["events"] + rest["events"]],
        ["k0", "k1", "k2", "k3", "k4", "next"],
    )
    # Legacy integer sinceLsn skips the entire first frame (all 5 docs at LSN 1).
    after_frame1 = ctx.q("watch", col=None, sinceLsn=first["resumeLsn"], limit=10)
    ctx.assert_eq([ev["fullDocument"]["_id"] for ev in after_frame1["events"]], ["next"])
    ctx.assert_eq(after_frame1["events"][0]["lsn"], l2)


@register(1, "change_stream_resume_token", [16], "SSE GET /changes paginates 150-doc frame via Last-Event-ID")
def t1_sse_changes_last_event_id_resume(ctx: TestContext) -> None:
    expected = [f"s{i:03d}" for i in range(150)]
    with ctx.server(name="sse_srv") as srv:
        st, _ = srv.api(op("insertMany", documents=[{"_id": eid} for eid in expected]))
        ctx.assert_eq(st, 200)
        st, body1 = srv.get("/changes?since=0&limit=100")
        ctx.assert_eq(st, 200)
        evs1 = [e for e in parse_sse_events(body1) if e["event"] == "upsert"]
        ctx.assert_eq(len(evs1), 100)
        last_id = evs1[-1]["id"]
        ctx.assert_true(bool(TOKEN_RE.match(last_id)), f"expected SSE id 'lsn:op', got {last_id!r}")
        st, body2 = srv.get("/changes?limit=100", headers={"Last-Event-ID": last_id})
        ctx.assert_eq(st, 200)
        evs2 = [e for e in parse_sse_events(body2) if e["event"] == "upsert"]
        ctx.assert_eq(len(evs2), 50)
        ids = [json.loads(e["data"])["fullDocument"]["_id"] for e in evs1 + evs2]
        ctx.assert_count_eq(ids, expected)


@register(1, "change_stream_resume_token", [12, 16], "Negative sinceLsn and limit clamp safely without u64 wrap")
def t1_watch_negative_since_lsn_and_limit_clamped(ctx: TestContext) -> None:
    ctx.q("insertMany", documents=[{"_id": "a"}, {"_id": "b"}, {"_id": "c"}])
    w1 = ctx.q("watch", col=None, sinceLsn=-5, limit=10)
    ctx.assert_eq(len(w1["events"]), 3, "negative sinceLsn wrapped to u64::MAX")
    w2 = ctx.q("watch", col=None, sinceLsn=0, limit=-1)
    ctx.assert_true(isinstance(w2["events"], list), f"negative limit broke watch: {w2}")
    with ctx.server(name="sse_neg") as srv:
        st, body = srv.get("/changes?since=-5&limit=-1")
        ctx.assert_eq(st, 200)
        evs = [e for e in parse_sse_events(body) if e["event"] == "upsert"]
        ctx.assert_eq(len(evs), 3, f"negative query params broke /changes: {body[:300]}")


# --- Area 10: Sparse / Partial / Compound / Multikey / Covered vs COLLSCAN (Feature #15) ---

def _assert_diff_queries(
    ctx: TestContext,
    docs: List[Dict[str, Any]],
    index_specs: List[Dict[str, Any]],
    queries: List[Dict[str, Any]],
    unordered: bool = False,
) -> None:
    ctx.q("insertMany", documents=docs)
    baselines: List[List[Dict[str, Any]]] = []
    for qspec in queries:
        baselines.append(ctx.q("find", **qspec)["documents"])
    for idx in index_specs:
        ctx.q("createIndex", **idx)
    for qspec, expected in zip(queries, baselines):
        actual = ctx.q("find", **qspec)["documents"]
        if unordered:
            ctx.assert_eq(
                canonical_doc_list(actual),
                canonical_doc_list(expected),
                f"index-vs-COLLSCAN mismatch (unordered) for {qspec}",
            )
        else:
            ctx.assert_eq(actual, expected, f"index-vs-COLLSCAN mismatch for {qspec}")


@register(1, "index_vs_collscan_differential", [15], "Sparse index sort-only returns all docs including missing and null")
def t1_sparse_sort_only_matches_collscan(ctx: TestContext) -> None:
    docs = [{"_id": "a"}, {"_id": "b", "rank": 2}, {"_id": "c", "rank": None}, {"_id": "d", "rank": 1}]
    ctx.q("insertMany", documents=docs)
    exp_asc = ctx.q("find", sort={"rank": 1})["documents"]
    exp_desc = ctx.q("find", sort={"rank": -1})["documents"]
    ctx.assert_eq(len(exp_asc), 4)
    ctx.q("createIndex", key={"rank": 1}, sparse=True)
    got_asc = ctx.q("find", sort={"rank": 1})["documents"]
    got_desc = ctx.q("find", sort={"rank": -1})["documents"]
    ctx.assert_eq(canonical_doc_list(got_asc), canonical_doc_list(exp_asc))
    ctx.assert_eq(canonical_doc_list(got_desc), canonical_doc_list(exp_desc))
    # Verify non-null relative order strictly matches.
    ctx.assert_eq([d["_id"] for d in got_asc if isinstance(d.get("rank"), int)], ["d", "b"])
    ctx.assert_eq([d["_id"] for d in got_desc if isinstance(d.get("rank"), int)], ["b", "d"])


@register(1, "index_vs_collscan_differential", [15], "Sparse index matches COLLSCAN on null, $eq:null, and $exists")
def t1_sparse_eq_null_and_literal_null_matches_collscan(ctx: TestContext) -> None:
    docs = [
        {"_id": "missing"},
        {"_id": "lit_null", "rank": None},
        {"_id": "num_1", "rank": 1},
        {"_id": "num_2", "rank": 2},
    ]
    _assert_diff_queries(
        ctx,
        docs,
        [{"key": {"rank": 1}, "sparse": True}],
        [
            {"filter": {"rank": None}, "sort": {"_id": 1}},
            {"filter": {"rank": {"$eq": None}}, "sort": {"_id": 1}},
            {"filter": {"rank": {"$exists": False}}, "sort": {"_id": 1}},
            {"filter": {"rank": {"$exists": True}}, "sort": {"_id": 1}},
            {"filter": {"rank": {"$ne": 1}}, "sort": {"_id": 1}},
            {"filter": {"rank": {"$in": [None, 2]}}, "sort": {"_id": 1}},
        ],
    )


@register(1, "index_vs_collscan_differential", [15], "Partial index matches COLLSCAN for matching, non-matching, and sort-only queries")
def t1_partial_index_matches_collscan(ctx: TestContext) -> None:
    docs = [
        {"_id": "a1", "active": True, "score": 10},
        {"_id": "a2", "active": True, "score": 30},
        {"_id": "i1", "active": False, "score": 5},
        {"_id": "m1", "score": 20},
        {"_id": "a3", "active": True},
    ]
    _assert_diff_queries(
        ctx,
        docs,
        [{"key": {"score": 1}, "partialFilterExpression": {"active": True}}],
        [
            {"filter": {"active": True, "score": {"$gte": 10}}, "sort": {"score": 1, "_id": 1}},
            {"filter": {"active": False, "score": {"$gte": 0}}, "sort": {"_id": 1}},
            {"filter": {"score": {"$gte": 0}}, "sort": {"score": 1, "_id": 1}},
            {"filter": {}, "sort": {"score": 1, "_id": 1}},
            {"filter": {"active": True}, "sort": {"_id": 1}},
        ],
    )


@register(1, "index_vs_collscan_differential", [15], "$in, $ne, ranges, $and/$or match COLLSCAN with index")
def t1_in_and_ne_and_range_matches_collscan(ctx: TestContext) -> None:
    docs = [
        {"_id": "1", "k": 1},
        {"_id": "2", "k": 2},
        {"_id": "3", "k": 5},
        {"_id": "4", "k": None},
        {"_id": "5"},
        {"_id": "6", "k": "hi"},
        {"_id": "7", "k": True},
    ]
    _assert_diff_queries(
        ctx,
        docs,
        [{"key": {"k": 1}}],
        [
            {"filter": {"k": {"$in": [1, 5, 5, None]}}, "sort": {"_id": 1}},
            {"filter": {"k": {"$in": []}}, "sort": {"_id": 1}},
            {"filter": {"k": {"$ne": 2}}, "sort": {"_id": 1}},
            {"filter": {"k": {"$gt": 1, "$lte": 5}}, "sort": {"_id": 1}},
            {"filter": {"$or": [{"k": 1}, {"k": "hi"}]}, "sort": {"_id": 1}},
            {"filter": {"$and": [{"k": {"$ne": 1}}, {"k": {"$ne": 5}}]}, "sort": {"_id": 1}},
        ],
    )


@register(1, "index_vs_collscan_differential", [15], "Exact array match and multikey queries match COLLSCAN with index")
def t1_exact_array_match_and_multikey_matches_collscan(ctx: TestContext) -> None:
    docs = [
        {"_id": "a", "tags": ["x", "y"]},
        {"_id": "b", "tags": ["x"]},
        {"_id": "c", "tags": []},
        {"_id": "d", "tags": "x"},
        {"_id": "e", "tags": [["x"]]},
        {"_id": "f", "tags": ["y", "x"]},
    ]
    _assert_diff_queries(
        ctx,
        docs,
        [{"key": {"tags": 1}}],
        [
            {"filter": {"tags": "x"}, "sort": {"_id": 1}},
            {"filter": {"tags": ["x", "y"]}, "sort": {"_id": 1}},
            {"filter": {"tags": {"$eq": ["x", "y"]}}, "sort": {"_id": 1}},
            {"filter": {"tags": []}, "sort": {"_id": 1}},
            {"filter": {"tags": {"$in": ["x", "z"]}}, "sort": {"_id": 1}},
            {"filter": {"tags": {"$in": ["x", "y"]}}, "sort": {"tags": 1, "_id": 1}},
        ],
    )


@register(1, "index_vs_collscan_differential", [15], "Mixed BSON value types order and filter identically with index")
def t1_mixed_types_ordering_matches_collscan(ctx: TestContext) -> None:
    docs = [
        {"_id": "m_miss"},
        {"_id": "m_null", "v": None},
        {"_id": "m_false", "v": False},
        {"_id": "m_true", "v": True},
        {"_id": "m_neg", "v": -1},
        {"_id": "m_zero", "v": 0},
        {"_id": "m_flt", "v": 1.5},
        {"_id": "m_empty", "v": ""},
        {"_id": "m_str", "v": "a"},
        {"_id": "m_arr", "v": []},
        {"_id": "m_obj", "v": {}},
    ]
    _assert_diff_queries(
        ctx,
        docs,
        [{"key": {"v": 1}}],
        [
            {"filter": {"v": {"$gte": 0}}, "sort": {"_id": 1}},
            {"filter": {"v": {"$lte": "z"}}, "sort": {"_id": 1}},
            {"filter": {"v": {"$eq": False}}, "sort": {"_id": 1}},
            {"filter": {"v": {"$eq": 0}}, "sort": {"_id": 1}},
            {"filter": {"v": {"$in": [0, False, None, ""]}}, "sort": {"_id": 1}},
            {"filter": {}, "sort": {"v": 1, "_id": 1}},
        ],
    )


@register(1, "index_vs_collscan_differential", [15], "Covered query handles unprojected sort field and missing->null fidelity")
def t1_covered_query_unprojected_sort_and_missing_null(ctx: TestContext) -> None:
    docs = [
        {"_id": "1", "k": "x", "v": 20},
        {"_id": "2", "k": "x", "v": 5},
        {"_id": "3", "k": "x"},
        {"_id": "4", "k": "y", "v": 1},
    ]
    _assert_diff_queries(
        ctx,
        docs,
        [{"key": {"k": 1, "v": 1}}],
        [
            {"filter": {"k": "x"}, "sort": {"v": 1}, "projection": {"_id": 0, "k": 1}},
            {"filter": {"k": "x"}, "sort": {"v": -1}, "projection": {"_id": 0, "k": 1}},
            {"filter": {"k": "x"}, "sort": {"v": 1, "_id": 1}, "projection": {"_id": 0, "k": 1, "v": 1}},
            {"filter": {"k": "x", "v": {"$exists": True}}, "sort": {"v": 1}, "projection": {"_id": 0, "k": 1, "v": 1}},
        ],
    )


@register(1, "index_vs_collscan_differential", [15], "Compound index sort/limit and aggregate pushdown match COLLSCAN")
def t1_compound_index_sort_limit_and_aggregate_pushdown(ctx: TestContext) -> None:
    docs = [
        {"_id": f"p{i}", "cat": "books" if i % 2 == 0 else "music", "price": i * 10}
        for i in range(1, 21)
    ]
    docs.append({"_id": "p_no_price", "cat": "books"})
    ctx.q("insertMany", documents=docs)
    pipe = [
        {"$match": {"cat": "books"}},
        {"$sort": {"price": -1, "_id": 1}},
        {"$limit": 5},
    ]
    exp_find = ctx.q("find", filter={"cat": "books"}, sort={"price": -1, "_id": 1}, limit=5)["documents"]
    exp_agg = ctx.q("aggregate", pipeline=pipe)["documents"]
    ctx.q("createIndex", key={"cat": 1, "price": -1})
    got_find = ctx.q("find", filter={"cat": "books"}, sort={"price": -1, "_id": 1}, limit=5)["documents"]
    got_agg = ctx.q("aggregate", pipeline=pipe)["documents"]
    ctx.assert_eq(got_find, exp_find)
    ctx.assert_eq(got_agg, exp_agg)


# --- Area 11: Auto-Checkpoint Resilience (Feature #3) ---

@register(1, "auto_checkpoint_resilience", [3], "Auto-checkpoint failure on read-only pages/ commits with checkpointWarning")
def t1_auto_cp_readonly_pages_dir_commits_with_warning(ctx: TestContext) -> None:
    ctx.require_non_root("cannot force pages/ write failure via chmod 0555")
    ctx.q("insertOne", document={"_id": "seed", "p": "init"})
    ctx.q("checkpoint", col=None)
    pages = ctx.db / "pages"
    os.chmod(pages, 0o555)
    try:
        with ctx.server(name="autocp_ro") as srv:
            saw_warning = False
            inserted = 0
            # Send incompressible ~800KB batches so compressed WAL exceeds 4 MiB threshold.
            for b in range(8):
                batch_docs = [
                    {"_id": f"big_{b}_{i}", "blob": make_incompressible_b64(b * 100 + i, 60_000)}
                    for i in range(10)
                ]
                st, r = srv.api(op("insertMany", documents=batch_docs), timeout=30.0)
                ctx.assert_eq(st, 200, f"commit must succeed despite auto-checkpoint failure: {r}")
                ctx.assert_true(r.get("ok"), f"auto-checkpoint failure must not return error: {r}")
                inserted += len(batch_docs)
                if r.get("checkpointWarning") or r.get("result", {}).get("checkpointWarning"):
                    saw_warning = True
                    break
            ctx.assert_true(saw_warning, "expected checkpointWarning after exceeding AUTO_CHECKPOINT_BYTES with read-only pages/")
            met = srv.api({"action": "metrics"})[1]["result"]
            ce = metric_value(met, "checkpointErrorsTotal", "checkpoint_errors_total")
            ctx.assert_true(ce is not None and ce >= 1, f"expected checkpointErrorsTotal >= 1: {met}")
    finally:
        os.chmod(pages, 0o755)
    # All committed documents must remain durably readable after reopen.
    ctx.assert_eq(ctx.q("count")["count"], 1 + inserted)


@register(1, "auto_checkpoint_resilience", [3], "Explicit checkpoint on read-only pages/ still fails closed")
def t1_explicit_checkpoint_readonly_pages_fails_closed(ctx: TestContext) -> None:
    ctx.require_non_root("cannot force pages/ write failure via chmod 0555")
    ctx.q("insertOne", document={"_id": "a", "v": 1})
    ctx.q("checkpoint", col=None)
    ctx.q("updateOne", filter={"_id": "a"}, update={"$set": {"v": 2}})
    pages = ctx.db / "pages"
    os.chmod(pages, 0o555)
    try:
        r = ctx.raw({"action": "checkpoint"})
        ctx.assert_true(not r.get("ok"), f"explicit checkpoint must fail closed on read-only pages/: {r}")
        ctx.assert_eq(r.get("code"), "IO_ERROR")
    finally:
        os.chmod(pages, 0o755)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "a"})["document"]["v"], 2)


@register(1, "auto_checkpoint_resilience", [3], "Explicit backup to invalid file destination fails closed")
def t1_explicit_backup_readonly_dest_fails_closed(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a"})
    blocker = ctx.root / "not_a_dir"
    blocker.write_bytes(b"file")
    r = ctx.raw({"action": "backup", "destDir": str(blocker)})
    ctx.assert_true(not r.get("ok"), f"backup to file path must fail closed: {r}")
    ctx.assert_in(r.get("code"), ("IO_ERROR", "VALIDATION_FAILED"))


@register(1, "auto_checkpoint_resilience", [3], "tx_staging files cleaned up on commit, abort, and TX_CONFLICT")
def t1_tx_staging_cleaned_on_commit_and_abort(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a", "n": 0})
    staging = ctx.db / "tx_staging"
    # Commit path:
    t1 = ctx.q("beginTransaction", col=None)["txId"]
    ctx.q("updateOne", txId=t1, filter={"_id": "a"}, update={"$inc": {"n": 1}})
    ctx.q("commitTransaction", col=None, txId=t1)
    ctx.assert_eq(list(staging.glob(f"{t1}*")), [], "tx_staging leaked after commit")
    # Abort path:
    t2 = ctx.q("beginTransaction", col=None)["txId"]
    ctx.q("updateOne", txId=t2, filter={"_id": "a"}, update={"$inc": {"n": 1}})
    ctx.q("abortTransaction", col=None, txId=t2)
    ctx.assert_eq(list(staging.glob(f"{t2}*")), [], "tx_staging leaked after abort")
    # Conflict path:
    t3 = ctx.q("beginTransaction", col=None)["txId"]
    ctx.q("updateOne", txId=t3, filter={"_id": "a"}, update={"$inc": {"n": 1}})
    ctx.q("updateOne", filter={"_id": "a"}, update={"$inc": {"n": 10}})
    ctx.q_fail("commitTransaction", col=None, codes=("TX_CONFLICT",), txId=t3)
    ctx.assert_eq(list(staging.glob(f"{t3}*")), [], "tx_staging leaked after TX_CONFLICT")


@register(1, "auto_checkpoint_resilience", [3, 6, 19], "metrics RPC and GET /metrics expose operational and error counters")
def t1_metrics_exposes_error_counters(ctx: TestContext) -> None:
    with ctx.server(name="met_srv") as srv:
        srv.api(op("insertOne", document={"_id": "m1"}))
        st, met = srv.api({"action": "metrics"})
        ctx.assert_eq(st, 200)
        res = met["result"]
        ctx.assert_true(res["commandsTotal"] >= 1)
        ctx.assert_true(res["writesTotal"] >= 1)
        st, prom = srv.get("/metrics")
        ctx.assert_eq(st, 200)
        ctx.assert_in("bloodb_commands_total", prom)
        ctx.assert_in("bloodb_last_lsn", prom)
        for camel, snake in (
            ("checkpointErrorsTotal", "bloodb_checkpoint_errors_total"),
            ("replErrorsTotal", "bloodb_repl_errors_total"),
            ("indexRebuildsTotal", "bloodb_index_rebuilds_total"),
        ):
            v = metric_value(res, camel, snake.removeprefix("bloodb_"))
            ctx.assert_true(v == 0, f"expected initial counter {camel}=0 in metrics: {res}")
            ctx.assert_true(parse_prom_metric(prom, snake) == 0.0, f"expected {snake} 0 in /metrics")


# --- Area 12: Cold-Start Persistence & CLI/CGI Sanity (Features #12, #18, #19, #20) ---

@register(1, "cold_start_and_cli_cgi_sanity", [18], "Cold-start ID_LOOKUP returns exact doc after checkpoint and restart")
def t1_cold_start_id_lookup_after_restart(ctx: TestContext) -> None:
    ctx.q("insertMany", documents=[{"_id": f"d{i:02d}", "v": i} for i in range(20)])
    ctx.q("checkpoint", col=None)
    res = ctx.q("findOne", filter={"_id": "d10"})
    ctx.assert_eq(res["plan"], "ID_LOOKUP")
    ctx.assert_eq(res["document"], {"_id": "d10", "v": 10})


@register(1, "cold_start_and_cli_cgi_sanity", [19], "Persistent btree/text/vector indexes survive restart and recover from corrupt .idx")
def t1_persistent_index_and_corrupt_sidecar_fallback(ctx: TestContext) -> None:
    ctx.q("createIndex", key={"cat": 1})
    ctx.q("createIndex", key={"title": "text"})
    ctx.q("createVectorIndex", name="v_emb", path="emb", dimensions=2, metric="cosine")
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "x1", "cat": "a", "title": "alpha rocket", "emb": [1.0, 0.0]},
            {"_id": "x2", "cat": "b", "title": "beta ocean", "emb": [0.0, 1.0]},
        ],
    )
    ctx.q("checkpoint", col=None)
    # Normal cold-start queries:
    ctx.assert_eq([d["_id"] for d in ctx.q("find", filter={"cat": "a"})["documents"]], ["x1"])
    ctx.assert_eq([d["_id"] for d in ctx.q("find", filter={"$text": {"$search": "rocket"}})["documents"]], ["x1"])
    ctx.assert_eq(
        [d["_id"] for d in ctx.q("vectorSearch", index="v_emb", queryVector=[1.0, 0.0], limit=1)["documents"]],
        ["x1"],
    )
    # Corrupt every .idx sidecar if emitted and verify safe fallback rebuild from .pages.
    idx_files = list((ctx.db / "pages").glob("*.idx"))
    if idx_files:
        for ip in idx_files:
            raw = bytearray(ip.read_bytes())
            if raw:
                raw[-1] ^= 0xFF
            ip.write_bytes(bytes(raw) if raw else b"CORRUPT")
        replies = ctx.shell(
            [
                op("find", filter={"cat": "a"}),
                op("find", filter={"$text": {"$search": "rocket"}}),
                op("vectorSearch", index="v_emb", queryVector=[1.0, 0.0], limit=1),
                {"action": "metrics"},
            ]
        )
        for r in replies:
            ctx.assert_true(r.get("ok"), f"fallback query failed after corrupt .idx: {r}")
        ctx.assert_eq([d["_id"] for d in replies[0]["result"]["documents"]], ["x1"])
        ctx.assert_eq([d["_id"] for d in replies[1]["result"]["documents"]], ["x1"])
        ctx.assert_eq([d["_id"] for d in replies[2]["result"]["documents"]], ["x1"])
        ir = metric_value(replies[3]["result"], "indexRebuildsTotal", "index_rebuilds_total")
        ctx.assert_true(ir is not None and ir >= 1, f"expected indexRebuildsTotal >= 1 after corrupt .idx: {replies[3]['result']}")


@register(1, "cold_start_and_cli_cgi_sanity", [12], "Cursor getMore/killCursors lifecycle and non-colliding IDs across restarts")
def t1_cursor_lifecycle_getmore_and_kill(ctx: TestContext) -> None:
    ctx.q("insertMany", documents=[{"_id": f"c{i:02d}", "n": i} for i in range(10)])
    p1 = ctx.q("find", sort={"_id": 1}, batchSize=3)
    ctx.assert_eq((len(p1["documents"]), p1["hasMore"]), (3, True))
    cid1 = p1["cursorId"]
    # Second cursor from separate CLI invocation must get a distinct ID (no cursor_seq reset collision).
    p_other = ctx.q("find", sort={"_id": 1}, batchSize=2)
    cid2 = p_other["cursorId"]
    ctx.assert_true(cid1 != cid2, f"cursor IDs collided across restarts: {cid1}")
    p2 = ctx.q("getMore", col=None, cursorId=cid1, batchSize=4)
    ctx.assert_eq((len(p2["documents"]), p2["hasMore"]), (4, True))
    p3 = ctx.q("getMore", col=None, cursorId=cid1, batchSize=10)
    ctx.assert_eq((len(p3["documents"]), p3["hasMore"]), (3, False))
    all_ids = [d["_id"] for d in p1["documents"] + p2["documents"] + p3["documents"]]
    ctx.assert_eq(all_ids, [f"c{i:02d}" for i in range(10)])
    killed = ctx.q("killCursors", col=None, cursorIds=[cid2])
    ctx.assert_eq(killed["cursorsKilled"], 1)
    ctx.q_fail("getMore", col=None, codes=("CURSOR_NOT_FOUND",), cursorId=cid2, batchSize=2)


@register(1, "cold_start_and_cli_cgi_sanity", [12], "RBAC enforced on getMore and killCursors for scoped users")
def t1_cursor_auth_enforced_on_getmore_and_kill(ctx: TestContext) -> None:
    with ctx.server(api_key="rootkey", name="cur_auth") as srv:
        st, sa = srv.api({"action": "setupAuth", "username": "admin", "password": "strongpassword"}, key="rootkey")
        ctx.assert_eq(st, 200)
        admin_tok = sa["result"]["token"]
        st, _ = srv.api(
            {
                "action": "createUser",
                "username": "docs_reader",
                "password": "readerpassword",
                "roles": [{"role": "read", "collection": "docs"}],
            },
            key=admin_tok,
        )
        ctx.assert_eq(st, 200)
        r_tok = srv.api({"action": "login", "username": "docs_reader", "password": "readerpassword"})[1]["result"]["token"]
        srv.api(op("insertMany", col="secret", documents=[{"_id": f"s{i}"} for i in range(5)]), key=admin_tok)
        st, first = srv.api(op("find", col="secret", sort={"_id": 1}, batchSize=2), key=admin_tok)
        ctx.assert_eq(st, 200)
        cid = first["result"]["cursorId"]
        # Unauthenticated must get 401.
        ctx.assert_eq(srv.api({"action": "getMore", "cursorId": cid, "batchSize": 2})[0], 401)
        ctx.assert_eq(srv.api({"action": "killCursors", "cursorIds": [cid]})[0], 401)
        # docs_reader lacks read on 'secret' -> must get 403.
        ctx.assert_eq(srv.api({"action": "getMore", "cursorId": cid, "batchSize": 2}, key=r_tok)[0], 403)
        ctx.assert_eq(srv.api({"action": "killCursors", "cursorIds": [cid]}, key=r_tok)[0], 403)
        # Admin still drains cleanly.
        st, rest = srv.api({"action": "getMore", "cursorId": cid, "batchSize": 5}, key=admin_tok)
        ctx.assert_eq((st, len(rest["result"]["documents"])), (200, 3))


@register(1, "cold_start_and_cli_cgi_sanity", [20], "CGI GET Studio HTML, unauth 403 refusals, CLI auth bootstrap, POST insert/find, and PUT 405")
def t1_cgi_get_studio_and_post_roundtrip(ctx: TestContext) -> None:
    st, hdrs, body = ctx.cgi_call(method="GET", accept="text/html")
    ctx.assert_eq(st, 200)
    ctx.assert_in("BlooDB Studio", body.decode("utf-8"))
    ctx.assert_in("text/html", hdrs.get("content-type", ""))
    # P1 #12: unauthenticated CGI writes and CGI setupAuth are forbidden
    st_w, _, _ = ctx.cgi_call(method="POST", payload=op("insertOne", document={"_id": "g0"}))
    ctx.assert_eq(st_w, 403)
    st_sa, _, _ = ctx.cgi_call(method="POST", payload={"action": "setupAuth", "username": "admin", "password": "strongpassword"})
    ctx.assert_eq(st_sa, 403)
    # Bootstrap auth via CLI, then authenticated CGI roundtrip succeeds
    tok = ctx.q("setupAuth", col=None, username="admin", password="strongpassword")["token"]
    st, _, body = ctx.cgi_call(method="POST", payload=op("insertOne", document={"_id": "g1", "ok": True}), api_key=tok)
    ctx.assert_eq((st, json.loads(body)["ok"]), (200, True))
    st, _, body = ctx.cgi_call(method="POST", payload=op("findOne", filter={"_id": "g1"}), api_key=tok)
    ctx.assert_eq((st, json.loads(body)["result"]["document"]["ok"]), (200, True))
    st, _, _ = ctx.cgi_call(method="PUT", payload={}, api_key=tok)
    ctx.assert_eq(st, 405)


@register(1, "cold_start_and_cli_cgi_sanity", [20], "CLI --version, import (NDJSON+array), export, stats, and SHA-256 backup")
def t1_cli_import_export_stats_version_and_backup(ctx: TestContext) -> None:
    vp = ctx.run_cli("--version", allow_codes=(0,))
    ctx.assert_true(vp.stdout.strip().startswith("bloodb "), f"unexpected --version: {vp.stdout!r}")
    ndjson = ctx.root / "in.ndjson"
    ndjson.write_text('{"_id":"u1","n":1}\n{"_id":"u2","n":2}\n', encoding="utf-8")
    ctx.run_cli("import", "--data", ctx.db, "--collection", "users", ndjson, allow_codes=(0,))
    arr = ctx.root / "in.json"
    arr.write_text('[{"_id":"u3","n":3},{"_id":"u4","n":4}]', encoding="utf-8")
    ctx.run_cli("import", "--data", ctx.db, "--collection", "users", arr, allow_codes=(0,))
    exp = ctx.run_cli("export", "--data", ctx.db, "--collection", "users", allow_codes=(0,))
    docs = [json.loads(line) for line in exp.stdout.strip().splitlines() if line.strip()]
    ctx.assert_count_eq([d["_id"] for d in docs], ["u1", "u2", "u3", "u4"])
    st = json.loads(ctx.run_cli("stats", "--data", ctx.db, allow_codes=(0,)).stdout)["result"]
    ctx.assert_eq(st["totalDocuments"], 4)
    bk = ctx.root / "bk"
    ctx.run_cli("backup", "--data", ctx.db, "--dest", bk, allow_codes=(0,))
    verify_backup_manifest(bk)


# ===========================================================================
# TIER 2 — BOUNDARY & CORNER CASES (22 tests)
# ===========================================================================

@register(2, "boundary", [12, 15], "Operations on empty/non-existent collection succeed cleanly")
def t2_empty_collection_ops(ctx: TestContext) -> None:
    ctx.assert_eq(ctx.q("find")["documents"], [])
    ctx.assert_eq(ctx.q("findOne")["document"], None)
    ctx.assert_eq(ctx.q("count")["count"], 0)
    ctx.assert_eq(ctx.q("distinct", field="x")["values"], [])
    ctx.assert_eq(ctx.q("aggregate", pipeline=[{"$count": "n"}])["documents"], [])
    ctx.assert_eq(ctx.q("deleteMany", filter={})["deletedCount"], 0)
    ctx.assert_eq(ctx.q("updateMany", filter={}, update={"$set": {"x": 1}})["modifiedCount"], 0)
    ctx.assert_eq(ctx.q("sweepTtl", col=None)["deletedCount"], 0)
    ctx.assert_eq(ctx.q("watch", col=None, sinceLsn=0, limit=10)["events"], [])


@register(2, "boundary", [1, 2], "Large >48 KiB multi-page document roundtrips across checkpoints and reopen")
def t2_large_doc_multipage_roundtrip(ctx: TestContext) -> None:
    big = make_incompressible_b64(42, 40_000)  # ~53 KiB base64
    ctx.q("insertOne", document={"_id": "big1", "data": big, "rev": 1})
    ctx.q("checkpoint", col=None)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "big1"})["document"]["data"], big)
    big2 = make_incompressible_b64(99, 45_000)  # ~60 KiB base64
    ctx.q("updateOne", filter={"_id": "big1"}, update={"$set": {"data": big2, "rev": 2}})
    ctx.q("checkpoint", col=None)
    doc = ctx.q("findOne", filter={"_id": "big1"})["document"]
    ctx.assert_eq((doc["rev"], doc["data"]), (2, big2))


@register(2, "boundary", [12, 16], "Zero and negative limit/skip/batchSize clamp safely")
def t2_zero_and_negative_limit_skip_batchsize(ctx: TestContext) -> None:
    ctx.q("insertMany", documents=[{"_id": f"z{i}"} for i in range(5)])
    ctx.assert_eq(len(ctx.q("find", limit=0)["documents"]), 0)
    ctx.assert_true(isinstance(ctx.q("find", limit=-5)["documents"], list))
    ctx.assert_eq(len(ctx.q("find", skip=0)["documents"]), 5)
    ctx.assert_eq(len(ctx.q("find", skip=-5)["documents"]), 5)
    ctx.assert_eq(ctx.q("find", skip=10**12)["documents"], [])
    ctx.assert_eq(ctx.q("find", batchSize=0)["hasMore"], False)
    ctx.assert_eq(ctx.q("find", batchSize=-3)["hasMore"], False)
    ctx.assert_true(isinstance(ctx.q("watch", col=None, sinceLsn=0, limit=0)["events"], list))


@register(2, "boundary", [14], "TTL expireAfterSeconds=0 expires past dates; negative/non-int rejected")
def t2_ttl_zero_and_negative_and_non_int(ctx: TestContext) -> None:
    ctx.q_fail("createIndex", key={"c": 1}, expireAfterSeconds=-1)
    ctx.q_fail("createIndex", key={"c": 1}, expireAfterSeconds="60")
    ctx.q_fail("createIndex", key={"c": 1}, expireAfterSeconds=1.5)
    ctx.q("createIndex", key={"c": 1}, expireAfterSeconds=0)
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "past", "c": {"$date": "2020-01-01T00:00:00Z"}},
            {"_id": "future", "c": {"$date": "2099-01-01T00:00:00Z"}},
        ],
    )
    ctx.q("sweepTtl", col=None)
    ctx.assert_eq([d["_id"] for d in ctx.q("find")["documents"]], ["future"])


@register(2, "boundary", [14], "Invalid partialFilterExpression rejected cleanly")
def t2_invalid_partial_filter_expressions(ctx: TestContext) -> None:
    for bad in ("bad", [], 123, {"$bogus": 1}, {"a": {"$unknownOp": 1}}):
        ctx.q_fail(
            "createIndex",
            codes=("INVALID_QUERY", "VALIDATION_FAILED"),
            key={"created": 1},
            partialFilterExpression=bad,
        )


@register(2, "boundary", [20], "Unicode CJK, emoji, quotes, backslashes, and control chars roundtrip faithfully")
def t2_unicode_and_cjk_and_control_chars(ctx: TestContext) -> None:
    doc = {
        "_id": "キー_1_🚀",
        "text": "日本語テスト \"quoted\" \\slash\nline2\ttab",
        "emoji": "🔥✨",
    }
    ctx.q("insertOne", document=doc)
    ctx.q("checkpoint", col=None)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "キー_1_🚀"})["document"], doc)
    exp = ctx.run_cli("export", "--data", ctx.db, "--collection", "items", allow_codes=(0,))
    ctx.assert_eq(json.loads(exp.stdout.strip()), doc)
    ev = ctx.q("watch", col=None, sinceLsn=0, limit=5)["events"][0]
    ctx.assert_eq(ev["fullDocument"], doc)


@register(2, "boundary", [15], "Deeply nested dot-path indexing and updates")
def t2_nested_dot_path_and_deep_docs(ctx: TestContext) -> None:
    deep: Dict[str, Any] = {"leaf": 7}
    for i in range(9):
        deep = {f"l{i}": deep}
    ctx.q("insertOne", document={"_id": "deep1", "a": {"b": {"c": 10}}, "nest": deep})
    ctx.q("createIndex", key={"a.b.c": 1})
    ctx.assert_eq(ctx.q("findOne", filter={"a.b.c": 10})["document"]["_id"], "deep1")
    ctx.q("updateOne", filter={"_id": "deep1"}, update={"$set": {"a.b.c": 20}})
    ctx.assert_eq(ctx.q("findOne", filter={"a.b.c": 20})["document"]["_id"], "deep1")
    ctx.assert_eq(ctx.q("find", filter={"a.b.c": 10})["documents"], [])


@register(2, "boundary", [15], "Empty arrays/objects, empty $in/$all return [], empty $and/$or/$nor fail INVALID_QUERY")
def t2_empty_arrays_and_empty_objects(ctx: TestContext) -> None:
    docs = [
        {"_id": "e1", "arr": [], "obj": {}},
        {"_id": "e2", "arr": [1], "obj": {"k": 1}},
    ]
    _assert_diff_queries(
        ctx,
        docs,
        [{"key": {"arr": 1}}],
        [
            {"filter": {"arr": []}, "sort": {"_id": 1}},
            {"filter": {"arr": {"$in": []}}, "sort": {"_id": 1}},
            {"filter": {"arr": {"$all": []}}, "sort": {"_id": 1}},
            {"filter": {"obj": {}}, "sort": {"_id": 1}},
        ],
    )
    ctx.assert_eq(ctx.q("find", filter={"arr": {"$all": []}})["documents"], [])
    for bad_filt in ({"$and": []}, {"$or": []}, {"$nor": []}):
        ctx.q_fail("find", codes=("INVALID_QUERY",), filter=bad_filt)


@register(2, "boundary", [13], "Duplicate _id inside single insertMany fails atomically")
def t2_duplicate_ops_and_duplicate_ids_in_insertmany(ctx: TestContext) -> None:
    ctx.q_fail(
        "insertMany",
        codes=("DUPLICATE_KEY",),
        documents=[{"_id": "x", "n": 1}, {"_id": "y", "n": 2}, {"_id": "x", "n": 3}],
    )
    ctx.assert_eq(ctx.q("count")["count"], 0, "failed insertMany must not partially commit")


@register(2, "boundary", [8, 9], "Six concurrent CLI processes running atomic transactions conserve balance")
def t2_concurrent_cli_writes_conservation(ctx: TestContext) -> None:
    ctx.q("insertMany", col="accts", documents=[{"_id": f"a{i}", "bal": 1000} for i in range(3)])

    def worker(wid: int) -> None:
        rng = random.Random(2000 + wid)
        for step in range(5):
            src = f"a{rng.randrange(3)}"
            dst = f"a{(int(src[1]) + rng.randint(1, 2)) % 3}"
            amt = rng.randint(1, 25)
            ctx.q(
                "transaction",
                col=None,
                ops=[
                    op("updateOne", col="accts", filter={"_id": src}, update={"$inc": {"bal": -amt}}),
                    op("updateOne", col="accts", filter={"_id": dst}, update={"$inc": {"bal": amt}}),
                    op("insertOne", col="ledger", document={"wid": wid, "step": step, "amt": amt}),
                ],
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(worker, range(6)))
    bals = [d["bal"] for d in ctx.q("find", col="accts")["documents"]]
    ctx.assert_eq(sum(bals), 3000)
    ctx.assert_eq(ctx.q("count", col="ledger")["count"], 30)


@register(2, "boundary", [15], "Huge skip + limit uses saturating math without overflow")
def t2_huge_skip_and_limit_saturating_math(ctx: TestContext) -> None:
    ctx.q("insertMany", documents=[{"_id": "a", "k": 1}, {"_id": "b", "k": 2}])
    ctx.q("createIndex", key={"k": 1})
    docs = ctx.q("find", sort={"k": 1}, skip=9223372036854775800, limit=100)["documents"]
    ctx.assert_eq(docs, [])


@register(2, "boundary", [20], "Malformed JSON, non-object bodies, missing/unknown action, invalid collection names")
def t2_invalid_json_and_missing_action(ctx: TestContext) -> None:
    p = ctx.run_cli("query", "--data", ctx.db, "{bad json")
    ctx.assert_eq(json.loads(p.stdout)["code"], "INVALID_JSON")
    for raw_body in ("[1,2]", "123", '"hello"', "{}"):
        p = ctx.run_cli("query", "--data", ctx.db, raw_body)
        ctx.assert_eq(json.loads(p.stdout)["code"], "INVALID_QUERY")
    ctx.q_fail("noSuchAction", codes=("INVALID_QUERY",))
    for bad_col in ("", "../evil", "a/b", "a\\b"):
        ctx.q_fail("find", col=bad_col, codes=("INVALID_QUERY", "VALIDATION_FAILED"))


@register(2, "boundary", [14], "Invalid ISO-8601 dates rejected; timezone offsets parsed and ordered correctly")
def t2_iso8601_invalid_and_timezone_offset(ctx: TestContext) -> None:
    ctx.q_fail("insertOne", codes=("INVALID_JSON",), document={"_id": "bad1", "d": {"$date": "2020-13-45T00:00:00Z"}})
    ctx.q_fail("insertOne", codes=("INVALID_JSON",), document={"_id": "bad2", "d": {"$date": "2020-02-30T00:00:00Z"}})
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "jst", "d": {"$date": "2020-01-01T00:00:00+09:00"}},  # 2019-12-31T15:00:00Z
            {"_id": "utc", "d": {"$date": "2020-01-01T00:00:00Z"}},
            {"_id": "est", "d": {"$date": "2020-01-01T00:00:00-05:00"}},  # 2020-01-01T05:00:00Z
        ],
    )
    order = [d["_id"] for d in ctx.q("find", sort={"d": 1})["documents"]]
    ctx.assert_eq(order, ["jst", "utc", "est"], f"ISO-8601 timezone offset ordering wrong: {order}")


@register(2, "boundary", [16], "Malformed resumeToken values fail cleanly without panic or u64 wrap")
def t2_watch_malformed_resume_token(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a"})
    for bad_tok in ("abc", "-1:0", "1:-1", "1:abc", ":1", "1:"):
        r = ctx.raw({"action": "watch", "resumeToken": bad_tok})
        ctx.assert_true(not r.get("ok"), f"malformed resumeToken {bad_tok!r} should be rejected: {r}")
        ctx.assert_in(r.get("code"), ("INVALID_QUERY", "VALIDATION_FAILED"))


@register(2, "boundary", [12], "Cursor path traversal and invalid cursor IDs fail safely")
def t2_cursor_path_traversal_and_invalid_id(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a"})
    ctx.q("checkpoint", col=None)
    ctx.q_fail("getMore", col=None, codes=("CURSOR_NOT_FOUND",), cursorId="../snapshot.bdb")
    killed = ctx.q("killCursors", col=None, cursorIds=["../wal.log", "", "bad/id"])
    ctx.assert_eq(killed["cursorsKilled"], 0)
    ctx.assert_true((ctx.db / "snapshot.bdb").is_file())


@register(2, "boundary", [9, 3], "Transaction ID path traversal rejected and expired tx returns TX_EXPIRED")
def t2_tx_id_path_traversal_and_expiry(ctx: TestContext) -> None:
    ctx.q_fail("commitTransaction", col=None, codes=("TX_NOT_FOUND", "INVALID_QUERY"), txId="../bad")
    tx = ctx.q("beginTransaction", col=None, ttlMs=50)["txId"]
    time.sleep(0.15)
    ctx.q_fail("commitTransaction", col=None, codes=("TX_EXPIRED",), txId=tx)


@register(2, "boundary", [2, 20], "Decimal128, Binary, and DateTime Extended JSON roundtrip across checkpoint")
def t2_decimal_bytes_datetime_ext_json_roundtrip(ctx: TestContext) -> None:
    doc = {
        "_id": "ext1",
        "price": {"$numberDecimal": "12345.6789"},
        "raw": {"$binary": {"base64": "AQIDBA==", "subType": "00"}},
        "ts": {"$date": "2024-06-15T12:34:56Z"},
    }
    ctx.q("insertOne", document=doc)
    ctx.q("checkpoint", col=None)
    got = ctx.q("findOne", filter={"_id": "ext1"})["document"]
    ctx.assert_eq(got["price"], doc["price"])
    # 2024-06-15T12:34:56Z serializes canonically as epoch-ms Extended JSON.
    ctx.assert_eq(got["ts"], {"$date": 1718454896000})
    ctx.assert_true(isinstance(got["raw"], dict) and "$binary" in got["raw"], f"binary lost: {got}")


@register(2, "boundary", [5], "WAL frame with oversized payload_len=0xFFFFFFFF fails closed without OOM")
def t2_wal_oversized_plen_header_rejected(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a"})
    ctx.q("checkpoint", col=None)
    lsn = ctx.q("insertOne", document={"_id": "b"})["lsn"]
    wal = ctx.db / "wal.log"
    magic = wal.read_bytes()[:4]
    bogus_hdr = magic + struct.pack("<QQqI", lsn + 1, 99, 0, 0xFFFFFFFF) + (b"\x00" * 32)
    with open(wal, "ab") as f:
        f.write(bogus_hdr)
    r = ctx.raw(op("find"))
    ctx.assert_true(not r.get("ok"), f"oversized WAL payload_len must fail closed: {r}")
    ctx.assert_eq(r.get("code"), "CORRUPT_STORAGE")


@register(2, "boundary", [1, 2], "Repeated checkpoints on empty DB are idempotent")
def t2_checkpoint_empty_db_idempotent(ctx: TestContext) -> None:
    gens = [ctx.q("checkpoint", col=None)["checkpointGen"] for _ in range(3)]
    ctx.assert_eq(gens, [1, 2, 3])
    st = ctx.q("stats", col=None)
    ctx.assert_eq((st["totalCollections"], st["totalDocuments"]), (0, 0))


@register(2, "boundary", [4], "PITR empty destDir fails VALIDATION_FAILED and CLI missing --dest exits 2")
def t2_pitr_empty_dest_and_invalid_lsn(ctx: TestContext) -> None:
    ctx.q_fail("restorePitr", col=None, codes=("VALIDATION_FAILED",), destDir="")
    p = ctx.run_cli("pitr", "--data", ctx.db, allow_codes=(2,))
    ctx.assert_eq(p.returncode, 2)


@register(2, "boundary", [13], "Upsert supports non-operator object _id and $and [{_id: {$eq: ...}}]")
def t2_upsert_non_operator_obj_id_and_and_eq(ctx: TestContext) -> None:
    obj_id = {"k": 1, "m": 2}
    ctx.q("updateOne", filter={"_id": obj_id}, update={"$set": {"v": 5}}, upsert=True)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": obj_id})["document"]["v"], 5)
    ctx.q_fail(
        "updateOne",
        codes=("DUPLICATE_KEY",),
        filter={"_id": obj_id, "v": 999},
        update={"$set": {"v": 6}},
        upsert=True,
    )
    ctx.q("updateOne", filter={"$and": [{"_id": {"$eq": "x1"}}]}, update={"$set": {"v": 9}}, upsert=True)
    ctx.assert_eq(ctx.q("findOne", filter={"_id": "x1"})["document"]["v"], 9)
    ctx.q_fail(
        "updateOne",
        codes=("DUPLICATE_KEY",),
        filter={"$and": [{"_id": {"$eq": "x1"}}, {"v": 0}]},
        update={"$set": {"v": 10}},
        upsert=True,
    )


@register(2, "boundary", [10, 20], "Schema strict rejects invalid docs, warn increments counter, dropCollection clears schema")
def t2_schema_strict_moderate_warn_boundaries(ctx: TestContext) -> None:
    schema = {"required": ["email"], "properties": {"email": {"type": "string"}}}
    ctx.q("createCollection", validator=schema, validationLevel="strict")
    ctx.q_fail("insertOne", codes=("VALIDATION_FAILED",), document={"_id": "u1"})
    ctx.q("insertOne", document={"_id": "u1", "email": "a@b.c"})
    ctx.q("setSchema", schema=schema, level="warn")
    with ctx.server(name="schema_warn") as srv:
        st, _ = srv.api(op("insertOne", document={"_id": "u2"}))
        ctx.assert_eq(st, 200)
        met = srv.api({"action": "metrics"})[1]["result"]
        ctx.assert_true(met["validationWarningsTotal"] >= 1)
    ctx.q("dropCollection")
    ctx.assert_eq(ctx.q("getSchema")["level"], "off")


# ===========================================================================
# TIER 3 — CROSS-FEATURE PAIRWISE INTERACTIONS (10 tests)
# ===========================================================================

@register(3, "pairwise", [1, 2, 14], "Checkpoint + partial TTL + reopen preserves permanent and fresh temp docs")
def t3_checkpoint_partial_ttl_reopen(ctx: TestContext) -> None:
    ctx.q("createIndex", key={"ts": 1}, expireAfterSeconds=60, partialFilterExpression={"temp": True})
    old = {"$date": "2020-01-01T00:00:00Z"}
    future = {"$date": "2099-01-01T00:00:00Z"}
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "p1", "temp": False, "ts": old},
            {"_id": "t_exp", "temp": True, "ts": old},
            {"_id": "t_ok", "temp": True, "ts": future},
        ],
    )
    ctx.q("checkpoint", col=None)
    ctx.q("sweepTtl", col=None)
    ctx.q("checkpoint", col=None)
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1})["documents"]]
    ctx.assert_eq(ids, ["p1", "t_ok"])


@register(3, "pairwise", [8, 16], "groupCommit multi-batch writes paginate cleanly via watch resumeToken")
def t3_group_commit_watch_resume_token(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "seed", "n": 0})
    b1 = [op("insertMany", documents=[{"_id": f"a{i}", "n": i} for i in range(60)])]
    b2 = [op("insertMany", documents=[{"_id": f"b{i}", "n": i} for i in range(60)])]
    r = ctx.raw({"action": "groupCommit", "batches": [{"ops": b1}, {"ops": b2}]})
    ctx.assert_true(r.get("ok"), f"groupCommit failed: {r}")
    seen: List[str] = []
    kw: Dict[str, Any] = {"sinceLsn": 0, "limit": 50}
    for _ in range(10):
        page = ctx.q("watch", col=None, **kw)
        evs = page["events"]
        if not evs:
            break
        seen.extend(ev["fullDocument"]["_id"] for ev in evs)
        kw = {"resumeToken": page["resumeToken"], "limit": 50}
    expected = ["seed"] + [f"a{i}" for i in range(60)] + [f"b{i}" for i in range(60)]
    ctx.assert_count_eq(seen, expected)


@register(3, "pairwise", [9, 10, 15], "DropCol + createIndex + insert conflicts pending tx and keeps new index active")
def t3_drop_collection_create_index_tx_conflict(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "old", "k": 1})
    tx = ctx.q("beginTransaction", col=None)["txId"]
    ctx.q("findOne", txId=tx, filter={"_id": "old"})
    ctx.q("updateOne", txId=tx, filter={"_id": "old"}, update={"$set": {"k": 2}})
    ctx.q("dropCollection")
    ctx.q("createIndex", key={"k": 1})
    ctx.q("insertOne", document={"_id": "new", "k": 7})
    ctx.q_fail("commitTransaction", col=None, codes=("TX_CONFLICT",), txId=tx)
    ctx.assert_eq([d["_id"] for d in ctx.q("find")["documents"]], ["new"])
    exp = ctx.q("explain", filter={"k": 7})
    ctx.assert_in("IXSCAN", exp["plan"])


@register(3, "pairwise", [13, 15], "Sparse index + upsert conflict check + aggregate $match/$sort/$limit")
def t3_sparse_index_aggregate_match_sort_upsert(ctx: TestContext) -> None:
    ctx.q("createIndex", key={"rank": 1}, sparse=True)
    ctx.q("insertMany", documents=[{"_id": "a"}, {"_id": "b", "rank": 20}, {"_id": "c", "rank": 10}])
    ctx.q_fail(
        "updateOne",
        codes=("DUPLICATE_KEY",),
        filter={"_id": "b", "rank": 999},
        update={"$set": {"rank": 1}},
        upsert=True,
    )
    ctx.q("updateOne", filter={"_id": "d"}, update={"$set": {"rank": 5}}, upsert=True)
    indexed = ctx.q("aggregate", pipeline=[{"$sort": {"rank": 1}}, {"$project": {"_id": 1, "rank": 1}}])["documents"]
    ctx.assert_eq(len(indexed), 4)
    ctx.assert_eq([d["_id"] for d in indexed if "rank" in d], ["d", "c", "b"])


@register(3, "pairwise", [2, 6, 14], "Replication converges across partial TTL sweep and checkpoints")
def t3_replication_partial_ttl_checkpoint(ctx: TestContext) -> None:
    pdb, rdb = ctx.root / "p_ttl", ctx.root / "r_ttl"
    old = {"$date": "2020-01-01T00:00:00Z"}
    with ctx.server(db=pdb, name="p_ttl") as prim, ctx.server(db=rdb, replica_of=prim.base_url, name="r_ttl") as repl:
        prim.api(op("createIndex", key={"ts": 1}, expireAfterSeconds=60, partialFilterExpression={"temp": True}))
        prim.api(op("insertMany", documents=[{"_id": "keep", "temp": False, "ts": old}, {"_id": "drop", "temp": True, "ts": old}]))
        prim.api({"action": "checkpoint"})
        prim.api({"action": "sweepTtl"})
        prim.api({"action": "checkpoint"})
        target_lsn = prim.api({"action": "stats"})[1]["result"]["lastLsn"]
        deadline = time.monotonic() + 7.0
        while time.monotonic() < deadline:
            rst = repl.api({"action": "stats"})[1]["result"]
            if rst["lastLsn"] == target_lsn:
                break
            time.sleep(0.15)
        else:
            raise AssertionFailure(f"Replica failed to sync to {target_lsn}: {rst}")
        ids = [d["_id"] for d in repl.api(op("find"))[1]["result"]["documents"]]
        ctx.assert_eq(ids, ["keep"])


@register(3, "pairwise", [4, 5, 20], "Hot backup SHA-256 + PITR targetLsn + torn-tail recovery interaction")
def t3_backup_pitr_corrupt_tail_recovery(ctx: TestContext) -> None:
    ctx.q("insertOne", document={"_id": "a"})
    ctx.q("checkpoint", col=None)
    bk = ctx.root / "bk"
    ctx.run_cli("backup", "--data", ctx.db, "--dest", bk, allow_codes=(0,))
    verify_backup_manifest(bk)
    lb = ctx.q("insertOne", document={"_id": "b"})["lsn"]
    ctx.q("insertOne", document={"_id": "c"})
    # Append torn tail to live WAL; PITR either recovers torn tail cleanly or fails closed.
    wal = ctx.db / "wal.log"
    magic = wal.read_bytes()[:4]
    with open(wal, "ab") as f:
        f.write(magic + b"\xaa\xbb\xcc\xdd\xee")
    dest = ctx.root / "pitr_from_torn"
    r = ctx.raw({"action": "restorePitr", "destDir": str(dest), "targetLsn": lb})
    if r.get("ok"):
        ctx.assert_count_eq([d["_id"] for d in ctx.q("find", db=dest)["documents"]], ["a", "b"])
    else:
        ctx.assert_in(r.get("code"), ("CORRUPT_STORAGE", "IO_ERROR"))
    # Backup copy itself is clean and restores exact snapshot state.
    bk_rest = ctx.root / "pitr_from_bk"
    ctx.q("restorePitr", col=None, sourceDir=str(bk), destDir=str(bk_rest))
    ctx.assert_eq([d["_id"] for d in ctx.q("find", db=bk_rest)["documents"]], ["a"])


@register(3, "pairwise", [12, 16, 20], "RBAC scopes NDJSON /api/stream, SSE /changes, cursors, and $lookup targets")
def t3_rbac_cursors_change_stream_sse_ndjson(ctx: TestContext) -> None:
    with ctx.server(api_key="rootkey", name="rbac_all") as srv:
        admin = srv.api({"action": "setupAuth", "username": "admin", "password": "strongpassword"}, key="rootkey")[1]["result"]["token"]
        srv.api(
            {
                "action": "createUser",
                "username": "reader",
                "password": "readerpassword",
                "roles": [{"role": "read", "collection": "docs"}],
            },
            key=admin,
        )
        rtok = srv.api({"action": "login", "username": "reader", "password": "readerpassword"})[1]["result"]["token"]
        srv.api(op("insertMany", col="docs", documents=[{"_id": "d1"}, {"_id": "d2"}]), key=admin)
        srv.api(op("insertOne", col="secret", document={"_id": "s1", "ref": "d1"}), key=admin)
        st, ndj = srv.post_raw("/api/stream", op("find", col="docs", sort={"_id": 1}), {"X-API-Key": rtok})
        ctx.assert_eq((st, len(ndj.strip().splitlines())), (200, 2))
        st, _ = srv.post_raw("/api/stream", op("find", col="secret"), {"X-API-Key": rtok})
        ctx.assert_eq(st, 403)
        st, sse = srv.get("/changes?since=0&collection=docs", {"X-API-Key": rtok})
        ctx.assert_eq(st, 200)
        ctx.assert_in("d1", sse)
        st, _ = srv.get("/changes?since=0&collection=secret", {"X-API-Key": rtok})
        ctx.assert_eq(st, 403)
        st, _ = srv.api(
            op("aggregate", col="docs", pipeline=[{"$lookup": {"from": "secret", "localField": "_id", "foreignField": "ref", "as": "s"}}]),
            key=rtok,
        )
        ctx.assert_eq(st, 403)


@register(3, "pairwise", [9, 11], "MVCC truncation never exposes a half-applied multi-op LSN frame")
def t3_mvcc_truncation_boundary_safe_read_lsn(ctx: TestContext) -> None:
    with ctx.server(name="mvcc_trunc") as srv:
        # Insert 100 multi-doc frames (each frame has 50 docs sharing one LSN = 5,000 undo ops).
        lsns: List[int] = []
        for f in range(100):
            docs = [{"_id": f"f{f:03d}_{j:02d}", "f": f} for j in range(50)]
            st, r = srv.api(op("insertMany", documents=docs), timeout=30.0)
            ctx.assert_eq(st, 200)
            lsns.append(r["result"]["lsn"])
        # Sample early and mid LSNs: each must either return exact multiple of 50 (all ops of every frame) or TX_CONFLICT.
        for target_idx in (0, 10, 50, 80, 99):
            st, r = srv.api(op("find", readLsn=lsns[target_idx]))
            if st == 200:
                got_n = len(r["result"]["documents"])
                ctx.assert_eq(
                    got_n,
                    (target_idx + 1) * 50,
                    f"MVCC truncation split an LSN frame at idx={target_idx}: got {got_n}",
                )
            else:
                ctx.assert_eq((st, r.get("code")), (409, "TX_CONFLICT"))


@register(3, "pairwise", [1, 19], "BM25 text + vector indexes remain accurate across updates, deletes, checkpoints, and restart")
def t3_text_vector_index_checkpoint_restart_search(ctx: TestContext) -> None:
    ctx.q("createIndex", key={"title": "text"})
    ctx.q("createVectorIndex", name="v_idx", path="emb", dimensions=3, metric="cosine")
    ctx.q(
        "insertMany",
        documents=[
            {"_id": "d1", "title": "Blood database", "emb": [1.0, 0.0, 0.0]},
            {"_id": "d2", "title": "検索エンジン", "emb": [0.0, 1.0, 0.0]},
            {"_id": "d3", "title": "temporary note", "emb": [0.9, 0.1, 0.0]},
        ],
    )
    ctx.q("checkpoint", col=None)
    ctx.q("updateOne", filter={"_id": "d1"}, update={"$set": {"title": "updated aurora", "emb": [0.0, 0.0, 1.0]}})
    ctx.q("deleteOne", filter={"_id": "d3"})
    ctx.q("checkpoint", col=None)
    ctx.assert_eq(ctx.q("find", filter={"$text": {"$search": "database"}})["documents"], [])
    ctx.assert_eq([d["_id"] for d in ctx.q("find", filter={"$text": {"$search": "aurora"}})["documents"]], ["d1"])
    ctx.assert_eq([d["_id"] for d in ctx.q("find", filter={"$text": {"$search": "検索"}})["documents"]], ["d2"])
    hits = [d["_id"] for d in ctx.q("vectorSearch", index="v_idx", queryVector=[0.0, 0.0, 1.0], limit=2)["documents"]]
    ctx.assert_eq(hits[0], "d1")
    ctx.assert_true("d3" not in hits, f"deleted doc resurrected in vector index: {hits}")


@register(3, "pairwise", [4, 6, 7], "Replica catches up across archived wal_archive segments + active wal.log then promotes")
def t3_checkpoint_replica_lag_and_promote_write(ctx: TestContext) -> None:
    pdb, rdb = ctx.root / "p_arch", ctx.root / "r_arch"
    with ctx.server(db=pdb, name="p_arch") as prim:
        prim.api(op("insertOne", document={"_id": "a"}))
        prim.api({"action": "checkpoint"})
        prim.api(op("insertOne", document={"_id": "b"}))
        prim.api({"action": "checkpoint"})
        prim.api(op("insertOne", document={"_id": "c"}))  # stays in active wal.log
        target = prim.api({"action": "stats"})[1]["result"]["lastLsn"]
        with ctx.server(db=rdb, replica_of=prim.base_url, name="r_arch") as repl:
            deadline = time.monotonic() + 7.0
            while time.monotonic() < deadline:
                rst = repl.api({"action": "stats"})[1]["result"]
                if rst["lastLsn"] == target and rst["totalDocuments"] == 3 and rst["replicaLagLsn"] == 0:
                    break
                time.sleep(0.15)
            else:
                raise AssertionFailure(f"Replica failed archive+live catch-up: {rst}")
            ctx.assert_eq(repl.api(op("insertOne", document={"_id": "denied"}))[0], 403)
            ctx.assert_eq(repl.api({"action": "replPromote"})[0], 200)
            ctx.assert_eq(repl.api(op("insertOne", document={"_id": "d"}))[0], 200)
            ctx.assert_eq(repl.api({"action": "checkpoint"})[0], 200)
    ids = [d["_id"] for d in ctx.q("find", sort={"_id": 1}, db=rdb)["documents"]]
    ctx.assert_eq(ids, ["a", "b", "c", "d"])


# ===========================================================================
# TIER 4 — REAL-WORLD APPLICATION SCENARIOS (6 workloads)
# ===========================================================================

@register(4, "scenario", [1, 2, 8, 13, 18], "Optimistic-locked bank ledger with groupCommit and repeated in-process checkpoints")
def t4_bank_ledger_group_commit_checkpoints(ctx: TestContext) -> None:
    cp = {"action": "checkpoint"}
    init_accts = [{"_id": f"acct{i}", "balance": 1000, "version": 1} for i in range(5)]
    cmds = [
        op("insertMany", col="accounts", documents=init_accts),
        cp,
        # Group-committed credit/debit batch preserving sum = 5000.
        {
            "action": "groupCommit",
            "batches": [
                {
                    "ops": [
                        op("updateOne", col="accounts", filter={"_id": "acct0"}, update={"$inc": {"balance": -150, "version": 1}}),
                        op("updateOne", col="accounts", filter={"_id": "acct1"}, update={"$inc": {"balance": 150, "version": 1}}),
                        op("insertOne", col="ledger", document={"_id": "tx1", "from": "acct0", "to": "acct1", "amt": 150}),
                    ]
                },
                {
                    "ops": [
                        op("updateOne", col="accounts", filter={"_id": "acct0"}, update={"$inc": {"balance": -50, "version": 1}}),
                        op("updateOne", col="accounts", filter={"_id": "acct2"}, update={"$inc": {"balance": 50, "version": 1}}),
                        op("insertOne", col="ledger", document={"_id": "tx2", "from": "acct0", "to": "acct2", "amt": 50}),
                    ]
                },
            ],
        },
        cp,
        op("findOne", col="accounts", filter={"_id": "acct0"}),
        # Stale optimistic-lock upsert on acct0 must fail DUPLICATE_KEY without clobbering balance.
        op("updateOne", col="accounts", filter={"_id": "acct0", "version": 1}, update={"$set": {"balance": 0}}, upsert=True),
        op("transaction", col="accounts", ops=[
            op("updateOne", col="accounts", filter={"_id": "acct1"}, update={"$inc": {"balance": -100, "version": 1}}),
            op("updateOne", col="accounts", filter={"_id": "acct4"}, update={"$inc": {"balance": 100, "version": 1}}),
            op("insertOne", col="ledger", document={"_id": "tx3", "from": "acct1", "to": "acct4", "amt": 100}),
        ]),
        cp,
        op("find", col="accounts", sort={"_id": 1}),
    ]
    replies = ctx.shell(cmds)
    ctx.assert_true(replies[0]["ok"] and replies[1]["ok"] and replies[2]["ok"] and replies[3]["ok"])
    ctx.assert_eq(replies[4]["result"]["document"]["balance"], 800)
    ctx.assert_eq(replies[5].get("code"), "DUPLICATE_KEY")
    ctx.assert_true(replies[6]["ok"] and replies[7]["ok"] and replies[8]["ok"])
    live_accts = replies[8]["result"]["documents"]
    ctx.assert_eq(sum(a["balance"] for a in live_accts), 5000)
    # Cold restart invariants:
    reopened = ctx.q("find", col="accounts", sort={"_id": 1})["documents"]
    ctx.assert_eq(reopened, live_accts)
    ctx.assert_eq(ctx.q("findOne", col="accounts", filter={"_id": "acct0"})["plan"], "ID_LOOKUP")
    ctx.assert_eq(ctx.q("count", col="ledger")["count"], 3)


@register(4, "scenario", [1, 14, 17, 20], "Session cache with partial TTL, permanent users, unique email, schema, and live ticker")
def t4_session_cache_partial_ttl_permanent_users(ctx: TestContext) -> None:
    schema = {"required": ["email", "isSession", "createdAt"], "properties": {"isSession": {"type": "bool"}}}
    old = {"$date": "2020-01-01T00:00:00Z"}
    future = {"$date": "2099-01-01T00:00:00Z"}
    with ctx.server(name="sess_srv") as srv:
        ctx.assert_eq(srv.api(op("createCollection", col="users", validator=schema, validationLevel="strict"))[0], 200)
        ctx.assert_eq(srv.api(op("createIndex", col="users", key={"email": 1}, unique=True))[0], 200)
        ctx.assert_eq(
            srv.api(
                op(
                    "createIndex",
                    col="users",
                    key={"createdAt": 1},
                    expireAfterSeconds=60,
                    partialFilterExpression={"isSession": True},
                )
            )[0],
            200,
        )
        srv.api(
            op(
                "insertMany",
                col="users",
                documents=[
                    {"_id": "u1", "email": "ada@example.com", "isSession": False, "createdAt": old},
                    {"_id": "u2", "email": "ken@example.com", "isSession": False, "createdAt": old},
                    {"_id": "s_old", "email": "s1@tmp", "isSession": True, "createdAt": old},
                    {"_id": "s_new", "email": "s2@tmp", "isSession": True, "createdAt": future},
                ],
            )
        )
        # Schema rejects invalid insert; unique rejects duplicate email.
        ctx.assert_eq(srv.api(op("insertOne", col="users", document={"_id": "bad"}))[1].get("code"), "VALIDATION_FAILED")
        ctx.assert_eq(
            srv.api(op("insertOne", col="users", document={"_id": "dup", "email": "ada@example.com", "isSession": False, "createdAt": future}))[1].get("code"),
            "DUPLICATE_KEY",
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            ids = [d["_id"] for d in srv.api(op("find", col="users", sort={"_id": 1}))[1]["result"]["documents"]]
            if ids == ["s_new", "u1", "u2"]:
                break
            time.sleep(0.2)
        else:
            raise AssertionFailure(f"Expired session not auto-swept; got {ids}")
        srv.api({"action": "checkpoint"})
    # Verify post-restart persistence:
    ids_after = [d["_id"] for d in ctx.q("find", col="users", sort={"_id": 1})["documents"]]
    ctx.assert_eq(ids_after, ["s_new", "u1", "u2"])


@register(4, "scenario", [1, 15, 19], "E-commerce catalog with sparse/partial/compound/text/vector indexes vs unindexed oracle")
def t4_ecommerce_catalog_differential_oracle(ctx: TestContext) -> None:
    docs: List[Dict[str, Any]] = []
    cats = ["books", "games", "tea", "tools"]
    for i in range(60):
        d: Dict[str, Any] = {
            "_id": f"item{i:03d}",
            "cat": cats[i % len(cats)],
            "price": (i * 17) % 200 + 10,
            "title": "緑茶プレミアム" if i % 5 == 0 else f"Product {i} Widget",
            "featured": i % 3 == 0,
            "tags": ["sale", "new"] if i % 4 == 0 else (["eco"] if i % 4 == 1 else []),
            "emb": [1.0 if i % 2 == 0 else 0.0, 0.0 if i % 2 == 0 else 1.0, float(i % 5) * 0.1],
            "meta": {"brand": f"b{i % 7}"},
        }
        if i % 6 == 0:
            d["discount"] = None
        elif i % 3 != 0:
            d["discount"] = i % 30
        docs.append(d)
    ctx.q("insertMany", col="cat_raw", documents=docs)
    ctx.q("insertMany", col="cat_idx", documents=docs)
    ctx.q("createIndex", col="cat_idx", key={"discount": 1}, sparse=True)
    ctx.q("createIndex", col="cat_idx", key={"price": 1}, partialFilterExpression={"featured": True})
    ctx.q("createIndex", col="cat_idx", key={"cat": 1, "price": -1})
    ctx.q("createIndex", col="cat_idx", key={"tags": 1})
    ctx.q("createIndex", col="cat_idx", key={"title": "text"})
    ctx.q("createVectorIndex", col="cat_idx", name="v_emb", path="emb", dimensions=3, metric="cosine")
    ctx.q("checkpoint", col=None)

    find_queries = [
        {"sort": {"discount": 1}},
        {"filter": {"discount": None}, "sort": {"_id": 1}},
        {"filter": {"discount": {"$exists": False}}, "sort": {"_id": 1}},
        {"filter": {"featured": True, "price": {"$gte": 50}}, "sort": {"price": 1, "_id": 1}},
        {"filter": {"cat": "books"}, "sort": {"price": -1, "_id": 1}, "limit": 5},
        {"filter": {"tags": "sale"}, "sort": {"_id": 1}},
        {"filter": {"tags": ["sale", "new"]}, "sort": {"_id": 1}},
        {"filter": {"cat": "tea"}, "sort": {"price": -1}, "projection": {"_id": 0, "cat": 1}},
    ]
    for idx_q, qs in enumerate(find_queries):
        raw_docs = ctx.q("find", col="cat_raw", **qs)["documents"]
        idx_docs = ctx.q("find", col="cat_idx", **qs)["documents"]
        if idx_q in (0, 7):
            ctx.assert_eq(canonical_doc_list(idx_docs), canonical_doc_list(raw_docs), f"oracle mismatch on {qs}")
        else:
            ctx.assert_eq(idx_docs, raw_docs, f"oracle mismatch on {qs}")

    pipe = [
        {"$match": {"featured": True}},
        {"$sort": {"price": -1, "_id": 1}},
        {"$limit": 10},
        {"$facet": {"top": [{"$limit": 3}], "cnt": [{"$count": "n"}]}},
    ]
    ctx.assert_eq(
        ctx.q("aggregate", col="cat_idx", pipeline=pipe)["documents"],
        ctx.q("aggregate", col="cat_raw", pipeline=pipe)["documents"],
    )
    jp_hits = ctx.q("find", col="cat_idx", filter={"$text": {"$search": "緑茶"}})["documents"]
    ctx.assert_eq(len(jp_hits), 12)
    vec_hits = ctx.q("vectorSearch", col="cat_idx", index="v_emb", queryVector=[1.0, 0.0, 0.0], limit=3)["documents"]
    ctx.assert_eq(len(vec_hits), 3)


@register(4, "scenario", [16], "Event-sourced audit stream: 150-doc insertMany + interleaved writes via watch & SSE")
def t4_event_sourced_audit_stream_watch_sse(ctx: TestContext) -> None:
    with ctx.server(name="evt_srv") as srv:
        srv.api(op("insertMany", col="inv", documents=[{"_id": f"sku{i:03d}", "qty": 10} for i in range(150)]))
        srv.api(op("updateOne", col="inv", filter={"_id": "sku005"}, update={"$inc": {"qty": 5}}))
        srv.api(op("deleteOne", col="inv", filter={"_id": "sku010"}))
        # Paginate via RPC watch(resumeToken):
        rpc_events: List[Tuple[str, str, Optional[int]]] = []
        kw: Dict[str, Any] = {"sinceLsn": 0, "limit": 40}
        for _ in range(10):
            res = srv.api({"action": "watch", **kw})[1]["result"]
            if not res["events"]:
                break
            for ev in res["events"]:
                qty = ev.get("fullDocument", {}).get("qty") if isinstance(ev.get("fullDocument"), dict) else None
                rpc_events.append((ev["operationType"], ev["documentKey"], qty))
            kw = {"resumeToken": res["resumeToken"], "limit": 40}
        # Paginate via SSE GET /changes(Last-Event-ID):
        sse_events: List[Tuple[str, str, Optional[int]]] = []
        hdrs: Dict[str, str] = {}
        qs = "?since=0&limit=40"
        for _ in range(10):
            st, body = srv.get(f"/changes{qs}", headers=hdrs)
            ctx.assert_eq(st, 200)
            batch = [e for e in parse_sse_events(body) if e["event"] in ("upsert", "delete", "drop")]
            if not batch:
                break
            for e in batch:
                ev = json.loads(e["data"])
                qty = ev.get("fullDocument", {}).get("qty") if isinstance(ev.get("fullDocument"), dict) else None
                sse_events.append((ev["operationType"], ev["documentKey"], qty))
            hdrs = {"Last-Event-ID": batch[-1]["id"]}
            qs = "?limit=40"
        ctx.assert_eq(len(rpc_events), 152)
        ctx.assert_eq(sse_events, rpc_events, "SSE stream diverged from RPC watch stream")
        # Materialized state check:
        final_cnt = srv.api(op("count", col="inv"))[1]["result"]["count"]
        ctx.assert_eq(final_cnt, 149)
        ctx.assert_eq(srv.api(op("findOne", col="inv", filter={"_id": "sku005"}))[1]["result"]["document"]["qty"], 15)


@register(4, "scenario", [2, 4, 6], "Primary->Replica failover, promote, hot backup, and PITR disaster recovery drill")
def t4_primary_replica_failover_promote_and_pitr(ctx: TestContext) -> None:
    pdb, rdb = ctx.root / "dr_prim", ctx.root / "dr_repl"
    bk = ctx.root / "dr_backup"
    restored = ctx.root / "dr_restored"
    with ctx.server(db=pdb, backup_dir=ctx.root, name="dr_prim") as prim, ctx.server(db=rdb, replica_of=prim.base_url, name="dr_repl") as repl:
        prim.api(op("insertMany", col="orders", documents=[{"_id": "o1", "amt": 100}, {"_id": "o2", "amt": 200}]))
        prim.api({"action": "checkpoint"})
        safe_lsn = prim.api(op("insertOne", col="orders", document={"_id": "o3", "amt": 300}))[1]["result"]["lsn"]
        prim.api({"action": "checkpoint"})
        ctx.assert_eq(prim.api({"action": "backup", "destDir": str(bk)})[0], 200)
        verify_backup_manifest(bk)
        # Wait for replica to sync pre-drop snapshot.
        deadline = time.monotonic() + 7.0
        while time.monotonic() < deadline:
            if repl.api({"action": "stats"})[1]["result"]["lastLsn"] == safe_lsn:
                break
            time.sleep(0.15)
        else:
            raise AssertionFailure("Replica failed pre-drop sync")
        pre_drop_orders = repl.api(op("find", col="orders", sort={"_id": 1}))[1]["result"]["documents"]
        ctx.assert_eq([d["_id"] for d in pre_drop_orders], ["o1", "o2", "o3"])
        # Accidental drop on primary:
        prim.api(op("dropCollection", col="orders"))
        # Wait for drop propagation, verify read-only guard, promote replica, continue accepting writes.
        deadline = time.monotonic() + 7.0
        while time.monotonic() < deadline:
            if repl.api(op("count", col="orders"))[1]["result"]["count"] == 0:
                break
            time.sleep(0.15)
        ctx.assert_eq(repl.api(op("insertOne", col="orders", document={"_id": "x"}))[0], 403)
        ctx.assert_eq(repl.api({"action": "replPromote"})[0], 200)
        ctx.assert_eq(repl.api(op("insertOne", col="orders", document={"_id": "o4", "amt": 400}))[0], 200)
        ctx.assert_eq(repl.api({"action": "checkpoint"})[0], 200)
    # Restore pre-drop orders via PITR from primary's full WAL history to safe_lsn.
    ctx.run_cli("pitr", "--data", pdb, "--dest", restored, "--lsn", str(safe_lsn), allow_codes=(0,))
    got_orders = ctx.q("find", col="orders", sort={"_id": 1}, db=restored)["documents"]
    ctx.assert_eq(got_orders, pre_drop_orders)


@register(4, "scenario", [9, 12, 20], "CGI multi-process workflow: Studio, RBAC, concurrent tx, cursor, checkpoint, export")
def t4_cgi_multiprocess_concurrent_workflow(ctx: TestContext) -> None:
    st, _, html = ctx.cgi_call(method="GET", accept="text/html")
    ctx.assert_eq(st, 200)
    ctx.assert_in("BlooDB Studio", html.decode("utf-8"))
    # P1 #12: CGI refuses setupAuth and unauth writes; initialize auth via CLI first
    st_sa, _, _ = ctx.cgi_call(payload={"action": "setupAuth", "username": "admin", "password": "strongpassword"})
    ctx.assert_eq(st_sa, 403)
    st_uw, _, _ = ctx.cgi_call(payload=op("insertOne", col="wallets", document={"_id": "anon"}))
    ctx.assert_eq(st_uw, 403)
    tok = ctx.q("setupAuth", col=None, username="admin", password="strongpassword")["token"]
    st, _, _ = ctx.cgi_call(
        payload=op("insertMany", col="wallets", documents=[{"_id": f"w{i}", "bal": 500} for i in range(4)]),
        api_key=tok,
    )
    ctx.assert_eq(st, 200)
    # Verify true Snapshot Isolation on uncheckpointed CGI WAL replay (bal==500, not 501),
    # then fail-fast 409 TX_CONFLICT after checkpoint truncates WAL undo history.
    st, _, b = ctx.cgi_call(payload={"action": "beginTransaction", "ttlMs": 10000}, api_key=tok)
    ctx.assert_eq(st, 200)
    stale_tx = json.loads(b)["result"]["txId"]
    ctx.cgi_call(payload=op("updateOne", col="wallets", filter={"_id": "w0"}, update={"$inc": {"bal": 1}}), api_key=tok)
    st, _, sr = ctx.cgi_call(payload=op("findOne", col="wallets", txId=stale_tx, filter={"_id": "w0"}), api_key=tok)
    ctx.assert_eq(st, 200)
    ctx.assert_eq(json.loads(sr)["result"]["document"]["bal"], 500)
    st_cp, _, _ = ctx.cgi_call(payload={"action": "checkpoint"}, api_key=tok)
    ctx.assert_eq(st_cp, 200)
    st2, _, sr2 = ctx.cgi_call(payload=op("findOne", col="wallets", txId=stale_tx, filter={"_id": "w0"}), api_key=tok)
    ctx.assert_eq((st2, json.loads(sr2).get("code")), (409, "TX_CONFLICT"))
    ctx.cgi_call(payload={"action": "abortTransaction", "txId": stale_tx}, api_key=tok)
    # Undo +1 test tweak so sum is 2000 again.
    ctx.cgi_call(payload=op("updateOne", col="wallets", filter={"_id": "w0"}, update={"$inc": {"bal": -1}}), api_key=tok)

    def worker(wid: int) -> None:
        rng = random.Random(4000 + wid)
        for step in range(4):
            src = f"w{rng.randrange(4)}"
            dst = f"w{(int(src[1]) + rng.randint(1, 3)) % 4}"
            amt = rng.randint(1, 20)
            s, _, out = ctx.cgi_call(
                payload={
                    "action": "transaction",
                    "ops": [
                        op("updateOne", col="wallets", filter={"_id": src}, update={"$inc": {"bal": -amt}}),
                        op("updateOne", col="wallets", filter={"_id": dst}, update={"$inc": {"bal": amt}}),
                        op("insertOne", col="audit", document={"wid": wid, "step": step, "amt": amt}),
                    ],
                },
                api_key=tok,
            )
            ctx.assert_eq(s, 200, f"CGI atomic tx failed: {out!r}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(worker, range(6)))

    st, _, out = ctx.cgi_call(payload=op("find", col="wallets", sort={"_id": 1}, batchSize=2), api_key=tok)
    ctx.assert_eq(st, 200)
    p1 = json.loads(out)["result"]
    ctx.assert_eq(p1["hasMore"], True)
    st, _, out2 = ctx.cgi_call(payload={"action": "getMore", "cursorId": p1["cursorId"], "batchSize": 5}, api_key=tok)
    ctx.assert_eq(st, 200)
    wallets = p1["documents"] + json.loads(out2)["result"]["documents"]
    ctx.assert_eq(sum(w["bal"] for w in wallets), 2000)
    st, _, _ = ctx.cgi_call(payload={"action": "checkpoint"}, api_key=tok)
    ctx.assert_eq(st, 200)
    st, _, cnt = ctx.cgi_call(payload=op("count", col="audit"), api_key=tok)
    ctx.assert_eq((st, json.loads(cnt)["result"]["count"]), (200, 24))


# ---------------------------------------------------------------------------
# v0.1.2 additional review P0 regression tests (P0-1 .. P0-4)
# ---------------------------------------------------------------------------

def _e2e_bson_encode_val(k: str, v: Any) -> bytes:
    kb = k.encode("utf-8") + b"\x00"
    if isinstance(v, bool):
        return b"\x08" + kb + (b"\x01" if v else b"\x00")
    if isinstance(v, int):
        if -2147483648 <= v <= 2147483647:
            return b"\x10" + kb + struct.pack("<i", v)
        return b"\x12" + kb + struct.pack("<q", v)
    if isinstance(v, float):
        return b"\x01" + kb + struct.pack("<d", v)
    if isinstance(v, str):
        sb = v.encode("utf-8") + b"\x00"
        return b"\x02" + kb + struct.pack("<i", len(sb)) + sb
    if v is None:
        return b"\x0a" + kb
    if isinstance(v, dict):
        return b"\x03" + kb + _e2e_bson_encode(v)
    if isinstance(v, list):
        return b"\x04" + kb + _e2e_bson_encode({str(i): x for i, x in enumerate(v)})
    raise TypeError(f"Unsupported BSON value: {type(v)}")


def _e2e_bson_encode(doc: Dict[str, Any]) -> bytes:
    body = b"".join(_e2e_bson_encode_val(k, v) for k, v in doc.items()) + b"\x00"
    return struct.pack("<i", len(body) + 4) + body


def _e2e_bson_decode(buf: bytes, off: int = 0) -> Tuple[Dict[str, Any], int]:
    total = struct.unpack_from("<i", buf, off)[0]
    end = off + total
    pos = off + 4
    out: Dict[str, Any] = {}
    while pos < end - 1:
        t = buf[pos]
        pos += 1
        nul = buf.index(b"\x00", pos)
        key = buf[pos:nul].decode("utf-8")
        pos = nul + 1
        if t == 0x01:
            out[key] = struct.unpack_from("<d", buf, pos)[0]
            pos += 8
        elif t == 0x02:
            slen = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
            out[key] = buf[pos:pos + slen - 1].decode("utf-8")
            pos += slen
        elif t == 0x03:
            val, pos = _e2e_bson_decode(buf, pos)
            out[key] = val
        elif t == 0x04:
            val, pos = _e2e_bson_decode(buf, pos)
            out[key] = [val[k] for k in sorted(val, key=int)]
        elif t == 0x08:
            out[key] = buf[pos] != 0
            pos += 1
        elif t == 0x0a:
            out[key] = None
        elif t == 0x10:
            out[key] = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
        elif t == 0x12:
            out[key] = struct.unpack_from("<q", buf, pos)[0]
            pos += 8
        else:
            raise ValueError(f"Unsupported BSON type {t:#x}")
    return out, end


def _e2e_op_msg_send(sock: socket.socket, req_id: int, bson_body: bytes) -> Dict[str, Any]:
    payload = struct.pack("<I", 0) + b"\x00" + bson_body
    pkt = struct.pack("<iiii", 16 + len(payload), req_id, 0, 2013) + payload
    sock.sendall(pkt)

    def recv_exact(n: int) -> bytes:
        chunks: List[bytes] = []
        got = 0
        while got < n:
            c = sock.recv(n - got)
            if not c:
                raise EOFError("Wire socket closed early")
            chunks.append(c)
            got += len(c)
        return b"".join(chunks)

    hdr = recv_exact(16)
    msg_len, _rid, _rto, opcode = struct.unpack("<iiii", hdr)
    rest = recv_exact(msg_len - 16)
    if opcode != 2013:
        raise AssertionFailure(f"Expected OP_MSG reply 2013, got {opcode}")
    doc, _ = _e2e_bson_decode(rest, 5)
    return doc


def _e2e_nest_obj(wrappers: int, leaf: Any) -> Dict[str, Any]:
    cur: Any = leaf
    for _ in range(wrappers):
        cur = {"a": cur}
    return cur


class _MongoServerHandle:
    def __init__(self, ctx: TestContext, db_dir: Path) -> None:
        self.ctx = ctx
        self.db_dir = db_dir
        self.http_port = free_port()
        self.mongo_port = free_port()
        self.base_url = f"http://127.0.0.1:{self.http_port}"
        self.log_path = ctx.root / f"mongo_srv_{self.http_port}.log"
        self.proc: Optional[subprocess.Popen[str]] = None
        self._lf: Optional[Any] = None

    def __enter__(self) -> "_MongoServerHandle":
        self._lf = open(self.log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [
                str(self.ctx.binary), "serve",
                "--host", "127.0.0.1",
                "--port", str(self.http_port),
                "--mongo-port", str(self.mongo_port),
                "--data", str(self.db_dir),
            ],
            stdout=self._lf, stderr=subprocess.STDOUT, text=True,
            env=self.ctx.env, cwd=self.ctx.root,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionFailure(f"Server exited early rc={self.proc.returncode}")
            try:
                with urllib.request.urlopen(self.base_url + "/health", timeout=1.0) as r:
                    if r.status == 200:
                        return self
            except Exception:
                pass
            time.sleep(0.05)
        raise AssertionFailure("Mongo+HTTP server failed to start")

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5.0)
        if self._lf is not None:
            self._lf.close()

    def api(self, payload: Dict[str, Any], timeout: float = 30.0) -> Tuple[int, Dict[str, Any]]:
        req = urllib.request.Request(
            self.base_url + "/api",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return int(r.status), json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return int(e.code), json.loads(e.read().decode("utf-8"))


@register(2, "p0_storage", [1, 2], "P0-1: Depth-62, 62-path $set, NUL key, and >64 MiB updateMany fail cleanly without corrupting DB")
def t2_p0_1_write_read_parity(ctx: TestContext) -> None:
    db = ctx.root / "p01_db"
    with ctx.server(db=db) as srv:
        ok_doc = _e2e_nest_obj(61, {})
        ok_doc["_id"] = "ok61"
        st, body = srv.api({"action": "insertOne", "collection": "c", "document": ok_doc})
        ctx.assert_eq((st, body["ok"]), (200, True))

        for bad_leaf in ({}, []):
            bad_doc = _e2e_nest_obj(62, bad_leaf)
            bad_doc["_id"] = "bad62"
            st, body = srv.api({"action": "insertOne", "collection": "c", "document": bad_doc})
            ctx.assert_eq((st, body.get("code")), (400, "VALIDATION_FAILED"))

        st, _ = srv.api({"action": "insertOne", "collection": "c", "document": {"_id": "dot1"}})
        ctx.assert_eq(st, 200)
        dot62 = ".".join(["a"] * 62)
        st, body = srv.api({"action": "updateOne", "collection": "c", "filter": {"_id": "dot1"}, "update": {"$set": {dot62: {}}}})
        ctx.assert_eq((st, body.get("code")), (400, "VALIDATION_FAILED"))

        st, body = srv.api({"action": "insertOne", "collection": "c", "document": {"_id": "nul1", "a\x00b": 1}})
        ctx.assert_eq((st, body.get("code")), (400, "VALIDATION_FAILED"))

        # Insert 5 docs individually, then updateMany with 15 MB compressible strings (>75 MiB uncompressed in 1 WAL frame)
        st, _ = srv.api({"action": "insertMany", "collection": "big", "documents": [{"_id": f"b{i}", "v": ""} for i in range(5)]})
        ctx.assert_eq(st, 200)
        big_str = "a" * 15_000_000
        st, body = srv.api(
            {"action": "updateMany", "collection": "big", "filter": {}, "update": {"$set": {"v": big_str}}},
            timeout=60.0,
        )
        ctx.assert_eq((st, body.get("code")), (400, "VALIDATION_FAILED"))

    # Cold reopen + PITR succeed cleanly with all previously committed docs intact
    with ctx.server(db=db) as srv2:
        st, c1 = srv2.api({"action": "count", "collection": "c"})
        ctx.assert_eq((st, c1["result"]["count"]), (200, 2))
        st, c2 = srv2.api({"action": "count", "collection": "big"})
        ctx.assert_eq((st, c2["result"]["count"]), (200, 5))
    pitr_dest = ctx.root / "p01_pitr"
    ctx.run_cli("pitr", "--data", db, "--dest", pitr_dest, allow_codes=(0,))
    st_pitr = json.loads(ctx.run_cli("stats", "--data", pitr_dest, allow_codes=(0,)).stdout)["result"]
    ctx.assert_eq(st_pitr["totalDocuments"], 7)


@register(2, "p0_query", [12, 15], "P0-2: $expr.$in, strict filter/key checks, updateMany replacement ban, and multikey negation")
def t2_p0_2_strict_filter_and_negation(ctx: TestContext) -> None:
    db = ctx.root / "p02_db"
    with _MongoServerHandle(ctx, db) as srv:
        st, _ = srv.api({
            "action": "insertMany",
            "collection": "items",
            "documents": [{"_id": f"i{i}", "st": "old" if i == 0 else "new", "v": i} for i in range(5)],
        })
        ctx.assert_eq(st, 200)

        # $expr.$in deletes only 1 doc
        st, r = srv.api({"action": "deleteMany", "collection": "items", "filter": {"$expr": {"$in": ["$st", ["old"]]}}})
        ctx.assert_eq((st, r["result"]["deletedCount"]), (200, 1))

        # Unknown $expr operator rejected
        st, r = srv.api({"action": "deleteMany", "collection": "items", "filter": {"$expr": {"$bogusOp": ["$st", "new"]}}})
        ctx.assert_eq((st, r.get("code")), (400, "INVALID_QUERY"))

        # Missing / null / typo filter rejected
        for bad in (
            {"action": "deleteMany", "collection": "items"},
            {"action": "deleteMany", "collection": "items", "filter": None},
            {"action": "deleteMany", "collection": "items", "fitler": {"_id": "i1"}},
            {"action": "updateMany", "collection": "items", "filter": {}, "update": {"v": 99}},
        ):
            st, r = srv.api(bad)
            ctx.assert_eq((st, r.get("code")), (400, "INVALID_QUERY"), f"Expected rejection for {bad}")

        # Empty REST POST body to /db/items/deleteMany rejected
        req = urllib.request.Request(srv.base_url + "/db/items/deleteMany", data=b"", method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                rest_st, rest_body = int(resp.status), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            rest_st, rest_body = int(e.code), json.loads(e.read().decode("utf-8"))
        ctx.assert_eq((rest_st, rest_body.get("code")), (400, "INVALID_QUERY"))

        # Wire missing q and multi:true replacement rejected
        with socket.create_connection(("127.0.0.1", srv.mongo_port), timeout=5.0) as sock:
            rd = _e2e_op_msg_send(sock, 1, _e2e_bson_encode({"delete": "items", "deletes": [{"limit": 0}]}))
            ctx.assert_eq(rd.get("ok"), 0.0)
            ru = _e2e_op_msg_send(sock, 2, _e2e_bson_encode({"update": "items", "updates": [{"q": {}, "u": {"v": 99}, "multi": True}]}))
            ctx.assert_eq(len(ru.get("writeErrors", [])), 1)

        # All 4 remaining docs survived
        st, rc = srv.api({"action": "count", "collection": "items"})
        ctx.assert_eq((st, rc["result"]["count"]), (200, 4))

        # Subdocument-array negation preserves doc containing "keep"
        st, _ = srv.api({
            "action": "insertMany",
            "collection": "td",
            "documents": [
                {"_id": 1, "tags": [{"n": "keep"}, {"n": "other"}]},
                {"_id": 2, "tags": [{"n": "drop"}]},
                {"_id": 3, "tags": []},
            ],
        })
        ctx.assert_eq(st, 200)
        for filt in (
            {"tags.n": {"$ne": "keep"}},
            {"tags.n": {"$nin": ["keep"]}},
            {"tags.n": {"$not": {"$eq": "keep"}}},
        ):
            st, rf = srv.api({"action": "find", "collection": "td", "filter": filt, "sort": {"_id": 1}})
            ctx.assert_eq((st, [d["_id"] for d in rf["result"]["documents"]]), (200, [2, 3]))
        st, rdel = srv.api({"action": "deleteMany", "collection": "td", "filter": {"tags.n": {"$ne": "keep"}}})
        ctx.assert_eq((st, rdel["result"]["deletedCount"]), (200, 2))


@register(3, "p0_limits", [12, 15], "P0-3: Server stays alive without exit 101 on heavy queries, streaming changes, and crafted inputs")
def t3_p0_3_no_budget_abort(ctx: TestContext) -> None:
    db = ctx.root / "p03_db"
    with _MongoServerHandle(ctx, db) as srv:
        # Insert 40,500 docs in batches of 5,000 (covers distinct 5500+, regex 10500+, sort 40500, self-$lookup 40500)
        total = 40_500
        for start in range(0, total, 5_000):
            end = min(start + 5_000, total)
            batch = [{"_id": i, "u": f"v{i}", "r": f"item-{i}-tok", "s": (i * 7919) % 100003} for i in range(start, end)]
            st, r = srv.api({"action": "insertMany", "collection": "big", "documents": batch}, timeout=60.0)
            ctx.assert_eq((st, r["ok"]), (200, True))
        # Also create >250 KiB WAL archive via checkpoint
        st, r = srv.api({"action": "checkpoint"}, timeout=60.0)
        ctx.assert_eq((st, r["ok"]), (200, True))
        arch_bytes = sum(p.stat().st_size for p in (db / "wal_archive").glob("*.wal"))
        ctx.assert_true(arch_bytes > 250_000, f"Expected >250KB archive, got {arch_bytes}")

        # 1. distinct over 40,500 unique values
        st, r = srv.api({"action": "distinct", "collection": "big", "field": "u"}, timeout=60.0)
        ctx.assert_eq((st, len(r["result"]["values"])), (200, total))

        # 2. $regex count over 40,500 docs
        st, r = srv.api({"action": "count", "collection": "big", "filter": {"r": {"$regex": "item-[0-9]+-tok"}}}, timeout=60.0)
        ctx.assert_eq((st, r["result"]["count"]), (200, total))

        # 3. Unindexed sort + limit: 10 over 40,500 docs
        st, r = srv.api({"action": "find", "collection": "big", "sort": {"s": 1}, "limit": 10}, timeout=60.0)
        ctx.assert_eq((st, len(r["result"]["documents"])), (200, 10))

        # 4. Self-$lookup 1-to-1 + $limit: 5 over 40,500 docs
        st, r = srv.api({
            "action": "aggregate",
            "collection": "big",
            "pipeline": [
                {"$lookup": {"from": "big", "localField": "_id", "foreignField": "_id", "as": "self"}},
                {"$limit": 5},
            ],
        }, timeout=90.0)
        ctx.assert_eq((st, len(r["result"]["documents"])), (200, 5))

        # 5. GET /changes?sinceLsn=1&limit=1 and watch over >250KB archive
        with urllib.request.urlopen(srv.base_url + "/changes?sinceLsn=1&limit=1", timeout=30.0) as resp:
            ch_body = resp.read().decode("utf-8")
            ch_status = resp.status
        ch_evs = [e for e in parse_sse_events(ch_body) if e["event"] == "upsert"]
        ctx.assert_eq((ch_status, len(ch_evs)), (200, 1))
        st, wr = srv.api({"action": "watch", "sinceLsn": 0, "limit": 5}, timeout=30.0)
        ctx.assert_eq((st, len(wr["result"]["events"])), (200, 5))

        # 6. $push.$slice i64::MIN, x.20000000, Cartesian $lookup cap, crafted Wire Decimal128
        st, _ = srv.api({"action": "insertOne", "collection": "arr", "document": {"_id": "a1", "x": [1]}})
        ctx.assert_eq(st, 200)
        st, r = srv.api({"action": "updateOne", "collection": "arr", "filter": {"_id": "a1"}, "update": {"$push": {"x": {"$each": [2], "$slice": -9223372036854775808}}}})
        ctx.assert_eq((st, r.get("code")), (400, "INVALID_QUERY"))
        st, r = srv.api({"action": "updateOne", "collection": "arr", "filter": {"_id": "a1"}, "update": {"$set": {"x.20000000": 1}}})
        ctx.assert_eq((st, r.get("code")), (400, "INVALID_QUERY"))

        # Cartesian self-$lookup exceeding MAX_PIPELINE_DOCS (1000 x 1000 = 1,000,000 > 500,000)
        st, _ = srv.api({"action": "insertMany", "collection": "cart", "documents": [{"_id": i, "k": 1} for i in range(1_000)]})
        ctx.assert_eq(st, 200)
        st, r = srv.api({
            "action": "aggregate",
            "collection": "cart",
            "pipeline": [{"$lookup": {"from": "cart", "localField": "k", "foreignField": "k", "as": "m"}}, {"$unwind": "$m"}],
        }, timeout=60.0)
        ctx.assert_eq((st, r.get("code")), (400, "INVALID_QUERY"))

        # Crafted BSON Decimal128 with tag 0xBDB10001 and scale 2,000,000,000 over Mongo Wire
        dec_body = b"\x13d\x00" + struct.pack("<QiI", 42, 2_000_000_000, 0xBDB10001) + b"\x00"
        dec_bson = struct.pack("<i", len(dec_body) + 4) + dec_body
        with socket.create_connection(("127.0.0.1", srv.mongo_port), timeout=5.0) as sock:
            rd = _e2e_op_msg_send(sock, 1, dec_bson)
            ctx.assert_eq(rd.get("ok"), 0.0)

        # Server still alive & healthy
        ctx.assert_true(srv.proc is not None and srv.proc.poll() is None, "Server process terminated unexpectedly")
        with urllib.request.urlopen(srv.base_url + "/health", timeout=5.0) as resp:
            ctx.assert_eq((resp.status, json.loads(resp.read().decode("utf-8")).get("ok")), (200, True))


@register(2, "p0_recovery", [1, 3], "P0-4: Leftover .blood-tmp-* files and duplicate gen=1 archives recover cleanly and clean up")
def t2_p0_4_first_checkpoint_recovery(ctx: TestContext) -> None:
    db = ctx.root / "p04_db"
    with ctx.server(db=db) as srv:
        for i in range(30):
            st, r = srv.api({"action": "insertOne", "collection": "users", "document": {"_id": f"u{i}", "v": i}})
            ctx.assert_eq((st, r["ok"]), (200, True))

    wal_bytes = (db / "wal.log").read_bytes()
    # Parse BW4L frames (hdr=68B, plen at off+28) to slice valid 20-frame prefix
    off = 0
    end20 = 0
    cnt = 0
    while off < len(wal_bytes):
        plen = struct.unpack_from("<I", wal_bytes, off + 28)[0]
        off += 68 + plen
        cnt += 1
        if cnt == 20:
            end20 = off
    ctx.assert_eq(cnt, 30)
    (db / "pages").mkdir(exist_ok=True)
    (db / "wal_archive").mkdir(exist_ok=True)
    t_pages = db / "pages" / ".users.000000000001.pages.blood-tmp-99999-0"
    t_arch = db / "wal_archive" / ".seg_000000000001_000000000030.wal.blood-tmp-99999-1"
    t_snap = db / ".snapshot.bdb.blood-tmp-99999-2"
    t_pages.write_bytes(b"tmp")
    t_arch.write_bytes(b"tmp")
    t_snap.write_bytes(b"tmp")
    (db / "wal_archive" / "seg_000000000001_000000000020.wal").write_bytes(wal_bytes[:end20])
    (db / "wal_archive" / "seg_000000000001_000000000030.wal").write_bytes(wal_bytes)

    with ctx.server(db=db) as srv2:
        st, rc = srv2.api({"action": "count", "collection": "users"})
        ctx.assert_eq((st, rc["result"]["count"]), (200, 30))
        st, ri = srv2.api({"action": "insertOne", "collection": "users", "document": {"_id": "u30", "v": 30}})
        ctx.assert_eq((st, ri["ok"]), (200, True))
        ctx.assert_true(not t_pages.exists() and not t_arch.exists() and not t_snap.exists(), "Stale .blood-tmp-* files must be deleted")
        st, cp = srv2.api({"action": "checkpoint"})
        ctx.assert_eq((st, cp["result"]["checkpointGen"]), (200, 1))
        st, rc2 = srv2.api({"action": "count", "collection": "users"})
        ctx.assert_eq((st, rc2["result"]["count"]), (200, 31))


def _e2e_op_query_send(sock: socket.socket, req_id: int, ns: str, query_doc: Dict[str, Any]) -> Dict[str, Any]:
    body = _e2e_bson_encode(query_doc)
    payload = struct.pack("<i", 0) + ns.encode("utf-8") + b"\x00" + struct.pack("<ii", 0, -1) + body
    pkt = struct.pack("<iiii", 16 + len(payload), req_id, 0, 2004) + payload
    sock.sendall(pkt)

    def recv_exact(n: int) -> bytes:
        chunks: List[bytes] = []
        got = 0
        while got < n:
            c = sock.recv(n - got)
            if not c:
                raise EOFError("Wire socket closed early")
            chunks.append(c)
            got += len(c)
        return b"".join(chunks)

    hdr = recv_exact(16)
    msg_len, _rid, _rto, opcode = struct.unpack("<iiii", hdr)
    rest = recv_exact(msg_len - 16)
    if opcode != 1:
        raise AssertionFailure(f"Expected OP_REPLY 1, got {opcode}")
    doc, _ = _e2e_bson_decode(rest, 20)
    return doc


@register(2, "p0_2a_query", [12, 15], "P0-2A: Standalone $options, empty $and/$or/$nor rejected; $all: [] matches 0 docs")
def t2_p0_2a_filter_edge_cases(ctx: TestContext) -> None:
    db = ctx.root / "p02a_db"
    with _MongoServerHandle(ctx, db) as srv:
        st, _ = srv.api({
            "action": "insertMany",
            "collection": "items",
            "documents": [
                {"_id": 1, "x": [1, 2]},
                {"_id": 2, "x": []},
                {"_id": 3, "x": "abc"},
                {"_id": 4},
            ],
        })
        ctx.assert_eq(st, 200)

        for bf in ({"x": {"$options": "i"}}, {"$and": []}, {"$or": []}, {"$nor": []}, {"x": {"$not": {}}}):
            for req in (
                {"action": "deleteMany", "collection": "items", "filter": bf},
                {"action": "updateMany", "collection": "items", "filter": bf, "update": {"$set": {"bad": True}}},
                {"action": "find", "collection": "items", "filter": bf},
                {"action": "count", "collection": "items", "filter": bf},
                {"action": "aggregate", "collection": "items", "pipeline": [{"$match": bf}]},
            ):
                st, body = srv.api(req)
                ctx.assert_eq((st, body.get("code")), (400, "INVALID_QUERY"), f"Expected INVALID_QUERY for {req}")

            with socket.create_connection(("127.0.0.1", srv.mongo_port), timeout=5.0) as sock:
                rd = _e2e_op_msg_send(sock, 1, _e2e_bson_encode({"delete": "items", "deletes": [{"q": bf, "limit": 0}]}))
                ctx.assert_eq((rd.get("ok"), rd.get("codeName")), (0.0, "INVALID_QUERY"))
                ru = _e2e_op_msg_send(sock, 2, _e2e_bson_encode({"update": "items", "updates": [{"q": bf, "u": {"$set": {"bad": True}}, "multi": True}]}))
                ctx.assert_eq(len(ru.get("writeErrors", [])), 1)
                ctx.assert_eq(ru["writeErrors"][0].get("codeName"), "INVALID_QUERY")

        # Empty $all matches/updates/deletes 0 documents
        st, rf = srv.api({"action": "find", "collection": "items", "filter": {"x": {"$all": []}}})
        ctx.assert_eq((st, rf["result"]["documents"]), (200, []))
        st, ru = srv.api({"action": "updateMany", "collection": "items", "filter": {"x": {"$all": []}}, "update": {"$set": {"hit": True}}})
        ctx.assert_eq((st, ru["result"]["matchedCount"]), (200, 0))
        st, rd = srv.api({"action": "deleteMany", "collection": "items", "filter": {"x": {"$all": []}}})
        ctx.assert_eq((st, rd["result"]["deletedCount"]), (200, 0))

        st, cp = srv.api({"action": "checkpoint"})
        ctx.assert_eq((st, cp["ok"]), (200, True))

    with _MongoServerHandle(ctx, db) as srv2:
        st, rc = srv2.api({"action": "count", "collection": "items"})
        ctx.assert_eq((st, rc["result"]["count"]), (200, 4))
        st, rb = srv2.api({"action": "find", "collection": "items", "filter": {"bad": True}})
        ctx.assert_eq((st, rb["result"]["documents"]), (200, []))


@register(2, "p0_2b_wire_db", [12, 15], "P0-2B: Mongo Wire isolates arbitrary DBs and rejects invalid DB/namespaces across OP_MSG and OP_QUERY")
def t2_p0_2b_wire_db_isolation(ctx: TestContext) -> None:
    db = ctx.root / "p02b_db"
    with _MongoServerHandle(ctx, db) as srv:
        with socket.create_connection(("127.0.0.1", srv.mongo_port), timeout=5.0) as sock:
            ri = _e2e_op_msg_send(sock, 1, _e2e_bson_encode({
                "insert": "items",
                "$db": "bloodb",
                "documents": [{"_id": 1, "v": "a"}, {"_id": 2, "v": "b"}],
            }))
            ctx.assert_eq((ri.get("ok"), ri.get("n")), (1.0, 2))

            # Cross-DB OP_MSG commands are isolated from bloodb.items
            for req_id, cmd in enumerate((
                {"delete": "items", "$db": "other", "deletes": [{"q": {"_id": 2}, "limit": 1}]},
                {"delete": "items", "$db": "admin", "deletes": [{"q": {"_id": 2}, "limit": 1}]},
                {"update": "items", "$db": "other", "updates": [{"q": {"_id": 2}, "u": {"$set": {"v": "x"}}}]},
                {"find": "items", "$db": "other", "filter": {}},
                {"drop": "items", "$db": "other"},
                {"listCollections": 1, "$db": "other"},
            ), start=2):
                resp = _e2e_op_msg_send(sock, req_id, _e2e_bson_encode(cmd))
                ctx.assert_eq(resp.get("ok"), 1.0, f"cmd={cmd}")

            # Insert into other.items and verify isolation via listCollections & find
            ro_ins = _e2e_op_msg_send(sock, 10, _e2e_bson_encode({
                "insert": "items",
                "$db": "other",
                "documents": [{"_id": 99, "v": "other_only"}],
            }))
            ctx.assert_eq((ro_ins.get("ok"), ro_ins.get("n")), (1.0, 1))
            ro_find = _e2e_op_msg_send(sock, 11, _e2e_bson_encode({"find": "items", "$db": "other", "filter": {}}))
            ctx.assert_eq(ro_find["cursor"]["ns"], "other.items")
            ctx.assert_eq([d["_id"] for d in ro_find["cursor"]["firstBatch"]], [99])

            # Invalid DB names fail closed with InvalidNamespace (code 73)
            for req_id, cmd in enumerate((
                {"delete": "items", "$db": "", "deletes": [{"q": {"_id": 2}, "limit": 1}]},
                {"find": "items", "$db": "a" * 64, "filter": {}},
                {"find": "items", "$db": "a.b", "filter": {}},
                {"find": "items", "$db": "a/b", "filter": {}},
                {"find": "items", "$db": "a\\b", "filter": {}},
                {"find": "items", "$db": "a b", "filter": {}},
                {"find": "items", "$db": "a$b", "filter": {}},
                {"delete": "items", "$db": 123, "deletes": [{"q": {"_id": 2}, "limit": 1}]},
            ), start=12):
                resp = _e2e_op_msg_send(sock, req_id, _e2e_bson_encode(cmd))
                ctx.assert_eq((resp.get("ok"), resp.get("code"), resp.get("codeName")), (0.0, 73, "InvalidNamespace"), f"cmd={cmd}")

            # Raw duplicate $db rejected
            dup_body = (
                _e2e_bson_encode_val("delete", "items")
                + _e2e_bson_encode_val("$db", "bloodb")
                + _e2e_bson_encode_val("$db", "other")
                + _e2e_bson_encode_val("deletes", [{"q": {"_id": 2}, "limit": 1}])
                + b"\x00"
            )
            dup_bson = struct.pack("<i", len(dup_body) + 4) + dup_body
            rdup = _e2e_op_msg_send(sock, 20, dup_bson)
            ctx.assert_eq((rdup.get("ok"), rdup.get("codeName")), (0.0, "InvalidNamespace"))

            # OP_QUERY cross-DB isolation (other.items sees only _id=99, never bloodb.items)
            roq_other = _e2e_op_query_send(sock, 29, "other.items", {})
            ctx.assert_eq(roq_other.get("_id"), 99)

            # OP_QUERY invalid DB/namespaces and $db mismatch rejected with 73 InvalidNamespace
            for req_id, (ns, qdoc) in enumerate((
                ("other.$cmd", {"find": "items", "$db": "bloodb", "filter": {}}),
                ("a.b.$cmd", {"find": "items", "filter": {}}),
                ("a$b.$cmd", {"find": "items", "filter": {}}),
                ("items", {}),
                (".items", {}),
                ("a$b.items", {}),
            ), start=30):
                roq = _e2e_op_query_send(sock, req_id, ns, qdoc)
                ctx.assert_eq((roq.get("ok"), roq.get("code"), roq.get("codeName")), (0.0, 73, "InvalidNamespace"), f"ns={ns}")

            # Admin handshake commands continue to succeed
            rh = _e2e_op_msg_send(sock, 40, _e2e_bson_encode({"hello": 1, "$db": "admin"}))
            ctx.assert_eq(rh.get("ok"), 1.0)
            rp = _e2e_op_query_send(sock, 41, "admin.$cmd", {"ping": 1})
            ctx.assert_eq(rp.get("ok"), 1.0)

            # bloodb.items still has both IDs 1 and 2
            rf = _e2e_op_msg_send(sock, 50, _e2e_bson_encode({"find": "items", "$db": "bloodb", "filter": {}, "sort": {"_id": 1}}))
            ctx.assert_eq([d["_id"] for d in rf["cursor"]["firstBatch"]], [1, 2])


def _e2e_nest_schema(wrappers: int, leaf: Any) -> Dict[str, Any]:
    cur: Any = leaf
    for _ in range(wrappers):
        cur = {"items": cur}
    return cur


@register(2, "p1_1_depth", [1, 2], "P1-1: Deep schema (>60) and partial index (>59) rejected; boundary depths checkpoint and PITR cleanly")
def t2_p1_1_metadata_depth_checkpoint_pitr(ctx: TestContext) -> None:
    db = ctx.root / "p11_db"
    with ctx.server(db=db) as srv:
        st, body = srv.api({"action": "createCollection", "collection": "sc_ok", "validator": _e2e_nest_schema(60, {})})
        ctx.assert_eq((st, body["ok"]), (200, True))
        st, body = srv.api({"action": "setSchema", "collection": "sc_ok_arr", "schema": _e2e_nest_schema(59, {"enum": []})})
        ctx.assert_eq((st, body["ok"]), (200, True))
        for action, field in (("createCollection", "validator"), ("setSchema", "schema")):
            st, body = srv.api({"action": action, "collection": "sc_bad", field: _e2e_nest_schema(61, {})})
            ctx.assert_eq((st, body.get("code")), (400, "VALIDATION_FAILED"))

        pf59 = {"a": _e2e_nest_obj(58, {})}
        st, body = srv.api({"action": "createIndex", "collection": "ix_ok", "name": "pf59", "key": {"k": 1}, "partialFilterExpression": pf59})
        ctx.assert_eq((st, body["ok"]), (200, True))

        pf60 = {"a": _e2e_nest_obj(59, {})}
        st, body = srv.api({"action": "createIndex", "collection": "ix_bad", "name": "pf60", "key": {"k": 1}, "partialFilterExpression": pf60})
        ctx.assert_eq((st, body.get("code")), (400, "VALIDATION_FAILED"))

        st, _ = srv.api({"action": "insertOne", "collection": "ix_ok", "document": {"_id": "d1", "k": 42}})
        ctx.assert_eq(st, 200)
        st, cp = srv.api({"action": "checkpoint"})
        ctx.assert_eq((st, cp["ok"]), (200, True))

    with ctx.server(db=db) as srv2:
        st, rc = srv2.api({"action": "count", "collection": "ix_ok"})
        ctx.assert_eq((st, rc["result"]["count"]), (200, 1))

    pitr_dest = ctx.root / "p11_pitr"
    ctx.run_cli("pitr", "--data", db, "--dest", pitr_dest, allow_codes=(0,))
    st_pitr = json.loads(ctx.run_cli("stats", "--data", pitr_dest, allow_codes=(0,)).stdout)["result"]
    ctx.assert_eq(st_pitr["totalDocuments"], 1)


@register(2, "p0_wire_collation", [12, 15], "P0: Mongo Wire and HTTP reject unsupported collation without deleting/updating KEEP")
def t2_p0_wire_collation_rejected(ctx: TestContext) -> None:
    db = ctx.root / "p0_collation_db"
    coll = {"locale": "en", "strength": 1}
    with _MongoServerHandle(ctx, db) as srv:
        st, _ = srv.api({
            "action": "insertMany",
            "collection": "items",
            "documents": [
                {"_id": 1, "name": "KEEP"},
                {"_id": 2, "name": "keep"},
                {"_id": 3, "name": "drop"},
            ],
        })
        ctx.assert_eq(st, 200)

        with socket.create_connection(("127.0.0.1", srv.mongo_port), timeout=5.0) as sock:
            for req_id, cmd in enumerate((
                {"delete": "items", "deletes": [{"q": {"name": {"$ne": "keep"}}, "limit": 0, "collation": coll}]},
                {"update": "items", "updates": [{"q": {"name": {"$ne": "keep"}}, "u": {"$set": {"touched": True}}, "multi": True, "collation": coll}]},
                {"delete": "items", "deletes": [{"q": {"_id": 3}, "limit": 1}, {"q": {"name": {"$ne": "keep"}}, "limit": 0, "collation": coll}]},
                {"update": "items", "updates": [{"q": {"_id": 3}, "u": {"$set": {"touched": True}}}, {"q": {"name": {"$ne": "keep"}}, "u": {"$set": {"touched": True}}, "multi": True, "collation": coll}]},
                {"update": "items", "updates": [{"q": {"_id": 3}, "u": {"$set": {"touched": True}}, "arrayFilters": [{"x": 1}]}]},
                {"delete": "items", "deletes": [{"q": {"_id": 3}, "limit": 1, "hint": {"name": 1}}]},
                {"find": "items", "filter": {}, "collation": coll},
                {"count": "items", "collation": coll},
                {"distinct": "items", "key": "name", "collation": coll},
                {"aggregate": "items", "pipeline": [], "collation": coll},
                {"createIndexes": "items", "indexes": [{"name": "name_1", "key": {"name": 1}, "collation": coll}]},
            ), start=1):
                resp = _e2e_op_msg_send(sock, req_id, _e2e_bson_encode(cmd))
                ctx.assert_eq((resp.get("ok"), resp.get("code"), resp.get("codeName")), (0.0, 2, "INVALID_QUERY"), f"cmd={cmd}")

            roq = _e2e_op_query_send(sock, 50, "bloodb.$cmd", {
                "delete": "items",
                "deletes": [{"q": {"name": {"$ne": "keep"}}, "limit": 0, "collation": coll}],
            })
            ctx.assert_eq((roq.get("ok"), roq.get("code"), roq.get("codeName")), (0.0, 2, "INVALID_QUERY"))

        for req in (
            {"action": "find", "collection": "items", "filter": {}, "collation": coll},
            {"action": "count", "collection": "items", "collation": coll},
            {"action": "distinct", "collection": "items", "field": "name", "collation": coll},
            {"action": "aggregate", "collection": "items", "pipeline": [], "collation": coll},
            {"action": "createCollection", "collection": "c_col", "collation": coll},
            {"action": "createIndex", "collection": "items", "key": {"name": 1}, "collation": coll},
            {"action": "deleteMany", "collection": "items", "filter": {"name": {"$ne": "keep"}}, "collation": coll},
            {"action": "updateMany", "collection": "items", "filter": {"name": {"$ne": "keep"}}, "update": {"$set": {"touched": True}}, "collation": coll},
        ):
            st, body = srv.api(req)
            ctx.assert_eq((st, body.get("code")), (400, "INVALID_QUERY"), f"req={req}")

        st, cp = srv.api({"action": "checkpoint"})
        ctx.assert_eq((st, cp["ok"]), (200, True))

    with _MongoServerHandle(ctx, db) as srv2:
        st, rf = srv2.api({"action": "find", "collection": "items", "filter": {}, "sort": {"_id": 1}})
        ctx.assert_eq(st, 200)
        docs = rf["result"]["documents"]
        ctx.assert_eq(docs, [
            {"_id": 1, "name": "KEEP"},
            {"_id": 2, "name": "keep"},
            {"_id": 3, "name": "drop"},
        ])


# ---------------------------------------------------------------------------
# Comprehensive live E2E tests for all 20 review remediation items
# (User Item 4 + P1 #5..#17 + P2 #18..#23)
# ---------------------------------------------------------------------------

class _BsonRawVal:
    def __init__(self, btype: int, payload: bytes) -> None:
        self.btype = btype
        self.payload = payload


def _e2e_bson_encode_ext_val(k: str, v: Any) -> bytes:
    kb = k.encode("utf-8") + b"\x00"
    if isinstance(v, _BsonRawVal):
        return bytes([v.btype]) + kb + v.payload
    if isinstance(v, bool):
        return b"\x08" + kb + (b"\x01" if v else b"\x00")
    if isinstance(v, int):
        if -2147483648 <= v <= 2147483647:
            return b"\x10" + kb + struct.pack("<i", v)
        return b"\x12" + kb + struct.pack("<q", v)
    if isinstance(v, float):
        return b"\x01" + kb + struct.pack("<d", v)
    if isinstance(v, str):
        sb = v.encode("utf-8") + b"\x00"
        return b"\x02" + kb + struct.pack("<i", len(sb)) + sb
    if v is None:
        return b"\x0a" + kb
    if isinstance(v, dict):
        return b"\x03" + kb + _e2e_bson_encode_ext(v)
    if isinstance(v, list):
        return b"\x04" + kb + _e2e_bson_encode_ext({str(i): x for i, x in enumerate(v)})
    raise TypeError(f"Unsupported BSON value: {type(v)}")


def _e2e_bson_encode_ext(doc: Dict[str, Any]) -> bytes:
    body = b"".join(_e2e_bson_encode_ext_val(k, v) for k, v in doc.items()) + b"\x00"
    return struct.pack("<i", len(body) + 4) + body


def _e2e_bson_decode_ext(buf: bytes, off: int = 0) -> Tuple[Dict[str, Any], int]:
    total = struct.unpack_from("<i", buf, off)[0]
    end = off + total
    pos = off + 4
    out: Dict[str, Any] = {}
    while pos < end - 1:
        t = buf[pos]
        pos += 1
        nul = buf.index(b"\x00", pos)
        key = buf[pos:nul].decode("utf-8")
        pos = nul + 1
        if t == 0x01:
            out[key] = struct.unpack_from("<d", buf, pos)[0]
            pos += 8
        elif t == 0x02:
            slen = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
            out[key] = buf[pos:pos + slen - 1].decode("utf-8")
            pos += slen
        elif t == 0x03:
            val, pos = _e2e_bson_decode_ext(buf, pos)
            out[key] = val
        elif t == 0x04:
            val, pos = _e2e_bson_decode_ext(buf, pos)
            out[key] = [val[k] for k in sorted(val, key=int)]
        elif t == 0x08:
            out[key] = buf[pos] != 0
            pos += 1
        elif t == 0x0a:
            out[key] = None
        elif t == 0x10:
            out[key] = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
        elif t == 0x12:
            out[key] = struct.unpack_from("<q", buf, pos)[0]
            pos += 8
        elif t == 0x13:
            out[key] = ("dec128", bytes(buf[pos:pos + 16]))
            pos += 16
        else:
            raise ValueError(f"Unsupported BSON type {t:#x}")
    return out, end


def _e2e_op_msg_send_ext(
    sock: socket.socket, req_id: int, bson_body: bytes, flags: int = 0, expect_reply: bool = True
) -> Optional[Dict[str, Any]]:
    payload = struct.pack("<I", flags) + b"\x00" + bson_body
    pkt = struct.pack("<iiii", 16 + len(payload), req_id, 0, 2013) + payload
    sock.sendall(pkt)
    if not expect_reply:
        return None

    def recv_exact(n: int) -> bytes:
        chunks: List[bytes] = []
        got = 0
        while got < n:
            c = sock.recv(n - got)
            if not c:
                raise EOFError("Wire socket closed early")
            chunks.append(c)
            got += len(c)
        return b"".join(chunks)

    hdr = recv_exact(16)
    msg_len, _rid, _rto, opcode = struct.unpack("<iiii", hdr)
    rest = recv_exact(msg_len - 16)
    if opcode != 2013:
        raise AssertionFailure(f"Expected OP_MSG reply 2013, got {opcode}")
    doc, _ = _e2e_bson_decode_ext(rest, 5)
    return doc


@register(2, "review_wire_decimal128", [15], "User Item 4: Mongo Wire IEEE 754-2008 BID Decimal128 round-trip, persistence, and rejection")
def t2_review_wire_decimal128_bid(ctx: TestContext) -> None:
    db = ctx.root / "dec128_db"
    bid_pos = b"\xd2\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x3c\x30"      # 12.34 (PyMongo 4.10.1)
    bid_neg = b"\xd2\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x3c\xb0"      # -12.34
    bid_zero = struct.pack("<QQ", 0, (6176 << 49))                                      # 0
    bid_tiny = struct.pack("<QQ", 1, ((6176 - 38) << 49))                               # 1e-38
    bid_inf = struct.pack("<QQ", 0, 0x7800_0000_0000_0000)                              # +Infinity
    bid_nan = struct.pack("<QQ", 0, 0x7C00_0000_0000_0000)                              # NaN
    bid_e100 = struct.pack("<QQ", 1, ((6176 + 100) << 49))                              # 1e100
    bid_em39 = struct.pack("<QQ", 1, ((6176 - 39) << 49))                               # 1e-39

    with _MongoServerHandle(ctx, db) as srv:
        with socket.create_connection(("127.0.0.1", srv.mongo_port), timeout=5.0) as sock:
            r_ins = _e2e_op_msg_send_ext(sock, 1, _e2e_bson_encode_ext({
                "insert": "dec",
                "$db": "bloodb",
                "documents": [
                    {"_id": "pos", "v": _BsonRawVal(0x13, bid_pos)},
                    {"_id": "neg", "v": _BsonRawVal(0x13, bid_neg)},
                    {"_id": "zero", "v": _BsonRawVal(0x13, bid_zero)},
                    {"_id": "tiny", "v": _BsonRawVal(0x13, bid_tiny)},
                ],
            }))
            ctx.assert_eq((r_ins["ok"], r_ins["n"]), (1.0, 4))

            r_find = _e2e_op_msg_send_ext(sock, 2, _e2e_bson_encode_ext({
                "find": "dec", "$db": "bloodb", "filter": {}, "sort": {"_id": 1},
            }))
            by_id = {d["_id"]: d["v"] for d in r_find["cursor"]["firstBatch"]}
            ctx.assert_eq(by_id["pos"], ("dec128", bid_pos))
            ctx.assert_eq(by_id["neg"], ("dec128", bid_neg))
            ctx.assert_eq(by_id["zero"], ("dec128", bid_zero))
            ctx.assert_eq(by_id["tiny"], ("dec128", bid_tiny))

            # Reject unconvertible BID values without closing TCP socket and leaving 0 docs
            for rid, bad_bid in enumerate((bid_inf, bid_nan, bid_e100, bid_em39), start=10):
                r_bad = _e2e_op_msg_send_ext(sock, rid, _e2e_bson_encode_ext({
                    "insert": "bad_dec",
                    "$db": "bloodb",
                    "documents": [{"_id": f"b{rid}", "v": _BsonRawVal(0x13, bad_bid)}],
                }))
                ctx.assert_eq(r_bad["ok"], 0.0, f"expected rejection for rid={rid}: {r_bad}")
            # Socket still alive after all 4 rejections
            r_ping = _e2e_op_msg_send_ext(sock, 20, _e2e_bson_encode_ext({"ping": 1, "$db": "bloodb"}))
            ctx.assert_eq(r_ping["ok"], 1.0)

        st, h_res = srv.api({"action": "find", "collection": "dec", "filter": {}, "sort": {"_id": 1}})
        ctx.assert_eq(st, 200)
        h_by_id = {d["_id"]: d["v"] for d in h_res["result"]["documents"]}
        ctx.assert_eq(h_by_id["pos"], {"$numberDecimal": "12.34"})
        ctx.assert_eq(h_by_id["neg"], {"$numberDecimal": "-12.34"})
        ctx.assert_eq(h_by_id["zero"], {"$numberDecimal": "0"})
        ctx.assert_eq(h_by_id["tiny"], {"$numberDecimal": "0." + "0" * 37 + "1"})
        st, bc = srv.api({"action": "count", "collection": "bad_dec"})
        ctx.assert_eq((st, bc["result"]["count"]), (200, 0))
        ctx.assert_eq(srv.api({"action": "checkpoint"})[0], 200)

    # Survives checkpoint + restart
    with _MongoServerHandle(ctx, db) as srv2:
        with socket.create_connection(("127.0.0.1", srv2.mongo_port), timeout=5.0) as sock:
            r_find2 = _e2e_op_msg_send_ext(sock, 30, _e2e_bson_encode_ext({
                "find": "dec", "$db": "bloodb", "filter": {"_id": "pos"},
            }))
            ctx.assert_eq(r_find2["cursor"]["firstBatch"][0]["v"], ("dec128", bid_pos))


@register(2, "review_wire_p1_17", [15], "P1 #17: Wire tx rejection, OP_MSG moreToCome, BSON 0x0B regex & 0x0F error, ordered/unordered insert")
def t2_review_wire_p1_17_tx_moretocome_regex_ordered(ctx: TestContext) -> None:
    db = ctx.root / "wire17_db"
    with _MongoServerHandle(ctx, db) as srv:
        with socket.create_connection(("127.0.0.1", srv.mongo_port), timeout=5.0) as sock:
            # 17a: transaction fields rejected with code 20 and 0 writes
            r_tx = _e2e_op_msg_send_ext(sock, 1, _e2e_bson_encode_ext({
                "insert": "txc", "$db": "bloodb",
                "documents": [{"_id": "t1"}],
                "startTransaction": True, "autocommit": False, "txnNumber": 1,
            }))
            ctx.assert_eq((r_tx["ok"], r_tx.get("code")), (0.0, 20))
            r_cnt = _e2e_op_msg_send_ext(sock, 2, _e2e_bson_encode_ext({"count": "txc", "$db": "bloodb"}))
            ctx.assert_eq(r_cnt.get("n"), 0)

            # 17b: OP_MSG moreToCome (0x02) produces no reply, so immediate find gets find's own reply
            _e2e_op_msg_send_ext(
                sock, 3,
                _e2e_bson_encode_ext({"insert": "mtc", "$db": "bloodb", "documents": [{"_id": "m1", "name": "Alpha"}, {"_id": "m2", "name": "Beta"}]}),
                flags=0x02, expect_reply=False,
            )
            r_find = _e2e_op_msg_send_ext(sock, 4, _e2e_bson_encode_ext({"find": "mtc", "$db": "bloodb", "filter": {}, "sort": {"_id": 1}}))
            ctx.assert_eq(r_find["ok"], 1.0)
            ctx.assert_eq([d["_id"] for d in r_find["cursor"]["firstBatch"]], ["m1", "m2"])

            # 17c: BSON 0x0B Regex matches; unsupported BSON 0x0F returns error without closing socket
            r_rx = _e2e_op_msg_send_ext(sock, 5, _e2e_bson_encode_ext({
                "find": "mtc", "$db": "bloodb",
                "filter": {"name": _BsonRawVal(0x0B, b"^alp\x00i\x00")},
            }))
            ctx.assert_eq([d["_id"] for d in r_rx["cursor"]["firstBatch"]], ["m1"])

            # Craft unsupported BSON 0x0F (JavaScriptWithScope): int32 total_len + string + empty doc
            js_code = b"return 1;\x00"
            js_scope = b"\x05\x00\x00\x00\x00"
            js_inner = struct.pack("<i", len(js_code)) + js_code + js_scope
            js_payload = struct.pack("<i", 4 + len(js_inner)) + js_inner
            r_0f = _e2e_op_msg_send_ext(sock, 6, _e2e_bson_encode_ext({
                "insert": "mtc", "$db": "bloodb", "documents": [{"_id": "bad0f", "fn": _BsonRawVal(0x0F, js_payload)}],
            }))
            ctx.assert_eq(r_0f["ok"], 0.0)
            r_alive = _e2e_op_msg_send_ext(sock, 7, _e2e_bson_encode_ext({"ping": 1, "$db": "bloodb"}))
            ctx.assert_eq(r_alive["ok"], 1.0)

            # 17d: ordered=True stops on first dup; ordered=False inserts remaining docs + returns writeErrors
            r_ord = _e2e_op_msg_send_ext(sock, 8, _e2e_bson_encode_ext({
                "insert": "ord", "$db": "bloodb", "ordered": True,
                "documents": [{"_id": "o1"}, {"_id": "o1"}, {"_id": "o2"}],
            }))
            ctx.assert_eq((r_ord["ok"], r_ord["n"], len(r_ord.get("writeErrors", []))), (1.0, 1, 1))
            ctx.assert_eq(r_ord["writeErrors"][0]["index"], 1)
            r_of = _e2e_op_msg_send_ext(sock, 9, _e2e_bson_encode_ext({"find": "ord", "$db": "bloodb", "filter": {}, "sort": {"_id": 1}}))
            ctx.assert_eq([d["_id"] for d in r_of["cursor"]["firstBatch"]], ["o1"])

            r_unord = _e2e_op_msg_send_ext(sock, 10, _e2e_bson_encode_ext({
                "insert": "unord", "$db": "bloodb", "ordered": False,
                "documents": [{"_id": "u1"}, {"_id": "u1"}, {"_id": "u2"}],
            }))
            ctx.assert_eq((r_unord["ok"], r_unord["n"], len(r_unord.get("writeErrors", []))), (1.0, 2, 1))
            ctx.assert_eq(r_unord["writeErrors"][0]["index"], 1)
            r_uf = _e2e_op_msg_send_ext(sock, 11, _e2e_bson_encode_ext({"find": "unord", "$db": "bloodb", "filter": {}, "sort": {"_id": 1}}))
            ctx.assert_eq([d["_id"] for d in r_uf["cursor"]["firstBatch"]], ["u1", "u2"])


@register(2, "review_p1_5_fsync", [4], "P1 #5: Failed WAL fsync rolls back frame so retry applies exactly once (requires strace/ptrace)")
def t2_review_p1_5_fsync_eio_rollback(ctx: TestContext) -> None:
    strace = shutil.which("strace")
    if not strace:
        raise SkipTest("strace unavailable; deterministic Fs fault-injection covered by storage_fault_replication_tests.blood")
    probe = subprocess.run([strace, "-e", "trace=none", str(ctx.binary), "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if probe.returncode != 0:
        raise SkipTest("strace/ptrace not permitted in sandbox; deterministic Fs fault-injection covered by storage_fault_replication_tests.blood")
    db = ctx.root / "fsync_db"
    ctx.q("insertOne", col="acct", document={"_id": "a1", "bal": 100}, db=db)
    dec_cmd = json.dumps({"action": "updateOne", "collection": "acct", "filter": {"_id": "a1"}, "update": {"$inc": {"bal": -10}}})
    p = subprocess.run(
        [strace, "-e", "inject=fsync,fdatasync:error=EIO:when=1", str(ctx.binary), "query", "--data", str(db), dec_cmd],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ctx.env, timeout=ctx.timeout,
    )
    ctx.assert_true(p.returncode != 0, f"expected fsync EIO failure, got rc=0 stdout={p.stdout!r}")
    ctx.assert_eq(ctx.q("findOne", col="acct", filter={"_id": "a1"}, db=db)["document"]["bal"], 100)
    ctx.q("updateOne", col="acct", filter={"_id": "a1"}, update={"$inc": {"bal": -10}}, db=db)
    ctx.assert_eq(ctx.q("findOne", col="acct", filter={"_id": "a1"}, db=db)["document"]["bal"], 90)


@register(2, "review_p1_6_repl", [6], "P1 #6: Replication dbId mismatch, CLI replica lock, Infinity & 59-level doc, unknown lag, 4000-doc sync")
def t2_review_p1_6_replication_lineage_types_lag_4000docs(ctx: TestContext) -> None:
    pdb_a = ctx.root / "prim_a"
    pdb_b = ctx.root / "prim_b"
    rdb = ctx.root / "repl_a"

    # Build 59-level nested doc
    deep59: Any = {"leaf": "ok59"}
    for _ in range(58):
        deep59 = {"n": deep59}

    pa_cm = ctx.server(db=pdb_a, name="prim_a")
    pa = pa_cm.__enter__()
    pa_closed = False
    try:
        ctx.assert_eq(pa.api(op("insertOne", document={"_id": "inf1", "v": 1e308}))[0], 200)
        ctx.assert_eq(pa.api(op("updateOne", filter={"_id": "inf1"}, update={"$mul": {"v": 10.0}}))[0], 200)
        ctx.assert_eq(pa.api(op("insertOne", document={"_id": "deep59", "tree": deep59}))[0], 200)
        target_lsn = pa.api({"action": "stats"})[1]["result"]["lastLsn"]

        with ctx.server(db=rdb, replica_of=pa.base_url, name="repl_a") as ra:
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                rst = ra.api({"action": "stats"})[1]["result"]
                if rst["lastLsn"] == target_lsn and rst["totalDocuments"] == 2:
                    break
                time.sleep(0.15)
            else:
                raise AssertionFailure(f"Replica failed to sync Infinity+59-level docs: {rst}")
            ctx.assert_eq(rst["replicaLagLsn"], 0)
            ctx.assert_eq(rst["replicaLagKnown"], True)
            prev_sync_ms = rst.get("lastSuccessfulSyncMs")
            ctx.assert_true(isinstance(prev_sync_ms, int) and prev_sync_ms > 0)

            # Verify Infinity did NOT turn into null and 59-level doc arrived intact
            inf_doc = ra.api(op("findOne", filter={"_id": "inf1"}))[1]["result"]["document"]
            ctx.assert_eq(inf_doc["v"], {"$numberDouble": "Infinity"})
            d59 = ra.api(op("findOne", filter={"_id": "deep59"}))[1]["result"]["document"]
            ctx.assert_eq(d59["tree"], deep59)

            # 6b: CLI write directly to replica data dir MUST fail REPLICA_READ_ONLY
            cli_w = ctx.raw(op("insertOne", document={"_id": "cli_bad"}), db=rdb)
            ctx.assert_eq((cli_w["ok"], cli_w.get("code")), (False, "REPLICA_READ_ONLY"))

            # Stop primary A while replica stays live -> replicaLagLsn clears to None while preserving lastSuccessfulSyncMs
            pa_cm.__exit__(None, None, None)
            pa_closed = True
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                rst_down = ra.api({"action": "stats"})[1]["result"]
                met_down = ra.api({"action": "metrics"})[1]["result"]
                if (
                    rst_down["replicaLagLsn"] is None
                    and rst_down["replicaLagKnown"] is False
                    and metric_value(met_down, "replErrorsTotal", "repl_errors_total") >= 1
                ):
                    break
                time.sleep(0.2)
            else:
                raise AssertionFailure(f"Replica did not mark lag unknown when primary went down: {rst_down}")
            ctx.assert_eq(rst_down.get("lastSuccessfulSyncMs"), prev_sync_ms)
    finally:
        if not pa_closed:
            pa_cm.__exit__(None, None, None)

    # 6a: Point synced replica A at independent primary B -> dbId mismatch rejected
    with ctx.server(db=pdb_b, name="prim_b") as pb:
        for i in range(5):
            ctx.assert_eq(pb.api(op("insertOne", document={"_id": f"b{i}"}))[0], 200)
        with ctx.server(db=rdb, replica_of=pb.base_url, name="repl_div") as ra_div:
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                met = ra_div.api({"action": "metrics"})[1]["result"]
                if metric_value(met, "replErrorsTotal", "repl_errors_total") >= 1:
                    break
                time.sleep(0.2)
            rst_div = ra_div.api({"action": "stats"})[1]["result"]
            ctx.assert_eq(rst_div["lastLsn"], target_lsn)
            ctx.assert_eq(rst_div["replicaLagLsn"], None)
            ctx.assert_eq(rst_div["replicaLagKnown"], False)
            # Promote removes replica.json so CLI writes succeed
            ctx.assert_eq(ra_div.api({"action": "replPromote"})[0], 200)
        ctx.q("insertOne", document={"_id": "after_promote"}, db=rdb)

    # 6e: 4,000-doc initial sync completes cleanly via chunked transfer + fast catch-up
    pdb_4k = ctx.root / "prim_4k"
    rdb_4k = ctx.root / "repl_4k"
    with ctx.server(db=pdb_4k, name="prim_4k") as p4k:
        for b in range(40):
            docs = [{"_id": f"d{b*100 + j}", "b": b, "j": j} for j in range(100)]
            ctx.assert_eq(p4k.api(op("insertMany", documents=docs))[0], 200)
        lsn_4k = p4k.api({"action": "stats"})[1]["result"]["lastLsn"]
        with ctx.server(db=rdb_4k, replica_of=p4k.base_url, name="repl_4k") as r4k:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                st4k = r4k.api({"action": "stats"})[1]["result"]
                if st4k["lastLsn"] == lsn_4k and st4k["totalDocuments"] == 4000:
                    break
                time.sleep(0.2)
            else:
                raise AssertionFailure(f"4,000-doc replica initial sync did not converge: {st4k}")


@register(2, "review_p1_7_repair_wal", [4], "P1 #7: Trailing WAL corruption fails open, bounded PITR succeeds, repair-wal --dry-run and repair restore DB")
def t2_review_p1_7_wal_repair_and_bounded_pitr(ctx: TestContext) -> None:
    for mode in ("zero512", "zero40_tail"):
        db = ctx.root / f"wal_{mode}"
        l1 = ctx.q("insertOne", document={"_id": "r1"}, db=db)["lsn"]
        l2 = ctx.q("insertOne", document={"_id": "r2"}, db=db)["lsn"]
        ctx.q("insertOne", document={"_id": "r3"}, db=db)
        wal_path = db / "wal.log"
        orig_bytes = wal_path.read_bytes()
        if mode == "zero512":
            wal_path.write_bytes(orig_bytes + b"\x00" * 512)
            expected_after_repair = ["r1", "r2", "r3"]
        else:
            wal_path.write_bytes(orig_bytes[:-40] + b"\x00" * 40)
            expected_after_repair = ["r1", "r2"]

        # Normal open fails closed
        bad_st = ctx.raw({"action": "stats"}, db=db)
        ctx.assert_eq((bad_st["ok"], bad_st.get("code")), (False, "CORRUPT_STORAGE"))

        # Bounded PITR to earlier LSN succeeds without choking on trailing corruption
        pitr_dest = ctx.root / f"pitr_{mode}"
        ctx.run_cli("pitr", "--data", db, "--dest", pitr_dest, "--lsn", str(l2), allow_codes=(0,))
        ctx.assert_eq([d["_id"] for d in ctx.q("find", sort={"_id": 1}, db=pitr_dest)["documents"]], ["r1", "r2"])

        # repair-wal --dry-run prints summary to stderr and leaves wal.log untouched
        corrupt_size = wal_path.stat().st_size
        dr = ctx.run_cli("repair-wal", "--data", db, "--dry-run", allow_codes=(0,))
        ctx.assert_in("truncate", dr.stderr.lower())
        ctx.assert_eq(wal_path.stat().st_size, corrupt_size)
        dr_doc = json.loads(dr.stdout)["result"]
        ctx.assert_eq(dr_doc["repaired"], False)
        ctx.assert_true(dr_doc["truncatedBytes"] > 0)

        # repair-wal creates .bak, truncates, and DB reopens cleanly
        rp = ctx.run_cli("repair-wal", "--data", db, allow_codes=(0,))
        ctx.assert_in("truncate", rp.stderr.lower())
        rp_doc = json.loads(rp.stdout)["result"]
        ctx.assert_eq(rp_doc["repaired"], True)
        ctx.assert_true(Path(rp_doc["backupPath"]).is_file(), f"missing backup: {rp_doc}")
        ctx.assert_eq([d["_id"] for d in ctx.q("find", sort={"_id": 1}, db=db)["documents"]], expected_after_repair)


@register(2, "review_p1_8_mem_caps", [16, 17], "P1 #8: MVCC and change-ring byte budgets cap memory and are reported in stats")
def t2_review_p1_8_mvcc_changefeed_byte_caps(ctx: TestContext) -> None:
    db = ctx.root / "memcap_db"
    pad = "x" * 100_000
    with ctx.server(db=db) as srv:
        ctx.assert_eq(srv.api(op("insertOne", document={"_id": "big", "n": 0, "pad": pad}))[0], 200)
        for i in range(1, 360):
            st, _ = srv.api(op("updateOne", filter={"_id": "big"}, update={"$set": {"n": i, "pad": pad}}))
            ctx.assert_eq(st, 200)
        st_doc = srv.api({"action": "stats"})[1]["result"]
        ctx.assert_eq(st_doc["mvccMaxBytes"], 33_554_432)
        ctx.assert_eq(st_doc["changeRingMaxBytes"], 16_777_216)
        ctx.assert_true(0 < st_doc["mvccBytes"] <= 33_554_432, f"mvccBytes out of cap: {st_doc}")
        ctx.assert_true(0 < st_doc["changeRingBytes"] <= 16_777_216, f"changeRingBytes out of cap: {st_doc}")


@register(2, "review_p1_9_dos_login", [9, 19], "P1 #9: Pre-auth 40k-key JSON rejected fast without stalling /health; concurrent logins & 429 rate limit")
def t2_review_p1_9_preauth_dos_and_login_concurrency_ratelimit(ctx: TestContext) -> None:
    db = ctx.root / "dos_db"
    with ctx.server(db=db, api_key="rootkey") as srv:
        st, sa = srv.api({"action": "setupAuth", "username": "admin", "password": "strongpassword"}, key="rootkey")
        ctx.assert_eq(st, 200)
        admin_tok = sa["result"]["token"]
        ctx.assert_eq(srv.api({
            "action": "createUser", "username": "brute", "password": "brutepassword", "roles": ["read"],
        }, key=admin_tok)[0], 200)
        ctx.assert_eq(srv.api(op("insertOne", document={"_id": "k1"}), key=admin_tok)[0], 200)

        # Build ~418 KB 40,000-key JSON payload
        big_payload = ("{" + ",".join(f'"k{i}":{i}' for i in range(40_000)) + "}").encode("utf-8")

        # Unauthenticated 40k-key payload -> rejected 401 fast BEFORE JSON parsing
        t0 = time.monotonic()
        req = urllib.request.Request(
            f"{srv.base_url}/api", data=big_payload,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            urllib.request.urlopen(req, timeout=5.0)
            raise AssertionFailure("expected 401 for unauth 40k-key payload")
        except urllib.error.HTTPError as e:
            ctx.assert_eq(e.code, 401)
        dt_unauth = time.monotonic() - t0
        ctx.assert_true(dt_unauth < 1.5, f"unauth 40k-key payload took {dt_unauth:.2f}s")

        # Authenticated 40k-key payload -> rejected 400 INVALID_JSON fast (O(1) map + MAX_OBJECT_KEYS)
        t1 = time.monotonic()
        req_auth = urllib.request.Request(
            f"{srv.base_url}/api", data=big_payload,
            headers={"Content-Type": "application/json", "X-API-Key": admin_tok}, method="POST",
        )
        try:
            urllib.request.urlopen(req_auth, timeout=5.0)
            raise AssertionFailure("expected 400 for 40k-key payload")
        except urllib.error.HTTPError as e:
            ctx.assert_eq(e.code, 400)
        dt_auth = time.monotonic() - t1
        ctx.assert_true(dt_auth < 2.0, f"authenticated 40k-key rejection took {dt_auth:.2f}s")

        # Lock-free /health stays fast under concurrent logins; authenticated ops stay responsive
        stop_ev = threading.Event()
        login_ok = [0]

        def login_hammer() -> None:
            while not stop_ev.is_set():
                s, _ = srv.api({"action": "login", "username": "admin", "password": "strongpassword"})
                if s == 200:
                    login_ok[0] += 1

        threads = [threading.Thread(target=login_hammer, daemon=True) for _ in range(8)]
        for t in threads:
            t.start()
        time.sleep(0.1)
        latencies: List[float] = []
        health_latencies: List[float] = []
        try:
            for _ in range(15):
                th0 = time.monotonic()
                hs, _ = srv.get("/health")
                health_latencies.append((time.monotonic() - th0) * 1000.0)
                ctx.assert_eq(hs, 200)
                tc0 = time.monotonic()
                cs, cr = srv.api(op("count"), key=admin_tok)
                latencies.append((time.monotonic() - tc0) * 1000.0)
                ctx.assert_eq((cs, cr["result"]["count"]), (200, 1))
        finally:
            stop_ev.set()
            for t in threads:
                t.join(timeout=5.0)
        latencies.sort()
        health_latencies.sort()
        med_ms = latencies[len(latencies) // 2]
        med_health = health_latencies[len(health_latencies) // 2]
        ctx.assert_true(med_health < 100.0, f"/health median latency too high under 8 concurrent logins: {med_health:.1f}ms")
        ctx.assert_true(med_ms < 200.0, f"auth count median latency too high under 8 concurrent logins: {med_ms:.1f}ms")

        # Brute-force bad password hits 429 RATE_LIMITED with Retry-After header
        bad_body = json.dumps({"action": "login", "username": "brute", "password": "wrong"}).encode("utf-8")
        got_429 = False
        for _ in range(15):
            r = urllib.request.Request(f"{srv.base_url}/api", data=bad_body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                urllib.request.urlopen(r, timeout=5.0)
                raise AssertionFailure("wrong password should not succeed")
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    got_429 = True
                    ctx.assert_true(e.headers.get("Retry-After") is not None, "missing Retry-After on 429")
                    body_429 = json.loads(e.read().decode("utf-8"))
                    ctx.assert_eq(body_429.get("code"), "RATE_LIMITED")
                    break
                ctx.assert_eq(e.code, 401)
        ctx.assert_true(got_429, "expected 429 RATE_LIMITED after repeated failed logins")


@register(2, "http_auth_dos_hardening", [9, 19], "Issue #63: Bounded pre-parse auth gate, unified off-lock login/user-mgmt, isolated rate limits, and trusted-proxy headers")
def t2_http_auth_dos_hardening(ctx: TestContext) -> None:
    db = ctx.root / "auth_hardening_db"
    with ctx.server(db=db, api_key="rootkey") as srv:
        st, sa = srv.api({"action": "setupAuth", "username": "admin", "password": "strongpassword"}, key="rootkey")
        ctx.assert_eq(st, 200)
        admin_tok = sa["result"]["token"]

        # 1. Large (>64 KiB) unauthenticated payload containing literal "apiKey" & "token" substrings rejected 401 on /api, /db/{col}/{op}, /api/stream
        pad_str = "x" * 70_000
        spoofed_body = json.dumps({"apiKey": "bogus_key", "token": "bogus_tok", "pad": pad_str}).encode("utf-8")
        raw_sub_body = ('{"pad":"' + pad_str + '","apiKey":"late","token":"late"}').encode("utf-8")
        for path in ("/api", "/db/items/find", "/api/stream"):
            for payload in (spoofed_body, raw_sub_body):
                req = urllib.request.Request(
                    f"{srv.base_url}{path}",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    urllib.request.urlopen(req, timeout=5.0)
                    raise AssertionFailure(f"expected 401 for unauth large body on {path}")
                except urllib.error.HTTPError as e:
                    ctx.assert_eq(e.code, 401, f"expected 401 on {path}")

        # 2. Large (>64 KiB) body with valid leading apiKey passes pre-parse gate
        valid_big = json.dumps({"action": "count", "collection": "items", "apiKey": admin_tok, "pad": pad_str}).encode("utf-8")
        req_ok = urllib.request.Request(
            f"{srv.base_url}/api",
            data=valid_big,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=5.0) as resp:
            ctx.assert_eq(resp.status, 200)
            ctx.assert_eq(json.loads(resp.read().decode("utf-8"))["result"]["count"], 0)

        # 3. Nonexistent-username flood (70 attempts with spoofed forwarding headers) must NEVER lock out valid admin login
        for i in range(70):
            ghost_body = json.dumps({"action": "login", "username": f"ghost_{i}", "password": "wrong"}).encode("utf-8")
            req_g = urllib.request.Request(
                f"{srv.base_url}/api",
                data=ghost_body,
                headers={
                    "Content-Type": "application/json",
                    "X-Forwarded-For": f"198.51.100.{i % 200 + 1}",
                    "X-Real-IP": f"203.0.113.{i % 200 + 1}",
                },
                method="POST",
            )
            try:
                urllib.request.urlopen(req_g, timeout=5.0)
                raise AssertionFailure("ghost login should not succeed")
            except urllib.error.HTTPError as e:
                ctx.assert_eq(e.code, 401, f"ghost_{i} should return 401, not {e.code}")

        # Valid admin login still succeeds (no global 60-fail lockout) across JSON, NDJSON, /api/stream, and REST /db/{col}/login
        st_j, j_lg = srv.api({"action": "login", "username": "admin", "password": "strongpassword"})
        ctx.assert_eq(st_j, 200)
        ctx.assert_true(j_lg["result"]["token"].startswith("bdb_tok_"))

        lg_bytes = json.dumps({"action": "login", "username": "admin", "password": "strongpassword"}).encode("utf-8")
        for url, hdrs in (
            (f"{srv.base_url}/api", {"Content-Type": "application/json", "Accept": "application/x-ndjson"}),
            (f"{srv.base_url}/api/stream", {"Content-Type": "application/json"}),
        ):
            r = urllib.request.Request(url, data=lg_bytes, headers=hdrs, method="POST")
            with urllib.request.urlopen(r, timeout=5.0) as resp:
                ctx.assert_eq(resp.status, 200)
                ctx.assert_true("application/x-ndjson" in (resp.headers.get("Content-Type") or ""))
                line_doc = json.loads(resp.read().decode("utf-8").strip())
                ctx.assert_true(line_doc["result"]["token"].startswith("bdb_tok_"))

        rest_lg = json.dumps({"username": "admin", "password": "strongpassword"}).encode("utf-8")
        r_rest = urllib.request.Request(
            f"{srv.base_url}/db/items/login",
            data=rest_lg,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(r_rest, timeout=5.0) as resp:
            ctx.assert_eq(resp.status, 200)
            ctx.assert_true(json.loads(resp.read().decode("utf-8"))["result"]["token"].startswith("bdb_tok_"))

        # 4. Alternate login routes enforce LoginRateLimiter (429 + Retry-After)
        got_429_rest = False
        for i in range(12):
            bad_rest = json.dumps({"username": "alt_victim", "password": "wrong"}).encode("utf-8")
            req_r = urllib.request.Request(
                f"{srv.base_url}/db/items/login",
                data=bad_rest,
                headers={"Content-Type": "application/json", "X-Forwarded-For": f"10.9.0.{i + 1}"},
                method="POST",
            )
            try:
                urllib.request.urlopen(req_r, timeout=5.0)
                raise AssertionFailure("expected 401/429 on REST login")
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    got_429_rest = True
                    ctx.assert_true(e.headers.get("Retry-After") is not None)
                    break
                ctx.assert_eq(e.code, 401)
        ctx.assert_true(got_429_rest, "expected 429 on REST /db/items/login")

        # 5. AuthCache invalidation across NDJSON /api and /api/stream for createUser / updateUser / revokeApiKey
        cu_bytes = json.dumps({
            "action": "createUser", "username": "stream_user", "password": "password1", "roles": ["read"],
        }).encode("utf-8")
        req_cu = urllib.request.Request(
            f"{srv.base_url}/api/stream",
            data=cu_bytes,
            headers={"Content-Type": "application/json", "X-API-Key": admin_tok},
            method="POST",
        )
        with urllib.request.urlopen(req_cu, timeout=5.0) as resp:
            ctx.assert_eq(resp.status, 200)
            su_ak = json.loads(resp.read().decode("utf-8").strip())["result"]["apiKey"]
        ctx.assert_eq(srv.api({"action": "whoami"}, key=su_ak)[0], 200)
        # Before role update, stream_user only has read role and cannot insert into items
        ctx.assert_eq(srv.api(op("insertOne", col="items", document={"_id": "pre_upd"}), key=su_ak)[0], 403)

        # 6. REST POST /db/items/updateUser updates roles without injecting route collection,
        #    while still rejecting client-supplied collection field.
        rest_upd_bytes = json.dumps({
            "username": "stream_user",
            "roles": [{"role": "readWrite", "collection": "items"}],
        }).encode("utf-8")
        req_rest_upd = urllib.request.Request(
            f"{srv.base_url}/db/items/updateUser",
            data=rest_upd_bytes,
            headers={"Content-Type": "application/json", "X-API-Key": admin_tok},
            method="POST",
        )
        with urllib.request.urlopen(req_rest_upd, timeout=5.0) as resp:
            ctx.assert_eq(resp.status, 200)
            upd_doc = json.loads(resp.read().decode("utf-8"))
            ctx.assert_eq(upd_doc["result"]["updated"], "stream_user")
        # Verify updated role is persisted and takes effect immediately (AuthCache invalidated)
        st_lu, lu_doc = srv.api({"action": "listUsers"}, key=admin_tok)
        ctx.assert_eq(st_lu, 200)
        su_entry = [u for u in lu_doc["result"]["users"] if u["username"] == "stream_user"]
        ctx.assert_eq(len(su_entry), 1)
        ctx.assert_eq(su_entry[0]["roles"], [{"role": "readWrite", "collection": "items"}])
        ctx.assert_eq(srv.api(op("insertOne", col="items", document={"_id": "post_upd"}), key=su_ak)[0], 200)
        # Client-supplied unknown field 'collection' is still strictly rejected
        bad_rest_upd = json.dumps({
            "username": "stream_user",
            "collection": "items",
            "roles": ["read"],
        }).encode("utf-8")
        req_bad_upd = urllib.request.Request(
            f"{srv.base_url}/db/items/updateUser",
            data=bad_rest_upd,
            headers={"Content-Type": "application/json", "X-API-Key": admin_tok},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_bad_upd, timeout=5.0)
            raise AssertionFailure("expected 400 for client-supplied collection in REST updateUser")
        except urllib.error.HTTPError as e:
            ctx.assert_eq(e.code, 400)
            bad_body = json.loads(e.read().decode("utf-8"))
            ctx.assert_eq(bad_body.get("code"), "INVALID_QUERY")

        rev_bytes = json.dumps({"action": "revokeApiKey", "username": "stream_user"}).encode("utf-8")
        req_rev = urllib.request.Request(
            f"{srv.base_url}/api",
            data=rev_bytes,
            headers={"Content-Type": "application/json", "Accept": "application/x-ndjson", "X-API-Key": admin_tok},
            method="POST",
        )
        with urllib.request.urlopen(req_rev, timeout=5.0) as resp:
            ctx.assert_eq(resp.status, 200)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=su_ak)[0], 401)


@register(2, "review_p1_10_rbac", [9], "P1 #10: Scoped root rejected, session invalidation, ttlMs bound, API key rotate/revoke, listCollections scoped")
def t2_review_p1_10_rbac_sessions_ttl_apikeys_listcol(ctx: TestContext) -> None:
    db = ctx.root / "rbac10_db"
    with ctx.server(db=db) as srv:
        st, sa = srv.api({"action": "setupAuth", "username": "admin", "password": "strongpassword"})
        ctx.assert_eq(st, 200)
        root_tok = sa["result"]["token"]

        # 10a: collection-scoped root rejected
        st, err = srv.api({
            "action": "createUser", "username": "badroot", "password": "password1",
            "roles": [{"role": "root", "collection": "orders"}],
        }, key=root_tok)
        ctx.assert_eq((st, err.get("code")), (400, "VALIDATION_FAILED"))

        # 10c: unbounded ttlMs rejected
        for bad_ttl in (9_000_000_000_000_000_000, 0, -5):
            st, err = srv.api({"action": "login", "username": "admin", "password": "strongpassword", "ttlMs": bad_ttl})
            ctx.assert_eq((st, err.get("code")), (400, "VALIDATION_FAILED"), f"ttlMs={bad_ttl}")

        # 10b & 10c: create alice, verify session & API key invalidation across password/role/drop+recreate
        st, cu = srv.api({
            "action": "createUser", "username": "alice", "password": "password1",
            "roles": [{"role": "readWrite", "collection": "docs"}],
        }, key=root_tok)
        ctx.assert_eq(st, 200)
        ak1 = cu["result"]["apiKey"]
        tok1 = srv.api({"action": "login", "username": "alice", "password": "password1"})[1]["result"]["token"]
        ctx.assert_eq(srv.api({"action": "whoami"}, key=tok1)[0], 200)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=ak1)[0], 200)

        # Password change invalidates old token AND rotates API key
        st, upd = srv.api({"action": "updateUser", "username": "alice", "password": "password2"}, key=root_tok)
        ctx.assert_eq(st, 200)
        ak2 = upd["result"]["apiKey"]
        ctx.assert_true(ak2 != ak1)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=tok1)[0], 401)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=ak1)[0], 401)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=ak2)[0], 200)

        # Role change invalidates session token
        tok2 = srv.api({"action": "login", "username": "alice", "password": "password2"})[1]["result"]["token"]
        ctx.assert_eq(srv.api({
            "action": "updateUser", "username": "alice", "roles": [{"role": "read", "collection": "docs"}],
        }, key=root_tok)[0], 200)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=tok2)[0], 401)

        # rotateApiKey & revokeApiKey
        tok3 = srv.api({"action": "login", "username": "alice", "password": "password2"})[1]["result"]["token"]
        st, rot = srv.api({"action": "rotateApiKey"}, key=tok3)
        ctx.assert_eq(st, 200)
        ak3 = rot["result"]["apiKey"]
        ctx.assert_eq(srv.api({"action": "whoami"}, key=ak2)[0], 401)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=ak3)[0], 200)
        ctx.assert_eq(srv.api({"action": "revokeApiKey"}, key=tok3)[0], 200)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=ak3)[0], 401)

        # dropUser + recreate same username must NOT revive old token
        ctx.assert_eq(srv.api({"action": "dropUser", "username": "alice"}, key=root_tok)[0], 200)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=tok3)[0], 401)
        ctx.assert_eq(srv.api({
            "action": "createUser", "username": "alice", "password": "password3", "roles": ["root"],
        }, key=root_tok)[0], 200)
        ctx.assert_eq(srv.api({"action": "whoami"}, key=tok3)[0], 401)

        # 10d: listCollections filtered to readable collections only
        ctx.assert_eq(srv.api(op("insertOne", col="docs", document={"_id": "d1"}), key=root_tok)[0], 200)
        ctx.assert_eq(srv.api(op("insertOne", col="secret", document={"_id": "s1"}), key=root_tok)[0], 200)
        ctx.assert_eq(srv.api({
            "action": "createUser", "username": "scoped_ro", "password": "password1",
            "roles": [{"role": "read", "collection": "docs"}],
        }, key=root_tok)[0], 200)
        ro_tok = srv.api({"action": "login", "username": "scoped_ro", "password": "password1"})[1]["result"]["token"]
        st, lc = srv.api({"action": "listCollections"}, key=ro_tok)
        ctx.assert_eq((st, lc["result"]["collections"]), (200, ["docs"]))


@register(2, "review_p1_11_cli", [20], "P1 #11: CLI --api-key passes client credential on open & RBAC DBs; unknown - flags exit 2")
def t2_review_p1_11_cli_apikey_and_unknown_flags(ctx: TestContext) -> None:
    # Unknown dash flags & missing option values exit 2 with usage on stderr
    for bad_args in (
        ("serve", "--apikey", "secret"),
        ("serve", "--api-key"),
        ("query", "--unknown-flag"),
        ("stats", "--nope"),
        ("cgi", "--bogus"),
    ):
        p = ctx.run_cli(*bad_args, allow_codes=(2,))
        ctx.assert_in("Usage:", p.stderr)

    # Open DB: --api-key must not fail 401
    db = ctx.root / "cli11_db"
    ctx.run_cli("query", "--data", db, "--api-key", "unused", json.dumps(op("insertOne", document={"_id": "c1", "v": 1})), allow_codes=(0,))
    ctx.run_cli("stats", "--data", db, "--api-key", "unused", allow_codes=(0,))

    # RBAC DB: --api-key authenticates query, stats, checkpoint, backup, import, export
    sa = ctx.q("setupAuth", col=None, username="admin", password="strongpassword", db=db)
    ak = sa["apiKey"]
    ctx.run_cli("stats", "--data", db, allow_codes=(1,))
    ctx.run_cli("stats", "--data", db, "--api-key", ak, allow_codes=(0,))
    ctx.run_cli("checkpoint", "--data", db, "--api-key", ak, allow_codes=(0,))
    imp_file = ctx.root / "imp.ndjson"
    imp_file.write_text('{"_id":"c2","v":2}\n', encoding="utf-8")
    ctx.run_cli("import", "--data", db, "--api-key", ak, "--collection", "items", imp_file, allow_codes=(0,))
    exp = ctx.run_cli("export", "--data", db, "--api-key", ak, "--collection", "items", allow_codes=(0,))
    ctx.assert_eq(len(exp.stdout.strip().splitlines()), 2)
    bk = ctx.root / "cli11_bk"
    ctx.run_cli("backup", "--data", db, "--api-key", ak, "--dest", bk, allow_codes=(0,))
    ctx.assert_true((bk / "backup_manifest.json").is_file())


@register(2, "review_p1_12_cgi", [20], "P1 #12 & P2 #23e: *.cgi symlink auto-detect, webroot & symlink data-dir rejection, CLI auth requirement")
def t2_review_p1_12_and_p2_23e_cgi_security_and_symlink_autodetect(ctx: TestContext) -> None:
    www = ctx.root / "www"
    cgibin = www / "cgi-bin"
    outside = ctx.root / "private_db"
    cgibin.mkdir(parents=True)
    outside.mkdir(parents=True)
    cgi_link = cgibin / "bloodb.cgi"
    os.symlink(ctx.binary, cgi_link)
    escape_link = ctx.root / "escape_to_www"
    os.symlink(www, escape_link)
    webroot_link_out = www / "link_out"
    os.symlink(outside, webroot_link_out)
    outside_link_out = ctx.root / "outside_link"
    os.symlink(outside, outside_link_out)

    def run_cgi_bin(extra_env: Dict[str, str], body: bytes = b"") -> Tuple[int, bytes]:
        env = dict(ctx.env)
        env.update(extra_env)
        p = subprocess.run([str(cgi_link)], input=body, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=ctx.timeout)
        ctx.assert_eq(p.returncode, 0, f"CGI exited {p.returncode}: stderr={p.stderr!r}")
        hdrs, out = p.stdout.split(b"\r\n\r\n", 1)
        st_line = [l for l in hdrs.decode().split("\r\n") if l.lower().startswith("status:")][0]
        return int(st_line.split()[1]), out

    # P2 #23e: *.cgi symlink auto-detects CGI WITHOUT GATEWAY_INTERFACE or SCRIPT_FILENAME
    st_auto, out_auto = run_cgi_bin({"BLOODB_DATA_DIR": str(outside), "REQUEST_METHOD": "GET"})
    ctx.assert_eq(st_auto, 200)
    ctx.assert_eq(json.loads(out_auto)["result"]["mode"], "cgi")
    # --version without CGI env vars still works (preserves scripts/verify.blood)
    vp = subprocess.run([str(cgi_link), "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ctx.env, timeout=ctx.timeout)
    ctx.assert_eq(vp.returncode, 0)
    ctx.assert_in("bloodb ", vp.stdout.decode())

    # P1 #12: missing BLOODB_DATA_DIR, webroot, SCRIPT_FILENAME dir, SCRIPT_NAME webroot, symlink-into-webroot all refused 403
    ctx.assert_eq(run_cgi_bin({"REQUEST_METHOD": "GET"})[0], 403)
    ctx.assert_eq(run_cgi_bin({"BLOODB_DATA_DIR": str(www / "db"), "DOCUMENT_ROOT": str(www), "REQUEST_METHOD": "GET"})[0], 403)
    ctx.assert_eq(run_cgi_bin({"BLOODB_DATA_DIR": str(cgibin / "db"), "SCRIPT_FILENAME": str(cgi_link), "REQUEST_METHOD": "GET"})[0], 403)
    ctx.assert_eq(run_cgi_bin({"BLOODB_DATA_DIR": str(www / "sub"), "SCRIPT_NAME": "/cgi-bin/bloodb.cgi", "REQUEST_METHOD": "GET"})[0], 403)
    ctx.assert_eq(run_cgi_bin({"BLOODB_DATA_DIR": str(escape_link / "db"), "DOCUMENT_ROOT": str(www), "REQUEST_METHOD": "GET"})[0], 403)
    # Symlink residing inside DOCUMENT_ROOT pointing outside webroot is refused 403 (directly and via nested subdir)
    ctx.assert_eq(run_cgi_bin({"BLOODB_DATA_DIR": str(webroot_link_out), "DOCUMENT_ROOT": str(www), "REQUEST_METHOD": "GET"})[0], 403)
    ctx.assert_eq(run_cgi_bin({"BLOODB_DATA_DIR": str(webroot_link_out / "sub"), "DOCUMENT_ROOT": str(www), "REQUEST_METHOD": "GET"})[0], 403)
    # Symlink outside webroot pointing to a directory outside webroot succeeds 200
    st_sym_ok, out_sym_ok = run_cgi_bin({"BLOODB_DATA_DIR": str(outside_link_out), "DOCUMENT_ROOT": str(www), "REQUEST_METHOD": "GET"})
    ctx.assert_eq(st_sym_ok, 200)
    ctx.assert_eq(json.loads(out_sym_ok)["result"]["mode"], "cgi")

    # P1 #12: unauth write and setupAuth refused 403; CLI setupAuth enables authenticated CGI writes
    ins_body = json.dumps(op("insertOne", document={"_id": "x1"})).encode("utf-8")
    sa_body = json.dumps({"action": "setupAuth", "username": "admin", "password": "strongpassword"}).encode("utf-8")
    ctx.assert_eq(run_cgi_bin({"BLOODB_DATA_DIR": str(outside), "REQUEST_METHOD": "POST", "CONTENT_LENGTH": str(len(ins_body))}, ins_body)[0], 403)
    ctx.assert_eq(run_cgi_bin({"BLOODB_DATA_DIR": str(outside), "REQUEST_METHOD": "POST", "CONTENT_LENGTH": str(len(sa_body))}, sa_body)[0], 403)
    tok = ctx.q("setupAuth", col=None, username="admin", password="strongpassword", db=outside)["token"]
    st_ok, out_ok = run_cgi_bin({
        "BLOODB_DATA_DIR": str(outside), "REQUEST_METHOD": "POST",
        "CONTENT_LENGTH": str(len(ins_body)), "HTTP_X_API_KEY": tok,
    }, ins_body)
    ctx.assert_eq((st_ok, json.loads(out_ok)["ok"]), (200, True))


@register(2, "review_p1_13_to_16", [1, 10, 12], "P1 #13-#16: Array projection/$unset, $jsonSchema/Unicode maxLength, Decimal agg/$$ROOT/$slice, sort & findOneAndUpdate")
def t2_review_p1_13_to_16_projection_schema_agg_sort_findoneandupdate(ctx: TestContext) -> None:
    db = ctx.root / "q1316_db"
    with ctx.server(db=db) as srv:
        # P1 #13: array projection & $unset
        ctx.assert_eq(srv.api(op("insertOne", col="teams", document={
            "_id": "t1", "users": [{"name": "a", "password": "p1"}, {"name": "b", "password": "p2"}],
        }))[0], 200)
        p_exc = srv.api(op("find", col="teams", filter={}, projection={"users.password": 0}))[1]["result"]["documents"][0]
        ctx.assert_eq(p_exc["users"], [{"name": "a"}, {"name": "b"}])
        p_inc = srv.api(op("find", col="teams", filter={}, projection={"users.name": 1}))[1]["result"]["documents"][0]
        ctx.assert_eq(p_inc["users"], [{"name": "a"}, {"name": "b"}])
        st_u, r_u = srv.api(op("updateOne", col="teams", filter={"_id": "t1"}, update={"$unset": {"users.0.password": ""}}))
        ctx.assert_eq((st_u, r_u["result"]["modifiedCount"]), (200, 1))
        after_u = srv.api(op("findOne", col="teams", filter={"_id": "t1"}))[1]["result"]["document"]
        ctx.assert_eq(after_u["users"], [{"name": "a"}, {"name": "b", "password": "p2"}])

        # P1 #14: $jsonSchema, unsupported keyword rejection, Unicode char maxLength
        ctx.assert_eq(srv.api({
            "action": "createCollection", "collection": "sc_bad",
            "validator": {"properties": {"x": {"exclusiveMaximum": 10}}},
        })[0], 400)
        ctx.assert_eq(srv.api({
            "action": "createCollection", "collection": "sc_jp",
            "validator": {"$jsonSchema": {"required": ["name"], "properties": {"name": {"type": "string", "maxLength": 5}}}},
            "validationLevel": "strict",
        })[0], 200)
        ctx.assert_eq(srv.api(op("insertOne", col="sc_jp", document={"_id": "m1"}))[0], 400)
        ctx.assert_eq(srv.api(op("insertOne", col="sc_jp", document={"_id": "j3", "name": "あいう"}))[0], 200)
        ctx.assert_eq(srv.api(op("insertOne", col="sc_jp", document={"_id": "j6", "name": "あいうえおか"}))[0], 400)

        # P1 #15: agg Decimal, unknown op on empty col, $$ROOT, $items.q, find $slice
        ctx.assert_eq(srv.api(op("insertMany", col="dec_agg", documents=[
            {"_id": "1", "amt": {"$numberDecimal": "0.10"}, "items": [{"q": 1}, {"q": 2}], "arr": [10, 20, 30]},
            {"_id": "2", "amt": {"$numberDecimal": "0.20"}, "items": [{"q": 3}], "arr": [40, 50]},
        ]))[0], 200)
        g_res = srv.api(op("aggregate", col="dec_agg", pipeline=[
            {"$group": {"_id": None, "s": {"$sum": "$amt"}, "a": {"$avg": "$amt"}}},
        ]))[1]["result"]["documents"][0]
        ctx.assert_eq(g_res["s"], {"$numberDecimal": "0.3"})
        ctx.assert_eq(g_res["a"], {"$numberDecimal": "0.15"})
        p_res = srv.api(op("aggregate", col="dec_agg", pipeline=[
            {"$match": {"_id": "1"}},
            {"$project": {"m": {"$multiply": ["$amt", 3]}, "ad": {"$add": ["$amt", 1]}, "qs": "$items.q", "rootId": "$$ROOT._id"}},
        ]))[1]["result"]["documents"][0]
        ctx.assert_eq(p_res["m"], {"$numberDecimal": "0.3"})
        ctx.assert_eq(p_res["ad"], {"$numberDecimal": "1.1"})
        ctx.assert_eq(p_res["qs"], [1, 2])
        ctx.assert_eq(p_res["rootId"], "1")
        ctx.assert_eq(srv.api(op("aggregate", col="empty_col", pipeline=[{"$project": {"u": {"$toUpper": "$name"}}}]))[0], 400)
        sl_doc = srv.api(op("find", col="dec_agg", filter={"_id": "1"}, projection={"arr": {"$slice": 1}}))[1]["result"]["documents"][0]
        ctx.assert_eq(sl_doc["arr"], [10])
        ctx.assert_eq(srv.api(op("find", col="empty_col", filter={}, projection={"a": {"$bogusProj": 1}}))[0], 400)

        # P1 #16: sort -1.0 / "desc", createIndex -1.0 / "desc", findOneAndUpdate sort+projection
        ctx.assert_eq(srv.api(op("insertMany", col="jobs", documents=[
            {"_id": "j1", "prio": 1, "secret": "s1"},
            {"_id": "j2", "prio": 9, "secret": "s9"},
            {"_id": "j3", "prio": 5, "secret": "s5"},
        ]))[0], 200)
        ctx.assert_eq(srv.api(op("find", col="jobs", filter={}, sort={"prio": "desc"}))[0], 400)
        desc_docs = srv.api(op("find", col="jobs", filter={}, sort={"prio": -1.0}))[1]["result"]["documents"]
        ctx.assert_eq([d["_id"] for d in desc_docs], ["j2", "j3", "j1"])
        ctx.assert_eq(srv.api(op("createIndex", col="jobs", key={"prio": "desc"}))[0], 400)
        st_ix, r_ix = srv.api(op("createIndex", col="jobs", key={"prio": -1.0}))
        ctx.assert_eq((st_ix, r_ix["result"]["created"]), (200, "prio_-1"))
        st_fau, r_fau = srv.api({
            "action": "findOneAndUpdate", "collection": "jobs",
            "filter": {}, "sort": {"prio": -1}, "projection": {"_id": 0, "prio": 1},
            "update": {"$set": {"claimed": True}}, "returnDocument": "after",
        })
        ctx.assert_eq((st_fau, r_fau["result"]["document"]), (200, {"prio": 9}))
        full_j2 = srv.api(op("findOne", col="jobs", filter={"_id": "j2"}))[1]["result"]["document"]
        ctx.assert_eq((full_j2["secret"], full_j2["claimed"]), ("s9", True))


@register(2, "review_p2_18_to_23", [1, 4, 8, 12, 20], "P2 #18-#23: Case-safe pages, prune-wal+PITR, JP FTS/NFKC, _id/$in IXSCAN, Studio >2^53 Node.js, index compat, Infinity")
def t2_review_p2_18_to_23_pitr_prune_jp_fts_idx_studio_compat(ctx: TestContext) -> None:
    db = ctx.root / "p2_db"
    with ctx.server(db=db) as srv:
        # P2 #18: Users vs users distinct encoded page files
        ctx.assert_eq(srv.api(op("insertOne", col="Users", document={"_id": "U1", "k": "upper"}))[0], 200)
        ctx.assert_eq(srv.api(op("insertOne", col="users", document={"_id": "u1", "k": "lower"}))[0], 200)
        ctx.assert_eq(srv.api({"action": "checkpoint"})[0], 200)
        page_names = sorted(p.name for p in (db / "pages").glob("*.pages"))
        ctx.assert_true(any(n.startswith("~users.") for n in page_names), f"missing ~users.*.pages: {page_names}")
        ctx.assert_true(any(n.startswith("users.") for n in page_names), f"missing users.*.pages: {page_names}")

        # P2 #20: Japanese single-char kanji & NFKC fullwidth/halfwidth FTS
        ctx.assert_eq(srv.api(op("createIndex", col="jp", key={"body": "text"}))[0], 200)
        ctx.assert_eq(srv.api(op("insertMany", col="jp", documents=[
            {"_id": "cat", "body": "黒猫が東京都に住む"},
            {"_id": "db", "body": "高速なドキュメントデータベース"},
            {"_id": "curry", "body": "今日はカレーを作ります"},
            {"_id": "fw", "body": "ＡＢＣとｶﾀｶﾅとｶﾞﾗｽ"},
        ]))[0], 200)
        ctx.assert_eq([d["_id"] for d in srv.api(op("find", col="jp", filter={"$text": {"$search": "猫"}}))[1]["result"]["documents"]], ["cat"])
        ctx.assert_eq([d["_id"] for d in srv.api(op("find", col="jp", filter={"$text": {"$search": "データベース"}}))[1]["result"]["documents"]], ["db"])
        ctx.assert_eq([d["_id"] for d in srv.api(op("find", col="jp", filter={"$text": {"$search": "ABC"}}))[1]["result"]["documents"]], ["fw"])
        ctx.assert_eq([d["_id"] for d in srv.api(op("find", col="jp", filter={"$text": {"$search": "カタカナ"}}))[1]["result"]["documents"]], ["fw"])
        ctx.assert_eq([d["_id"] for d in srv.api(op("find", col="jp", filter={"$text": {"$search": "ガラス"}}))[1]["result"]["documents"]], ["fw"])

        # P2 #21: _id $in, _id range, _id $and, secondary $in all use IXSCAN/ID_LOOKUP
        ctx.assert_eq(srv.api(op("createIndex", col="idx21", key={"cat": 1}))[0], 200)
        ctx.assert_eq(srv.api(op("insertMany", col="idx21", documents=[{"_id": i, "cat": f"c{i % 20}"} for i in range(200)]))[0], 200)
        for flt in (
            {"_id": {"$in": [5, 10, 15]}},
            {"_id": {"$gte": 10, "$lte": 15}},
            {"$and": [{"_id": {"$gte": 20}}, {"_id": {"$lte": 25}}]},
            {"cat": {"$in": ["c1", "c2"]}},
        ):
            ex = srv.api(op("explain", col="idx21", filter=flt))[1]["result"]
            ctx.assert_true(ex["plan"].startswith("IXSCAN") or ex["plan"] == "ID_LOOKUP", f"expected IXSCAN for {flt}: {ex}")
            ctx.assert_true(ex["docsExamined"] < 50, f"too many docsExamined for {flt}: {ex}")

        # P2 #22: Studio/Node.js > 2^53 integer ID delete via $numberLong
        ctx.assert_eq(srv.api(op("insertMany", col="bigid", documents=[
            {"_id": {"$numberLong": "9007199254740992"}, "label": "keep"},
            {"_id": {"$numberLong": "9007199254740993"}, "label": "delete_me"},
        ]))[0], 200)
        node_bin = shutil.which("node")
        ctx.assert_true(node_bin is not None, "node binary required on PATH for P2 #22 Studio test")
        node_script = """
const base = process.argv[1];
async function run() {
  const html = await (await fetch(base + "/")).text();
  if (!html.includes("parseSafeJson") || !html.includes("$numberLong")) throw new Error("Studio missing safe int helpers");
  const r = await (await fetch(base + "/api", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action: "find", collection: "bigid", filter: {}, sort: {_id: 1}})
  })).json();
  const docs = r.result.documents;
  const target = docs.find(d => d.label === "delete_me");
  if (!target || !target._id || target._id.$numberLong !== "9007199254740993") {
    throw new Error("Expected $numberLong 9007199254740993, got " + JSON.stringify(target));
  }
  const del = await (await fetch(base + "/api", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action: "deleteOne", collection: "bigid", filter: {_id: target._id}})
  })).json();
  if (!del.ok || del.result.deletedCount !== 1) throw new Error("deleteOne failed: " + JSON.stringify(del));
}
run().catch(e => { console.error(e); process.exit(1); });
"""
        np = subprocess.run([node_bin, "-e", node_script, srv.base_url], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10.0)
        ctx.assert_eq(np.returncode, 0, f"Node Studio test failed: {np.stderr.decode()}")
        rem = srv.api(op("find", col="bigid", filter={}))[1]["result"]["documents"]
        ctx.assert_eq(len(rem), 1)
        ctx.assert_eq(rem[0]["_id"], {"$numberLong": "9007199254740992"})
        ctx.assert_eq(rem[0]["label"], "keep")

        # P2 #23a: compound same-array index items.a + items.b
        ctx.assert_eq(srv.api(op("createIndex", col="ord_arr", key={"items.a": 1, "items.b": 1}))[0], 200)
        ctx.assert_eq(srv.api(op("insertOne", col="ord_arr", document={"_id": "oa1", "items": [{"a": 1, "b": 2}, {"a": 3, "b": 4}]}))[0], 200)
        ctx.assert_eq(len(srv.api(op("find", col="ord_arr", filter={"items.a": 1, "items.b": 4}))[1]["result"]["documents"]), 1)

        # P2 #23b & #23c: 2dsphere rejected & nonexistent dropIndex returns 404 without LSN bump
        lsn_before = srv.api({"action": "stats"})[1]["result"]["lastLsn"]
        ctx.assert_eq(srv.api(op("createIndex", col="ord_arr", key={"loc": "2dsphere"}))[0], 400)
        st_di, r_di = srv.api({"action": "dropIndex", "collection": "ord_arr", "name": "no_such_idx"})
        ctx.assert_eq((st_di, r_di.get("code")), (404, "NOT_FOUND"))
        ctx.assert_eq(srv.api({"action": "stats"})[1]["result"]["lastLsn"], lsn_before)

        # P2 #23d: raw JSON 1e999 rejected; $numberDouble Infinity/-Infinity/NaN coexist with null
        raw_1e999 = b'{"action":"insertOne","collection":"inf23d","document":{"_id":1e999}}'
        req_999 = urllib.request.Request(f"{srv.base_url}/api", data=raw_1e999, headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req_999, timeout=5.0)
            raise AssertionFailure("expected 400 for raw JSON 1e999")
        except urllib.error.HTTPError as e:
            ctx.assert_eq(e.code, 400)
        for doc in (
            {"_id": {"$numberDouble": "Infinity"}, "tag": "pinf"},
            {"_id": {"$numberDouble": "-Infinity"}, "tag": "ninf"},
            {"_id": {"$numberDouble": "NaN"}, "tag": "nan"},
            {"_id": None, "tag": "null"},
        ):
            ctx.assert_eq(srv.api(op("insertOne", col="inf23d", document=doc))[0], 200)
        ctx.assert_eq(srv.api(op("count", col="inf23d"))[1]["result"]["count"], 4)

    # Verify P2 #18 survives restart + P2 #19 prune-wal & pitr from pitr_base
    with ctx.server(db=db) as srv2:
        ctx.assert_eq(srv2.api(op("findOne", col="Users", filter={"_id": "U1"}))[1]["result"]["document"]["k"], "upper")
        ctx.assert_eq(srv2.api(op("findOne", col="users", filter={"_id": "u1"}))[1]["result"]["document"]["k"], "lower")
        ctx.assert_eq(srv2.api({"action": "checkpoint"})[0], 200)
    ctx.run_cli("prune-wal", "--data", db, "--keep-segments", "0", allow_codes=(0,))
    ctx.q("insertOne", col="users", document={"_id": "u_after_prune", "k": "post"}, db=db)
    pitr_dest = ctx.root / "p2_pitr_after_prune"
    ctx.run_cli("pitr", "--data", db, "--dest", pitr_dest, allow_codes=(0,))
    ctx.assert_eq(ctx.q("findOne", col="users", filter={"_id": "u_after_prune"}, db=pitr_dest)["document"]["k"], "post")
    ctx.assert_eq(ctx.q("findOne", col="Users", filter={"_id": "U1"}, db=pitr_dest)["document"]["k"], "upper")


@register(3, "security", [3, 6], "RBAC root privilege hierarchy and last-root guard over HTTP")
def t3_rbac_root_hierarchy_and_last_root_guard(ctx: TestContext) -> None:
    db = ctx.root / "rbac_hier_db"
    with ctx.server(db=db, name="rbac_hier") as srv:
        st, body = srv.api({"action": "setupAuth", "username": "root", "password": "rootpassword"})
        ctx.assert_eq(st, 200, f"setupAuth failed: {body}")
        st, l_root = srv.api({"action": "login", "username": "root", "password": "rootpassword"})
        ctx.assert_eq(st, 200)
        root_tok = l_root["result"]["token"]

        # Create userAdmin and regular reader accounts
        st, ua_res = srv.api(
            {"action": "createUser", "username": "uadmin", "password": "uapassword", "roles": ["userAdmin"]},
            key=root_tok,
        )
        ctx.assert_eq(st, 200, f"createUser uadmin failed: {ua_res}")
        st, l_ua = srv.api({"action": "login", "username": "uadmin", "password": "uapassword"})
        ctx.assert_eq(st, 200)
        ua_tok = l_ua["result"]["token"]

        # userAdmin can manage non-root accounts (read, readWrite, dbAdmin)
        st, _ = srv.api(
            {"action": "createUser", "username": "app_ro", "password": "apppassword", "roles": ["read"]},
            key=ua_tok,
        )
        ctx.assert_eq(st, 200)
        st, _ = srv.api(
            {"action": "updateUser", "username": "app_ro", "roles": ["readWrite"]},
            key=ua_tok,
        )
        ctx.assert_eq(st, 200)
        st, _ = srv.api({"action": "rotateApiKey", "username": "app_ro"}, key=ua_tok)
        ctx.assert_eq(st, 200)

        # userAdmin CANNOT create root, grant root, or mutate/drop/rotate/revoke root (all 403)
        st, _ = srv.api(
            {"action": "createUser", "username": "rogue_root", "password": "roguepassword", "roles": ["root"]},
            key=ua_tok,
        )
        ctx.assert_eq(st, 403, "userAdmin createUser root must fail 403")
        st, _ = srv.api(
            {"action": "updateUser", "username": "app_ro", "roles": ["root"]},
            key=ua_tok,
        )
        ctx.assert_eq(st, 403, "userAdmin granting root via updateUser must fail 403")
        st, _ = srv.api(
            {"action": "updateUser", "username": "root", "password": "hackedpassword"},
            key=ua_tok,
        )
        ctx.assert_eq(st, 403, "userAdmin changing root password must fail 403")
        st, _ = srv.api(
            {"action": "updateUser", "username": "root", "roles": ["read"]},
            key=ua_tok,
        )
        ctx.assert_eq(st, 403, "userAdmin demoting root must fail 403")
        st, _ = srv.api(
            {"action": "updateUser", "username": "root", "rotateApiKey": True},
            key=ua_tok,
        )
        ctx.assert_eq(st, 403, "userAdmin rotating root key via updateUser must fail 403")
        st, _ = srv.api(
            {"action": "updateUser", "username": "root", "revokeApiKey": True},
            key=ua_tok,
        )
        ctx.assert_eq(st, 403, "userAdmin revoking root key via updateUser must fail 403")
        st, _ = srv.api({"action": "rotateApiKey", "username": "root"}, key=ua_tok)
        ctx.assert_eq(st, 403, "userAdmin rotateApiKey on root must fail 403")
        st, _ = srv.api({"action": "revokeApiKey", "username": "root"}, key=ua_tok)
        ctx.assert_eq(st, 403, "userAdmin revokeApiKey on root must fail 403")
        st, _ = srv.api({"action": "dropUser", "username": "root"}, key=ua_tok)
        ctx.assert_eq(st, 403, "userAdmin dropUser on root must fail 403")

        # Last-root guard: even root cannot demote or drop the last remaining root user
        st, _ = srv.api({"action": "updateUser", "username": "root", "roles": ["userAdmin"]}, key=root_tok)
        ctx.assert_eq(st, 403, "demoting last root must fail 403")
        st, _ = srv.api({"action": "dropUser", "username": "root"}, key=root_tok)
        ctx.assert_eq(st, 403, "dropping last root must fail 403")

        # With a second root user, dropping/demoting one root succeeds, then the remaining root is protected
        st, _ = srv.api(
            {"action": "createUser", "username": "root2", "password": "root2password", "roles": ["root"]},
            key=root_tok,
        )
        ctx.assert_eq(st, 200)
        st, _ = srv.api({"action": "updateUser", "username": "root2", "roles": ["dbAdmin"]}, key=root_tok)
        ctx.assert_eq(st, 200)
        st, _ = srv.api({"action": "dropUser", "username": "root"}, key=root_tok)
        ctx.assert_eq(st, 403, "dropping final remaining root after demoting root2 must fail 403")
        st, _ = srv.api({"action": "updateUser", "username": "root2", "roles": ["root"]}, key=root_tok)
        ctx.assert_eq(st, 200)
        st, _ = srv.api({"action": "dropUser", "username": "root2"}, key=root_tok)
        ctx.assert_eq(st, 200)
        st, _ = srv.api({"action": "dropUser", "username": "root"}, key=root_tok)
        ctx.assert_eq(st, 403, "dropping final remaining root after dropping root2 must fail 403")


@register(3, "security", [3, 6], "Fail-closed network backup/PITR confinement, CLI precedence, CGI webroot blocking, and root-only auth.bdb")
def t3_network_backup_pitr_confinement(ctx: TestContext) -> None:
    db = ctx.root / "bk_conf_db"
    env_bk_root = ctx.root / "env_backups"
    cli_bk_root = ctx.root / "cli_backups"
    outside_dir = ctx.root / "outside_secret"
    env_bk_root.mkdir()
    cli_bk_root.mkdir()
    outside_dir.mkdir()

    # 1. Fail closed when neither --backup-dir nor BLOODB_BACKUP_DIR is configured
    with ctx.server(db=db, name="bk_unconfigured") as srv0:
        ctx.assert_eq(srv0.api({"action": "setupAuth", "username": "root", "password": "rootpassword"})[0], 200)
        root_tok = srv0.api({"action": "login", "username": "root", "password": "rootpassword"})[1]["result"]["token"]
        ctx.assert_eq(
            srv0.api(
                {"action": "createUser", "username": "dba", "password": "dbapassword", "roles": ["dbAdmin"]},
                key=root_tok,
            )[0],
            200,
        )
        ctx.assert_eq(
            srv0.api(op("insertOne", col="items", document={"_id": "i1", "v": 1}), key=root_tok)[0],
            200,
        )
        st_bk0, b_bk0 = srv0.api({"action": "backup", "destDir": str(cli_bk_root / "denied")}, key=root_tok)
        ctx.assert_eq(st_bk0, 403, f"backup without backup-dir must fail closed 403: {b_bk0}")
        st_p0, b_p0 = srv0.api({"action": "restorePitr", "destDir": str(cli_bk_root / "denied_pitr")}, key=root_tok)
        ctx.assert_eq(st_p0, 403, f"restorePitr without backup-dir must fail closed 403: {b_p0}")

    # 2. --backup-dir takes precedence over BLOODB_BACKUP_DIR, enforces canonical confinement, sanitized errors, and auth.bdb root-only
    escape_link = cli_bk_root / "escape_link"
    escape_link.symlink_to(outside_dir)
    with ctx.server(
        db=db,
        backup_dir=cli_bk_root,
        extra_env={"BLOODB_BACKUP_DIR": str(env_bk_root)},
        name="bk_confined",
    ) as srv:
        root_tok = srv.api({"action": "login", "username": "root", "password": "rootpassword"})[1]["result"]["token"]
        dba_tok = srv.api({"action": "login", "username": "dba", "password": "dbapassword"})[1]["result"]["token"]

        # Env dir is rejected because --backup-dir took precedence
        st_env, _ = srv.api({"action": "backup", "destDir": str(env_bk_root / "should_fail")}, key=root_tok)
        ctx.assert_eq(st_env, 403, "--backup-dir must take precedence over BLOODB_BACKUP_DIR")

        # Traversal (..) and symlink escape outside backup root are rejected with sanitized identical 403
        st_trav, body_trav = srv.api({"action": "backup", "destDir": f"{cli_bk_root}/../outside_trav"}, key=root_tok)
        ctx.assert_eq(st_trav, 403)
        st_sym, body_sym = srv.api({"action": "backup", "destDir": str(escape_link / "pwn")}, key=root_tok)
        ctx.assert_eq(st_sym, 403)
        st_exist, body_exist = srv.api({"action": "backup", "destDir": "/etc/passwd"}, key=root_tok)
        st_missing, body_missing = srv.api({"action": "backup", "destDir": "/nonexistent_bloodb_probe_xyz"}, key=root_tok)
        ctx.assert_eq(st_exist, 403)
        ctx.assert_eq(st_missing, 403)
        ctx.assert_eq(body_exist, body_missing, "outside-root errors must be sanitized and identical")

        # Non-root dbAdmin confined backup succeeds WITHOUT auth.bdb
        dba_bk = cli_bk_root / "dba_snap"
        st_dba_bk, body_dba_bk = srv.api({"action": "backup", "destDir": str(dba_bk)}, key=dba_tok)
        ctx.assert_eq(st_dba_bk, 200, f"dbAdmin confined backup failed: {body_dba_bk}")
        dba_manifest = verify_backup_manifest(dba_bk)
        ctx.assert_eq(body_dba_bk["result"]["authIncluded"], False, "dbAdmin backup must report authIncluded: false")
        ctx.assert_eq(dba_manifest["authIncluded"], False, "dbAdmin backup_manifest.json must report authIncluded: false")
        ctx.assert_true(not (dba_bk / "auth.bdb").exists(), "dbAdmin backup must NOT copy auth.bdb")

        # Root confined backup succeeds WITH auth.bdb
        root_bk = cli_bk_root / "root_snap"
        st_root_bk, body_root_bk = srv.api({"action": "backup", "destDir": str(root_bk)}, key=root_tok)
        ctx.assert_eq(st_root_bk, 200, f"root confined backup failed: {body_root_bk}")
        root_manifest = verify_backup_manifest(root_bk)
        ctx.assert_eq(body_root_bk["result"]["authIncluded"], True, "root backup must report authIncluded: true")
        ctx.assert_eq(root_manifest["authIncluded"], True, "root backup_manifest.json must report authIncluded: true")
        ctx.assert_true((root_bk / "auth.bdb").is_file(), "root backup must include auth.bdb")

        # restorePitr confines both sourceDir and destDir, and excludes auth.bdb for non-root dbAdmin
        st_bad_src, _ = srv.api(
            {"action": "restorePitr", "sourceDir": str(outside_dir), "destDir": str(cli_bk_root / "p_bad_src")},
            key=root_tok,
        )
        ctx.assert_eq(st_bad_src, 403, "restorePitr outside sourceDir must fail 403")

        dba_pitr = cli_bk_root / "dba_pitr"
        st_dp, body_dp = srv.api({"action": "restorePitr", "destDir": str(dba_pitr)}, key=dba_tok)
        ctx.assert_eq(st_dp, 200, f"dbAdmin confined restorePitr failed: {body_dp}")
        ctx.assert_eq(body_dp["result"]["authIncluded"], False, "dbAdmin restorePitr must report authIncluded: false")
        ctx.assert_true(not (dba_pitr / "auth.bdb").exists(), "dbAdmin restorePitr must NOT copy auth.bdb")

        root_pitr = cli_bk_root / "root_pitr"
        st_rp, body_rp = srv.api(
            {"action": "restorePitr", "sourceDir": str(root_bk), "destDir": str(root_pitr)},
            key=root_tok,
        )
        ctx.assert_eq(st_rp, 200, f"root confined restorePitr failed: {body_rp}")
        ctx.assert_eq(body_rp["result"]["authIncluded"], True, "root restorePitr must report authIncluded: true")
        ctx.assert_true((root_pitr / "auth.bdb").is_file(), "root restorePitr must include auth.bdb")

        # Relative destDir / sourceDir over HTTP resolve under configured --backup-dir (not server CWD), and ../ escape fails 403
        st_rel_bk, body_rel_bk = srv.api({"action": "backup", "destDir": "rel_sub/snap_rel"}, key=dba_tok)
        ctx.assert_eq(st_rel_bk, 200, f"relative confined backup failed: {body_rel_bk}")
        ctx.assert_eq(body_rel_bk["result"]["authIncluded"], False, "relative dbAdmin backup must report authIncluded: false")
        ctx.assert_eq(Path(body_rel_bk["result"]["destDir"]).resolve(), (cli_bk_root / "rel_sub" / "snap_rel").resolve())
        ctx.assert_true((cli_bk_root / "rel_sub" / "snap_rel" / "backup_manifest.json").is_file())
        st_rel_pitr, body_rel_pitr = srv.api(
            {"action": "restorePitr", "sourceDir": "rel_sub/snap_rel", "destDir": "rel_sub/pitr_rel"},
            key=dba_tok,
        )
        ctx.assert_eq(st_rel_pitr, 200, f"relative confined restorePitr failed: {body_rel_pitr}")
        ctx.assert_eq(body_rel_pitr["result"]["authIncluded"], False)
        ctx.assert_eq(Path(body_rel_pitr["result"]["destDir"]).resolve(), (cli_bk_root / "rel_sub" / "pitr_rel").resolve())
        st_rel_esc, _ = srv.api({"action": "backup", "destDir": "../outside_rel"}, key=root_tok)
        ctx.assert_eq(st_rel_esc, 403, "relative .. escape outside backup root must fail 403")

        # Studio UI surfaces backup root requirements and authIncluded=false warning handling
        st_studio, studio_text = srv.get("/")
        ctx.assert_eq(st_studio, 200, "Studio GET / must return 200")
        for expected_tok in ("bk-root-hint", "pitr-root-hint", "--backup-dir", "BLOODB_BACKUP_DIR", "ops-auth-warn", "authIncluded === false"):
            ctx.assert_true(expected_tok in studio_text, f"Studio HTML missing {expected_tok!r}")

        # Pruned-WAL round-trip: checkpoint + pruneWalArchive(keepSegments=0) + write i2 + non-root dbAdmin backup + restore from that backup
        ctx.assert_eq(srv.api({"action": "checkpoint"}, key=root_tok)[0], 200)
        st_pr, body_pr = srv.api({"action": "pruneWalArchive", "keepSegments": 0}, key=root_tok)
        ctx.assert_eq(st_pr, 200, f"pruneWalArchive failed: {body_pr}")
        ctx.assert_eq(
            srv.api(op("insertOne", col="items", document={"_id": "i2", "v": 2}), key=root_tok)[0],
            200,
        )
        dba_pruned_bk = cli_bk_root / "dba_pruned_bk"
        st_dpb, body_dpb = srv.api({"action": "backup", "destDir": str(dba_pruned_bk)}, key=dba_tok)
        ctx.assert_eq(st_dpb, 200, f"dbAdmin post-prune backup failed: {body_dpb}")
        dpb_manifest = verify_backup_manifest(dba_pruned_bk)
        ctx.assert_eq(dpb_manifest["authIncluded"], False)
        ctx.assert_true(not (dba_pruned_bk / "auth.bdb").exists(), "post-prune dbAdmin backup must NOT copy auth.bdb")
        ctx.assert_true(
            not any(dba_pruned_bk.rglob("auth.bdb")),
            "post-prune dbAdmin backup must NOT contain auth.bdb anywhere under pitr_base",
        )
        ctx.assert_true((dba_pruned_bk / "pitr_base" / "current.json").is_file(), "post-prune dbAdmin backup must retain pitr_base")

        dba_pruned_pitr = cli_bk_root / "dba_pruned_pitr"
        st_dpr, body_dpr = srv.api(
            {"action": "restorePitr", "sourceDir": str(dba_pruned_bk), "destDir": str(dba_pruned_pitr)},
            key=dba_tok,
        )
        ctx.assert_eq(st_dpr, 200, f"restorePitr from post-prune dbAdmin backup failed: {body_dpr}")
        ctx.assert_eq(body_dpr["result"]["authIncluded"], False)
        ctx.assert_true(not any(dba_pruned_pitr.rglob("auth.bdb")), "restored dir must NOT contain auth.bdb")

    # Verify both pre-prune (i1) and post-prune (i2) records survived in the restored data-only DB
    with ctx.server(db=dba_pruned_pitr, name="bk_pruned_restored") as srv_restored:
        st_find, body_find = srv_restored.api(op("find", col="items", filter={}, sort={"_id": 1}))
        ctx.assert_eq(st_find, 200, f"querying restored DB failed: {body_find}")
        ids = [d["_id"] for d in body_find["result"]["documents"]]
        ctx.assert_eq(ids, ["i1", "i2"], f"both pre-prune and post-prune records must survive: {body_find}")

    # 3. CGI mode: fail closed without BLOODB_BACKUP_DIR, reject webroot targets, allow confined backup outside webroot
    webroot = ctx.root / "public_html"
    webroot.mkdir()
    cgi_bk_root = ctx.root / "cgi_backups"
    cgi_bk_root.mkdir()
    st_c0, _, _ = ctx.cgi_call(
        payload={"action": "backup", "destDir": str(cgi_bk_root / "no_env")},
        db=db,
        api_key=root_tok,
        extra_env={"DOCUMENT_ROOT": str(webroot)},
    )
    ctx.assert_eq(st_c0, 403, "CGI backup without BLOODB_BACKUP_DIR must fail closed 403")

    # CGI with BLOODB_BACKUP_DIR pointing inside DOCUMENT_ROOT must fail closed
    st_cw, _, _ = ctx.cgi_call(
        payload={"action": "backup", "destDir": str(webroot / "leak")},
        db=db,
        api_key=root_tok,
        extra_env={"DOCUMENT_ROOT": str(webroot), "BLOODB_BACKUP_DIR": str(webroot)},
    )
    ctx.assert_eq(st_cw, 403, "CGI backup inside DOCUMENT_ROOT must fail 403")

    # CGI with BLOODB_BACKUP_DIR as an unfollowed symlink inside DOCUMENT_ROOT pointing outside must fail closed
    webroot_bk_link = webroot / "backups_link"
    os.symlink(cgi_bk_root, webroot_bk_link)
    st_cwsym, _, _ = ctx.cgi_call(
        payload={"action": "backup", "destDir": "via_webroot_symlink"},
        db=db,
        api_key=root_tok,
        extra_env={"DOCUMENT_ROOT": str(webroot), "BLOODB_BACKUP_DIR": str(webroot_bk_link)},
    )
    ctx.assert_eq(st_cwsym, 403, "CGI backup via symlink residing inside DOCUMENT_ROOT must fail 403")
    st_cwsym_nested, _, _ = ctx.cgi_call(
        payload={"action": "backup", "destDir": "nested_via_webroot_symlink"},
        db=db,
        api_key=root_tok,
        extra_env={"DOCUMENT_ROOT": str(webroot), "BLOODB_BACKUP_DIR": str(webroot_bk_link / "nested")},
    )
    ctx.assert_eq(st_cwsym_nested, 403, "CGI backup via nested path under symlink inside DOCUMENT_ROOT must fail 403")
    deep_bk = cgi_bk_root / "a" / "b"
    deep_bk.mkdir(parents=True)
    webroot_media = webroot / "media"
    os.symlink(deep_bk, webroot_media)
    st_cwsym_dotdot, _, _ = ctx.cgi_call(
        payload={"action": "backup", "destDir": "via_dotdot_bypass"},
        db=db,
        api_key=root_tok,
        extra_env={"DOCUMENT_ROOT": str(webroot), "BLOODB_BACKUP_DIR": f"{webroot_media}/../../a/b/exposed_bk"},
    )
    ctx.assert_eq(st_cwsym_dotdot, 403, "CGI backup via webroot symlink + '..' collapse must fail 403")
    outside_hop = ctx.root / "outside_hop_bk"
    os.symlink(webroot_bk_link, outside_hop)
    st_cwhop, _, _ = ctx.cgi_call(
        payload={"action": "backup", "destDir": "via_outside_hop"},
        db=db,
        api_key=root_tok,
        extra_env={"DOCUMENT_ROOT": str(webroot), "BLOODB_BACKUP_DIR": str(outside_hop)},
    )
    ctx.assert_eq(st_cwhop, 403, "CGI backup via outside symlink hopping through DOCUMENT_ROOT must fail 403")

    # CGI with BLOODB_BACKUP_DIR outside webroot succeeds inside root and rejects webroot destDir
    st_cw2, _, _ = ctx.cgi_call(
        payload={"action": "backup", "destDir": str(webroot / "leak2")},
        db=db,
        api_key=root_tok,
        extra_env={"DOCUMENT_ROOT": str(webroot), "BLOODB_BACKUP_DIR": str(cgi_bk_root)},
    )
    ctx.assert_eq(st_cw2, 403, "CGI backup targeting webroot outside backup root must fail 403")
    cgi_ok_dest = cgi_bk_root / "cgi_snap"
    st_cok, _, body_cok = ctx.cgi_call(
        payload={"action": "backup", "destDir": str(cgi_ok_dest)},
        db=db,
        api_key=root_tok,
        extra_env={"DOCUMENT_ROOT": str(webroot), "BLOODB_BACKUP_DIR": str(cgi_bk_root)},
    )
    ctx.assert_eq(st_cok, 200, f"CGI confined backup failed: {body_cok!r}")
    verify_backup_manifest(cgi_ok_dest)

    # 4. Direct local CLI backup and pitr continue to work without --backup-dir, and report authIncluded=false when no auth.bdb exists
    cli_local_bk = ctx.root / "local_cli_bk"
    cli_local_pitr = ctx.root / "local_cli_pitr"
    ctx.run_cli("backup", "--data", db, "--api-key", root_tok, "--dest", cli_local_bk, allow_codes=(0,))
    cli_m = verify_backup_manifest(cli_local_bk)
    ctx.assert_eq(cli_m["authIncluded"], True)
    ctx.run_cli("pitr", "--data", db, "--dest", cli_local_pitr, allow_codes=(0,))
    ctx.assert_true((cli_local_pitr / "snapshot.bdb").is_file())

    noauth_bk = ctx.root / "noauth_cli_bk"
    noauth_pitr = ctx.root / "noauth_cli_pitr"
    ctx.run_cli("backup", "--data", dba_pruned_pitr, "--dest", noauth_bk, allow_codes=(0,))
    noauth_m = verify_backup_manifest(noauth_bk)
    ctx.assert_eq(noauth_m["authIncluded"], False, "local backup without auth.bdb must report authIncluded: false")
    pitr_proc = ctx.run_cli("pitr", "--data", noauth_bk, "--dest", noauth_pitr, allow_codes=(0,))
    ctx.assert_eq(json.loads(pitr_proc.stdout)["result"]["authIncluded"], False, "local pitr without auth.bdb must report authIncluded: false")


# ---------------------------------------------------------------------------
# Runner CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="e2e_review_suite.py",
        description="Opaque-box 4-tier E2E regression & scenario suite for BlooDB.",
    )
    p.add_argument("binary", nargs="?", default=str(DEFAULT_BINARY), help="Path to bloodb binary (default: dist/bloodb)")
    p.add_argument("--tier", choices=("1", "2", "3", "4", "all"), default="all", help="Select test tier (default: all)")
    p.add_argument("--list", action="store_true", help="List matching tests and exit without running")
    p.add_argument("--filter", default="", help="Run only tests whose name, area, or description contains SUBSTR")
    p.add_argument("--fail-fast", action="store_true", help="Stop on first failure")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="Per-CLI subprocess timeout in seconds")
    p.add_argument("--verbose", action="store_true", help="Print full tracebacks on failure")
    return p


def select_tests(tier: str, substr: str) -> List[TestSpec]:
    needle = substr.lower()
    out: List[TestSpec] = []
    for t in TESTS:
        if tier != "all" and str(t.tier) != tier:
            continue
        if needle and needle not in t.name.lower() and needle not in t.area.lower() and needle not in t.desc.lower():
            continue
        out.append(t)
    return out


def main(argv: List[str]) -> int:
    args = build_arg_parser().parse_args(argv)
    selected = select_tests(args.tier, args.filter)
    if args.list:
        by_tier: Dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}
        for t in selected:
            by_tier[t.tier] += 1
            feats = ",".join(f"#{f}" for f in t.features)
            print(f"[T{t.tier}] [{t.area}] [{feats}] {t.name} — {t.desc}")
        print(
            f"\nTotal listed: {len(selected)} "
            f"(T1={by_tier[1]}, T2={by_tier[2]}, T3={by_tier[3]}, T4={by_tier[4]})"
        )
        return 0

    binary = Path(args.binary).resolve()
    if not binary.is_file():
        print(f"error: BlooDB binary not found: {binary}", file=sys.stderr)
        return 1
    if not os.access(binary, os.X_OK):
        print(f"error: BlooDB binary is not executable: {binary}", file=sys.stderr)
        return 1

    tier_stats: Dict[int, Dict[str, int]] = {
        ti: {"passed": 0, "failed": 0, "skipped": 0} for ti in (1, 2, 3, 4)
    }
    failures: List[Tuple[TestSpec, str]] = []
    t_start = time.monotonic()

    for idx, spec in enumerate(selected, 1):
        label = f"[{idx}/{len(selected)}] [T{spec.tier}:{spec.area}] {spec.name}"
        t0 = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="bloodb-e2e-") as td:
                ctx = TestContext(binary=binary, root=Path(td), timeout=args.timeout)
                spec.fn(ctx)
            dt = time.monotonic() - t0
            tier_stats[spec.tier]["passed"] += 1
            print(f"PASS {label} ({dt:.2f}s)")
        except SkipTest as exc:
            dt = time.monotonic() - t0
            tier_stats[spec.tier]["skipped"] += 1
            print(f"SKIP {label} ({dt:.2f}s) — {exc}")
        except Exception as exc:
            dt = time.monotonic() - t0
            tier_stats[spec.tier]["failed"] += 1
            detail = traceback.format_exc() if args.verbose else f"{type(exc).__name__}: {exc}"
            failures.append((spec, detail))
            print(f"FAIL {label} ({dt:.2f}s) — {exc}")
            if args.fail_fast:
                break

    total_s = time.monotonic() - t_start
    print("\n=== Summary by Tier ===")
    tot_p = tot_f = tot_s = 0
    for ti in (1, 2, 3, 4):
        st = tier_stats[ti]
        tot = st["passed"] + st["failed"] + st["skipped"]
        if tot == 0 and args.tier != "all" and str(ti) != args.tier:
            continue
        print(
            f"Tier {ti}: total={tot} passed={st['passed']} failed={st['failed']} skipped={st['skipped']}"
        )
        tot_p += st["passed"]
        tot_f += st["failed"]
        tot_s += st["skipped"]
    print(f"ALL   : total={tot_p + tot_f + tot_s} passed={tot_p} failed={tot_f} skipped={tot_s} ({total_s:.2f}s)")

    if failures:
        print("\n=== Failure Details ===")
        for spec, detail in failures:
            print(f"--- [T{spec.tier}] {spec.name} ---\n{detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
