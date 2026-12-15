#!/usr/bin/env bash
set -u

stop() { echo "STOP: $1"; exit "${2:-1}"; }

TOP=$(git rev-parse --show-toplevel 2>/dev/null) || stop "not in a git work tree" 2
ROOT=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
[ "$(cd "$TOP" && pwd -P)" = "$(cd "$ROOT" && pwd -P)" ] && stop "this is the shared checkout ($ROOT); bootstrap runs in a linked worktree" 2
cd "$TOP" || stop "cannot enter $TOP" 2

if [ -e .env ]; then
  echo "BOOTSTRAP .env: kept (the worktree has one)"
elif [ -f "$ROOT/.env" ]; then
  cp "$ROOT/.env" .env || stop "cannot copy $ROOT/.env"
  echo "BOOTSTRAP .env: copied from $ROOT"
else
  echo "BOOTSTRAP .env: none in $ROOT"
fi

shared_problem() {
  local rel="$1" wt_dir sh_dir lock_rel sh_desc
  if [ "$rel" = "." ]; then
    wt_dir="."
    sh_dir="$ROOT"
    lock_rel="package-lock.json"
    sh_desc="$ROOT"
  else
    wt_dir="$rel"
    sh_dir="$ROOT/$rel"
    lock_rel="$rel/package-lock.json"
    sh_desc="$ROOT/$rel"
  fi
  [ -d "$sh_dir/node_modules" ] || { echo "$sh_desc has no node_modules"; return; }
  [ -f "$sh_dir/package-lock.json" ] || { echo "$sh_desc has no package-lock.json"; return; }
  cmp -s "$wt_dir/package-lock.json" "$sh_dir/package-lock.json" || { echo "$lock_rel differs from $sh_desc's"; return; }
  [ -f "$sh_dir/node_modules/.package-lock.json" ] || { echo "the install in $sh_desc is unfinished (no node_modules/.package-lock.json)"; return; }
  [ "$sh_dir/package-lock.json" -nt "$sh_dir/node_modules/.package-lock.json" ] && { echo "the install in $sh_desc is older than its package-lock.json"; return; }
}

bootstrap_node_modules() {
  local rel="$1" wt_nm sh_nm label sh_desc problem
  if [ "$rel" = "." ]; then
    wt_nm="node_modules"
    sh_nm="$ROOT/node_modules"
    label="node_modules"
    sh_desc="$ROOT"
  else
    wt_nm="$rel/node_modules"
    sh_nm="$ROOT/$rel/node_modules"
    label="$rel/node_modules"
    sh_desc="$ROOT/$rel"
  fi
  problem=$(shared_problem "$rel")
  if [ -L "$wt_nm" ] && [ -z "$problem" ] && [ "$(readlink "$wt_nm")" = "$sh_nm" ]; then
    echo "BOOTSTRAP $label: kept (a link to $sh_desc's install, current)"
  elif [ -d "$wt_nm" ] && [ ! -L "$wt_nm" ]; then
    echo "BOOTSTRAP $label: kept (an install of this worktree)"
  elif [ -z "$problem" ]; then
    [ -L "$wt_nm" ] && rm "$wt_nm"
    ln -s "$sh_nm" "$wt_nm" || stop "cannot link $sh_nm"
    echo "BOOTSTRAP $label: linked to $sh_desc's install (same package-lock.json, install current)"
  else
    [ -L "$wt_nm" ] && rm "$wt_nm"
    command -v npm >/dev/null 2>&1 || stop "npm is not on PATH; $problem"
    echo "BOOTSTRAP $label: installing here with npm ci, because $problem"
    if [ "$rel" = "." ]; then
      npm ci >/dev/null || stop "npm ci failed in $TOP"
    else
      (cd "$rel" && npm ci >/dev/null) || stop "npm ci failed in $TOP/$rel"
    fi
    echo "BOOTSTRAP $label: installed here"
  fi
}

lock_dirs=()
[ -f package-lock.json ] && lock_dirs+=(".")
for lf in */package-lock.json; do
  [ -f "$lf" ] || continue
  d="${lf%/package-lock.json}"
  [ "$d" = "node_modules" ] && continue
  [ -L "$d" ] && continue
  lock_dirs+=("$d")
done

if [ "${#lock_dirs[@]}" -eq 0 ]; then
  echo "BOOTSTRAP node_modules: skipped (no package-lock.json)"
else
  for rel in "${lock_dirs[@]}"; do
    bootstrap_node_modules "$rel"
  done
fi

if [ -f .gitmodules ]; then
  git submodule update --init --recursive >/dev/null 2>&1 || stop "git submodule update failed"
  echo "BOOTSTRAP submodules: updated"
else
  echo "BOOTSTRAP submodules: none"
fi
exit 0
