#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"

mkdir -p "$REPO_ROOT/dist"

echo "[1/2] Building optimized native binary: dist/bloodb"
blood build bloodb.main -o "$REPO_ROOT/dist/bloodb"
chmod 755 "$REPO_ROOT/dist/bloodb"

echo "[2/2] Building portable generic-CPU CGI binary: dist/bloodb.cgi"
BLOOD_CPU=generic BLOOD_OBJ_CACHE=0 blood --db "$REPO_ROOT/.blood-generic-db" build bloodb.main -o "$REPO_ROOT/dist/bloodb.cgi"
chmod 755 "$REPO_ROOT/dist/bloodb.cgi"

echo "Built binaries:"
ls -lh "$REPO_ROOT/dist/bloodb" "$REPO_ROOT/dist/bloodb.cgi"
