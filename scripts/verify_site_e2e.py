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
    ("crud", '"count": 2', "2"),
    ("aggregation", '"categoryCount": 2', "topCategories"),
    ("indexes", "IXSCAN(idx_service_latency)", "tr-102"),
    ("text_search", "BlooDB WebAssembly 全文検索エンジン", "BlooDB WebAssembly"),
    ("vector_search", '"similarity"', "Slotted Pages & WAL"),
    ("bson_ejson", '"$numberDecimal": "48500"', "settlement-jpy"),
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

    bench_data = json.loads((SITE_DIR / "data" / "bench_summary.json").read_text(encoding="utf-8"))
    compat_data = json.loads((SITE_DIR / "data" / "compat_coverage.json").read_text(encoding="utf-8"))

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
            page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(url, wait_until="networkidle")

            # 1. Verify WASM Playground initializes live in Web Worker and defaults to Table view
            page.wait_for_function(
                "() => document.getElementById('pg-status-text')?.dataset?.engineState === 'ready'",
                timeout=15000,
            )
            page.wait_for_function(
                "() => (document.getElementById('pg-json-output')?.textContent || '').includes('\"count\": 2')",
                timeout=15000,
            )
            assert page.locator("#pg-tab-table").get_attribute("aria-selected") == "true", (
                "Table view must be the default active tab in Result Viewer"
            )
            assert not page.locator("#pg-panel-table").evaluate("el => el.classList.contains('hidden')")
            assert page.locator("#pg-panel-table tbody tr").count() >= 1
            status_text = page.locator("#pg-status-text").inner_text()
            print(f"[PASS] Playground initialized live (Table-first): {status_text}")

            # 2. Verify Hero copy, unrounded JSON multiplier, exact linear bar ratios, state-aware timeline,
            #    Reset, keyboard controls, rAF deduplication, layout stability (<= 1px), and View methodology
            assert page.locator("#theme-toggle").count() == 0, "Manual theme toggle button must be removed (system theme only)"

            hero_h1 = page.locator("h1").inner_text()
            assert "MongoDB for tests." in hero_h1 and "Ready in milliseconds." in hero_h1, f"Unexpected H1: {hero_h1}"
            scope_note = page.locator(".hero-scope-note").inner_text()
            assert "not recommended for production" in scope_note.lower()

            mongo_med = float(bench_data["lifecycle"]["mongoms"]["total_ms"]["median"])
            bloodb_med = float(bench_data["lifecycle"]["bloodb_memory"]["total_ms"]["median"])
            # Evaluate expected values independently via JS Math.round / floor parity helper
            expected_raw_ratio = mongo_med / bloodb_med
            expected_full_cycles = int(expected_raw_ratio)
            # Current official dataset: 519.37 / 4.47 = 116.190... -> "116×"
            if expected_raw_ratio >= 9.95:
                expected_mult_str = f"{int(expected_raw_ratio + 0.5)}×"
            elif expected_raw_ratio >= 1.05:
                expected_mult_str = f"{expected_raw_ratio:.1f}×"
            elif expected_raw_ratio <= 0.95:
                inv = bloodb_med / mongo_med
                expected_mult_str = f"{int(inv + 0.5)}×" if inv >= 9.95 else f"{inv:.1f}×"
            else:
                expected_mult_str = "~1.0×"

            page.wait_for_function(
                "(want) => (document.getElementById('hero-multiplier-value')?.textContent || '').trim() === want",
                arg=expected_mult_str,
                timeout=10000,
            )

            hero_panel_text = page.locator("#hero-bench-panel").inner_text()
            assert f"{mongo_med:.1f} ms" in hero_panel_text, f"Hero missing mongoms median: {hero_panel_text}"
            assert f"{bloodb_med:.1f} ms" in hero_panel_text, f"Hero missing BlooDB median: {hero_panel_text}"
            assert "equivalent lifecycles calculated from median benchmark times" in hero_panel_text.lower(), (
                f"Hero must disclose calculated equivalent lifecycles: {hero_panel_text}"
            )

            def snap_hero_layout(target_page: Any) -> dict[str, dict[str, float]]:
                return target_page.evaluate("""() => {
                    const sy = window.scrollY;
                    const box = (sel) => {
                        const el = document.querySelector(sel);
                        const r = el.getBoundingClientRect();
                        return {
                            left: +r.left.toFixed(2),
                            top: +(r.top + sy).toFixed(2),
                            bottom: +(r.bottom + sy).toFixed(2),
                            width: +r.width.toFixed(2),
                            height: +r.height.toFixed(2),
                        };
                    };
                    return {
                        replayBtn: box('#hero-replay-btn'),
                        resetBtn: box('#hero-reset-btn'),
                        methodLink: box('#hero-methodology-link'),
                        footnote: box('#hero-bench-meta'),
                        heroSection: box('#top'),
                        howSection: box('#how-it-works'),
                    };
                }""")

            def assert_no_layout_shift(base: dict[str, dict[str, float]], cur: dict[str, dict[str, float]], ctx: str) -> None:
                for key in ("replayBtn", "resetBtn", "methodLink", "footnote", "heroSection", "howSection"):
                    for prop in ("left", "top", "bottom", "width", "height"):
                        if key in ("heroSection", "howSection") and prop in ("width", "height"):
                            continue
                        delta = abs(cur[key][prop] - base[key][prop])
                        assert delta <= 1.0, (
                            f"Layout shift > 1px during {ctx} on {key}.{prop}: base={base[key]} cur={cur[key]} (delta={delta:.2f}px)"
                        )

            # Verify initial idle state (no auto-play), Reset disabled/hidden, shared left edge, and exact linear ratio
            hero_geom = page.evaluate("""() => {
                const tl = document.getElementById('hero-timeline');
                const mTrack = document.getElementById('hero-track-mongo').getBoundingClientRect();
                const bTrack = document.getElementById('hero-track-bloodb').getBoundingClientRect();
                const mBar = document.getElementById('hero-bar-mongo').getBoundingClientRect();
                const bBar = document.getElementById('hero-bar-bloodb').getBoundingClientRect();
                const rects = document.querySelectorAll('#hero-cycles-svg rect').length;
                const btnText = document.getElementById('hero-replay-btn').textContent.trim();
                const resetEl = document.getElementById('hero-reset-btn');
                return {
                    state: tl.dataset.timelineState,
                    eyebrow: document.getElementById('hero-tl-eyebrow').textContent.trim(),
                    mongoVal: document.getElementById('hero-mongo-ms').textContent.trim(),
                    bloodbVal: document.getElementById('hero-bloodb-ms').textContent.trim(),
                    rects,
                    btnText,
                    resetDisabled: resetEl.disabled,
                    resetVis: getComputedStyle(resetEl).visibility,
                    mTrackLeft: mTrack.left,
                    bTrackLeft: bTrack.left,
                    mBarLeft: mBar.left,
                    bBarLeft: bBar.left,
                    mBarWidth: mBar.width,
                    bBarWidth: bBar.width,
                    mTrackWidth: mTrack.width,
                    bTrackWidth: bTrack.width,
                };
            }""")
            assert hero_geom["state"] == "idle", f"Timeline must start idle, got {hero_geom['state']}"
            assert hero_geom["eyebrow"] == "START + PING + STOP"
            assert hero_geom["mongoVal"] == f"{mongo_med:.1f} ms"
            assert hero_geom["bloodbVal"] == f"{bloodb_med:.1f} ms"
            assert hero_geom["rects"] == 0, f"Timeline must not pre-play cycle rects, got {hero_geom['rects']}"
            assert "Replay" in hero_geom["btnText"]
            assert hero_geom["resetDisabled"] and hero_geom["resetVis"] == "hidden"
            assert abs(hero_geom["mTrackLeft"] - hero_geom["bTrackLeft"]) <= 1.0, f"Hero tracks misaligned: {hero_geom}"
            assert abs(hero_geom["mBarLeft"] - hero_geom["bBarLeft"]) <= 1.0, f"Hero bars left edge misaligned: {hero_geom}"
            assert abs(hero_geom["mTrackWidth"] - hero_geom["bTrackWidth"]) <= 1.0, f"Hero track widths differ: {hero_geom}"
            measured_ratio = hero_geom["bBarWidth"] / hero_geom["mBarWidth"]
            expected_bar_ratio = bloodb_med / mongo_med
            assert abs(measured_ratio - expected_bar_ratio) < 0.004, (
                f"Hero bar ratio distorted: got {measured_ratio:.6f}, want {expected_bar_ratio:.6f} ({hero_geom})"
            )

            # Verify full layout stability across Idle -> Playing -> 2-digit -> 3-digit -> Stopped -> Reset -> Completed -> Reset
            # on Desktop (1440px), Mobile (390px), AND Ultra-narrow Mobile (320px)!
            for stab_vw, stab_vh in ((1440, 900), (390, 844), (320, 640)):
                page.set_viewport_size({"width": stab_vw, "height": stab_vh})
                page.evaluate("window.scrollTo(0, 0)")
                base_snap = snap_hero_layout(page)

                # Start playback
                page.locator("#hero-replay-btn").click()
                page.wait_for_function(
                    "() => document.getElementById('hero-timeline')?.dataset?.timelineState === 'playing'",
                    timeout=3000,
                )
                assert "Stop" in page.locator("#hero-replay-btn").inner_text()
                assert page.locator("#hero-tl-eyebrow").inner_text().strip() == "SAME TIME WINDOW"
                assert not page.locator("#hero-reset-btn").is_disabled()
                assert_no_layout_shift(base_snap, snap_hero_layout(page), f"{stab_vw}px playing-start")

                # Mid playback (2-digit count)
                page.wait_for_function(
                    "() => document.querySelectorAll('#hero-cycles-svg rect[data-cycle-kind=\"full\"]').length >= 15",
                    timeout=4000,
                )
                assert_no_layout_shift(base_snap, snap_hero_layout(page), f"{stab_vw}px playing-2digit")

                # Stop mid-playback and verify frozen state + Reset works from stopped
                page.locator("#hero-replay-btn").click()
                assert page.evaluate("() => document.getElementById('hero-timeline').dataset.timelineState") == "stopped"
                assert page.locator("#hero-tl-eyebrow").inner_text().strip() == "PAUSED TIME WINDOW"
                assert "Replay" in page.locator("#hero-replay-btn").inner_text()
                assert not page.locator("#hero-reset-btn").is_disabled()
                assert_no_layout_shift(base_snap, snap_hero_layout(page), f"{stab_vw}px stopped")
                stopped_count = page.locator('#hero-cycles-svg rect[data-cycle-kind="full"]').count()
                page.wait_for_timeout(250)
                assert page.locator('#hero-cycles-svg rect[data-cycle-kind="full"]').count() == stopped_count, (
                    "Stopped timeline must remain frozen"
                )

                # Reset from stopped state -> back to idle
                page.locator("#hero-reset-btn").click()
                assert page.evaluate("() => document.getElementById('hero-timeline').dataset.timelineState") == "idle"
                assert page.locator("#hero-tl-eyebrow").inner_text().strip() == "START + PING + STOP"
                assert page.locator("#hero-cycles-svg rect").count() == 0
                assert page.locator("#hero-reset-btn").is_disabled()
                assert_no_layout_shift(base_snap, snap_hero_layout(page), f"{stab_vw}px reset-from-stopped")

                # Replay to completion, verifying 2-digit -> 3-digit transition (>= 100) and final semantics
                page.locator("#hero-replay-btn").click()
                page.wait_for_function(
                    "() => document.querySelectorAll('#hero-cycles-svg rect[data-cycle-kind=\"full\"]').length >= 100",
                    timeout=6000,
                )
                assert_no_layout_shift(base_snap, snap_hero_layout(page), f"{stab_vw}px playing-3digit")

                page.wait_for_function(
                    "() => document.getElementById('hero-timeline')?.dataset?.timelineState === 'completed'",
                    timeout=6000,
                )
                assert_no_layout_shift(base_snap, snap_hero_layout(page), f"{stab_vw}px completed")

                # Verify completed state semantics: clear window eyebrow, 1 vs ~116 lifecycles, preserved measured times, no auto-loop/auto-reset
                completed_info = page.evaluate("""() => ({
                    eyebrow: document.getElementById('hero-tl-eyebrow').textContent.trim(),
                    mongoVal: document.getElementById('hero-mongo-ms').textContent.trim(),
                    bloodbVal: document.getElementById('hero-bloodb-ms').textContent.trim(),
                    elapsed: document.getElementById('hero-elapsed-readout').textContent.trim(),
                    fullRects: document.querySelectorAll('#hero-cycles-svg rect[data-cycle-kind="full"]').length,
                    btnText: document.getElementById('hero-replay-btn').textContent.trim(),
                    resetDisabled: document.getElementById('hero-reset-btn').disabled,
                })""")
                assert completed_info["eyebrow"] == f"IN THE SAME {mongo_med:.1f} MS", completed_info
                assert completed_info["mongoVal"] == "1 lifecycle", completed_info
                assert completed_info["bloodbVal"] == f"≈ {expected_full_cycles} lifecycles", completed_info
                assert f"{bloodb_med:.1f} ms" in completed_info["elapsed"] and f"{mongo_med:.1f} ms" in completed_info["elapsed"]
                assert completed_info["fullRects"] == expected_full_cycles, completed_info
                assert "Replay" in completed_info["btnText"] and not completed_info["resetDisabled"]

                if stab_vw == 1440:
                    page.wait_for_timeout(450)
                    assert page.evaluate("() => document.getElementById('hero-timeline').dataset.timelineState") == "completed", (
                        "Completed timeline must NOT auto-loop or auto-reset"
                    )

                # Reset via keyboard (focus + Enter) and confirm return to idle with <= 1px shift
                page.locator("#hero-reset-btn").focus()
                page.keyboard.press("Enter")
                assert page.evaluate("() => document.getElementById('hero-timeline').dataset.timelineState") == "idle"
                assert_no_layout_shift(base_snap, snap_hero_layout(page), f"{stab_vw}px keyboard-reset")

            # Restore 1440px viewport & verify rapid clicking never duplicates requestAnimationFrame loops
            page.set_viewport_size({"width": 1440, "height": 900})
            raf_max = page.evaluate("""() => new Promise(resolve => {
                const origRaf = window.requestAnimationFrame.bind(window);
                const origCancel = window.cancelAnimationFrame.bind(window);
                const active = new Set();
                let maxActive = 0;
                window.requestAnimationFrame = (cb) => {
                    const id = origRaf((ts) => {
                        active.delete(id);
                        cb(ts);
                    });
                    active.add(id);
                    if (active.size > maxActive) maxActive = active.size;
                    return id;
                };
                window.cancelAnimationFrame = (id) => {
                    active.delete(id);
                    origCancel(id);
                };
                const replay = document.getElementById('hero-replay-btn');
                const reset = document.getElementById('hero-reset-btn');
                replay.click();
                replay.click();
                replay.click();
                reset.click();
                replay.click();
                setTimeout(() => {
                    reset.click();
                    window.requestAnimationFrame = origRaf;
                    window.cancelAnimationFrame = origCancel;
                    resolve(maxActive);
                }, 150);
            })""")
            assert raf_max <= 1, f"Duplicate concurrent requestAnimationFrame detected: maxActive={raf_max}"

            # Verify View methodology link opens #bench-method-details and clears sticky header
            assert page.locator("#bench-method-details").evaluate("el => el.open === false")
            page.locator("#hero-methodology-link").click()
            page.wait_for_function(
                "() => document.getElementById('bench-method-details')?.open === true",
                timeout=5000,
            )
            page.wait_for_timeout(600)
            method_pos = page.evaluate("""() => {
                const headerH = document.getElementById('site-header').getBoundingClientRect().height;
                const r = document.getElementById('bench-method-details').getBoundingClientRect();
                return { headerH, top: r.top, vh: window.innerHeight };
            }""")
            assert method_pos["top"] >= method_pos["headerH"] - 2, (
                f"Opened methodology disclosure hidden behind sticky header: {method_pos}"
            )
            assert method_pos["top"] < method_pos["vh"], (
                f"Opened methodology disclosure not scrolled into view: {method_pos}"
            )
            page.locator("#bench-method-details > summary").click()
            page.evaluate("window.scrollTo(0, 0)")

            # Confirm internal jargon is absent from Hero and Playground headings/copy
            pg_visible = page.locator("#playground").inner_text()
            for forbidden in ("Plan A", "Plan C", "wasm32-unknown-unknown", "bloodb.doc", "bloodb.engine"):
                assert forbidden not in pg_visible, f"Internal term '{forbidden}' leaked into Playground UI"
            print(f"[PASS] Hero {expected_mult_str} ratio, 0-shift layout stability (1440/390/320px), Reset, rAF dedup, and View methodology verified")

            # Verify prefers-reduced-motion timeline behavior, <= 1px shift, Reset, and direct #bench-method-details hash load
            rm_ctx = browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
            rm_page = rm_ctx.new_page()
            rm_page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            rm_page.on("pageerror", lambda err: page_errors.append(str(err)))
            rm_page.goto(f"{url}#bench-method-details", wait_until="networkidle")
            rm_page.wait_for_function(
                "(want) => (document.getElementById('hero-multiplier-value')?.textContent || '').trim() === want",
                arg=expected_mult_str,
                timeout=10000,
            )
            assert rm_page.locator("#bench-method-details").evaluate("el => el.open === true"), (
                "Direct URL hash #bench-method-details must auto-open methodology disclosure"
            )
            rm_page.evaluate("window.scrollTo(0, 0)")
            rm_base = snap_hero_layout(rm_page)
            assert rm_page.evaluate("() => document.getElementById('hero-timeline').dataset.timelineState") == "idle"
            rm_page.locator("#hero-replay-btn").click()
            rm_state = rm_page.evaluate("""() => ({
                state: document.getElementById('hero-timeline').dataset.timelineState,
                reduced: document.getElementById('hero-timeline').dataset.reducedMotion,
                fullRects: document.querySelectorAll('#hero-cycles-svg rect[data-cycle-kind="full"]').length,
                resetDisabled: document.getElementById('hero-reset-btn').disabled,
            })""")
            assert rm_state["state"] == "completed" and rm_state["reduced"] == "true", (
                f"prefers-reduced-motion should jump immediately to completed state: {rm_state}"
            )
            assert rm_state["fullRects"] == expected_full_cycles and not rm_state["resetDisabled"]
            assert_no_layout_shift(rm_base, snap_hero_layout(rm_page), "390px reduced-motion completed")
            rm_page.locator("#hero-reset-btn").click()
            assert rm_page.evaluate("() => document.getElementById('hero-timeline').dataset.timelineState") == "idle"
            assert_no_layout_shift(rm_base, snap_hero_layout(rm_page), "390px reduced-motion reset")
            rm_ctx.close()
            print("[PASS] prefers-reduced-motion timeline (0 shift + Reset) & direct #bench-method-details hash navigation verified")

            # Verify Hero rendering across independent ratio fixtures (faster, fractional, comparable, slower, boundaries)
            fixture_cases = [
                # (baseline, bloodb, expected_mult, expected_title, expected_dir, want_full_rects, want_partial, track_svg)
                (519.37, 4.47, "116×", "faster lifecycle", "faster", 116, True, "bloodb"),
                (100.0, 40.0, "2.5×", "faster lifecycle", "faster", 2, True, "bloodb"),
                (100.0, 100.0, "~1.0×", "comparable lifecycle", "comparable", 0, False, "none"),
                (100.0, 102.0, "~1.0×", "comparable lifecycle", "comparable", 0, False, "none"),
                (100.0, 200.0, "2.0×", "slower lifecycle", "slower", 2, False, "mongo"),
                (10.0, 100.0, "10×", "slower lifecycle", "slower", 10, False, "mongo"),
                (105.0, 100.0, "1.1×", "faster lifecycle", "faster", 1, True, "bloodb"),
                (95.0, 100.0, "1.1×", "slower lifecycle", "slower", 1, True, "mongo"),
                (99.5, 10.0, "10×", "faster lifecycle", "faster", 9, True, "bloodb"),
                (105.0, 10.0, "11×", "faster lifecycle", "faster", 10, True, "bloodb"),
            ]
            fix_ctx = browser.new_context(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
            fix_page = fix_ctx.new_page()
            fix_page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            fix_page.on("pageerror", lambda err: page_errors.append(str(err)))
            for f_base, f_bloodb, want_mult, want_title, want_dir, want_full, want_partial, track_svg in fixture_cases:
                payload = json.loads(json.dumps(bench_data))
                payload["lifecycle"]["mongoms"]["total_ms"]["median"] = f_base
                payload["lifecycle"]["bloodb_memory"]["total_ms"]["median"] = f_bloodb
                body_str = json.dumps(payload)

                fix_page.unroute("**/data/bench_summary.json")
                fix_page.route(
                    "**/data/bench_summary.json",
                    lambda route, _req, b=body_str: route.fulfill(
                        status=200, content_type="application/json", body=b
                    ),
                )
                fix_page.goto(url, wait_until="networkidle")
                fix_page.wait_for_function(
                    "(want) => (document.getElementById('hero-multiplier-value')?.textContent || '').trim() === want",
                    arg=want_mult,
                    timeout=8000,
                )
                idle_check = fix_page.evaluate("""() => {
                    const mBar = document.getElementById('hero-bar-mongo').getBoundingClientRect();
                    const bBar = document.getElementById('hero-bar-bloodb').getBoundingClientRect();
                    const mTrack = document.getElementById('hero-track-mongo').getBoundingClientRect();
                    return {
                        mult: document.getElementById('hero-multiplier-value').textContent.trim(),
                        title: document.getElementById('hero-perf-label').textContent.trim(),
                        dir: document.getElementById('hero-timeline').dataset.direction,
                        aria: document.getElementById('hero-timeline').getAttribute('aria-label') || '',
                        mRatio: mBar.width / mTrack.width,
                        bRatio: bBar.width / mTrack.width,
                    };
                }""")
                max_v = max(f_base, f_bloodb)
                assert idle_check["mult"] == want_mult, f"Fixture ({f_base},{f_bloodb}): {idle_check}"
                assert idle_check["title"] == want_title, f"Fixture ({f_base},{f_bloodb}): {idle_check}"
                assert idle_check["dir"] == want_dir, f"Fixture ({f_base},{f_bloodb}): {idle_check}"
                assert want_mult in idle_check["aria"] and want_title in idle_check["aria"], idle_check
                assert abs(idle_check["mRatio"] - (f_base / max_v)) < 0.005, idle_check
                assert abs(idle_check["bRatio"] - (f_bloodb / max_v)) < 0.005, idle_check

                # Trigger completed state (via reduced-motion instant completion) and verify ticks + live announcement
                fix_page.locator("#hero-replay-btn").click()
                done_check = fix_page.evaluate("""() => ({
                    state: document.getElementById('hero-timeline').dataset.timelineState,
                    live: document.getElementById('hero-tl-live').textContent.trim(),
                    bloodbFull: document.querySelectorAll('#hero-cycles-svg rect[data-cycle-kind="full"]').length,
                    bloodbPartial: document.querySelectorAll('#hero-cycles-svg rect[data-cycle-kind="partial"]').length,
                    mongoFull: document.querySelectorAll('#hero-mongo-cycles-svg rect[data-cycle-kind="full"]').length,
                    mongoPartial: document.querySelectorAll('#hero-mongo-cycles-svg rect[data-cycle-kind="partial"]').length,
                })""")
                assert done_check["state"] == "completed", done_check
                assert "Comparison complete:" in done_check["live"], done_check
                if track_svg == "bloodb":
                    assert done_check["bloodbFull"] == want_full, f"Fixture ({f_base},{f_bloodb}): {done_check}"
                    assert (done_check["bloodbPartial"] == 1) == want_partial, f"Fixture ({f_base},{f_bloodb}): {done_check}"
                    assert done_check["mongoFull"] == 0, done_check
                elif track_svg == "mongo":
                    assert done_check["mongoFull"] == want_full, f"Fixture ({f_base},{f_bloodb}): {done_check}"
                    assert (done_check["mongoPartial"] == 1) == want_partial, f"Fixture ({f_base},{f_bloodb}): {done_check}"
                    assert done_check["bloodbFull"] == 0, done_check
                else:
                    assert done_check["bloodbFull"] == 0 and done_check["mongoFull"] == 0, done_check
            fix_ctx.close()
            print(f"[PASS] {len(fixture_cases)} Hero ratio & boundary fixtures verified in live DOM (faster/fractional/comparable/slower/.5)")

            # 3. Verify simplified "How it works" SVG diagram, text bounds, and bidirectional Query/Result highlighting
            assert page.locator(".arch-svg-desktop .arch-node").count() == 4

            def assert_visible_svg_text_bounds(target_page: Any, label: str) -> None:
                svg_audit = target_page.evaluate("""() => {
                    const svgs = Array.from(document.querySelectorAll('.arch-svg')).filter(
                        el => getComputedStyle(el).display !== 'none'
                    );
                    if (svgs.length !== 1) return { error: 'Expected 1 visible arch-svg, found ' + svgs.length };
                    const svg = svgs[0];
                    const sr = svg.getBoundingClientRect();
                    const nodeViolations = [];
                    const viewportViolations = [];
                    const textRects = [];

                    for (const node of svg.querySelectorAll('.arch-node')) {
                        const rect = node.querySelector('rect');
                        if (!rect) continue;
                        const rr = rect.getBoundingClientRect();
                        for (const txt of node.querySelectorAll('text')) {
                            const tr = txt.getBoundingClientRect();
                            if (tr.left < rr.left + 1.5 || tr.right > rr.right - 1.5 || tr.top < rr.top + 0.5 || tr.bottom > rr.bottom - 0.5) {
                                nodeViolations.push({
                                    text: txt.textContent.trim(),
                                    textBox: { l: +tr.left.toFixed(1), r: +tr.right.toFixed(1), t: +tr.top.toFixed(1), b: +tr.bottom.toFixed(1) },
                                    rectBox: { l: +rr.left.toFixed(1), r: +rr.right.toFixed(1), t: +rr.top.toFixed(1), b: +rr.bottom.toFixed(1) },
                                });
                            }
                        }
                    }

                    for (const txt of svg.querySelectorAll('text')) {
                        const tr = txt.getBoundingClientRect();
                        textRects.push({ text: txt.textContent.trim(), r: tr });
                        if (tr.left < sr.left - 0.5 || tr.right > sr.right + 0.5 || tr.top < sr.top - 0.5 || tr.bottom > sr.bottom + 0.5) {
                            viewportViolations.push({
                                text: txt.textContent.trim(),
                                textBox: { l: +tr.left.toFixed(1), r: +tr.right.toFixed(1), t: +tr.top.toFixed(1), b: +tr.bottom.toFixed(1) },
                                svgBox: { l: +sr.left.toFixed(1), r: +sr.right.toFixed(1), t: +sr.top.toFixed(1), b: +sr.bottom.toFixed(1) },
                            });
                        }
                    }

                    const overlaps = [];
                    for (let i = 0; i < textRects.length; i++) {
                        for (let j = i + 1; j < textRects.length; j++) {
                            const a = textRects[i].r;
                            const b = textRects[j].r;
                            const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                            const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
                            if (ox > 1 && oy > 1) {
                                overlaps.push([textRects[i].text, textRects[j].text]);
                            }
                        }
                    }

                    return { nodeViolations, viewportViolations, overlaps, textCount: textRects.length };
                }""")
                assert "error" not in svg_audit, f"{label}: {svg_audit}"
                assert svg_audit["textCount"] >= 8, f"{label}: unexpectedly few SVG text elements: {svg_audit}"
                assert not svg_audit["nodeViolations"], f"{label}: SVG text overflows node rect: {svg_audit['nodeViolations']}"
                assert not svg_audit["viewportViolations"], f"{label}: SVG text overflows viewBox: {svg_audit['viewportViolations']}"
                assert not svg_audit["overlaps"], f"{label}: SVG text labels overlap: {svg_audit['overlaps']}"

            assert_visible_svg_text_bounds(page, "Desktop 1440px SVG")

            # Verify Query step highlights forward arrows only, and Result step highlights return arrows only
            page.locator('#lifecycle-steps .lifecycle-step[data-step="2"] button').click()
            assert page.locator(".arch-svg-desktop .arch-node.is-active").count() == 4
            assert page.locator(".arch-svg-desktop .arch-edge-query.is-active").count() == 3
            assert page.locator(".arch-svg-desktop .arch-edge-result.is-active").count() == 0

            page.locator('#lifecycle-steps .lifecycle-step[data-step="3"] button').click()
            assert page.locator(".arch-svg-desktop .arch-node.is-active").count() == 4
            assert page.locator(".arch-svg-desktop .arch-edge-result.is-active").count() == 3
            assert page.locator(".arch-svg-desktop .arch-edge-query.is-active").count() == 0

            page.locator("#lifecycle-reset-btn").click()
            assert page.locator(".arch-svg-desktop .arch-node.is-active").count() == 0
            assert page.locator(".arch-svg-desktop .arch-edge.is-active").count() == 0
            print("[PASS] How it works simplified SVG bounds & bidirectional Query/Result lifecycle verified")

            # 4. Execute all 6 Playground presets live in WebAssembly Web Worker (both Table & JSON)
            for preset_id, expected_json_substr, expected_table_substr in EXPECTED_PRESETS:
                btn = page.locator(f'.preset-btn[data-preset-id="{preset_id}"]')
                btn.click()
                page.wait_for_function(
                    "(want) => (document.getElementById('pg-json-output')?.textContent || '').includes(want)",
                    arg=expected_json_substr,
                    timeout=15000,
                )
                steps_ok = page.evaluate(
                    "() => Array.from(document.querySelectorAll('.step-chip')).every(el => el.dataset.stepOk === 'true')"
                )
                assert steps_ok, f"Not all steps succeeded for preset {preset_id}"

                # Verify Table output renders real data
                table_text = page.locator("#pg-panel-table").inner_text()
                assert expected_table_substr in table_text, (
                    f"Table view missing '{expected_table_substr}' for preset {preset_id}: {table_text}"
                )

                # Verify JSON tab switch shows exact formatted JSON
                page.locator("#pg-tab-json").click()
                json_text = page.locator("#pg-json-output").inner_text()
                assert expected_json_substr in json_text, (
                    f"JSON view missing '{expected_json_substr}' for preset {preset_id}"
                )
                page.locator("#pg-tab-table").click()
                timing = page.locator("#pg-timing").inner_text()
                print(f"[PASS] Preset '{preset_id}' verified live in Table + JSON ({timing})")

            # Verify human-readable error message on invalid JSON
            page.fill("#pg-editor", "{invalid json")
            page.locator("#pg-run-btn").click()
            page.wait_for_function(
                "() => Boolean(document.querySelector('#pg-panel-table .pg-error-box'))",
                timeout=5000,
            )
            assert "JSON syntax error" in page.locator("#pg-panel-table .pg-error-box").inner_text()
            print("[PASS] Playground renders structured error callout on invalid JSON")

            # 5. Verify one-click Reset clears in-memory WASM state
            page.locator("#pg-reset-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('pg-timing')?.textContent || '').includes('Reset in')",
                timeout=10000,
            )
            page.fill("#pg-editor", json.dumps({"action": "countDocuments", "collection": "ledger", "filter": {}}))
            page.locator("#pg-run-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('pg-json-output')?.textContent || '').includes('\"count\": 0')",
                timeout=10000,
            )
            print("[PASS] Reset cleanly wiped in-memory WASM state (count: 0)")

            # Restore CRUD preset for clean screenshots
            page.locator('.preset-btn[data-preset-id="crud"]').click()
            page.wait_for_function(
                "() => (document.getElementById('pg-json-output')?.textContent || '').includes('\"count\": 2')",
                timeout=10000,
            )

            # 6. Verify 5-tab Benchmarks section, honest disk workload disclosure, and fair Binary Size comparison
            for tab_id, panel_id in (
                ("bench-tab-lifecycle", "bench-panel-lifecycle"),
                ("bench-tab-crud", "bench-panel-crud"),
                ("bench-tab-mongoose", "bench-panel-mongoose"),
                ("bench-tab-memory", "bench-panel-memory"),
                ("bench-tab-size", "bench-panel-size"),
            ):
                page.locator(f"#{tab_id}").click()
                assert not page.locator(f"#{panel_id}").evaluate("el => el.classList.contains('hidden')")
                assert page.locator(f"#{panel_id} .bar-row").count() >= 2
                if tab_id == "bench-tab-crud":
                    crud_text = page.locator(f"#{panel_id}").inner_text()
                    disk_w = f"{bench_data['crud_140']['bloodb_disk']['workload_ms']['median']:.1f} ms"
                    assert disk_w in crud_text and "slower" in crud_text.lower(), (
                        f"CRUD tab must transparently disclose disk fsync workload latency ({disk_w}): {crud_text}"
                    )
                if tab_id == "bench-tab-size":
                    size_text = page.locator(f"#{panel_id}").inner_text()
                    fp = bench_data["footprint"]
                    expected_uncomp_ratio = round(fp["mongod_binary_mib"] / fp["bloodb_portable_mib"])
                    assert f"{fp['mongod_binary_mib']:.2f} MiB" in size_text
                    assert f"{fp['bloodb_portable_mib']:.2f} MiB" in size_text
                    assert f"~{expected_uncomp_ratio}× smaller" in size_text, (
                        f"Binary Size must compare uncompressed binaries (~{expected_uncomp_ratio}× smaller): {size_text}"
                    )
                    assert f"{fp['bloodb_tarball_mib']:.2f} MiB" in size_text, (
                        f"Binary Size must list compressed download archive as supplementary note: {size_text}"
                    )
                    assert "52×" not in size_text, (
                        f"Binary Size must NOT compare compressed archive against uncompressed mongod: {size_text}"
                    )
                    first_chart_rows = page.locator(f"#{panel_id} .bench-chart-block").first.locator(".bar-row").count()
                    assert first_chart_rows == 2, (
                        f"Executable Size chart must compare only 2 uncompressed binaries, got {first_chart_rows}"
                    )
            page.locator("#bench-tab-lifecycle").click()
            assert page.locator("#bench-table-body tr").count() >= 8
            print("[PASS] Benchmarks 5 tabs, JSON sync, disk tradeoff, and fair uncompressed Binary Size verified")

            # 7. Verify MongoDB Compatibility progressive disclosure, summary numbers, aligned category bars, search & filter
            overview_text = page.locator("#compat-overview").inner_text()
            driver = compat_data["metrics"]["driver_compatibility"]["overall"]
            crud_m = compat_data["metrics"]["core_crud_coverage"]
            ver_m = compat_data["metrics"]["verified_feature_coverage"]
            assert f"{driver['match']} / {driver['total']}" in overview_text
            assert f"{crud_m['numerator']} / {crud_m['denominator']}" in overview_text
            assert f"{ver_m['numerator']} / {ver_m['denominator']}" in overview_text

            def assert_compat_bars_aligned(target_page: Any, label: str) -> None:
                bars = target_page.evaluate("""() => {
                    return Array.from(document.querySelectorAll('#compat-categories .stacked-bar')).map(el => {
                        const r = el.getBoundingClientRect();
                        return { left: r.left, right: r.right, width: r.width };
                    });
                }""")
                assert len(bars) == len(compat_data["categories"]), (
                    f"{label}: expected {len(compat_data['categories'])} category bars, got {len(bars)}"
                )
                lefts = [b["left"] for b in bars]
                rights = [b["right"] for b in bars]
                widths = [b["width"] for b in bars]
                assert max(lefts) - min(lefts) <= 1.0, f"{label}: stacked-bar left misaligned: {bars}"
                assert max(rights) - min(rights) <= 1.0, f"{label}: stacked-bar right misaligned: {bars}"
                assert max(widths) - min(widths) <= 1.0, f"{label}: stacked-bar width misaligned: {bars}"

            assert_compat_bars_aligned(page, "Desktop 1440px Compatibility")

            # Feature explorer must be collapsed initially
            assert page.locator("#compat-explorer").evaluate("el => el.open === false"), (
                "Full feature matrix should be collapsed by default"
            )
            page.locator("#compat-explorer > summary").click()
            assert page.locator("#compat-explorer").evaluate("el => el.open === true")
            page.wait_for_function(
                "() => (document.getElementById('compat-result-meta')?.textContent || '').includes('127 of 127')",
                timeout=10000,
            )
            page.fill("#compat-search", "$lookup")
            page.wait_for_function(
                "() => document.querySelectorAll('#compat-table-body tr').length >= 1 && !document.getElementById('compat-result-meta').textContent.includes('127 of 127')",
                timeout=5000,
            )
            page.fill("#compat-search", "")
            page.select_option("#compat-category-filter", "core_crud")
            page.wait_for_function(
                "() => (document.getElementById('compat-result-meta')?.textContent || '').includes('17 of 127')",
                timeout=5000,
            )
            page.select_option("#compat-category-filter", "all")
            page.locator("#compat-explorer > summary").click()
            print("[PASS] Compatibility overview, aligned category bars (<= 1px), progressive disclosure, search & filters verified")

            # 8. Verify Documentation Quickstart and expandable disclosures
            assert "npm install" in page.locator("#docs").inner_text() or "@bloodb/bloodb" in page.locator("#docs").inner_text()
            for details_id in ("docs-migration", "docs-architecture", "docs-nonprod"):
                page.locator(f"#{details_id} > summary").click()
                assert page.locator(f"#{details_id}").evaluate("el => el.open === true")
                page.locator(f"#{details_id} > summary").click()
            print("[PASS] Documentation Quickstart and expandable reference sections verified")

            # 9. Verify WCAG 2.2 AA landmarks, single H1, system prefers-color-scheme Dark/Light (no manual toggle),
            #    8-viewport reflow, single-row install bar + copy feedback, and 390x844 mobile first-view density
            a11y = page.evaluate("""() => {
                const skip = document.querySelector('a.skip-link[href="#main-content"]');
                const main = document.querySelector('main#main-content');
                const nav = document.querySelector('nav[aria-label="Primary"]');
                const header = document.querySelector('header');
                const footer = document.querySelector('footer');
                const h1Count = document.querySelectorAll('h1').length;
                const toggleCount = document.querySelectorAll('#theme-toggle').length;
                return {
                    hasSkip: Boolean(skip),
                    hasMain: Boolean(main),
                    hasNav: Boolean(nav),
                    hasHeader: Boolean(header),
                    hasFooter: Boolean(footer),
                    h1Count,
                    toggleCount,
                };
            }""")
            assert all([a11y["hasSkip"], a11y["hasMain"], a11y["hasNav"], a11y["hasHeader"], a11y["hasFooter"]]), f"Missing landmarks: {a11y}"
            assert a11y["h1Count"] == 1, f"Expected 1 H1, found {a11y['h1Count']}"
            assert a11y["toggleCount"] == 0, "Manual theme toggle must not exist"

            # Verify system prefers-color-scheme Dark <-> Light switching (CSS tokens + <picture> brand logo)
            page.evaluate("window.scrollTo(0, 0)")
            page.emulate_media(color_scheme="light")
            page.wait_for_function(
                "() => getComputedStyle(document.body).backgroundColor === 'rgb(250, 249, 247)'",
                timeout=5000,
            )
            page.wait_for_function(
                "() => (document.querySelector('.brand-logo')?.currentSrc || '').endsWith('logo-light.svg')",
                timeout=5000,
            )
            if screenshots_dir is not None:
                page.screenshot(path=str(screenshots_dir / "site-hero-light.png"))

            page.emulate_media(color_scheme="dark")
            page.wait_for_function(
                "() => getComputedStyle(document.body).backgroundColor === 'rgb(9, 9, 9)'",
                timeout=5000,
            )
            page.wait_for_function(
                "() => (document.querySelector('.brand-logo')?.currentSrc || '').endsWith('logo-dark.svg')",
                timeout=5000,
            )

            if screenshots_dir is not None:
                page.screenshot(path=str(screenshots_dir / "site-hero-dark.png"))
                page.evaluate("document.getElementById('playground').scrollIntoView({ block: 'start' })")
                page.screenshot(path=str(screenshots_dir / "site-playground-dark.png"))
                page.evaluate("document.getElementById('compatibility').scrollIntoView({ block: 'start' })")
                page.screenshot(path=str(screenshots_dir / "site-compat-dark.png"))

            # Verify all 8 required viewports in both system Dark & Light color schemes
            viewports = (
                (1440, 900),
                (1280, 800),
                (1024, 768),
                (768, 1024),
                (414, 896),
                (390, 844),
                (375, 812),
                (320, 640),
            )
            for theme in ("dark", "light"):
                page.emulate_media(color_scheme=theme)
                expected_bg = "rgb(9, 9, 9)" if theme == "dark" else "rgb(250, 249, 247)"
                page.wait_for_function(
                    "(want) => getComputedStyle(document.body).backgroundColor === want",
                    arg=expected_bg,
                    timeout=5000,
                )

                for vw, vh in viewports:
                    page.set_viewport_size({"width": vw, "height": vh})
                    page.evaluate("window.scrollTo(0, 0)")
                    layout_check = page.evaluate("""() => {
                        const overflow = document.documentElement.scrollWidth > window.innerWidth;
                        const menuVisible = getComputedStyle(document.getElementById('nav-menu-btn')).display !== 'none';
                        const clipped = [];
                        const sels = 'h1, h2, .install-bar, #hero-install-cmd, .hero-perf, #hero-multiplier-value, .hero-scope-note, .arch-figure, .playground-shell, .bench-chart-block, .compat-overview';
                        for (const el of document.querySelectorAll(sels)) {
                            const r = el.getBoundingClientRect();
                            if (r.width > 0 && r.right > window.innerWidth + 1) {
                                clipped.push({ tag: el.tagName, id: el.id, cls: el.className, right: Math.round(r.right), vw: window.innerWidth });
                            }
                        }
                        const cmd = document.getElementById('hero-install-cmd');
                        const bar = document.querySelector('.install-bar');
                        const copyBtn = document.getElementById('hero-copy-btn');
                        const cmdRect = cmd.getBoundingClientRect();
                        const barRect = bar.getBoundingClientRect();
                        const btnRect = copyBtn.getBoundingClientRect();
                        const mTrack = document.getElementById('hero-track-mongo').getBoundingClientRect();
                        const bTrack = document.getElementById('hero-track-bloodb').getBoundingClientRect();
                        const replayRect = document.getElementById('hero-replay-btn').getBoundingClientRect();
                        return {
                            overflow,
                            menuVisible,
                            clipped,
                            cmdText: cmd.textContent.trim(),
                            cmdScrollW: cmd.scrollWidth,
                            cmdClientW: cmd.clientWidth,
                            cmdFitsBar: cmdRect.right <= barRect.right + 1,
                            installSingleRow: cmdRect.right <= btnRect.left + 1 && Math.abs((cmdRect.top + cmdRect.bottom) / 2 - (btnRect.top + btnRect.bottom) / 2) <= 6,
                            heroTracksAligned: Math.abs(mTrack.left - bTrack.left) <= 1.0,
                            replayBottom: Math.round(replayRect.bottom),
                            bloodbTrackBottom: Math.round(bTrack.bottom),
                        };
                    }""")
                    assert not layout_check["overflow"], f"Horizontal overflow at {vw}px ({theme})"
                    assert not layout_check["clipped"], f"Element clipped past viewport at {vw}px ({theme}): {layout_check['clipped']}"
                    assert layout_check["heroTracksAligned"], f"Hero tracks misaligned at {vw}px ({theme})"
                    assert layout_check["cmdText"] == "npm install -D @bloodb/bloodb"
                    assert layout_check["cmdScrollW"] <= layout_check["cmdClientW"] + 1 and layout_check["cmdFitsBar"], (
                        f"Install command truncated/scrolling at {vw}px ({theme}): {layout_check}"
                    )
                    assert layout_check["installSingleRow"], (
                        f"Install command and Copy button should stay on one row at {vw}px ({theme}): {layout_check}"
                    )
                    if vw == 390:
                        assert layout_check["bloodbTrackBottom"] <= vh, (
                            f"390x844 mobile Hero bars should be visible above the fold: {layout_check}"
                        )
                        assert layout_check["replayBottom"] <= vh, (
                            f"390x844 mobile Hero Replay button should fit above the fold: {layout_check}"
                        )
                    if vw >= 1024:
                        assert not layout_check["menuVisible"], f"Mobile Menu button must be hidden at {vw}px"
                    else:
                        assert layout_check["menuVisible"], f"Mobile Menu button must be visible at {vw}px"

                    # Verify Compatibility bar alignment & SVG text bounds at Desktop + Mobile widths
                    if theme == "dark" and vw in (1440, 1024, 768, 414, 390, 375, 320):
                        assert_compat_bars_aligned(page, f"{vw}px Compatibility")
                        assert_visible_svg_text_bounds(page, f"{vw}px SVG")

            # Verify interactive tap & copy feedback at 320px mobile width
            page.emulate_media(color_scheme="dark")
            page.set_viewport_size({"width": 320, "height": 640})
            page.evaluate("window.scrollTo(0, 0)")
            page.locator("#hero-copy-btn").click()
            page.wait_for_function(
                "() => document.getElementById('hero-copy-btn')?.dataset?.copied === 'true'",
                timeout=3000,
            )
            assert "Copied" in page.locator("#copy-live-region").inner_text()
            page.locator("#hero-replay-btn").click()
            assert page.evaluate("() => document.getElementById('hero-timeline').dataset.timelineState") == "playing"
            page.locator("#hero-reset-btn").click()
            assert page.evaluate("() => document.getElementById('hero-timeline').dataset.timelineState") == "idle"
            print("[PASS] System-only Dark/Light, all 8 viewports (1440..320px), 390x844 first-view density, SVG bounds, Compat alignment, and 320px copy/tap verified")

            # 10. Verify 64-bit integer preservation end-to-end (Format JSON, Run, Table + JSON)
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
            # Step 2: find _id 9007199254740993 (Table active by default, then JSON)
            page.locator(".step-chip").nth(1).click()
            step2_table = page.locator("#pg-panel-table").inner_text()
            assert "9007199254740993" in step2_table and "odd" in step2_table, f"Step 2 table mismatch: {step2_table}"
            page.locator("#pg-tab-json").click()
            step2_json = page.locator("#pg-json-output").inner_text()
            assert "9007199254740993" in step2_json and '"tag": "odd"' in step2_json, f"Step 2 mismatch: {step2_json}"
            assert "9007199254740992" not in step2_json, f"Step 2 leaked adjacent ID: {step2_json}"
            # Step 3: find _id 9007199254740992
            page.locator(".step-chip").nth(2).click()
            step3_json = page.locator("#pg-json-output").inner_text()
            assert "9007199254740992" in step3_json and '"tag": "even"' in step3_json, f"Step 3 mismatch: {step3_json}"
            assert "9007199254740993" not in step3_json, f"Step 3 leaked adjacent ID: {step3_json}"
            print("[PASS] 64-bit adjacent IDs (9007199254740992 / 9007199254740993) preserved end-to-end")

            # 11. Verify atomic command batching & Ctrl+Enter guard with a deterministic gated Worker stub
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
            batch_page.wait_for_function(
                "() => window.__firstExecHeld && typeof window.__releaseFirstExec === 'function'",
                timeout=10000,
            )
            assert batch_page.locator("#pg-run-btn").is_disabled(), (
                "Run button must be disabled while the first exec reply is held"
            )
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
            batch_page.evaluate("() => window.__releaseFirstExec()")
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
            stub_table = batch_page.locator("#pg-panel-table").inner_text()
            assert "9007199254740993" in stub_table and "9007199254740992" in stub_table, (
                f"Table inspector failed to preserve raw bodyText integers: {stub_table}"
            )
            batch_page.locator("#pg-tab-json").click()
            stub_json = batch_page.locator("#pg-json-output").inner_text()
            assert "9007199254740993" in stub_json and "9007199254740992" in stub_json, (
                f"JSON inspector failed to preserve raw bodyText integers: {stub_json}"
            )
            batch_page.close()
            print("[PASS] Gated Worker batching kept all batches atomic & guarded Ctrl+Enter")

            # 12. Verify static preview fallback when WebAssembly is unavailable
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
            no_wasm_page.locator("#pg-tab-json").click()
            initial_fallback_json = no_wasm_page.locator("#pg-json-output").inner_text()
            assert "Initializing" not in initial_fallback_json, "Inspector stuck on initializing text"
            assert "Pre-executed static snapshot" in initial_fallback_json, "Missing pre-executed label"
            assert '"count": 2' in initial_fallback_json, f"Missing CRUD pre-executed output: {initial_fallback_json}"
            for preset_id, expected_json_substr, _ in EXPECTED_PRESETS:
                no_wasm_page.locator(f'.preset-btn[data-preset-id="{preset_id}"]').click()
                out_text = no_wasm_page.locator("#pg-json-output").inner_text()
                assert "Pre-executed static snapshot" in out_text, f"Missing pre-executed label for {preset_id}"
                assert expected_json_substr in out_text, f"Missing fallback output for {preset_id}: {out_text}"
            no_wasm_page.fill("#pg-editor", '{"action":"ping"}')
            no_wasm_page.locator("#pg-editor").focus()
            no_wasm_page.keyboard.press("Control+Enter")
            assert no_wasm_page.locator("#pg-run-btn").is_disabled()
            no_wasm_page.close()
            print("[PASS] Static fallback (WebAssembly unavailable) renders all 6 pre-executed presets")

            # 13. Verify static preview fallback when bloodb.wasm fails to load
            bad_wasm_page = browser.new_page(viewport={"width": 1280, "height": 900})
            bad_wasm_page.on("pageerror", lambda err: page_errors.append(str(err)))
            bad_wasm_page.goto(f"{url}?wasmUrl=./wasm/does-not-exist.wasm", wait_until="networkidle")
            bad_wasm_page.wait_for_function(
                "() => !document.getElementById('pg-fallback-banner').classList.contains('hidden') && (document.getElementById('pg-json-output')?.textContent || '').includes('Pre-executed static snapshot')",
                timeout=10000,
            )
            assert bad_wasm_page.locator("#pg-run-btn").is_disabled(), "Run button must stay disabled on failed module load"
            assert bad_wasm_page.locator("#pg-reset-btn").is_disabled(), "Reset button must stay disabled on failed module load"
            bad_wasm_page.locator("#pg-tab-json").click()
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
