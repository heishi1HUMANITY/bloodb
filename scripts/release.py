#!/usr/bin/env python3
"""Release automation orchestrator for BlooDB (Python stdlib only).

Establishes `app/bloodb/package.blood` as the Single Source of Truth (SSOT) for
the BlooDB product version and manages all version-bearing files declared in
`scripts/release_manifest.json`.

Subcommands:
  status   Show SSOT version, manifest coverage summary, and parity status.
  prepare  Validate SemVer ordering and batch-update synchronized files.
  sync     Idempotently regenerate generated artifacts without mutating measured
           or historical files.
  check    Enforce manifest integrity, SemVer parity, and unmanaged product
           version literal detection.
  audit    Run comprehensive offline (and optional --online) release health
           and workflow security checks.
"""

from __future__ import annotations

import argparse
from functools import cmp_to_key
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_site  # noqa: E402
import package_release as pr  # noqa: E402
import release_notes as rn  # noqa: E402
import verify_examples as ve  # noqa: E402
import verify_version_parity as vvp  # noqa: E402

REPO_ROOT = SCRIPTS_DIR.parent
DEFAULT_MANIFEST_REL = Path("scripts/release_manifest.json")
DEFAULT_GITHUB_REPO = "heishi1HUMANITY/bloodb"
NPM_PACKAGE_NAME = "@bloodb/bloodb"
RELEASE_PLATFORMS: tuple[str, ...] = ("linux-x64", "linux-arm64", "darwin-arm64")
ACTION_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")

SEMVER_STRICT_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-((?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*))?$"
)

# Explicit BlooDB-branded product version pattern (catches e.g. "BlooDB X.Y.Z",
# "BlooDB-CI/X.Y.Z", "bloodb-vX.Y.Z", while ignoring MongoDB wire versions like
# "7.0.0-bloodb-..." where "bloodb" follows the MongoDB version).
BRANDED_VERSION_RE = re.compile(
    r"(?i)(?<![0-9A-Za-z.-])bloodb(?:-[A-Za-z]+)?[\s/:-]+v?([0-9]+\.[0-9]+\.[0-9]+)(?!\.?[0-9])"
)

# Explicit BlooDB-branded 2-part release series pattern (catches e.g. "BlooDB vX.Y"
# outside historical/generated files).
BRANDED_SERIES_RE = re.compile(
    r"(?i)(?<![0-9A-Za-z.-])bloodb(?:-[A-Za-z]+)?[\s/:-]+v([0-9]+\.[0-9]+)(?!\.?[0-9])"
)

# Non-product version contexts exempted for unbranded series_re matches
# (never exempted for branded BlooDB version/series literals).
SCHEMA_OR_CATALOG_VERSION_RE = re.compile(r"(?i)\b(?:schema|catalog)_version\b")
PRIVATE_NPM_FLAG_RE = re.compile(r'"private"\s*:\s*(?:True|true)\b')

COMPAT_REVALIDATE_HINT = (
    "benchmarks/results/compat_coverage.json is a measured artifact and is never bumped automatically. "
    "Commit the version bump cleanly, then revalidate with: "
    ".cache/mongo_compat/venv/bin/python scripts/mongo_compat/run_compat.py --target both --strict --update-scorecard"
)

MANIFEST_CATEGORIES = (
    "synchronized",
    "generated",
    "measured",
    "historical",
)

IGNORED_DIRS = frozenset(
    {
        ".git",
        ".blood",
        ".blood-generic-db",
        "dist",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".pytest_cache",
        ".mypy_cache",
    }
)

IGNORED_FILENAMES = frozenset(
    {
        "package.lock",
        "package-lock.json",
        "release_manifest.json",
    }
)

BINARY_EXTENSIONS = frozenset(
    {
        ".wasm",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".webp",
        ".pdf",
        ".gz",
        ".tgz",
        ".tar",
        ".zip",
        ".bdb",
        ".wal",
        ".idx",
        ".o",
        ".a",
        ".so",
        ".dylib",
        ".pyc",
        ".k2",
    }
)


def parse_semver(raw: str) -> tuple[int, int, int, tuple[str, ...]]:
    """Parse a strict SemVer string (X.Y.Z or X.Y.Z-prerelease)."""
    if not isinstance(raw, str):
        raise ValueError(f"SemVer must be a string, got {type(raw).__name__}")
    match = SEMVER_STRICT_RE.fullmatch(raw.strip())
    if not match or raw != raw.strip():
        raise ValueError(f"Invalid SemVer version: {raw!r}")
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    prerelease = tuple(match.group(4).split(".")) if match.group(4) else ()
    return major, minor, patch, prerelease


def validate_release_version(raw: str) -> tuple[int, int, int, tuple[str, ...]]:
    """Validate strict SemVer AND compatibility with package_release.SEMVER_RE."""
    parsed = parse_semver(raw)
    if not pr.SEMVER_RE.fullmatch(raw):
        raise ValueError(
            f"Version {raw!r} is incompatible with release packaging rules "
            f"(package_release.SEMVER_RE: prerelease identifiers must be dot-separated "
            f"alphanumeric segments without extra hyphens, e.g. 'X.Y.Z-rc.1')"
        )
    return parsed


def compare_semver(left: str, right: str) -> int:
    """Compare two SemVer 2.0.0 strings. Returns -1 if left < right, 0 if equal, 1 if left > right."""
    l_maj, l_min, l_pat, l_pre = parse_semver(left)
    r_maj, r_min, r_pat, r_pre = parse_semver(right)
    if (l_maj, l_min, l_pat) != (r_maj, r_min, r_pat):
        return -1 if (l_maj, l_min, l_pat) < (r_maj, r_min, r_pat) else 1

    if not l_pre and not r_pre:
        return 0
    if not l_pre and r_pre:
        return 1
    if l_pre and not r_pre:
        return -1

    for l_id, r_id in zip(l_pre, r_pre):
        if l_id == r_id:
            continue
        l_num = l_id.isdigit()
        r_num = r_id.isdigit()
        if l_num and r_num:
            return -1 if int(l_id) < int(r_id) else 1
        if l_num != r_num:
            return -1 if l_num else 1
        return -1 if l_id < r_id else 1

    if len(l_pre) != len(r_pre):
        return -1 if len(l_pre) < len(r_pre) else 1
    return 0


