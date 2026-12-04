#!/usr/bin/env bash
# Install once on the production Mac. The admin button triggers normal work;
# the timer recovers jobs after a missed notification or process restart.
set -Eeuo pipefail

LABEL=com.smart_answer.scripturestudyrecovery
TARGET="$HOME/Library/LaunchAgents/$LABEL.plist"
ACTIVE="${SMART_ANSWER_DEPLOY_ROOT:-/opt/homebrew/var/www/smart-answer-deploy}/active-release"
LOG="$HOME/Library/Logs/smart-answer/scripture-study-recovery.log"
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
test -f "$release/backend/pipeline/scripture_study_automatic.py" || exit 0
cd "$release"
exec "$release/backend/.venv/bin/python" -m backend.pipeline.scripture_study_automatic
"""
plistlib.dump({
    "Label": label,
    "ProgramArguments": ["/bin/bash", "-ec", script, label, active],
    "StartInterval": 60,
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
