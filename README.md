<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/logo-light.svg">
    <img alt="BlooDB" src="assets/svg/logo-light.svg" width="400">
  </picture>
</p>

<p align="center">
  <strong>Drop-in MongoDB-compatible test database</strong><br>
  <!-- BEGIN:BENCHMARK_HERO -->2.9 ms in-memory startup · ~6.5 MiB binary · Zero npm deps · No Docker<!-- END:BENCHMARK_HERO --><br>
  Written in pure safe <a href="https://github.com/anomalyco/blood">Blood</a>. Prebuilt for Linux (x64 / arm64) and Apple Silicon.
</p>

<p align="center">
  <a href="https://github.com/anomalyco/blood"><img alt="Blood 0.0.30" src="https://img.shields.io/badge/Blood-0.0.30-dc1f3a?style=flat-square&labelColor=090909"></a>
  <a href="app/bloodb/package.blood"><img alt="Version 0.3.3" src="https://img.shields.io/badge/Version-0.3.3-2a3042?style=flat-square&labelColor=090909"></a>
  <a href="#why-bloodb"><img alt="Safety: 0 unsafe, no C FFI" src="https://img.shields.io/badge/Safety-0%20unsafe%20%C2%B7%20no%20C%20FFI-2ea043?style=flat-square&labelColor=090909"></a>
  <a href="#non-production-notice"><img alt="Status: test-ready (non-production)" src="https://img.shields.io/badge/Status-test--ready%20(non--production)-d29922?style=flat-square&labelColor=090909"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/github/license/heishi1HUMANITY/bloodb?style=flat-square&label=License&labelColor=090909&color=2a3042"></a>
</p>

<p align="center">
  <a href="docs/migration.md">Migration Guide</a> ·
  <a href="examples/">Examples</a> ·
  <a href="docs/benchmarks.md">Benchmarks</a> ·
  <a href="docs/compatibility.md">Compatibility Scorecard</a> ·
  <a href="docs/architecture.md">Architecture</a>
</p>

---

## Quickstart (Node.js / Mongoose)

```bash
npm install -D @bloodb/bloodb
```

```js
import { start } from "@bloodb/bloodb"; // or: import { BloodbMemoryServer } from "@bloodb/bloodb"
import mongoose from "mongoose";

const db = await start(); // --in-memory + ephemeral ports by default (or BloodbMemoryServer.create())
await mongoose.connect(db.getUri("test"));
// ... run your tests ...
await mongoose.disconnect();
await db.stop();
```

Prebuilt tarballs (`linux-x64` / `linux-arm64` glibc >= 2.36 and `darwin-arm64` Apple Silicon; musl/Alpine not supported) are verified by SHA-256 on install with zero Blood toolchain required. See [`docs/migration.md`](docs/migration.md) (migrating from `mongodb-memory-server`), [`examples/`](examples/) (Mongoose, Vitest, Jest, PyMongo, GitHub Actions), [`docs/benchmarks.md`](docs/benchmarks.md), [`docs/compatibility.md`](docs/compatibility.md), and [`docs/architecture.md`](docs/architecture.md).

<!-- BEGIN:BENCHMARK_SUMMARY -->
## BlooDB `v0.3.1` vs `mongodb-memory-server` (`mongod 8.3.16`)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-lifecycle-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-lifecycle-light.svg">
    <img alt="BlooDB v0.3.1 vs mongodb-memory-server (mongod 8.3.16) Test Suite Speed: Startup + Ping + Stop 4.5 ms in-memory (116.3×) and 50.1 ms disk (10.4×) vs 519.4 ms mongod; 140-op Wire CRUD 44.7 ms in-memory (16.3×) vs 729.2 ms mongod j:false; Mongoose v9 suite 102.2 ms in-memory (7.0×) vs 719.2 ms mongod" src="assets/svg/bench-lifecycle-light.svg" width="840">
  </picture>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-footprint-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-footprint-light.svg">
    <img alt="BlooDB v0.3.1 vs mongodb-memory-server (mongod 8.3.16) Memory and Distribution Footprint: Peak RSS 7.3 MiB vs 185.5 MiB (~25× less); binary 6.5 MiB vs 161.4 MiB (~25× smaller); npm 66.7 KiB (0 deps) vs 13.9 MiB (~213× smaller)" src="assets/svg/bench-footprint-light.svg" width="840">
  </picture>
