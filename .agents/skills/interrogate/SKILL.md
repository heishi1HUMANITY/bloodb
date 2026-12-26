---
name: interrogate
description: >-
  Use this skill when the user asks for an adversarial review ("interrogate",
  "tear this apart", "stress test this diff/design", "find blind spots"), where
  independent adversary subagents try to break a BlooDB change or design and
  only findings proven by an executable run survive.
---

# Interrogate (Adversarial Proof Review)

Spawn independent adversary subagents to break a diff or design. **A finding survives only when an executed command proves it.** Report verified findings; do not silently apply fixes unless asked.

## 1. Frame the Scope & Intent

- Determine the scope: what the user named, or `git diff` / branch diff against `main`.
- Restate the exact behavioral intent in plain language from the user's request, commit history, and `AGENTS.md` invariants. If intent is ambiguous, clarify via `ask_question` first.
- Ensure fresh binaries exist once up front (`blood run .agents/skills/verify-bloodb/scripts/doctor.blood -- --build`) so adversaries can hammer `dist/bloodb` and `dist/bloodb.cgi` immediately without racing on builds.

## 2. Fan Out Adversaries (`invoke_subagent`)

In Antigravity, all subagents run with `Workspace: "inherit"` and `Model: "inherit"`, sharing the repository working tree. To prevent concurrent file collisions:

- **Adversaries MUST NOT edit or create files inside the repository tree or run `blood build`.**
- Each adversary (`TypeName: "self"`, `Model: "inherit"`, `Workspace: "inherit"`) creates its own isolated scratch directory (`mktemp -d /tmp/interrogate_advN_XXXXXX`), drives `./dist/bloodb` / `./dist/bloodb.cgi` on ephemeral loopback ports, and leaves repro scripts in `<Artifact Directory Path>/scratch/interrogate-advN/` so the coordinator can rerun them.

Launch 2–3 adversaries in parallel via a single `invoke_subagent` call, assigning distinct attack surfaces suited to the diff, for example:
- **Adversary 1 — Storage, Crash & Concurrency**: Torn/corrupt `BW4L` frames, `BLOODB03`/`BPAG` corruption, `flock`/CGI races, Snapshot Isolation write skew, DDL vs active tx conflicts, PITR/backup edge cases.
- **Adversary 2 — Query, BSON/Wire & Index Differential**: Index vs `COLLSCAN` mismatches (`null`, missing, empty arrays, multikey negation, mixed types, Decimal128 BID), resource/depth bombs, malformed BSON/Wire packets.
- **Adversary 3 — Auth, RBAC & Isolation Boundaries**: Pre-auth DoS, collection-scope bypass via `$lookup` / cursors / SSE / NDJSON / CGI env vars, Wire auth fail-closed behavior, replica read-only guard.

Give every adversary the scope, the restated intent, and this brief:

> Break this change or design. Do NOT edit any repository files or run `blood build`; put all scratch DBs in `mktemp -d` and save standalone repro scripts under `<Artifact Directory Path>/scratch/<your-role>/`, cleaning up any server PIDs you start. Every finding MUST include: (1) title & `file:line`, (2) exact standalone repro command, (3) actual output printed, and (4) output required by the intent/contract. Omit style opinions, hypothetical future risks, and anything you did not run. Zero findings is a valid result.

## 3. Coordinator Re-Verification

When adversaries report back:
1. Rerun each candidate finding's exact repro command yourself.
2. **Keep** a finding only if the rerun reproduces the failure AND violates the stated intent or `AGENTS.md` invariants.
3. **Drop** unverified claims, duplicates (merge shared root causes), and non-bugs, counting how many were dropped and why.

## 4. Output Format

- **Intent**: Restated contract under test.
- **Verified Findings**: For each surviving bug—`file:line`, repro command, actual vs expected output, and root cause. State `"No verified findings"` if none survive.
- **Dropped Claims**: Count per adversary and why each was dropped (could not reproduce, working as designed, out of scope).
