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
import platform as sys_platform
import re
import struct
import tarfile
import tempfile

REPO_ROOT = Path(__file__).resolve().parent.parent

SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?$")
PLATFORM_RE = re.compile(r"^[a-z0-9]+-[a-z0-9_]+$")
SUM_LINE_RE = re.compile(r"^([a-fA-F0-9]{64})\s+\*?([^\s/\\]+)$")

SUPPORTED_PLATFORMS = ("linux-x64", "linux-arm64", "darwin-arm64")
MAX_EXTRACTED_BINARY_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_TAR_BYTES = MAX_EXTRACTED_BINARY_BYTES + 2 * 1024 * 1024
HEADER_READ_BYTES = 4096

ELF_MACHINE_X86_64 = 62
ELF_MACHINE_AARCH64 = 183
MACHO_CPU_TYPE_ARM64 = 0x0100000C

VALID_EXEC_MAGICS = (
    b"\x7fELF",          # ELF
    b"\xcf\xfa\xed\xfe", # Mach-O 64-bit LE
    b"\xfe\xed\xfa\xcf", # Mach-O 64-bit BE
    b"\xca\xfe\xba\xbe", # Mach-O universal/fat 32-bit
    b"\xca\xfe\xba\xbf", # Mach-O universal/fat 64-bit
)


def resolve_cli_path(raw: str | None, default_rel: str) -> Path:
    if raw is None:
        return REPO_ROOT / default_rel
    p = Path(raw)
    return p if p.is_absolute() else (Path.cwd() / p)


def read_package_version(repo_root: Path = REPO_ROOT) -> str:
    pkg_file = repo_root / "app" / "bloodb" / "package.blood"
    text = pkg_file.read_text(encoding="utf-8")
    m = re.search(r'(?m)^\s*version:\s*"([^"]+)"', text)
    if not m:
        raise ValueError(f"Could not find version in {pkg_file}")
    return m.group(1)


def detect_host_platform() -> str:
    sysname = sys_platform.system()
    machine = sys_platform.machine()
    norm_sys = sysname.lower()
    norm_mach = machine.lower()
    if norm_sys == "linux" and norm_mach in ("x86_64", "amd64"):
        return "linux-x64"
    if norm_sys == "linux" and norm_mach in ("aarch64", "arm64"):
        return "linux-arm64"
    if norm_sys == "darwin" and norm_mach == "arm64":
        return "darwin-arm64"
    raise ValueError(
        f"Unsupported host platform for release packaging: {sysname}/{machine}; pass --platform explicitly"
    )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_elf64_le(header: bytes, expected_machine: int, label: str, platform: str) -> None:
    if len(header) < 20 or header[:4] != b"\x7fELF" or header[4] != 2 or header[5] != 1:
        raise ValueError(
            f"Release binary '{label}' for platform '{platform}' is not a valid 64-bit little-endian ELF executable"
        )
    e_machine = struct.unpack_from("<H", header, 18)[0]
    if e_machine != expected_machine:
        raise ValueError(
            f"Release binary '{label}' for platform '{platform}' has ELF e_machine={e_machine}, expected {expected_machine}"
        )


def _is_valid_fat_macho(header: bytes) -> bool:
    if len(header) < 8 or header[:4] not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        return False
    stride = 20 if header[:4] == b"\xca\xfe\xba\xbe" else 32
    nfat_arch = struct.unpack_from(">I", header, 4)[0]
    return 1 <= nfat_arch <= 16 and 8 + nfat_arch * stride <= len(header)


