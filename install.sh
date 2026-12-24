#!/usr/bin/env bash
usage() {
  cat <<'EOF'
Install the work slice of agent-config on a laptop that has GitHub Copilot CLI only.
This file is install.sh of the export (agent-config: copilot/work-install.sh). It runs
from a clone of agent-config-work, and from the export that `install.sh --profile work`
of agent-config writes, so the two installs are one code path.

  ./install.sh [--name NAME] [REPO ...]
                  render the skills, hooks, scripts and instructions of this folder,
                  link them, write the instructions file, merge the settings keys.
                  --name writes NAME in place of every "Fernando" in what it renders
                  and remembers it in ~/.local/state/agent-config-work/name; later
                  runs reuse it. NAME: letters, spaces, . - ' (at most 60).
                  REPO ...: git repos that get the commit hooks (see "Repo hooks"). With none: every git
                  repo one level below $AGENT_REPOS (default ~/dev).

Render: ~/.local/share/agent-config-work/rendered is a link to a folder with a copy of skills/,
hooks/, scripts/ and copilot-instructions.md, the name written in. Each run makes a new folder
and moves the link in one step, so a hook that runs during an install never sees half a copy.
The links below point into it, never into this folder: a `git pull` changes nothing until
this script runs again.

Writes only: ~/.local/share/agent-config-work/{rendered,rendered.*,install.lock}, ~/.local/state/agent-config-work/{installed-version,repo-path,name,backups/}, ~/.copilot/skills/<each folder in
skills/>, ~/.copilot/copilot-instructions.md,
~/.copilot/hooks/{guard.json,guard.py,agent_config.py,comment_scan.py,fresh_session.py}, ~/.claude/scripts/<each file in scripts/>,
the commit hooks of the repos (see "Repo hooks"), the keys of work-settings.json in ~/.copilot/settings.json, and the marker ~/.copilot/.agent-config-profile
(`work`: the personal install.sh of agent-config stops on this machine). Idempotent. Anything
it replaces is moved to ~/.local/state/agent-config-work/backups/<timestamp>/, except the marker, which is
never backed up or removed. Old ~/agent-config-work-backup-* folders are moved there too. It never moves anything into this folder.

Updates: by hand, `git pull --ff-only && ./install.sh` in this folder. Nothing updates by itself.
The run reuses the saved name. agent-config-work is public, so the clone reads GitHub over HTTPS
with no credential; the work network blocks SSH to GitHub.

Old updater: an earlier export had launchagent.sh, an hourly LaunchAgent that pulled and ran
this script. Each run removes what it left: the LaunchAgent com.fskroes.agent-config-work-update
(unloaded last, after all other work, whenever any of these is found), its update.sh, and its state files status and installed-sha
in ~/.local/state/agent-config-work/. The log update.log stays.

Repo hooks: scripts/repo-hooks.sh puts a commit-msg and a pre-commit hook into each repo. The pre-commit hook runs
scripts/repo_check.py: the check comment refuses a new code comment or docstring in a staged file (old ones stay), and
the other checks run only for the rules that copilot-instructions.md holds. A repo that tracks its hooks path (.husky/,
.githooks/) gets a git config hook instead (git 2.54 or newer): nothing the repo tracks changes. git config
agent.comments allow turns the comment check off for one repo; only the owner of the repo sets it.
EOF
}
set -euo pipefail
shopt -s dotglob nullglob

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="$HOME/.local/state/agent-config-work"
BACKUP_TS="$(date +%Y%m%d-%H%M%S)"
BACKUP="$STATE/backups/$BACKUP_TS"
if [[ -e "$BACKUP" ]]; then
  _bn=2
  while [[ -e "$STATE/backups/${BACKUP_TS}-${_bn}" ]]; do
    _bn=$((_bn + 1))
  done
  BACKUP="$STATE/backups/${BACKUP_TS}-${_bn}"
