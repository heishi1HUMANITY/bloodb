#!/usr/bin/env python3
"""Shared native-vs-WASM parity suite and browser Web Worker verifier (Issue #24).

Runs `wasm/harness/parity_cases.json` against:
  1. Native `dist/bloodb serve --in-memory` (over localhost HTTP `/api`)
  2. `dist/bloodb.wasm` via Node.js (`wasm/harness/run_wasm_parity.mjs`)
  3. Optionally (`--browser`) headless Google Chrome Web Worker (`wasm/harness/index.html`)

Usage:
  python3 scripts/wasm_parity.py [--binary dist/bloodb] [--wasm dist/bloodb.wasm] [--browser] [--screenshot /tmp/wasm.png]
"""

from __future__ import annotations

import argparse
from functools import partial
import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SELECTED_WASM_ROUTE = "/__selected_wasm__/selected.wasm"


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def post_api(url: str, payload: bytes) -> tuple[int, str, Any]:
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            status = int(resp.status)
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        status = int(err.code)
    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        body = None
    return status, raw, body


def run_native_suite(binary: Path, cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cmd = [
        str(binary),
        "serve",
        "--in-memory",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--ready-json",
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready_line = ""
        assert proc.stdout is not None
        for line in proc.stdout:
            s = line.strip()
            if s.startswith("{") and s.endswith("}"):
                ready_line = s
                break
        if not ready_line:
            stderr = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"Native bloodb serve exited without --ready-json ({proc.poll()}): {stderr}")
        ready = json.loads(ready_line)
        base_url = ready.get("httpUrl") or f"http://127.0.0.1:{int(ready['httpPort'])}"
        api_url = f"{base_url.rstrip('/')}/api"
        results = []
        for tc in cases:
            raw_req = tc["raw"].encode("utf-8") if "raw" in tc else json.dumps(tc["request"]).encode("utf-8")
            t0 = time.perf_counter()
            status, body_text, body = post_api(api_url, raw_req)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            results.append(
                {
                    "name": tc["name"],
                    "status": status,
                    "body": body,
                    "bodyText": body_text,
                    "elapsedMs": round(elapsed_ms, 3),
                }
            )
        return results
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def run_wasm_node_suite(wasm_path: Path, cases_path: Path) -> dict[str, Any]:
    runner = REPO_ROOT / "wasm" / "harness" / "run_wasm_parity.mjs"
    proc = subprocess.run(
        ["node", str(runner), "--wasm", str(wasm_path), "--cases", str(cases_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"WASM Node runner failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout)


def _normalize_elapsed_us_field(container: dict[str, Any]) -> dict[str, Any]:
    if "elapsedUs" not in container:
        return container
    v = container["elapsedUs"]
    if not (isinstance(v, int) and not isinstance(v, bool) and v >= 0):
        raise AssertionError(f"Expected non-negative integer elapsedUs, got {v!r}")
    out = dict(container)
    out["elapsedUs"] = "<elapsedUs>"
    return out


def normalize_for_parity(obj: Any) -> Any:
    """Mask only command-level query timing metadata (`result.elapsedUs` and
    `result.stats.elapsedUs`), preserving all stored user document fields."""
    if not isinstance(obj, dict):
        return obj
    result = obj.get("result")
    if not isinstance(result, dict):
        return obj

    norm_result = _normalize_elapsed_us_field(result)
    stats = norm_result.get("stats")
    if isinstance(stats, dict) and "elapsedUs" in stats:
        norm_result = dict(norm_result)
        norm_result["stats"] = _normalize_elapsed_us_field(stats)

    if norm_result is result:
        return obj
    out = dict(obj)
    out["result"] = norm_result
    return out


def compare_results(native_results: list[dict[str, Any]], wasm_results: list[dict[str, Any]]) -> list[str]:
    mismatches = []
    if len(native_results) != len(wasm_results):
        return [f"Case count mismatch: native={len(native_results)} vs wasm={len(wasm_results)}"]
    for nat, wasm in zip(native_results, wasm_results):
        name = nat["name"]
        if nat["status"] != wasm["status"]:
            mismatches.append(f"[{name}] status mismatch: native={nat['status']} vs wasm={wasm['status']}")
            continue
        nat_norm = normalize_for_parity(nat["body"])
        wasm_norm = normalize_for_parity(wasm["body"])
        if nat_norm != wasm_norm:
            mismatches.append(
                f"[{name}] JSON body mismatch:\n  native: {json.dumps(nat_norm, sort_keys=True)}\n  wasm  : {json.dumps(wasm_norm, sort_keys=True)}"
            )
    return mismatches


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(
        self,
        *args: Any,
        selected_wasm_route: str | None = None,
        selected_wasm_path: Path | None = None,
        **kwargs: Any,
    ) -> None:
        self._selected_wasm_route = selected_wasm_route
        self._selected_wasm_path = selected_wasm_path
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def guess_type(self, path: str) -> str:
        if path.endswith(".wasm"):
            return "application/wasm"
        if path.endswith(".mjs"):
            return "application/javascript"
        return super().guess_type(path)

    def _maybe_serve_selected_wasm(self, *, head_only: bool) -> bool:
        if not self._selected_wasm_route or self._selected_wasm_path is None:
            return False
        req_path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        selected_route = urllib.parse.unquote(self._selected_wasm_route)
        if req_path != selected_route:
            return False
        data = self._selected_wasm_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/wasm")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if not head_only:
            self.wfile.write(data)
        return True

    def do_GET(self) -> None:
        if self._maybe_serve_selected_wasm(head_only=False):
            return
        super().do_GET()

    def do_HEAD(self) -> None:
        if self._maybe_serve_selected_wasm(head_only=True):
            return
        super().do_HEAD()


def build_browser_harness_url(
    port: int,
    wasm_path: Path,
    repo_root: Path = REPO_ROOT,
) -> tuple[str, str | None]:
    resolved_wasm = wasm_path.resolve()
    resolved_root = repo_root.resolve()
    try:
        rel = resolved_wasm.relative_to(resolved_root)
        wasm_route = "/" + "/".join(urllib.parse.quote(part, safe="") for part in rel.parts)
        override_route: str | None = None
    except ValueError:
        wasm_route = SELECTED_WASM_ROUTE
        override_route = SELECTED_WASM_ROUTE
    query = urllib.parse.urlencode({"deterministic": "1", "wasm": wasm_route})
    return f"http://127.0.0.1:{port}/wasm/harness/index.html?{query}", override_route


def run_browser_worker_check(
    wasm_path: Path,
    cases: list[dict[str, Any]],
    native_results: list[dict[str, Any]],
    screenshot_path: str | None,
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    port = find_free_port()
    url, override_route = build_browser_harness_url(port, wasm_path, REPO_ROOT)
    handler = partial(
        QuietHandler,
        directory=str(REPO_ROOT),
        selected_wasm_route=override_route,
        selected_wasm_path=wasm_path.resolve() if override_route else None,
    )
    httpd = socketserver.TCPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path="/usr/bin/google-chrome",
                headless=True,
                args=["--no-sandbox", "--disable-gpu"],
            )
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(url, wait_until="networkidle")
            page.wait_for_function("() => Boolean(window.__bloodbHarness)", timeout=15000)

            init_text = page.locator("#init-metric").inner_text()
            browser_results = page.evaluate(
                """async (cases) => {
                    const out = [];
                    for (const tc of cases) {
                        const req = Object.prototype.hasOwnProperty.call(tc, "raw") ? tc.raw : tc.request;
                        const res = await window.__bloodbHarness.rpc({ type: "exec", request: req });
                        out.push({ name: tc.name, status: res.status, body: res.body, elapsedMs: Number(res.elapsedMs.toFixed(3)) });
                    }
                    const resetRes = await window.__bloodbHarness.rpc({ type: "reset" });
                    const afterReset = await window.__bloodbHarness.rpc({
                        type: "exec",
                        request: { action: "countDocuments", collection: "products", filter: {} }
                    });
                    const trapRes = await window.__bloodbHarness.rpc({ type: "trap_test" });
                    return { results: out, resetRes, afterReset, trapRes };
                }""",
                cases,
            )

            mismatches = compare_results(native_results, browser_results["results"])
            if mismatches:
                raise AssertionError("Browser Web Worker parity mismatch:\n" + "\n".join(mismatches))
            if browser_results["afterReset"]["body"]["result"]["count"] != 0:
                raise AssertionError("Browser Web Worker reset did not clear state")
            if not browser_results["trapRes"]["trapped"]:
                raise AssertionError("Browser Web Worker trap recovery check failed")

            # Run visual demo button so screenshot shows live Worker state + aggregation JSON output.
            page.click("#btn-demo")
            page.wait_for_function(
                "() => document.getElementById('log').textContent.includes('Full demo suite completed cleanly.')",
                timeout=15000,
            )
            if screenshot_path:
                page.screenshot(path=screenshot_path, full_page=True)

            browser.close()
            return {
                "browser": "Google Chrome (headless Web Worker)",
                "initMetricText": init_text,
                "casesPassed": len(browser_results["results"]),
                "resetMs": round(float(browser_results["resetRes"]["resetMs"]), 3),
                "trapRecoverMs": round(float(browser_results["trapRes"]["recoverMs"]), 3),
                "screenshot": screenshot_path,
            }
    finally:
        httpd.shutdown()
        httpd.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Native vs WASM parity verification suite")
    parser.add_argument("--binary", default="dist/bloodb", help="Path to native bloodb binary")
    parser.add_argument("--wasm", default="dist/bloodb.wasm", help="Path to compiled bloodb.wasm")
    parser.add_argument("--cases", default="wasm/harness/parity_cases.json", help="Path to shared parity cases JSON")
    parser.add_argument("--browser", action="store_true", help="Also run headless Chrome Web Worker parity check")
    parser.add_argument("--screenshot", default=None, help="Optional screenshot output path in --browser mode")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args()

    binary = (REPO_ROOT / args.binary) if not Path(args.binary).is_absolute() else Path(args.binary)
    wasm_path = (REPO_ROOT / args.wasm) if not Path(args.wasm).is_absolute() else Path(args.wasm)
    cases_path = (REPO_ROOT / args.cases) if not Path(args.cases).is_absolute() else Path(args.cases)

    if not binary.is_file():
        print(f"ERROR: native binary not found: {binary}. Run `blood run scripts/build.blood` first.", file=sys.stderr)
        return 2
    if not wasm_path.is_file():
        print(f"ERROR: wasm module not found: {wasm_path}. Run `python3 scripts/build_wasm.py` first.", file=sys.stderr)
        return 2

    suite = json.loads(cases_path.read_text(encoding="utf-8"))
    cases = suite["cases"]

    native_results = run_native_suite(binary, cases)
    wasm_report = run_wasm_node_suite(wasm_path, cases_path)
    mismatches = compare_results(native_results, wasm_report["results"])
    if mismatches:
        print("PARITY FAILURE:", file=sys.stderr)
        for m in mismatches:
            print("  " + m, file=sys.stderr)
        return 1

    browser_report = None
    if args.browser:
        browser_report = run_browser_worker_check(wasm_path, cases, native_results, args.screenshot)

    summary = {
        "ok": True,
        "casesCount": len(cases),
        "nativeAvgExecMs": round(sum(r["elapsedMs"] for r in native_results) / len(native_results), 3),
        "wasm": {
            "sizes": wasm_report["sizes"],
            "timing": wasm_report["timing"],
            "checks": wasm_report["checks"],
        },
        "browser": browser_report,
    }

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"PASS: {len(cases)}/{len(cases)} native-vs-WASM parity cases matched identically.")
        print(f"  Raw / Gzip-9 / Brotli-11 : {wasm_report['sizes']['rawMiB']} / {wasm_report['sizes']['gzipMiB']} / {wasm_report['sizes']['brotliMiB']} MiB")
        print(f"  Cold Init / Reset / Exec : {wasm_report['timing']['coldInitMs']} ms / {wasm_report['timing']['resetMs']} ms / {wasm_report['timing']['avgExecMs']} ms avg")
        print(f"  Trap recovery / Live FFI : ok={wasm_report['checks']['trapRecovered']} / ok={wasm_report['checks']['liveHostImportsOk']}")
        if browser_report:
            print(f"  Browser Web Worker       : PASS ({browser_report['casesPassed']} cases, {browser_report['initMetricText']}, reset={browser_report['resetMs']} ms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
