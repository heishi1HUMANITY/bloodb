#!/usr/bin/env python3
"""Pure stdlib evaluator, Markdown renderer, and CI freshness checker for BlooDB MongoDB compatibility coverage."""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

try:
    from .normalizer import build_diff_report
except ImportError:
    _COMPAT_DIR = str(Path(__file__).resolve().parent)
    if _COMPAT_DIR not in sys.path:
        sys.path.insert(0, _COMPAT_DIR)
    from normalizer import build_diff_report

SCHEMA_VERSION = "1.0.0"
CATALOG_NAME = "MongoDB Compatibility Catalog"

VALID_STATUSES = (
    "supported_verified",
    "supported_partial",
    "supported_http_only",
    "fail_closed_unsupported",
    "not_implemented",
    "unverified",
)

WIRE_UNSUPPORTED_SCOPE_STATUSES = frozenset(
    {"fail_closed_unsupported", "supported_http_only", "not_implemented"}
)

REJECTION_KINDS = frozenset({"unsupported_must_error", "error_parity"})
CASE_KINDS = ("parity", "error_parity", "unsupported_must_error")

DRIVER_DISPLAY_NAMES = {
    "pymongo": "Python `pymongo`",
    "node_driver": "Node.js `mongodb`",
    "mongoose_app": "Node.js `mongoose`",
}

README_BEGIN = "<!-- BEGIN:COMPAT_SCORECARD -->"
README_END = "<!-- END:COMPAT_SCORECARD -->"

DEFAULT_CATALOG_REL = Path("scripts/mongo_compat/compat_catalog.json")
DEFAULT_COVERAGE_REL = Path("benchmarks/results/compat_coverage.json")
DEFAULT_DOCS_REL = Path("docs/compatibility.md")
DEFAULT_README_REL = Path("README.md")
DEFAULT_SVG_DIR_REL = Path("assets/svg")
SVG_COMPAT_FILENAMES = {
    "dark": "compat-scorecard-dark.svg",
    "light": "compat-scorecard-light.svg",
}
SVG_COMPAT_FILES = {k: DEFAULT_SVG_DIR_REL / v for k, v in SVG_COMPAT_FILENAMES.items()}

COMPAT_THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#090909",
        "panel": "#151821",
        "card": "#11141c",
        "border": "#384152",
        "divider": "#2c3344",
        "track": "#10131b",
        "ink": "#e3e1dd",
        "muted": "#9aa2b1",
        "verified": "#2ea043",
        "verified_text": "#3fb950",
        "partial": "#388bfd",
        "http_only": "#a371f7",
        "fail_closed": "#d29922",
        "fail_closed_text": "#e3b341",
        "unverified": "#8b98a9",
        "not_impl": "#697280",
        "diff_red": "#f85149",
    },
    "light": {
        "bg": "#faf9f7",
        "panel": "#f0eee9",
        "card": "#ffffff",
        "border": "#c2bcb2",
        "divider": "#d6d1c7",
        "track": "#e6e2da",
        "ink": "#090909",
        "muted": "#565a66",
        "verified": "#1f883d",
        "verified_text": "#156f2f",
        "partial": "#0969da",
        "http_only": "#8250df",
        "fail_closed": "#996400",
        "fail_closed_text": "#805300",
        "unverified": "#52657a",
        "not_impl": "#707782",
        "diff_red": "#cf222e",
    },
}

_SVG_CATEGORY_SHORT_TITLES = {
    "core_crud": "Core CRUD Operations",
    "query_operators": "Query & Projection Ops",
    "update_operators": "Update Operators",
    "aggregation": "Aggregation Pipeline",
    "indexes": "Secondary Indexes",
    "bson_types": "BSON Types & Ordering",
    "commands_ddl": "Commands & DDL",
    "wire_protocol": "Wire Protocol & Multi-DB",
    "wire_fail_closed": "Fail-Closed Wire Rejections",
}

_SVG_STATUS_SEGMENTS = (
    ("supported_verified", "verified"),
    ("supported_partial", "partial"),
    ("supported_http_only", "http_only"),
    ("fail_closed_unsupported", "fail_closed"),
    ("unverified", "unverified"),
    ("not_implemented", "not_impl"),
)

