"""Lossless canonical BSON normalizer, comparator, and diff report builder."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
from typing import Any, Iterable

BSON_TAGS = frozenset(
    {
        "objectId",
        "binData",
        "date",
        "decimal",
        "long",
        "int",
        "double",
        "regex",
        "timestamp",
        "minKey",
        "maxKey",
    }
)

NUMERIC_TAGS = frozenset({"int", "long", "double", "decimal"})
HEX_CHARS = frozenset("0123456789abcdefABCDEF")

ALL_STATUSES = (
    "match",
    "bloodb_error",
    "type_mismatch",
    "value_mismatch",
    "error_code_mismatch",
    "silent_ignore_violation",
    "real_error",
)


def _is_valid_oid_hex(oid: Any) -> bool:
    return isinstance(oid, str) and len(oid) == 24 and all(c in HEX_CHARS for c in oid)


def _is_valid_dynamic_oid_doc(val: dict[str, Any]) -> bool:
    return set(val.keys()) == {"$bsonType", "oid"} and _is_valid_oid_hex(val.get("oid"))


def _is_valid_dynamic_date_doc(val: dict[str, Any]) -> bool:
    if set(val.keys()) != {"$bsonType", "ms"}:
        return False
    ms = val.get("ms")
    return type(ms) is int and ms > 0


def _is_valid_bindata_doc(val: dict[str, Any]) -> bool:
    if set(val.keys()) != {"$bsonType", "subType", "base64"}:
        return False
    return type(val.get("subType")) is int and type(val.get("base64")) is str


def _matches_dynamic(path_parts: tuple[str, ...], dynamic_fields: Iterable[str]) -> bool:
    if not path_parts:
        return False
    for pat in dynamic_fields:
        if not pat:
            continue
        pat_parts = tuple(pat.split("."))
        if len(path_parts) == len(pat_parts) and all(
            p == "*" or p == q for p, q in zip(pat_parts, path_parts)
        ):
            return True
    return False


def _normalize_node(
    val: Any,
    dynamic_fields: tuple[str, ...],
    path_parts: tuple[str, ...],
    oid_map: dict[str, str],
) -> Any:
    if isinstance(val, dict):
        tag = val.get("$bsonType")
        if tag is not None:
            if _matches_dynamic(path_parts, dynamic_fields):
                if tag == "objectId" and _is_valid_dynamic_oid_doc(val):
                    raw_oid = val["oid"].lower()
                    placeholder = oid_map.get(raw_oid)
                    if placeholder is None:
                        placeholder = f"<DYNAMIC_OID_{len(oid_map)}>"
                        oid_map[raw_oid] = placeholder
                    return {"$bsonType": "objectId", "oid": placeholder}
                if tag == "date" and _is_valid_dynamic_date_doc(val):
                    return {"$bsonType": "date", "ms": "<DYNAMIC_DATE>"}
            return {k: val[k] for k in sorted(val.keys())}
        return {
            k: _normalize_node(val[k], dynamic_fields, path_parts + (str(k),), oid_map)
            for k in sorted(val.keys())
        }
    if isinstance(val, list):
        return [_normalize_node(item, dynamic_fields, path_parts, oid_map) for item in val]
    return val


def normalize_value(val: Any, dynamic_fields: Iterable[str] = ()) -> Any:
    """Normalize dynamic ObjectId/Date fields at anchored paths with referential OID mapping."""
    df_tuple = tuple(dynamic_fields) if dynamic_fields else ()
    oid_map: dict[str, str] = {}
    return _normalize_node(val, df_tuple, (), oid_map)


def _float_eq(a: float, b: float) -> bool:
    if math.isnan(a) and math.isnan(b):
        return True
    if math.isnan(a) or math.isnan(b):
        return False
    if a == 0.0 and b == 0.0:
        return math.copysign(1.0, a) == math.copysign(1.0, b)
    return a == b


def _extract_numeric(val: Any) -> Decimal | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if isinstance(val, float) and not math.isfinite(val):
            return None
        try:
            d = Decimal(str(val))
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    if isinstance(val, dict) and val.get("$bsonType") in NUMERIC_TAGS:
        raw = val.get("value")
        if isinstance(raw, bool) or raw is None:
            return None
        if isinstance(raw, float) and not math.isfinite(raw):
            return None
        try:
            d = Decimal(str(raw))
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _strict_eq(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        return _float_eq(a, b)
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(_strict_eq(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(_strict_eq(x, y) for x, y in zip(a, b))
    return a == b


def _classify_diff(a: Any, b: Any) -> str | None:
    """Return None if strictly equal, else 'type_mismatch' or 'value_mismatch'."""
    if isinstance(a, dict) and isinstance(b, dict):
        a_tag = a.get("$bsonType")
        b_tag = b.get("$bsonType")
        if (a_tag is not None) != (b_tag is not None):
            return "type_mismatch"
        if a_tag is not None and b_tag is not None:
            if a_tag != b_tag:
                if a_tag in NUMERIC_TAGS and b_tag in NUMERIC_TAGS:
                    na = _extract_numeric(a)
                    nb = _extract_numeric(b)
                    if na is not None and nb is not None and na != nb:
                        return "value_mismatch"
                return "type_mismatch"
            if a_tag == "binData":
                if not (_is_valid_bindata_doc(a) and _is_valid_bindata_doc(b)):
                    return "value_mismatch" if a.keys() != b.keys() or a.get("base64") != b.get("base64") else "type_mismatch"
                if a["base64"] != b["base64"]:
                    return "value_mismatch"
                if a["subType"] != b["subType"]:
                    return "type_mismatch"
                return None
            return None if _strict_eq(a, b) else "value_mismatch"

        if a.keys() != b.keys():
            return "value_mismatch"
        saw_type = False
        for k in a:
            diff = _classify_diff(a[k], b[k])
            if diff == "value_mismatch":
                return "value_mismatch"
            if diff == "type_mismatch":
                saw_type = True
        return "type_mismatch" if saw_type else None

    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return "value_mismatch"
        saw_type = False
        for x, y in zip(a, b):
            diff = _classify_diff(x, y)
            if diff == "value_mismatch":
                return "value_mismatch"
            if diff == "type_mismatch":
                saw_type = True
        return "type_mismatch" if saw_type else None

    if type(a) is type(b):
        if isinstance(a, float):
            return None if _float_eq(a, b) else "value_mismatch"
        return None if a == b else "value_mismatch"

    na = _extract_numeric(a)
    nb = _extract_numeric(b)
    if na is not None and nb is not None:
        return "type_mismatch" if na == nb else "value_mismatch"
    return "type_mismatch"


def _is_positive_int(val: Any) -> bool:
    return type(val) is int and val > 0


def _summarize_case(case: dict[str, Any] | None) -> str:
    if case is None:
        return "missing"
    if case.get("ok"):
        res = case.get("result")
        txt = repr(res) if res is not None else "ok"
        return txt[:120] + ("..." if len(txt) > 120 else "")
    err = case.get("error") or {}
    code = err.get("code")
    code_name = err.get("codeName") or ""
    msg = err.get("message") or ""
    prefix = f"code={code}" if code is not None else "err"
    if code_name:
        prefix += f" ({code_name})"
    out = f"{prefix}: {msg}".strip()
    return out[:140] + ("..." if len(out) > 140 else "")


def compare_case(real_case: dict[str, Any], bloodb_case: dict[str, Any]) -> dict[str, Any]:
    """Compare one real MongoDB case result against BlooDB's case result."""
    case_id = real_case.get("id") or bloodb_case.get("id") or "unknown"
    category = real_case.get("category") or bloodb_case.get("category") or "unknown"
    kind = real_case.get("kind") or bloodb_case.get("kind") or "parity"
    dynamic_fields = real_case.get("dynamic_fields") or bloodb_case.get("dynamic_fields") or ()

    real_ok = bool(real_case.get("ok"))
    bloodb_ok = bool(bloodb_case.get("ok"))

    status = "match"
    detail = ""

    if kind == "parity":
        if not real_ok:
            status = "real_error"
            detail = _summarize_case(real_case)
        elif not bloodb_ok:
            status = "bloodb_error"
            detail = _summarize_case(bloodb_case)
        else:
            real_norm = normalize_value(real_case.get("result"), dynamic_fields)
            bloodb_norm = normalize_value(bloodb_case.get("result"), dynamic_fields)
            diff = _classify_diff(real_norm, bloodb_norm)
            if diff is not None:
                status = diff
                detail = f"real={_summarize_case({'ok': True, 'result': real_norm})} | bloodb={_summarize_case({'ok': True, 'result': bloodb_norm})}"

    elif kind == "error_parity":
        real_err = real_case.get("error") or {}
        real_code = real_err.get("code")
        bloodb_err = bloodb_case.get("error") or {}
        bloodb_code = bloodb_err.get("code")
        if real_ok:
            status = "real_error"
            detail = "Real MongoDB unexpectedly succeeded on error_parity case"
        elif not _is_positive_int(real_code):
            status = "real_error"
            detail = f"Real MongoDB failed without positive integer error code: {real_code!r}"
        elif bloodb_ok:
            status = "silent_ignore_violation"
            detail = "BlooDB unexpectedly succeeded instead of returning error"
        elif real_code != bloodb_code or not _is_positive_int(bloodb_code):
            status = "error_code_mismatch"
            detail = f"real code={real_code}, bloodb code={bloodb_code}"

    elif kind == "unsupported_must_error":
        if not real_ok:
            real_err = real_case.get("error") or {}
            real_code = real_err.get("code")
            if real_err.get("setup_failed") or not _is_positive_int(real_code):
                status = "real_error"
                detail = f"Real MongoDB failed setup or returned invalid error code: {_summarize_case(real_case)}"
        if status != "real_error":
            if bloodb_ok:
                status = "silent_ignore_violation"
                detail = "BlooDB silently accepted unsupported feature instead of returning explicit error"
            else:
                err = bloodb_case.get("error") or {}
                has_msg = isinstance(err.get("message"), str) and bool(err["message"].strip())
                code = err.get("code")
                if err.get("setup_failed") or not (_is_positive_int(code) and has_msg):
                    status = "bloodb_error"
                    detail = "BlooDB failed setup or returned transport/untyped error instead of explicit server error code"

    else:
        status = "real_error"
        detail = f"Unknown case kind: {kind}"

    return {
        "id": case_id,
        "category": category,
        "kind": kind,
        "status": status,
        "detail": detail,
        "real_summary": _summarize_case(real_case),
        "bloodb_summary": _summarize_case(bloodb_case),
    }


