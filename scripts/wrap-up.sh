#!/usr/bin/env bash
# Finish a card: open the pull request, and later clean the worktree away.
#
#   scripts/wrap-up.sh                      # open the PR for this branch (Closes #N)
#   scripts/wrap-up.sh --part-of            # link with Part of #N (keep iterative ticket open)
#   scripts/wrap-up.sh --title "..." --body-file pr.md
#   scripts/wrap-up.sh --cleanup            # after it merges
#
# The `Closes #N` line is the whole reason this is a script. GitHub will not
# create that link after the merge, and `deployed-issues.sh` reports only real
# links, so a ticket connected afterwards is invisible to whoever is asking
# what shipped. Deriving it from the branch name means it cannot be forgotten.
#
# Nothing here sets the board to Done. The board does that itself, from the
# issue closing, and `Closes #N` closes the issue on merge -- #100, #102 and
# #105 all went Done with nobody touching them.
set -Eeuo pipefail

fail() { printf 'wrap-up: %s\n' "$*" >&2; exit 1; }
command -v gh >/dev/null 2>&1 || fail "gh is required"

CLEANUP=0 PART_OF=0 TITLE="" BODY_FILE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --cleanup)   CLEANUP=1; shift ;;
    --part-of)   PART_OF=1; shift ;;
    --title)     TITLE="${2:-}"; shift 2 ;;
    --body-file) BODY_FILE="${2:-}"; shift 2 ;;
    -h|--help)   sed -n '2,9p' "$0"; exit 0 ;;
    *)           fail "unknown argument: $1" ;;
  esac
done

BRANCH="$(git branch --show-current)" || fail "not a git checkout"
[[ -n "$BRANCH" ]] || fail "detached HEAD: check out the card's branch first"
[[ "$BRANCH" != "main" ]] || fail "on main — work happens on a card's branch, in its own worktree"
[[ "$BRANCH" =~ ^(wkp|ops)-([0-9]+)- ]] \
  || fail "branch '$BRANCH' does not name a card; expected wkp-<n>-… or ops-<n>-…"
NUMBER="${BASH_REMATCH[2]}"

if (( CLEANUP )); then
  state="$(gh pr view "$BRANCH" --json state -q .state 2>/dev/null || echo NONE)"
  [[ "$state" == "MERGED" ]] || fail "pull request for $BRANCH is $state, not MERGED — nothing to clean up yet"
  root="$(git rev-parse --show-toplevel)"
  [[ -x "$root/scripts/reconcile-closed-worktrees.sh" ]] \
    || fail "lifecycle reconciler is missing from $BRANCH"
  issue_state="$(gh issue view "$NUMBER" --json state -q .state 2>/dev/null || echo UNKNOWN)"
  if [[ "$issue_state" == "CLOSED" ]]; then
    exec "$root/scripts/reconcile-closed-worktrees.sh" --issue "$NUMBER"
  fi
  pr_body="$(gh pr view "$BRANCH" --json body -q .body 2>/dev/null || true)"
  if (( PART_OF )) || grep -qE "(^|[[:space:]])Part of #${NUMBER}([^0-9]|$)" <<<"$pr_body"; then
    [[ -z "$(git status --porcelain)" ]] || fail "dirty worktree — commit or clean before removing $root"
    main_checkout="$(git worktree list --porcelain | awk '/^worktree /{print substr($0, 10); exit}')"
    cd "$main_checkout"
    git worktree remove "$root"
    printf 'wrap-up: removed merged --part-of worktree %s (issue #%s remains %s)\n' "$root" "$NUMBER" "$issue_state"
    exit 0
  fi
  fail "issue #$NUMBER is $issue_state, not CLOSED — cleanup would hide a tracking error (pass --part-of for merged iterative PRs)"
fi

[[ -z "$(git status --porcelain)" ]] || fail "uncommitted changes — commit them before opening the PR"

# A branch that changes the essay reviewer -- its prompt, the two-way rules it
# shares with the author, or its model -- calibrates it here, once, against the
# owner's key. Writing an essay never stops for this (#494).
git fetch --quiet origin main
if git diff --name-only origin/main...HEAD \
     | grep -qE '^backend/pipeline/prompts/draft_first_two_way_(review|rules)\.md$' \
   || git diff origin/main...HEAD -- backend/pipeline/draft_first_review_runner.py | grep -qE '^[+-]REVIEW_MODEL'; then
  backend/.venv/bin/python scripts/draft-first-calibrate.py --if-needed \
    || fail "the changed reviewer no longer agrees with the owner's calibration key — see the rows above"
fi

git push --quiet -u origin "$BRANCH"

if url="$(gh pr view "$BRANCH" --json url,state -q 'select(.state == "OPEN") | .url' 2>/dev/null)" && [[ -n "$url" ]]; then
  printf '%s\n' "$url"
  printf 'already open · pushed %s\n' "$BRANCH" >&2
  exit 0
fi

[[ -n "$TITLE" ]] || TITLE="$(git log -1 --pretty=%s)"
link_verb="Closes"
(( PART_OF )) && link_verb="Part of"
body="${link_verb} #${NUMBER}"
[[ -n "$BODY_FILE" ]] && body="$(printf '%s #%s\n\n%s' "$link_verb" "$NUMBER" "$(cat "$BODY_FILE")")"
gh pr create --base main --head "$BRANCH" --title "$TITLE" --body "$body"
