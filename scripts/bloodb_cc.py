"""BlooDB CC and optional lint report. Run at the repository root after blood pkg fetch."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
import statistics
import subprocess
import sys


def run(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


def load(path):
    def unique(items):
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError(f"Duplicate JSON key in {path}")
        return obj
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def source_state():
    head = run("git", "rev-parse", "HEAD")
    tracked = run("git", "status", "--porcelain", "--untracked-files=no")
    others = run(
        "git", "ls-files", "--others", "--",
        "*.blood", "package.blood", "workspace.blood", "package.lock",
        "blood-lint.json", ":(glob)**/blood-lint.json",
    ).splitlines()
    extra = [
        f for f in others
        if f and not f.startswith((".blood/", ".blood-generic-db/"))
    ]
    return head, bool(tracked or extra)


def test_path(file):
    p = Path(file)
    return (p.name.endswith(("_test.blood", "_tests.blood", "_spec.blood"))
            or p.name == "tests.blood" or "tests" in p.parts)


def local(d):
    file = d.get("file")
    return isinstance(file, str) and bool(file) and scope_of(file) == "production"


def key(row):
    return row["file"] + ":" + row["name"]


def index(rows):
    result = {key(r): r["cc"] for r in rows}
    if not result or len(result) != len(rows) or any(
            type(cc) is not int or cc < 1 for cc in result.values()):
        raise ValueError("Missing, duplicate or malformed function records")
    return result


def excess(values, threshold):
    return sum(max(0, x - threshold) for x in values)


def normalize_groups(changes):
    """Accept v2 mappings and v3 groups with explicit moves of surviving functions."""
    if isinstance(changes, dict):
        changes = [dict(origins=[k], targets=v) for k, v in changes.items()]
    if not isinstance(changes, list):
        raise ValueError("Expected a refactor mapping or list of groups")
    for g in changes:
        if not isinstance(g, dict) or set(g) - {"origins", "targets", "moves"}:
            raise ValueError("Invalid refactor group")
        origins, targets, moves = g.get("origins"), g.get("targets"), g.get("moves", {})
        for ids in (origins, targets):
            if (not isinstance(ids, list) or not ids or not all(isinstance(t, str) for t in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError("Expected nonempty lists of unique function IDs")
        if not isinstance(moves, dict) or not all(isinstance(t, str) for t in moves.values()):
            raise ValueError("Expected moves from old IDs to new IDs")
        yield origins, targets, moves


def compare(base, current, changes, threshold, cap):
    old, new = index(base), index(current)
    seen_old, seen_new = set(), set()
    groups, failures = [], []
    for origins, targets, moves in normalize_groups(changes):
        before, after = set(origins), set(targets)
        if (not before <= old.keys() or not after <= new.keys()
                or seen_old & before or seen_new & after
                or before & new.keys() != after & old.keys()):
            raise ValueError("Invalid or overlapping refactor group: " + ", ".join(origins))
        seen_old.update(before)
        seen_new.update(after)
        if (not moves.keys() <= before - after or not set(moves.values()) <= after - before
                or len(set(moves.values())) != len(moves)):
            raise ValueError("Moves must connect distinct removed and added IDs in one group")
        previous = [old[t] for t in origins]
        values = [new[t] for t in targets]
        limits = {t: old[t] for t in before & after}
        limits.update({target: old[source] for source, target in moves.items()})
        old_excess, new_excess = excess(previous, threshold), excess(values, threshold)
        errors = []
        if len(origins) == len(targets) == 1:
            limits[targets[0]] = previous[0]
        else:
            if max(values) >= max(previous):
                errors.append("maximum CC must decrease")
            if new_excess >= old_excess:
                errors.append("excess CC must decrease")
        for t in targets:
            limit = max(threshold, limits[t]) if t in limits else cap
            if new[t] > limit:
                errors.append(f"{t} CC {new[t]} exceeds {limit}")
        group = dict(origins=origins, targets=targets, moves=moves, previous_cc=previous,
                     cc=values, previous_excess=old_excess, excess=new_excess, reasons=errors)
        (failures if errors else groups).append(group)
    bad = [dict(r, previous_cc=old.get(key(r))) for r in current
           if key(r) not in seen_new and r["cc"] > max(threshold, old.get(key(r), 0))]
    return groups, bad, failures


def read_lint():
    result = subprocess.run(["blood", "--json", "lint", "--dead"], stdout=subprocess.PIPE,
                            text=True, check=False)
    if result.returncode not in (0, 1) or not result.stdout.strip():
        result.check_returncode()
        raise ValueError("Empty lint output")
    raw = json.loads(result.stdout)
    if not isinstance(raw, dict) or raw.get("ok") is False or raw.get("error"):
        raise ValueError("Blood lint failed: " + result.stdout[:300])
    summary = raw["dead"]
    for label in ("dead", "test_only"):
        if not isinstance(summary[label], list) or len(summary[label]) != summary[label + "_count"]:
            raise ValueError("Inconsistent reachability totals")
    err_count = raw.get("errors", 0)
    expected_kinds = [("warning", raw["warnings"]), ("advice", raw["advice"])]
    if "errors" in raw:
        expected_kinds.append(("error", err_count))
    if (not isinstance(raw["findings"], list) or len(raw["findings"]) != raw["count"]
            or raw["count"] != err_count + raw["warnings"] + raw["advice"]
            or any(sum(f["severity"] == kind for f in raw["findings"]) != count
                   for kind, count in expected_kinds)):
        raise ValueError("Inconsistent lint summary")
    # Blood 0.0.22+ returns 1 for errors, warnings, or dead code alone.
    if result.returncode and not (err_count or raw["warnings"] or summary["dead_count"]):
        result.check_returncode()
    return raw


NS = re.compile(r'^\s*namespace\s+([\w.]+)\b')
DECL = re.compile(
    r'^\s*(?:@\w+(?:\.\w+)*(?:\([^\n]*?\))?\s+)*(?:(?:priv|pub)\s+)?'
    r'(?:(?:fn|struct|enum|layer|service|const)\s+([\w.]+)\b|test\s+"([^"]+)")'
)


def scope_of(file):
    if file.startswith(".blood/"):
        return "dependencies"
    p = Path(file)
    if p.is_absolute():
        try:
            file = p.resolve().relative_to(Path.cwd().resolve()).as_posix()
        except ValueError:
            return "dependencies"
        if file.startswith(".blood/"):
            return "dependencies"
    elif ".." in p.parts:
        return "dependencies"
    if file.startswith(("scripts/", ".agents/")):
        return "other"
    return "tests" if test_path(file) else "production"


def scoped_lint(raw, defs, rows, root=Path(".")):
    files = defaultdict(set)
    for d in defs:
        if d.get("file"):
            files[d["name"]].add(d["file"])
    # Blood map excludes test files. This fallback is a heuristic, not a full parser.
    for p in root.rglob("*.blood"):
        file = p.relative_to(root).as_posix()
        if scope_of(file) != "tests":
            continue
        ns = "bloodb"
        saw_ns = False
        for line in p.read_text(encoding="utf-8").splitlines():
            nm = NS.match(line)
            if nm:
                ns = nm[1]
                saw_ns = True
                continue
            m = DECL.match(line)
            if m:
                sym = m[1] or m[2]
                files[f"{ns}.{sym}"].add(file)
                if not saw_ns:
                    files[sym].add(file)
    buckets = {s: [] for s in ("production", "tests", "dependencies", "other", "unknown")}
    for f in raw["findings"]:
        name = f["def_name"]
        file = (f.get("span") or {}).get("file")
        candidates = {file} if file else files[name]
        scopes = {scope_of(t) for t in candidates}
        if scopes:
            scope = next(iter(scopes)) if len(scopes) == 1 else "unknown"
        elif not name.startswith("bloodb."):
            scope = "dependencies"
        else:
            scope = "unknown"
        entry = dict(f, file=next(iter(candidates)) if len(candidates) == 1 else None)
        if len(candidates) > 1:
            entry["candidate_files"] = sorted(candidates)
        buckets[scope].append(entry)
    scores = index(rows)
    reach = {}
    for label in ("dead", "test_only"):
        reach[label] = [dict(d, cc=scores.get(key(d))) for d in raw["dead"][label]
                        if d.get("kind") == "fn" and local(d)]
    counts = {s: dict(Counter(x["severity"] for x in items)) for s, items in buckets.items()}
    return dict(counts=counts, reachability=reach, findings=buckets)


def check_zero_gate(report, lint, raw):
    """Verify zero functions above threshold, zero production/unknown lints, and zero local dead/test-only items."""
    errors = []
    threshold = report["threshold"]
    over = [r for r in report["rows"] if r["cc"] > threshold]
    for r in over:
        errors.append(f"CC above threshold {key(r)}: {r['cc']} > {threshold}")
    if (report["above_threshold"] > 0 or report["excess_cc"] > 0) and not over:
        errors.append(
            f"Summary excess CC non-zero: above_threshold={report['above_threshold']}, "
            f"excess_cc={report['excess_cc']}"
        )
    prod_counts = lint["counts"].get("production") or {}
    if prod_counts:
        errors.append(f"Production lint findings non-zero: {json.dumps(prod_counts, sort_keys=True)}")
    unknown_counts = lint["counts"].get("unknown") or {}
    if unknown_counts:
        errors.append(f"Unknown-scope lint findings non-zero: {json.dumps(unknown_counts, sort_keys=True)}")
    for label in ("dead", "test_only"):
        local_items = [
            d for d in raw["dead"][label]
            if (local(d) if d.get("file") else d.get("name", "").startswith("bloodb."))
        ]
        fn_items = lint["reachability"].get(label) or []
        combined_ids = sorted({
            (f"{d['file']}:{d['name']}" if d.get("file") else d.get("name", "<unnamed>"))
            for d in (local_items + fn_items)
        })
        if combined_ids:
            preview = ", ".join(combined_ids[:10])
            errors.append(f"Reachability '{label}' non-zero ({len(combined_ids)}): {preview}")
    return errors


def emit_report(report, gate, zero_gate=False):
    print(json.dumps(report, indent=2, ensure_ascii=False))
    failed = False
    if gate:
        for r in report["regressions"]:
            previous = r["previous_cc"] if r["previous_cc"] is not None else "new"
            print(f"CC regression {key(r)}: {previous} -> {r['cc']}", file=sys.stderr)
        for g in report["refactor_failures"]:
            print("Refactor failed " + ", ".join(g["origins"]) + " -> " + ", ".join(g["targets"])
                  + ": " + ", ".join(g["reasons"]), file=sys.stderr)
        if report["regressions"] or report["refactor_failures"]:
            failed = True
    if zero_gate:
        for msg in report.get("zero_gate_failures", []):
            print(f"Zero-gate violation: {msg}", file=sys.stderr)
        if report.get("zero_gate_failures"):
            failed = True
    return int(failed)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", type=Path)
    p.add_argument("--gate", action="store_true")
    p.add_argument("--zero-gate", action="store_true",
                   help="Enforce 0 functions above threshold, 0 production/unknown lints, and 0 dead/test-only items")
    p.add_argument("--threshold", type=int, default=20)
    p.add_argument("--refactors", type=Path, help="v2 mapping or v3 list of origins, targets and optional moves")
    p.add_argument("--max-new-cc", type=int, default=40, help="Ceiling for extracted functions")
    p.add_argument("--lint-out", type=Path, help="Also run blood --json lint --dead")
    a = p.parse_args()
    if (a.gate or a.refactors) and not a.base:
        p.error("--gate and --refactors require --base")
    if a.threshold < 1 or a.max_new_cc < a.threshold:
        p.error("Require 1 <= threshold <= max-new-cc")
    head, dirty = source_state()
    if dirty and (a.gate or a.zero_gate):
        p.error("Gate requires a clean checkout")
    manifest = Path("package.blood").read_text(encoding="utf-8")
    pins = re.findall(r'(?m)^\s*toolchain:\s*"([^"]+)"', manifest)
    version = run("blood", "--version").split()[1]
    if pins != [version]:
        p.error("Expected a single matching toolchain in package.blood")
    data = json.loads(run("blood", "--json", "map", "--outline", "--limit", "10000"))
    if data["skipped"]:
        p.error("Blood skipped definitions")
    defs = [d for d in data["outline"] if local(d)]
    rows = sorted((dict(name=d["name"], file=d["file"], cc=d["cc"])
                   for d in defs if d["kind"] == "fn"), key=lambda d: (-d["cc"], key(d)))
    scores = sorted(index(rows).values())
    meta = dict(revision=head, dirty=dirty, blood=version)
    report = dict(**meta, functions=len(rows), median=statistics.median(scores),
                  p95=scores[math.ceil(.95 * len(rows)) - 1], maximum=max(scores),
                  threshold=a.threshold, above_threshold=sum(n > a.threshold for n in scores),
                  excess_cc=excess(scores, a.threshold), rows=rows)
    if a.base:
        base = load(a.base)
        if (base["blood"] != version or base["threshold"] != a.threshold
                or base["functions"] != len(base["rows"])):
            p.error("Baseline must be complete and match Blood and threshold")
        if a.gate and base.get("dirty") is not False:
            p.error("Use a verified clean v2/v3 baseline for gating")
        changes = load(a.refactors) if a.refactors else {}
        groups, bad, failures = compare(base["rows"], rows, changes, a.threshold, a.max_new_cc)
        report.update(base_revision=base["revision"], refactors=groups, regressions=bad,
                      refactor_failures=failures,
                      max_new_cc=a.max_new_cc, base_excess_cc=excess(index(base["rows"]).values(), a.threshold))
    lint = None
    if a.lint_out or a.zero_gate:
        raw = read_lint()
        lint = dict(**meta, **scoped_lint(raw, defs, rows))
        if a.zero_gate:
            report["zero_gate_failures"] = check_zero_gate(report, lint, raw)
    if source_state() != (head, dirty):
        p.error("Checkout state changed during measurement")
    if a.lint_out and lint is not None:
        a.lint_out.write_text(json.dumps(lint, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return emit_report(report, a.gate, a.zero_gate)


def cli():
    try:
        return main()
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError,
            subprocess.CalledProcessError) as error:
        print("Measurement failed: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(cli())
