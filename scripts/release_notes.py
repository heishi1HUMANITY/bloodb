#!/usr/bin/env python3
"""Release notes generator, coverage/migration validator, and CHANGELOG extractor.

Pure Python stdlib tool supporting:
  - `generate`: render a versioned Keep a Changelog section from merged PRs
    (with optional idempotent in-place `CHANGELOG.md` update and `--dry-run`).
  - `extract`: extract the exact Markdown body for a given version from
    `CHANGELOG.md` for GitHub Release Notes (failing closed if missing/empty).
  - `check`: enforce 100% PR coverage (every merged PR included or marked
    `release-note:skip`) and breaking-change migration note requirements.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
DEFAULT_REPO = "heishi1HUMANITY/bloodb"
DEFAULT_CHANGELOG_REL = Path("CHANGELOG.md")
DEFAULT_MIGRATION_DOC_REL = Path("docs/migration.md")

SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-((?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*))?$",
    re.ASCII,
)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)

CATEGORY_ORDER: tuple[str, ...] = (
    "Breaking Changes",
    "Security",
    "Features",
    "Bug Fixes",
    "Compatibility",
    "Performance",
    "Documentation",
    "Maintenance",
)

SKIP_LABELS = frozenset({"release-note:skip", "release-notes:skip"})
BREAKING_LABELS = frozenset({"breaking", "breaking-change", "breaking_change", "breaking change"})

LABEL_CATEGORY_PRIORITY: tuple[tuple[str, frozenset[str]], ...] = (
    ("Breaking Changes", BREAKING_LABELS),
    ("Security", frozenset({"security"})),
    ("Compatibility", frozenset({"compat", "compatibility", "mongodb-compat", "wire"})),
    ("Performance", frozenset({"perf", "performance"})),
    ("Features", frozenset({"feat", "feature", "enhancement"})),
    ("Bug Fixes", frozenset({"fix", "bug", "bugfix", "bug-fix"})),
    ("Documentation", frozenset({"docs", "doc", "documentation"})),
    (
        "Maintenance",
        frozenset(
            {
                "chore",
                "ci",
                "build",
                "refactor",
                "test",
                "tests",
                "deps",
                "dependencies",
                "maintenance",
                "style",
                "revert",
            }
        ),
    ),
)

CONVENTIONAL_PREFIX_RE = re.compile(
    r"^(?P<type>[A-Za-z][A-Za-z0-9_-]*)(?:\((?P<scope>[^)]+)\))?(?P<bang>!)?:\s*(?P<desc>.+)$"
)

CONVENTIONAL_TYPE_TO_CATEGORY: dict[str, str] = {
    "security": "Security",
    "sec": "Security",
    "compat": "Compatibility",
    "perf": "Performance",
    "feat": "Features",
    "fix": "Bug Fixes",
    "docs": "Documentation",
    "doc": "Documentation",
    "chore": "Maintenance",
    "ci": "Maintenance",
    "build": "Maintenance",
    "refactor": "Maintenance",
    "test": "Maintenance",
    "tests": "Maintenance",
    "style": "Maintenance",
    "revert": "Maintenance",
    "deps": "Maintenance",
}

SKIP_TRAILER_RE = re.compile(r"(?im)^\s*release-notes?\s*:\s*skip\s*$")
BREAKING_FOOTER_RE = re.compile(r"(?im)^\s*BREAKING[ -]CHANGE\s*:\s*(.*)$")
MIGRATION_HEADING_RE = re.compile(
    r"(?im)^#{1,6}\s+(?:migration(?:\s+(?:notes?|guide|steps?))?|upgrading(?:\b.*)?|upgrade\s+guide)\s*$"
)
MIGRATION_FIELD_RE = re.compile(
    r"(?im)^\s*(?:migration(?:\s+(?:notes?|guide))?|upgrade\s+notes?)\s*:\s*(.+?)\s*$"
)
MIGRATION_DOC_LINK_RE = re.compile(
    r"docs/migration\.md(?:#([A-Za-z0-9_-]+))?",
    re.IGNORECASE,
)
PLACEHOLDER_VALUES = frozenset({"tbd", "todo", "n/a", "na", "none", "-", "...", "pending"})

SQUASH_PR_NUM_RE = re.compile(r"\(#([1-9][0-9]*)\)\s*$")
MERGE_PR_NUM_RE = re.compile(r"^Merge pull request #([1-9][0-9]*)\b")
HEADING_H2_RE = re.compile(
    r"^##\s+(?:\[(?P<bracket>[^\]]+)\]|(?P<bare>v?[^\s]+))(?:\s+-\s+(?P<date>.+))?\s*$"
)
REF_LINK_RE = re.compile(r"^\[([^\]]+)\]:\s*(\S+)\s*$")
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    body: str = ""
    labels: tuple[str, ...] = ()
    url: str = ""
    author: str = ""
    merged_at: str = ""
    commit_sha: str = ""


def normalize_version(raw: str) -> str:
    """Normalize X.Y.Z or vX.Y.Z (including prereleases) to strict SemVer X.Y.Z."""
    if not isinstance(raw, str):
        raise ValueError(f"Version must be a string, got {type(raw).__name__}")
    trimmed = raw.strip()
    if not trimmed:
        raise ValueError("Version must not be empty")
    if trimmed.startswith("v"):
        trimmed = trimmed[1:]
    if not SEMVER_RE.fullmatch(trimmed):
        raise ValueError(f"Invalid SemVer version: {raw!r}")
    return trimmed


def _semver_sort_key(version: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]:
    m = SEMVER_RE.fullmatch(version)
    if not m:
        raise ValueError(f"Invalid SemVer version: {version!r}")
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre_raw = m.group(4)
    if not pre_raw:
        return (major, minor, patch, 1, ())
    pre_parts: list[tuple[int, int | str]] = []
    for ident in pre_raw.split("."):
        if ident.isdigit():
            pre_parts.append((0, int(ident)))
        else:
            pre_parts.append((1, ident))
    return (major, minor, patch, 0, tuple(pre_parts))


def _slugify_github_heading(heading_text: str) -> str:
    text = heading_text.strip().lower()
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"[^a-z0-9 -]", "", text)
    return text.replace(" ", "-")


def _extract_markdown_anchors(markdown_text: str) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = MD_HEADING_RE.match(line)
        if not m:
            continue
        base = _slugify_github_heading(m.group(2))
        if not base:
            continue
        seen = counts.get(base, 0)
        slug = base if seen == 0 else f"{base}-{seen}"
        counts[base] = seen + 1
        anchors.add(slug)
    return anchors


def _is_placeholder_text(text: str) -> bool:
    cleaned = HTML_COMMENT_RE.sub("", text).strip()
    if not cleaned:
        return True
    normalized = re.sub(r"[*_`>\s]+", " ", cleaned).strip().lower()
    return normalized in PLACEHOLDER_VALUES


def _extract_labels(raw_labels: Any) -> tuple[str, ...]:
    if raw_labels is None:
        return ()
    if not isinstance(raw_labels, list):
        raise ValueError(f"PR labels must be a list, got {type(raw_labels).__name__}")
    result: list[str] = []
    for item in raw_labels:
        if isinstance(item, str):
            val = item.strip()
            if val:
                result.append(val)
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            val = item["name"].strip()
            if val:
                result.append(val)
        else:
            raise ValueError(f"Invalid PR label entry: {item!r}")
    return tuple(result)


def _extract_author(raw_pr: dict[str, Any]) -> str:
    author = raw_pr.get("author")
    if isinstance(author, str):
        return author.strip()
    if isinstance(author, dict) and isinstance(author.get("login"), str):
        return author["login"].strip()
    user = raw_pr.get("user")
    if isinstance(user, dict) and isinstance(user.get("login"), str):
        return user["login"].strip()
    return ""


def parse_prs_payload(payload: Any, repo: str = DEFAULT_REPO) -> list[PullRequest]:
    """Parse PR objects from a JSON list or {prs|pull_requests: [...]} object."""
    if isinstance(payload, dict):
        if "prs" in payload:
            raw_list = payload["prs"]
        elif "pull_requests" in payload:
            raw_list = payload["pull_requests"]
        else:
            raise ValueError("JSON object payload must contain a 'prs' or 'pull_requests' list")
    elif isinstance(payload, list):
        raw_list = payload
    else:
        raise ValueError(f"PR JSON payload must be a list or object, got {type(payload).__name__}")

    if not isinstance(raw_list, list):
        raise ValueError("PR list in JSON payload must be an array")

    prs: list[PullRequest] = []
    seen_numbers: set[int] = set()
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            raise ValueError(f"PR entry at index {idx} must be a JSON object")
        number = item.get("number")
        if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
            raise ValueError(f"PR entry at index {idx} has invalid 'number': {number!r}")
        if number in seen_numbers:
            raise ValueError(f"Duplicate PR number #{number} in input")
        seen_numbers.add(number)

        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"PR #{number} is missing a non-empty 'title'")

        body = item.get("body")
        if body is None:
            body_str = ""
        elif isinstance(body, str):
            body_str = body
        else:
            raise ValueError(f"PR #{number} has non-string 'body'")

        labels = _extract_labels(item.get("labels"))
        url = str(item.get("url") or item.get("html_url") or "").strip()
        if not url and repo:
            url = f"https://github.com/{repo}/pull/{number}"

        merged_at = str(item.get("mergedAt") or item.get("merged_at") or "").strip()
        commit_sha = ""
        mc = item.get("mergeCommit")
        if isinstance(mc, dict) and isinstance(mc.get("oid"), str):
            commit_sha = mc["oid"].strip()
        elif isinstance(item.get("merge_commit_sha"), str):
            commit_sha = item["merge_commit_sha"].strip()

        prs.append(
            PullRequest(
                number=number,
                title=title.strip(),
                body=body_str,
                labels=labels,
                url=url,
                author=_extract_author(item),
                merged_at=merged_at,
                commit_sha=commit_sha,
            )
        )
    return prs


def load_prs_from_json_file(path_arg: str, repo: str = DEFAULT_REPO) -> list[PullRequest]:
    """Load PR records from a JSON file path or '-' for stdin."""
    if path_arg == "-":
        raw_text = sys.stdin.read()
    else:
        p = Path(path_arg)
        if not p.is_file():
            raise FileNotFoundError(f"PR JSON file not found: {p}")
        raw_text = p.read_text(encoding="utf-8")
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in PR input {path_arg!r}: {exc}") from exc
    return parse_prs_payload(payload, repo=repo)


def _run_git(repo_root: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def infer_github_repo(repo_root: Path) -> str:
    proc = _run_git(repo_root, ["remote", "get-url", "origin"], check=False)
    if proc.returncode != 0:
        return DEFAULT_REPO
    url = proc.stdout.strip()
    m = re.search(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$", url)
    return m.group(1) if m else DEFAULT_REPO


def detect_previous_tag(
    repo_root: Path,
    to_ref: str = "HEAD",
    exclude_version: str | None = None,
) -> str | None:
    """Detect the latest reachable v* SemVer tag before `to_ref`."""
    proc = _run_git(repo_root, ["tag", "--merged", to_ref, "v*"], check=False)
    if proc.returncode != 0:
        return None
    exclude_norm = normalize_version(exclude_version) if exclude_version else None
    candidates: list[tuple[tuple[Any, ...], str]] = []
    for raw_tag in proc.stdout.splitlines():
        tag = raw_tag.strip()
        if not tag.startswith("v"):
            continue
        ver_str = tag[1:]
        if not SEMVER_RE.fullmatch(ver_str):
            continue
        if exclude_norm is not None and ver_str == exclude_norm:
            continue
        candidates.append((_semver_sort_key(ver_str), tag))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[-1][1]


def collect_prs_from_git(
    repo_root: Path,
    from_tag: str | None = None,
    to_ref: str = "HEAD",
    repo: str = DEFAULT_REPO,
) -> list[PullRequest]:
    """Extract merged PR records from git log in `<from_tag>..<to_ref>`."""
    rev_range = f"{from_tag}..{to_ref}" if from_tag else to_ref
    sep_rec = "\x1e"
    sep_fld = "\x1f"
    proc = _run_git(
        repo_root,
        ["log", "--reverse", f"--format=%H{sep_fld}%s{sep_fld}%b{sep_rec}", rev_range],
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip()
        raise RuntimeError(f"git log {rev_range} failed (exit {proc.returncode}): {err}")

    prs: list[PullRequest] = []
    seen: set[int] = set()
    for record in proc.stdout.split(sep_rec):
        record = record.strip("\r\n")
        if not record:
            continue
        parts = record.split(sep_fld, 2)
        if len(parts) < 2:
            continue
        sha = parts[0].strip()
        subject = parts[1].strip()
        body = parts[2].strip() if len(parts) > 2 else ""

        pr_num: int | None = None
        clean_title = subject
        m_merge = MERGE_PR_NUM_RE.match(subject)
        if m_merge:
            pr_num = int(m_merge.group(1))
            first_body_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
            if first_body_line:
                clean_title = first_body_line
        else:
            m_squash = SQUASH_PR_NUM_RE.search(subject)
            if m_squash:
                pr_num = int(m_squash.group(1))
                clean_title = subject[: m_squash.start()].strip()

        if pr_num is None or pr_num in seen:
            continue
        seen.add(pr_num)

        labels: list[str] = []
        for line in body.splitlines():
            m_lbl = re.match(r"(?i)^\s*labels?\s*:\s*(.+)$", line)
            if m_lbl:
                for tok in m_lbl.group(1).split(","):
                    t = tok.strip()
                    if t:
                        labels.append(t)

        prs.append(
            PullRequest(
                number=pr_num,
                title=clean_title or subject,
                body=body,
                labels=tuple(labels),
                url=f"https://github.com/{repo}/pull/{pr_num}" if repo else "",
                commit_sha=sha,
            )
        )
    return prs


def collect_prs_from_gh(
    repo_root: Path,
    from_tag: str | None = None,
    to_ref: str = "HEAD",
    repo: str = DEFAULT_REPO,
) -> list[PullRequest]:
    """Discover PR numbers from git range and enrich metadata via `gh pr view`."""
    if shutil.which("gh") is None:
        raise RuntimeError(
            "GitHub CLI ('gh') not found in PATH; required for authoritative PR metadata lookup"
        )
    git_prs = collect_prs_from_git(repo_root=repo_root, from_tag=from_tag, to_ref=to_ref, repo=repo)
    if not git_prs:
        return []

    repo_args = ["--repo", repo] if repo else []
    enriched: list[PullRequest] = []
    for gpr in git_prs:
        cmd = [
            "gh",
            "pr",
            "view",
            str(gpr.number),
            *repo_args,
            "--json",
            "number,title,body,labels,url,author,mergedAt,mergeCommit",
        ]
        proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
        if proc.returncode != 0:
            err = proc.stderr.strip() or proc.stdout.strip()
            raise RuntimeError(f"gh pr view #{gpr.number} failed (exit {proc.returncode}): {err}")
        try:
            item = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"gh pr view #{gpr.number} returned invalid JSON: {exc}") from exc
        parsed = parse_prs_payload([item], repo=repo)
        if parsed[0].number != gpr.number:
            raise RuntimeError(
                f"gh pr view #{gpr.number} returned mismatched PR number #{parsed[0].number}"
            )
        enriched.extend(parsed)
    return enriched


def is_pr_skipped(pr: PullRequest) -> bool:
    """Return True if the PR is explicitly marked `release-note:skip` via label or trailer."""
    lower_labels = {lbl.lower() for lbl in pr.labels}
    if lower_labels & SKIP_LABELS:
        return True
    if SKIP_TRAILER_RE.search(pr.body):
        return True
    return False


def detect_breaking_reasons(pr: PullRequest) -> list[str]:
    """Return non-empty list of reasons if the PR is a breaking change."""
    reasons: list[str] = []
    lower_labels = {lbl.lower() for lbl in pr.labels}
    matched_labels = sorted(lower_labels & BREAKING_LABELS)
    if matched_labels:
        reasons.append(f"label({', '.join(matched_labels)})")
    m = CONVENTIONAL_PREFIX_RE.match(pr.title)
    if m and m.group("bang"):
        reasons.append("conventional-commit(!:)")
    if BREAKING_FOOTER_RE.search(pr.body):
        reasons.append("footer(BREAKING CHANGE:)")
    return reasons


def is_pr_breaking(pr: PullRequest) -> bool:
    return bool(detect_breaking_reasons(pr))


def categorize_pr(pr: PullRequest) -> str:
    """Classify a non-skipped PR into one of CATEGORY_ORDER."""
    if is_pr_breaking(pr):
        return "Breaking Changes"

    lower_labels = {lbl.lower() for lbl in pr.labels}
    for category, label_set in LABEL_CATEGORY_PRIORITY:
        if lower_labels & label_set:
            return category

    m = CONVENTIONAL_PREFIX_RE.match(pr.title)
    if m:
        ctype = m.group("type").lower()
        scope = (m.group("scope") or "").lower()
        if ctype in ("feat", "fix") and any(k in scope for k in ("compat", "wire", "mongo")):
            return "Compatibility"
        if ctype in CONVENTIONAL_TYPE_TO_CATEGORY:
            return CONVENTIONAL_TYPE_TO_CATEGORY[ctype]

    return "Maintenance"


def _extract_body_migration_notes(body: str) -> str | None:
    """Extract non-placeholder migration notes from a PR body section or field."""
    if not body or not body.strip():
        return None

    lines = body.splitlines()
    for idx, line in enumerate(lines):
        if MIGRATION_HEADING_RE.match(line):
            heading_level = len(line) - len(line.lstrip("#"))
            collected: list[str] = []
            for sub in lines[idx + 1 :]:
                m_h = MD_HEADING_RE.match(sub)
                if m_h and len(m_h.group(1)) <= heading_level:
                    break
                collected.append(sub)
            content = "\n".join(collected).strip()
            if not _is_placeholder_text(content):
                return content

    for m in MIGRATION_FIELD_RE.finditer(body):
        val = m.group(1).strip()
        if not _is_placeholder_text(val):
            return val

    return None


def check_breaking_migrations(
    prs: list[PullRequest],
    migration_doc_path: Path | None = None,
) -> list[str]:
    """Validate that every non-skipped breaking PR has valid migration guidance."""
    errors: list[str] = []

    migration_text: str | None = None
    migration_anchors: set[str] = set()
    if migration_doc_path is not None and migration_doc_path.is_file():
        migration_text = migration_doc_path.read_text(encoding="utf-8")
        migration_anchors = _extract_markdown_anchors(migration_text)

    for pr in prs:
        reasons = detect_breaking_reasons(pr)
        skipped = is_pr_skipped(pr)
        if reasons and skipped:
            errors.append(
                f"PR #{pr.number} ({pr.title}) is marked as a breaking change ({', '.join(reasons)}) "
                "and cannot be excluded with release-note:skip"
            )
            continue
        if not reasons:
            continue

        body_notes = _extract_body_migration_notes(pr.body)
        if body_notes is not None:
            continue

        # Check explicit docs/migration.md reference in PR body
        doc_links = list(MIGRATION_DOC_LINK_RE.finditer(pr.body))
        if doc_links:
            if migration_text is None or not migration_text.strip():
                errors.append(
                    f"PR #{pr.number} ({pr.title}) references docs/migration.md for breaking-change "
                    f"migration notes, but {migration_doc_path or 'docs/migration.md'} does not exist or is empty"
                )
                continue
            bad_anchors: list[str] = []
            for link in doc_links:
                anchor = link.group(1)
                if anchor and anchor.lower() not in migration_anchors:
                    bad_anchors.append(anchor)
            if bad_anchors:
                errors.append(
                    f"PR #{pr.number} ({pr.title}) references missing anchor(s) in docs/migration.md: "
                    f"{', '.join('#' + a for a in bad_anchors)}"
                )
            continue

        # Check if docs/migration.md itself explicitly references this PR
        if migration_text is not None and (
            re.search(rf"(?<!\d)#{pr.number}(?!\d)", migration_text)
            or re.search(rf"/pull/{pr.number}(?!\d)", migration_text)
        ):
            continue

        errors.append(
            f"Breaking change PR #{pr.number} ({pr.title}) [{', '.join(reasons)}] is missing migration notes: "
            "add a '## Migration' section or 'Migration:' note in the PR body, or document it in docs/migration.md"
        )

    return errors


def check_pr_coverage(prs: list[PullRequest], notes_text: str) -> tuple[list[int], list[int], list[PullRequest]]:
    """Verify 100% PR coverage against rendered/existing changelog section text.

    Returns (covered_numbers, skipped_numbers, uncovered_prs).
    """
    covered: list[int] = []
    skipped: list[int] = []
    uncovered: list[PullRequest] = []

    for pr in prs:
        if is_pr_skipped(pr):
            skipped.append(pr.number)
            continue
        if re.search(rf"(?<!\d)#{pr.number}(?!\d)", notes_text):
            covered.append(pr.number)
        else:
            uncovered.append(pr)

    return covered, skipped, uncovered


def _clean_entry_title(pr: PullRequest) -> str:
    title = SQUASH_PR_NUM_RE.sub("", pr.title).strip()
    m = CONVENTIONAL_PREFIX_RE.match(title)
    if m:
        scope = (m.group("scope") or "").strip()
        desc = m.group("desc").strip()
        if desc:
            desc = desc[0].upper() + desc[1:] if len(desc) > 1 else desc.upper()
        if scope:
            return f"**{scope}:** {desc}"
        return desc
    return title


def _format_pr_bullet(pr: PullRequest) -> str:
    summary = _clean_entry_title(pr)
    pr_ref = f"[#{pr.number}]({pr.url})" if pr.url else f"#{pr.number}"
    line = f"- {summary} ({pr_ref})"

    if is_pr_breaking(pr):
        doc_link = MIGRATION_DOC_LINK_RE.search(pr.body)
        if doc_link:
            ref = doc_link.group(0)
            line += f"\n  - Migration: see [`{ref}`]({ref})."
        else:
            notes = _extract_body_migration_notes(pr.body)
            if notes:
                first_line = next((ln.strip().lstrip("-* ").strip() for ln in notes.splitlines() if ln.strip()), "")
                if first_line:
                    line += f"\n  - Migration: {first_line}"
    return line


def render_release_section(
    version: str,
    prs: list[PullRequest],
    release_date: str | None = None,
    migration_doc_path: Path | None = None,
    allow_empty: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Validate PRs and render a Keep a Changelog Markdown section for `version`."""
    norm_ver = normalize_version(version)
    date_str = release_date.strip() if release_date else datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not DATE_RE.fullmatch(date_str):
        raise ValueError(f"Invalid release date {date_str!r} (expected YYYY-MM-DD)")

    migration_errors = check_breaking_migrations(prs, migration_doc_path=migration_doc_path)
    if migration_errors:
        raise ValueError("Breaking-change migration check failed:\n- " + "\n- ".join(migration_errors))

    grouped: dict[str, list[PullRequest]] = {cat: [] for cat in CATEGORY_ORDER}
    skipped_prs: list[PullRequest] = []
    included_prs: list[PullRequest] = []

    for pr in prs:
        if is_pr_skipped(pr):
            skipped_prs.append(pr)
            continue
        cat = categorize_pr(pr)
        grouped[cat].append(pr)
        included_prs.append(pr)

    if not included_prs and not allow_empty:
        raise ValueError(
            f"No non-skipped PRs found for version {norm_ver} "
            f"({len(skipped_prs)} skipped; pass --allow-empty to emit a maintenance placeholder)"
        )

    lines: list[str] = [f"## [{norm_ver}] - {date_str}", ""]
    if not included_prs:
        lines.append("### Maintenance")
        lines.append("- Release maintenance (no user-facing changes).")
        lines.append("")
    else:
        for cat in CATEGORY_ORDER:
            items = grouped[cat]
            if not items:
                continue
            lines.append(f"### {cat}")
            for pr in items:
                lines.append(_format_pr_bullet(pr))
            lines.append("")

    section_md = "\n".join(lines).rstrip() + "\n"

    # Self-check 100% PR coverage invariant on generated output
    covered, skipped, uncovered = check_pr_coverage(prs, section_md)
    if uncovered:
        uncovered_desc = ", ".join(f"#{p.number}" for p in uncovered)
        raise RuntimeError(f"Internal coverage check failed; uncovered PRs: {uncovered_desc}")

    meta = {
        "version": norm_ver,
        "date": date_str,
        "total_prs": len(prs),
        "included_prs": covered,
        "skipped_prs": skipped,
        "categories": {cat: len(grouped[cat]) for cat in CATEGORY_ORDER if grouped[cat]},
    }
    return section_md, meta


