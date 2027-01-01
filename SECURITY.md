# Security Policy

## Supported Versions

| Version | Supported | Notes |
| :--- | :--- | :--- |
| `0.3.x` | Yes | Current release series (test & local development) |
| `< 0.3.0` | No | Upgrade to the latest `0.3.x` release |

---

## Non-Production & Unaudited Cryptography Notice

**BlooDB `0.3.x` is NOT recommended for production deployments.**

- **Pre-alpha toolchain & unaudited cryptography:** BlooDB is written in Blood (`0.0.30`), which is itself pre-alpha. Blood's `tls` and `std.crypto` packages have **not** undergone an independent security audit. On untrusted networks, terminate TLS in front of BlooDB using a battle-tested reverse proxy (such as Caddy, nginx, or HAProxy).
- **Filesystem permissions:** Always keep persistent `--data` directories restricted (`chmod 700`) and owned by the dedicated OS user running `bloodb`.
- **Isolation semantics:** Multi-document transactions implement Optimistic Snapshot Isolation with scan/DDL conflict detection, not full Serializable Snapshot Isolation (SSI) for range phantoms.

---

## Reporting a Vulnerability

**Do not open a public GitHub Issue, Discussion, or Pull Request for an unpatched security vulnerability.**

Please report security issues privately through GitHub's **Private Vulnerability Reporting** form:

- **Report URL:** <https://github.com/heishi1HUMANITY/bloodb/security/advisories/new>

To help triage your report quickly, please include:

1. **Affected mode / component:** HTTP/TLS server, Studio UI, MongoDB Wire gateway (`--mongo-port`), RFC 3875 CGI (`bloodb.cgi`), CLI/Backup/PITR, or the `@bloodb/bloodb` npm installer.
2. **Version & environment:** BlooDB version (`bloodb --version`), OS/architecture, and install method.
3. **Minimal reproduction steps or proof-of-concept:** Commands, HTTP/Wire payloads, or configuration needed to trigger the issue.
4. **Impact assessment:** What security boundary is bypassed or what data/availability impact occurs.

---

## In-Scope Security Boundaries

We treat violations of BlooDB's documented fail-closed boundaries as security issues:

- **CGI Isolation (`bloodb.cgi` / `GATEWAY_INTERFACE`):**
  - Mandatory `BLOODB_DATA_DIR` rejecting missing paths, root `/`, and any path whose resolved target or unfollowed prefix (including symlinks residing inside webroot or script directories) overlaps forbidden webroots, while allowing OS ancestor symlinks outside forbidden webroots (e.g., `/tmp` → `/private/tmp`).
  - Refusal of unauthenticated writes and refusal of `setupAuth` over CGI (auth initialization is CLI-only).
  - Exclusive POSIX `flock` coordination and `.htaccess` directory protection.
- **RBAC & Authentication:**
  - Uniform enforcement of collection-scoped roles across `/api`, `/api/stream`, `/changes`, `/db/{col}/{op}`, `getMore`, `killCursors`, `listCollections`, and `$lookup` foreign collections.
  - Argon2id password hashing, HMAC-SHA256 generation-invalidated session tokens (`ttlMs` capped at 30 days), per-user API key rotation/revocation, and login rate limiting (`429 RATE_LIMITED`).
- **MongoDB Wire Gateway (`--mongo-port`):**
  - Fail-closed refusal (`13 UNAUTHORIZED`) for Wire commands whenever auth (`auth.bdb` / `--api-key`) is enabled.
  - Strict database name validation (`[a-zA-Z0-9_-]{1,63}`), `<db>.<col>` namespace isolation, and rejection of malformed namespaces (`73 InvalidNamespace`).
- **npm Package Binary Installer ([`npm/lib/binary.cjs`](npm/lib/binary.cjs)):**
  - HTTPS-only release downloads (refusing HTTPS-to-HTTP downgrade redirects and non-loopback HTTP unless explicitly overridden).
  - `SHA256SUMS.txt` digest verification prior to extraction.
  - Tarball inspection and extraction limits enforcing a single regular `bloodb` binary entry (`<= 64 MiB` compressed tarball and uncompressed binary) to block path-traversal and tar-bomb payloads.
- **Storage, Backup & PITR Integrity:**
  - Fail-closed verification of headers and SHA-256 checksums across `BLOODB03` snapshots, `BPAG` slotted pages, `BW4L` WAL frames, `BlooDB-Backup-1` manifests, and `.idx` sidecars.
  - OS-level symlink/`..` resolution and exclusive `flock` destination locking during online hot backups and Point-in-Time Recovery.
  - Fail-closed backup/PITR root confinement (`--backup-dir` / `BLOODB_BACKUP_DIR`, `403 Forbidden` when unset or escaping canonical root / CGI webroots) and root-only `auth.bdb` inclusion (`authIncluded` reporting) across HTTP and CGI modes.

---

## Coordinated Disclosure & Expectations

BlooDB is maintained as an open-source project on a best-effort basis and does not operate a paid bug-bounty program. When a private advisory is submitted:

- **Acknowledgment:** We aim to acknowledge receipt within **3–5 business days**.
- **Triage & Fix:** We will reproduce and assess the report, develop and test a fix privately inside the GitHub security advisory workspace, and coordinate a patched release.
- **Disclosure:** Once a release containing the fix is published (or if an issue is confirmed out-of-scope), we will publish the advisory and credit reporters who wish to be named.
