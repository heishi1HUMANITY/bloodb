# @bloodb/bloodb

Standalone ~6.7 MB MongoDB-compatible database written in pure safe [Blood](https://github.com/anomalyco/blood) (zero `unsafe`, zero C FFI, zero runtime dependencies) — built for fast Node.js / Mongoose test suites and local development.

## Install

```bash
npm install -D @bloodb/bloodb
```

On install, `@bloodb/bloodb` downloads the prebuilt standalone binary for your platform (`linux-x64`, `linux-arm64`, or `darwin-arm64`) from GitHub Releases and verifies its SHA-256 checksum against `SHA256SUMS.txt` before extracting.

## Supported Platforms & libc Boundaries

Prebuilt binaries are published for:

- **`linux-x64`** (glibc)
- **`linux-arm64`** (glibc, `v0.3.1+`)
- **`darwin-arm64`** (Apple Silicon, `v0.3.1+`)

Important platform boundaries:

- **Linux glibc vs. musl**: Prebuilt Linux binaries are built on Ubuntu 24.04 and require **glibc >= 2.36** (`GLIBC_ABI_DT_RELR`, e.g., Ubuntu 24.04+, Debian 12+, Fedora 37+). **musl Linux (such as Alpine)** is not supported by prebuilt binaries — use a glibc-based Linux image, or build `bloodb` from source and set `BLOODB_BIN=/path/to/bloodb` (with `BLOODB_SKIP_DOWNLOAD=1` during `npm install`).
- **Intel macOS (`darwin-x64`) and Windows (`win32`)**: Not supported by prebuilt binaries. On Apple Silicon, ensure you are running an `arm64` Node.js runtime; otherwise build `bloodb` from source and set `BLOODB_BIN=/path/to/bloodb` (`BLOODB_SKIP_DOWNLOAD=1` during `npm install`).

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

BlooDB v0.3 is **not recommended for production** yet. Blood `0.0.28` is pre-alpha, its TLS/crypto packages are unaudited, and bulk-ingest RSS / 50k checkpoint scaling improvements are planned for v0.4.

## Release Checklist (Maintainers)

Publish npm only **after** the GitHub Release assets are live and verified:

1. Push tag `vX.Y.Z` (matching `npm/package.json` and `app/bloodb/package.blood`) so `.github/workflows/release.yml` builds and publishes `bloodb-vX.Y.Z-linux-x64.tar.gz`, `bloodb-vX.Y.Z-linux-arm64.tar.gz`, `bloodb-vX.Y.Z-darwin-arm64.tar.gz`, and a unified `SHA256SUMS.txt` on GitHub Releases.
2. Verify all published GitHub Release assets, checksums, and Git tag provenance before publishing to npm:
   ```bash
   python3 scripts/verify_release.py verify-assets --version X.Y.Z --check-git-tag
   ```
3. Publish from `npm/` (from the exact tagged commit so npm `gitHead` matches the Git tag commit). `npm/package.json` defines a `prepublishOnly` hook (`python3 ../scripts/verify_release.py prepublish-gate`) that automatically enforces a clean working tree, Git tag == `HEAD`, and live GitHub Release asset verification before `npm publish` uploads anything:
   ```bash
   cd npm && npm publish --access public
   ```
4. Verify the published npm package tarball, `gitHead` == Git tag commit, and fresh install:
   ```bash
   python3 scripts/verify_release.py verify-npm --version X.Y.Z
   ```

## License

MIT
