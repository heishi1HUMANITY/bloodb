#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"

AUTO_BUILD=0
if [[ "${1:-}" == "--build" ]]; then
    AUTO_BUILD=1
fi

if ! command -v blood >/dev/null 2>&1; then
    echo "[DOCTOR FAIL] 'blood' compiler not found on PATH ($PATH)" >&2
    exit 1
fi

BIN_NATIVE="$REPO_ROOT/dist/bloodb"
BIN_CGI="$REPO_ROOT/dist/bloodb.cgi"

needs_rebuild() {
    if [[ ! -x "$BIN_NATIVE" || ! -x "$BIN_CGI" ]]; then
        return 0
    fi
    local src
    for src in "$REPO_ROOT"/package.blood "$REPO_ROOT"/*.blood; do
        if [[ "$src" -nt "$BIN_NATIVE" || "$src" -nt "$BIN_CGI" ]]; then
            return 0
        fi
    done
    return 1
}

if needs_rebuild; then
    if [[ "$AUTO_BUILD" -eq 1 ]]; then
        echo "[DOCTOR] Binaries missing or stale relative to *.blood sources; running scripts/build.sh..."
        "$REPO_ROOT/scripts/build.sh"
    else
        echo "[DOCTOR FAIL] dist/bloodb or dist/bloodb.cgi is missing or older than *.blood sources. Re-run with --build or run ./scripts/build.sh." >&2
        exit 1
    fi
fi

V_NATIVE="$(env -u GATEWAY_INTERFACE -u BLOODB_DATA_DIR "$BIN_NATIVE" --version)"
V_CGI="$(env -u GATEWAY_INTERFACE -u BLOODB_DATA_DIR "$BIN_CGI" --version)"

if [[ "$V_NATIVE" != "bloodb 0.2.0" || "$V_CGI" != "bloodb 0.2.0" ]]; then
    echo "[DOCTOR FAIL] Unexpected version output: native='$V_NATIVE' cgi='$V_CGI'" >&2
    exit 1
fi

SMOKE_DIR="$(mktemp -d -t bloodb_doctor_XXXXXX)"
trap 'rm -rf "$SMOKE_DIR"' EXIT

env -u GATEWAY_INTERFACE -u BLOODB_DATA_DIR "$BIN_NATIVE" query --data "$SMOKE_DIR/db" \
    '{"action":"insertOne","collection":"smoke","document":{"_id":"s1","ok":true}}' >/dev/null

STATS_JSON="$(env -u GATEWAY_INTERFACE -u BLOODB_DATA_DIR "$BIN_NATIVE" stats --data "$SMOKE_DIR/db")"
python3 - "$STATS_JSON" << 'PY'
import json, sys
st = json.loads(sys.argv[1])
assert st.get("ok") is True and st["result"]["totalDocuments"] == 1, st
PY

echo "[DOCTOR OK] blood toolchain + fresh dist/bloodb & dist/bloodb.cgi ($V_NATIVE) + hermetic smoke roundtrip verified."
