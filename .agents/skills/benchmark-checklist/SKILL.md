---
name: benchmark-checklist
description: >-
  Use this skill whenever running a benchmark, optimizing throughput/latency/RSS
  in BlooDB, evaluating P0/P1 scale bottlenecks (write contention, arena RSS
  retention, checkpoint O(N^2), IXSCAN, vector search), or reporting any
  performance number.
---

# Benchmark Checklist (BlooDB)

Vet every throughput, latency, disk-size, or memory (RSS) number with run evidence before trusting, reporting, or acting on it.

## Before You Measure

1. **Write the exact claim first** (e.g., *"50k-doc checkpoint drops from 24.8 s to <1.5 s at p50 with identical `BLOODB03`/`BPAG` output"*).
2. **Check host noise**: Run `nproc` and `uptime`. Build optimized binaries via `blood run scripts/build.blood` (`dist/bloodb`) and confirm freshness with `blood run .agents/skills/verify-bloodb/scripts/doctor.blood`.
3. **Match BlooDB durability & load-gen rules**:
   - Keep per-write WAL `fsync` (`std.os.SyncMode.Stable`) parity across before/after runs unless durability itself is the explicit variable under test.
   - Use GIL-free multi-process load generators (Python `multiprocessing.get_context("spawn")` + barrier sync + `TCP_NODELAY`) for concurrent HTTP/Wire/CGI sweeps so Python's GIL does not become the hidden limiter.

## The 7 Mandatory Questions

1. **Why not double? (Name the Limiter)**
   Profile in a separate non-reported run (`perf`, `/usr/bin/time -v`, `strace -c` for `fsync`/`flock` counts, `/proc/<pid>/status` `VmRSS`/`VmHWM`). Identify whether the ceiling is `fsync` latency, `Mutex<Engine>` contention, `c.to_owned()` cloning, `PoolTasks` 16-worker arena retention, single-core JSON/BSON parsing, or the load generator saturating first.
2. **Was both sides tuned identically?**
   Same compiler (`0.0.22`), release binary (`scripts/build.blood`), page cache warmth (cold restart vs warmed LRU), index presence, batch size, and dataset seed.
3. **Did it break physical limits? (Do the Arithmetic)**
   Check ops/s × syscalls against `fsync` IOPS, bytes/s against disk/loopback bandwidth, and speedup against Amdahl's law. Any result exceeding physical limits measured a no-op, cached response, error short-circuit, or skipped `fsync`.
4. **Did it error or silently degrade?**
   Count non-200 HTTP statuses, `ok: false` replies, `409 TX_CONFLICT` aborts, socket timeouts, and recall accuracy (e.g., Recall@10 for NSW vectors, exact hit count for EN/JA BM25). Fast rejections look like high throughput if errors aren't counted.
5. **Does it reproduce? (Interleaved Runs)**
   For before/after comparisons, run at least **5 interleaved pairs** (`A, B, A, B, ...`) and report **median and min–max range**. If the difference is smaller than run-to-run range, report *"no measurable difference"*.
6. **Does it matter at scale & end-to-end?**
   Check scaling knees where BlooDB has known non-linearities (`2.5k`, `10k`, and `50k` docs), and measure both **peak RSS during ingest** and **post-restart RSS**. Pair any micro-benchmark with the user-facing RPC/Wire/CGI path.
7. **Did the work actually happen inside the timer?**
   Verify post-run `stats` (`totalDocuments`, `lastLsn`), disk bytes (`snapshot.bdb`, `pages/`), or returned document payloads to prove writes persisted and queries decoded real rows inside the timed window.

## Reporting Format

- **Verdict**: `faster` | `slower` | `lower RSS` | `no measurable difference` | `inconclusive` (mark `inconclusive` whenever the limiter is unknown or Q4/Q7 were unchecked).
- **Headline Figure**: Metric + unit + median of $N$ runs + min–max range + primary limiter (e.g., *"50k checkpoint: 24.8 s → 1.12 s (median of 5 interleaved runs, range 1.09–1.16 s), now bound by Zstd page compression on 1 core"*).
- **Charts**: Only update [`scripts/gen_bench_charts.blood`](../../../scripts/gen_bench_charts.blood) and [`README.md`](../../../README.md) benchmark tables when explicitly requested and backed by full vetted runs.
