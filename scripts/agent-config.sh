_agent_cfg_get() {
  local prefix=$1; shift
  local c=() o=() k
  if [ "${1:-}" = -C ]; then c=(-C "$2"); shift 2; fi
  [ $# -ge 1 ] || return 2
  k=${!#}
  [ $# -gt 1 ] && o=("${@:1:$(($# - 1))}")
  git ${c[@]+"${c[@]}"} config ${o[@]+"${o[@]}"} --get "$prefix.$k" 2>/dev/null
}

agent_cfg() {
  local v rc
  v=$(_agent_cfg_get agent "$@"); rc=$?
  if [ $rc -eq 1 ]; then
    v=$(_agent_cfg_get claude "$@"); rc=$?
  fi
  [ $rc -eq 0 ] || return 1
  printf '%s\n' "$v"
}

agent_cfg_union() {
  local a c
  a=$(_agent_cfg_get agent "$@")
  c=$(_agent_cfg_get claude "$@")
  a="$a $c"; a=${a# }; a=${a% }
  [ -n "$a" ] || return 1
  printf '%s\n' "$a"
}

resolve_base() {
  local c
  if [ -n "${1:-}" ]; then
    case "$1" in -*) echo "STOP: base $1 starts with a dash"; return 1 ;; esac
    for c in "origin/$1" "$1"; do
      git rev-parse -q --verify "$c^{commit}" >/dev/null && { printf '%s\n' "$c"; return 0; }
    done
    echo "STOP: base $1 is not a branch, tag or commit here"; return 1
  fi
  c=$(git symbolic-ref -q --short refs/remotes/origin/HEAD) && { printf '%s\n' "$c"; return 0; }
  for c in origin/main origin/master main master; do
    git rev-parse -q --verify "$c" >/dev/null && { printf '%s\n' "$c"; return 0; }
  done
  echo "STOP: cannot find a base branch"; return 1
}

split_branch_type() {
  BRANCH_TYPE=
  case "$SLUG" in
    */*)
      BRANCH_TYPE=${SLUG%%/*}; SLUG=${SLUG#*/}
      local list t types=()
      list=$(agent_cfg branchTypes)
      read -ra types <<<"$list"
      for t in ${types[@]+"${types[@]}"}; do
        [ "$t" = "$BRANCH_TYPE" ] && return 0
      done
      echo "STOP: branch type '$BRANCH_TYPE' is not in git config agent.branchTypes ($list)"
      return 1 ;;
  esac
}
