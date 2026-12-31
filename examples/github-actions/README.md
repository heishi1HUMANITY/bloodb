# GitHub Actions + `@bloodb/bloodb` Example

Self-contained runnable consumer fixture and copy-pasteable GitHub Actions workflow demonstrating Node.js integration tests backed by `@bloodb/bloodb` with **zero Docker containers** and **zero `services:` blocks**.

## Highlights

- Least-privilege token scope: `permissions: contents: read` with SHA-pinned GitHub Actions
- Fast startup in-memory via `@bloodb/bloodb` (no `mongodb` service container or `mongod` binary cache needed)
- Works out of the box on `ubuntu-24.04` (glibc >= 2.36) and `macos-15` (Apple Silicon `darwin-arm64`)
- Includes a runnable `node --test` fixture ([`package.json`](package.json), [`package-lock.json`](package-lock.json), [`index.test.mjs`](index.test.mjs)) verified by `scripts/verify_examples.py`

## Usage

Copy [`ci.yml`](ci.yml) to `.github/workflows/ci.yml` in your repository, or run the included smoke fixture locally:

```bash
npm ci
npm test
```
