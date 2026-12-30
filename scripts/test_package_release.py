"""Unit tests for scripts/package_release.py hardening."""

from __future__ import annotations

import gzip
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pr  # noqa: E402


def _make_fake_binary(path: Path, platform: str, executable: bool = True) -> Path:
    if platform == "linux-x64":
        buf = bytearray(64)
        buf[0:4] = b"\x7fELF"
        buf[4] = 2  # ELFCLASS64
        buf[5] = 1  # ELFDATA2LSB
        buf[6] = 1  # EV_CURRENT
        struct.pack_into("<H", buf, 18, 62)  # EM_X86_64
        data = bytes(buf)
    elif platform == "linux-arm64":
        buf = bytearray(64)
        buf[0:4] = b"\x7fELF"
        buf[4] = 2  # ELFCLASS64
        buf[5] = 1  # ELFDATA2LSB
        buf[6] = 1  # EV_CURRENT
        struct.pack_into("<H", buf, 18, 183)  # EM_AARCH64
        data = bytes(buf)
    elif platform == "darwin-arm64":
        buf = bytearray(64)
        buf[0:4] = b"\xcf\xfa\xed\xfe"  # MH_MAGIC_64
        struct.pack_into("<I", buf, 4, 0x0100000C)  # CPU_TYPE_ARM64
        data = bytes(buf)
    elif platform == "darwin-x64":
        buf = bytearray(64)
        buf[0:4] = b"\xcf\xfa\xed\xfe"  # MH_MAGIC_64
        struct.pack_into("<I", buf, 4, 0x01000007)  # CPU_TYPE_X86_64
        data = bytes(buf)
    elif platform == "darwin-fat-arm64":
        # Universal/Fat 32-bit header with x86_64 + arm64 slices
        buf = bytearray(64)
        buf[0:4] = b"\xca\xfe\xba\xbe"
        struct.pack_into(">I", buf, 4, 2)  # nfat_arch = 2
        struct.pack_into(">I", buf, 8, 0x01000007)  # slice 0: x86_64
        struct.pack_into(">I", buf, 28, 0x0100000C)  # slice 1: arm64
        data = bytes(buf)
    elif platform == "darwin-fat64-arm64":
        buf = bytearray(128)
        buf[0:4] = b"\xca\xfe\xba\xbf"
        struct.pack_into(">I", buf, 4, 2)  # nfat_arch = 2
        struct.pack_into(">I", buf, 8, 0x01000007)  # slice 0: x86_64 (stride 32)
        struct.pack_into(">I", buf, 40, 0x0100000C)  # slice 1: arm64
        data = bytes(buf)
    elif platform == "darwin-fat-x64-only":
        buf = bytearray(64)
        buf[0:4] = b"\xca\xfe\xba\xbe"
        struct.pack_into(">I", buf, 4, 1)
        struct.pack_into(">I", buf, 8, 0x01000007)
        data = bytes(buf)
    else:
        raise ValueError(f"Unsupported fake binary platform: {platform}")

    path.write_bytes(data)
    path.chmod(0o755 if executable else 0o644)
    return path


