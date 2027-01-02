This is a Blood workspace (`workspace.blood` + `packages/*` + `app/bloodb/package.blood`).
Run `blood guide` for syntax/laws, `blood guide std` for typed stdlib signatures, and `blood guide list` for all topics.
Run `blood check` and `blood test` after edits (both auto-sync disk).

## Environment & Toolchain

- Ensure `~/.blood/bin` is on `PATH` in shell commands: `export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"`.
- Pinned toolchain: **Blood `0.0.28`** ([`workspace.blood`](workspace.blood)). Do not upgrade toolchain or add external dependencies without explicit approval.

## Non-Negotiable Invariants

1. **Pure Safe Blood**: Zero `unsafe`, zero raw C FFI, and explicit capability declarations (`needs { ... }`, `fails { DbError }`, and `grants` in `workspace.blood` / `package.blood`).
2. **Fail-Closed Durability**:
   - WAL writes use `std.os.SyncMode.Stable` (`fsync`). A failed `fsync` must roll back so retries never double-apply a frame.
   - Checksums and headers (`BLOODB03` snapshot, `BPAG` Zstd slotted pages, `BW4L` WAL frames + `wal_archive/*.wal`, `BlooDB-Backup-1` manifest, `.idx` sidecars) must verify on read. Only a short torn EOF tail in `wal.log` truncates automatically; interior or full-frame payload/header corruption must fail closed unless explicitly repaired via `bloodb repair-wal`.
3. **Fail-Closed Security & Isolation**:
   - **CGI (`bloodb.cgi` / `GATEWAY_INTERFACE`)**: Refuse missing `BLOODB_DATA_DIR`, root `/`, and any `BLOODB_DATA_DIR` whose resolved target or unfollowed path prefix (e.g., a symlink residing inside a webroot) overlaps `DOCUMENT_ROOT`, `CONTEXT_DOCUMENT_ROOT`, `SCRIPT_FILENAME` directory, CGI binary directory, or `SCRIPT_NAME`-derived webroot (while permitting OS ancestor symlinks outside forbidden webroots such as `/tmp` -> `/private/tmp`). Refuse unauthenticated writes and refuse `setupAuth` over CGI (auth bootstrap is CLI-only). Coordinate multi-process access via POSIX `flock`.
   - **RBAC**: Collection-scoped roles must enforce permissions uniformly across `/api`, `/api/stream`, `/changes`, `/db/{col}/{op}`, `getMore`, `killCursors`, `listCollections`, and `$lookup` foreign collections.
   - **Mongo Wire (`--mongo-port`)**: Accept arbitrary validated database names (`[a-zA-Z0-9_-]{1,63}`), isolate namespaces (`<db>.<col>`), reject invalid/malformed `$db` or namespaces (`73 InvalidNamespace`), and fail closed when auth is enabled.
4. **Index Equivalence**: Secondary indexes (B-tree, unique, compound, sparse, partial, TTL, covered, BM25 text, NSW vector) must return results and ordering identical to `COLLSCAN` across mixed BSON types, missing vs `null` fields, and multikey arrays.

## Module Map

- **`packages/doc/` (`bloodb.doc`)**: `doc.blood` & `bson.blood` (Extended JSON / BSON / IEEE 754-2008 BID Decimal128), `error.blood`.
- **`packages/engine/` (`bloodb.engine`)**:
  - `core/`: `engine.blood` (`Namespace`, `Engine`, state, locks), `engine_col.blood`, `engine_index.blood`, `engine_ops.blood`, `engine_query.blood`, `engine_overlay.blood`, `engine_commit.blood`, `engine_checkpoint.blood`, `engine_recovery.blood`, `engine_stats.blood`, `engine_sync.blood`.
  - `storage/`: `storage_io.blood` (filesystem I/O gateway), `pager.blood` (`BPAG` Zstd slotted pages + LRU), `wal.blood` (`BW4L` WAL + archive), `tx.blood` & `mvcc.blood` (Snapshot Isolation + undo), `backup.blood` (hot backup + PITR), `repl_wal.blood` (replication WAL stream).
  - `query/`: `query.blood` & `query_eval.blood` & `query_update.blood` (MQL filters/updates), `agg.blood` (12-stage pipeline).
  - `index/` & `search/`: `index.blood`, `index_plan.blood`, `index_store.blood` (B-tree + `.idx` persistence), `search.blood` & `search_vector.blood` (EN/JA BM25 + NSW vector).
  - Root engine modules: `auth.blood` (Argon2id RBAC + sessions/API keys), `schema.blood` (`$jsonSchema`), `changes.blood` (resume tokens + SSE), `cursor.blood`, `metrics.blood`.
