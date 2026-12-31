---
name: blast-radius
description: >-
  Use this skill when the user asks for the blast radius of a change ("what
  could this break", "is this diff safe"), or before landing a subtle change to
  BlooDB storage, WAL, indexing, query planning, MVCC, RBAC, CGI, or Wire paths.
---

# Blast Radius

Find what a change can break beyond what `rg` shows, identify the **single core fact** its safety depends on, and prove that fact by running real code.

## The Certainty Ladder

A prose argument sounds convincing whether it is true or false. Push the core safety fact as far down this ladder as possible (target **Level 4 or 5**) and state explicitly which level you reached:

1. **Asserted** — Worthless alone.
2. **Cited `file:line`** — Located the code path, including Blood stdlib / `.blood/pkgs/` dependencies.
3. **Traced failure path** — Walked the exact state transitions showing the bad state seems unreachable.
4. **Executed targeted test/probe** — Ran `blood test` or a script calling the real code that fails loudly if the assumption is false.
5. **Reproduced on the live binary** — Proved via `dist/bloodb` / `dist/bloodb.cgi` across process boundaries, restarts, or sockets.

## Steps

1. **Read the Real Diff**: Inspect every added, modified, and deleted symbol—and what changed implicitly (lock duration, allocation lifetime, error code, sort tie-breaker, LSN advancement).
2. **Name the One Safety Fact**: Pinpoint the 1–2 invariants that clear the scariest failure modes if true (e.g., *"Every index mutation under `TxOp` replays identically during `restore_pitr` and `/repl/wal` sync"*).
3. **Check Where `rg` Stops (BlooDB Coupling Checklist)**:
   - **On-Disk & Recovery**: Does an older `BLOODB03` snapshot, `BPAG` page, `.idx` sidecar, or `BW4L` archive segment still decode cleanly? Does a short torn WAL tail recover while interior corruption still fails closed?
   - **Index vs `COLLSCAN` Parity**: Do sparse, partial, compound, multikey, and covered indexes still match `COLLSCAN` on `null`, missing fields, empty arrays, and mixed BSON types?
   - **Cross-Process MVCC & DDL**: What happens to an in-flight CLI/CGI transaction if a `checkpoint` or `dropCollection` lands mid-transaction?
   - **RBAC Leak Paths**: Do `/api/stream`, `/changes` SSE, `getMore`, `killCursors`, `listCollections`, and `$lookup` `from` enforce the exact same collection scope as `/api`?
   - **Wire & Replication**: Does `wire_mongo.blood` / `wire_reactor.blood` preserve arbitrary validated `$db` names (`[a-zA-Z0-9_-]{1,63}`), `<db>.<col>` namespace isolation, `73 InvalidNamespace` rejection, concurrent Wire connections (`DEFAULT_MAX_WIRE_CONNS = 128`), and auth fail-closed rules? Do `packages/engine/storage/repl_wal.blood` and `app/bloodb/repl_client.blood` verify frame SHA-256 and `dbId` without wedging on rejected frames?
4. **Prove the Safety Fact**: Execute the smallest test or isolated binary repro (following [`verify-bloodb`](../verify-bloodb/SKILL.md) cleanup rules) and capture the exact command and output.
5. **Optional Parallel Check**: For wide cross-module diffs, run a read-only parallel audit (e.g., via a read-only subagent or parallel search pass) to check downstream callers while you run the live proof.

## Output Format

- **What Changed**: Including non-obvious behavioral shifts.
- **Core Safety Fact & Proof Level (1–5)**: The invariant, the exact command run, and its output (or `UNPROVEN` if it could not be executed).
- **Confirmed Risks**: `file:line`, failure mechanism, likelihood/severity, and reproduction output.
- **Cleared Paths**: Subsystems checked and why they are unaffected (with `file:line` or test evidence).
- **Regression Guard**: The cheapest `blood test` or `e2e_review_suite.py --filter` check to keep it safe.
