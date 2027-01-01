#!/usr/bin/env python3
"""Reproducible build script for the BlooDB wasm32-unknown-unknown cdylib spike (Issue #24).

Usage:
  python3 scripts/build_wasm.py [--opt 2|s|z] [--wasm-stack-size 1048576] [--out dist/bloodb.wasm] [--json]
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_COMPRESSED_BYTES = 5 * 1024 * 1024  # 5 MiB Go/No-Go target from Issue #24


def discover_wasm_ld() -> str | None:
    env_ld = os.environ.get("BLOOD_WASM_LD", "").strip()
    if env_ld and Path(env_ld).is_file():
        return env_ld

    for name in ("wasm-ld", "wasm-ld-19", "wasm-ld-18", "wasm-ld-17", "wasm-ld-16"):
        found = shutil.which(name)
        if found:
            return found

    # Check common Rustup / LLVM toolchain locations as fallback.
    candidates = [
        Path("/opt/rustup/toolchains"),
        Path.home() / ".rustup" / "toolchains",
        Path("/usr/lib"),
    ]
    for base in candidates:
        if not base.is_dir():
            continue
        for match in sorted(base.rglob("wasm-ld")):
            if match.is_file() and os.access(match, os.X_OK):
                return str(match)
    return None


def measure_brotli_bytes(data: bytes) -> int | None:
    node = shutil.which("node")
    if not node:
        return None
    proc = subprocess.run(
        [
            node,
            "-e",
            (
                "const fs=require('fs'),z=require('zlib');"
                "const b=fs.readFileSync(0);"
                "process.stdout.write(String(z.brotliCompressSync(b,{params:{[z.constants.BROTLI_PARAM_QUALITY]:11}}).length));"
            ),
        ],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        return None
    try:
        return int(proc.stdout.decode("utf-8").strip())
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Build BlooDB wasm32-unknown-unknown cdylib")
    parser.add_argument("--opt", default="2", choices=("0", "1", "2", "3", "s", "z"), help="Optimization level")
    parser.add_argument("--wasm-stack-size", type=int, default=1048576, help="Link-time shadow stack size in bytes")
    parser.add_argument("--out", default="dist/bloodb.wasm", help="Output .wasm file path")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary")
    args = parser.parse_args()

    wasm_ld = discover_wasm_ld()
    if not wasm_ld:
        print(
            "ERROR: wasm-ld linker not found.\n"
            "Set BLOOD_WASM_LD=/path/to/wasm-ld or install LLVM lld (e.g. `apt-get install lld`).",
            file=sys.stderr,
        )
        return 2

    out_path = (REPO_ROOT / args.out) if not Path(args.out).is_absolute() else Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["BLOOD_WASM_LD"] = wasm_ld
    blood_bin_dir = str(Path.home() / ".blood" / "bin")
    if blood_bin_dir not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = f"{blood_bin_dir}{os.pathsep}{env.get('PATH', '')}"

    cmd = [
        "blood",
        "build",
        "bloodb.wasm",
        "--target",
        "wasm32-unknown-unknown",
        "--emit",
        "cdylib",
        "--release",
        "--opt",
        args.opt,
        "--wasm-stack-size",
        str(args.wasm_stack_size),
        "-o",
        str(out_path),
    ]

    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=REPO_ROOT, env=env, text=True, capture_output=True, check=False)
    build_secs = time.perf_counter() - t0
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        return proc.returncode

    raw = out_path.read_bytes()
    raw_bytes = len(raw)
    gzip_bytes = len(gzip.compress(raw, compresslevel=9))
    brotli_bytes = measure_brotli_bytes(raw)

    summary = {
        "ok": True,
        "output": str(out_path.relative_to(REPO_ROOT)) if out_path.is_relative_to(REPO_ROOT) else str(out_path),
        "wasmLd": wasm_ld,
        "opt": args.opt,
        "wasmStackSize": args.wasm_stack_size,
        "buildSeconds": round(build_secs, 3),
        "rawBytes": raw_bytes,
        "rawMiB": round(raw_bytes / (1024 * 1024), 3),
        "gzipBytes": gzip_bytes,
        "gzipMiB": round(gzip_bytes / (1024 * 1024), 3),
        "brotliBytes": brotli_bytes,
        "brotliMiB": round(brotli_bytes / (1024 * 1024), 3) if brotli_bytes is not None else None,
        "meets5MiBTarget": gzip_bytes <= MAX_COMPRESSED_BYTES,
    }

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"Built {summary['output']} in {summary['buildSeconds']:.2f}s (opt={args.opt}, stack={args.wasm_stack_size})")
        print(f"  BLOOD_WASM_LD : {wasm_ld}")
        print(f"  Raw size      : {raw_bytes:,} B ({summary['rawMiB']:.3f} MiB)")
        print(f"  Gzip-9 size   : {gzip_bytes:,} B ({summary['gzipMiB']:.3f} MiB)")
        if brotli_bytes is not None:
            print(f"  Brotli-11 size: {brotli_bytes:,} B ({summary['brotliMiB']:.3f} MiB)")
        status = "PASS" if summary["meets5MiBTarget"] else "FAIL"
        print(f"  <= 5 MiB gate : {status}")
    return 0 if summary["meets5MiBTarget"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
