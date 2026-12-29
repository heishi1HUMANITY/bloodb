#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
CACHE_DIR="$REPO_ROOT/.cache/mongo_compat"
VENV_DIR="$CACHE_DIR/venv"
MONGOMS_DIR="$CACHE_DIR/mongoms"

mkdir -p "$CACHE_DIR" "$MONGOMS_DIR"

echo "[1/3] Installing Node dependencies in $SCRIPT_DIR..."
if [ -f "$SCRIPT_DIR/package-lock.json" ]; then
    npm --prefix "$SCRIPT_DIR" ci --no-audit --no-fund
else
    npm --prefix "$SCRIPT_DIR" install --no-audit --no-fund
fi

echo "[2/3] Setting up Python venv at $VENV_DIR..."
if [ ! -x "$VENV_DIR/bin/python" ]; then
    python3 -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet -r "$SCRIPT_DIR/requirements.txt"

echo "[3/3] Downloading/verifying mongodb-memory-server binary in $MONGOMS_DIR..."
(
    cd "$SCRIPT_DIR"
    MONGOMS_DOWNLOAD_DIR="$MONGOMS_DIR" node --input-type=module -e "
import { MongoBinary } from 'mongodb-memory-server';
const binPath = await MongoBinary.getPath({ downloadDir: process.env.MONGOMS_DOWNLOAD_DIR });
console.log('Cached mongod binary:', binPath);
"
)

echo "Setup complete."
