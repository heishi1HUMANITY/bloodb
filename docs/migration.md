# Migrating from `mongodb-memory-server` to `@bloodb/bloodb`

This guide walks Node.js, Mongoose, Vitest, Jest, and Python developers through migrating test suites from `mongodb-memory-server` (or local `mongod` test containers) to [`@bloodb/bloodb`](../npm/README.md). If you are upgrading an existing BlooDB `v0.3.1` deployment that uses HTTP or CGI backups/PITR, jump directly to [Upgrading from v0.3.1: Backup & PITR Root Confinement](#upgrading-from-v031-backup--pitr-root-confinement).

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
- **musl Linux (Alpine):** Prebuilt binaries require glibc >= 2.36 (`GLIBC_ABI_DT_RELR`) and fail fast with an actionable error on musl. Switch to a glibc-based image (e.g., `node:26-bookworm-slim` or `ubuntu:24.04`), or build from source.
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

---

## Upgrading from v0.3.1: Backup & PITR Root Confinement

Starting after `v0.3.1` (for `v0.3.2+`), BlooDB enforces **fail-closed backup root confinement** and **root-only `auth.bdb` inclusion** on networked `backup` and `restorePitr` operations ([#65](https://github.com/heishi1HUMANITY/bloodb/issues/65), [#76](https://github.com/heishi1HUMANITY/bloodb/pull/76)). If you run automated HTTP/CGI backups or PITR restores, review the behavioral changes and upgrade steps below before deploying.

### What Changed (Breaking Compatibility Changes)

1. **HTTP & CGI `backup` / `restorePitr` require a configured backup root (`403` when unset):**
   - `bloodb serve` and `bloodb.cgi` (`bloodb cgi`) always run with `backup_confined = true`.
   - If neither `--backup-dir` nor `BLOODB_BACKUP_DIR` is configured, both `backup` and `restorePitr` fail closed with **HTTP `403 Forbidden`** (`code: "FORBIDDEN"`, `"Network Backup is disabled because no backup root directory is configured"` / `"Network PITR is disabled because no backup root directory is configured"`).
   - Note: In `--in-memory` mode, `backup` and `restorePitr` remain unsupported (`400 VALIDATION_FAILED`).

2. **Configuring the Backup Root (`--backup-dir` vs. `BLOODB_BACKUP_DIR` & Precedence):**
   - **CLI flag (`bloodb serve`):**
     ```bash
     bloodb serve --data /var/lib/bloodb/data --backup-dir /var/lib/bloodb/backups
     ```
   - **Environment variable (`bloodb serve` and CGI):**
     ```bash
     export BLOODB_BACKUP_DIR=/var/lib/bloodb/backups
     bloodb serve --data /var/lib/bloodb/data
     ```
   - **Precedence:** `--backup-dir DIR` **always takes precedence** over `BLOODB_BACKUP_DIR`.
   - **Validation details:**
     - Whitespace-only or empty `BLOODB_BACKUP_DIR` is treated as unset (`bloodb serve` starts normally, and networked `backup`/`restorePitr` return `403 Forbidden`).
     - Passing an invalid root to `bloodb serve` (such as `/`, an existing regular file, or an explicit empty `--backup-dir ""`) fails server startup immediately so misconfigurations cannot silently fall back to an environment variable.
     - Keep the backup root directory separate from `--data` and all webroots, and restrict permissions (`chmod 700`, owned by the `bloodb` OS user).

3. **CGI Backup Configuration (`bloodb.cgi` / `bloodb cgi`):**
   - CGI mode has no `--backup-dir` CLI flag; configure the backup root via the `BLOODB_BACKUP_DIR` environment variable in your web server config.
   - Neither `BLOODB_BACKUP_DIR`'s OS-resolved canonical target nor any unfollowed path prefix (for example, a symlink residing inside a webroot pointing elsewhere) may be equal to or under any forbidden webroot (`DOCUMENT_ROOT`, `CONTEXT_DOCUMENT_ROOT`, `SCRIPT_FILENAME` directory, CGI binary directory, or `SCRIPT_NAME`-derived webroot), and it cannot be `/` or a non-directory. Use a dedicated directory disjoint from `--data` and all webroots.
   - If `BLOODB_BACKUP_DIR` is unset, invalid, or rejected by the webroot check (or if a target resolves equal to or under a forbidden webroot), CGI continues serving normal read/write endpoints while `backup` and `restorePitr` fail closed with **HTTP `403 Forbidden`**.
   - As with all CGI write/admin actions, authentication (`BLOODB_API_KEY` or CLI-initialized `auth.bdb`) must also be configured before `backup` or `restorePitr` is permitted.

   **Apache CGI example (`SetEnv`):**
   ```apache
   <Directory "/var/www/cgi-bin">
       Options +ExecCGI
       SetEnv BLOODB_DATA_DIR "/var/lib/bloodb/data"
       SetEnv BLOODB_BACKUP_DIR "/var/lib/bloodb/backups"
   </Directory>
   ```

   **nginx + `fcgiwrap` example (`fastcgi_param`):**
   ```nginx
   location = /cgi-bin/bloodb.cgi {
       include fastcgi_params;
       fastcgi_param SCRIPT_FILENAME /usr/lib/cgi-bin/bloodb.cgi;
       fastcgi_param BLOODB_DATA_DIR /var/lib/bloodb/data;
       fastcgi_param BLOODB_BACKUP_DIR /var/lib/bloodb/backups;
       fastcgi_pass unix:/run/fcgiwrap.socket;
   }
   ```

4. **Relative vs. Absolute Path Handling (`destDir` and `restorePitr` `sourceDir`):**
   - **Relative paths** (e.g., `"nightly-2026-12-31"` or `"./snap1"`): over HTTP/CGI, relative paths are joined onto the canonicalized backup root (`<backup_root>/<path>`), **not** the server's current working directory (unlike `v0.3.1`), then OS-resolved and verified to remain inside the backup root.
   - **Absolute paths** (starting with `/`, e.g., `"/var/lib/bloodb/backups/snap1"`): accepted **only if** their OS-resolved canonical path is equal to or under the canonical backup root (and not equal to or under any forbidden webroot in CGI mode).
   - **Traversal & symlink escapes:** Any out-of-root absolute path, `..` traversal escaping the backup root, or symlink pointing outside the backup root is rejected with a **sanitized `403 Forbidden`** (returning an identical error body whether the outside path exists or not, preventing filesystem probing). Confinement is re-verified after acquiring the exclusive destination `flock` to prevent TOCTOU symlink retargeting.
   - **`restorePitr` `sourceDir`:**
     - **Omitted, `null`, or `""`:** restores from the server's active `--data` directory (which does not need to reside inside the backup root).
     - **Explicit non-empty string:** confined to the backup root with the exact same relative/absolute rules (`403 Forbidden` if outside).
   - As before, `destDir` must be a fresh or empty directory distinct from `sourceDir`, not an ancestor of `sourceDir`, and not inside `sourceDir`'s reserved subpaths (`pages`, `wal_archive`, `pitr_base`, `tx_staging`, `cursor_staging`).

5. **Direct Local CLI vs. Networked HTTP/CGI Behavior:**

   | Surface | Backup Root Required? | Relative Path Base | `auth.bdb` Inclusion |
   | :--- | :--- | :--- | :--- |
   | **HTTP (`bloodb serve`)** | **Yes** (`--backup-dir` > `BLOODB_BACKUP_DIR`; `403` if unset) | Canonical backup root | Global `root`, legacy `--api-key`/`BLOODB_API_KEY`, or open mode only (`dbAdmin` -> excluded) |
   | **CGI (`bloodb.cgi`)** | **Yes** (`BLOODB_BACKUP_DIR` outside webroots; `403` if unset/invalid) | Canonical backup root | Global `root` or `BLOODB_API_KEY` only (`dbAdmin` -> excluded) |
   | **Local CLI `bloodb backup`** | **No** (unconfined) | Caller working directory | Follows RBAC when `auth.bdb` exists (pass `root` `--api-key` to include `auth.bdb`; `dbAdmin` excludes it; open mode includes if present) |
   | **Local CLI `bloodb pitr`** | **No** (unconfined) | Caller working directory | Offline direct restore (`include_auth: true`; copies `auth.bdb` whenever present in `--data`) |
   | **Local CLI `bloodb query` / `shell`** | **No** (unconfined) | Caller working directory | Follows RBAC when `auth.bdb` exists (`root` / open mode includes `auth.bdb`; `dbAdmin` excludes it) |

   OS-level symlink/`..` validation and exclusive `flock` fresh-destination checks remain enforced in all modes.

6. **Non-Root Backups Omit `auth.bdb` & `authIncluded` Field:**
   - When RBAC (`auth.bdb`) is enabled, global `dbAdmin` callers can still run confined `backup` and `restorePitr`, **but `auth.bdb` is never copied**—neither at the top level nor inside `pitr_base/`. When `pitr_base/` exists (e.g., after `pruneWalArchive`), BlooDB rewrites `pitr_base/gen_*/manifest.json` as a verified data-only base snapshot so the backup remains fully PITR-restorable without exposing credential hashes or API keys.
   - Both `backup` and `restorePitr` return a boolean **`authIncluded`** field:
     - **`true`**: the caller had `root` (or open-mode / legacy `--api-key`/`BLOODB_API_KEY` / offline `bloodb pitr`) permission **and** `auth.bdb` existed in the source and was copied.
     - **`false`**: `auth.bdb` was **not** copied—either because the caller was non-root (e.g., `dbAdmin`), because the source DB had no `auth.bdb` (open mode), or because `root` ran `restorePitr` from a data-only backup created by a non-root user.
   - **How to verify `authIncluded`:**
     - Check `.result.authIncluded` in the JSON response from `POST /api`, CGI, `bloodb backup`, or `bloodb pitr`:
       ```bash
       curl -fsS -X POST http://127.0.0.1:7654/api \
         -H "Content-Type: application/json" \
         -H "X-API-Key: $BLOODB_ROOT_TOKEN" \
         -d '{"action":"backup","destDir":"daily-2026-12-31"}' | jq '.result | {destDir, lastLsn, authIncluded}'
       ```
     - For hot backups, also verify `<destDir>/backup_manifest.json`:
       ```bash
       jq '{version, destDir, lastLsn, authIncluded}' /var/lib/bloodb/backups/daily-2026-12-31/backup_manifest.json
       ```
   - **Restore caution when `authIncluded: false`:**
     > [!WARNING]
     > A backup or PITR destination with `authIncluded: false` contains **no `auth.bdb`** (no RBAC users, roles, or per-user API keys). Starting `bloodb serve --data <restored_dir>` without `--api-key` or `BLOODB_API_KEY` (and with no `auth.bdb` in `<restored_dir>`) will launch the restored database in **unauthenticated open mode** (and CGI will refuse all write/admin actions unless `BLOODB_API_KEY` is set or `auth.bdb` is initialized via CLI). Before exposing a restored data-only directory, either restore from a `root` backup (`authIncluded: true`), re-initialize RBAC offline via `bloodb query --data <restored_dir> '{"action":"setupAuth",...}'`, or restore your verified `auth.bdb` backup separately (`chmod 600`).

### Step-by-Step Upgrade Procedure (`v0.3.1` -> `v0.3.2`)

1. **Create a dedicated backup root directory** outside `--data` and any webroot:
   ```bash
   sudo mkdir -p /var/lib/bloodb/backups
   sudo chown bloodb:bloodb /var/lib/bloodb/backups
   sudo chmod 700 /var/lib/bloodb/backups
   ```
2. **Add `--backup-dir` or `BLOODB_BACKUP_DIR` to your server / service config:**
   - **systemd unit example:**
     ```ini
     [Service]
     User=bloodb
     Environment="BLOODB_BACKUP_DIR=/var/lib/bloodb/backups"
     ExecStart=/usr/local/bin/bloodb serve \
       --host 127.0.0.1 \
       --port 7654 \
       --data /var/lib/bloodb/data \
       --backup-dir /var/lib/bloodb/backups
     ```
   - **CGI:** add `BLOODB_BACKUP_DIR=/var/lib/bloodb/backups` to Apache (`SetEnv`) or nginx/fcgiwrap (`fastcgi_param`), ensuring the resolved path is outside every webroot.
3. **Update automated backup & PITR scripts' path arguments:**
   - Replace arbitrary paths (or relative paths previously resolved from CWD) with paths inside your backup root—for example, `"daily-$(date -u +%Y%m%d)"` (resolved to `/var/lib/bloodb/backups/daily-YYYYMMDD`) or `"/var/lib/bloodb/backups/daily-YYYYMMDD"`.
   - For `restorePitr`, omit `sourceDir` to restore from active `--data`, or pass a path inside `/var/lib/bloodb/backups` when restoring from a prior backup.
4. **Verify the RBAC role used for scheduled backups:**
   - If disaster recovery requires preserving RBAC users and API keys (`auth.bdb`), run backups with a global `root` account (or legacy `--api-key` / offline CLI with `root`) and fail the job if `.result.authIncluded != true`.
   - If you intentionally run data-only backups under `dbAdmin`, expect `.result.authIncluded == false` and maintain a separate `root` credential backup/recovery procedure for `auth.bdb`.
5. **Smoke-test backup and PITR after upgrading:**
   ```bash
   # 1. Verify hot backup succeeds inside the backup root and check authIncluded
   curl -fsS -X POST http://127.0.0.1:7654/api \
     -H "Content-Type: application/json" \
     -H "X-API-Key: $BLOODB_ROOT_TOKEN" \
     -d '{"action":"backup","destDir":"smoke-backup"}' | jq '.ok, .result.destDir, .result.authIncluded'

   # 2. Verify PITR restore from that confined backup succeeds
   curl -fsS -X POST http://127.0.0.1:7654/api \
     -H "Content-Type: application/json" \
     -H "X-API-Key: $BLOODB_ROOT_TOKEN" \
     -d '{"action":"restorePitr","sourceDir":"smoke-backup","destDir":"smoke-pitr"}' | jq '.ok, .result.restoredLsn, .result.authIncluded'
   ```
