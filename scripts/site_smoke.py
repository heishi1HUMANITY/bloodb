#!/usr/bin/env python3
"""Self-contained HTTP & Playground smoke checker for the BlooDB static site.

Uses only the Python standard library and Node.js (zero external dependencies).

Usage:
  python3 scripts/site_smoke.py [--site-dir site] [--require-wasm] [--json] [-v]
"""

from __future__ import annotations

import argparse
from functools import partial
from html.parser import HTMLParser
import http.server
import json
from pathlib import Path
import posixpath
import re
import socketserver
import subprocess
import sys
import threading
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
DEFAULT_SITE_DIR = REPO_ROOT / "site"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_site  # noqa: E402

WASM_MAGIC = b"\x00asm\x01\x00\x00\x00"

REQUIRED_HTML_IDS = (
    "site-header",
    "main-content",
    "hero-bench-panel",
    "playground",
    "pg-editor",
    "pg-run-btn",
    "pg-reset-btn",
    "pg-fallback-banner",
    "pg-status-text",
    "pg-panel-table",
    "pg-panel-json",
    "benchmarks",
    "compatibility",
    "docs",
)

EXPECTED_MIME_PREFIXES = {
    ".html": ("text/html",),
    ".css": ("text/css",),
    ".js": ("application/javascript", "text/javascript"),
    ".mjs": ("application/javascript", "text/javascript"),
    ".json": ("application/json",),
    ".svg": ("image/svg+xml",),
    ".wasm": ("application/wasm",),
}

_EXTERNAL_SCHEMES = ("http://", "https://", "//", "mailto:", "tel:", "data:", "javascript:")

