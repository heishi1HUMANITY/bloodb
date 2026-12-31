# BlooDB Architecture

This document describes the internal architecture of BlooDB (`0.3.1`), targeting systems and DBMS engineers as well as contributors working across the Blood workspace.

---

## 1. Design Principles & Pure Safe Blood Invariants

BlooDB is written entirely in **pure safe Blood** (pinned toolchain `0.0.28` in [`workspace.blood`](../workspace.blood)) and compiled to a single ~6.6 MiB standalone native binary with zero external runtime dependencies.

| Invariant | Enforcement Mechanism |
| :--- | :--- |
| **Zero `unsafe`, zero raw C FFI** | All filesystem, networking, polling, cryptography, compression, and process operations go through Blood's typed standard library (`std.*`, `http`, `regex`, `tls`). |
| **Compile-time linear/affine ownership** | Values enforce explicit ownership transfer (`move`), non-owning borrows (`view`), and mutable borrows (`mut`), preventing use-after-free and data races at compile time. |
| **Explicit capability discipline** | Every effectful function declares `needs { ... }` and `fails { ... }`, bounded by package-level `caps` in each `package.blood` and explicit `Grant` rules in [`workspace.blood`](../workspace.blood). |
| **`deps` vs. `test_deps` isolation** | Production dependencies are separated from test-only capabilities (for example, `tls.io` with `[.Fs, .Net]` is confined to `test_deps` in [`app/bloodb/package.blood`](../app/bloodb/package.blood)). |
| **Quality V3 Gate** | Enforced by [`scripts/bloodb_cc.py`](../scripts/bloodb_cc.py): cyclomatic complexity `CC <= 20`, `0` production compiler/lint warnings, and `0` dead or test-only functions in production code. |

---

## 2. Five-Package Workspace DAG

BlooDB is structured as a strict five-package acyclic dependency graph ([`workspace.blood`](../workspace.blood)). Capability grants narrow as you move down the stack: `bloodb.doc` is pure (`caps: []`), `bloodb.engine` and `bloodb.command` have no network capability, `bloodb.wire` adds `.Net` and `.Scheduler` without importing `bloodb.engine`, and `app/bloodb` wires all runtime modes together.

```mermaid
flowchart TD
    DOC["bloodb.doc (caps: none)"]
    ENG["bloodb.engine (caps: .Fs, .Clock, .Random)"]
    CMD["bloodb.command (caps: .Fs, .Clock, .Random)"]
    WIRE["bloodb.wire (caps: .Net, .Fs, .Clock, .Random, .Scheduler)"]
    APP["bloodb app/bloodb (entry: bloodb.main)"]
    REGEX["stdlib: regex"]
    HTTP["stdlib: http (caps: .Clock, .Fs, .Net, .Process, .Random, .Scheduler)"]
    TLS["stdlib: tls (caps: .Fs)"]
    TLSIO["test_deps: tls.io (caps: .Fs, .Net)"]

    ENG --> DOC
    ENG --> REGEX
    CMD --> DOC
    CMD --> ENG
    WIRE --> DOC
    WIRE --> CMD
    APP --> DOC
    APP --> ENG
    APP --> CMD
    APP --> WIRE
    APP --> HTTP
    APP --> TLS
    APP -.-> TLSIO
```

Workspace-level grants in [`workspace.blood`](../workspace.blood):
- `Grant { source: .Blood, via: ["http", "schedule"], caps: [.Clock] }`
- `Grant { source: .Blood, via: ["http", "tls.io"], caps: [.Fs, .Net] }`

### Package & Module Map

