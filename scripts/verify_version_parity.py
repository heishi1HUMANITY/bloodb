#!/usr/bin/env python3
"""Verify static and full-surface runtime version parity for BlooDB.

Static mode (default):
  Checks that synchronized release artifacts (`app/bloodb/package.blood`,
  `packages/doc/doc.blood` (`BLOODB_VERSION`), and `npm/package.json`) all
  declare the exact same valid semver version. Also validates measured
  compatibility provenance in `benchmarks/results/compat_coverage.json`
  fail-closed (must be valid JSON with a valid semver `bloodb_version`) and
  reports staleness when it was measured on an earlier BlooDB version.
  Pass `--strict-provenance` to require measured compatibility provenance to
  match `app/bloodb/package.blood` (release-time gate).

Runtime mode (`--binary <path>`):
  Runs all static checks, then probes the built `bloodb` binary across every
  user-facing surface:
    - CLI `--version` and `--help`
    - CGI `/health`
    - Server `--ready-json`
    - HTTP `/health`
    - Studio HTML badge (`GET /`)
    - RPC `ping`, `health`, and `stats` (`POST /api`)
    - MongoDB Wire `buildInfo` (`OP_MSG`)
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import queue
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pr  # noqa: E402

REPO_ROOT = pr.REPO_ROOT

DOC_VERSION_RE = re.compile(
    r'(?m)^\s*pub\s+const\s+BLOODB_VERSION\s*:\s*str\s*=\s*"([^"]+)"'
)

CGI_STRIP_VARS = (
    "GATEWAY_INTERFACE",
    "REQUEST_METHOD",
    "SCRIPT_NAME",
    "PATH_INFO",
    "QUERY_STRING",
    "CONTENT_LENGTH",
    "CONTENT_TYPE",
    "HTTP_ACCEPT",
    "HTTP_AUTHORIZATION",
    "HTTP_X_API_KEY",
    "BLOODB_DATA_DIR",
    "BLOODB_API_KEY",
)


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in CGI_STRIP_VARS:
        env.pop(key, None)
    return env


def read_doc_version(repo_root: Path = REPO_ROOT) -> str:
    doc_file = repo_root / "packages" / "doc" / "doc.blood"
    if not doc_file.is_file():
        raise FileNotFoundError(f"packages/doc/doc.blood not found: {doc_file}")
    text = doc_file.read_text(encoding="utf-8")
    matches = DOC_VERSION_RE.findall(text)
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly 1 pub const BLOODB_VERSION in {doc_file}, found {len(matches)}"
        )
    ver = matches[0]
    if not pr.SEMVER_RE.fullmatch(ver):
        raise ValueError(f"Invalid BLOODB_VERSION in {doc_file}: {ver!r}")
    return ver


def read_npm_version(repo_root: Path = REPO_ROOT) -> str:
    npm_file = repo_root / "npm" / "package.json"
    if not npm_file.is_file():
        raise FileNotFoundError(f"npm/package.json not found: {npm_file}")
    try:
        data = json.loads(npm_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in {npm_file}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {npm_file}")
    ver = data.get("version")
    if not isinstance(ver, str) or not pr.SEMVER_RE.fullmatch(ver):
        raise ValueError(f"Invalid version in {npm_file}: {ver!r}")
    return ver


def read_compat_coverage_provenance(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    compat_file = repo_root / "benchmarks" / "results" / "compat_coverage.json"
    if not compat_file.is_file():
        raise FileNotFoundError(
            f"benchmarks/results/compat_coverage.json not found: {compat_file}"
        )
    try:
        data = json.loads(compat_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in {compat_file}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {compat_file}")
    ver = data.get("bloodb_version")
    if not isinstance(ver, str) or not pr.SEMVER_RE.fullmatch(ver):
        raise ValueError(f"Invalid bloodb_version in {compat_file}: {ver!r}")
    prov: dict[str, Any] = {"bloodb_version": ver}
    if isinstance(data.get("bloodb_commit"), str) and data["bloodb_commit"].strip():
        prov["bloodb_commit"] = data["bloodb_commit"].strip()
    if isinstance(data.get("last_verified_date"), str) and data["last_verified_date"].strip():
        prov["last_verified_date"] = data["last_verified_date"].strip()
    return prov


def read_compat_coverage_version(repo_root: Path = REPO_ROOT) -> str:
    return str(read_compat_coverage_provenance(repo_root)["bloodb_version"])


def check_static_parity(
    repo_root: Path = REPO_ROOT,
    *,
    strict_provenance: bool = False,
) -> dict[str, Any]:
    pkg_ver = pr.read_package_version(repo_root)
    if not pr.SEMVER_RE.fullmatch(pkg_ver):
        raise ValueError(f"Invalid version in app/bloodb/package.blood: {pkg_ver!r}")

    sources = {
        "app/bloodb/package.blood": pkg_ver,
        "packages/doc/doc.blood": read_doc_version(repo_root),
        "npm/package.json": read_npm_version(repo_root),
    }

    mismatches = [
        f"{name}={ver!r} (expected {pkg_ver!r})"
        for name, ver in sources.items()
        if ver != pkg_ver
    ]
    if mismatches:
        raise ValueError(
            "Static version mismatch against app/bloodb/package.blood: "
            + ", ".join(mismatches)
        )

    compat_prov = read_compat_coverage_provenance(repo_root)
    compat_ver = compat_prov["bloodb_version"]
    compat_matches = compat_ver == pkg_ver
    compat_prov["matches_product_version"] = compat_matches

    provenance_warnings: list[str] = []
    if not compat_matches:
        msg = (
            f"benchmarks/results/compat_coverage.json={compat_ver!r} "
            f"(measured provenance differs from app/bloodb/package.blood {pkg_ver!r})"
        )
        if strict_provenance:
            raise ValueError(
                "Strict provenance mismatch against app/bloodb/package.blood: " + msg
            )
        provenance_warnings.append(msg)

    return {
        "version": pkg_ver,
        "sources": sources,
        "provenance": {
            "benchmarks/results/compat_coverage.json": compat_prov,
        },
        "provenance_warnings": provenance_warnings,
    }


def _bson_encode_doc(doc: dict[str, Any]) -> bytes:
    parts: list[bytes] = []
    for key, val in doc.items():
        kbytes = key.encode("utf-8") + b"\x00"
        if isinstance(val, str):
            vbytes = val.encode("utf-8") + b"\x00"
            parts.append(b"\x02" + kbytes + struct.pack("<i", len(vbytes)) + vbytes)
        elif isinstance(val, bool):
            parts.append(b"\x08" + kbytes + (b"\x01" if val else b"\x00"))
        elif isinstance(val, int):
            parts.append(b"\x10" + kbytes + struct.pack("<i", val))
        else:
            raise TypeError(f"Unsupported BSON value type for {key}: {type(val)!r}")
    body = b"".join(parts) + b"\x00"
    return struct.pack("<i", len(body) + 4) + body


def _bson_decode_doc(buf: bytes, offset: int = 0) -> tuple[dict[str, Any], int]:
    if offset + 4 > len(buf):
        raise ValueError("Truncated BSON document length")
    size = struct.unpack_from("<i", buf, offset)[0]
    end = offset + size
    if size < 5 or end > len(buf):
        raise ValueError(f"Invalid BSON document size: {size}")
    pos = offset + 4
    out: dict[str, Any] = {}
    while pos < end - 1:
        btype = buf[pos]
        pos += 1
        nul = buf.index(0, pos, end)
        key = buf[pos:nul].decode("utf-8")
        pos = nul + 1
        if btype == 0x01:
            out[key] = struct.unpack_from("<d", buf, pos)[0]
            pos += 8
        elif btype == 0x02:
            slen = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
            out[key] = buf[pos : pos + slen - 1].decode("utf-8")
            pos += slen
        elif btype == 0x03:
            val, pos = _bson_decode_doc(buf, pos)
            out[key] = val
        elif btype == 0x04:
            val, pos = _bson_decode_doc(buf, pos)
            out[key] = [val[k] for k in sorted(val, key=int)]
        elif btype == 0x08:
            out[key] = buf[pos] != 0
            pos += 1
        elif btype == 0x0A:
            out[key] = None
        elif btype == 0x10:
            out[key] = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
        elif btype == 0x12:
            out[key] = struct.unpack_from("<q", buf, pos)[0]
            pos += 8
        else:
            raise ValueError(f"Unsupported BSON type {btype:#x} for key {key!r}")
    return out, end


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    chunks: list[bytes] = []
    got = 0
    while got < n:
        chunk = sock.recv(n - got)
        if not chunk:
            raise EOFError("Mongo wire socket closed unexpectedly")
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def _probe_wire_build_info(port: int, timeout: float = 5.0) -> dict[str, Any]:
    bson_body = _bson_encode_doc({"buildInfo": 1, "$db": "admin"})
    payload = struct.pack("<I", 0) + b"\x00" + bson_body
    pkt = struct.pack("<iiii", 16 + len(payload), 1, 0, 2013) + payload
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(pkt)
        hdr = _recv_exact(sock, 16)
        msg_len, _rid, _rto, opcode = struct.unpack("<iiii", hdr)
        if opcode != 2013:
            raise ValueError(f"Expected OP_MSG reply (2013), got opcode {opcode}")
        rest = _recv_exact(sock, msg_len - 16)
        doc, _ = _bson_decode_doc(rest, 5)
        return doc


def _http_get_text(url: str, timeout: float = 5.0) -> tuple[int, str]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8")


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
    raw = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise ValueError(f"POST {url} returned HTTP {resp.status}")
        return json.loads(resp.read().decode("utf-8"))


def _probe_cgi_health(binary: Path, cgi_dir: Path, expected_engine: str) -> str:
    env = _clean_env()
    env.update(
        {
            "GATEWAY_INTERFACE": "CGI/1.1",
            "REQUEST_METHOD": "GET",
            "HTTP_ACCEPT": "application/json",
            "BLOODB_DATA_DIR": str(cgi_dir),
        }
    )
    proc = subprocess.run(
        [str(binary), "cgi"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(
            f"CGI /health exited {proc.returncode}: stderr={proc.stderr.strip()!r}"
        )
    out = proc.stdout
    sep = "\r\n\r\n" if "\r\n\r\n" in out else "\n\n"
    if sep not in out:
        raise ValueError(f"Malformed CGI response (missing header separator): {out!r}")
    _headers, body = out.split(sep, 1)
    doc = json.loads(body)
    if not doc.get("ok"):
        raise ValueError(f"CGI /health returned ok!=true: {doc!r}")
    engine = doc.get("result", {}).get("engine")
    if engine != expected_engine:
        raise ValueError(
            f"CGI /health engine mismatch: got {engine!r}, expected {expected_engine!r}"
        )
    return engine


def _read_ready_json_line(proc: subprocess.Popen[str], timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    assert proc.stdout is not None
    stdout = proc.stdout
    result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def _reader() -> None:
        try:
            line = stdout.readline()
            if line:
                result_queue.put(("line", line))
            else:
                result_queue.put(("eof", ""))
        except Exception as exc:  # noqa: BLE001
            result_queue.put(("error", exc))

    reader_thread = threading.Thread(
        target=_reader,
        name="bloodb-ready-json-reader",
        daemon=True,
    )
    reader_thread.start()

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Timed out waiting for --ready-json line from bloodb serve")

    try:
        kind, payload = result_queue.get(timeout=remaining)
    except queue.Empty as exc:
        raise TimeoutError("Timed out waiting for --ready-json line from bloodb serve") from exc

    if kind == "line":
        return json.loads(payload.strip())
    if kind == "error":
        raise payload

    wait_budget = max(0.0, min(deadline - time.monotonic(), 1.0))
    if proc.poll() is None and wait_budget > 0:
        try:
            proc.wait(timeout=wait_budget)
        except subprocess.TimeoutExpired:
            pass
    if proc.poll() is not None:
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        raise ValueError(
            f"bloodb serve exited early ({proc.returncode}) before --ready-json: {stderr.strip()!r}"
        )
    raise ValueError("bloodb serve closed stdout before emitting --ready-json")


def check_runtime_parity(binary: Path, expected_version: str) -> dict[str, Any]:
    if not binary.is_file():
        raise FileNotFoundError(f"Binary not found: {binary}")

    env = _clean_env()
    expected_cli_ver = f"bloodb {expected_version}"
    expected_engine = f"BlooDB {expected_version}"
    expected_wire_ver = f"7.0.0-bloodb-{expected_version}"
    expected_badge = f'<span class="badge">v{expected_version}</span>'
    checks: dict[str, str] = {}

    # 1. CLI --version
    ver_proc = subprocess.run(
        [str(binary), "--version"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if ver_proc.returncode != 0:
        raise ValueError(f"CLI --version exited {ver_proc.returncode}: {ver_proc.stderr.strip()!r}")
    got_cli_ver = ver_proc.stdout.strip()
    if got_cli_ver != expected_cli_ver:
        raise ValueError(
            f"CLI --version mismatch: got {got_cli_ver!r}, expected {expected_cli_ver!r}"
        )
    checks["cli_version"] = got_cli_ver

    # 2. CLI --help
    help_proc = subprocess.run(
        [str(binary), "--help"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if help_proc.returncode != 0:
        raise ValueError(f"CLI --help exited {help_proc.returncode}: {help_proc.stderr.strip()!r}")
    first_help_line = help_proc.stdout.splitlines()[0] if help_proc.stdout else ""
    if not first_help_line.startswith(f"{expected_engine} "):
        raise ValueError(
            f"CLI --help banner mismatch: got {first_help_line!r}, expected prefix {expected_engine + ' '!r}"
        )
    checks["cli_help"] = first_help_line

    with tempfile.TemporaryDirectory(prefix="bloodb_ver_parity_") as tmp:
        tmp_path = Path(tmp)
        cgi_dir = tmp_path / "cgi_db"
        cgi_dir.mkdir(parents=True, exist_ok=True)

        # 3. CGI /health
        checks["cgi_health"] = _probe_cgi_health(binary, cgi_dir, expected_engine)

        # 4. Live server (--ready-json, HTTP /health, Studio HTML, RPC ping/health/stats, Wire buildInfo)
        proc = subprocess.Popen(
            [
                str(binary),
                "serve",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--mongo-port",
                "0",
                "--in-memory",
                "--ready-json",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready = _read_ready_json_line(proc)
            if ready.get("ready") is not True:
                raise ValueError(f"--ready-json missing ready=true: {ready!r}")
            if ready.get("version") != expected_version:
                raise ValueError(
                    f"--ready-json version mismatch: got {ready.get('version')!r}, expected {expected_version!r}"
                )
            checks["ready_json"] = ready["version"]

            http_url = ready["httpUrl"]
            mongo_port = int(ready["mongoPort"])

            # HTTP /health
            st, health_raw = _http_get_text(f"{http_url}/health")
            if st != 200:
                raise ValueError(f"HTTP /health returned status {st}")
            health_doc = json.loads(health_raw)
            health_engine = health_doc.get("result", {}).get("engine")
            if health_engine != expected_engine:
                raise ValueError(
                    f"HTTP /health engine mismatch: got {health_engine!r}, expected {expected_engine!r}"
                )
            checks["http_health"] = health_engine

            # Studio HTML badge
            st_html, studio_html = _http_get_text(f"{http_url}/")
            if st_html != 200:
                raise ValueError(f"Studio GET / returned status {st_html}")
            if expected_badge not in studio_html:
                raise ValueError(
                    f"Studio HTML missing expected version badge {expected_badge!r}"
                )
            checks["studio_html_badge"] = expected_badge

            # RPC ping, health, stats
            for action in ("ping", "health", "stats"):
                rpc_doc = _http_post_json(f"{http_url}/api", {"action": action})
                if not rpc_doc.get("ok"):
                    raise ValueError(f"RPC {action} returned ok!=true: {rpc_doc!r}")
                rpc_engine = rpc_doc.get("result", {}).get("engine")
                if rpc_engine != expected_engine:
                    raise ValueError(
                        f"RPC {action} engine mismatch: got {rpc_engine!r}, expected {expected_engine!r}"
                    )
                checks[f"rpc_{action}"] = rpc_engine

            # Wire buildInfo
            binfo = _probe_wire_build_info(mongo_port)
            if binfo.get("version") != expected_wire_ver:
                raise ValueError(
                    f"Wire buildInfo version mismatch: got {binfo.get('version')!r}, expected {expected_wire_ver!r}"
                )
            if binfo.get("bloodbVersion") != expected_version:
                raise ValueError(
                    f"Wire buildInfo bloodbVersion mismatch: got {binfo.get('bloodbVersion')!r}, expected {expected_version!r}"
                )
            checks["wire_build_info"] = f"{binfo['version']} ({binfo['bloodbVersion']})"
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    return {"version": expected_version, "binary": str(binary), "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify BlooDB static and runtime version parity."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Path to the bloodb repository root (default: auto-detected).",
    )
    parser.add_argument(
        "--binary",
        type=Path,
        default=None,
        help="Optional path to built bloodb binary to run full-surface runtime checks.",
    )
    parser.add_argument(
        "--strict-provenance",
        action="store_true",
        help="Require measured compatibility provenance in benchmarks/results/compat_coverage.json to match app/bloodb/package.blood.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON summary.",
    )
    args = parser.parse_args(argv)

    try:
        static_res = check_static_parity(
            args.repo_root,
            strict_provenance=args.strict_provenance,
        )
        summary: dict[str, Any] = {"static": static_res}
        if args.binary is not None:
            bin_path = args.binary if args.binary.is_absolute() else (Path.cwd() / args.binary)
            summary["runtime"] = check_runtime_parity(bin_path, static_res["version"])
    except Exception as exc:  # noqa: BLE001
        print(f"[VERSION PARITY FAIL] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        ver = static_res["version"]
        n_sync = len(static_res["sources"])
        compat_ver = static_res["provenance"]["benchmarks/results/compat_coverage.json"][
            "bloodb_version"
        ]
        if "runtime" in summary:
            n_checks = len(summary["runtime"]["checks"])
            print(
                f"[VERSION PARITY OK] static ({n_sync} synchronized files) + runtime ({n_checks} surfaces) "
                f"match v{ver} (compat provenance: v{compat_ver})"
            )
        else:
            print(
                f"[VERSION PARITY OK] static ({n_sync} synchronized files) match v{ver} "
                f"(compat provenance: v{compat_ver})"
            )
        for warn in static_res.get("provenance_warnings", []):
            print(f"[PROVENANCE NOTICE] {warn}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
