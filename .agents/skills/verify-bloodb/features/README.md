# BlooDB Verification Feature Map

Index of user-facing surfaces in BlooDB `0.2.0`. When proving a change, verify every entry point affected by the touched modules rather than stopping at a single convenient path.

| Feature Guide | Primary Modules | E2E Filter Hints (`scripts/e2e_review_suite.py --filter`) |
| :--- | :--- | :--- |
| [`storage-backup-pitr.md`](./storage-backup-pitr.md) | `engine.blood`, `pager.blood`, `wal.blood`, `backup.blood`, `index_store.blood`, `cli.blood` | `wal_`, `pitr`, `checkpoint`, `backup`, `cold_start`, `repair_wal`, `prune` |
| [`http-rbac-search-stream.md`](./http-rbac-search-stream.md) | `server.blood`, `command.blood`, `auth.blood`, `query.blood`, `agg.blood`, `index.blood`, `search.blood`, `changes.blood`, `cursor.blood`, `metrics.blood`, `studio.blood` | `rbac`, `cursor`, `watch`, `sse`, `index`, `text_vector`, `schema`, `metrics`, `dos_login` |
| [`cgi-acid-transactions.md`](./cgi-acid-transactions.md) | `main.blood`, `cgi.blood`, `tx.blood`, `mvcc.blood`, `engine.blood` | `cgi`, `si_`, `ddl_`, `mvcc`, `concurrent_cli` |
| [`wire-and-replication.md`](./wire-and-replication.md) | `wire_mongo.blood`, `bson.blood`, `repl.blood`, `backup.blood`, `server.blood` | `wire`, `decimal128`, `repl` |
| [`interactive-shell.md`](./interactive-shell.md) | `cli.blood`, `command.blood`, `tx.blood` | `cli` (plus direct stdin REPL harness) |
