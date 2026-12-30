"""Unit tests for scripts/verify_release.py."""

from __future__ import annotations

import gzip
import http.server
import io
import json
from pathlib import Path
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pr  # noqa: E402
import test_package_release as tpr  # noqa: E402
import verify_release as vr  # noqa: E402


def _init_temp_git_repo(root: Path, pkg_ver: str = "0.3.1", npm_ver: str = "0.3.1") -> str:
    (root / "app" / "bloodb").mkdir(parents=True)
    (root / "npm").mkdir(parents=True)
    (root / "app" / "bloodb" / "package.blood").write_text(
        f'Package {{\n    name: "bloodb"\n    version: "{pkg_ver}"\n}}\n',
        encoding="utf-8",
    )
    (root / "npm" / "package.json").write_text(
        json.dumps({"name": "@bloodb/bloodb", "version": npm_ver}, indent=2) + "\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=str(root), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True)
    subprocess.run(["git", "add", "."], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, stdout=subprocess.DEVNULL)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(root), text=True).strip()


def _build_full_release_dir(rel_dir: Path, version: str = "0.3.1") -> dict[str, Path]:
    rel_dir.mkdir(parents=True, exist_ok=True)
    bins_dir = rel_dir.parent / "bins"
    bins_dir.mkdir(parents=True, exist_ok=True)
    bins: dict[str, Path] = {}
    for plat in pr.SUPPORTED_PLATFORMS:
        b = tpr._make_fake_binary(bins_dir / f"bloodb-{plat}", plat)
        bins[plat] = b
        pr.package_release(b, version, plat, rel_dir)
    pr.aggregate_release_checksums(rel_dir, version, pr.SUPPORTED_PLATFORMS)
    return bins