def _empty_counts() -> dict[str, int]:
    counts = {"total": 0}
    for s in ALL_STATUSES:
        counts[s] = 0
    return counts


def _index_cases_strict(suite: str, target: str, cases: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for c in cases:
        cid = c["id"]
        if cid in indexed:
            raise ValueError(f"Duplicate case id {cid!r} in {target} suite {suite!r}")
        indexed[cid] = c
    return indexed


def build_diff_report(
    real_runs: dict[str, dict[str, Any]],
    bloodb_runs: dict[str, dict[str, Any]],
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build structured compatibility diff report across suites."""
    suite_names = list(dict.fromkeys(list(real_runs.keys()) + list(bloodb_runs.keys())))
    overall = _empty_counts()
    suites_summary: dict[str, dict[str, int]] = {}
    diffs: list[dict[str, Any]] = []
    all_comparisons: list[dict[str, Any]] = []

    for suite in suite_names:
        scounts = _empty_counts()
        r_cases = _index_cases_strict(suite, "real", real_runs.get(suite, {}).get("cases") or [])
        b_cases = _index_cases_strict(suite, "bloodb", bloodb_runs.get(suite, {}).get("cases") or [])
        case_ids = list(dict.fromkeys(list(r_cases.keys()) + list(b_cases.keys())))

        for cid in case_ids:
            rc = r_cases.get(
                cid,
                {"id": cid, "category": "missing", "kind": "parity", "ok": False, "error": {"message": "missing in real run"}},
            )
            bc = b_cases.get(
                cid,
                {"id": cid, "category": rc.get("category", "missing"), "kind": rc.get("kind", "parity"), "ok": False, "error": {"message": "missing in bloodb run"}},
            )
            cmp_res = compare_case(rc, bc)
            cmp_res["suite"] = suite
            st = cmp_res["status"]
            scounts["total"] += 1
            scounts[st] += 1
            overall["total"] += 1
            overall[st] += 1
            all_comparisons.append(cmp_res)
            if st != "match":
                diffs.append(cmp_res)

        suites_summary[suite] = scounts

    return {
        "meta": meta or {},
        "overall": overall,
        "suites": suites_summary,
        "diffs": diffs,
        "cases": all_comparisons,
    }


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render_markdown_report(report: dict[str, Any]) -> str:
    """Render compatibility diff report as Markdown tables."""
    lines: list[str] = ["# MongoDB Wire Compatibility Diff Report", ""]
    meta = report.get("meta") or {}
    if meta:
        lines.append("## Metadata")
        for k, v in meta.items():
            lines.append(f"- **{k}**: `{v}`")
        lines.append("")

    overall = report.get("overall") or {}
    suites = report.get("suites") or {}

    lines.append("## Summary")
    lines.append("")
    lines.append(
        "| Suite | Total | Match | BlooDB Error | Type Mismatch | Value Mismatch | Error Code Mismatch | Silent Ignore | Real Error |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")

    def _row(name: str, c: dict[str, int]) -> str:
        return (
            f"| {name} | {c.get('total', 0)} | {c.get('match', 0)} | "
            f"{c.get('bloodb_error', 0)} | {c.get('type_mismatch', 0)} | "
            f"{c.get('value_mismatch', 0)} | {c.get('error_code_mismatch', 0)} | "
            f"{c.get('silent_ignore_violation', 0)} | {c.get('real_error', 0)} |"
        )

    for sname, sc in suites.items():
        lines.append(_row(sname, sc))
    lines.append(_row("**OVERALL**", overall))
    lines.append("")

    diffs = report.get("diffs") or []
    lines.append(f"## Diffs ({len(diffs)})")
    lines.append("")
    if not diffs:
        lines.append("All cases matched!")
    else:
        lines.append("| Suite | Case ID | Category | Kind | Status | Real Summary | BlooDB Summary |")
        lines.append("|---|---|---|---|---|---|---|")
        for d in diffs:
            lines.append(
                f"| {_md_escape(str(d.get('suite', '')))} "
                f"| `{_md_escape(str(d.get('id', '')))}` "
                f"| {_md_escape(str(d.get('category', '')))} "
                f"| {_md_escape(str(d.get('kind', '')))} "
                f"| `{_md_escape(str(d.get('status', '')))}` "
                f"| `{_md_escape(str(d.get('real_summary', '')))}` "
                f"| `{_md_escape(str(d.get('bloodb_summary', '')))}` |"
            )
    lines.append("")
    return "\n".join(lines)
