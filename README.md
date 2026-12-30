<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/logo-light.svg">
    <img alt="BlooDB" src="assets/svg/logo-light.svg" width="400">
  </picture>
</p>

<p align="center">
  <strong>A standalone ~6.7 MB MongoDB-compatible database in pure safe <a href="https://github.com/anomalyco/blood">Blood</a>.</strong><br>
  Zero <code>unsafe</code>. Zero C FFI. Zero runtime dependencies — built first for fast test suites, ready to grow into small apps.
</p>

<p align="center">
  <a href="https://github.com/anomalyco/blood"><img alt="Blood 0.0.27" src="https://img.shields.io/badge/Blood-0.0.27-dc1f3a?style=flat-square&labelColor=090909"></a>
  <a href="app/bloodb/package.blood"><img alt="Version 0.3.1" src="https://img.shields.io/badge/Version-0.3.1-2a3042?style=flat-square&labelColor=090909"></a>
  <a href="#why-bloodb"><img alt="Safety: 0 unsafe, no C FFI" src="https://img.shields.io/badge/Safety-0%20unsafe%20%C2%B7%20no%20C%20FFI-2ea043?style=flat-square&labelColor=090909"></a>
  <a href="#non-production-notice"><img alt="Status: v0.3 test-ready (non-production)" src="https://img.shields.io/badge/Status-v0.3%20test--ready%20(non--production)-d29922?style=flat-square&labelColor=090909"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/github/license/heishi1HUMANITY/bloodb?style=flat-square&label=License&labelColor=090909&color=2a3042"></a>
</p>

---

## Quickstart (Node.js / Mongoose)

```bash
npm install -D @bloodb/bloodb
```

```js
import { start } from "@bloodb/bloodb";
import mongoose from "mongoose";

const db = await start(); // --in-memory + ephemeral ports by default
await mongoose.connect(db.getUri("test"));

// ... run your tests ...

await mongoose.disconnect();
await db.stop();
```

Or use the `BloodbMemoryServer` drop-in API (`linux-x64` / `linux-arm64` glibc >= 2.36 and `darwin-arm64` Apple Silicon prebuilt binaries verified by SHA-256 on install; ARM64 tarballs ship from `v0.3.1+`, and musl/Alpine is not supported by prebuilt binaries; zero Blood toolchain required):

```js
import { BloodbMemoryServer } from "@bloodb/bloodb";

const mongod = await BloodbMemoryServer.create();
const uri = mongod.getUri("myapp_test");
// ...
await mongod.stop();
```

## BlooDB `v0.3.0` vs `mongodb-memory-server` (`mongod 8.3.16`)

Measured on Ubuntu 24.04 (4 vCPU Xeon 8581C, Linux `6.18.65`, `127.0.0.1` loopback) across **5 interleaved runs** per benchmark (`scripts/mongo_compat/bench_compare.py --pairs 5`) using the host-native `dist/bloodb` binary (the `npm` release tarball ships the portable `BLOOD_CPU=generic` build).

### Lifecycle, Wire CRUD & Real Mongoose v9 App Suite

| Benchmark | `mongodb-memory-server` (`mongod 8.3.16`) | BlooDB `0.3.0` (`disk`, `SyncMode.Stable`) | BlooDB `0.3.0 --in-memory` (`MemFs`) |
| :--- | ---: | ---: | ---: |
| **Bench 1: Startup + Ping + Stop** *(5 triplets)* | 556.34 ms *(509.49–670.38 ms)* | 51.55 ms *(28.25–55.92 ms, **10.79×**)* | **30.02 ms** *(6.02–31.27 ms, **18.53×**)* |
| **Bench 2: 140-op `OP_MSG` CRUD Total** *(5 quads)* | 787.79 ms *(`j:false`)* / 936.87 ms *(`j:true`)* | 508.99 ms *(485.87–528.26 ms, **1.55× / 1.84×**)* | **48.27 ms** *(46.21–50.76 ms, **16.32×**)* |
| **Bench 2: 140-op Workload Only** | 219.70 ms *(`j:false`)* / 402.67 ms *(`j:true`)* | 459.05 ms *(434.85–475.41 ms)* | **18.28 ms** *(16.18–20.14 ms, **12.02×**)* |
| **Bench 3: Mongoose v9 Suite (13 cases) Total** *(5 triplets)* | 844.99 ms *(802.16–869.77 ms)* | 250.24 ms *(242.54–254.78 ms, **3.38×**)* | **123.10 ms** *(115.41–133.66 ms, **6.86×**)* |
| **Bench 3: Startup / Suite / Teardown** | 354.76 / 286.19 / 181.08 ms | 24.77 / 210.26 / 14.09 ms | **2.53 / 104.27 / 15.54 ms** |
| **Bench 3: Peak RSS (`VmHWM`)** | 185.31 MiB *(189,756 KiB)* | **7.35 MiB** *(7,524 KiB, **~25×** less)* | **7.42 MiB** *(7,596 KiB, **~25×** less)* |

### Download & Binary Footprint