fi
NAME=""
REPOS=()
ORIGINAL_ARGS=("$@")
while (($#)); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --name) [[ $# -ge 2 && -n "$2" ]] || { echo "usage: ./install.sh --name NAME" >&2; exit 2; }
            NAME="$2"; shift ;;
    -*) echo "unknown option: $1 (usage: ./install.sh [--name NAME] [REPO ...])" >&2; exit 2 ;;
    *) [[ -d "$1" ]] || { echo "not a folder: $1 (usage: ./install.sh [--name NAME] [REPO ...])" >&2; exit 2; }
       REPOS+=("$1") ;;
  esac
  shift
done
FROM_STATE=0
[[ -n "$NAME" || ! -f "$STATE/name" ]] || { NAME="$(head -n 1 "$STATE/name")"; FROM_STATE=1; }
command -v python3 >/dev/null || { echo "  STOP: python3 is needed to render the files and edit settings.json" >&2; exit 1; }
if [[ -z "${AGENT_CONFIG_WORK_LOCKED:-}" ]]; then
  if [[ -n "$NAME" ]]; then
    _name_ok=0
    _name_re="^[A-Za-z][A-Za-z .'-]*$"
    _old_lc="${LC_ALL-}"
    LC_ALL=C
    if ((${#NAME} <= 60)) && [[ "$NAME" =~ $_name_re ]]; then
      _name_ok=1
    elif [[ -n "${NAME//[ -~]/}" ]]; then
      _name_ok=2
    fi
    if [[ -n "$_old_lc" ]]; then LC_ALL="$_old_lc"; else unset LC_ALL; fi
    if (( _name_ok == 2 )); then
      _name_ok=0
      if python3 -c 'import sys; n = sys.argv[1]
sys.exit(0 if len(n) <= 60 and n[0].isalpha() and all(c.isalpha() or c in " .-\x27" for c in n) else 1)' "$NAME"; then
        _name_ok=1
      fi
    fi
    if (( !_name_ok )); then
      if ((FROM_STATE)); then
        echo "  STOP: the saved name in $STATE/name has a character --name does not take. Run ./install.sh --name NAME again." >&2
      else
        echo "  STOP: --name takes letters, spaces, . - and ' only, at most 60 (for example --name \"Anne-Marie O'Brien\")" >&2
      fi
      exit 2
    fi
  fi
fi

CSET="$HOME/.copilot/settings.json"
WSET="$REPO/work-settings.json"
RENDER="$HOME/.local/share/agent-config-work/rendered"

for f in copilot-instructions.md work-settings.json hooks/guard.json hooks/guard.py hooks/agent_config.py \
         hooks/comment_scan.py hooks/fresh_session.py scripts/agent-config.sh scripts/agent-config-status.sh scripts/repo_check.py scripts/repo-hooks.sh scripts/sandbox-smoke.sh; do
  [[ -f "$REPO/$f" ]] || { echo "  STOP: missing in this export: $f" >&2; exit 1; }
done
if [[ -z "${AGENT_CONFIG_WORK_LOCKED:-}" && -z "${AGENT_CONFIG_WORK_FROM_EXPORT:-}" ]]; then
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d, dict) and d else 1)' "$WSET" 2>/dev/null \
    || { echo "  STOP: work-settings.json is not a JSON object with keys" >&2; exit 1; }
fi
WORK_NAMES=()
for d in "$REPO"/skills/*; do
  _dn="${d##*/}"
  [[ "$_dn" == .* ]] && continue
  [[ -f "$d/SKILL.md" ]] || { echo "  STOP: skills/$_dn has no SKILL.md" >&2; exit 1; }
  WORK_NAMES+=("$_dn")
