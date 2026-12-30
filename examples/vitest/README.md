# Vitest (`threads` & `forks`) + `@bloodb/bloodb` Example

Demonstrates running concurrent Vitest test files against isolated ephemeral BlooDB instances in both Node.js `worker_threads` (`pool: 'threads'`) and child processes (`pool: 'forks'`).

## Why `worker_threads` Requires Explicit `await db.stop()`

When Vitest runs tests in `pool: 'threads'`, each test file executes inside a Node.js `worker_threads` worker. Worker thread termination does **not** deliver process-level POSIX signals (`SIGINT`, `SIGTERM`, `SIGHUP`) to the worker's `process` object, and `process.on('exit')` inside a worker is not guaranteed to run on forced termination. Always call `await db.stop()` inside `afterAll` so the spawned `bloodb` subprocess and any temporary state are torn down cleanly.

## Run

```bash
npm install
npm test
npm run test:threads
npm run test:forks
```
