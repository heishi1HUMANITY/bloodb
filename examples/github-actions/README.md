# GitHub Actions + `@bloodb/bloodb` Example

Copy-pasteable GitHub Actions workflow demonstrating Node.js integration tests backed by `@bloodb/bloodb` with **zero Docker containers** and **zero `services:` blocks**.

## Highlights

- Least-privilege token scope: `permissions: contents: read`
- Fast startup in-memory via `@bloodb/bloodb` (no `mongodb` service container or `mongod` binary cache needed)
- Works out of the box on `ubuntu-24.04` (glibc >= 2.36) and `macos-15` (Apple Silicon `darwin-arm64`)

## Usage

Copy [`ci.yml`](ci.yml) to `.github/workflows/ci.yml` in your repository.
