#!/usr/bin/env python3
"""Headless Chrome E2E verification for the BlooDB official website & WASM Playground.

Usage:
  python3 scripts/verify_site_e2e.py [--wasm dist/bloodb.wasm] [--screenshots-dir /tmp/site_screenshots]
"""

from __future__ import annotations

import argparse
from functools import partial
import http.server
import json
from pathlib import Path
import shutil
import socketserver
import sys
import threading
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = REPO_ROOT / "site"

EXPECTED_PRESETS = [
    ("crud", '"count": 2'),
    ("aggregation", '"categoryCount": 2'),
    ("indexes", "IXSCAN(idx_service_latency)"),
    ("text_search", "BlooDB WebAssembly 全文検索エンジン"),
    ("vector_search", '"similarity"'),
    ("bson_ejson", '"$numberDecimal": "48500"'),
]


class SiteHTTPHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def guess_type(self, path: str) -> str:
        if path.endswith(".wasm"):
            return "application/wasm"
        if path.endswith(".mjs"):
            return "application/javascript"
        return super().guess_type(path)


class ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_site_server(site_dir: Path) -> tuple[ReusableTCPServer, int, threading.Thread]:
    handler = partial(SiteHTTPHandler, directory=str(site_dir))
    server = ReusableTCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def run_e2e(wasm_path: Path, screenshots_dir: Path | None) -> int:
    from playwright.sync_api import sync_playwright

    staged_wasm = SITE_DIR / "wasm" / "bloodb.wasm"
    if not staged_wasm.is_file():
        if not wasm_path.is_file():
            print(f"ERROR: WASM binary not found at {wasm_path}", file=sys.stderr)
            return 2
        staged_wasm.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(wasm_path, staged_wasm)

    if screenshots_dir is not None:
        screenshots_dir.mkdir(parents=True, exist_ok=True)

    server, port, _thread = start_site_server(SITE_DIR)
    url = f"http://127.0.0.1:{port}/index.html"
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        with sync_playwright() as p:
            chrome_path = shutil.which("google-chrome") or "/usr/bin/google-chrome"
            launch_kwargs: dict[str, Any] = {"headless": True, "args": ["--no-sandbox"]}
            if Path(chrome_path).is_file():
                launch_kwargs["executable_path"] = chrome_path
            browser = p.chromium.launch(**launch_kwargs)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(url, wait_until="networkidle")

            # 1. Verify WASM Playground initializes live in Web Worker and runs initial preset
            page.wait_for_function(
                "() => document.getElementById('pg-status-text')?.textContent?.includes('Live WASM · Ready')",
                timeout=15000,
            )
            page.wait_for_function(
                "() => document.getElementById('pg-json-output')?.textContent?.includes('\"count\": 2')",
                timeout=15000,
            )
            status_text = page.locator("#pg-status-text").inner_text()
            print(f"[PASS] Playground initialized: {status_text}")

            # 2. Verify Hero, Non-Production Notice, and Compatibility Dashboard (127 features)
            hero_h1 = page.locator("h1").inner_text()
            assert "6.5 MiB" in hero_h1, f"Unexpected H1: {hero_h1}"
            notice_text = page.locator(".notice-box").inner_text()
            assert "Non-Production Notice" in notice_text
            page.wait_for_function(
                "() => document.getElementById('compat-result-meta')?.textContent?.includes('127 of 127')",
                timeout=10000,
            )
            print("[PASS] Compatibility Dashboard loaded 127/127 features")

            # Test compatibility search filter
            page.fill("#compat-search", "$lookup")
            page.wait_for_function(
                "() => document.querySelectorAll('#compat-table-body tr').length >= 1 && !document.getElementById('compat-result-meta').textContent.includes('127 of 127')",
                timeout=5000,
            )
            page.fill("#compat-search", "")
            print("[PASS] Compatibility search & filter interactive")

            # 3. Execute all 6 Playground presets live in WebAssembly Web Worker
            for preset_id, expected_substr in EXPECTED_PRESETS:
                btn = page.locator(f'.preset-btn[data-preset-id="{preset_id}"]')
                btn.click()
                page.wait_for_function(
                    "(want) => (document.getElementById('pg-json-output')?.textContent || '').includes(want)",
                    arg=expected_substr,
                    timeout=15000,
                )
                steps_ok = page.evaluate(
                    "() => Array.from(document.querySelectorAll('.step-chip')).every(el => el.textContent.includes('OK'))"
                )
                assert steps_ok, f"Not all steps succeeded for preset {preset_id}"
                timing = page.locator("#pg-timing").inner_text()
                print(f"[PASS] Preset '{preset_id}' executed live in WASM ({timing})")

            # 4. Verify JSON / Table view toggle
            page.locator("#pg-tab-table").click()
            assert not page.locator("#pg-panel-table").evaluate("el => el.classList.contains('hidden')")
            row_count = page.locator("#pg-panel-table tbody tr").count()
            assert row_count >= 1, "Expected rows in Table output view"
            print(f"[PASS] Table output inspector rendered {row_count} row(s)")
            page.locator("#pg-tab-json").click()

            # 5. Verify one-click Reset Session clears in-memory WASM state
            page.locator("#pg-reset-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('pg-timing')?.textContent || '').includes('Reset in')",
                timeout=10000,
            )
            # Query the previously populated 'ledger' collection after reset -> must be empty
            page.fill("#pg-editor", json.dumps({"action": "countDocuments", "collection": "ledger", "filter": {}}))
            page.locator("#pg-run-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('pg-json-output')?.textContent || '').includes('\"count\": 0')",
                timeout=10000,
            )
            print("[PASS] Reset Session cleanly wiped in-memory WASM state (count: 0)")

            # Restore CRUD preset for clean screenshots
            page.locator('.preset-btn[data-preset-id="crud"]').click()
            page.wait_for_function(
                "() => (document.getElementById('pg-json-output')?.textContent || '').includes('\"count\": 2')",
                timeout=10000,
            )

            # 6. Verify Docs tabs keyboard/click switching
            page.locator("#doc-tab-migration").click()
            assert not page.locator("#doc-panel-migration").evaluate("el => el.classList.contains('hidden')")
            page.locator("#doc-tab-architecture").click()
            assert not page.locator("#doc-panel-architecture").evaluate("el => el.classList.contains('hidden')")
            page.locator("#doc-tab-quickstart").click()
            print("[PASS] Documentation ARIA tabs switch cleanly")

            # 7. Basic WCAG 2.2 AA structural & reflow checks
            a11y = page.evaluate("""() => {
                const skip = document.querySelector('a.skip-link[href="#main-content"]');
                const main = document.querySelector('main#main-content');
                const nav = document.querySelector('nav[aria-label]');
                const header = document.querySelector('header');
                const footer = document.querySelector('footer');
                const h1Count = document.querySelectorAll('h1').length;
                const overflowDesktop = document.documentElement.scrollWidth > window.innerWidth;
                return {
                    hasSkip: Boolean(skip),
                    hasMain: Boolean(main),
                    hasNav: Boolean(nav),
                    hasHeader: Boolean(header),
                    hasFooter: Boolean(footer),
                    h1Count,
                    overflowDesktop
                };
            }""")
            assert all([a11y["hasSkip"], a11y["hasMain"], a11y["hasNav"], a11y["hasHeader"], a11y["hasFooter"]]), f"Missing landmarks: {a11y}"
            assert a11y["h1Count"] == 1, f"Expected 1 H1, found {a11y['h1Count']}"
            assert not a11y["overflowDesktop"], "Horizontal overflow detected at 1280px"
            print("[PASS] Semantic landmarks, single H1, and desktop layout verified")

            # Capture screenshots (dark hero, playground, compatibility top, light hero)
            if screenshots_dir is not None:
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(screenshots_dir / "site-hero-dark.png"))
                page.evaluate("document.getElementById('playground').scrollIntoView({ block: 'start' })")
                page.screenshot(path=str(screenshots_dir / "site-playground-dark.png"))
                page.evaluate("document.getElementById('compatibility').scrollIntoView({ block: 'start' })")
                page.screenshot(path=str(screenshots_dir / "site-compat-dark.png"))

                # Test Light Mode toggle and capture light screenshot
                page.evaluate("window.scrollTo(0, 0)")
                page.locator("#theme-toggle").click()
                assert page.evaluate("document.documentElement.dataset.theme === 'light'")
                page.screenshot(path=str(screenshots_dir / "site-hero-light.png"))
                page.locator("#theme-toggle").click()

            # Check mobile / 400% zoom reflow (320px width)
            page.set_viewport_size({"width": 320, "height": 640})
            overflow_320 = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
            assert not overflow_320, "Horizontal overflow detected at 320px (400% zoom reflow)"
            print("[PASS] Zero horizontal overflow at 320px (WCAG 2.2 Reflow)")

            # 8. Verify 64-bit integer preservation end-to-end (Format JSON, Run, JSON + Table inspector)
            page.set_viewport_size({"width": 1280, "height": 900})
            page.locator("#pg-reset-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('pg-timing')?.textContent || '').includes('Reset in')",
                timeout=10000,
            )
            int64_payload = (
                '[{"action":"insertMany","collection":"ledger","documents":['
                '{"_id":9007199254740992,"tag":"even"},'
                '{"_id":9007199254740993,"tag":"odd"}]},'
                '{"action":"find","collection":"ledger","filter":{"_id":9007199254740993}},'
                '{"action":"find","collection":"ledger","filter":{"_id":9007199254740992}}]'
            )
            page.fill("#pg-editor", int64_payload)
            page.locator("#pg-format-btn").click()
            formatted_editor = page.locator("#pg-editor").input_value()
            assert "9007199254740992" in formatted_editor, "Format JSON lost 9007199254740992"
            assert "9007199254740993" in formatted_editor, "Format JSON rounded 9007199254740993"
            page.locator("#pg-run-btn").click()
            page.wait_for_function(
                "() => document.querySelectorAll('.step-chip').length === 3 && !document.getElementById('pg-run-btn').disabled",
                timeout=10000,
            )
            # Step 2: find _id 9007199254740993
            page.locator(".step-chip").nth(1).click()
            step2_json = page.locator("#pg-json-output").inner_text()
            assert "9007199254740993" in step2_json and '"tag": "odd"' in step2_json, f"Step 2 mismatch: {step2_json}"
            assert "9007199254740992" not in step2_json, f"Step 2 leaked adjacent ID: {step2_json}"
            page.locator("#pg-tab-table").click()
            step2_table = page.locator("#pg-panel-table").inner_text()
            assert "9007199254740993" in step2_table and "odd" in step2_table, f"Step 2 table mismatch: {step2_table}"
            page.locator("#pg-tab-json").click()
            # Step 3: find _id 9007199254740992
            page.locator(".step-chip").nth(2).click()
            step3_json = page.locator("#pg-json-output").inner_text()
            assert "9007199254740992" in step3_json and '"tag": "even"' in step3_json, f"Step 3 mismatch: {step3_json}"
            assert "9007199254740993" not in step3_json, f"Step 3 leaked adjacent ID: {step3_json}"
            print("[PASS] 64-bit adjacent IDs (9007199254740992 / 9007199254740993) preserved end-to-end")

            # 9. Verify atomic command batching & Ctrl+Enter guard with a deterministic gated Worker stub
            batch_page = browser.new_page(viewport={"width": 1280, "height": 900})
            batch_page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            batch_page.on("pageerror", lambda err: page_errors.append(str(err)))
            batch_page.add_init_script("""
                window.__workerLog = [];
                window.__firstExecHeld = false;
                window.__releaseFirstExec = null;
                window.Worker = class GatedStubWorker {
                    constructor() {
                        this.onmessage = null;
                        this.onerror = null;
                    }
                    postMessage(msg) {
                        const label = msg.type === "exec"
                            ? ("exec:" + (JSON.parse(msg.request).action || "cmd"))
                            : msg.type;
                        window.__workerLog.push(label);
                        const deliver = () => {
                            if (!this.onmessage) return;
                            if (msg.type === "init") {
                                this.onmessage({ data: { id: msg.id, ok: true, type: "init", initMs: 1.0 } });
                            } else if (msg.type === "reset") {
                                this.onmessage({ data: { id: msg.id, ok: true, type: "reset", resetMs: 0.5 } });
                            } else if (msg.type === "exec") {
                                const raw = '{"ok":true,"result":{"documents":[{"_id":9007199254740993,"pair":9007199254740992}],"action":"' + label + '"}}';
                                this.onmessage({
                                    data: {
                                        id: msg.id,
                                        ok: true,
                                        type: "exec",
                                        status: 200,
                                        elapsedMs: 1.0,
                                        bodyText: raw,
                                        body: JSON.parse(raw),
                                    },
                                });
                            }
                        };
                        if (msg.type === "exec" && !window.__firstExecHeld) {
                            window.__firstExecHeld = true;
                            window.__releaseFirstExec = () => {
                                window.__releaseFirstExec = null;
                                setTimeout(deliver, 0);
                            };
                            return;
                        }
                        setTimeout(deliver, 0);
                    }
                    terminate() {}
                };
            """)
            batch_page.goto(url, wait_until="domcontentloaded")
            # Wait until CRUD batch has started and the first exec reply is held in the stub
            batch_page.wait_for_function(
                "() => window.__firstExecHeld && typeof window.__releaseFirstExec === 'function'",
                timeout=10000,
            )
            assert batch_page.locator("#pg-run-btn").is_disabled(), (
                "Run button must be disabled while the first exec reply is held"
            )
            # Rapidly click Aggregation, fire Ctrl+Enter while guaranteed busy, and click Indexes
            batch_page.locator('.preset-btn[data-preset-id="aggregation"]').click()
            assert batch_page.locator("#pg-run-btn").is_disabled(), (
                "Run button must remain disabled before Ctrl+Enter"
            )
            batch_page.locator("#pg-editor").focus()
            batch_page.keyboard.press("Control+Enter")
            batch_page.locator('.preset-btn[data-preset-id="indexes"]').click()
            assert batch_page.evaluate("() => window.__workerLog") == ["init", "exec:insertMany"], (
                "No additional Worker messages should be dispatched while the first exec is still held"
            )
            # Release the held first exec reply and let all queued batches drain
            batch_page.evaluate("() => window.__releaseFirstExec()")
            # Wait until all queued batches finish and Run button re-enables
            batch_page.wait_for_function(
                "() => window.__workerLog.length >= 17 && !document.getElementById('pg-run-btn').disabled",
                timeout=15000,
            )
            worker_log = batch_page.evaluate("() => window.__workerLog")
            expected_log = [
                "init",
                "exec:insertMany",
                "exec:updateOne",
                "exec:deleteOne",
                "exec:find",
                "exec:countDocuments",
                "reset",
                "exec:insertMany",
                "exec:insertMany",
                "exec:aggregate",
                "reset",
                "exec:insertMany",
                "exec:createIndex",
                "exec:createIndex",
                "exec:listIndexes",
                "exec:explain",
                "exec:find",
            ]
            assert worker_log == expected_log, f"Batch messages interleaved! got={worker_log} want={expected_log}"
            # Also verify raw unquoted 64-bit integer reply is preserved in JSON and Table inspector
            stub_json = batch_page.locator("#pg-json-output").inner_text()
            assert "9007199254740993" in stub_json and "9007199254740992" in stub_json, (
                f"JSON inspector failed to preserve raw bodyText integers: {stub_json}"
            )
            batch_page.locator("#pg-tab-table").click()
            stub_table = batch_page.locator("#pg-panel-table").inner_text()
            assert "9007199254740993" in stub_table and "9007199254740992" in stub_table, (
                f"Table inspector failed to preserve raw bodyText integers: {stub_table}"
            )
            batch_page.close()
            print("[PASS] Gated Worker batching kept all batches atomic & guarded Ctrl+Enter")

            # 10. Verify Plan C static fallback when WebAssembly is unavailable
            no_wasm_page = browser.new_page(viewport={"width": 1280, "height": 900})
            no_wasm_page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            no_wasm_page.on("pageerror", lambda err: page_errors.append(str(err)))
            no_wasm_page.add_init_script("delete window.WebAssembly;")
            no_wasm_page.goto(url, wait_until="networkidle")
            no_wasm_page.wait_for_function(
                "() => !document.getElementById('pg-fallback-banner').classList.contains('hidden')",
                timeout=10000,
            )
            assert no_wasm_page.locator("#pg-run-btn").is_disabled(), "Run button must stay disabled without WebAssembly"
            assert no_wasm_page.locator("#pg-reset-btn").is_disabled(), "Reset button must stay disabled without WebAssembly"
            initial_fallback_json = no_wasm_page.locator("#pg-json-output").inner_text()
            assert "Initializing bloodb.wasm" not in initial_fallback_json, "Inspector stuck on initializing text"
            assert "Pre-executed static snapshot" in initial_fallback_json, "Missing pre-executed label"
            assert '"count": 2' in initial_fallback_json, f"Missing CRUD pre-executed output: {initial_fallback_json}"
            for preset_id, expected_substr in EXPECTED_PRESETS:
                no_wasm_page.locator(f'.preset-btn[data-preset-id="{preset_id}"]').click()
                out_text = no_wasm_page.locator("#pg-json-output").inner_text()
                assert "Pre-executed static snapshot" in out_text, f"Missing pre-executed label for {preset_id}"
                assert expected_substr in out_text, f"Missing fallback output for {preset_id}: {out_text}"
            # Verify Ctrl+Enter keeps custom execution disabled
            no_wasm_page.fill("#pg-editor", '{"action":"ping"}')
            no_wasm_page.locator("#pg-editor").focus()
            no_wasm_page.keyboard.press("Control+Enter")
            assert no_wasm_page.locator("#pg-run-btn").is_disabled()
            no_wasm_page.close()
            print("[PASS] Static fallback (WebAssembly unavailable) renders all 6 pre-executed presets")

            # 11. Verify Plan C static fallback when bloodb.wasm fails to load
            bad_wasm_page = browser.new_page(viewport={"width": 1280, "height": 900})
            bad_wasm_page.on("pageerror", lambda err: page_errors.append(str(err)))
            bad_wasm_page.goto(f"{url}?wasmUrl=./wasm/does-not-exist.wasm", wait_until="networkidle")
            bad_wasm_page.wait_for_function(
                "() => !document.getElementById('pg-fallback-banner').classList.contains('hidden') && (document.getElementById('pg-json-output')?.textContent || '').includes('Pre-executed static snapshot')",
                timeout=10000,
            )
            assert bad_wasm_page.locator("#pg-run-btn").is_disabled(), "Run button must stay disabled on failed module load"
            assert bad_wasm_page.locator("#pg-reset-btn").is_disabled(), "Reset button must stay disabled on failed module load"
            assert '"count": 2' in bad_wasm_page.locator("#pg-json-output").inner_text()
            bad_wasm_page.locator('.preset-btn[data-preset-id="aggregation"]').click()
            agg_fallback = bad_wasm_page.locator("#pg-json-output").inner_text()
            assert "Pre-executed static snapshot" in agg_fallback and '"categoryCount": 2' in agg_fallback
            bad_wasm_page.close()
            print("[PASS] Static fallback (failed module loading) renders pre-executed presets cleanly")

            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    if console_errors or page_errors:
        print(f"ERROR: console_errors={console_errors}, page_errors={page_errors}", file=sys.stderr)
        return 1

    print("[PASS] Zero console errors and zero uncaught page errors.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify BlooDB website & WASM Playground in headless Chrome")
    parser.add_argument("--wasm", type=Path, default=REPO_ROOT / "dist" / "bloodb.wasm")
    parser.add_argument("--screenshots-dir", type=Path, default=None)
    args = parser.parse_args()
    return run_e2e(args.wasm, args.screenshots_dir)


if __name__ == "__main__":
    raise SystemExit(main())
