This is a Blood package (`package.blood` + `.blood` files).
Run `blood guide` for syntax/laws, `blood guide std` for typed stdlib signatures, and `blood guide list` for all topics.
Run `blood check` and `blood test` after edits (both auto-sync disk).

## Environment & Toolchain

- Ensure `~/.blood/bin` is on `PATH` in shell commands: `export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"`.
- Pinned toolchain: **Blood `0.0.22`** ([`package.blood`](package.blood)). Do not upgrade toolchain or add external dependencies without explicit approval.

## Non-Negotiable Invariants

1. **Pure Safe Blood**: Zero `unsafe`, zero raw C FFI, and explicit capability declarations (`needs { ... }`, `fails { DbError }`, and `grants` in `package.blood`).
2. **Fail-Closed Durability**:
   - WAL writes use `std.os.SyncMode.Stable` (`fsync`). A failed `fsync` must roll back so retries never double-apply a frame.
   - Checksums and headers (`BLOODB03` snapshot, `BPAG` Zstd slotted pages, `BW4L` WAL frames + `wal_archive/*.wal`, `BlooDB-Backup-1` manifest, `.idx` sidecars) must verify on read. Only a short torn EOF tail in `wal.log` truncates automatically; interior or full-frame payload/header corruption must fail closed unless explicitly repaired via `bloodb repair-wal`.
3. **Fail-Closed Security & Isolation**:
   - **CGI (`bloodb.cgi` / `GATEWAY_INTERFACE`)**: Refuse missing, webroot-overlapping, or symlinked `BLOODB_DATA_DIR`, refuse unauthenticated writes, and refuse `setupAuth` over CGI (auth bootstrap is CLI-only). Coordinate multi-process access via POSIX `flock`.
   - **RBAC**: Collection-scoped roles must enforce permissions uniformly across `/api`, `/api/stream`, `/changes`, `/db/{col}/{op}`, `getMore`, `killCursors`, `listCollections`, and `$lookup` foreign collections.
   - **Mongo Wire (`--mongo-port`)**: Reject databases other than `bloodb` and fail closed when auth is enabled.
4. **Index Equivalence**: Secondary indexes (B-tree, unique, compound, sparse, partial, TTL, covered, BM25 text, NSW vector) must return results and ordering identical to `COLLSCAN` across mixed BSON types, missing vs `null` fields, and multikey arrays.

## Module Map

- **Entry & Modes**: `main.blood` (argv0/CGI dispatch), `cli.blood` (CLI), `repl.blood` (`bloodb shell`), `cgi.blood` (RFC 3875 CGI), `server.blood` (HTTP/TLS 1.3), `wire_mongo.blood` (`OP_MSG`/`OP_QUERY`), `studio.blood` (embedded web UI).
- **Engine & Storage**: `command.blood` (RPC router), `engine.blood` (state, checkpoints, locks), `pager.blood` (`BPAG` Zstd slotted pages + LRU), `wal.blood` (`BW4L` WAL + archive), `tx.blood` & `mvcc.blood` (Snapshot Isolation + undo), `backup.blood` (hot backup + PITR + `repl/wal` consumer).
- **Data, Query & Ops**: `doc.blood` & `bson.blood` (Extended JSON / BSON / IEEE 754-2008 BID Decimal128), `query.blood` (MQL filters/updates), `agg.blood` (12-stage pipeline), `index.blood` & `index_store.blood` (B-tree + `.idx` persistence), `search.blood` (EN/JA BM25 + NSW vector), `schema.blood` (`$jsonSchema`), `auth.blood` (Argon2id RBAC + sessions/API keys), `changes.blood` (resume tokens + SSE), `cursor.blood`, `metrics.blood`, `error.blood`.

## Engineering Principles (pstack Core)

- **Foundational Thinking**: Settle data structures, ownership, and capability boundaries before writing control flow. Use the `architect` skill before crossing module boundaries.
- **Separate Before Serializing Shared State**: Eliminate unnecessary shared mutable state and whole-collection `to_owned()` cloning on hot paths before adding locks. Serialize only true shared-writer invariants.
- **Laziness Protocol & Subtract First**: Bias toward deletion and the smallest diff that solves the root cause. Remove dead weight and collapse single-caller wrappers first; migrate callers and delete superseded internal APIs in the same change.
- **Boundary & Type Discipline**: Validate untrusted inputs (JSON, BSON, Wire headers, paths, nesting depth, byte caps) at system boundaries; encode domain invariants in Blood enums/structs so internal logic stays pure.
- **Attack the Premise**: If two fixes sharing a premise fail the same check, stop patching. Write down the premise and test it directly.
- **Prove It Works**: `"blood check passes"` is never proof of completion. Verify observable behavior on the real artifact and test behavior rather than private implementation details.
- **Explain the Number**: Never report or act on a speedup, throughput, RSS, or latency figure without naming the limiter, checking durability/config parity, and verifying repeatability via the `benchmark-checklist` skill.

## Verification Ladder & Workspace Skills

Match verification depth to the change's risk (see `.agents/skills/verify-bloodb/SKILL.md` for full procedures):

1. **Every `.blood` edit**: `blood check --all-errors && blood test` (runs unit, regression, and 5-seed DST suites).
2. **Mode / RPC / storage / wire / RBAC changes**: `blood run scripts/build.blood && python3 scripts/e2e_review_suite.py dist/bloodb --filter <substr>` (or `--tier 1|2|3|4` across the 135 hermetic opaque-box tests).
3. **Cross-cutting or release-ready changes**: `blood run scripts/verify.blood` (all 6 gates including `dist/bloodb.cgi` 8-worker ACID torture, TLS 1.3, Mongo Wire, and Primary→Replica failover).

 Specialized workflows live in `.agents/skills/`:
- `verify-bloodb`: Drive any of BlooDB's 5 modes hermetically and capture behavioral proof.
- `architect`: Compare two concrete type/module shapes before non-trivial implementation.
- `blast-radius`: Find non-obvious cross-subsystem breakage and prove the key safety fact by running code.
- `interrogate`: Spawn adversarial subagents to break a diff or design; keep only run-proven findings.
- `benchmark-checklist`: Vet any performance or memory measurement before reporting or committing to it.
