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


def _workspace_rel_path(file, root=None):
    norm = file.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm == ".":
        return "."
    base = (Path(root) if root is not None else Path.cwd()).resolve()
    p = Path(norm)
    if p.is_absolute() or ".." in p.parts:
        try:
            target = (p if p.is_absolute() else base / p).resolve()
            rel = target.relative_to(base).as_posix()
        except ValueError:
            return None
        while rel.startswith("./"):
            rel = rel[2:]
        return rel or "."
    return norm


def scope_of(file, root=None):
    rel = _workspace_rel_path(file, root=root)
    if rel is None or rel.startswith((".blood/", ".blood-generic-db/")) or rel in (".blood", ".blood-generic-db"):
        return "dependencies"
    if rel.startswith(("scripts/", ".agents/")):
        return "other"
    return "tests" if test_path(rel) else "production"


def scoped_lint(raw, defs, rows, root=Path(".")):
    files = defaultdict(set)
    for d in defs:
        if d.get("file"):
            files[d["name"]].add(d["file"])
    # Blood map excludes test files. This fallback is a heuristic, not a full parser.
    for p in root.rglob("*.blood"):
        file = p.relative_to(root).as_posix()
        if scope_of(file, root=root) != "tests":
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
        scopes = {scope_of(t, root=root) for t in candidates}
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


DEPS_LIMIT = 10000

ALLOWED_PACKAGE_DEPS = {
    "packages/doc": set(),
    "packages/engine": {"packages/doc"},
    "packages/command": {"packages/doc", "packages/engine"},
    "packages/wire": {"packages/doc", "packages/command"},
    "packages/wasm": {"packages/doc", "packages/engine", "packages/command"},
    "app/bloodb": {"packages/doc", "packages/engine", "packages/command", "packages/wire"},
}

ALLOWED_MANIFEST_DEPS = {
    "packages/doc": set(),
    "packages/engine": {"bloodb.doc", "regex"},
    "packages/command": {"bloodb.doc", "bloodb.engine"},
    "packages/wire": {"bloodb.doc", "bloodb.command"},
    "packages/wasm": {"bloodb.doc", "bloodb.engine", "bloodb.command"},
    "app/bloodb": {"bloodb.doc", "bloodb.engine", "bloodb.command", "bloodb.wire", "http", "tls"},
}

ALLOWED_MANIFEST_TEST_DEPS = {
    "packages/doc": set(),
    "packages/engine": set(),
    "packages/command": set(),
    "packages/wire": set(),
    "packages/wasm": set(),
    "app/bloodb": {"tls.io"},
}

DIRECT_FS_RE = re.compile(
    r"\bstd\s*\.\s*(?:"
    r"sys\s*\.\s*(?:Fs\s*\.|(?:AtomicFile|write_text|close_quiet|set_file_mode|set_file_nocache|advise_file|mmap_shm_rw_fd|write_at_non_append_fd|cwd|which|which_for|pal_watch_\w+)\b)"
    r"|fs_ops\s*\."
    r"|os\s*\.\s*Libc\s*\."
    r")"
)


def read_toolchain_pin(root=Path(".")):
    ws = root / "workspace.blood"
    manifest_path = ws if ws.is_file() else (root / "package.blood")
    manifest = manifest_path.read_text(encoding="utf-8")
    pins = re.findall(r'(?m)^\s*toolchain:\s*"([^"]+)"', manifest)
    if len(pins) != 1:
        raise ValueError(f"Expected a single matching toolchain in {manifest_path.name}")
    return pins[0]


def package_root_of(path, root=None):
    rel = _workspace_rel_path(path, root=root)
    if rel is None or rel.startswith((".blood/", ".blood-generic-db/", "scripts/", ".agents/")) or rel in (
        ".blood",
        ".blood-generic-db",
        "scripts",
        ".agents",
    ):
        return None
    parts = rel.split("/")
    if len(parts) >= 2 and parts[0] in ("packages", "app"):
        return f"{parts[0]}/{parts[1]}"
    return "."