| Package | Directory / Files | Responsibility |
| :--- | :--- | :--- |
| **`bloodb.doc`** | [`packages/doc/package.blood`](../packages/doc/package.blood)<br>[`doc.blood`](../packages/doc/doc.blood), [`bson.blood`](../packages/doc/bson.blood), [`error.blood`](../packages/doc/error.blood) | Pure `DocValue` AST, Extended JSON v2, BSON codec (`ObjectId`, `Binary`, `DateTime`, IEEE 754-2008 BID `Decimal128`), `DbError` taxonomy & HTTP/wire status mapping. |
| **`bloodb.engine`** (Core) | [`packages/engine/package.blood`](../packages/engine/package.blood)<br>[`core/engine.blood`](../packages/engine/core/engine.blood), [`engine_col.blood`](../packages/engine/core/engine_col.blood), [`engine_ops.blood`](../packages/engine/core/engine_ops.blood), [`engine_overlay.blood`](../packages/engine/core/engine_overlay.blood), [`engine_query.blood`](../packages/engine/core/engine_query.blood), [`engine_index.blood`](../packages/engine/core/engine_index.blood), [`engine_commit.blood`](../packages/engine/core/engine_commit.blood), [`engine_checkpoint.blood`](../packages/engine/core/engine_checkpoint.blood), [`engine_recovery.blood`](../packages/engine/core/engine_recovery.blood), [`engine_stats.blood`](../packages/engine/core/engine_stats.blood), [`engine_sync.blood`](../packages/engine/core/engine_sync.blood) | `Namespace` (`<db>.<col>`), `Collection`, `DbState`, `Engine`, transaction overlay evaluation, group commit, checkpointing, crash recovery, stats, and disk/memory synchronization. |
| **`bloodb.engine`** (Storage) | [`storage/storage_io.blood`](../packages/engine/storage/storage_io.blood), [`pager.blood`](../packages/engine/storage/pager.blood), [`wal.blood`](../packages/engine/storage/wal.blood), [`mvcc.blood`](../packages/engine/storage/mvcc.blood), [`tx.blood`](../packages/engine/storage/tx.blood), [`backup.blood`](../packages/engine/storage/backup.blood), [`repl_wal.blood`](../packages/engine/storage/repl_wal.blood) | `StorageIo` I/O gateway, `StorageMode` (`Disk` vs. `Memory`), `BPAG` slotted pages + LRU `PageCache`, `BW4L` WAL + `wal_archive/*.wal`, MVCC undo logs, OSI `TxWorkspace`, hot backups, PITR, WAL replication frames. |
| **`bloodb.engine`** (Query/Index/Search) | [`query/query.blood`](../packages/engine/query/query.blood), [`query_eval.blood`](../packages/engine/query/query_eval.blood), [`query_update.blood`](../packages/engine/query/query_update.blood), [`agg.blood`](../packages/engine/query/agg.blood)<br>[`index/index.blood`](../packages/engine/index/index.blood), [`index_plan.blood`](../packages/engine/index/index_plan.blood), [`index_store.blood`](../packages/engine/index/index_store.blood)<br>[`search/search.blood`](../packages/engine/search/search.blood), [`search_vector.blood`](../packages/engine/search/search_vector.blood) | MQL filters, updates & projections, 12-stage aggregation pipeline, B-tree indexes & planner (`QueryPlan`), `BIDX` `.idx` sidecars, EN/JA BM25 full-text search, NSW vector search. |
| **`bloodb.engine`** (Ops/Security) | [`auth.blood`](../packages/engine/auth.blood), [`schema.blood`](../packages/engine/schema.blood), [`changes.blood`](../packages/engine/changes.blood), [`cursor.blood`](../packages/engine/cursor.blood), [`metrics.blood`](../packages/engine/metrics.blood) | Argon2id RBAC (`auth.bdb`), HMAC-SHA256 sessions & `LoginRateLimiter`, `$jsonSchema` validator, change stream ring buffer (`16 MiB` cap) + resume tokens, cursor state, metrics. |
| **`bloodb.command`** | [`packages/command/package.blood`](../packages/command/package.blood)<br>[`command.blood`](../packages/command/command.blood), [`command_read.blood`](../packages/command/command_read.blood), [`command_write.blood`](../packages/command/command_write.blood), [`command_ddl.blood`](../packages/command/command_ddl.blood), [`command_tx.blood`](../packages/command/command_tx.blood), [`command_auth.blood`](../packages/command/command_auth.blood), [`command_cursor.blood`](../packages/command/command_cursor.blood), [`command_admin.blood`](../packages/command/command_admin.blood) | Action router, RBAC enforcement, `CommandHost` facade isolating `bloodb.wire` from `bloodb.engine` internals. |
| **`bloodb.wire`** | [`packages/wire/package.blood`](../packages/wire/package.blood)<br>[`wire_reactor.blood`](../packages/wire/wire_reactor.blood), [`wire_mongo.blood`](../packages/wire/wire_mongo.blood) | Non-blocking `std.sys.Poll` TCP reactor (`--mongo-max-conns`), `OP_MSG` / `OP_QUERY` framing, fail-closed Wire command dispatch through `CommandHost`. |
| **`bloodb`** (`app/bloodb/`) | [`app/bloodb/package.blood`](../app/bloodb/package.blood)<br>[`main.blood`](../app/bloodb/main.blood), [`server.blood`](../app/bloodb/server.blood), [`cli.blood`](../app/bloodb/cli.blood), [`cgi.blood`](../app/bloodb/cgi.blood), [`repl_client.blood`](../app/bloodb/repl_client.blood), [`studio.blood`](../app/bloodb/studio.blood), [`tests/`](../app/bloodb/tests/) | Unified 5-mode binary entrypoint, HTTP/TLS 1.3 `WorkerPool` server, CLI + interactive `shell`, RFC 3875 `bloodb.cgi`, replica client, embedded Studio UI, unit & DST suites. |

