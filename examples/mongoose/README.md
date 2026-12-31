# Mongoose + `@bloodb/bloodb` Example

Self-contained Node.js ESM test suite using `node:test`, `mongoose`, and `@bloodb/bloodb`.

## What It Verifies

- Ephemeral in-memory BlooDB lifecycle via `start()` and `await db.stop()`
- Mongoose CRUD: `create`, `find`, `findOneAndUpdate`, `deleteOne`, `countDocuments`
- Mongoose schema validation (`ValidationError`)
- Unique index enforcement (`11000` duplicate-key error) via `syncIndexes()`
- Aggregation pipeline (`$match`, `$group`, `$sort`)
- Multi-database isolation via `db.getUri("<dbName>")`
- Clean `mongoose.disconnect()` + `await db.stop()` teardown

## Run

```bash
npm install
npm test
```
