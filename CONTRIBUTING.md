# Contributing to BlooDB

Thank you for your interest in contributing to **BlooDB** — a tiny MongoDB-compatible database (`~6.7 MB`, zero npm dependencies, no Docker) written in pure safe [Blood](https://github.com/anomalyco/blood) for fast tests and local development.

> **Non-Production Notice:** BlooDB `0.3.x` is intended for test suites and local development, not production deployments. The pinned Blood `0.0.28` toolchain is pre-alpha, and its `tls` and cryptography packages have not undergone an independent security audit.

---

## Contribution Workflow

BlooDB uses a standard **Fork -> Feature Branch -> Pull Request (Squash Merge)** workflow:

1. **Check existing work first:** Search open [Issues](https://github.com/heishi1HUMANITY/bloodb/issues) and [Pull Requests](https://github.com/heishi1HUMANITY/bloodb/pulls) before starting so efforts are not duplicated.
2. **Discuss larger changes upfront:** For major features, storage/wire protocol changes, or visual/design updates, open an issue with a brief proposal (or draft preview) before writing a large PR. Opening a PR does not pre-commit acceptance or merge prior to maintainer review.
3. **Fork & branch:** Fork `heishi1HUMANITY/bloodb` and create a `<type>/<kebab-slug>` branch from `main` (for example, `fix/wire-cursor-timeout`, `feat/agg-stage-fill`, `compat/bson-decimal128`, or `docs/migration-notes`). Do not use `release/v*`, which is reserved for maintainer release-preparation PRs. Direct pushes to `main` are disabled, and collaborator/push permissions are not granted for routine contributions.
4. **Verify locally:** Run the required checks and tests before opening your PR.
5. **Open a Pull Request:** Fill out [the PR template](.github/PULL_REQUEST_TEMPLATE.md) and link the related issue (`Closes #...`). All PRs require maintainer review and passing CI (`Quality V3 Zero-Gate, 6-Gate Verify & E2E`), and are integrated via **Squash Merge**.

### PR Titles, Commits & Changelog

- **Conventional Commit PR titles:** Because PRs land via **Squash Merge**, the **PR title** becomes the commit subject on `main` (`<type>(<scope>): <summary> (#<PR>)`) and drives automated release-note categorization in [`scripts/release_notes.py`](scripts/release_notes.py) (alongside GitHub PR labels, which take precedence when applied). Use a recognized type prefix so user-facing changes do not fall back to `Maintenance`:
  - `feat`: new features (`Features`, or `Compatibility` when `<scope>` contains `compat`, `wire`, or `mongo`)
  - `fix`: bug fixes (`Bug Fixes`, or `Compatibility` when `<scope>` contains `compat`, `wire`, or `mongo`)
  - `compat`: MongoDB Wire/BSON/MQL/driver compatibility (`Compatibility`)
  - `perf`: performance or memory improvements (`Performance`)
  - `security` (or `sec`): security hardening (`Security`)
  - `docs` (or `doc`): documentation updates (`Documentation`)
  - `refactor`, `test` (or `tests`), `ci`, `build`, `deps`, `style`, `chore`, `revert`: internal engineering & tooling (`Maintenance`)
- **Do not hand-edit `CHANGELOG.md` in routine PRs:** Leave [`CHANGELOG.md`](CHANGELOG.md) untouched in feature, fix, and docs PRs to avoid merge conflicts. Keep a Changelog sections are generated automatically from merged PRs during release preparation (see [`docs/release.md`](docs/release.md)), which enforces 100% PR coverage. For purely internal PRs with no user-facing release note, you may include a standalone `release-note:skip` line in the PR description.
- **Breaking changes require migration notes:** Any PR marked breaking (`!:` in the PR title, a `BREAKING CHANGE:` line in the PR body, or a `breaking` / `breaking-change` label) cannot use `release-note:skip` and must include non-placeholder migration guidance (`## Migration` section or `Migration: ...` line in the PR body, or a valid [`docs/migration.md`](docs/migration.md) `#<anchor>` link).

### Brand & Visual Asset Policy

- Any visual or UI contribution must preserve BlooDB's existing logo geometry and color system defined in [`assets/VI_GUIDELINES.md`](assets/VI_GUIDELINES.md) and [`assets/svg/`](assets/svg/).
- Do not introduce proprietary fonts, unlicensed icons, or third-party assets without an open, MIT-compatible license.
- Keep `assets/png/social-preview-1280x640.png` untouched unless explicitly requested in a visual-identity issue.

---

## Local Development Setup

### Prerequisites

- **Clang 16+**, **OpenSSL**, **Python 3.10+**, **Node.js 18.18+**, `curl`, and `tar`
- **Pinned Blood toolchain (`0.0.28`)** as declared in [`workspace.blood`](workspace.blood)

Install the pinned Blood toolchain using the repository's SHA-256-verified installer:

```bash
bash scripts/install_blood_ci.sh
export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"
blood --version
blood pkg fetch
```

> **Note on `package.lock`:** Keep [`package.lock`](package.lock) untouched unless you are intentionally updating the Blood toolchain or dependencies with prior maintainer approval. CI fails if `blood pkg fetch` modifies tracked files.

### Workspace Layout

BlooDB is organized as a multi-package Blood workspace alongside an npm distribution wrapper and verification scripts:

- [`packages/doc/`](packages/doc/) (`bloodb.doc`) — Document model, Extended JSON v2, BSON codec (`ObjectId`, `Binary`, IEEE 754-2008 BID `Decimal128`), and `DbError`
- [`packages/engine/`](packages/engine/) (`bloodb.engine`) — Core storage engine (`core/`), slotted-page Zstd pager / WAL / MVCC / backup / PITR (`storage/`), MQL filters/updates & 12-stage aggregation (`query/`), B-tree indexes (`index/`), BM25 & NSW vector search (`search/`), RBAC auth, `$jsonSchema`, change streams, cursors, and metrics
- [`packages/command/`](packages/command/) (`bloodb.command`) — RPC command router and `CommandHost` facade across read, write, DDL, transaction, auth, cursor, and admin operations
- [`packages/wire/`](packages/wire/) (`bloodb.wire`) — Concurrent MongoDB Wire Protocol (`OP_MSG` / `OP_QUERY`) reactor and handler
- [`app/bloodb/`](app/bloodb/) (`bloodb`) — Binary entrypoint (`main.blood`), HTTP/TLS 1.3 server & embedded Studio UI, CLI & REPL shell, RFC 3875 CGI mode, replica sync client, and integration/DST tests
- [`npm/`](npm/) — Zero-dependency `@bloodb/bloodb` Node.js wrapper (`start()`, `BloodbMemoryServer`, CLI shim) and SHA-256 release binary installer
- [`scripts/`](scripts/) — Pure-Blood build/verify scripts (`build.blood`, `verify.blood`), complexity/lint zero-gate (`bloodb_cc.py`), hermetic E2E suite (`e2e_review_suite.py`), release packaging, and MongoDB differential compatibility tests ([`scripts/mongo_compat/`](scripts/mongo_compat/))

---

## Code & Quality Invariants

All changes to BlooDB must uphold these invariants:

1. **Pure Safe Blood:** Zero `unsafe` blocks and zero raw C FFI. Declare all effects and permissions explicitly via `needs { ... }`, `fails { DbError }`, and `grants` / `deps` in [`workspace.blood`](workspace.blood) and package manifests.
2. **Fail-Closed Durability:**
   - Disk WAL writes use `std.os.SyncMode.Stable` (`fsync`). Failed syncs must roll back cleanly so retries never double-apply frames.
   - Storage headers and checksums (`BLOODB03` snapshots, `BPAG` Zstd slotted pages, `BW4L` WAL frames, `BlooDB-Backup-1` manifests, and `.idx` sidecars) must verify on read. Only a short torn EOF tail in `wal.log` truncates automatically; interior or full-frame corruption must fail closed unless explicitly repaired via `bloodb repair-wal`.
3. **Fail-Closed Security & Isolation:**
   - **CGI (`bloodb.cgi`):** Require an explicit, non-symlinked `BLOODB_DATA_DIR` outside webroot/script directories, refuse unauthenticated writes, refuse `setupAuth` over CGI, and coordinate concurrent CGI processes with POSIX `flock`.
   - **RBAC:** Enforce collection-scoped permissions uniformly across `/api`, `/api/stream`, `/changes`, `/db/{col}/{op}`, `getMore`, `killCursors`, `listCollections`, and `$lookup` foreign collections.
   - **MongoDB Wire (`--mongo-port`):** Accept validated database names (`[a-zA-Z0-9_-]{1,63}`), isolate `<db>.<col>` namespaces, reject malformed `$db`/namespaces (`73 InvalidNamespace`), and fail closed when auth is enabled (`13 UNAUTHORIZED`).
4. **Index Equivalence:** Secondary indexes (B-tree, unique, compound, sparse, partial, TTL, covered, BM25 text, NSW vector) must return the same results and ordering as `COLLSCAN` across mixed BSON types, missing vs. `null` fields, and multikey arrays.
5. **Quality V3 Zero-Gate:** Every production Blood function must stay within cyclomatic complexity `CC <= 20`, with `0` production lints and `0` dead or test-only production functions (enforced by [`scripts/bloodb_cc.py`](scripts/bloodb_cc.py)).
6. **Honest Positioning & Clean Tests:** Name new test files after the feature or subsystem they test rather than issue or PR numbers. When documenting BlooDB, describe it accurately as a fast standalone subprocess database (`~6.7 MB`), never as an in-process embedded library.

---

## Verification Commands

Run checks proportional to your change (CI runs all of these):

```bash
# Type-check and run Blood unit, regression, and DST suites
blood check --all-errors && blood test

# Quality V3 Zero-Gate (CC <= 20, 0 prod lints, 0 dead/test-only functions)
python3 scripts/bloodb_cc.py --zero-gate

# Python tooling & gate unit tests
python3 -m unittest discover -s scripts -p 'test_*.py'

# Full 6-gate build + verification (native, CGI, CLI, TLS 1.3, Mongo Wire, replication)
# (Or run `blood run scripts/build.blood` alone to build dist/bloodb and dist/bloodb.cgi)
blood run scripts/verify.blood

# Hermetic opaque-box E2E suite against built binary
python3 scripts/e2e_review_suite.py dist/bloodb

# npm wrapper tests (Node.js; uses built dist/bloodb)
node --test npm/test/bloodb.test.mjs
```

---

## Security & License

- **Security vulnerabilities:** Please report vulnerabilities privately via [GitHub Private Vulnerability Reporting](https://github.com/heishi1HUMANITY/bloodb/security/advisories/new) — see [`SECURITY.md`](SECURITY.md). Do not open public issues or PRs for unpatched security issues.
- **Changelog:** See [`CHANGELOG.md`](CHANGELOG.md) for release history.
- **License:** By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
