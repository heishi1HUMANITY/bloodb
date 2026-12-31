# MongoDB Wire Gateway & Primary → Replica Streaming Replication

## Sub-features

- Raw TCP MongoDB Wire Protocol (`--mongo-port <PORT>`): legacy `OP_QUERY` (`2004`, e.g., `admin.$cmd` `hello`/`isMaster`) and `OP_MSG` (`2013`, `insert`, `find`, `update`, `delete`, `aggregate`, `count`, `moreToCome`), IEEE 754-2008 BID `Decimal128`, arbitrary validated `$db` names (`[a-zA-Z0-9_-]{1,63}`) with `<db>.<col>` namespace isolation (`73 InvalidNamespace` on malformed `$db`/namespaces), concurrent connections via `packages/wire/wire_reactor.blood` (`DEFAULT_MAX_WIRE_CONNS = 128`), and fail-closed refusal (`13 UNAUTHORIZED`) when RBAC auth is active.
- Primary → Replica streaming WAL replication (`--replica-of http://127.0.0.1:<PRIM_PORT>`): continuous `/repl/wal` sync across `wal_archive` + active `wal.log`, SHA-256 frame verification, `dbId` lineage validation, `403 REPLICA_READ_ONLY` write guard on replicas, and online promotion via `{"action":"replPromote"}`.

## How to get to it (user POV)

Users start primary with `--mongo-port` for wire clients and start a second `bloodb serve` instance with `--replica-of` pointing at the primary's HTTP URL for read scaling and hot failover.

## Driving it with the harness

Run the dedicated E2E tests or Gate 6 of [`scripts/verify.blood`](../../../../scripts/verify.blood):

```bash
python3 scripts/e2e_review_suite.py dist/bloodb --filter wire --fail-fast
python3 scripts/e2e_review_suite.py dist/bloodb --filter repl --fail-fast
```

When writing custom Wire socket probes:
- Set `TCP_NODELAY`. Concurrent connections are supported by `packages/wire/wire_reactor.blood` (`DEFAULT_MAX_WIRE_CONNS = 128`), so standard pooled drivers work without forcing single-socket mode.
- Always verify both positive `OP_MSG` roundtrips across arbitrary validated `$db` names (`[a-zA-Z0-9_-]{1,63}`, verifying `<db>.<col>` isolation) and negative boundary checks (malformed `$db`/namespace rejection with `73 InvalidNamespace`, unsupported collation rejection, and `13 UNAUTHORIZED` refusal when `auth.bdb` exists).

## Gotchas

- Track `PRIM_PID` and `REPL_PID` separately in your `EXIT` trap so neither process is orphaned on assertion failure.
- Wait for `lastLsn` convergence via `/api` `{"action":"stats"}` polling (bounded loop with `0.1s` interval) rather than fixed sleeps before asserting replica reads.