def _parse_heading_version(line: str) -> str | None:
    m = HEADING_H2_RE.match(line)
    if not m:
        return None
    raw = (m.group("bracket") or m.group("bare") or "").strip()
    if raw.lower() == "unreleased":
        return "unreleased"
    try:
        return normalize_version(raw)
    except ValueError:
        return None


def _find_ref_links_start(lines: list[str]) -> int:
    """Return index of the trailing reference-link block, or len(lines) if none."""
    idx = len(lines)
    while idx > 0 and not lines[idx - 1].strip():
        idx -= 1
    ref_start = idx
    while ref_start > 0 and REF_LINK_RE.match(lines[ref_start - 1]):
        ref_start -= 1
    if ref_start < idx:
        return ref_start
    return len(lines)


def extract_version_notes(
    changelog_text: str,
    version: str,
    include_heading: bool = False,
) -> str:
    """Extract the exact Markdown body for `version` from CHANGELOG text.

    Fails closed (ValueError) if the section is missing, duplicated, or empty.
    """
    target_ver = normalize_version(version)
    lines = changelog_text.splitlines()
    ref_start = _find_ref_links_start(lines)

    matches: list[tuple[int, int]] = []
    idx = 0
    while idx < ref_start:
        hv = _parse_heading_version(lines[idx])
        if hv == target_ver:
            end = idx + 1
            while end < ref_start and not lines[end].startswith("## "):
                end += 1
            matches.append((idx, end))
            idx = end
            continue
        idx += 1

    if not matches:
        raise ValueError(f"Version {target_ver!r} not found in CHANGELOG.md")
    if len(matches) > 1:
        raise ValueError(f"Duplicate sections found for version {target_ver!r} in CHANGELOG.md")

    start_idx, end_idx = matches[0]
    body_lines = lines[start_idx + 1 : end_idx]
    body_text = "\n".join(body_lines).strip()
    meaningful = HTML_COMMENT_RE.sub("", body_text).strip()
    if not meaningful:
        raise ValueError(f"Release notes section for version {target_ver!r} in CHANGELOG.md is empty")

    if include_heading:
        return f"{lines[start_idx].rstrip()}\n\n{body_text}\n"
    return f"{body_text}\n"