_HEX_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_PKG_VERSION_RE = re.compile(r'(?m)^\s*version:\s*"([^"]+)"')
_SEMVER_RE = re.compile(
    r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_JS_IDENT_START = re.compile(r"[A-Za-z_$]")
_JS_IDENT_CONT = re.compile(r"[A-Za-z0-9_$]")
_JS_COND_KEYWORDS = frozenset({"if", "while", "for", "with"})
_JS_REGEX_PREV_KEYWORDS = frozenset(
    {"return", "throw", "case", "else", "in", "of", "typeof", "void", "delete", "await", "yield", "new"}
)
_JS_REGEX_PREV_PUNCT = frozenset({"(", "[", "{", ",", "=", ":", ";", "!", "?", "&", "|", "+", "-", "*", "%", "^", "~", "<", ">"})

METRIC_KEYS = (
    "verified_feature_coverage",
    "core_crud_coverage",
    "driver_compatibility",
    "explicit_rejection_coverage",
    "silent_ignore_violations",
)
EXPECTED_COVERAGE_KEYS = frozenset(
    {
        "schema_version",
        "catalog_name",
        "catalog_version",
        "target_mongodb_version",
        "bloodb_version",
        "bloodb_commit",
        "total_catalog_features",
        "last_verified_date",
        "driver_versions",
        "aggregation_rules",
        "out_of_scope",
        "status_counts",
        "metrics",
        "categories",
        "features",
    }
)
REQUIRED_COV_FEATURE_KEYS = frozenset(
    {
        "id",
        "name",
        "category",
        "core_crud",
        "status",
        "evidence_cases",
        "caveats",
        "wire_rejection_verified",
        "evidence",
    }
)
OPTIONAL_COV_FEATURE_KEYS = frozenset({"http_alternative", "wire_rejection_error", "notes"})
ALLOWED_COV_FEATURE_KEYS = REQUIRED_COV_FEATURE_KEYS | OPTIONAL_COV_FEATURE_KEYS
DRIVER_ENTRY_KEYS = frozenset(
    {
        "suite",
        "driver_name",
        "driver_version",
        "total",
        "match",
        "diffs",
        "pass_rate_percent",
        "silent_ignore_violations",
        "by_kind",
    }
)
DRIVER_OVERALL_KEYS = frozenset(
    {
        "total",
        "match",
        "diffs",
        "pass_rate_percent",
        "silent_ignore_violations",
        "by_kind",
    }
)
BY_KIND_ENTRY_KEYS = frozenset({"matched", "total"})
CATEGORY_OUT_KEYS = frozenset({"id", "title", "description", "counts"})
CATEGORY_COUNTS_KEYS = frozenset(VALID_STATUSES) | {"total"}
WIRE_REJECTION_ERROR_KEYS = frozenset({"code", "codeName"})
EVIDENCE_REQ_KEYS = frozenset({"suite", "case_id", "kind", "status", "bloodb_error_code"})
EVIDENCE_ALLOWED_KEYS = EVIDENCE_REQ_KEYS | {"bloodb_error_code_name"}


class CoverageValidationError(ValueError):
    """Raised when compatibility catalog, coverage artifact, or rendered docs fail validation."""


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _is_exact_int(val: Any) -> bool:
    return type(val) is int


def _is_exact_number(val: Any) -> bool:
    return type(val) in (int, float)


def _strict_equal(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(_strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(_strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def read_bloodb_package_version(repo_root: Path) -> str:
    pkg_path = repo_root / "app" / "bloodb" / "package.blood"
    if not pkg_path.is_file():
        raise CoverageValidationError(f"Missing package manifest: {pkg_path}")
    matches = _PKG_VERSION_RE.findall(pkg_path.read_text(encoding="utf-8"))
    if len(matches) != 1:
        raise CoverageValidationError(f"Expected single version in {pkg_path}, found {matches!r}")
    return matches[0]


def _extract_pymongo_cases(py_path: Path) -> dict[str, str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    cases: dict[str, str] = {}

    def _visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in (
            "make_case",
            "make_unsupported_case",
        ):
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fname = node.func.id
            if fname in ("make_case", "make_unsupported_case"):
                if any(isinstance(arg, ast.Starred) for arg in node.args):
                    raise CoverageValidationError(f"Dynamic *args in {fname} call in {py_path}")
                kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
                if any(kw.arg is None for kw in node.keywords):
                    raise CoverageValidationError(f"Dynamic **kwargs in {fname} call in {py_path}")

                if node.args:
                    if "case_id" in kw_map:
                        raise CoverageValidationError(f"Duplicate case_id arg in {fname} call in {py_path}")
                    id_node = node.args[0]
                elif "case_id" in kw_map:
                    id_node = kw_map["case_id"]
                else:
                    raise CoverageValidationError(f"Missing case_id in {fname} call in {py_path}")

                if not (isinstance(id_node, ast.Constant) and isinstance(id_node.value, str) and id_node.value):
                    raise CoverageValidationError(f"Non-literal case_id in {fname} call in {py_path}")
                cid = id_node.value

                if fname == "make_unsupported_case":
                    kind = "unsupported_must_error"
                else:
                    if len(node.args) >= 4:
                        if "kind" in kw_map:
                            raise CoverageValidationError(f"Duplicate kind arg in {fname}({cid!r}) in {py_path}")
                        kind_node = node.args[3]
                    elif "kind" in kw_map:
                        kind_node = kw_map["kind"]
                    else:
                        kind_node = None
                    if kind_node is None:
                        kind = "parity"
                    elif isinstance(kind_node, ast.Constant) and isinstance(kind_node.value, str):
                        kind = kind_node.value
                    else:
                        raise CoverageValidationError(f"Non-literal kind in {fname}({cid!r}) in {py_path}")

                if kind not in CASE_KINDS:
                    raise CoverageValidationError(f"Invalid kind {kind!r} for {cid!r} in {py_path}")
                if cid in cases:
                    raise CoverageValidationError(f"Duplicate case id {cid!r} in {py_path}")
                cases[cid] = kind
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    if not cases:
        raise CoverageValidationError(f"No case IDs extracted from {py_path}")
    return cases


def _scan_js_string(text: str, pos: int, quote: str) -> tuple[str, int]:
    n = len(text)
    pos += 1
    out: list[str] = []
    while pos < n:
        ch = text[pos]
        if ch == "\\":
            if pos + 1 >= n:
                raise CoverageValidationError("Unterminated escape in JS string")
            out.append(text[pos + 1])
            pos += 2
        elif ch == quote:
            return "".join(out), pos + 1
        else:
            out.append(ch)
            pos += 1
    raise CoverageValidationError("Unterminated JS string literal")


def _scan_js_template(text: str, pos: int) -> tuple[str | None, int]:
    """Scan a JS template literal; returns (static_value_or_None_if_interpolated, next_pos)."""
    n = len(text)
    pos += 1
    out: list[str] = []
    has_interp = False
    while pos < n:
        ch = text[pos]
        if ch == "\\":
            if pos + 1 >= n:
                raise CoverageValidationError("Unterminated escape in JS template")
            out.append(text[pos + 1])
            pos += 2
        elif ch == "`":
            return (None if has_interp else "".join(out)), pos + 1
        elif ch == "$" and pos + 1 < n and text[pos + 1] == "{":
            has_interp = True
            pos = _skip_js_balanced(text, pos + 2, "{", "}")
        else:
            out.append(ch)
            pos += 1
    raise CoverageValidationError("Unterminated JS template literal")


def _skip_js_regex(text: str, pos: int) -> int:
    n = len(text)
    pos += 1
    in_class = False
    while pos < n:
        ch = text[pos]
        if ch == "\\":
            pos += 2
        elif ch == "[":
            in_class = True
            pos += 1
        elif ch == "]" and in_class:
            in_class = False
            pos += 1
        elif ch == "/" and not in_class:
            pos += 1
            while pos < n and text[pos].isalpha():
                pos += 1
            return pos
        elif ch == "\n":
            return pos
        else:
            pos += 1
    return pos


def _is_js_cond_open(prev_tok: tuple[str, str], prev_prev_tok: tuple[str, str]) -> bool:
    if prev_tok[0] == "ident" and prev_tok[1] in _JS_COND_KEYWORDS:
        return prev_prev_tok != ("punct", ".")
    if prev_tok == ("ident", "await") and prev_prev_tok == ("ident", "for"):
        return True
    return False


def _skip_js_balanced(text: str, pos: int, open_ch: str, close_ch: str) -> int:
    n = len(text)
    depth = 1
    prev_prev_tok = ("punct", ";")
    prev_tok = ("punct", open_ch)
    paren_stack: list[bool] = []
    after_cond_paren = False
    while pos < n and depth > 0:
        ch = text[pos]
        if ch.isspace():
            pos += 1
            continue
        if ch == "/" and pos + 1 < n and text[pos + 1] == "/":
            nl = text.find("\n", pos + 2)
            pos = n if nl == -1 else nl + 1
            continue
        if ch == "/" and pos + 1 < n and text[pos + 1] == "*":
            end = text.find("*/", pos + 2)
            if end == -1:
                raise CoverageValidationError("Unterminated JS block comment")
            pos = end + 2
            continue
        if ch in ("'", '"'):
            _, pos = _scan_js_string(text, pos, ch)
            prev_prev_tok, prev_tok = prev_tok, ("str", "")
            after_cond_paren = False
            continue
        if ch == "`":
            _, pos = _scan_js_template(text, pos)
            prev_prev_tok, prev_tok = prev_tok, ("tpl", "")
            after_cond_paren = False
            continue
        if ch == "/":
            is_regex = (
                after_cond_paren
                or (prev_tok[0] == "punct" and prev_tok[1] in _JS_REGEX_PREV_PUNCT)
                or (prev_tok[0] == "ident" and prev_tok[1] in _JS_REGEX_PREV_KEYWORDS)
            )
            if is_regex:
                pos = _skip_js_regex(text, pos)
                prev_prev_tok, prev_tok = prev_tok, ("regex", "")
                after_cond_paren = False
                continue
        if _JS_IDENT_START.match(ch):
            end = pos + 1
            while end < n and _JS_IDENT_CONT.match(text[end]):
                end += 1
            prev_prev_tok, prev_tok = prev_tok, ("ident", text[pos:end])
            after_cond_paren = False
            pos = end
            continue
        if ch == "(":
            paren_stack.append(_is_js_cond_open(prev_tok, prev_prev_tok))
            after_cond_paren = False
        elif ch == ")":
            after_cond_paren = paren_stack.pop() if paren_stack else False
        else:
            after_cond_paren = False
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
        prev_prev_tok, prev_tok = prev_tok, ("punct", ch)
        pos += 1
    return pos


def _tokenize_js(text: str) -> list[tuple[str, str]]:
    """Lex JS into (kind, value) tokens ignoring comments/whitespace while preserving strings, templates, idents, punct."""
    tokens: list[tuple[str, str]] = []
    n = len(text)
    pos = 0
    prev_prev_tok = ("punct", ";")
    prev_tok = ("punct", ";")
    paren_stack: list[bool] = []
    after_cond_paren = False
    while pos < n:
        ch = text[pos]
        if ch.isspace():
            pos += 1
            continue
        if ch == "/" and pos + 1 < n and text[pos + 1] == "/":
            nl = text.find("\n", pos + 2)
            pos = n if nl == -1 else nl + 1
            continue
        if ch == "/" and pos + 1 < n and text[pos + 1] == "*":
            end = text.find("*/", pos + 2)
            if end == -1:
                raise CoverageValidationError("Unterminated JS block comment")
            pos = end + 2
            continue
        if ch in ("'", '"'):
            sval, pos = _scan_js_string(text, pos, ch)
            prev_prev_tok, prev_tok = prev_tok, ("str", sval)
            after_cond_paren = False
            tokens.append(prev_tok)
            continue
        if ch == "`":
            tval, pos = _scan_js_template(text, pos)
            prev_prev_tok, prev_tok = prev_tok, (("tpl", "") if tval is None else ("str", tval))
            after_cond_paren = False
            tokens.append(prev_tok)
            continue
        if ch == "/":
            is_regex = (
                after_cond_paren
                or (prev_tok[0] == "punct" and prev_tok[1] in _JS_REGEX_PREV_PUNCT)
                or (prev_tok[0] == "ident" and prev_tok[1] in _JS_REGEX_PREV_KEYWORDS)
            )
            if is_regex:
                pos = _skip_js_regex(text, pos)
                prev_prev_tok, prev_tok = prev_tok, ("regex", "")
                after_cond_paren = False
                tokens.append(prev_tok)
                continue
        if _JS_IDENT_START.match(ch):
            end = pos + 1
            while end < n and _JS_IDENT_CONT.match(text[end]):
                end += 1
            prev_prev_tok, prev_tok = prev_tok, ("ident", text[pos:end])
            after_cond_paren = False
            tokens.append(prev_tok)
            pos = end
            continue
        if ch == "(":
            paren_stack.append(_is_js_cond_open(prev_tok, prev_prev_tok))
            after_cond_paren = False
        elif ch == ")":
            after_cond_paren = paren_stack.pop() if paren_stack else False
        else:
            after_cond_paren = False
        prev_prev_tok, prev_tok = prev_tok, ("punct", ch)
        tokens.append(prev_tok)
        pos += 1
    return tokens


def _split_js_call_args(tokens: list[tuple[str, str]], open_paren_idx: int) -> tuple[list[list[tuple[str, str]]], int]:
    args: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    depth = 1
    i = open_paren_idx + 1
    while i < len(tokens):
        tk, tv = tokens[i]
        if tk == "punct" and tv in ("(", "[", "{"):
            depth += 1
            cur.append((tk, tv))
        elif tk == "punct" and tv in (")", "]", "}"):
            depth -= 1
            if depth == 0:
                if cur:
                    args.append(cur)
                return args, i
            cur.append((tk, tv))
        elif tk == "punct" and tv == "," and depth == 1:
            args.append(cur)
            cur = []
        else:
            cur.append((tk, tv))
        i += 1
    raise CoverageValidationError("Unterminated JS function call")


def _extract_js_kind_opt(arg_tokens: list[tuple[str, str]], cid: str, js_path: Path) -> str:
    if len(arg_tokens) < 2 or arg_tokens[0] != ("punct", "{") or arg_tokens[-1] != ("punct", "}"):
        raise CoverageValidationError(f"Unsupported 4th options arg in makeCase({cid!r}) in {js_path}")
    depth = 0
    expect_key = True
    found_kind: str | None = None
    i = 1
    end = len(arg_tokens) - 1
    while i < end:
        tk, tv = arg_tokens[i]
        if depth == 0 and expect_key:
            if (
                i + 2 < end
                and arg_tokens[i] == ("punct", ".")
                and arg_tokens[i + 1] == ("punct", ".")
                and arg_tokens[i + 2] == ("punct", ".")
            ):
                raise CoverageValidationError(f"Spread property not supported in makeCase({cid!r}) options in {js_path}")
            if tk == "punct" and tv == "[":
                raise CoverageValidationError(
                    f"Computed property key not supported in makeCase({cid!r}) options in {js_path}"
                )
            if (
                (
                    tk == "ident"
                    and tv in ("get", "set", "async")
                    and i + 1 < end
                    and arg_tokens[i + 1] in (("ident", "kind"), ("str", "kind"))
                )
                or (
                    tk == "punct"
                    and tv == "*"
                    and i + 1 < end
                    and arg_tokens[i + 1] in (("ident", "kind"), ("str", "kind"))
                )
                or (
                    tk == "ident"
                    and tv == "async"
                    and i + 2 < end
                    and arg_tokens[i + 1] == ("punct", "*")
                    and arg_tokens[i + 2] in (("ident", "kind"), ("str", "kind"))
                )
            ):
                raise CoverageValidationError(
                    f"Unsupported accessor/method 'kind' in makeCase({cid!r}) in {js_path}"
                )
            if tk in ("ident", "str") and tv == "kind":
                next_tok = arg_tokens[i + 1] if i + 1 < end else None
                if next_tok != ("punct", ":"):
                    raise CoverageValidationError(
                        f"Shorthand or non-literal 'kind' property in makeCase({cid!r}) in {js_path}"
                    )
                if found_kind is not None:
                    raise CoverageValidationError(f"Duplicate 'kind' property in makeCase({cid!r}) in {js_path}")
                if i + 2 >= end:
                    raise CoverageValidationError(f"Missing value for 'kind' in makeCase({cid!r}) in {js_path}")
                val_tk, val_tv = arg_tokens[i + 2]
                if val_tk != "str" or val_tv not in CASE_KINDS:
                    raise CoverageValidationError(f"Non-literal or invalid kind in makeCase({cid!r}) in {js_path}")
                if i + 3 < end and arg_tokens[i + 3] != ("punct", ","):
                    raise CoverageValidationError(f"Complex kind expression in makeCase({cid!r}) in {js_path}")
                found_kind = val_tv
                expect_key = False
                i += 3
                continue
            expect_key = False
            i += 1
            continue

        if tk == "punct" and tv in ("{", "[", "("):
            depth += 1
        elif tk == "punct" and tv in ("}", "]", ")"):
            depth -= 1
            if depth < 0:
                raise CoverageValidationError(f"Unbalanced brackets in makeCase({cid!r}) options in {js_path}")
        elif tk == "punct" and tv == "," and depth == 0:
            expect_key = True
        i += 1
    return found_kind if found_kind is not None else "parity"


def _has_top_level_spread(arg_tokens: list[tuple[str, str]]) -> bool:
    depth = 0
    n = len(arg_tokens)
    for i, (tk, tv) in enumerate(arg_tokens):
        if tk == "punct" and tv in ("(", "[", "{"):
            depth += 1
        elif tk == "punct" and tv in (")", "]", "}"):
            depth -= 1
        elif (
            depth == 0
            and i + 2 < n
            and arg_tokens[i] == ("punct", ".")
            and arg_tokens[i + 1] == ("punct", ".")
            and arg_tokens[i + 2] == ("punct", ".")
        ):
            return True
    return False


def _extract_js_cases(js_path: Path) -> dict[str, str]:
    tokens = _tokenize_js(js_path.read_text(encoding="utf-8"))
    cases: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        tk, tv = tokens[i]
        if tk == "ident" and tv == "function" and i + 1 < len(tokens) and tokens[i + 1] in (
            ("ident", "makeCase"),
            ("ident", "makeUnsupportedCase"),
        ):
            j = i + 2
            while j < len(tokens) and tokens[j] != ("punct", "("):
                j += 1
            if j < len(tokens) and tokens[j] == ("punct", "("):
                pdepth = 1
                j += 1
                while j < len(tokens) and pdepth > 0:
                    if tokens[j] == ("punct", "("):
                        pdepth += 1
                    elif tokens[j] == ("punct", ")"):
                        pdepth -= 1
                    j += 1
            while j < len(tokens) and tokens[j] != ("punct", "{"):
                j += 1
            if j < len(tokens) and tokens[j] == ("punct", "{"):
                depth = 1
                j += 1
                while j < len(tokens) and depth > 0:
                    if tokens[j] == ("punct", "{"):
                        depth += 1
                    elif tokens[j] == ("punct", "}"):
                        depth -= 1
                    j += 1
                i = j
                continue
        if tk == "ident" and tv in ("makeCase", "makeUnsupportedCase"):
            is_member = i > 0 and tokens[i - 1] == ("punct", ".")
            if not is_member and i + 1 < len(tokens) and tokens[i + 1] == ("punct", "("):
                args, end_idx = _split_js_call_args(tokens, i + 1)
                if any(_has_top_level_spread(a) for a in args):
                    raise CoverageValidationError(f"Spread argument not supported in {tv}() in {js_path}")
                if not args or len(args[0]) != 1 or args[0][0][0] != "str" or not args[0][0][1]:
                    raise CoverageValidationError(f"Non-literal case id in {tv}() in {js_path}")
                cid = args[0][0][1]
                if tv == "makeUnsupportedCase":
                    kind = "unsupported_must_error"
                elif len(args) >= 4:
                    kind = _extract_js_kind_opt(args[3], cid, js_path)
                else:
                    kind = "parity"
                if cid in cases:
                    raise CoverageValidationError(f"Duplicate case id {cid!r} in {js_path}")
                cases[cid] = kind
                i = end_idx + 1
                continue
        i += 1
    if not cases:
        raise CoverageValidationError(f"No case IDs extracted from {js_path}")
    return cases


def extract_suite_cases(repo_root: Path) -> dict[str, dict[str, str]]:
    """Deterministically parse {suite: {case_id: kind}} from pymongo, node_driver, and mongoose_app suites."""
    compat_dir = repo_root / "scripts" / "mongo_compat"
    return {
        "pymongo": _extract_pymongo_cases(compat_dir / "pymongo_suite.py"),
        "node_driver": _extract_js_cases(compat_dir / "node_driver_suite.mjs"),
        "mongoose_app": _extract_js_cases(compat_dir / "mongoose_app_suite.mjs"),
    }


def extract_suite_case_ids(repo_root: Path) -> dict[str, list[str]]:
    """Deterministically parse case IDs from pymongo, node_driver, and mongoose_app suites."""
    return {s: list(cases.keys()) for s, cases in extract_suite_cases(repo_root).items()}


def _pct(num: int, den: int) -> float:
    if den <= 0:
        return 0.0
    return round((100.0 * num) / den, 2)


def _fmt_pct1(num: int, den: int) -> str:
    if den <= 0:
        return "0.0%"
    return f"{(100.0 * num) / den:.1f}%"


def _validate_iso_date(raw: Any) -> str:
    if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        raise CoverageValidationError(f"Invalid ISO date (expected YYYY-MM-DD): {raw!r}")
    try:
        dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise CoverageValidationError(f"Invalid calendar date: {raw!r}") from exc
    return raw


def _validate_hex_commit(raw: Any) -> str:
    if not isinstance(raw, str) or not _HEX_COMMIT_RE.fullmatch(raw):
        raise CoverageValidationError(f"Invalid hex commit SHA: {raw!r}")
    return raw.lower()


def _validate_wire_rejection_error(err_obj: Any, feature_id: str) -> dict[str, Any]:
    if not isinstance(err_obj, dict):
        raise CoverageValidationError(f"Feature {feature_id!r} missing wire_rejection_error dict")
    if set(err_obj.keys()) != WIRE_REJECTION_ERROR_KEYS:
        raise CoverageValidationError(
            f"Feature {feature_id!r} wire_rejection_error must have exact keys {sorted(WIRE_REJECTION_ERROR_KEYS)}, got {sorted(err_obj.keys())}"
        )
    code = err_obj.get("code")
    code_name = err_obj.get("codeName")
    if not _is_exact_int(code) or code <= 0:
        raise CoverageValidationError(
            f"Feature {feature_id!r} wire_rejection_error.code must be positive int, got {code!r}"
        )
    if not isinstance(code_name, str) or not code_name.strip():
        raise CoverageValidationError(
            f"Feature {feature_id!r} wire_rejection_error.codeName must be non-empty string"
        )
    return {"code": code, "codeName": code_name.strip()}


def _validate_aggregation_rules(agg_rules: Any) -> None:
    if not isinstance(agg_rules, dict):
        raise CoverageValidationError("aggregation_rules must be an object")
    if set(agg_rules.keys()) != {"statuses", "metrics"}:
        raise CoverageValidationError(
            f"aggregation_rules keys must be ['metrics', 'statuses'], got {sorted(agg_rules.keys())}"
        )
    statuses = agg_rules.get("statuses")
    if not isinstance(statuses, dict):
        raise CoverageValidationError("aggregation_rules.statuses must be an object")
    if set(statuses.keys()) != set(VALID_STATUSES):
        raise CoverageValidationError(
            f"aggregation_rules.statuses keys must match VALID_STATUSES, got {sorted(statuses.keys())}"
        )
    for st in VALID_STATUSES:
        val = statuses.get(st)
        if not isinstance(val, str) or not val.strip():
            raise CoverageValidationError(f"aggregation_rules.statuses[{st!r}] must be a non-empty string")

    metrics = agg_rules.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        raise CoverageValidationError("aggregation_rules.metrics must be a non-empty object")
    if set(metrics.keys()) != set(METRIC_KEYS):
        raise CoverageValidationError(
            f"aggregation_rules.metrics keys must match METRIC_KEYS, got {sorted(metrics.keys())}"
        )
    for mk in METRIC_KEYS:
        mval = metrics.get(mk)
        if not isinstance(mval, str) or not mval.strip():
            raise CoverageValidationError(f"aggregation_rules.metrics[{mk!r}] must be a non-empty string")


def _validate_out_of_scope(oos: Any) -> None:
    if not isinstance(oos, list):
        raise CoverageValidationError("out_of_scope must be a list")
    oos_ids: set[str] = set()
    for item in oos:
        if not isinstance(item, dict):
            raise CoverageValidationError("Each out_of_scope entry must be an object")
        if set(item.keys()) != {"id", "name", "reason"}:
            raise CoverageValidationError(
                f"out_of_scope entry must have exact keys ['id', 'name', 'reason'], got {sorted(item.keys())}"
            )
        oid = item.get("id")
        if not isinstance(oid, str) or not oid or oid in oos_ids:
            raise CoverageValidationError(f"Invalid or duplicate out_of_scope id: {oid!r}")
        oos_ids.add(oid)
        for req_k in ("name", "reason"):
            if not isinstance(item.get(req_k), str) or not item[req_k].strip():
                raise CoverageValidationError(f"out_of_scope {oid!r} missing non-empty {req_k!r}")


def _validate_catalog_structure(catalog: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if not isinstance(catalog, dict):
        raise CoverageValidationError("Catalog must be a JSON object")
    if catalog.get("catalog_name") != CATALOG_NAME:
        raise CoverageValidationError(
            f"catalog_name must be {CATALOG_NAME!r}, got {catalog.get('catalog_name')!r}"
        )
    if not isinstance(catalog.get("catalog_version"), str) or not catalog["catalog_version"].strip():
        raise CoverageValidationError("catalog_version must be a non-empty string")
    if not isinstance(catalog.get("target_mongodb_version"), str) or not catalog["target_mongodb_version"].strip():
        raise CoverageValidationError("target_mongodb_version must be a non-empty string")
    _validate_aggregation_rules(catalog.get("aggregation_rules"))
    _validate_out_of_scope(catalog.get("out_of_scope"))

    categories = catalog.get("categories")
    if not isinstance(categories, list) or not categories:
        raise CoverageValidationError("categories must be a non-empty list")
    cat_map: dict[str, dict[str, Any]] = {}
    for cat in categories:
        if not isinstance(cat, dict):
            raise CoverageValidationError("Each category entry must be an object")
        cid = cat.get("id")
        title = cat.get("title")
        if not isinstance(cid, str) or not cid or cid in cat_map:
            raise CoverageValidationError(f"Invalid or duplicate category id: {cid!r}")
        if not isinstance(title, str) or not title.strip():
            raise CoverageValidationError(f"Category {cid!r} missing title")
        if "description" in cat and cat["description"] is not None and not isinstance(cat["description"], str):
            raise CoverageValidationError(f"Category {cid!r} description must be a string")
        cat_map[cid] = cat

    features = catalog.get("features")
    if not isinstance(features, list) or not features:
        raise CoverageValidationError("features must be a non-empty list")
    seen_fids: set[str] = set()
    for feat in features:
        if not isinstance(feat, dict):
            raise CoverageValidationError("Each feature entry must be an object")
        fid = feat.get("id")
        if not isinstance(fid, str) or not fid.strip() or fid in seen_fids:
            raise CoverageValidationError(f"Invalid or duplicate feature id in catalog: {fid!r}")
        seen_fids.add(fid)
    return categories, cat_map


def _validate_feature_rules(
    feat: dict[str, Any],
    *,
    cat_map: dict[str, dict[str, Any]],
    live_evidence: list[dict[str, Any]],
    overall_silent_ignores: int,
) -> bool:
    """Validate per-feature schema & anti-inflation rules. Returns wire_rejection_verified."""
    fid = feat.get("id")
    if not isinstance(fid, str) or not fid.strip():
        raise CoverageValidationError(f"Feature missing id: {feat!r}")
    if not isinstance(feat.get("name"), str) or not feat["name"].strip():
        raise CoverageValidationError(f"Feature {fid!r} missing name")
    if feat.get("category") not in cat_map:
        raise CoverageValidationError(f"Feature {fid!r} has unknown category {feat.get('category')!r}")
    if type(feat.get("core_crud")) is not bool:
        raise CoverageValidationError(f"Feature {fid!r} core_crud must be boolean")

    status = feat.get("status")
    if status not in VALID_STATUSES:
        raise CoverageValidationError(f"Feature {fid!r} has invalid status {status!r}")

    ev_cases = feat.get("evidence_cases")
    if not isinstance(ev_cases, list) or len(set(ev_cases)) != len(ev_cases):
        raise CoverageValidationError(f"Feature {fid!r} evidence_cases must be a list of unique strings")
    if any(not isinstance(x, str) or "/" not in x for x in ev_cases):
        raise CoverageValidationError(f"Feature {fid!r} evidence_cases entries must be '<suite>/<case_id>'")

    caveats = feat.get("caveats")
    if not isinstance(caveats, list) or any(not isinstance(c, str) or not c.strip() for c in caveats):
        raise CoverageValidationError(f"Feature {fid!r} caveats must be a list of non-empty strings")

    for opt_k in ("notes", "http_alternative"):
        if opt_k in feat:
            opt_val = feat[opt_k]
            if not isinstance(opt_val, str) or not opt_val.strip():
                raise CoverageValidationError(
                    f"Feature {fid!r} optional field {opt_k!r} must be a non-empty string when present"
                )

    http_alt = feat.get("http_alternative")
    wire_err = feat.get("wire_rejection_error")
    if "wire_rejection_error" in feat:
        if status not in ("fail_closed_unsupported", "supported_http_only"):
            raise CoverageValidationError(
                f"Feature {fid!r} with status {status!r} must not define wire_rejection_error"
            )
        _validate_wire_rejection_error(wire_err, fid)

    for ev in live_evidence:
        if not isinstance(ev, dict):
            raise CoverageValidationError(f"Feature {fid!r} evidence entry must be an object, got {type(ev).__name__}")
        ev_keys = set(ev.keys())
        if not EVIDENCE_REQ_KEYS.issubset(ev_keys) or not ev_keys.issubset(EVIDENCE_ALLOWED_KEYS):
            raise CoverageValidationError(f"Feature {fid!r} evidence entry has invalid keys {sorted(ev_keys)}")
        if not isinstance(ev.get("suite"), str) or not ev["suite"].strip():
            raise CoverageValidationError(f"Feature {fid!r} evidence suite must be non-empty string")
        if not isinstance(ev.get("case_id"), str) or not ev["case_id"].strip():
            raise CoverageValidationError(f"Feature {fid!r} evidence case_id must be non-empty string")
        if not isinstance(ev.get("status"), str) or not ev["status"].strip():
            raise CoverageValidationError(f"Feature {fid!r} evidence status must be non-empty string")
        kind = ev.get("kind")
        if kind not in CASE_KINDS:
            raise CoverageValidationError(
                f"Feature {fid!r} evidence {ev['suite']}/{ev['case_id']} has invalid kind {kind!r}"
            )
        bcode = ev.get("bloodb_error_code")
        bname = ev.get("bloodb_error_code_name")
        if kind == "parity":
            if bcode is not None:
                raise CoverageValidationError(
                    f"Feature {fid!r} parity evidence {ev['suite']}/{ev['case_id']} must have bloodb_error_code=None, got {bcode!r}"
                )
            if "bloodb_error_code_name" in ev:
                raise CoverageValidationError(
                    f"Feature {fid!r} parity evidence {ev['suite']}/{ev['case_id']} must not have bloodb_error_code_name, got {bname!r}"
                )
        else:
            if not _is_exact_int(bcode) or bcode <= 0:
                raise CoverageValidationError(
                    f"Feature {fid!r} {kind} evidence {ev['suite']}/{ev['case_id']} bloodb_error_code must be positive int, got {bcode!r}"
                )
            if not isinstance(bname, str) or not bname.strip():
                raise CoverageValidationError(
                    f"Feature {fid!r} {kind} evidence {ev['suite']}/{ev['case_id']} must have non-empty bloodb_error_code_name, got {bname!r}"
                )

    if status == "supported_verified":
        if not live_evidence:
            raise CoverageValidationError(f"supported_verified feature {fid!r} must have >= 1 evidence case")
        if not any(e["kind"] in ("parity", "error_parity") for e in live_evidence):
            raise CoverageValidationError(
                f"supported_verified feature {fid!r} must have >= 1 parity or error_parity case"
            )
        if any(e["status"] != "match" for e in live_evidence):
            raise CoverageValidationError(f"supported_verified feature {fid!r} has non-matching evidence")

    elif status == "supported_partial":
        if not caveats:
            raise CoverageValidationError(f"supported_partial feature {fid!r} must have non-empty caveats")
        if not live_evidence:
            raise CoverageValidationError(f"supported_partial feature {fid!r} must have >= 1 evidence case")
        if not any(e["kind"] == "parity" for e in live_evidence):
            raise CoverageValidationError(
                f"supported_partial feature {fid!r} must have >= 1 parity evidence case"
            )
        if any(e["status"] != "match" for e in live_evidence):
            raise CoverageValidationError(f"supported_partial feature {fid!r} has non-matching evidence")

    elif status == "fail_closed_unsupported":
        w_err = _validate_wire_rejection_error(wire_err, fid)
        if not live_evidence:
            raise CoverageValidationError(
                f"fail_closed_unsupported feature {fid!r} must have >= 1 live rejection evidence case"
            )
        for ev in live_evidence:
            if ev["kind"] not in REJECTION_KINDS:
                raise CoverageValidationError(
                    f"fail_closed_unsupported feature {fid!r} has non-rejection case {ev['suite']}/{ev['case_id']} ({ev['kind']})"
                )
            if ev["status"] != "match":
                raise CoverageValidationError(
                    f"fail_closed_unsupported feature {fid!r} case {ev['suite']}/{ev['case_id']} status={ev['status']!r}"
                )
            bcode = ev.get("bloodb_error_code")
            if not _is_exact_int(bcode) or bcode != w_err["code"]:
                raise CoverageValidationError(
                    f"fail_closed_unsupported feature {fid!r} expected int error code {w_err['code']}, got {bcode!r}"
                )
            if ev.get("bloodb_error_code_name") != w_err["codeName"]:
                raise CoverageValidationError(
                    f"fail_closed_unsupported feature {fid!r} expected codeName {w_err['codeName']!r}, got {ev.get('bloodb_error_code_name')!r}"
                )

    elif status == "supported_http_only":
        if not isinstance(http_alt, str) or not http_alt.strip():
            raise CoverageValidationError(
                f"supported_http_only feature {fid!r} must have non-empty http_alternative"
            )
        if live_evidence:
            w_err = _validate_wire_rejection_error(wire_err, fid)
            for ev in live_evidence:
                if ev["kind"] not in REJECTION_KINDS or ev["status"] != "match":
                    raise CoverageValidationError(
                        f"supported_http_only feature {fid!r} wire evidence must be matching rejection case"
                    )
                bcode = ev.get("bloodb_error_code")
                if not _is_exact_int(bcode) or bcode != w_err["code"]:
                    raise CoverageValidationError(
                        f"supported_http_only feature {fid!r} expected int error code {w_err['code']}, got {bcode!r}"
                    )
                if ev.get("bloodb_error_code_name") != w_err["codeName"]:
                    raise CoverageValidationError(
                        f"supported_http_only feature {fid!r} expected codeName {w_err['codeName']!r}, got {ev.get('bloodb_error_code_name')!r}"
                    )
        elif wire_err is not None:
            _validate_wire_rejection_error(wire_err, fid)

    elif status in ("not_implemented", "unverified"):
        if ev_cases or live_evidence:
            raise CoverageValidationError(
                f"{status} feature {fid!r} must have empty evidence_cases, got {ev_cases!r}"
            )

    wire_rejection_verified = (
        status in WIRE_UNSUPPORTED_SCOPE_STATUSES
        and overall_silent_ignores == 0
        and len(live_evidence) >= 1
        and any(e["kind"] in REJECTION_KINDS and e["status"] == "match" for e in live_evidence)
        and all(e["status"] == "match" for e in live_evidence if e["kind"] in REJECTION_KINDS)
    )
    return wire_rejection_verified


def _index_raw_suite_cases(
    raw_runs: dict[str, Any], target_label: str
) -> dict[str, dict[str, dict[str, Any]]]:
    indexed: dict[str, dict[str, dict[str, Any]]] = {}
    for sname, sres in raw_runs.items():
        if not isinstance(sname, str) or not sname:
            raise CoverageValidationError(f"Malformed suite name in {target_label}: {sname!r}")
        if not isinstance(sres, dict):
            raise CoverageValidationError(f"Malformed {target_label}[{sname!r}] entry")
        rc_list = sres.get("cases")
        if not isinstance(rc_list, list) or not rc_list:
            raise CoverageValidationError(
                f"{target_label}[{sname!r}].cases must be a non-empty list"
            )
        smap: dict[str, dict[str, Any]] = {}
        for rc in rc_list:
            if not isinstance(rc, dict):
                raise CoverageValidationError(f"Malformed case entry in {target_label}[{sname!r}]")
            cid = rc.get("id")
            if not isinstance(cid, str) or not cid:
                raise CoverageValidationError(f"Invalid case id in {target_label}[{sname!r}]: {cid!r}")
            kind = rc.get("kind", "parity")
            if kind not in CASE_KINDS:
                raise CoverageValidationError(
                    f"Invalid kind {kind!r} in {target_label}[{sname!r}] case {cid!r}"
                )
            if cid in smap:
                raise CoverageValidationError(f"Duplicate {target_label} case {sname}/{cid}")
            smap[cid] = rc
        indexed[sname] = smap
    return indexed


def _build_driver_compatibility(compat_report: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str], dict[str, dict[str, dict[str, Any]]]]:
    if not isinstance(compat_report, dict):
        raise CoverageValidationError("compat_report must be a JSON object")
    cases = compat_report.get("cases") if compat_report.get("cases") is not None else []
    suites_raw = compat_report.get("suites") if compat_report.get("suites") is not None else {}
    meta = compat_report.get("meta") if compat_report.get("meta") is not None else {}
    raw_obj = compat_report.get("raw")
    if not isinstance(cases, list) or not isinstance(suites_raw, dict) or not isinstance(meta, dict) or not isinstance(raw_obj, dict):
        raise CoverageValidationError("Malformed top-level fields in compat_report")
    raw_bloodb = raw_obj.get("bloodb")
    raw_real = raw_obj.get("real")
    meta_versions = meta.get("driver_versions") if meta.get("driver_versions") is not None else {}
    if not isinstance(raw_bloodb, dict) or not isinstance(raw_real, dict) or not isinstance(meta_versions, dict):
        raise CoverageValidationError("Malformed raw.real/raw.bloodb/driver_versions in compat_report")

    raw_real_index = _index_raw_suite_cases(raw_real, "raw.real")
    raw_bloodb_index = _index_raw_suite_cases(raw_bloodb, "raw.bloodb")
    if not raw_real_index or set(raw_real_index.keys()) != set(raw_bloodb_index.keys()):
        raise CoverageValidationError(
            f"raw.real suites {sorted(raw_real_index.keys())} must be non-empty and match raw.bloodb suites {sorted(raw_bloodb_index.keys())}"
        )
    for sname in raw_real_index:
        r_keys = set(raw_real_index[sname].keys())
        b_keys = set(raw_bloodb_index[sname].keys())
        if r_keys != b_keys:
            raise CoverageValidationError(
                f"Suite {sname!r} raw.real cases {sorted(r_keys)} != raw.bloodb cases {sorted(b_keys)}"
            )
        for cid in r_keys:
            rk = raw_real_index[sname][cid].get("kind", "parity")
            bk = raw_bloodb_index[sname][cid].get("kind", "parity")
            if rk != bk:
                raise CoverageValidationError(
                    f"Case {sname}/{cid} kind mismatch between raw.real ({rk!r}) and raw.bloodb ({bk!r})"
                )

    try:
        recomputed = build_diff_report(raw_real, raw_bloodb, meta)
    except (ValueError, KeyError, TypeError) as exc:
        raise CoverageValidationError(f"Failed to recompute diff report from raw.real and raw.bloodb: {exc}") from exc

    recomp_by_ref = {(c["suite"], c["id"]): c for c in recomputed["cases"]}
    if not all(isinstance(c, dict) for c in cases):
        raise CoverageValidationError("Each compat_report case entry must be an object")
    report_refs = [(c.get("suite"), c.get("id")) for c in cases]
    if len(cases) != len(recomputed["cases"]) or set(report_refs) != set(recomp_by_ref.keys()):
        raise CoverageValidationError(
            "compat_report['cases'] does not match recomputed cases from raw.real and raw.bloodb"
        )

    if suites_raw and set(suites_raw.keys()) != set(raw_real_index.keys()):
        raise CoverageValidationError(
            f"compat_report['suites'] keys {sorted(suites_raw.keys())} != raw suites {sorted(raw_real_index.keys())}"
        )

    driver_versions: dict[str, str] = {}
    suite_order = list(suites_raw.keys()) or list(raw_real_index.keys())
    for s in suite_order:
        v = (
            meta_versions.get(s)
            or (raw_bloodb.get(s) or {}).get("driver_version")
            or (raw_real.get(s) or {}).get("driver_version")
            or "unknown"
        )
        driver_versions[s] = str(v)

    by_suite: dict[str, list[dict[str, Any]]] = {s: [] for s in suite_order}
    for c in cases:
        s = c.get("suite")
        cid = c.get("id")
        if not isinstance(s, str) or not s or not isinstance(cid, str) or not cid:
            raise CoverageValidationError(f"Case missing suite/id: {c!r}")
        kind = c.get("kind")
        if kind not in CASE_KINDS:
            raise CoverageValidationError(f"Case {s}/{cid} has invalid kind {kind!r}")
        rc_cmp = recomp_by_ref[(s, cid)]
        if kind != rc_cmp["kind"] or c.get("status") != rc_cmp["status"]:
            raise CoverageValidationError(
                f"Case {s}/{cid} contradicts recomputed comparison: "
                f"report=(kind={kind!r}, status={c.get('status')!r}), "
                f"recomputed=(kind={rc_cmp['kind']!r}, status={rc_cmp['status']!r})"
            )
        if s not in raw_bloodb_index or cid not in raw_bloodb_index[s]:
            raise CoverageValidationError(f"Case {s}/{cid} missing from compat_report['raw']['bloodb']")
        rc = raw_bloodb_index[s][cid]
        if rc.get("kind", "parity") != kind:
            raise CoverageValidationError(
                f"Case {s}/{cid} kind mismatch: cases={kind!r}, raw.bloodb={rc.get('kind', 'parity')!r}"
            )
        if c.get("status") == "match":
            if kind in REJECTION_KINDS:
                err = rc.get("error") or {}
                if not isinstance(err, dict) or rc.get("ok") is not False or not _is_exact_int(err.get("code")) or err["code"] <= 0:
                    raise CoverageValidationError(
                        f"Matched rejection case {s}/{cid} contradicts raw.bloodb (ok={rc.get('ok')!r}, code={err.get('code') if isinstance(err, dict) else None!r})"
                    )
            elif kind == "parity" and rc.get("ok") is not True:
                raise CoverageValidationError(
                    f"Matched parity case {s}/{cid} contradicts raw.bloodb (ok={rc.get('ok')!r})"
                )

        if s not in by_suite:
            by_suite[s] = []
            suite_order.append(s)
        by_suite[s].append(c)

    drivers_out: dict[str, Any] = {}
    ov_total = 0
    ov_match = 0
    ov_silent = 0
    ov_by_kind = {k: {"matched": 0, "total": 0} for k in CASE_KINDS}

    for s in suite_order:
        scases = by_suite[s]
        total = len(scases)
        matched = sum(1 for c in scases if c.get("status") == "match")
        silent = sum(1 for c in scases if c.get("status") == "silent_ignore_violation")
        diffs = total - matched
        by_kind = {}
        for k in CASE_KINDS:
            k_cases = [c for c in scases if c.get("kind") == k]
            k_matched = sum(1 for c in k_cases if c.get("status") == "match")
            by_kind[k] = {"matched": k_matched, "total": len(k_cases)}
            ov_by_kind[k]["matched"] += k_matched
            ov_by_kind[k]["total"] += len(k_cases)
        ov_total += total
        ov_match += matched
        ov_silent += silent
        drivers_out[s] = {
            "suite": s,
            "driver_name": DRIVER_DISPLAY_NAMES.get(s, s),
            "driver_version": driver_versions.get(s, "unknown"),
            "total": total,
            "match": matched,
            "diffs": diffs,
            "pass_rate_percent": _pct(matched, total),
            "silent_ignore_violations": silent,
            "by_kind": by_kind,
        }

    overall_out = {
        "total": ov_total,
        "match": ov_match,
        "diffs": ov_total - ov_match,
        "pass_rate_percent": _pct(ov_match, ov_total),
        "silent_ignore_violations": ov_silent,
        "by_kind": ov_by_kind,
    }
    return {"overall": overall_out, "drivers": drivers_out}, driver_versions, raw_bloodb_index


def _compute_aggregates(
    categories: list[dict[str, Any]],
    evaluated_features: list[dict[str, Any]],
    driver_compatibility: dict[str, Any],
) -> tuple[dict[str, int], list[dict[str, Any]], dict[str, Any]]:
    status_counts = {st: 0 for st in VALID_STATUSES}
    cat_counts: dict[str, dict[str, int]] = {
        c["id"]: {**{st: 0 for st in VALID_STATUSES}, "total": 0} for c in categories
    }

    for f in evaluated_features:
        st = f["status"]
        cid = f["category"]
        status_counts[st] += 1
        cat_counts[cid][st] += 1
        cat_counts[cid]["total"] += 1

    categories_out = [
        {
            "id": c["id"],
            "title": c["title"],
            "description": c.get("description", ""),
            "counts": cat_counts[c["id"]],
        }
        for c in categories
    ]

    total_features = len(evaluated_features)
    sv_count = status_counts["supported_verified"]
    sp_count = status_counts["supported_partial"]

    core_crud_feats = [f for f in evaluated_features if f["core_crud"]]
    core_total = len(core_crud_feats)
    core_sv = sum(1 for f in core_crud_feats if f["status"] == "supported_verified")
    core_sp = sum(1 for f in core_crud_feats if f["status"] == "supported_partial")

    rej_by_status: dict[str, dict[str, int]] = {}
    rej_verified_total = 0
    rej_scope_total = 0
    for st in ("fail_closed_unsupported", "supported_http_only", "not_implemented"):
        st_feats = [f for f in evaluated_features if f["status"] == st]
        st_ver = sum(1 for f in st_feats if f.get("wire_rejection_verified"))
        rej_by_status[st] = {"verified": st_ver, "total": len(st_feats)}
        rej_verified_total += st_ver
        rej_scope_total += len(st_feats)

    silent_val = driver_compatibility["overall"]["silent_ignore_violations"]

    metrics = {
        "verified_feature_coverage": {
            "numerator": sv_count,
            "denominator": total_features,
            "percent": _pct(sv_count, total_features),
            "formula": "supported_verified / total_catalog_features * 100",
            "including_partial_numerator": sv_count + sp_count,
            "including_partial_percent": _pct(sv_count + sp_count, total_features),
        },
        "core_crud_coverage": {
            "numerator": core_sv,
            "denominator": core_total,
            "percent": _pct(core_sv, core_total),
            "formula": "core_crud_supported_verified / total_core_crud_features * 100",
            "including_partial_numerator": core_sv + core_sp,
            "including_partial_percent": _pct(core_sv + core_sp, core_total),
        },
        "driver_compatibility": driver_compatibility,
        "explicit_rejection_coverage": {
            "numerator": rej_verified_total,
            "denominator": rej_scope_total,
            "percent": _pct(rej_verified_total, rej_scope_total),
            "formula": "wire_rejection_verified / (fail_closed_unsupported + supported_http_only + not_implemented) * 100",
            "by_status": rej_by_status,
        },
        "silent_ignore_violations": {
            "value": silent_val,
            "required": 0,
            "ok": silent_val == 0,
        },
    }
    return status_counts, categories_out, metrics


def evaluate_catalog(
    catalog: dict[str, Any],
    compat_report: dict[str, Any],
    *,
    bloodb_version: str,
    bloodb_commit: str,
    last_verified_date: str,
    strict: bool = True,
) -> dict[str, Any]:
    """Validate catalog + live compat report against anti-inflation rules and produce coverage artifact."""
    categories, cat_map = _validate_catalog_structure(catalog)
    if not isinstance(bloodb_version, str) or not bloodb_version.strip():
        raise CoverageValidationError("bloodb_version must be non-empty string")
    commit_norm = _validate_hex_commit(bloodb_commit)
    date_norm = _validate_iso_date(last_verified_date)
    if not isinstance(compat_report, dict):
        raise CoverageValidationError("compat_report must be a JSON object")

    if strict:
        meta = compat_report.get("meta")
        real_ver = meta.get("real_mongo_version") if isinstance(meta, dict) else None
        if not isinstance(real_ver, str) or real_ver.strip() != catalog["target_mongodb_version"]:
            raise CoverageValidationError(
                f"compat_report meta.real_mongo_version={real_ver!r} != catalog target_mongodb_version={catalog['target_mongodb_version']!r}"
            )

    driver_compatibility, driver_versions, raw_bloodb_index = _build_driver_compatibility(compat_report)
    overall_drv = driver_compatibility["overall"]
    if overall_drv["total"] <= 0:
        raise CoverageValidationError("compat_report contains zero executed test cases")
    if strict:
        for s, ver in driver_versions.items():
            if not isinstance(ver, str) or not ver.strip() or ver.strip().lower() == "unknown":
                raise CoverageValidationError(
                    f"Strict mode failed: driver_versions[{s!r}]={ver!r} must not be empty or 'unknown'"
                )
        if overall_drv["silent_ignore_violations"] > 0:
            raise CoverageValidationError(
                f"Strict mode failed: silent_ignore_violations={overall_drv['silent_ignore_violations']}"
            )
        if overall_drv["diffs"] > 0:
            raise CoverageValidationError(f"Strict mode failed: diffs={overall_drv['diffs']}")

    case_index: dict[str, dict[str, Any]] = {}
    for c in compat_report.get("cases") or []:
        ref = f"{c['suite']}/{c['id']}"
        if ref in case_index:
            raise CoverageValidationError(f"Duplicate case in compat_report: {ref!r}")
        case_index[ref] = c

    referenced_cases: set[str] = set()
    evaluated_features: list[dict[str, Any]] = []

    for feat in catalog["features"]:
        ev_cases = feat.get("evidence_cases") or []
        live_evidence: list[dict[str, Any]] = []
        for ref in ev_cases:
            if ref not in case_index:
                raise CoverageValidationError(
                    f"Feature {feat['id']!r} references missing compat_report case {ref!r}"
                )
            referenced_cases.add(ref)
            c = case_index[ref]
            raw_err = (raw_bloodb_index.get(c["suite"], {}).get(c["id"]) or {}).get("error") or {}
            if not isinstance(raw_err, dict):
                raw_err = {}
            ev_entry: dict[str, Any] = {
                "suite": c["suite"],
                "case_id": c["id"],
                "kind": c["kind"],
                "status": c["status"],
                "bloodb_error_code": raw_err.get("code"),
            }
            if "codeName" in raw_err and raw_err.get("codeName") is not None:
                ev_entry["bloodb_error_code_name"] = raw_err["codeName"]
            live_evidence.append(ev_entry)

        wire_rej_verified = _validate_feature_rules(
            feat,
            cat_map=cat_map,
            live_evidence=live_evidence,
            overall_silent_ignores=overall_drv["silent_ignore_violations"],
        )

        out_feat: dict[str, Any] = {
            "id": feat["id"],
            "name": feat["name"],
            "category": feat["category"],
            "core_crud": feat["core_crud"],
            "status": feat["status"],
            "evidence_cases": list(ev_cases),
            "caveats": list(feat["caveats"]),
            "wire_rejection_verified": wire_rej_verified,
            "evidence": live_evidence,
        }
        if feat.get("http_alternative") is not None:
            out_feat["http_alternative"] = feat["http_alternative"]
        if feat.get("wire_rejection_error") is not None:
            out_feat["wire_rejection_error"] = dict(feat["wire_rejection_error"])
        if feat.get("notes") is not None:
            out_feat["notes"] = feat["notes"]
        evaluated_features.append(out_feat)

    orphans = sorted(set(case_index.keys()) - referenced_cases)
    if orphans:
        raise CoverageValidationError(
            f"Unmapped orphan test cases not referenced by any catalog feature: {orphans}"
        )

    status_counts, categories_out, metrics = _compute_aggregates(
        categories, evaluated_features, driver_compatibility
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "catalog_name": catalog["catalog_name"],
        "catalog_version": catalog["catalog_version"],
        "target_mongodb_version": catalog["target_mongodb_version"],
        "bloodb_version": bloodb_version,
        "bloodb_commit": commit_norm,
        "total_catalog_features": len(evaluated_features),
        "last_verified_date": date_norm,
        "driver_versions": driver_versions,
        "aggregation_rules": catalog["aggregation_rules"],
        "out_of_scope": catalog["out_of_scope"],
        "status_counts": status_counts,
        "metrics": metrics,
        "categories": categories_out,
        "features": evaluated_features,
    }


def _md_line(text: Any) -> str:
    return str(text).replace("\r", " ").replace("\n", " ").strip()


def _md_esc(text: Any) -> str:
    return _md_line(text).replace("|", "&#124;")


def _md_code(text: Any) -> str:
    s = _md_line(text)
    max_run = max((len(m.group(0)) for m in re.finditer(r"`+", s)), default=0)
    fence = "`" * (max_run + 1)
    if s.startswith("`") or s.endswith("`"):
        return f"{fence} {s} {fence}"
    return f"{fence}{s}{fence}"


def _rel_svg_prefix(md_path: Path, svg_dir: Path) -> str:
    rel = os.path.relpath(svg_dir.resolve(), md_path.resolve().parent)
    posix_rel = Path(rel).as_posix().rstrip("/")
    return "" if posix_rel == "." else posix_rel


def _svg_ref_path(prefix: str, fname: str) -> str:
    clean = "" if prefix in ("", ".") else prefix.rstrip("/")
    return f"{clean}/{fname}" if clean else fname


def render_compatibility_md(coverage: dict[str, Any], *, svg_prefix: str | None = None) -> str:
    """Deterministically render docs/compatibility.md from compat_coverage.json."""
    m = coverage["metrics"]
    sc = coverage["status_counts"]
    vfc = m["verified_feature_coverage"]
    ccc = m["core_crud_coverage"]
    drv = m["driver_compatibility"]
    erc = m["explicit_rejection_coverage"]
    siv = m["silent_ignore_violations"]

    prefix = "../assets/svg" if svg_prefix is None else svg_prefix
    dark_svg_ref = _svg_ref_path(prefix, SVG_COMPAT_FILENAMES["dark"])
    light_svg_ref = _svg_ref_path(prefix, SVG_COMPAT_FILENAMES["light"])

    lines: list[str] = [
        "# BlooDB MongoDB Compatibility Scorecard",
        "",
        "Generated automatically from [`benchmarks/results/compat_coverage.json`](../benchmarks/results/compat_coverage.json) and [`scripts/mongo_compat/compat_catalog.json`](../scripts/mongo_compat/compat_catalog.json) via [`scripts/mongo_compat/compat_coverage.py`](../scripts/mongo_compat/compat_coverage.py).",
        "",
        "## Metadata",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **Catalog** | {_md_esc(coverage['catalog_name'])} {_md_code('v' + _md_esc(coverage['catalog_version']))} |",
        f"| **Target MongoDB Version** | {_md_code('mongod ' + _md_esc(coverage['target_mongodb_version']))} |",
        f"| **BlooDB Version** | {_md_code(_md_esc(coverage['bloodb_version']))} |",
        f"| **BlooDB Commit** | {_md_code(_md_esc(coverage['bloodb_commit']))} |",
        f"| **Last Verified Date** | {_md_code(_md_esc(coverage['last_verified_date']))} |",
        f"| **Total Catalog Features** | {_md_code(_md_esc(coverage['total_catalog_features']))} |",
        "| **Reproduction Command** | `.cache/mongo_compat/venv/bin/python scripts/mongo_compat/run_compat.py --target both --strict --update-scorecard` |",
        "",
        "## Visual Overview",
        "",
        '<p align="center">',
        '  <picture>',
        f'    <source media="(prefers-color-scheme: dark)" srcset="{_svg_esc(dark_svg_ref)}">',
        f'    <source media="(prefers-color-scheme: light)" srcset="{_svg_esc(light_svg_ref)}">',
        f'    <img alt="{_svg_esc(_compat_scorecard_img_alt(coverage))}" src="{_svg_esc(light_svg_ref)}" width="840">',
        '  </picture>',
        "</p>",
        "",
        "## 5 Independent Public Metrics",
        "",
        "| Metric | Value | Ratio / Breakdown | Formula |",
        "| :--- | ---: | :--- | :--- |",
        f"| **MongoDB Compatibility Catalog Coverage (Verified)** | **{vfc['percent']:.2f}%** | `{vfc['numerator']}/{vfc['denominator']}` strict (`{vfc['including_partial_numerator']}/{vfc['denominator']}` = `{vfc['including_partial_percent']:.2f}%` incl. partial) | {_md_code(_md_esc(vfc['formula']))} |",
        f"| **Core CRUD Coverage (Verified)** | **{ccc['percent']:.2f}%** | `{ccc['numerator']}/{ccc['denominator']}` strict (`{ccc['including_partial_numerator']}/{ccc['denominator']}` = `{ccc['including_partial_percent']:.2f}%` incl. partial) | {_md_code(_md_esc(ccc['formula']))} |",
        f"| **Driver Compatibility (Live vs `mongod`)** | **{drv['overall']['pass_rate_percent']:.2f}%** | `{drv['overall']['match']}/{drv['overall']['total']}` cases (`{drv['overall']['diffs']}` diffs) | `matched_cases / total_live_driver_cases * 100` |",
        f"| **Explicit Rejection Coverage** | **{erc['percent']:.2f}%** | `{erc['numerator']}/{erc['denominator']}` Wire-unsupported features verified | {_md_code(_md_esc(erc['formula']))} |",
        f"| **Silent-Ignore Violations** | **{siv['value']}** | Required `{siv['required']}` (`ok={str(siv['ok']).lower()}`) | `count(silent_ignore_violation)` |",
        "",
        "## 6-State Status Breakdown",
        "",
        "| Status | Count | Share of Catalog | Meaning |",
        "| :--- | ---: | ---: | :--- |",
    ]
    total_f = coverage["total_catalog_features"]
    status_descs = coverage["aggregation_rules"]["statuses"]
    for st in VALID_STATUSES:
        cnt = sc[st]
        lines.append(
            f"| {_md_code(_md_esc(st))} | {cnt} | {_pct(cnt, total_f):.2f}% | {_md_esc(status_descs[st])} |"
        )
    lines.append("")

    lines.extend([
        "## Driver Compatibility (Live vs Real `mongod`)",
        "",
        "> Driver test pass rates measure executed symmetric wire cases per driver and are kept strictly separate from MongoDB Compatibility Catalog Coverage.",
        "",
        "| Suite | Driver | Version | Total | Match | Diffs | Pass Rate | `parity` | `error_parity` | `unsupported_must_error` | Silent Ignores |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for sname, sd in drv["drivers"].items():
        bk = sd["by_kind"]
        lines.append(
            f"| {_md_code(_md_esc(sname))} | {_md_esc(sd['driver_name'])} | {_md_code(_md_esc(sd['driver_version']))} | {sd['total']} | **{sd['match']}** | {sd['diffs']} | **{sd['pass_rate_percent']:.2f}%** | "
            f"{bk['parity']['matched']}/{bk['parity']['total']} | "
            f"{bk['error_parity']['matched']}/{bk['error_parity']['total']} | "
            f"{bk['unsupported_must_error']['matched']}/{bk['unsupported_must_error']['total']} | "
            f"{sd['silent_ignore_violations']} |"
        )
    ov = drv["overall"]
    obk = ov["by_kind"]
    lines.append(
        f"| **Overall** | | | **{ov['total']}** | **{ov['match']}** | **{ov['diffs']}** | **{ov['pass_rate_percent']:.2f}%** | "
        f"**{obk['parity']['matched']}/{obk['parity']['total']}** | "
        f"**{obk['error_parity']['matched']}/{obk['error_parity']['total']}** | "
        f"**{obk['unsupported_must_error']['matched']}/{obk['unsupported_must_error']['total']}** | "
        f"**{ov['silent_ignore_violations']}** |"
    )
    lines.append("")

    lines.extend([
        "## Category Breakdown",
        "",
        "| Category | `supported_verified` | `supported_partial` | `supported_http_only` | `fail_closed_unsupported` | `unverified` | `not_implemented` | Total |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for cat in coverage["categories"]:
        cc = cat["counts"]
        lines.append(
            f"| {_md_esc(cat['title'])} ({_md_code(_md_esc(cat['id']))}) | {cc['supported_verified']} | {cc['supported_partial']} | "
            f"{cc['supported_http_only']} | {cc['fail_closed_unsupported']} | {cc['unverified']} | {cc['not_implemented']} | **{cc['total']}** |"
        )
    lines.append("")

    lines.append("## Detailed Feature Catalog")
    lines.append("")
    features_by_cat: dict[str, list[dict[str, Any]]] = {c["id"]: [] for c in coverage["categories"]}
    for feat in coverage["features"]:
        features_by_cat[feat["category"]].append(feat)

    for cat in coverage["categories"]:
        lines.append(f"### {_md_line(cat['title'])} ({_md_code(cat['id'])})")
        lines.append("")
        if cat.get("description"):
            lines.append(_md_line(cat["description"]))
            lines.append("")
        lines.append("| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |")
        lines.append("| :--- | :--- | :---: | :--- | :--- |")
        for feat in features_by_cat[cat["id"]]:
            details_parts: list[str] = []
            if feat.get("wire_rejection_error"):
                we = feat["wire_rejection_error"]
                details_parts.append(f"Wire error {_md_code(we['code'])} ({_md_code(we['codeName'])})")
            if feat.get("http_alternative"):
                details_parts.append(f"HTTP/CLI alt: {feat['http_alternative']}")
            for cav in feat.get("caveats") or []:
                details_parts.append(cav)
            if feat.get("notes"):
                details_parts.append(feat["notes"])
            details_str = _md_esc("; ".join(details_parts)) if details_parts else "—"
            ev_list = feat.get("evidence_cases") or []
            ev_str = ", ".join(_md_code(_md_esc(e)) for e in ev_list) if ev_list else "—"
            core_str = "Yes" if feat["core_crud"] else "No"
            lines.append(
                f"| {_md_esc(feat['name'])} | {_md_code(_md_esc(feat['status']))} | {core_str} | {details_str} | {ev_str} |"
            )
        lines.append("")

    lines.extend([
        "## Explicitly Out-of-Scope MongoDB Features",
        "",
        "| Feature Family | Rationale |",
        "| :--- | :--- |",
    ])
    for oos in coverage["out_of_scope"]:
        lines.append(f"| {_md_esc(oos['name'])} | {_md_esc(oos['reason'])} |")
    lines.append("")

    lines.extend([
        "## Status Taxonomy & Aggregation Rules",
        "",
    ])
    for st in VALID_STATUSES:
        lines.append(f"- **{_md_code(st)}**: {_md_line(status_descs[st])}")
    lines.append("")
    return "\n".join(lines)


def _svg_esc(val: Any) -> str:
    return xml_escape(str(val), {'"': "&quot;"})


def _compat_scorecard_img_alt(coverage: dict[str, Any]) -> str:
    m = coverage["metrics"]
    vfc = m["verified_feature_coverage"]
    ccc = m["core_crud_coverage"]
    drv = m["driver_compatibility"]
    erc = m["explicit_rejection_coverage"]
    siv = m["silent_ignore_violations"]
    ov = drv["overall"]
    return (
        f"BlooDB v{coverage['bloodb_version']} MongoDB Wire Compatibility Scorecard vs mongod {coverage['target_mongodb_version']}: "
        f"{ov['match']}/{ov['total']} ({ov['pass_rate_percent']:.2f}%) live driver cases matched, "
        f"{siv['value']} silent ignores, "
        f"{ccc['numerator']}/{ccc['denominator']} ({ccc['percent']:.2f}%) Core CRUD verified, "
        f"{vfc['numerator']}/{vfc['denominator']} ({vfc['percent']:.2f}%) catalog features verified "
        f"({vfc['including_partial_numerator']}/{vfc['denominator']} = {vfc['including_partial_percent']:.2f}% incl. partial), "
        f"{erc['numerator']}/{erc['denominator']} explicit rejections verified"
    )


def _validate_svg_xml(svg_text: str, label: str) -> None:
    if not isinstance(svg_text, str) or not svg_text.strip():
        raise CoverageValidationError(f"Empty SVG output for {label}")
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise CoverageValidationError(f"Invalid SVG XML in {label}: {exc}") from exc
    if root.tag.split("}")[-1] != "svg":
        raise CoverageValidationError(f"Root tag in {label} is not <svg>: {root.tag!r}")
    view_box = root.get("viewBox")
    width = root.get("width")
    height = root.get("height")
    if not view_box or not width or not height:
        raise CoverageValidationError(f"SVG {label} missing viewBox, width, or height attribute")
    vb_parts = view_box.split()
    if len(vb_parts) != 4:
        raise CoverageValidationError(f"SVG {label} invalid viewBox: {view_box!r}")
    try:
        vb_nums = [float(p) for p in vb_parts]
        w_num = float(width)
        h_num = float(height)
    except ValueError as exc:
        raise CoverageValidationError(f"SVG {label} non-numeric dimensions") from exc
    if not all(math.isfinite(v) for v in (*vb_nums, w_num, h_num)):
        raise CoverageValidationError(f"SVG {label} non-finite dimensions")
    if vb_nums[2] <= 0 or vb_nums[3] <= 0 or w_num <= 0 or h_num <= 0:
        raise CoverageValidationError(f"SVG {label} non-positive dimensions")
    for elem in root.iter():
        if elem.tag.split("}")[-1] == "rect":
            for attr in ("width", "height"):
                raw_dim = elem.get(attr)
                if raw_dim is None:
                    continue
                try:
                    dim_val = float(raw_dim)
                except ValueError as exc:
                    raise CoverageValidationError(
                        f"SVG {label} <rect> non-numeric {attr}={raw_dim!r}"
                    ) from exc
                if not math.isfinite(dim_val) or dim_val < 0:
                    raise CoverageValidationError(
                        f"SVG {label} <rect> invalid {attr}={raw_dim!r}"
                    )


def _estimate_text_px(text: str, font_size: float, *, bold: bool = False) -> float:
    scale = font_size * (1.06 if bold else 1.0)
    total = 0.0
    for ch in text:
        if ch == "W":
            w = 1.02
        elif ch in "MGOQDHNUB":
            w = 0.90
        elif "A" <= ch <= "Z":
            w = 0.76
        elif ch in "mw":
            w = 0.86
        elif ch in "iljtfI1.,:;|! ":
            w = 0.36
        elif "0" <= ch <= "9" or not ch.isalpha():
            w = 0.64
        else:
            w = 0.62
        total += w * scale
    return total


def _truncate_to_px(text: str, max_px: float, font_size: float, *, bold: bool = False) -> str:
    if max_px <= 0.0 or not text:
        return ""
    if _estimate_text_px(text, font_size, bold=bold) <= max_px:
        return text
    ell = "..."
    ell_px = _estimate_text_px(ell, font_size, bold=bold)
    if ell_px > max_px:
        return ""
    best = ell
    for end in range(1, len(text)):
        prefix = text[:end].rstrip()
        cand = (prefix + ell) if prefix else ell
        if _estimate_text_px(cand, font_size, bold=bold) <= max_px:
            best = cand
        else:
            break
    return best


def render_compat_svg(coverage: dict[str, Any], theme: str) -> str:
    """Deterministically render a GitHub dark/light Compatibility Scorecard SVG from compat_coverage.json."""
    if theme not in COMPAT_THEMES:
        raise ValueError(f"Unknown theme: {theme}")
    c = COMPAT_THEMES[theme]
    m = coverage["metrics"]
    sc = coverage["status_counts"]
    vfc = m["verified_feature_coverage"]
    ccc = m["core_crud_coverage"]
    drv = m["driver_compatibility"]
    erc = m["explicit_rejection_coverage"]
    ov = drv["overall"]
    drivers = list(drv["drivers"].values())
    categories = coverage["categories"]

    font = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
    n_drv = len(drivers)
    cols = min(n_drv, 3) if n_drv > 0 else 1
    num_rows = (n_drv + cols - 1) // cols if n_drv > 0 else 0
    card_h = 58
    row_gap = 10
    col_gap = 10.0
    top_panel_h = 38 + num_rows * card_h + max(0, num_rows - 1) * row_gap
    bot_panel_y = 60 + top_panel_h + 10

    n_cats = len(categories)
    cat_start_y = bot_panel_y + 56
    panel_end_y = cat_start_y + 4 + n_cats * 22
    bottom_panel_h = panel_end_y - bot_panel_y
    footer_y = panel_end_y + 18
    svg_h = footer_y + 13

    bloodb_ver = str(coverage["bloodb_version"]).strip()
    mongo_ver = str(coverage["target_mongodb_version"]).strip()
    verified_date = str(coverage["last_verified_date"]).strip()
    total_features = int(coverage["total_catalog_features"])

    subtitle = (
        f"BlooDB v{bloodb_ver} vs real mongod {mongo_ver} · "
        f"Verified {verified_date} · {total_features} catalog features"
    )

    ov_match = int(ov["match"])
    ov_total = int(ov["total"])
    ov_pct_str = _fmt_pct1(ov_match, ov_total)
    silent = int(ov["silent_ignore_violations"])
    ccc_num = int(ccc["numerator"])
    ccc_den = int(ccc["denominator"])
    ccc_pct_str = _fmt_pct1(ccc_num, ccc_den)
    top_right = (
        f"Overall: {ov_match}/{ov_total} ({ov_pct_str}) · "
        f"{silent} silent ignores · Core CRUD {ccc_pct_str} ({ccc_num}/{ccc_den})"
    )

    vfc_num = int(vfc["numerator"])
    vfc_den = int(vfc["denominator"])
    vfc_pct_str = _fmt_pct1(vfc_num, vfc_den)
    vfc_inc = int(vfc["including_partial_numerator"])
    vfc_inc_pct_str = _fmt_pct1(vfc_inc, vfc_den)
    erc_num = int(erc["numerator"])
    erc_den = int(erc["denominator"])
    bot_right = (
        f"Verified {vfc_num}/{vfc_den} ({vfc_pct_str}) · "
        f"Incl. partial {vfc_inc}/{vfc_den} ({vfc_inc_pct_str}) · "
        f"Rejections {erc_num}/{erc_den}"
    )

    bar_x = 252
    bar_w = 370
    bar_h = 12
    value_x = 634

    chart_title = "BlooDB MongoDB Wire Compatibility Scorecard"
    chart_desc = (
        f"BlooDB v{bloodb_ver} vs real mongod {mongo_ver} (verified {verified_date}). "
        f"Live driver differential tests: {ov_match}/{ov_total} ({ov_pct_str}) matched with {silent} silent ignores; "
        f"Core CRUD {ccc_num}/{ccc_den} ({ccc_pct_str}). "
        f"Catalog coverage across {total_features} features: "
        f"{int(sc['supported_verified'])} verified ({vfc_pct_str}), "
        f"{int(sc['supported_partial'])} partial ({vfc_inc}/{vfc_den} = {vfc_inc_pct_str} incl. partial), "
        f"{int(sc['supported_http_only'])} HTTP-only, "
        f"{int(sc['fail_closed_unsupported'])} fail-closed ({erc_num}/{erc_den} rejections verified), "
        f"{int(sc['unverified'])} unverified, "
        f"{int(sc['not_implemented'])} not implemented."
    )

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 840 {svg_h}" width="840" height="{svg_h}" role="img" aria-labelledby="compat-scorecard-title compat-scorecard-desc">',
        f'  <title id="compat-scorecard-title">{_svg_esc(chart_title)}</title>',
        f'  <desc id="compat-scorecard-desc">{_svg_esc(chart_desc)}</desc>',
        "  <defs>",
    ]
    for idx in range(n_cats):
        row_y = cat_start_y + idx * 22
        parts.append(
            f'    <clipPath id="compat-bar-{idx}"><rect x="{bar_x}" y="{row_y}" width="{bar_w}" height="{bar_h}" rx="3"/></clipPath>'
        )
    parts.extend([
        "  </defs>",
        f'  <rect x="0.5" y="0.5" width="839" height="{svg_h - 1}" rx="12" fill="{c["bg"]}" stroke="{c["border"]}"/>',
        f'  <g font-family="{font}">',
        f'    <text x="24" y="28" font-size="16" font-weight="700" fill="{c["ink"]}">MongoDB Wire Compatibility Scorecard</text>',
        f'    <text x="24" y="47" font-size="11.5" fill="{c["muted"]}">{_svg_esc(subtitle)}</text>',
        # Top Panel: Live Driver Differential Tests
        f'    <rect x="20" y="60" width="800" height="{top_panel_h}" rx="8" fill="{c["panel"]}"/>',
        f'    <text x="34" y="77" font-size="11.5" font-weight="700" fill="{c["ink"]}">Live Driver Differential Tests</text>',
        f'    <text x="806" y="77" text-anchor="end" font-size="10.5" fill="{c["muted"]}">{_svg_esc(top_right)}</text>',
    ])

    if n_drv > 0:
        inner_left = 34.0
        inner_right = 806.0
        avail_w = inner_right - inner_left
        card_w = (avail_w - col_gap * (cols - 1)) / cols
        for i, sd in enumerate(drivers):
            row = i // cols
            col = i % cols
            cx = inner_left + col * (card_w + col_gap)
            cw = (inner_right - cx) if col == cols - 1 else card_w
            cy = 86 + row * (card_h + row_gap)
            pad = 12.0 if cw >= 120 else 8.0

            d_name = str(sd["driver_name"]).replace("`", "").strip()
            d_ver = str(sd["driver_version"]).strip()
            d_label = f"{d_name} {d_ver}".strip()
            d_match = int(sd["match"])
            d_total = int(sd["total"])
            d_diffs = int(sd["diffs"])
            score_str = f"{d_match}/{d_total}"

            score_px = _estimate_text_px(score_str, 11.0, bold=True)
            max_lbl_px = cw - 2 * pad - score_px - 10.0
            d_label = _truncate_to_px(d_label, max_lbl_px, 11.0, bold=True)

            score_fill = c["muted"] if d_total == 0 else (c["verified_text"] if d_diffs == 0 else c["diff_red"])
            parts.append(
                f'    <rect x="{cx:.1f}" y="{cy}" width="{cw:.1f}" height="{card_h}" rx="6" fill="{c["card"]}" stroke="{c["border"]}"/>'
            )
            parts.append(
                f'    <text x="{cx + pad:.1f}" y="{cy + 17}" font-size="11" font-weight="600" fill="{c["ink"]}">{_svg_esc(d_label)}</text>'
            )
            parts.append(
                f'    <text x="{cx + cw - pad:.1f}" y="{cy + 17}" text-anchor="end" font-size="11" font-weight="700" fill="{score_fill}">{_svg_esc(score_str)}</text>'
            )

            bar_inner_x = cx + pad
            bar_inner_w = max(8.0, cw - 2 * pad)
            parts.append(
                f'    <rect x="{bar_inner_x:.1f}" y="{cy + 26}" width="{bar_inner_w:.1f}" height="8" rx="4" fill="{c["track"]}"/>'
            )
            if d_total > 0 and d_match > 0:
                frac = min(max(d_match / d_total, 0.0), 1.0)
                fill_w = min(bar_inner_w, max(4.0, round(bar_inner_w * frac, 1)))
                fill_col = c["verified"] if d_diffs == 0 else (c["fail_closed"] if d_match * 2 >= d_total else c["diff_red"])
                parts.append(
                    f'    <rect x="{bar_inner_x:.1f}" y="{cy + 26}" width="{fill_w:.1f}" height="8" rx="4" fill="{fill_col}"/>'
                )

            bk = sd["by_kind"]
            p_m = int(bk["parity"]["matched"])
            e_m = int(bk["error_parity"]["matched"])
            u_m = int(bk["unsupported_must_error"]["matched"])
            u_t = int(bk["unsupported_must_error"]["total"])
            if d_diffs > 0:
                kind_txt = (
                    f"{p_m} parity · {e_m} err · {u_m} fail-closed · {d_diffs} diffs"
                    if u_t > 0
                    else f"{p_m} parity · {e_m} err · {d_diffs} diffs"
                )
            else:
                kind_txt = (
                    f"{p_m} parity · {e_m} err · {u_m} fail-closed"
                    if u_t > 0
                    else f"{p_m} parity · {e_m} err"
                )
            kind_txt = _truncate_to_px(kind_txt, cw - 2 * pad, 9.5)
            parts.append(
                f'    <text x="{cx + pad:.1f}" y="{cy + 49}" font-size="9.5" fill="{c["muted"]}">{_svg_esc(kind_txt)}</text>'
            )

    # Bottom Panel: Catalog Coverage by Category
    parts.extend([
        f'    <rect x="20" y="{bot_panel_y}" width="800" height="{bottom_panel_h}" rx="8" fill="{c["panel"]}"/>',
        f'    <text x="34" y="{bot_panel_y + 18}" font-size="11.5" font-weight="700" fill="{c["ink"]}">{_svg_esc(f"Catalog Coverage by Category ({total_features} features)")}</text>',
        f'    <text x="806" y="{bot_panel_y + 18}" text-anchor="end" font-size="10" fill="{c["muted"]}">{_svg_esc(bot_right)}</text>',
    ])

    legend_items = (
        (34, c["verified"], f"Verified ({int(sc['supported_verified'])})", True),
        (148, c["partial"], f"Partial ({int(sc['supported_partial'])})", False),
        (250, c["http_only"], f"HTTP-only ({int(sc['supported_http_only'])})", False),
        (366, c["fail_closed"], f"Fail-Closed ({int(sc['fail_closed_unsupported'])})", False),
        (496, c["unverified"], f"Unverified ({int(sc['unverified'])})", False),
        (622, c["not_impl"], f"Not Impl ({int(sc['not_implemented'])})", False),
    )
    for lx, lcol, ltxt, is_bold in legend_items:
        parts.append(f'    <rect x="{lx}" y="{bot_panel_y + 29}" width="10" height="10" rx="2" fill="{lcol}"/>')
        fw = ' font-weight="600"' if is_bold else ""
        tcol = c["ink"] if is_bold else c["muted"]
        parts.append(f'    <text x="{lx + 15}" y="{bot_panel_y + 38}" font-size="10"{fw} fill="{tcol}">{_svg_esc(ltxt)}</text>')

    parts.append(f'    <line x1="34" y1="{bot_panel_y + 47}" x2="806" y2="{bot_panel_y + 47}" stroke="{c["divider"]}" stroke-width="1"/>')

    max_cat_px = float(bar_x - 34 - 14)
    for idx, cat in enumerate(categories):
        row_y = cat_start_y + idx * 22
        text_y = row_y + 10
        cid = str(cat["id"])
        raw_title = _md_line(cat["title"])
        cat_label = _SVG_CATEGORY_SHORT_TITLES.get(cid) or _truncate_to_px(raw_title, max_cat_px, 10.5)
        counts = cat["counts"]
        cat_total = int(counts["total"])
        n_ver = int(counts["supported_verified"])
        n_part = int(counts["supported_partial"])
        n_http = int(counts["supported_http_only"])
        n_fail = int(counts["fail_closed_unsupported"])

        parts.append(
            f'    <text x="34" y="{text_y}" font-size="10.5" fill="{c["ink"]}">{_svg_esc(cat_label)}</text>'
        )
        parts.append(
            f'    <rect x="{bar_x}" y="{row_y}" width="{bar_w}" height="{bar_h}" rx="3" fill="{c["track"]}"/>'
        )
        if cat_total > 0:
            nonzero_segs = [
                (st_key, col_key, int(counts[st_key]))
                for st_key, col_key in _SVG_STATUS_SEGMENTS
                if int(counts[st_key]) > 0
            ]
            if nonzero_segs:
                raw_widths = [bar_w * (cnt / cat_total) for _, _, cnt in nonzero_segs]
                min_seg = min(2.0, bar_w / len(nonzero_segs))
                deficit = sum(min_seg - w for w in raw_widths if w < min_seg)
                excess_list = [max(0.0, w - min_seg) for w in raw_widths]
                total_excess = sum(excess_list)
                adj_widths: list[float] = []
                for w, ex in zip(raw_widths, excess_list):
                    if w < min_seg:
                        adj_widths.append(min_seg)
                    elif total_excess > 0.0 and deficit > 0.0:
                        adj_widths.append(w - deficit * (ex / total_excess))
                    else:
                        adj_widths.append(w)

                bar_w_cents = int(round(bar_w * 100))
                widths_cents = [int(round(w * 100)) for w in adj_widths]
                diff_cents = bar_w_cents - sum(widths_cents)
                if diff_cents != 0:
                    max_idx = max(range(len(adj_widths)), key=lambda idx_w: adj_widths[idx_w])
                    widths_cents[max_idx] += diff_cents

                parts.append(f'    <g clip-path="url(#compat-bar-{idx})">')
                cur_x = float(bar_x)
                end_x = float(bar_x + bar_w)
                sep_xs: list[float] = []
                for seg_i, (_, col_key, _) in enumerate(nonzero_segs):
                    if seg_i > 0:
                        sep_xs.append(cur_x)
                    if seg_i == len(nonzero_segs) - 1:
                        seg_w = max(0.0, end_x - cur_x)
                    else:
                        seg_w = min(max(0.0, end_x - cur_x), widths_cents[seg_i] / 100.0)
                    parts.append(
                        f'      <rect x="{cur_x:.2f}" y="{row_y}" width="{seg_w:.2f}" height="{bar_h}" fill="{c[col_key]}"/>'
                    )
                    cur_x += seg_w
                parts.append("    </g>")
                for sx in sep_xs:
                    parts.append(
                        f'    <line x1="{sx:.2f}" y1="{row_y}" x2="{sx:.2f}" y2="{row_y + bar_h}" stroke="{c["panel"]}" stroke-width="1.5"/>'
                    )

        if cat_total == 0:
            parts.append(f'    <text x="{value_x}" y="{text_y}" font-size="10" fill="{c["muted"]}">0/0</text>')
        elif n_ver == 0 and n_part == 0 and n_fail > 0:
            fw = ' font-weight="700"' if n_fail == cat_total else ' font-weight="600"'
            parts.append(
                f'    <text x="{value_x}" y="{text_y}" font-size="10"{fw} fill="{c["fail_closed_text"]}">{_svg_esc(f"{n_fail}/{cat_total} fail-closed")}</text>'
            )
        elif n_part > 0:
            frac_txt = f"{n_ver}/{cat_total}"
            rest_txt = f" verified (+{n_part} partial)"
            if n_ver > 0:
                parts.append(
                    f'    <text x="{value_x}" y="{text_y}" font-size="10" fill="{c["muted"]}">'
                    f'<tspan font-weight="700" fill="{c["ink"]}">{_svg_esc(frac_txt)}</tspan>{_svg_esc(rest_txt)}</text>'
                )
            else:
                parts.append(
                    f'    <text x="{value_x}" y="{text_y}" font-size="10" fill="{c["muted"]}">{_svg_esc(frac_txt + rest_txt)}</text>'
                )
        elif n_ver == 0 and n_http > 0:
            parts.append(
                f'    <text x="{value_x}" y="{text_y}" font-size="10" fill="{c["muted"]}">{_svg_esc(f"{n_http}/{cat_total} HTTP-only")}</text>'
            )
        else:
            frac_txt = f"{n_ver}/{cat_total}"
            if n_ver > 0:
                parts.append(
                    f'    <text x="{value_x}" y="{text_y}" font-size="10" fill="{c["muted"]}">'
                    f'<tspan font-weight="700" fill="{c["ink"]}">{_svg_esc(frac_txt)}</tspan> verified</text>'
                )
            else:
                parts.append(
                    f'    <text x="{value_x}" y="{text_y}" font-size="10" fill="{c["muted"]}">{_svg_esc(frac_txt + " verified")}</text>'
                )

    footer = (
        f"Differential tests run vs real mongod {mongo_ver} · "
        "Source: benchmarks/results/compat_coverage.json"
    )
    parts.extend([
        f'    <text x="24" y="{footer_y}" font-size="10" fill="{c["muted"]}">{_svg_esc(footer)}</text>',
        "  </g>",
        "</svg>",
    ])
    return "\n".join(parts) + "\n"


def render_readme_section(coverage: dict[str, Any], *, svg_prefix: str | None = None) -> str:
    """Deterministically render the README.md scorecard block between markers."""
    m = coverage["metrics"]
    vfc = m["verified_feature_coverage"]
    ccc = m["core_crud_coverage"]
    drv = m["driver_compatibility"]
    erc = m["explicit_rejection_coverage"]
    siv = m["silent_ignore_violations"]

    prefix = "assets/svg" if svg_prefix is None else svg_prefix
    dark_svg_ref = _svg_ref_path(prefix, SVG_COMPAT_FILENAMES["dark"])
    light_svg_ref = _svg_ref_path(prefix, SVG_COMPAT_FILENAMES["light"])

    lines: list[str] = [
        README_BEGIN,
        f"## MongoDB Compatibility Scorecard (vs Real {_md_code('mongod ' + _md_line(coverage['target_mongodb_version']))})",
        "",
        '<p align="center">',
        '  <picture>',
        f'    <source media="(prefers-color-scheme: dark)" srcset="{_svg_esc(dark_svg_ref)}">',
        f'    <source media="(prefers-color-scheme: light)" srcset="{_svg_esc(light_svg_ref)}">',
        f'    <img alt="{_svg_esc(_compat_scorecard_img_alt(coverage))}" src="{_svg_esc(light_svg_ref)}" width="840">',
        '  </picture>',
        "</p>",
        "",
        f"Verified via `scripts/mongo_compat/run_compat.py --target both --strict --update-scorecard` on {_md_code(_md_line(coverage['last_verified_date']))} ({_md_code(_md_line(coverage['total_catalog_features']))} cataloged features in [`scripts/mongo_compat/compat_catalog.json`](scripts/mongo_compat/compat_catalog.json); full report in [`docs/compatibility.md`](docs/compatibility.md) and [`benchmarks/results/compat_coverage.json`](benchmarks/results/compat_coverage.json)):",
        "",
        "| Metric | Value | Breakdown |",
        "| :--- | ---: | :--- |",
        f"| **MongoDB Compatibility Catalog Coverage (Verified)** | **{vfc['percent']:.2f}%** | `{vfc['numerator']}/{vfc['denominator']}` strict (`{vfc['including_partial_numerator']}/{vfc['denominator']}` = `{vfc['including_partial_percent']:.2f}%` incl. partial) |",
        f"| **Core CRUD Coverage (Verified)** | **{ccc['percent']:.2f}%** | `{ccc['numerator']}/{ccc['denominator']}` strict (`{ccc['including_partial_numerator']}/{ccc['denominator']}` = `{ccc['including_partial_percent']:.2f}%` incl. partial) |",
        f"| **Driver Compatibility (Live vs `mongod`)** | **{drv['overall']['pass_rate_percent']:.2f}%** | `{drv['overall']['match']}/{drv['overall']['total']}` cases (`{drv['overall']['diffs']}` diffs) |",
        f"| **Explicit Rejection Coverage** | **{erc['percent']:.2f}%** | `{erc['numerator']}/{erc['denominator']}` Wire-unsupported catalog features live-verified |",
        f"| **Silent-Ignore Violations** | **{siv['value']}** | Required `{siv['required']}` |",
        "",
        "| Suite | Driver | Version | Cases | Match | `parity` | `error_parity` | `unsupported_must_error` | Silent Ignores |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for sname, sd in drv["drivers"].items():
        bk = sd["by_kind"]
        lines.append(
            f"| {_md_code(_md_esc(sname))} | {_md_esc(sd['driver_name'])} | {_md_code(_md_esc(sd['driver_version']))} | {sd['total']} | **{sd['match']}** | "
            f"{bk['parity']['matched']}/{bk['parity']['total']} | "
            f"{bk['error_parity']['matched']}/{bk['error_parity']['total']} | "
            f"{bk['unsupported_must_error']['matched']}/{bk['unsupported_must_error']['total']} | "
            f"{sd['silent_ignore_violations']} |"
        )
    ov = drv["overall"]
    obk = ov["by_kind"]
    lines.append(
        f"| **Total** | | | **{ov['total']}** | **{ov['match']}** | "
        f"**{obk['parity']['matched']}/{obk['parity']['total']}** | "
        f"**{obk['error_parity']['matched']}/{obk['error_parity']['total']}** | "
        f"**{obk['unsupported_must_error']['matched']}/{obk['unsupported_must_error']['total']}** | "
        f"**{ov['silent_ignore_violations']}** |"
    )

    sc = coverage["status_counts"]
    total_f = coverage["total_catalog_features"]
    cats = coverage["categories"]
    lines.extend([
        "",
        "<details>",
        f"<summary>Catalog Status &amp; Category Breakdown ({len(VALID_STATUSES)} states, {len(cats)} categories — {total_f} features)</summary>",
        "",
        "#### 6-State Status Breakdown",
        "",
        "| Status | Count | Share |",
        "| :--- | ---: | ---: |",
    ])
    for st in VALID_STATUSES:
        cnt = sc[st]
        lines.append(f"| {_md_code(_md_esc(st))} | {cnt} | {_pct(cnt, total_f):.2f}% |")
    lines.extend([
        "",
        "#### Category Coverage Breakdown",
        "",
        "| Category | Verified | Partial | HTTP-only | Fail-Closed | Unverified | Not Impl | Total |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for cat in cats:
        cc_cnt = cat["counts"]
        lines.append(
            f"| {_md_esc(cat['title'])} ({_md_code(_md_esc(cat['id']))}) | {cc_cnt['supported_verified']} | "
            f"{cc_cnt['supported_partial']} | {cc_cnt['supported_http_only']} | "
            f"{cc_cnt['fail_closed_unsupported']} | {cc_cnt['unverified']} | "
            f"{cc_cnt['not_implemented']} | **{cc_cnt['total']}** |"
        )
    lines.extend([
        "",
        "</details>",
    ])
    lines.extend([
        "",
        "### Verified Fail-Closed Wire Rejections",
        "",
        "BlooDB refuses unsupported Wire commands and options with explicit MongoDB error codes instead of silently ignoring them:",
        "",
        "| Unsupported Wire Feature | Status | Fail-Closed Error | Details |",
        "| :--- | :--- | :--- | :--- |",
    ])
    for feat in coverage["features"]:
        w_err = feat.get("wire_rejection_error")
        if not (feat.get("wire_rejection_verified") and w_err):
            continue
        detail_parts = []
        if feat.get("http_alternative"):
            detail_parts.append(f"Alternative: {feat['http_alternative']}")
        if feat.get("notes"):
            detail_parts.append(feat["notes"])
        if feat.get("evidence_cases"):
            detail_parts.append(f"{len(feat['evidence_cases'])} live compat case(s)")
        detail_str = _md_esc("; ".join(detail_parts)) if detail_parts else "—"
        lines.append(
            f"| {_md_esc(feat['name'])} | {_md_code(_md_esc(feat['status']))} | {_md_code(_md_esc(w_err['code']))} ({_md_code(_md_esc(w_err['codeName']))}) | {detail_str} |"
        )
    lines.append("")
    lines.append(
        "> *Additional fail-closed Wire gates verified in `scripts/e2e_review_suite.py` and Blood unit tests:* auth-enabled Wire commands (`13` `UNAUTHORIZED`) and malformed `$db` / `<db>.<col>` namespaces (`73` `InvalidNamespace`)."
    )
    lines.append(README_END)
    return "\n".join(lines)


def update_readme_text(
    readme_text: str,
    coverage: dict[str, Any],
    *,
    svg_prefix: str | None = None,
) -> str:
    """Replace the marked scorecard block inside README.md text."""
    b_idx = readme_text.find(README_BEGIN)
    e_idx = readme_text.find(README_END)
    if b_idx == -1 or e_idx == -1:
        raise CoverageValidationError(
            f"README.md missing scorecard markers ({README_BEGIN} / {README_END})"
        )
    if readme_text.find(README_BEGIN, b_idx + len(README_BEGIN)) != -1:
        raise CoverageValidationError("README.md contains duplicate BEGIN scorecard marker")
    if readme_text.find(README_END, e_idx + len(README_END)) != -1:
        raise CoverageValidationError("README.md contains duplicate END scorecard marker")
    if e_idx < b_idx:
        raise CoverageValidationError("README.md END scorecard marker appears before BEGIN")
    section = render_readme_section(coverage, svg_prefix=svg_prefix)
    return readme_text[:b_idx] + section + readme_text[e_idx + len(README_END) :]


def _verify_driver_compat_and_versions(
    coverage: dict[str, Any],
    suite_cases: dict[str, dict[str, str]],
) -> dict[str, Any]:
    metrics = coverage.get("metrics")
    if not isinstance(metrics, dict):
        raise CoverageValidationError("Missing metrics in compat_coverage.json")
    drv = metrics.get("driver_compatibility")
    if not isinstance(drv, dict) or set(drv.keys()) != {"overall", "drivers"}:
        raise CoverageValidationError("driver_compatibility must have exact keys {'overall', 'drivers'}")
    if not isinstance(drv.get("overall"), dict) or not isinstance(drv.get("drivers"), dict):
        raise CoverageValidationError("Missing metrics.driver_compatibility overall/drivers objects")

    expected_suites = set(suite_cases.keys())
    drv_versions = coverage.get("driver_versions")
    if not isinstance(drv_versions, dict) or set(drv_versions.keys()) != expected_suites:
        raise CoverageValidationError("driver_versions keys do not match suites")
    for s, ver in drv_versions.items():
        if not isinstance(ver, str) or not ver.strip() or ver.strip().lower() == "unknown":
            raise CoverageValidationError(f"driver_versions[{s!r}] must be a known non-empty string")

    drivers = drv["drivers"]
    if set(drivers.keys()) != expected_suites:
        raise CoverageValidationError(
            f"driver_compatibility.drivers keys {sorted(drivers.keys())} != {sorted(expected_suites)}"
        )

    expected_ov_by_kind = {k: {"matched": 0, "total": 0} for k in CASE_KINDS}
    expected_drivers: dict[str, Any] = {}
    ov_total = 0

    for s, cids_map in suite_cases.items():
        sd = drivers[s]
        if not isinstance(sd, dict):
            raise CoverageValidationError(f"Driver {s!r} entry must be an object")
        if set(sd.keys()) != DRIVER_ENTRY_KEYS:
            raise CoverageValidationError(
                f"Driver {s!r} entry has invalid keys {sorted(sd.keys())}"
            )
        for req_int_k in ("total", "match", "diffs", "silent_ignore_violations"):
            if not _is_exact_int(sd.get(req_int_k)):
                raise CoverageValidationError(f"Driver {s!r} {req_int_k!r} must be exact int")
        if not _is_exact_number(sd.get("pass_rate_percent")):
            raise CoverageValidationError(f"Driver {s!r} pass_rate_percent must be a number")

        n_cases = len(cids_map)
        if sd.get("suite") != s or sd.get("driver_name") != DRIVER_DISPLAY_NAMES[s]:
            raise CoverageValidationError(f"Driver {s!r} metadata mismatch")
        sver = sd.get("driver_version")
        if not isinstance(sver, str) or not sver.strip() or sver.strip().lower() == "unknown":
            raise CoverageValidationError(f"Driver {s!r} driver_version must be a known non-empty string")
        if sver != drv_versions[s]:
            raise CoverageValidationError(f"Driver {s!r} driver_version != top-level driver_versions")
        if sd["total"] != n_cases or sd["match"] != n_cases or sd["diffs"] != 0 or sd["silent_ignore_violations"] != 0:
            raise CoverageValidationError(f"Driver {s!r} counts mismatch suite ({n_cases} cases)")
        if not _strict_equal(sd["pass_rate_percent"], _pct(n_cases, n_cases)):
            raise CoverageValidationError(f"Driver {s!r} pass_rate_percent mismatch")

        bk_raw = sd.get("by_kind")
        if not isinstance(bk_raw, dict) or set(bk_raw.keys()) != set(CASE_KINDS):
            raise CoverageValidationError(f"Driver {s!r} by_kind must have exact keys {list(CASE_KINDS)}")
        for k in CASE_KINDS:
            if not isinstance(bk_raw[k], dict) or set(bk_raw[k].keys()) != BY_KIND_ENTRY_KEYS:
                raise CoverageValidationError(f"Driver {s!r} by_kind[{k!r}] must have exact keys {{'matched', 'total'}}")
        expected_bk = {
            k: {
                "matched": sum(1 for kv in cids_map.values() if kv == k),
                "total": sum(1 for kv in cids_map.values() if kv == k),
            }
            for k in CASE_KINDS
        }
        if not _strict_equal(bk_raw, expected_bk):
            raise CoverageValidationError(f"Driver {s!r} by_kind drifted from suite file kinds")

        expected_drivers[s] = {
            "suite": s,
            "driver_name": DRIVER_DISPLAY_NAMES[s],
            "driver_version": drv_versions[s],
            "total": n_cases,
            "match": n_cases,
            "diffs": 0,
            "pass_rate_percent": _pct(n_cases, n_cases),
            "silent_ignore_violations": 0,
            "by_kind": expected_bk,
        }

        ov_total += n_cases
        for k in CASE_KINDS:
            expected_ov_by_kind[k]["matched"] += expected_bk[k]["matched"]
            expected_ov_by_kind[k]["total"] += expected_bk[k]["total"]

    if set(drv["overall"].keys()) != DRIVER_OVERALL_KEYS:
        raise CoverageValidationError(
            f"driver_compatibility.overall has invalid keys {sorted(drv['overall'].keys())}"
        )
    ov_bk = drv["overall"].get("by_kind")
    if not isinstance(ov_bk, dict) or set(ov_bk.keys()) != set(CASE_KINDS):
        raise CoverageValidationError("driver_compatibility.overall.by_kind invalid")
    for k in CASE_KINDS:
        if not isinstance(ov_bk[k], dict) or set(ov_bk[k].keys()) != BY_KIND_ENTRY_KEYS:
            raise CoverageValidationError(f"driver_compatibility.overall.by_kind[{k!r}] invalid")

    expected_ov = {
        "total": ov_total,
        "match": ov_total,
        "diffs": 0,
        "pass_rate_percent": _pct(ov_total, ov_total),
        "silent_ignore_violations": 0,
        "by_kind": expected_ov_by_kind,
    }
    if not _strict_equal(drv["overall"], expected_ov):
        raise CoverageValidationError("driver_compatibility.overall drifted from recomputed suite totals")
    return {"overall": expected_ov, "drivers": expected_drivers}


def verify_freshness(
    repo_root: Path,
    *,
    catalog_path: Path | None = None,
    coverage_path: Path | None = None,
    docs_path: Path | None = None,
    readme_path: Path | None = None,
    svg_dir: Path | None = None,
    require_current_version: bool = False,
) -> dict[str, Any]:
    """Run full offline CI freshness & anti-inflation check across catalog, coverage JSON, suites, SVGs, and docs."""
    cat_p = catalog_path or (repo_root / DEFAULT_CATALOG_REL)
    cov_p = coverage_path or (repo_root / DEFAULT_COVERAGE_REL)
    doc_p = docs_path or (repo_root / DEFAULT_DOCS_REL)
    rdm_p = readme_path or (repo_root / DEFAULT_README_REL)
    svg_d = svg_dir or (repo_root / DEFAULT_SVG_DIR_REL)
    svg_paths = {theme: svg_d / fname for theme, fname in SVG_COMPAT_FILENAMES.items()}

    for p in (cat_p, cov_p, doc_p, rdm_p, *svg_paths.values()):
        if not p.is_file():
            raise CoverageValidationError(f"Missing required compatibility artifact: {p}")

    catalog = json.loads(cat_p.read_text(encoding="utf-8"))
    coverage = json.loads(cov_p.read_text(encoding="utf-8"))
    if not isinstance(coverage, dict):
        raise CoverageValidationError("compat_coverage.json must be a JSON object")
    if set(coverage.keys()) != EXPECTED_COVERAGE_KEYS:
        raise CoverageValidationError(
            f"compat_coverage.json top-level keys mismatch: {sorted(coverage.keys())}"
        )

    categories, cat_map = _validate_catalog_structure(catalog)

    if coverage.get("schema_version") != SCHEMA_VERSION:
        raise CoverageValidationError(f"Invalid schema_version: {coverage.get('schema_version')!r}")
    if coverage.get("catalog_name") != CATALOG_NAME:
        raise CoverageValidationError(f"Invalid catalog_name: {coverage.get('catalog_name')!r}")
    pkg_version = read_bloodb_package_version(repo_root)
    cov_version = coverage.get("bloodb_version")
    if not isinstance(cov_version, str) or not _SEMVER_RE.fullmatch(cov_version):
        raise CoverageValidationError(
            f"compat_coverage.json bloodb_version must be valid semver, got {cov_version!r}"
        )
    if require_current_version and cov_version != pkg_version:
        raise CoverageValidationError(
            f"compat_coverage.json bloodb_version={cov_version!r} != package.blood {pkg_version!r}"
        )
    commit_raw = coverage.get("bloodb_commit")
    if commit_raw != _validate_hex_commit(commit_raw):
        raise CoverageValidationError(f"compat_coverage.json bloodb_commit must be lowercase hex, got {commit_raw!r}")
    _validate_iso_date(coverage.get("last_verified_date"))

    for k in ("catalog_version", "catalog_name", "target_mongodb_version", "out_of_scope", "aggregation_rules"):
        if not _strict_equal(coverage.get(k), catalog.get(k)):
            raise CoverageValidationError(f"compat_coverage.json {k!r} drifted from compat_catalog.json")

    cov_cats = coverage.get("categories")
    if not isinstance(cov_cats, list) or not all(isinstance(c, dict) for c in cov_cats):
        raise CoverageValidationError("compat_coverage.json 'categories' must be a list of objects")
    for c in cov_cats:
        if set(c.keys()) != CATEGORY_OUT_KEYS:
            raise CoverageValidationError(
                f"compat_coverage.json category {c.get('id')!r} has invalid keys {sorted(c.keys())}"
            )
        if not isinstance(c.get("counts"), dict) or set(c["counts"].keys()) != CATEGORY_COUNTS_KEYS:
            raise CoverageValidationError(
                f"compat_coverage.json category {c.get('id')!r} counts has invalid keys"
            )

    cov_cat_defs = [
        {"id": c.get("id"), "title": c.get("title"), "description": c.get("description", "")}
        for c in cov_cats
    ]
    cat_defs = [
        {"id": c.get("id"), "title": c.get("title"), "description": c.get("description", "")}
        for c in categories
    ]
    if not _strict_equal(cov_cat_defs, cat_defs):
        raise CoverageValidationError("compat_coverage.json 'categories' drifted from compat_catalog.json")

    cov_features = coverage.get("features")
    if (
        not isinstance(cov_features, list)
        or not _is_exact_int(coverage.get("total_catalog_features"))
        or coverage["total_catalog_features"] != len(cov_features)
    ):
        raise CoverageValidationError("total_catalog_features mismatch with features length")

    cat_features = catalog["features"]
    if len(cat_features) != len(cov_features):
        raise CoverageValidationError(
            f"Feature count mismatch: catalog={len(cat_features)}, coverage={len(cov_features)}"
        )

    seen_cov_fids: set[str] = set()
    sync_fields = ("id", "name", "category", "core_crud", "status", "evidence_cases", "caveats", "http_alternative", "wire_rejection_error", "notes")
    for cf, vf in zip(cat_features, cov_features):
        if not isinstance(vf, dict) or vf.get("id") in seen_cov_fids:
            raise CoverageValidationError(f"Duplicate or invalid feature in compat_coverage.json: {vf!r}")
        vf_keys = set(vf.keys())
        if not REQUIRED_COV_FEATURE_KEYS.issubset(vf_keys) or not vf_keys.issubset(ALLOWED_COV_FEATURE_KEYS):
            raise CoverageValidationError(
                f"Feature {vf.get('id')!r} in compat_coverage.json has invalid keys {sorted(vf_keys)}"
            )
        if type(vf.get("wire_rejection_verified")) is not bool:
            raise CoverageValidationError(
                f"Feature {vf.get('id')!r} wire_rejection_verified must be boolean"
            )
        seen_cov_fids.add(vf["id"])
        for fld in sync_fields:
            if (fld in cf) != (fld in vf) or not _strict_equal(cf.get(fld), vf.get(fld)):
                raise CoverageValidationError(
                    f"Feature {cf.get('id')!r} field {fld!r} in compat_coverage.json drifted from compat_catalog.json"
                )

    suite_cases = extract_suite_cases(repo_root)
    drv = _verify_driver_compat_and_versions(coverage, suite_cases)
    expected_suite_refs = {f"{s}/{cid}" for s, cmap in suite_cases.items() for cid in cmap}

    referenced_cases: set[str] = set()
    for vf in cov_features:
        ev_list = vf.get("evidence")
        if not isinstance(ev_list, list) or not all(isinstance(e, dict) for e in ev_list):
            raise CoverageValidationError(f"Feature {vf['id']!r} evidence must be a list of objects")
        if [f"{e.get('suite')}/{e.get('case_id')}" for e in ev_list] != vf["evidence_cases"]:
            raise CoverageValidationError(
                f"Feature {vf['id']!r} live evidence list mismatches evidence_cases"
            )
        for ev in ev_list:
            s = ev.get("suite")
            cid = ev.get("case_id")
            ref = f"{s}/{cid}"
            if ref not in expected_suite_refs:
                raise CoverageValidationError(
                    f"Feature {vf['id']!r} references unknown suite case {ref!r}"
                )
            if ev.get("kind") != suite_cases[s][cid]:
                raise CoverageValidationError(
                    f"Feature {vf['id']!r} evidence {ref!r} kind={ev.get('kind')!r} != suite kind {suite_cases[s][cid]!r}"
                )
            if ev.get("status") != "match":
                raise CoverageValidationError(
                    f"Feature {vf['id']!r} evidence {ref!r} status={ev.get('status')!r} != 'match'"
                )
            referenced_cases.add(ref)

        recomputed_wrv = _validate_feature_rules(
            vf,
            cat_map=cat_map,
            live_evidence=ev_list,
            overall_silent_ignores=0,
        )
        if not _strict_equal(vf.get("wire_rejection_verified"), recomputed_wrv):
            raise CoverageValidationError(
                f"Feature {vf['id']!r} wire_rejection_verified={vf.get('wire_rejection_verified')!r} != {recomputed_wrv!r}"
            )

    orphans = sorted(expected_suite_refs - referenced_cases)
    if orphans:
        raise CoverageValidationError(f"Unmapped orphan suite cases: {orphans}")

    re_status, re_cats, re_metrics = _compute_aggregates(categories, cov_features, drv)
    if not _strict_equal(coverage.get("status_counts"), re_status):
        raise CoverageValidationError("status_counts drifted from features")
    if sum(re_status.values()) != coverage["total_catalog_features"]:
        raise CoverageValidationError("status_counts sum != total_catalog_features")
    if not _strict_equal(coverage.get("categories"), re_cats):
        raise CoverageValidationError("categories breakdown drifted from features")
    if not _strict_equal(coverage.get("metrics"), re_metrics):
        raise CoverageValidationError("metrics drifted from recomputed values")

    docs_svg_prefix = _rel_svg_prefix(doc_p, svg_d)
    expected_doc = render_compatibility_md(coverage, svg_prefix=docs_svg_prefix)
    actual_doc = doc_p.read_text(encoding="utf-8")
    if actual_doc != expected_doc:
        raise CoverageValidationError(
            f"{doc_p} is out of date; run compat_coverage.py render --write"
        )

    readme_svg_prefix = _rel_svg_prefix(rdm_p, svg_d)
    actual_readme = rdm_p.read_text(encoding="utf-8")
    expected_readme = update_readme_text(actual_readme, coverage, svg_prefix=readme_svg_prefix)
    if actual_readme != expected_readme:
        raise CoverageValidationError(
            f"{rdm_p} scorecard block is out of date; run compat_coverage.py render --write"
        )

    for theme, svg_p in svg_paths.items():
        actual_svg = svg_p.read_text(encoding="utf-8")
        _validate_svg_xml(actual_svg, str(svg_p))
        expected_svg = render_compat_svg(coverage, theme)
        _validate_svg_xml(expected_svg, SVG_COMPAT_FILENAMES[theme])
        if actual_svg != expected_svg:
            raise CoverageValidationError(
                f"{svg_p} is out of date; run compat_coverage.py render --write"
            )

    return coverage


def _validate_coverage_for_render(coverage: Any) -> dict[str, Any]:
    """Validate compat_coverage.json structure and recomputed aggregates before rendering or checking docs."""
    if not isinstance(coverage, dict):
        raise CoverageValidationError("compat_coverage.json must be a JSON object")
    if set(coverage.keys()) != EXPECTED_COVERAGE_KEYS:
        raise CoverageValidationError(
            f"compat_coverage.json top-level keys mismatch: {sorted(coverage.keys())}"
        )
    if coverage.get("schema_version") != SCHEMA_VERSION:
        raise CoverageValidationError(f"Invalid schema_version: {coverage.get('schema_version')!r}")
    if coverage.get("catalog_name") != CATALOG_NAME:
        raise CoverageValidationError(f"Invalid catalog_name: {coverage.get('catalog_name')!r}")
    for req_s in ("catalog_version", "target_mongodb_version", "bloodb_version"):
        if not isinstance(coverage.get(req_s), str) or not coverage[req_s].strip():
            raise CoverageValidationError(f"compat_coverage.json {req_s!r} must be non-empty string")
    commit_raw = coverage.get("bloodb_commit")
    if commit_raw != _validate_hex_commit(commit_raw):
        raise CoverageValidationError(f"compat_coverage.json bloodb_commit must be lowercase hex, got {commit_raw!r}")
    _validate_iso_date(coverage.get("last_verified_date"))
    _validate_aggregation_rules(coverage.get("aggregation_rules"))

    _validate_out_of_scope(coverage.get("out_of_scope"))

    cov_cats = coverage.get("categories")
    if not isinstance(cov_cats, list) or not cov_cats:
        raise CoverageValidationError("compat_coverage.json 'categories' must be a non-empty list")
    cat_map: dict[str, dict[str, Any]] = {}
    cat_defs: list[dict[str, Any]] = []
    for c in cov_cats:
        if not isinstance(c, dict) or set(c.keys()) != CATEGORY_OUT_KEYS:
            raise CoverageValidationError(f"Invalid category object in compat_coverage.json: {c!r}")
        cid = c.get("id")
        title = c.get("title")
        desc = c.get("description")
        if not isinstance(cid, str) or not cid or cid in cat_map:
            raise CoverageValidationError(f"Invalid or duplicate category id: {cid!r}")
        if not isinstance(title, str) or not title.strip():
            raise CoverageValidationError(f"Category {cid!r} missing title")
        if not isinstance(desc, str):
            raise CoverageValidationError(f"Category {cid!r} description must be a string")
        if not isinstance(c.get("counts"), dict) or set(c["counts"].keys()) != CATEGORY_COUNTS_KEYS:
            raise CoverageValidationError(f"Category {cid!r} counts has invalid keys")
        cat_entry = {"id": cid, "title": title, "description": desc}
        cat_map[cid] = cat_entry
        cat_defs.append(cat_entry)

    cov_features = coverage.get("features")
    if (
        not isinstance(cov_features, list)
        or not cov_features
        or not _is_exact_int(coverage.get("total_catalog_features"))
        or coverage["total_catalog_features"] != len(cov_features)
    ):
        raise CoverageValidationError("total_catalog_features mismatch with non-empty features list")

    drv_versions = coverage.get("driver_versions")
    if not isinstance(drv_versions, dict) or not drv_versions:
        raise CoverageValidationError("driver_versions must be a non-empty object")
    for s, ver in drv_versions.items():
        if not isinstance(s, str) or not s.strip():
            raise CoverageValidationError(f"Invalid suite name in driver_versions: {s!r}")
        if not isinstance(ver, str) or not ver.strip() or ver.strip().lower() == "unknown":
            raise CoverageValidationError(f"driver_versions[{s!r}] must be a known non-empty string")

    metrics = coverage.get("metrics")
    if not isinstance(metrics, dict):
        raise CoverageValidationError("metrics must be an object")
    drv = metrics.get("driver_compatibility")
    if not isinstance(drv, dict) or set(drv.keys()) != {"overall", "drivers"}:
        raise CoverageValidationError("driver_compatibility must have exact keys {'overall', 'drivers'}")
    drivers = drv.get("drivers")
    overall = drv.get("overall")
    if not isinstance(drivers, dict) or not isinstance(overall, dict):
        raise CoverageValidationError("driver_compatibility overall/drivers must be objects")
    if set(drivers.keys()) != set(drv_versions.keys()):
        raise CoverageValidationError("driver_compatibility.drivers keys do not match driver_versions")

    re_drivers: dict[str, Any] = {}
    ov_total = 0
    ov_match = 0
    ov_diffs = 0
    ov_silent = 0
    ov_by_kind = {k: {"matched": 0, "total": 0} for k in CASE_KINDS}
    for s, sd in drivers.items():
        if not isinstance(sd, dict) or set(sd.keys()) != DRIVER_ENTRY_KEYS:
            raise CoverageValidationError(f"Driver {s!r} entry invalid")
        if sd.get("suite") != s:
            raise CoverageValidationError(f"Driver {s!r} suite field mismatch")
        if not isinstance(sd.get("driver_name"), str) or not sd["driver_name"].strip():
            raise CoverageValidationError(f"Driver {s!r} missing driver_name")
        if sd.get("driver_version") != drv_versions[s]:
            raise CoverageValidationError(f"Driver {s!r} driver_version != top-level driver_versions")
        for req_int_k in ("total", "match", "diffs", "silent_ignore_violations"):
            if not _is_exact_int(sd.get(req_int_k)) or sd[req_int_k] < 0:
                raise CoverageValidationError(f"Driver {s!r} {req_int_k!r} must be non-negative int")
        if sd["match"] + sd["diffs"] != sd["total"] or sd["silent_ignore_violations"] > sd["diffs"]:
            raise CoverageValidationError(f"Driver {s!r} inconsistent totals/diffs/silent_ignore_violations")
        if not _is_exact_number(sd.get("pass_rate_percent")) or not _strict_equal(
            sd["pass_rate_percent"], _pct(sd["match"], sd["total"])
        ):
            raise CoverageValidationError(f"Driver {s!r} pass_rate_percent mismatch")
        bk = sd.get("by_kind")
        if not isinstance(bk, dict) or set(bk.keys()) != set(CASE_KINDS):
            raise CoverageValidationError(f"Driver {s!r} by_kind keys invalid")
        bk_matched_sum = 0
        bk_total_sum = 0
        re_bk: dict[str, dict[str, int]] = {}
        for k in CASE_KINDS:
            entry = bk.get(k)
            if not isinstance(entry, dict) or set(entry.keys()) != BY_KIND_ENTRY_KEYS:
                raise CoverageValidationError(f"Driver {s!r} by_kind[{k!r}] keys invalid")
            km, kt = entry["matched"], entry["total"]
            if not _is_exact_int(km) or not _is_exact_int(kt) or km < 0 or kt < 0 or km > kt:
                raise CoverageValidationError(f"Driver {s!r} by_kind[{k!r}] invalid counts")
            bk_matched_sum += km
            bk_total_sum += kt
            re_bk[k] = {"matched": km, "total": kt}
            ov_by_kind[k]["matched"] += km
            ov_by_kind[k]["total"] += kt
        if bk_matched_sum != sd["match"] or bk_total_sum != sd["total"]:
            raise CoverageValidationError(f"Driver {s!r} by_kind sums do not match total/match")
        ov_total += sd["total"]
        ov_match += sd["match"]
        ov_diffs += sd["diffs"]
        ov_silent += sd["silent_ignore_violations"]
        re_drivers[s] = {
            "suite": s,
            "driver_name": sd["driver_name"],
            "driver_version": drv_versions[s],
            "total": sd["total"],
            "match": sd["match"],
            "diffs": sd["diffs"],
            "pass_rate_percent": _pct(sd["match"], sd["total"]),
            "silent_ignore_violations": sd["silent_ignore_violations"],
            "by_kind": re_bk,
        }

    if set(overall.keys()) != DRIVER_OVERALL_KEYS:
        raise CoverageValidationError("driver_compatibility.overall keys invalid")
    re_overall = {
        "total": ov_total,
        "match": ov_match,
        "diffs": ov_diffs,
        "pass_rate_percent": _pct(ov_match, ov_total),
        "silent_ignore_violations": ov_silent,
        "by_kind": ov_by_kind,
    }
    if not _strict_equal(overall, re_overall):
        raise CoverageValidationError("driver_compatibility.overall does not match recomputed driver sums")
    if overall["total"] <= 0:
        raise CoverageValidationError("driver_compatibility.overall.total must be > 0")
    re_drv = {"overall": re_overall, "drivers": re_drivers}

    seen_fids: set[str] = set()
    suite_refs: dict[str, set[str]] = {s: set() for s in re_drivers}
    suite_kind_matched_refs: dict[tuple[str, str], set[str]] = {
        (s, k): set() for s in re_drivers for k in CASE_KINDS
    }
    for vf in cov_features:
        if not isinstance(vf, dict):
            raise CoverageValidationError("Each feature in compat_coverage.json must be an object")
        vf_keys = set(vf.keys())
        if not REQUIRED_COV_FEATURE_KEYS.issubset(vf_keys) or not vf_keys.issubset(ALLOWED_COV_FEATURE_KEYS):
            raise CoverageValidationError(
                f"Feature {vf.get('id')!r} in compat_coverage.json has invalid keys {sorted(vf_keys)}"
            )
        fid = vf.get("id")
        if not isinstance(fid, str) or not fid.strip() or fid in seen_fids:
            raise CoverageValidationError(f"Invalid or duplicate feature id: {fid!r}")
        seen_fids.add(fid)
        if type(vf.get("wire_rejection_verified")) is not bool:
            raise CoverageValidationError(f"Feature {fid!r} wire_rejection_verified must be boolean")
        ev_list = vf.get("evidence")
        if not isinstance(ev_list, list) or not all(isinstance(e, dict) for e in ev_list):
            raise CoverageValidationError(f"Feature {fid!r} evidence must be a list of objects")
        if [f"{e.get('suite')}/{e.get('case_id')}" for e in ev_list] != vf.get("evidence_cases"):
            raise CoverageValidationError(f"Feature {fid!r} evidence list mismatches evidence_cases")
        recomputed_wrv = _validate_feature_rules(
            vf,
            cat_map=cat_map,
            live_evidence=ev_list,
            overall_silent_ignores=ov_silent,
        )
        if not _strict_equal(vf.get("wire_rejection_verified"), recomputed_wrv):
            raise CoverageValidationError(
                f"Feature {fid!r} wire_rejection_verified={vf.get('wire_rejection_verified')!r} != {recomputed_wrv!r}"
            )
        for ev in ev_list:
            esuite = ev["suite"]
            ecid = ev["case_id"]
            ekind = ev["kind"]
            if esuite not in re_drivers:
                raise CoverageValidationError(
                    f"Feature {fid!r} evidence references unknown suite {esuite!r}"
                )
            suite_refs[esuite].add(ecid)
            if ev["status"] == "match":
                suite_kind_matched_refs[(esuite, ekind)].add(ecid)

    for s, sd in re_drivers.items():
        if len(suite_refs[s]) > sd["total"]:
            raise CoverageValidationError(
                f"Evidence references {len(suite_refs[s])} unique cases for suite {s!r}, exceeding driver total {sd['total']}"
            )
        for k in CASE_KINDS:
            matched_cnt = len(suite_kind_matched_refs[(s, k)])
            if matched_cnt > sd["by_kind"][k]["matched"]:
                raise CoverageValidationError(
                    f"Evidence references {matched_cnt} unique matched {k!r} cases for suite {s!r}, exceeding by_kind matched {sd['by_kind'][k]['matched']}"
                )

    re_status, re_cats, re_metrics = _compute_aggregates(cat_defs, cov_features, re_drv)
    if not _strict_equal(coverage.get("status_counts"), re_status):
        raise CoverageValidationError("status_counts drifted from recomputed feature counts")
    if sum(re_status.values()) != coverage["total_catalog_features"]:
        raise CoverageValidationError("status_counts sum != total_catalog_features")
    if not _strict_equal(coverage.get("categories"), re_cats):
        raise CoverageValidationError("categories breakdown drifted from recomputed feature counts")
    if not _strict_equal(coverage.get("metrics"), re_metrics):
        raise CoverageValidationError("metrics drifted from recomputed values")
    return coverage


def _publish_files_atomically(entries: list[tuple[Path, str]]) -> None:
    """Validate targets, snapshot prior contents, write via temp+replace, and roll back on any failure."""
    if not entries:
        return
    resolved_seen: set[Path] = set()
    for path, _ in entries:
        if path.exists() and path.is_dir():
            raise CoverageValidationError(f"Target output path is an existing directory: {path}")
        parent = path.parent
        for ancestor in (parent, *parent.parents):
            if ancestor.exists() and not ancestor.is_dir():
                raise CoverageValidationError(
                    f"Cannot create parent directory {parent}: {ancestor} exists and is not a directory"
                )
        res_p = path.resolve()
        if res_p in resolved_seen:
            raise CoverageValidationError(f"Duplicate target path in atomic batch: {path}")
        resolved_seen.add(res_p)

    snapshots: list[tuple[Path, bool, bytes | None, int | None]] = []
    for path, _ in entries:
        if os.path.lexists(path):
            if path.is_dir():
                raise CoverageValidationError(f"Target output path is an existing directory: {path}")
            st = os.stat(path)
            snapshots.append((path, True, path.read_bytes(), st.st_mode & 0o777))
        else:
            snapshots.append((path, False, None, None))

    modified: list[tuple[Path, bool, bytes | None, int | None]] = []
    try:
        for (path, content), snap in zip(entries, snapshots):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=path.parent,
                    prefix=f".{path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as tf:
                    tmp_path = tf.name
                    tf.write(content)
                mode = snap[3] if snap[3] is not None else 0o644
                os.chmod(tmp_path, mode)
                os.replace(tmp_path, path)
                tmp_path = None
                modified.append(snap)
            finally:
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
    except Exception as exc:
        for m_path, existed, old_bytes, old_mode in reversed(modified):
            if existed and old_bytes is not None:
                rb_tmp: str | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="wb",
                        dir=m_path.parent,
                        prefix=f".{m_path.name}.rollback.",
                        suffix=".tmp",
                        delete=False,
                    ) as tf:
                        rb_tmp = tf.name
                        tf.write(old_bytes)
                    if old_mode is not None:
                        os.chmod(rb_tmp, old_mode)
                    os.replace(rb_tmp, m_path)
                    rb_tmp = None
                except OSError:
                    if rb_tmp is not None:
                        try:
                            os.unlink(rb_tmp)
                        except OSError:
                            pass
            else:
                try:
                    m_path.unlink(missing_ok=True)
                except OSError:
                    pass
        raise CoverageValidationError(f"Failed writing compatibility artifacts: {exc}") from exc


def _cmd_build(args: argparse.Namespace) -> int:
    repo_root = args.repo_root.resolve()
    catalog_path = args.catalog if args.catalog.is_absolute() else (repo_root / args.catalog)
    report_path = args.report if args.report.is_absolute() else (repo_root / args.report)
    out_path = args.out if args.out.is_absolute() else (repo_root / args.out)

    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise CoverageValidationError("compat_report must be a JSON object")
    meta = report.get("meta") if report.get("meta") is not None else {}
    if not isinstance(meta, dict):
        raise CoverageValidationError("compat_report.meta must be a JSON object")

    bloodb_version = args.bloodb_version or meta.get("bloodb_version") or read_bloodb_package_version(repo_root)
    bloodb_commit = args.bloodb_commit or meta.get("bloodb_commit")
    if not bloodb_commit:
        raise CoverageValidationError("Missing --bloodb-commit or report meta.bloodb_commit")
    last_verified_date = args.date or meta.get("last_verified_date") or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    coverage = evaluate_catalog(
        catalog,
        report,
        bloodb_version=bloodb_version,
        bloodb_commit=bloodb_commit,
        last_verified_date=last_verified_date,
        strict=not args.no_strict,
    )
    cov_json = json.dumps(coverage, indent=2) + "\n"

    if args.write_docs:
        written = write_rendered_artifacts(
            coverage,
            repo_root=repo_root,
            docs_path=repo_root / DEFAULT_DOCS_REL,
            readme_path=repo_root / DEFAULT_README_REL,
            extra_files=[(out_path, cov_json)],
        )
        print(f"Wrote compatibility coverage artifact: {out_path}")
        print(f"Updated docs & SVGs: {', '.join(str(p) for p in written)}")
    else:
        _publish_files_atomically([(out_path, cov_json)])
        print(f"Wrote compatibility coverage artifact: {out_path}")
    return 0


def write_rendered_artifacts(
    coverage: dict[str, Any],
    *,
    repo_root: Path,
    docs_path: Path,
    readme_path: Path,
    svg_dir: Path | None = None,
    extra_files: list[tuple[Path, str]] | None = None,
) -> list[Path]:
    """Compute, validate, and atomically publish all rendered compatibility outputs (with rollback)."""
    target_svg_dir = svg_dir or (repo_root / DEFAULT_SVG_DIR_REL)
    if not readme_path.is_file():
        raise CoverageValidationError(f"Missing README.md: {readme_path}")

    docs_svg_prefix = _rel_svg_prefix(docs_path, target_svg_dir)
    readme_svg_prefix = _rel_svg_prefix(readme_path, target_svg_dir)
    docs_text = render_compatibility_md(coverage, svg_prefix=docs_svg_prefix)
    readme_text = readme_path.read_text(encoding="utf-8")
    updated_readme = update_readme_text(readme_text, coverage, svg_prefix=readme_svg_prefix)

    svg_outputs: dict[Path, str] = {}
    for theme, fname in SVG_COMPAT_FILENAMES.items():
        svg_text = render_compat_svg(coverage, theme)
        _validate_svg_xml(svg_text, fname)
        svg_outputs[target_svg_dir / fname] = svg_text

    entries: list[tuple[Path, str]] = list(extra_files or []) + [
        (docs_path, docs_text),
        (readme_path, updated_readme),
        *svg_outputs.items(),
    ]
    _publish_files_atomically(entries)

    return [docs_path, readme_path, *svg_outputs.keys()]


def _cmd_render(args: argparse.Namespace) -> int:
    repo_root = args.repo_root.resolve()
    cov_path = args.coverage if args.coverage.is_absolute() else (repo_root / args.coverage)
    docs_path = args.docs if args.docs.is_absolute() else (repo_root / args.docs)
    readme_path = args.readme if args.readme.is_absolute() else (repo_root / args.readme)
    svg_dir = args.svg_dir if args.svg_dir.is_absolute() else (repo_root / args.svg_dir)

    coverage = _validate_coverage_for_render(json.loads(cov_path.read_text(encoding="utf-8")))
    if args.write:
        written = write_rendered_artifacts(
            coverage,
            repo_root=repo_root,
            docs_path=docs_path,
            readme_path=readme_path,
            svg_dir=svg_dir,
        )
        print(f"Updated docs & SVGs: {', '.join(str(p) for p in written)}")
        return 0

    docs_svg_prefix = _rel_svg_prefix(docs_path, svg_dir)
    expected_doc = render_compatibility_md(coverage, svg_prefix=docs_svg_prefix)
    if not docs_path.is_file() or docs_path.read_text(encoding="utf-8") != expected_doc:
        raise CoverageValidationError(f"{docs_path} does not match rendered output")
    if not readme_path.is_file():
        raise CoverageValidationError(f"Missing README.md: {readme_path}")
    readme_svg_prefix = _rel_svg_prefix(readme_path, svg_dir)
    actual_readme = readme_path.read_text(encoding="utf-8")
    if actual_readme != update_readme_text(actual_readme, coverage, svg_prefix=readme_svg_prefix):
        raise CoverageValidationError(f"{readme_path} scorecard block does not match rendered output")
    for theme, fname in SVG_COMPAT_FILENAMES.items():
        svg_p = svg_dir / fname
        if not svg_p.is_file():
            raise CoverageValidationError(f"Missing compatibility SVG: {svg_p}")
        actual_svg = svg_p.read_text(encoding="utf-8")
        _validate_svg_xml(actual_svg, str(svg_p))
        expected_svg = render_compat_svg(coverage, theme)
        _validate_svg_xml(expected_svg, fname)
        if actual_svg != expected_svg:
            raise CoverageValidationError(f"{svg_p} does not match rendered output")
    print("Rendered docs and compatibility SVGs match compat_coverage.json.")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    repo_root = args.repo_root.resolve()
    catalog_path = args.catalog if args.catalog.is_absolute() else (repo_root / args.catalog)
    cov_path = args.coverage if args.coverage.is_absolute() else (repo_root / args.coverage)
    docs_path = args.docs if args.docs.is_absolute() else (repo_root / args.docs)
    readme_path = args.readme if args.readme.is_absolute() else (repo_root / args.readme)
    svg_dir = args.svg_dir if args.svg_dir.is_absolute() else (repo_root / args.svg_dir)

    cov = verify_freshness(
        repo_root,
        catalog_path=catalog_path,
        coverage_path=cov_path,
        docs_path=docs_path,
        readme_path=readme_path,
        svg_dir=svg_dir,
        require_current_version=bool(args.strict_provenance),
    )
    pkg_version = read_bloodb_package_version(repo_root)
    m = cov["metrics"]
    print(
        "OK: MongoDB compatibility catalog & scorecard verified "
        f"(measured BlooDB v{cov['bloodb_version']}, {cov['total_catalog_features']} features, "
        f"verified={m['verified_feature_coverage']['percent']:.2f}%, "
        f"core_crud={m['core_crud_coverage']['percent']:.2f}%, "
        f"driver={m['driver_compatibility']['overall']['match']}/{m['driver_compatibility']['overall']['total']}, "
        f"explicit_rejection={m['explicit_rejection_coverage']['percent']:.2f}%, "
        f"silent_ignores={m['silent_ignore_violations']['value']})."
    )
    if cov["bloodb_version"] != pkg_version:
        print(
            f"Note: compat_coverage.json was measured on BlooDB v{cov['bloodb_version']} "
            f"(current app/bloodb/package.blood is v{pkg_version}); revalidate with "
            "--update-scorecard before release."
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BlooDB MongoDB compatibility coverage evaluator & CI checker")
    parser.add_argument("--repo-root", type=Path, default=default_repo_root())
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_build = sub.add_parser("build", help="Evaluate compat_report.json against compat_catalog.json")
    p_build.add_argument("--report", type=Path, required=True)
    p_build.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG_REL)
    p_build.add_argument("--out", type=Path, default=DEFAULT_COVERAGE_REL)
    p_build.add_argument("--bloodb-version", default="")
    p_build.add_argument("--bloodb-commit", default="")
    p_build.add_argument("--date", default="")
    p_build.add_argument("--write-docs", action="store_true")
    p_build.add_argument("--no-strict", action="store_true")

    p_render = sub.add_parser("render", help="Render or verify docs/compatibility.md, README.md scorecard, and SVGs")
    p_render.add_argument("--coverage", type=Path, default=DEFAULT_COVERAGE_REL)
    p_render.add_argument("--docs", type=Path, default=DEFAULT_DOCS_REL)
    p_render.add_argument("--readme", type=Path, default=DEFAULT_README_REL)
    p_render.add_argument("--svg-dir", type=Path, default=DEFAULT_SVG_DIR_REL)
    mode_grp = p_render.add_mutually_exclusive_group(required=True)
    mode_grp.add_argument("--write", action="store_true")
    mode_grp.add_argument("--check", action="store_true")

    p_check = sub.add_parser("check", help="Run full offline CI freshness & anti-inflation check")
    p_check.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG_REL)
    p_check.add_argument("--coverage", type=Path, default=DEFAULT_COVERAGE_REL)
    p_check.add_argument("--docs", type=Path, default=DEFAULT_DOCS_REL)
    p_check.add_argument("--readme", type=Path, default=DEFAULT_README_REL)
    p_check.add_argument("--svg-dir", type=Path, default=DEFAULT_SVG_DIR_REL)
    p_check.add_argument(
        "--strict-provenance",
        action="store_true",
        help="Require compat_coverage.json bloodb_version to match app/bloodb/package.blood.",
    )

    args = parser.parse_args(argv)
    try:
        if args.subcmd == "build":
            return _cmd_build(args)
        if args.subcmd == "render":
            return _cmd_render(args)
        if args.subcmd == "check":
            return _cmd_check(args)
        parser.error(f"Unknown subcommand: {args.subcmd}")
    except (CoverageValidationError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
