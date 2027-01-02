# BlooDB Release Maintainer Runbook

This runbook documents the end-to-end BlooDB release lifecycle: version management, measured provenance handling, changelog generation, release preparation, tagging, automated publication, website/WASM CI, periodic release health audits, and recovery procedures.

---

## 1. Single Source of Truth (SSOT) & `scripts/release.py`

`app/bloodb/package.blood` is the **Single Source of Truth (SSOT)** for the BlooDB product version. All version-bearing files in the repository are classified in [`scripts/release_manifest.json`](../scripts/release_manifest.json) into four categories:

| Category | Role | Mutated by `prepare`? | Mutated by `sync`? |
| --- | --- | --- | --- |
| `synchronized` | Runtime constant (`packages/doc/doc.blood`), npm manifest (`npm/package.json`), site metadata (`site/data/site_meta.json`), README badge/example, `docs/architecture.md` | Yes | `site_meta.json` only |
| `generated` | Rendered SVGs, `docs/benchmarks.md`, `docs/compatibility.md`, `site/data/*`, `site/assets/svg/*` | No | Yes |
| `measured` | Verified benchmark and compatibility JSON (`benchmarks/results/bench_compare.json`, `benchmarks/results/compat_coverage.json`) | **Never** | **Never** |
| `historical` | `CHANGELOG.md`, `docs/migration.md`, `SECURITY.md`, `npm/README.md`, runnable example manifests | **Never** | **Never** |

### Orchestrator Commands (`scripts/release.py`)

```bash
# Inspect SSOT version, manifest coverage, and parity/provenance status
python3 scripts/release.py [--json] status

# Validate strict SemVer ordering and batch-update synchronized files (never touches measured/historical)
python3 scripts/release.py prepare --bump patch|minor|major [--dry-run]
python3 scripts/release.py prepare --version X.Y.Z [--dry-run]

# Idempotently regenerate generated docs, SVGs, and site/ assets
python3 scripts/release.py sync

# Enforce manifest integrity, SemVer parity, and zero unmanaged product version literals
python3 scripts/release.py [--json] check [--strict-provenance]

# Run full release health & workflow security audit (offline by default; opt-in --online)
python3 scripts/release.py audit [--online] [--strict] [--repo owner/repo] [--json]
```

> **Note:** Never edit `package.lock` during a routine release bump. Only update `package.lock` when intentionally upgrading the pinned Blood toolchain or Blood package dependencies.

---

## 2. Compatibility & Benchmark Provenance Separation

BlooDB never fabricates or blindly bumps measured evidence during a version bump:

- **`benchmarks/results/bench_compare.json`** records the exact `provenance.bloodb_version` and commit SHA of the measured benchmark run. Product version bumps do not invalidate historical benchmark measurements; SVGs and docs dynamically display the measured provenance.
- **`benchmarks/results/compat_coverage.json`** records the exact `bloodb_version` and commit SHA of the live differential MongoDB compatibility run.
  - **Ordinary PR CI (`.github/workflows/ci.yml`):** runs `python3 scripts/verify_version_parity.py`, `python3 scripts/release.py check`, and `python3 scripts/mongo_compat/compat_coverage.py check` in **notice-only** mode so version-bump PRs can land cleanly before re-verification.
  - **Tag-driven Release Gate (`.github/workflows/release.yml`):** runs `python3 scripts/verify_version_parity.py --strict-provenance` in the `prepare` job **before** builds or publication. Releases fail closed until `compat_coverage.json` matches the release SSOT version.

### Refreshing Compatibility Provenance

After committing the version bump cleanly, re-run the live compatibility harness and update the scorecard:

```bash
# Full live differential verification against mongod + scorecard regeneration
.cache/mongo_compat/venv/bin/python scripts/mongo_compat/run_compat.py --target both --strict --update-scorecard

# Or re-render docs/SVGs directly from an already-updated scorecard
python3 scripts/mongo_compat/compat_coverage.py render --write
python3 scripts/release.py sync
```

Verify strict provenance passes before tagging:

```bash
python3 scripts/verify_version_parity.py --strict-provenance
python3 scripts/release.py check --strict-provenance
```

---

## 3. Release Notes & `CHANGELOG.md`

[`scripts/release_notes.py`](../scripts/release_notes.py) maintains Keep a Changelog sections in `CHANGELOG.md` and feeds GitHub Release notes directly from `CHANGELOG.md`:

