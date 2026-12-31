#!/usr/bin/env python3
"""Hermetic verification harness for BlooDB runnable examples."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from typing import Iterator

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_release as pkg_rel  # noqa: E402

REPO_ROOT = pkg_rel.REPO_ROOT
EXAMPLES_DIR = REPO_ROOT / "examples"
NPM_DIR = REPO_ROOT / "npm"
ALL_EXAMPLES = ("mongoose", "vitest", "jest", "pymongo", "github-actions")
NODE_EXAMPLES = ("mongoose", "vitest", "jest", "github-actions")

STRIPPED_ENV_VARS = frozenset(
    {
        "NODE_AUTH_TOKEN",
        "BLOODB_BIN",
        "BLOODB_SKIP_DOWNLOAD",
        "BLOODB_DOWNLOAD_BASE_URL",
        "BLOODB_ALLOW_INSECURE_DOWNLOAD",
        "GATEWAY_INTERFACE",
        "BLOODB_DATA_DIR",
        "BLOODB_API_KEY",
    }
)


def read_npm_version(repo_root: Path = REPO_ROOT) -> str:
    pkg_path = repo_root / "npm" / "package.json"
    if not pkg_path.is_file():
        raise FileNotFoundError(f"npm/package.json not found: {pkg_path}")
    data = json.loads(pkg_path.read_text(encoding="utf-8"))
    ver = data.get("version")
    if not isinstance(ver, str) or not ver.strip():
        raise ValueError(f"Missing version in {pkg_path}")
    return pkg_rel._normalize_clean_version(ver.strip())


def read_lockfile_bloodb_version(lockfile_path: Path) -> str | None:
    if not lockfile_path.is_file():
        return None
    try:
        data = json.loads(lockfile_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    packages = data.get("packages")
    if isinstance(packages, dict):
        entry = packages.get("node_modules/@bloodb/bloodb")
        if isinstance(entry, dict):
            ver = entry.get("version")
            if isinstance(ver, str) and ver.strip():
                try:
                    return pkg_rel._normalize_clean_version(ver.strip())
                except ValueError:
                    return ver.strip()
    deps = data.get("dependencies")
    if isinstance(deps, dict):
        entry = deps.get("@bloodb/bloodb")
        if isinstance(entry, dict):
            ver = entry.get("version")
            if isinstance(ver, str) and ver.strip():
                try:
                    return pkg_rel._normalize_clean_version(ver.strip())
                except ValueError:
                    return ver.strip()
    return None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def build_clean_env(
    home_dir: Path,
    tmp_dir: Path,
    cache_dir: Path,
    *,
    download_base_url: str | None = None,
    allow_insecure: bool = False,
    extra_env: dict[str, str] | None = None,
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
        if k in STRIPPED_ENV_VARS:
            continue
        env[k] = v

    stripped_path = os.pathsep.join(kept_segments)
    if shutil.which("blood", path=stripped_path) is not None:
        raise RuntimeError("Failed to strip 'blood' from verification PATH")

    env["PATH"] = stripped_path
    env["HOME"] = str(home_dir)
    env["TMPDIR"] = str(tmp_dir)
    env["npm_config_cache"] = str(cache_dir)
    env["npm_config_userconfig"] = "/dev/null"
    env["npm_config_update_notifier"] = "false"
    env["npm_config_audit"] = "false"
    env["npm_config_fund"] = "false"
    if download_base_url:
        env["BLOODB_DOWNLOAD_BASE_URL"] = download_base_url
    if allow_insecure:
        env["BLOODB_ALLOW_INSECURE_DOWNLOAD"] = "1"
    if extra_env:
        env.update(extra_env)
    return env


def check_required_host_tools(examples: tuple[str, ...]) -> None:
    missing: list[str] = []
    for tool in ("node", "npm", "python3", "ps"):
        if shutil.which(tool) is None:
            missing.append(tool)
    if missing:
        raise RuntimeError(f"Missing required host tools: {', '.join(missing)}")

    if "pymongo" in examples:
        venv_check = subprocess.run(
            [sys.executable, "-m", "venv", "--help"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if venv_check.returncode != 0:
            raise RuntimeError(
                f"Python venv module is required for pymongo verification: {venv_check.stderr.strip()}"
            )


def _strip_yaml_comment_checked(line: str, lineno: int, label: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    idx = 0
    n = len(line)
    while idx < n:
        ch = line[idx]
        if escaped:
            escaped = False
            idx += 1
            continue
        if ch == "\\" and in_double:
            escaped = True
            idx += 1
            continue
        if ch == "'" and not in_double:
            if in_single and idx + 1 < n and line[idx + 1] == "'":
                idx += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
        idx += 1
    if escaped or in_single or in_double:
        raise ValueError(f"Unclosed YAML string literal at line {lineno} in {label}: {line!r}")
    return line


def _find_unquoted_colon(s: str) -> int:
    in_single = False
    in_double = False
    escaped = False
    depth = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and in_double:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and s[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                if depth > 0:
                    depth -= 1
            elif ch == ":" and depth == 0:
                if i + 1 == n or s[i + 1].isspace():
                    return i
        i += 1
    return -1


def _unquote_yaml_scalar(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def _validate_yaml_key(key_raw: str, lineno: int, label: str) -> str:
    key = key_raw.strip()
    if not key:
        raise ValueError(f"Empty YAML key at line {lineno} in {label}")
    if (key.startswith('"') and key.endswith('"')) or (key.startswith("'") and key.endswith("'")):
        return _unquote_yaml_scalar(key)
    if any(ch in key for ch in "{}[]"):
        raise ValueError(f"Invalid YAML key characters at line {lineno} in {label}: {key!r}")
    return key


def _parse_flow_value(raw: str, lineno: int, label: str) -> object:
    text = raw.strip()
    n = len(text)

    def _skip_ws(pos: int) -> int:
        while pos < n and text[pos].isspace():
            pos += 1
        return pos

    def _parse_string(pos: int) -> tuple[str, int]:
        quote = text[pos]
        pos += 1
        out: list[str] = []
        while pos < n:
            ch = text[pos]
            if quote == '"' and ch == "\\":
                if pos + 1 >= n:
                    raise ValueError(f"Trailing escape in flow string at line {lineno} in {label}")
                out.append(text[pos + 1])
                pos += 2
                continue
            if quote == "'" and ch == "'" and pos + 1 < n and text[pos + 1] == "'":
                out.append("'")
                pos += 2
                continue
            if ch == quote:
                return "".join(out), pos + 1
            out.append(ch)
            pos += 1
        raise ValueError(f"Unclosed quote in flow value at line {lineno} in {label}")

    def _parse_plain(pos: int, stop_chars: str) -> tuple[str, int]:
        start = pos
        while pos < n and text[pos] not in stop_chars:
            ch = text[pos]
            if ch in "{}[]":
                raise ValueError(f"Unexpected '{ch}' in flow scalar at line {lineno} in {label}")
            pos += 1
        val = text[start:pos].strip()
        if not val:
            raise ValueError(f"Empty flow value at line {lineno} in {label}")
        return val, pos

    def _parse_any(pos: int, stop_chars: str) -> tuple[object, int]:
        pos = _skip_ws(pos)
        if pos >= n:
            raise ValueError(f"Unexpected end of flow value at line {lineno} in {label}")
        ch = text[pos]
        if ch == "[":
            return _parse_seq(pos)
        if ch == "{":
            return _parse_map(pos)
        if ch in ("'", '"'):
            return _parse_string(pos)
        return _parse_plain(pos, stop_chars)

    def _parse_seq(pos: int) -> tuple[list[object], int]:
        pos += 1  # consume '['
        items: list[object] = []
        pos = _skip_ws(pos)
        if pos < n and text[pos] == "]":
            return items, pos + 1
        while pos < n:
            val, pos = _parse_any(pos, ",]")
            items.append(val)
            pos = _skip_ws(pos)
            if pos >= n:
                break
            if text[pos] == ",":
                pos += 1
                pos = _skip_ws(pos)
                if pos < n and text[pos] == "]":
                    return items, pos + 1
                continue
            if text[pos] == "]":
                return items, pos + 1
            raise ValueError(f"Expected ',' or ']' in flow sequence at line {lineno} in {label}")
        raise ValueError(f"Unclosed '[' in flow sequence at line {lineno} in {label}")

    def _parse_map(pos: int) -> tuple[dict[str, object], int]:
        pos += 1  # consume '{'
        mapping: dict[str, object] = {}
        pos = _skip_ws(pos)
        if pos < n and text[pos] == "}":
            return mapping, pos + 1
        while pos < n:
            pos = _skip_ws(pos)
            if pos >= n:
                break
            if text[pos] in ("'", '"'):
                key, pos = _parse_string(pos)
            else:
                key, pos = _parse_plain(pos, ":,}")
            pos = _skip_ws(pos)
            if pos >= n or text[pos] != ":":
                raise ValueError(f"Expected ':' after flow mapping key {key!r} at line {lineno} in {label}")
            pos += 1
            pos = _skip_ws(pos)
            if pos < n and text[pos] in (",", "}"):
                val: object = None
            else:
                val, pos = _parse_any(pos, ",}")
            mapping[key] = val
            pos = _skip_ws(pos)
            if pos >= n:
                break
            if text[pos] == ",":
                pos += 1
                pos = _skip_ws(pos)
                if pos < n and text[pos] == "}":
                    return mapping, pos + 1
                continue
            if text[pos] == "}":
                return mapping, pos + 1
            raise ValueError(f"Expected ',' or '}}' in flow mapping at line {lineno} in {label}")
        raise ValueError(f"Unclosed '{{' in flow mapping at line {lineno} in {label}")

    parsed, end_pos = _parse_any(0, "")
    end_pos = _skip_ws(end_pos)
    if end_pos != n:
        raise ValueError(f"Trailing characters in YAML flow value at line {lineno} in {label}: {text[end_pos:]!r}")
    return parsed


def _parse_yaml_scalar_or_flow(val_raw: str, lineno: int, label: str) -> object:
    val = val_raw.strip()
    if not val:
        return None
    if val[0] in "[{":
        return _parse_flow_value(val, lineno, label)
    if val[0] in ("]", "}"):
        raise ValueError(f"Unexpected closing '{val[0]}' at line {lineno} in {label}")
    if val[0] in ("'", '"'):
        return _parse_flow_value(val, lineno, label)
    # Check plain scalar does not contain unquoted unbalanced brackets
    depth = 0
    for ch in val:
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError(f"Unbalanced bracket in YAML value at line {lineno} in {label}: {val!r}")
    if depth != 0:
        raise ValueError(f"Unclosed bracket in YAML value at line {lineno} in {label}: {val!r}")
    return val


def _fallback_parse_yaml_mapping(text: str, label: str) -> dict[str, object]:
    raw_lines = text.splitlines()
    tokens: list[tuple[int, int, str, str | None]] = []
    idx = 0
    n_lines = len(raw_lines)
    while idx < n_lines:
        lineno = idx + 1
        raw_line = raw_lines[idx]
        if raw_line.strip() in ("---", "..."):
            idx += 1
            continue
        cleaned = _strip_yaml_comment_checked(raw_line, lineno, label).rstrip()
        if not cleaned.strip():
            idx += 1
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        content = cleaned.lstrip(" ")

        # Check if this line opens a block scalar (`|` or `>`)
        block_val: str | None = None
        colon_pos = -1
        if content.startswith("- "):
            item_rest = content[2:].lstrip(" ")
            cpos = _find_unquoted_colon(item_rest)
            if cpos != -1:
                colon_pos = cpos
                val_part = item_rest[cpos + 1 :].strip()
            else:
                val_part = ""
        elif content != "-":
            cpos = _find_unquoted_colon(content)
            if cpos != -1:
                colon_pos = cpos
                val_part = content[cpos + 1 :].strip()
            else:
                val_part = ""
        else:
            val_part = ""

        if colon_pos != -1 and re.match(r"^[|>][+-]?\d*$", val_part):
            block_lines: list[str] = []
            idx += 1
            while idx < n_lines:
                bline = raw_lines[idx]
                if not bline.strip():
                    block_lines.append("")
                    idx += 1
                    continue
                bindent = len(bline) - len(bline.lstrip(" "))
                if bindent <= indent:
                    break
                block_lines.append(bline[indent + 2 :] if len(bline) > indent + 2 else bline.lstrip(" "))
                idx += 1
            block_val = "\n".join(block_lines)
            tokens.append((lineno, indent, content, block_val))
            continue

        tokens.append((lineno, indent, content, None))
        idx += 1

    if not tokens:
        raise ValueError(f"No top-level YAML keys found in {label}")

    def _parse_block(pos: int, expected_indent: int) -> tuple[object, int]:
        if pos >= len(tokens):
            return None, pos
        _, first_indent, first_content, _ = tokens[pos]
        if first_content == "-" or first_content.startswith("- "):
            return _parse_seq(pos, first_indent)
        return _parse_map(pos, expected_indent)

    def _parse_seq(pos: int, seq_indent: int) -> tuple[list[object], int]:
        out: list[object] = []
        while pos < len(tokens):
            lineno, indent, content, block_val = tokens[pos]
            if indent < seq_indent:
                break
            if indent > seq_indent:
                raise ValueError(f"Unexpected indentation at line {lineno} in {label}: {content!r}")
            if content != "-" and not content.startswith("- "):
                break

            item_rest = "" if content == "-" else content[2:].lstrip(" ")
            pos += 1
            if not item_rest:
                if pos < len(tokens) and tokens[pos][1] > seq_indent:
                    nested, pos = _parse_block(pos, tokens[pos][1])
                    out.append(nested)
                else:
                    out.append(None)
                continue

            cpos = _find_unquoted_colon(item_rest)
            if cpos != -1:
                key_indent = indent + (len(content) - len(item_rest))
                item_map: dict[str, object] = {}
                key = _validate_yaml_key(item_rest[:cpos], lineno, label)
                val_raw = item_rest[cpos + 1 :].strip()
                if block_val is not None:
                    item_map[key] = block_val
                elif val_raw:
                    item_map[key] = _parse_yaml_scalar_or_flow(val_raw, lineno, label)
                elif pos < len(tokens) and (
                    tokens[pos][1] > key_indent
                    or (tokens[pos][1] == key_indent and (tokens[pos][2] == "-" or tokens[pos][2].startswith("- ")))
                ):
                    nested, pos = _parse_block(pos, tokens[pos][1])
                    item_map[key] = nested
                else:
                    item_map[key] = None

                if pos < len(tokens) and tokens[pos][1] == key_indent and tokens[pos][2] != "-" and not tokens[pos][2].startswith("- "):
                    more_map, pos = _parse_map(pos, key_indent)
                    item_map.update(more_map)
                out.append(item_map)
                continue

            if block_val is not None:
                out.append(block_val)
            else:
                out.append(_parse_yaml_scalar_or_flow(item_rest, lineno, label))
        return out, pos

    def _parse_map(pos: int, map_indent: int) -> tuple[dict[str, object], int]:
        out: dict[str, object] = {}
        while pos < len(tokens):
            lineno, indent, content, block_val = tokens[pos]
            if indent < map_indent:
                break
            if indent > map_indent:
                raise ValueError(f"Unexpected indentation at line {lineno} in {label}: {content!r}")
            if content == "-" or content.startswith("- "):
                break
            cpos = _find_unquoted_colon(content)
            if cpos == -1:
                raise ValueError(f"Malformed YAML mapping line {lineno} in {label}: {content!r}")
            key = _validate_yaml_key(content[:cpos], lineno, label)
            val_raw = content[cpos + 1 :].strip()
            pos += 1
            if block_val is not None:
                out[key] = block_val
            elif val_raw:
                out[key] = _parse_yaml_scalar_or_flow(val_raw, lineno, label)
            elif pos < len(tokens) and (
                tokens[pos][1] > map_indent
                or (tokens[pos][1] == map_indent and (tokens[pos][2] == "-" or tokens[pos][2].startswith("- ")))
            ):
                nested, pos = _parse_block(pos, tokens[pos][1])
                out[key] = nested
            else:
                out[key] = None
        return out, pos

    if tokens[0][1] != 0:
        raise ValueError(f"Top-level YAML key must start at column 0 in {label}")
    parsed, end_pos = _parse_map(0, 0)
    if end_pos != len(tokens):
        bad_ln, _, bad_c, _ = tokens[end_pos]
        raise ValueError(f"Unexpected trailing YAML token at line {bad_ln} in {label}: {bad_c!r}")
    if not parsed:
        raise ValueError(f"No top-level YAML keys found in {label}")
    return parsed


def validate_yaml_structure(text: str, label: str) -> dict[str, object]:
    if not text.strip():
        raise ValueError(f"YAML file is empty: {label}")
    if "\t" in text:
        raise ValueError(f"YAML file must not contain tab indentation: {label}")

    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        yaml = None

    if yaml is not None:
        try:
            parsed = yaml.safe_load(text)
        except Exception as exc:
            raise ValueError(f"Invalid YAML syntax in {label}: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"YAML top-level must be a mapping in {label}")
        return parsed

    return _fallback_parse_yaml_mapping(text, label)


def validate_github_actions_workflow(workflow_path: Path) -> dict[str, object]:
    if workflow_path.is_symlink():
        raise ValueError(f"Workflow file must not be a symlink: {workflow_path}")
    if not workflow_path.is_file():
        raise FileNotFoundError(f"Workflow file not found: {workflow_path}")

    text = workflow_path.read_text(encoding="utf-8")
    data = validate_yaml_structure(text, str(workflow_path))

    # Note: PyYAML (YAML 1.1) parses unquoted `on:` as boolean True
    has_on = ("on" in data) or (True in data)
    on_val = data.get("on", data.get(True))
    if not has_on or not isinstance(on_val, (dict, list, str)) or not on_val:
        raise ValueError(f"Workflow missing 'on' triggers: {workflow_path}")

    perms = data.get("permissions")
    if not isinstance(perms, dict) or perms != {"contents": "read"}:
        raise ValueError(
            f"Workflow must declare exact least-privilege 'permissions: {{contents: read}}', got {perms!r}: {workflow_path}"
        )

    jobs = data.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        raise ValueError(f"Workflow missing 'jobs': {workflow_path}")

    for job_name, job_cfg in jobs.items():
        if not isinstance(job_cfg, dict):
            raise ValueError(f"Invalid job '{job_name}' in {workflow_path}")
        if "services" in job_cfg:
            raise ValueError(f"Workflow job '{job_name}' must not require Docker 'services': {workflow_path}")
        if "permissions" in job_cfg:
            job_perms = job_cfg["permissions"]
            if not isinstance(job_perms, dict) or any(v not in ("read", "none") for v in job_perms.values()):
                raise ValueError(
                    f"Workflow job '{job_name}' permissions must not escalate beyond read/none, got {job_perms!r}: {workflow_path}"
                )

        steps = job_cfg.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"Workflow job '{job_name}' must define non-empty 'steps': {workflow_path}")

        run_cmds = [
            str(step.get("run", ""))
            for step in steps
            if isinstance(step, dict) and step.get("run") is not None
        ]
        has_install = any(re.search(r"(?m)\bnpm\s+(?:ci|install)\b", cmd) for cmd in run_cmds)
        has_test = any(
            re.search(r"(?m)(?:\bnpm\s+(?:test|run\s+test)\b|\bnode\s+--test\b|\bvitest\b|\bjest\b)", cmd)
            for cmd in run_cmds
        )
        if not has_install:
            raise ValueError(f"Workflow job '{job_name}' must include an 'npm ci' or 'npm install' step: {workflow_path}")
        if not has_test:
            raise ValueError(
                f"Workflow job '{job_name}' must include a test execution step (npm test / node --test / vitest / jest): {workflow_path}"
            )

    if "@bloodb/bloodb" not in text:
        raise ValueError(f"Workflow must reference '@bloodb/bloodb': {workflow_path}")

    return {"workflow": str(workflow_path), "valid": True}


def validate_example_manifests(repo_root: Path = REPO_ROOT) -> None:
    examples_root = repo_root / "examples"
    if not examples_root.is_dir():
        raise FileNotFoundError(f"examples directory not found: {examples_root}")

    for name in ("mongoose", "vitest", "jest"):
        pkg_path = examples_root / name / "package.json"
        if not pkg_path.is_file():
            raise FileNotFoundError(f"Missing {pkg_path}")
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        deps: dict[str, object] = {}
        for section in ("dependencies", "devDependencies"):
            sec = pkg.get(section)
            if isinstance(sec, dict):
                deps.update(sec)
        for req_dep in ("@bloodb/bloodb", "mongoose"):
            if req_dep not in deps:
                raise ValueError(f"{pkg_path} missing required dependency '{req_dep}'")
        scripts = pkg.get("scripts")
        if not isinstance(scripts, dict) or "test" not in scripts:
            raise ValueError(f"{pkg_path} missing 'scripts.test'")
        if name == "vitest":
            if "vitest" not in deps:
                raise ValueError(f"{pkg_path} missing required dependency 'vitest'")
            for req_script in ("test:threads", "test:forks"):
                if req_script not in scripts:
                    raise ValueError(f"{pkg_path} missing script '{req_script}'")
            threads_cfg = (examples_root / "vitest" / "vitest.config.mjs").read_text(encoding="utf-8")
            forks_cfg = (examples_root / "vitest" / "vitest.forks.config.mjs").read_text(encoding="utf-8")
            if not re.search(r'pool\s*:\s*["\']threads["\']', threads_cfg):
                raise ValueError("examples/vitest/vitest.config.mjs must configure pool: 'threads'")
            if not re.search(r'pool\s*:\s*["\']forks["\']', forks_cfg):
                raise ValueError("examples/vitest/vitest.forks.config.mjs must configure pool: 'forks'")
        if name == "jest":
            if "jest" not in deps:
                raise ValueError(f"{pkg_path} missing required dependency 'jest'")
            jest_cfg = (examples_root / "jest" / "jest.config.cjs").read_text(encoding="utf-8")
            if not re.search(r"maxWorkers\s*:\s*2\b", jest_cfg):
                raise ValueError("examples/jest/jest.config.cjs must configure maxWorkers: 2")

    req_txt = examples_root / "pymongo" / "requirements.txt"
    if not req_txt.is_file():
        raise FileNotFoundError(f"Missing {req_txt}")
    req_lines = [ln.strip() for ln in req_txt.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not any(re.match(r"^pymongo(?:[<>=!~].*)?$", ln) for ln in req_lines):
        raise ValueError(f"{req_txt} must pin 'pymongo'")

    gha_dir = examples_root / "github-actions"
    validate_github_actions_workflow(gha_dir / "ci.yml")
    gha_pkg_path = gha_dir / "package.json"
    if not gha_pkg_path.is_file():
        raise FileNotFoundError(f"Missing {gha_pkg_path}")
    gha_pkg = json.loads(gha_pkg_path.read_text(encoding="utf-8"))
    gha_deps: dict[str, object] = {}
    for section in ("dependencies", "devDependencies"):
        sec = gha_pkg.get(section)
        if isinstance(sec, dict):
            gha_deps.update(sec)
    if "@bloodb/bloodb" not in gha_deps:
        raise ValueError(f"{gha_pkg_path} missing required dependency '@bloodb/bloodb'")
    gha_scripts = gha_pkg.get("scripts")
    if not isinstance(gha_scripts, dict) or "test" not in gha_scripts:
        raise ValueError(f"{gha_pkg_path} missing 'scripts.test'")
    gha_lock = gha_dir / "package-lock.json"
    if not gha_lock.is_file():
        raise FileNotFoundError(f"Missing {gha_lock}")
    gha_test = gha_dir / "index.test.mjs"
    if not gha_test.is_file():
        raise FileNotFoundError(f"Missing {gha_test}")


class _ReleaseServerContext:
    def __init__(self, release_dir: Path, port: int, server: socketserver.TCPServer, requests_log: list[tuple[str, int]], lock: threading.Lock):
        self.release_dir = release_dir
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self._server = server
        self._requests_log = requests_log
        self._lock = lock

    def snapshot_requests(self) -> list[tuple[str, int]]:
        with self._lock:
            return list(self._requests_log)

    def clear_requests(self) -> None:
        with self._lock:
            self._requests_log.clear()


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


@contextmanager
def start_local_release_server(release_dir: Path) -> Iterator[_ReleaseServerContext]:
    sums_path = release_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        raise FileNotFoundError(f"SHA256SUMS.txt missing in {release_dir}")

    files: dict[str, tuple[bytes, str]] = {
        "/SHA256SUMS.txt": (sums_path.read_bytes(), "text/plain; charset=utf-8")
    }
    for entry in release_dir.iterdir():
        if entry.is_file() and entry.name.endswith(".tar.gz"):
            files[f"/{entry.name}"] = (entry.read_bytes(), "application/gzip")

    requests_log: list[tuple[str, int]] = []
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            req_path = self.path.split("?", 1)[0]
            item = files.get(req_path)
            status = 200 if item is not None else 404
            with lock:
                requests_log.append((req_path, status))
            if item is not None:
                body, ctype = item
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield _ReleaseServerContext(release_dir, port, server, requests_log, lock)
    finally:
        server.shutdown()
        server.server_close()


def _parse_ps_output(ps_stdout: str) -> list[tuple[int, int, str]]:
    procs: list[tuple[int, int, str]] = []
    for raw_line in ps_stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = re.match(r"^(\d+)\s+(\d+)\s+(.*)$", line)
        if not m:
            continue
        procs.append((int(m.group(1)), int(m.group(2)), m.group(3)))
    return procs


def snapshot_processes() -> dict[int, tuple[int, str]]:
    proc = subprocess.run(
        ["ps", "-e", "-ww", "-o", "pid=,ppid=,args="],
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ps failed (exit {proc.returncode}): {proc.stderr.strip()}")
    return {pid: (ppid, args) for pid, ppid, args in _parse_ps_output(proc.stdout)}


def _proc_environ_contains(pid: int, marker: str) -> bool:
    env_path = Path(f"/proc/{pid}/environ")
    try:
        raw = env_path.read_bytes()
    except OSError:
        return False
    return marker.encode("utf-8") in raw


def find_leaked_bloodb_processes(
    work_root: Path,
    before_pids: dict[int, tuple[int, str]] | None = None,
    after_pids: dict[int, tuple[int, str]] | None = None,
) -> list[tuple[int, int, str]]:
    after = after_pids if after_pids is not None else snapshot_processes()
    before_set = set(before_pids.keys()) if before_pids is not None else set()
    marker = str(work_root)
    leaked: list[tuple[int, int, str]] = []
    for pid, (ppid, args) in after.items():
        if pid == os.getpid():
            continue
        if "bloodb" not in args:
            continue
        if marker in args:
            leaked.append((pid, ppid, args))
            continue
        if pid not in before_set and _proc_environ_contains(pid, marker):
            leaked.append((pid, ppid, args))
    return leaked


def find_leaked_temp_dirs(tmp_dir: Path) -> list[Path]:
    if not tmp_dir.is_dir():
        return []
    return sorted(p for p in tmp_dir.iterdir() if p.name.startswith("bloodb-"))


def assert_clean_run_resources(work_root: Path, tmp_dir: Path, before_pids: dict[int, tuple[int, str]], label: str) -> None:
    # Always inspect and SIGKILL leaked bloodb processes BEFORE inspecting dirs or raising,
    # so a leaked temp dir never leaves orphan bloodb processes alive.
    leaked_procs = find_leaked_bloodb_processes(work_root, before_pids=before_pids)
    if leaked_procs:
        time.sleep(0.2)
        leaked_procs = find_leaked_bloodb_processes(work_root, before_pids=before_pids)
    if leaked_procs:
        for pid, _, _ in leaked_procs:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        # Wait briefly for kernel SIGKILL delivery (without reaping via waitpid,
        # so any caller-owned Popen.poll() still observes the exit status).
        kill_deadline = time.monotonic() + 1.0
        while time.monotonic() < kill_deadline:
            still_running = False
            for pid, _, _ in leaked_procs:
                stat_path = Path(f"/proc/{pid}/stat")
                if stat_path.exists():
                    try:
                        stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
                        rparen = stat_text.rfind(")")
                        state = stat_text[rparen + 2 : rparen + 3] if rparen != -1 else ""
                        if state != "Z":
                            still_running = True
                    except OSError:
                        pass
                else:
                    try:
                        os.kill(pid, 0)
                        still_running = True
                    except OSError:
                        pass
            if not still_running:
                break
            time.sleep(0.01)

    leaked_dirs = find_leaked_temp_dirs(tmp_dir)

    errors: list[str] = []
    if leaked_procs:
        errors.append(f"[{label}] Leaked bloodb child processes: {leaked_procs}")
    if leaked_dirs:
        errors.append(
            f"[{label}] Leaked bloodb-* temp directories in {tmp_dir}: {[p.name for p in leaked_dirs]}"
        )
    if errors:
        raise AssertionError("; ".join(errors))


@contextmanager
def _guarded_run_resources(work_root: Path, tmp_dir: Path, label: str) -> Iterator[None]:
    before_pids = snapshot_processes()
    exc_raised = False
    try:
        yield
    except BaseException:
        exc_raised = True
        try:
            assert_clean_run_resources(work_root, tmp_dir, before_pids, label)
        except AssertionError:
            pass
        raise
    finally:
        if not exc_raised:
            assert_clean_run_resources(work_root, tmp_dir, before_pids, label)


def parse_node_tap_counts(output: str, *, min_tests: int = 1) -> dict[str, int]:
    if re.search(r"(?im)^\s*(?:not\s+)?ok\s+\d+\b.*#\s*(?:SKIP|TODO)\b", output):
        raise ValueError("Silent skip/todo directive line detected in node --test TAP output")
    if re.search(r"(?m)^\s*not\s+ok\s+\d+\b", output):
        raise ValueError("Failing 'not ok' TAP line detected in node --test output")

    fields = ("tests", "pass", "fail", "cancelled", "skipped", "todo")
    counts: dict[str, int] = {}
    for field in fields:
        matches = re.findall(rf"(?m)^#\s+{field}\s+(\d+)\s*$", output)
        if not matches:
            raise ValueError(f"Missing TAP summary line '# {field} <N>' in node --test output")
        counts[field] = int(matches[-1])

    if counts["tests"] < min_tests:
        raise ValueError(f"Expected >= {min_tests} tests in node --test run, got {counts['tests']}")
    if counts["fail"] != 0 or counts["cancelled"] != 0:
        raise ValueError(f"node --test reported failures/cancellations: {counts}")
    if counts["skipped"] != 0 or counts["todo"] != 0:
        raise ValueError(f"Silent skip/todo detected in node --test output: {counts}")
    if counts["pass"] != counts["tests"]:
        raise ValueError(f"Not all node --test cases passed: {counts}")
    return counts


def _parse_jest_style_json_report(
    runner_label: str,
    report_path: Path,
    *,
    min_suites: int = 1,
    min_tests: int = 1,
    require_exact_suite_count: bool = True,
) -> dict[str, int]:
    if not report_path.is_file():
        raise FileNotFoundError(f"{runner_label} JSON report not found: {report_path}")
    data = json.loads(report_path.read_text(encoding="utf-8"))
    if data.get("success") is not True:
        raise ValueError(f"{runner_label} reported failure: {report_path}")

    total_suites = int(data.get("numTotalTestSuites", 0))
    passed_suites = int(data.get("numPassedTestSuites", 0))
    failed_suites = int(data.get("numFailedTestSuites", 0))
    pending_suites = int(data.get("numPendingTestSuites", 0))
    if total_suites < min_suites:
        raise ValueError(
            f"{runner_label} suite count violation: total_suites={total_suites} < min_suites={min_suites}"
        )
    if passed_suites != total_suites or failed_suites != 0 or pending_suites != 0:
        raise ValueError(
            f"{runner_label} suite skip/failure violation: total={total_suites}, passed={passed_suites}, "
            f"failed={failed_suites}, pending={pending_suites}"
        )

    total = int(data.get("numTotalTests", 0))
    passed = int(data.get("numPassedTests", 0))
    failed = int(data.get("numFailedTests", 0))
    pending = int(data.get("numPendingTests", 0))
    todo = int(data.get("numTodoTests", 0))
    if total < min_tests:
        raise ValueError(f"{runner_label} executed {total} tests < min_tests={min_tests} (report={report_path})")
    if failed != 0 or pending != 0 or todo != 0 or passed != total:
        raise ValueError(
            f"{runner_label} test count/skip violation: total={total}, passed={passed}, failed={failed}, pending={pending}, todo={todo}"
        )

    test_results = data.get("testResults")
    if not isinstance(test_results, list) or len(test_results) < min_suites:
        raise ValueError(
            f"{runner_label} testResults file count violation: expected >= {min_suites}, got {len(test_results) if isinstance(test_results, list) else type(test_results).__name__}"
        )
    if require_exact_suite_count and len(test_results) != total_suites:
        raise ValueError(
            f"{runner_label} testResults length mismatch: expected {total_suites}, got {len(test_results)}"
        )
    if not require_exact_suite_count and total_suites < len(test_results):
        raise ValueError(
            f"{runner_label} numTotalTestSuites ({total_suites}) < len(testResults) ({len(test_results)})"
        )

    assertion_count = 0
    for suite in test_results:
        if not isinstance(suite, dict) or suite.get("status") != "passed":
            raise ValueError(f"Non-passed {runner_label} suite: {suite}")
        assertions = suite.get("assertionResults")
        if not isinstance(assertions, list) or not assertions:
            raise ValueError(f"{runner_label} suite has empty assertionResults: {suite}")
        for assertion in assertions:
            if not isinstance(assertion, dict):
                raise ValueError(f"Invalid {runner_label} assertion entry: {assertion}")
            status = assertion.get("status")
            if status in ("skipped", "pending", "todo", "disabled", "failed") or status != "passed":
                raise ValueError(f"Non-passed {runner_label} assertion: {assertion}")
            assertion_count += 1

    if assertion_count != total:
        raise ValueError(
            f"{runner_label} assertionResults total ({assertion_count}) != numTotalTests ({total})"
        )

    return {"suites": len(test_results), "total": total, "passed": passed}


def parse_vitest_json_report(report_path: Path, *, min_suites: int = 1, min_tests: int = 1) -> dict[str, int]:
    return _parse_jest_style_json_report(
        "Vitest",
        report_path,
        min_suites=min_suites,
        min_tests=min_tests,
        require_exact_suite_count=False,
    )


def parse_jest_json_report(report_path: Path, *, min_suites: int = 1, min_tests: int = 1) -> dict[str, int]:
    return _parse_jest_style_json_report(
        "Jest",
        report_path,
        min_suites=min_suites,
        min_tests=min_tests,
        require_exact_suite_count=True,
    )


def parse_unittest_output(output: str, *, min_tests: int = 1) -> dict[str, int]:
    if re.search(r"(?m)\.\.\.\s+(?:skipped|expected failure|unexpected success)\b", output):
        raise ValueError("Skipped/expected-failure/unexpected-success test detected in unittest output")
    m = re.search(r"(?ms)^Ran (\d+) tests? in [^\n]+\n\n([^\n]+)", output)
    if not m:
        raise ValueError("Missing 'Ran <N> tests in ...' + status line in unittest output")
    count = int(m.group(1))
    status_line = m.group(2).strip()
    if count < min_tests:
        raise ValueError(f"Expected >= {min_tests} unittest cases, got {count}")
    if status_line != "OK":
        raise ValueError(f"Expected unittest status line 'OK' with 0 skips, got {status_line!r}")
    return {"total": count, "passed": count}


def _copy_example_tree(src_dir: Path, dst_dir: Path) -> None:
    shutil.copytree(
        src_dir,
        dst_dir,
        ignore=shutil.ignore_patterns("node_modules", ".venv", "__pycache__", "*.pyc"),
    )


def _rewrite_package_json_bloodb_dep(pkg_json_path: Path, spec: str) -> None:
    pkg = json.loads(pkg_json_path.read_text(encoding="utf-8"))
    replaced = False
    for section in ("dependencies", "devDependencies"):
        sec = pkg.get(section)
        if isinstance(sec, dict) and "@bloodb/bloodb" in sec:
            sec["@bloodb/bloodb"] = spec
            replaced = True
    if not replaced:
        raise ValueError(f"Could not find '@bloodb/bloodb' dependency in {pkg_json_path}")
    pkg_json_path.write_text(json.dumps(pkg, indent=2) + "\n", encoding="utf-8")


def _locate_downloaded_binary(proj_dir: Path, home_dir: Path, version: str, host_platform: str) -> Path:
    candidates = [
        proj_dir / "node_modules" / "@bloodb" / "bloodb" / "vendor" / f"bloodb-{host_platform}",
        home_dir / ".cache" / "bloodb" / f"v{version}" / f"bloodb-{host_platform}",
    ]
    for cand in candidates:
        if not cand.is_symlink() and cand.is_file() and os.access(cand, os.X_OK):
            return cand
    raise RuntimeError(
        f"Downloaded bloodb binary not found or not executable in {[str(c) for c in candidates]}"
    )


def _assert_binary_provenance(bin_path: Path, expected_sha256: str | None, label: str) -> None:
    if expected_sha256 is None:
        return
    actual = _sha256_file(bin_path)
    if actual != expected_sha256:
        raise AssertionError(
            f"[{label}] Extracted binary {bin_path} SHA-256 mismatch: expected {expected_sha256}, got {actual}"
        )


def _wait_process_group_gone(proc: subprocess.Popen[str], timeout_s: float) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        # Reap the direct child so it does not keep the process group alive as a zombie.
        proc.poll()
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            # Process group still exists with at least one member; keep polling until deadline.
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _kill_process_group(
    proc: subprocess.Popen[str],
    *,
    term_timeout: float = 2.0,
    kill_timeout: float = 2.0,
) -> bool:
    if os.name != "nt":
        gone = False
        try:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                proc.poll()
                gone = True
                return True
            except PermissionError:
                pass
            if _wait_process_group_gone(proc, term_timeout):
                gone = True
                return True
        finally:
            if not gone:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    proc.poll()
                    gone = True
                except PermissionError:
                    pass
                if not gone:
                    gone = _wait_process_group_gone(proc, kill_timeout)
                if proc.poll() is None:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
        return gone
    else:
        proc.terminate()
        try:
            proc.wait(timeout=term_timeout)
            return True
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=kill_timeout)
                return True
            except subprocess.TimeoutExpired:
                return False


def _run_checked(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    label: str,
    timeout: float = 240,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=(os.name != "nt"),
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_process_group(proc)
        drain_out = ""
        drain_err = ""
        try:
            drain_out, drain_err = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        exc_out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        exc_err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        out_s = drain_out or exc_out
        err_s = drain_err or exc_err
        raise RuntimeError(
            f"[{label}] Command {' '.join(cmd)} timed out after {timeout}s:\n"
            f"--- stdout ---\n{out_s}\n--- stderr ---\n{err_s}"
        ) from exc
    except BaseException:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=3)
        except Exception:
            pass
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        raise

    if proc.returncode != 0:
        raise RuntimeError(
            f"[{label}] Command {' '.join(cmd)} failed (exit {proc.returncode}):\n"
            f"--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
        )
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _install_node_example(
    ex_name: str,
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
    expected_sha256: str | None = None,
    use_npm_ci: bool = False,
    rewrite_dep: bool = True,
) -> tuple[Path, Path, Path, Path, dict[str, str]]:
    ex_root = work_root / ex_name
    proj_dir = ex_root / "project"
    home_dir = ex_root / "home"
    cache_dir = ex_root / "npm-cache"
    tmp_dir = ex_root / "tmpdir"
    home_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    _copy_example_tree(repo_root / "examples" / ex_name, proj_dir)
    if rewrite_dep:
        _rewrite_package_json_bloodb_dep(proj_dir / "package.json", dep_spec)
        if not use_npm_ci:
            (proj_dir / "package-lock.json").unlink(missing_ok=True)

    env = build_clean_env(
        home_dir,
        tmp_dir,
        cache_dir,
        download_base_url=server_ctx.base_url if server_ctx is not None else None,
        allow_insecure=server_ctx is not None,
    )
    # Explicitly test postinstall binary materialization (works on npm <=11 and npm 12+).
    install_env = {
        **env,
        "npm_config_ignore_scripts": "false",
        "npm_config_dangerously_allow_all_scripts": "true",
    }

    if server_ctx is not None:
        server_ctx.clear_requests()

    install_cmd = ["npm", "ci" if use_npm_ci else "install", "--no-audit", "--no-fund"]
    _run_checked(
        install_cmd,
        cwd=proj_dir,
        env=install_env,
        label=f"{ex_name}:npm-{'ci' if use_npm_ci else 'install'}",
    )

    vendor_bin = proj_dir / "node_modules" / "@bloodb" / "bloodb" / "vendor" / f"bloodb-{host_platform}"
    if vendor_bin.is_symlink() or not vendor_bin.is_file() or not os.access(vendor_bin, os.X_OK):
        raise AssertionError(
            f"[{ex_name}] Expected postinstall to materialize executable {vendor_bin} before CLI invocation"
        )
    _assert_binary_provenance(vendor_bin, expected_sha256, f"{ex_name}:postinstall")

    if server_ctx is not None:
        reqs = server_ctx.snapshot_requests()
        expected_tarball = f"/bloodb-v{version}-{host_platform}.tar.gz"
        if ("/SHA256SUMS.txt", 200) not in reqs or (expected_tarball, 200) not in reqs:
            raise AssertionError(
                f"[{ex_name}] postinstall download did not come from local release HTTP server; requests={reqs}"
            )

    ver_proc = _run_checked(
        ["npx", "--no-install", "bloodb", "--version"],
        cwd=proj_dir,
        env=env,
        label=f"{ex_name}:cli-version",
    )
    got_ver = ver_proc.stdout.strip()
    expected_ver = f"bloodb {version}"
    if got_ver != expected_ver:
        raise AssertionError(f"[{ex_name}] Expected '{expected_ver}', got {got_ver!r}")

    return proj_dir, home_dir, tmp_dir, vendor_bin, env


def run_lazy_download_install_check(
    *,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext,
    expected_sha256: str,
) -> dict[str, object]:
    """Verify scripts-disabled / BLOODB_SKIP_DOWNLOAD=1 defers download until lazy first-run CLI/runtime."""
    ex_root = work_root / "lazy-download-check"
    proj_dir = ex_root / "project"
    home_dir = ex_root / "home"
    cache_dir = ex_root / "npm-cache"
    tmp_dir = ex_root / "tmpdir"
    proj_dir.mkdir(parents=True, exist_ok=True)
    home_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    (proj_dir / "package.json").write_text(
        json.dumps(
            {
                "name": "bloodb-lazy-download-check",
                "version": "1.0.0",
                "private": True,
                "dependencies": {"@bloodb/bloodb": dep_spec},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    base_env = build_clean_env(
        home_dir,
        tmp_dir,
        cache_dir,
        download_base_url=server_ctx.base_url,
        allow_insecure=True,
    )
    skip_env = {**base_env, "BLOODB_SKIP_DOWNLOAD": "1"}

    server_ctx.clear_requests()
    _run_checked(
        ["npm", "install", "--no-audit", "--no-fund", "--ignore-scripts"],
        cwd=proj_dir,
        env=skip_env,
        label="lazy-install:npm-install-skip",
    )

    vendor_bin = proj_dir / "node_modules" / "@bloodb" / "bloodb" / "vendor" / f"bloodb-{host_platform}"
    cache_bin = home_dir / ".cache" / "bloodb" / f"v{version}" / f"bloodb-{host_platform}"
    if vendor_bin.exists() or cache_bin.exists():
        raise AssertionError(
            f"[lazy-install] Expected vendor/ and cache/ empty after scripts-disabled install, found {vendor_bin.exists()}/{cache_bin.exists()}"
        )
    if server_ctx.snapshot_requests():
        raise AssertionError(
            f"[lazy-install] Unexpected HTTP requests during scripts-disabled install: {server_ctx.snapshot_requests()}"
        )

    ver_proc = _run_checked(
        ["npx", "--no-install", "bloodb", "--version"],
        cwd=proj_dir,
        env=base_env,
        label="lazy-install:cli-first-run",
    )
    if ver_proc.stdout.strip() != f"bloodb {version}":
        raise AssertionError(f"[lazy-install] Expected 'bloodb {version}', got {ver_proc.stdout.strip()!r}")

    reqs = server_ctx.snapshot_requests()
    expected_tarball = f"/bloodb-v{version}-{host_platform}.tar.gz"
    if ("/SHA256SUMS.txt", 200) not in reqs or (expected_tarball, 200) not in reqs:
        raise AssertionError(f"[lazy-install] Lazy first-run did not download from local release server: {reqs}")

    downloaded = _locate_downloaded_binary(proj_dir, home_dir, version, host_platform)
    _assert_binary_provenance(downloaded, expected_sha256, "lazy-install")
    return {"install_modes": ["postinstall", "lazy-first-run"], "sha256": expected_sha256}


def _run_worker_lifecycle_probe(
    ex_name: str,
    *,
    runner: str,
    work_root: Path,
    proj_dir: Path,
    tmp_dir: Path,
    env: dict[str, str],
) -> None:
    """Verify distinct parallel workers, auto temp-dir cleanup, and zero process leaks for Vitest/Jest."""
    tests_dir = proj_dir / "tests"
    ext = "cjs" if runner == "jest" else "mjs"
    probe_a = tests_dir / f"_lifecycle_probe_a.test.{ext}"
    probe_b = tests_dir / f"_lifecycle_probe_b.test.{ext}"
    record_dir = proj_dir / f"_probe_records_{runner}"
    record_dir.mkdir(parents=True, exist_ok=True)

    def _make_probe_js(is_cjs: bool, runner_kind: str, db_suffix: str, peer_suffix: str) -> str:
        if is_cjs:
            return (
                'const fs = require("node:fs");\n'
                'const os = require("node:os");\n'
                'const path = require("node:path");\n'
                'const { start } = require("@bloodb/bloodb");\n'
                f'describe("lifecycle {db_suffix}", () => {{\n'
                '  let db;\n'
                '  beforeAll(async () => {\n'
                '    db = await start({ inMemory: false });\n'
                '  });\n'
                '  afterAll(async () => {\n'
                '    if (db) await db.stop();\n'
                '  });\n'
                '  test("creates auto temp dir inside TMPDIR on distinct worker and responds on /health", async () => {\n'
                '    expect(db.storageMode).toBe("disk");\n'
                '    expect(fs.existsSync(db.dataDir)).toBe(true);\n'
                '    expect(path.basename(db.dataDir).startsWith("bloodb-")).toBe(true);\n'
                '    const tmpPrefix = path.resolve(os.tmpdir()) + path.sep;\n'
                '    expect(path.resolve(db.dataDir).startsWith(tmpPrefix)).toBe(true);\n'
                '    const recDir = process.env.BLOODB_PROBE_RECORD_DIR;\n'
                f'    fs.writeFileSync(path.join(recDir, "{db_suffix}.json"), JSON.stringify({{ workerId: process.pid, pid: process.pid, dataDir: db.dataDir }}));\n'
                f'    const peerPath = path.join(recDir, "{peer_suffix}.json");\n'
                '    const deadline = Date.now() + 5000;\n'
                '    while (!fs.existsSync(peerPath) && Date.now() < deadline) {\n'
                '      await new Promise((r) => setTimeout(r, 25));\n'
                '    }\n'
                '    expect(fs.existsSync(peerPath)).toBe(true);\n'
                '    const res = await fetch(db.httpUrl + "/health").then((r) => r.json());\n'
                '    expect(res.ok).toBe(true);\n'
                '  });\n'
                '});\n'
            )
        return (
            'import fs from "node:fs";\n'
            'import os from "node:os";\n'
            'import path from "node:path";\n'
            'import { isMainThread, threadId } from "node:worker_threads";\n'
            'import { afterAll, beforeAll, describe, expect, it } from "vitest";\n'
            'import { start } from "@bloodb/bloodb";\n'
            f'describe("lifecycle {runner_kind} {db_suffix}", () => {{\n'
            '  let db;\n'
            '  beforeAll(async () => {\n'
            '    db = await start({ inMemory: false });\n'
            '  });\n'
            '  afterAll(async () => {\n'
            '    if (db) await db.stop();\n'
            '  });\n'
            '  it("creates auto temp dir inside TMPDIR on distinct worker and responds on /health", async () => {\n'
            '    expect(db.storageMode).toBe("disk");\n'
            '    expect(fs.existsSync(db.dataDir)).toBe(true);\n'
            '    expect(path.basename(db.dataDir).startsWith("bloodb-")).toBe(true);\n'
            '    const tmpPrefix = path.resolve(os.tmpdir()) + path.sep;\n'
            '    expect(path.resolve(db.dataDir).startsWith(tmpPrefix)).toBe(true);\n'
            '    const recDir = process.env.BLOODB_PROBE_RECORD_DIR;\n'
            '    const workerId = isMainThread ? process.pid : threadId;\n'
            f'    fs.writeFileSync(path.join(recDir, "{db_suffix}.json"), JSON.stringify({{ workerId, pid: process.pid, dataDir: db.dataDir }}));\n'
            f'    const peerPath = path.join(recDir, "{peer_suffix}.json");\n'
            '    const deadline = Date.now() + 5000;\n'
            '    while (!fs.existsSync(peerPath) && Date.now() < deadline) {\n'
            '      await new Promise((r) => setTimeout(r, 25));\n'
            '    }\n'
            '    expect(fs.existsSync(peerPath)).toBe(true);\n'
            '    const res = await fetch(db.httpUrl + "/health").then((r) => r.json());\n'
            '    expect(res.ok).toBe(true);\n'
            '  });\n'
            '});\n'
        )

    is_cjs = runner == "jest"
    probe_a.write_text(_make_probe_js(is_cjs, runner, "a", "b"), encoding="utf-8")
    probe_b.write_text(_make_probe_js(is_cjs, runner, "b", "a"), encoding="utf-8")
    probe_env = {**env, "BLOODB_PROBE_RECORD_DIR": str(record_dir)}

    try:
        with _guarded_run_resources(work_root, tmp_dir, f"{ex_name}:lifecycle-{runner}"):
            if runner == "vitest-threads":
                report = proj_dir / "probe-vitest-threads.json"
                _run_checked(
                    [
                        "npx",
                        "--no-install",
                        "vitest",
                        "run",
                        "--config",
                        "vitest.config.mjs",
                        "_lifecycle_probe_",
                        "--reporter=json",
                        "--outputFile",
                        str(report),
                    ],
                    cwd=proj_dir,
                    env=probe_env,
                    label=f"{ex_name}:lifecycle-threads",
                )
                parse_vitest_json_report(report, min_suites=2, min_tests=2)
            elif runner == "vitest-forks":
                report = proj_dir / "probe-vitest-forks.json"
                _run_checked(
                    [
                        "npx",
                        "--no-install",
                        "vitest",
                        "run",
                        "--config",
                        "vitest.forks.config.mjs",
                        "_lifecycle_probe_",
                        "--reporter=json",
                        "--outputFile",
                        str(report),
                    ],
                    cwd=proj_dir,
                    env=probe_env,
                    label=f"{ex_name}:lifecycle-forks",
                )
                parse_vitest_json_report(report, min_suites=2, min_tests=2)
            elif runner == "jest":
                report = proj_dir / "probe-jest.json"
                _run_checked(
                    [
                        "npx",
                        "--no-install",
                        "jest",
                        "--maxWorkers=2",
                        "--testPathPattern=_lifecycle_probe_",
                        "--json",
                        "--outputFile",
                        str(report),
                    ],
                    cwd=proj_dir,
                    env=probe_env,
                    label=f"{ex_name}:lifecycle-jest",
                )
                parse_jest_json_report(report, min_suites=2, min_tests=2)
            else:
                raise ValueError(f"Unknown lifecycle probe runner: {runner}")

            rec_a = json.loads((record_dir / "a.json").read_text(encoding="utf-8"))
            rec_b = json.loads((record_dir / "b.json").read_text(encoding="utf-8"))
            if rec_a["dataDir"] == rec_b["dataDir"]:
                raise AssertionError(f"[{runner}] Expected distinct auto dataDirs, got {rec_a['dataDir']}")
            if rec_a["workerId"] == rec_b["workerId"]:
                raise AssertionError(
                    f"[{runner}] Expected 2 distinct parallel workers, got identical workerId={rec_a['workerId']}"
                )
            if runner in ("vitest-forks", "jest") and rec_a["pid"] == rec_b["pid"]:
                raise AssertionError(
                    f"[{runner}] Expected 2 distinct worker PIDs, got identical pid={rec_a['pid']}"
                )
    finally:
        probe_a.unlink(missing_ok=True)
        probe_b.unlink(missing_ok=True)
        shutil.rmtree(record_dir, ignore_errors=True)


def _run_vitest_forks_implicit_cleanup_probe(
    *,
    work_root: Path,
    proj_dir: Path,
    tmp_dir: Path,
    env: dict[str, str],
) -> None:
    """Verify Vitest pool:'forks' cleans up bloodb + temp dir on worker process exit even if db.stop() is omitted."""
    probe = proj_dir / "tests" / "_implicit_forks_probe.test.mjs"
    probe.write_text(
        'import fs from "node:fs";\n'
        'import path from "node:path";\n'
        'import { describe, expect, it } from "vitest";\n'
        'import { start } from "@bloodb/bloodb";\n'
        'describe("vitest forks implicit exit cleanup", () => {\n'
        '  it("cleans up disk bloodb when db.stop() is omitted in a forked worker", async () => {\n'
        '    const db = await start({ inMemory: false });\n'
        '    expect(fs.existsSync(db.dataDir)).toBe(true);\n'
        '    expect(path.basename(db.dataDir).startsWith("bloodb-")).toBe(true);\n'
        '    const res = await fetch(db.httpUrl + "/health").then((r) => r.json());\n'
        '    expect(res.ok).toBe(true);\n'
        '  });\n'
        '});\n',
        encoding="utf-8",
    )
    report = proj_dir / "probe-vitest-forks-implicit.json"
    try:
        with _guarded_run_resources(work_root, tmp_dir, "vitest:forks-implicit-exit"):
            _run_checked(
                [
                    "npx",
                    "--no-install",
                    "vitest",
                    "run",
                    "--config",
                    "vitest.forks.config.mjs",
                    "_implicit_forks_probe",
                    "--reporter=json",
                    "--outputFile",
                    str(report),
                ],
                cwd=proj_dir,
                env=env,
                label="vitest:forks-implicit-exit",
            )
            parse_vitest_json_report(report, min_suites=1, min_tests=1)
    finally:
        probe.unlink(missing_ok=True)
        report.unlink(missing_ok=True)


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
            rparen = stat_text.rfind(")")
            state = stat_text[rparen + 2 : rparen + 3] if rparen != -1 else ""
            return state != "Z"
        except OSError:
            pass
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _kill_pid_and_wait(pid: int | None, timeout: float = 2.0) -> None:
    if pid is None or pid <= 0:
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            return
        time.sleep(0.02)


def _cleanup_supervised_proc(
    proc: subprocess.Popen[str],
    db_pid: int | None,
    data_dir: Path | None,
) -> None:
    if os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        _wait_process_group_gone(proc, 2.0)
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass
    _kill_pid_and_wait(db_pid)
    if data_dir is not None:
        shutil.rmtree(data_dir, ignore_errors=True)
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def _wait_for_ready_json_file(
    proc: subprocess.Popen[str],
    ready_file: Path,
    label: str,
    timeout: float = 25.0,
) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ready_file.is_file():
            try:
                raw = ready_file.read_text(encoding="utf-8")
                if raw.strip():
                    data = json.loads(raw)
                    if isinstance(data, dict):
                        return data
            except (OSError, json.JSONDecodeError):
                pass
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=3)
            raise RuntimeError(
                f"[{label}] Runner exited (rc={proc.returncode}) before writing {ready_file}:\n"
                f"--- stdout ---\n{out}\n--- stderr ---\n{err}"
            )
        time.sleep(0.025)

    _kill_process_group(proc)
    try:
        out, err = proc.communicate(timeout=3)
    except subprocess.TimeoutExpired:
        out, err = "", ""
    raise RuntimeError(
        f"[{label}] Timed out after {timeout}s waiting for {ready_file}:\n"
        f"--- stdout ---\n{out}\n--- stderr ---\n{err}"
    )


def _validate_probe_db_ready(
    info: dict[str, object],
    tmp_dir: Path,
    label: str,
) -> tuple[int, Path]:
    db_pid = int(info["dbPid"])  # type: ignore[arg-type]
    data_dir = Path(str(info["dataDir"]))
    if not _is_pid_alive(db_pid):
        raise AssertionError(f"[{label}] Expected bloodb dbPid={db_pid} to be alive before SIGTERM")
    if not data_dir.is_dir():
        raise AssertionError(f"[{label}] Expected auto dataDir to exist before SIGTERM: {data_dir}")
    if not data_dir.name.startswith("bloodb-"):
        raise AssertionError(f"[{label}] Expected auto bloodb-* dataDir, got {data_dir}")
    if not str(data_dir.resolve()).startswith(str(tmp_dir.resolve()) + os.sep):
        raise AssertionError(f"[{label}] Expected auto dataDir inside {tmp_dir}, got {data_dir}")
    return db_pid, data_dir


def _run_vitest_forks_sigterm_probe(
    *,
    work_root: Path,
    proj_dir: Path,
    tmp_dir: Path,
    env: dict[str, str],
) -> None:
    """Verify external SIGTERM to a real Vitest pool:'forks' worker delivers SIGTERM to @bloodb/bloodb, stopping bloodb and deleting dataDir."""
    probe = proj_dir / "tests" / "_sigterm_forks_probe.test.mjs"
    ready_file = tmp_dir / "_vitest_forks_sigterm_ready.json"
    ready_tmp = tmp_dir / "_vitest_forks_sigterm_ready.json.tmp"
    probe.write_text(
        'import fs from "node:fs";\n'
        'import { describe, it } from "vitest";\n'
        'import { start } from "@bloodb/bloodb";\n'
        'describe("vitest forks worker sigterm", () => {\n'
        '  it("awaits external SIGTERM", async () => {\n'
        '    const db = await start({ inMemory: false });\n'
        f'    const readyTmp = {json.dumps(str(ready_tmp))};\n'
        f'    const readyFile = {json.dumps(str(ready_file))};\n'
        '    fs.writeFileSync(readyTmp, JSON.stringify({ workerPid: process.pid, dbPid: db.pid, dataDir: db.dataDir }));\n'
        '    fs.renameSync(readyTmp, readyFile);\n'
        '    await new Promise((resolve) => setTimeout(resolve, 30000));\n'
        '  }, 35000);\n'
        '});\n',
        encoding="utf-8",
    )
    try:
        with _guarded_run_resources(work_root, tmp_dir, "vitest:forks-sigterm"):
            proc = subprocess.Popen(
                [
                    "npx",
                    "--no-install",
                    "vitest",
                    "run",
                    "--config",
                    "vitest.forks.config.mjs",
                    "_sigterm_forks_probe",
                ],
                cwd=str(proj_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=(os.name != "nt"),
            )
            db_pid: int | None = None
            data_dir: Path | None = None
            try:
                info = _wait_for_ready_json_file(proc, ready_file, "vitest:forks-sigterm")
                worker_pid = int(info["workerPid"])  # type: ignore[arg-type]
                if worker_pid == proc.pid:
                    raise AssertionError(
                        f"[vitest:forks-sigterm] Expected forked workerPid != runner pid ({proc.pid})"
                    )
                db_pid, data_dir = _validate_probe_db_ready(info, tmp_dir, "vitest:forks-sigterm")

                os.kill(worker_pid, signal.SIGTERM)
                rc = proc.wait(timeout=10.0)
                if rc == 0:
                    raise AssertionError("[vitest:forks-sigterm] Expected non-zero Vitest exit after worker SIGTERM")

                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    if not _is_pid_alive(db_pid):
                        break
                    time.sleep(0.02)
                else:
                    raise AssertionError(
                        f"[vitest:forks-sigterm] bloodb child pid={db_pid} survived forked worker SIGTERM"
                    )

                dir_deadline = time.monotonic() + 1.0
                while time.monotonic() < dir_deadline:
                    if not data_dir.exists():
                        break
                    time.sleep(0.02)
                if data_dir.exists():
                    raise AssertionError(
                        f"[vitest:forks-sigterm] Auto dataDir survived forked worker SIGTERM: {data_dir}"
                    )
            finally:
                _cleanup_supervised_proc(proc, db_pid, data_dir)
                ready_file.unlink(missing_ok=True)
                ready_tmp.unlink(missing_ok=True)
    finally:
        probe.unlink(missing_ok=True)
        ready_file.unlink(missing_ok=True)
        ready_tmp.unlink(missing_ok=True)


def _run_vitest_threads_sigterm_probe(
    *,
    work_root: Path,
    proj_dir: Path,
    tmp_dir: Path,
    env: dict[str, str],
) -> None:
    """Verify Vitest pool:'threads' worker_threads do NOT handle parent SIGTERM (confirming mandatory afterAll db.stop())."""
    probe = proj_dir / "tests" / "_sigterm_threads_probe.test.mjs"
    ready_file = tmp_dir / "_vitest_threads_sigterm_ready.json"
    ready_tmp = tmp_dir / "_vitest_threads_sigterm_ready.json.tmp"
    probe.write_text(
        'import fs from "node:fs";\n'
        'import { isMainThread, threadId } from "node:worker_threads";\n'
        'import { describe, it } from "vitest";\n'
        'import { start } from "@bloodb/bloodb";\n'
        'describe("vitest threads sigterm", () => {\n'
        '  it("awaits external parent SIGTERM", async () => {\n'
        '    const db = await start({ inMemory: false });\n'
        f'    const readyTmp = {json.dumps(str(ready_tmp))};\n'
        f'    const readyFile = {json.dumps(str(ready_file))};\n'
        '    fs.writeFileSync(readyTmp, JSON.stringify({ parentPid: process.pid, isMainThread, threadId, dbPid: db.pid, dataDir: db.dataDir }));\n'
        '    fs.renameSync(readyTmp, readyFile);\n'
        '    await new Promise((resolve) => setTimeout(resolve, 30000));\n'
        '  }, 35000);\n'
        '});\n',
        encoding="utf-8",
    )
    try:
        with _guarded_run_resources(work_root, tmp_dir, "vitest:threads-sigterm"):
            proc = subprocess.Popen(
                [
                    "npx",
                    "--no-install",
                    "vitest",
                    "run",
                    "--config",
                    "vitest.config.mjs",
                    "_sigterm_threads_probe",
                ],
                cwd=str(proj_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=(os.name != "nt"),
            )
            db_pid: int | None = None
            data_dir: Path | None = None
            try:
                info = _wait_for_ready_json_file(proc, ready_file, "vitest:threads-sigterm")
                if info.get("isMainThread") is not False:
                    raise AssertionError(
                        f"[vitest:threads-sigterm] Expected worker_thread (isMainThread=false), got {info}"
                    )
                parent_pid = int(info["parentPid"])  # type: ignore[arg-type]
                db_pid, data_dir = _validate_probe_db_ready(info, tmp_dir, "vitest:threads-sigterm")

                os.kill(parent_pid, signal.SIGTERM)
                rc = proc.wait(timeout=10.0)
                if rc == 0:
                    raise AssertionError("[vitest:threads-sigterm] Expected non-zero Vitest exit after SIGTERM")

                # Worker threads do not receive main-process POSIX signals, so bloodb + dataDir survive
                # unless afterAll(() => db.stop()) runs.
                time.sleep(0.3)
                if not _is_pid_alive(db_pid):
                    raise AssertionError(
                        f"[vitest:threads-sigterm] Expected bloodb pid={db_pid} to remain running when worker_thread skips SIGTERM cleanup"
                    )
                if not data_dir.is_dir():
                    raise AssertionError(
                        f"[vitest:threads-sigterm] Expected dataDir to remain when worker_thread skips SIGTERM cleanup: {data_dir}"
                    )
            finally:
                _cleanup_supervised_proc(proc, db_pid, data_dir)
                ready_file.unlink(missing_ok=True)
                ready_tmp.unlink(missing_ok=True)
    finally:
        probe.unlink(missing_ok=True)
        ready_file.unlink(missing_ok=True)
        ready_tmp.unlink(missing_ok=True)


def _run_jest_worker_sigterm_probe(
    *,
    work_root: Path,
    proj_dir: Path,
    tmp_dir: Path,
    env: dict[str, str],
) -> None:
    """Verify Jest jest-environment-node's sandboxed process does NOT deliver SIGTERM to @bloodb/bloodb (confirming mandatory afterAll db.stop())."""
    probe = proj_dir / "tests" / "_sigterm_jest_probe.test.cjs"
    ready_file = tmp_dir / "_jest_worker_sigterm_ready.json"
    ready_tmp = tmp_dir / "_jest_worker_sigterm_ready.json.tmp"
    probe.write_text(
        'const fs = require("node:fs");\n'
        'const { start } = require("@bloodb/bloodb");\n'
        'test("awaits external worker SIGTERM", async () => {\n'
        '  const db = await start({ inMemory: false });\n'
        f'  const readyTmp = {json.dumps(str(ready_tmp))};\n'
        f'  const readyFile = {json.dumps(str(ready_file))};\n'
        '  fs.writeFileSync(readyTmp, JSON.stringify({ workerPid: process.pid, dbPid: db.pid, dataDir: db.dataDir }));\n'
        '  fs.renameSync(readyTmp, readyFile);\n'
        '  await new Promise((resolve) => setTimeout(resolve, 30000));\n'
        '}, 35000);\n',
        encoding="utf-8",
    )
    try:
        with _guarded_run_resources(work_root, tmp_dir, "jest:worker-sigterm"):
            proc = subprocess.Popen(
                [
                    "npx",
                    "--no-install",
                    "jest",
                    "--maxWorkers=2",
                    "--testPathPattern=_sigterm_jest_probe",
                ],
                cwd=str(proj_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=(os.name != "nt"),
            )
            db_pid: int | None = None
            data_dir: Path | None = None
            try:
                info = _wait_for_ready_json_file(proc, ready_file, "jest:worker-sigterm")
                worker_pid = int(info["workerPid"])  # type: ignore[arg-type]
                if worker_pid == proc.pid:
                    raise AssertionError(
                        f"[jest:worker-sigterm] Expected workerPid != runner pid ({proc.pid})"
                    )
                db_pid, data_dir = _validate_probe_db_ready(info, tmp_dir, "jest:worker-sigterm")

                os.kill(worker_pid, signal.SIGTERM)
                rc = proc.wait(timeout=10.0)
                if rc == 0:
                    raise AssertionError("[jest:worker-sigterm] Expected non-zero Jest exit after worker SIGTERM")

                # jest-environment-node sandboxes `process` in a VM EventEmitter, so real OS SIGTERM
                # does not reach @bloodb/bloodb's listener and explicit afterAll db.stop() is mandatory.
                time.sleep(0.3)
                if not _is_pid_alive(db_pid):
                    raise AssertionError(
                        f"[jest:worker-sigterm] Expected bloodb pid={db_pid} to survive Jest sandboxed worker SIGTERM"
                    )
                if not data_dir.is_dir():
                    raise AssertionError(
                        f"[jest:worker-sigterm] Expected dataDir to survive Jest sandboxed worker SIGTERM: {data_dir}"
                    )
            finally:
                _cleanup_supervised_proc(proc, db_pid, data_dir)
                ready_file.unlink(missing_ok=True)
                ready_tmp.unlink(missing_ok=True)
    finally:
        probe.unlink(missing_ok=True)
        ready_file.unlink(missing_ok=True)
        ready_tmp.unlink(missing_ok=True)


def _run_sigterm_signal_probe(
    *,
    work_root: Path,
    proj_dir: Path,
    tmp_dir: Path,
    env: dict[str, str],
) -> None:
    """Verify externally delivered SIGTERM on a Node worker cleanly kills bloodb and deletes auto temp dataDir."""
    script = (
        'import { start } from "@bloodb/bloodb";\n'
        'const db = await start({ inMemory: false });\n'
        'console.log(JSON.stringify({ pid: process.pid, dbPid: db.pid, dataDir: db.dataDir }));\n'
        'setInterval(() => {}, 1000);\n'
    )
    with _guarded_run_resources(work_root, tmp_dir, "signal-sigterm-probe"):
        proc = subprocess.Popen(
            ["node", "--input-type=module", "-e", script],
            cwd=str(proj_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        db_pid: int | None = None
        try:
            assert proc.stdout is not None
            ready_lines: list[str] = []

            def _read_one() -> None:
                assert proc.stdout is not None
                line = proc.stdout.readline().strip()
                if line:
                    ready_lines.append(line)

            reader = threading.Thread(target=_read_one, daemon=True)
            reader.start()
            reader.join(timeout=15.0)
            if not ready_lines:
                proc.kill()
                out, err = proc.communicate(timeout=3)
                raise RuntimeError(f"SIGTERM probe worker failed to emit ready JSON\nstdout={out}\nstderr={err}")

            info = json.loads(ready_lines[0])
            db_pid = int(info["dbPid"])
            data_dir = Path(str(info["dataDir"]))
            if not data_dir.is_dir():
                raise AssertionError(f"Expected auto dataDir to exist before SIGTERM: {data_dir}")
            if not str(data_dir.resolve()).startswith(str(tmp_dir.resolve()) + os.sep):
                raise AssertionError(f"Expected auto dataDir inside {tmp_dir}, got {data_dir}")

            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=5.0)
            if rc not in (-signal.SIGTERM, 128 + signal.SIGTERM):
                raise AssertionError(f"Expected Node worker SIGTERM exit (-15 or 143), got {rc}")

            # Verify child bloodb PID is dead and auto dataDir is removed
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    os.kill(db_pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.02)
            else:
                raise AssertionError(f"bloodb child pid={db_pid} survived parent SIGTERM")

            if data_dir.exists():
                raise AssertionError(f"Auto dataDir survived parent SIGTERM: {data_dir}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
            if db_pid is not None:
                try:
                    os.kill(db_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            for s in (proc.stdout, proc.stderr):
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass


def run_mongoose_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
    expected_sha256: str | None = None,
) -> tuple[dict[str, object], Path]:
    proj_dir, _, tmp_dir, bin_path, env = _install_node_example(
        "mongoose",
        repo_root=repo_root,
        work_root=work_root,
        dep_spec=dep_spec,
        version=version,
        host_platform=host_platform,
        server_ctx=server_ctx,
        expected_sha256=expected_sha256,
    )
    with _guarded_run_resources(work_root, tmp_dir, "mongoose"):
        proc = _run_checked(
            ["node", "--test", "--test-reporter=tap", "index.test.mjs"],
            cwd=proj_dir,
            env=env,
            label="mongoose:test",
        )
        counts = parse_node_tap_counts(proc.stdout, min_tests=5)

    _run_sigterm_signal_probe(work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)
    return {"example": "mongoose", "counts": counts, "sigterm_probe": "passed"}, bin_path


def run_vitest_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
    expected_sha256: str | None = None,
) -> dict[str, object]:
    proj_dir, _, tmp_dir, _, env = _install_node_example(
        "vitest",
        repo_root=repo_root,
        work_root=work_root,
        dep_spec=dep_spec,
        version=version,
        host_platform=host_platform,
        server_ctx=server_ctx,
        expected_sha256=expected_sha256,
    )

    threads_report = proj_dir / "vitest-threads-report.json"
    with _guarded_run_resources(work_root, tmp_dir, "vitest:threads"):
        _run_checked(
            [
                "npm",
                "run",
                "test:threads",
                "--",
                "--reporter=verbose",
                "--reporter=json",
                "--outputFile",
                str(threads_report),
            ],
            cwd=proj_dir,
            env=env,
            label="vitest:threads",
        )
        threads_counts = parse_vitest_json_report(threads_report, min_suites=2, min_tests=4)

    forks_report = proj_dir / "vitest-forks-report.json"
    with _guarded_run_resources(work_root, tmp_dir, "vitest:forks"):
        _run_checked(
            [
                "npm",
                "run",
                "test:forks",
                "--",
                "--reporter=verbose",
                "--reporter=json",
                "--outputFile",
                str(forks_report),
            ],
            cwd=proj_dir,
            env=env,
            label="vitest:forks",
        )
        forks_counts = parse_vitest_json_report(forks_report, min_suites=2, min_tests=4)

    _run_worker_lifecycle_probe("vitest", runner="vitest-threads", work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)
    _run_worker_lifecycle_probe("vitest", runner="vitest-forks", work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)
    _run_vitest_forks_implicit_cleanup_probe(work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)
    _run_vitest_forks_sigterm_probe(work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)
    _run_vitest_threads_sigterm_probe(work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)

    return {
        "example": "vitest",
        "threads": threads_counts,
        "forks": forks_counts,
        "forks_sigterm_probe": "cleaned",
        "threads_sigterm_probe": "sandboxed-no-signal-verified",
    }


def run_jest_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
    expected_sha256: str | None = None,
) -> dict[str, object]:
    proj_dir, _, tmp_dir, _, env = _install_node_example(
        "jest",
        repo_root=repo_root,
        work_root=work_root,
        dep_spec=dep_spec,
        version=version,
        host_platform=host_platform,
        server_ctx=server_ctx,
        expected_sha256=expected_sha256,
    )

    jest_report = proj_dir / "jest-report.json"
    with _guarded_run_resources(work_root, tmp_dir, "jest"):
        _run_checked(
            ["npm", "test", "--", "--json", "--outputFile", str(jest_report)],
            cwd=proj_dir,
            env=env,
            label="jest:test",
        )
        counts = parse_jest_json_report(jest_report, min_suites=2, min_tests=4)

    _run_worker_lifecycle_probe("jest", runner="jest", work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)
    _run_jest_worker_sigterm_probe(work_root=work_root, proj_dir=proj_dir, tmp_dir=tmp_dir, env=env)

    return {"example": "jest", "counts": counts, "worker_sigterm_probe": "sandboxed-no-signal-verified"}


def run_pymongo_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
    expected_sha256: str | None = None,
) -> dict[str, object]:
    py_root = work_root / "pymongo"
    proj_dir = py_root / "project"
    venv_dir = py_root / "venv"
    home_dir = py_root / "home"
    cache_dir = py_root / "npm-cache"
    tmp_dir = py_root / "tmpdir"
    home_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    _copy_example_tree(repo_root / "examples" / "pymongo", proj_dir)

    # Install @bloodb/bloodb directly into pymongo/project and run WITHOUT BLOODB_BIN
    # so test_bloodb_pymongo.resolve_bloodb_command() exercises the real npm resolution path.
    (proj_dir / "package.json").write_text(
        json.dumps(
            {
                "name": "bloodb-pymongo-consumer",
                "version": "1.0.0",
                "private": True,
                "dependencies": {"@bloodb/bloodb": dep_spec},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    py_env = build_clean_env(
        home_dir,
        tmp_dir,
        cache_dir,
        download_base_url=server_ctx.base_url if server_ctx is not None else None,
        allow_insecure=server_ctx is not None,
    )
    assert "BLOODB_BIN" not in py_env
    assert shutil.which("bloodb", path=py_env["PATH"]) is None

    install_env = {
        **py_env,
        "npm_config_ignore_scripts": "false",
        "npm_config_dangerously_allow_all_scripts": "true",
    }
    if server_ctx is not None:
        server_ctx.clear_requests()

    _run_checked(
        ["npm", "install", "--no-audit", "--no-fund"],
        cwd=proj_dir,
        env=install_env,
        label="pymongo:npm-install",
    )

    vendor_bin = proj_dir / "node_modules" / "@bloodb" / "bloodb" / "vendor" / f"bloodb-{host_platform}"
    if vendor_bin.is_symlink() or not vendor_bin.is_file() or not os.access(vendor_bin, os.X_OK):
        raise AssertionError(f"[pymongo] Expected postinstall binary {vendor_bin}")
    _assert_binary_provenance(vendor_bin, expected_sha256, "pymongo:postinstall")

    if server_ctx is not None:
        reqs = server_ctx.snapshot_requests()
        expected_tarball = f"/bloodb-v{version}-{host_platform}.tar.gz"
        if ("/SHA256SUMS.txt", 200) not in reqs or (expected_tarball, 200) not in reqs:
            raise AssertionError(
                f"[pymongo] Binary download did not come from local release HTTP server; requests={reqs}"
            )

    _run_checked([sys.executable, "-m", "venv", str(venv_dir)], cwd=proj_dir, env=py_env, label="pymongo:venv")
    venv_python = venv_dir / "bin" / "python"
    _run_checked(
        [str(venv_python), "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", "requirements.txt"],
        cwd=proj_dir,
        env=py_env,
        label="pymongo:pip-install",
    )

    with _guarded_run_resources(work_root, tmp_dir, "pymongo"):
        proc = _run_checked(
            [str(venv_python), "-m", "unittest", "-v", "test_bloodb_pymongo.py"],
            cwd=proj_dir,
            env=py_env,
            label="pymongo:unittest",
        )
        combined = f"{proc.stdout}\n{proc.stderr}"
        counts = parse_unittest_output(combined, min_tests=5)

    return {"example": "pymongo", "counts": counts, "binary": str(vendor_bin)}


def run_github_actions_example(
    *,
    repo_root: Path,
    work_root: Path,
    dep_spec: str,
    version: str,
    host_platform: str,
    server_ctx: _ReleaseServerContext | None,
    expected_sha256: str | None = None,
) -> dict[str, object]:
    wf_summary = validate_github_actions_workflow(repo_root / "examples" / "github-actions" / "ci.yml")
    lockfile_version = read_lockfile_bloodb_version(repo_root / "examples" / "github-actions" / "package-lock.json")
    use_npm_ci = server_ctx is None and lockfile_version is not None and version == lockfile_version
    proj_dir, _, tmp_dir, _, env = _install_node_example(
        "github-actions",
        repo_root=repo_root,
        work_root=work_root,
        dep_spec=dep_spec,
        version=version,
        host_platform=host_platform,
        server_ctx=server_ctx,
        expected_sha256=expected_sha256,
        use_npm_ci=use_npm_ci,
        rewrite_dep=not use_npm_ci,
    )
    with _guarded_run_resources(work_root, tmp_dir, "github-actions"):
        proc = _run_checked(
            ["node", "--test", "--test-reporter=tap", "index.test.mjs"],
            cwd=proj_dir,
            env=env,
            label="github-actions:test",
        )
        counts = parse_node_tap_counts(proc.stdout, min_tests=2)

    return {"example": "github-actions", **wf_summary, "counts": counts, "used_npm_ci": use_npm_ci}


def verify_examples(
    *,
    mode: str = "local-pack",
    binary_path: Path | None = None,
    version: str | None = None,
    examples: tuple[str, ...] = ALL_EXAMPLES,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    if mode not in ("local-pack", "published"):
        raise ValueError(f"Unsupported mode: {mode!r}")

    unknown = [e for e in examples if e not in ALL_EXAMPLES]
    if unknown:
        raise ValueError(f"Unknown example names: {unknown}")
    if not examples:
        raise ValueError("Examples list must not be empty")

    check_required_host_tools(examples)
    validate_example_manifests(repo_root)

    clean_version = pkg_rel._normalize_clean_version(version.strip() if version and version.strip() else read_npm_version(repo_root))
    host_platform = pkg_rel.detect_host_platform()

    results: list[dict[str, object]] = []

    with tempfile.TemporaryDirectory(prefix="bloodb-verify-examples-") as td:
        work_root = Path(td).resolve()

        if mode == "local-pack":
            resolved_binary = (binary_path if binary_path is not None else (repo_root / "dist" / "bloodb.cgi")).resolve()
            if not resolved_binary.is_file() or not os.access(resolved_binary, os.X_OK):
                raise FileNotFoundError(
                    f"Portable bloodb binary not found or not executable: {resolved_binary}"
                )
            expected_sha256 = _sha256_file(resolved_binary)

            release_dir = work_root / "release"
            pack_dir = work_root / "npm-pack"
            pack_dir.mkdir(parents=True, exist_ok=True)

            pkg_rel.package_release(resolved_binary, clean_version, host_platform, release_dir)

            pack_home = work_root / "pack-home"
            pack_tmp = work_root / "pack-tmp"
            pack_cache = work_root / "pack-cache"
            pack_home.mkdir(parents=True, exist_ok=True)
            pack_tmp.mkdir(parents=True, exist_ok=True)
            pack_cache.mkdir(parents=True, exist_ok=True)
            pack_env = build_clean_env(pack_home, pack_tmp, pack_cache)
            pack_proc = _run_checked(
                ["npm", "pack", "--pack-destination", str(pack_dir), "--no-json"],
                cwd=repo_root / "npm",
                env=pack_env,
                label="npm-pack",
            )
            tgz_name = pack_proc.stdout.strip().splitlines()[-1].strip()
            packed_tgz = pack_dir / tgz_name
            if not packed_tgz.is_file():
                raise FileNotFoundError(f"npm pack did not produce expected tarball: {packed_tgz}")
            dep_spec = f"file:{packed_tgz}"

            with start_local_release_server(release_dir) as server_ctx:
                lazy_summary = run_lazy_download_install_check(
                    work_root=work_root,
                    dep_spec=dep_spec,
                    version=clean_version,
                    host_platform=host_platform,
                    server_ctx=server_ctx,
                    expected_sha256=expected_sha256,
                )
                if "mongoose" in examples:
                    res, _ = run_mongoose_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=server_ctx,
                        expected_sha256=expected_sha256,
                    )
                    res.update(lazy_summary)
                    results.append(res)
                if "vitest" in examples:
                    results.append(
                        run_vitest_example(
                            repo_root=repo_root,
                            work_root=work_root,
                            dep_spec=dep_spec,
                            version=clean_version,
                            host_platform=host_platform,
                            server_ctx=server_ctx,
                            expected_sha256=expected_sha256,
                        )
                    )
                if "jest" in examples:
                    results.append(
                        run_jest_example(
                            repo_root=repo_root,
                            work_root=work_root,
                            dep_spec=dep_spec,
                            version=clean_version,
                            host_platform=host_platform,
                            server_ctx=server_ctx,
                            expected_sha256=expected_sha256,
                        )
                    )
                if "pymongo" in examples:
                    results.append(
                        run_pymongo_example(
                            repo_root=repo_root,
                            work_root=work_root,
                            dep_spec=dep_spec,
                            version=clean_version,
                            host_platform=host_platform,
                            server_ctx=server_ctx,
                            expected_sha256=expected_sha256,
                        )
                    )
                if "github-actions" in examples:
                    results.append(
                        run_github_actions_example(
                            repo_root=repo_root,
                            work_root=work_root,
                            dep_spec=dep_spec,
                            version=clean_version,
                            host_platform=host_platform,
                            server_ctx=server_ctx,
                            expected_sha256=expected_sha256,
                        )
                    )
        else:
            dep_spec = clean_version
            if "mongoose" in examples:
                res, _ = run_mongoose_example(
                    repo_root=repo_root,
                    work_root=work_root,
                    dep_spec=dep_spec,
                    version=clean_version,
                    host_platform=host_platform,
                    server_ctx=None,
                )
                results.append(res)
            if "vitest" in examples:
                results.append(
                    run_vitest_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=None,
                    )
                )
            if "jest" in examples:
                results.append(
                    run_jest_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=None,
                    )
                )
            if "pymongo" in examples:
                results.append(
                    run_pymongo_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=None,
                    )
                )
            if "github-actions" in examples:
                results.append(
                    run_github_actions_example(
                        repo_root=repo_root,
                        work_root=work_root,
                        dep_spec=dep_spec,
                        version=clean_version,
                        host_platform=host_platform,
                        server_ctx=None,
                    )
                )

    return {
        "mode": mode,
        "version": clean_version,
        "platform": host_platform,
        "examples": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermetically verify BlooDB runnable examples")
    parser.add_argument(
        "--mode",
        choices=("local-pack", "published"),
        default="local-pack",
        help="Verification mode: local-pack (CI parity) or published (live npm smoke)",
    )
    parser.add_argument(
        "--binary",
        default=None,
        help="Path to portable bloodb binary for --mode local-pack (default: dist/bloodb.cgi)",
    )
    parser.add_argument(
        "--version",
        default="",
        help="Target @bloodb/bloodb version (default: read from npm/package.json)",
    )
    parser.add_argument(
        "--examples",
        default=",".join(ALL_EXAMPLES),
        help=f"Comma-separated subset of examples (default: {','.join(ALL_EXAMPLES)})",
    )
    args = parser.parse_args()

    selected = tuple(part.strip() for part in args.examples.split(",") if part.strip())
    binary_path = pkg_rel.resolve_cli_path(args.binary, "dist/bloodb.cgi") if args.mode == "local-pack" else None

    summary = verify_examples(
        mode=args.mode,
        binary_path=binary_path,
        version=args.version or None,
        examples=selected,
        repo_root=REPO_ROOT,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
