#!/bin/bash
# Installs the scanix500 release in this folder (made by build-mac-release.sh)
# as this Mac's copy: <install>/venv -> venvs/<version>-<stamp>, the
# scanix500-menubar LaunchAgent and the scanix500 command. Needs neither git
# nor the internet: every Python package comes from wheels/.
# Run by Dossiary Sync (updates through the hub) and by install-app.sh.
#
# Exit status:
#   0  installed and running
#   3  held: nothing changed, try again later. The last stderr line is
#      "held: <word>: <text>", the word one of other-arch, other-python,
#      needs-<formula> (sane-backends, ocrmypdf, tesseract) or busy (a scan or
#      a button collection under way).
#   1  failed. The last stderr line is "failed: <word>: <text>", the word one
#      of invalid, pip, import, launchctl or health-check. The copy that was
#      installed before is still in place, or was put back.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="${SCANIX500_INSTALL_DIR:-/Applications/Dossiary/scanix500}"
AGENT_DIR="${SCANIX500_AGENT_DIR:-$HOME/Library/LaunchAgents}"
LOG_FILE="${SCANIX500_LOG:-$HOME/Library/Logs/scanix500.log}"
BIN_LINK="${SCANIX500_BIN_LINK:-/opt/homebrew/bin/scanix500}"
IDLE_FILE="${SCANIX500_IDLE_FILE:-$HOME/Library/Application Support/scanix500/idle.json}"
HEALTH_WAIT="${SCANIX500_HEALTH_WAIT:-120}"
LAUNCHCTL="${LAUNCHCTL:-launchctl}"
BREW="${BREW:-brew}"
MACHINE="${SCANIX500_MACHINE:-$(uname -m)}"
LABEL="com.scanix500.menubar"

held() { echo "held: $1: $2" >&2; exit 3; }
fail() { echo "failed: $1: $2" >&2; exit 1; }

field() { sed -n "s/^$1=//p" "$HERE/RELEASE" | head -1; }
[ -f "$HERE/RELEASE" ] || fail invalid "no RELEASE file in $HERE"
VERSION="$(field version)"; REF="$(field ref)"; ARCH="$(field arch)"; PY="$(field python)"
[ -n "$VERSION" ] && [ -n "$ARCH" ] && [ -n "$PY" ] || fail invalid "$HERE/RELEASE lacks version, arch or python"
[ -d "$HERE/wheels" ] || fail invalid "no wheels in $HERE"

# 1. Does it fit this Mac? Nothing is changed when it doesn't.
[ "$MACHINE" = "$ARCH" ] || held other-arch "scanix500 $VERSION is built for $ARCH, this Mac is $MACHINE"
for formula in sane-backends ocrmypdf tesseract; do
  "$BREW" list --versions "$formula" > /dev/null 2>&1 || held "needs-$formula" "scanix500 needs $formula (brew install $formula)"
done
PYTHON="${PYTHON:-$("$BREW" --prefix)/bin/python3}"
HAVE="$("$PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)" \
  || held other-python "scanix500 needs Homebrew's python3"
[ "$HAVE" = "$PY" ] || held other-python "scanix500 $VERSION needs Python $PY, Homebrew has $HAVE"