def bump_semver(current: str, bump: str) -> str:
    """Compute the next SemVer version for bump in {'patch', 'minor', 'major'}."""
    major, minor, patch, prerelease = parse_semver(current)
    if bump == "patch":
        if prerelease:
            return f"{major}.{minor}.{patch}"
        return f"{major}.{minor}.{patch + 1}"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "major":
        return f"{major + 1}.0.0"
    raise ValueError(f"Unsupported bump kind: {bump!r} (expected patch, minor, or major)")


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Release manifest not found: {manifest_path}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in {manifest_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Release manifest must be a JSON object: {manifest_path}")
    return data


def _norm_rel(path_str: str) -> str:
    return Path(path_str).as_posix()


def validate_manifest(manifest: dict[str, Any], repo_root: Path) -> list[str]:
    """Validate manifest schema, path uniqueness, and file existence."""
    errors: list[str] = []

    vs = manifest.get("version_source")
    if not isinstance(vs, dict) or not isinstance(vs.get("path"), str):
        errors.append("manifest.version_source must be an object with a 'path' string")
        seen: dict[str, str] = {}
    else:
        vs_rel = _norm_rel(vs["path"])
        seen = {vs_rel: "version_source"}
        if not (repo_root / vs_rel).is_file():
            errors.append(f"version_source file does not exist: {vs_rel}")
        if vs.get("kind") != "regex" or not isinstance(vs.get("rules"), list) or not vs["rules"]:
            errors.append("manifest.version_source must declare kind='regex' with non-empty 'rules'")

    for cat in MANIFEST_CATEGORIES:
        entries = manifest.get(cat)
        if not isinstance(entries, list):
            errors.append(f"manifest.{cat} must be a list")
            continue
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                errors.append(f"manifest.{cat}[{idx}] must be an object with a 'path' string")
                continue
            rel = _norm_rel(entry["path"])
            if rel in seen:
                errors.append(
                    f"Duplicate manifest path {rel!r} in {cat!r} (already registered in {seen[rel]!r})"
                )
            else:
                seen[rel] = cat
            if not (repo_root / rel).is_file():
                errors.append(f"Manifest {cat} file does not exist: {rel}")
            if cat == "synchronized":
                kind = entry.get("kind")
                if kind == "regex":
                    rules = entry.get("rules")
                    if not isinstance(rules, list) or not rules:
                        errors.append(f"synchronized entry {rel!r} (kind='regex') missing non-empty 'rules'")
                elif kind == "json_field":
                    if not isinstance(entry.get("field"), str) or not entry["field"]:
                        errors.append(f"synchronized entry {rel!r} (kind='json_field') missing 'field'")
                else:
                    errors.append(
                        f"synchronized entry {rel!r} has invalid kind {kind!r} (expected 'regex' or 'json_field')"
                    )
    return errors


def _extract_entry_versions_from_text(entry: dict[str, Any], text: str) -> list[tuple[str, str]]:
    """Extract (label, version) tuples from raw text for a version_source or synchronized entry."""
    rel = _norm_rel(entry["path"])
    kind = entry.get("kind")
    if kind == "json_field":
        field = entry["field"]
        data = json.loads(text)
        if not isinstance(data, dict) or field not in data or not isinstance(data[field], str):
            raise ValueError(f"{rel}: missing string JSON field {field!r}")
        return [(f"{rel}:{field}", data[field])]

    if kind == "regex":
        results: list[tuple[str, str]] = []
        for rule in entry["rules"]:
            rule_name = rule.get("name", "rule")
            pattern = re.compile(rule["pattern"])
            expected = int(rule.get("expected_matches", 1))
            matches = list(pattern.finditer(text))
            if len(matches) != expected:
                raise ValueError(
                    f"{rel} ({rule_name}): expected {expected} match(es), found {len(matches)}"
                )
            for m in matches:
                if m.lastindex is None or m.lastindex < 3:
                    raise ValueError(
                        f"{rel} ({rule_name}): regex pattern must define 3 capture groups (prefix, version, suffix)"
                    )
                results.append((f"{rel}:{rule_name}", m.group(2)))
        return results

    raise ValueError(f"{rel}: unsupported entry kind {kind!r}")


def _read_entry_versions(entry: dict[str, Any], repo_root: Path) -> list[tuple[str, str]]:
    """Read (label, version) tuples from a version_source or synchronized manifest entry."""
    rel = _norm_rel(entry["path"])
    file_path = repo_root / rel
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {rel}")
    return _extract_entry_versions_from_text(entry, file_path.read_text(encoding="utf-8"))


def _render_updated_entry(entry: dict[str, Any], repo_root: Path, new_version: str) -> str:
    """Compute updated file content for a version_source or synchronized entry."""
    rel = _norm_rel(entry["path"])
    file_path = repo_root / rel
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {rel}")

    kind = entry.get("kind")
    if kind == "json_field":
        field = entry["field"]
        data = json.loads(file_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or field not in data or not isinstance(data[field], str):
            raise ValueError(f"{rel}: missing string JSON field {field!r}")
        data[field] = new_version
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    if kind == "regex":
        text = file_path.read_text(encoding="utf-8")
        for rule in entry["rules"]:
            rule_name = rule.get("name", "rule")
            pattern = re.compile(rule["pattern"])
            expected = int(rule.get("expected_matches", 1))
            matches = list(pattern.finditer(text))
            if len(matches) != expected:
                raise ValueError(
                    f"{rel} ({rule_name}): expected {expected} match(es), found {len(matches)}"
                )
            text = pattern.sub(
                lambda m: f"{m.group(1)}{new_version}{m.group(3)}",
                text,
            )
        return text

    raise ValueError(f"{rel}: unsupported entry kind {kind!r}")


def read_ssot_version(manifest: dict[str, Any], repo_root: Path) -> str:
    vs = manifest["version_source"]
    versions = _read_entry_versions(vs, repo_root)
    if len(versions) != 1:
        raise ValueError(f"Expected 1 SSOT version from {vs['path']}, found {len(versions)}")
    ver = versions[0][1]
    parse_semver(ver)
    return ver


def check_synchronized_parity(
    manifest: dict[str, Any], repo_root: Path, expected_version: str
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Verify every synchronized entry matches expected_version."""
    details: dict[str, list[dict[str, Any]]] = {}
    errors: list[str] = []

    for entry in manifest.get("synchronized", []):
        rel = _norm_rel(entry["path"])
        try:
            found = _read_entry_versions(entry, repo_root)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            details[rel] = [{"ok": False, "error": str(exc)}]
            continue
        items: list[dict[str, Any]] = []
        for label, ver in found:
            try:
                parse_semver(ver)
            except ValueError as exc:
                errors.append(f"{label}: {exc}")
                items.append({"label": label, "version": ver, "ok": False})
                continue
            ok = ver == expected_version
            if not ok:
                errors.append(
                    f"{label}={ver!r} (expected {expected_version!r} from {manifest['version_source']['path']})"
                )
            items.append({"label": label, "version": ver, "ok": ok})
        details[rel] = items

    return details, errors


def _mask_preserving_newlines(text: str, start: int, end: int) -> str:
    segment = text[start:end]
    masked = re.sub(r"[^\n]", " ", segment)
    return text[:start] + masked + text[end:]


def _mask_synchronized_content(entry: dict[str, Any], text: str) -> str:
    """Mask managed rules, generated blocks, and allowed historical patterns in a synchronized file."""
    masked = text

    if entry.get("kind") == "json_field":
        field = re.escape(entry["field"])
        field_re = re.compile(rf'("{field}"\s*:\s*")([^"]+)(")')
        for m in reversed(list(field_re.finditer(masked))):
            masked = _mask_preserving_newlines(masked, m.start(), m.end())
    elif entry.get("kind") == "regex":
        for rule in entry.get("rules", []):
            pattern = re.compile(rule["pattern"])
            for m in reversed(list(pattern.finditer(masked))):
                masked = _mask_preserving_newlines(masked, m.start(), m.end())

    for block in entry.get("ignore_blocks", []):
        begin_marker = block["begin"]
        end_marker = block["end"]
        block_re = re.compile(
            re.escape(begin_marker) + r".*?" + re.escape(end_marker),
            re.DOTALL,
        )
        for m in reversed(list(block_re.finditer(masked))):
            masked = _mask_preserving_newlines(masked, m.start(), m.end())

    for allowed in entry.get("allowed_patterns", []):
        allow_re = re.compile(allowed["pattern"])
        for m in reversed(list(allow_re.finditer(masked))):
            masked = _mask_preserving_newlines(masked, m.start(), m.end())

    return masked


def _is_test_or_fixture_path(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    name = parts[-1]
    if rel_posix.startswith("scripts/test_") and name.endswith(".py"):
        return True
    if rel_posix == "scripts/e2e_review_suite.py":
        return True
    if rel_posix.startswith("app/bloodb/tests/"):
        return True
    if rel_posix.startswith("packages/") and name.endswith("_tests.blood"):
        return True
    if rel_posix.startswith("npm/test/"):
        return True
    return False


def _is_non_product_version_context(lines: list[str], line_idx_0: int, token: str) -> bool:
    """Return True when an unbranded X.Y.Z match is clearly a non-product version."""
    line = lines[line_idx_0]
    if SCHEMA_OR_CATALOG_VERSION_RE.search(line):
        return True
    if re.search(rf'"version"\s*:\s*"{re.escape(token)}"', line):
        start = max(0, line_idx_0 - 2)
        end = min(len(lines), line_idx_0 + 3)
        if any(PRIVATE_NPM_FLAG_RE.search(lines[idx]) for idx in range(start, end)):
            return True
    return False


def scan_unmanaged_versions(
    manifest: dict[str, Any], repo_root: Path, ssot_version: str
) -> list[dict[str, Any]]:
    """Scan repository files for unmanaged BlooDB product version literals."""
    major, minor, _patch, _pre = parse_semver(ssot_version)
    series_re = re.compile(rf"(?<![0-9.])v?{major}\.{minor}\.[0-9]+(?!\.?[0-9])")

    fully_managed: set[str] = {_norm_rel(manifest["version_source"]["path"])}
    for cat in ("generated", "measured", "historical"):
        for entry in manifest.get(cat, []):
            fully_managed.add(_norm_rel(entry["path"]))

    sync_by_path: dict[str, dict[str, Any]] = {
        _norm_rel(entry["path"]): entry for entry in manifest.get("synchronized", [])
    }

    findings: list[dict[str, Any]] = []

    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for fname in sorted(filenames):
            if fname in IGNORED_FILENAMES:
                continue
            full_path = Path(dirpath) / fname
            if full_path.suffix.lower() in BINARY_EXTENSIONS:
                continue
            rel_posix = full_path.relative_to(repo_root).as_posix()
            if rel_posix in fully_managed:
                continue
            if _is_test_or_fixture_path(rel_posix):
                continue

            try:
                raw_text = full_path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue

            scan_text = raw_text
            if rel_posix in sync_by_path:
                scan_text = _mask_synchronized_content(sync_by_path[rel_posix], raw_text)

            raw_lines = raw_text.splitlines()
            scan_lines = scan_text.splitlines()
            for line_idx, line in enumerate(scan_lines, start=1):
                matched_spans: list[tuple[int, int, str]] = []
                for m in series_re.finditer(line):
                    if _is_non_product_version_context(raw_lines, line_idx - 1, m.group(0)):
                        continue
                    matched_spans.append((m.start(), m.end(), m.group(0)))
                for branded_re in (BRANDED_VERSION_RE, BRANDED_SERIES_RE):
                    for m in branded_re.finditer(line):
                        # Avoid duplicate reporting when the same span was already matched
                        if not any(
                            s <= m.start() and m.end() <= e or m.start() <= s and e <= m.end()
                            for s, e, _ in matched_spans
                        ):
                            matched_spans.append((m.start(), m.end(), m.group(0)))
                for _s, _e, token in matched_spans:
                    orig_line = raw_lines[line_idx - 1].strip() if line_idx - 1 < len(raw_lines) else line.strip()
                    findings.append(
                        {
                            "path": rel_posix,
                            "line": line_idx,
                            "match": token,
                            "text": orig_line,
                        }
                    )

    return findings


def _hash_files(repo_root: Path, rel_paths: list[str]) -> dict[str, str]:
    digests: dict[str, str] = {}
    for rel in rel_paths:
        p = repo_root / rel
        if p.is_file():
            digests[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return digests


def cmd_status(repo_root: Path, manifest_path: Path) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    manifest_errors = validate_manifest(manifest, repo_root)
    ssot_version = read_ssot_version(manifest, repo_root)
    sync_details, sync_errors = check_synchronized_parity(manifest, repo_root, ssot_version)

    static_parity_ok = True
    static_parity_error: str | None = None
    provenance: dict[str, Any] = {}
    provenance_warnings: list[str] = []
    try:
        static_res = vvp.check_static_parity(repo_root)
        provenance = static_res.get("provenance", {})
        provenance_warnings = static_res.get("provenance_warnings", [])
    except Exception as exc:  # noqa: BLE001
        static_parity_ok = False
        static_parity_error = str(exc)

    counts = {
        "version_source": 1,
        **{cat: len(manifest.get(cat, [])) for cat in MANIFEST_CATEGORIES},
    }

    return {
        "version": ssot_version,
        "version_source": _norm_rel(manifest["version_source"]["path"]),
        "manifest_counts": counts,
        "manifest_errors": manifest_errors,
        "synchronized": sync_details,
        "synchronized_errors": sync_errors,
        "static_parity_ok": static_parity_ok,
        "static_parity_error": static_parity_error,
        "provenance": provenance,
        "provenance_warnings": provenance_warnings,
        "in_sync": not manifest_errors and not sync_errors and static_parity_ok,
    }


def cmd_prepare(
    repo_root: Path,
    manifest_path: Path,
    bump: str | None = None,
    version: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if (bump is None) == (version is None):
        raise ValueError("Specify exactly one of --bump or --version")

    manifest = load_manifest(manifest_path)
    manifest_errors = validate_manifest(manifest, repo_root)
    if manifest_errors:
        raise ValueError("Invalid release manifest: " + "; ".join(manifest_errors))

    current_version = read_ssot_version(manifest, repo_root)
    target_version = bump_semver(current_version, bump) if bump is not None else version
    assert target_version is not None
    validate_release_version(target_version)

    if compare_semver(target_version, current_version) <= 0:
        raise ValueError(
            f"Target version {target_version!r} must be strictly greater than current SSOT version {current_version!r}"
        )

    targets = [manifest["version_source"], *manifest.get("synchronized", [])]
    planned: list[tuple[str, Path, str, bool]] = []
    for entry in targets:
        rel = _norm_rel(entry["path"])
        file_path = repo_root / rel
        old_text = file_path.read_text(encoding="utf-8")
        new_text = _render_updated_entry(entry, repo_root, target_version)
        # Preflight in-memory readback before writing any file on disk.
        try:
            readback = _extract_entry_versions_from_text(entry, new_text)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                f"Preflight readback failed for {rel} with target version {target_version!r}: {exc}"
            ) from exc
        for label, got_ver in readback:
            if got_ver != target_version:
                raise ValueError(
                    f"Preflight readback mismatch for {label}: got {got_ver!r}, expected {target_version!r}"
                )
        planned.append((rel, file_path, new_text, new_text != old_text))

    updated_files: list[str] = []
    for rel, file_path, new_text, changed in planned:
        if changed:
            updated_files.append(rel)
            if not dry_run:
                file_path.write_text(new_text, encoding="utf-8")

    return {
        "current_version": current_version,
        "target_version": target_version,
        "dry_run": dry_run,
        "updated_files": updated_files,
        "untouched_measured": [_norm_rel(e["path"]) for e in manifest.get("measured", [])],
        "untouched_historical": [_norm_rel(e["path"]) for e in manifest.get("historical", [])],
    }


def cmd_sync(repo_root: Path, manifest_path: Path) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    manifest_errors = validate_manifest(manifest, repo_root)
    if manifest_errors:
        raise ValueError("Invalid release manifest: " + "; ".join(manifest_errors))

    protected_paths = [
        _norm_rel(e["path"])
        for cat in ("measured", "historical")
        for e in manifest.get(cat, [])
    ]
    before_protected = _hash_files(repo_root, protected_paths)

    tracked_outputs = [
        _norm_rel(e["path"]) for e in manifest.get("generated", [])
    ] + [
        _norm_rel(e["path"]) for e in manifest.get("synchronized", [])
    ]
    before_outputs = _hash_files(repo_root, tracked_outputs)

    steps: list[dict[str, Any]] = []

    render_bench = SCRIPTS_DIR / "render_benchmarks.py"
    proc_bench = subprocess.run(
        [sys.executable, str(render_bench), "--repo-root", str(repo_root), "render", "--write"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc_bench.returncode != 0:
        raise RuntimeError(
            f"render_benchmarks.py render --write failed ({proc_bench.returncode}): "
            f"{(proc_bench.stderr or proc_bench.stdout).strip()}"
        )
    steps.append({"step": "render_benchmarks", "ok": True})

    compat_script = SCRIPTS_DIR / "mongo_compat" / "compat_coverage.py"
    proc_compat = subprocess.run(
        [sys.executable, str(compat_script), "--repo-root", str(repo_root), "render", "--write"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc_compat.returncode != 0:
        raise RuntimeError(
            f"compat_coverage.py render --write failed ({proc_compat.returncode}): "
            f"{(proc_compat.stderr or proc_compat.stdout).strip()}"
        )
    steps.append({"step": "compat_coverage", "ok": True})

    site_written = build_site.sync_site(repo_root)
    steps.append({"step": "build_site", "ok": True, "written": site_written})

    after_protected = _hash_files(repo_root, protected_paths)
    mutated_protected = [
        rel for rel in protected_paths if before_protected.get(rel) != after_protected.get(rel)
    ]
    if mutated_protected:
        raise RuntimeError(
            f"sync unexpectedly mutated protected measured/historical files: {mutated_protected}"
        )

    after_outputs = _hash_files(repo_root, tracked_outputs)
    updated_files = sorted(
        rel for rel in tracked_outputs if before_outputs.get(rel) != after_outputs.get(rel)
    )

    return {
        "steps": steps,
        "updated_files": updated_files,
        "protected_verified": len(protected_paths),
    }


def cmd_check(
    repo_root: Path,
    manifest_path: Path,
    *,
    strict_provenance: bool = False,
) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    errors: list[str] = []

    manifest_errors = validate_manifest(manifest, repo_root)
    errors.extend(manifest_errors)

    ssot_version: str | None = None
    sync_details: dict[str, list[dict[str, Any]]] = {}
    unmanaged: list[dict[str, Any]] = []
    provenance: dict[str, Any] = {}
    provenance_warnings: list[str] = []
    hints: list[str] = []

    if not manifest_errors:
        try:
            ssot_version = read_ssot_version(manifest, repo_root)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"SSOT version error: {exc}")

    if ssot_version is not None:
        sync_details, sync_errors = check_synchronized_parity(manifest, repo_root, ssot_version)
        errors.extend(sync_errors)

        try:
            static_res = vvp.check_static_parity(
                repo_root,
                strict_provenance=strict_provenance,
            )
            provenance = static_res.get("provenance", {})
            provenance_warnings = static_res.get("provenance_warnings", [])
            if provenance_warnings:
                hints.append(COMPAT_REVALIDATE_HINT)
        except Exception as exc:  # noqa: BLE001
            err_msg = f"verify_version_parity: {exc}"
            errors.append(err_msg)
            if "benchmarks/results/compat_coverage.json" in err_msg:
                hints.append(COMPAT_REVALIDATE_HINT)

        unmanaged = scan_unmanaged_versions(manifest, repo_root, ssot_version)
        for item in unmanaged:
            errors.append(
                f"Unmanaged product version {item['match']!r} at {item['path']}:{item['line']}: {item['text']}"
            )

    return {
        "ok": len(errors) == 0,
        "version": ssot_version,
        "synchronized": sync_details,
        "unmanaged_versions": unmanaged,
        "provenance": provenance,
        "provenance_warnings": provenance_warnings,
        "errors": errors,
        "hints": hints,
    }


def _make_audit_check(
    check_id: str,
    scope: str,
    status: str,
    summary: str,
    *,
    details: dict[str, Any] | None = None,
    errors: list[str] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "scope": scope,
        "status": status,
        "summary": summary,
        "details": details or {},
        "errors": list(errors or []),
        "warnings": list(warnings or []),
    }


def _detect_github_repo(repo_root: Path) -> str:
    try:
        return rn.infer_github_repo(repo_root)
    except Exception:  # noqa: BLE001
        return DEFAULT_GITHUB_REPO


def _read_bench_compare_provenance(repo_root: Path) -> dict[str, Any]:
    bench_file = repo_root / "benchmarks" / "results" / "bench_compare.json"
    if not bench_file.is_file():
        raise FileNotFoundError(f"benchmarks/results/bench_compare.json not found: {bench_file}")
    try:
        data = json.loads(bench_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in {bench_file}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {bench_file}")
    prov_raw = data.get("provenance")
    if not isinstance(prov_raw, dict):
        raise ValueError(f"Missing 'provenance' object in {bench_file}")
    ver = prov_raw.get("bloodb_version")
    if not isinstance(ver, str) or not pr.SEMVER_RE.fullmatch(ver):
        raise ValueError(f"Invalid provenance.bloodb_version in {bench_file}: {ver!r}")
    prov: dict[str, Any] = {"bloodb_version": ver}
    if isinstance(prov_raw.get("bloodb_commit"), str) and prov_raw["bloodb_commit"].strip():
        prov["bloodb_commit"] = prov_raw["bloodb_commit"].strip()
    if isinstance(prov_raw.get("measured_date"), str) and prov_raw["measured_date"].strip():
        prov["measured_date"] = prov_raw["measured_date"].strip()
    return prov


def _audit_version_parity(
    repo_root: Path, manifest_path: Path
) -> tuple[dict[str, Any], str | None]:
    try:
        res = cmd_check(repo_root, manifest_path, strict_provenance=False)
    except Exception as exc:  # noqa: BLE001
        return (
            _make_audit_check(
                "version_parity",
                "offline",
                "fail",
                f"Version parity check failed: {exc}",
                errors=[str(exc)],
            ),
            None,
        )

    ssot_version = res.get("version")
    errors = list(res.get("errors", []))
    n_sync = len(res.get("synchronized", {}))
    n_unmanaged = len(res.get("unmanaged_versions", []))
    details = {
        "version": ssot_version,
        "synchronized_count": n_sync,
        "unmanaged_count": n_unmanaged,
    }
    if errors:
        return (
            _make_audit_check(
                "version_parity",
                "offline",
                "fail",
                f"Version SSOT parity failed with {len(errors)} error(s).",
                details=details,
                errors=errors,
            ),
            ssot_version,
        )
    return (
        _make_audit_check(
            "version_parity",
            "offline",
            "pass",
            f"v{ssot_version} SSOT + {n_sync} synchronized targets in parity; 0 unmanaged version literals.",
            details=details,
        ),
        ssot_version,
    )


def _audit_provenance_freshness(
    repo_root: Path, ssot_version: str | None, *, strict: bool
) -> dict[str, Any]:
    if not ssot_version:
        return _make_audit_check(
            "provenance_freshness",
            "offline",
            "fail",
            "Cannot verify provenance freshness because SSOT version could not be read.",
            errors=["Missing SSOT version from app/bloodb/package.blood"],
        )

    errors: list[str] = []
    warnings: list[str] = []
    details: dict[str, Any] = {"ssot_version": ssot_version}

    try:
        compat_prov = vvp.read_compat_coverage_provenance(repo_root)
        compat_ver = compat_prov["bloodb_version"]
        compat_matches = compat_ver == ssot_version
        compat_prov["matches_ssot"] = compat_matches
        details["compat_coverage"] = compat_prov
        if not compat_matches:
            msg = (
                f"benchmarks/results/compat_coverage.json measured on v{compat_ver} "
                f"(SSOT is v{ssot_version}); {COMPAT_REVALIDATE_HINT}"
            )
            if strict:
                errors.append(msg)
            else:
                warnings.append(msg)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"compat_coverage.json provenance error: {exc}")

    try:
        bench_prov = _read_bench_compare_provenance(repo_root)
        bench_ver = bench_prov["bloodb_version"]
        bench_matches = bench_ver == ssot_version
        bench_prov["matches_ssot"] = bench_matches
        details["bench_compare"] = bench_prov
        if not bench_matches:
            msg = (
                f"benchmarks/results/bench_compare.json measured on v{bench_ver} "
                f"(SSOT is v{ssot_version})"
            )
            if strict:
                errors.append(msg)
            else:
                warnings.append(msg)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"bench_compare.json provenance error: {exc}")

    if errors:
        return _make_audit_check(
            "provenance_freshness",
            "offline",
            "fail",
            f"Provenance freshness failed ({len(errors)} error(s)).",
            details=details,
            errors=errors,
            warnings=warnings,
        )
    if warnings:
        return _make_audit_check(
            "provenance_freshness",
            "offline",
            "warn",
            f"Measured provenance lags behind v{ssot_version} ({len(warnings)} notice(s); pass --strict to fail).",
            details=details,
            warnings=warnings,
        )
    return _make_audit_check(
        "provenance_freshness",
        "offline",
        "pass",
        f"compat_coverage.json and bench_compare.json match v{ssot_version}.",
        details=details,
    )


def _audit_changelog_integrity(repo_root: Path, ssot_version: str | None) -> dict[str, Any]:
    if not ssot_version:
        return _make_audit_check(
            "changelog_integrity",
            "offline",
            "fail",
            "Cannot verify CHANGELOG.md because SSOT version could not be read.",
            errors=["Missing SSOT version from app/bloodb/package.blood"],
        )

    changelog_path = repo_root / "CHANGELOG.md"
    if not changelog_path.is_file():
        return _make_audit_check(
            "changelog_integrity",
            "offline",
            "fail",
            "CHANGELOG.md not found.",
            errors=[f"CHANGELOG.md not found: {changelog_path}"],
        )

    try:
        changelog_text = changelog_path.read_text(encoding="utf-8")
        extracted = rn.extract_version_notes(changelog_text=changelog_text, version=ssot_version)
    except Exception as exc:  # noqa: BLE001
        return _make_audit_check(
            "changelog_integrity",
            "offline",
            "fail",
            f"CHANGELOG.md missing or invalid section for v{ssot_version}.",
            details={"version": ssot_version},
            errors=[str(exc)],
        )

    if not extracted.strip():
        return _make_audit_check(
            "changelog_integrity",
            "offline",
            "fail",
            f"CHANGELOG.md section for v{ssot_version} is empty.",
            details={"version": ssot_version},
            errors=[f"Extracted release notes for v{ssot_version} are empty"],
        )

    line_count = len(extracted.strip().splitlines())
    return _make_audit_check(
        "changelog_integrity",
        "offline",
        "pass",
        f"CHANGELOG.md contains non-empty release notes for v{ssot_version} ({line_count} line(s)).",
        details={"version": ssot_version, "lines": line_count},
    )


def _audit_site_sync(repo_root: Path) -> dict[str, Any]:
    try:
        drifts = build_site.check_site(repo_root)
    except Exception as exc:  # noqa: BLE001
        return _make_audit_check(
            "site_sync",
            "offline",
            "fail",
            f"Static site sync check failed: {exc}",
            errors=[str(exc)],
        )

    if drifts:
        return _make_audit_check(
            "site_sync",
            "offline",
            "fail",
            f"Static site assets out of sync ({len(drifts)} file(s)).",
            details={"drifts": drifts},
            errors=drifts,
        )

    return _make_audit_check(
        "site_sync",
        "offline",
        "pass",
        "site/data, site/assets/svg, and site/js/bloodb_wasm_client.mjs are in sync.",
        details={"drifts": []},
    )


def _collect_yaml_tokens(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                out.append(k)
            _collect_yaml_tokens(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_yaml_tokens(item, out)


def _is_sha_pinned_action(uses_ref: str) -> bool:
    ref = uses_ref.strip()
    if not ref:
        return False
    if ref.startswith("./") or ref.startswith("../") or ref.startswith("docker://"):
        return True
    if "@" not in ref:
        return False
    _, pin = ref.rsplit("@", 1)
    return bool(ACTION_SHA_RE.fullmatch(pin.strip()))


def _audit_workflow_security(repo_root: Path) -> dict[str, Any]:
    wf_dir = repo_root / ".github" / "workflows"
    if not wf_dir.is_dir():
        return _make_audit_check(
            "workflow_security",
            "offline",
            "fail",
            "Workflow directory .github/workflows not found.",
            errors=[f"Directory not found: {wf_dir}"],
        )

    wf_files = sorted(
        p for p in wf_dir.iterdir() if p.is_file() and p.suffix in (".yml", ".yaml")
    )
    if not wf_files:
        return _make_audit_check(
            "workflow_security",
            "offline",
            "fail",
            "No GitHub Actions workflow files found under .github/workflows.",
            errors=["No .yml/.yaml workflow files found"],
        )

    errors: list[str] = []
    audited_workflows: list[str] = []
    checked_actions = 0

    for wf_path in wf_files:
        rel = wf_path.relative_to(repo_root).as_posix()
        audited_workflows.append(rel)
        raw_text = wf_path.read_text(encoding="utf-8")
        try:
            parsed = ve.validate_yaml_structure(raw_text, rel)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{rel}: YAML validation failed: {exc}")
            continue

        top_perms = parsed.get("permissions")
        if not isinstance(top_perms, dict) or not top_perms:
            errors.append(f"{rel}: missing explicit top-level 'permissions:' block")

        jobs = parsed.get("jobs")
        if not isinstance(jobs, dict) or not jobs:
            errors.append(f"{rel}: missing or empty 'jobs:' mapping")
            continue

        for job_name, job_cfg in jobs.items():
            if not isinstance(job_cfg, dict):
                continue
            job_uses = job_cfg.get("uses")
            if isinstance(job_uses, str):
                checked_actions += 1
                if not _is_sha_pinned_action(job_uses):
                    errors.append(
                        f"{rel} (job {job_name}): unpinned reusable workflow uses={job_uses!r} (expected 40-hex SHA)"
                    )
            steps = job_cfg.get("steps")
            if isinstance(steps, list):
                for idx, step in enumerate(steps, start=1):
                    if not isinstance(step, dict):
                        continue
                    step_uses = step.get("uses")
                    if isinstance(step_uses, str):
                        checked_actions += 1
                        if not _is_sha_pinned_action(step_uses):
                            step_label = step.get("name") or f"step #{idx}"
                            errors.append(
                                f"{rel} ({job_name} / {step_label}): unpinned action uses={step_uses!r} (expected 40-hex SHA)"
                            )

        if wf_path.name == "release.yml":
            has_id_token_write = (
                isinstance(top_perms, dict) and top_perms.get("id-token") == "write"
            )
            publish_npm_job = jobs.get("publish-npm")
            if isinstance(publish_npm_job, dict):
                job_perms = publish_npm_job.get("permissions")
                if isinstance(job_perms, dict) and job_perms.get("id-token") == "write":
                    has_id_token_write = True
            else:
                for job_cfg in jobs.values():
                    if isinstance(job_cfg, dict):
                        job_perms = job_cfg.get("permissions")
                        if isinstance(job_perms, dict) and job_perms.get("id-token") == "write":
                            has_id_token_write = True
            if not has_id_token_write:
                errors.append(
                    f"{rel}: missing 'id-token: write' permission required for npm Trusted Publishing (OIDC)"
                )

            tokens: list[str] = []
            _collect_yaml_tokens(parsed, tokens)
            if any("NPM_TOKEN" in tok for tok in tokens):
                errors.append(
                    f"{rel}: references NPM_TOKEN (violates npm Trusted Publishing OIDC-only policy)"
                )

    details = {
        "workflows": audited_workflows,
        "actions_checked": checked_actions,
    }
    if errors:
        return _make_audit_check(
            "workflow_security",
            "offline",
            "fail",
            f"Workflow security audit failed with {len(errors)} violation(s) across {len(audited_workflows)} workflow(s).",
            details=details,
            errors=errors,
        )

    return _make_audit_check(
        "workflow_security",
        "offline",
        "pass",
        f"Audited {len(audited_workflows)} workflow(s) and {checked_actions} action reference(s): all SHA-pinned, explicit permissions, OIDC policy verified.",
        details=details,
    )


def _query_git_release_tags(repo_root: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "tag", "--list", "v*"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git tag --list failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
        )
    valid_versions: list[str] = []
    for line in proc.stdout.splitlines():
        tag = line.strip()
        if not tag.startswith("v"):
            continue
        ver = tag[1:]
        try:
            parse_semver(ver)
        except ValueError:
            continue
        valid_versions.append(ver)
    valid_versions.sort(key=cmp_to_key(compare_semver))
    return [f"v{ver}" for ver in valid_versions]


def _fetch_github_release(repo: str, tag: str) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "gh",
            "release",
            "view",
            tag,
            "--repo",
            repo,
            "--json",
            "tagName,isDraft,isPrerelease,assets,url",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"gh release view {tag} --repo {repo} failed ({proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Malformed JSON from gh release view: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected non-object response from gh release view")
    return data


def _fetch_npm_latest_version(package_name: str = NPM_PACKAGE_NAME) -> str:
    encoded = urllib.parse.quote(package_name, safe="")
    url = f"https://registry.npmjs.org/{encoded}/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "BlooDB-Release-Audit",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise RuntimeError(f"npm registry returned HTTP {status} for {url}")
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to query npm registry {url}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Malformed JSON from npm registry {url}: {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("version"), str):
        raise RuntimeError(f"npm registry response missing 'version' field for {package_name}")
    ver = payload["version"].strip()
    parse_semver(ver)
    return ver


def _audit_online_git_tag(repo_root: Path, ssot_version: str | None) -> dict[str, Any]:
    if not ssot_version:
        return _make_audit_check(
            "online_git_tag",
            "online",
            "fail",
            "Cannot check git tags because SSOT version could not be read.",
            errors=["Missing SSOT version from app/bloodb/package.blood"],
        )

    expected_tag = f"v{ssot_version}"
    try:
        tags = _query_git_release_tags(repo_root)
    except Exception as exc:  # noqa: BLE001
        return _make_audit_check(
            "online_git_tag",
            "online",
            "fail",
            f"Failed to query git tags: {exc}",
            details={"expected_tag": expected_tag},
            errors=[str(exc)],
        )

    latest_tag = tags[-1] if tags else None
    details = {
        "expected_tag": expected_tag,
        "latest_tag": latest_tag,
        "tag_count": len(tags),
    }
    errors: list[str] = []
    if not tags:
        errors.append(f"No SemVer vX.Y.Z git tags found (expected {expected_tag})")
    else:
        if expected_tag not in tags:
            errors.append(f"Expected release tag {expected_tag} not found (latest tag: {latest_tag})")
        elif latest_tag != expected_tag:
            errors.append(f"Latest git tag is {latest_tag}, which differs from SSOT tag {expected_tag}")

    if errors:
        return _make_audit_check(
            "online_git_tag",
            "online",
            "fail",
            f"Git tag drift detected (expected {expected_tag}, latest {latest_tag}).",
            details=details,
            errors=errors,
        )

    return _make_audit_check(
        "online_git_tag",
        "online",
        "pass",
        f"Latest git tag {latest_tag} matches SSOT v{ssot_version}.",
        details=details,
    )


def _audit_online_github_release(repo: str, ssot_version: str | None) -> dict[str, Any]:
    if not ssot_version:
        return _make_audit_check(
            "online_github_release",
            "online",
            "fail",
            "Cannot check GitHub Release because SSOT version could not be read.",
            errors=["Missing SSOT version from app/bloodb/package.blood"],
        )

    tag = f"v{ssot_version}"
    expected_assets = [
        "SHA256SUMS.txt",
        *(f"bloodb-v{ssot_version}-{plat}.tar.gz" for plat in RELEASE_PLATFORMS),
    ]
    try:
        rel_data = _fetch_github_release(repo, tag)
    except Exception as exc:  # noqa: BLE001
        return _make_audit_check(
            "online_github_release",
            "online",
            "fail",
            f"Failed to query GitHub Release {tag} in {repo}.",
            details={"repo": repo, "tag": tag, "expected_assets": expected_assets},
            errors=[str(exc)],
        )

    raw_assets = rel_data.get("assets")
    asset_names: list[str] = []
    if isinstance(raw_assets, list):
        for item in raw_assets:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                asset_names.append(item["name"])
            elif isinstance(item, str):
                asset_names.append(item)

    missing_assets = [name for name in expected_assets if name not in asset_names]
    actual_tag = rel_data.get("tagName")
    is_draft = rel_data.get("isDraft") is True
    is_prerelease = rel_data.get("isPrerelease") is True
    try:
        is_stable_ssot = len(parse_semver(ssot_version)[3]) == 0
    except ValueError:
        is_stable_ssot = True

    errors: list[str] = []
    if not isinstance(actual_tag, str) or actual_tag != tag:
        errors.append(
            f"GitHub Release tagName mismatch: got {actual_tag!r}, expected {tag!r}"
        )
    if is_draft:
        errors.append(f"GitHub Release {tag} is still a draft")
    if is_stable_ssot and is_prerelease:
        errors.append(
            f"GitHub Release {tag} is marked as a prerelease for stable SSOT version {ssot_version}"
        )
    if missing_assets:
        errors.append(f"GitHub Release {tag} missing required asset(s): {', '.join(missing_assets)}")

    details = {
        "repo": repo,
        "tag": tag,
        "tag_name": actual_tag,
        "url": rel_data.get("url", ""),
        "is_draft": is_draft,
        "is_prerelease": is_prerelease,
        "expected_assets": expected_assets,
        "present_assets": sorted(asset_names),
        "missing_assets": missing_assets,
    }
    if errors:
        return _make_audit_check(
            "online_github_release",
            "online",
            "fail",
            f"GitHub Release {tag} verification failed ({len(errors)} issue(s)).",
            details=details,
            errors=errors,
        )

    return _make_audit_check(
        "online_github_release",
        "online",
        "pass",
        f"GitHub Release {tag} published with SHA256SUMS.txt and all {len(RELEASE_PLATFORMS)} platform tarballs.",
        details=details,
    )


def _audit_online_npm_registry(ssot_version: str | None) -> dict[str, Any]:
    if not ssot_version:
        return _make_audit_check(
            "online_npm_registry",
            "online",
            "fail",
            "Cannot check npm registry because SSOT version could not be read.",
            errors=["Missing SSOT version from app/bloodb/package.blood"],
        )

    try:
        npm_ver = _fetch_npm_latest_version(NPM_PACKAGE_NAME)
    except Exception as exc:  # noqa: BLE001
        return _make_audit_check(
            "online_npm_registry",
            "online",
            "fail",
            f"Failed to query npm registry for {NPM_PACKAGE_NAME}.",
            details={"package": NPM_PACKAGE_NAME, "expected_version": ssot_version},
            errors=[str(exc)],
        )

    details = {
        "package": NPM_PACKAGE_NAME,
        "expected_version": ssot_version,
        "published_version": npm_ver,
    }
    if npm_ver != ssot_version:
        return _make_audit_check(
            "online_npm_registry",
            "online",
            "fail",
            f"npm registry drift: {NPM_PACKAGE_NAME}@latest is {npm_ver}, expected {ssot_version}.",
            details=details,
            errors=[f"{NPM_PACKAGE_NAME}@latest={npm_ver!r} (expected {ssot_version!r})"],
        )

    return _make_audit_check(
        "online_npm_registry",
        "online",
        "pass",
        f"npm registry {NPM_PACKAGE_NAME}@latest matches v{ssot_version}.",
        details=details,
    )


def cmd_audit(
    repo_root: Path,
    manifest_path: Path,
    *,
    online: bool = False,
    strict: bool = False,
    repo: str | None = None,
) -> dict[str, Any]:
    resolved_repo = repo.strip() if isinstance(repo, str) and repo.strip() else _detect_github_repo(repo_root)

    checks: list[dict[str, Any]] = []
    parity_check, ssot_version = _audit_version_parity(repo_root, manifest_path)
    checks.append(parity_check)
    checks.append(_audit_provenance_freshness(repo_root, ssot_version, strict=strict))
    checks.append(_audit_changelog_integrity(repo_root, ssot_version))
    checks.append(_audit_site_sync(repo_root))
    checks.append(_audit_workflow_security(repo_root))

    if online:
        checks.append(_audit_online_git_tag(repo_root, ssot_version))
        checks.append(_audit_online_github_release(resolved_repo, ssot_version))
        checks.append(_audit_online_npm_registry(ssot_version))

    if strict:
        for chk in checks:
            if chk["status"] == "warn":
                chk["status"] = "fail"
                chk["errors"].extend(chk["warnings"])

    counts = {
        "pass": sum(1 for c in checks if c["status"] == "pass"),
        "warn": sum(1 for c in checks if c["status"] == "warn"),
        "fail": sum(1 for c in checks if c["status"] == "fail"),
        "total": len(checks),
    }
    return {
        "ok": counts["fail"] == 0,
        "version": ssot_version,
        "repo": resolved_repo,
        "online": online,
        "strict": strict,
        "summary": counts,
        "checks": checks,
    }


def _format_audit_human(report: dict[str, Any]) -> str:
    counts = report["summary"]
    ver_label = f"v{report['version']}" if report.get("version") else "unknown"
    mode_bits = ["online" if report["online"] else "offline"]
    if report["strict"]:
        mode_bits.append("strict")
    mode_str = ", ".join(mode_bits)

    if not report["ok"]:
        header = f"[RELEASE AUDIT FAIL] {ver_label} ({report['repo']}; {mode_str})"
    elif counts["warn"] > 0:
        header = f"[RELEASE AUDIT OK WITH WARNINGS] {ver_label} ({report['repo']}; {mode_str})"
    else:
        header = f"[RELEASE AUDIT OK] {ver_label} ({report['repo']}; {mode_str})"

    lines = [
        header,
        f"Summary: {counts['pass']} passed, {counts['warn']} warning(s), {counts['fail']} failed ({counts['total']} total)",
    ]
    for chk in report["checks"]:
        tag = chk["status"].upper()
        lines.append(f"  [{tag}] {chk['id']} ({chk['scope']}): {chk['summary']}")
        for warn in chk.get("warnings", []):
            lines.append(f"    ! {warn}")
        for err in chk.get("errors", []):
            lines.append(f"    - {err}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="BlooDB release automation orchestrator (SSOT, sync, hygiene checks)."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Path to repository root (default: auto-detected).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to release_manifest.json (default: <repo-root>/scripts/release_manifest.json).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show SSOT version, manifest coverage, and parity status.")

    p_prep = sub.add_parser(
        "prepare",
        help="Validate SemVer ordering and batch-update synchronized release files.",
    )
    grp = p_prep.add_mutually_exclusive_group(required=True)
    grp.add_argument("--bump", choices=("patch", "minor", "major"), help="SemVer bump level.")
    grp.add_argument("--version", type=str, help="Explicit target SemVer version (X.Y.Z).")
    p_prep.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned version updates without modifying any files.",
    )

    sub.add_parser(
        "sync",
        help="Idempotently regenerate generated artifacts without mutating measured/historical files.",
    )
    p_check = sub.add_parser(
        "check",
        help="Enforce manifest integrity, SemVer parity, and unmanaged product version hygiene.",
    )
    p_check.add_argument(
        "--strict-provenance",
        action="store_true",
        help="Require measured compatibility provenance in benchmarks/results/compat_coverage.json to match SSOT version (release gate).",
    )

    p_audit = sub.add_parser(
        "audit",
        help="Run comprehensive offline (and optional --online) release health and workflow security checks.",
    )
    p_audit.add_argument(
        "--online",
        action="store_true",
        help="Also query git release tags, GitHub Release assets, and npm registry version.",
    )
    p_audit.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings (such as stale benchmark/compat provenance) as failures.",
    )
    p_audit.add_argument(
        "--repo",
        type=str,
        default=None,
        help=f"GitHub repository in owner/repo format (default: auto-detected from origin or {DEFAULT_GITHUB_REPO}).",
    )
    p_audit.add_argument(
        "--json",
        dest="audit_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    emit_json = bool(getattr(args, "json", False) or getattr(args, "audit_json", False))
    repo_root = args.repo_root.resolve()
    manifest_path = (
        args.manifest.resolve() if args.manifest is not None else (repo_root / DEFAULT_MANIFEST_REL)
    )

    try:
        if args.command == "status":
            res = cmd_status(repo_root, manifest_path)
            if emit_json:
                print(json.dumps(res, indent=2))
            else:
                counts = res["manifest_counts"]
                parity_str = "IN SYNC" if res["in_sync"] else "OUT OF SYNC"
                print(f"BlooDB SSOT Version: v{res['version']} ({res['version_source']})")
                print(
                    "Manifest Coverage: "
                    f"version_source={counts['version_source']}, "
                    f"synchronized={counts['synchronized']}, "
                    f"generated={counts['generated']}, "
                    f"measured={counts['measured']}, "
                    f"historical={counts['historical']}"
                )
                print(f"Parity Status: {parity_str}")
                for err in res["manifest_errors"] + res["synchronized_errors"]:
                    print(f"  - {err}")
                if res["static_parity_error"]:
                    print(f"  - {res['static_parity_error']}")
                    if "benchmarks/results/compat_coverage.json" in res["static_parity_error"]:
                        print(f"Hint: {COMPAT_REVALIDATE_HINT}")
                for warn in res.get("provenance_warnings", []):
                    print(f"[PROVENANCE NOTICE] {warn}")
                if res.get("provenance_warnings"):
                    print(f"Hint: {COMPAT_REVALIDATE_HINT}")
            return 0

        if args.command == "prepare":
            res = cmd_prepare(
                repo_root,
                manifest_path,
                bump=args.bump,
                version=args.version,
                dry_run=args.dry_run,
            )
            if emit_json:
                print(json.dumps(res, indent=2))
            else:
                mode = "DRY-RUN" if res["dry_run"] else "UPDATED"
                print(
                    f"[RELEASE PREPARE {mode}] v{res['current_version']} -> v{res['target_version']} "
                    f"({len(res['updated_files'])} file(s))"
                )
                for rel in res["updated_files"]:
                    print(f"  - {rel}")
                if not res["dry_run"]:
                    print(f"Hint: {COMPAT_REVALIDATE_HINT}")
            return 0

        if args.command == "sync":
            res = cmd_sync(repo_root, manifest_path)
            if emit_json:
                print(json.dumps(res, indent=2))
            else:
                print(
                    f"[RELEASE SYNC OK] Regenerated artifacts ({len(res['updated_files'])} updated, "
                    f"{res['protected_verified']} measured/historical files verified untouched)."
                )
                for rel in res["updated_files"]:
                    print(f"  - {rel}")
            return 0

        if args.command == "check":
            res = cmd_check(
                repo_root,
                manifest_path,
                strict_provenance=bool(args.strict_provenance),
            )
            if emit_json:
                print(json.dumps(res, indent=2))
            elif res["ok"]:
                n_sync = len(res["synchronized"])
                print(
                    f"[RELEASE CHECK OK] v{res['version']} SSOT + {n_sync} synchronized targets "
                    "in parity; 0 unmanaged product version literals."
                )
                for warn in res.get("provenance_warnings", []):
                    print(f"[PROVENANCE NOTICE] {warn}")
                for hint in res.get("hints", []):
                    print(f"Hint: {hint}")
            else:
                print("[RELEASE CHECK FAIL]", file=sys.stderr)
                for err in res["errors"]:
                    print(f"  - {err}", file=sys.stderr)
                for hint in res.get("hints", []):
                    print(f"Hint: {hint}", file=sys.stderr)
            return 0 if res["ok"] else 1

        if args.command == "audit":
            res = cmd_audit(
                repo_root,
                manifest_path,
                online=bool(args.online),
                strict=bool(args.strict),
                repo=args.repo,
            )
            if emit_json:
                print(json.dumps(res, indent=2))
            else:
                out_stream = sys.stdout if res["ok"] else sys.stderr
                print(_format_audit_human(res), file=out_stream)
            return 0 if res["ok"] else 1
    except Exception as exc:  # noqa: BLE001
        if emit_json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"[RELEASE ERROR] {exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
