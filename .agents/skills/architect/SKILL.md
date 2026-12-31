---
name: architect
description: >-
  Use this skill before writing code for non-trivial features, refactors,
  storage/protocol format changes, or concurrency optimizations in BlooDB where
  jumping straight to code could lock in the wrong data shape, ownership model,
  or module boundary.
---

# Architect (BlooDB)

Trace every subsystem a change touches and compare **two distinct concrete shapes** (types, Blood signatures, ownership/cloning cost, and concurrency boundaries) before writing implementation logic.

## Steps

### 1. Map the Touched Boundaries
Before proposing types, check every boundary the change crosses:
- **Capabilities & Errors**: Which `needs { std.sys.Fs, std.sys.Net, std.sys.Clock, std.sys.Random, ... }` and `fails { DbError }` propagate to callers or [`workspace.blood`](../../../workspace.blood) / [`app/bloodb/package.blood`](../../../app/bloodb/package.blood) `grants`?
- **State & Concurrency**: What is protected by `Mutex<bloodb.command.CommandHost>` vs POSIX `flock` (CLI/CGI)? Does the path run on the 16-worker `http.WorkerPool` cap (see `app/bloodb/server.blood`) where cross-thread arena allocations persist?
- **On-Disk & Wire Contracts**: Does it touch `BLOODB03` (`snapshot.bdb`), `BPAG` (`pages/*.pages`), `BW4L` (`wal.log` / `wal_archive/*.wal`), `.idx` sidecars, `auth.bdb`, Extended JSON, or MongoDB `OP_MSG`/`OP_QUERY` BSON?

### 2. Sketch Two Competing Shapes
Write down two genuinely different designs (not a strawman plus your favorite) in concrete Blood syntax (`struct`, `enum`, function signatures, ownership/views):

- **Shape A** and **Shape B**, showing:
  - Core types and state ownership (who owns the `Vec`/`Map`/`DocValue`, and who only borrows a view).
  - Boundary validation vs internal pure functions.
  - Hot-path allocation profile (explicitly flag any whole-collection `.to_owned()` / `.clone()` or `O(N²)` scan).
  - Compatibility/migration impact on existing snapshots, WAL replay, PITR, and replication.

### 3. Pick the Winner on Four Criteria
Choose the shape where:
1. **Single Owner**: Each piece of mutable state has one authoritative owner and zero shadow copies that can drift.
2. **Separation Before Serialization**: Shared mutable state and defensive full-collection clones are eliminated structurally before reaching for locks.
3. **Illegal States Unrepresentable**: Domain states are encoded in Blood `enum` variants rather than boolean flags or sentinel strings; external data is parsed once at the boundary.
4. **Minimal Caller Load**: Callers pass the narrowest input and know the fewest internals.

### 4. Settle Empirical Forks by Running Code
- If a choice hinges on Blood `0.0.28` borrow/capability rules, arena memory behavior, or algorithmic throughput, run a minimal prototype or micro-probe first rather than guessing.
- Ask the user for clarification strictly for genuine user-facing contract, CLI/API ergonomics, or durability/compatibility tradeoffs.

### 5. Stay in the Loop During Implementation
- Sequence implementation into small verifiable units (`blood check --all-errors && blood test` green at each boundary).
- Migrate all internal callers and delete superseded helpers in the same change—do not leave dead compatibility shims behind.
