#!/usr/bin/env python3
"""Package a portable BlooDB release tarball and SHA256SUMS.txt."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tarfile
import tempfile

REPO_ROOT = Path(__file__).resolve().parent.parent

SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?$")
PLATFORM_RE = re.compile(r"^[a-z0-9]+-[a-z0-9_]+$")
SUM_LINE_RE = re.compile(r"^([a-fA-F0-9]{64})\s+\*?([^\s/\\]+)$")

VALID_EXEC_MAGICS = (
    b"\x7fELF",         # ELF
    b"\xcf\xfa\xed\xfe", # Mach-O 64-bit LE
    b"\xfe\xed\xfa\xcf", # Mach-O 64-bit BE
    b"\xca\xfe\xba\xbe", # Mach-O universal/fat
)


def resolve_cli_path(raw: str | None, default_rel: str) -> Path:
    if raw is None:
        return REPO_ROOT / default_rel
    p = Path(raw)
    return p if p.is_absolute() else (Path.cwd() / p)


def read_package_version() -> str:
    pkg_file = REPO_ROOT / "app" / "bloodb" / "package.blood"
    text = pkg_file.read_text(encoding="utf-8")
    m = re.search(r'(?m)^\s*version:\s*"([^"]+)"', text)
    if not m:
        raise ValueError(f"Could not find version in {pkg_file}")
    return m.group(1)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_release_binary(binary_path: Path) -> None:
    if binary_path.is_symlink():
        raise ValueError(f"Release binary must not be a symlink: {binary_path}")
    if not binary_path.is_file():
        raise FileNotFoundError(f"Release binary not found: {binary_path}")
    if not os.access(binary_path, os.X_OK):
        raise PermissionError(f"Release binary is not executable: {binary_path}")
    with binary_path.open("rb") as f:
        magic = f.read(4)
    if magic not in VALID_EXEC_MAGICS:
        raise ValueError(f"Release binary lacks a valid ELF or Mach-O executable header: {binary_path}")


def add_regular_file_to_tar(
    tf: tarfile.TarFile,
    src_path: Path,
    arcname: str,
    mode: int,
) -> int:
    data = src_path.read_bytes()
    ti = tarfile.TarInfo(name=arcname)
    ti.size = len(data)
    ti.mode = mode
    ti.uid = 0
    ti.gid = 0
    ti.uname = ""
    ti.gname = ""
    ti.mtime = 0
    tf.addfile(ti, io.BytesIO(data))
    return len(data)


def load_existing_checksums(sums_path: Path) -> dict[str, str]:
    if sums_path.is_symlink():
        raise ValueError(f"Refusing symlinked checksum manifest: {sums_path}")
    entries: dict[str, str] = {}
    if not sums_path.exists():
        return entries
    if not sums_path.is_file():
        raise ValueError(f"Existing SHA256SUMS.txt is not a regular file: {sums_path}")
    for lineno, raw_line in enumerate(sums_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        m = SUM_LINE_RE.fullmatch(line)
        if not m:
            raise ValueError(f"Malformed line {lineno} in {sums_path}: {line!r}")
        entries[m.group(2)] = m.group(1).lower()
    return entries


def package_release(
    binary_path: Path,
    version: str,
    platform: str,
    out_dir: Path,
) -> dict[str, object]:
    validate_release_binary(binary_path)

    license_path = REPO_ROOT / "LICENSE"
    readme_path = REPO_ROOT / "README.md"
    if not license_path.is_file():
        raise FileNotFoundError(f"LICENSE not found: {license_path}")
    if not readme_path.is_file():
        raise FileNotFoundError(f"README.md not found: {readme_path}")

    clean_version = version[1:] if version.startswith("v") else version
    if not SEMVER_RE.fullmatch(clean_version):
        raise ValueError(f"Invalid release version: {version!r}")
    if not PLATFORM_RE.fullmatch(platform):
        raise ValueError(f"Invalid platform: {platform!r}")

    if out_dir.is_symlink():
        raise ValueError(f"Release output directory must not be a symlink: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    tarball_name = f"bloodb-v{clean_version}-{platform}.tar.gz"
    tarball_path = out_dir / tarball_name
    if tarball_path.is_symlink():
        raise ValueError(f"Refusing symlinked release tarball destination: {tarball_path}")

    entries = sorted(
        [
            ("LICENSE", license_path, 0o644),
            ("README.md", readme_path, 0o644),
            ("bloodb", binary_path, 0o755),
        ],
        key=lambda item: item[0],
    )

    uncompressed_binary_bytes = 0
    tmp_tarball_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=out_dir,
            prefix=f".{tarball_name}.",
            suffix=".tmp",
            delete=False,
        ) as raw_out:
            tmp_tarball_path = Path(raw_out.name)
            with gzip.GzipFile(filename="", mode="wb", compresslevel=9, mtime=0, fileobj=raw_out) as gz_out:
                with tarfile.open(fileobj=gz_out, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                    for arcname, src_path, mode in entries:
                        size = add_regular_file_to_tar(tf, src_path, arcname, mode)
                        if arcname == "bloodb":
                            uncompressed_binary_bytes = size
        os.replace(tmp_tarball_path, tarball_path)
        tmp_tarball_path = None
    finally:
        if tmp_tarball_path is not None:
            tmp_tarball_path.unlink(missing_ok=True)

    digest = sha256_file(tarball_path)

    sums_path = out_dir / "SHA256SUMS.txt"
    sum_entries = load_existing_checksums(sums_path)
    sum_entries[tarball_name] = digest
    rendered_sums = "".join(f"{h}  {name}\n" for name, h in sorted(sum_entries.items(), key=lambda kv: kv[0]))

    tmp_sums_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=out_dir,
            prefix=".SHA256SUMS.txt.",
            suffix=".tmp",
            delete=False,
        ) as sums_out:
            tmp_sums_path = Path(sums_out.name)
            sums_out.write(rendered_sums)
        os.replace(tmp_sums_path, sums_path)
        tmp_sums_path = None
    finally:
        if tmp_sums_path is not None:
            tmp_sums_path.unlink(missing_ok=True)

    return {
        "tarball_path": str(tarball_path),
        "tarball_name": tarball_name,
        "sha256sums_path": str(sums_path),
        "version": clean_version,
        "platform": platform,
        "compressed_bytes": tarball_path.stat().st_size,
        "uncompressed_binary_bytes": uncompressed_binary_bytes,
        "sha256": digest,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Package portable BlooDB release tarball and SHA256SUMS.txt")
    parser.add_argument("--binary", default=None, help="Path to portable binary (default: dist/bloodb.cgi)")
    parser.add_argument("--version", default="", help="Release version (default: read from app/bloodb/package.blood)")
    parser.add_argument("--platform", default="linux-x64", help="Target platform slug (default: linux-x64)")
    parser.add_argument("--out-dir", default=None, help="Output directory (default: dist/release)")
    args = parser.parse_args()

    version = args.version.strip() or read_package_version()
    summary = package_release(
        binary_path=resolve_cli_path(args.binary, "dist/bloodb.cgi"),
        version=version,
        platform=args.platform.strip(),
        out_dir=resolve_cli_path(args.out_dir, "dist/release"),
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