class PackageReleaseTests(unittest.TestCase):
    def test_detect_host_platform(self):
        cases = [
            (("Linux", "x86_64"), "linux-x64"),
            (("Linux", "amd64"), "linux-x64"),
            (("Linux", "aarch64"), "linux-arm64"),
            (("Linux", "arm64"), "linux-arm64"),
            (("Darwin", "arm64"), "darwin-arm64"),
        ]
        for (sysname, machine), expected in cases:
            with mock.patch.object(pr.sys_platform, "system", return_value=sysname), mock.patch.object(
                pr.sys_platform, "machine", return_value=machine
            ):
                self.assertEqual(pr.detect_host_platform(), expected)

        for sysname, machine in [("Darwin", "x86_64"), ("Windows", "AMD64"), ("FreeBSD", "amd64")]:
            with mock.patch.object(pr.sys_platform, "system", return_value=sysname), mock.patch.object(
                pr.sys_platform, "machine", return_value=machine
            ):
                with self.assertRaises(ValueError):
                    pr.detect_host_platform()

    def test_strict_version_and_platform_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bin_path = _make_fake_binary(root / "bloodb", "linux-x64")
            out_dir = root / "out"

            for bad_ver in ("vv0.3.0", "../0.3.0", "0.3", "0.3.0/evil", "v0.3.0;id", ""):
                with self.assertRaises(ValueError):
                    pr.package_release(bin_path, bad_ver, "linux-x64", out_dir)

            for bad_plat in ("../linux-x64", "linux/x64", "LINUX-X64", "linux", "linux-x64;id", ""):
                with self.assertRaises(ValueError):
                    pr.package_release(bin_path, "0.3.0", bad_plat, out_dir)

            res = pr.package_release(bin_path, "v0.3.0-rc.1", "linux-x64", out_dir)
            self.assertEqual(res["version"], "0.3.0-rc.1")
            self.assertTrue((out_dir / "bloodb-v0.3.0-rc.1-linux-x64.tar.gz").is_file())

    def test_binary_validation_rejects_symlinks_non_exec_and_non_elf(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir = root / "out"

            real_elf = _make_fake_binary(root / "real_elf", "linux-x64")
            sym = root / "sym_elf"
            sym.symlink_to(real_elf)
            with self.assertRaises(ValueError):
                pr.package_release(sym, "0.3.0", "linux-x64", out_dir)

            non_exec = _make_fake_binary(root / "non_exec", "linux-x64", executable=False)
            with self.assertRaises(PermissionError):
                pr.package_release(non_exec, "0.3.0", "linux-x64", out_dir)

            text_bin = root / "text_bin"
            text_bin.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            text_bin.chmod(0o755)
            with self.assertRaises(ValueError):
                pr.package_release(text_bin, "0.3.0", "linux-x64", out_dir)

    def test_cross_arch_rejection_and_fat_macho_support(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir = root / "out"

            x64_elf = _make_fake_binary(root / "x64_elf", "linux-x64")
            arm_elf = _make_fake_binary(root / "arm_elf", "linux-arm64")
            x64_macho = _make_fake_binary(root / "x64_macho", "darwin-x64")
            arm_macho = _make_fake_binary(root / "arm_macho", "darwin-arm64")
            fat_arm_macho = _make_fake_binary(root / "fat_arm_macho", "darwin-fat-arm64")
            fat64_arm_macho = _make_fake_binary(root / "fat64_arm_macho", "darwin-fat64-arm64")
            fat_x64_only = _make_fake_binary(root / "fat_x64_only", "darwin-fat-x64-only")

            # Cross-architecture rejections
            with self.assertRaises(ValueError):
                pr.package_release(x64_elf, "0.3.0", "linux-arm64", out_dir)
            with self.assertRaises(ValueError):
                pr.package_release(arm_elf, "0.3.0", "linux-x64", out_dir)
            with self.assertRaises(ValueError):
                pr.package_release(x64_elf, "0.3.0", "darwin-arm64", out_dir)
            with self.assertRaises(ValueError):
                pr.package_release(x64_macho, "0.3.0", "darwin-arm64", out_dir)
            with self.assertRaises(ValueError):
                pr.package_release(fat_x64_only, "0.3.0", "darwin-arm64", out_dir)
            with self.assertRaises(ValueError):
                pr.package_release(arm_macho, "0.3.0", "linux-x64", out_dir)

            # Accepted fat Mach-O binaries with arm64 slice
            res_fat32 = pr.package_release(fat_arm_macho, "0.3.0", "darwin-arm64", out_dir)
            self.assertEqual(res_fat32["platform"], "darwin-arm64")
            res_fat64 = pr.package_release(fat64_arm_macho, "0.3.0", "darwin-arm64", out_dir)
            self.assertEqual(res_fat64["platform"], "darwin-arm64")

            # Custom platform still checks magic bytes
            res_custom = pr.package_release(x64_elf, "0.3.0", "freebsd-x64", out_dir)
            self.assertEqual(res_custom["platform"], "freebsd-x64")

    def test_cwd_relative_cli_paths_and_multi_platform_sha256sums(self):
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            x64_rel = Path("bin/my-bloodb-x64")
            arm_rel = Path("bin/my-bloodb-darwin")
            (cwd / x64_rel).parent.mkdir(parents=True)
            _make_fake_binary(cwd / x64_rel, "linux-x64")
            _make_fake_binary(cwd / arm_rel, "darwin-arm64")

            script = SCRIPTS_DIR / "package_release.py"
            subprocess.check_call(
                [
                    sys.executable,
                    str(script),
                    "--binary",
                    str(x64_rel),
                    "--version",
                    "0.3.0",
                    "--platform",
                    "linux-x64",
                    "--out-dir",
                    "rel_out",
                ],
                cwd=str(cwd),
                stdout=subprocess.DEVNULL,
            )
            subprocess.check_call(
                [
                    sys.executable,
                    str(script),
                    "--binary",
                    str(arm_rel),
                    "--version",
                    "0.3.0",
                    "--platform",
                    "darwin-arm64",
                    "--out-dir",
                    "rel_out",
                ],
                cwd=str(cwd),
                stdout=subprocess.DEVNULL,
            )

            rel_out = cwd / "rel_out"
            sums_lines = (rel_out / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(sums_lines), 2)
            self.assertTrue(sums_lines[0].endswith("  bloodb-v0.3.0-darwin-arm64.tar.gz"))
            self.assertTrue(sums_lines[1].endswith("  bloodb-v0.3.0-linux-x64.tar.gz"))

            with tarfile.open(rel_out / "bloodb-v0.3.0-linux-x64.tar.gz", "r:gz") as tf:
                names = [m.name for m in tf.getmembers()]
                self.assertEqual(names, ["LICENSE", "README.md", "bloodb"])

    def test_aggregate_release_checksums_happy_and_failure_paths(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rel_dir = root / "release"
            bins = {
                "linux-x64": _make_fake_binary(root / "b-x64", "linux-x64"),
                "linux-arm64": _make_fake_binary(root / "b-arm64", "linux-arm64"),
                "darwin-arm64": _make_fake_binary(root / "b-darwin", "darwin-arm64"),
            }
            for plat, bin_path in bins.items():
                pr.package_release(bin_path, "0.3.1", plat, rel_dir)

            # Remove SHA256SUMS.txt and regenerate via CLI --aggregate-dir
            (rel_dir / "SHA256SUMS.txt").unlink()
            out = subprocess.check_output(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "package_release.py"),
                    "--aggregate-dir",
                    str(rel_dir),
                    "--version",
                    "0.3.1",
                    "--platforms",
                    "linux-x64,linux-arm64,darwin-arm64",
                ],
                text=True,
            )
            summary = json.loads(out)
            self.assertEqual(summary["version"], "0.3.1")
            self.assertEqual(len(summary["assets"]), 3)
            sums_lines = (rel_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                [line.split("  ", 1)[1] for line in sums_lines],
                [
                    "bloodb-v0.3.1-darwin-arm64.tar.gz",
                    "bloodb-v0.3.1-linux-arm64.tar.gz",
                    "bloodb-v0.3.1-linux-x64.tar.gz",
                ],
            )

            # Extra stale tarball in release_dir must fail
            stale = rel_dir / "bloodb-v0.3.0-linux-x64.tar.gz"
            stale.write_bytes(b"stale")
            with self.assertRaises(ValueError):
                pr.aggregate_release_checksums(rel_dir, "0.3.1")
            stale.unlink()

            # Tampered / wrong-arch tarball must fail
            darwin_tgz = rel_dir / "bloodb-v0.3.1-darwin-arm64.tar.gz"
            saved_bytes = darwin_tgz.read_bytes()
            with darwin_tgz.open("wb") as raw_out:
                with gzip.GzipFile(filename="", mode="wb", compresslevel=9, mtime=0, fileobj=raw_out) as gz:
                    with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                        for arc, src, mode in [
                            ("LICENSE", pr.REPO_ROOT / "LICENSE", 0o644),
                            ("README.md", pr.REPO_ROOT / "README.md", 0o644),
                            ("bloodb", bins["linux-x64"], 0o755),
                        ]:
                            pr.add_regular_file_to_tar(tf, src, arc, mode)
            with self.assertRaises(ValueError):
                pr.aggregate_release_checksums(rel_dir, "0.3.1")
            darwin_tgz.write_bytes(saved_bytes)

            # Missing platform tarball must fail
            (rel_dir / "bloodb-v0.3.1-linux-arm64.tar.gz").unlink()
            with self.assertRaises(FileNotFoundError):
                pr.aggregate_release_checksums(rel_dir, "0.3.1")

    def test_inspect_release_tarball_rejects_bad_members(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad_tgz = root / "bloodb-v0.3.1-linux-x64.tar.gz"
            with tarfile.open(bad_tgz, "w:gz") as tf:
                ti = tarfile.TarInfo("bloodb")
                payload = b"\x7fELF" + b"\x00" * 60
                ti.size = len(payload)
                ti.mode = 0o644  # not executable!
                tf.addfile(ti, io.BytesIO(payload))
            with self.assertRaises(ValueError):
                pr.inspect_release_tarball(bad_tgz, expected_platform="linux-x64")

            # Non-regular symlink member
            sym_tgz = root / "sym.tar.gz"
            with tarfile.open(sym_tgz, "w:gz") as tf:
                for name in ("LICENSE", "README.md"):
                    ti = tarfile.TarInfo(name)
                    ti.size = 1
                    ti.mode = 0o644
                    tf.addfile(ti, io.BytesIO(b"x"))
                ti_sym = tarfile.TarInfo("bloodb")
                ti_sym.type = tarfile.SYMTYPE
                ti_sym.linkname = "/bin/sh"
                tf.addfile(ti_sym)
            with self.assertRaises(ValueError):
                pr.inspect_release_tarball(sym_tgz, expected_platform="linux-x64")

    def test_java_class_rejected_on_custom_platform(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir = root / "out"
            # Java .class magic 0xCAFEBABE + minor=0, major=61 (Java 17)
            java_class = root / "Foo.class"
            java_class.write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00\x3d" + b"\x00" * 64)
            java_class.chmod(0o755)
            with self.assertRaises(ValueError):
                pr.package_release(java_class, "0.3.1", "freebsd-x64", out_dir)

            # Valid Fat Mach-O still accepted on custom platform
            fat_arm = _make_fake_binary(root / "fat_arm", "darwin-fat-arm64")
            res = pr.package_release(fat_arm, "0.3.1", "freebsd-x64", out_dir)
            self.assertEqual(res["platform"], "freebsd-x64")

    def test_inspect_release_tarball_rejects_decompressed_bomb_trailing_nonzero_and_bad_modes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            valid_elf = _make_fake_binary(root / "bloodb_elf", "linux-x64").read_bytes()

            # 1. 100 MiB LICENSE tarball bomb rejected before full decompression
            bomb_tgz = root / "bomb.tar.gz"
            bomb_size = 100 * 1024 * 1024
            ti = tarfile.TarInfo("LICENSE")
            ti.size = bomb_size
            ti.mode = 0o644
            with gzip.open(bomb_tgz, "wb", compresslevel=1) as gz:
                gz.write(ti.tobuf(format=tarfile.USTAR_FORMAT))
                zero_mb = b"\x00" * (1024 * 1024)
                for _ in range(100):
                    gz.write(zero_mb)
                gz.write(b"\x00" * 1024)
            with self.assertRaisesRegex(ValueError, "exceeds maximum decompressed size"):
                pr.inspect_release_tarball(bomb_tgz, expected_platform="linux-x64")

            # 2. Trailing non-zero block after EOF zero blocks (smuggled entry)
            raw_tar_buf = io.BytesIO()
            with tarfile.open(fileobj=raw_tar_buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                for name, data, mode in [
                    ("LICENSE", b"MIT\n", 0o644),
                    ("README.md", b"# Hi\n", 0o644),
                    ("bloodb", valid_elf, 0o755),
                ]:
                    entry = tarfile.TarInfo(name)
                    entry.size = len(data)
                    entry.mode = mode
                    tf.addfile(entry, io.BytesIO(data))
            smuggled_block = b"SMUGGLED" + b"\x00" * (512 - len(b"SMUGGLED"))
            smuggled_tgz = root / "smuggled.tar.gz"
            with gzip.open(smuggled_tgz, "wb") as gz:
                gz.write(raw_tar_buf.getvalue() + smuggled_block)
            with self.assertRaisesRegex(ValueError, "trailing non-zero data"):
                pr.inspect_release_tarball(smuggled_tgz, expected_platform="linux-x64")

            # 3. mode=0o001 (missing owner r+x 0o500) and SUID 0o4755 / SGID 0o2644 rejected
            for bad_lic_mode, bad_bin_mode, expected_msg in [
                (0o644, 0o001, "owner-readable and owner-executable"),
                (0o644, 0o4755, "forbidden special mode bits"),
                (0o2644, 0o755, "forbidden special mode bits"),
            ]:
                mode_tgz = root / f"mode-{bad_lic_mode:o}-{bad_bin_mode:o}.tar.gz"
                with tarfile.open(mode_tgz, "w:gz", format=tarfile.USTAR_FORMAT) as tf:
                    for name, data, mode in [
                        ("LICENSE", b"MIT\n", bad_lic_mode),
                        ("README.md", b"# Hi\n", 0o644),
                        ("bloodb", valid_elf, bad_bin_mode),
                    ]:
                        entry = tarfile.TarInfo(name)
                        entry.size = len(data)
                        entry.mode = mode
                        tf.addfile(entry, io.BytesIO(data))
                with self.assertRaisesRegex(ValueError, expected_msg):
                    pr.inspect_release_tarball(mode_tgz, expected_platform="linux-x64")

    def test_aggregate_release_checksums_rejects_unexpected_non_tarball_entries(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rel_dir = root / "release"
            for plat in pr.SUPPORTED_PLATFORMS:
                b = _make_fake_binary(root / f"b-{plat}", plat)
                pr.package_release(b, "0.3.1", plat, rel_dir)

            stray_file = rel_dir / "notes.txt"
            stray_file.write_text("stray\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Unexpected entry"):
                pr.aggregate_release_checksums(rel_dir, "0.3.1")
            stray_file.unlink()

            stray_link = rel_dir / "stray_link"
            stray_link.symlink_to(rel_dir / "SHA256SUMS.txt")
            with self.assertRaisesRegex(ValueError, "Unexpected entry"):
                pr.aggregate_release_checksums(rel_dir, "0.3.1")
            stray_link.unlink()

            stray_dir = rel_dir / "subdir"
            stray_dir.mkdir()
            with self.assertRaisesRegex(ValueError, "Unexpected entry"):
                pr.aggregate_release_checksums(rel_dir, "0.3.1")


if __name__ == "__main__":
    unittest.main()
