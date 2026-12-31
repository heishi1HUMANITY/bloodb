# Vitest (`threads` & `forks`) + `@bloodb/bloodb` Example

Demonstrates running concurrent Vitest test files against isolated ephemeral BlooDB instances in both Node.js `worker_threads` (`pool: 'threads'`) and child processes (`pool: 'forks'`).

## Worker Teardown Models (Vitest `forks`, Vitest `threads`, Jest)

Always call `await db.stop()` inside `afterAll` so spawned `bloodb` subprocesses and temporary disk directories are torn down deterministically across every test runner:

- **Vitest `pool: 'forks'`**: Forked Node child processes run in real OS processes and receive normal `process.on('exit')` and POSIX signals (`SIGINT`/`SIGTERM`/`SIGHUP`). Still call `await db.stop()` in `afterAll` for deterministic teardown.
- **Vitest `pool: 'threads'`**: `worker_threads` do **not** receive process-level POSIX signals and `process.on('exit')` does **not** reliably run on `worker.terminate()`, so `await db.stop()` in `afterAll` is **mandatory**.
- **Jest (`jest-environment-node`)**: Jest executes tests inside a VM context with a sandboxed `process` object that disconnects `@bloodb/bloodb`'s `process.on('exit')` and signal hooks, so `await db.stop()` in `afterAll` is **mandatory** (omitting it causes Jest to force-exit workers and leak `bloodb` processes and temp directories).

## Run

```bash
npm install
npm test
npm run test:threads
npm run test:forks
```
