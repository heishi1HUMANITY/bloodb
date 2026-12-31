# BlooDB `v0.3.1` vs `mongodb-memory-server` Benchmarks

Generated deterministically from [`benchmarks/results/bench_compare.json`](../benchmarks/results/bench_compare.json) via [`scripts/render_benchmarks.py`](../scripts/render_benchmarks.py).

> **Non-Production Scope Notice:** BlooDB `v0.3` is test-ready and **not recommended for production deployments yet** (benchmark measured on Blood `0.0.27`; Blood is pre-alpha and its `tls`/crypto packages are unaudited). See the [Non-Production Notice](../README.md#non-production-notice) for details.

## Environment & Provenance

| Field | Value |
| :--- | :--- |
| **BlooDB Version & Commit** | `v0.3.1` (`f0b396f99675e6df160244ee0c59f7062840fb87`) |
| **Blood Toolchain** | `Blood 0.0.27` |
| **Target MongoDB** | `mongodb-memory-server` (`mongod 8.3.16`) |
| **Hardware** | `4 vCPUs` · `INTEL(R) XEON(R) PLATINUM 8581C CPU @ 2.10GHz` |
| **OS & Kernel** | `Ubuntu 24.04` · Linux `6.18.65` (loopback `127.0.0.1`) |
| **Build Mode** | host-native (dist/bloodb) for Bench 1-3; npm release tarball ships portable BLOOD_CPU=generic (dist/bloodb.cgi) |
| **Durability (`bloodb_memory`)** | `--in-memory (std.sys.MemFs, 0 host disk files, 0 sync calls)` |
| **Durability (`bloodb_disk`)** | `disk (SyncMode.Stable per-append WAL fsync)` |
| **Durability (`mongoms_default`)** | `WiredTiger {w:1, j:false}` |
| **Durability (`mongoms_j_true`)** | `WiredTiger with {w:1, j:true} write concern requested on CRUD writes (drop uses default write concern; strace profiled on bloodb only)` |
| **Interleaved Sample Size** | `5` interleaved triplets / quadruplets |
| **Measured Date** | `2026-12-30` |

## Visual Overview

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/svg/bench-lifecycle-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="../assets/svg/bench-lifecycle-light.svg">
    <img alt="BlooDB v0.3.1 vs mongodb-memory-server (mongod 8.3.16) Test Suite Speed: Startup + Ping + Stop 4.5 ms in-memory (116.3×) and 50.1 ms disk (10.4×) vs 519.4 ms mongod; 140-op Wire CRUD 44.7 ms in-memory (16.3×) vs 729.2 ms mongod j:false; Mongoose v9 suite 102.2 ms in-memory (7.0×) vs 719.2 ms mongod" src="../assets/svg/bench-lifecycle-light.svg" width="840">
  </picture>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/svg/bench-footprint-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="../assets/svg/bench-footprint-light.svg">
    <img alt="BlooDB v0.3.1 vs mongodb-memory-server (mongod 8.3.16) Memory and Distribution Footprint: Peak RSS 7.3 MiB vs 185.5 MiB (~25× less); binary 6.5 MiB vs 161.4 MiB (~25× smaller); npm 66.7 KiB (0 deps) vs 13.9 MiB (~213× smaller)" src="../assets/svg/bench-footprint-light.svg" width="840">
  </picture>
</p>

## Bench 1: Startup + Ping + Teardown (5 interleaved triplets)

| Target | Startup | Subprocess Startup | Ping | Teardown | Total (internal start/stop) | Subprocess Wall Total | Speedup vs `mongoms` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `mongodb-memory-server` (`mongod 8.3.16`) | 355.36 ms *(min–max 320.11–372.94 ms)* | 521.80 ms *(min–max 479.57–560.64 ms)* | 0.74 ms *(min–max 0.69–9.94 ms)* | 163.26 ms *(min–max 158.51–171.64 ms)* | 519.37 ms *(min–max 479.34–542.10 ms)* | 745.93 ms *(min–max 644.52–775.64 ms)* | `1.00×` |
| `dist/bloodb` (`disk`) | 23.48 ms *(min–max 21.29–24.96 ms)* | 23.48 ms *(min–max 21.29–24.96 ms)* | 0.34 ms *(min–max 0.33–0.49 ms)* | 26.08 ms *(min–max 1.14–27.52 ms)* | 50.07 ms *(min–max 22.76–52.97 ms)* | 50.07 ms *(min–max 22.76–52.97 ms)* | **10.37×** (`faster`) |
| `dist/bloodb --in-memory` | 2.88 ms *(min–max 2.85–3.25 ms)* | 2.88 ms *(min–max 2.85–3.25 ms)* | 0.43 ms *(min–max 0.33–0.61 ms)* | 1.26 ms *(min–max 1.03–26.39 ms)* | 4.47 ms *(min–max 4.22–29.86 ms)* | 4.47 ms *(min–max 4.22–29.86 ms)* | **116.27×** (`faster`) |

## Bench 2: Start + 140-op `OP_MSG` CRUD Workload + Verify + Stop (5 interleaved quadruplets)

Five rounds totaling 140 wire operations (~80 write commands) with post-insert `find`/`count`, post-update verification, and post-delete verification executed inside the timed workload window before `drop`. `mongoms_j_true` requests `{w: 1, j: true}` on `insert`, `update`, and `delete` writes (while `drop` commands use default write concern).

| Target | Startup | Workload (140 ops) | Teardown | Total | Errors | Verified Counts | Total Speedup |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- | ---: |
| `mongoms_default` (`w:1`, `j:false`) | 344.25 ms *(min–max 330.80–407.43 ms)* | 201.27 ms *(min–max 181.65–221.26 ms)* | 171.52 ms *(min–max 162.49–183.36 ms)* | 729.22 ms *(min–max 674.93–783.35 ms)* | `0/5` runs | `[12, 12, 12, 12, 12]` | `1.00×` |
| `mongoms_j_true` (`w:1`, `j:true` on CRUD writes) | 343.83 ms *(min–max 305.65–362.99 ms)* | 352.52 ms *(min–max 350.05–367.58 ms)* | 175.39 ms *(min–max 167.39–186.18 ms)* | 874.06 ms *(min–max 833.57–906.72 ms)* | `0/5` runs | `[12, 12, 12, 12, 12]` | `0.83×` vs `j:false` |
| `dist/bloodb` (`disk`, `SyncMode.Stable`) | 21.16 ms *(min–max 19.07–25.93 ms)* | 397.83 ms *(min–max 396.61–480.63 ms)* | 26.34 ms *(min–max 26.08–26.38 ms)* | 448.88 ms *(min–max 444.02–526.09 ms)* | `0/5` runs | `[12, 12, 12, 12, 12]` | **1.95×** vs `j:true` / **1.62×** vs `j:false` |
| `dist/bloodb --in-memory` (`MemFs`) | 3.12 ms *(min–max 2.73–3.15 ms)* | 15.60 ms *(min–max 14.81–19.95 ms)* | 26.02 ms *(min–max 25.97–26.10 ms)* | 44.70 ms *(min–max 43.64–49.15 ms)* | `0/5` runs | `[12, 12, 12, 12, 12]` | **16.31×** vs `j:false` / **19.55×** vs `j:true` |

- **Honesty disclosure (workload-only vs total):** `bloodb_disk` executes synchronous per-append WAL `fsync` (`SyncMode.Stable`), so its **140-op workload-only** median (397.83 ms) is slower than (`slower`) `mongoms_default` (201.27 ms) and slower than (`slower`) `mongoms_j_true` (352.52 ms), while 21.16 ms startup + 26.34 ms teardown yields a **total** test run of **1.62×** (`faster`) vs `j:false` and **1.95×** (`faster`) vs `j:true`.
- **`--in-memory` (`MemFs`) workload:** eliminates host disk files and sync syscalls (`0` `fsync`/`fdatasync` calls observed under `strace -c -w -f`), leaving synchronous TCP/BSON roundtrips and single-connection request execution as the observed bottleneck (15.60 ms workload-only, **12.90×** (`faster`) vs `mongoms_default`; 44.70 ms total, **16.31×** (`faster`) vs `j:false` and **19.55×** (`faster`) vs `j:true`).
- **Bench 2 Peak RSS (`VmHWM`):** `bloodb_disk` 7.35 MiB *(7,528 KiB; 7,496–7,652 KiB)*; `bloodb_memory` 7.36 MiB *(7,532 KiB; 7,444–7,648 KiB)*.

## Bench 3: Real Mongoose v9 App Suite (13 cases, 5 interleaved triplets)

Runs the full 13-case Mongoose v9 ODM compatibility suite (`12` parity + `1` error_parity) against ephemeral `--port 0 --mongo-port 0 --ready-json` BlooDB instances and `mongodb-memory-server`.

| Target | Startup | Mongoose Suite (13 cases) | Teardown | Total | Peak RSS (`VmHWM`) | Cases Verified | Total Speedup |
| :--- | ---: | ---: | ---: | ---: | ---: | :---: | ---: |
| `mongodb-memory-server` (`mongod 8.3.16`) | 333.18 ms *(min–max 322.21–358.05 ms)* | 237.25 ms *(min–max 235.31–248.83 ms)* | 148.55 ms *(min–max 143.18–152.95 ms)* | 719.21 ms *(min–max 710.10–759.82 ms)* | 185.51 MiB *(189,964 KiB; 178,068–190,136 KiB)* | `13/13 × 5` | `1.00×` |
| `dist/bloodb` (`disk`, `--ready-json`) | 20.44 ms *(min–max 19.29–22.43 ms)* | 173.80 ms *(min–max 167.56–181.66 ms)* | 18.14 ms *(min–max 17.19–19.59 ms)* | 213.05 ms *(min–max 208.89–220.24 ms)* | 7.34 MiB *(7,512 KiB; 7,444–7,708 KiB)* | `13/13 × 5` | **3.38×** (`faster`) |
| `dist/bloodb --in-memory` (`--ready-json`) | 1.82 ms *(min–max 1.77–2.01 ms)* | 81.40 ms *(min–max 79.03–90.07 ms)* | 18.92 ms *(min–max 17.40–19.01 ms)* | 102.18 ms *(min–max 99.72–109.30 ms)* | 7.34 MiB *(7,512 KiB; 7,428–7,660 KiB)* | `13/13 × 5` | **7.04×** (`faster`) |

- **Peak RSS (`VmHWM`):** `7.34 MiB` (`7,512 KiB`, identical median for `--in-memory` and `disk` `7,512 KiB`) vs `185.51 MiB` (`189,964 KiB`) for `mongod` (**~25× less**).

## Binary, Archive & npm Distribution Footprint

| Artifact | `mongodb-memory-server` (`mongod` 8.3.16) | BlooDB `v0.3.1` | Ratio |
| :--- | ---: | ---: | ---: |
| **Release Archive (Compressed)** | *(downloads official MongoDB `.tgz` on first run; extracted cache is `161.43 MiB`)* | **3.10 MiB** (`bloodb-v0.3.1-linux-x64.tar.gz`, `3,249,378` B) | — |
| **Executable Binary (Uncompressed)** | `161.43 MiB` (`169,266,528` B) | **6.53 MiB** portable (`6,842,784` B) / **6.28 MiB** native (`6,588,832` B) | **~25× smaller** |
| **npm Package + Transitive Deps** | `13.86 MiB` (`50` packages in `node_modules`) | **66.66 KiB** unpacked (`17.61 KiB` `.tgz`, **0 dependencies**) | **~213× smaller** |
| **Peak RSS (`VmHWM`, Mongoose Suite)** | `185.51 MiB` (`189,964 KiB`) | **7.34 MiB** (`7,512 KiB`) | **~25× less** |

## Primary-Limiter Analysis (`strace -c -w -f` during Bench 2)

- **`dist/bloodb` (disk):** `fsync` `84` calls (`407.17` ms); `fdatasync` `1` call (`5.87` ms); combined sync wall time `413.04` ms vs `397.83` ms un-straced workload median; RSS (`VmRSS` / `VmHWM`): `7748` KiB / `7748` KiB.
- **`dist/bloodb --in-memory`:** `fsync` `0` calls; `fdatasync` `0` calls; combined sync wall time `0.00` ms vs `15.60` ms un-straced workload median; RSS (`VmRSS` / `VmHWM`): `7504` KiB / `7504` KiB.

### `dist/bloodb` (disk) `strace -c -w -f`

```text
% time     seconds  usecs/call     calls    errors syscall
------ ----------- ----------- --------- --------- ------------------
 90.17   14.374734      256691        56         5 futex
  5.76    0.919012        6251       147           epoll_pwait2
  2.55    0.407171        4847        84           fsync
  0.41    0.064792          27      2383      1302 newfstatat
  0.40    0.064319          27      2308      1413 openat
  0.16    0.025281          27       904           close
  0.12    0.018895          26       718           fstat
  0.06    0.009507          67       141           sendto
  0.06    0.008909          27       320           getdents64
  0.05    0.007647          27       283       140 recvfrom
  0.04    0.007115          25       280           flock
  0.04    0.005870        5869         1           fdatasync
  0.03    0.005432          29       187         5 read
  0.03    0.004074          26       154           fcntl
  0.02    0.003546          39        90           mmap
  0.02    0.003244          38        84           write
  0.01    0.002220          38        58           rt_sigprocmask
  0.01    0.002021         112        18           clone3
  0.01    0.001608          40        40           mprotect
  0.01    0.000821          68        12           munmap
  0.00    0.000793          41        19           sigaltstack
  0.00    0.000706          37        19           rseq
  0.00    0.000614          32        19           set_robust_list
  0.00    0.000520          40        13         1 epoll_ctl
  0.00    0.000303         302         1           execve
  0.00    0.000298          24        12           rt_sigaction
  0.00    0.000168          84         2           renameat
  0.00    0.000163          40         4         2 accept4
  0.00    0.000153          76         2           bind
  0.00    0.000151          50         3           clock_gettime
  0.00    0.000134          66         2           eventfd2
  0.00    0.000127          31         4           setsockopt
  0.00    0.000105          26         4           getrandom
  0.00    0.000093          46         2           listen
  0.00    0.000082          40         2           epoll_create1
  0.00    0.000081          26         3           getpid
  0.00    0.000080          26         3           brk
  0.00    0.000067          33         2           madvise
  0.00    0.000061          30         2           sched_getaffinity
  0.00    0.000059          29         2           socket
  0.00    0.000055          55         1           shutdown
  0.00    0.000050          25         2           prlimit64
  0.00    0.000049          24         2           pread64
  0.00    0.000029          28         1           signalfd4
  0.00    0.000029          28         1         1 access
  0.00    0.000027          26         1           getsockname
  0.00    0.000025          25         1           set_tid_address
  0.00    0.000025          24         1           arch_prctl
------ ----------- ----------- --------- --------- ------------------
100.00   15.941265        1898      8398      2869 total
```

### `dist/bloodb --in-memory` `strace -c -w -f`

```text
% time     seconds  usecs/call     calls    errors syscall
------ ----------- ----------- --------- --------- ------------------
 89.42    0.822180       12271        67         4 futex
  6.95    0.063910         437       146           epoll_pwait2
  0.76    0.006974          49       141           sendto
  0.76    0.006964          24       283       140 recvfrom
  0.42    0.003822          24       154           fcntl
  0.34    0.003109          34        90           mmap
  0.22    0.002019          34        58           rt_sigprocmask
  0.20    0.001867         103        18           clone3
  0.15    0.001352          34        39           mprotect
  0.12    0.001128          41        27         5 read
  0.10    0.000911          45        20         8 openat
  0.08    0.000719          34        21           close
  0.07    0.000663          34        19           rseq
  0.07    0.000633          33        19           set_robust_list
  0.07    0.000612          32        19           sigaltstack
  0.05    0.000487          37        13         1 epoll_ctl
  0.04    0.000387          38        10           munmap
  0.03    0.000286          23        12           rt_sigaction
  0.02    0.000200         199         1           execve
  0.02    0.000158          39         4         2 accept4
  0.01    0.000120          29         4           setsockopt
  0.01    0.000081          40         2           epoll_create1
  0.01    0.000076          38         2           eventfd2
  0.01    0.000070          23         3           brk
  0.01    0.000054          26         2           socket
  0.01    0.000054          26         2           madvise
  0.01    0.000053          26         2           sched_getaffinity
  0.01    0.000049          24         2           bind
  0.01    0.000048          23         2           pread64
  0.01    0.000047          23         2           listen
  0.01    0.000047          23         2           fstat
  0.01    0.000046          23         2           getrandom
  0.01    0.000046          46         1           set_tid_address
  0.01    0.000046          23         2           prlimit64
  0.00    0.000046          22         2           write
  0.00    0.000045          45         1           shutdown
  0.00    0.000032          31         1           clock_gettime
  0.00    0.000026          25         1         1 access
  0.00    0.000024          23         1           signalfd4
  0.00    0.000023          22         1           getsockname
  0.00    0.000023          22         1           arch_prctl
  0.00    0.000022          22         1           getpid
------ ----------- ----------- --------- --------- ------------------
100.00    0.919457         766      1200       161 total
```

## 7-Question Benchmark Checklist

1. **Why not double? (Primary Limiter):** disk: synchronous single-connection OP_MSG roundtrips + WAL fsync/fdatasync durability (85 sync calls, 413.04 ms wall time in strace -c -w vs 397.83 ms un-straced workload); top disk active syscall: fsync (84 calls, 407.17 ms); in-memory: pure synchronous single-connection OP_MSG TCP/BSON roundtrips with 0 sync calls (15.60 ms un-straced workload); top memory active syscall: sendto (141 calls, 6.97 ms).
2. **Both sides tuned identically?:** Fresh tmpdir per run and identical 140-op `OP_MSG` sequence with `TCP_NODELAY`. `mongoms_default` uses WiredTiger's default write concern (`{w: 1, j: false}`); `mongoms_j_true` requests `{w: 1, j: true}` on `insert`, `update`, and `delete` writes (while `drop` commands use default write concern). `strace -c -w -f` profiling is performed on `bloodb` only: `bloodb_disk` runs `SyncMode.Stable` (`85` sync calls observed), and `bloodb_memory` runs opt-in `--in-memory` (`std.sys.MemFs`, `0` host disk files, `0` `fsync`/`fdatasync` calls observed).
3. **Physical limits arithmetic:** `bloodb_disk` executes `85` sync calls (`413.04` ms wall time under `strace -c -w`) for ~80 write commands (~1 sync per durable WAL frame/DDL op); `bloodb_memory` executes `0` sync calls (leaving synchronous TCP/BSON roundtrips and single-connection request execution as the observed bottleneck in `15.60` ms).
4. **Errors or silent degradation?:** Verified `errors == 0` on all `5/5` interleaved quadruplets in Bench 2 and `13/13` Mongoose cases (`12` parity + `1` error_parity) on all `5/5` interleaved triplets in Bench 3.
5. **Reproducibility:** `5` interleaved quadruplets/triplets reported with median and min–max range; non-overlapping range verdicts: Bench 2 `bloodb_disk` vs `mongoms_default` total=`faster`, `bloodb_disk` vs `mongoms_j_true` total=`faster`, `bloodb_memory` vs `mongoms_default` total=`faster`; Bench 3 Mongoose `bloodb_disk` vs `mongoms` total=`faster`, `bloodb_memory` vs `mongoms` total=`faster`.
6. **End-to-end relevance:** Full subprocess start + real TCP `OP_MSG` wire framing + CRUD / Mongoose v9 ODM suite + payload verification + teardown measured.
7. **Work inside timer?:** Bench 2 verified `find` `[3, 4, 5, 6, 7]` values, `count == 12`, post-update `n >= 100` & `updated == True`, and post-delete absence inside the timed window before `drop`; Bench 3 verified all 13 Mongoose app cases inside `mongoose_suite_ms`.

## Exact Reproduction Commands

```bash
blood run scripts/build.blood
bash scripts/mongo_compat/setup.sh
.cache/mongo_compat/venv/bin/python scripts/mongo_compat/bench_compare.py --pairs 5

# Import raw bench_report.json, normalize paths, attach provenance, and re-render all SVGs & docs:
python3 scripts/render_benchmarks.py import --report .cache/mongo_compat/reports/bench_report.json --write

# Verify provenance, recomputed stats, SVG XML, and byte-for-byte doc freshness offline:
python3 scripts/render_benchmarks.py check
```