_JS_REF_PATTERNS = (
    re.compile(r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?["'](\.[^"']+)["']"""),
    re.compile(r"""new\s+URL\(\s*["'](\.[^"']+)["']\s*,\s*import\.meta\.url\s*\)"""),
)


class SiteSmokeError(RuntimeError):
    """Raised when one or more site smoke assertions fail."""


class _SiteHTMLInspector(HTMLParser):
    """Extracts IDs, local asset references, and bloodb-wasm-url metadata from HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.local_refs: set[str] = set()
        self.wasm_meta_url: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        el_id = attr_map.get("id", "").strip()
        if el_id:
            self.ids.add(el_id)

        if tag.lower() == "meta" and attr_map.get("name", "").strip().lower() == "bloodb-wasm-url":
            content = attr_map.get("content", "").strip()
            if content:
                self.wasm_meta_url = content

        for attr_name in ("href", "src"):
            val = attr_map.get(attr_name, "").strip()
            if val:
                self._record_ref(val)

        srcset = attr_map.get("srcset", "").strip()
        if srcset:
            for candidate in srcset.split(","):
                token = candidate.strip().split()[0] if candidate.strip() else ""
                if token:
                    self._record_ref(token)

    def _record_ref(self, raw_ref: str) -> None:
        if not raw_ref or raw_ref.startswith("#"):
            return
        lower = raw_ref.lower()
        if any(lower.startswith(prefix) for prefix in _EXTERNAL_SCHEMES):
            return
        parsed = urllib.parse.urlsplit(raw_ref)
        if parsed.scheme or parsed.netloc:
            return
        if parsed.path:
            self.local_refs.add(parsed.path)


class SiteHTTPHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def guess_type(self, path: str) -> str:
        lower = path.lower()
        if lower.endswith(".wasm"):
            return "application/wasm"
        if lower.endswith(".mjs") or lower.endswith(".js"):
            return "application/javascript"
        if lower.endswith(".svg"):
            return "image/svg+xml"
        if lower.endswith(".json"):
            return "application/json"
        return super().guess_type(path)


class ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_site_server(site_dir: Path) -> tuple[ReusableTCPServer, int, threading.Thread]:
    handler = partial(SiteHTTPHandler, directory=str(site_dir))
    server = ReusableTCPServer(("127.0.0.1", 0), handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def _normalize_url_path(ref: str, base_url_path: str = "/") -> str:
    base_dir = base_url_path if base_url_path.endswith("/") else posixpath.dirname(base_url_path)
    if not base_dir.startswith("/"):
        base_dir = "/" + base_dir
    if ref.startswith("/"):
        resolved = posixpath.normpath(ref)
    else:
        resolved = posixpath.normpath(posixpath.join(base_dir, ref))
    if not resolved.startswith("/"):
        resolved = "/" + resolved
    return resolved


def extract_html_inspection(html_text: str) -> tuple[set[str], set[str], str | None]:
    parser = _SiteHTMLInspector()
    parser.feed(html_text)
    parser.close()
    normalized_refs = {_normalize_url_path(ref, "/") for ref in parser.local_refs}
    return parser.ids, normalized_refs, parser.wasm_meta_url


def extract_js_local_refs(js_text: str, module_url_path: str) -> set[str]:
    refs: set[str] = set()
    for pattern in _JS_REF_PATTERNS:
        for match in pattern.finditer(js_text):
            raw = match.group(1).strip()
            if not raw:
                continue
            parsed = urllib.parse.urlsplit(raw)
            if parsed.path:
                refs.add(_normalize_url_path(parsed.path, module_url_path))
    return refs


def _http_get(base_url: str, url_path: str, timeout: float = 10.0) -> tuple[int, str, bytes]:
    url = f"{base_url.rstrip('/')}{url_path}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content_type = resp.headers.get("Content-Type", "")
            return int(resp.status), content_type, resp.read()
    except urllib.error.HTTPError as err:
        content_type = err.headers.get("Content-Type", "") if err.headers else ""
        return int(err.code), content_type, err.read()


def _check_mime(url_path: str, content_type: str, errors: list[str]) -> None:
    ext = Path(url_path).suffix.lower()
    expected = EXPECTED_MIME_PREFIXES.get(ext)
    if not expected:
        return
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in expected:
        errors.append(
            f"{url_path}: unexpected Content-Type '{content_type}' (expected one of {expected})"
        )


def _verify_json_data_files(base_url: str, errors: list[str]) -> dict[str, Any]:
    checked: dict[str, Any] = {}

    # 1. site_meta.json
    status, ctype, raw = _http_get(base_url, "/data/site_meta.json")
    if status != 200:
        errors.append(f"/data/site_meta.json: HTTP {status}")
    else:
        _check_mime("/data/site_meta.json", ctype, errors)
        try:
            meta = json.loads(raw.decode("utf-8"))
            for key in ("bloodb_version", "blood_toolchain", "repo_url"):
                if not isinstance(meta.get(key), str) or not meta[key].strip():
                    errors.append(f"/data/site_meta.json: missing or empty '{key}'")
            checked["site_meta"] = meta
        except Exception as exc:
            errors.append(f"/data/site_meta.json: invalid JSON ({exc})")

    # 2. compat_coverage.json
    status, ctype, raw = _http_get(base_url, "/data/compat_coverage.json")
    if status != 200:
        errors.append(f"/data/compat_coverage.json: HTTP {status}")
    else:
        _check_mime("/data/compat_coverage.json", ctype, errors)
        try:
            compat = json.loads(raw.decode("utf-8"))
            features = compat.get("features")
            total = compat.get("total_catalog_features")
            if not isinstance(features, list) or len(features) == 0:
                errors.append("/data/compat_coverage.json: 'features' must be a non-empty list")
            elif total != len(features):
                errors.append(
                    f"/data/compat_coverage.json: total_catalog_features ({total}) != len(features) ({len(features)})"
                )
            for key in ("categories", "metrics"):
                if key not in compat:
                    errors.append(f"/data/compat_coverage.json: missing '{key}'")
            checked["compat_features"] = len(features) if isinstance(features, list) else 0
        except Exception as exc:
            errors.append(f"/data/compat_coverage.json: invalid JSON ({exc})")

    # 3. bench_summary.json
    status, ctype, raw = _http_get(base_url, "/data/bench_summary.json")
    if status != 200:
        errors.append(f"/data/bench_summary.json: HTTP {status}")
    else:
        _check_mime("/data/bench_summary.json", ctype, errors)
        try:
            bench = json.loads(raw.decode("utf-8"))
            for key in ("provenance", "lifecycle", "crud_140", "mongoose_suite", "footprint"):
                if key not in bench:
                    errors.append(f"/data/bench_summary.json: missing '{key}'")
            lifecycle = bench.get("lifecycle", {})
            mongoms_med = lifecycle.get("mongoms", {}).get("total_ms", {}).get("median")
            bloodb_med = lifecycle.get("bloodb_memory", {}).get("total_ms", {}).get("median")
            if not isinstance(mongoms_med, (int, float)) or mongoms_med <= 0:
                errors.append("/data/bench_summary.json: invalid lifecycle.mongoms.total_ms.median")
            if not isinstance(bloodb_med, (int, float)) or bloodb_med <= 0:
                errors.append("/data/bench_summary.json: invalid lifecycle.bloodb_memory.total_ms.median")
            checked["bench_pairs"] = bench.get("provenance", {}).get("pairs")
        except Exception as exc:
            errors.append(f"/data/bench_summary.json: invalid JSON ({exc})")

    return checked


def _verify_svg_assets(base_url: str, errors: list[str]) -> int:
    verified = 0
    for svg_name in build_site.SVG_ASSETS:
        url_path = f"/assets/svg/{svg_name}"
        status, ctype, raw = _http_get(base_url, url_path)
        if status != 200:
            errors.append(f"{url_path}: HTTP {status}")
            continue
        _check_mime(url_path, ctype, errors)
        if not raw.strip():
            errors.append(f"{url_path}: empty SVG body")
            continue
        try:
            root = ET.fromstring(raw)
            if not root.tag.lower().endswith("svg"):
                errors.append(f"{url_path}: root XML element is '{root.tag}', expected <svg>")
                continue
        except ET.ParseError as exc:
            errors.append(f"{url_path}: malformed SVG XML ({exc})")
            continue
        verified += 1
    return verified


def _verify_playground_js_and_fallbacks(site_dir: Path, errors: list[str]) -> dict[str, Any]:
    js_dir = site_dir / "js"
    if not js_dir.is_dir():
        errors.append(f"Missing JS directory: {js_dir}")
        return {"jsFilesChecked": 0, "presetsVerified": 0}

    js_files = sorted(p for p in js_dir.iterdir() if p.is_file() and p.suffix in (".js", ".mjs"))
    if not js_files:
        errors.append(f"No .js/.mjs files found in {js_dir}")
        return {"jsFilesChecked": 0, "presetsVerified": 0}

    for js_file in js_files:
        proc = subprocess.run(
            ["node", "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            errors.append(f"node --check failed for {js_file.name}: {proc.stderr.strip() or proc.stdout.strip()}")

    node_script = r"""
import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";

const jsDir = process.argv[1];
const modUrl = (name) => pathToFileURL(path.join(jsDir, name)).href;

const { PLAYGROUND_PRESETS } = await import(modUrl("presets.mjs"));
const { PRESET_FALLBACK_STEPS } = await import(modUrl("preset_fallbacks.mjs"));
const { formatJsonPreservingNumbers, splitTopLevelCommands } = await import(modUrl("json_exact.mjs"));
const { computeHeroComparison } = await import(modUrl("dashboard.js"));
const { BlooDBWasmClient } = await import(modUrl("bloodb_wasm_client.mjs"));

assert.ok(Array.isArray(PLAYGROUND_PRESETS) && PLAYGROUND_PRESETS.length >= 1, "PLAYGROUND_PRESETS must be non-empty");
assert.equal(typeof BlooDBWasmClient.fromUrl, "function", "BlooDBWasmClient.fromUrl missing");
assert.equal(typeof BlooDBWasmClient.fromBytes, "function", "BlooDBWasmClient.fromBytes missing");
assert.equal(typeof computeHeroComparison, "function", "computeHeroComparison missing");
assert.equal(computeHeroComparison(100, 50).multDisplay, "2.0×");

const seenIds = new Set();
for (const preset of PLAYGROUND_PRESETS) {
  assert.ok(preset.id && typeof preset.id === "string", "Preset missing string id");
  assert.ok(!seenIds.has(preset.id), `Duplicate preset id: ${preset.id}`);
  seenIds.add(preset.id);
  assert.ok(Array.isArray(preset.commands) && preset.commands.length >= 1, `Preset ${preset.id} has no commands`);

  const formatted = formatJsonPreservingNumbers(JSON.stringify(preset.commands), 2);
  const split = splitTopLevelCommands(formatted);
  assert.equal(split.length, preset.commands.length, `splitTopLevelCommands mismatch for ${preset.id}`);

  const fallbackSteps = PRESET_FALLBACK_STEPS[preset.id];
  assert.ok(Array.isArray(fallbackSteps), `Missing PRESET_FALLBACK_STEPS for ${preset.id}`);
  assert.equal(fallbackSteps.length, preset.commands.length, `Fallback step count mismatch for ${preset.id}`);
  for (const step of fallbackSteps) {
    assert.equal(step.ok, true, `Fallback step not ok in ${preset.id}`);
    assert.equal(step.preExecuted, true, `Fallback step not marked preExecuted in ${preset.id}`);
    assert.ok(typeof step.bodyText === "string" && step.bodyText.length > 0, `Fallback step missing bodyText in ${preset.id}`);
    JSON.parse(step.bodyText);
  }
}

process.stdout.write(JSON.stringify({ presetsVerified: PLAYGROUND_PRESETS.length }));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", node_script, str(js_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        errors.append(f"Playground JS/fallback check failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return {"jsFilesChecked": len(js_files), "presetsVerified": 0}

    payload = json.loads(proc.stdout.strip())
    return {
        "jsFilesChecked": len(js_files),
        "presetsVerified": int(payload["presetsVerified"]),
    }


def _verify_live_wasm_presets(site_dir: Path, wasm_path: Path, errors: list[str]) -> dict[str, Any]:
    node_script = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const jsDir = process.argv[1];
const wasmFile = process.argv[2];
const modUrl = (name) => pathToFileURL(path.join(jsDir, name)).href;

const { PLAYGROUND_PRESETS } = await import(modUrl("presets.mjs"));
const { BlooDBWasmClient } = await import(modUrl("bloodb_wasm_client.mjs"));

const bytes = fs.readFileSync(wasmFile);
const client = await BlooDBWasmClient.fromBytes(bytes, { deterministic: false });
let commandsExecuted = 0;

for (const preset of PLAYGROUND_PRESETS) {
  client.reset();
  for (const cmd of preset.commands) {
    const res = client.execJson(cmd);
    assert.equal(
      res.status,
      200,
      `Preset '${preset.id}' action '${cmd.action}' returned HTTP ${res.status}: ${res.bodyText}`
    );
    assert.equal(
      Boolean(res.body && res.body.ok),
      true,
      `Preset '${preset.id}' action '${cmd.action}' returned ok!=true: ${res.bodyText}`
    );
    commandsExecuted += 1;
  }
}

client.reset();
const ping = client.execJson({ action: "ping" });
assert.equal(ping.status, 200);
assert.equal(Boolean(ping.body && ping.body.ok), true);
assert.equal(client.drop(), true);

process.stdout.write(JSON.stringify({
  presetsExecuted: PLAYGROUND_PRESETS.length,
  commandsExecuted,
  initMs: Number(client.initMs.toFixed(2)),
}));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", node_script, str(site_dir / "js"), str(wasm_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        errors.append(f"Live WASM preset execution failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return {"presetsExecuted": 0, "commandsExecuted": 0}
    return json.loads(proc.stdout.strip())


def run_site_smoke(
    site_dir: Path = DEFAULT_SITE_DIR,
    require_wasm: bool = False,
    verbose: bool = False,
) -> dict[str, Any]:
    """Run full HTTP + asset + JSON + SVG + Playground smoke verification."""
    site_dir = site_dir.resolve()
    if not site_dir.is_dir():
        raise SiteSmokeError(f"Site directory does not exist: {site_dir}")

    errors: list[str] = []
    server, port, _thread = start_site_server(site_dir)
    base_url = f"http://127.0.0.1:{port}"

    try:
        # 1. Critical routes (/ and /index.html)
        root_status, root_ctype, root_bytes = _http_get(base_url, "/")
        if root_status != 200:
            errors.append(f"/: HTTP {root_status}")
        elif not root_bytes.strip():
            errors.append("/: empty HTML response")
        else:
            _check_mime("/index.html", root_ctype, errors)

        idx_status, idx_ctype, idx_bytes = _http_get(base_url, "/index.html")
        if idx_status != 200:
            errors.append(f"/index.html: HTTP {idx_status}")
            raise SiteSmokeError("\n".join(errors))
        _check_mime("/index.html", idx_ctype, errors)

        html_text = idx_bytes.decode("utf-8", errors="replace")
        found_ids, html_refs, wasm_meta_url = extract_html_inspection(html_text)
        missing_ids = [el_id for el_id in REQUIRED_HTML_IDS if el_id not in found_ids]
        if missing_ids:
            errors.append(f"/index.html: missing required element IDs: {', '.join(missing_ids)}")

        if not wasm_meta_url:
            errors.append('/index.html: missing <meta name="bloodb-wasm-url">')
            wasm_url_path = "/wasm/bloodb.wasm"
        else:
            wasm_url_path = _normalize_url_path(wasm_meta_url, "/")

        # 2. Verify all local asset/script references in HTML + JS module graph
        refs_to_check: set[str] = set(html_refs)
        js_dir = site_dir / "js"
        if js_dir.is_dir():
            for js_file in sorted(js_dir.iterdir()):
                if js_file.is_file() and js_file.suffix in (".js", ".mjs"):
                    refs_to_check.add(f"/js/{js_file.name}")

        checked_refs: set[str] = set()
        queue = sorted(refs_to_check)
        while queue:
            url_path = queue.pop(0)
            if url_path in checked_refs or url_path == wasm_url_path:
                continue
            checked_refs.add(url_path)

            status, ctype, raw = _http_get(base_url, url_path)
            if status != 200:
                errors.append(f"Broken local reference {url_path}: HTTP {status}")
                continue
            if not raw:
                errors.append(f"Empty local asset {url_path}")
                continue
            _check_mime(url_path, ctype, errors)

            if Path(url_path).suffix.lower() in (".js", ".mjs"):
                js_refs = extract_js_local_refs(raw.decode("utf-8", errors="replace"), url_path)
                for next_ref in sorted(js_refs):
                    if next_ref not in checked_refs and next_ref != wasm_url_path:
                        queue.append(next_ref)

        # 3. Verify required JSON data files under /data/
        data_summary = _verify_json_data_files(base_url, errors)

        # 4. Verify all required SVG assets under /assets/svg/
        svg_count = _verify_svg_assets(base_url, errors)

        # 5. Verify Playground JS modules & Plan C fallback snapshots
        js_summary = _verify_playground_js_and_fallbacks(site_dir, errors)

        # 6. Verify WASM serving & live Playground execution (or clean 404 fallback state)
        wasm_disk_path = site_dir / wasm_url_path.lstrip("/")
        wasm_summary: dict[str, Any]
        if wasm_disk_path.is_file() or require_wasm:
            w_status, w_ctype, w_bytes = _http_get(base_url, wasm_url_path)
            if w_status != 200:
                errors.append(f"{wasm_url_path}: expected HTTP 200 (require_wasm={require_wasm}), got HTTP {w_status}")
                wasm_summary = {"mode": "live-wasm", "ok": False}
            else:
                _check_mime(wasm_url_path, w_ctype, errors)
                if not w_bytes.startswith(WASM_MAGIC):
                    errors.append(f"{wasm_url_path}: invalid WebAssembly magic header")
                    wasm_summary = {"mode": "live-wasm", "ok": False}
                else:
                    live_res = _verify_live_wasm_presets(site_dir, wasm_disk_path, errors)
                    wasm_summary = {
                        "mode": "live-wasm",
                        "ok": True,
                        "wasmBytes": len(w_bytes),
                        **live_res,
                    }
        else:
            w_status, _w_ctype, _w_bytes = _http_get(base_url, wasm_url_path)
            if w_status != 404:
                errors.append(f"{wasm_url_path}: expected HTTP 404 when unstaged, got HTTP {w_status}")
            wasm_summary = {"mode": "static-fallback", "wasmUrlPath": wasm_url_path}

        summary = {
            "ok": len(errors) == 0,
            "siteDir": str(site_dir),
            "localRefsChecked": len(checked_refs),
            "svgAssetsVerified": svg_count,
            "data": data_summary,
            "playground": js_summary,
            "wasm": wasm_summary,
        }

        if verbose:
            print(
                f"Checked {len(checked_refs)} local refs, {svg_count} SVGs, "
                f"{js_summary['jsFilesChecked']} JS modules, "
                f"{js_summary['presetsVerified']} fallback presets, wasm={wasm_summary['mode']}"
            )

        if errors:
            raise SiteSmokeError("Site smoke verification failed:\n  - " + "\n  - ".join(errors))

        return summary
    finally:
        server.shutdown()
        server.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run HTTP & Playground smoke verification for BlooDB site/")
    parser.add_argument("--site-dir", type=Path, default=DEFAULT_SITE_DIR, help="Path to static site directory")
    parser.add_argument(
        "--require-wasm",
        action="store_true",
        help="Require staged bloodb.wasm and execute all Playground presets live in WebAssembly",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON summary on stdout")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print verbose progress summary")
    args = parser.parse_args()

    try:
        summary = run_site_smoke(
            site_dir=args.site_dir,
            require_wasm=args.require_wasm,
            verbose=args.verbose,
        )
    except SiteSmokeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"OK: site smoke passed ({summary['localRefsChecked']} local refs, "
            f"{summary['svgAssetsVerified']} SVGs, "
            f"{summary['playground']['presetsVerified']} presets, "
            f"wasm={summary['wasm']['mode']})."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