# The menu bar app's idle file: "busy" while it is fresh and says a scan runs
# or a collection is open; "<version> <at>" for the health check.
idle() {
  "$PYTHON" - "$IDLE_FILE" "$1" <<'PY'
import json, sys
from datetime import datetime, timezone
path, what = sys.argv[1], sys.argv[2]
try:
    with open(path) as f:
        r = json.load(f)
    at = datetime.strptime(r["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
except (OSError, ValueError, KeyError, TypeError):
    sys.exit(1)
if what == "busy":
    fresh = (datetime.now(timezone.utc) - at).total_seconds() < 90
    sys.exit(0 if fresh and (r.get("scanning") or r.get("collecting")) else 1)
print(r.get("version"), r["at"])
PY
}

# 2. A new environment in its own folder (a venv can't be moved once made)
mkdir -p "$INSTALL_DIR/venvs"
NEW="$INSTALL_DIR/venvs/$VERSION-$(date +%Y%m%dT%H%M%S)"
SWAPPED=0
cleanup() { if [ "$SWAPPED" = 0 ]; then rm -rf "$NEW"; fi; }
trap cleanup EXIT
echo "Installing scanix500 $VERSION${REF:+ ($REF)} into $NEW"
"$PYTHON" -m venv "$NEW"
"$NEW/bin/pip" install --quiet --no-index --find-links "$HERE/wheels" "scanix500[menubar]==$VERSION" python-sane \
  || fail pip "pip could not install from $HERE/wheels"

# 3. Check it before switching
REPORTED="$("$NEW/bin/scanix500" --version)" || fail import "scanix500 --version failed in the new environment"
[ "$REPORTED" = "scanix500 $VERSION" ] \
  || fail import "scanix500 --version printed '$REPORTED', expected 'scanix500 $VERSION'"
"$NEW/bin/python" -c "import sane" || fail import "python-sane does not load in the new environment"
[ -x "$NEW/bin/scanix500-menubar" ] || fail import "scanix500-menubar is missing from the new environment"

# 4. Not in the middle of a scan or a collection (checked as late as possible)
if idle busy; then held busy "a scan or a button collection is under way"; fi

# 5. Switch, remembering what to put back
PREV="$(readlink "$INSTALL_DIR/venv" 2> /dev/null || true)"
PREV_VERSION="$(cat "$INSTALL_DIR/VERSION" 2> /dev/null || true)"
STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
"$LAUNCHCTL" bootout "gui/$UID/$LABEL" > /dev/null 2>&1 || true
ln -sfn "venvs/$(basename "$NEW")" "$INSTALL_DIR/venv"
SWAPPED=1
echo "$VERSION${REF:+ ($REF)}" > "$INSTALL_DIR/VERSION"

# 6. LaunchAgent pointing at the installed copy
mkdir -p "$AGENT_DIR" "$(dirname "$LOG_FILE")"
PLIST="$AGENT_DIR/$LABEL.plist"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$INSTALL_DIR/venv/bin/scanix500-menubar</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>$INSTALL_DIR/venv/bin:/opt/homebrew/bin:/usr/bin:/bin</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key>
        <false/>
    </dict>
    <key>StandardOutPath</key>
    <string>$LOG_FILE</string>
    <key>StandardErrorPath</key>
    <string>$LOG_FILE</string>
</dict>
</plist>
PLIST
bootstrap() {
  for _ in 1 2 3 4 5; do
    if "$LAUNCHCTL" bootstrap "gui/$UID" "$PLIST" 2> /dev/null; then return 0; fi
    sleep 1  # bootout can take a moment to finish
  done
  return 1
}

# Puts the previous environment back and starts it again; then fails with word $1 and text $2.
roll_back() {
  "$LAUNCHCTL" bootout "gui/$UID/$LABEL" > /dev/null 2>&1 || true
  if [ -n "$PREV" ] && [ -d "$INSTALL_DIR/$PREV" ]; then
    ln -sfn "$PREV" "$INSTALL_DIR/venv"
    if [ -n "$PREV_VERSION" ]; then echo "$PREV_VERSION" > "$INSTALL_DIR/VERSION"; fi
    bootstrap || true
    rm -rf "$NEW"
    fail "$1" "$2; put back ${PREV_VERSION:-$PREV}"
  fi
  fail "$1" "$2; there was no earlier environment to put back"
}

bootstrap || roll_back launchctl "launchctl bootstrap gui/$UID $PLIST failed"

# 7. Health check: the new app writes its idle file naming the new version
healthy=0
for _ in $(seq 1 "$HEALTH_WAIT"); do
  if read -r seen at < <(idle health) && [ "$seen" = "$VERSION" ] && [[ ! "$at" < "$STARTED" ]]; then
    healthy=1; break
  fi
  sleep 1
done
[ "$healthy" = 1 ] || roll_back health-check "scanix500 $VERSION didn't start within $HEALTH_WAIT s"

# 8. The scanix500 command
mkdir -p "$(dirname "$BIN_LINK")"
ln -sfn "$INSTALL_DIR/venv/bin/scanix500" "$BIN_LINK" || echo "install-release: could not link $BIN_LINK" >&2

# 9. Keep the new and the previous environment (for a rollback by hand), remove the rest
for dir in "$INSTALL_DIR"/venvs/*; do
  case "venvs/$(basename "$dir")" in
    "venvs/$(basename "$NEW")"|"$PREV") ;;
    *) rm -rf "$dir" ;;
  esac
done
echo "scanix500 $VERSION is installed in $INSTALL_DIR and running."
