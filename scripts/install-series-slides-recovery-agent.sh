#!/usr/bin/env bash
# Install once on the production Mac. The admin approval button triggers normal work;
# the timer recovers queued/interrupted series slide runs after a restart or quota cooldown.
set -Eeuo pipefail

LABEL=com.smart_answer.seriesslidesrecovery
TARGET="$HOME/Library/LaunchAgents/$LABEL.plist"
ACTIVE="${SMART_ANSWER_DEPLOY_ROOT:-/opt/homebrew/var/www/smart-answer-deploy}/active-release"
LOG="$HOME/Library/Logs/smart-answer/series-slides-recovery.log"
DOMAIN="gui/$(id -u)"
if [[ $# -gt 1 || $# -eq 1 && "$1" != --print ]]; then
  printf 'usage: %s [--print]\n' "$0" >&2
  exit 64
fi

make_plist() {
  /usr/bin/python3 - "$LABEL" "$ACTIVE" "$LOG" <<'PY'
import plistlib
import sys

label, active, log = sys.argv[1:]
script = """IFS= read -r release < "$1" || exit 1
test -f "$release/backend/pipeline/series_slides_automatic.py" || exit 0
cd "$release"
exec "$release/backend/.venv/bin/python" -m backend.pipeline.series_slides_automatic
"""
plistlib.dump({
    "Label": label,
    "ProgramArguments": ["/bin/bash", "-ec", script, label, active],
    "StartInterval": 120,
    "RunAtLoad": True,
    "StandardOutPath": log,
    "StandardErrorPath": log,
}, sys.stdout.buffer)
PY
}

if [[ "${1:-}" == --print ]]; then
  make_plist
  exit 0
fi

mkdir -p "$(dirname "$TARGET")" "$(dirname "$LOG")"
staged="$(mktemp "${TARGET}.XXXXXX")"
trap 'rm -f "$staged"' EXIT
make_plist > "$staged"
plutil -lint "$staged"
if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
  launchctl bootout "$DOMAIN/$LABEL"
fi
mv "$staged" "$TARGET"
launchctl bootstrap "$DOMAIN" "$TARGET"
