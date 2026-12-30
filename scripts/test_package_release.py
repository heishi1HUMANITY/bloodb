"""Unit tests for scripts/package_release.py hardening."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pr  # noqa: E402


class PackageReleaseTests(unittest.TestCase):
    def _make_fake_elf(self, path: Path, executable: bool = True) -> Path:
        path.write_bytes(b"\x7fELF" + b"\x00" * 64)
        path.chmod(0o755 if executable else 0o644)
        return path

    def test_strict_version_and_platform_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bin_path = self._make_fake_elf(root / "bloodb")
            out_dir = root / "out"

            for bad_ver in ("vv0.3.0", "../0.3.0", "0.3", "0.3.0/evil", "v0.3.0;id", ""):
                with self.assertRaises(ValueError):
                    pr.package_release(bin_path, bad_ver, "linux-x64", out_dir)

            for bad_plat in ("../linux-x64", "linux/x64", "LINUX-X64", "linux", "linux-x64;id"):
                with self.assertRaises(ValueError):
                    pr.package_release(bin_path, "0.3.0", bad_plat, out_dir)

            res = pr.package_release(bin_path, "v0.3.0-rc.1", "linux-x64", out_dir)
            self.assertEqual(res["version"], "0.3.0-rc.1")
            self.assertTrue((out_dir / "bloodb-v0.3.0-rc.1-linux-x64.tar.gz").is_file())

    def test_binary_validation_rejects_symlinks_non_exec_and_non_elf(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir = root / "out"

            real_elf = self._make_fake_elf(root / "real_elf")
            sym = root / "sym_elf"
            sym.symlink_to(real_elf)
            with self.assertRaises(ValueError):
                pr.package_release(sym, "0.3.0", "linux-x64", out_dir)

            non_exec = self._make_fake_elf(root / "non_exec", executable=False)
            with self.assertRaises(PermissionError):
                pr.package_release(non_exec, "0.3.0", "linux-x64", out_dir)

            text_bin = root / "text_bin"
            text_bin.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            text_bin.chmod(0o755)
            with self.assertRaises(ValueError):
                pr.package_release(text_bin, "0.3.0", "linux-x64", out_dir)

    def test_cwd_relative_cli_paths_and_multi_platform_sha256sums(self):
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            bin_rel = Path("bin/my-bloodb")
            (cwd / bin_rel).parent.mkdir(parents=True)
            self._make_fake_elf(cwd / bin_rel)

            script = SCRIPTS_DIR / "package_release.py"
            subprocess.check_call(
                [
                    sys.executable,
                    str(script),
                    "--binary",
                    str(bin_rel),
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
                    str(bin_rel),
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


if __name__ == "__main__":
    unittest.main()
