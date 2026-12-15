#!/usr/bin/env bash
set -u
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || printf %s "${BASH_SOURCE[0]}")")/agent-config.sh" \
  || { echo "STOP: agent-config.sh is missing next to this script, run install.sh again"; exit 1; }
SLUG=${1:-}
split_branch_type || exit 1
case "$SLUG" in
  ''|*[!a-z0-9-]*|-*|*-|*-*-*-*) echo "STOP: usage: worktree-setup.sh [type/]<slug> [base] (lowercase letters, digits, dashes, three words at most)"; exit 1 ;;
esac
[ $# -le 2 ] || { echo "STOP: usage: worktree-setup.sh [type/]<slug> [base]"; exit 1; }

git fetch -q origin 2>/dev/null
git remote set-head -a origin >/dev/null 2>&1
BASE_ARG=${2:-}
BASE=$(resolve_base "$BASE_ARG") || { echo "$BASE"; exit 1; }
unused_base() { [ -z "$BASE_ARG" ] || echo "NOTE: $1 exists, base $BASE_ARG not used" >&2; }

if [ "$(agent_cfg mode)" = solo ]; then
  NAME=${BRANCH_TYPE:+$BRANCH_TYPE/}$SLUG
  HERE=$(git branch --show-current)
  [ "$HERE" = "$NAME" ] && { unused_base "$NAME"; echo "SOLO $NAME"; exit 0; }
  DEFAULT=$(resolve_base "")
  if [ -n "$HERE" ] && [ "$HERE" != "${BASE#origin/}" ] && [ "$HERE" != "${DEFAULT#origin/}" ]; then
    unused_base "$HERE"
    echo "NOTE: kept $HERE, the branch checked out here: commit on it, do not rebase, merge or leave it" >&2
    git status --porcelain | grep -q . && echo "NOTE: $HERE has uncommitted changes from before this session, commit only your own files" >&2
    echo "SOLO $HERE"; exit 0
  fi
  git status --porcelain | grep -q . && { echo "STOP: commit or stash first"; exit 1; }
  git switch -qc "$NAME" "$BASE" || exit 1
  echo "SOLO $NAME"; exit 0
fi

SID=${CLAUDE_CODE_SESSION_ID:-${COPILOT_AGENT_SESSION_ID:-${ANTIGRAVITY_CONVERSATION_ID:-}}}
SID=$(printf %s "$SID" | LC_ALL=C tr -c 'A-Za-z0-9_-' '_')
SID=${SID:0:8}
[ -n "$SID" ] || { echo "STOP: CLAUDE_CODE_SESSION_ID, COPILOT_AGENT_SESSION_ID and ANTIGRAVITY_CONVERSATION_ID are unset, every session would share one worktree"; exit 1; }
ROOT=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
KEY=$(basename "$ROOT")-$(printf %s "$ROOT" | cksum | cut -d' ' -f1)

PRIMARY="$HOME/.claude-worktrees"
FALLBACK="$HOME/.local/.claude-worktrees"
PROBE=${WORKTREE_PROBE_SECONDS:-5}
answers() {
  ( mkdir -p "$1" && : > "$1/.probe-$SID" && rm -f "$1/.probe-$SID" ) </dev/null >/dev/null 2>&1 &
  local p=$! i=0
  while [ $i -lt $((PROBE * 10)) ]; do
    kill -0 "$p" 2>/dev/null || { wait "$p"; return; }
    sleep 0.1; i=$((i + 1))
  done
  pkill -9 -P "$p" 2>/dev/null; kill -9 "$p" 2>/dev/null; disown "$p" 2>/dev/null
  return 1
}
registered() {
  [ -d "$1" ] && git worktree list --porcelain | grep -qFx "worktree $(cd "$1" && pwd -P)"
}
if registered "$FALLBACK/$KEY/$SID"; then
  WT="$FALLBACK/$KEY/$SID"
elif answers "$PRIMARY/$KEY"; then
  WT="$PRIMARY/$KEY/$SID"
else
  WT="$FALLBACK/$KEY/$SID"
  echo "NOTE: $PRIMARY did not answer in ${PROBE}s, using $FALLBACK" >&2
fi

OWNER=$(agent_cfg branchPrefix)
[ -n "$OWNER" ] || OWNER=$(gh api user --jq .login 2>/dev/null)
[ -n "$OWNER" ] || OWNER=$(git config user.email | cut -d@ -f1)
[ -n "$OWNER" ] || { echo "STOP: git config agent.branchPrefix YOUR_HANDLE"; exit 1; }
git config agent.branchPrefix "$OWNER"

BRANCH="${BRANCH_TYPE:-$OWNER}/$SLUG-$SID"
if registered "$WT"; then
  unused_base "$BRANCH"; echo "re-attaching to existing worktree"
elif git show-ref -q --verify "refs/heads/$BRANCH"; then
  HELD=$(git worktree list --porcelain | awk -v b="branch refs/heads/$BRANCH" '/^worktree /{w=substr($0,10)} $0==b{print w}')
  [ -z "$HELD" ] || { echo "STOP: $BRANCH is checked out at $HELD, which this setup cannot use; if its drive is not answering, remount it, or start this task under a new slug"; exit 1; }
  unused_base "$BRANCH"; echo "reusing branch $BRANCH"
  git worktree add "$WT" "$BRANCH" || { echo "STOP: git worktree add $WT $BRANCH failed"; exit 1; }
else
  git worktree add -b "$BRANCH" "$WT" "$BASE" || { echo "STOP: git worktree add $WT failed"; exit 1; }
fi
echo "WORKTREE $WT"
