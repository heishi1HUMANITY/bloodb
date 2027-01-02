# Changelog

All notable changes to **BlooDB** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- **Blood toolchain upgrade (`0.0.28` -> `0.0.30`):** Updated the pinned Blood toolchain in [`workspace.blood`](workspace.blood), refreshed [`package.lock`](package.lock) to `v0.0.30` stdlib packages, extracted `wire_reactor_drain_one_pending_rx` in [`packages/wire/wire_reactor.blood`](packages/wire/wire_reactor.blood) for Blood `0.0.30` BIR ownership lowering, updated the fail-closed SHA-256 digest table in [`scripts/install_blood_ci.sh`](scripts/install_blood_ci.sh), and synced site metadata and pinned toolchain references across docs and workspace skills.

## [0.3.3] - 2027-01-02

### Features
- **wasm:** Add wasm32 cdylib spike, Web Worker harness, parity suite, and Go/No-Go report ([#84](https://github.com/heishi1HUMANITY/bloodb/pull/84))
- **site:** Build official BlooDB website and interactive WASM Playground ([#86](https://github.com/heishi1HUMANITY/bloodb/pull/86))
- **site:** Redesign official BlooDB website with minimal, evidence-first UI ([#87](https://github.com/heishi1HUMANITY/bloodb/pull/87))
- **release:** Add release notes automation and wire CHANGELOG-sourced GitHub Release notes ([#93](https://github.com/heishi1HUMANITY/bloodb/pull/93))
- **release:** Add release.py audit, weekly audit workflow, and maintainer runbook ([#96](https://github.com/heishi1HUMANITY/bloodb/pull/96))

### Bug Fixes
- **scripts:** Support npm 12+ array metadata and postinstall in verify_release.py ([#82](https://github.com/heishi1HUMANITY/bloodb/pull/82))

### Documentation
- **contributing:** Document branch, PR title, and automated changelog conventions ([#98](https://github.com/heishi1HUMANITY/bloodb/pull/98))

### Maintenance
- Make BlooDB Studio forms, keyboard navigation, ARIA states, focus, and confirmations WCAG 2.2 AA compliant ([#83](https://github.com/heishi1HUMANITY/bloodb/pull/83))
- Fix BlooDB Studio dark-mode contrast, focus indicators, landmarks, and 400% zoom reflow ([#85](https://github.com/heishi1HUMANITY/bloodb/pull/85))
- Configure npm OIDC Trusted Publishing, immutable release assets, and post-publish verification ([#89](https://github.com/heishi1HUMANITY/bloodb/pull/89))
- **release:** Establish version SSOT manifest, release CLI, and CI hygiene check ([#90](https://github.com/heishi1HUMANITY/bloodb/pull/90))
- Add website, WASM build, and Playground smoke workflow ([#91](https://github.com/heishi1HUMANITY/bloodb/pull/91))
- **release:** Separate compatibility provenance from product version and wire site sync check into CI ([#92](https://github.com/heishi1HUMANITY/bloodb/pull/92))
- **release:** Add automated release-prepare and guarded release-tag workflows ([#95](https://github.com/heishi1HUMANITY/bloodb/pull/95))
- **release:** Decouple hardcoded version literals and stabilize redirect test ([#97](https://github.com/heishi1HUMANITY/bloodb/pull/97))
- **pages:** Add decoupled GitHub Pages deployment workflow for site and WASM Playground ([#99](https://github.com/heishi1HUMANITY/bloodb/pull/99))

## [0.3.2] - 2026-12-31

### Breaking Changes
- **Fail-closed backup & PITR root confinement for HTTP & CGI ([#65](https://github.com/heishi1HUMANITY/bloodb/issues/65), [#76](https://github.com/heishi1HUMANITY/bloodb/pull/76), [#78](https://github.com/heishi1HUMANITY/bloodb/pull/78)):**
  - Networked `backup` and `restorePitr` requests over HTTP (`bloodb serve`) and CGI (`bloodb.cgi` / `bloodb cgi`) now fail closed with HTTP `403 Forbidden` unless an explicit backup root directory is configured via `--backup-dir DIR` or `BLOODB_BACKUP_DIR` (`--backup-dir` takes precedence over `BLOODB_BACKUP_DIR`).
  - Relative `destDir` (and explicit `restorePitr` `sourceDir`) paths over HTTP/CGI now resolve relative to the configured backup root instead of the server working directory; absolute paths outside the canonical backup root (or escaping via `..` / symlinks) are rejected with sanitized `403 Forbidden`. Omitting `sourceDir` in `restorePitr` continues to restore from the server's active `--data` directory.
  - CGI mode reads `BLOODB_BACKUP_DIR` from the web server environment and refuses any backup root whose resolved target or traversed unfollowed symlink prefix is equal to or under a forbidden webroot (`DOCUMENT_ROOT`, `CONTEXT_DOCUMENT_ROOT`, `SCRIPT_FILENAME` directory, CGI binary directory, or `SCRIPT_NAME`-derived webroot), failing closed with `403 Forbidden` on backup/PITR.
  - Direct local CLI commands (`bloodb backup`, `bloodb pitr`, `bloodb query`, `bloodb shell`) remain unconfined and do not require `--backup-dir` / `BLOODB_BACKUP_DIR`.
- **Root-only `auth.bdb` inclusion & `authIncluded` reporting ([#65](https://github.com/heishi1HUMANITY/bloodb/issues/65), [#76](https://github.com/heishi1HUMANITY/bloodb/pull/76)):**
  - Non-root callers (such as global `dbAdmin`) executing `backup` or `restorePitr` no longer copy `auth.bdb` (including inside `pitr_base/`, which is rewritten data-only so backups taken after WAL archive pruning remain PITR-restorable). Only global `root` (or open mode / legacy server `--api-key` / direct local `bloodb pitr`) includes `auth.bdb` when present.
  - `backup` (both RPC/CLI result and `backup_manifest.json`) and `restorePitr` now report `"authIncluded": true | false` indicating whether `auth.bdb` was actually copied. Restoring a data-only (`authIncluded: false`) backup yields a directory without `auth.bdb`; re-initialize or restore `auth.bdb` before exposing the restored database.
  - See [`docs/migration.md#upgrading-from-v031-backup--pitr-root-confinement`](docs/migration.md#upgrading-from-v031-backup--pitr-root-confinement) for step-by-step upgrade instructions and configuration examples.

### Added
- **Runnable examples, migration guide & architecture docs ([#21](https://github.com/heishi1HUMANITY/bloodb/issues/21), [#44](https://github.com/heishi1HUMANITY/bloodb/pull/44), [#47](https://github.com/heishi1HUMANITY/bloodb/pull/47)):** Added standalone runnable example suites under `examples/{mongoose,vitest,jest,pymongo,github-actions}`, [`scripts/verify_examples.py`](scripts/verify_examples.py) verifying all examples (including the runnable `examples/github-actions/` fixture) in both `local-pack` CI and `published` npm smoke modes, updated CI and [`npm/test/bloodb.test.mjs`](npm/test/bloodb.test.mjs) so the Mongoose integration test is no longer silently skipped in CI, and added [`docs/migration.md`](docs/migration.md) for migrating from `mongodb-memory-server` and [`docs/architecture.md`](docs/architecture.md) covering BlooDB internals.

### Changed
- **Decoupled benchmark provenance from current product version ([#78](https://github.com/heishi1HUMANITY/bloodb/pull/78)):** Updated [`scripts/render_benchmarks.py`](scripts/render_benchmarks.py) so product version bumps no longer invalidate verified historical measurements in [`benchmarks/results/bench_compare.json`](benchmarks/results/bench_compare.json) while retaining strict internal metadata consistency checks (SemVer 2.0.0, exact platform tarball allowlist, safe metadata sanitization, and anti-hybrid-provenance import guards), rendering measured version, Blood toolchain, and platform dynamically across all SVGs, `docs/benchmarks.md`, and `README.md`, and enforcing `python3 scripts/render_benchmarks.py check` directly in CI.
- **Blood toolchain upgrade (`0.0.27` -> `0.0.28`, [#77](https://github.com/heishi1HUMANITY/bloodb/pull/77)):** Updated the pinned Blood toolchain in [`workspace.blood`](workspace.blood), refreshed [`package.lock`](package.lock) to `v0.0.28` stdlib packages, updated the fail-closed SHA-256 digest table in [`scripts/install_blood_ci.sh`](scripts/install_blood_ci.sh), and synced pinned toolchain references across docs and workspace skills.
- **Centralized release version constant & CI version parity ([#73](https://github.com/heishi1HUMANITY/bloodb/pull/73)):** Centralized `BLOODB_VERSION` in [`packages/doc/doc.blood`](packages/doc/doc.blood) and added [`scripts/verify_version_parity.py`](scripts/verify_version_parity.py) to verify static manifest and full-surface runtime version parity in CI.
- **Node.js 26 Active LTS ([#46](https://github.com/heishi1HUMANITY/bloodb/issues/46), [#48](https://github.com/heishi1HUMANITY/bloodb/pull/48)):** Pinned Node.js 26 across CI, release, and examples smoke workflows, and updated the GitHub Actions example and migration guide. The minimum supported Node.js version for `@bloodb/bloodb` remains `>=18.18.0`.
- **README first-view overhaul, WCAG 2.2 AA SVG charts & benchmark report ([#20](https://github.com/heishi1HUMANITY/bloodb/issues/20), [#45](https://github.com/heishi1HUMANITY/bloodb/pull/45), [#72](https://github.com/heishi1HUMANITY/bloodb/pull/72)):** Sharpened [`README.md`](README.md) above-the-fold positioning and quick links, added sanitized reproducible benchmark data ([`benchmarks/results/bench_compare.json`](benchmarks/results/bench_compare.json)), added deterministic WCAG 2.2 AA dark/light benchmark and compatibility scorecard SVG charts ([`assets/svg/`](assets/svg/)) and [`docs/benchmarks.md`](docs/benchmarks.md) rendered and CI-verified via [`scripts/render_benchmarks.py`](scripts/render_benchmarks.py), [`scripts/test_render_benchmarks.py`](scripts/test_render_benchmarks.py), and [`scripts/mongo_compat/compat_coverage.py`](scripts/mongo_compat/compat_coverage.py).

### Security
- **HTTP auth DoS hardening ([#63](https://github.com/heishi1HUMANITY/bloodb/issues/63), [#74](https://github.com/heishi1HUMANITY/bloodb/pull/74)):** Hardened HTTP authentication paths against unauthenticated CPU/memory DoS vectors with bounded Argon2id concurrency permits and login rate limiting.
- **CGI webroot & symlink traversal hardening ([#55](https://github.com/heishi1HUMANITY/bloodb/issues/55), [#75](https://github.com/heishi1HUMANITY/bloodb/pull/75), [#78](https://github.com/heishi1HUMANITY/bloodb/pull/78)):** Enforced POSIX component-by-component symlink traversal checks for both `BLOODB_DATA_DIR` and `BLOODB_BACKUP_DIR` so resolved targets, unfollowed webroot symlinks, webroot `symlink/..` collapses, and outside-to-webroot symlink hops fail closed while preserving OS ancestor symlinks outside forbidden webroots.
- **Root privilege hierarchy & Studio backup/PITR notices ([#65](https://github.com/heishi1HUMANITY/bloodb/issues/65), [#76](https://github.com/heishi1HUMANITY/bloodb/pull/76), [#78](https://github.com/heishi1HUMANITY/bloodb/pull/78)):** Prevented non-root `userAdmin` accounts from granting `root` or modifying/dropping/rotating/revoking `root` accounts, protected the last remaining global `root` user from demotion or deletion, emitted startup warnings for legacy collection-scoped `root` grants in `auth.bdb`, and updated BlooDB Studio (`Ops` tab) with backup root notices, fail-closed `authIncluded` alerts, and strict 64-bit `targetLsn` validation (backed by Node.js VM behavioral tests in [`scripts/test_studio_ui.py`](scripts/test_studio_ui.py)).

## [0.3.1] - 2026-12-30

### Added
- **Multi-platform ARM64 releases & release verification ([#18](https://github.com/heishi1HUMANITY/bloodb/issues/18)):** Expanded CI and GitHub Release workflows to build, package, and verify `linux-x64`, `linux-arm64` (glibc), and `darwin-arm64` (Apple Silicon) artifacts, added pure-Node USTAR/PAX tar extraction and Linux glibc/musl detection with actionable diagnostics in `@bloodb/bloodb`, and added [`scripts/verify_release.py`](scripts/verify_release.py) plus architecture-specific ELF/Mach-O header validation and `--aggregate-dir` checksum manifests in [`scripts/package_release.py`](scripts/package_release.py).
- **Quantitative MongoDB compatibility catalog & public scorecard ([#19](https://github.com/heishi1HUMANITY/bloodb/issues/19)):** Added [`scripts/mongo_compat/compat_catalog.json`](scripts/mongo_compat/compat_catalog.json), [`scripts/mongo_compat/compat_coverage.py`](scripts/mongo_compat/compat_coverage.py), [`benchmarks/results/compat_coverage.json`](benchmarks/results/compat_coverage.json), and [`docs/compatibility.md`](docs/compatibility.md) with CI-enforced anti-inflation freshness checks across 127 cataloged MongoDB features and 97 live differential driver cases.

### Changed
- **Domain-based test file naming ([#23](https://github.com/heishi1HUMANITY/bloodb/issues/23)):** Renamed 13 legacy development-history `.blood` test files across [`app/bloodb/tests/`](app/bloodb/tests/) and [`packages/engine/`](packages/engine/) to domain-based names, updated [`scripts/e2e_review_suite.py`](scripts/e2e_review_suite.py) references, and added a filename-hygiene regression test in [`scripts/test_bloodb_cc.py`](scripts/test_bloodb_cc.py).
- **npm package scope & CLI bin:** Scoped the npm package to `@bloodb/bloodb` and normalized the `bin.bloodb` executable entry in [`npm/package.json`](npm/package.json).
- **Blood toolchain upgrade (`0.0.25` -> `0.0.27`, [#17](https://github.com/heishi1HUMANITY/bloodb/issues/17)):** Updated the pinned Blood toolchain in [`workspace.blood`](workspace.blood) and [`scripts/install_blood_ci.sh`](scripts/install_blood_ci.sh), adopted explicit `tls.Tls` capability handling, and separated `deps` vs. `test_deps` in [`app/bloodb/package.blood`](app/bloodb/package.blood) and [`scripts/bloodb_cc.py`](scripts/bloodb_cc.py).
- **OSS governance & contributor docs ([#32](https://github.com/heishi1HUMANITY/bloodb/issues/32)):** Added Git & OSS contribution policies to [`AGENTS.md`](AGENTS.md), along with [`CONTRIBUTING.md`](CONTRIBUTING.md), [`CHANGELOG.md`](CHANGELOG.md), [`SECURITY.md`](SECURITY.md), issue forms, and a pull request template.

## [0.3.0] - 2026-12-30

### Added
- **Multi-package Blood workspace:** Split the monolithic codebase into [`packages/doc/`](packages/doc/), [`packages/engine/`](packages/engine/), [`packages/command/`](packages/command/), [`packages/wire/`](packages/wire/), and [`app/bloodb/`](app/bloodb/) behind explicit `Namespace` and `StorageIo` capability boundaries.
- **Zero-disk `--in-memory` test mode:** Added opt-in `--in-memory` storage via `StorageMode` and `std.sys.MemFs` for fast test runs without host filesystem writes.
- **Ephemeral ports & `--ready-json`:** Added `--port 0` and `--mongo-port 0` OS-assigned ephemeral port binding with single-line JSON readiness output (`--ready-json`).
- **Zero-dependency npm package (`npm/`):** Added Node.js `start()` and `BloodbMemoryServer` APIs, CLI binary shim, SHA-256 checksum verification against `SHA256SUMS.txt`, tar entry validation, and signal-safe child process cleanup.
- **Concurrent MongoDB Wire gateway & BSON parity:**
  - Multiplexed concurrent `OP_MSG` / `OP_QUERY` TCP connections using a `Poll` reactor with configurable `--mongo-max-conns`.
  - Added lossless BSON `ObjectId` (`0x07`) and `Binary` (`0x05`) subtype support with unified auto-`_id` generation.
  - Added arbitrary validated database names (`[a-zA-Z0-9_-]{1,63}`) with `<db>.<col>` namespace isolation (`73 InvalidNamespace` on malformed names).
  - Added `create`, `dropDatabase`, `listIndexes`, and `findAndModify` commands, `listCollections` filter support, Int64 cursor framing (`find` / `aggregate` / `getMore` / `killCursors`), multikey sort parity, and MVCC DDL parity.
- **Differential MongoDB compatibility & benchmark suite:** Added [`scripts/mongo_compat/`](scripts/mongo_compat/) (`pymongo`, Node.js `mongodb` driver, and `mongoose` suites) verified against `mongod 8.3.16` (85/85 cases passing) plus interleaved `mongodb-memory-server` footprint and latency benchmarks.
- **CI Quality V3 Zero-Gate & Release workflows:** Added [`scripts/bloodb_cc.py`](scripts/bloodb_cc.py) (`CC <= 20`, 0 production lints, 0 dead/test-only functions) and GitHub Actions workflows ([`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`.github/workflows/release.yml`](.github/workflows/release.yml)).

### Fixed
- Enforced write/read `_id` parity and preserved backward compatibility with `v0.2.1` stored `_id` representations (including `$`-keyed and >10k-key documents, exact Float-Decimal rational ordering, and unmigrated date/binary `_id` lookups).
- Decomposed high-complexity functions across storage, WAL, BSON/Extended JSON, query, index, search, aggregation, protocol, server, and CLI modules to satisfy `CC <= 20`.

## [0.2.1] - 2026-12-28

### Changed
- **Blood toolchain upgrade (`0.0.22` -> `0.0.25`):** Updated pinned toolchain and locked standard library packages (`http`, `regex`, `schedule`, `tls`, `tls.io`, and transitive `html`).
- **Modularized engine & pure-Blood tooling:** Split core `command` and `engine` modules by responsibility and migrated build, verification, doctor, and SVG logo generator scripts (`scripts/build.blood`, `scripts/verify.blood`, `scripts/gen_logo.blood`) to pure Blood.
- **Documentation & accessibility:** Added workspace engineering invariants in [`AGENTS.md`](AGENTS.md), updated [`README.md`](README.md), and improved `lang="en"`, contrast, and `<main>` landmark structure in [`assets/VI_SPECIMEN.html`](assets/VI_SPECIMEN.html).

## [0.2.0] - 2026-12-26

### Breaking Changes
- **Standardized IEEE 754-2008 BID `Decimal128` (`0x13`):** Replaced the proprietary `Decimal128` encoding across both storage and MongoDB Wire paths (`v0.1.2` data files are not backward-compatible).
- **Raw WAL frame replication:** Switched streaming replication to raw WAL frame transfer (`dbId`, `baseDigest`, `rawFrameB64`, `sha256`) backed by persistent `db_meta.json` and `replica.json`; unknown replica lag now reports `replicaLagLsn: null` (`replicaLagKnown: false`).
- **Hardened sessions & RBAC:** Upgraded to 3-part session tokens (`username|exp|tokenGen`) with generation-based invalidation on password/role change or user deletion, capped session `ttlMs` at 30 days, and rejected collection-scoped `root` roles on registration.
- **Storage & search sidecars:** Encoded uppercase letters as `~a`–`~z` in `.pages` and `.idx` filenames for case-insensitive filesystem safety and bumped text index sidecars to `tokVersion: 2`.
- **CGI enforcement:** Made off-webroot, symlink-resolved `BLOODB_DATA_DIR` mandatory, disabled `setupAuth` in CGI mode, and rejected unauthenticated CGI writes (`403`).
- **Strict validation:** Enforced a strict `$jsonSchema` keyword allowlist, strict sort/index direction validation, `404 NOT_FOUND` on missing `dropIndex` without advancing LSN, and Extended JSON v2 `$numberDouble` for non-finite numbers.

### Added
- **WAL rollback & recovery tooling:** Added durable WAL sync rollback (`WRITE_INDETERMINATE` fail-closed guard on rollback failure), `bloodb repair-wal`, `pitr_base/` base snapshots, and `bloodb prune-wal` / `pruneWalArchive`.
- **Bounded memory & HTTP concurrency:** Added byte caps for MVCC undo logs (`32 MiB`) and change-stream ring buffers (`16 MiB`), migrated the HTTP server to `http.Exchange` + `http.WorkerPool`, made `/health` lock-free, moved auth/JSON/Argon2id work outside the engine lock, and added login rate limiting (`429 RATE_LIMITED`).
- **Query, index & search enhancements:** Added `id_tree` on-demand `_id` B-tree lookups, NFKC + CJK bigram v2 tokenization, exact `BigInt` Decimal aggregation arithmetic, `$slice` projection, array-traversing exclusion projections, and `findOneAndUpdate` `sort`/`projection` support.
- **Precision & CLI improvements:** Added Extended JSON `$numberLong` serialization for integers outside `±(2^53 - 1)`, Studio `parseSafeJson` handling, and `--api-key` credential forwarding across CLI subcommands.

### Fixed
- Resolved storage write/read parity, first-checkpoint crash recovery, MongoDB Wire `OP_MSG` `moreToCome` / `ordered` write error / BSON Regex (`0x0B`) handling, and database namespace isolation edge cases.

## [0.1.2] - 2026-12-25

### Fixed
- **PITR & backup symlink/`..` path validation:** Replaced lexical path normalization with OS-level `Fs.lstat` and `Fs.resolve` resolution, post-lock re-resolution to prevent mid-lock symlink retargeting, and unified destination writes strictly to the locked validated path.

## [0.1.1] - 2026-12-25

### Fixed
- **PITR & backup destination TOCTOU protection:** Added `lock_and_validate_fresh_dest_dir` using exclusive `flock` (`ReadWriteCreateNoFollow`) and post-lock `(dev, inode)` and emptiness verification, and ensured `acquire_lock` acquires `flock` before materializing `.htaccess` in `ensure_data_dir`.

## [0.1.0] - 2026-12-25

### Added
- **Initial release of BlooDB** on Blood `0.0.22` (pure safe Blood, zero `unsafe`, zero raw C FFI):
  - **Five runtime modes in one binary:** HTTP / TLS 1.3 server with embedded **BlooDB Studio** UI, MongoDB Wire Protocol TCP gateway (`OP_MSG` / `OP_QUERY`), CLI (`query`, `import`, `export`, `checkpoint`, `backup`, `pitr`, `stats`), interactive REPL (`shell`), and RFC 3875 CGI (`bloodb.cgi`).
  - **Crash-safe storage engine:** Generational Zstd-compressed slotted pages (`BPAG`), SHA-256 checksummed snapshots (`BLOODB03`) and header-authenticated WAL (`BW4L`), atomic differential checkpoints, online hot backups, and Point-in-Time Recovery (PITR).
  - **Transactions & concurrency:** Multi-document ACID transactions, serializable `groupCommit`, Optimistic Snapshot Isolation with MVCC undo logs, and DDL conflict detection.
  - **Query, indexing & hybrid search:** MQL filters/updates, 12-stage aggregation pipelines, persistent B-tree secondary indexes (unique, compound, sparse, partial, TTL, covered), EN/JA BM25 full-text search, and NSW vector similarity search (`cosine`, `l2`, `dot`).
  - **Security & operations:** `$jsonSchema` validation, Argon2id multi-user RBAC, HMAC-SHA256 sessions, per-user API keys, Change Streams (SSE & polling), Prometheus `/metrics`, and Primary-to-Replica WAL streaming replication.
  - **Visual identity:** Dark/light adaptive SVG and PNG brand assets ([`assets/`](assets/)) and generator tooling.

[unreleased]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.3.3...HEAD
[0.3.3]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/heishi1HUMANITY/bloodb/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/heishi1HUMANITY/bloodb/releases/tag/v0.1.0
