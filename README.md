<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/logo-light.svg">
    <img alt="BlooDB" src="assets/svg/logo-light.svg" width="400">
  </picture>
</p>

<p align="center">
  <strong>A standalone, crash-safe MongoDB-compatible Document DBMS written in safe <a href="https://github.com/anomalyco/blood">Blood</a>.</strong><br>
  One native binary. Zero <code>unsafe</code>. Zero C FFI. Zero runtime dependencies.
</p>

<p align="center">
  <a href="https://github.com/anomalyco/blood"><img alt="Blood 0.0.25" src="https://img.shields.io/badge/Blood-0.0.25-dc1f3a?style=flat-square&labelColor=090909"></a>
  <a href="package.blood"><img alt="Version 0.2.1" src="https://img.shields.io/badge/Version-0.2.1-2a3042?style=flat-square&labelColor=090909"></a>
  <a href="#why-bloodb"><img alt="Safety: 0 unsafe, no C FFI" src="https://img.shields.io/badge/Safety-0%20unsafe%20%C2%B7%20no%20C%20FFI-2ea043?style=flat-square&labelColor=090909"></a>
  <a href="#notes--limits"><img alt="Status: pre-alpha" src="https://img.shields.io/badge/Status-pre--alpha-d29922?style=flat-square&labelColor=090909"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/github/license/heishi1HUMANITY/bloodb?style=flat-square&label=License&labelColor=090909&color=2a3042"></a>
</p>

---

## Why BlooDB?

- **Single Native Binary, Zero Dependencies** — Storage engine, HTTP/TLS 1.3 server, MongoDB wire gateway, CLI, REPL, RFC 3875 CGI mode, and web Studio UI compile into one executable with no GC pauses and no external runtime.
- **Memory-Safe Systems Engine** — Written purely in safe Blood (`v0.0.25`) with **zero `unsafe`**, **zero raw C FFI**, compile-time ownership, and explicit capability grants (`Fs`, `Net`, `Clock`, `Random`).
- **MongoDB Ergonomics Without Cluster Overhead** — Speaks MongoDB Query Language (MQL), 12-stage aggregation pipelines, multi-document ACID transactions, and the MongoDB Wire Protocol (`OP_MSG` / `OP_QUERY`) on a single node or primary-replica pair.
- **Built-In Hybrid Search** — B-tree indexes, BM25 full-text search (ASCII + CJK bigrams), and NSW vector similarity search live in the same engine — no separate search or vector service required.
- **Crash-Safe by Construction** — Generational Zstd-compressed slotted pages, SHA-256 checksummed snapshots and WAL, atomic differential checkpoints, online hot backups, and Point-in-Time Recovery (PITR), verified with Deterministic Simulation Testing (DST).
- **Runs Anywhere — Including Shared Hosting CGI** — Run as a persistent server, use locally via CLI/REPL, or drop `bloodb.cgi` onto standard Linux shared hosting with POSIX `flock` concurrency safety.

## Five Modes, One Binary

| Mode | Command | Description |
| :--- | :--- | :--- |
| **HTTP / TLS 1.3 Server** | `bloodb serve` | MQL RPC (`/api`, `/api/stream`), REST (`/db/{col}/{op}`), Change Stream SSE (`/changes`), Prometheus (`/metrics`), WAL replication (`/repl/wal`), and embedded **BlooDB Studio** (`/`) |
| **MongoDB Wire Gateway** | `bloodb serve --mongo-port 27017` | Raw TCP `OP_MSG` and legacy `OP_QUERY` gateway for MongoDB drivers & tools |
| **CLI** | `bloodb query \| import \| export \| checkpoint \| backup \| pitr \| stats` | One-shot queries, NDJSON/JSON bulk import/export, online hot backups, and PITR |
| **Interactive Shell** | `bloodb shell` | Line-oriented MQL & interactive transaction console |
| **RFC 3875 CGI** | `bloodb.cgi` / `bloodb cgi` | Zero-daemon mode (auto-detected via `GATEWAY_INTERFACE` or `*.cgi`) with `flock` locking and `.htaccess` protection |