def upsert_changelog_section(
    changelog_text: str,
    version: str,
    section_md: str,
    repo: str = DEFAULT_REPO,
    from_tag: str | None = None,
) -> str:
    """Idempotently insert or replace a version section in CHANGELOG.md text."""
    target_ver = normalize_version(version)
    section_block = section_md.strip()
    lines = changelog_text.splitlines()
    ref_start = _find_ref_links_start(lines)

    content_lines = lines[:ref_start]
    ref_lines = lines[ref_start:]

    # Trim trailing blank lines from content_lines
    while content_lines and not content_lines[-1].strip():
        content_lines.pop()

    # Check if version already exists
    existing_spans: list[tuple[int, int]] = []
    idx = 0
    while idx < len(content_lines):
        if _parse_heading_version(content_lines[idx]) == target_ver:
            end = idx + 1
            while end < len(content_lines) and not content_lines[end].startswith("## "):
                end += 1
            existing_spans.append((idx, end))
            idx = end
            continue
        idx += 1

    if len(existing_spans) > 1:
        raise ValueError(f"Duplicate sections found for version {target_ver!r} in CHANGELOG.md")

    new_section_lines = section_block.splitlines()

    if existing_spans:
        start_idx, end_idx = existing_spans[0]
        before = content_lines[:start_idx]
        after = content_lines[end_idx:]
        while before and not before[-1].strip():
            before.pop()
        while after and not after[0].strip():
            after.pop(0)

        rebuilt: list[str] = []
        if before:
            rebuilt.extend(before)
            rebuilt.append("")
        rebuilt.extend(new_section_lines)
        if after:
            rebuilt.append("")
            rebuilt.extend(after)
        content_lines = rebuilt
    else:
        # Insert right after ## [Unreleased] if present, else before first ## heading, else append
        unreleased_idx: int | None = None
        first_h2_idx: int | None = None
        for i, ln in enumerate(content_lines):
            hv = _parse_heading_version(ln)
            if hv == "unreleased" and unreleased_idx is None:
                unreleased_idx = i
            if ln.startswith("## ") and first_h2_idx is None:
                first_h2_idx = i

        if unreleased_idx is not None:
            insert_at = unreleased_idx + 1
            while insert_at < len(content_lines) and not content_lines[insert_at].startswith("## "):
                insert_at += 1
            before = content_lines[:insert_at]
            after = content_lines[insert_at:]
        elif first_h2_idx is not None:
            before = content_lines[:first_h2_idx]
            after = content_lines[first_h2_idx:]
        else:
            before = content_lines
            after = []

        while before and not before[-1].strip():
            before.pop()
        while after and not after[0].strip():
            after.pop(0)

        rebuilt = []
        if before:
            rebuilt.extend(before)
            rebuilt.append("")
        rebuilt.extend(new_section_lines)
        if after:
            rebuilt.append("")
            rebuilt.extend(after)
        content_lines = rebuilt

    # Update Keep a Changelog reference links if any exist
    parsed_refs: list[tuple[str, str]] = []
    for rline in ref_lines:
        m_ref = REF_LINK_RE.match(rline)
        if m_ref:
            parsed_refs.append((m_ref.group(1), m_ref.group(2)))

    if parsed_refs and repo:
        prev_tag = from_tag
        if not prev_tag:
            for key, _url in parsed_refs:
                if key.lower() != "unreleased" and key != target_ver:
                    prev_tag = f"v{key}" if not key.startswith("v") else key
                    break

        ver_url = (
            f"https://github.com/{repo}/compare/{prev_tag}...v{target_ver}"
            if prev_tag
            else f"https://github.com/{repo}/releases/tag/v{target_ver}"
        )
        unreleased_url = f"https://github.com/{repo}/compare/v{target_ver}...HEAD"

        updated_refs: list[tuple[str, str]] = []
        has_version_ref = False
        has_unreleased_ref = False

        for key, url in parsed_refs:
            if key.lower() == "unreleased":
                has_unreleased_ref = True
                updated_refs.append((key, unreleased_url))
            elif key == target_ver:
                has_version_ref = True
                updated_refs.append((key, ver_url))
            else:
                updated_refs.append((key, url))

        if not has_version_ref:
            insert_pos = 1 if has_unreleased_ref else 0
            updated_refs.insert(insert_pos, (target_ver, ver_url))

        ref_out = [f"[{k}]: {u}" for k, u in updated_refs]
        return "\n".join(content_lines) + "\n\n" + "\n".join(ref_out) + "\n"

    return "\n".join(content_lines) + "\n"


