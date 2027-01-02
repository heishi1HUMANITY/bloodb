# BlooDB Official Static Website & Interactive WASM Playground (`site/`)

Self-contained static website ready for **GitHub Pages** or **Cloudflare Pages**, cleanly decoupled from the Playground's WebAssembly binary (`bloodb.wasm`).

## Architecture

- **Static Site (`site/`)**: Zero-build HTML5 / CSS3 / ES Modules preserving BlooDB's Visual Identity (`assets/VI_GUIDELINES.md`) with WCAG 2.2 AA compliance.
- **Generated Data & Brand Assets (`scripts/build_site.py`)**:
  - `site/data/compat_coverage.json` — generated from `benchmarks/results/compat_coverage.json`
  - `site/data/bench_summary.json` — generated from `benchmarks/results/bench_compare.json`
  - `site/data/site_meta.json` — synced from `app/bloodb/package.blood` and `workspace.blood`
  - `site/assets/svg/*` — synced from `assets/svg/`
  - `site/js/bloodb_wasm_client.mjs` — synced from `wasm/harness/bloodb_wasm_client.mjs`
- **Decoupled WASM Playground (Plan A -> Plan C fallback)**:
  - Loads `bloodb.wasm` off the main thread in `site/js/playground_worker.mjs`.
  - Default URL: `./wasm/bloodb.wasm` (ignored by git via `site/wasm/*.wasm`).
  - Configurable via `<meta name="bloodb-wasm-url">`, `window.BLOODB_WASM_URL`, or `?wasmUrl=<url>`.
  - Gracefully displays a clearly labeled **Plan C Static Fallback Notice** if WebAssembly/Workers are unavailable or `bloodb.wasm` is not staged.

## Local Preview & Deployment

```bash
# 1. Sync generated data, SVGs, and build/stage bloodb.wasm (~0.58 MiB brotli):
python3 scripts/build_site.py sync --build-wasm --opt z

# 2. Verify generated site files are fresh (CI check):
python3 scripts/build_site.py check

# 3. Preview locally over HTTP (required for ES Modules & WebAssembly MIME types):
python3 -m http.server 8080 --directory site
```

For GitHub Pages, enable **Settings -> Pages -> Build and deployment -> Source: GitHub Actions** and use [`.github/workflows/pages.yml`](../.github/workflows/pages.yml) (deploys automatically after `.github/workflows/release.yml` succeeds, or independently via `workflow_dispatch` with an `include_wasm` toggle). For Cloudflare Pages or external hosts, run `python3 scripts/build_site.py sync --build-wasm --opt z` in your build step and publish `site/` with `Content-Type: application/wasm` for `.wasm` assets.