```bash
# Generate a versioned section from merged PRs since the previous vX.Y.Z tag
python3 scripts/release_notes.py generate --version X.Y.Z --source gh --write

# Extract the exact Markdown body for a version (used by release.yml; fails closed if missing/empty)
python3 scripts/release_notes.py extract --version X.Y.Z --changelog CHANGELOG.md

# Enforce 100% PR coverage and breaking-change migration requirements
python3 scripts/release_notes.py check --version X.Y.Z --source gh --changelog CHANGELOG.md
```

### Coverage & Breaking-Change Policy

- **100% PR coverage:** Every merged PR since the previous release tag must either be referenced in the target `CHANGELOG.md` section or explicitly excluded with `release-note:skip` (either as a GitHub PR label or a standalone `release-note:skip` trailer line in the PR body).
- **Release preparation PRs:** Mark the release-prep PR itself with `release-note:skip` so `release_notes.py check` does not require the release-prep PR to list itself.
- **Breaking changes:** Any PR labeled `breaking` / `breaking-change` or containing a `BREAKING CHANGE:` footer must include concrete migration notes (a `Migration:` field, `## Migration` section, or a valid anchor link to `docs/migration.md#<anchor>`). Placeholder text (`TBD`, `TODO`, `N/A`, `none`) fails closed.

---

## 4. Release Preparation & Tagging

### Automated Workflows (Recommended)

1. **Prepare Release PR (`.github/workflows/release-prepare.yml`):**
   - Dispatch `release-prepare.yml` with the desired SemVer bump (`patch`, `minor`, `major`) or explicit version.
   - The workflow runs `scripts/release.py prepare`, `scripts/release.py sync`, and `scripts/release_notes.py generate`, then opens a same-repo `release/vX.Y.Z` preparation PR marked `release-note:skip`.
   - Review the generated `CHANGELOG.md` section, refresh `benchmarks/results/compat_coverage.json` if needed, verify all CI checks pass, and **Squash Merge** the PR into `main`.
2. **Automatic Release Tagging (`.github/workflows/release-tag.yml`):**
   - Merging a same-repo `release/vX.Y.Z` PR into `main` triggers `.github/workflows/release-tag.yml` **automatically** (`on: pull_request: types: [closed]` on `main`). Do **not** manually dispatch `release-tag.yml` or create a second local tag as part of the routine post-merge flow.
   - `release-tag.yml` validates strict version parity & `--strict-provenance`, `scripts/build_site.py check`, and `scripts/release_notes.py check` on the merged commit, then idempotently creates and pushes the annotated tag `vX.Y.Z`.
   - **Token & downstream `release.yml` triggering:** `release-tag.yml` pushes with `${{ secrets.RELEASE_TAG_TOKEN || github.token }}`:
     - When the `RELEASE_TAG_TOKEN` repository secret is configured, pushing `vX.Y.Z` automatically triggers `.github/workflows/release.yml` (`on: push: tags: ['v*']`).
     - When `RELEASE_TAG_TOKEN` is **not** configured, `release-tag.yml` falls back to the default `GITHUB_TOKEN`, and GitHub Actions suppresses downstream `push: tags: ['v*']` workflows. If publication did not start automatically, verify the tag exists on `origin` and manually dispatch `release.yml` on that tag:
       ```bash
       git ls-remote --tags origin refs/tags/vX.Y.Z
       gh workflow run release.yml --ref "refs/tags/vX.Y.Z" -f "tag=vX.Y.Z"
       ```
   - **Recovery / fallback dispatch:** `workflow_dispatch` on `release-tag.yml` (targeting `main`) is strictly for recovery/fallback when the automatic post-merge run did not execute or after fixing a failed tagging check.

### Manual Local Fallback

Only use local tagging when automated preparation/tagging workflows are unavailable or did not run (never as a routine post-merge step):

```bash
# 1. Create a release branch from up-to-date main
git checkout -b release/vX.Y.Z

# 2. Bump synchronized version files, regenerate artifacts, and draft CHANGELOG.md
python3 scripts/release.py prepare --version X.Y.Z
python3 scripts/release.py sync
python3 scripts/release_notes.py generate --version X.Y.Z --source gh --write

# 3. Refresh compat provenance if needed, then verify locally
python3 scripts/release.py check --strict-provenance
python3 scripts/build_site.py check
python3 scripts/release.py audit
python3 -m unittest discover -s scripts -p 'test_*.py' -v

# 4. Open a PR (label with `release-note:skip`), wait for green CI, and Squash Merge to main

# 5. Tag the merged main commit ONLY if automated tagging (release-tag.yml) is unavailable or did not run
#    (verify the tag does not already exist on origin first; requires explicit maintainer approval)
git checkout main && git pull --ff-only
git ls-remote --tags origin refs/tags/vX.Y.Z
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push origin vX.Y.Z
```

