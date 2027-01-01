#!/usr/bin/env python3
"""Verify BlooDB release tags, GitHub Release assets, and published npm packages."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable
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
STRICT_SUM_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9._-]+)$", re.ASCII)
GH_DIGEST_SHA256_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$", re.ASCII)
STABLE_SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$", re.ASCII)
NPM_ERR_CODE_RE = re.compile(
    r"\bE(?:[0-9]{3}|NOTFOUND|TIMEDOUT|CONNRESET|CONNREFUSED|AI_AGAIN|HOSTUNREACH|NETUNREACH|PIPE|SOCK|INVALID)\b"
)
DEFAULT_NPM_RETRIES = 0
DEFAULT_NPM_RETRY_DELAY = 5.0
DEFAULT_NPM_RETRY_BACKOFF = 1.5
MAX_NPM_RETRY_DELAY = 30.0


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
    reject_prerelease: bool = False,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    version = read_versions(repo_root)
    resolved_tag = tag.strip() if tag and tag.strip() else f"v{version}"
    if reject_prerelease:
        raw_tag_ver = resolved_tag[1:] if resolved_tag.startswith("v") else ""
        if not STABLE_SEMVER_RE.fullmatch(raw_tag_ver) or not STABLE_SEMVER_RE.fullmatch(version):
            raise ValueError(
                f"Unsupported prerelease or non-stable release tag '{resolved_tag}' "
                f"(package version '{version}'): only stable vX.Y.Z tags are supported"
            )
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
        npm_status_proc = _run_git(
            repo_root,
            ["status", "--porcelain", "--untracked-files=all", "--", "npm"],
            check=False,
        )
        if npm_status_proc.returncode != 0:
            raise RuntimeError(f"git status (npm) failed in {repo_root}: {npm_status_proc.stderr.strip()}")
        if npm_status_proc.stdout.strip():
            raise ValueError(
                f"Repository {repo_root} has uncommitted or untracked changes under npm/:\n{npm_status_proc.stdout.strip()}"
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
    if not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Download URL is missing host: {raw_url!r}")
    if saw_https and scheme != "https":
        raise ValueError(f"Refusing HTTPS to HTTP downgrade redirect: {raw_url!r}")
    host = parsed.hostname.lower().strip("[]")
    if scheme == "http" and host not in LOOPBACK_HOSTS:
        raise ValueError(f"Refusing insecure non-loopback HTTP URL: {raw_url!r}")
    return parsed


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def fetch_url_bytes(url: str, max_bytes: int, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> bytes:
    current_url = url
    parsed = validate_release_url(current_url, saw_https=False)
    saw_https = parsed.scheme.lower() == "https"
    opener = urllib.request.build_opener(_NoRedirectHandler())

    for redirects in range(MAX_REDIRECTS + 1):
        req = urllib.request.Request(
            current_url,
            headers={
                "User-Agent": "bloodb-verify-release/1.0",
                "Accept": "application/octet-stream, text/plain, */*",
            },
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise ValueError(f"Unexpected HTTP status {resp.status} downloading {current_url}")
                content_len_raw = resp.headers.get("Content-Length")
                if content_len_raw is not None:
                    try:
                        content_len = int(content_len_raw)
                    except ValueError:
                        content_len = -1
                    if content_len > max_bytes:
                        raise ValueError(
                            f"Response from {current_url} exceeds byte cap ({content_len} > {max_bytes})"
                        )

                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Response from {current_url} exceeded byte cap ({max_bytes} bytes)")
                    chunks.append(chunk)
                return b"".join(chunks)
        except urllib.error.HTTPError as e:
            if e.fp is not None:
                e.fp.close()
            e.close()
            if e.code in (301, 302, 303, 307, 308):
                if redirects >= MAX_REDIRECTS:
                    raise ValueError(f"Too many redirects (>{MAX_REDIRECTS}) downloading {url}") from None
                newurl = (e.headers.get("Location") or e.headers.get("URI")) if e.headers else None
                if not newurl:
                    raise ValueError(f"Redirect missing Location header from {current_url}") from None
                resolved_url = urllib.parse.urljoin(current_url, newurl)
                next_parsed = validate_release_url(resolved_url, saw_https=saw_https)
                if next_parsed.scheme.lower() == "https":
                    saw_https = True
                current_url = resolved_url
                continue
            raise

    raise ValueError(f"Too many redirects (>{MAX_REDIRECTS}) downloading {url}")


def parse_strict_sha256sums(text: str, expected_filenames: set[str]) -> dict[str, str]:
    if not text:
        raise ValueError("SHA256SUMS.txt is empty")
    if "\r" in text:
        raise ValueError("SHA256SUMS.txt must use LF-only line endings")
    if not text.endswith("\n"):
        raise ValueError("SHA256SUMS.txt must end with a trailing LF newline")
    if text.endswith("\n\n"):
        raise ValueError("SHA256SUMS.txt contains trailing empty line")

    lines = text[:-1].split("\n")
    entries: dict[str, str] = {}
    for lineno, raw_line in enumerate(lines, 1):
        m = STRICT_SUM_LINE_RE.fullmatch(raw_line)
        if not m:
            raise ValueError(f"Malformed line {lineno} in SHA256SUMS.txt: {raw_line!r}")
        digest = m.group(1)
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
    expected_sums_path: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    if release_dir is not None and base_url is not None:
        raise ValueError("Pass either --release-dir or --base-url, not both")

    clean_version = pr._normalize_clean_version(version.strip() if version and version.strip() else pr.read_package_version(repo_root))
    valid_platforms = pr._validate_platforms_list(platforms)

    expected_sums_bytes: bytes | None = None
    if expected_sums_path is not None:
        if expected_sums_path.is_symlink():
            raise ValueError(f"Expected SHA256SUMS.txt must not be a symlink: {expected_sums_path}")
        if not expected_sums_path.is_file():
            raise FileNotFoundError(f"Expected SHA256SUMS.txt not found: {expected_sums_path}")
        if expected_sums_path.stat().st_size > MAX_SUMS_BYTES:
            raise ValueError(
                f"Expected SHA256SUMS.txt exceeds byte cap ({MAX_SUMS_BYTES} bytes): {expected_sums_path}"
            )
        expected_sums_bytes = expected_sums_path.read_bytes()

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

        allowed_entries = set(expected_map.keys()) | {"SHA256SUMS.txt"}
        for entry in release_dir.iterdir():
            if entry.name not in allowed_entries:
                raise ValueError(f"Unexpected entry in release directory {release_dir}: {entry.name}")

        sums_path = release_dir / "SHA256SUMS.txt"
        if sums_path.is_symlink():
            raise ValueError(f"Refusing symlinked SHA256SUMS.txt: {sums_path}")
        if not sums_path.is_file():
            raise FileNotFoundError(f"SHA256SUMS.txt not found: {sums_path}")
        if sums_path.stat().st_size > MAX_SUMS_BYTES:
            raise ValueError(f"SHA256SUMS.txt exceeds byte cap ({MAX_SUMS_BYTES} bytes): {sums_path}")

        sums_bytes = sums_path.read_bytes()
        if expected_sums_bytes is not None and sums_bytes != expected_sums_bytes:
            raise ValueError("SHA256SUMS.txt does not match expected manifest byte-for-byte")
        sums = parse_strict_sha256sums(sums_bytes.decode("utf-8"), set(expected_map.keys()))
        for tarball_name in sorted(expected_map):
            plat = expected_map[tarball_name]
            tarball_path = release_dir / tarball_name
            if tarball_path.is_symlink():
                raise ValueError(f"Release tarball must not be a symlink: {tarball_path}")
            if not tarball_path.is_file():
                raise FileNotFoundError(f"Release tarball not found: {tarball_path}")
            if tarball_path.stat().st_size > MAX_TARBALL_BYTES:
                raise ValueError(f"Release tarball exceeds byte cap ({MAX_TARBALL_BYTES} bytes): {tarball_path}")
            actual_sha = pr.sha256_file(tarball_path)
            if actual_sha != sums[tarball_name]:
                raise ValueError(
                    f"SHA-256 mismatch for {tarball_name}: manifest={sums[tarball_name]}, actual={actual_sha}"
                )
            info = pr.inspect_release_tarball(tarball_path, expected_platform=plat)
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
        if expected_sums_bytes is not None and sums_bytes != expected_sums_bytes:
            raise ValueError("SHA256SUMS.txt does not match expected manifest byte-for-byte")
        sums = parse_strict_sha256sums(sums_bytes.decode("utf-8"), set(expected_map.keys()))

        with tempfile.TemporaryDirectory(prefix="bloodb-verify-assets-") as td:
            tmp_dir = Path(td)
            for tarball_name in sorted(expected_map):
                plat = expected_map[tarball_name]
                tarball_bytes = fetch_url_bytes(f"{resolved_base}/{tarball_name}", max_bytes=MAX_TARBALL_BYTES)
                tmp_tarball = tmp_dir / tarball_name
                tmp_tarball.write_bytes(tarball_bytes)
                actual_sha = pr.sha256_file(tmp_tarball)
                if actual_sha != sums[tarball_name]:
                    raise ValueError(
                        f"SHA-256 mismatch for {tarball_name}: manifest={sums[tarball_name]}, actual={actual_sha}"
                    )
                info = pr.inspect_release_tarball(tmp_tarball, expected_platform=plat)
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


def plan_immutable_release_uploads(
    tag: str,
    local_checksums: dict[str, str],
    existing_assets: dict[str, dict[str, object]],
    is_draft: bool,
    fetch_remote_sha256: Callable[[str, dict[str, object]], str],
) -> tuple[list[str], list[str]]:
    """Plan immutable release asset uploads without clobbering published assets.

    Returns (to_upload, skipped):
      - Missing assets are queued in `to_upload`.
      - Existing assets whose SHA-256 matches the local artifact are added to `skipped` (idempotent).
      - Existing assets whose SHA-256 does NOT match fail closed with ValueError.
    """
    to_upload: list[str] = []
    skipped: list[str] = []
    state_label = "draft" if is_draft else "published"

    for name, local_sha in local_checksums.items():
        if name not in existing_assets:
            to_upload.append(name)
            continue

        asset_meta = existing_assets[name]
        raw_digest = asset_meta.get("digest")
        remote_sha: str | None = None
        if isinstance(raw_digest, str):
            m = GH_DIGEST_SHA256_RE.fullmatch(raw_digest.strip())
            if m:
                remote_sha = m.group(1).lower()
        if remote_sha is None:
            remote_sha = fetch_remote_sha256(name, asset_meta).strip().lower()

        if remote_sha == local_sha.lower():
            skipped.append(name)
        else:
            raise ValueError(
                f"Refusing to overwrite existing {state_label} release asset '{name}' on {tag}: "
                f"remote SHA-256 {remote_sha} != local SHA-256 {local_sha.lower()}"
            )

    return to_upload, skipped


def _is_gh_release_not_found(stderr: str, stdout: str) -> bool:
    combined = f"{stderr}\n{stdout}".lower()
    return "release not found" in combined or "not found" in combined or "404" in combined


def publish_release_assets(
    tag: str,
    version: str | None = None,
    release_dir: Path | None = None,
    platforms: tuple[str, ...] | list[str] = pr.SUPPORTED_PLATFORMS,
    repo: str | None = None,
    notes_file: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Create a GitHub Release or immutably upload only missing assets (never --clobber)."""
    clean_version = pr._normalize_clean_version(
        version.strip() if version and version.strip() else pr.read_package_version(repo_root)
    )
    resolved_tag = tag.strip() if tag and tag.strip() else f"v{clean_version}"
    expected_tag = f"v{clean_version}"
    if resolved_tag != expected_tag:
        raise ValueError(f"Release tag '{resolved_tag}' does not match version '{expected_tag}'")

    if notes_file is not None:
        if notes_file.is_symlink():
            raise ValueError(f"Release notes file must not be a symlink: {notes_file}")
        if not notes_file.is_file():
            raise FileNotFoundError(f"Release notes file not found: {notes_file}")
        if not notes_file.read_text(encoding="utf-8").strip():
            raise ValueError(f"Release notes file is empty: {notes_file}")

    valid_platforms = pr._validate_platforms_list(platforms)
    resolved_dir = release_dir if release_dir is not None else (repo_root / "dist" / "release")
    if resolved_dir.is_symlink():
        raise ValueError(f"Release directory must not be a symlink: {resolved_dir}")
    if not resolved_dir.is_dir():
        raise FileNotFoundError(f"Release directory not found: {resolved_dir}")

    ordered_names = [f"bloodb-v{clean_version}-{plat}.tar.gz" for plat in valid_platforms] + ["SHA256SUMS.txt"]
    asset_paths: dict[str, Path] = {}
    local_checksums: dict[str, str] = {}
    for name in ordered_names:
        if any(ch in name for ch in "*?["):
            raise ValueError(f"Unsafe asset filename: {name!r}")
        path = resolved_dir / name
        if path.is_symlink():
            raise ValueError(f"Release asset must not be a symlink: {path}")
        if not path.is_file():
            raise FileNotFoundError(f"Release asset not found: {path}")
        asset_paths[name] = path
        local_checksums[name] = pr.sha256_file(path)

    repo_args = ["--repo", repo.strip()] if repo and repo.strip() else []
    view_cmd = ["gh", "release", "view", resolved_tag, *repo_args, "--json", "isDraft,assets,tagName,url"]
    view_proc = subprocess.run(view_cmd, text=True, capture_output=True, check=False)

    if view_proc.returncode != 0:
        if _is_gh_release_not_found(view_proc.stderr, view_proc.stdout):
            notes_args = ["--notes-file", str(notes_file)] if notes_file is not None else ["--generate-notes"]
            create_cmd = [
                "gh",
                "release",
                "create",
                resolved_tag,
                *[str(asset_paths[name]) for name in ordered_names],
                *repo_args,
                "--title",
                f"BlooDB {resolved_tag}",
                *notes_args,
            ]
            create_proc = subprocess.run(create_cmd, text=True, capture_output=True, check=False)
            if create_proc.returncode != 0:
                err = create_proc.stderr.strip() or create_proc.stdout.strip()
                raise RuntimeError(
                    f"gh release create {resolved_tag} failed (exit {create_proc.returncode}): {err}"
                )
            return {
                "tag": resolved_tag,
                "version": clean_version,
                "action": "created",
                "is_draft": False,
                "notes_source": "file" if notes_file is not None else "generated",
                "uploaded": ordered_names,
                "skipped": [],
            }
        err = view_proc.stderr.strip() or view_proc.stdout.strip()
        raise RuntimeError(f"gh release view {resolved_tag} failed (exit {view_proc.returncode}): {err}")

    try:
        release_info = json.loads(view_proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"gh release view {resolved_tag} returned invalid JSON: {exc}") from exc
    if not isinstance(release_info, dict):
        raise RuntimeError(f"gh release view {resolved_tag} returned non-object JSON")

    is_draft = bool(release_info.get("isDraft", False))
    raw_assets = release_info.get("assets") or []
    existing_assets: dict[str, dict[str, object]] = {}
    for item in raw_assets:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            existing_assets[item["name"]] = item

    with tempfile.TemporaryDirectory(prefix="bloodb-release-check-") as td:
        tmp_dir = Path(td)

        def _fetch_remote_sha256(name: str, _meta: dict[str, object]) -> str:
            out_path = tmp_dir / name
            if out_path.exists():
                out_path.unlink()
            dl_cmd = [
                "gh",
                "release",
                "download",
                resolved_tag,
                *repo_args,
                "--pattern",
                name,
                "--output",
                str(out_path),
            ]
            dl_proc = subprocess.run(dl_cmd, text=True, capture_output=True, check=False)
            if dl_proc.returncode != 0 or not out_path.is_file():
                err = dl_proc.stderr.strip() or dl_proc.stdout.strip()
                raise RuntimeError(
                    f"gh release download {resolved_tag} ({name}) failed (exit {dl_proc.returncode}): {err}"
                )
            return pr.sha256_file(out_path)

        to_upload, skipped = plan_immutable_release_uploads(
            tag=resolved_tag,
            local_checksums=local_checksums,
            existing_assets=existing_assets,
            is_draft=is_draft,
            fetch_remote_sha256=_fetch_remote_sha256,
        )

    if to_upload:
        upload_cmd = [
            "gh",
            "release",
            "upload",
            resolved_tag,
            *[str(asset_paths[name]) for name in to_upload],
            *repo_args,
        ]
        upload_proc = subprocess.run(upload_cmd, text=True, capture_output=True, check=False)
        if upload_proc.returncode != 0:
            err = upload_proc.stderr.strip() or upload_proc.stdout.strip()
            raise RuntimeError(
                f"gh release upload {resolved_tag} failed (exit {upload_proc.returncode}): {err}"
            )
        action = "uploaded_missing"
    else:
        action = "noop_verified"

    return {
        "tag": resolved_tag,
        "version": clean_version,
        "action": action,
        "is_draft": is_draft,
        "uploaded": to_upload,
        "skipped": skipped,
    }