def _strip_blood_comments_keep_strings(text):
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i:i + 2] == "//":
            j = text.find("\n", i)
            if j == -1:
                break
            out.append("\n")
            i = j + 1
            continue
        if text[i:i + 2] == "/*":
            i += 2
            cdepth = 1
            while i < n and cdepth > 0:
                if text[i:i + 2] == "/*":
                    cdepth += 1
                    i += 2
                elif text[i:i + 2] == "*/":
                    cdepth -= 1
                    i += 2
                else:
                    out.append("\n" if text[i] == "\n" else " ")
                    i += 1
            continue
        if text[i] == '"':
            out.append('"')
            i += 1
            while i < n:
                ch = text[i]
                out.append(ch)
                i += 1
                if ch == "\\" and i < n:
                    out.append(text[i])
                    i += 1
                elif ch == '"':
                    break
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _skip_blood_string(text, i):
    i += 1
    n = len(text)
    while i < n:
        ch = text[i]
        i += 1
        if ch == "\\":
            if i >= n:
                raise ValueError("Unterminated escape in string literal")
            i += 1
        elif ch == '"':
            return i
    raise ValueError("Unterminated string literal")


def _find_matching_delim(text, open_idx, open_ch, close_ch):
    depth = 1
    i = open_idx + 1
    n = len(text)
    while i < n and depth > 0:
        ch = text[i]
        if ch == '"':
            i = _skip_blood_string(text, i)
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError(f"Unclosed '{open_ch}' delimiter")