</p>

| Benchmark / Footprint | `mongodb-memory-server` (`mongod 8.3.16`) | BlooDB `v0.3.1` (`disk`, `SyncMode.Stable`) | BlooDB `v0.3.1` (`--in-memory`, `MemFs`) |
| :--- | ---: | ---: | ---: |
| **Startup + Ping + Stop** *(median of 5)* | 519.4 ms | 50.1 ms (**10.4×**) | **4.5 ms** (**116.3×**) |
| **140-op `OP_MSG` CRUD Total** *(median of 5)* | 874.1 ms *(`j:true`)* / 729.2 ms *(`j:false`)* | 448.9 ms (**1.9× vs `j:true` · 1.6× vs `j:false`**) | **44.7 ms** (**16.3× vs `j:false`**) |
| **Mongoose v9 Suite (13 cases) Total** *(median of 5)* | 719.2 ms | 213.1 ms (**3.4×**) | **102.2 ms** (**7.0×**) |
| **Peak RSS (`VmHWM`, Mongoose Suite)** | 185.5 MiB | **7.3 MiB** (**~25× less**) | **7.3 MiB** (**~25× less**) |
| **Binary / npm Footprint** | 161.4 MiB `mongod` / 13.9 MiB npm (50 pkgs) | **6.53 MiB** portable (6.28 MiB native, 3.10 MiB `linux-x64` `.tar.gz`) / **66.7 KiB** npm (0 deps) | **6.53 MiB** portable (6.28 MiB native, 3.10 MiB `linux-x64` `.tar.gz`) / **66.7 KiB** npm (0 deps) |

*Measured on 2026-12-30 on Ubuntu 24.04 (4 vCPU Xeon 8581C, Linux `6.18.65`) comparing `mongod 8.3.16` against BlooDB `v0.3.1` (`f0b396f`, Blood `0.0.27`): Bench 1–3 used the host-native `dist/bloodb` binary (the `npm` release tarball ships the portable `BLOOD_CPU=generic` build). `--in-memory` (`std.sys.MemFs`) eliminates host disk files and sync syscalls (`0` `fsync`/`fdatasync` calls observed under `strace -c -w -f`), leaving synchronous TCP/BSON roundtrips and single-connection request execution as the observed bottleneck; `disk` mode enforces per-append WAL `fsync` (`SyncMode.Stable`: 85 sync calls, 413.04 ms in `strace -c -w`), so its 140-op workload-only time (397.8 ms) is slower than `mongoms` `j:false` (201.3 ms) and slower than `j:true` (352.5 ms; `slower` / `slower`), while total suite time is `faster` vs `j:false` and `faster` vs `j:true`. See [`docs/benchmarks.md`](docs/benchmarks.md) for full methodology, min–max ranges, `strace` limiter analysis, and exact reproduction commands.*
<!-- END:BENCHMARK_SUMMARY -->

<!-- BEGIN:COMPAT_SCORECARD -->
## MongoDB Compatibility Scorecard (vs Real `mongod 8.3.16`)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/compat-scorecard-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/compat-scorecard-light.svg">
    <img alt="BlooDB v0.3.3 MongoDB Wire Compatibility Scorecard vs mongod 8.3.16: 97/97 (100.00%) live driver cases matched, 0 silent ignores, 15/17 (88.24%) Core CRUD verified, 46/127 (36.22%) catalog features verified (55/127 = 43.31% incl. partial), 10/40 explicit rejections verified" src="assets/svg/compat-scorecard-light.svg" width="840">
  </picture>