def _unwrap_npm_view_json(raw: object, context: str) -> dict[str, object]:
    if isinstance(raw, list):
        if len(raw) != 1:
            raise ValueError(
                f"{context} must be a JSON object or single-element array of a JSON object "
                f"(got array of length {len(raw)})"
            )
        raw = raw[0]
    if not isinstance(raw, dict):
        raise ValueError(f"{context} must be a JSON object")
    return raw


def verify_npm_metadata(
    meta: object,
    expected_version: str,
    expected_git_head: str | None,
) -> dict[str, object]:
    meta_obj = _unwrap_npm_view_json(meta, "npm metadata")
    actual_ver = meta_obj.get("version")
    if actual_ver != expected_version:
        raise ValueError(f"npm package version mismatch: expected {expected_version!r}, got {actual_ver!r}")
    if expected_git_head:
        actual_head = meta_obj.get("gitHead")
        if not isinstance(actual_head, str) or not actual_head:
            raise ValueError(f"npm metadata missing gitHead (expected {expected_git_head!r})")
        if actual_head != expected_git_head:
            raise ValueError(
                f"npm metadata gitHead mismatch: expected {expected_git_head!r}, got {actual_head!r}"
            )
    return meta_obj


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


def _retry_with_backoff(
    label: str,
    retries: int,
    retry_delay: float,
    retry_backoff: float,
    fn: Callable[[int], object],
    retryable_exceptions: tuple[type[BaseException], ...],
) -> object:
    delay = retry_delay
    max_attempts = retries + 1
    for attempt in range(1, max_attempts + 1):
        try:
            return fn(attempt)
        except retryable_exceptions as exc:
            if attempt >= max_attempts:
                raise
            sleep_s = min(delay, MAX_NPM_RETRY_DELAY)
            print(
                f"{label} failed on attempt {attempt}/{max_attempts} ({exc}); "
                f"retrying in {sleep_s:.1f}s for npm registry propagation...",
                file=sys.stderr,
            )
            if sleep_s > 0:
                time.sleep(sleep_s)
            delay = min(delay * retry_backoff, MAX_NPM_RETRY_DELAY)
    raise AssertionError("unreachable")


