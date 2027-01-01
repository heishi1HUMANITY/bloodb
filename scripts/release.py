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
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_site  # noqa: E402
import package_release as pr  # noqa: E402
import verify_version_parity as vvp  # noqa: E402

REPO_ROOT = SCRIPTS_DIR.parent
DEFAULT_MANIFEST_REL = Path("scripts/release_manifest.json")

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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    manifest_path = (
        args.manifest.resolve() if args.manifest is not None else (repo_root / DEFAULT_MANIFEST_REL)
    )

    try:
        if args.command == "status":
            res = cmd_status(repo_root, manifest_path)
            if args.json:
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
            if args.json:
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
            if args.json:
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
            if args.json:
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
    except Exception as exc:  # noqa: BLE001
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"[RELEASE ERROR] {exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