</p>

Verified via `scripts/mongo_compat/run_compat.py --target both --strict --update-scorecard` on `2027-01-02` (`127` cataloged features in [`scripts/mongo_compat/compat_catalog.json`](scripts/mongo_compat/compat_catalog.json); full report in [`docs/compatibility.md`](docs/compatibility.md) and [`benchmarks/results/compat_coverage.json`](benchmarks/results/compat_coverage.json)):

| Metric | Value | Breakdown |
| :--- | ---: | :--- |
| **MongoDB Compatibility Catalog Coverage (Verified)** | **36.22%** | `46/127` strict (`55/127` = `43.31%` incl. partial) |
| **Core CRUD Coverage (Verified)** | **88.24%** | `15/17` strict (`16/17` = `94.12%` incl. partial) |
| **Driver Compatibility (Live vs `mongod`)** | **100.00%** | `97/97` cases (`0` diffs) |
| **Explicit Rejection Coverage** | **25.00%** | `10/40` Wire-unsupported catalog features live-verified |
| **Silent-Ignore Violations** | **0** | Required `0` |

| Suite | Driver | Version | Cases | Match | `parity` | `error_parity` | `unsupported_must_error` | Silent Ignores |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `pymongo` | Python `pymongo` | `4.20.3` | 42 | **42** | 31/31 | 1/1 | 10/10 | 0 |
| `node_driver` | Node.js `mongodb` | `7.10.1` | 42 | **42** | 31/31 | 1/1 | 10/10 | 0 |
| `mongoose_app` | Node.js `mongoose` | `9.13.7` | 13 | **13** | 12/12 | 1/1 | 0/0 | 0 |
| **Total** | | | **97** | **97** | **74/74** | **3/3** | **20/20** | **0** |

<details>
<summary>Catalog Status &amp; Category Breakdown (6 states, 9 categories — 127 features)</summary>

#### 6-State Status Breakdown

| Status | Count | Share |
| :--- | ---: | ---: |
| `supported_verified` | 46 | 36.22% |
| `supported_partial` | 9 | 7.09% |
| `supported_http_only` | 6 | 4.72% |
| `fail_closed_unsupported` | 9 | 7.09% |
| `not_implemented` | 25 | 19.69% |
| `unverified` | 32 | 25.20% |

#### Category Coverage Breakdown

| Category | Verified | Partial | HTTP-only | Fail-Closed | Unverified | Not Impl | Total |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Core CRUD Operations (`core_crud`) | 15 | 1 | 0 | 0 | 0 | 1 | **17** |
| Query & Projection Operators (`query_operators`) | 6 | 0 | 0 | 0 | 9 | 3 | **18** |
| Update Operators & Modifiers (`update_operators`) | 4 | 1 | 0 | 0 | 9 | 2 | **16** |
| Aggregation Pipeline Stages & Accumulators (`aggregation`) | 6 | 1 | 0 | 0 | 6 | 8 | **21** |
| Secondary Indexes & Query Planning (`indexes`) | 1 | 1 | 2 | 0 | 5 | 3 | **12** |
| BSON Data Types & Cross-Type Ordering (`bson_types`) | 5 | 2 | 0 | 0 | 0 | 2 | **9** |
| Database, Collection & Admin Commands (`commands_ddl`) | 6 | 2 | 1 | 0 | 2 | 6 | **17** |
| Wire Protocol, Sessions, Multi-DB & Concurrency (`wire_protocol`) | 3 | 1 | 3 | 0 | 1 | 0 | **8** |
| Unsupported Wire Options & Fail-Closed Rejections (`wire_fail_closed`) | 0 | 0 | 0 | 9 | 0 | 0 | **9** |

</details>

### Verified Fail-Closed Wire Rejections

