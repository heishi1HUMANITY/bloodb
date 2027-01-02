"""Unit tests for scripts/verify_release.py."""

from __future__ import annotations

import gzip
import http.server
import io
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest import mock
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

                # HTTPS -> HTTP downgrade redirect rejected by validate_release_url
                with self.assertRaisesRegex(ValueError, "downgrade"):
                    vr.validate_release_url("http://127.0.0.1:8080/SHA256SUMS.txt", saw_https=True)

                # Missing hostname rejected (e.g. https://:443/foo)
                with self.assertRaisesRegex(ValueError, "missing host"):
                    vr.validate_release_url("https://:443/foo")
            finally:
                server.shutdown()
                server.server_close()

    def test_verify_tag_rejects_untracked_file_under_npm(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_temp_git_repo(repo, pkg_ver="0.3.1", npm_ver="0.3.1")
            subprocess.run(["git", "tag", "v0.3.1"], cwd=str(repo), check=True)

            # Untracked file outside npm/ is ignored by --require-clean
            (repo / "notes.txt").write_text("ok\n", encoding="utf-8")
            vr.verify_tag(tag="v0.3.1", require_clean=True, require_tag_commit=True, repo_root=repo)

            # Untracked file inside npm/ MUST fail --require-clean (npm publish could pack it)
            (repo / "npm" / "lib").mkdir(parents=True)
            (repo / "npm" / "lib" / "stray.cjs").write_text("console.log('stray');\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "npm/"):
                vr.verify_tag(tag="v0.3.1", require_clean=True, require_tag_commit=True, repo_root=repo)

    def test_parse_strict_sha256sums_rejects_non_canonical_formats(self):
        h = "a" * 64
        fname = "bloodb-v0.3.1-linux-x64.tar.gz"
        expected = {fname}

        # Valid canonical line
        self.assertEqual(vr.parse_strict_sha256sums(f"{h}  {fname}\n", expected), {fname: h})

        bad_inputs = [
            f"{h}  {fname}\r\n",           # CRLF
            f"{h} {fname}\n",              # 1 space
            f"{h}\t{fname}\n",             # tab
            f"{h}  *{fname}\n",            # binary asterisk
            f"{h}   {fname}\n",            # 3 spaces
            f"{h}\u00a0 {fname}\n",        # NBSP
            f"{h}  {fname}\u2028\n",       # U+2028 line separator
            f"{h}  {fname}",               # missing trailing newline
            f"{h.upper()}  {fname}\n",     # uppercase hex
        ]
        for bad in bad_inputs:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    vr.parse_strict_sha256sums(bad, expected)

    def test_verify_assets_sha_before_decompress_strict_dir_and_expected_sums(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rel_dir = root / "release"
            _build_full_release_dir(rel_dir, version="0.3.1")

            sums_path = rel_dir / "SHA256SUMS.txt"
            expected_sums_copy = root / "expected_SHA256SUMS.txt"
            expected_sums_copy.write_bytes(sums_path.read_bytes())

            # --expected-sums byte-for-byte match passes
            res = vr.verify_assets(
                version="0.3.1",
                release_dir=rel_dir,
                expected_sums_path=expected_sums_copy,
            )
            self.assertEqual(len(res["assets"]), 3)

            # --expected-sums mismatch fails
            bad_expected = root / "bad_expected_SHA256SUMS.txt"
            bad_expected.write_bytes(sums_path.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "byte-for-byte"):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir, expected_sums_path=bad_expected)

            # Unexpected file / symlink in --release-dir rejected
            stray = rel_dir / "extra.txt"
            stray.write_text("stray", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Unexpected entry"):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)
            stray.unlink()

            stray_link = rel_dir / "extra_link"
            stray_link.symlink_to(sums_path)
            with self.assertRaisesRegex(ValueError, "Unexpected entry"):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)
            stray_link.unlink()

            # Corrupt/non-gzip tarball with wrong SHA raises SHA-256 mismatch BEFORE tar/gzip read
            linux_tgz = rel_dir / "bloodb-v0.3.1-linux-x64.tar.gz"
            saved_bytes = linux_tgz.read_bytes()
            linux_tgz.write_bytes(b"NOT_GZIP_CORRUPT_DATA")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                vr.verify_assets(version="0.3.1", release_dir=rel_dir)

            # Also verify SHA-256-first and --expected-sums in --base-url mode
            routes: dict[str, tuple[int, bytes, dict[str, str]]] = {
                "/bad/SHA256SUMS.txt": (200, sums_path.read_bytes(), {}),
                "/good/SHA256SUMS.txt": (200, sums_path.read_bytes(), {}),
            }
            for plat in pr.SUPPORTED_PLATFORMS:
                name = f"bloodb-v0.3.1-{plat}.tar.gz"
                routes[f"/bad/{name}"] = (200, (rel_dir / name).read_bytes(), {})
                routes[f"/good/{name}"] = (
                    200,
                    saved_bytes if plat == "linux-x64" else (rel_dir / name).read_bytes(),
                    {},
                )
            linux_tgz.write_bytes(saved_bytes)

            class Handler(_QuietHandler):
                pass

            Handler.routes = routes
            server = _ThreadingTCPServer(("127.0.0.1", 0), Handler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                    vr.verify_assets(version="0.3.1", base_url=f"{base}/bad")

                ok_res = vr.verify_assets(
                    version="0.3.1",
                    base_url=f"{base}/good",
                    expected_sums_path=expected_sums_copy,
                )
                self.assertEqual(len(ok_res["assets"]), 3)
            finally:
                server.shutdown()
                server.server_close()

    def test_fetch_url_bytes_no_redirect_body_drain_and_status_200_enforcement(self):
        redirect_bytes_sent = 0
        final_requested = threading.Event()
        redir_finished = threading.Event()

        class _RedirectProbeHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonlocal redirect_bytes_sent
                if self.path == "/huge-redir":
                    try:
                        try:
                            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
                        except OSError:
                            pass
                        total_len = 20 * 1024 * 1024
                        self.send_response(302)
                        self.send_header("Location", "/final")
                        self.send_header("Content-Length", str(total_len))
                        self.end_headers()
                        chunk = b"R" * 65536
                        for idx in range(total_len // len(chunk)):
                            try:
                                self.wfile.write(chunk)
                                self.wfile.flush()
                                redirect_bytes_sent += len(chunk)
                            except (BrokenPipeError, ConnectionResetError, OSError):
                                break
                            # Give a non-draining client a chance to close and hit /final
                            # before kernel loopback buffers accept >2 MiB; a draining client
                            # never hits /final during the 302 read and consumes all 20 MiB.
                            if idx == 0:
                                final_requested.wait(timeout=0.05)
                    finally:
                        redir_finished.set()
                    return
                if self.path == "/final":
                    final_requested.set()
                    body = b"ok-payload"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/no-content":
                    self.send_response(204)
                    self.end_headers()
                    return
                if self.path == "/partial":
                    body = b"part"
                    self.send_response(206)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        server = _ThreadingTCPServer(("127.0.0.1", 0), _RedirectProbeHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            data = vr.fetch_url_bytes(f"{base}/huge-redir", max_bytes=1024)
            self.assertEqual(data, b"ok-payload")
            self.assertTrue(redir_finished.wait(timeout=5.0), "redirect handler thread did not terminate")
            self.assertLess(redirect_bytes_sent, 2 * 1024 * 1024)

            with self.assertRaisesRegex(ValueError, "Unexpected HTTP status 204"):
                vr.fetch_url_bytes(f"{base}/no-content", max_bytes=1024)
            with self.assertRaisesRegex(ValueError, "Unexpected HTTP status 206"):
                vr.fetch_url_bytes(f"{base}/partial", max_bytes=1024)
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

    def test_verify_npm_12_array_metadata_and_postinstall_env(self):
        head = "a" * 40
        meta_obj = {"name": "@bloodb/bloodb", "version": "0.3.2", "gitHead": head}

        # npm 12+ single-element array metadata is unwrapped and accepted
        self.assertEqual(vr.verify_npm_metadata([meta_obj], "0.3.2", head)["version"], "0.3.2")

        # Empty, multi-element, or non-object arrays fail closed
        for bad_meta in ([], [meta_obj, meta_obj], ["not-an-object"], [123]):
            with self.assertRaises(ValueError):
                vr.verify_npm_metadata(bad_meta, "0.3.2", head)

        recorded_calls: list[tuple[list[str], dict[str, str]]] = []
        host_plat = "linux-x64"

        def make_fake_run(view_payload: object, tags_payload: object = None):
            if tags_payload is None:
                tags_payload = [{"latest": "0.3.2"}]

            def fake_run(cmd, cwd=None, env=None, text=None, capture_output=None, check=False):
                recorded_calls.append((list(cmd), dict(env or {})))
                if cmd[:2] == ["npm", "view"] and "dist-tags" not in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(view_payload), stderr="")
                if cmd[:2] == ["npm", "view"] and "dist-tags" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(tags_payload), stderr="")
                if cmd[:2] == ["npm", "install"]:
                    pkg_dir = Path(cwd) / "node_modules" / "@bloodb" / "bloodb"
                    pkg_dir.mkdir(parents=True, exist_ok=True)
                    (pkg_dir / "package.json").write_text(
                        json.dumps({"name": "@bloodb/bloodb", "version": "0.3.2"}),
                        encoding="utf-8",
                    )
                    vendor_dir = pkg_dir / "vendor"
                    vendor_dir.mkdir(parents=True, exist_ok=True)
                    vb = vendor_dir / f"bloodb-{host_plat}"
                    vb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                    vb.chmod(0o755)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[:2] == ["npx", "--no-install"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="bloodb 0.3.2\n", stderr="")
                if cmd[0] == "node":
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({"ok": True, "engine": "BlooDB 0.3.2", "httpUrl": "http://127.0.0.1:12345"}) + "\n",
                        stderr="",
                    )
                raise AssertionError(f"Unexpected subprocess command: {cmd}")

            return fake_run

        with (
            mock.patch.object(pr, "detect_host_platform", return_value=host_plat),
            mock.patch.object(vr.os, "access", return_value=True),
        ):
            # Happy path with npm 12+ single-element arrays and postinstall env flags
            with mock.patch.object(vr.subprocess, "run", side_effect=make_fake_run([meta_obj])):
                summary = vr.verify_npm(version="0.3.2", expected_git_head=head)
            self.assertEqual(summary["version"], "0.3.2")
            install_envs = [e for c, e in recorded_calls if c[:2] == ["npm", "install"]]
            self.assertEqual(len(install_envs), 1)
            self.assertEqual(install_envs[0].get("npm_config_ignore_scripts"), "false")
            self.assertEqual(install_envs[0].get("npm_config_dangerously_allow_all_scripts"), "true")

            # Empty and multi-element arrays from npm view fail closed
            for bad_payload in ([], [meta_obj, meta_obj]):
                with mock.patch.object(vr.subprocess, "run", side_effect=make_fake_run(bad_payload)):
                    with self.assertRaises(ValueError):
                        vr.verify_npm(version="0.3.2", expected_git_head=head)

            # Empty and multi-element arrays from dist-tags fail closed
            for bad_tags in ([], [{"latest": "0.3.2"}, {"latest": "0.3.2"}]):
                with mock.patch.object(
                    vr.subprocess,
                    "run",
                    side_effect=make_fake_run([meta_obj], tags_payload=bad_tags),
                ):
                    with self.assertRaises(ValueError):
                        vr.verify_npm(version="0.3.2", expected_git_head=head)

    def test_verify_npm_conflict_checks_empty_view_vendor_binary_and_skip_download(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_tgz = root / "bloodb.tgz"
            fake_tgz.write_bytes(b"tgz")

            # Conflict checks for --expected-git-head
            with self.assertRaisesRegex(ValueError, "npm-tarball"):
                vr.verify_npm(version="0.3.1", expected_git_head="a" * 40, npm_tarball=fake_tgz)
            with self.assertRaisesRegex(ValueError, "skip-git-head-check"):
                vr.verify_npm(version="0.3.1", expected_git_head="a" * 40, skip_git_head_check=True)

            host_plat = pr.detect_host_platform()
            head = "a" * 40
            recorded_calls: list[tuple[list[str], dict[str, str]]] = []

            def make_fake_run(empty_view: bool = False, create_vendor: bool = True, latest_tag: str = "0.3.1"):
                def fake_run(cmd, cwd=None, env=None, text=None, capture_output=None, check=False):
                    recorded_calls.append((list(cmd), dict(env or {})))
                    if cmd[:2] == ["npm", "view"] and "dist-tags" not in cmd:
                        if empty_view:
                            return subprocess.CompletedProcess(cmd, 0, stdout="   \n", stderr="")
                        return subprocess.CompletedProcess(
                            cmd,
                            0,
                            stdout=json.dumps({"name": "@bloodb/bloodb", "version": "0.3.1", "gitHead": head}),
                            stderr="",
                        )
                    if cmd[:2] == ["npm", "view"] and "dist-tags" in cmd:
                        return subprocess.CompletedProcess(
                            cmd,
                            0,
                            stdout=json.dumps({"latest": latest_tag}),
                            stderr="",
                        )
                    if cmd[:2] == ["npm", "install"]:
                        pkg_dir = Path(cwd) / "node_modules" / "@bloodb" / "bloodb"
                        pkg_dir.mkdir(parents=True, exist_ok=True)
                        (pkg_dir / "package.json").write_text(
                            json.dumps({"name": "@bloodb/bloodb", "version": "0.3.1"}),
                            encoding="utf-8",
                        )
                        if create_vendor:
                            vendor_dir = pkg_dir / "vendor"
                            vendor_dir.mkdir(parents=True, exist_ok=True)
                            vb = vendor_dir / f"bloodb-{host_plat}"
                            vb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                            vb.chmod(0o755)
                        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                    if cmd[:2] == ["npx", "--no-install"]:
                        return subprocess.CompletedProcess(cmd, 0, stdout="bloodb 0.3.1\n", stderr="")
                    if cmd[0] == "node":
                        return subprocess.CompletedProcess(
                            cmd,
                            0,
                            stdout=json.dumps({"ok": True, "engine": "BlooDB 0.3.1", "httpUrl": "http://127.0.0.1:12345"}) + "\n",
                            stderr="",
                        )
                    raise AssertionError(f"Unexpected subprocess command: {cmd}")

                return fake_run

            # Empty npm view stdout produces descriptive RuntimeError (not raw JSONDecodeError)
            with mock.patch.object(vr.subprocess, "run", side_effect=make_fake_run(empty_view=True)):
                with self.assertRaisesRegex(RuntimeError, "empty/invalid JSON"):
                    vr.verify_npm(version="0.3.1", expected_git_head=head)

            # Non-latest dist-tag rejected unless allow_non_latest=True
            with mock.patch.object(vr.subprocess, "run", side_effect=make_fake_run(latest_tag="0.3.0")):
                with self.assertRaisesRegex(ValueError, "dist-tag 'latest'"):
                    vr.verify_npm(version="0.3.1", expected_git_head=head)

            # Missing vendor/bloodb-<host> fails even if npx/node would otherwise lazy-download
            with mock.patch.object(vr.subprocess, "run", side_effect=make_fake_run(create_vendor=False)):
                with self.assertRaisesRegex(RuntimeError, "postinstall did not install executable vendor binary"):
                    vr.verify_npm(version="0.3.1", expected_git_head=head)

            # Happy path: unversioned install, vendor binary checked, BLOODB_SKIP_DOWNLOAD=1 set on npx & node
            recorded_calls.clear()
            with mock.patch.object(vr.subprocess, "run", side_effect=make_fake_run()):
                summary = vr.verify_npm(
                    version="0.3.1",
                    expected_git_head=head,
                    download_base_url="http://127.0.0.1:9999",
                )
            self.assertEqual(summary["vendor_binary"], f"vendor/bloodb-{host_plat}")
            install_calls = [c for c, _ in recorded_calls if c[:2] == ["npm", "install"]]
            self.assertEqual(install_calls[0][-1], "@bloodb/bloodb")
            npx_envs = [e for c, e in recorded_calls if c[:2] == ["npx", "--no-install"]]
            node_envs = [e for c, e in recorded_calls if c[0] == "node"]
            self.assertEqual(npx_envs[0].get("BLOODB_SKIP_DOWNLOAD"), "1")
            self.assertNotIn("BLOODB_DOWNLOAD_BASE_URL", npx_envs[0])
            self.assertEqual(node_envs[0].get("BLOODB_SKIP_DOWNLOAD"), "1")
            self.assertNotIn("BLOODB_DOWNLOAD_BASE_URL", node_envs[0])

    def test_prepublish_gate_dry_run_and_publish_modes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            rel_dir = root / "release"
            _init_temp_git_repo(repo, pkg_ver="0.3.1", npm_ver="0.3.1")
            subprocess.run(["git", "tag", "v0.3.1"], cwd=str(repo), check=True)
            _build_full_release_dir(rel_dir, version="0.3.1")

            # 1. Dry-run offline mode passes even without release server or tag commit
            dry_env = dict(os.environ, npm_config_dry_run="true")
            dry_out = subprocess.check_output(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "verify_release.py"),
                    "prepublish-gate",
                    "--repo-root",
                    str(repo),
                ],
                env=dry_env,
                text=True,
            )
            dry_summary = json.loads(dry_out)
            self.assertEqual(dry_summary["mode"], "dry-run")
            self.assertEqual(dry_summary["tag"], "v0.3.1")

            # 2. Real publish mode (no npm_config_dry_run) enforces tag + clean + live assets
            routes: dict[str, tuple[int, bytes, dict[str, str]]] = {
                "/rel/SHA256SUMS.txt": (200, (rel_dir / "SHA256SUMS.txt").read_bytes(), {}),
            }
            for plat in pr.SUPPORTED_PLATFORMS:
                name = f"bloodb-v0.3.1-{plat}.tar.gz"
                routes[f"/rel/{name}"] = (200, (rel_dir / name).read_bytes(), {})

            class Handler(_QuietHandler):
                pass

            Handler.routes = routes
            server = _ThreadingTCPServer(("127.0.0.1", 0), Handler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                pub_env = {k: v for k, v in os.environ.items() if k.lower() != "npm_config_dry_run"}
                base_url = f"http://127.0.0.1:{port}/rel"
                pub_out = subprocess.check_output(
                    [
                        sys.executable,
                        str(SCRIPTS_DIR / "verify_release.py"),
                        "prepublish-gate",
                        "--repo-root",
                        str(repo),
                        "--base-url",
                        base_url,
                    ],
                    env=pub_env,
                    text=True,
                )
                pub_summary = json.loads(pub_out)
                self.assertEqual(pub_summary["mode"], "publish")
                self.assertEqual(len(pub_summary["assets"]), 3)

                # Untracked file inside npm/ fails publish gate
                (repo / "npm" / "stray.js").write_text("x\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "npm/"):
                    with mock.patch.dict(os.environ, pub_env, clear=True):
                        vr.prepublish_gate(repo_root=repo, base_url=base_url)
            finally:
                server.shutdown()
                server.server_close()

    def test_verify_npm_propagation_retries_backoff_and_fail_closed_parity(self):
        head = "a" * 40
        host_plat = "linux-x64"

        # Invalid retry parameters rejected immediately
        with self.assertRaisesRegex(ValueError, "--retries"):
            vr.verify_npm(version="0.3.2", expected_git_head=head, retries=-1)
        with self.assertRaisesRegex(ValueError, "--retry-delay"):
            vr.verify_npm(version="0.3.2", expected_git_head=head, retry_delay=-1.0)
        with self.assertRaisesRegex(ValueError, "--retry-backoff"):
            vr.verify_npm(version="0.3.2", expected_git_head=head, retry_backoff=0.5)

        counts = {"view": 0, "tags": 0, "install": 0}
        sleep_calls: list[float] = []

        def fake_run_transient(cmd, cwd=None, env=None, text=None, capture_output=None, check=False):
            if cmd[:2] == ["npm", "view"] and "dist-tags" not in cmd:
                counts["view"] += 1
                if counts["view"] == 1:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="E404 Not Found")
                if counts["view"] == 2:
                    return subprocess.CompletedProcess(cmd, 0, stdout="   \n", stderr="")
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps({"name": "@bloodb/bloodb", "version": "0.3.2", "gitHead": head}),
                    stderr="",
                )
            if cmd[:2] == ["npm", "view"] and "dist-tags" in cmd:
                counts["tags"] += 1
                if counts["tags"] == 1:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"latest": "0.3.1"}), stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"latest": "0.3.2"}), stderr="")
            if cmd[:2] == ["npm", "install"]:
                counts["install"] += 1
                pkg_dir = Path(cwd) / "node_modules" / "@bloodb" / "bloodb"
                if counts["install"] == 1:
                    # Leave partial state to verify retry cleans node_modules
                    pkg_dir.mkdir(parents=True, exist_ok=True)
                    (pkg_dir / "partial.tmp").write_text("stale", encoding="utf-8")
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ETARGET no matching version")
                self.assertFalse((pkg_dir / "partial.tmp").exists())
                pkg_dir.mkdir(parents=True, exist_ok=True)
                (pkg_dir / "package.json").write_text(
                    json.dumps({"name": "@bloodb/bloodb", "version": "0.3.2"}),
                    encoding="utf-8",
                )
                vendor_dir = pkg_dir / "vendor"
                vendor_dir.mkdir(parents=True, exist_ok=True)
                vb = vendor_dir / f"bloodb-{host_plat}"
                vb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                vb.chmod(0o755)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:2] == ["npx", "--no-install"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="bloodb 0.3.2\n", stderr="")
            if cmd[0] == "node":
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps({"ok": True, "engine": "BlooDB 0.3.2", "httpUrl": "http://127.0.0.1:12345"}) + "\n",
                    stderr="",
                )
            raise AssertionError(f"Unexpected command: {cmd}")

        with (
            mock.patch.object(pr, "detect_host_platform", return_value=host_plat),
            mock.patch.object(vr.os, "access", return_value=True),
            mock.patch.object(vr.time, "sleep", side_effect=sleep_calls.append),
            mock.patch.object(vr.subprocess, "run", side_effect=fake_run_transient),
        ):
            summary = vr.verify_npm(
                version="0.3.2",
                expected_git_head=head,
                retries=3,
                retry_delay=2.0,
                retry_backoff=2.0,
            )

        self.assertEqual(summary["version"], "0.3.2")
        self.assertEqual(counts, {"view": 3, "tags": 2, "install": 2})
        # view slept 2.0 then 4.0; tags slept 2.0; install slept 2.0
        self.assertEqual(sleep_calls, [2.0, 4.0, 2.0, 2.0])

        # Permanent parity failure (gitHead mismatch) must NOT retry
        sleep_calls.clear()
        view_calls = 0

        def fake_run_wrong_head(cmd, cwd=None, env=None, text=None, capture_output=None, check=False):
            nonlocal view_calls
            view_calls += 1
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({"name": "@bloodb/bloodb", "version": "0.3.2", "gitHead": "b" * 40}),
                stderr="",
            )

        with (
            mock.patch.object(vr.time, "sleep", side_effect=sleep_calls.append),
            mock.patch.object(vr.subprocess, "run", side_effect=fake_run_wrong_head),
        ):
            with self.assertRaisesRegex(ValueError, "gitHead mismatch"):
                vr.verify_npm(version="0.3.2", expected_git_head=head, retries=3, retry_delay=1.0)

        self.assertEqual(view_calls, 1)
        self.assertEqual(sleep_calls, [])

    def test_plan_and_publish_immutable_release_assets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rel_dir = root / "release"
            _build_full_release_dir(rel_dir, version="0.3.2")

            ordered_names = [
                "bloodb-v0.3.2-linux-x64.tar.gz",
                "bloodb-v0.3.2-linux-arm64.tar.gz",
                "bloodb-v0.3.2-darwin-arm64.tar.gz",
                "SHA256SUMS.txt",
            ]
            local_sums = {name: pr.sha256_file(rel_dir / name) for name in ordered_names}

            # 1. Release does not exist -> creates release without --clobber
            recorded: list[list[str]] = []

            def fake_create(cmd, text=None, capture_output=None, check=False):
                recorded.append(list(cmd))
                if cmd[:3] == ["gh", "release", "view"]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="release not found")
                if cmd[:3] == ["gh", "release", "create"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/o/r/releases/tag/v0.3.2\n", stderr="")
                raise AssertionError(f"Unexpected command: {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_create):
                res = vr.publish_release_assets(
                    tag="v0.3.2",
                    version="0.3.2",
                    release_dir=rel_dir,
                    repo="heishi1HUMANITY/bloodb",
                )
            self.assertEqual(res["action"], "created")
            self.assertEqual(res["uploaded"], ordered_names)
            self.assertEqual(res["skipped"], [])
            self.assertTrue(all("--clobber" not in c for c in recorded))

            # 2. Non-404 gh release view error (e.g. auth failure) fails closed without creating
            recorded.clear()

            def fake_auth_err(cmd, text=None, capture_output=None, check=False):
                recorded.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 401: Bad credentials")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_auth_err):
                with self.assertRaisesRegex(RuntimeError, "gh release view v0.3.2 failed"):
                    vr.publish_release_assets(tag="v0.3.2", version="0.3.2", release_dir=rel_dir)
            self.assertEqual(len(recorded), 1)

            # 3. Published release already has all matching assets (via digest) -> idempotent noop
            recorded.clear()
            all_existing_payload = {
                "tagName": "v0.3.2",
                "isDraft": False,
                "url": "https://github.com/heishi1HUMANITY/bloodb/releases/tag/v0.3.2",
                "assets": [{"name": n, "digest": f"sha256:{local_sums[n]}"} for n in ordered_names],
            }

            def fake_all_match(cmd, text=None, capture_output=None, check=False):
                recorded.append(list(cmd))
                if cmd[:3] == ["gh", "release", "view"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(all_existing_payload), stderr="")
                raise AssertionError(f"Unexpected command (should not upload or download): {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_all_match):
                res = vr.publish_release_assets(tag="v0.3.2", version="0.3.2", release_dir=rel_dir)
            self.assertEqual(res["action"], "noop_verified")
            self.assertEqual(res["uploaded"], [])
            self.assertEqual(res["skipped"], ordered_names)

            # 4. Incomplete release (missing SHA256SUMS.txt, existing assets lack digest -> download fallback)
            recorded.clear()
            partial_payload = {
                "tagName": "v0.3.2",
                "isDraft": False,
                "assets": [{"name": n} for n in ordered_names[:-1]],
            }

            def fake_partial(cmd, text=None, capture_output=None, check=False):
                recorded.append(list(cmd))
                if cmd[:3] == ["gh", "release", "view"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(partial_payload), stderr="")
                if cmd[:3] == ["gh", "release", "download"]:
                    pat = cmd[cmd.index("--pattern") + 1]
                    out_p = Path(cmd[cmd.index("--output") + 1])
                    out_p.write_bytes((rel_dir / pat).read_bytes())
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[:3] == ["gh", "release", "upload"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"Unexpected command: {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_partial):
                res = vr.publish_release_assets(tag="v0.3.2", version="0.3.2", release_dir=rel_dir)
            self.assertEqual(res["action"], "uploaded_missing")
            self.assertEqual(res["uploaded"], ["SHA256SUMS.txt"])
            self.assertEqual(res["skipped"], ordered_names[:-1])
            upload_cmds = [c for c in recorded if c[:3] == ["gh", "release", "upload"]]
            self.assertEqual(len(upload_cmds), 1)
            self.assertNotIn("--clobber", upload_cmds[0])
            self.assertIn(str(rel_dir / "SHA256SUMS.txt"), upload_cmds[0])

            # 5. Published release has mismatched checksum -> fail closed, never upload
            recorded.clear()
            mismatch_payload = {
                "tagName": "v0.3.2",
                "isDraft": False,
                "assets": [
                    {"name": ordered_names[0], "digest": f"sha256:{'0' * 64}"},
                ],
            }

            def fake_mismatch(cmd, text=None, capture_output=None, check=False):
                recorded.append(list(cmd))
                if cmd[:3] == ["gh", "release", "view"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(mismatch_payload), stderr="")
                raise AssertionError(f"Must fail closed before calling: {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_mismatch):
                with self.assertRaisesRegex(ValueError, "Refusing to overwrite existing published release asset"):
                    vr.publish_release_assets(tag="v0.3.2", version="0.3.2", release_dir=rel_dir)

            # 6. Draft release with mismatched checksum -> also fails closed without --clobber
            draft_mismatch_payload = {
                "tagName": "v0.3.2",
                "isDraft": True,
                "assets": [
                    {"name": ordered_names[0], "digest": f"sha256:{'f' * 64}"},
                ],
            }

            def fake_draft_mismatch(cmd, text=None, capture_output=None, check=False):
                if cmd[:3] == ["gh", "release", "view"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(draft_mismatch_payload), stderr="")
                raise AssertionError(f"Must fail closed before calling: {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_draft_mismatch):
                with self.assertRaisesRegex(ValueError, "Refusing to overwrite existing draft release asset"):
                    vr.publish_release_assets(tag="v0.3.2", version="0.3.2", release_dir=rel_dir)

    def test_publish_release_assets_with_notes_file_and_fail_closed_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rel_dir = root / "release"
            _build_full_release_dir(rel_dir, version="1.2.0")

            notes_file = root / "release-notes.md"
            notes_file.write_text("### Features\n- Added release notes extraction (#99)\n", encoding="utf-8")

            recorded: list[list[str]] = []

            def fake_create(cmd, text=None, capture_output=None, check=False):
                recorded.append(list(cmd))
                if cmd[:3] == ["gh", "release", "view"]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="release not found")
                if cmd[:3] == ["gh", "release", "create"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/o/r/releases/tag/v1.2.0\n", stderr="")
                raise AssertionError(f"Unexpected command: {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_create):
                res = vr.publish_release_assets(
                    tag="v1.2.0",
                    version="1.2.0",
                    release_dir=rel_dir,
                    notes_file=notes_file,
                    repo="heishi1HUMANITY/bloodb",
                )
            self.assertEqual(res["action"], "created")
            self.assertEqual(res["notes_source"], "file")
            create_cmds = [c for c in recorded if c[:3] == ["gh", "release", "create"]]
            self.assertEqual(len(create_cmds), 1)
            self.assertIn("--notes-file", create_cmds[0])
            self.assertIn(str(notes_file), create_cmds[0])
            self.assertNotIn("--generate-notes", create_cmds[0])

            # Missing notes file fails closed before invoking gh
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaises(FileNotFoundError):
                    vr.publish_release_assets(
                        tag="v1.2.0",
                        version="1.2.0",
                        release_dir=rel_dir,
                        notes_file=root / "missing.md",
                    )
            mock_run.assert_not_called()

            # Empty notes file fails closed before invoking gh
            empty_notes = root / "empty.md"
            empty_notes.write_text("   \n\n", encoding="utf-8")
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaisesRegex(ValueError, "empty"):
                    vr.publish_release_assets(
                        tag="v1.2.0",
                        version="1.2.0",
                        release_dir=rel_dir,
                        notes_file=empty_notes,
                    )
            mock_run.assert_not_called()

            # Symlinked notes file fails closed before invoking gh
            link_notes = root / "notes-link.md"
            link_notes.symlink_to(notes_file)
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaisesRegex(ValueError, "symlink"):
                    vr.publish_release_assets(
                        tag="v1.2.0",
                        version="1.2.0",
                        release_dir=rel_dir,
                        notes_file=link_notes,
                    )
            mock_run.assert_not_called()

    def test_verify_tag_rejects_prerelease_when_requested(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_temp_git_repo(repo, pkg_ver="0.4.0-rc.1", npm_ver="0.4.0-rc.1")
            subprocess.run(["git", "tag", "v0.4.0-rc.1"], cwd=str(repo), check=True)

            # Without reject_prerelease, matching prerelease tag still resolves
            info = vr.verify_tag(tag="v0.4.0-rc.1", require_tag_commit=True, repo_root=repo)
            self.assertEqual(info["tag"], "v0.4.0-rc.1")

            # With reject_prerelease=True, prerelease tag is rejected immediately
            with self.assertRaisesRegex(ValueError, "prerelease"):
                vr.verify_tag(
                    tag="v0.4.0-rc.1",
                    require_tag_commit=True,
                    reject_prerelease=True,
                    repo_root=repo,
                )

            # CLI --reject-prerelease also exits non-zero on prerelease tags
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "verify_release.py"),
                    "verify-tag",
                    "--tag",
                    "v0.4.0-rc.1",
                    "--require-tag-commit",
                    "--reject-prerelease",
                    "--repo-root",
                    str(repo),
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("prerelease", proc.stderr.lower())

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_temp_git_repo(repo, pkg_ver="0.4.0", npm_ver="0.4.0")
            subprocess.run(["git", "tag", "v0.4.0"], cwd=str(repo), check=True)

            # Stable tag passes with reject_prerelease=True
            info = vr.verify_tag(
                tag="v0.4.0",
                require_tag_commit=True,
                reject_prerelease=True,
                repo_root=repo,
            )
            self.assertEqual(info["tag"], "v0.4.0")
            self.assertEqual(info["version"], "0.4.0")

            # Prerelease tag input against stable package is also rejected
            with self.assertRaisesRegex(ValueError, "prerelease"):
                vr.verify_tag(
                    tag="v0.4.0-rc.1",
                    reject_prerelease=True,
                    repo_root=repo,
                )

    def test_publish_npm_package_idempotent_branches_with_mocked_registry(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            head = _init_temp_git_repo(repo, pkg_ver="0.4.0", npm_ver="0.4.0")
            subprocess.run(["git", "tag", "v0.4.0"], cwd=str(repo), check=True)
            npm_dir = repo / "npm"

            # 1. Confirmed E404 absence (JSON error payload) -> runs npm publish
            recorded: list[tuple[list[str], str]] = []

            def fake_absent_json(cmd, cwd=None, text=None, capture_output=None, check=False):
                recorded.append((list(cmd), str(cwd)))
                if cmd[:2] == ["npm", "view"]:
                    return subprocess.CompletedProcess(
                        cmd,
                        1,
                        stdout=json.dumps({"error": {"code": "E404", "summary": "No match found for version 0.4.0"}}),
                        stderr="npm error code E404\n",
                    )
                if cmd[:2] == ["npm", "publish"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="+ @bloodb/bloodb@0.4.0\n", stderr="")
                raise AssertionError(f"Unexpected command: {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_absent_json):
                res = vr.publish_npm_package(version="0.4.0", expected_git_head=head, repo_root=repo)
            self.assertEqual(res["action"], "published")
            self.assertEqual(res["version"], "0.4.0")
            self.assertEqual(res["expected_git_head"], head)
            self.assertEqual(len(recorded), 2)
            self.assertEqual(recorded[0][0], ["npm", "view", "@bloodb/bloodb@0.4.0", "--json"])
            self.assertEqual(recorded[1][0], ["npm", "publish", "--access", "public", "--provenance"])
            self.assertEqual(Path(recorded[1][1]), npm_dir)

            # 2. Confirmed E404 absence (stderr-only E404) -> runs npm publish
            recorded.clear()

            def fake_absent_stderr(cmd, cwd=None, text=None, capture_output=None, check=False):
                recorded.append((list(cmd), str(cwd)))
                if cmd[:2] == ["npm", "view"]:
                    return subprocess.CompletedProcess(
                        cmd,
                        1,
                        stdout="",
                        stderr="npm error code E404\nnpm error 404 Not Found - GET https://registry.npmjs.org/@bloodb%2fbloodb\n",
                    )
                if cmd[:2] == ["npm", "publish"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"Unexpected command: {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_absent_stderr):
                res = vr.publish_npm_package(version="0.4.0", expected_git_head=head, repo_root=repo)
            self.assertEqual(res["action"], "published")
            self.assertEqual(len(recorded), 2)

            # 3. Already published with matching version and gitHead (dict and npm 12+ single-element array) -> skips publish
            for existing_payload in (
                {"name": "@bloodb/bloodb", "version": "0.4.0", "gitHead": head},
                [{"name": "@bloodb/bloodb", "version": "0.4.0", "gitHead": head}],
            ):
                recorded.clear()

                def fake_already_published(cmd, cwd=None, text=None, capture_output=None, check=False, payload=existing_payload):
                    recorded.append((list(cmd), str(cwd)))
                    if cmd[:2] == ["npm", "view"]:
                        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
                    raise AssertionError(f"Must not call {cmd} when version+gitHead already match")

                with mock.patch.object(vr.subprocess, "run", side_effect=fake_already_published):
                    res = vr.publish_npm_package(version="0.4.0", expected_git_head=head, repo_root=repo)
                self.assertEqual(res["action"], "skipped_already_published")
                self.assertEqual(res["published_git_head"], head)
                self.assertEqual(len(recorded), 1)

            # 4. Already published with mismatched gitHead, missing gitHead, or mismatched version -> fail closed, no publish
            mismatch_cases = [
                ({"name": "@bloodb/bloodb", "version": "0.4.0", "gitHead": "b" * 40}, "gitHead mismatch"),
                ({"name": "@bloodb/bloodb", "version": "0.4.0"}, "missing gitHead"),
                ({"name": "@bloodb/bloodb", "version": "0.3.9", "gitHead": head}, "version mismatch"),
                ([], "single-element array"),
                (
                    [
                        {"name": "@bloodb/bloodb", "version": "0.4.0", "gitHead": head},
                        {"name": "@bloodb/bloodb", "version": "0.4.0", "gitHead": head},
                    ],
                    "single-element array",
                ),
            ]
            for payload, expected_err in mismatch_cases:
                with self.subTest(expected_err=expected_err, payload=payload):
                    def fake_mismatch(cmd, cwd=None, text=None, capture_output=None, check=False, p=payload):
                        if cmd[:2] == ["npm", "view"]:
                            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(p), stderr="")
                        raise AssertionError(f"Must fail closed before calling {cmd}")

                    with mock.patch.object(vr.subprocess, "run", side_effect=fake_mismatch):
                        with self.assertRaisesRegex(ValueError, expected_err):
                            vr.publish_npm_package(version="0.4.0", expected_git_head=head, repo_root=repo)

            # 5. Inconclusive lookups -> fail closed (RuntimeError), never call npm publish
            inconclusive_cases = [
                ("http_503_json", 1, json.dumps({"error": {"code": "E503", "summary": "Service Unavailable"}}), "npm error code E503"),
                ("auth_401_json", 1, json.dumps({"error": {"code": "E401", "summary": "Unauthorized"}}), ""),
                ("rate_limit_429", 1, "", "npm error code E429\nnpm error 429 Too Many Requests"),
                ("dns_enotfound", 1, "", "npm error code ENOTFOUND\nnpm error network request failed"),
                ("unknown_exit_1", 1, "", "something went wrong"),
                ("exit_0_empty", 0, "   \n", ""),
                ("exit_0_bad_json", 0, "{not-valid-json", ""),
                ("exit_0_error_obj", 0, json.dumps({"error": {"code": "E500"}}), ""),
            ]
            for label, rc, out, err in inconclusive_cases:
                with self.subTest(label=label):
                    def fake_inconclusive(cmd, cwd=None, text=None, capture_output=None, check=False, _rc=rc, _out=out, _err=err):
                        if cmd[:2] == ["npm", "view"]:
                            return subprocess.CompletedProcess(cmd, _rc, stdout=_out, stderr=_err)
                        raise AssertionError(f"Must fail closed on inconclusive lookup before calling {cmd}")

                    with mock.patch.object(vr.subprocess, "run", side_effect=fake_inconclusive):
                        with self.assertRaisesRegex(RuntimeError, "Inconclusive npm registry lookup"):
                            vr.publish_npm_package(version="0.4.0", expected_git_head=head, repo_root=repo)

            # 6. Prerelease version rejected before invoking npm
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaisesRegex(ValueError, "prerelease"):
                    vr.publish_npm_package(version="0.4.0-rc.1", expected_git_head=head, repo_root=repo)
            mock_run.assert_not_called()

            # 7. npm publish failure propagates as RuntimeError
            def fake_publish_fail(cmd, cwd=None, text=None, capture_output=None, check=False):
                if cmd[:2] == ["npm", "view"]:
                    return subprocess.CompletedProcess(
                        cmd,
                        1,
                        stdout=json.dumps({"error": {"code": "E404", "summary": "Not found"}}),
                        stderr="",
                    )
                if cmd[:2] == ["npm", "publish"]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="npm error E403 Forbidden")
                raise AssertionError(f"Unexpected command: {cmd}")

            with mock.patch.object(vr.subprocess, "run", side_effect=fake_publish_fail):
                with self.assertRaisesRegex(RuntimeError, "npm publish @bloodb/bloodb@0.4.0 failed"):
                    vr.publish_npm_package(version="0.4.0", expected_git_head=head, repo_root=repo)

            # 8. Local package.json version mismatch -> fails before invoking npm (no view or publish)
            stale_npm_dir = repo / "npm-stale-version"
            stale_npm_dir.mkdir()
            (stale_npm_dir / "package.json").write_text(
                json.dumps({"name": "@bloodb/bloodb", "version": "0.3.2"}, indent=2) + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaisesRegex(ValueError, "npm package.json version mismatch"):
                    vr.publish_npm_package(
                        version="0.4.0",
                        package_name="@bloodb/bloodb",
                        expected_git_head=head,
                        npm_dir=stale_npm_dir,
                        repo_root=repo,
                    )
            mock_run.assert_not_called()

            # 9. Local package.json name mismatch -> fails before invoking npm (no view or publish)
            wrong_name_dir = repo / "npm-wrong-name"
            wrong_name_dir.mkdir()
            (wrong_name_dir / "package.json").write_text(
                json.dumps({"name": "@other/bloodb", "version": "0.4.0"}, indent=2) + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaisesRegex(ValueError, "npm package.json name mismatch"):
                    vr.publish_npm_package(
                        version="0.4.0",
                        package_name="@bloodb/bloodb",
                        expected_git_head=head,
                        npm_dir=wrong_name_dir,
                        repo_root=repo,
                    )
            mock_run.assert_not_called()

            # Also verify querying a custom package_name against default @bloodb/bloodb manifest fails
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaisesRegex(ValueError, "npm package.json name mismatch"):
                    vr.publish_npm_package(
                        version="0.4.0",
                        package_name="@other/bloodb",
                        expected_git_head=head,
                        repo_root=repo,
                    )
            mock_run.assert_not_called()

            # 10. Missing or invalid package.json -> fails before invoking npm
            empty_npm_dir = repo / "npm-missing-manifest"
            empty_npm_dir.mkdir()
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaises(FileNotFoundError):
                    vr.publish_npm_package(
                        version="0.4.0",
                        expected_git_head=head,
                        npm_dir=empty_npm_dir,
                        repo_root=repo,
                    )
            mock_run.assert_not_called()

            bad_json_dir = repo / "npm-bad-json"
            bad_json_dir.mkdir()
            (bad_json_dir / "package.json").write_text("{not-json", encoding="utf-8")
            with mock.patch.object(vr.subprocess, "run") as mock_run:
                with self.assertRaisesRegex(ValueError, "Invalid JSON"):
                    vr.publish_npm_package(
                        version="0.4.0",
                        expected_git_head=head,
                        npm_dir=bad_json_dir,
                        repo_root=repo,
                    )
            mock_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
