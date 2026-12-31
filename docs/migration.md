# Migrating from `mongodb-memory-server` to `@bloodb/bloodb`

This guide walks Node.js, Mongoose, Vitest, Jest, and Python developers through migrating test suites from `mongodb-memory-server` (or local `mongod` test containers) to [`@bloodb/bloodb`](../npm/README.md).

> [!WARNING]
> **Non-Production Notice:** BlooDB `v0.3` is **test-ready**, not recommended for production deployments yet. Blood `0.0.28` is pre-alpha, its `tls` and cryptography packages are unaudited, and bulk-ingest RSS / 50k checkpoint scaling improvements are planned for `v0.4`. See [Known Boundaries](#compatibility-boundaries--fail-closed-differences) and the [README Non-Production Notice](../README.md#non-production-notice).

---

## Quick 1-Minute Migration

Install `@bloodb/bloodb` (zero npm runtime dependencies; downloads and SHA-256-verifies a ~3.1 MiB compressed standalone binary on install):

```bash
npm install -D @bloodb/bloodb
```

### Option A: Drop-in `BloodbMemoryServer.create()`

If your test setup already follows the `MongoMemoryServer.create()` pattern, swap the import and class name:

<table>
<tr>
<th>Before (<code>mongodb-memory-server</code>)</th>
<th>After (<code>@bloodb/bloodb</code>)</th>
</tr>
<tr>
<td>

```ts
import { MongoMemoryServer } from "mongodb-memory-server";
import mongoose from "mongoose";

const mongod = await MongoMemoryServer.create({
  instance: { dbName: "myapp_test" },
});
await mongoose.connect(mongod.getUri("myapp_test"));

// ... run tests ...

await mongoose.disconnect();
await mongod.stop();
```

</td>
<td>

```ts
import { BloodbMemoryServer } from "@bloodb/bloodb";
import mongoose from "mongoose";

const mongod = await BloodbMemoryServer.create({
  dbName: "myapp_test",
});
await mongoose.connect(mongod.getUri("myapp_test"));

// ... run tests ...

await mongoose.disconnect();
await mongod.stop();
```

</td>
</tr>
</table>

### Option B: Lightweight `start()`

For new suites or concise helpers, `start()` is an alias for `BloodbMemoryServer.create()`:

```ts
import { start } from "@bloodb/bloodb";
import mongoose from "mongoose";

const db = await start(); // defaults to inMemory: true, ephemeral ports
await mongoose.connect(db.getUri("myapp_test"));

// ... run tests ...

await mongoose.disconnect();
await db.stop();
```

In both APIs:
- `db.getUri(dbName?)` returns `mongodb://127.0.0.1:<mongoPort>/<dbName>` (or falls back to `options.dbName`, or `mongodb://127.0.0.1:<mongoPort>` when omitted).
- `db.httpUrl` also exposes BlooDB's embedded HTTP `/api` and Studio UI endpoint (`http://127.0.0.1:<httpPort>`).

---

## API & Options Mapping

[`npm/lib/index.d.ts`](../npm/lib/index.d.ts) exposes a flat `BloodbOptions` object instead of nested `instance` / `binary` blocks.

### `MongoMemoryServer` -> `BloodbOptions` Mapping

| `mongodb-memory-server` option | `@bloodb/bloodb` (`BloodbOptions`) | Default | Notes |
| :--- | :--- | :--- | :--- |
| `instance.port` | `mongoPort?: number` | `0` | `0` binds an OS-assigned ephemeral MongoDB Wire port (`0..65535`). |
| *(no equivalent)* | `httpPort?: number` | `0` | `0` binds an OS-assigned ephemeral HTTP/Studio port (`0..65535`). |
| `instance.ip` | `host?: string` | `"127.0.0.1"` | Bind IPv4 address. |
| `instance.dbName` | `dbName?: string` | `undefined` | Default DB appended by `uri` / `getUri()`. Must match `/^[a-zA-Z0-9_-]{1,63}$/`. |
| `instance.storageEngine: "ephemeralForTest"` | `inMemory?: boolean` | `true` (unless `dataDir` set) | Uses `bloodb serve --in-memory` (`std.sys.MemFs`). Cannot be combined with `dataDir`. |
| `instance.storageEngine: "wiredTiger"` | `inMemory: false` | — | Uses persistent `SyncMode.Stable` disk engine (`--data`). |
| `instance.dbPath` | `dataDir?: string` | Auto temp dir if `inMemory: false` | Explicit `dataDir` sets `inMemory: false` automatically and is preserved on `stop()`. |
| `binary.systemBinary` | `binaryPath?: string` | Auto-resolved | Explicit path to `bloodb` executable (overrides `BLOODB_BIN`, vendor, and cache). |
| `instance.launchTimeout` / `binary.timeout` | `startupTimeoutMs?: number` | `10000` | Milliseconds to wait for `--ready-json` on stdout. |
| `instance.args` | `extraArgs?: string[]` | `[]` | Additional CLI flags forwarded verbatim to `bloodb serve`. |
| *(BlooDB-specific)* | `apiKey?: string` | `undefined` | Sets `--api-key` for HTTP `/api` and REST endpoints. |
| *(BlooDB-specific)* | `mongoMaxConns?: number` | `undefined` (`128` in server) | Max simultaneous Wire TCP connections (`1..65535`), passed via `--mongo-max-conns`. |

### `BloodbMemoryServer` Properties & Methods

| Member | Type | Description |
| :--- | :--- | :--- |
| `BloodbMemoryServer.create(options?)` | `Promise<BloodbMemoryServer>` | Starts a managed `bloodb serve` child process and waits for `--ready-json`. |
| `start(options?)` | `Promise<BloodbMemoryServer>` | Top-level function equivalent to `BloodbMemoryServer.create(options)`. |
| `uri` | `string` | Equivalent to `getUri()` using `options.dbName` if configured. |
| `mongoUri` | `string` | Base MongoDB Wire URI without a trailing database path (`mongodb://<host>:<mongoPort>`). |
| `httpUrl` | `string` | Base HTTP/Studio URL (`http://<host>:<httpPort>`). |
| `host` | `string` | Resolved bind host. |
| `mongoPort` | `number` | Actual bound MongoDB Wire TCP port. |
| `httpPort` | `number` | Actual bound HTTP/Studio TCP port. |
| `pid` | `number \| undefined` | OS process ID of the spawned `bloodb` child. |
| `storageMode` | `"memory" \| "disk"` | Active storage backend reported by `--ready-json`. |
| `dataDir` | `string \| undefined` | `undefined` in `--in-memory` mode (`--ready-json` omits `dataDir`), or the active host directory path in disk mode (`inMemory: false`). |
| `getUri(dbName?)` | `string` | Validates `dbName` against `/^[a-zA-Z0-9_-]{1,63}$/` and returns `<mongoUri>/<dbName>`. |
| `stop(timeoutMs?)` | `Promise<void>` | Sends `SIGTERM` (default `5000` ms grace, then `SIGKILL`), cleans up auto-created temp dirs, and is idempotent. |
| `resolveBinary(explicitPath?)` | `string` | Resolves the `bloodb` binary path (`explicitPath` -> `BLOODB_BIN` -> `npm/vendor/` -> `~/.cache/bloodb/v<version>/`). |
| `downloadBinary(options?)` | `Promise<string>` | Downloads and SHA-256-verifies the platform binary tarball from GitHub Releases. |

---

## Storage Modes (`--in-memory` vs. Disk `SyncMode.Stable`)

BlooDB supports two storage backends controlled by `inMemory` and `dataDir` in [`npm/lib/core.cjs`](../npm/lib/core.cjs):

| Mode | Trigger | Backend | Filesystem Behavior | Best For |
| :--- | :--- | :--- | :--- | :--- |
| **In-Memory** *(default)* | `start()` or `{ inMemory: true }` | `bloodb serve --in-memory` (`std.sys.MemFs`) | **Zero host disk writes**, zero `fsync` calls, internal `MemFs` virtual root `/bloodb_memory` (`db.dataDir` is `undefined`). | Unit & integration tests, CI pipelines, ephemeral worker isolation. |
| **Auto-Temp Disk** | `{ inMemory: false }` (no `dataDir`) | `bloodb serve --data <tmp>` (`SyncMode.Stable`) | Creates `os.tmpdir()/bloodb-*` and **auto-deletes** it on `stop()` / child exit / signal cleanup. | Testing WAL crash recovery, disk persistence, or page caching with automatic cleanup. |
| **Persistent Disk** | `{ dataDir: "./tmp/db" }` | `bloodb serve --data <dataDir>` (`SyncMode.Stable`) | Durable WAL append `fsync` (`SyncMode.Stable`); `stop()` **never deletes** a user-supplied `dataDir`. | Re-opening data across process restarts or inspecting snapshots/backups. |

> [!NOTE]
> **Option validation rule:** Passing both `inMemory: true` and `dataDir` throws `"Cannot combine inMemory: true with dataDir"`. Omit `inMemory` (or set `inMemory: false`) whenever you pass `dataDir`.

### Why `--in-memory` Is Default for Tests

In disk mode, BlooDB executes synchronous `std.os.SyncMode.Stable` (`fsync`) on every durable WAL append—including coalesced frame batches during group commit ([`packages/engine/storage/wal.blood`](../packages/engine/storage/wal.blood))—for fail-closed durability. In `--in-memory` mode (`std.sys.MemFs`), BlooDB bypasses disk `fsync` completely while exercising the exact same BSON/page/WAL/index code paths—delivering ~18.5× faster startup+ping+stop (~30 ms vs. ~556 ms for `mongod 8.3.16`), ~6.9× faster Mongoose v9 test runs, and ~7.4 MiB peak RSS (~25× less than `mongod`).

---

## Test Runner & Worker Lifecycle (Vitest & Jest)

`@bloodb/bloodb` manages the `bloodb` child process using a per-process registry on `globalThis` ([`npm/lib/core.cjs`](../npm/lib/core.cjs)). Understanding how your test runner executes workers is critical to avoiding leaked child processes and temp directories.

### Vitest `pool: 'threads'` vs. Jest (`jest-environment-node`) vs. Vitest `pool: 'forks'`

| Execution Model | Runner / Pool | Signal & Exit Behavior | Required Teardown |
| :--- | :--- | :--- | :--- |
| **`worker_threads`** | Vitest `pool: 'threads'` | Worker threads do **not** receive main-process POSIX signals (`SIGINT`, `SIGTERM`, `SIGHUP`) and do **not** fire `process.on('exit')` when `worker.terminate()` runs. | **Mandatory:** call `await db.stop()` in `afterAll` (or `try ... finally`). |
| **Sandboxed VM `process` (`jest-environment-node`)** | Jest (`maxWorkers`, default `testEnvironment: "node"`) | Even when Jest spawns worker child processes, `jest-environment-node` (`createProcessObject.js`) replaces `process` inside the test VM context with a cloned `EventEmitter` disconnected from the real OS worker `process`. As a result, `@bloodb/bloodb`'s `process.on('exit')` and POSIX signal hooks (`SIGINT`/`SIGTERM`/`SIGHUP`) do **not** fire inside Jest workers; omitting `await db.stop()` causes Jest to force-exit workers and leak `bloodb` child processes and auto-created temp dirs. | **Mandatory:** call `await db.stop()` in `afterAll` (or `try ... finally`). |
| **Real forked child processes** | Vitest `pool: 'forks'` | Each worker is a real forked Node OS process with direct access to the real `process` object. `@bloodb/bloodb`'s `SIGINT`/`SIGTERM`/`SIGHUP` hooks (1000 ms `SIGTERM` grace, 250 ms `SIGKILL` cap) and `exit` hook **do** run to terminate managed `bloodb` children and delete auto-created temp dirs. | Still call `await db.stop()` in `afterAll` for deterministic port release and open-handle hygiene. |

### Vitest Example (`pool: 'forks'` or `pool: 'threads'`)

```ts
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { start, type BloodbMemoryServer } from "@bloodb/bloodb";
import mongoose from "mongoose";

let db: BloodbMemoryServer;

const UserSchema = new mongoose.Schema({
  email: { type: String, required: true, unique: true },
  role: { type: String, enum: ["member", "admin"], default: "member" },
});
const User = mongoose.models.User ?? mongoose.model("User", UserSchema);

describe("User model", () => {
  beforeAll(async () => {
    db = await start({ dbName: "vitest_users" });
    await mongoose.connect(db.uri);
    await User.syncIndexes();
  });

  beforeEach(async () => {
    await User.deleteMany({});
  });

  afterAll(async () => {
    await mongoose.disconnect();
    await db?.stop(); // Mandatory in Vitest pool: 'threads'; recommended in pool: 'forks'
  });

  it("enforces unique email indexes", async () => {
    await User.create({ email: "ada@example.com", role: "admin" });
    await expect(
      User.create({ email: "ada@example.com" })
    ).rejects.toMatchObject({ code: 11000 });
  });
});
```

### Jest Example (`maxWorkers`)

```js
const { BloodbMemoryServer } = require("@bloodb/bloodb");
const { MongoClient } = require("mongodb");

let mongod;
let client;

beforeAll(async () => {
  mongod = await BloodbMemoryServer.create();
  client = new MongoClient(mongod.getUri("jest_suite"));
  await client.connect();
});

afterAll(async () => {
  await client?.close();
  await mongod?.stop(); // Mandatory in Jest (jest-environment-node sandboxes process)
});

test("inserts and queries documents", async () => {
  const col = client.db("jest_suite").collection("items");
  await col.insertOne({ sku: "A-1", qty: 5 });
  const doc = await col.findOne({ sku: "A-1" });
  expect(doc.qty).toBe(5);
});
```

### Parallel Worker Isolation

Because `start()` binds `mongoPort: 0` and `httpPort: 0` by default, starting one instance per test worker/file is fast (~7.4 MiB RSS per instance) and completely isolated. Alternatively, if you share one `bloodb` server across workers from a global setup hook, pass a unique database name per worker (`db.getUri(\`test_w${workerId}\`)`)—BlooDB isolates every `<db>.<col>` namespace independently.

### Runnable Examples

See the complete runnable reference projects in `examples/`:
- [`../examples/mongoose/`](../examples/mongoose/) — Mongoose v9 CRUD, schema validation, unique index duplicate-key error (`11000`), `$match`/`$group`/`$sort` aggregation, and multi-DB isolation
- [`../examples/vitest/`](../examples/vitest/) — Vitest suite lifecycle with `pool: 'threads'` and `pool: 'forks'` safety
- [`../examples/jest/`](../examples/jest/) — Jest test suite with `BloodbMemoryServer`
- [`../examples/pymongo/`](../examples/pymongo/) — Python `pymongo` integration driving `bloodb serve --mongo-port 0 --ready-json`
- [`../examples/github-actions/`](../examples/github-actions/) — GitHub Actions CI workflow template and runnable Node test fixture

---

## Compatibility Boundaries & Fail-Closed Differences

BlooDB prioritizes **exact parity or explicit failure**: unsupported Wire features fail closed with positive MongoDB error codes and **0 silent ignores**. Full live differential numbers against `mongod 8.3.16` are maintained in [`docs/compatibility.md`](compatibility.md).

### What Works Well

- **Core CRUD (`88.24%` strict / `94.12%` partial in compat catalog):** `insertOne`, `insertMany` (ordered & unordered with partial `writeErrors` `11000`), `find` / `findOne` (`$gt`, `$gte`, `$lt`, `$lte`, `$ne`, `$in`, `$nin`, `$and`, `$or`, `$exists`, `$regex`), `getMore` cursor batching, `updateOne`, `updateMany`, `replaceOne`, `upsert`, `deleteOne`, `deleteMany`, `findOneAndUpdate`, `findOneAndReplace`, `findOneAndDelete`, `countDocuments`, `distinct`.
- **Mongoose v9 (`13/13` live parity cases):** Schemas, enums, `$jsonSchema` validation, `syncIndexes()`, unique duplicate-key rejection (`11000`), `ObjectId` references + `populate()`, `$in`/sort/skip/limit queries, `findByIdAndUpdate` / `findOneAndUpdate` (`upsert`), `findOneAndDelete`, `countDocuments`, `$unwind`/`$lookup`/`$group`/`$sort` aggregations, `deleteMany`, and `dropDatabase`.
- **BSON & Multi-DB Isolation:** Arbitrary validated databases (`[a-zA-Z0-9_-]{1,63}`), lossless `ObjectId` (`0x07`), `DateTime` (`0x09`), `Binary` (`0x00`, UUID `0x04`, `0x80`), `Double` (`0x01`), `Int32`/`Int64`, IEEE 754-2008 BID `Decimal128` (`0x13`, up to 64-bit significand / scale `<= 38`), mixed-type BSON sort ordering, and `IXSCAN` == `COLLSCAN` result/sort parity.

### Fail-Closed Wire Differences

| Feature / Option | Wire Error | Alternative / Migration Note |
| :--- | :--- | :--- |
| **Multi-document ACID transactions** (`abortTransaction`, `commitTransaction`, `prepareTransaction`, `startTransaction`, `autocommit`, `txnNumber`, `recoveryToken`, `coordinator`) | `20` (`IllegalOperation`) | Supported over BlooDB HTTP `/api` (`transaction`, `beginTransaction` / `commitTransaction` / `abortTransaction`), CLI, and `bloodb shell`. |
| **Unsupported query/write/agg options & stages** (`collation`, `hint`, `let`, `arrayFilters`, aggregation pipeline updates, `capped: true`, `bypassDocumentValidation: true`, `$out`, `$merge`) | `2` (`INVALID_QUERY`) | Remove unsupported options or restructure pipeline updates into standard update operators (`$set`, `$inc`, `$unset`, `$push`, `$pull`). |
| **Wire authentication (non-SASL commands)** (when `--api-key` or `auth.bdb` RBAC is active) | `13` (`UNAUTHORIZED`) | Leave auth disabled for local ephemeral tests, or use HTTP `/api`, REST `/db/{col}/{op}`, CLI, or CGI for RBAC-protected workloads. |
| **SASL handshake commands** (`saslStart`, `saslContinue`) | `ok: 1` (auth disabled); `ok: 0`, `MechanismUnavailable` with no numeric `code` (auth enabled) | SASL authentication is not supported on the Mongo wire gateway; leave auth disabled for local Wire tests, or use HTTP `/api`, CLI, or CGI for RBAC-protected workloads. |
| **Malformed `$db` / `<db>.<col>` namespace** | `73` (`InvalidNamespace`) | Ensure database names match `/^[a-zA-Z0-9_-]{1,63}$/` and do not duplicate `$db`. |
| **Unknown Wire commands** | `59` (`CommandNotFound`) | Check [`docs/compatibility.md`](compatibility.md) for supported Wire commands vs. HTTP/CLI-only features (`explain`, BM25/vector HTTP APIs, backups, PITR). |

---

## Supported Platforms & `BLOODB_BIN` Escape Hatch

Prebuilt binaries verified by SHA-256 against `SHA256SUMS.txt` ([`npm/lib/binary.cjs`](../npm/lib/binary.cjs)) are published for:

- **`linux-x64`** (Ubuntu 24.04 / Debian 12+ / Fedora 37+, **glibc >= 2.36**)
- **`linux-arm64`** (glibc >= 2.36, `v0.3.1+`)
- **`darwin-arm64`** (Apple Silicon, `v0.3.1+`; requires an `arm64` Node.js runtime)

**Unsupported by prebuilt downloads:**
- **musl Linux (Alpine):** Prebuilt binaries require glibc >= 2.36 (`GLIBC_ABI_DT_RELR`) and fail fast with an actionable error on musl. Switch to a glibc-based image (e.g., `node:22-bookworm-slim` or `ubuntu:24.04`), or build from source.
- **Intel macOS (`darwin-x64`) & Windows (`win32`):** Not shipped as prebuilt binaries.

### Custom Binary & Offline Escape Hatches

If you build `bloodb` from source or cache the binary in CI/air-gapped environments:

```bash
export BLOODB_SKIP_DOWNLOAD=1          # skip postinstall download during npm install
export BLOODB_BIN=/path/to/bloodb      # tell @bloodb/bloodb to run this executable
```

Other supported environment variables in [`npm/lib/binary.cjs`](../npm/lib/binary.cjs):
- `BLOODB_DOWNLOAD_BASE_URL` — Mirror or internal artifact server URL (HTTPS required except `127.0.0.1` / `localhost`).
- `BLOODB_ALLOW_INSECURE_DOWNLOAD=1` — Opt-in for non-loopback `http://` download URLs (not recommended).
