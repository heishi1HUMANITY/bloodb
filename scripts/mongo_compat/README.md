# BlooDB MongoDB Wire Compatibility & Benchmark Harness

This directory contains the symmetric MongoDB Wire compatibility test harness and lifecycle/throughput benchmark suite comparing `dist/bloodb` against an unmodified standalone `mongod` (`mongodb-memory-server`).

## Setup

Install Node dependencies (`mongodb`, `mongoose`, `mongodb-memory-server`), create the isolated Python venv at `.cache/mongo_compat/venv` with `pymongo`, and cache the `mongod` binary under `.cache/mongo_compat/mongoms`:

```bash
bash scripts/mongo_compat/setup.sh
```

> All downloads, venvs, and generated reports live under `.cache/mongo_compat/` (ignored by git) so `scripts/` stays clean for `unittest discover`.

## Running Compatibility Diffs

Run all three symmetric suites (`pymongo`, `node_driver`, `mongoose_app`) against both `mongodb-memory-server` and `dist/bloodb`:

```bash
python3 scripts/mongo_compat/run_compat.py --target both
```

Options:
- `--target both|real|bloodb`
- `--suites pymongo,node_driver,mongoose_app`
- `--bloodb-bin dist/bloodb`
- `--timeout-ms 2500`
- `--out-dir .cache/mongo_compat/reports`
- `--strict` (exit non-zero on any diff)

Outputs:
- `.cache/mongo_compat/reports/compat_report.json`
- `.cache/mongo_compat/reports/compat_diff.md`

## Running Interleaved Benchmarks

Run 5 interleaved pairs for Startup+Ping+Teardown (Bench 1), Full Lifecycle + 135-op `OP_MSG` CRUD Workload (Bench 2), Mongoose App Suite baseline (Bench 3), plus a separate `strace -c` profiler pass:

```bash
.cache/mongo_compat/venv/bin/python scripts/mongo_compat/bench_compare.py
```

Outputs:
- `.cache/mongo_compat/reports/bench_report.json`
- `.cache/mongo_compat/reports/bench_summary.md`

## Offline Unit Tests

```bash
python3 -m unittest discover -s scripts -p 'test_*.py' -v
```
