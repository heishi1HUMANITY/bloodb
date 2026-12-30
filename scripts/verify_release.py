#!/usr/bin/env python3
"""Verify BlooDB release tags, GitHub Release assets, and published npm packages."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pr  # noqa: E402

REPO_ROOT = pr.REPO_ROOT

MAX_SUMS_BYTES = 1 * 1024 * 1024
MAX_TARBALL_BYTES = 64 * 1024 * 1024
MAX_REDIRECTS = 5
DEFAULT_TIMEOUT_SECONDS = 30
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_BASE_URL_TEMPLATE = "https://github.com/heishi1HUMANITY/bloodb/releases/download/v{version}"
DEFAULT_NPM_PACKAGE = "@bloodb/bloodb"


def read_versions(repo_root: Path = REPO_ROOT) -> str:
    pkg_ver = pr.read_package_version(repo_root)
    if not pr.SEMVER_RE.fullmatch(pkg_ver):
        raise ValueError(f"Invalid version in app/bloodb/package.blood: {pkg_ver!r}")

    npm_pkg_path = repo_root / "npm" / "package.json"
    if not npm_pkg_path.is_file():
        raise FileNotFoundError(f"npm/package.json not found: {npm_pkg_path}")
    npm_data = json.loads(npm_pkg_path.read_text(encoding="utf-8"))
    npm_ver = npm_data.get("version")
    if not isinstance(npm_ver, str) or not pr.SEMVER_RE.fullmatch(npm_ver):
        raise ValueError(f"Invalid version in {npm_pkg_path}: {npm_ver!r}")

    if pkg_ver != npm_ver:
        raise ValueError(
            f"Version mismatch between app/bloodb/package.blood ({pkg_ver}) and npm/package.json ({npm_ver})"
        )
    return pkg_ver


def _run_git(repo_root: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def _git_rev_parse(repo_root: Path, ref: str, required: bool = True) -> str | None:
    proc = _run_git(repo_root, ["rev-parse", "--verify", ref], check=False)
    if proc.returncode != 0:
        if required:
            err_msg = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
            raise ValueError(f"Failed to resolve git ref '{ref}' in {repo_root}: {err_msg}")
        return None
    return proc.stdout.strip()


def verify_tag(
    tag: str | None = None,
    require_clean: bool = False,
    require_tag_commit: bool = False,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    version = read_versions(repo_root)
    resolved_tag = tag.strip() if tag and tag.strip() else f"v{version}"
    expected_tag = f"v{version}"
    if resolved_tag != expected_tag:
        raise ValueError(f"Release tag '{resolved_tag}' does not match package version '{expected_tag}'")

    if require_clean:
        status_proc = _run_git(repo_root, ["status", "--porcelain", "--untracked-files=no"], check=False)
        if status_proc.returncode != 0:
            raise RuntimeError(f"git status failed in {repo_root}: {status_proc.stderr.strip()}")
        if status_proc.stdout.strip():
            raise ValueError(
                f"Repository {repo_root} has uncommitted tracked changes:\n{status_proc.stdout.strip()}"
            )

    head_commit = _git_rev_parse(repo_root, "HEAD^{commit}", required=True)
    assert head_commit is not None
    tag_commit = _git_rev_parse(repo_root, f"refs/tags/{resolved_tag}^{{commit}}", required=require_tag_commit)
    if require_tag_commit and tag_commit != head_commit:
        raise ValueError(
            f"Tag '{resolved_tag}' resolves to {tag_commit}, which does not match HEAD {head_commit}"
        )

    return {
        "tag": resolved_tag,
        "version": version,
        "head_commit": head_commit,
        "tag_commit": tag_commit,
    }


def validate_release_url(raw_url: str, saw_https: bool = False) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(raw_url)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError(f"Unsupported download URL scheme {parsed.scheme!r} in {raw_url!r}")
    if not parsed.netloc:
        raise ValueError(f"Download URL is missing host: {raw_url!r}")
    if saw_https and scheme != "https":
        raise ValueError(f"Refusing HTTPS to HTTP downgrade redirect: {raw_url!r}")
    host = (parsed.hostname or "").lower().strip("[]")
    if scheme == "http" and host not in LOOPBACK_HOSTS:
        raise ValueError(f"Refusing insecure non-loopback HTTP URL: {raw_url!r}")
    return parsed


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, initial_https: bool, max_redirects: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self.saw_https = initial_https
        self.max_redirects = max_redirects
        self.redirect_count = 0

    def _validate_redirect(self, req, headers) -> None:
        self.redirect_count += 1
        if self.redirect_count > self.max_redirects:
            raise ValueError(f"Too many redirects (>{self.max_redirects}) downloading {req.full_url}")
        newurl = headers.get("location") or headers.get("uri")
        if not newurl:
            raise ValueError(f"Redirect missing Location header from {req.full_url}")
        req_scheme = urllib.parse.urlparse(req.full_url).scheme.lower()
        if req_scheme == "https":
            self.saw_https = True
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        parsed = validate_release_url(resolved_url, saw_https=self.saw_https)
        if parsed.scheme.lower() == "https":
            self.saw_https = True

    def http_error_302(self, req, fp, code, msg, headers):  # type: ignore[override]
        try:
            self._validate_redirect(req, headers)
        except Exception:
            fp.close()
            raise
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        req_scheme = urllib.parse.urlparse(req.full_url).scheme.lower()
        if req_scheme == "https":
            self.saw_https = True
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        parsed = validate_release_url(resolved_url, saw_https=self.saw_https)
        if parsed.scheme.lower() == "https":
            self.saw_https = True
        return super().redirect_request(req, fp, code, msg, headers, resolved_url)


def fetch_url_bytes(url: str, max_bytes: int, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> bytes:
    parsed = validate_release_url(url, saw_https=False)
    handler = _SafeRedirectHandler(initial_https=(parsed.scheme.lower() == "https"))
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "bloodb-verify-release/1.0",
            "Accept": "application/octet-stream, text/plain, */*",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        content_len_raw = resp.headers.get("Content-Length")
        if content_len_raw is not None:
            try:
                content_len = int(content_len_raw)
            except ValueError:
                content_len = -1
            if content_len > max_bytes:
                raise ValueError(f"Response from {url} exceeds byte cap ({content_len} > {max_bytes})")

        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Response from {url} exceeded byte cap ({max_bytes} bytes)")
            chunks.append(chunk)
        return b"".join(chunks)


def parse_strict_sha256sums(text: str, expected_filenames: set[str]) -> dict[str, str]:
    lines = text.splitlines()
    if not lines:
        raise ValueError("SHA256SUMS.txt is empty")

    entries: dict[str, str] = {}
    for lineno, raw_line in enumerate(lines, 1):
        if not raw_line:
            raise ValueError(f"Empty line {lineno} in SHA256SUMS.txt")
        m = pr.SUM_LINE_RE.fullmatch(raw_line)
        if not m:
            raise ValueError(f"Malformed line {lineno} in SHA256SUMS.txt: {raw_line!r}")
        digest = m.group(1).lower()
        filename = m.group(2)
        if filename in entries:
            raise ValueError(f"Duplicate filename in SHA256SUMS.txt: {filename!r}")
        entries[filename] = digest

    if set(entries.keys()) != expected_filenames:
        missing = sorted(expected_filenames - set(entries.keys()))
        extra = sorted(set(entries.keys()) - expected_filenames)
        raise ValueError(f"SHA256SUMS.txt filenames mismatch (missing={missing}, extra={extra})")
    return entries


def verify_assets(
    version: str | None = None,
    platforms: tuple[str, ...] | list[str] = pr.SUPPORTED_PLATFORMS,
    release_dir: Path | None = None,
    base_url: str | None = None,
    check_git_tag: bool = False,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    if release_dir is not None and base_url is not None:
        raise ValueError("Pass either --release-dir or --base-url, not both")

    clean_version = pr._normalize_clean_version(version.strip() if version and version.strip() else pr.read_package_version(repo_root))
    valid_platforms = pr._validate_platforms_list(platforms)

    tag_info: dict[str, object] | None = None
    if check_git_tag:
        tag_info = verify_tag(
            tag=f"v{clean_version}",
            require_clean=True,
            require_tag_commit=True,
            repo_root=repo_root,
        )

    expected_map = {f"bloodb-v{clean_version}-{plat}.tar.gz": plat for plat in valid_platforms}
    assets: list[dict[str, object]] = []

    if release_dir is not None:
        if release_dir.is_symlink():
            raise ValueError(f"Release directory must not be a symlink: {release_dir}")
        if not release_dir.exists():
            raise FileNotFoundError(f"Release directory not found: {release_dir}")
        if not release_dir.is_dir():
            raise ValueError(f"Release path is not a directory: {release_dir}")

        sums_path = release_dir / "SHA256SUMS.txt"
        if sums_path.is_symlink():
            raise ValueError(f"Refusing symlinked SHA256SUMS.txt: {sums_path}")
        if not sums_path.is_file():
            raise FileNotFoundError(f"SHA256SUMS.txt not found: {sums_path}")
        if sums_path.stat().st_size > MAX_SUMS_BYTES:
            raise ValueError(f"SHA256SUMS.txt exceeds byte cap ({MAX_SUMS_BYTES} bytes): {sums_path}")

        sums = parse_strict_sha256sums(sums_path.read_text(encoding="utf-8"), set(expected_map.keys()))
        for tarball_name in sorted(expected_map):
            plat = expected_map[tarball_name]
            tarball_path = release_dir / tarball_name
            if tarball_path.is_symlink():
                raise ValueError(f"Release tarball must not be a symlink: {tarball_path}")
            if not tarball_path.is_file():
                raise FileNotFoundError(f"Release tarball not found: {tarball_path}")
            if tarball_path.stat().st_size > MAX_TARBALL_BYTES:
                raise ValueError(f"Release tarball exceeds byte cap ({MAX_TARBALL_BYTES} bytes): {tarball_path}")
            info = pr.inspect_release_tarball(tarball_path, expected_platform=plat)
            actual_sha = str(info["sha256"])
            if actual_sha != sums[tarball_name]:
                raise ValueError(
                    f"SHA-256 mismatch for {tarball_name}: manifest={sums[tarball_name]}, actual={actual_sha}"
                )
            assets.append(
                {
                    "platform": plat,
                    "tarball_name": info["tarball_name"],
                    "compressed_bytes": info["compressed_bytes"],
                    "uncompressed_binary_bytes": info["uncompressed_binary_bytes"],
                    "sha256": actual_sha,
                }
            )
        source = str(release_dir)
    else:
        resolved_base = (base_url.strip() if base_url and base_url.strip() else DEFAULT_BASE_URL_TEMPLATE.format(version=clean_version)).rstrip("/")
        validate_release_url(resolved_base, saw_https=False)
        sums_bytes = fetch_url_bytes(f"{resolved_base}/SHA256SUMS.txt", max_bytes=MAX_SUMS_BYTES)
        sums = parse_strict_sha256sums(sums_bytes.decode("utf-8"), set(expected_map.keys()))

        with tempfile.TemporaryDirectory(prefix="bloodb-verify-assets-") as td:
            tmp_dir = Path(td)
            for tarball_name in sorted(expected_map):
                plat = expected_map[tarball_name]
                tarball_bytes = fetch_url_bytes(f"{resolved_base}/{tarball_name}", max_bytes=MAX_TARBALL_BYTES)
                tmp_tarball = tmp_dir / tarball_name
                tmp_tarball.write_bytes(tarball_bytes)
                info = pr.inspect_release_tarball(tmp_tarball, expected_platform=plat)
                actual_sha = str(info["sha256"])
                if actual_sha != sums[tarball_name]:
                    raise ValueError(
                        f"SHA-256 mismatch for {tarball_name}: manifest={sums[tarball_name]}, actual={actual_sha}"
                    )
                assets.append(
                    {
                        "platform": plat,
                        "tarball_name": info["tarball_name"],
                        "compressed_bytes": info["compressed_bytes"],
                        "uncompressed_binary_bytes": info["uncompressed_binary_bytes"],
                        "sha256": actual_sha,
                    }
                )
        source = resolved_base

    result: dict[str, object] = {
        "version": clean_version,
        "platforms": valid_platforms,
        "source": source,
        "assets": assets,
    }
    if tag_info is not None:
        result["tag_verification"] = tag_info
    return result


def verify_npm_metadata(
    meta: dict[str, object],
    expected_version: str,
    expected_git_head: str | None,
) -> dict[str, object]:
    if not isinstance(meta, dict):
        raise ValueError("npm metadata must be a JSON object")
    actual_ver = meta.get("version")
    if actual_ver != expected_version:
        raise ValueError(f"npm package version mismatch: expected {expected_version!r}, got {actual_ver!r}")
    if expected_git_head:
        actual_head = meta.get("gitHead")
        if not isinstance(actual_head, str) or not actual_head:
            raise ValueError(f"npm metadata missing gitHead (expected {expected_git_head!r})")
        if actual_head != expected_git_head:
            raise ValueError(
                f"npm metadata gitHead mismatch: expected {expected_git_head!r}, got {actual_head!r}"
            )
    return meta


def _build_stripped_npm_env(
    home_dir: Path,
    cache_dir: Path,
    download_base_url: str | None = None,
) -> dict[str, str]:
    raw_path = os.environ.get("PATH", "")
    kept_segments: list[str] = []
    for seg in raw_path.split(os.pathsep):
        if not seg:
            continue
        seg_path = Path(seg)
        if ".blood" in seg or seg_path.name == "blood":
            continue
        if (seg_path / "blood").exists():
            continue
        kept_segments.append(seg)

    env: dict[str, str] = {}
    for k, v in os.environ.items():
        if k.lower().startswith("npm_config_"):
            continue
        if k in (
            "NODE_AUTH_TOKEN",
            "BLOODB_BIN",
            "BLOODB_SKIP_DOWNLOAD",
            "BLOODB_DOWNLOAD_BASE_URL",
            "BLOODB_ALLOW_INSECURE_DOWNLOAD",
            "GATEWAY_INTERFACE",
            "BLOODB_DATA_DIR",
            "BLOODB_API_KEY",
        ):
            continue
        env[k] = v

    env["PATH"] = os.pathsep.join(kept_segments)
    env["HOME"] = str(home_dir)
    env["npm_config_cache"] = str(cache_dir)
    env["npm_config_userconfig"] = "/dev/null"
    env["npm_config_update_notifier"] = "false"
    env["npm_config_audit"] = "false"
    env["npm_config_fund"] = "false"
    if download_base_url:
        env["BLOODB_DOWNLOAD_BASE_URL"] = download_base_url
    return env


def verify_npm(
    version: str | None = None,
    package_name: str = DEFAULT_NPM_PACKAGE,
    expected_git_head: str | None = None,
    skip_git_head_check: bool = False,
    npm_tarball: Path | None = None,
    download_base_url: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    clean_version = pr._normalize_clean_version(version.strip() if version and version.strip() else pr.read_package_version(repo_root))

    resolved_git_head: str | None = None
    if not npm_tarball and not skip_git_head_check:
        if expected_git_head and expected_git_head.strip():
            resolved_git_head = expected_git_head.strip()
        else:
            resolved_git_head = _git_rev_parse(repo_root, f"refs/tags/v{clean_version}^{{commit}}", required=True)

    with tempfile.TemporaryDirectory(prefix="bloodb-verify-npm-") as td:
        tmp_root = Path(td)
        proj_dir = tmp_root / "proj"
        fake_home = tmp_root / "home"
        npm_cache = tmp_root / "npm-cache"
        proj_dir.mkdir(parents=True)
        fake_home.mkdir(parents=True)
        npm_cache.mkdir(parents=True)

        env = _build_stripped_npm_env(fake_home, npm_cache, download_base_url=download_base_url)
        if shutil.which("blood", path=env["PATH"]) is not None:
            raise RuntimeError("Failed to strip 'blood' from consumer PATH")

        metadata_verified = False
        if npm_tarball is None:
            view_proc = subprocess.run(
                ["npm", "view", f"{package_name}@{clean_version}", "--json"],
                cwd=str(proj_dir),
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            if view_proc.returncode != 0:
                raise RuntimeError(
                    f"npm view {package_name}@{clean_version} failed (exit {view_proc.returncode}): {view_proc.stderr.strip()}"
                )
            meta = json.loads(view_proc.stdout)
            verify_npm_metadata(meta, clean_version, resolved_git_head)
            metadata_verified = True
            install_spec = f"{package_name}@{clean_version}"
        else:
            if not npm_tarball.is_file():
                raise FileNotFoundError(f"npm tarball not found: {npm_tarball}")
            install_spec = str(npm_tarball.resolve())

        (proj_dir / "package.json").write_text(
            json.dumps({"name": "bloodb-verify-npm-consumer", "version": "1.0.0", "private": True}, indent=2),
            encoding="utf-8",
        )

        install_proc = subprocess.run(
            ["npm", "install", "-D", "--no-audit", "--no-fund", install_spec],
            cwd=str(proj_dir),
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        if install_proc.returncode != 0:
            raise RuntimeError(
                f"npm install {install_spec} failed (exit {install_proc.returncode}): {install_proc.stderr.strip() or install_proc.stdout.strip()}"
            )

        cli_proc = subprocess.run(
            ["npx", "--no-install", "bloodb", "--version"],
            cwd=str(proj_dir),
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        if cli_proc.returncode != 0:
            raise RuntimeError(
                f"npx --no-install bloodb --version failed (exit {cli_proc.returncode}): {cli_proc.stderr.strip()}"
            )
        cli_version = cli_proc.stdout.strip()
        expected_cli_version = f"bloodb {clean_version}"
        if cli_version != expected_cli_version:
            raise ValueError(f"Unexpected CLI --version output: {cli_version!r} (expected {expected_cli_version!r})")

        esm_script = f"""