def _validate_darwin_arm64(header: bytes, label: str) -> None:
    if len(header) >= 8 and header[:4] == b"\xcf\xfa\xed\xfe":
        cputype = struct.unpack_from("<I", header, 4)[0]
        if cputype == MACHO_CPU_TYPE_ARM64:
            return
        raise ValueError(
            f"Release binary '{label}' for platform 'darwin-arm64' has Mach-O cputype=0x{cputype:08x}, expected 0x{MACHO_CPU_TYPE_ARM64:08x}"
        )
    if len(header) >= 8 and header[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        if _is_valid_fat_macho(header):
            stride = 20 if header[:4] == b"\xca\xfe\xba\xbe" else 32
            nfat_arch = struct.unpack_from(">I", header, 4)[0]
            for idx in range(nfat_arch):
                cputype = struct.unpack_from(">I", header, 8 + idx * stride)[0]
                if cputype == MACHO_CPU_TYPE_ARM64:
                    return
        raise ValueError(
            f"Release binary '{label}' for platform 'darwin-arm64' is a Fat Mach-O without an arm64 slice"
        )
    raise ValueError(
        f"Release binary '{label}' for platform 'darwin-arm64' lacks a valid arm64 Mach-O or Fat Mach-O header"
    )


def validate_executable_header(header: bytes, label: str, platform: str | None = None) -> None:
    if platform == "linux-x64":
        _validate_elf64_le(header, ELF_MACHINE_X86_64, label, platform)
        return
    if platform == "linux-arm64":
        _validate_elf64_le(header, ELF_MACHINE_AARCH64, label, platform)
        return
    if platform == "darwin-arm64":
        _validate_darwin_arm64(header, label)
        return
    if len(header) < 4 or header[:4] not in VALID_EXEC_MAGICS:
        raise ValueError(f"Release binary lacks a valid ELF or Mach-O executable header: {label}")
    if header[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf") and not _is_valid_fat_macho(header):
        raise ValueError(f"Release binary has invalid Fat Mach-O header (or Java .class file): {label}")


def validate_release_binary(binary_path: Path, platform: str | None = None) -> None:
    if binary_path.is_symlink():
        raise ValueError(f"Release binary must not be a symlink: {binary_path}")
    if not binary_path.is_file():
        raise FileNotFoundError(f"Release binary not found: {binary_path}")
    if not os.access(binary_path, os.X_OK):
        raise PermissionError(f"Release binary is not executable: {binary_path}")
    with binary_path.open("rb") as f:
        header = f.read(HEADER_READ_BYTES)
    validate_executable_header(header, str(binary_path), platform=platform)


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


def _write_sha256sums_atomic(sums_path: Path, sum_entries: dict[str, str]) -> None:
    if sums_path.is_symlink():
        raise ValueError(f"Refusing symlinked checksum manifest: {sums_path}")
    if sums_path.exists() and not sums_path.is_file():
        raise ValueError(f"Existing SHA256SUMS.txt is not a regular file: {sums_path}")
    rendered_sums = "".join(f"{h}  {name}\n" for name, h in sorted(sum_entries.items(), key=lambda kv: kv[0]))
    tmp_sums_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=sums_path.parent,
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


def inspect_release_tarball(tarball_path: Path, expected_platform: str | None = None) -> dict[str, object]:
    if tarball_path.is_symlink():
        raise ValueError(f"Release tarball must not be a symlink: {tarball_path}")
    if not tarball_path.exists():
        raise FileNotFoundError(f"Release tarball not found: {tarball_path}")
    if not tarball_path.is_file():
        raise ValueError(f"Release tarball is not a regular file: {tarball_path}")

    chunks: list[bytes] = []
    total_decompressed = 0
    with tarball_path.open("rb") as raw_in:
        with gzip.GzipFile(fileobj=raw_in, mode="rb") as gz_in:
            while True:
                chunk = gz_in.read(65536)
                if not chunk:
                    break
                total_decompressed += len(chunk)
                if total_decompressed > MAX_DECOMPRESSED_TAR_BYTES:
                    raise ValueError(
                        f"Release tarball {tarball_path.name} exceeds maximum decompressed size ({MAX_DECOMPRESSED_TAR_BYTES} bytes)"
                    )
                chunks.append(chunk)
    tar_bytes = b"".join(chunks)
    if not tar_bytes:
        raise ValueError(f"Release tarball is empty: {tarball_path}")
    if len(tar_bytes) % 512 != 0:
        raise ValueError(
            f"Release tarball {tarball_path.name} decompressed size ({len(tar_bytes)}) is not a multiple of 512 bytes"
        )

    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r") as tf:
        members = tf.getmembers()
        if not members:
            raise ValueError(f"Release tarball is empty: {tarball_path}")
        names: list[str] = []
        bloodb_member: tarfile.TarInfo | None = None
        for m in members:
            if not m.isfile():
                raise ValueError(f"Release tarball {tarball_path.name} contains non-regular entry: {m.name!r}")
            if (m.mode & 0o7000) != 0:
                raise ValueError(
                    f"Release tarball {tarball_path.name} entry {m.name!r} has forbidden special mode bits (mode=0o{m.mode:o})"
                )
            if not m.name or "/" in m.name or "\\" in m.name or ".." in m.name:
                raise ValueError(f"Release tarball {tarball_path.name} contains unsafe entry name: {m.name!r}")
            names.append(m.name)
            if m.name == "bloodb":
                bloodb_member = m

        if len(names) != len(set(names)):
            raise ValueError(f"Release tarball {tarball_path.name} contains duplicate entries: {names!r}")
        if sorted(names) != ["LICENSE", "README.md", "bloodb"]:
            raise ValueError(
                f"Release tarball {tarball_path.name} must contain exactly ['LICENSE', 'README.md', 'bloodb'], got {sorted(names)!r}"
            )
        assert bloodb_member is not None
        if (bloodb_member.mode & 0o500) != 0o500:
            raise ValueError(
                f"Release tarball {tarball_path.name} entry 'bloodb' must be owner-readable and owner-executable (mode=0o{bloodb_member.mode:o})"
            )
        if bloodb_member.size <= 0 or bloodb_member.size > MAX_EXTRACTED_BINARY_BYTES:
            raise ValueError(
                f"Release tarball {tarball_path.name} entry 'bloodb' has invalid size {bloodb_member.size} (expected 1..{MAX_EXTRACTED_BINARY_BYTES})"
            )
        extracted = tf.extractfile(bloodb_member)
        if extracted is None:
            raise ValueError(f"Failed to read 'bloodb' from release tarball {tarball_path.name}")
        header = extracted.read(HEADER_READ_BYTES)
        validate_executable_header(header, f"{tarball_path.name}:bloodb", platform=expected_platform)

    end_offset = max(m.offset_data + ((m.size + 511) // 512) * 512 for m in members)
    if end_offset > len(tar_bytes):
        raise ValueError(f"Release tarball {tarball_path.name} is truncated")
    trailing = tar_bytes[end_offset:]
    if trailing.count(0) != len(trailing):
        raise ValueError(
            f"Release tarball {tarball_path.name} contains trailing non-zero data after end-of-archive"
        )

    return {
        "tarball_name": tarball_path.name,
        "compressed_bytes": tarball_path.stat().st_size,
        "uncompressed_binary_bytes": bloodb_member.size,
        "sha256": sha256_file(tarball_path),
    }


def _normalize_clean_version(version: str) -> str:
    clean_version = version[1:] if version.startswith("v") else version
    if not SEMVER_RE.fullmatch(clean_version):
        raise ValueError(f"Invalid release version: {version!r}")
    return clean_version


def _validate_platforms_list(platforms: tuple[str, ...] | list[str]) -> list[str]:
    if not platforms:
        raise ValueError("Platforms list must not be empty")
    seen: set[str] = set()
    validated: list[str] = []
    for raw_p in platforms:
        p = raw_p.strip()
        if not PLATFORM_RE.fullmatch(p):
            raise ValueError(f"Invalid platform: {raw_p!r}")
        if p in seen:
            raise ValueError(f"Duplicate platform in list: {p!r}")
        seen.add(p)
        validated.append(p)
    return validated


def aggregate_release_checksums(
    release_dir: Path,
    version: str,
    platforms: tuple[str, ...] | list[str] = SUPPORTED_PLATFORMS,
) -> dict[str, object]:
    clean_version = _normalize_clean_version(version)
    valid_platforms = _validate_platforms_list(platforms)

    if release_dir.is_symlink():
        raise ValueError(f"Release directory must not be a symlink: {release_dir}")
    if not release_dir.exists():
        raise FileNotFoundError(f"Release directory not found: {release_dir}")
    if not release_dir.is_dir():
        raise ValueError(f"Release path is not a directory: {release_dir}")

    sums_path = release_dir / "SHA256SUMS.txt"
    if sums_path.is_symlink():
        raise ValueError(f"Refusing symlinked checksum manifest: {sums_path}")
    if sums_path.exists() and not sums_path.is_file():
        raise ValueError(f"Existing SHA256SUMS.txt is not a regular file: {sums_path}")

    expected_names = {f"bloodb-v{clean_version}-{p}.tar.gz": p for p in valid_platforms}
    allowed_names = set(expected_names.keys()) | {"SHA256SUMS.txt"}
    for entry in release_dir.iterdir():
        if entry.name not in allowed_names:
            raise ValueError(f"Unexpected entry in release directory {release_dir}: {entry.name}")

    sum_entries: dict[str, str] = {}
    assets: list[dict[str, object]] = []
    for tarball_name in sorted(expected_names):
        plat = expected_names[tarball_name]
        tarball_path = release_dir / tarball_name
        info = inspect_release_tarball(tarball_path, expected_platform=plat)
        digest = str(info["sha256"])
        sum_entries[tarball_name] = digest
        assets.append(
            {
                "platform": plat,
                "tarball_name": info["tarball_name"],
                "compressed_bytes": info["compressed_bytes"],
                "uncompressed_binary_bytes": info["uncompressed_binary_bytes"],
                "sha256": digest,
            }
        )

    _write_sha256sums_atomic(sums_path, sum_entries)
    return {
        "version": clean_version,
        "release_dir": str(release_dir),
        "sha256sums_path": str(sums_path),
        "platforms": valid_platforms,
        "assets": assets,
    }


def package_release(
    binary_path: Path,
    version: str,
    platform: str,
    out_dir: Path,
) -> dict[str, object]:
    clean_version = _normalize_clean_version(version)
    if not PLATFORM_RE.fullmatch(platform):
        raise ValueError(f"Invalid platform: {platform!r}")
    validate_release_binary(binary_path, platform=platform)

    license_path = REPO_ROOT / "LICENSE"
    readme_path = REPO_ROOT / "README.md"
    if not license_path.is_file():
        raise FileNotFoundError(f"LICENSE not found: {license_path}")
    if not readme_path.is_file():
        raise FileNotFoundError(f"README.md not found: {readme_path}")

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
    _write_sha256sums_atomic(sums_path, sum_entries)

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
    parser.add_argument("--platform", default="", help="Target platform slug (default: auto-detected host platform)")
    parser.add_argument("--out-dir", default=None, help="Output directory (default: dist/release)")
    parser.add_argument("--aggregate-dir", default=None, help="Aggregate & validate tarballs in directory into unified SHA256SUMS.txt")
    parser.add_argument(
        "--platforms",
        default=",".join(SUPPORTED_PLATFORMS),
        help="Comma-separated platform list for --aggregate-dir (default: linux-x64,linux-arm64,darwin-arm64)",
    )
    args = parser.parse_args()

    version = args.version.strip() or read_package_version()
    if args.aggregate_dir is not None:
        platforms = [part.strip() for part in args.platforms.split(",")]
        summary = aggregate_release_checksums(
            release_dir=resolve_cli_path(args.aggregate_dir, "dist/release"),
            version=version,
            platforms=platforms,
        )
    else:
        target_platform = args.platform.strip() or detect_host_platform()
        summary = package_release(
            binary_path=resolve_cli_path(args.binary, "dist/bloodb.cgi"),
            version=version,
            platform=target_platform,
            out_dir=resolve_cli_path(args.out_dir, "dist/release"),
        )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