- **`packages/command/` (`bloodb.command`)**: `command.blood` (RPC router + `CommandHost` facade), `command_read.blood`, `command_write.blood`, `command_ddl.blood`, `command_tx.blood`, `command_auth.blood`, `command_cursor.blood`, `command_admin.blood`.
- **`packages/wire/` (`bloodb.wire`)**: `wire_mongo.blood` (`OP_MSG`/`OP_QUERY` gateway via `bloodb.command.CommandHost`), `wire_reactor.blood` (concurrent non-blocking Wire reactor, `DEFAULT_MAX_WIRE_CONNS = 128`).
- **`app/bloodb/` (`bloodb`)**: `main.blood` (argv0/CGI dispatch), `cli.blood` (CLI & `bloodb shell`), `cgi.blood` (RFC 3875 CGI), `server.blood` (HTTP/TLS 1.3), `repl_client.blood` (replica HTTP client), `studio.blood` (embedded web UI), and `tests/` (integration & DST suites).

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

1. **Every `.blood` edit**: `blood check --all-errors && blood test` (runs unit, regression, and 27-seed DST suites across 4 tests).
2. **Mode / RPC / storage / wire / RBAC changes**: `blood run scripts/build.blood && python3 scripts/e2e_review_suite.py dist/bloodb --filter <substr>` (or `--tier 1|2|3|4` across the 135 hermetic opaque-box tests).
3. **Cross-cutting or release-ready changes**: `blood run scripts/verify.blood` (all 6 gates including `dist/bloodb.cgi` 8-worker ACID torture, TLS 1.3, Mongo Wire, and Primary→Replica failover).

 Specialized workflows live in `.agents/skills/`:
- `verify-bloodb`: Drive any of BlooDB's 5 modes hermetically and capture behavioral proof.
- `architect`: Compare two concrete type/module shapes before non-trivial implementation.
- `blast-radius`: Find non-obvious cross-subsystem breakage and prove the key safety fact by running code.
- `interrogate`: Spawn adversarial subagents to break a diff or design; keep only run-proven findings.
- `benchmark-checklist`: Vet any performance or memory measurement before reporting or committing to it.

## Git & OSS Contribution Policy

- **Branch & PR Flow**: Never push directly to `main`; land all changes via a dedicated feature branch (`<type>/<kebab-slug>`, e.g., `feat/...`, `fix/...`, `compat/...`, `perf/...`, `security/...`, `docs/...`, `test/...`, `refactor/...`, `ci/...`, `chore/...`) and Pull Request using **Squash Merge** after required CI checks (`Quality V3 Zero-Gate, 6-Gate Verify & E2E`) pass. Never use `release/v*` for routine work: merging a same-repo `release/vX.Y.Z` PR into `main` automatically triggers `.github/workflows/release-tag.yml` (`docs/release.md`).
- **PR Titles & Automated `CHANGELOG.md`**: Format PR titles (which become Squash Merge commit subjects) as Conventional Commits `<type>[optional (<scope>)][!]: <summary>` and keep GitHub's trailing `(#<PR>)` so `scripts/release_notes.py` categorizes entries automatically (PR labels take precedence when present; recognized title types: `feat`, `fix`, `compat`, `perf`, `security`/`sec`, `docs`/`doc`, `chore`, `ci`, `build`, `refactor`, `test`/`tests`, `style`, `deps`, `revert`, where `feat`/`fix` with a `compat`/`wire`/`mongo` scope map to `Compatibility`). Do not manually edit `CHANGELOG.md` in routine PRs (`release-prepare.yml` / `scripts/release_notes.py` generates it at release time and enforces 100% PR coverage). Use `release-note:skip` (label or standalone PR-body line) only on non-user-facing/release-prep PRs (disallowed on breaking changes). Any breaking PR (`!:`, `BREAKING CHANGE:` line, or `breaking`/`breaking-change` label) must include non-placeholder migration notes (`## Migration` section, `Migration:` line, or a valid `docs/migration.md#<anchor>` link).
- **Protected History & Tags**: Never force-push or delete `main`, and never modify or delete published release tags (`v*`).
- **No Gate Bypassing**: Never bypass repository rulesets, disable branch protection, or weaken/disable quality gates to make CI pass. If a protection rule blocks work, stop and report the cause instead of disabling it.
- **Working Tree & Lockfiles**: Preserve any existing uncommitted user changes, and keep `package.lock` untouched unless intentionally upgrading the toolchain or dependencies with explicit approval.
- **OSS De-duplication**: Check existing open Issues and Pull Requests before starting work to avoid duplicating or conflicting with external contributors.
- **Maintainer Approval Required**: Never post public replies to external contributors, close/merge/approve external Pull Requests, grant repository permissions to external contributors, push release tags, or publish packages (`npm publish`) without explicit maintainer approval.
- **CI Least Privilege**: Keep default GitHub Actions workflow permissions read-only (`contents: read`), declaring write permissions explicitly only on workflows/jobs that require them.
