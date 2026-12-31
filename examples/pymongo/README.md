# PyMongo + `bloodb` Example

Self-contained Python `unittest` suite using `pymongo` against an ephemeral in-memory `bloodb` server launched with `--ready-json` and torn down cleanly via `SIGTERM`.

## Binary Resolution

`test_bloodb_pymongo.py` resolves `bloodb` in this order (failing loudly if unavailable):

1. `BLOODB_BIN=/path/to/bloodb`
2. `bloodb` on `PATH`
3. Local `@bloodb/bloodb` install (resolved directly via `@bloodb/bloodb` `resolveBinary()`, or `npx --no-install bloodb` inside a dedicated process group)

## What It Verifies

- Subprocess launch (`bloodb serve --in-memory --port 0 --mongo-port 0 --ready-json`) in a dedicated POSIX process group and bounded single-line JSON readiness parsing
- CRUD (`insert_one`, `insert_many`, `find_one`, `find`, `find_one_and_update`, `delete_one`, `count_documents`)
- Unique index enforcement (`DuplicateKeyError`, code `11000`)
- Aggregation pipeline (`$match`, `$group`, `$sort`)
- Multi-database namespace isolation
- Fail-closed Wire rejection for unsupported `collation` (`OperationFailure`, code `2`)
- Clean process-group `SIGTERM` teardown with zero zombie or orphan processes

## Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
# Either install @bloodb/bloodb (`npm i -D @bloodb/bloodb`) or set BLOODB_BIN=/path/to/bloodb
.venv/bin/python -m unittest -v test_bloodb_pymongo.py
```