def _resolve_prs(
    args: argparse.Namespace,
    repo_root: Path,
    repo: str,
    exclude_version: str | None = None,
) -> tuple[list[PullRequest], str | None]:
    from_tag: str | None = args.from_tag.strip() if getattr(args, "from_tag", None) else None
    if getattr(args, "prs_json", None):
        return load_prs_from_json_file(args.prs_json, repo=repo), from_tag

    if not from_tag:
        from_tag = detect_previous_tag(
            repo_root=repo_root,
            to_ref=args.to_ref,
            exclude_version=exclude_version,
        )

    source = getattr(args, "source", "auto")
    if source == "git":
        return (
            collect_prs_from_git(repo_root=repo_root, from_tag=from_tag, to_ref=args.to_ref, repo=repo),
            from_tag,
        )
    if source == "gh":
        return (
            collect_prs_from_gh(repo_root=repo_root, from_tag=from_tag, to_ref=args.to_ref, repo=repo),
            from_tag,
        )
    # auto: use gh when installed (failing closed on lookup errors);
    # only fall back to local git when the gh binary is unavailable.
    if shutil.which("gh") is not None:
        return (
            collect_prs_from_gh(repo_root=repo_root, from_tag=from_tag, to_ref=args.to_ref, repo=repo),
            from_tag,
        )
    return (
        collect_prs_from_git(repo_root=repo_root, from_tag=from_tag, to_ref=args.to_ref, repo=repo),
        from_tag,
    )