## Features

- **Storage & Durability** — Generational Zstd-compressed slotted pages (`BPAG`), SHA-256 checksums, bounded LRU page cache, atomic differential checkpoints (`snapshot.bdb`), header-authenticated WAL (`BW4L`) with archive segments, hot backups with SHA-256 manifests, and LSN/timestamp PITR.
- **Transactions & Concurrency** — Multi-document ACID transactions (`transaction`, `begin`/`commit`/`abort`), serializable `groupCommit`, Optimistic Snapshot Isolation with MVCC undo logs, and DDL conflict detection.
- **Query, Indexing & Search** — MQL filters & update operators, 12-stage aggregation (`$match`, `$group`, `$lookup`, `$facet`, `$unwind`, `$project`, `$sort`, etc.), persistent generational secondary indexes (B-tree: unique, compound, sparse, partial, TTL, covered), BM25 full-text search (ASCII + CJK bigrams, field weights), and NSW vector search (`cosine`, `l2`, `dot`).
- **Security, Streaming & Ops** — JSON Schema validation (`strict` / `moderate` / `warn`), Argon2id multi-user RBAC, HMAC-SHA256 sessions, per-user API keys, native TLS 1.3, Change Streams with resumable `<lsn>:<opIndex>` tokens, Prometheus metrics, Primary → Replica streaming WAL replication, and dark-mode **BlooDB Studio**.

## Quickstart

### Build & Verify