---

## 5. Automated Tag-Driven Publication (`.github/workflows/release.yml`)

Pushing tag `vX.Y.Z` executes a strict 7-stage pipeline:

```text
prepare -> build (3 platforms) -> assemble -> verify-release (3 platforms) -> publish -> publish-npm (OIDC) -> verify-npm (3 platforms)
```

1. **`prepare`:** Validates static version parity + `--strict-provenance`, verifies `vX.Y.Z` matches `app/bloodb/package.blood` and `HEAD` commit (rejecting prereleases), and enforces `release_notes.py extract` + `release_notes.py check` (100% PR coverage and breaking-change migration docs).
2. **`build` (`linux-x64`, `linux-arm64`, `darwin-arm64`):** Installs the pinned Blood toolchain (`scripts/install_blood_ci.sh`), runs `blood run scripts/verify.blood` and `doctor.blood`, checks Linux GLIBC symbol ceiling (`<= GLIBC_2.36`), packages portable tarballs via `scripts/package_release.py`, and runs the npm + Mongoose E2E suite against the packaged tarball.
3. **`assemble`:** Downloads all 3 platform tarballs, generates unified `SHA256SUMS.txt` (`package_release.py --aggregate-dir`), and validates archive structure and ELF/Mach-O headers via `verify_release.py verify-assets`.
4. **`verify-release` (`linux-x64`, `linux-arm64`, `darwin-arm64`):** Verifies `SHA256SUMS.txt` natively (`sha256sum -c` / `shasum -a 256 -c`), extracts the binary with **zero Blood toolchain installed**, verifies `--version`, and runs `node --test npm/test/bloodb.test.mjs`.
5. **`publish`:** Extracts release notes from `CHANGELOG.md`, creates (or immutably syncs missing assets to) the GitHub Release via `verify_release.py publish-release` (never overwrites existing published assets), and verifies live GitHub Release CDN download URLs against `SHA256SUMS.txt`.
6. **`publish-npm`:** Runs **only after `publish` succeeds**. Uses **npm Trusted Publishing (OIDC)** with `permissions: id-token: write` and **zero `NPM_TOKEN` secrets** (requires `npm >= 11.5.1`). Re-verifies tag-to-commit parity and executes `verify_release.py publish-npm`.
7. **`verify-npm` (`linux-x64`, `linux-arm64`, `darwin-arm64`):** Runs `verify_release.py verify-npm` with propagation retries to confirm `npm install -D @bloodb/bloodb`, `gitHead == tag_commit` parity, binary execution, and `/health` across all 3 platforms with zero Blood toolchain.

---

## 6. Website/WASM CI & Periodic Release Health Audit

### Website & WASM Playground CI (`.github/workflows/site.yml`)

- **`site-smoke`:** Verifies `scripts/build_site.py check`, runs site/WASM unit tests (`test_build_site.py`, `test_wasm_spike.py`, `test_site_smoke.py`), and runs HTTP static site fallback smoke tests (`scripts/site_smoke.py`).
- **`wasm-build-smoke`:** Builds `site/wasm/bloodb.wasm` (`scripts/build_site.py sync --build-wasm --opt z`, enforcing the `<= 5 MiB` gate), verifies live WASM playground presets (`site_smoke.py --require-wasm`), and runs `wasm/harness/run_wasm_parity.mjs`.

### GitHub Pages Website Deployment (`.github/workflows/pages.yml`)

- **Prerequisite repository setting:** Enable **Settings -> Pages -> Build and deployment -> Source: GitHub Actions**.
- **Release-aligned automatic deployment (`workflow_run`):** Triggers automatically when `.github/workflows/release.yml` completes with `success` on the latest strict `vX.Y.Z` release tag commit (skipping non-tag `main` dispatches and older tag reruns to prevent silent rollbacks), checking out that exact published tag commit only after GitHub Release tarballs and npm `@bloodb/bloodb` are live while running under `refs/heads/main` OIDC claims for the `github-pages` environment.
- **Decoupled manual deployment (`workflow_dispatch` on `main`):** Supports deploying `main` (default `ref: ""`) or any published `vX.Y.Z` tag independently of binary releases, with `include_wasm: true` (default Plan A live in-browser WASM Playground) or `include_wasm: false` (Plan C static interactive fallback mode).

