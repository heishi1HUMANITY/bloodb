# BlooDB `wasm32` Browser Playground Spike & Go/No-Go Report

**Tracking Issue**: [#24](https://github.com/heishi1HUMANITY/bloodb/issues/24) (Milestone `v0.3.3`)  
**Feeds**: [#25](https://github.com/heishi1HUMANITY/bloodb/issues/25) (Official BlooDB Website & Interactive Playground)  
**Decision**: **GO — Plan A (100% Client-Side WebAssembly Playground)**

---

## 1. Executive Summary

Real `bloodb.doc`, `bloodb.engine` (including `regex` and `std.sys.MemFs`), and `bloodb.command` sources compile cleanly to `wasm32-unknown-unknown` (`--emit cdylib`) on the pinned **Blood `0.0.28`** toolchain with zero modifications to core packages and zero `std.Unsafe` or mutable globals.

All provisional Go/No-Go criteria from #24 pass with wide headroom:

| Criterion (#24) | Target | Measured Result | Status |
|---|---|---|---|
| Real `bloodb.doc` + `bloodb.engine` + `bloodb.command` compile to `wasm32` | Compiles & links | Compiles & links cleanly via `packages/wasm` (`bloodb.wasm`) | **PASS** |
| `MemFs` runs cleanly in WebAssembly | No host FS syscalls | `std.sys.MemFs()` + `std.sys.MemoryVolume` / `VolumeSwap` | **PASS** |
| Core CRUD, Aggregation, Indexing, Regex end-to-end | Full parity | 20/20 cases pass (CRUD, 12-stage agg ops, B-tree/unique indexes, `IXSCAN`, `$regex`) | **PASS** |
| Multi-call session persistence | State persists across RPC calls | `std.hot` opaque `u64` handle persists `Engine` + `MemoryVolume` | **PASS** |
| Compressed WASM bundle size | `<= 5 MiB` | **1.06 MiB** gzip-9 / **0.74 MiB** brotli-11 (`--opt 2`); **0.78 MiB** gzip-9 / **0.58 MiB** brotli-11 (`--opt z`) | **PASS** |
| Cold initialization latency | `<= 2,000 ms` | **19.3 ms** (Node.js V8) / **22.3 ms** (Headless Chrome Web Worker) | **PASS** |
| Non-blocking Web Worker execution | Off main thread | Verified in Chrome Web Worker (`wasm/harness/worker.mjs`); standard APIs for Firefox & Safari | **PASS** |
| One-click state reset | Instant clean wipe | **0.10 ms** (Chrome Worker) / **0.39 ms** (Node.js) via `bloodb_session_reset` | **PASS** |
| Native-vs-WASM parity | Identical JSON results | **20/20** identical HTTP status + JSON payloads vs `dist/bloodb serve --in-memory` | **PASS** |

---

## 2. Architecture & Safety Invariants

- **Zero changes to core packages**: `packages/doc`, `packages/engine`, and `packages/command` remain 100% Pure Safe Blood with zero `unsafe`, zero FFI, and zero `wasm32`-specific branches. `workspace.blood` and `package.lock` are untouched.
- **Isolated `cdylib` bridge (`packages/wasm/`)**:
  - Confines `ffi` (`--allow-undefined` and explicit `symbols` allowlist) strictly to `packages/wasm/package.blood`.
  - Uses **zero `std.Unsafe`** and **zero mutable globals**.
  - Persists `linear struct WasmSession` (`Engine` + `std.sys.MemoryVolume` + `last_reply` buffer) across calls behind an opaque `u64` handle in `std.hot` (`try_box_new`, `try_box_claim`, `try_box_put`, `try_box_into_inner`).
  - Mounts/unmounts `MemoryVolume` via `std.sys.VolumeSwap.swap` inside `provide { std.sys.MemFs(), ... }` on every RPC call so WAL, snapshots, locks, and collections persist seamlessly across calls.
  - Provides browser-compatible `std.sys.Clock` and `std.sys.Random` layers over minimal JS host imports (`bloodb_host_now_ns`, `bloodb_host_wall_ms`, `bloodb_host_tz_offset_secs`, `bloodb_host_random_fill`), plus a deterministic `Clock.Fixed` + `Random.Fixed` mode for reproducible parity runs.
- **Memory & Trap Hygiene (`wasm/harness/bloodb_wasm_client.mjs`)**:
  - Uses exported `blood_alloc(n, 16) >>> 0` and `blood_free(p, n)` for request/response scratch buffers and calls `__wasm_call_ctors()` once after instantiation.
  - Always refreshes `Uint8Array(memory.buffer)` views after `blood_alloc` / `bloodb_exec_json` to stay safe across `memory.grow`.
  - On any escaping `WebAssembly.RuntimeError` trap, marks the instance poisoned, discards it, and cleanly re-instantiates via `recover()` (verified by automated `trap_test` in both Node.js and Chrome Web Worker).

### Exported ABI

| Export | Signature | Purpose |
|---|---|---|
| `bloodb_session_create` | `(deterministic: u32) -> u64` | Create `Engine.new_in_memory` + `MemoryVolume` handle (`0` on failure) |
| `bloodb_session_reset` | `(handle: u64) -> i32` | Close old `MemoryVolume` and reset handle to fresh in-memory state (`1` = ok) |
| `bloodb_session_drop` | `(handle: u64) -> i32` | Destroy handle and release `Engine` + `MemoryVolume` (`1` = ok) |
| `bloodb_exec_json` | `(handle: u64, req_ptr: u32, req_len: u32) -> i32` | Execute raw JSON command via `execute_json_command`; returns HTTP status (`200`, `400`, `409`, ...) |
| `bloodb_reply_len` | `(handle: u64) -> u32` | Byte length of last JSON reply stored in session |
| `bloodb_reply_copy` | `(handle: u64, dst_ptr: u32, dst_len: u32) -> u32` | Copy last JSON reply into caller-allocated scratch buffer |

---

## 3. Reproducible Build & Benchmarks

### Prerequisites
- Pinned toolchain: **Blood `0.0.28`** (`workspace.blood`).
- WebAssembly linker: `wasm-ld` via `BLOOD_WASM_LD=/path/to/wasm-ld` (or `wasm-ld` on `PATH` / LLVM `lld` package). `scripts/build_wasm.py` auto-discovers `wasm-ld` from `BLOOD_WASM_LD`, `PATH`, and standard LLVM/Rustup locations.

### Reproducible Commands
```bash
# 1. Build wasm32 cdylib and measure raw / gzip-9 / brotli-11 sizes
python3 scripts/build_wasm.py --opt 2 --wasm-stack-size 1048576 --out dist/bloodb.wasm

# 2. Build native bloodb binary
blood run scripts/build.blood

# 3. Run shared native-vs-WASM parity suite (add --browser for headless Chrome Web Worker check)
python3 scripts/wasm_parity.py --binary dist/bloodb --wasm dist/bloodb.wasm --browser
```

### Measured Bundle Sizes (Blood `0.0.28`, `--wasm-stack-size 1048576`)

| Optimization Flag | Raw Size | Gzip-9 Size | Brotli-11 Size | `<= 5 MiB` Target |
|---|---|---|---|---|
| `--opt 2` (default) | 2,971,296 B (2.834 MiB) | 1,109,797 B (1.058 MiB) | 778,460 B (0.742 MiB) | **PASS** (4.7x–6.7x under) |
| `--opt s` | 2,435,530 B (2.323 MiB) | 921,032 B (0.878 MiB) | 661,780 B (0.631 MiB) | **PASS** (5.7x–7.9x under) |
| `--opt z` | 2,124,052 B (2.026 MiB) | 821,189 B (0.783 MiB) | 607,643 B (0.579 MiB) | **PASS** (6.4x–8.6x under) |

### Measured Latency & Parity (20 Shared Cases)

| Metric | Node.js v22 (V8) | Headless Google Chrome (Web Worker) | Native `bloodb serve --in-memory` |
|---|---|---|---|
| Cold instantiation + session create | 19.34 ms | 22.30 ms | N/A |
| Average command execution (20 cases) | 5.73 ms | < 5 ms (non-blocking off UI thread) | 3.03 ms (over localhost HTTP) |
| One-click state reset | 0.39 ms | 0.10 ms | N/A |
| Trap detection + instance recovery | 23.65 ms | 13.20 ms | N/A |
| Parity vs native (`parity_cases.json`) | **20 / 20 PASS** | **20 / 20 PASS** | Baseline |

### Cross-Browser Compatibility Notes (Chrome / Firefox / Safari)

- **Chrome**: Verified directly in headless Google Chrome (`/usr/bin/google-chrome`) running `wasm/harness/index.html` + `wasm/harness/worker.mjs` with 20/20 parity, one-click reset, and trap recovery.
- **Firefox & Safari**: The runtime relies exclusively on standard Baseline web platform APIs:
  - WebAssembly 1.0 + BigInt (`i64` imports/exports) + SIMD128 (supported in Chrome 91+, Firefox 89+, Safari 16.4+).
  - Standard Web Workers (`new Worker(..., { type: "module" })` supported in Chrome 80+, Firefox 114+, Safari 15+; can also be bundled as a classic worker for older Safari/Firefox if needed in #25).
  - `crypto.getRandomValues`, `performance.now()`, `Date.now()`, `TextEncoder`/`TextDecoder`.
  - If #25 requires support for pre-SIMD128 browsers, `BLOOD_CPU=-mno-simd128` disables SIMD128 at compile time without code changes.
  - Note: Only headless Chrome is installed in this Linux CI/sandbox environment; manual smoke testing in Firefox and Safari should be performed during #25 pre-launch QA.

---

## 4. Formal Architecture Recommendation for Issue #25

Following #24's fallback priority order (**Plan A WASM → Plan C Pre-executed → Plan B Sandbox**):

1. **Selected Architecture — Plan A (100% Client-Side WASM Playground)**:
   - Recommended build profile for #25: `python3 scripts/build_wasm.py --opt z --wasm-stack-size 1048576` (**0.58 MiB brotli / 0.78 MiB gzip**, ~22 ms cold init in Web Worker).
   - Zero backend infrastructure cost, zero server-side abuse surface, instant one-click state reset, and 100% native-identical query/aggregation/index semantics running directly in the visitor's browser.
   - Serve `bloodb.wasm` as a static asset alongside `site/` (GitHub Pages / Cloudflare Pages) with `Content-Type: application/wasm` and immutable cache headers.
2. **Fallback Trigger to Plan C (Pre-Executed Static Results)**:
   - Only needed if a user's browser lacks WebAssembly or Web Workers (e.g. restricted environments or legacy browsers). In #25, the Playground UI can gracefully degrade to clearly labeled pre-executed preset outputs if `typeof WebAssembly === "undefined"` or Worker initialization fails.
3. **Plan B (Ephemeral Sandboxed `bloodb serve --in-memory`)**:
   - **Not recommended** for v0.3.3. Plan A completely eliminates server ops and abuse-mitigation overhead while delivering sub-30 ms cold starts.
