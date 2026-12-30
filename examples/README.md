# BlooDB Runnable Examples

Self-contained runnable examples demonstrating how to test against BlooDB with zero Docker containers, zero `mongodb-memory-server`, and zero Blood toolchain installation required.

## Examples

| Example | Stack | Highlights |
| :--- | :--- | :--- |
| [mongoose](mongoose/README.md) | Node.js `node:test` + Mongoose 9 | CRUD, schema validation, unique index (`11000`), aggregation, multi-DB isolation, `start()` / `db.stop()` |
| [vitest](vitest/README.md) | Vitest (`threads` & `forks`) + Mongoose 9 | Concurrent worker pools, ephemeral ports, explicit `afterAll` `db.stop()` for `worker_threads` |
| [jest](jest/README.md) | Jest (`maxWorkers: 2`, CommonJS) + Mongoose 9 | Parallel forked Jest workers, `BloodbMemoryServer.create()`, `start()`, clean `afterAll` teardown |
| [pymongo](pymongo/README.md) | Python `unittest` + PyMongo 4 | Subprocess `bloodb serve --in-memory --ready-json`, CRUD, unique index, aggregation, fail-closed `collation` rejection, `SIGTERM` teardown |
| [github-actions](github-actions/README.md) | GitHub Actions workflow | Minimal least-privilege CI (`permissions: contents: read`) with zero `services:` or Docker |

## Prerequisites

- **Node.js `>=20.19.0`** (Mongoose v9's declared engine minimum; `@bloodb/bloodb` itself supports `>=18.18.0`; tested on Node 22) for `mongoose`, `vitest`, `jest`, and `github-actions` examples.
- **Python `>=3.10`** with `venv` for `pymongo`.
- Supported platforms for prebuilt `@bloodb/bloodb` binaries: `linux-x64` (glibc >= 2.36), `linux-arm64` (glibc >= 2.36), and `darwin-arm64` (Apple Silicon). On other platforms, build `bloodb` from source and set `BLOODB_BIN=/path/to/bloodb`.

## Running the Hermetic Verification Harness

From the repository root:

```bash
# Verify against local dist/bloodb.cgi + packed npm/ tarball (CI mode)
python3 scripts/verify_examples.py --mode local-pack --binary dist/bloodb.cgi

# Verify against the live published @bloodb/bloodb package on npm
python3 scripts/verify_examples.py --mode published --version 0.3.1
```