Requires **[Blood `0.0.25`](https://github.com/anomalyco/blood)** (pinned in [`package.blood`](package.blood)) and **Clang 16+**.

```bash
blood check --all-errors
blood test
blood run scripts/build.blood   # outputs dist/bloodb (native) and dist/bloodb.cgi (portable generic CPU)
blood run scripts/verify.blood  # runs 6-gate unit, DST, CLI, CGI, HTTP/TLS, Wire & replication suite
```

### Run the Server

```bash
# HTTP server + embedded Studio UI (http://127.0.0.1:7654/) + MongoDB Wire gateway
./dist/bloodb serve --host 127.0.0.1 --port 7654 --mongo-port 27017 --data ./bloodb_data

# Native TLS 1.3
./dist/bloodb serve --host 127.0.0.1 --port 7443 --data ./bloodb_data --tls-cert server.crt --tls-key server.key

# Streaming read replica
./dist/bloodb serve --host 127.0.0.1 --port 7655 --data ./replica_data --replica-of http://127.0.0.1:7654
```

### Query & ACID Transaction Example

```bash
# Multi-document ACID transfer over HTTP RPC
curl -s http://127.0.0.1:7654/api \
  -H 'Content-Type: application/json' \
  -d '{
    "action": "transaction",
    "ops": [
      {"action": "updateOne", "collection": "accounts", "filter": {"_id": "a1"}, "update": {"$inc": {"balance": -50}}},
      {"action": "updateOne", "collection": "accounts", "filter": {"_id": "a2"}, "update": {"$inc": {"balance": 50}}},
      {"action": "insertOne", "collection": "ledger", "document": {"from": "a1", "to": "a2", "amount": 50}}
    ]
  }'
```

### CLI, Hot Backup, PITR & Shell

```bash
./dist/bloodb import --data ./bloodb_data --collection users users.ndjson
./dist/bloodb query --data ./bloodb_data --pretty '{"action":"find","collection":"users","filter":{}}'
./dist/bloodb checkpoint --data ./bloodb_data
./dist/bloodb backup --data ./bloodb_data --dest ./backup_dir
./dist/bloodb pitr --data ./bloodb_data --dest ./restored_dir --lsn 42
./dist/bloodb migrate-legacy-ids --data ./bloodb_data --dry-run
./dist/bloodb shell --data ./bloodb_data
```

## Benchmarks

Native single-node benchmarks of BlooDB `v0.2.0` (`26cb708`, per-write WAL `fsync`) against 7 databases on Ubuntu 24.04 (4 vCPU Xeon 8581C, 15 GiB RAM, `127.0.0.1` loopback, no Docker).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-footprint-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-footprint-light.svg">
    <img alt="BlooDB v0.2.0 Footprint benchmarks" src="assets/svg/bench-footprint-light.svg" width="100%">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-search-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-search-light.svg">
    <img alt="BlooDB v0.2.0 Search and Reads benchmarks" src="assets/svg/bench-search-light.svg" width="100%">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/svg/bench-limits-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/svg/bench-limits-light.svg">
    <img alt="BlooDB v0.2.0 Honest Limits benchmarks" src="assets/svg/bench-limits-light.svg" width="100%">
  </picture>
</p>

### Strengths & Weaknesses

**Strengths**

- **Tiny footprint & instant recovery** — **5.64 MB** single binary, **6.29 MB** idle RSS, **9.93 ms** 2.5k-doc restart (**113×** faster than MongoDB), and **4.2–7.3×** Zstd page compression.
- **Zero-daemon CGI / serverless** — **0 MB** idle RAM, **6.20 ms** point reads (**4.2×** faster than Python+SQLite), **16.12 ms** authenticated `fsync` writes (faster than `sqlite3` CLI), and **394 R/s** at 4-way concurrency.
- **#1 HTTP concurrent reads & fast raw Wire** — **2,946 ops/s** across 8 processes (ahead of PocketBase `2,416/s` and SurrealDB `2,346/s`), plus **6,442 ops/s** over raw `OP_MSG` (**39×** faster than FerretDB).
- **Built-in EN/JA search, vector & 1-node ACID** — Zero-config EN/JA BM25 (**630 / 597 ops/s**, NFKC + single-kanji CJK, beating Meilisearch), embedded 64d NSW vectors (**257 ops/s**, **99.0%** Recall@10, beating SurrealDB HNSW), and **112.5 tx/s** multi-doc ACID without a replica set.

**Weaknesses**

- **Write-mixed contention & `O(N)` single writes** — Single `Mutex<Engine>`, per-write `c.to_owned()` collection cloning, and always-on `fsync` drop 4-process throughput **-62%** at 5% writes (**2,396 → 913 /s**) and to **136 /s** at 50% writes.
- **Bulk-ingest RSS retention (P0)** — Cross-thread arena retention across the 16-worker pool inflates RSS to **200 MB** (10k) and **1,020 MB** (50k) until restart (**17.9 MB** post-restart at 10k).
- **`O(N²)` checkpoint at 50k+ docs (P0)** — `v0.2.0` resolves prior `exit 101` crashes, but `keyLsns` construction in [`engine.blood`](engine.blood) jumps from **587 ms** (10k) to **24.8 s** (50k).
- **50k range scans, C-native vector gap & `pymongo` pooling (P1)** — 50k `IXSCAN (limit 20)` clones full range matches (**10.1 ms** vs ~0.27 ms on PG/Mongo), 64d vector trails `pgvector` (**257** vs **2,212 /s**), and single-connection [`wire_mongo.blood`](wire_mongo.blood) times out multi-socket `pymongo` pools.

<details>
<summary>Full 8-System Numbers & Methodology</summary>

#### Core Matrix (2,500 docs + compound B-tree, 775 KB raw JSON)

| Metric | BlooDB `0.2.0` | PocketBase `0.40` | FerretDB `1.24` | SurrealDB `4.0` | MongoDB `8.3` | PostgreSQL `16` | SQLite `3.45` *(in-proc)* |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Binary / Idle RSS** | **5.64 MB / 6.29 MB** | 32.0 / 27.8 MB | 44.8 / 27.1 MB | 287.8 / 69.9 MB | 161.6 / 167.7 MB | 10.1 *(+libs)* / 51.0 MB | ~1.5 / 0 MB |
| **2.5k restart → 1st query** | **9.93 ms** | 57.0 ms | 509.9 ms | 113.1 ms | 1,121.1 ms | 120.0 ms | 0.51 ms |
| **Net / Total disk** | **185 / 471 KB** | 1,776 KB | 1,820 KB | — / 32.8 MB | 288 KB / 205.5 MB | 1,192 KB / 40.7 MB | 1,032 KB |
| **`_id` lookup (HTTP / Wire)** | 720 / **6,442 /s** | 715 /s | 164 /s | 742 /s | 5,430 / **10,107 /s** | **10,411 /s** | 141,123 /s |
| **`IXSCAN` (limit 20)** | 511 / **1,084 /s** | 534 /s | 7.1 /s | 434 /s | **4,530 /s** | 4,219 /s | 17,108 /s |
| **8P concurrent reads** | **2,946 /s** *(HTTP)* | 2,416 /s | 411 /s | 2,346 /s | 14,439 /s *(Wire)* | **15,385 /s** *(Wire)* | 29,335 /s |
| **`insertOne` / `insertMany` (`fsync`)** | 83 / 7,413 /s | 628 *(`NORMAL`)* / 5,750 /s | 166 / 9,027 /s | 190 / 8,221 /s | 325 / 14,728 /s | **375 / 18,356 /s** | 189 / 16,429 /s |
| **3-op ACID transfer** | 112.5 tx/s *(1-node)* | 401.9 tx/s *(`NORMAL`)* | — | 143.8 tx/s | 184.3 tx/s *(RS)* | **328.5 tx/s** | 499.8 tx/s |
| **4P mixed (0 / 5 / 50% W)** | **2,396** / 913 / 136 /s | 2,094 / 1,903 / 1,585 /s | — | 2,201 / 1,643 / 406 /s | 10,898 / 8,554 / 1,664 /s | **39,340** / 12,190 / 1,960 /s | 231k / 2,525 / 308 /s |

#### Search (2k EN+JA; 1k×64d), CGI & 50k Scale

| Workload | BlooDB `0.2.0` | Meilisearch `1.60` | SurrealDB `4.0` | MongoDB `8.3` | PostgreSQL `16` *(+pgvector)* | SQLite `3.45` *(in-proc / CLI)* |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **EN / JA BM25 (zero-config)** | **630 / 597 /s** *(10/10)* | 432 / 435 /s *(339 MB)* | 393 / 0 /s | 533 / 0 /s | **2,933** / 0 /s | 10,647 / 0 /s |
| **64d vector build / Top-10** | **211 ms** / **257 /s** *(99.0%)* | — | 274 ms / 241 /s *(99.7%)* | n/a *(Atlas)* | **193 ms / 2,212 /s** *(100%)* | n/a |
| **CGI / CLI (read / write)** | **6.20 / 16.12 ms** | — | — | — | — | **2.90** / 19.56 ms *(Py: 26.1 ms)* |
| **50k bulk / peak RSS / disk** | 2,269 /s / 1,020 MB / **2.52 MB** | — | 8,658 /s / 145 MB / 49.2 MB | 14,862 /s / 221 MB / 4.88 MB | **18,226 /s / 122 MB** / 22.1 MB | 17,421 /s / — / 20.4 MB |
| **50k `IXSCAN` / `$group` / CP** | 98.9 / 3.58 /s / 24.8 s | — | 427 / 32.0 /s / OK | 3,625 / **76.8 /s** / OK | **3,735** / 49.3 /s / OK | 15,361 / 14.5 /s / OK |

*Fairness note:* BlooDB runs with always-on per-write WAL `fsync` (`SyncMode.Stable`). Matched durability is used where supported (MongoDB `w=1, j=True`, PostgreSQL `synchronous_commit=on`, SQLite `WAL` + `synchronous=FULL`; PocketBase uses its default SQLite `synchronous=NORMAL`). Concurrency sweeps use GIL-free Python `multiprocessing("spawn")` with barrier sync; BlooDB vs MongoDB Wire comparisons use an identical Python Raw `OP_MSG` client (`TCP_NODELAY`, `$db="bloodb"`).

</details>

## Notes & Limits

- **Pre-alpha toolchain** — Blood `0.0.25` is pre-alpha and its `pkg/tls` and cryptography packages are unaudited; terminate TLS in front of BlooDB (e.g. Caddy, nginx, HAProxy) on untrusted networks.
- **Isolation scope** — Implements Optimistic Snapshot Isolation (plus full/empty scan and DDL conflict checks), not full SSI for range phantoms; stateless CGI/CLI transactions fail fast with `409 TX_CONFLICT` if required WAL undo history has been checkpointed.
- **Wire gateway auth &amp; concurrency** — The TCP MongoDB Wire gateway does not support SASL or per-command credentials (fails closed when auth is enabled) and currently serves one TCP connection at a time (`pymongo` driver pools time out); use HTTP/REST/CLI/CGI for authenticated or multi-connection access.
- **Data directory permissions &amp; scale limits** — Keep the data directory owned and writable only by the BlooDB OS user (`chmod 700`), and review the [v0.2.0 scale bottlenecks](#strengths--weaknesses) (50k bulk-ingest RSS retention and `O(N²)` checkpoint latency) before running sustained write-heavy workloads.

### Upgrade & Compatibility Notes (`v0.2.1`)

- **Cross-type numeric `_id` matching & bulk deletes** — BSON numeric equality compares across `Int64`, `Double`, and `Decimal128` consistently across point lookups (`ID_LOOKUP`), `$in`, range scans (`IXSCAN(_id_)`), `$or`, and `COLLSCAN`. If a collection contains `{"_id": 42}`, `{"_id": 42.0}`, and `{"_id": {"$numberDecimal": "42"}}`, `find({"_id": 42})`, `find({"_id": {"$in": [42]}})`, `find({"_id": {"$gte": 42, "$lte": 42}})`, and `deleteMany({"_id": 42})` all match all **3** documents (`keysExamined: 3`, `docsExamined: 3`, `deletedCount: 3`, `0` remaining). Add an explicit `$type` guard (for example `{"$and": [{"_id": 42}, {"_id": {"$type": "long"}}]}`) when targeting a single numeric BSON representation.
- **Legacy staged-transaction `_id` migration (`bloodb migrate-legacy-ids`)** — Databases written by earlier `v0.2.1` builds where a multi-request transaction upserted an Extended-JSON dollar-keyed `_id` (such as `{"_id.$numberLong": "42"}`, `{"_id.$date": "2025-01-01T00:00:00Z"}`, `{"_id.$binary": "DEADBEEF"}`, or `{"_id.$numberDecimal": "3.00"}`) open and resolve `find`, `$in`, range, `update`, and `delete` queries without data loss. Run `bloodb migrate-legacy-ids --data <DIR> --dry-run` to inspect legacy entries and detect collisions, `bloodb migrate-legacy-ids --data <DIR>` (`--mode rekey`, refusing any colliding target `_id`) to normalize storage keys, or `--mode restore-key-object` to restore the original dollar-keyed `_id` object in place when a separate native key also exists.
- **Staged transaction format (`formatVersion: 2`)** — Active multi-request workspaces under `tx_staging/*.json` store operations exclusively in binary BSON (`stagedOpsBson`) with a non-array `stagedOps` sentinel so older binaries fail closed instead of committing empty transactions on rollback; commit or abort in-flight transactions before downgrading.

## Brand & License

- Brand assets &amp; vector guidelines: [`assets/VI_GUIDELINES.md`](assets/VI_GUIDELINES.md) (regenerate logos via `blood run scripts/gen_logo.blood` and benchmark charts via `blood run scripts/gen_bench_charts.blood`)
- Licensed under the [MIT License](LICENSE).
