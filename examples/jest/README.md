# Jest (CommonJS, `maxWorkers: 2`) + `@bloodb/bloodb` Example

Demonstrates running parallel Jest workers (`maxWorkers: 2`) with CommonJS `.cjs` test files so Jest executes cleanly with zero Babel transforms or `--experimental-vm-modules` flags.

## Worker Teardown Models (Why `await db.stop()` Is Mandatory in Jest)

- **Jest (`jest-environment-node`)**: Even with `maxWorkers: 2`, Jest's sandboxed `process` object inside its VM context disconnects `@bloodb/bloodb`'s `process.on('exit')` and POSIX signal hooks, so `await db.stop()` in `afterAll` is **mandatory** (omitting it causes Jest to force-exit workers and leak `bloodb` processes and temporary directories).
- **Vitest `pool: 'threads'`**: `worker_threads` do not receive process signals or reliably run `process.on('exit')` on `worker.terminate()`, so `await db.stop()` in `afterAll` is **mandatory**.
- **Vitest `pool: 'forks'`**: Forked Node child processes receive normal `process.on('exit')` and POSIX signals, though calling `await db.stop()` in `afterAll` is still recommended for deterministic teardown.

## What It Verifies

- Parallel Jest workers (`maxWorkers: 2`), each launching an isolated ephemeral BlooDB instance via `BloodbMemoryServer.create()` or `start()`
- Real Mongoose CRUD, unique index (`11000`) enforcement, aggregation, and multi-database isolation
- Clean `await conn.close()` + `await db.stop()` teardown in `afterAll` with zero open handles, zero leaked processes, and zero leaked temp dirs

## Run

```bash
npm install
npm test
```