### Periodic Release Health Audit (`.github/workflows/release-audit.yml`)

- Runs weekly (`cron: '0 6 * * 1'`, Mondays 06:00 UTC) and on manual `workflow_dispatch` (`online` defaults to `true`, `strict` defaults to `false`).
- Runs with least-privilege `permissions: contents: read` and executes `python3 scripts/release.py audit --online --json` (plus `--strict` if requested), writing a Markdown summary table to `$GITHUB_STEP_SUMMARY`.
- **Offline checks (always run):**
  - SSOT version parity & unmanaged product version scan
  - Provenance freshness (`compat_coverage.json` and `bench_compare.json` vs SSOT; warning by default, failure under `--strict`)
  - `CHANGELOG.md` integrity (`extract_version_notes` succeeds and is non-empty)
  - Static site sync integrity (`scripts/build_site.py check`)
  - GitHub Actions workflow security hygiene (40-hex SHA-pinned `uses:`, explicit `permissions:`, `release.yml` OIDC policy with `id-token: write` and no `NPM_TOKEN`)
- **Online checks (`--online`):**
  - Latest SemVer `vX.Y.Z` git tag parity with SSOT
  - Published GitHub Release status & presence of `SHA256SUMS.txt` + all 3 platform tarballs (`linux-x64`, `linux-arm64`, `darwin-arm64`)
  - npm registry `@bloodb/bloodb@latest` parity with SSOT

---

## 7. Troubleshooting & Recovery

### Immutable GitHub Release Re-runs
- `verify_release.py publish-release` is intentionally **immutable**: if a release already exists, it uploads only missing assets and refuses to overwrite already-published assets whose SHA-256 differs.
- **If a job failed partway through uploading assets** (e.g., transient network error before `publish-npm`): safely re-run failed jobs in GitHub Actions; `publish-release` will upload only missing assets and proceed to `publish-npm`.
- **If a published release contains a bad binary or wrong commit:** Never delete or move a published `vX.Y.Z` tag. Cut a new patch release (`vX.Y.(Z+1)`) with the fix.

### npm Trusted Publishing (OIDC) Failures
- `publish-npm` does **not** use `NPM_TOKEN`. If npm returns `E403` / `E404` / OIDC authentication errors:
  1. Confirm on `npmjs.com` under `@bloodb/bloodb` -> **Settings -> Trusted Publisher** that GitHub Actions is linked to repository `heishi1HUMANITY/bloodb` and workflow filename `release.yml` (exact match, no leading path).
  2. Confirm the `publish-npm` job retains `permissions: id-token: write` and `npm --version` is `>= 11.5.1`.
  3. Confirm no stale `NPM_TOKEN` or `.npmrc` auth override was introduced.
  4. If the version was already published to npm on a previous attempt with the same `gitHead`, `verify_release.py publish-npm` detects idempotent completion; if `gitHead` differs, cut a new patch version.

### Stale Compatibility Provenance (`--strict-provenance` Failure)
- `release.yml` fails in `prepare` when `benchmarks/results/compat_coverage.json` still reports an older `bloodb_version`.
- Refresh on a clean commit after the version bump:
  ```bash
  .cache/mongo_compat/venv/bin/python scripts/mongo_compat/run_compat.py --target both --strict --update-scorecard
  python3 scripts/release.py sync
  python3 scripts/verify_version_parity.py --strict-provenance
  ```
- Commit and merge the updated scorecard and synced site/docs assets before tagging.

### Uncovered PRs or Missing Breaking Migration Notes (`release_notes.py check` Failure)
- **Uncovered PR:** Either add a bullet referencing `(#<num>)` to the target version section in `CHANGELOG.md` (or re-run `scripts/release_notes.py generate --version X.Y.Z --source gh --write`), or if the PR is release-prep / non-user-facing, add the `release-note:skip` label on GitHub (or `release-note:skip` trailer in the PR body).
- **Missing migration notes on a breaking PR:** Add a concrete `## Migration` section or `Migration: ...` line to the PR description (or add an upgrade section in `docs/migration.md` and link `docs/migration.md#<anchor>` from the PR description), then re-run `scripts/release_notes.py check --version X.Y.Z --source gh`.
