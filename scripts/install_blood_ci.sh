#!/usr/bin/env bash
# Fail-closed, SHA-256-pinned Blood toolchain installer for CI & reproducible environments.
#
# Reads the exact `toolchain: "<ver>"` pin from `package.blood`, verifies the release archive
# SHA-256 digest before extracting any bytes, validates tar member paths/types, and installs
# into `${BLOOD_HOME:-$HOME/.blood}` (`toolchains/v<ver>`, `default`, `bin/blood`).
set -euo pipefail

die() {
  printf 'install_blood_ci: ERROR: %s\n' "$*" >&2
  exit 1
}

if [[ "${GITHUB_ACTIONS:-}" == "true" ]]; then
  if [[ -n "${BLOOD_CI_EXPECTED_SHA256_OVERRIDE:-}" || -n "${BLOOD_RELEASE_REPO:-}" || -n "${BLOOD_CI_HOST_OVERRIDE:-}" ]]; then
    die "checksum/repo/host overrides are forbidden when GITHUB_ACTIONS=true"
  fi
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
if [[ -n "${BLOOD_PACKAGE_FILE:-}" ]]; then
  PKG_FILE="$BLOOD_PACKAGE_FILE"
elif [[ -f "$REPO_ROOT/workspace.blood" ]]; then
  PKG_FILE="$REPO_ROOT/workspace.blood"
else
  PKG_FILE="$REPO_ROOT/package.blood"
fi
[[ -f "$PKG_FILE" ]] || die "workspace.blood / package.blood not found at $PKG_FILE"

VER="$(python3 - "$PKG_FILE" <<'PY'
import pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
pins = re.findall(r'(?m)^\s*toolchain:\s*"([^"]+)"', text)
if len(pins) != 1:
    sys.exit(1)
print(pins[0])
PY
)" || die "expected a single toolchain pin in $PKG_FILE"

if [[ -n "${BLOOD_CI_HOST_OVERRIDE:-}" ]]; then
  HOST="$BLOOD_CI_HOST_OVERRIDE"
else
  case "$(uname -sm)" in
    "Linux x86_64")  HOST="linux-x86_64" ;;
    "Linux aarch64") HOST="linux-arm64" ;;
    "Darwin arm64")  HOST="macos-arm64" ;;
    *) die "unsupported platform '$(uname -sm)'" ;;
  esac
fi

# Pinned SHA-256 digests from official anomalyco/blood release SHA256SUMS.txt.
# Updating `package.blood` requires updating this table deliberately.
case "${VER}:${HOST}" in
  "0.0.27:linux-x86_64")
    EXPECTED_SHA256="cf8ed8424b7a6bf28425c3464ba9f4d4c005bd0a3c424a14df612ece0e28878a"
    ;;
  "0.0.27:linux-arm64")
    EXPECTED_SHA256="ad4bcbe4fe12e65ca046b0d20f3ee0da6071c7149c9a466cf1626da9133971a8"
    ;;
  "0.0.27:macos-arm64")
    EXPECTED_SHA256="cc95dee3f8a31e936fe7514a99278d6b0498cbb72079a117b37cb08515e1ce2a"
    ;;
  *)
    die "no pinned SHA-256 digest configured for Blood ${VER} (${HOST}); update scripts/install_blood_ci.sh"
    ;;
esac

if [[ -n "${BLOOD_CI_EXPECTED_SHA256_OVERRIDE:-}" ]]; then
  printf 'install_blood_ci: WARNING: using local BLOOD_CI_EXPECTED_SHA256_OVERRIDE\n' >&2
  EXPECTED_SHA256="$BLOOD_CI_EXPECTED_SHA256_OVERRIDE"
fi

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print tolower($1)}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print tolower($1)}'
  else
    die "neither sha256sum nor shasum found on PATH"
  fi
}

ARCHIVE_NAME="blood-${VER}-${HOST}.tar.gz"
BLOOD_ROOT="${BLOOD_HOME:-$HOME/.blood}"
CACHE_DIR="${BLOOD_ARCHIVE_CACHE:-$HOME/.cache/blood-ci-archives}"
LOCAL_ARCHIVE="${1:-}"

TMP_BASE="${TMPDIR:-/tmp}"
WORK_TMP="$(mktemp -d "${TMP_BASE%/}/blood-ci-install.XXXXXX")"
chmod 700 "$WORK_TMP"
cleanup() {
  rm -rf -- "$WORK_TMP"
}
trap cleanup EXIT

VERIFIED_ARCHIVE="$WORK_TMP/$ARCHIVE_NAME"

if [[ -n "$LOCAL_ARCHIVE" ]]; then
  [[ -f "$LOCAL_ARCHIVE" ]] || die "local archive not found: $LOCAL_ARCHIVE"
  cp -- "$LOCAL_ARCHIVE" "$VERIFIED_ARCHIVE"
