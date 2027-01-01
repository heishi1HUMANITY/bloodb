---
name: verify-bloodb
description: >-
  Use this skill whenever verifying BlooDB behavior after code edits, reproducing
  a bug, proving a feature works end-to-end, or running regression checks across
  BlooDB's five modes (HTTP/TLS 1.3 server & Studio UI, MongoDB Wire gateway,
  CLI/backup/PITR, interactive REPL shell, and RFC 3875 CGI).
---

# Verify BlooDB

Drive the real `bloodb` and `bloodb.cgi` binaries in isolated temporary directories, exercise observable user paths, and capture durable evidence before declaring work complete.

## 1. Doctor & Build

Always verify toolchain and binary freshness before driving any live mode. If any `.blood` file is newer than `dist/bloodb` or `dist/bloodb.cgi`, rebuild first.

```bash
export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"

# Read-only health & staleness check (pass --build to auto-build if missing/stale):
blood run .agents/skills/verify-bloodb/scripts/doctor.blood -- --build
```

What [`scripts/doctor.blood`](./scripts/doctor.blood) verifies:
- `blood` toolchain is reachable on `PATH`.
- `dist/bloodb` and `dist/bloodb.cgi` exist, are executable, are newer than all `*.blood` and `package.blood` files, and report the current `app/bloodb/package.blood` version.
- An isolated temp-dir `insertOne` + `stats` smoke roundtrip succeeds with stripped environment variables.

## 2. Verification Ladder (Pick the Right Gate)

| Scope of Change | Command | What It Proves |
| :--- | :--- | :--- |
| Any `.blood` type/logic edit | `blood check --all-errors && blood test` | Compile-time ownership/capabilities, unit tests, regression tests, and 27-seed in-memory DST across 4 tests ([`dst_tests.blood`](../../../app/bloodb/tests/dst_tests.blood)). |
| Specific subsystem / bug fix | `python3 scripts/e2e_review_suite.py dist/bloodb --filter <substr> --fail-fast` | Targeted opaque-box hermetic E2E tests (run `--list` to inspect all 135 tests across Tiers 1–4). |
| Subsystem interaction / stress | `python3 scripts/e2e_review_suite.py dist/bloodb --tier 3` (or `--tier 4`) | Pairwise cross-feature interactions (T3) and multi-actor scenarios (T4). |
| Cross-cutting / pre-PR gate | `blood run scripts/verify.blood` | All 6 gates: `blood check`/`test`, native+CGI builds, CLI+torn-WAL+SHA-256 backup+PITR, 8-process CGI ACID bank transfer torture, live HTTP+RBAC+BM25+Vector+SSE+`SIGTERM`+TLS 1.3, and Mongo Wire+Primary→Replica failover. |

## 3. Hermetic Launch & Isolation Rules

- **Never touch `./bloodb_data` or shared ports.** Allocate a fresh `TMP_DIR="$(mktemp -d -t bloodb_run_XXXXXX)"` and bind ephemeral loopback ports (`127.0.0.1` with a free port from Python `socket.bind(("127.0.0.1", 0))`).
- **Strip ambient env vars** when testing CLI/server modes so `BLOODB_*`, `GATEWAY_INTERFACE`, `REQUEST_METHOD`, or `HTTP_X_API_KEY` never accidentally trigger CGI auto-detection or leak credentials (`env -u GATEWAY_INTERFACE -u BLOODB_DATA_DIR ...`).
- **Wait for true readiness**, not `sleep`: poll `http://127.0.0.1:${PORT}/health` (expect HTTP `200` with `{"ok":true,...}`) before driving HTTP, Wire, or replication peers.

## 4. Evidence Standards

- **Exercise the real user boundary** (HTTP request, raw `OP_MSG` socket, CGI stdin/stdout with `GATEWAY_INTERFACE=CGI/1.1`, CLI subcommand, or REPL stdin), never test-only shortcuts.
- **Verify side effects alongside responses**: check on-disk artifacts (`snapshot.bdb` `BLOODB03` magic, `pages/*.pages`, `wal.log` / `wal_archive/*.wal`, `backup_manifest.json` SHA-256 digests, or post-`SIGTERM` restart state) when testing durability or DDL.
- **Save proof outside `TMP_DIR`**: write captured transcripts, JSON outputs, or repro logs to a path that survives cleanup (e.g., `/tmp/bloodb_verify_<topic>.log` or `/tmp/bloodb_proof_<topic>.json`), and confirm the proof file exists after teardown.

## 5. Cleanup

- **Kill only PIDs you started** (`kill -TERM "$SERVER_PID" && wait "$SERVER_PID"` inside an `EXIT` trap). Never run `pkill bloodb` or `killall bloodb`, which can kill concurrent runs or user servers.
- Remove `$TMP_DIR` in the `EXIT` trap while keeping the external proof file intact.

## 6. Feature Map

Read [`features/README.md`](./features/README.md) and open the matching journey guide before driving a specific surface:

- [`features/storage-backup-pitr.md`](./features/storage-backup-pitr.md) — CLI CRUD, `BLOODB03`/`BPAG` checkpoints, torn-WAL recovery, `repair-wal`/`prune-wal`, SHA-256 hot backup, and PITR.
- [`features/http-rbac-search-stream.md`](./features/http-rbac-search-stream.md) — `bloodb serve`, Argon2id RBAC, EN/JA BM25, NSW vector search, cursors, NDJSON `/api/stream`, SSE `/changes`, `/metrics`, Studio UI, and TLS 1.3.
- [`features/cgi-acid-transactions.md`](./features/cgi-acid-transactions.md) — `dist/bloodb.cgi` RFC 3875 mode, security refusals, CLI auth bootstrap, and multi-process `flock` ACID transactions.
- [`features/wire-and-replication.md`](./features/wire-and-replication.md) — Raw TCP MongoDB Wire gateway (`--mongo-port`, `OP_MSG`/`OP_QUERY`) and Primary→Replica streaming WAL replication (`--replica-of`, `replPromote`).
- [`features/interactive-shell.md`](./features/interactive-shell.md) — `bloodb shell` interactive REPL and stateful `begin`/`commit`/`abort` prompts.