---

## 3. Storage Engine (`StorageIo`, `BPAG`, `BW4L`, `BLOODB03`, Backup & PITR)

### `StorageIo` Gateway & `StorageMode`

All filesystem operations in `bloodb.engine` route through the private `sio_*` gateway in [`packages/engine/storage/storage_io.blood`](../packages/engine/storage/storage_io.blood), which also defines `StorageMode` (`Disk` vs. `Memory`).

- **`StorageMode.Disk`**: Uses host OS file descriptors (`std.sys.Host`), advisory `flock` (`bloodb.lock`), and durable `std.os.SyncMode.Stable` (`fsync`).
- **`StorageMode.Memory`** (`--in-memory`): Shares the same engine, page, WAL, and index pipeline inside `provide { std.sys.MemFs() }` anchored at `IN_MEMORY_DATA_DIR = "/bloodb_memory"`, touching zero host files, while explicitly bypassing disk-only WAL archival (`wal_archive/*.wal`) during checkpoints ([`engine_checkpoint.blood`](../packages/engine/core/engine_checkpoint.blood#L760-L765)).

### Slotted Pages (`BPAG`), LRU Buffer Pool & Safe Filenames

Collection documents are persisted lazily in generational `<data_dir>/pages/<stem>.<gen>.pages` files ([`packages/engine/storage/pager.blood`](../packages/engine/storage/pager.blood)):
- **Frame layout (`BPAG`)**: `44`-byte header (`4B` magic `BPAG` + `4B` `page_id` + `4B` `payload_len` + `32B` SHA-256) followed by Zstd-compressed slotted document records (`PAGE_TARGET_BYTES = 16_384` uncompressed target per page).
- **Bounded LRU `PageCache`**: Each `Collection` caches decoded pages keyed by `(gen, page_id)` up to `DEFAULT_MAX_CACHED_PAGES = 256` pages, invalidating on generation rollover.
- **Case-insensitive filesystem safety**: `encode_col_fs_name` encodes uppercase ASCII characters as `~a`–`~z` for single-segment default-DB names, and two-segment `<db>.<col>` namespaces as `<lower_db>~_<lower_col>[~-<hexmask>]` so `.pages` and `.idx` sidecars never collide on case-insensitive filesystems (macOS APFS, Windows/WSL mounts).

### Header-Authenticated WAL (`BW4L`) & Fail-Closed Durability

Every committed mutation writes a `TxOp` batch frame (`PutDoc`, `DelDoc`, `CreateIndex`, `DropIndex`, `CreateTextIndex`, `CreateVectorIndex`, `SetSchema`, `DropCol`) to `<data_dir>/wal.log` ([`packages/engine/storage/wal.blood`](../packages/engine/storage/wal.blood)):
- **Frame format (`BW4L`)**: `68`-byte header (`4B` magic `BW4L` + `8B` `lsn` + `8B` `tx_id` + `8B` `timestamp_ms` + `4B` `payload_len` + `32B` header+payload SHA-256 + `4B` header-only SHA-256 prefix) followed by BSON + Zstd compressed `ops` (`MAX_WAL_FRAME_BYTES = 64 MiB + 1 KiB`). Read-compatible with legacy `BW2L` and `BW3L` frames.
- **Durable append & rollback (`append_wal_bytes_durable`)**: Appends frames and calls `std.os.SyncMode.Stable` (`fsync`, plus parent directory `fsync` on new file creation). If writing or `fsync` fails, BlooDB truncates `wal.log` back to `prev_size` and re-`fsync`s while holding the lock so retries never double-apply a frame. If rollback itself fails, BlooDB fails with `DbError.WriteIndeterminate` and sets `state.wal_write_halted = true` ([`engine_commit.blood`](../packages/engine/core/engine_commit.blood)), halting all further writes until restart.
- **Recovery & `repair-wal`**: During recovery, only a short torn EOF tail in `wal.log` is automatically truncated; interior or full-frame corruption fails closed unless an operator explicitly runs `bloodb repair-wal` (with `--allow-interior` for interior damage). Rotated segments are archived in `wal_archive/*.wal`.

### Checkpoints (`BLOODB03`), Hot Backups (`BlooDB-Backup-1`), PITR & Replication

- **Differential Checkpoints (`BLOODB03`)**: Triggered automatically at `AUTO_CHECKPOINT_BYTES = 4 MiB` or `AUTO_CHECKPOINT_FRAMES = 2000` ([`engine_checkpoint.blood`](../packages/engine/core/engine_checkpoint.blood)). Writes a `64`-byte `BLOODB03` header (`8B` magic + `8B` `gen` + `8B` `last_lsn` + `8B` `payload_len` + `32B` header+payload SHA-256) with a BSON + Zstd manifest referencing active `.pages` and `.idx` generations, atomically replacing `snapshot.bdb`.
- **Hot Backups (`BlooDB-Backup-1`) & PITR (`BackupPathPolicy`)**: [`backup.blood`](../packages/engine/storage/backup.blood) and [`engine_recovery.blood`](../packages/engine/core/engine_recovery.blood) enforce OS-level `Fs.lstat` / `Fs.resolve` validation and exclusive destination `flock` (`OpenHow.ReadWriteCreateNoFollow` + post-lock `(dev, inode)` and confinement re-verification) to prevent symlink and TOCTOU escapes.
  - **Networked root confinement (`backup_confined = true`)**: `bloodb serve` and `bloodb.cgi` fail closed (`403 Forbidden`) on `backup` and `restorePitr` unless a backup root is configured via `--backup-dir DIR` or `BLOODB_BACKUP_DIR` (`--backup-dir` takes precedence in `serve`; CGI reads `BLOODB_BACKUP_DIR` and additionally rejects any root whose resolved target or unfollowed symlink prefix is equal to or under a forbidden webroot, as well as any resolved target equal to or under a forbidden webroot). Relative `destDir` / explicit `sourceDir` paths join under the canonical backup root, absolute paths outside it (or escaping via `..`/symlinks) return sanitized `403 Forbidden`, and omitted `sourceDir` in `restorePitr` reads from active `eng.data_dir`. Direct local CLI commands (`bloodb backup`, `bloodb pitr`, `bloodb query`, `bloodb shell`) run unconfined (`backup_confined = false`).
  - **Root-only `auth.bdb` & `authIncluded`**: `include_auth` is granted only to global `root` (or open mode / legacy `--api-key` / offline `bloodb pitr`). Non-root (`dbAdmin`) backups and PITR restores omit `auth.bdb` (rewriting `pitr_base/gen_*/manifest.json` data-only so pruned-WAL backups remain restorable). Both `backup` (`backup_manifest.json` + RPC result) and `restorePitr` report `"authIncluded": true | false` reflecting whether `auth.bdb` was actually copied. Hot backups emit a `BlooDB-Backup-1` manifest; Point-in-Time Recovery (`bloodb pitr` / `restorePitr`) replays `pitr_base/` + `wal_archive/*.wal` + `wal.log` up to `--lsn` or `--timestamp-ms`.
- **Primary -> Replica WAL Streaming**: [`repl_wal.blood`](../packages/engine/storage/repl_wal.blood) serves verified raw WAL frames (`dbId`, `baseDigest`, `rawFrameB64`, `sha256`, `batchLastLsn`, `hasMore`) over `GET /repl/wal` / `replPull` (`REPL_DEFAULT_LIMIT = 100`, `REPL_DEFAULT_MAX_BYTES = 4 MiB`), verifying database UUID lineage (`db_meta.json`) and digest continuity (`replica.json`).

---

## 4. Concurrency, MVCC & Transactions

### Optimistic Snapshot Isolation & MVCC Undo Logs

BlooDB provides single-node multi-document ACID transactions over HTTP `/api`, CLI, and `bloodb shell` via `TxWorkspace` ([`packages/engine/storage/tx.blood`](../packages/engine/storage/tx.blood)) and MVCC undo chains ([`packages/engine/storage/mvcc.blood`](../packages/engine/storage/mvcc.blood)):
- **Versioned reads & overlay**: A transaction anchors at `read_lsn` (`DEFAULT_TX_TTL_MS = 60_000`) and evaluates writes against an isolated in-memory overlay (`tx_staging/<tx_id>.json` when spanning stateless HTTP/CLI/CGI calls). Point-in-time reads reconstruct prior document states by walking `mvcc_log` (`MvccEntry`) and `mvcc_col_log` (`MvccColEntry`) backward from current state.
- **Bounded undo memory**: `mvcc_prune_with_budget` caps retained MVCC pre-images at `MAX_MVCC_ENTRIES = 16_384` and `MAX_MVCC_BYTES = 32 MiB`, always pruning on whole-LSN boundaries so snapshot reads never observe torn transaction pre-images.
- **Conflict detection**: At commit, `TxWorkspace` validates `read_keys`, `read_scans` (detecting writes to collections scanned by the transaction), `written_keys`, `written_cols` (`createIndex`, `dropIndex`, `dropCol`), and `written_dbs` (`dropDatabase`) against `doc_lsns`, `key_lsns`, and `col_ddl_lsns`, failing with `DbError.TxConflict` (`409` / code `112`) on conflict.

### Lock Boundaries & Multi-Process Coordination

In server mode ([`app/bloodb/server.blood`](../app/bloodb/server.blood)), shared state is strictly partitioned to keep expensive work off the engine lock:

```
HTTP / TLS 1.3 Request ──► http.WorkerPool (offload max_in_flight: 128)
                             ├─► GET /health ──► lock-free BloodbServerState (Atomic<u8> is_replica + StorageMode)
                             ├─► Auth / Login ─► AuthCache + LoginRateLimiter + argon2_permits Channel (Argon2id off engine lock)
                             ├─► JSON Parse ───► bloodb.doc.parse_doc_bytes (off engine lock)
                             └─► Command ──────► Shared<Mutex<CommandHost>> ──► Engine + Group Commit (append_wal_frames_batch)

CLI / CGI Processes ──────► POSIX flock (acquire_lock on <data_dir>/bloodb.lock)
```

---

## 5. Query, Indexing & Hybrid Search

### MQL Queries, Updates & 12-Stage Aggregation

- **Filters & Updates**: [`query.blood`](../packages/engine/query/query.blood), [`query_eval.blood`](../packages/engine/query/query_eval.blood), and [`query_update.blood`](../packages/engine/query/query_update.blood) execute MQL predicates (`$eq`, `$ne`, `$gt`, `$gte`, `$lt`, `$lte`, `$in`, `$nin`, `$and`, `$or`, `$nor`, `$not`, `$exists`, `$type`, `$size`, `$all`, `$elemMatch`, `$regex` with `i`/`m`/`s`, `$expr`), field/array update operators (`$set`, `$unset`, `$inc`, `$mul`, `$min`, `$max`, `$rename`, `$currentDate`, `$setOnInsert`, `$push` with `$each`/`$sort`/`$slice`, `$addToSet`, `$pop`, `$pull`, `$pullAll`), and projections (`_id: 0`, `$slice`, `$meta: "textScore"`).
- **12-Stage Aggregation Pipeline**: [`agg.blood`](../packages/engine/query/agg.blood) runs `$match`, `$project`, `$addFields`/`$set`, `$unset`, `$sort` (with `$sort + $limit` top-K pushdown), `$skip`, `$limit`, `$count`, `$unwind`, `$group` (`$sum`, `$avg`, `$min`, `$max`, `$first`, `$last`, `$push`, `$addToSet`, `$count`), `$lookup` (equality joins across sibling collections, subject to RBAC checks on the foreign collection), and `$facet`.

### B-Tree Secondary Indexes, `BIDX` Sidecars & `IXSCAN == COLLSCAN` Parity

- **Index Types & Planner**: [`index.blood`](../packages/engine/index/index.blood) and [`index_plan.blood`](../packages/engine/index/index_plan.blood) support single-field, unique, compound, sparse (`sparse: true`), partial (`partialFilterExpression`), and TTL (`expireAfterSeconds`) B-tree indexes, plus on-demand `_id` B-tree lookups (`id_tree`). `QueryPlan` selects among `ID_LOOKUP`, `IXSCAN(_id_)`, `IXSCAN_COVERED`, `IXSCAN_SORT_LIMIT`, `IXSCAN`, `OR_INDEX_MERGE`, and `COLLSCAN`.
- **Persistence (`BIDX` v1)**: [`index_store.blood`](../packages/engine/index/index_store.blood) persists B-tree, text, and vector indexes as generational `.idx` sidecars inside `pages/` (`<fs_col>.<gen>.<b|t|v><slot>.idx`) with a `64`-byte `BIDX` header, SHA-256 checksum, and chunked Zstd payloads (`BIDX_CHUNK_ENTRIES = 4096`, `BIDX_CHUNK_BYTES = 256 KiB`).
- **Index Equivalence Invariant**: Composite B-tree keys (`KeyAtom`: `Min`, `EmptyArr`, `Val`, `Max`) and mixed-type BSON comparators guarantee identical result sets and ordering between `IXSCAN` and `COLLSCAN` across mixed BSON types, missing vs. `null` fields, and multikey arrays.

### Hybrid Search & Schema Validation

- **EN/JA BM25 Full-Text Search**: [`search.blood`](../packages/engine/search/search.blood) implements Okapi BM25 (`k1 = 1.2`, `b = 0.75`) with tokenizer `BIDX_TEXT_TOK_VERSION = 2` (ASCII case-folding, halfwidth-to-fullwidth Kana normalization, NFKC normalization, and CJK unigrams + bigrams).
- **NSW Vector Search**: [`search_vector.blood`](../packages/engine/search/search_vector.blood) supports `1..4096` float64 dimensions (commonly benchmarked at 64d) with `cosine`, `l2`, and `dot` similarity metrics. Collections under `NSW_THRESHOLD = 256` use exact 4-way unrolled scans; larger collections build a Navigable Small World (NSW) graph (`NSW_MAX_NEIGHBORS = 16`: `12` proximity slots + `4` FNV-1a/SplitMix64 hash-ring bridge slots).
- **`$jsonSchema` Validation**: [`schema.blood`](../packages/engine/schema.blood) validates `strict`, `moderate`, and `warn` modes against a strict keyword allowlist (`type`, `bsonType`, `enum`, `minimum`, `maximum`, `minLength`, `maxLength`, `minItems`, `maxItems`, `pattern`, `items`, `required`, `properties`, `additionalProperties`, `title`, `description`), rejecting unknown schema keywords fail-closed.

---

## 6. MongoDB Wire Reactor & Five Runtime Modes

### Concurrent Wire Reactor (`wire_reactor.blood` + `wire_mongo.blood`)

When `--mongo-port` is enabled, BlooDB runs a non-blocking TCP event loop via `std.sys.Poll` ([`packages/wire/wire_reactor.blood`](../packages/wire/wire_reactor.blood)):
- **Connection management**: Multiplexes up to `DEFAULT_MAX_WIRE_CONNS = 128` active connections (configurable via `--mongo-max-conns`), using a bounded `Rejecting` drain pool (`MAX_REJECTING_CONNS = 16`) when saturated, `MAX_WIRE_MSG_BYTES = 32 MiB`, and `MAX_WIRE_TX_BYTES = 64 MiB`.
- **Protocol framing (`wire_mongo.blood`)**: Decodes `OP_MSG` (`2013`, rejecting unknown required flag bits) and `OP_QUERY` (`2004`, replying with `OP_REPLY` `1` for driver handshake discovery), normalizes Int64 `cursor.id` (`cur_<n>`), encodes/decodes IEEE 754-2008 BID `Decimal128` (`0x13`), and executes commands exclusively through `bloodb.command.CommandHost`.
- **Namespace & security gates**: Isolates arbitrary `<db>.<col>` namespaces (`[a-zA-Z0-9_-]{1,63}`, returning `73 InvalidNamespace` on malformed `$db`), fails closed when authentication is enabled (`13 UNAUTHORIZED` for commands; `MechanismUnavailable` with no numeric `code` for `saslStart`/`saslContinue`), rejects unsupported Wire options (`2 INVALID_QUERY`) and Wire multi-doc transactions (`20 IllegalOperation`), and maps unknown commands to `59 CommandNotFound`.

### Five Modes in One Binary (`app/bloodb/main.blood`)

[`app/bloodb/main.blood`](../app/bloodb/main.blood) provides the runtime capabilities (`std.sys.Host`, `std.tasks.Tasks = std.tasks.PoolTasks`, `tls.Unaudited`) and dispatches into five modes:

1. **HTTP / TLS 1.3 Server (`bloodb serve`)**: `http.BoundServer` + `http.WorkerPool` serving `/api`, `/api/stream`, REST `/db/{col}/{op}`, SSE `/changes` (`MAX_CHANGE_RING_BYTES = 16 MiB`), Prometheus `/metrics`, `/repl/wal`, and embedded **BlooDB Studio** (`studio.blood`) on `/`. Enforces fail-closed backup/PITR root confinement (`--backup-dir DIR` > `BLOODB_BACKUP_DIR`; `403 Forbidden` when unset).
2. **MongoDB Wire Gateway (`--mongo-port`)**: Runs concurrently alongside the HTTP server, emitting single-line JSON readiness metadata (`--ready-json`) when bound (including ephemeral `--port 0` and `--mongo-port 0`).
3. **CLI (`bloodb query | import | export | checkpoint | backup | pitr | repair-wal | prune-wal | stats`)**: One-shot operations using advisory `flock` on `<data_dir>/bloodb.lock` (unconfined local filesystem paths for `backup` / `pitr`).
4. **Interactive Shell (`bloodb shell`)**: Line-oriented REPL supporting `--data` or `--in-memory` with shorthand commands (`stats`, `metrics`, `collections`, `checkpoint`, `begin`, `commit`, `abort`).
5. **RFC 3875 CGI (`bloodb.cgi` / `bloodb cgi`)**: Auto-detected via `GATEWAY_INTERFACE`, `SCRIPT_FILENAME`, or `*.cgi` `argv[0]` ([`app/bloodb/cgi.blood`](../app/bloodb/cgi.blood)). Enforces off-webroot `BLOODB_DATA_DIR` (rejecting both resolved targets and unfollowed symlinks inside forbidden webroots while permitting OS ancestor symlinks outside webroots), enforces off-webroot `BLOODB_BACKUP_DIR` confinement for `backup`/`restorePitr` (`403 Forbidden` when unset, invalid, or equal to/under any forbidden webroot via resolved target or unfollowed symlink prefix), disables `setupAuth` over CGI, rejects unauthenticated write/DDL/admin/tx requests (`403 Forbidden`), and coordinates concurrent CGI workers via POSIX `flock`.

---

## 7. Known v0.3 Boundaries & v0.4 Roadmap

- **Pre-alpha Toolchain & Unaudited TLS**: Blood `0.0.28` is pre-alpha, and `tls` / cryptography packages carry `tls.Unaudited`. Terminate TLS in front of BlooDB (Caddy, nginx, HAProxy) on untrusted networks and keep `--data` directories `chmod 700`.
- **Optimistic Snapshot Isolation (OSI)**: BlooDB implements OSI with point-read, collection-scan, and DDL conflict detection—not full Serializable Snapshot Isolation (SSI) for arbitrary predicate range phantoms.
- **Planned for v0.4**:
  1. `SimFs` crash-injection proofs exercising WAL torn writes, failed `fsync` rollbacks, and `BPAG`/`.idx` recovery invariants.
  2. Reducing worker-pool RSS retention during 50k+ bulk document ingestion.
  3. Replacing `O(N^2)` 50k checkpoint `keyLsns` serialization/construction with an `O(N)` path.
