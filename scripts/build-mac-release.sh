#!/bin/bash
# Builds a scanix500 release for Macs that installs without git or PyPI:
# scanix500-<version>/ with RELEASE, install-release.sh and wheels/ (scanix500
# itself, every dependency, and python-sane compiled against this Mac's
# Homebrew SANE). Only for Macs of this architecture and this Homebrew Python
# minor version; install-release.sh holds the update on any other.
#
# Usage: scripts/build-mac-release.sh <tag>
#          -> dist/scanix500-<version>-macos-<arch>-py<python>.tar.gz
#          (publish it with: dossiary-sync release publish --component scanix500 <file> --version <version>)
#        scripts/build-mac-release.sh <tag> --folder <dir>
#          -> the unpacked release in <dir> (install-app.sh uses this)
set -euo pipefail

REF="${1:-}"
[ -n "$REF" ] || { echo "Usage: $0 <tag> [--folder <dir>]" >&2; exit 2; }
FOLDER=""
if [ "${2:-}" = "--folder" ]; then
  FOLDER="${3:-}"; [ -n "$FOLDER" ] || { echo "Usage: $0 <tag> [--folder <dir>]" >&2; exit 2; }
fi

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BREW="${BREW:-brew}"
fail() { echo "build-mac-release: $*" >&2; exit 1; }

"$BREW" list --versions sane-backends > /dev/null 2>&1 \
  || fail "sane-backends is missing (python-sane is built against it). Install with: brew install sane-backends"
git -C "$REPO_ROOT" rev-parse --verify --quiet "$REF^{commit}" > /dev/null || fail "no such tag or commit: $REF"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
SRC="$WORK/src"; mkdir "$SRC"
git -C "$REPO_ROOT" archive "$REF" | tar -x -C "$SRC"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$SRC/pyproject.toml" | head -1)"
[ -n "$VERSION" ] || fail "no version in pyproject.toml at $REF"
[ -f "$SRC/scripts/install-release.sh" ] || fail "$REF has no scripts/install-release.sh (scanix500 0.12.0 or later)"

PYTHON="${PYTHON:-$("$BREW" --prefix)/bin/python3}"
PY="$("$PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
ARCH="$(uname -m)"
NAME="scanix500-$VERSION"
OUT="${FOLDER:-$WORK/out/$NAME}"
mkdir -p "$OUT/wheels"

echo "Building scanix500 $VERSION ($REF) for $ARCH, Python $PY"
"$PYTHON" -m venv "$WORK/build-venv"
"$WORK/build-venv/bin/pip" install --quiet --upgrade pip wheel
"$WORK/build-venv/bin/pip" wheel --quiet --wheel-dir "$OUT/wheels" "$SRC[menubar]"
SANE_PREFIX="$("$BREW" --prefix sane-backends)"
CPATH="$SANE_PREFIX/include" LIBRARY_PATH="$SANE_PREFIX/lib" \
  "$WORK/build-venv/bin/pip" wheel --quiet --no-binary python-sane --wheel-dir "$OUT/wheels" python-sane
ls "$OUT/wheels"/scanix500-"$VERSION"-*.whl > /dev/null 2>&1 || fail "no scanix500 $VERSION wheel was built"
ls "$OUT/wheels"/python_sane-*.whl > /dev/null 2>&1 || fail "no python-sane wheel was built"

install -m 0755 "$SRC/scripts/install-release.sh" "$OUT/install-release.sh"
printf 'version=%s\nref=%s\narch=%s\npython=%s\n' "$VERSION" "$REF" "$ARCH" "$PY" > "$OUT/RELEASE"

if [ -n "$FOLDER" ]; then
  echo "$OUT"
  exit 0
fi
mkdir -p "$REPO_ROOT/dist"
TARBALL="$REPO_ROOT/dist/$NAME-macos-$ARCH-py$PY.tar.gz"
COPYFILE_DISABLE=1 tar -C "$(dirname "$OUT")" -czf "$TARBALL" "$NAME"
echo "$TARBALL"