BlooDB refuses unsupported Wire commands and options with explicit MongoDB error codes instead of silently ignoring them:

| Unsupported Wire Feature | Status | Fail-Closed Error | Details |
| :--- | :--- | :--- | :--- |
| Multi-document ACID transactions | `supported_http_only` | `20` (`IllegalOperation`) | Alternative: HTTP /api (transaction, beginTransaction/commitTransaction/abortTransaction), CLI, Shell; 2 live compat case(s) |
| collation option | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |
| hint index override option | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |
| let variable bindings option | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |
| arrayFilters positional update option | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |
| Aggregation pipeline updates (update / findAndModify array update) | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |
| capped: true collections | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |
| bypassDocumentValidation: true option | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |
| $out aggregation stage | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |
| $merge aggregation stage | `fail_closed_unsupported` | `2` (`INVALID_QUERY`) | 2 live compat case(s) |

> *Additional fail-closed Wire gates verified in `scripts/e2e_review_suite.py` and Blood unit tests:* auth-enabled Wire commands (`13` `UNAUTHORIZED`) and malformed `$db` / `<db>.<col>` namespaces (`73` `InvalidNamespace`).
<!-- END:COMPAT_SCORECARD -->

## Non-Production Notice

> **BlooDB is NOT recommended for production deployments yet.**
>
> - **Toolchain maturity**: Blood `0.0.30` itself is pre-alpha, and its `tls` and cryptography packages are unaudited; terminate TLS in front of BlooDB (e.g., Caddy, nginx, HAProxy) on untrusted networks.
> - **Planned for v0.4**: Crash-injection `SimFs` WAL/page proofs, reducing bulk-ingest worker-pool RSS retention, and replacing `O(N^2)` 50k checkpoint `keyLsns` construction.
> - **Isolation & permissions**: Implements Optimistic Snapshot Isolation (plus scan/DDL conflict detection), not full SSI for range phantoms. Always keep `--data` directories `chmod 700` owned by the BlooDB OS user.

## Why BlooDB?

- **Pure Safe Blood (`v0.0.30`)** — Zero `unsafe`, zero raw C FFI, compile-time ownership, and explicit capability grants (`Fs`, `Net`, `Clock`, `Random`) in [`workspace.blood`](workspace.blood).
- **MongoDB Wire + Ergonomics Without Cluster Overhead** — Concurrent TCP reactor for `OP_MSG` / `OP_QUERY` (`--mongo-port 0` ephemeral support, arbitrary DB namespaces, BSON `ObjectId`/`DateTime`/`Binary`/`Decimal128`), 12-stage aggregation pipelines, and full-parity indexes (`B-tree`, unique, compound, sparse, partial, TTL, covered).
- **Built-In Hybrid Search & ACID** — EN/JA BM25 full-text search (NFKC + CJK bigrams), 64d NSW vector similarity search, and single-node multi-document ACID transactions over HTTP/CLI/Shell.
- **Crash-Safe Disk Mode & Zero-Disk Test Mode** — Generational Zstd-compressed slotted pages (`BPAG`), SHA-256 checksummed snapshots (`BLOODB03`) and WAL (`BW4L`), atomic differential checkpoints, hot backups, PITR, plus opt-in `--in-memory` (`std.sys.MemFs`), `--port 0`, `--mongo-port 0`, and `--ready-json`.

## Five Modes, One Binary

| Mode | Command | Description |
| :--- | :--- | :--- |
| **HTTP / TLS 1.3 Server** | `bloodb serve` | MQL RPC (`/api`, `/api/stream`), REST (`/db/{col}/{op}`), SSE (`/changes`), Prometheus (`/metrics`), WAL replication (`/repl/wal`), and embedded **BlooDB Studio** (`/`) |
| **MongoDB Wire Gateway** | `bloodb serve --mongo-port 27017\|0` | Concurrent TCP `OP_MSG` / `OP_QUERY` gateway with `--ready-json` startup discovery |
| **CLI** | `bloodb query \| import \| export \| checkpoint \| backup \| pitr \| stats` | One-shot queries, NDJSON/JSON bulk import/export, online hot backups, and PITR |
| **Interactive Shell** | `bloodb shell` | Line-oriented MQL & interactive transaction console (`--data` or `--in-memory`) |
| **RFC 3875 CGI** | `bloodb.cgi` / `bloodb cgi` | Zero-daemon mode (auto-detected via `GATEWAY_INTERFACE` or `*.cgi`) with `flock` locking |