else
  mkdir -p -- "$CACHE_DIR"
  CACHED_ARCHIVE="$CACHE_DIR/$ARCHIVE_NAME"
  if [[ -L "$CACHED_ARCHIVE" ]]; then
    rm -f -- "$CACHED_ARCHIVE"
  fi
  if [[ -f "$CACHED_ARCHIVE" ]]; then
    CACHED_SUM="$(sha256_file "$CACHED_ARCHIVE")"
    if [[ "$CACHED_SUM" != "$EXPECTED_SHA256" ]]; then
      printf 'install_blood_ci: cached archive checksum mismatch (%s), re-downloading...\n' "$CACHED_SUM" >&2
      rm -f -- "$CACHED_ARCHIVE"
    fi
  fi
  if [[ ! -f "$CACHED_ARCHIVE" ]]; then
    RELEASE_REPO="${BLOOD_RELEASE_REPO:-anomalyco/blood}"
    URL="https://github.com/${RELEASE_REPO}/releases/download/v${VER}/${ARCHIVE_NAME}"
    printf 'install_blood_ci: downloading %s ...\n' "$URL"
    DL_TMP="$WORK_TMP/download.tar.gz"
    CURL_UA="${BLOOD_CURL_USER_AGENT:-BlooDB-CI/0.3.1}"
    curl -q --proto '=https' --tlsv1.2 --max-redirs 5 -fsSL -A "$CURL_UA" \
      --connect-timeout 30 --max-time 600 --retry 3 --retry-delay 2 \
      -o "$DL_TMP" -- "$URL" || die "failed to download $URL"
    DL_SUM="$(sha256_file "$DL_TMP")"
    [[ "$DL_SUM" == "$EXPECTED_SHA256" ]] || die "SHA-256 mismatch for $ARCHIVE_NAME (got $DL_SUM, expected $EXPECTED_SHA256)"
    cp -- "$DL_TMP" "$CACHED_ARCHIVE.tmp.$$"
    mv -f -- "$CACHED_ARCHIVE.tmp.$$" "$CACHED_ARCHIVE"
  fi
  cp -- "$CACHED_ARCHIVE" "$VERIFIED_ARCHIVE"
fi

ACTUAL_SHA256="$(sha256_file "$VERIFIED_ARCHIVE")"
[[ "$ACTUAL_SHA256" == "$EXPECTED_SHA256" ]] || die "SHA-256 mismatch for $ARCHIVE_NAME (got $ACTUAL_SHA256, expected $EXPECTED_SHA256)"

# Inspect archive entries before extracting any bytes (reject traversal, absolute paths, and non-regular entries).
python3 - "$VERIFIED_ARCHIVE" <<'PY'
import sys, tarfile
archive = sys.argv[1]
with tarfile.open(archive, "r:gz") as tf:
    members = tf.getmembers()
    if not members:
        raise SystemExit("empty archive")
    for m in members:
        name = m.name.replace("\\", "/")
        if name.startswith("/") or ":" in name.split("/")[0]:
            raise SystemExit(f"unsafe path in archive: {m.name}")
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if ".." in parts:
            raise SystemExit(f"parent traversal in archive: {m.name}")
        if not (m.isfile() or m.isdir()):
            raise SystemExit(f"non-regular entry in archive: {m.name} (type={m.type!r})")
PY

mkdir -p -- "$BLOOD_ROOT/toolchains" "$BLOOD_ROOT/bin"
STAGE_DIR="$(mktemp -d "$BLOOD_ROOT/toolchains/.stage-v${VER}.XXXXXX")"
chmod 700 "$STAGE_DIR"
trap 'rm -rf -- "$WORK_TMP" "$STAGE_DIR"' EXIT

# Extract without restoring special/archived permission bits (--no-same-permissions); mtimes are preserved by default.
tar -xzf "$VERIFIED_ARCHIVE" --no-same-permissions -C "$STAGE_DIR"

[[ -f "$STAGE_DIR/blood" && ! -L "$STAGE_DIR/blood" ]] || die "archive missing regular 'blood' executable"
[[ -f "$STAGE_DIR/std-store/sysroot.k2" && ! -L "$STAGE_DIR/std-store/sysroot.k2" ]] || die "archive missing 'std-store/sysroot.k2'"
chmod 755 "$STAGE_DIR/blood"
if [[ -f "$STAGE_DIR/blood-dev" && ! -L "$STAGE_DIR/blood-dev" ]]; then
  chmod 755 "$STAGE_DIR/blood-dev"
fi

TARGET_DIR="$BLOOD_ROOT/toolchains/v${VER}"
rm -rf -- "$TARGET_DIR"
mv -- "$STAGE_DIR" "$TARGET_DIR"
trap cleanup EXIT

ln -sfn -- "toolchains/v${VER}" "$BLOOD_ROOT/default"
ln -sfn -- "../default/blood" "$BLOOD_ROOT/bin/blood"
if [[ -f "$TARGET_DIR/blood-dev" ]]; then
  ln -sfn -- "../default/blood-dev" "$BLOOD_ROOT/bin/blood-dev"
fi

GOT_VER="$("$BLOOD_ROOT/bin/blood" --version)"
GOT_HEAD="$(awk '{print $1 " " $2}' <<<"$GOT_VER")"
[[ "$GOT_HEAD" == "blood ${VER}" ]] || die "unexpected blood --version output: '$GOT_VER' (expected 'blood ${VER} ...')"
printf 'install_blood_ci: installed %s at %s/bin/blood\n' "$GOT_VER" "$BLOOD_ROOT"