import assert from "node:assert/strict";
import {{ start }} from {json.dumps(package_name)};

const db = await start();
try {{
  const res = await fetch(db.httpUrl + "/health");
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(body.result.engine, {json.dumps(f"BlooDB {clean_version}")});
  console.log(JSON.stringify({{ ok: body.ok, engine: body.result.engine, httpUrl: db.httpUrl }}));
}} finally {{
  await db.stop();
}}
"""
        node_proc = subprocess.run(
            ["node", "--input-type=module", "-e", esm_script],
            cwd=str(proj_dir),
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        if node_proc.returncode != 0:
            raise RuntimeError(
                f"Node ESM smoke test failed (exit {node_proc.returncode}): {node_proc.stderr.strip() or node_proc.stdout.strip()}"
            )
        health_summary = json.loads(node_proc.stdout.strip().splitlines()[-1])

    return {
        "package_name": package_name,
        "version": clean_version,
        "expected_git_head": resolved_git_head,
        "metadata_verified": metadata_verified,
        "cli_version": cli_version,
        "health": health_summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify BlooDB release tags, assets, and published npm packages")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    p_tag = subparsers.add_parser("verify-tag", help="Verify git tag and package.blood/npm version parity")
    p_tag.add_argument("--tag", default="", help="Git release tag (defaults to v<package.blood version>)")
    p_tag.add_argument("--require-clean", action="store_true", help="Fail if tracked files have uncommitted edits")
    p_tag.add_argument("--require-tag-commit", action="store_true", help="Fail unless refs/tags/<tag>^{commit} == HEAD^{commit}")
    p_tag.add_argument("--repo-root", default=None, help="Repository root path (default: auto-detected)")

    p_assets = subparsers.add_parser("verify-assets", help="Verify release SHA256SUMS.txt and tarballs")
    p_assets.add_argument("--version", default="", help="Release version (default: app/bloodb/package.blood)")
    p_assets.add_argument(
        "--platforms",
        default=",".join(pr.SUPPORTED_PLATFORMS),
        help="Comma-separated platform list (default: linux-x64,linux-arm64,darwin-arm64)",
    )
    p_assets.add_argument("--release-dir", default=None, help="Local release directory containing tarballs & SHA256SUMS.txt")
    p_assets.add_argument("--base-url", default=None, help="Base download URL for release assets")
    p_assets.add_argument("--check-git-tag", action="store_true", help="Also run verify-tag --require-clean --require-tag-commit")
    p_assets.add_argument("--repo-root", default=None, help="Repository root path (default: auto-detected)")

    p_npm = subparsers.add_parser("verify-npm", help="Verify published or packed npm package in a clean consumer env")
    p_npm.add_argument("--version", default="", help="Release version (default: app/bloodb/package.blood)")
    p_npm.add_argument("--package-name", default=DEFAULT_NPM_PACKAGE, help="npm package name (default: @bloodb/bloodb)")
    p_npm.add_argument("--expected-git-head", default="", help="Expected gitHead SHA (default: refs/tags/v<ver>^{commit})")
    p_npm.add_argument("--skip-git-head-check", action="store_true", help="Skip checking gitHead in npm registry metadata")
    p_npm.add_argument("--npm-tarball", default=None, help="Local packed .tgz file for hermetic verification")
    p_npm.add_argument("--download-base-url", default=None, help="BLOODB_DOWNLOAD_BASE_URL override for hermetic verification")
    p_npm.add_argument("--repo-root", default=None, help="Repository root path (default: auto-detected)")

    args = parser.parse_args()

    if args.subcommand == "verify-tag":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
        summary = verify_tag(
            tag=args.tag,
            require_clean=args.require_clean,
            require_tag_commit=args.require_tag_commit,
            repo_root=repo_root,
        )
    elif args.subcommand == "verify-assets":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
        platforms = [p.strip() for p in args.platforms.split(",")]
        release_dir = pr.resolve_cli_path(args.release_dir, "dist/release") if args.release_dir is not None else None
        summary = verify_assets(
            version=args.version,
            platforms=platforms,
            release_dir=release_dir,
            base_url=args.base_url,
            check_git_tag=args.check_git_tag,
            repo_root=repo_root,
        )
    elif args.subcommand == "verify-npm":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
        npm_tarball = Path(args.npm_tarball).resolve() if args.npm_tarball else None
        summary = verify_npm(
            version=args.version,
            package_name=args.package_name,
            expected_git_head=args.expected_git_head or None,
            skip_git_head_check=args.skip_git_head_check,
            npm_tarball=npm_tarball,
            download_base_url=args.download_base_url,
            repo_root=repo_root,
        )
    else:
        raise ValueError(f"Unknown subcommand: {args.subcommand}")

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