## Build from Source

Requires **[Blood `0.0.30`](https://github.com/anomalyco/blood)** (pinned in [`workspace.blood`](workspace.blood)) and **Clang 16+** (Clang 18+ on Linux arm64, Apple Clang 17+ on macOS arm64):

```bash
blood pkg fetch
blood check --all-errors && blood test
blood run scripts/build.blood          # outputs dist/bloodb (native) and dist/bloodb.cgi (portable generic CPU)
blood run scripts/verify.blood         # runs 6-gate unit, DST, CLI, CGI, HTTP/TLS, Wire & replication suite
python3 scripts/package_release.py     # auto-detects host platform (or pass --platform) -> dist/release/bloodb-v0.3.3-<platform>.tar.gz + SHA256SUMS.txt
```

### Server & CLI Quick Reference

```bash
# In-memory server with OS-assigned ephemeral ports and single-line JSON readiness
./dist/bloodb serve --in-memory --port 0 --mongo-port 0 --ready-json

# Persistent HTTP + MongoDB Wire server (with confined backup/PITR root)
./dist/bloodb serve --host 127.0.0.1 --port 7654 --mongo-port 27017 --data ./bloodb_data --backup-dir ./bloodb_backups

# Native TLS 1.3 / Streaming read replica
./dist/bloodb serve --host 127.0.0.1 --port 7443 --data ./bloodb_data --tls-cert server.crt --tls-key server.key
./dist/bloodb serve --host 127.0.0.1 --port 7655 --data ./replica_data --replica-of http://127.0.0.1:7654
```

#### Hot Backup & PITR Security Requirements (HTTP / CGI vs. Local CLI)

- **Explicit backup root required for HTTP & CGI (`403` when unset):** Networked `backup` and `restorePitr` over HTTP (`bloodb serve`) and CGI (`bloodb.cgi`) fail closed with HTTP `403 Forbidden` unless configured via `--backup-dir DIR` or `BLOODB_BACKUP_DIR` (`--backup-dir` takes precedence over `BLOODB_BACKUP_DIR`). In CGI mode, configure `BLOODB_BACKUP_DIR` pointing outside all webroots.
- **Confined paths:** Relative `destDir` (and explicit `restorePitr` `sourceDir`) paths over HTTP/CGI resolve relative to the configured backup root; absolute paths outside that root (or escaping via `..` / symlinks) return `403 Forbidden`. Omitted `sourceDir` in `restorePitr` reads from the active `--data` directory. Direct local CLI commands (`bloodb backup`, `bloodb pitr`) remain unconfined and resolve paths normally against the caller's working directory.
- **Root-only `auth.bdb` & `authIncluded`:** Non-root backups/PITR (e.g. `dbAdmin`) never copy `auth.bdb` (`authIncluded: false`). Always inspect `.result.authIncluded` (and `<destDir>/backup_manifest.json`) before restoring. See the [v0.3.1 -> v0.3.2 Backup & PITR Upgrade Guide](docs/migration.md#upgrading-from-v031-backup--pitr-root-confinement) for full migration steps and CGI examples.

## Brand & License

- Brand assets &amp; vector guidelines: [`assets/VI_GUIDELINES.md`](assets/VI_GUIDELINES.md) (regenerate logos via `blood run scripts/gen_logo.blood`)
- Licensed under the [MIT License](LICENSE).