done
((${#WORK_NAMES[@]})) || { echo "  STOP: this export holds no skill" >&2; exit 1; }

if [[ -z "${AGENT_CONFIG_WORK_LOCKED:-}" ]]; then
  mkdir -p "${RENDER%/*}"
  LOCK_FILE="${RENDER%/*}/install.lock"
  if command -v flock >/dev/null 2>&1; then
    exec 9>"$LOCK_FILE"
    flock 9
    AGENT_CONFIG_WORK_LOCKED=1
  else
    exec python3 -c 'import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT, 0o644)
fcntl.flock(fd, fcntl.LOCK_EX)
os.set_inheritable(fd, True)
os.execvpe("bash", ["bash"] + sys.argv[2:], dict(os.environ, AGENT_CONFIG_WORK_LOCKED="1"))' \
      "$LOCK_FILE" "${BASH_SOURCE[0]}" ${ORIGINAL_ARGS[@]+"${ORIGINAL_ARGS[@]}"}
  fi
fi

backup() {
  local p="$1" rel="${1#"$HOME"/}"
  mkdir -p "$BACKUP/${rel%/*}"
  mv "$p" "$BACKUP/$rel"
  echo "  backed up $rel"
}

link() {
  local src="$RENDER/$1" dst="$2" t=""
  [[ -e "$src" ]] || { echo "  MISSING in export: $1" >&2; return 1; }
  if [[ -L "$dst" && "$(readlink "$dst")" == "$src" ]]; then
    echo "  ok      ${dst#"$HOME"/}"
    return
  fi
  [[ -L "$dst" ]] && t="$(readlink "$dst")"
  if [[ -n "$t" && "$t" == "$REPO"/* ]]; then
    rm "$dst"
  elif [[ -e "$dst" || -L "$dst" ]]; then
    backup "$dst"
  fi
  mkdir -p "${dst%/*}"
  ln -s "$src" "$dst"
  echo "  linked  ${dst#"$HOME"/}"
}

echo "export:  $REPO"
echo "backups: ~/${BACKUP#"$HOME"/}"
echo "profile: work (GitHub Copilot CLI only)"

echo "profile marker:"
MARKER="$HOME/.copilot/.agent-config-profile"
if [[ -f "$MARKER" && "$(cat "$MARKER")" == work ]]; then
  echo "  ok      .copilot/.agent-config-profile"
else
  mkdir -p "$(dirname "$MARKER")"
  printf 'work\n' > "$MARKER"
  echo "  wrote   .copilot/.agent-config-profile (work)"
fi

SRC_TAG=""
if [[ -f "$REPO/VERSION" ]]; then
  IFS= read -r _ver_line < "$REPO/VERSION" || true
  if [[ "$_ver_line" =~ \(agent-config\ [0-9a-f]+\) ]]; then
    SRC_TAG="${BASH_REMATCH[0]}"
  fi
fi
IS_GIT_WORK=0
REPO_REAL="$(cd "$REPO" && pwd -P)"
TOP_RAW="$(git -C "$REPO" rev-parse --show-toplevel 2>/dev/null || true)"
TOP_REAL=""
[[ -n "$TOP_RAW" && -d "$TOP_RAW" ]] && TOP_REAL="$(cd "$TOP_RAW" && pwd -P)"
if [[ -n "$TOP_REAL" && "$TOP_REAL" == "$REPO_REAL" ]] && git -C "$REPO" rev-parse --verify HEAD >/dev/null 2>&1; then
  IS_GIT_WORK=1
  WORK_DATE="$(git -C "$REPO" log -1 --date=short --format=%cd 2>/dev/null | tr - .)"
  WORK_SHA="$(git -C "$REPO" rev-parse --short=7 HEAD 2>/dev/null || true)"
  INSTALLED_VERSION="${WORK_DATE:-$(date -u +%Y.%m.%d)}+${WORK_SHA:-unknown}${SRC_TAG:+ $SRC_TAG}"
elif [[ -f "$REPO/VERSION" && -s "$REPO/VERSION" ]]; then
  INSTALLED_VERSION="$(head -n 1 "$REPO/VERSION")"
else
  INSTALLED_VERSION="$(date -u +%Y.%m.%d)+unknown"
fi

echo "render:"
SETTINGS_TMP="${RENDER%/*}/settings.merged.$$"
SETTINGS_STATUS_FILE="${RENDER%/*}/settings.status.$$"
trap 'rm -f "$SETTINGS_TMP" "$SETTINGS_STATUS_FILE"' EXIT
python3 - "$REPO" "$RENDER" "$NAME" "$INSTALLED_VERSION" "$CSET" "$WSET" "$SETTINGS_TMP" "$SETTINGS_STATUS_FILE" <<'PY' || { echo "  STOP: could not render the export into $RENDER" >&2; exit 1; }
import copy, json, os, shutil, sys, tempfile
src, link, name, version, cset_path, wset_path, out_tmp, out_status = sys.argv[1:9]
base = os.path.dirname(link)   # this run holds install.lock here, so no other run renders now
os.makedirs(base, exist_ok=True)
new = tempfile.mkdtemp(prefix="rendered.", dir=base)
cur = ""
try:
    for top in ("skills", "hooks", "scripts", "copilot-instructions.md"):
        root = os.path.join(src, top)
        files = [root] if os.path.isfile(root) else [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs]
        for path in files:
            rel = os.path.relpath(path, src)
            if os.path.basename(path) == ".DS_Store" or "__pycache__" in rel.split(os.sep):
                continue
            if os.path.islink(path):
                sys.exit(f"  STOP: {rel} is a symlink")
            data = open(path, "rb").read()
            if name:
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    pass   # not text: copied as it is
                else:
                    data = text.replace("Fernando", name.replace("'", "\\'") if path.endswith(".py") else name).encode("utf-8")
            if rel == "copilot-instructions.md" and version:
                lines = data.decode("utf-8").splitlines(keepends=True)
                prefix = "<!-- Generated by install.sh --profile work."
                if lines and lines[0].startswith(prefix):
                    lines[0] = f"{prefix} Version: {version}.{lines[0][len(prefix):]}"
                else:
                    lines.insert(0, f"<!-- Version: {version} -->\n")
                data = "".join(lines).encode("utf-8")
            out = os.path.join(new, rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "wb") as f:
                f.write(data)
            shutil.copymode(path, out)
    os.chmod(new, 0o755)

    def tree(top):   # every file: path, mode, bytes; not the __pycache__ that a run of guard.py leaves
        return sorted((os.path.relpath(os.path.join(d, f), top), os.stat(os.path.join(d, f)).st_mode,
                       open(os.path.join(d, f), "rb").read())
                      for d, _, fs in os.walk(top) if "__pycache__" not in d.split(os.sep) for f in fs)

    # The link holds a plain folder name next to it (written below). Joined to base, not resolved:
    # the cleanup at the end compares paths of the same form ($HOME may sit behind a symlink).
    t = os.readlink(link) if os.path.islink(link) else ""
    cur = os.path.join(base, t) if t.startswith("rendered.") and "/" not in t else ""
    if cur and os.path.isdir(cur) and not os.path.islink(cur) and tree(cur) == tree(new):
        shutil.rmtree(new)   # the same copy: a rerun changes nothing
        new = cur
    else:
        tmp = link + ".tmp"
        if os.path.lexists(tmp):
            os.remove(tmp)
        os.symlink(os.path.basename(new), tmp)
        os.replace(tmp, link)   # one rename: the link points at the old copy or the new one, never at nothing
except BaseException:
    if new != cur:
        shutil.rmtree(new, ignore_errors=True)
    raise
# Older copies, and the copy of a run that died halfway. Never the one the link points at.
live = os.readlink(link)
for e in os.listdir(base):
    p = os.path.join(base, e)
    if e.startswith("rendered.") and e != live and p != new and os.path.isdir(p) and not os.path.islink(p):
        shutil.rmtree(p, ignore_errors=True)

def compute_settings():
    try:
        want = json.load(open(wset_path))
    except Exception:
        return "1", ""
    if not os.path.exists(cset_path):
        data = {}
    else:
        try:
            raw = open(cset_path).read()
        except OSError:
            return "1", ""
        if not raw.strip():
            data = {}
        else:
            try:
                data = json.loads(raw)
            except ValueError:
                return "20", ""
            if not isinstance(data, dict):
                return "20", ""

    def merge(dst, s):
        for k, v in s.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                merge(dst[k], v)
            else:
                dst[k] = copy.deepcopy(v)

    old = json.dumps(data, sort_keys=True)
    merge(data, want)
    if json.dumps(data, sort_keys=True) == old:
        return "0", ""
    return "10", json.dumps(data, indent=2, ensure_ascii=False) + "\n"

st_code, merged_txt = compute_settings()
with open(out_status, "w", encoding="utf-8") as sf:
    sf.write(st_code)
if st_code == "10":
    with open(out_tmp, "w", encoding="utf-8") as tf:
        tf.write(merged_txt)
PY
echo "  wrote   ${RENDER#"$HOME"/}${NAME:+ (for $NAME)}"
mkdir -p "$STATE"
[[ -z "$NAME" ]] || printf '%s\n' "$NAME" > "$STATE/name"
if [[ -f "$STATE/installed-version" && "$(cat "$STATE/installed-version")" == "$INSTALLED_VERSION" ]]; then
  echo "  ok      .local/state/agent-config-work/installed-version ($INSTALLED_VERSION)"
else
  printf '%s\n' "$INSTALLED_VERSION" > "$STATE/installed-version"
  echo "  wrote   .local/state/agent-config-work/installed-version ($INSTALLED_VERSION)"
fi
if ((IS_GIT_WORK)); then
  printf '%s\n' "$REPO" > "$STATE/repo-path"
fi

echo "copilot skills:"
ours() {
  [[ -L "$1" ]] || return 1
  local t; t="$(readlink "$1")"
  [[ "$t" == /* ]] || t="$(dirname "$1")/$t"
  case "$t" in
    "$RENDER"/*|"$REPO"/*) return 0 ;;
    */claude/skills/*|*/codex/skills/*) [[ ! -e "$1" || -f "${t%/*/skills/*}/copilot/work-skills.txt" ]] ;;
    */claude/skills-attic/*) [[ -f "${t%/claude/skills-attic/*}/copilot/work-skills.txt" ]] ;;
    *agent-config-work*/skills/*|*/.work-export/skills/*) [[ ! -e "$1" ]] ;;
    *) return 1 ;;
  esac
}
for name in "${WORK_NAMES[@]}"; do
  dst="$HOME/.copilot/skills/$name"
  if [[ -e "$dst" || -L "$dst" ]] && ! ours "$dst"; then
    echo "  WARN    .copilot/skills/$name is taken by a skill that is not from this export, left alone" >&2
    continue
  fi
  link "skills/$name" "$dst"
done
for e in "$HOME/.copilot/skills"/*; do
  ours "$e" || continue
  name="$(basename "$e")"
  listed=0
  for n in "${WORK_NAMES[@]}"; do [[ "$n" == "$name" ]] && listed=1; done
  ((listed)) && continue
  rm "$e"
  echo "  removed .copilot/skills/$name (our link, not in this export)"
done

echo "copilot instructions:"
CI="$HOME/.copilot/copilot-instructions.md"
RENDERED="$RENDER/copilot-instructions.md"
if [[ -f "$CI" && ! -L "$CI" ]] && cmp -s "$RENDERED" "$CI"; then
  echo "  ok      .copilot/copilot-instructions.md${NAME:+ (for $NAME)}"
else
  [[ -e "$CI" || -L "$CI" ]] && backup "$CI"
  mkdir -p "$(dirname "$CI")"
  cp "$RENDERED" "$CI"
  echo "  wrote   .copilot/copilot-instructions.md${NAME:+ (for $NAME)}"
fi

echo "copilot hooks, worktree scripts, capped_run.py:"
link hooks/guard.json "$HOME/.copilot/hooks/guard.json"
link hooks/guard.py   "$HOME/.copilot/hooks/guard.py"
link hooks/agent_config.py "$HOME/.copilot/hooks/agent_config.py"
link hooks/comment_scan.py "$HOME/.copilot/hooks/comment_scan.py"
link hooks/fresh_session.py "$HOME/.copilot/hooks/fresh_session.py"
for f in "$REPO"/scripts/*; do
  _fn="${f##*/}"
  [[ "$_fn" == .* ]] && continue
  link "scripts/$_fn" "$HOME/.claude/scripts/$_fn"
done

echo "repo hooks:"
if ((${#REPOS[@]})) || [[ -d "${AGENT_REPOS:-$HOME/dev}" ]]; then
  bash "$HOME/.claude/scripts/repo-hooks.sh" install ${REPOS[@]+"${REPOS[@]}"} \
    || echo "  WARN    some repo hooks were not installed, see above" >&2
else
  echo "repo hooks: 0 installed, 0 unchanged, 0 skipped, 0 errors"
fi

echo "copilot settings.json:"
status="$(cat "$SETTINGS_STATUS_FILE" 2>/dev/null || echo 1)"
case "$status" in
  0)  echo "  ok      .copilot/settings.json" ;;
  10) [[ -e "$CSET" ]] && backup "$CSET"
      mkdir -p "${CSET%/*}"
      mv "$SETTINGS_TMP" "$CSET"
      echo "  wrote   .copilot/settings.json (keys from work-settings.json)" ;;
  20) echo "  WARN    .copilot/settings.json is not valid JSON, left alone. Merge work-settings.json into it by hand." >&2 ;;
  *)  echo "  WARN    could not read .copilot/settings.json (python3 exit $status), left alone." >&2 ;;
esac
rm -f "$SETTINGS_TMP" "$SETTINGS_STATUS_FILE"

OLD_LABEL=com.fskroes.agent-config-work-update
OLD_PLIST="$HOME/Library/LaunchAgents/$OLD_LABEL.plist"
OLD_UPD_DIR="$HOME/.local/share/agent-config-work-update"
OLD_FOUND=0
echo "old hourly updater:"
if [[ -e "$OLD_PLIST" || -e "$OLD_UPD_DIR/update.sh" || -e "$STATE/installed-sha" || -e "$STATE/status" ]]; then
  OLD_FOUND=1
  rm -f "$OLD_PLIST" "$OLD_UPD_DIR/update.sh" "$STATE/installed-sha" "$STATE/status"
  rmdir "$OLD_UPD_DIR" 2>/dev/null || true
  echo "  removed $OLD_LABEL: update by hand from now on"
else
  echo "  none"
fi

if [[ -d "$BACKUP" ]]; then
  echo "backed up $(find "$BACKUP" \( -type f -o -type l \) | wc -l | tr -d ' ') file(s) to ~/${BACKUP#"$HOME"/}"
else
  echo "(nothing needed backing up)"
fi
ADOPTED=0
for d in "$HOME"/agent-config-work-backup-*; do
  [[ -d "$d" && ! -L "$d" ]] || continue
  dest="$STATE/backups/${d##*/agent-config-work-backup-}"
  if [[ -e "$dest" ]]; then
    echo "  WARN    ~/${d##*/} not moved: ~/${dest#"$HOME"/} exists" >&2
    continue
  fi
  mkdir -p "$STATE/backups"
  mv "$d" "$dest"
  ADOPTED=$((ADOPTED + 1))
done
if ((ADOPTED)); then
  echo "moved $ADOPTED old backup folder(s) out of ~ into ~/.local/state/agent-config-work/backups/"
fi
echo
echo "Done. Check these by hand on the work laptop (Copilot needs a login):"
echo "  1. copilot -> /login"
echo "  2. /skills list shows exactly the folders in skills/ of this export"
echo "  3. Ask it to run: git commit --no-verify  -> the guard must deny it"
echo "  4. Make a commit: git log -1 --format=%B has no Co-authored-by: Copilot line"
echo "To update: git pull --ff-only && ./install.sh in this folder. Nothing updates by itself."
if ((OLD_FOUND)) && command -v launchctl >/dev/null && [[ -z "${AGENT_CONFIG_NO_LAUNCHCTL:-}" ]]; then
  launchctl bootout "gui/$(id -u)/$OLD_LABEL" 2>/dev/null || true
fi
