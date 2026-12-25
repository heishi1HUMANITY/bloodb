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
  <a href="https://github.com/anomalyco/blood"><img alt="Blood 0.0.22" src="https://img.shields.io/badge/Blood-0.0.22-dc1f3a?style=flat-square&labelColor=090909"></a>
  <a href="package.blood"><img alt="Version 0.1.2" src="https://img.shields.io/badge/Version-0.1.2-2a3042?style=flat-square&labelColor=090909"></a>
  <a href="#why-bloodb"><img alt="Safety: 0 unsafe, no C FFI" src="https://img.shields.io/badge/Safety-0%20unsafe%20%C2%B7%20no%20C%20FFI-2ea043?style=flat-square&labelColor=090909"></a>
  <a href="#notes--limits"><img alt="Status: pre-alpha" src="https://img.shields.io/badge/Status-pre--alpha-d29922?style=flat-square&labelColor=090909"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/github/license/heishi1HUMANITY/bloodb?style=flat-square&label=License&labelColor=090909&color=2a3042"></a>
</p>

---

## Why BlooDB?

- **Single Native Binary, Zero Dependencies** — Storage engine, HTTP/TLS 1.3 server, MongoDB wire gateway, CLI, REPL, RFC 3875 CGI mode, and web Studio UI compile into one executable with no GC pauses and no external runtime.
- **Memory-Safe Systems Engine** — Written purely in safe Blood (`v0.0.22`) with **zero `unsafe`**, **zero raw C FFI**, compile-time ownership, and explicit capability grants (`Fs`, `Net`, `Clock`, `Random`).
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

Requires **[Blood `0.0.22`](https://github.com/anomalyco/blood)** (pinned in [`package.blood`](package.blood)) and **Clang 16+**.

```bash
blood check --all-errors
blood test
./scripts/build.sh   # outputs dist/bloodb (native) and dist/bloodb.cgi (portable generic CPU)
./scripts/verify.sh  # runs 6-gate unit, DST, CLI, CGI, HTTP/TLS, Wire & replication suite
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
./dist/bloodb shell --data ./bloodb_data
```

## Notes & Limits

- **Pre-alpha toolchain** — Blood `0.0.22` is pre-alpha and its `pkg/tls` and cryptography packages are unaudited; terminate TLS in front of BlooDB (e.g. Caddy, nginx, HAProxy) on untrusted networks.
- **Isolation scope** — Implements Optimistic Snapshot Isolation (plus full/empty scan and DDL conflict checks), not full SSI for range phantoms; stateless CGI/CLI transactions fail fast with `409 TX_CONFLICT` if required WAL undo history has been checkpointed.
- **Wire gateway auth** — The TCP MongoDB Wire gateway does not support SASL or per-command credentials and fails closed when auth is enabled; use the HTTP/REST/CLI/CGI endpoints for authenticated access.
- **Step budget & permissions** — Hot handlers run under a `500M` Blood step budget (keep single `OP_MSG` bulk packets ≤ 100–200 ops), and the data directory should be owned and writable only by the BlooDB OS user (`chmod 700`).

## Brand & License

- Brand assets & vector guidelines: [`assets/VI_GUIDELINES.md`](assets/VI_GUIDELINES.md) (regenerate SVGs via `python3 scripts/gen_logo.py`)
- Licensed under the [MIT License](LICENSE).