class _TransientNpmPropagationError(RuntimeError):
    """Internal marker for transient npm registry propagation errors."""


class _TransientDistTagMismatchError(ValueError):
    """Internal marker for transient npm dist-tag propagation lag."""


def verify_npm(
    version: str | None = None,
    package_name: str = DEFAULT_NPM_PACKAGE,
    expected_git_head: str | None = None,
    skip_git_head_check: bool = False,
    allow_non_latest: bool = False,
    npm_tarball: Path | None = None,
    download_base_url: str | None = None,
    retries: int = DEFAULT_NPM_RETRIES,
    retry_delay: float = DEFAULT_NPM_RETRY_DELAY,
    retry_backoff: float = DEFAULT_NPM_RETRY_BACKOFF,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    if retries < 0:
        raise ValueError(f"--retries must be >= 0 (got {retries})")
    if retry_delay < 0:
        raise ValueError(f"--retry-delay must be >= 0 (got {retry_delay})")
    if retry_backoff < 1.0:
        raise ValueError(f"--retry-backoff must be >= 1.0 (got {retry_backoff})")

    if expected_git_head and expected_git_head.strip():
        if npm_tarball is not None:
            raise ValueError("Cannot combine --expected-git-head with --npm-tarball")
        if skip_git_head_check:
            raise ValueError("Cannot combine --expected-git-head with --skip-git-head-check")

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
            def _fetch_npm_view(_attempt: int) -> object:
                view_proc = subprocess.run(
                    ["npm", "view", f"{package_name}@{clean_version}", "--json"],
                    cwd=str(proj_dir),
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                if view_proc.returncode != 0:
                    raise _TransientNpmPropagationError(
                        f"npm view {package_name}@{clean_version} failed (exit {view_proc.returncode}): {view_proc.stderr.strip()}"
                    )
                raw_view = view_proc.stdout.strip()
                if not raw_view:
                    raise _TransientNpmPropagationError(
                        f"npm view {package_name}@{clean_version} returned empty/invalid JSON output"
                    )
                try:
                    return json.loads(raw_view)
                except json.JSONDecodeError as exc:
                    raise _TransientNpmPropagationError(
                        f"npm view {package_name}@{clean_version} returned empty/invalid JSON output: {exc}"
                    ) from exc

            meta = _retry_with_backoff(
                label=f"npm view {package_name}@{clean_version}",
                retries=retries,
                retry_delay=retry_delay,
                retry_backoff=retry_backoff,
                fn=_fetch_npm_view,
                retryable_exceptions=(_TransientNpmPropagationError,),
            )
            verify_npm_metadata(meta, clean_version, resolved_git_head)
            metadata_verified = True

            if "-" not in clean_version and not allow_non_latest:
                def _check_dist_tags(_attempt: int) -> dict[str, object]:
                    tags_proc = subprocess.run(
                        ["npm", "view", package_name, "dist-tags", "--json"],
                        cwd=str(proj_dir),
                        env=env,
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    if tags_proc.returncode != 0:
                        raise _TransientNpmPropagationError(
                            f"npm view {package_name} dist-tags failed (exit {tags_proc.returncode}): {tags_proc.stderr.strip()}"
                        )
                    raw_tags = tags_proc.stdout.strip()
                    if not raw_tags:
                        raise _TransientNpmPropagationError(
                            f"npm view {package_name} dist-tags returned empty/invalid JSON output"
                        )
                    try:
                        raw_dist_tags = json.loads(raw_tags)
                    except json.JSONDecodeError as exc:
                        raise _TransientNpmPropagationError(
                            f"npm view {package_name} dist-tags returned empty/invalid JSON output: {exc}"
                        ) from exc
                    dist_tags = _unwrap_npm_view_json(raw_dist_tags, "npm dist-tags")
                    if dist_tags.get("latest") != clean_version:
                        latest_val = dist_tags.get("latest")
                        raise _TransientDistTagMismatchError(
                            f"npm dist-tag 'latest' for {package_name} is {latest_val!r}, expected {clean_version!r}"
                        )
                    return dist_tags

                _retry_with_backoff(
                    label=f"npm view {package_name} dist-tags",
                    retries=retries,
                    retry_delay=retry_delay,
                    retry_backoff=retry_backoff,
                    fn=_check_dist_tags,
                    retryable_exceptions=(_TransientNpmPropagationError, _TransientDistTagMismatchError),
                )
                install_spec = package_name
            else:
                install_spec = f"{package_name}@{clean_version}"
        else:
            if not npm_tarball.is_file():
                raise FileNotFoundError(f"npm tarball not found: {npm_tarball}")
            install_spec = str(npm_tarball.resolve())

        pkg_json_text = json.dumps(
            {"name": "bloodb-verify-npm-consumer", "version": "1.0.0", "private": True},
            indent=2,
        )
        (proj_dir / "package.json").write_text(pkg_json_text, encoding="utf-8")

        # Explicitly test postinstall binary materialization (works on npm <=11 and npm 12+).
        install_env = {
            **env,
            "npm_config_ignore_scripts": "false",
            "npm_config_dangerously_allow_all_scripts": "true",
        }

        def _run_npm_install(attempt: int) -> None:
            if attempt > 1:
                shutil.rmtree(proj_dir / "node_modules", ignore_errors=True)
                (proj_dir / "package-lock.json").unlink(missing_ok=True)
                (proj_dir / "package.json").write_text(pkg_json_text, encoding="utf-8")
            install_proc = subprocess.run(
                ["npm", "install", "-D", "--no-audit", "--no-fund", install_spec],
                cwd=str(proj_dir),
                env=install_env,
                text=True,
                capture_output=True,
                check=False,
            )
            if install_proc.returncode != 0:
                raise _TransientNpmPropagationError(
                    f"npm install {install_spec} failed (exit {install_proc.returncode}): "
                    f"{install_proc.stderr.strip() or install_proc.stdout.strip()}"
                )

        _retry_with_backoff(
            label=f"npm install {install_spec}",
            retries=retries if npm_tarball is None else 0,
            retry_delay=retry_delay,
            retry_backoff=retry_backoff,
            fn=_run_npm_install,
            retryable_exceptions=(_TransientNpmPropagationError,),
        )

        installed_pkg_dir = proj_dir.joinpath("node_modules", *package_name.split("/"))
        installed_pkg_json = installed_pkg_dir / "package.json"
        if not installed_pkg_json.is_file():
            raise RuntimeError(f"Installed package.json missing after npm install: {installed_pkg_json}")
        installed_meta = json.loads(installed_pkg_json.read_text(encoding="utf-8"))
        installed_ver = installed_meta.get("version")
        if installed_ver != clean_version:
            raise ValueError(
                f"Installed {package_name} version {installed_ver!r} does not match expected {clean_version!r}"
            )

        host_platform = pr.detect_host_platform()
        vendor_bin = installed_pkg_dir / "vendor" / f"bloodb-{host_platform}"
        if vendor_bin.is_symlink() or not vendor_bin.is_file() or not os.access(vendor_bin, os.X_OK):
            raise RuntimeError(
                f"postinstall did not install executable vendor binary at {vendor_bin}"
            )

        run_env = dict(env)
        run_env.pop("BLOODB_DOWNLOAD_BASE_URL", None)
        run_env["BLOODB_SKIP_DOWNLOAD"] = "1"

        cli_proc = subprocess.run(
            ["npx", "--no-install", "bloodb", "--version"],
            cwd=str(proj_dir),
            env=run_env,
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
            env=run_env,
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
        "vendor_binary": f"vendor/bloodb-{host_platform}",
        "cli_version": cli_version,
        "health": health_summary,
    }


def _classify_npm_view_absence(returncode: int, stdout: str, stderr: str) -> bool:
    """Return True ONLY when `npm view <pkg>@<ver> --json` confirms E404 absence.

    Any non-404 error (5xx, 401/403, 429, DNS/network failure, timeout,
    malformed response, or missing error code) returns False so callers fail closed.
    """
    if returncode == 0:
        return False

    raw_out = stdout.strip()
    if raw_out:
        try:
            parsed = json.loads(raw_out)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
            err_code = parsed["error"].get("code")
            return isinstance(err_code, str) and err_code.upper() == "E404"

    combined_err = stderr.strip()
    if not combined_err:
        return False
    codes = NPM_ERR_CODE_RE.findall(combined_err)
    if codes:
        return all(code == "E404" for code in codes)
    return False


def publish_npm_package(
    version: str | None = None,
    package_name: str = DEFAULT_NPM_PACKAGE,
    expected_git_head: str | None = None,
    npm_dir: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Idempotently publish @bloodb/bloodb to npm via Trusted Publishing (OIDC).

    Verifies that `<npm_dir>/package.json` matches the exact `package_name` and
    `version` before invoking npm, then queries `<package_name>@<version>`:
      - Publishes ONLY on confirmed E404 absence.
      - If the exact version already exists, requires matching `version` and `gitHead`,
        skips the upload, and returns success so verification can proceed.
      - Fails closed on any manifest mismatch, version/gitHead mismatch, or
        inconclusive registry lookup.
    """
    resolved_package_name = package_name.strip() if isinstance(package_name, str) else ""
    if not resolved_package_name:
        raise ValueError("npm package name must not be empty")

    clean_version = pr._normalize_clean_version(
        version.strip() if version and version.strip() else pr.read_package_version(repo_root)
    )
    if not STABLE_SEMVER_RE.fullmatch(clean_version):
        raise ValueError(
            f"Unsupported prerelease or non-stable version '{clean_version}' for npm publish: "
            "only stable X.Y.Z versions are supported"
        )

    if expected_git_head and expected_git_head.strip():
        resolved_git_head = expected_git_head.strip()
    else:
        resolved_git_head = _git_rev_parse(repo_root, f"refs/tags/v{clean_version}^{{commit}}", required=True)
    assert resolved_git_head is not None

    resolved_npm_dir = npm_dir if npm_dir is not None else (repo_root / "npm")
    if resolved_npm_dir.is_symlink():
        raise ValueError(f"npm package directory must not be a symlink: {resolved_npm_dir}")
    if not resolved_npm_dir.is_dir():
        raise FileNotFoundError(f"npm package directory not found: {resolved_npm_dir}")

    package_json_path = resolved_npm_dir / "package.json"
    if package_json_path.is_symlink():
        raise ValueError(f"npm package manifest must not be a symlink: {package_json_path}")
    if not package_json_path.is_file():
        raise FileNotFoundError(f"npm package manifest not found: {package_json_path}")
    try:
        manifest = json.loads(package_json_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {package_json_path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError(f"Expected JSON object in {package_json_path}")

    manifest_name = manifest.get("name")
    if not isinstance(manifest_name, str) or manifest_name != resolved_package_name:
        raise ValueError(
            f"npm package.json name mismatch in {package_json_path}: "
            f"expected {resolved_package_name!r}, found {manifest_name!r}"
        )
    manifest_version = manifest.get("version")
    if not isinstance(manifest_version, str) or manifest_version != clean_version:
        raise ValueError(
            f"npm package.json version mismatch in {package_json_path}: "
            f"expected {clean_version!r}, found {manifest_version!r}"
        )

    spec = f"{resolved_package_name}@{clean_version}"
    view_proc = subprocess.run(
        ["npm", "view", spec, "--json"],
        cwd=str(resolved_npm_dir),
        text=True,
        capture_output=True,
        check=False,
    )

    if view_proc.returncode == 0:
        raw_view = view_proc.stdout.strip()
        if not raw_view:
            raise RuntimeError(
                f"Inconclusive npm registry lookup for {spec}: npm view returned empty output"
            )
        try:
            raw_meta = json.loads(raw_view)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"Inconclusive npm registry lookup for {spec}: invalid JSON output: {exc}"
            ) from exc
        if isinstance(raw_meta, dict) and "error" in raw_meta and "version" not in raw_meta:
            raise RuntimeError(
                f"Inconclusive npm registry lookup for {spec}: unexpected error payload on exit 0"
            )
        meta_obj = verify_npm_metadata(raw_meta, clean_version, resolved_git_head)
        return {
            "package_name": resolved_package_name,
            "version": clean_version,
            "expected_git_head": resolved_git_head,
            "published_git_head": meta_obj.get("gitHead"),
            "action": "skipped_already_published",
        }

    if not _classify_npm_view_absence(view_proc.returncode, view_proc.stdout, view_proc.stderr):
        detail = view_proc.stderr.strip() or view_proc.stdout.strip() or f"exit {view_proc.returncode}"
        raise RuntimeError(
            f"Inconclusive npm registry lookup for {spec} (exit {view_proc.returncode}): {detail}"
        )

    pub_proc = subprocess.run(
        ["npm", "publish", "--access", "public", "--provenance"],
        cwd=str(resolved_npm_dir),
        text=True,
        capture_output=True,
        check=False,
    )
    if pub_proc.returncode != 0:
        detail = pub_proc.stderr.strip() or pub_proc.stdout.strip() or f"exit {pub_proc.returncode}"
        raise RuntimeError(
            f"npm publish {spec} failed (exit {pub_proc.returncode}): {detail}"
        )
    if pub_proc.stdout.strip():
        print(pub_proc.stdout.strip(), file=sys.stderr)
    if pub_proc.stderr.strip():
        print(pub_proc.stderr.strip(), file=sys.stderr)

    return {
        "package_name": resolved_package_name,
        "version": clean_version,
        "expected_git_head": resolved_git_head,
        "action": "published",
    }


def prepublish_gate(
    repo_root: Path = REPO_ROOT,
    base_url: str | None = None,
    platforms: tuple[str, ...] | list[str] = pr.SUPPORTED_PLATFORMS,
) -> dict[str, object]:
    is_dry_run = os.environ.get("npm_config_dry_run", "").lower() == "true"
    if is_dry_run:
        tag_info = verify_tag(
            require_clean=False,
            require_tag_commit=False,
            repo_root=repo_root,
        )
        return {
            "mode": "dry-run",
            "tag": tag_info["tag"],
            "version": tag_info["version"],
        }

    assets_info = verify_assets(
        version=None,
        platforms=platforms,
        base_url=base_url,
        check_git_tag=True,
        repo_root=repo_root,
    )
    return {
        "mode": "publish",
        **assets_info,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify BlooDB release tags, assets, and published npm packages")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    p_tag = subparsers.add_parser("verify-tag", help="Verify git tag and package.blood/npm version parity")
    p_tag.add_argument("--tag", default="", help="Git release tag (defaults to v<package.blood version>)")
    p_tag.add_argument("--require-clean", action="store_true", help="Fail if tracked files or npm/ have uncommitted/untracked edits")
    p_tag.add_argument("--require-tag-commit", action="store_true", help="Fail unless refs/tags/<tag>^{commit} == HEAD^{commit}")
    p_tag.add_argument(
        "--reject-prerelease",
        action="store_true",
        help="Reject prerelease or non-stable tags (require stable vX.Y.Z)",
    )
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
    p_assets.add_argument("--expected-sums", default=None, help="Local SHA256SUMS.txt path that must match byte-for-byte")
    p_assets.add_argument("--check-git-tag", action="store_true", help="Also run verify-tag --require-clean --require-tag-commit")
    p_assets.add_argument("--repo-root", default=None, help="Repository root path (default: auto-detected)")

    p_npm = subparsers.add_parser("verify-npm", help="Verify published or packed npm package in a clean consumer env")
    p_npm.add_argument("--version", default="", help="Release version (default: app/bloodb/package.blood)")
    p_npm.add_argument("--package-name", default=DEFAULT_NPM_PACKAGE, help="npm package name (default: @bloodb/bloodb)")
    p_npm.add_argument("--expected-git-head", default="", help="Expected gitHead SHA (default: refs/tags/v<ver>^{commit})")
    p_npm.add_argument("--skip-git-head-check", action="store_true", help="Skip checking gitHead in npm registry metadata")
    p_npm.add_argument("--allow-non-latest", action="store_true", help="Allow verifying a stable version that is not dist-tag latest")
    p_npm.add_argument("--npm-tarball", default=None, help="Local packed .tgz file for hermetic verification")
    p_npm.add_argument("--download-base-url", default=None, help="BLOODB_DOWNLOAD_BASE_URL override for hermetic verification")
    p_npm.add_argument(
        "--retries",
        type=int,
        default=DEFAULT_NPM_RETRIES,
        help="Retry count on transient npm registry propagation failures (default: 0)",
    )
    p_npm.add_argument(
        "--retry-delay",
        type=float,
        default=DEFAULT_NPM_RETRY_DELAY,
        help="Initial backoff delay in seconds between retries (default: 5.0)",
    )
    p_npm.add_argument(
        "--retry-backoff",
        type=float,
        default=DEFAULT_NPM_RETRY_BACKOFF,
        help="Exponential backoff multiplier between retries (default: 1.5)",
    )
    p_npm.add_argument("--repo-root", default=None, help="Repository root path (default: auto-detected)")

    p_pub = subparsers.add_parser(
        "publish-release",
        help="Create GitHub Release or immutably upload only missing assets (never --clobber)",
    )
    p_pub.add_argument("--tag", default="", help="Git release tag (defaults to v<version>)")
    p_pub.add_argument("--version", default="", help="Release version (default: app/bloodb/package.blood)")
    p_pub.add_argument("--release-dir", default="dist/release", help="Local release directory containing tarballs & SHA256SUMS.txt")
    p_pub.add_argument(
        "--platforms",
        default=",".join(pr.SUPPORTED_PLATFORMS),
        help="Comma-separated platform list (default: linux-x64,linux-arm64,darwin-arm64)",
    )
    p_pub.add_argument("--repo", default="", help="Optional owner/repo override passed to gh --repo")
    p_pub.add_argument(
        "--notes-file",
        default=None,
        help="Optional Markdown file containing release notes (passed to gh release create --notes-file)",
    )
    p_pub.add_argument("--repo-root", default=None, help="Repository root path (default: auto-detected)")

    p_pub_npm = subparsers.add_parser(
        "publish-npm",
        help="Idempotently publish @bloodb/bloodb via npm Trusted Publishing (OIDC)",
    )
    p_pub_npm.add_argument("--version", default="", help="Release version (default: app/bloodb/package.blood)")
    p_pub_npm.add_argument("--package-name", default=DEFAULT_NPM_PACKAGE, help="npm package name (default: @bloodb/bloodb)")
    p_pub_npm.add_argument("--expected-git-head", default="", help="Expected gitHead SHA (default: refs/tags/v<ver>^{commit})")
    p_pub_npm.add_argument("--npm-dir", default=None, help="Path to npm package directory (default: <repo-root>/npm)")
    p_pub_npm.add_argument("--repo-root", default=None, help="Repository root path (default: auto-detected)")

    p_gate = subparsers.add_parser("prepublish-gate", help="Run npm prepublishOnly release/tag/asset verification gate")
    p_gate.add_argument("--repo-root", default=None, help="Repository root path (default: auto-detected)")
    p_gate.add_argument("--base-url", default=None, help="Base download URL for release assets")
    p_gate.add_argument(
        "--platforms",
        default=",".join(pr.SUPPORTED_PLATFORMS),
        help="Comma-separated platform list (default: linux-x64,linux-arm64,darwin-arm64)",
    )

    args = parser.parse_args()

    if args.subcommand == "verify-tag":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
        summary = verify_tag(
            tag=args.tag,
            require_clean=args.require_clean,
            require_tag_commit=args.require_tag_commit,
            reject_prerelease=args.reject_prerelease,
            repo_root=repo_root,
        )
    elif args.subcommand == "verify-assets":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
        platforms = [p.strip() for p in args.platforms.split(",")]
        release_dir = pr.resolve_cli_path(args.release_dir, "dist/release") if args.release_dir is not None else None
        expected_sums_path = (
            (Path(args.expected_sums) if Path(args.expected_sums).is_absolute() else (Path.cwd() / args.expected_sums))
            if args.expected_sums is not None
            else None
        )
        summary = verify_assets(
            version=args.version,
            platforms=platforms,
            release_dir=release_dir,
            base_url=args.base_url,
            check_git_tag=args.check_git_tag,
            expected_sums_path=expected_sums_path,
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
            allow_non_latest=args.allow_non_latest,
            npm_tarball=npm_tarball,
            download_base_url=args.download_base_url,
            retries=args.retries,
            retry_delay=args.retry_delay,
            retry_backoff=args.retry_backoff,
            repo_root=repo_root,
        )
    elif args.subcommand == "publish-release":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
        platforms = [p.strip() for p in args.platforms.split(",")]
        release_dir = pr.resolve_cli_path(args.release_dir, "dist/release")
        notes_file = (
            (Path(args.notes_file) if Path(args.notes_file).is_absolute() else (Path.cwd() / args.notes_file))
            if args.notes_file is not None
            else None
        )
        summary = publish_release_assets(
            tag=args.tag,
            version=args.version,
            release_dir=release_dir,
            platforms=platforms,
            repo=args.repo or None,
            notes_file=notes_file,
            repo_root=repo_root,
        )
    elif args.subcommand == "publish-npm":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
        npm_dir = Path(args.npm_dir).resolve() if args.npm_dir else None
        summary = publish_npm_package(
            version=args.version,
            package_name=args.package_name,
            expected_git_head=args.expected_git_head or None,
            npm_dir=npm_dir,
            repo_root=repo_root,
        )
    elif args.subcommand == "prepublish-gate":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
        platforms = [p.strip() for p in args.platforms.split(",")]
        summary = prepublish_gate(
            repo_root=repo_root,
            base_url=args.base_url,
            platforms=platforms,
        )
    else:
        raise ValueError(f"Unknown subcommand: {args.subcommand}")

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
