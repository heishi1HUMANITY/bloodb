# @bloodb/bloodb

Standalone ~6.7 MB MongoDB-compatible database written in pure safe [Blood](https://github.com/anomalyco/blood) (zero `unsafe`, zero C FFI, zero runtime dependencies) — built for fast Node.js / Mongoose test suites and local development.

## Install

```bash
npm install -D @bloodb/bloodb
```

On install, `@bloodb/bloodb` downloads the prebuilt standalone binary (`linux-x64`) from GitHub Releases and verifies its SHA-256 checksum against `SHA256SUMS.txt` before extracting.

## Usage

### `start()` (recommended)

```js
import { start } from "@bloodb/bloodb";
import mongoose from "mongoose";

const db = await start(); // --in-memory + ephemeral ports by default
await mongoose.connect(db.getUri("myapp_test"));

// ... run your tests ...

await mongoose.disconnect();
await db.stop();
```

### `BloodbMemoryServer` (`mongodb-memory-server`-style API)

```js
import { BloodbMemoryServer } from "@bloodb/bloodb";

const mongod = await BloodbMemoryServer.create();
const uri = mongod.getUri("test");
// ...
await mongod.stop();
```

### CLI

```bash
npx bloodb --version
npx bloodb serve --in-memory --port 0 --mongo-port 0 --ready-json
```

## Options

| Option | Default | Description |
| :--- | :--- | :--- |
| `inMemory` | `true` (or `false` if `dataDir` set) | Run in-memory via `std.sys.MemFs` (zero host disk writes) |
| `dataDir` | Auto temp dir when `inMemory: false` | Persistent data directory (`stop()` never deletes user-provided `dataDir`) |
| `host` | `"127.0.0.1"` | Bind IPv4 address |
| `httpPort` | `0` | HTTP / Studio port (`0` = OS-assigned ephemeral) |
| `mongoPort` | `0` | MongoDB Wire port (`0` = OS-assigned ephemeral) |
| `dbName` | `undefined` | Optional default DB name for `uri` / `getUri()` (`[a-zA-Z0-9_-]{1,63}`) |
| `apiKey` | `undefined` | Optional API key passed via `--api-key` |
| `mongoMaxConns` | `undefined` | Optional max concurrent MongoDB wire connections (`1..65535`) |
| `startupTimeoutMs` | `10000` | Startup readiness timeout in ms |
| `binaryPath` | Auto-resolved | Explicit path to `bloodb` binary |
| `extraArgs` | `[]` | Additional CLI flags forwarded to `bloodb serve` |

## Environment Variables

- `BLOODB_BIN` — Use a pre-installed `bloodb` executable instead of the downloaded vendor binary.
- `BLOODB_SKIP_DOWNLOAD=1` — Skip binary download during `npm install`.
- `BLOODB_DOWNLOAD_BASE_URL` — Override release download base URL (HTTPS required except `127.0.0.1`/`localhost`).
- `BLOODB_ALLOW_INSECURE_DOWNLOAD=1` — Allow non-loopback HTTP download URLs (not recommended).

## Caveats

- **Node.js `worker_threads`**: When running inside `worker_threads`, explicitly call `await db.stop()` in your teardown hook because worker threads do not receive main-process POSIX signals or run `process.on("exit")` on `worker.terminate()`.

## Non-Production Disclaimer

BlooDB v0.3 is **not recommended for production** yet. Blood `0.0.25` is pre-alpha, its TLS/crypto packages are unaudited, and bulk-ingest RSS / 50k checkpoint scaling improvements are planned for v0.4.

## Release Checklist (Maintainers)

Publish npm only **after** the GitHub Release assets are live and verified:

1. Push tag `vX.Y.Z` so `.github/workflows/release.yml` builds and publishes `bloodb-vX.Y.Z-linux-x64.tar.gz` and `SHA256SUMS.txt` on GitHub Releases.
2. Verify the published GitHub Release assets download cleanly with `curl -fsSLI`:
   ```bash
   curl -fsSLI "https://github.com/heishi1HUMANITY/bloodb/releases/download/vX.Y.Z/bloodb-vX.Y.Z-linux-x64.tar.gz"
   curl -fsSLI "https://github.com/heishi1HUMANITY/bloodb/releases/download/vX.Y.Z/SHA256SUMS.txt"
   ```
3. Publish from `npm/`:
   ```bash
   cd npm && npm publish --access public
   ```
4. Verify `npm install -D @bloodb/bloodb` in a fresh empty directory.

## License

MIT