| Artifact | `mongodb-memory-server` (`mongod 8.3.16`) | BlooDB `0.3.0` |
| :--- | ---: | ---: |
| **Release Archive (Compressed)** | *(downloads official MongoDB `.tgz` on first run; extracted `mongod` binary on disk is `161.43 MiB`)* | **3.14 MiB** (`bloodb-v0.3.0-linux-x64.tar.gz`) |
| **Executable Binary (Uncompressed)** | 161.43 MiB (`169,266,528` B) | **6.63 MiB** portable (`6,949,280` B) / **6.44 MiB** native (`6,756,768` B) |
| **npm Package & Deps (Unpacked on Disk)** | 13.86 MiB (`50` packages in `node_modules`) | **34.53 KiB** unpacked (`10.31 KiB` `.tgz`, **0 dependencies**) |

*Primary limiter note:* `bloodb` (`disk`) executes synchronous per-write WAL `fsync`/`fdatasync` (`SyncMode.Stable`: 85 sync calls, 497.86 ms in `strace -c -w -f` during Bench 2), making its 140-op workload slower than **both** `mongoms` (`j:false`) **and** `mongoms` (`j:true`), while fast startup/teardown makes total test runs **1.55×** (Bench 2 vs `j:false`), **1.84×** (Bench 2 vs `j:true`), and **3.38×** (Bench 3 Mongoose) faster. `--in-memory` (`std.sys.MemFs`, 0 host files, 0 sync calls) eliminates disk fsync overhead and is limited only by synchronous TCP/BSON roundtrips (**6.86×** faster Mongoose total, **18.53×** faster startup+ping+stop). Bench 1–3 measured host-native `dist/bloodb`, whereas the `npm` release tarball ships the portable `BLOOD_CPU=generic` build.

<!-- BEGIN:COMPAT_SCORECARD -->
## MongoDB Compatibility Scorecard (vs Real `mongod 8.3.16`)

Verified via `scripts/mongo_compat/run_compat.py --target both --strict --update-scorecard` on `2026-12-30` (`127` cataloged features in [`scripts/mongo_compat/compat_catalog.json`](scripts/mongo_compat/compat_catalog.json); full report in [`docs/compatibility.md`](docs/compatibility.md) and [`benchmarks/results/compat_coverage.json`](benchmarks/results/compat_coverage.json)):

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

> **BlooDB v0.3 is NOT recommended for production deployments yet.**
>
> - **Toolchain maturity**: Blood `0.0.27` itself is pre-alpha, and its `tls` and cryptography packages are unaudited; terminate TLS in front of BlooDB (e.g., Caddy, nginx, HAProxy) on untrusted networks.
> - **Planned for v0.4**: Crash-injection `SimFs` WAL/page proofs, reducing bulk-ingest worker-pool RSS retention, and replacing `O(N^2)` 50k checkpoint `keyLsns` construction.
> - **Isolation & permissions**: Implements Optimistic Snapshot Isolation (plus scan/DDL conflict detection), not full SSI for range phantoms. Always keep `--data` directories `chmod 700` owned by the BlooDB OS user.

## Why BlooDB?

- **Pure Safe Blood (`v0.0.27`)** — Zero `unsafe`, zero raw C FFI, compile-time ownership, and explicit capability grants (`Fs`, `Net`, `Clock`, `Random`) in [`workspace.blood`](workspace.blood).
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

Requires **[Blood `0.0.27`](https://github.com/anomalyco/blood)** (pinned in [`workspace.blood`](workspace.blood)) and **Clang 16+**:

```bash
blood pkg fetch
blood check --all-errors && blood test
blood run scripts/build.blood          # outputs dist/bloodb (native) and dist/bloodb.cgi (portable generic CPU)
blood run scripts/verify.blood         # runs 6-gate unit, DST, CLI, CGI, HTTP/TLS, Wire & replication suite
python3 scripts/package_release.py     # auto-detects host platform (or pass --platform) -> dist/release/bloodb-v0.3.1-<platform>.tar.gz + SHA256SUMS.txt
```

### Server & CLI Quick Reference

```bash
# In-memory server with OS-assigned ephemeral ports and single-line JSON readiness
./dist/bloodb serve --in-memory --port 0 --mongo-port 0 --ready-json

# Persistent HTTP + MongoDB Wire server
./dist/bloodb serve --host 127.0.0.1 --port 7654 --mongo-port 27017 --data ./bloodb_data

# Native TLS 1.3 / Streaming read replica
./dist/bloodb serve --host 127.0.0.1 --port 7443 --data ./bloodb_data --tls-cert server.crt --tls-key server.key
./dist/bloodb serve --host 127.0.0.1 --port 7655 --data ./replica_data --replica-of http://127.0.0.1:7654
```

## Brand & License

- Brand assets &amp; vector guidelines: [`assets/VI_GUIDELINES.md`](assets/VI_GUIDELINES.md) (regenerate logos via `blood run scripts/gen_logo.blood`)
- Licensed under the [MIT License](LICENSE).