class _QuietHandler(http.server.BaseHTTPRequestHandler):
    routes: dict[str, tuple[int, bytes, dict[str, str]]] = {}

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in self.routes:
            status, body, headers = self.routes[path]
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class _ThreadingTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class VerifyReleaseTests(unittest.TestCase):
    def test_verify_tag_happy_mismatch_dirty_and_version_conflict(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            head1 = _init_temp_git_repo(repo, pkg_ver="0.3.1", npm_ver="0.3.1")
            subprocess.run(["git", "tag", "v0.3.1"], cwd=str(repo), check=True)

            # Happy path via CLI
            out = subprocess.check_output(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "verify_release.py"),
                    "verify-tag",
                    "--tag",
                    "v0.3.1",
                    "--require-clean",
                    "--require-tag-commit",
                    "--repo-root",
                    str(repo),
                ],
                text=True,
            )
            info = json.loads(out)
            self.assertEqual(info["tag"], "v0.3.1")
            self.assertEqual(info["version"], "0.3.1")
            self.assertEqual(info["head_commit"], head1)
            self.assertEqual(info["tag_commit"], head1)

            # Dirty tracked file rejection
            (repo / "npm" / "package.json").write_text('{"name":"@bloodb/bloodb","version":"0.3.1","x":1}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.verify_tag(tag="v0.3.1", require_clean=True, require_tag_commit=True, repo_root=repo)

            # Commit second commit so tag != HEAD
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "second"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
            with self.assertRaises(ValueError):
                vr.verify_tag(tag="v0.3.1", require_clean=True, require_tag_commit=True, repo_root=repo)

            # Tag mismatch with package version
            with self.assertRaises(ValueError):
                vr.verify_tag(tag="v0.3.2", repo_root=repo)

            # Missing tag with require_tag_commit
            subprocess.run(["git", "tag", "-d", "v0.3.1"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
            with self.assertRaises(ValueError):
                vr.verify_tag(tag="v0.3.1", require_tag_commit=True, repo_root=repo)

            # package.blood vs npm/package.json mismatch
            (repo / "npm" / "package.json").write_text('{"name":"@bloodb/bloodb","version":"0.3.2"}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.verify_tag(repo_root=repo)

    def test_verify_assets_release_dir_and_manifest_failures(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rel_dir = root / "release"
            bins = _build_full_release_dir(rel_dir, version="0.3.1")

            # Happy path via --release-dir
            res = vr.verify_assets(version="0.3.1", release_dir=rel_dir)
            self.assertEqual(res["version"], "0.3.1")
            self.assertEqual(len(res["assets"]), 3)

            sums_path = rel_dir / "SHA256SUMS.txt"
            orig_sums = sums_path.read_text(encoding="utf-8")

            # 1. Tampered checksum
            sums_path.write_text(orig_sums.replace(orig_sums[:64], "0" * 64, 1), encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)

            # 2. Missing platform entry in SHA256SUMS.txt
            sums_lines = orig_sums.splitlines()
            sums_path.write_text("\n".join(sums_lines[:2]) + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)

            # 3. Extra entry in SHA256SUMS.txt
            sums_path.write_text(orig_sums + ("a" * 64) + "  bloodb-v0.3.1-freebsd-x64.tar.gz\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)

            # 4. Duplicate entry in SHA256SUMS.txt
            sums_path.write_text(orig_sums + sums_lines[0] + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)

            # 5. Empty line in SHA256SUMS.txt
            sums_path.write_text(sums_lines[0] + "\n\n" + "\n".join(sums_lines[1:]) + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)

            sums_path.write_text(orig_sums, encoding="utf-8")

            # 6. Wrong-arch binary inside tarball even when SHA256SUMS.txt matches!
            darwin_tgz = rel_dir / "bloodb-v0.3.1-darwin-arm64.tar.gz"
            with darwin_tgz.open("wb") as raw_out:
                with gzip.GzipFile(filename="", mode="wb", compresslevel=9, mtime=0, fileobj=raw_out) as gz:
                    with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                        for arc, src, mode in [
                            ("LICENSE", pr.REPO_ROOT / "LICENSE", 0o644),
                            ("README.md", pr.REPO_ROOT / "README.md", 0o644),
                            ("bloodb", bins["linux-x64"], 0o755),
                        ]:
                            pr.add_regular_file_to_tar(tf, src, arc, mode)
            new_sha = pr.sha256_file(darwin_tgz)
            updated_lines = []
            for line in sums_lines:
                if line.endswith("bloodb-v0.3.1-darwin-arm64.tar.gz"):
                    updated_lines.append(f"{new_sha}  bloodb-v0.3.1-darwin-arm64.tar.gz")
                else:
                    updated_lines.append(line)
            sums_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)

    def test_verify_assets_over_http_and_url_security(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rel_dir = root / "release"
            _build_full_release_dir(rel_dir, version="0.3.1")

            routes: dict[str, tuple[int, bytes, dict[str, str]]] = {
                "/ok/SHA256SUMS.txt": (200, (rel_dir / "SHA256SUMS.txt").read_bytes(), {}),
                "/redir/SHA256SUMS.txt": (302, b"", {"Location": "/ok/SHA256SUMS.txt"}),
                "/bad-scheme/SHA256SUMS.txt": (302, b"", {"Location": "file:///etc/passwd"}),
                "/bad-host/SHA256SUMS.txt": (302, b"", {"Location": "http://example.com/SHA256SUMS.txt"}),
            }
            for plat in pr.SUPPORTED_PLATFORMS:
                name = f"bloodb-v0.3.1-{plat}.tar.gz"
                data = (rel_dir / name).read_bytes()
                routes[f"/ok/{name}"] = (200, data, {})
                routes[f"/redir/{name}"] = (302, b"", {"Location": f"/ok/{name}"})

            class Handler(_QuietHandler):
                pass

            Handler.routes = routes
            server = _ThreadingTCPServer(("127.0.0.1", 0), Handler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # Happy path via local HTTP server (including 302 redirect)
                out = subprocess.check_output(
                    [
                        sys.executable,
                        str(SCRIPTS_DIR / "verify_release.py"),
                        "verify-assets",
                        "--version",
                        "0.3.1",
                        "--base-url",
                        f"{base}/redir",
                    ],
                    text=True,
                )
                summary = json.loads(out)
                self.assertEqual(summary["version"], "0.3.1")
                self.assertEqual(len(summary["assets"]), 3)

                # Non-loopback http:// rejected
                with self.assertRaises(ValueError):
                    vr.verify_assets(version="0.3.1", base_url="http://example.com/releases")
                with self.assertRaises(ValueError):
                    vr.verify_assets(version="0.3.1", base_url="http://127.0.0.1.attacker.test/releases")

                # Non-HTTP(S) redirect rejected
                with self.assertRaises(ValueError):
                    vr.verify_assets(version="0.3.1", base_url=f"{base}/bad-scheme")

                # Redirect to non-loopback HTTP rejected
                with self.assertRaises(ValueError):
                    vr.verify_assets(version="0.3.1", base_url=f"{base}/bad-host")

                # HTTPS -> HTTP downgrade redirect rejected by _SafeRedirectHandler
                handler = vr._SafeRedirectHandler(initial_https=True)
                req = urllib.request.Request("https://github.com/heishi1HUMANITY/bloodb/releases/download/v0.3.1/SHA256SUMS.txt")
                with self.assertRaises(ValueError):
                    handler.redirect_request(
                        req,
                        io.BytesIO(b""),
                        302,
                        "Found",
                        {},
                        "http://127.0.0.1:8080/SHA256SUMS.txt",
                    )
            finally:
                server.shutdown()
                server.server_close()

    def test_verify_npm_metadata(self):
        head = "a" * 40
        good_meta = {"name": "@bloodb/bloodb", "version": "0.3.1", "gitHead": head}
        self.assertEqual(vr.verify_npm_metadata(good_meta, "0.3.1", head)["version"], "0.3.1")
        self.assertEqual(vr.verify_npm_metadata({"version": "0.3.1"}, "0.3.1", None)["version"], "0.3.1")

        # Missing gitHead fails
        with self.assertRaises(ValueError):
            vr.verify_npm_metadata({"name": "@bloodb/bloodb", "version": "0.3.1"}, "0.3.1", head)

        # Mismatched gitHead fails
        with self.assertRaises(ValueError):
            vr.verify_npm_metadata({"version": "0.3.1", "gitHead": "b" * 40}, "0.3.1", head)

        # Version mismatch fails
        with self.assertRaises(ValueError):
            vr.verify_npm_metadata({"version": "0.3.0", "gitHead": head}, "0.3.1", head)


if __name__ == "__main__":
    unittest.main()