def _parse_dep_list(slice_text):
    deps = []
    i = 0
    n = len(slice_text)
    while i < n:
        while i < n and slice_text[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        m = re.match(r"Dep\s*\{", slice_text[i:])
        if not m:
            raise ValueError(f"Unexpected token inside dependency list near: {slice_text[i:i + 40]!r}")
        open_brace = i + m.end() - 1
        close_brace = _find_matching_delim(slice_text, open_brace, "{", "}")
        block = slice_text[open_brace + 1:close_brace]
        found_name = None
        j = 0
        bn = len(block)
        bdepth = 0
        while j < bn:
            ch = block[j]
            if ch == '"':
                j = _skip_blood_string(block, j)
                continue
            if ch in "{[":
                bdepth += 1
                j += 1
                continue
            if ch in "}]":
                bdepth -= 1
                if bdepth < 0:
                    raise ValueError("Unbalanced delimiter in Dep block")
                j += 1
                continue
            if bdepth == 0 and (j == 0 or not (block[j - 1].isalnum() or block[j - 1] == "_")):
                nm = re.match(r'name\s*:\s*"([^"]*)"', block[j:])
                if nm:
                    if found_name is not None:
                        raise ValueError("Duplicate name in Dep block")
                    found_name = nm.group(1)
                    j += nm.end()
                    continue
            j += 1
        if not found_name:
            raise ValueError("Dep block missing non-empty name")
        deps.append(found_name)
        i = close_brace + 1
    return deps


def _manifest_dep_sections(text):
    cleaned = _strip_blood_comments_keep_strings(text)
    pkg_match = None
    i = 0
    n = len(cleaned)
    while i < n:
        if cleaned[i] == '"':
            i = _skip_blood_string(cleaned, i)
            continue
        if i == 0 or not (cleaned[i - 1].isalnum() or cleaned[i - 1] == "_"):
            m = re.match(r"Package\s*\{", cleaned[i:])
            if m:
                if pkg_match is not None:
                    raise ValueError("Multiple Package blocks")
                open_brace = i + m.end() - 1
                close_brace = _find_matching_delim(cleaned, open_brace, "{", "}")
                pkg_match = (open_brace + 1, close_brace)
                i = close_brace + 1
                continue
            if re.match(r"Dep\s*\{", cleaned[i:]):
                raise ValueError("Dep block outside Package")
        i += 1
    if pkg_match is None:
        raise ValueError("Missing Package block")

    body = cleaned[pkg_match[0]:pkg_match[1]]
    sections = {}
    i = 0
    bn = len(body)
    depth = 0
    while i < bn:
        ch = body[i]
        if ch == '"':
            i = _skip_blood_string(body, i)
            continue
        if ch in "{[":
            depth += 1
            i += 1
            continue
        if ch in "}]":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced delimiter in Package block")
            i += 1
            continue
        if i == 0 or not (body[i - 1].isalnum() or body[i - 1] == "_"):
            if depth == 0:
                sm = re.match(r"(deps|test_deps)\s*:\s*\[", body[i:])
                if sm:
                    sec = sm.group(1)
                    if sec in sections:
                        raise ValueError(f"Duplicate {sec} section")
                    open_br = i + sm.end() - 1
                    close_br = _find_matching_delim(body, open_br, "[", "]")
                    sections[sec] = _parse_dep_list(body[open_br + 1:close_br])
                    i = close_br + 1
                    continue
            if re.match(r"Dep\s*\{", body[i:]):
                raise ValueError("Dep block outside deps or test_deps")
        i += 1
    if depth != 0:
        raise ValueError("Unclosed delimiter in Package block")
    return sections.get("deps", []), sections.get("test_deps", [])


def check_package_dag(deps_data, root=Path(".")):
    errors = []
    if deps_data.get("skipped") or len(deps_data.get("deps", [])) >= DEPS_LIMIT:
        errors.append(
            f"Dependency graph incomplete or truncated (skipped={deps_data.get('skipped')}, "
            f"edges={len(deps_data.get('deps', []))}, limit={DEPS_LIMIT})"
        )
    if root is not None:
        if (root / "workspace.blood").exists():
            for p in sorted(root.glob("*.blood")):
                if p.is_file() and p.name != "workspace.blood":
                    errors.append(f"Unexpected root-level .blood file outside workspace packages: {p.name}")
        for p in sorted(root.rglob("package.blood")):
            rel_parts = p.relative_to(root).parts
            if rel_parts[0] in (".blood", ".blood-generic-db", "scripts", ".agents"):
                continue
            pkg_dir = p.relative_to(root).parent.as_posix()
            if pkg_dir == ".":
                continue
            if pkg_dir not in ALLOWED_PACKAGE_DEPS:
                errors.append(f"Unexpected workspace package directory: {pkg_dir}")
            elif pkg_dir in ALLOWED_MANIFEST_DEPS:
                try:
                    deps, test_deps = _manifest_dep_sections(p.read_text(encoding="utf-8"))
                except ValueError as exc:
                    errors.append(f"Malformed manifest dependency section in {pkg_dir}/package.blood: {exc}")
                    continue
                allowed_manifest = ALLOWED_MANIFEST_DEPS[pkg_dir]
                allowed_test_manifest = ALLOWED_MANIFEST_TEST_DEPS.get(pkg_dir, set())
                for dep in deps:
                    if dep not in allowed_manifest:
                        errors.append(f"Disallowed manifest dependency in {pkg_dir}/package.blood: {dep}")
                for dep in test_deps:
                    if dep not in allowed_test_manifest:
                        errors.append(f"Disallowed manifest test dependency in {pkg_dir}/package.blood: {dep}")

    adj = defaultdict(set)
    seen_edges = set()
    for edge in deps_data.get("deps", []):
        src = package_root_of(edge.get("from", ""), root=root)
        dst = package_root_of(edge.get("to", ""), root=root)
        if src is None or dst is None or src == dst:
            continue
        adj[src].add(dst)
        if (src, dst) in seen_edges:
            continue
        seen_edges.add((src, dst))
        allowed = ALLOWED_PACKAGE_DEPS.get(src)
        if allowed is None:
            errors.append(f"Unknown package root in dependency graph: {src} -> {dst}")
        elif dst not in allowed:
            errors.append(f"Disallowed package dependency edge: {src} -> {dst}")

    seen_cycles = set()
    for cyc in deps_data.get("cycles", []):
        collapsed = []
        for p in cyc:
            pkg = package_root_of(p)
            if pkg is not None and (not collapsed or collapsed[-1] != pkg):
                collapsed.append(pkg)
        if len(set(collapsed)) > 1:
            key_cyc = tuple(collapsed)
            if key_cyc not in seen_cycles:
                seen_cycles.add(key_cyc)
                errors.append(f"Cross-package dependency cycle: {' -> '.join(collapsed)}")

    state = {}
    stack = []
    reported_dfs = set()

    def dfs(node):
        state[node] = 1
        stack.append(node)
        for nxt in sorted(adj.get(node, ())):
            st = state.get(nxt, 0)
            if st == 1:
                idx = stack.index(nxt)
                cyc_nodes = tuple(stack[idx:] + [nxt])
                if cyc_nodes not in seen_cycles and cyc_nodes not in reported_dfs:
                    reported_dfs.add(cyc_nodes)
                    errors.append(f"Cross-package dependency cycle: {' -> '.join(cyc_nodes)}")
            elif st == 0:
                dfs(nxt)
        stack.pop()
        state[node] = 2

    for node in sorted(adj):
        if state.get(node, 0) == 0:
            dfs(node)
    return errors


def _strip_blood_comments_and_strings(text):
    out = []
    i = 0
    n = len(text)
    mode_stack = [("code", 0)]
    while i < n:
        mode, depth = mode_stack[-1]
        if mode == "str":
            if text[i] == "\\":
                if i + 1 < n and text[i + 1] == "\n":
                    out.append("\n")
                i += 2
                continue
            if text[i:i + 2] == "$$":
                i += 2
                continue
            if text[i:i + 2] == "${":
                out.append("${")
                i += 2
                mode_stack.append(("code", 0))
                continue
            if text[i] == '"':
                out.append('"')
                i += 1
                mode_stack.pop()
                continue
            if text[i] == "\n":
                out.append("\n")
            i += 1
            continue

        if text[i:i + 2] == "//":
            j = text.find("\n", i)
            if j == -1:
                break
            out.append("\n")
            i = j + 1
            continue
        if text[i:i + 2] == "/*":
            i += 2
            cdepth = 1
            while i < n and cdepth > 0:
                if text[i:i + 2] == "/*":
                    cdepth += 1
                    i += 2
                elif text[i:i + 2] == "*/":
                    cdepth -= 1
                    i += 2
                else:
                    out.append("\n" if text[i] == "\n" else " ")
                    i += 1
            continue
        if text[i] == "r" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
            m = re.match(r'r(#*)"', text[i:])
            if m:
                hashes = m.group(1)
                i += len(m.group(0))
                end_tok = '"' + hashes
                k = text.find(end_tok, i)
                out.append('""')
                if k == -1:
                    out.append("\n" * text[i:].count("\n"))
                    break
                out.append("\n" * text[i:k].count("\n"))
                i = k + len(end_tok)
                continue
        if text[i] == "'":
            if i + 1 < n and text[i + 1] == "\\":
                out.append("  ")
                i += 2
                if i < n and text[i] != "\n":
                    out.append(" ")
                    i += 1
                while i < n and text[i] != "'" and text[i] != "\n":
                    out.append(" ")
                    i += 1
                if i < n and text[i] == "'":
                    out.append(" ")
                    i += 1
                elif i < n and text[i] == "\n":
                    out.append("\n")
                    i += 1
                continue
            if i + 2 < n and text[i + 2] == "'" and text[i + 1] != "\n":
                out.append("   ")
                i += 3
                continue
        if text[i] == '"':
            out.append('"')
            i += 1
            mode_stack.append(("str", None))
            continue
        if text[i] == "{":
            mode_stack[-1] = ("code", depth + 1)
            out.append("{")
            i += 1
            continue
        if text[i] == "}":
            if len(mode_stack) > 1 and depth == 0:
                out.append("}")
                mode_stack.pop()
            else:
                mode_stack[-1] = ("code", max(0, depth - 1))
                out.append("}")
            i += 1
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def check_storage_io_gateway(root=Path(".")):
    engine_dir = root / "packages" / "engine"
    if not engine_dir.is_dir():
        return []
    errors = []
    gateway = "packages/engine/storage/storage_io.blood"
    for p in sorted(engine_dir.rglob("*.blood")):
        rel = p.relative_to(root).as_posix()
        if rel == gateway or test_path(rel):
            continue
        stripped = _strip_blood_comments_and_strings(p.read_text(encoding="utf-8"))
        for m in DIRECT_FS_RE.finditer(stripped):
            lineno = stripped.count("\n", 0, m.start()) + 1
            errors.append(f"Direct std.sys.Fs / filesystem access outside {gateway}: {rel}:{lineno}")
    return errors


def check_zero_gate(report, lint, raw, deps_data=None, root=None):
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
    if deps_data is not None:
        errors.extend(check_package_dag(deps_data, root=root if root is not None else Path(".")))
    if root is not None:
        errors.extend(check_storage_io_gateway(root))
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
    pin = read_toolchain_pin()
    version = run("blood", "--version").split()[1]
    if pin != version:
        p.error(f"Expected matching toolchain {version}, found {pin}")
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
            deps_data = json.loads(run("blood", "--json", "map", "--deps", "--limit", str(DEPS_LIMIT)))
            if deps_data.get("skipped") or len(deps_data.get("deps", [])) >= DEPS_LIMIT:
                p.error("Blood skipped or truncated dependency edges")
            report["zero_gate_failures"] = check_zero_gate(report, lint, raw, deps_data=deps_data, root=Path("."))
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