def _cmd_generate(args: argparse.Namespace, repo_root: Path) -> int:
    repo = args.repo.strip() if args.repo else infer_github_repo(repo_root)
    norm_ver = normalize_version(args.version)
    changelog_path = (
        Path(args.changelog).resolve() if args.changelog else (repo_root / DEFAULT_CHANGELOG_REL)
    )
    migration_doc_path = (
        Path(args.migration_doc).resolve() if args.migration_doc else (repo_root / DEFAULT_MIGRATION_DOC_REL)
    )

    prs, from_tag = _resolve_prs(args, repo_root=repo_root, repo=repo, exclude_version=norm_ver)
    section_md, meta = render_release_section(
        version=norm_ver,
        prs=prs,
        release_date=args.date,
        migration_doc_path=migration_doc_path,
        allow_empty=args.allow_empty,
    )

    updated_changelog: str | None = None
    changelog_changed = False
    if args.write or args.dry_run:
        existing_text = (
            changelog_path.read_text(encoding="utf-8")
            if changelog_path.is_file()
            else "# Changelog\n\n## [Unreleased]\n"
        )
        updated_changelog = upsert_changelog_section(
            changelog_text=existing_text,
            version=norm_ver,
            section_md=section_md,
            repo=repo,
            from_tag=from_tag,
        )
        changelog_changed = updated_changelog != existing_text
        if args.write and not args.dry_run:
            if changelog_path.is_symlink():
                raise ValueError(f"Refusing to write symlinked changelog: {changelog_path}")
            changelog_path.write_text(updated_changelog, encoding="utf-8")

    if args.output and not args.dry_run:
        out_path = Path(args.output)
        if out_path.is_symlink():
            raise ValueError(f"Refusing to write symlinked output file: {out_path}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(section_md, encoding="utf-8")

    if args.json:
        summary = {
            **meta,
            "from_tag": from_tag,
            "dry_run": bool(args.dry_run),
            "wrote_changelog": bool(args.write and not args.dry_run),
            "changelog_changed": changelog_changed,
            "section": section_md,
        }
        print(json.dumps(summary, indent=2))
    else:
        sys.stdout.write(section_md)
    return 0


def _cmd_extract(args: argparse.Namespace, repo_root: Path) -> int:
    changelog_path = (
        Path(args.changelog).resolve() if args.changelog else (repo_root / DEFAULT_CHANGELOG_REL)
    )
    if not changelog_path.is_file():
        raise FileNotFoundError(f"CHANGELOG.md not found: {changelog_path}")
    changelog_text = changelog_path.read_text(encoding="utf-8")
    extracted = extract_version_notes(
        changelog_text=changelog_text,
        version=args.version,
        include_heading=args.include_heading,
    )
    if args.output:
        out_path = Path(args.output)
        if out_path.is_symlink():
            raise ValueError(f"Refusing to write symlinked output file: {out_path}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(extracted, encoding="utf-8")
    else:
        sys.stdout.write(extracted)
    return 0


def _cmd_check(args: argparse.Namespace, repo_root: Path) -> int:
    repo = args.repo.strip() if args.repo else infer_github_repo(repo_root)
    norm_ver = normalize_version(args.version) if args.version else None
    if not args.notes_file and norm_ver is None:
        raise ValueError(
            "check requires a notes input: pass --version <X.Y.Z> (to read from CHANGELOG.md) or --notes-file <path>"
        )
    changelog_path = (
        Path(args.changelog).resolve() if args.changelog else (repo_root / DEFAULT_CHANGELOG_REL)
    )
    migration_doc_path = (
        Path(args.migration_doc).resolve() if args.migration_doc else (repo_root / DEFAULT_MIGRATION_DOC_REL)
    )

    prs, from_tag = _resolve_prs(args, repo_root=repo_root, repo=repo, exclude_version=norm_ver)

    errors: list[str] = []
    covered: list[int] = []
    skipped: list[int] = []
    uncovered: list[PullRequest] = []

    notes_text: str | None = None
    if args.notes_file:
        nf = Path(args.notes_file)
        if not nf.is_file():
            errors.append(f"Notes file not found: {nf}")
        else:
            raw_notes = nf.read_text(encoding="utf-8")
            if not raw_notes.strip():
                errors.append(f"Notes file is empty: {nf}")
            else:
                notes_text = raw_notes
    elif norm_ver is not None:
        if not changelog_path.is_file():
            errors.append(f"CHANGELOG.md not found: {changelog_path}")
        else:
            try:
                notes_text = extract_version_notes(
                    changelog_path.read_text(encoding="utf-8"),
                    version=norm_ver,
                )
            except ValueError as exc:
                errors.append(str(exc))

    if notes_text is not None:
        covered, skipped, uncovered = check_pr_coverage(prs, notes_text)
        for pr in uncovered:
            errors.append(
                f"Uncovered PR #{pr.number} ({pr.title}): include in release notes or mark "
                "'release-note:skip' (label or PR body trailer; e.g. for release preparation PRs)"
            )
    else:
        skipped = [pr.number for pr in prs if is_pr_skipped(pr)]

    migration_errors = check_breaking_migrations(prs, migration_doc_path=migration_doc_path)
    errors.extend(migration_errors)

    report = {
        "ok": len(errors) == 0,
        "version": norm_ver,
        "from_tag": from_tag,
        "total_prs": len(prs),
        "covered_prs": covered,
        "skipped_prs": skipped,
        "uncovered_prs": [{"number": p.number, "title": p.title} for p in uncovered],
        "errors": errors,
    }

    if args.json:
        print(json.dumps(report, indent=2))
    elif errors:
        print("[RELEASE NOTES CHECK FAIL]", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
    else:
        ver_label = f" v{norm_ver}" if norm_ver else ""
        print(
            f"[RELEASE NOTES CHECK OK]{ver_label}: "
            f"{len(covered)} covered, {len(skipped)} skipped, 0 uncovered, 0 migration errors."
        )

    return 0 if not errors else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="BlooDB release notes generator, coverage/migration validator, and CHANGELOG extractor."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Path to repository root (default: auto-detected).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # generate
    p_gen = sub.add_parser(
        "generate",
        help="Generate a versioned Markdown changelog section from merged PRs.",
    )
    p_gen.add_argument("--version", required=True, help="Target SemVer version (X.Y.Z or vX.Y.Z).")
    p_gen.add_argument("--date", default=None, help="Release date in YYYY-MM-DD format (default: UTC today).")
    p_gen.add_argument("--from-tag", default="", help="Previous release tag (default: auto-detected).")
    p_gen.add_argument("--to-ref", default="HEAD", help="Upper git ref for local/gh discovery (default: HEAD).")
    p_gen.add_argument(
        "--prs-json",
        default=None,
        help="Path to JSON file (or '-' for stdin) containing merged PR metadata.",
    )
    p_gen.add_argument(
        "--source",
        choices=("auto", "git", "gh"),
        default="auto",
        help="PR discovery source when --prs-json is omitted (default: auto).",
    )
    p_gen.add_argument("--repo", default="", help="GitHub owner/repo (default: inferred from git origin).")
    p_gen.add_argument("--changelog", default=None, help="Path to CHANGELOG.md (default: <repo-root>/CHANGELOG.md).")
    p_gen.add_argument(
        "--migration-doc",
        default=None,
        help="Path to migration guide (default: <repo-root>/docs/migration.md).",
    )
    p_gen.add_argument(
        "--write",
        action="store_true",
        help="Idempotently insert/update the version section in CHANGELOG.md.",
    )
    p_gen.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and preview without writing any files.",
    )
    p_gen.add_argument(
        "--allow-empty",
        action="store_true",
        help="Allow generating a maintenance placeholder when all PRs are marked release-note:skip.",
    )
    p_gen.add_argument("--output", default=None, help="Optional file path to write the generated section.")
    p_gen.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")

    # extract
    p_ext = sub.add_parser(
        "extract",
        help="Extract the exact Markdown body for a version from CHANGELOG.md.",
    )
    p_ext.add_argument("--version", required=True, help="Target SemVer version (X.Y.Z or vX.Y.Z).")
    p_ext.add_argument("--changelog", default=None, help="Path to CHANGELOG.md (default: <repo-root>/CHANGELOG.md).")
    p_ext.add_argument("--output", default=None, help="Optional output file path (default: stdout).")
    p_ext.add_argument(
        "--include-heading",
        action="store_true",
        help="Include the '## [X.Y.Z] - YYYY-MM-DD' heading line in extracted output.",
    )

    # check
    p_chk = sub.add_parser(
        "check",
        help="Enforce 100%% PR coverage and breaking-change migration requirements.",
    )
    p_chk.add_argument(
        "--version",
        default=None,
        help="Target version section in CHANGELOG.md to check (required unless --notes-file is given).",
    )
    p_chk.add_argument("--from-tag", default="", help="Previous release tag (default: auto-detected).")
    p_chk.add_argument("--to-ref", default="HEAD", help="Upper git ref for local/gh discovery (default: HEAD).")
    p_chk.add_argument(
        "--prs-json",
        default=None,
        help="Path to JSON file (or '-' for stdin) containing merged PR metadata.",
    )
    p_chk.add_argument(
        "--source",
        choices=("auto", "git", "gh"),
        default="auto",
        help="PR discovery source when --prs-json is omitted (default: auto; use 'gh' for authoritative labels).",
    )
    p_chk.add_argument("--repo", default="", help="GitHub owner/repo (default: inferred from git origin).")
    p_chk.add_argument("--changelog", default=None, help="Path to CHANGELOG.md (default: <repo-root>/CHANGELOG.md).")
    p_chk.add_argument(
        "--notes-file",
        default=None,
        help="Standalone release notes Markdown file to check PR coverage against (required unless --version is given).",
    )
    p_chk.add_argument(
        "--migration-doc",
        default=None,
        help="Path to migration guide (default: <repo-root>/docs/migration.md).",
    )
    p_chk.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    try:
        if args.command == "generate":
            return _cmd_generate(args, repo_root)
        if args.command == "extract":
            return _cmd_extract(args, repo_root)
        if args.command == "check":
            return _cmd_check(args, repo_root)
        raise ValueError(f"Unknown command: {args.command}")
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
