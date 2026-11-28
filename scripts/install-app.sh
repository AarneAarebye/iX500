#!/bin/bash
# Installs a scanix500 release as this Mac's copy, separate from the git
# checkout: builds the release (build-mac-release.sh, from PyPI) into a
# temporary folder and runs its install-release.sh, the same installer
# Dossiary Sync runs for an update through the hub.
# Usage: scripts/install-app.sh <tag>   (e.g. v0.12.0; any git ref from 0.12.0 on)
set -euo pipefail

REF="${1:-}"
[ -n "$REF" ] || { echo "Usage: $0 <tag>   (e.g. v0.12.0)" >&2; exit 2; }

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BREW="${BREW:-brew}"
fail() { echo "install-app: $*" >&2; exit 1; }

# 1. Homebrew prerequisites
for formula in sane-backends ocrmypdf tesseract; do
  "$BREW" list --versions "$formula" > /dev/null 2>&1 \
    || fail "$formula is missing. Install with: brew install sane-backends ocrmypdf tesseract tesseract-lang"
done
git -C "$REPO_ROOT" rev-parse --verify --quiet "$REF^{commit}" > /dev/null \
  || fail "no such tag or commit: $REF"

# 2. Build and install
REL="$(mktemp -d)"
trap 'rm -rf "$REL"' EXIT
"$REPO_ROOT/scripts/build-mac-release.sh" "$REF" --folder "$REL/release" > /dev/null || fail "the build failed"
"$REL/release/install-release.sh"
