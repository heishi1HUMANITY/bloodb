# Jest (CommonJS, `maxWorkers: 2`) + `@bloodb/bloodb` Example

Demonstrates running parallel Jest workers (`maxWorkers: 2`) with CommonJS `.cjs` test files so Jest executes cleanly with zero Babel transforms or `--experimental-vm-modules` flags.

## What It Verifies

- Parallel forked Jest workers (`maxWorkers: 2`), each launching an isolated ephemeral BlooDB instance via `BloodbMemoryServer.create()` or `start()`
- Real Mongoose CRUD, unique index (`11000`) enforcement, aggregation, and multi-database isolation
- Clean `await conn.close()` + `await db.stop()` teardown in `afterAll` with zero open handles

## Run

```bash
npm install
npm test
```
