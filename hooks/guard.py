#!/usr/bin/env python3
RULES = """PreToolUse guard: the CLAUDE.md rules that a machine can check.

Reads the hook payload on stdin. Prints a deny or ask decision as JSON, or
nothing to allow. Any internal error allows the call: a broken guard must never
lock every session out of its tools. Each deny and ask also adds one line to
DECISION_LOG (rule id, decision, tool, agent, repo; never the command text).

`--format copilot` prints the decision the way GitHub Copilot CLI reads it: the
same fields at the top level, not inside Claude Code's `hookSpecificOutput`.
Copilot sends the Claude-style payload (`tool_name`, `tool_input`) when the hook
is registered under the PascalCase event `PreToolUse` (copilot/hooks/guard.json).
It sends no `transcript_path`: copilot_payload() adds the session's events.jsonl,
so the rules that read the transcript (fresh-session, runaway-session) hold there too.
A Copilot sub-agent call carries `agent_id`, like Claude Code's.

Rules (each one names the CLAUDE.md section it enforces):
  shared-checkout   Edit/Write in the shared checkout of a team-mode repo   ("Branching")
  home-child        Edit/Write/MultiEdit/NotebookEdit in a child repo, by a session that runs in a Home Repo,
                    outside the worktrees that session made with worktree-child.sh (a repo nested in one
                    of them, such as atlas studio/, counts as inside it). Files outside a git
                    work tree and a Copilot sub-agent call are not gated   ("Repos", root CLAUDE.md)
  changes-log       Edit/Write to agent-config's changes.md in a shared checkout, also through ~/.claude,
                    or Bash that names it other than to read it: log-change.sh does it ("Tests and evals")
  branch-in-shared  git switch/checkout in the shared checkout of a team repo ("Branching")
  no-verify         --no-verify on commit/push/merge/rebase, or git commit -n ("Safety")
  force-push        force push without both lease flags, or to main/master    ("Safety")
  push-main         plain push to main/master in a team-mode repo             ("Branching")
  merge-own         gh pr merge in a team repo -> ask; denied where agent.selfMerge sends it
                    through ~/.claude/scripts/self-merge.sh                    ("Branching")
  self-merge-config git config writes to the self-merge keys, or an edit of a git config
                    file: Fernando sets what may merge without a human merge ("Branching")
  destructive       git reset --hard, git clean -f, git checkout --, working-tree git restore,
                    git stash drop (except same-session worktree stash) / clear, rm -rf on / or ~ -> ask ("Safety")
  empty-var-path    rm/rsync/cp/mv on a path that starts with $VAR/ when VAR may be empty -> ask ("Safety")
  production-confirm  Bash that deploys to production (wrangler/fly deploy, vercel --prod, kubectl mutate)
                    or restarts/stops a remote service over ssh -> ask        ("Safety")
  unbounded-test    swift test/build, xcodebuild build/test or a make test target that does not go
                    through ~/.claude/scripts/capped_run.py                   ("Tests and evals")
  subagent-wait     a sub-agent Bash wait (until/while loop, sleep, wait, tail -f) in the foreground with a
                    timeout over 270 s (on Copilot: not mode async, initial_wait over 270). Sub-agent requests
                    use the 5 minute prompt cache, so a longer wait makes the next request write the whole
                    context again                                             ("large-task", step 1)
  task-complete     Copilot only: a main-session task_complete whose message shows no reply text, when the
                    message holds a narration reasoning block (Copilot hides it like thinking) and the summary is
                    under 250 characters or points at text "above", or when the summary points at text above and
                    no reply text was shown since the user's last message. Found in the session's events.jsonl,
                    polled for up to 3 s (the CLI writes the message after the hook starts). Denied once per
                    interaction, so the retry always passes; anything it cannot read is allowed
                    (github/copilot-cli#5664)                                 (copilot/work-overlay.md)
  secret-read       Bash that names a claude-secret Keychain item (service or account) or runs `security
                    dump-keychain`, or Read of ~/.ssh/*, ~/.aws/*, ~/.zsh_secrets, .env, .env.*, .secret or
                    secrets.env (after normalizing .. and symlinks; allows .env.example/.sample/.template,
                    .env.test/.testing and local test fixtures for repo env files only)     ("Safety")
  secret-stage      git add that would stage a credential file (.secret, .env, secrets.env) at any depth:
                    the file is not in .gitignore. Judged by `git add --dry-run` with the same arguments; an
                    argument the shell still expands ($F, $(...)) is judged as -A over the whole repo  ("Safety")
  fresh-session     the main session runs worktree-next.sh while its context is over 150k tokens: the next
                    task starts in a new session                              ("Branching", second task)
  new-doc           a Write that creates a .md file in a git work tree, outside the session scratchpad,
                    ~/.claude, repo skill folders (.claude/skills/<name>/) and the repos/ and docs/ folders of a
                    Home Repo (git config agent.home true), in a turn whose user prompt
                    names no Markdown, doc or README                          ("How to work")
  sudo              Bash that runs sudo, also behind env, command, xargs, bash -c and eval -> ask: Fernando
                    runs it                                                   ("After every task")
  base64            Bash that prints base64 text: base64 or openssl base64 as the last stage of a pipeline,
                    or piped only into head, tail, cat, tr, fold, cut or a grep that prints lines, also in a
                    heredoc a shell runs; with no decode flag, no output redirect and no -o/-out/--output
                                                                              ("Context window")
  offload           on a production host only (git config agent.offload deny, set --global by Fernando): a Workflow
                    call, an Agent call with isolation "worktree" or "remote", a delegate_task with isolation
                    "worktree", a t3_thread_launch that makes a worktree, a create_threads batch of 3 or more,
                    or worktree-child.sh --variant. Calls aimed at another T3 environment pass. The message names
                    the cloud-agnostic routine path (services/routines/cli.py, with RemoteTrigger as one optional
                    target). git config agent.offload allow in a repo lifts
                    it there; Fernando sets both values, never an agent. Free disk and the number of live worktrees are not read: parallel calls
                    in one message would all pass a count taken before any of them starts
  long-job          a t3_thread_launch with a message, a delegate_task with isolation "worktree" or a create_threads
                    call that names no environmentId, when t3_place.py finds the repo on the linked always-on host:
                    the message gives the environmentId and projectId to use. An environmentId of this machine passes:
                    that is how an agent says the work needs this Mac. When the host cannot take it, the call passes
                    with a note that says why
  pr-body           gh pr create with no body or with --fill, or a body that does not say how it was tested
                    and what outcome it moves                                 ("After every task")
  claude-delegate   under --format antigravity: a delegate_task, t3_thread_launch or create_threads call
                    targeting claudeAgent (providerInstanceId, driverKind, provider or instanceId).
                    Antigravity sessions keep subagents on Antigravity (invoke_subagent or providerInstanceId
                    "antigravity"). git config agent.claudeDelegate allow lifts it; Fernando sets that key,
                    never an agent                                            ("Antigravity Harness Notes")
  symlink-node-modules  npm/pnpm/yarn/bun install, ci, add, remove, update, prune, dedupe or rebuild in a
                    directory whose node_modules is a symlink (for example from worktree-bootstrap.sh),
                    unless the same command unlinks or removes node_modules (without a trailing slash) first.
                    Mutating through the symlink empties or alters the shared checkout's node_modules
                                                                              ("Branching")
  solo-risky-merge  git merge or direct push to main/master in a solo repo when commits touch migrations,
                    deploy config, secrets or production data                 ("Branching")
  solo-merge-verify git merge into main/master in a solo repo with a verify-<app> skill or agent.verifyCmd
                    when the session transcript shows no verify run           ("Branching")
  parallel-isolation  Agent/Task/delegate_task spawning a parallel or tournament builder without
                    isolation "worktree" (or worktree-child.sh --variant)     ("Branching")
  thread-wait-poll  tight polling (timeoutMs < 10000) or repeated t3_thread_wait calls (direct or via
                    tool_call) in one turn or window: wait on reactive completion instead of polling
                                                                              ("Fan-out")
  runaway-session   the main session reached the compaction cap (GUARD_MAX_COMPACTIONS, default 4) or
                    subagent spawn cap (GUARD_MAX_SUBAGENTS, default 30; 0 disables either) -> ask once
                    per threshold step; sub-agents (agent_id) and task_complete are not gated
                                                                              ("Branching", "Fan-out")
  chrome-headless-screenshot  Bash that invokes Chrome or Chromium directly with --screenshot,
                    --virtual-time-budget or --dump-dom: bare headless Chrome hangs on SSE, WebSocket
                    and rAF pages; use a bounded CDP or Playwright screenshot script instead
  overnight-paused  an edit, a git write or a worktree removal in a worktree that overnight.py paused, or a push or
                    branch delete that names its branch from elsewhere. Ends at the pause time or on resume
                                                                              ("Branching")
  pr-approve        Bash invoking pr_approve.py / pr-approve.py or modifying ~/.local/state/pr-steward/,
                    or Edit/Write in ~/.local/state/pr-steward/: only Fernando records human_approval
                                                                              ("Branching")
  uv-workspace-sync Bash running `uv sync` without `--all-packages`, `--package`, or `--inexact` in a
                    uv virtual workspace root (`[tool.uv.workspace]` with `package = false` or empty
                    root dependencies): plain `uv sync` uninstalls every workspace member from `.venv`
                                                                              ("Safety")
  internal-tmp      when TMPDIR or CLAUDE_CODE_TMPDIR is redirected off the internal disk (e.g.
                    /Volumes/Data/agent-tmp), Bash that overrides TMPDIR/CLAUDE_CODE_TMPDIR back to
                    /tmp or /private/tmp, or creates/clones/copies directories into /tmp or /private/tmp
                    (mktemp, mkdir, git clone, git worktree add, rsync, cp -r/-R/-a): use "$TMPDIR"
                                                                              ("Safety")
"""
import ast, base64, glob, json, os, posixpath, re, shlex, subprocess, sys, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import agent_config


HOME = os.path.expanduser("~")
SCRATCH_REPO_RE = re.compile(r"/claude-\d+/[^/]+/[^/]+/scratchpad(?:/|$)")
LIVE_EDIT_ROOTS = tuple(os.path.join(HOME, d) + os.sep for d in
                        (".claude", ".codex", os.path.join(".copilot", "skills"), os.path.join(".copilot", "hooks"),
                         os.path.join(".gemini", "config"),
                         os.path.join(".t3", "userdata", "providers", "antigravity")))


def is_scratch_path(path):
    absp = os.path.abspath(os.path.expanduser(path))
    t3_root = os.path.join(os.path.expanduser("~"), ".t3", "scratch")
    if absp == t3_root or absp.startswith(t3_root + os.sep):
        return True
    return bool(SCRATCH_REPO_RE.search(absp))
PROD_REMOTE_OP = re.compile(
    r"\b(?:launchctl\s+(?:kickstart|bootout|bootstrap|stop|unload|load)\b"
    r"|systemctl\s+(?:restart|stop|reload|start)\b"
    r"|docker(?:\s+compose|-compose)\s+(?:up|down|restart)\b"
    r"|pm2\s+(?:restart|reload|stop|delete)\b)"
    r"|(?:^|[\s;&|])(?:\./|scripts/)deploy\b",
    re.I,
)
MAIN = ("main", "master")
SELF_MERGE_KEYS = re.compile(r"(agent|claude)(\.(selfmerge|selfmergeexclude|selfmergemethod|verifycmd|testcmd|deploycmd|verify|home|cleanup|cleanuphome|cleanupcap|comments|offload|claudedelegate))?",
                             re.I)
SELF_MERGE_CONFIG = ("self-merge-config: Fernando sets agent.selfMerge, verifyCmd, testCmd, deployCmd, selfMergeExclude, "
                     "selfMergeMethod, verify, home, cleanup, cleanupHome, cleanupCap, comments, offload and claudeDelegate, never an agent. They decide what merges without Fernando, "
                     "which repos need a verify skill, which repo is the Home Repo, where cleanup issues go and how many may be open, which repo may hold code comments, whether heavy agent work may run on a production host and whether Antigravity may delegate to claudeAgent. The old names claude.<key> count too. Give Fernando the git config command to run with the ! prefix.")
PR_STEWARD_STATE_DIR = os.path.join(HOME, ".local", "state", "pr-steward")
PR_APPROVE_BIN_RE = re.compile(r"(?:^|/)pr[-_]approve(?:\.py)?$", re.I)
PR_APPROVE_TEXT_RE = re.compile(r"\bpr[-_]approve(?:\.py)?\b|\bhuman_approval\b|pr-steward", re.I)
PR_APPROVE_PY_BIN_RE = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?|pypy3?(?:\.\d+)*)$", re.I)
PR_APPROVE_PY_ALLOWED_IMPORTS = frozenset({
    "json", "os", "os.path", "glob", "re", "collections", "datetime", "sys",
    "pathlib", "itertools", "math", "statistics", "fnmatch", "pprint", "csv",
})
PR_APPROVE_PY_ALLOWED_CALLS = frozenset({
    "open", "print", "len", "sorted", "list", "dict", "set", "tuple", "str", "int",
    "float", "bool", "sum", "min", "max", "any", "all", "enumerate", "zip", "range",
    "reversed", "filter", "map", "isinstance", "repr", "round", "abs",
})
PR_APPROVE_PY_ALLOWED_ATTRS = frozenset({
    "load", "loads", "dumps",
    "expanduser", "expandvars", "abspath", "realpath", "normpath", "basename", "dirname",
    "join", "split", "rsplit", "splitlines", "splitext", "exists", "isfile", "isdir",
    "islink", "getsize", "getmtime", "listdir", "scandir", "stat", "walk", "getcwd",
    "glob", "iglob", "search", "match", "fullmatch", "findall", "sub", "compile",
    "Counter", "defaultdict", "fromisoformat", "now", "fromtimestamp", "strftime",
    "reader", "DictReader", "Path", "read_text", "read_bytes", "iterdir", "rglob", "resolve",
    "read", "readline", "readlines", "close",
    "get", "keys", "values", "items", "count", "index", "find", "rfind",
    "strip", "lstrip", "rstrip", "lower", "upper", "startswith", "endswith",
    "append", "extend", "add", "update", "most_common", "format", "encode", "decode",
    "pformat", "groups", "group", "groupdict",
})
PR_APPROVE_PY_SAFE_DATA_ATTRS = frozenset({
    "path", "argv", "name", "stem", "suffix", "suffixes", "parent", "parents", "parts",
    "st_size", "st_mtime", "st_ctime", "st_mode", "timezone", "utc",
})
PR_APPROVE_PY_READ_MODES = frozenset({"r", "rt", "tr", "rb", "br"})
PR_APPROVE_PY_BANNED_NAMES = frozenset({
    "__builtins__", "__import__", "eval", "exec", "compile", "getattr", "setattr", "delattr",
    "globals", "locals", "vars", "pr_approve", "pr_steward", "approve_pr", "revoke_pr", "save_pr_state",
})
PR_APPROVE_PY_OPEN_KWS = frozenset({"mode", "encoding", "errors", "newline"})
PR_APPROVE_INTERPRETER_RE = re.compile(
    r"^(?:python(?:\d+(?:\.\d+)*)?|pypy3?(?:\.\d+)*|perl(?:\d+(?:\.\d+)*)?|ruby(?:\d+(?:\.\d+)*)?|"
    r"node(?:js)?|deno|bun|osascript|php(?:\d+(?:\.\d+)*)?|uv|pipx|bash|sh|zsh|dash|ksh)$",
    re.I,
)
PR_APPROVE_SAFE_BIN_ARG_CMDS = (
    {"git", "gh", "chmod", "cp", "mv", "rm", "ln", "install", "rsync", "ditto",
     "sed", "awk", "gawk", "sort", "tee", "touch", "ruff", "flake8", "black", "mypy", "pylint", "pytest", "shellcheck"}
)
PR_APPROVE_MSG = ("pr-approve: only Fernando may run pr_approve.py or write human_approval in "
                  "~/.local/state/pr-steward/. Give Fernando the exact pr_approve.py command to run.")
GH_VALUE_FLAGS = ("-R", "--repo", "--hostname")
CHANGES_LOG = os.sep + os.path.join("claude", "agent-metrics", "changes.md")
CHANGES_LOG_MSG = ("changes-log: changes.md is in the shared checkout of agent-config. A row written here is never "
                   "committed and blocks the next pull. Log it with: bash ~/.claude/scripts/log-change.sh "
                   "'<item>' '<change>' '<metric you expect to move>'. Rows already appended by hand: "
                   "bash ~/.claude/scripts/log-change.sh --adopt")
LOG_READERS = {"cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "wc", "diff", "cmp", "ls",
               "stat", "file", "readlink", "realpath", "shasum", "md5", "nl", "od", "cut", "column",
               "test", "[", "[[", "bat", "jq", "open", "echo", "printf", "basename", "dirname"}
LOG_GIT_READERS = {"diff", "show", "log", "blame", "status", "ls-files", "grep"}
LOG_COPIERS = {"cp", "rsync", "ditto", "install"}
LOG_INTERPRETERS = {"python", "python3", "perl", "ruby", "node", "osascript", "php"}
LOG_PROGRAMS = {"awk", "gawk", "sed"}
HEREDOC_KEEP_LINE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1([^\n]*)\n(.*?)\n\s*\2\s*(?=\n|$)", re.S)
CAPPED_RUN = "capped_run.py"
CAPPED_RUN_PATH = os.environ.get("GUARD_CAPPED_RUN", os.path.join(HOME, ".claude", "scripts", CAPPED_RUN))
METRICS_DIR = os.path.join(HOME, ".claude", "agent-metrics")
DECISION_LOG = os.environ.get("GUARD_LOG") or os.path.join(METRICS_DIR, "history", "guard.jsonl")
XCODEBUILD_HEAVY = {"build", "test", "build-for-testing", "test-without-building", "archive", "analyze"}
MAKE_HEAVY = {"test", "tests", "xctest", "bench", "benchmark", "benchmarks", "e2e"}
RUNNERS = {"timeout": {"-s", "-k", "--signal", "--kill-after"}, "gtimeout": {"-s", "-k", "--signal", "--kill-after"},
           "xcrun": {"--sdk", "--toolchain"}, "caffeinate": {"-t", "-w"}, "arch": set(), "nice": {"-n"},
           "nohup": set(), "time": set(), "env": {"-u", "-C", "-S"}, "command": set(), "exec": set()}
MAKE_VALUE_FLAGS = {"-C", "-f", "-j", "-l", "-o", "-W", "-I", "--file", "--directory", "--makefile"}
UNBOUNDED_MSG = ("unbounded-test: run heavy tests and builds through the memory and time cap, inside the machine memory budget: "
                 "python3 ~/.claude/scripts/capped_run.py -- {cmd}. Options: --mem-gb (6), --timeout (900 s), --serial. "
                 "Two parallel runs without the cap can use all the memory of the machine."
                 )
SECRET_REF = re.compile(r"claude-secret|\bSECRET_KEYCHAIN\b|\bdump-keychain\b")
SECRET_MSG = ("secret-read: the claude-secret Keychain items hold values Fernando typed on a phone; they must never reach the "
              "transcript. Use: python3 ~/.claude/scripts/secret.py run NAME -- <command> (NAME becomes an env var, "
              "output is redacted), or secret.py list for the names. To get a new one: secret.py ask NAME --why '...'")
SECRET_FILES = {".secret", ".env", "secrets.env"}
HOME_VAR_RE = re.compile(r"^(?:\$HOME|\$\{HOME\})(?=$|/|\\)")
SECRET_READ_BASENAMES = frozenset({".env", ".secret", "secrets.env"})
SECRET_READ_SAFE_EXACT = frozenset({".env.example", ".env.sample", ".env.template", ".env.test", ".env.testing"})
SECRET_READ_SAFE_SUFFIXES = (".example", ".sample", ".template")
TEST_FIXTURE_DIRS = frozenset({"tests", "test", "__tests__", "fixtures"})
SECRET_FILE_MSG = ("secret-read: {name} is a secret or credential file and must not be read into the transcript. "
                   "Ask Fernando for the value or use a safe template file (.env.example, .env.sample, .env.template) instead.")


def _expand_read_path(path, cwd):
    home = os.path.expanduser("~")
    expanded = HOME_VAR_RE.sub(lambda _: home, path)
    expanded = os.path.expanduser(expanded)
    if cwd and not os.path.isabs(expanded):
        expanded = os.path.join(cwd, expanded)
    absp = os.path.normpath(os.path.abspath(expanded))
    try:
        real = os.path.normpath(os.path.realpath(absp))
    except (OSError, ValueError):
        real = absp
    return absp, real, home


def _home_roots(home):
    roots = {os.path.normpath(os.path.abspath(home))}
    try:
        roots.add(os.path.normpath(os.path.realpath(home)))
    except (OSError, ValueError):
        pass
    return roots


def _is_home_secret(p, home_roots):
    case_fold = sys.platform == "darwin"
    cand = p.lower() if case_fold else p
    for h in home_roots:
        base = (h.lower() if case_fold else h).rstrip(os.sep)
        prefix = base + os.sep
        if not cand.startswith(prefix):
            continue
        rel = cand[len(prefix):] if case_fold else p[len(prefix):].lower()
        if (rel == ".ssh" or rel.startswith(".ssh" + os.sep)
                or rel == ".aws" or rel.startswith(".aws" + os.sep)
                or rel == ".zsh_secrets" or rel.startswith(".zsh_secrets" + os.sep)):
            return True
    return False


def _lexical_repo_root(p):
    d = os.path.dirname(p)
    while d:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    return None


def _in_test_fixture_dir(p):
    root = _lexical_repo_root(p)
    if root:
        rel = os.path.relpath(p, root)
        if rel == ".." or rel.startswith(".." + os.sep):
            return False
        dir_part = os.path.dirname(rel)
    else:
        dir_part = os.path.dirname(p)
    return any(seg.lower() in TEST_FIXTURE_DIRS for seg in dir_part.split(os.sep) if seg)


def _is_secret_filename(p):
    base = os.path.basename(p).lower()
    if base in SECRET_READ_BASENAMES:
        return True
    if base.startswith(".env."):
        if base in SECRET_READ_SAFE_EXACT or base.endswith(SECRET_READ_SAFE_SUFFIXES):
            return False
        return True
    return False


def check_read(path, cwd=None):
    if not isinstance(path, str) or not path.strip():
        return None
    absp, real, home = _expand_read_path(path, cwd)
    if SECRET_REF.search(path) or SECRET_REF.search(absp) or SECRET_REF.search(real):
        return decide("deny", SECRET_MSG)
    home_roots = _home_roots(home)
    candidates = (absp,) if real == absp else (absp, real)
    for cand in candidates:
        if _is_home_secret(cand, home_roots):
            return decide("deny", SECRET_FILE_MSG.format(name=os.path.basename(cand) or cand))
    for cand in candidates:
        if _is_secret_filename(cand) and not _in_test_fixture_dir(cand):
            return decide("deny", SECRET_FILE_MSG.format(name=os.path.basename(cand) or cand))
    return None
ADD_SKIP = re.compile(r"-[a-zA-Z]*[upien][a-zA-Z]*|--(update|patch|interactive|edit|dry-run|refresh)")
STAGE_MSG = ("secret-stage: this git add would stage {files}. A credential file never enters git: add its name to "
             ".gitignore in this change (check with git check-ignore -v <file>), then stage again. Rule: AGENTS.md 'Safety'.")
STAGE_DYNAMIC_MSG = ("secret-stage: this git add names a shell expansion ($VAR, $(...) or backticks) that the hook cannot "
                     "read, and git would stage {files} in this repo. Add those names to .gitignore in this change, or "
                     "name the paths literally. Rule: AGENTS.md 'Safety'.")
DYNAMIC_ARG = re.compile(r"[$`]")


def staged_secrets(d, rest, backtick=False):
    flags = [a for a in rest if a.startswith("-") and a != "--"]
    if any(ADD_SKIP.fullmatch(a) for a in flags):
        return [], False
    dynamic = backtick or any(DYNAMIC_ARG.search(a) for a in rest)
    if dynamic:
        force = any(a in ("-f", "--force") or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a) for a in flags)
        rest = ["-A"] + (["-f"] if force else [])
    try:
        r = subprocess.run(["git", "-C", d, "add", "--dry-run", "--ignore-missing", *rest],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return [], dynamic
    paths = re.findall(r"^add '(.*)'$", r.stdout, re.M)
    return sorted(p for p in paths if posixpath.basename(p) in SECRET_FILES), dynamic


BACKTICK_MARK = "GUARDBACKTICKMARK"


def add_has_backtick(body):
    try:
        for toks in segments(body.replace("`", f" {BACKTICK_MARK} ")):
            sub, rest, _ = strip_git(toks)
            if sub in ("add", "stage") and any(BACKTICK_MARK in a for a in rest):
                return True
    except Exception:
        return False
    return False


GLUED_REDIRECT = re.compile(r"(?:&>>?|[0-9]*>>?\|?)([^>]+)$")


def git(cwd, *args):
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


REPO_INFO = {}
REPO_CFG = {}
REPO_STATE = {}


def nearest_dir(path):
    d = path if os.path.isdir(path) else os.path.dirname(path)
    while d and not os.path.isdir(d):
        d = os.path.dirname(d)
    return d


def _maybe_in_git(d):
    if os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE"):
        return True
    cur = d
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return True
        if os.path.isfile(os.path.join(cur, "HEAD")) and os.path.isdir(os.path.join(cur, "objects")):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent


def _parse_repo_info(rc, stdout):
    lines = stdout.splitlines()
    if rc == 0 and len(lines) >= 4 and lines[0] == "true":
        return True, lines[1], lines[2], lines[3]
    if len(lines) >= 3 and lines[0] == "false":
        return False, lines[1], lines[2], None
    return False, None, None, None


def _cache_repo_info(rd, info):
    REPO_INFO[rd] = info
    if info[0] and info[3]:
        top = os.path.realpath(info[3])
        if rd == top or rd.startswith(top.rstrip(os.sep) + os.sep):
            cur = rd
            while True:
                REPO_INFO[cur] = info
                if cur == top:
                    break
                parent = os.path.dirname(cur)
                if parent == cur:
                    break
                cur = parent


def repo_info(path):
    d = nearest_dir(path)
    if not d:
        return False, None, None, None
    rd = os.path.realpath(d)
    if rd in REPO_INFO:
        return REPO_INFO[rd]
    if not _maybe_in_git(rd):
        info = (False, None, None, None)
        REPO_INFO[rd] = info
        return info
    try:
        r = subprocess.run(
            ["git", "-C", d, "rev-parse", "--path-format=absolute",
             "--is-inside-work-tree", "--git-dir", "--git-common-dir", "--show-toplevel"],
            capture_output=True, text=True, timeout=5,
        )
        info = _parse_repo_info(r.returncode, r.stdout)
    except (OSError, subprocess.SubprocessError):
        info = (False, None, None, None)
    _cache_repo_info(rd, info)
    return info


def _cfg_scope(d):
    if not d:
        return None
    rd = os.path.realpath(d)
    info = REPO_INFO.get(rd)
    if info is None and _maybe_in_git(rd):
        info = repo_info(d)
    if info and info[1]:
        return os.path.realpath(info[1]), os.path.realpath(info[2])
    return rd


def cfg_map(path, *flags):
    d = nearest_dir(path) if path else None
    key = (_cfg_scope(d), flags)
    if key not in REPO_CFG:
        REPO_CFG[key] = agent_config.read_all(d, *flags)
    return REPO_CFG[key]


def cfg_get(name, path=None, *flags):
    is_bool = "--bool" in flags
    rest = tuple(f for f in flags if f != "--bool")
    return agent_config.pick_raw(cfg_map(path, *rest), name, is_bool)


def cfg_both(name, path=None, *flags):
    is_bool = "--bool" in flags
    rest = tuple(f for f in flags if f != "--bool")
    return agent_config.both_raw(cfg_map(path, *rest), name, is_bool)


def _prefetch_repo_and_cfg(d, rd):
    p_info = p_cfg = None
    try:
        p_info = subprocess.Popen(
            ["git", "-C", d, "rev-parse", "--path-format=absolute",
             "--is-inside-work-tree", "--git-dir", "--git-common-dir", "--show-toplevel"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        p_cfg = subprocess.Popen(
            ["git", "-C", d, "config", "--null", "--get-regexp", r"^(agent|claude)\."],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        out_info, _ = p_info.communicate(timeout=5)
        out_cfg, _ = p_cfg.communicate(timeout=5)
        info = _parse_repo_info(p_info.returncode, out_info)
        cfg = agent_config.parse_null(out_cfg.decode("utf-8", "replace")) if p_cfg.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError):
        for proc in (p_info, p_cfg):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()
        info = (False, None, None, None)
        cfg = {}
    _cache_repo_info(rd, info)
    scope = (os.path.realpath(info[1]), os.path.realpath(info[2])) if info[1] else rd
    REPO_CFG[(scope, ())] = cfg
    return info, cfg


def repo_state(path):
    d = nearest_dir(path)
    if not d:
        return False, False, False
    if d not in REPO_STATE:
        rd = os.path.realpath(d)
        if rd not in REPO_INFO and _maybe_in_git(rd):
            info, cfg = _prefetch_repo_and_cfg(d, rd)
            in_tree, gd, cd, _ = info
            if not in_tree:
                REPO_STATE[d] = (False, False, False)
            else:
                REPO_STATE[d] = (True, agent_config.pick_raw(cfg, "mode") == "solo", bool(gd) and gd == cd)
        else:
            in_tree, gd, cd, _ = repo_info(d)
            if not in_tree:
                REPO_STATE[d] = (False, False, False)
            else:
                REPO_STATE[d] = (True, cfg_get("mode", d) == "solo", bool(gd) and gd == cd)
    return REPO_STATE[d]


def is_home_repo(path):
    d = nearest_dir(path)
    return bool(d) and cfg_get("home", d, "--bool") == "true"


def changes_log_in_shared(path):
    real = os.path.realpath(path)
    if not real.endswith(CHANGES_LOG):
        return False
    in_repo, solo, shared = repo_state(real)
    return in_repo and shared and not solo


def changes_log_bash(cmd, cwd, depth=0):
    if ("changes" not in cmd and "agent-metrics" not in cmd) or depth > 3:
        return False

    def is_log(p, base):
        if not p or any(c.isspace() for c in p):
            return False
        full = os.path.join(base, os.path.expanduser(os.path.expandvars(p)))
        return any(changes_log_in_shared(c) for c in (glob.glob(full) if glob.has_magic(full) else [full]))

    body = HEREDOC_KEEP_LINE.sub(lambda m: " " + m.group(3) + "\n", cmd)
    body = re.sub(r"[0-9]*[<>]&(?:[0-9]+-?|-)", " ", body)
    body = re.sub(r"&>|>\||>&", ">", body)
    for toks in segments(body, depth):
        if toks[0] == "cd" and len(toks) > 1:
            cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(os.path.expandvars(toks[1]))))
            continue
        sub, rest, cdir = strip_git(toks) if os.path.basename(toks[0]) == "git" else (None, [], None)
        base = os.path.join(cwd, os.path.expanduser(cdir)) if cdir else cwd
        head, args, i = None, [], 0
        while i < len(toks):
            t = toks[i]
            r = REDIRECT.fullmatch(t)
            if r:
                target = r.group(1) or (toks[i + 1] if i + 1 < len(toks) else "")
                i += 1 if r.group(1) else 2
                if ">" in t and is_log(target, cwd):
                    return True
                continue
            g = GLUED_REDIRECT.search(t) if ">" in t and not any(c.isspace() for c in t) else None
            if g and is_log(g.group(1), cwd):
                return True
            if head is None:
                head = os.path.basename(t)
            else:
                args.append(t)
            i += 1
        if head is None:
            continue
        named = [n for n, a in enumerate(args) if is_log(a.split("=", 1)[-1], base)]
        in_text = [n for n, a in enumerate(args) if n not in named
                   and any(is_log(p, base) for p in re.findall(r"[^\s'\"(),;{}<>]+", a))]
        if in_text and (head in LOG_INTERPRETERS or head in LOG_PROGRAMS):
            return True
        if not named:
            continue
        if head in LOG_READERS or (head == "gh" and not any(a in ("-O", "--output") or a.startswith("--output=")
                                                                for a in args)):
            continue
        if head == "git" and sub in LOG_GIT_READERS:
            continue
        if head == "sed" and not any(re.match(r"-[a-zA-Z]*i", a) or a.startswith("--in-place") for a in args):
            continue
        if head in ("awk", "gawk") and "-i" not in args and "inplace" not in args:
            continue
        if head == "sort" and not any(a.startswith(("-o", "--output")) for a in args):
            continue
        last = max((n for n, a in enumerate(args) if not a.startswith("-")), default=-1)
        if head in LOG_COPIERS and last not in named:
            continue
        return True
    return False


def decide(kind, reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": kind,
                                   "permissionDecisionReason": f"[guard] {reason}"}}


PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M)


def patch_paths(ti):
    texts = [v for v in ti.values() if isinstance(v, str) and "*** Begin Patch" in v]
    return [a or b for t in texts for a, b in PATCH_FILE.findall(t)]


def check_home_child(path, p, copilot=False):
    try:
        cwd, sid = p.get("cwd"), p.get("session_id")
        if not path or not cwd or not isinstance(sid, str) or not sid or (copilot and p.get("agent_id")):
            return None
        absp = os.path.abspath(os.path.join(cwd, os.path.expanduser(path)))
        if absp.startswith(LIVE_EDIT_ROOTS) or is_scratch_path(absp):
            return None
        home_dir = nearest_dir(cwd)
        if not home_dir or not is_home_repo(home_dir):
            return None
        d = nearest_dir(absp)
        if not d:
            return None
        _, _, there, top = repo_info(d)
        if not top:
            return None
        _, _, home_common, _ = repo_info(home_dir)
        if not home_common or not there or os.path.realpath(home_common) == os.path.realpath(there):
            return None
        home_common = os.path.realpath(home_common)
        rec = os.path.join(home_common, "claude-child-worktrees", re.sub(rb"[^A-Za-z0-9_-]", b"_", str(sid).encode()).decode())
        try:
            with open(rec) as f:
                recorded = {os.path.realpath(x.strip()) for x in f if x.strip()}
        except OSError:
            recorded = set()
        top = os.path.realpath(top)
        if any(top == r or top.startswith(r.rstrip(os.sep) + os.sep) for r in recorded):
            return None
        return decide("deny", f"home-child: {absp} is in another repo ({top}) and this Home session "
                              "has no worktree there. Run: bash ~/.claude/scripts/worktree-child.sh <repo> <slug>, "
                              "then edit through the path it prints.")
    except Exception:
        return None


PAUSED_GIT_WRITES = frozenset({"add", "stage", "am", "apply", "checkout", "cherry-pick", "clean", "commit", "merge", "mv",
                               "pull", "push", "rebase", "reset", "restore", "revert", "rm", "stash", "switch"})


def check_overnight(path, sub="", rest=()):
    _, _, common, top = repo_info(path)
    paused = agent_config.overnight_paused(common) if common else {}
    if not paused:
        return None
    names = [a for a in rest if not a.startswith("-")]
    hit = None
    if not sub or sub in PAUSED_GIT_WRITES:
        if not (sub == "stash" and names[:1] in (["list"], ["show"])):
            hit = paused.get(os.path.realpath(top)) if top else None
    if not hit and (sub == "push" or (sub == "branch" and any(re.match(r"-[a-zA-Z]*[dDmMfC]|--(?:delete|move|force)", a) for a in rest))):
        named = {a.split(":")[-1].lstrip("+").removeprefix("refs/heads/") for a in names}
        hit = next((e for e in paused.values() if e.get("branch") in named), None)
    if not hit and sub == "worktree" and names[:1] in (["remove"], ["move"]) and len(names) > 1:
        hit = paused.get(os.path.realpath(os.path.join(path, os.path.expanduser(names[1]))))
    if not hit:
        return None
    return decide("deny", f"overnight-paused: {hit.get('branch') or hit.get('path')} is paused until {hit.get('until_text')} "
                          f"and stays as it was left. Work in another worktree. Only when Fernando asks to go on: "
                          f"python3 ~/.claude/scripts/overnight.py resume {shlex.quote(str(hit.get('path')))}")


def in_pr_steward_state(path, cwd=None):
    if not path or any(c.isspace() for c in path):
        return False
    expanded = HOME_VAR_RE.sub(lambda _: HOME, path)
    expanded = os.path.expanduser(expanded)
    if cwd and not os.path.isabs(expanded):
        expanded = os.path.join(cwd, expanded)
    absp = os.path.normpath(os.path.abspath(expanded))
    try:
        real = os.path.normpath(os.path.realpath(absp))
    except (OSError, ValueError):
        real = absp
    roots = {os.path.normpath(os.path.abspath(PR_STEWARD_STATE_DIR))}
    try:
        roots.add(os.path.normpath(os.path.realpath(PR_STEWARD_STATE_DIR)))
    except (OSError, ValueError):
        pass
    for cand in (absp, real):
        for root in roots:
            if cand == root or cand.startswith(root + os.sep):
                return True
    return False


def _strip_pr_approve_wrappers(toks):
    wrapper_names = set(RUNNERS) | WRAPPERS | MORE_WRAPPERS | {"gtimeout", "arch", "xcrun"}
    saw_xargs = False
    while toks:
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", toks[0]):
            toks = toks[1:]
            continue
        base = os.path.basename(toks[0])
        if base not in wrapper_names:
            break
        if base == "command" and len(toks) > 1 and re.fullmatch(r"-[a-zA-Z]*[vV][a-zA-Z]*", toks[1]):
            break
        if base == "xargs":
            saw_xargs = True
        toks = toks[1:]
        vopts = set(RUNNERS.get(base, ())) | set(VALUE_OPTS.get(base, ()))
        while toks and toks[0].startswith("-"):
            flag = toks[0]
            if base == "env" and flag == "-S" and len(toks) > 1:
                try:
                    split_s = shlex.split(toks[1])
                except ValueError:
                    split_s = toks[1].split()
                toks = split_s + toks[2:]
                break
            if base == "env" and flag.startswith("-S") and len(flag) > 2:
                try:
                    split_s = shlex.split(flag[2:])
                except ValueError:
                    split_s = flag[2:].split()
                toks = split_s + toks[1:]
                break
            toks = toks[2:] if flag in vopts else toks[1:]
        if base in ("timeout", "gtimeout") and toks:
            toks = toks[1:]
        if base == "env":
            while toks and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", toks[0]):
                toks = toks[1:]
    return toks, saw_xargs


PR_APPROVE_SEARCH_CMDS = frozenset({
    "find", "fd", "fdfind", "rg", "ag", "ack", "locate", "mdfind", "which", "whereis", "type", "tree", "du", "command",
})
PR_APPROVE_PASSIVE_FILTERS = frozenset({
    "head", "tail", "cat", "wc", "sort", "uniq", "grep", "egrep", "fgrep", "rg", "cut", "tr",
    "less", "more", "bat", "batcat", "nl", "column",
})
PR_APPROVE_XARGS_PASSIVE = frozenset({
    "wc", "head", "tail", "cat", "grep", "egrep", "fgrep", "rg", "ls", "stat", "file", "shasum", "md5",
})
PR_APPROVE_NAME_RE = re.compile(r"pr[-_]approve", re.I)
PR_APPROVE_SEP_ATOM_RE = re.compile(r"\|\||\|&|&&|\||&|;|\(|\)")
PR_APPROVE_SAFE_SED_EXPR_RE = re.compile(r"^(?:[0-9$,!\s]*[pqd]\s*)(?:;\s*[0-9$,!\s]*[pqd]\s*)*$")
PR_APPROVE_GROUP_OPENERS = frozenset({"if", "while", "until", "for", "case", "select", "{"})
PR_APPROVE_GROUP_CLOSERS = frozenset({"fi", "done", "esac", "}"})
PR_APPROVE_GROUP_MIDS = frozenset({"then", "else", "elif", "do", "!"})


def _safe_pr_approve_search(head, args):
    if head == "find":
        return not any(
            a in ("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fls", "-fprint", "-fprint0", "-fprintf")
            for a in args
        )
    if head in ("fd", "fdfind"):
        for a in args:
            if a == "--":
                break
            if a in ("--exec", "--exec-batch") or a.startswith(("--exec=", "--exec-batch=")):
                return False
            if a.startswith("-") and not a.startswith("--") and ("x" in a[1:] or "X" in a[1:]):
                return False
        return True
    if head == "rg":
        return not any(a == "--pre" or a.startswith("--pre=") for a in args)
    if head == "command":
        return bool(args) and bool(re.fullmatch(r"-[a-zA-Z]*[vV][a-zA-Z]*", args[0]))
    if head == "tree":
        return not any(
            a == "-o" or a.startswith("-o") or (a.startswith("-") and not a.startswith("--") and "o" in a[1:])
            for a in args
        )
    return head in ("ag", "ack", "locate", "mdfind", "which", "whereis", "type", "du")


def _is_safe_sed(args):
    exprs = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            if i < len(args) and not exprs:
                exprs.append(args[i])
                i += 1
            if i < len(args):
                return False
            break
        if a in ("-n", "--quiet", "--silent"):
            i += 1
            continue
        if a in ("-e", "--expression") and i + 1 < len(args):
            exprs.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--expression="):
            exprs.append(a.split("=", 1)[1])
            i += 1
            continue
        if a.startswith("-e") and len(a) > 2:
            exprs.append(a[2:])
            i += 1
            continue
        if a.startswith("-"):
            return False
        if not exprs:
            exprs.append(a)
            i += 1
            continue
        return False
    if not exprs:
        return False
    return all(PR_APPROVE_SAFE_SED_EXPR_RE.fullmatch(e.strip()) for e in exprs)


def _is_safe_xargs(args):
    safe_val_flags = {"-n", "-L", "-P", "-s", "-d", "--max-args", "--max-lines", "--max-procs", "--max-chars", "--delimiter"}
    safe_bool_flags = {"-0", "-r", "--null", "--no-run-if-empty", "-t", "--verbose"}
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if not a.startswith("-"):
            break
        if a in safe_bool_flags:
            i += 1
            continue
        if a in safe_val_flags and i + 1 < len(args):
            i += 2
            continue
        if any(a.startswith(f + "=") for f in safe_val_flags if f.startswith("--")):
            i += 1
            continue
        if re.fullmatch(r"-[nLPs]\d+", a):
            i += 1
            continue
        return False
    if i >= len(args):
        return False
    thead = os.path.basename(args[i])
    targs = args[i + 1:]
    if thead not in PR_APPROVE_XARGS_PASSIVE:
        return False
    if thead == "rg" and any(a == "--pre" or a.startswith("--pre=") for a in targs):
        return False
    return True


def _is_safe_pipe_consumer(raw_toks):
    if not raw_toks:
        return False
    for a in raw_toks:
        if (REDIRECT.fullmatch(a) and ">" in a) or (">" in a and not any(c.isspace() for c in a) and GLUED_REDIRECT.search(a)):
            return False
    fhead = os.path.basename(raw_toks[0])
    fargs = raw_toks[1:]
    if fhead in PR_APPROVE_PASSIVE_FILTERS:
        if fhead == "sort" and any(a.startswith(("-o", "--output")) for a in fargs):
            return False
        if fhead == "rg" and any(a == "--pre" or a.startswith("--pre=") for a in fargs):
            return False
        if fhead in ("less", "more") and any(
            a.startswith("--") or any(ch in a for ch in ("+", "o", "O")) for a in fargs
        ):
            return False
        if fhead in ("bat", "batcat") and any(
            a in ("--pager", "--paging") or a.startswith(("--pager=", "--paging=")) for a in fargs
        ):
            return False
        return True
    if fhead == "sed":
        return _is_safe_sed(fargs)
    if fhead == "xargs":
        return _is_safe_xargs(fargs)
    return False


def _pr_approve_segments(cmd):
    text = cmd.replace("\\\n", " ").replace("`", " ; ")
    text = re.sub(r"(\|\||\|&|&&|\|)[ \t]*\n\s*", r"\1 ", text)
    lex = shlex.shlex(text.replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        toks = list(lex)
    except ValueError:
        toks = re.findall(r"[;&|()]+|[^\s;&|()]+", text.replace("\n", " ; "))
    out, cur, seps = [], [], []
    for t in toks:
        if t and set(t) <= set(";&|()"):
            if cur:
                out.append((seps, cur))
                cur, seps = [], [t]
            else:
                seps.append(t)
        else:
            cur.append(t)
    if cur or seps:
        out.append((seps, cur))
    return out


def _is_readonly_python_snippet(code):
    if not isinstance(code, str) or not code.strip():
        return False
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, TypeError):
        return False
    call_func_ids = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    reserved_names = PR_APPROVE_PY_ALLOWED_CALLS | PR_APPROVE_PY_BANNED_NAMES | {
        m.split(".", 1)[0] for m in PR_APPROVE_PY_ALLOWED_IMPORTS
    }
    allowed_any_attr = PR_APPROVE_PY_ALLOWED_ATTRS | PR_APPROVE_PY_SAFE_DATA_ATTRS
    for node in ast.walk(tree):
        if isinstance(node, (ast.Delete, ast.Global, ast.Nonlocal, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return False
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in PR_APPROVE_PY_ALLOWED_IMPORTS:
                    return False
                if alias.asname and (alias.asname.startswith("_") or alias.asname.lower() in reserved_names):
                    return False
        elif isinstance(node, ast.ImportFrom):
            if node.level or (node.module or "") not in PR_APPROVE_PY_ALLOWED_IMPORTS:
                return False
            for alias in node.names:
                if alias.name == "*" or alias.name not in PR_APPROVE_PY_ALLOWED_ATTRS:
                    return False
                if alias.asname and (alias.asname.startswith("_") or alias.asname.lower() in reserved_names):
                    return False
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or isinstance(node.ctx, (ast.Store, ast.Del)):
                return False
            if node.attr not in allowed_any_attr:
                return False
        elif isinstance(node, ast.Name):
            low = node.id.lower()
            if low in PR_APPROVE_PY_BANNED_NAMES or node.id.startswith("__"):
                return False
            if isinstance(node.ctx, (ast.Store, ast.Del)) and (node.id in PR_APPROVE_PY_ALLOWED_CALLS or low in reserved_names):
                return False
            if node.id in PR_APPROVE_PY_ALLOWED_CALLS and id(node) not in call_func_ids:
                return False
        elif isinstance(node, ast.Call):
            if any(isinstance(arg, ast.Starred) for arg in node.args):
                return False
            if any(kw.arg is None for kw in node.keywords):
                return False
            fn = node.func
            if isinstance(fn, ast.Name):
                if fn.id not in PR_APPROVE_PY_ALLOWED_CALLS:
                    return False
                if fn.id == "print" and any(kw.arg == "file" for kw in node.keywords):
                    return False
                if fn.id == "open":
                    if len(node.args) > 2:
                        return False
                    for kw in node.keywords:
                        if kw.arg not in PR_APPROVE_PY_OPEN_KWS:
                            return False
                    mode_node = node.args[1] if len(node.args) >= 2 else next(
                        (kw.value for kw in node.keywords if kw.arg == "mode"), None
                    )
                    if mode_node is not None:
                        if not (isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str)
                                and mode_node.value in PR_APPROVE_PY_READ_MODES):
                            return False
            elif isinstance(fn, ast.Attribute):
                if fn.attr not in PR_APPROVE_PY_ALLOWED_ATTRS:
                    return False
            else:
                return False
    return True


def pr_approve_bash(cmd, cwd, depth=0):
    low = cmd.lower()
    if (
        "pr_approve" not in low
        and "pr-approve" not in low
        and "pr-steward" not in low
        and "human_approval" not in low
    ):
        return False
    if depth > 3:
        return True

    heredoc_bodies = []

    def strip_hd(m):
        heredoc_bodies.append(m.group(4))
        return " " + m.group(3) + "\n"

    body = HEREDOC_KEEP_LINE.sub(strip_hd, cmd)
    heredocs = "\n".join(heredoc_bodies)
    body = re.sub(r"[0-9]*[<>]&(?:[0-9]+-?|-)", " ", body)
    body = re.sub(r"&>|>\||>&", ">", body)

    _, subst_inners = blank_substitutions(mask_single_quotes(body))
    if any(PR_APPROVE_NAME_RE.search(sub) for sub in subst_inners):
        return True

    tainted_vars = set()
    var_values = {}

    def _expand_known_vars(text):
        val = text
        for _ in range(3):
            if not var_values or "$" not in val:
                break
            nxt = PATH_VAR_REF.sub(
                lambda m: var_values.get(m.group(1) or m.group(2), m.group(0)),
                val,
            )
            if nxt == val:
                break
            val = nxt
        return val

    def is_state_path(p, base):
        if not p or any(c.isspace() for c in p):
            return False
        if tainted_vars and any(
            (m.group(1) or m.group(2)) in tainted_vars
            for m in PATH_VAR_REF.finditer(p)
        ):
            return True
        expanded = HOME_VAR_RE.sub(lambda _: HOME, _expand_known_vars(p))
        full = os.path.join(base, os.path.expanduser(os.path.expandvars(expanded)))
        return any(in_pr_steward_state(c) for c in (glob.glob(full) if glob.has_magic(full) else [full]))

    group_has_search = [False]
    pipe_carries_search = False
    expect_pipe_consumer = False
    for seps, raw_toks in _pr_approve_segments(body):
        for sep in seps:
            for atom in PR_APPROVE_SEP_ATOM_RE.findall(sep):
                if atom == "(":
                    if expect_pipe_consumer:
                        return True
                    group_has_search.append(False)
                    pipe_carries_search = False
                elif atom == ")":
                    inner_had = group_has_search.pop() if len(group_has_search) > 1 else group_has_search[0]
                    if inner_had:
                        group_has_search[-1] = True
                        pipe_carries_search = True
                elif atom in ("|", "|&"):
                    if pipe_carries_search:
                        expect_pipe_consumer = True
                else:
                    pipe_carries_search = False
                    expect_pipe_consumer = False

        if not raw_toks:
            continue
        if expect_pipe_consumer:
            if not _is_safe_pipe_consumer(raw_toks):
                return True
            expect_pipe_consumer = False
            pipe_carries_search = True
            group_has_search[-1] = True
            continue

        toks = list(raw_toks)
        while toks and (toks[0] in PR_APPROVE_GROUP_OPENERS or toks[0] in PR_APPROVE_GROUP_MIDS):
            if toks[0] == "for" and len(toks) >= 3 and toks[2] == "in":
                var_name = toks[1]
                if re.fullmatch(NAME, var_name) and (
                    in_pr_steward_state(cwd) or any(is_state_path(item, cwd) for item in toks[3:])
                ):
                    tainted_vars.add(var_name)
                group_has_search.append(False)
                toks = []
                break
            if toks[0] in PR_APPROVE_GROUP_OPENERS:
                group_has_search.append(False)
            toks = toks[1:]
        trailing_closes = 0
        while toks and toks[0] in PR_APPROVE_GROUP_CLOSERS:
            trailing_closes += 1
            toks = toks[1:]
        while toks and toks[-1] in PR_APPROVE_GROUP_CLOSERS:
            trailing_closes += 1
            toks = toks[:-1]

        def _close_groups(n_closes):
            nonlocal pipe_carries_search
            for _ in range(n_closes):
                inner_had = group_has_search.pop() if len(group_has_search) > 1 else group_has_search[0]
                if inner_had:
                    group_has_search[-1] = True
                    pipe_carries_search = True

        if not toks:
            _close_groups(trailing_closes)
            continue

        def _taint_from_assign(tok):
            m = NAME_VALUE.fullmatch(tok)
            if not m:
                return False
            vname, vval = m.group(1), m.group(2)
            expanded_val = _expand_known_vars(vval)
            var_values[vname] = expanded_val
            if is_state_path(vval, cwd) or (
                tainted_vars and any((vm.group(1) or vm.group(2)) in tainted_vars for vm in PATH_VAR_REF.finditer(vval))
            ):
                tainted_vars.add(vname)
            return True

        def _has_state_redirect(items):
            idx_r = 0
            while idx_r < len(items):
                tok = items[idx_r]
                r_m = REDIRECT.fullmatch(tok)
                if r_m:
                    tgt = r_m.group(1) or (items[idx_r + 1] if idx_r + 1 < len(items) else "")
                    idx_r += 1 if r_m.group(1) else 2
                    if ">" in tok and is_state_path(tgt, cwd):
                        return True
                    continue
                g_m = GLUED_REDIRECT.search(tok) if ">" in tok and not any(c.isspace() for c in tok) else None
                if g_m and is_state_path(g_m.group(1), cwd):
                    return True
                idx_r += 1
            return False

        if toks[0] in ("export", "local", "readonly", "declare", "typeset"):
            if _has_state_redirect(toks[1:]):
                return True
            for item in toks[1:]:
                if not item.startswith("-"):
                    _taint_from_assign(item)
            _close_groups(trailing_closes)
            continue
        while toks and _taint_from_assign(toks[0]):
            toks = toks[1:]
        if _has_state_redirect(toks):
            return True
        if not toks:
            _close_groups(trailing_closes)
            continue

        if (
            os.path.basename(toks[0]) == "command"
            and len(toks) > 1
            and re.fullmatch(r"-[a-zA-Z]*[vV][a-zA-Z]*", toks[1])
        ):
            if any(PR_APPROVE_NAME_RE.search(a) for a in toks[2:]):
                group_has_search[-1] = True
                pipe_carries_search = True
            _close_groups(trailing_closes)
            continue

        if toks[0] == "cd" and len(toks) > 1:
            if is_state_path(toks[1], cwd):
                cwd = PR_STEWARD_STATE_DIR
            else:
                target_dir = HOME_VAR_RE.sub(lambda _: HOME, _expand_known_vars(toks[1]))
                cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(os.path.expandvars(target_dir))))
            _close_groups(trailing_closes)
            continue
        if PR_APPROVE_BIN_RE.search(os.path.basename(toks[0])):
            return True
        if any(c.isspace() for c in toks[0]):
            try:
                toks = shlex.split(toks[0]) + toks[1:]
            except ValueError:
                toks = toks[0].split() + toks[1:]
        toks, _ = _strip_pr_approve_wrappers(toks)
        if not toks:
            _close_groups(trailing_closes)
            continue
        sub, _, cdir = strip_git(toks) if os.path.basename(toks[0]) == "git" else (None, [], None)
        base = os.path.join(cwd, os.path.expanduser(cdir)) if cdir else cwd
        head, args, i = None, [], 0
        while i < len(toks):
            t = toks[i]
            r = REDIRECT.fullmatch(t)
            if r:
                target = r.group(1) or (toks[i + 1] if i + 1 < len(toks) else "")
                i += 1 if r.group(1) else 2
                if ">" in t and is_state_path(target, cwd):
                    return True
                continue
            g = GLUED_REDIRECT.search(t) if ">" in t and not any(c.isspace() for c in t) else None
            if g and is_state_path(g.group(1), cwd):
                return True
            if head is None:
                head = os.path.basename(t)
            else:
                args.append(t)
            i += 1
        if head is None:
            _close_groups(trailing_closes)
            continue
        if PR_APPROVE_BIN_RE.search(head):
            return True
        if head == "eval":
            payload = " ".join(args)
            if pr_approve_bash(payload, cwd, depth + 1):
                return True
            if PR_APPROVE_NAME_RE.search(payload):
                group_has_search[-1] = True
                pipe_carries_search = True
            _close_groups(trailing_closes)
            continue
        if head in SHELLS:
            j = 0
            nested_checked = False
            nested_mentions_name = False
            while j < len(args):
                a = args[j]
                if PR_APPROVE_BIN_RE.search(a):
                    return True
                if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", a):
                    nested_checked = True
                    for payload in args[j + 1:]:
                        if pr_approve_bash(payload, cwd, depth + 1):
                            return True
                        if PR_APPROVE_NAME_RE.search(payload):
                            nested_mentions_name = True
                    break
                if a.startswith("-c") and len(a) > 2:
                    payload = a[2:]
                    nested_checked = True
                    if pr_approve_bash(payload, cwd, depth + 1):
                        return True
                    if PR_APPROVE_NAME_RE.search(payload):
                        nested_mentions_name = True
                j += 1
            if heredocs and PR_APPROVE_TEXT_RE.search(heredocs):
                return True
            if nested_checked:
                if nested_mentions_name:
                    group_has_search[-1] = True
                    pipe_carries_search = True
                _close_groups(trailing_closes)
                continue
        is_interp = bool(PR_APPROVE_INTERPRETER_RE.fullmatch(head))
        is_python = bool(PR_APPROVE_PY_BIN_RE.fullmatch(head))
        readonly_python = False
        if is_interp:
            py_snippets = []
            has_script_arg = False
            saw_dash_c = False
            if is_python:
                idx = 0
                after_dd = False
                while idx < len(args):
                    a = args[idx]
                    if PR_APPROVE_BIN_RE.search(a):
                        return True
                    if saw_dash_c:
                        idx += 1
                        continue
                    if after_dd:
                        has_script_arg = True
                        idx += 1
                        continue
                    if a == "--":
                        after_dd = True
                        idx += 1
                        continue
                    if a in ("-W", "-X"):
                        idx += 2
                        continue
                    if re.fullmatch(r"-[BEIOPbdhiqsuvx]*m", a):
                        if idx + 1 < len(args):
                            mod = args[idx + 1]
                            if re.fullmatch(r"(?:[\w.]+\.)?pr[-_]approve", mod, re.I):
                                return True
                            has_script_arg = True
                            idx += 2
                            continue
                        return True
                    m_mod = re.fullmatch(r"-[BEIOPbdhiqsuvx]*m(.+)", a)
                    if m_mod:
                        if re.fullmatch(r"(?:[\w.]+\.)?pr[-_]approve", m_mod.group(1), re.I):
                            return True
                        has_script_arg = True
                        idx += 1
                        continue
                    if re.fullmatch(r"-[BEIOPbdhiqsuvx]*c", a):
                        if idx + 1 >= len(args):
                            return True
                        snippet = args[idx + 1]
                        saw_dash_c = True
                        if PR_APPROVE_TEXT_RE.search(snippet) and not _is_readonly_python_snippet(snippet):
                            return True
                        py_snippets.append(snippet)
                        idx += 2
                        continue
                    m_inline = re.fullmatch(r"-[BEIOPbdhiqsuvx]*c(.+)", a, re.S)
                    if m_inline:
                        snippet = m_inline.group(1)
                        saw_dash_c = True
                        if PR_APPROVE_TEXT_RE.search(snippet) and not _is_readonly_python_snippet(snippet):
                            return True
                        py_snippets.append(snippet)
                        idx += 1
                        continue
                    if not a.startswith("-") and a != "-":
                        has_script_arg = True
                    idx += 1
            else:
                prev = ""
                for a in args:
                    if PR_APPROVE_BIN_RE.search(a):
                        return True
                    if prev == "-m" and re.fullmatch(r"(?:[\w.]+\.)?pr[-_]approve", a, re.I):
                        return True
                    if (prev in ("-c", "-e") or re.fullmatch(r"-[a-z]*[ce][a-z]*", prev, re.I)) and PR_APPROVE_TEXT_RE.search(a):
                        return True
                    if a.startswith(("-c", "-e")) and len(a) > 2 and PR_APPROVE_TEXT_RE.search(a[2:]):
                        return True
                    prev = a
            if heredocs and PR_APPROVE_TEXT_RE.search(heredocs):
                if is_python and not has_script_arg and _is_readonly_python_snippet(heredocs):
                    py_snippets.append(heredocs)
                else:
                    return True
            elif heredocs and is_python and not has_script_arg:
                py_snippets.append(heredocs)
            if is_python and py_snippets and not has_script_arg and all(_is_readonly_python_snippet(s) for s in py_snippets):
                readonly_python = True
        elif head in PR_APPROVE_SEARCH_CMDS:
            if any(PR_APPROVE_NAME_RE.search(a) for a in args):
                if not _safe_pr_approve_search(head, args):
                    return True
                group_has_search[-1] = True
                pipe_carries_search = True
        elif head == "git":
            if any(PR_APPROVE_NAME_RE.search(a) for a in args):
                group_has_search[-1] = True
                pipe_carries_search = True
        elif head in LOG_READERS:
            if any(PR_APPROVE_BIN_RE.search(a) for a in args):
                group_has_search[-1] = True
                pipe_carries_search = True
        elif head not in PR_APPROVE_SAFE_BIN_ARG_CMDS:
            if any(PR_APPROVE_BIN_RE.search(a) for a in args):
                return True
        named = [n for n, a in enumerate(args) if is_state_path(a.split("=", 1)[-1], base)]
        in_text = [n for n, a in enumerate(args) if n not in named
                   and (
                       any(is_state_path(p, base) for p in re.findall(r"[^\s'\"(),;{}<>]+", a))
                       or (tainted_vars and any((m.group(1) or m.group(2)) in tainted_vars for m in PATH_VAR_REF.finditer(a)))
                   )]
        if readonly_python and (
            named or in_text or any(PR_APPROVE_TEXT_RE.search(s) for s in py_snippets)
        ):
            group_has_search[-1] = True
            pipe_carries_search = True
        if in_text and not readonly_python and (is_interp or head in LOG_INTERPRETERS or head in LOG_PROGRAMS):
            return True
        if not named:
            _close_groups(trailing_closes)
            continue
        if readonly_python:
            _close_groups(trailing_closes)
            continue
        if head in PR_APPROVE_SEARCH_CMDS and _safe_pr_approve_search(head, args):
            group_has_search[-1] = True
            pipe_carries_search = True
            _close_groups(trailing_closes)
            continue
        if head in LOG_READERS or (head == "gh" and not any(a in ("-O", "--output") or a.startswith("--output=")
                                                            for a in args)):
            if head in ("ls", "stat", "realpath", "readlink"):
                group_has_search[-1] = True
                pipe_carries_search = True
            _close_groups(trailing_closes)
            continue
        if head == "git" and sub in LOG_GIT_READERS:
            _close_groups(trailing_closes)
            continue
        if head == "sed" and not any(re.match(r"-[a-zA-Z]*i", a) or a.startswith("--in-place") for a in args):
            _close_groups(trailing_closes)
            continue
        if head in ("awk", "gawk") and "-i" not in args and "inplace" not in args:
            _close_groups(trailing_closes)
            continue
        if head == "sort" and not any(a.startswith(("-o", "--output")) for a in args):
            _close_groups(trailing_closes)
            continue
        last = max((n for n, a in enumerate(args) if not a.startswith("-")), default=-1)
        if head in LOG_COPIERS and last not in named:
            _close_groups(trailing_closes)
            continue
        return True
    return False


def check_edit(path, cwd=None):
    if not path:
        return None
    path = os.path.expanduser(path)
    if cwd and not os.path.isabs(path):
        path = os.path.join(cwd, path)
    absp = os.path.abspath(path)
    if in_pr_steward_state(absp):
        return decide("deny", PR_APPROVE_MSG)
    gitdir = os.path.dirname(absp)
    if (os.path.basename(absp) == "config" and os.path.isfile(os.path.join(gitdir, "HEAD"))
            and os.path.isdir(os.path.join(gitdir, "objects"))):
        return decide("deny", SELF_MERGE_CONFIG)
    if changes_log_in_shared(absp):
        return decide("deny", CHANGES_LOG_MSG)
    if SECRET_REF.search(absp):
        return decide("deny", SECRET_MSG)
    if absp.startswith(LIVE_EDIT_ROOTS) or is_scratch_path(absp):
        return None
    in_repo, solo, shared = repo_state(absp)
    held = check_overnight(absp) if in_repo else None
    if held:
        return held
    if in_repo and shared and not solo:
        return decide("deny", f"shared-checkout: {absp} is in the shared checkout of a team-mode repo. "
                              "Run the setup block in CLAUDE.md 'Branching' and edit in your worktree. "
                              "Already changed files here? git stash -u, set up, git stash pop in the worktree.")
    return None


HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\n(.*?)\n\s*\2\s*(?=\n|$)", re.S)
WRAPPERS = {"env", "command", "builtin", "exec", "sudo", "time", "nohup", "nice", "xargs",
            "if", "then", "else", "elif", "do", "while", "until", "{", "}", "!"}
SHELLS = {"bash", "sh", "zsh"}
PATH_CMDS = {"rm", "rsync", "cp", "mv"}
NEVER_EMPTY = {"HOME": "\x04", "PWD": "\x04", "OLDPWD": "\x04", "TMPDIR": "\x04", "USER": "\x04"}
NAME = r"[A-Za-z_][A-Za-z0-9_]*"
NAME_VALUE = re.compile(rf"({NAME})\+?=(.*)", re.S)
VAR = re.compile(rf"\$(?:({NAME}|[0-9]+|[@*])|\{{({NAME}|[0-9]+|[@*])([^}}]*)\}})")
CLEARS = ("unset", "read", "local", "typeset", "declare", "readonly", "export", "mapfile", "readarray")
OPENERS, CLOSERS = {"if", "while", "until", "for", "case", "select"}, {"fi", "done", "esac"}
KEYWORDS = ("then", "do", "else", "elif", "{", "}", "!")
RUNS_TEXT = re.compile(r"(?:\b(?:bash|sh|zsh)\b(?:[ \t]+\S+)*?[ \t]+-[a-zA-Z]*c[a-zA-Z]*[ \t]+|\beval\b[^;&|\n]*)\Z")
SHELL_HEREDOC = re.compile(r"\b(?:bash|sh|zsh)\b[^;&|\n]*<<|<<[^\n]*\|\s*(?:sudo\s+)?(?:bash|sh|zsh)\b")
REDIRECT = re.compile(r"[0-9]*(?:[<>]{1,2}|&>>?|>&)(\S*)")
MORE_WRAPPERS = {"timeout", "setsid", "stdbuf", "ionice", "caffeinate"}
VALUE_OPTS = {
    "sudo": ("-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U"), "env": ("-u", "-C", "-S", "-P"),
    "xargs": ("-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a"), "nice": ("-n",), "exec": ("-a",),
    "timeout": ("-s", "-k"), "stdbuf": ("-i", "-o", "-e"), "ionice": ("-c", "-n", "-p"), "caffeinate": ("-t", "-w")}
CHILD = "\x03"
SUBSTITUTION = "${__SUBSTITUTION_%d__}"
EMPTY = "${__EMPTY__}"
OPAQUE = "\x04"
TEMP_DIRS = ("tmp", "private/tmp", "var/tmp", "var/folders", "private/var/folders")


COPILOT_TOOLS = {"bash": "Bash", "read": "Read", "view": "Read", "edit": "Edit", "create": "Write", "write": "Write",
                 "multiedit": "MultiEdit", "apply_patch": "Edit", "notebookedit": "NotebookEdit"}
COPILOT_FIELDS = (("old_str", "old_string"), ("new_str", "new_string"), ("file_text", "content"))
ANTIGRAVITY_TOOLS = {
    "run_command": "Bash",
    "read_file": "Read",
    "edit_file": "Edit",
    "replace_file_content": "Edit",
    "multi_replace_file_content": "MultiEdit",
    "write_file": "Write",
    "write_to_file": "Write",
    "invoke_subagent": "Agent",
    "run_workflow": "Workflow",
}
ANTIGRAVITY_FIELDS = (
    ("CommandLine", "command"),
    ("Path", "file_path"),
    ("TargetFile", "file_path"),
    ("Target", "old_string"),
    ("TargetContent", "old_string"),
    ("Replacement", "new_string"),
    ("ReplacementContent", "new_string"),
    ("Content", "content"),
    ("CodeContent", "content"),
    ("WaitMsBeforeAsync", "timeout"),
    ("Prompt", "prompt"),
    ("Role", "description"),
    ("Workspace", "isolation"),
    ("TypeName", "subagent_type"),
)
USER_REQUEST_TAG = re.compile(r"<user_request>(.*?)</user_request>", re.S)


NEW_DOC_SUFFIX = re.compile(r"\.md$", re.I)
NEW_DOC_ROOT = os.path.join(HOME, ".claude") + os.sep
NEW_DOC_SCRATCH = re.compile(r"^(?:/private)?/tmp/claude-\d+/[^/]+/[^/]+/scratchpad/")
NEW_DOC_SKILL = re.compile(r"^(?:\.claude|claude|codex)/skills/[^/]+/")
NEW_DOC_HOME = re.compile(r"^(?:repos|docs)/[^/]")
ASKS_FOR_DOC = re.compile(r"\bmarkdown\b|\.md\b|\breadmes?\b|\bdoc(?:s|uments?|umentation)?\b", re.I)
NEW_DOC_MSG = ("new-doc: {name} would be a new Markdown file in a git repo, and this turn's prompt asks for no "
               "Markdown, doc or README. Documentation is the code, its tests and the commit message; "
               "a new doc is a decision for Fernando. Put the reason in the commit message, keep notes "
               "in the session scratchpad, or ask Fernando for the file. Rule: AGENTS.md 'How to work'.")
PROMPT_TAIL = 64 << 20
NOT_TYPED = ("[Request interrupted", "<task-notification>", "<local-command-stdout>", "<local-command-stderr>",
             "<local-command-caveat>")


def prompt_text(line):
    try:
        d = json.loads(line)
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    if d.get("type") == "USER_INPUT":
        c = d.get("content")
        if not isinstance(c, str) or not c.strip():
            return None
        m = USER_REQUEST_TAG.search(c)
        return m.group(1).strip() if m else c
    if d.get("type") == "user.message":
        data = d.get("data")
        return data.get("content") if isinstance(data, dict) and not d.get("agentId") and isinstance(
            data.get("content"), str) else None
    if d.get("type") != "user" or d.get("isSidechain") or d.get("isMeta") or d.get("isCompactSummary"):
        return None
    origin = d.get("origin")
    if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        return None
    c = (d.get("message") or {}).get("content")
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return None
        c = "\n".join(b.get("text") or "" for b in c if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(c, str) or not c.strip() or c.startswith(NOT_TYPED):
        return None
    return c


def last_prompt(path):
    import mmap
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            end, floor = len(m), max(0, len(m) - PROMPT_TAIL)
            while end > floor:
                start = max(floor, m.rfind(b"\n", floor, end - 1) + 1)
                line = m[start:end]
                if (b'"type":"user' in line or b'"type": "user' in line
                        or b'"type":"USER_INPUT"' in line or b'"type": "USER_INPUT"' in line) and b'"tool_result"' not in line:
                    t = prompt_text(line)
                    if t is not None:
                        return t
                end = start
    except (OSError, ValueError):
        return None
    return None


def repo_relative(absp):
    _, _, _, top = repo_info(os.path.dirname(absp))
    if not top:
        return ""
    real = os.path.realpath(absp)
    rel = os.path.relpath(real, os.path.realpath(top))
    return "" if rel.startswith("..") else rel


def check_new_doc(tool, path, p, cwd=None):
    if tool != "Write" or not path or not NEW_DOC_SUFFIX.search(path):
        return None
    absp = os.path.abspath(os.path.join(cwd or "", os.path.expanduser(path)))
    if absp.startswith(NEW_DOC_ROOT) or NEW_DOC_SCRATCH.search(absp) or os.path.exists(absp):
        return None
    if not repo_state(absp)[0]:
        return None
    rel = repo_relative(absp)
    if NEW_DOC_SKILL.match(rel) or (NEW_DOC_HOME.match(rel) and is_home_repo(absp)):
        return None
    if p.get("agent_id") and not p.get("transcript_path"):
        return None
    prompt = last_prompt(p["transcript_path"]) if p.get("transcript_path") else None
    if prompt and ASKS_FOR_DOC.search(prompt):
        return None
    return decide("deny", NEW_DOC_MSG.format(name=os.path.basename(absp)))


def mask_single_quotes(text):
    out, i, n, stack = [], 0, len(text), []
    while i < n:
        ch, top = text[i], stack[-1] if stack else None
        if ch == "\\":
            child = top == '"c' and text.startswith("$", i + 1)
            out.append(CHILD if child else text[i:i + 2])
            i += 2
            continue
        if text.startswith("$(", i):
            stack.append("(")
            out.append("$(")
            i += 2
            continue
        if top in ('"', '"c'):
            if ch == '"':
                stack.pop()
            elif ch == "`":
                stack.append("`")
        elif ch == ")" and top == "(":
            stack.pop()
        elif ch == "(" and top == "(":
            stack.append("(")
        elif ch == "`":
            stack.pop() if top == "`" else stack.append("`")
        elif ch == '"':
            stack.append('"c' if RUNS_TEXT.search("".join(out[-200:])) else '"')
        elif ch == "'":
            j = text.find("'", i + 1)
            j = n if j < 0 else j
            quoted = text[i:j + 1]
            if RUNS_TEXT.search("".join(out[-200:])):
                quoted = quoted.replace("$", CHILD)
            else:
                quoted = quoted.replace("$", "\x01").replace("`", "\x02")
            out.append(quoted)
            i = j + 1
            continue
        elif ch == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def blank_substitutions(text):
    out, inner, i = [], [], 0
    while i < len(text):
        if text.startswith("$((", i):
            i = substitution_end(text, i + 2)
            out.append("0")
        elif text.startswith("$(", i) or text[i] == "`":
            start = i
            if text[i] == "`":
                j = text.find("`", i + 1)
                i = len(text) if j < 0 else j + 1
                inner.append(text[start + 1:i - 1])
            else:
                i = substitution_end(text, i + 2)
                inner.append(text[start + 2:i - 1])
            out.append(SUBSTITUTION % (len(inner) - 1))
        else:
            out.append(text[i])
            i += 1
    return "".join(out), inner


def substitution_end(text, i):
    stack, n = ["("], len(text)
    while i < n and stack:
        ch, top = text[i], stack[-1]
        if ch == "\\":
            i += 2
            continue
        if text.startswith("$(", i):
            stack.append("(")
            i += 2
            continue
        if top == '"':
            if ch == '"':
                stack.pop()
        elif ch == "'":
            j = text.find("'", i + 1)
            i = n if j < 0 else j
        elif ch == '"':
            stack.append('"')
        elif ch == "(":
            stack.append("(")
        elif ch == ")":
            stack.pop()
        i += 1
    return i


def root_path(arg, safe):
    word = expand(arg, safe)
    if EMPTY not in word:
        return False
    lead = len(word) - len(word.lstrip("/"))
    pos = leading_vars(word[lead:])
    rest = word[lead + pos:]
    if pos and (lead or rest.startswith("/")) and root_rest("/" + rest):
        return True
    return middle_root(word)


def middle_root(word):
    body = word.lstrip("/")
    if len(body) == len(word) or EMPTY not in body:
        return False
    folder = re.match(r"[^/$]*", body).group(0)
    tail = body[len(folder):]
    if not folder or EMPTY not in tail:
        return False
    left = posixpath.normpath("/" + folder + tail.replace(EMPTY, ""))
    if left in ("/", "/*"):
        return True
    return left in ("/" + folder, "/" + folder + "/*") and any(
        re.search(r"[*?\[]", n) or os.path.exists("/" + n) for n in brace_words(folder))


def expand(word, safe):
    def known(m):
        name, mod = m.group(1) or m.group(2), m.group(3) or ""
        if mod.startswith((":?", "?")) or (mod[:2] in (":-", ":=") and len(mod) > 2 and "$" not in mod):
            return OPAQUE
        return safe[name] if mod == "" and name in safe else EMPTY
    return VAR.sub(known, word)


def value_of(value, safe):
    if value in ("", '""', "''"):
        return None
    value = expand(value, safe)
    if len(value) > 4096:
        return None
    return value if value.replace(EMPTY, "") else None


def leading_vars(text):
    pos = 0
    while text.startswith(EMPTY, pos):
        pos += len(EMPTY)
    return pos


def root_rest(rest):
    i, n = 0, len(rest)
    while True:
        while i < n and rest[i] == "/":
            i += 1
        j = i
        while rest.startswith(EMPTY, j):
            j += len(EMPTY)
        if j == i or (j < n and rest[j] != "/"):
            break
        i = j
    rest = rest[i:]
    for t in TEMP_DIRS:
        if rest.startswith(t + "/"):
            name = rest[len(t) + 1:].split("/")[0]
            if re.fullmatch(r"[\w.@+-]+", name) and ".." not in rest.split("/") and name != ".":
                return False
    first = rest.split("/")[0].replace(EMPTY, "")
    if re.search(r"[*?\[]", first):
        return True
    return any(n in ("", ".", "..") or os.path.exists("/" + n) for n in brace_words(first))


def brace_words(word, cap=256):
    todo, done = [word], []
    while todo and len(done) < cap:
        w = todo.pop()
        m = re.search(r"\{([^{}]*,[^{}]*)\}", w)
        if not m:
            done.append(w)
            continue
        todo.extend(w[:m.start()] + alt + w[m.end():] for alt in m.group(1).split(","))
        if len(todo) > cap * 4:
            break
    return done


def commands(toks, depth=0, given=None):
    given = {} if given is None else given
    while toks:
        head = os.path.basename(toks[0])
        r = REDIRECT.fullmatch(toks[0])
        if r:
            toks = toks[1:] if r.group(1) else toks[2:]
            continue
        m = NAME_VALUE.fullmatch(toks[0])
        if m and m.group(2) not in ("", '""') and "$" not in m.group(2):
            given[m.group(1)] = m.group(2)
        if m or head in WRAPPERS or head in MORE_WRAPPERS:
            takes = VALUE_OPTS.get(head, ())
            toks = toks[1:]
            while toks and toks[0].startswith("-") and len(toks) > 1:
                toks = toks[2:] if toks[0] in takes else toks[1:]
            if head == "timeout" and toks:
                toks = toks[1:]
            continue
        break
    if not toks:
        return []
    head = os.path.basename(toks[0])
    if head in SHELLS:
        for i, t in enumerate(toks[1:], 1):
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", t) and i + 1 < len(toks):
                return [("shell", toks[i + 1], given)]
        return []
    if head == "eval":
        return [("eval", " ".join(toks[1:]), given)]
    if head == "find" or toks[0] in ("-exec", "-execdir", "-ok", "-okdir"):
        starts = [i for i, t in enumerate(toks) if t in ("-exec", "-execdir", "-ok", "-okdir")]
        return [c for i in starts for c in commands(toks[i + 1:], depth, dict(given))]
    return [("run", toks, given)]


def empty_var_path(cmd, safe=None, exported=None, depth=0):
    safe = dict(NEVER_EMPTY) if safe is None else safe
    exported = {} if exported is None else exported
    body = HEREDOC.sub(lambda m: m.group(0).split("\n", 1)[0] + "\n", cmd)
    body = mask_single_quotes(body)
    body = re.sub(r"[0-9]*[<>]&[0-9]*-?|(?<!&)&>>?", " ", body)
    body, inner = blank_substitutions(body)
    unchecked = set(range(len(inner))) if depth < 3 else set()

    def check_inner(numbers):
        for k in sorted(numbers & unchecked):
            unchecked.discard(k)
            bad = empty_var_path(inner[k], dict(safe), dict(exported), depth + 1)
            if bad:
                return bad
        return None
    scopes, chain = [], set()

    def drop(names):
        for n in names:
            safe.pop(n, None)
        names.clear()
    for before, toks, after in raw_segments(body, seps=True):
        bad = check_inner({int(k) for t in toks for k in re.findall(r"__SUBSTITUTION_(\d+)__", t)})
        if bad:
            return bad
        if before != "&&":
            drop(chain)
        while toks and toks[0] in KEYWORDS + ("function",):
            if toks[0] in ("else", "elif") and scopes:
                drop(scopes[-1])
            toks = toks[2:] if toks[0] == "function" else toks[1:]
        if not toks:
            continue
        if toks[0] in CLOSERS:
            if scopes:
                drop(scopes.pop())
            continue
        if toks[0] in OPENERS:
            scopes.append(set())
            if toks[0] == "select" and len(toks) > 1:
                safe.pop(toks[1], None)
            if toks[0] == "for" and len(toks) > 1:
                words = toks[3:] if len(toks) > 2 and toks[2] == "in" else []
                if words and all(w and "$" not in w for w in words):
                    safe[toks[1]] = OPAQUE
                else:
                    safe.pop(toks[1], None)
            if toks[0] not in ("if", "while", "until") or len(toks) < 2:
                continue
            toks = toks[1:]
        bare = toks
        while len(bare) > 1 and NAME_VALUE.fullmatch(bare[0]):
            bare = bare[1:]
        if bare[0] == "printf" and "-v" in bare[:-1]:
            safe.pop(bare[bare.index("-v") + 1], None)
            exported.pop(bare[bare.index("-v") + 1], None)
        if bare[0] == "getopts" and len(bare) > 2:
            safe.pop(bare[2], None)
            exported.pop(bare[2], None)
        if bare[0] == ":" and before in (None, ";", "&&") and after in (None, ";", "&&", "||"):
            for t in bare[1:]:
                g = re.fullmatch(rf"\$\{{({NAME}):?\?[^}}]*\}}", t)
                if g and g.group(1) not in safe:
                    for scope in ([chain] if before == "&&" else []) + scopes[-1:]:
                        scope.add(g.group(1))
                    safe[g.group(1)] = OPAQUE
        if bare[0] in CLEARS and not any(NAME_VALUE.fullmatch(t) for t in bare[1:]):
            for t in bare[1:]:
                if re.fullmatch(NAME, t):
                    if bare[0] == "export" and t in safe:
                        exported[t] = safe[t]
                    elif bare[0] != "export":
                        safe.pop(t, None)
                        exported.pop(t, None)
            if bare is toks:
                continue
        lead = toks[1:] if toks[0] in ("export", "local", "declare", "typeset", "readonly") else toks
        exports = toks[0] == "export" or (toks[0] in ("declare", "typeset") and any(
            t.startswith("-") and "x" in t for t in toks[1:]))
        if lead is not toks:
            lead = [t for t in lead if not t.startswith("-")]
        pairs = [NAME_VALUE.fullmatch(t) for t in lead]
        if lead and all(pairs):
            sure = before in (None, ";", "&&") and after in (None, ";", "&&", "||")
            for m in pairs:
                name = m.group(1)
                if m.group(0).startswith(name + "+=") and name in safe:
                    continue
                value = value_of(m.group(2), safe) if sure else None
                if value is not None and name not in safe:
                    for scope in ([chain] if before == "&&" else []) + scopes[-1:]:
                        scope.add(name)
                for d in (safe, exported) if exports else (safe,):
                    if value is None:
                        d.pop(name, None)
                    else:
                        d[name] = value
            continue
        for kind, payload, given in commands(toks):
            if kind == "run":
                if os.path.basename(payload[0]) in PATH_CMDS:
                    for a in payload[1:]:
                        if not a.startswith("-") and root_path(a, safe):
                            return a
            elif depth < 3 and kind == "eval":
                bad = empty_var_path(payload.replace(CHILD, "$"), safe, exported, depth + 1)
                if bad:
                    return bad
            elif depth < 3:
                bad = (empty_var_path(payload.replace(CHILD, "\x01"), dict(safe), dict(exported), depth + 1)
                       or empty_var_path(payload.replace("$", "\x01").replace(CHILD, "$"),
                                         {**NEVER_EMPTY, **exported, **given}, {**exported, **given}, depth + 1))
                if bad:
                    return bad
    bad = check_inner(set(unchecked))
    if bad:
        return bad
    for m in HEREDOC.finditer(cmd) if depth < 3 else ():
        line = cmd[cmd.rfind("\n", 0, m.start()) + 1:m.start() + len(m.group(0).split("\n", 1)[0])]
        if not SHELL_HEREDOC.search(line):
            continue
        if m.group(1):
            given = dict(re.findall(rf"(?:^|\s)({NAME})=([^\s$;&|'\"]+)(?=\s+(?:{NAME}=\S+\s+)*(?:sudo\s+)?(?:bash|sh|zsh)\b)",
                                    line))
            bad = empty_var_path(m.group(3), {**NEVER_EMPTY, **exported, **given}, {**exported, **given}, depth + 1)
        else:
            bad = empty_var_path(m.group(3), dict(safe), dict(exported), depth + 1)
        if bad:
            return bad
    return None


def split_heredocs(cmd):
    bodies = []

    def cut(m):
        bodies.append(m.group(3))
        return "<<" + m.group(2) + "\n"
    return HEREDOC.sub(cut, cmd), "\n".join(bodies)


def segments(cmd, depth=0):
    return [u for cur in raw_segments(cmd) for u in unwrap(cur, depth)]


def raw_segments(cmd, seps=False):
    cmd = cmd.replace("\\\n", " ").replace("`", " ; ")
    lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        toks = list(lex)
    except ValueError:
        toks = re.findall(r"[;&|()]+|[^\s;&|()]+" if seps else r"\S+", cmd.replace("\n", " ; "))
    out, cur, last = [], [], None
    for t in toks + [None]:
        if t is None or (t and set(t) <= set(";&|()")):
            if cur:
                out.append((last, cur, t))
            cur, last = [], t
        else:
            cur.append(t)
    return out if seps else [toks for _, toks, _ in out]


def unwrap(toks, depth):
    while toks and (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", toks[0]) or os.path.basename(toks[0]) in WRAPPERS):
        toks = toks[1:]
        while toks and toks[0].startswith("-") and len(toks) > 1:
            toks = toks[2:] if toks[0] in ("-u", "-n", "-g", "-I", "-L", "-P") else toks[1:]
    if toks and toks[0] == "eval" and depth < 3:
        return segments(" ".join(toks[1:]), depth + 1)
    if toks and os.path.basename(toks[0]) in SHELLS and depth < 3:
        for i, t in enumerate(toks[1:], 1):
            if re.fullmatch(r"-[a-z]*c[a-z]*", t) and i + 1 < len(toks):
                return segments(toks[i + 1], depth + 1)
    return [toks] if toks else []


def strip_git(toks):
    if not toks or os.path.basename(toks[0]) != "git":
        return None, [], None
    i, cdir = 1, None
    while i < len(toks) and toks[i].startswith("-"):
        if toks[i] == "-C" and i + 1 < len(toks):
            cdir = toks[i + 1]
        i += 2 if toks[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    return (toks[i], toks[i + 1:], cdir) if i < len(toks) else (None, [], cdir)


RESTORE_VALUE_FLAGS = frozenset({"--source", "--conflict", "--unified", "--inter-hunk-context", "--pathspec-from-file"})


def checkout_discards_worktree(rest):
    if "--" not in rest:
        return False
    idx = rest.index("--")
    if any(a in ("-h", "--help") for a in rest[:idx]):
        return False
    return idx + 1 < len(rest)


def restore_discards_worktree(rest):
    staged = False
    worktree = False
    has_target = False
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--":
            if i + 1 < len(rest):
                has_target = True
            break
        if a in ("-h", "--help"):
            return False
        if a == "--staged":
            staged = True
        elif a == "--no-staged":
            staged = False
        elif a == "--worktree":
            worktree = True
        elif a == "--no-worktree":
            worktree = False
        elif a == "--patch":
            has_target = True
        elif a == "--pathspec-from-file":
            has_target = True
            i += 1
        elif a.startswith("--pathspec-from-file="):
            has_target = True
        elif a in RESTORE_VALUE_FLAGS:
            i += 1
        elif a.startswith("--"):
            pass
        elif a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                ch = a[j]
                if ch == "h":
                    return False
                if ch == "S":
                    staged = True
                elif ch == "W":
                    worktree = True
                elif ch == "p":
                    has_target = True
                elif ch in ("s", "U"):
                    if j + 1 == len(a):
                        i += 1
                    break
                j += 1
        else:
            has_target = True
        i += 1
    return has_target and (worktree or not staged)


def stash_destructive_op(rest):
    if not rest or rest[0] not in ("drop", "clear"):
        return None
    for a in rest[1:]:
        if a == "--":
            break
        if a in ("-h", "--help"):
            return None
    return f"git stash {rest[0]}"


def stash_creates_entry(rest):
    if any(a in ("-h", "--help") for a in rest):
        return False
    if not rest:
        return True
    first = rest[0]
    if first in ("push", "save", "store"):
        return True
    return first.startswith("-")


def stash_same_cmd_push_unconditional(rest):
    if any(a in ("-h", "--help") for a in rest):
        return None
    i = 0
    if rest and rest[0] in ("push", "save"):
        is_save = rest[0] == "save"
        i = 1
    else:
        is_save = False
    inc_untracked = False
    saw_save_msg = False
    while i < len(rest):
        a = rest[i]
        if a == "--":
            return None
        if a in ("-q", "--quiet", "-k", "--keep-index", "--no-keep-index"):
            i += 1
        elif a in ("-u", "--include-untracked", "-a", "--all"):
            inc_untracked = True
            i += 1
        elif a in ("-m", "--message"):
            if i + 1 >= len(rest):
                return None
            i += 2
        elif a.startswith("--message="):
            i += 1
        elif a.startswith("-") and not a.startswith("--") and len(a) > 1:
            j = 1
            while j < len(a):
                ch = a[j]
                if ch in ("q", "k"):
                    j += 1
                elif ch in ("u", "a"):
                    inc_untracked = True
                    j += 1
                elif ch == "m":
                    if j + 1 == len(a):
                        if i + 1 >= len(rest):
                            return None
                        i += 1
                    break
                else:
                    return None
            i += 1
        elif is_save and not a.startswith("-") and not saw_save_msg:
            saw_save_msg = True
            i += 1
        else:
            return None
    return inc_untracked


def stash_drop_target(rest, env_vars):
    pos = []
    end_opts = False
    for a in rest[1:]:
        if not end_opts and a == "--":
            end_opts = True
            continue
        if not end_opts and a in ("-q", "--quiet"):
            continue
        if not end_opts and a.startswith("-"):
            return None
        pos.append(a)
    if len(pos) > 1:
        return None
    ref = expand_path_vars(pos[0], env_vars) if pos else "stash@{0}"
    if "$" in ref or "`" in ref:
        return None
    if re.fullmatch(r"\d+", ref):
        return f"stash@{{{ref}}}"
    if re.fullmatch(r"stash@\{\d+\}", ref):
        return ref
    return None


def transcript_created_stash(tp):
    if not tp or not os.path.isfile(tp):
        return False
    try:
        cmds = transcript_bash_commands(tp)
    except OSError:
        return False
    for c in cmds:
        if "stash" not in c:
            continue
        body, _ = split_heredocs(c)
        for raw_toks in raw_segments(body):
            for toks in unwrap(raw_toks, 0):
                sub, rest, _ = strip_git(toks)
                if sub == "stash" and stash_creates_entry(rest):
                    return True
    return False


def stash_ref_on_branch(d, ref, branch):
    msg = (git(d, "log", "-g", "-n", "1", "--format=%gs", ref) or "").strip()
    return msg.startswith(f"On {branch}:") or msg.startswith(f"WIP on {branch}:")


def is_safe_session_stash_drop(d, rest, env_vars, in_repo, shared, same_cmd_stash, transcript_path):
    if not in_repo or shared:
        return False
    ref = stash_drop_target(rest, env_vars)
    if not ref:
        return False
    _, _, common, _ = repo_info(d)
    if not common:
        return False
    branch = (git(d, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    if not branch or branch == "HEAD" or branch in MAIN:
        return False
    real_common = os.path.realpath(common)
    stack = same_cmd_stash.get(real_common)
    if ref == "stash@{0}" and stack:
        inc_untracked = stack[-1]
        dirty_args = ("status", "--porcelain") if inc_untracked else ("status", "--porcelain", "-uno")
        has_changes = bool((git(d, *dirty_args) or "").strip())
        if has_changes:
            stack.pop()
            return True
    if not transcript_created_stash(transcript_path):
        return False
    return stash_ref_on_branch(d, ref, branch)


def gh_words(toks):
    out, skip = [], False
    for a in toks[1:]:
        if skip:
            skip = False
        elif a in GH_VALUE_FLAGS:
            skip = True
        elif not a.startswith("-"):
            out.append(a)
    return out


CONFIG_READ_FLAGS = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"})
CONFIG_WRITE_FLAGS = frozenset({"--unset", "--unset-all", "--add", "--replace-all", "--rename-section", "--remove-section"})


def config_write_key(rest):
    pos, flags, skip, end_opts = [], set(), False, False
    for a in rest:
        if skip:
            skip = False
        elif end_opts:
            pos.append(a)
        elif a == "--":
            end_opts = True
        elif a in ("-f", "--file", "--blob", "--type", "--default", "--comment", "--value"):
            skip = True
        elif a.startswith("-"):
            flag = a.split("=")[0]
            if flag in CONFIG_READ_FLAGS and pos:
                pos.append(a)
            else:
                flags.add(flag)
        else:
            pos.append(a)
    if not pos or pos[0] in ("get", "list"):
        return None
    verb = pos[0] in ("set", "unset", "rename-section", "remove-section")
    if verb:
        pos = pos[1:]
    if not verb and (flags & CONFIG_READ_FLAGS) and not (flags & CONFIG_WRITE_FLAGS):
        return None
    writes = verb or len(pos) >= 2 or (flags & CONFIG_WRITE_FLAGS)
    return pos[0] if writes and pos else None


def subcmd_positionals(rest, val_flags):
    pos, skip = [], False
    for a in rest:
        if skip:
            skip = False
        elif a == "--":
            break
        elif a in val_flags:
            skip = True
        elif a.startswith("-"):
            continue
        else:
            pos.append(a)
    return pos


def production_op(toks, heredocs=""):
    if not toks:
        return None
    i = 0
    if os.path.basename(toks[0]) in ("npx", "pnpx", "bunx"):
        i = 1
        while i < len(toks) and toks[i].startswith("-"):
            i += 1
    if i >= len(toks):
        return None
    base, rest = os.path.basename(toks[i]), toks[i + 1:]
    if base == "wrangler":
        pos = subcmd_positionals(rest, {"-e", "--env", "-c", "--config", "--cwd"})
        if (pos and pos[0] == "deploy") or pos[:2] == ["pages", "deploy"]:
            return "wrangler deploy"
    if base in ("fly", "flyctl"):
        pos = subcmd_positionals(rest, {"-a", "--app", "-c", "--config", "-r", "--region", "-t", "--access-token"})
        if pos and pos[0] == "deploy":
            return f"{base} deploy"
    if base == "vercel" and any(a in ("--prod", "--target=production") for a in rest):
        return "vercel --prod"
    if base == "kubectl":
        pos = subcmd_positionals(rest, {"-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-f", "--filename"})
        if pos and pos[0] in ("apply", "delete", "rollout", "scale", "patch"):
            return f"kubectl {pos[0]}"
    if base == "ssh":
        j, skip = 0, False
        ssh_val = {"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w"}
        while j < len(rest):
            if skip:
                skip = False
            elif rest[j] in ssh_val:
                skip = True
            elif rest[j].startswith("-"):
                pass
            else:
                j += 1
                break
            j += 1
        remote = " ".join(rest[j:])
        if heredocs:
            remote = f"{remote}\n{heredocs}"
        m = PROD_REMOTE_OP.search(remote)
        if m:
            return f"ssh {m.group(0)}"
    if base == "mini" and (toks[i] == "mini" or toks[i].endswith("/scripts/mini")):
        remote = " ".join(rest)
        if heredocs:
            remote = f"{remote}\n{heredocs}"
        m = PROD_REMOTE_OP.search(remote)
        if m:
            return f"mini {m.group(0)}"
    return None


def rm_flags(args):
    flags = set()
    for a in args:
        if a == "--":
            break
        if a.startswith("--"):
            flags.add({"--recursive": "r", "--force": "f"}.get(a, ""))
        elif a.startswith("-"):
            flags.update(a[1:].lower())
    return flags


def is_commit_not_path(d, name):
    return (not os.path.exists(os.path.join(d, name))
            and git(d, "rev-parse", "--verify", "--quiet", name + "^{commit}") is not None)


def is_branch(d, name):
    return any(git(d, "show-ref", "--verify", "--quiet", ref) is not None
               for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}"))


def capped(toks):
    i = 0
    if toks and re.fullmatch(r"python[0-9.]*", os.path.basename(toks[0])):
        i = 1
        while i < len(toks) and toks[i].startswith("-"):
            i += 1
    return i < len(toks) and os.path.basename(toks[i]) == CAPPED_RUN


def heavy_run(toks):
    while toks and (os.path.basename(toks[0]) in RUNNERS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", toks[0])):
        runner = os.path.basename(toks[0])
        toks = toks[1:]
        while toks and toks[0].startswith("-") and runner in RUNNERS:
            toks = toks[2:] if toks[0] in RUNNERS[runner] else toks[1:]
        if runner in ("timeout", "gtimeout") and toks:
            toks = toks[1:]
        while runner == "env" and toks and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", toks[0]):
            toks = toks[1:]
    if not toks:
        return None
    head, args = os.path.basename(toks[0]), toks[1:]
    if head == "swift" and args[:1] and args[0] in ("test", "build"):
        return " ".join(toks)
    if head == "xcodebuild" and XCODEBUILD_HEAVY & set(args):
        return " ".join(toks)
    if head in ("make", "gmake"):
        targets, skip = [], False
        for a in args:
            if skip:
                skip = False
            elif a in MAKE_VALUE_FLAGS:
                skip = True
            elif not a.startswith("-") and "=" not in a:
                targets.append(a)
        if any(t == "check" or MAKE_HEAVY & set(re.split(r"[-_:./]", t.lower())) for t in targets):
            return " ".join(toks)
    return None


def secret_reach(body):
    if "$(" in body or "`" in body:
        return True
    try:
        return any(t[0] not in ("git", "gh", "cd") for t in segments(body))
    except Exception:
        return True


SUDO_MSG = ("sudo: this command runs sudo. Never run it yourself. Give Fernando the command to run, marked as "
            "Fernando's to execute, and say why it needs sudo.")
STDOUT_REDIRECT = re.compile(r"(?:1|&)?>>?\|?(?!&)\S*")
BASE64_DECODE = re.compile(r"-[a-zA-Z]*[dD][a-zA-Z]*|-decode|--decode")
BASE64_PASSIVE = {"head", "tail", "cat", "tr", "fold", "cut"}
BASE64_FILTERS = {"grep", "egrep", "fgrep", "rg"}
HEREDOC_MARK = re.compile(r"<<-?\s*(['\"]?)[A-Za-z_][A-Za-z0-9_]*\1")
BASE64_QUIET = re.compile(r"-[a-zA-Z]*[cql][a-zA-Z]*|--(?:count|quiet|silent|files-with-matches)")
GREP_QUIET = re.compile(r"-[a-zA-Z]*L[a-zA-Z]*|--files-without-match")
BASE64_OUTPUT = {"-o", "-out", "--output"}
ENCODED_MSG = ("base64: this command prints base64 text into the transcript. Base64 data can trigger safety filters "
              "and fills the context. Write it to a file (> out.b64, or -o out.b64) and read the part you need.")
PR_TESTED = re.compile(r"\b(?:test\w*|verif\w*|ran|eval\w*|checked)\b", re.I)
PR_OUTCOME = re.compile(r"\b(?:outcomes?|metrics?|measur\w*)\b", re.I)
PR_FLAGS = {"--title": "title", "--body": "body", "--body-file": "file", "-t": "title", "-b": "body", "-F": "file"}
PR_BODY_MSG = ("pr-body: this gh pr create is missing: {missing}. A PR states a title, what changed, how it was "
               "tested and the outcome (the metric or the behavior) it moves. {how}Pass the text with --body or "
               "--body-file. --fill copies the commit messages and states neither the test nor the outcome.")
PR_PROOF_MSG = ("pr-proof: this PR is missing required verification proof ({missing}). Include Base/Before fail "
                "+ Head/After pass output, the exact runnable command, and durable before/after image or video "
                "media when UI files change (or mark refactor/docs-only exempt).")
PROOF_ENFORCE_PERSONAL = False
PROOF_PILOT_REPOS = frozenset()
PROOF_BASE_RE = re.compile(
    r"(?:\bbase\b[^\n]{0,80}(?:fail\w*|red|error|broke\w*|reproduc\w*|absent|missing|wrong\w*|bug\w*|crash\w*|clip\w*|denied|rejected|mismatch\w*|non-?zero|exit(?:ed)?\s+[1-9]\d*)"
    r"|\bbefore\b[^\n]{0,80}(?:fail\w*|red|error|broke\w*|reproduc\w*|absent|missing|wrong\w*|bug\w*|crash\w*|clip\w*|denied|rejected|mismatch\w*|non-?zero|exit(?:ed)?\s+[1-9]\d*)"
    r"|(?:fail\w*|reproduc\w*|error|broke\w*|denied|rejected)[^\n]{0,60}\b(?:base|main|before)\b)",
    re.I,
)
PROOF_HEAD_RE = re.compile(
    r"(?:\bhead\b[^\n]{0,80}\b(?:pass\w*|green|ok|exit(?:ed)?\s+0)\b"
    r"|\bafter\b[^\n]{0,80}\b(?:pass\w*|green|ok|exit(?:ed)?\s+0)\b"
    r"|\b(?:pass\w*|green|exit(?:ed)?\s+0)\b[^\n]{0,60}\b(?:head|after|branch)\b)",
    re.I,
)
PROOF_CMD_RUNNERS = (
    r"(?:(?<![A-Za-z0-9_.-])(?:pytest|python3?|npm|pnpm|yarn|bun|npx|node|vitest|jest|playwright|swift|xcodebuild|"
    r"cargo|go\s+test|make|bash|sh|uv\s+run|curl)\b"
    r"|(?:(?<![A-Za-z0-9_./-])(?:\./|scripts/)\S+))"
)
PROOF_CMD_RE = re.compile(
    rf"(?:^\s*[-*]?\s*command\s*:\s*\S+"
    rf"|`[^`\n]*{PROOF_CMD_RUNNERS}[^`\n]*`"
    rf"|```[^\n]*\n[\s\S]*?{PROOF_CMD_RUNNERS}[\s\S]*?```)",
    re.I | re.M,
)
PROOF_MEDIA_RE = re.compile(
    r"(?:!\[[^\]]*\]\([^\s)]+\)"
    r"|<(?:img|video)\b[^>]+src\s*=\s*(?:\"[^\"]+\"|'[^']+'|[^\s>]+)"
    r"|https?://(?:github\.com/user-attachments/assets/|user-images\.githubusercontent\.com/)\S+"
    r"|(?:https?://|file://|~?/)\S+\.(?:png|jpe?g|gif|webp|mp4|mov|webm)(?:[?#]\S*)?(?:\s|$|[`)\]]))",
    re.I,
)
PROOF_MEDIA_EXT_RE = re.compile(r"\.(?:png|jpe?g|gif|webp|mp4|mov|webm)$", re.I)
PROOF_GH_ATTACHMENT_URL_RE = re.compile(
    r"^https?://(?:github\.com/user-attachments/assets/|user-images\.githubusercontent\.com/)\S+$",
    re.I,
)
PROOF_BASE_ZERO_FAIL_RE = re.compile(
    r'(?:"(?:failed|failures|errors)"\s*:\s*(?:\[\s*\]|0\b)|\b(?:failed|failures|errors)\s*[=:]\s*0\b|\b0\s+(?:fail(?:ed|ures?)?|errors?)\b|\bno\s+(?:fail(?:ed|ures?)?|errors?|crash(?:es)?)\b)',
    re.I,
)
PROOF_BASE_NOT_RUN_RE = re.compile(r"\b(?:base|before)\b[^\n]{0,40}\bnot[- ]?run\b", re.I)
PROOF_EXEMPT_RE = re.compile(
    r"\b(?:exempt(?:\s*[:(]\s*|\s+)(refactor|docs)|(?:proof[- ]?exempt)\s*:\s*(refactor|docs))\b",
    re.I,
)
PROOF_REFACTOR_TITLE_RE = re.compile(r"^\s*refactor(?:\([^)]*\))?:", re.I)
PROOF_REFACTOR_BODY_RE = re.compile(r"\b(?:pure\s+refactor|refactor\s+only|no\s+behavior(?:al)?\s+change)\b", re.I)
PROOF_DOC_PATH_RE = re.compile(
    r"(?:^|/)(?:README|CHANGELOG|LICENSE|CONTRIBUTING|AGENTS|CLAUDE|REVIEW)(?:\.[A-Za-z0-9]+)?$|\.(?:md|mdx|txt|rst|adoc)$",
    re.I,
)
PROOF_TEST_PATH_RE = re.compile(r"(?:^|/)(?:__tests__|tests?|specs?)/|\.(?:test|spec)\.[A-Za-z0-9]+$", re.I)
PROOF_UI_PATH_RE = re.compile(
    r"\.(?:tsx|jsx|vue|svelte|css|scss|sass|less|html|htm|jinja2?|ejs|hbs|erb|storyboard|xib|svg)$"
    r"|(?:^|/)theme\.(?:ts|tsx|js|jsx)$"
    r"|(?:^|/)tailwind\.config\.[^/]+$"
    r"|(?:^|/)(?:views?|screens?|components?|ui)/[^/]+\.swift$"
    r"|(?:View|Screen|Sheet|Card|Modal)\.swift$",
    re.I,
)


def sudo_in(toks, depth=0):
    while toks:
        head = os.path.basename(toks[0])
        if head == "sudo":
            return True
        if head == "command" and len(toks) > 1 and re.fullmatch(r"-[a-zA-Z]*[vV][a-zA-Z]*", toks[1]):
            return False
        r = REDIRECT.fullmatch(toks[0])
        if r:
            toks = toks[1:] if r.group(1) else toks[2:]
            continue
        if NAME_VALUE.fullmatch(toks[0]) or head in WRAPPERS or head in MORE_WRAPPERS:
            takes = VALUE_OPTS.get(head, ())
            toks = toks[1:]
            while toks and toks[0].startswith("-") and len(toks) > 1:
                toks = toks[2:] if toks[0] in takes else toks[1:]
            if head == "timeout" and toks:
                toks = toks[1:]
            continue
        break
    if not toks or depth >= 3:
        return False
    head = os.path.basename(toks[0])
    if head in SHELLS:
        return any(re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", t) and i + 1 < len(toks) and runs_sudo(toks[i + 1], depth + 1)
                   for i, t in enumerate(toks[1:], 1))
    if head == "eval":
        return runs_sudo(" ".join(toks[1:]), depth + 1)
    if head == "find":
        return any(sudo_in(toks[i + 1:], depth + 1) for i, t in enumerate(toks) if t in ("-exec", "-execdir", "-ok", "-okdir"))
    return False


def runs_sudo(cmd, depth=0):
    body, _ = split_heredocs(cmd)
    shell_bodies = [m.group(3) for m in HEREDOC.finditer(cmd)
                    if SHELL_HEREDOC.search(cmd[cmd.rfind("\n", 0, m.start()) + 1:m.start() + len(m.group(0).split("\n", 1)[0])])]
    for text in [body] + shell_bodies:
        outer, inner = blank_substitutions(mask_single_quotes(text))
        if any(sudo_in(toks, depth) for toks in raw_segments(outer)):
            return True
        if depth < 3 and any(runs_sudo(i, depth + 1) for i in inner):
            return True
    return False


def encodes_base64(toks):
    head, args = os.path.basename(toks[0]), toks[1:]
    if head == "openssl":
        if not args or not (args[0] == "base64" or (args[0] == "enc" and ("-base64" in args or "-a" in args))):
            return False
    elif head != "base64":
        return False
    return not any(BASE64_DECODE.fullmatch(a) or a in BASE64_OUTPUT or a.startswith("--output=") for a in args)


def stdout_redirected(parts, k):
    _, toks, after = parts[k]
    following = parts[k + 1][1] if k + 1 < len(parts) else []
    if after == "&" and toks and re.fullmatch(r"\d*>>?", toks[-1]):
        toks = toks[:-1]
    return any(STDOUT_REDIRECT.fullmatch(t) for t in toks) or bool(after == "&" and following[:1] and following[0].startswith(">"))


def shows_lines(toks):
    head = os.path.basename(toks[0])
    if head in BASE64_PASSIVE:
        return True
    quiet = [BASE64_QUIET] if head == "rg" else [BASE64_QUIET, GREP_QUIET]
    return head in BASE64_FILTERS and not any(q.fullmatch(a) for a in toks[1:] for q in quiet)


def pipeline_shows(parts, i):
    end = i
    while parts[end][2] == "|" and end + 1 < len(parts):
        end += 1
    runs = [[p for k, p, _ in commands(parts[j][1]) if k == "run"] for j in range(i + 1, end + 1)]
    return all(r and all(shows_lines(p) for p in r) for r in runs) and not any(stdout_redirected(parts, j) for j in range(i, end + 1))


def shell_heredoc_prints(cmd):
    bodies = []
    for m in HEREDOC.finditer(cmd):
        start = cmd.rfind("\n", 0, m.start()) + 1
        line = cmd[start:m.start() + len(m.group(0).split("\n", 1)[0])]
        if not SHELL_HEREDOC.search(line):
            continue
        header = HEREDOC_MARK.sub(" ", line, count=1)
        parts = raw_segments(mask_single_quotes(header), seps=True)
        if any(any(os.path.basename(t) in SHELLS for t in toks) and pipeline_shows(parts, k)
               for k, (_, toks, _) in enumerate(parts)):
            bodies.append(m.group(3))
    return bodies


def prints_base64(cmd, depth=0):
    body, _ = split_heredocs(cmd)
    outer, _ = blank_substitutions(mask_single_quotes(body))
    parts = raw_segments(outer, seps=True)
    for i, (_, toks, after) in enumerate(parts):
        for kind, payload, _ in commands(toks):
            if kind == "run" and encodes_base64(payload):
                if pipeline_shows(parts, i):
                    return True
            if kind in ("shell", "eval") and depth < 3 and after != "|" and not stdout_redirected(parts, i) and prints_base64(payload, depth + 1):
                return True
    return depth < 3 and any(prints_base64(b, depth + 1) for b in shell_heredoc_prints(cmd))


def pr_create_parts(rest):
    given, bodies, files, flags, i = False, [], [], set(), 0
    while i < len(rest):
        a = rest[i]
        name, eq, value = a.partition("=") if a.startswith("--") else (a[:2], "", a[2:])
        kind = PR_FLAGS.get(name)
        if kind:
            if not (eq or value) and i + 1 < len(rest):
                i += 1
                value = rest[i]
            if kind == "title":
                given = True
            (bodies if kind == "body" else files if kind == "file" else []).append(value)
        else:
            flags.add(a)
        i += 1
    return given, bodies, files, flags


def pr_create_base(rest):
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("--base", "-B") and i + 1 < len(rest):
            return rest[i + 1]
        if a.startswith("--base="):
            return a.split("=", 1)[1]
        if a.startswith("-B") and len(a) > 2:
            return a[2:]
        i += 1
    return None


def default_branch_of(repo):
    ref = git(repo, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    if ref:
        return ref.split("/", 1)[1] if "/" in ref else ref
    for name in ("main", "master"):
        if git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{name}") or git(
                repo, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{name}"):
            return name
    return None


def check_stacked_pr(base, repo):
    if not base or not repo:
        return None
    if not repo_info(repo)[0]:
        return None
    mode = (cfg_get("mode", repo, "--local", "--no-includes") or "").strip().lower()
    if mode == "solo" or "verify" in cfg_both("selfMerge", repo, "--local", "--no-includes"):
        return None
    default = default_branch_of(repo)
    if default and base != default:
        return decide("deny", f"stacked-pr: base branch '{base}' is not the default branch '{default}'. "
                              "Human-merged PRs never stack on another PR's branch.")
    return None


def check_pr_body(rest, cwd, heredocs):
    title, bodies, files, flags = pr_create_parts(rest)
    if flags & {"--web", "-w", "--help", "-h"}:
        return None
    fill = bool(flags & {"--fill", "-f", "--fill-first", "--fill-verbose"})
    text, unseen = "\n".join(bodies), any("$" in v or "`" in v for v in bodies)
    for f in files:
        if f == "-" or f.startswith("/dev/"):
            unseen = True
            continue
        try:
            with open(os.path.join(cwd, os.path.expanduser(f))) as fh:
                text += "\n" + fh.read(1 << 20)
        except OSError:
            unseen = True
    if unseen:
        text += "\n" + heredocs
        if not heredocs.strip():
            return None
    missing = [m for ok, m in ((title or fill, "a title (--title)"), (text.strip(), "what changed"),
                               (PR_TESTED.search(text), "how it was tested"), (PR_OUTCOME.search(text), "the outcome it moves")) if not ok]
    if not missing:
        return None
    how = "" if bodies or files else "No --body or --body-file is given. "
    return decide("deny", PR_BODY_MSG.format(missing=", ".join(missing), how=how))


def pr_create_title(rest):
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("--title", "-t") and i + 1 < len(rest):
            return rest[i + 1]
        if a.startswith("--title="):
            return a.split("=", 1)[1]
        if a.startswith("-t") and len(a) > 2:
            return a[2:]
        i += 1
    return ""


def pr_create_repo_flag(toks):
    i = 1
    while i < len(toks):
        a = toks[i]
        if a in ("--repo", "-R") and i + 1 < len(toks):
            return toks[i + 1]
        if a.startswith("--repo="):
            return a.split("=", 1)[1]
        if a.startswith("-R") and len(a) > 2:
            return a[2:]
        i += 1
    return ""


def _repo_short_name(raw):
    cleaned = (raw or "").strip().rstrip("/")
    if not cleaned:
        return ""
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    cleaned = cleaned.rsplit("/", 1)[-1]
    cleaned = cleaned.rsplit(":", 1)[-1]
    return cleaned.strip().lower()


def resolve_pr_repo_name(toks, cwd):
    flagged = pr_create_repo_flag(toks)
    if flagged:
        return _repo_short_name(flagged)
    if cwd:
        remote = git(cwd, "remote", "get-url", "origin")
        if remote:
            return _repo_short_name(remote)
        common = repo_info(cwd)[2]
        if common:
            base = os.path.basename(common)
            return _repo_short_name(os.path.basename(os.path.dirname(common)) if base == ".git" else base)
    return ""


def pr_create_head(rest):
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("--head", "-H") and i + 1 < len(rest):
            return rest[i + 1]
        if a.startswith("--head="):
            return a.split("=", 1)[1]
        if a.startswith("-H") and len(a) > 2:
            return a[2:]
        i += 1
    return None


def pr_changed_files(cwd, base_ref, head_ref=None):
    if not cwd or not repo_info(cwd)[0]:
        return []
    base = base_ref or default_branch_of(cwd) or "main"
    explicit_candidates = []
    if isinstance(head_ref, str) and head_ref.strip():
        raw_head = head_ref.strip()
        branch = raw_head.split(":", 1)[1] if ":" in raw_head and not raw_head.startswith("refs/") else raw_head
        for cand in (raw_head, f"origin/{raw_head}", branch, f"origin/{branch}", f"refs/heads/{branch}"):
            if cand and cand not in explicit_candidates:
                explicit_candidates.append(cand)
    if explicit_candidates:
        resolved_any = False
        for h in explicit_candidates:
            for b in (f"origin/{base}", base):
                out = git(cwd, "diff", "--name-only", f"{b}...{h}")
                if out is not None:
                    resolved_any = True
                    files = [line.strip() for line in out.splitlines() if line.strip()]
                    if files:
                        return files
        if resolved_any:
            return []
    for b in (f"origin/{base}", base):
        out = git(cwd, "diff", "--name-only", f"{b}...HEAD")
        if out is not None:
            files = [line.strip() for line in out.splitlines() if line.strip()]
            if files:
                return files
    return []


def _is_tmp_media_path(path):
    expanded = os.path.expanduser(path)
    norm = os.path.normpath(expanded)
    real = os.path.realpath(norm)
    tmp_roots = ["/tmp", "/private/tmp"]
    env_tmp = os.environ.get("TMPDIR")
    if env_tmp:
        tmp_roots.extend([os.path.normpath(env_tmp), os.path.realpath(env_tmp)])
    for cand in (norm, real):
        for root in tmp_roots:
            r = root.rstrip("/")
            if cand == r or cand.startswith(r + "/"):
                return True
    return False


def _has_durable_media(body):
    for m in PROOF_MEDIA_RE.finditer(body or ""):
        raw = m.group(0).strip()
        target = raw
        if raw.startswith("!["):
            lp = raw.find("](")
            if lp != -1:
                target = raw[lp + 2:].rstrip(")")
        elif raw.startswith("<"):
            ms = re.search(r'src\s*=\s*(?:"([^"]+)"|\'([^\']+)\'|([^\s>]+))', raw, re.I)
            if not ms:
                continue
            target = ms.group(1) or ms.group(2) or ms.group(3) or ""
        target = target.strip().rstrip("`)]>,.")
        if not target:
            continue
        low = target.lower()
        if low.startswith(("http://", "https://")):
            url_path = urllib.parse.urlsplit(target).path
            if PROOF_GH_ATTACHMENT_URL_RE.match(target) or (
                re.match(r"^https?://[^/\s]+/\S+$", target, re.I) and PROOF_MEDIA_EXT_RE.search(url_path)
            ):
                return True
            continue
        if low.startswith("file://"):
            target = target[7:]
            if target.lower().startswith("localhost/"):
                target = target[9:]
        expanded = os.path.expanduser(target)
        if not os.path.isabs(expanded):
            continue
        if not PROOF_MEDIA_EXT_RE.search(expanded):
            continue
        if _is_tmp_media_path(expanded):
            continue
        return True
    return False


def _has_base_fail_proof(body):
    lines = []
    for line in (body or "").splitlines():
        if PROOF_BASE_NOT_RUN_RE.search(line):
            continue
        lines.append(PROOF_BASE_ZERO_FAIL_RE.sub("", line))
    cleaned = "\n".join(lines)
    return bool(PROOF_BASE_RE.search(cleaned))


def evaluate_proof_pilot(repo_name, title, body, changed_files, mode="enforce"):
    ui_touched = any(PROOF_UI_PATH_RE.search(p) and not PROOF_TEST_PATH_RE.search(p) for p in changed_files)
    docs_only = bool(changed_files) and all(PROOF_DOC_PATH_RE.search(p) for p in changed_files)
    m_exempt = PROOF_EXEMPT_RE.search(body or "")
    explicit_exempt = (m_exempt.group(1) or m_exempt.group(2)).lower() if m_exempt else None
    if docs_only:
        exempt_reason = "docs"
    elif explicit_exempt == "refactor" or PROOF_REFACTOR_TITLE_RE.match(title or "") or PROOF_REFACTOR_BODY_RE.search(body or ""):
        exempt_reason = "refactor"
    elif explicit_exempt == "docs" and not changed_files:
        exempt_reason = "docs"
    else:
        exempt_reason = None

    has_base_head_proof = bool(_has_base_fail_proof(body) and PROOF_HEAD_RE.search(body or ""))
    has_command = bool(PROOF_CMD_RE.search(body or ""))
    has_ui_media = _has_durable_media(body)
    if exempt_reason == "docs":
        missing = []
        status = "exempt"
    elif exempt_reason == "refactor":
        missing = []
        if ui_touched and not has_ui_media:
            missing.append("ui_media")
        status = "exempt" if not missing else ("blocked" if mode == "enforce" else "gap")
    else:
        missing = []
        if not has_base_head_proof:
            missing.append("base_head_proof")
        if not has_command:
            missing.append("command")
        if ui_touched and not has_ui_media:
            missing.append("ui_media")
        status = "pass" if not missing else ("blocked" if mode == "enforce" else "gap")
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "repo": repo_name,
        "mode": mode,
        "status": status,
        "exempt_reason": exempt_reason,
        "has_base_head_proof": has_base_head_proof,
        "has_command": has_command,
        "ui_touched": ui_touched,
        "has_ui_media": has_ui_media,
        "missing": missing,
        "changed_files_count": len(changed_files),
    }


def _append_proof_log(row, cwd):
    log_path = os.environ.get("GUARD_PROOF_PILOT_LOG") or os.path.join(
        os.path.expanduser("~"), ".claude", "agent-metrics", "history", "proof-pilot.jsonl"
    )
    common = repo_info(cwd)[2] if cwd else None
    if common and not os.environ.get("GUARD_PROOF_PILOT_LOG") and in_temp_dir(common) and not in_temp_dir(log_path):
        return
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:
        pass


def _write_proof_pilot_row(repo_name, title, body, cwd, base_ref, draft=False, head_ref=None):
    changed_files = pr_changed_files(cwd, base_ref, head_ref=head_ref)
    if not changed_files:
        return None
    if draft:
        row = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "repo": repo_name,
            "mode": "enforce" if PROOF_ENFORCE_PERSONAL else "report-only",
            "status": "draft-skip",
            "exempt_reason": None,
            "has_base_head_proof": False,
            "has_command": False,
            "ui_touched": any(PROOF_UI_PATH_RE.search(p) and not PROOF_TEST_PATH_RE.search(p) for p in changed_files),
            "has_ui_media": False,
            "missing": [],
            "changed_files_count": len(changed_files),
        }
        _append_proof_log(row, cwd)
        return None
    mode = "enforce" if PROOF_ENFORCE_PERSONAL else "report-only"
    row = evaluate_proof_pilot(repo_name, title, body, changed_files, mode=mode)
    _append_proof_log(row, cwd)
    if mode == "enforce" and row["status"] == "blocked":
        return decide("deny", PR_PROOF_MSG.format(missing=", ".join(row["missing"])))
    return None


def log_proof_pilot(toks, rest, cwd, heredocs, base_ref):
    if not PROOF_ENFORCE_PERSONAL and not PROOF_PILOT_REPOS:
        return None
    _, bodies, files, flags = pr_create_parts(rest)
    if flags & {"--web", "-w", "--help", "-h"}:
        return None
    repo_name = resolve_pr_repo_name(toks, cwd)
    if not PROOF_ENFORCE_PERSONAL and repo_name not in PROOF_PILOT_REPOS:
        return None
    draft = bool(flags & {"--draft", "-d"})
    head_ref = pr_create_head(rest)
    parts, unread = [], False
    for v in bodies:
        if re.fullmatch(r"\s*(?:\$\([\s\S]*\)|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?)\s*", v):
            unread = True
        else:
            parts.append(v)
    for f in files:
        if f == "-" or f.startswith("/dev/"):
            unread = True
            continue
        try:
            with open(os.path.join(cwd, os.path.expanduser(f))) as fh:
                parts.append(fh.read(1 << 20))
        except OSError:
            unread = True
    if heredocs.strip():
        parts.append(heredocs)
    elif unread and not any(p.strip() for p in parts):
        return None
    text = "\n".join(parts)
    if not text.strip():
        return None
    return _write_proof_pilot_row(repo_name, pr_create_title(rest), text, cwd, base_ref, draft=draft, head_ref=head_ref)


def log_proof_pilot_mcp(ti, cwd):
    if (not PROOF_ENFORCE_PERSONAL and not PROOF_PILOT_REPOS) or not isinstance(ti, dict):
        return None
    where = ti.get("cwd") or cwd
    flagged = ti.get("repo") or ti.get("repository") or ""
    repo_name = _repo_short_name(flagged) if flagged else resolve_pr_repo_name([], where)
    if not PROOF_ENFORCE_PERSONAL and repo_name not in PROOF_PILOT_REPOS:
        return None
    title = ti.get("title") if isinstance(ti.get("title"), str) else ""
    body = ti.get("body") if isinstance(ti.get("body"), str) else ""
    base_ref = ti.get("base") or ti.get("baseBranch") or None
    head_ref = ti.get("head") or ti.get("headBranch") or None
    draft = ti.get("draft") is True
    return _write_proof_pilot_row(repo_name, title, body, where, base_ref, draft=draft, head_ref=head_ref)


def check_pr_merge_mcp(ti, cwd):
    where = (ti.get("cwd") if isinstance(ti, dict) else None) or cwd
    flagged = (ti.get("repository") or ti.get("repo") or "") if isinstance(ti, dict) else ""
    in_repo, solo, _ = repo_state(where)
    if flagged and _repo_short_name(flagged) and _repo_short_name(flagged) != resolve_pr_repo_name([], where):
        return decide("ask", "merge-own: in a team repo a human merges the PR. Confirm with Fernando.")
    if in_repo and "verify" in cfg_both("selfMerge", where, "--local", "--no-includes"):
        return decide(
            "deny",
            "self-merge: this repo merges its own PRs only through "
            "bash ~/.claude/scripts/self-merge.sh, which runs the tests and verify on the "
            "rebased head and merges that PR head only.",
        )
    if not solo:
        return decide("ask", "merge-own: in a team repo a human merges the PR. Confirm with Fernando.")
    return None


PATH_VAR_REF = re.compile(r"\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)\})")
DEFAULT_HEAD_CMD = re.compile(
    r"^git(?:\s+-C\s+([^\s;|&`$()]+))?\s+(?:"
    r"symbolic-ref(?:\s+-(?:q|-[a-z-]+))*\s+refs/remotes/origin/HEAD"
    r"|rev-parse(?:\s+-(?:q|-[a-z-]+))*\s+origin/HEAD"
    r")(?:\s+2>/dev/null)?$"
)
DEFAULT_HEAD_SUB = re.compile(
    r"^\$\(\s*git(?:\s+-C\s+([^\s;|&`$()]+))?\s+(?:"
    r"symbolic-ref(?:\s+-(?:q|-[a-z-]+))*\s+refs/remotes/origin/HEAD"
    r"|rev-parse(?:\s+-(?:q|-[a-z-]+))*\s+origin/HEAD"
    r")(?:\s+2>/dev/null)?\s*\)$"
)
PENDING_SUB_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=\$$")
ORIGIN_STRIP_VAR = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?:#origin/|##\*/)\}$")


def expand_path_vars(value, env_vars):
    if "$" not in value or len(value) > 4096:
        return value
    home = os.path.expanduser("~")
    def repl(m):
        name = m.group(1) or m.group(2)
        if name == "HOME":
            return home
        return env_vars.get(name, m.group(0))
    return PATH_VAR_REF.sub(repl, value)


def track_path_vars(raw_toks, env_vars, default_ref_vars=None, cwd=None):
    if not raw_toks:
        return
    if raw_toks[0] == "unset":
        for name in raw_toks[1:]:
            if not name.startswith("-"):
                env_vars.pop(name, None)
                if default_ref_vars is not None:
                    default_ref_vars.pop(name, None)
        return
    is_export = raw_toks[0] == "export"
    items = raw_toks[1:] if is_export else raw_toks
    if not is_export and not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok, re.S) for tok in items):
        return
    for tok in items:
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", tok, re.S)
        if not m:
            continue
        name, val = m.group(1), m.group(2)
        if default_ref_vars is not None:
            sm = DEFAULT_HEAD_SUB.match(val.strip())
            if sm:
                target = sm.group(1)
                var_dir = os.path.normpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(expand_path_vars(target, env_vars)))) if target else (cwd or os.getcwd())
                default_ref_vars[name] = var_dir
                env_vars.pop(name, None)
                continue
            default_ref_vars.pop(name, None)
        expanded = expand_path_vars(val, env_vars)
        if "$" not in expanded and "`" not in expanded and len(expanded) <= 4096:
            env_vars[name] = expanded
        else:
            env_vars.pop(name, None)


def resolve_pr_base(base, env_vars, default_ref_vars, repo):
    if not base:
        return base
    m = ORIGIN_STRIP_VAR.match(base)
    if m:
        name = m.group(1)
        if name in default_ref_vars:
            return default_branch_of(default_ref_vars[name]) or base
        if name in env_vars:
            val = env_vars[name]
            return val.split("/", 1)[1] if val.startswith("origin/") else val
    return expand_path_vars(base, env_vars)


NODE_PKG_MUTATE = {
    "npm": frozenset({"ci", "clean-install", "ic", "install-clean", "install", "i", "add",
                      "uninstall", "un", "unlink", "remove", "rm", "r",
                      "update", "up", "upgrade", "prune", "dedupe", "ddp", "rebuild", "rb"}),
    "pnpm": frozenset({"install", "i", "add", "remove", "rm", "uninstall", "un",
                       "update", "up", "prune", "rebuild", "dedupe"}),
    "yarn": frozenset({"install", "add", "remove", "upgrade", "up"}),
    "bun": frozenset({"install", "i", "add", "a", "remove", "rm", "update"}),
}
NODE_PKG_DIR_FLAGS = {
    "npm": ("--prefix", "-C"),
    "pnpm": ("--dir", "-C"),
    "yarn": ("--cwd",),
    "bun": ("--cwd",),
}
NODE_PKG_SKIP_FLAGS = frozenset({"-g", "--global", "--dry-run", "--package-lock-only", "--lockfile-only",
                                 "--help", "-h", "--version", "-v"})
NODE_PKG_VALUE_FLAGS = frozenset({"--prefix", "-C", "--dir", "--cwd", "--loglevel", "--registry", "--cache",
                                  "--userconfig", "-w", "--workspace", "--filter", "-F", "--config", "--tag"})
SYMLINK_NM_MSG = ("symlink-node-modules: {nm} is a symlink to {target}. Running `{cmd}` follows the link and "
                  "mutates or empties the shared checkout's node_modules. Run `unlink {nm}` first, or re-run "
                  "`bash ~/.claude/scripts/worktree-bootstrap.sh` to install into this worktree.")


def node_pkg_mutate_dir(toks):
    if capped(toks) and "--" in toks:
        toks = toks[toks.index("--") + 1:]
    while toks and (os.path.basename(toks[0]) in RUNNERS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", toks[0])):
        runner = os.path.basename(toks[0])
        toks = toks[1:]
        while toks and toks[0].startswith("-") and runner in RUNNERS:
            toks = toks[2:] if toks[0] in RUNNERS[runner] else toks[1:]
        if runner in ("timeout", "gtimeout") and toks:
            toks = toks[1:]
        while runner == "env" and toks and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", toks[0]):
            toks = toks[1:]
    if not toks:
        return None, None
    head, args = os.path.basename(toks[0]), toks[1:]
    if head not in NODE_PKG_MUTATE:
        return None, None
    dir_flags = NODE_PKG_DIR_FLAGS[head]
    target_dir, sub, i = None, None, 0
    while i < len(args):
        a = args[i]
        if a in NODE_PKG_SKIP_FLAGS:
            return None, None
        matched_dir = False
        for df in dir_flags:
            if a == df and i + 1 < len(args):
                target_dir = args[i + 1]
                i += 2
                matched_dir = True
                break
            if a.startswith(df + "="):
                target_dir = a.split("=", 1)[1]
                i += 1
                matched_dir = True
                break
        if matched_dir:
            continue
        if a in NODE_PKG_VALUE_FLAGS and i + 1 < len(args):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        if sub is None:
            sub = a
        i += 1
    if head == "yarn":
        if sub == "global":
            return None, None
        if sub is None:
            sub = "install"
    if sub not in NODE_PKG_MUTATE[head]:
        return None, None
    return target_dir, f"{head} {sub}"


def record_unlinked_paths(toks, cwd, env_vars, unlinked):
    if not toks or os.path.basename(toks[0]) not in ("unlink", "rm"):
        return
    end_opts = False
    for a in toks[1:]:
        if not end_opts and a == "--":
            end_opts = True
            continue
        if not end_opts and a.startswith("-"):
            continue
        expanded = expand_path_vars(a, env_vars)
        if expanded.endswith(("/", "/.")):
            continue
        p = os.path.normpath(os.path.join(cwd, os.path.expanduser(expanded)))
        unlinked.add(p)


def check_symlink_node_modules(toks, cwd, env_vars, unlinked):
    target_dir, label = node_pkg_mutate_dir(toks)
    if not label:
        return None
    if target_dir:
        expanded = expand_path_vars(target_dir, env_vars)
        base = os.path.normpath(os.path.join(cwd, os.path.expanduser(expanded)))
    else:
        base = cwd
    nm = os.path.normpath(os.path.join(base, "node_modules"))
    if nm in unlinked:
        return None
    if os.path.islink(nm):
        try:
            target = os.readlink(nm)
        except OSError:
            target = "another directory"
        return decide("deny", SYMLINK_NM_MSG.format(nm=nm, target=target, cmd=label))
    return None


UV_WORK_DIR_FLAGS = ("--directory",)
UV_PROJECT_FLAG = "--project"
UV_GLOBAL_VALUE_FLAGS = frozenset({
    "--cache-dir", "--config-file", "--color", "--default-index", "--index",
    "--index-url", "--extra-index-url", "--find-links", "-f", "--keyring-provider",
    "--python-preference", "--python-fetch", "--allow-insecure-host",
})
UV_SYNC_SAFE_FLAGS = frozenset({
    "--all-packages", "--inexact", "--check", "--dry-run",
    "--help", "-h", "--version", "-V",
})
UV_WORKSPACE_SYNC_MSG = (
    "uv-workspace-sync: {base} is a uv virtual workspace root ([tool.uv.workspace]). "
    "Running `uv sync` without `--all-packages` uninstalls every workspace member from `.venv`. "
    "Use `uv sync --all-packages` (or `--package <name>` / `--inexact`)."
)


def parse_toml_sections_fallback(text):
    sections = {}
    cur = ""
    pending_key = None
    pending_val = []
    for raw in text.splitlines():
        line = re.sub(r"#.*$", "", raw).strip()
        if not line:
            continue
        if pending_key is not None:
            pending_val.append(line)
            joined = " ".join(pending_val)
            if joined.count("[") <= joined.count("]"):
                sections.setdefault(cur, {})[pending_key] = joined
                pending_key, pending_val = None, []
            continue
        sec = re.fullmatch(r"\[([^\[\]]+)\]", line)
        if sec:
            cur = sec.group(1).strip()
            sections.setdefault(cur, {})
            continue
        kv = re.match(r"([A-Za-z0-9_-]+)\s*=\s*(.+)", line)
        if kv:
            k, v = kv.group(1), kv.group(2).strip()
            if v.startswith("[") and v.count("[") > v.count("]"):
                pending_key, pending_val = k, [v]
            else:
                sections.setdefault(cur, {})[k] = v
    return sections


def nearest_pyproject_dir(start_dir):
    cur = os.path.normpath(start_dir)
    while True:
        if os.path.isfile(os.path.join(cur, "pyproject.toml")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def is_uv_virtual_workspace(base_dir):
    pyproject = os.path.join(base_dir, "pyproject.toml")
    if not os.path.isfile(pyproject):
        return False
    try:
        with open(pyproject, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return False
    if "[tool.uv.workspace]" not in text:
        return False
    try:
        import tomllib
        data = tomllib.loads(text)
    except Exception:
        sections = parse_toml_sections_fallback(text)
        ws_sec = sections.get("tool.uv.workspace")
        if not isinstance(ws_sec, dict):
            return False
        members_val = ws_sec.get("members", "")
        if not re.search(r"""["']""", members_val):
            return False
        uv_sec = sections.get("tool.uv", {})
        if re.fullmatch(r"false", uv_sec.get("package", "").strip()):
            return True
        proj_sec = sections.get("project")
        if not isinstance(proj_sec, dict):
            return True
        deps_val = proj_sec.get("dependencies", "")
        return not re.search(r"""["']""", deps_val)
    tool = data.get("tool")
    uv_cfg = tool.get("uv") if isinstance(tool, dict) else None
    ws = uv_cfg.get("workspace") if isinstance(uv_cfg, dict) else None
    if not isinstance(ws, dict) or not ws.get("members"):
        return False
    proj = data.get("project") if isinstance(data.get("project"), dict) else {}
    deps = proj.get("dependencies") if isinstance(proj.get("dependencies"), list) else []
    return uv_cfg.get("package") is False or not deps


def iter_scoped_segments(cmd):
    cmd = cmd.replace("\\\n", " ").replace("`", " ; ")
    lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        toks = list(lex)
    except ValueError:
        toks = re.findall(r"[;&|()]+|[^\s;&|()]+", cmd.replace("\n", " ; "))
    out, cur, pre_parens = [], [], []
    for t in toks + [None]:
        if t is None or (t and set(t) <= set(";&|()")):
            if cur:
                out.append(("".join(pre_parens), cur))
                cur, pre_parens = [], []
            if t:
                for ch in t:
                    if ch in "()":
                        pre_parens.append(ch)
        else:
            cur.append(t)
    return out


def strip_uv_prefixes(raw_toks):
    toks = list(raw_toks)
    inline_env = {}
    env_cwd = None
    clear_env = False
    wrapper_set = WRAPPERS | MORE_WRAPPERS | set(RUNNERS)
    while toks:
        if capped(toks) and "--" in toks:
            toks = toks[toks.index("--") + 1:]
            continue
        t0 = toks[0]
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", t0, re.S)
        if m:
            if m.group(1) in ("UV_PROJECT", "UV_WORKING_DIR"):
                inline_env[m.group(1)] = m.group(2)
            toks = toks[1:]
            continue
        head = os.path.basename(t0)
        if head not in wrapper_set:
            break
        toks = toks[1:]
        if head == "env":
            vopts = set(RUNNERS.get("env", ())) | set(VALUE_OPTS.get("env", ()))
            while toks and toks[0].startswith("-"):
                flag = toks[0]
                if flag == "--":
                    toks = toks[1:]
                    break
                if flag in ("-i", "--ignore-environment"):
                    clear_env = True
                    inline_env.clear()
                    toks = toks[1:]
                    continue
                if flag in ("-u", "--unset") and len(toks) > 1:
                    if toks[1] in ("UV_PROJECT", "UV_WORKING_DIR"):
                        inline_env[toks[1]] = None
                    toks = toks[2:]
                    continue
                if flag.startswith("--unset="):
                    uname = flag.split("=", 1)[1]
                    if uname in ("UV_PROJECT", "UV_WORKING_DIR"):
                        inline_env[uname] = None
                    toks = toks[1:]
                    continue
                if flag in ("-C", "--chdir") and len(toks) > 1:
                    env_cwd = toks[1]
                    toks = toks[2:]
                    continue
                if flag.startswith("--chdir="):
                    env_cwd = flag.split("=", 1)[1]
                    toks = toks[1:]
                    continue
                toks = toks[2:] if flag in vopts and len(toks) > 1 else toks[1:]
            continue
        vopts = set(RUNNERS.get(head, ())) | set(VALUE_OPTS.get(head, ()))
        while toks and toks[0].startswith("-"):
            if toks[0] == "--":
                toks = toks[1:]
                break
            toks = toks[2:] if toks[0] in vopts and len(toks) > 1 else toks[1:]
        if head in ("timeout", "gtimeout") and toks:
            toks = toks[1:]
    return toks, inline_env, env_cwd, clear_env


def extract_nested_shell_script(toks):
    if not toks:
        return None
    head = os.path.basename(toks[0])
    if head == "eval" and len(toks) > 1:
        return " ".join(toks[1:])
    if head in SHELLS:
        for i, t in enumerate(toks[1:], 1):
            if re.fullmatch(r"-[a-z]*c[a-z]*", t) and i + 1 < len(toks):
                return toks[i + 1]
    return None


def uv_sync_targets(toks):
    if not toks or os.path.basename(toks[0]) != "uv":
        return None, None, False
    args = toks[1:]
    work_dir, proj_dir, sub, i = None, None, None, 0
    while i < len(args):
        a = args[i]
        if (
            a in UV_SYNC_SAFE_FLAGS
            or a in ("--package", "--script")
            or a.startswith("--package=")
            or a.startswith("--script=")
        ):
            if sub == "sync" or a in ("--help", "-h", "--version", "-V"):
                return None, None, False
        matched_dir = False
        for df in UV_WORK_DIR_FLAGS:
            if a == df and i + 1 < len(args):
                work_dir = args[i + 1]
                i += 2
                matched_dir = True
                break
            if a.startswith(df + "="):
                work_dir = a.split("=", 1)[1]
                i += 1
                matched_dir = True
                break
        if matched_dir:
            continue
        if a == UV_PROJECT_FLAG and i + 1 < len(args):
            proj_dir = args[i + 1]
            i += 2
            continue
        if a.startswith(UV_PROJECT_FLAG + "="):
            proj_dir = a.split("=", 1)[1]
            i += 1
            continue
        if sub is None:
            if a in UV_GLOBAL_VALUE_FLAGS and i + 1 < len(args):
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            sub = a
            if sub != "sync":
                return None, None, False
            i += 1
            continue
        i += 1
    if sub != "sync":
        return None, None, False
    return work_dir, proj_dir, True


def check_uv_workspace_sync(toks, cwd, env_vars, inline_env=None, env_cwd=None, clear_env=False):
    work_dir, proj_dir, is_bare_sync = uv_sync_targets(toks)
    if not is_bare_sync:
        return None
    merged_env = {} if clear_env else dict(env_vars or {})
    if inline_env:
        for k, v in inline_env.items():
            if v is None:
                merged_env.pop(k, None)
            else:
                merged_env[k] = v
    eff_cwd = cwd
    if env_cwd:
        expanded = expand_path_vars(env_cwd, merged_env)
        eff_cwd = os.path.normpath(os.path.join(eff_cwd, os.path.expanduser(expanded)))
    eff_work = work_dir or merged_env.get("UV_WORKING_DIR")
    if eff_work:
        expanded = expand_path_vars(eff_work, merged_env)
        base = os.path.normpath(os.path.join(eff_cwd, os.path.expanduser(expanded)))
    else:
        base = os.path.normpath(eff_cwd)
    eff_proj = proj_dir or merged_env.get("UV_PROJECT")
    if eff_proj:
        expanded = expand_path_vars(eff_proj, merged_env)
        target = os.path.normpath(os.path.join(base, os.path.expanduser(expanded)))
        if os.path.isfile(target) or os.path.basename(target) == "pyproject.toml":
            target = os.path.dirname(target)
    else:
        target = base
    ws_dir = nearest_pyproject_dir(target)
    if ws_dir and is_uv_virtual_workspace(ws_dir):
        return decide("deny", UV_WORKSPACE_SYNC_MSG.format(base=ws_dir))
    return None


def check_uv_workspace_sync_cmd(cmd, cwd, init_env=None, depth=0):
    if depth > 3:
        return None
    cur_cwd = os.path.normpath(cwd or os.getcwd())
    cwd_stack = []
    env_vars = dict(init_env or {})
    body, _ = split_heredocs(cmd or "")
    for pre_parens, raw_toks in iter_scoped_segments(body):
        for ch in pre_parens:
            if ch == "(":
                cwd_stack.append((cur_cwd, dict(env_vars)))
            elif ch == ")" and cwd_stack:
                cur_cwd, env_vars = cwd_stack.pop()
        track_path_vars(raw_toks, env_vars, None, cur_cwd)
        stripped, inline_env, env_cwd, clear_env = strip_uv_prefixes(raw_toks)
        if stripped and stripped[0] in ("export", "unset"):
            track_path_vars(stripped, env_vars, None, cur_cwd)
            continue
        nested = extract_nested_shell_script(stripped)
        if nested is not None:
            sub_env = {} if clear_env else dict(env_vars)
            for k, v in inline_env.items():
                if v is None:
                    sub_env.pop(k, None)
                else:
                    sub_env[k] = v
            sub_cwd = cur_cwd
            if env_cwd:
                sub_cwd = os.path.normpath(os.path.join(sub_cwd, os.path.expanduser(expand_path_vars(env_cwd, sub_env))))
            nested_err = check_uv_workspace_sync_cmd(nested, sub_cwd, sub_env, depth + 1)
            if nested_err:
                return nested_err
            continue
        if stripped and stripped[0] == "cd" and len(stripped) > 1 and stripped[1] != "-":
            target = expand_path_vars(stripped[1], env_vars)
            cur_cwd = os.path.normpath(os.path.join(cur_cwd, os.path.expanduser(target)))
            continue
        r = check_uv_workspace_sync(stripped, cur_cwd, env_vars, inline_env, env_cwd, clear_env)
        if r:
            return r["hookSpecificOutput"]["permissionDecisionReason"]
    return None


CHROME_BIN_NAMES = frozenset({
    "google chrome",
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "chrome",
})
CHROME_HANG_FLAGS = ("--screenshot", "--virtual-time-budget", "--dump-dom")
CHROME_HANG_MSG = (
    "chrome-headless-screenshot: bare Chrome/Chromium with --screenshot, --virtual-time-budget or --dump-dom "
    "hangs indefinitely on SSE, WebSocket and rAF pages. Use a bounded CDP or Playwright screenshot script"
    " instead."
)


def check_chrome_headless_screenshot(toks, env_vars, body=""):
    if not toks:
        return None
    resolved = expand_path_vars(toks[0], env_vars)
    base = os.path.basename(resolved.rstrip("/")).lower()
    if base not in CHROME_BIN_NAMES:
        return None
    has_unexpanded = False
    for arg in toks[1:]:
        expanded = expand_path_vars(arg, env_vars)
        if any(expanded == flag or expanded.startswith(flag + "=") for flag in CHROME_HANG_FLAGS):
            return decide("deny", CHROME_HANG_MSG)
        if "$" in expanded:
            has_unexpanded = True
    if has_unexpanded and any(re.search(r"(?:^|[\s=\"'(])" + re.escape(flag) + r"(?:$|[\s=\"')])", body)
                              for flag in CHROME_HANG_FLAGS):
        return decide("deny", CHROME_HANG_MSG)
    return None


INTERNAL_TMP_MSG = (
    "internal-tmp: TMPDIR is redirected to {root} to protect the internal disk. "
    "Do not write scratch dirs or clones to /tmp or /private/tmp or reset TMPDIR there; "
    "use \"$TMPDIR\" (or `mktemp -d` without a /tmp template) instead."
)
INTERNAL_TMP_ROOTS = ("/tmp", "/private/tmp")
MKTEMP_VALUE_FLAGS = frozenset({"-p", "-t", "--tmpdir", "--suffix"})
GIT_CLONE_VALUE_FLAGS = frozenset({
    "-b", "--branch", "-o", "--origin", "--depth", "-c", "--config", "-j", "--jobs",
    "--reference", "--reference-if-able", "--separate-git-dir", "--template",
    "--upload-pack", "-u", "--filter", "--shallow-since", "--shallow-exclude", "--server-option",
})
GIT_WORKTREE_ADD_VALUE_FLAGS = frozenset({"-b", "-B", "--reason"})
RSYNC_VALUE_FLAGS = frozenset({
    "-e", "--rsh", "--exclude", "--include", "--exclude-from", "--include-from",
    "--files-from", "--filter", "-f", "--chmod", "--chown", "--compare-dest",
    "--copy-dest", "--link-dest", "--temp-dir", "-T", "--log-file", "--out-format",
    "--bwlimit", "--max-size", "--min-size", "--port", "--timeout", "--contimeout",
    "--address", "--password-file", "--suffix", "--backup-dir",
})
CP_VALUE_FLAGS = frozenset({"-t", "--target-directory", "-S", "--suffix"})


def is_internal_tmp_literal(path):
    norm = os.path.normpath(path)
    return norm in INTERNAL_TMP_ROOTS or any(norm.startswith(r + "/") for r in INTERNAL_TMP_ROOTS)


def external_tmp_root(env=None):
    env = os.environ if env is None else env
    if env.get("AGENT_TMP_INTERNAL"):
        return None
    custom_root = (env.get("AGENT_TMP_ROOT") or "").strip()
    custom_norm = os.path.normpath(custom_root) if custom_root and os.path.isabs(custom_root) else ""
    for key in ("TMPDIR", "CLAUDE_CODE_TMPDIR"):
        raw = (env.get(key) or "").strip()
        if not raw or not os.path.isabs(raw):
            continue
        norm = os.path.normpath(raw)
        if is_internal_tmp_literal(norm):
            continue
        if norm.startswith("/Volumes/"):
            return norm
        if custom_norm and not is_internal_tmp_literal(custom_norm) and (
                norm == custom_norm or norm.startswith(custom_norm + "/")):
            return norm
    return None


def is_internal_tmp_path(raw, cwd, env_vars, allow_remote=False):
    if not raw:
        return False
    expanded = expand_path_vars(raw, env_vars)
    if allow_remote and not expanded.startswith("/") and ":" in expanded.split("/", 1)[0]:
        return False
    if "$" in expanded or "`" in expanded:
        if expanded.startswith("/tmp/") or expanded.startswith("/private/tmp/"):
            return True
        if not expanded.startswith(("/", "~", "$", "`")) and is_internal_tmp_literal(cwd):
            return True
        return False
    resolved = os.path.normpath(os.path.join(cwd, os.path.expanduser(expanded)))
    return is_internal_tmp_literal(resolved)


def positional_args(args, value_flags):
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out.extend(args[i + 1:])
            break
        if a in value_flags:
            i += 2
            continue
        if a.startswith("--") and "=" in a:
            i += 1
            continue
        if a != "-" and a.startswith("-"):
            i += 1
            continue
        out.append(a)
        i += 1
    return out


ENV_VALUE_FLAGS = frozenset({"-C", "-u", "-S", "--chdir", "--unset", "--split-string"})


def check_internal_tmp_env(raw_toks, cwd, env_vars, env=None, depth=0):
    ext = external_tmp_root(env)
    if not ext or not raw_toks:
        return None
    is_export = raw_toks[0] == "export"
    is_env = os.path.basename(raw_toks[0]) == "env"
    items = raw_toks[1:] if (is_export or is_env) else raw_toks
    i = 0
    while i < len(items):
        tok = items[i]
        if is_env:
            if tok == "--":
                break
            if tok in ENV_VALUE_FLAGS:
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
        m = re.fullmatch(r"(TMPDIR|CLAUDE_CODE_TMPDIR)=(.*)", tok, re.S)
        if m:
            if is_internal_tmp_path(m.group(2), cwd, env_vars):
                return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
            i += 1
            continue
        if not is_export and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok, re.S):
            break
        i += 1
    if depth >= 3:
        return None
    toks = list(raw_toks)
    while toks and (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", toks[0]) or os.path.basename(toks[0]) in WRAPPERS):
        toks = toks[1:]
        while toks and toks[0].startswith("-") and len(toks) > 1:
            toks = toks[2:] if toks[0] in ("-u", "-n", "-g", "-I", "-L", "-P", "-C", "-S") else toks[1:]
    sub_script = None
    if toks and toks[0] == "eval":
        sub_script = " ".join(toks[1:])
    elif toks and os.path.basename(toks[0]) in SHELLS:
        for idx, t in enumerate(toks[1:], 1):
            if re.fullmatch(r"-[a-z]*c[a-z]*", t) and idx + 1 < len(toks):
                sub_script = toks[idx + 1]
                break
    if sub_script:
        sub_env = dict(env_vars)
        sub_cwd = cwd
        for sub_raw in raw_segments(sub_script):
            track_path_vars(sub_raw, sub_env, None, sub_cwd)
            r = check_internal_tmp_env(sub_raw, sub_cwd, sub_env, env, depth + 1)
            if r:
                return r
            if sub_raw and sub_raw[0] == "cd" and len(sub_raw) > 1 and sub_raw[1] != "-":
                target = expand_path_vars(sub_raw[1], sub_env)
                sub_cwd = os.path.normpath(os.path.join(sub_cwd, os.path.expanduser(target)))
    return None


def check_internal_tmp_cmd(toks, cwd, env_vars, env=None):
    ext = external_tmp_root(env)
    if not ext or not toks:
        return None
    base = os.path.basename(expand_path_vars(toks[0], env_vars).rstrip("/"))
    args = toks[1:]
    if base == "mktemp":
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--":
                for p in args[i + 1:]:
                    if is_internal_tmp_path(p, cwd, env_vars):
                        return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
                break
            if a in ("-p", "--tmpdir") and i + 1 < len(args):
                if is_internal_tmp_path(args[i + 1], cwd, env_vars):
                    return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
                i += 2
                continue
            if a.startswith("-p") and len(a) > 2:
                if is_internal_tmp_path(a[2:], cwd, env_vars):
                    return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
                i += 1
                continue
            if a.startswith("--tmpdir="):
                if is_internal_tmp_path(a.split("=", 1)[1], cwd, env_vars):
                    return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
                i += 1
                continue
            if a in MKTEMP_VALUE_FLAGS:
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            if is_internal_tmp_path(a, cwd, env_vars):
                return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
            i += 1
        return None
    if base == "mkdir":
        for p in positional_args(args, frozenset({"-m", "--mode"})):
            if is_internal_tmp_path(p, cwd, env_vars):
                return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
        return None
    if base == "rsync":
        pos = positional_args(args, RSYNC_VALUE_FLAGS)
        if len(pos) >= 2 and is_internal_tmp_path(pos[-1], cwd, env_vars, allow_remote=True):
            return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
        return None
    if base == "cp":
        recursive = False
        target_dir = None
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--":
                break
            if a in ("--recursive", "--archive"):
                recursive = True
            elif a in ("-t", "--target-directory") and i + 1 < len(args):
                target_dir = args[i + 1]
                i += 2
                continue
            elif a.startswith("--target-directory="):
                target_dir = a.split("=", 1)[1]
            elif a.startswith("-") and not a.startswith("--"):
                if any(c in "rRa" for c in a[1:]):
                    recursive = True
                if a.endswith("t") and i + 1 < len(args):
                    target_dir = args[i + 1]
                    i += 2
                    continue
                if a in CP_VALUE_FLAGS:
                    i += 2
                    continue
            i += 1
        if recursive:
            dest = target_dir
            if dest is None:
                pos = positional_args(args, CP_VALUE_FLAGS)
                dest = pos[-1] if len(pos) >= 2 else None
            if dest and is_internal_tmp_path(dest, cwd, env_vars):
                return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
        return None
    if base == "git":
        sub, rest, cdir = strip_git(toks)
        git_cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(expand_path_vars(cdir, env_vars)))) if cdir else cwd
        if sub == "clone":
            pos = positional_args(rest, GIT_CLONE_VALUE_FLAGS)
            if len(pos) >= 2:
                dest = pos[1]
            elif len(pos) == 1:
                dest = os.path.basename(pos[0].rstrip("/")).removesuffix(".git") or "repo"
            else:
                dest = None
            if dest and is_internal_tmp_path(dest, git_cwd, env_vars):
                return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
        elif sub == "worktree" and rest and rest[0] == "add":
            pos = positional_args(rest[1:], GIT_WORKTREE_ADD_VALUE_FLAGS)
            if pos and is_internal_tmp_path(pos[0], git_cwd, env_vars):
                return decide("deny", INTERNAL_TMP_MSG.format(root=ext))
    return None


def check_bash(cmd, cwd, transcript_path=None):
    cwd = cwd or os.getcwd()
    states = {}
    env_vars = {}
    default_ref_vars = {}
    unlinked_paths = set()
    pending_sub = None
    last_sub_var = None
    first_ask = None
    switched_branch = {}
    same_cmd_stash = {}

    def state(d):
        if d:
            d = expand_path_vars(d, env_vars)
            d = os.path.normpath(os.path.join(cwd, os.path.expanduser(d)))
        else:
            d = cwd
        if d not in states:
            states[d] = repo_state(d)
        return d, states[d]

    try:
        hit = changes_log_bash(cmd, cwd)
    except Exception:
        hit = False
    if hit:
        return decide("deny", CHANGES_LOG_MSG)
    try:
        approve_hit = pr_approve_bash(cmd, cwd)
    except Exception:
        approve_hit = False
    if approve_hit:
        return decide("deny", PR_APPROVE_MSG)
    body, heredocs = split_heredocs(cmd)
    if SECRET_REF.search(cmd) and secret_reach(body):
        return decide("deny", SECRET_MSG)
    try:
        printed = ("base64" in cmd or "openssl" in cmd) and prints_base64(cmd)
    except Exception:
        printed = False
    if printed:
        return decide("deny", ENCODED_MSG)
    if "uv" in body:
        uv_err = check_uv_workspace_sync_cmd(body, cwd)
        if uv_err:
            return decide("deny", uv_err)
    for before, raw_toks, after in raw_segments(body, seps=True):
        if before not in ("", "&&"):
            same_cmd_stash.clear()
        if last_sub_var is not None:
            if before == ")":
                default_ref_vars.pop(last_sub_var, None)
            last_sub_var = None
        if pending_sub is not None:
            if before == "(" and after in (")", ");", ")&&", ")||", ")\n"):
                dm = DEFAULT_HEAD_CMD.match(" ".join(raw_toks).strip())
                if dm:
                    target = dm.group(1)
                    var_dir = os.path.normpath(os.path.join(cwd, os.path.expanduser(expand_path_vars(target, env_vars)))) if target else cwd
                    default_ref_vars[pending_sub] = var_dir
                    env_vars.pop(pending_sub, None)
                    last_sub_var = pending_sub
            pending_sub = None
        sub_items = raw_toks[1:] if raw_toks[:1] == ["export"] else raw_toks
        pm = PENDING_SUB_ASSIGN.match(sub_items[-1]) if sub_items else None
        if pm and after == "(" and all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", t, re.S) for t in sub_items):
            pending_sub = pm.group(1)
            default_ref_vars.pop(pending_sub, None)
            env_vars.pop(pending_sub, None)
        track_path_vars(raw_toks, env_vars, default_ref_vars, cwd)
        r = check_internal_tmp_env(raw_toks, cwd, env_vars)
        if r:
            return r
        for toks in unwrap(raw_toks, 0):
            if toks[0] == "cd" and len(toks) > 1 and toks[1] != "-":
                target = expand_path_vars(toks[1], env_vars)
                cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(target)))
                continue
            r = check_internal_tmp_cmd(toks, cwd, env_vars)
            if r:
                return r
            record_unlinked_paths(toks, cwd, env_vars, unlinked_paths)
            r = check_symlink_node_modules(toks, cwd, env_vars, unlinked_paths)
            if r:
                return r
            r = check_chrome_headless_screenshot(toks, env_vars, body)
            if r:
                return r
            if not capped(toks) and os.path.isfile(CAPPED_RUN_PATH):
                heavy = heavy_run(toks)
                if heavy:
                    return decide("deny", UNBOUNDED_MSG.format(cmd=heavy))
            sub, rest, cdir = strip_git(toks)
            if sub in ("commit", "push", "merge", "rebase", "am") and "--no-verify" in rest:
                return decide("deny", "no-verify: never skip hooks. Fix what the hook reports.")
            if sub == "commit" and any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", a) for a in rest):
                return decide("deny", "no-verify: git commit -n skips hooks. Fix what the hook reports.")
            if sub in PAUSED_GIT_WRITES or sub in ("branch", "worktree"):
                r = check_overnight(state(cdir)[0], sub, rest)
                if r:
                    return r
            if sub in ("add", "stage"):
                found, dynamic = staged_secrets(state(cdir)[0], rest, "`" in body and add_has_backtick(body))
                if found:
                    return decide("deny", (STAGE_DYNAMIC_MSG if dynamic else STAGE_MSG).format(files=", ".join(found)))
            if sub == "push":
                force = any(a in ("-f", "--force") or a.startswith("--force-with-lease") or a.startswith("+")
                            for a in rest)
                targets = [a.split(":")[-1].lstrip("+").removeprefix("refs/heads/") for a in rest if not a.startswith("-")][1:]
                to_main = any(t in MAIN for t in targets)
                if force and to_main:
                    return decide("deny", "force-push: never force push to main or master.")
                if force and not ("--force-if-includes" in rest and any(a.startswith("--force-with-lease") for a in rest)):
                    return decide("deny", "force-push: use git push --force-with-lease --force-if-includes on your own "
                                          "session branch. Plain --force or --force-with-lease alone can destroy a teammate's commit.")
                if to_main and not state(cdir)[1][1]:
                    return decide("deny", "push-main: this repo is team mode. Push your branch and open a PR.")
                d_push, (_, solo_push, _) = state(cdir)
                if solo_push and (to_main or (not targets and solo_current_branch(d_push, switched_branch) in MAIN)):
                    r = check_solo_risky_push(d_push, rest, switched_branch)
                    if r:
                        return r
            if sub == "merge":
                d, (in_repo, solo, _) = state(cdir)
                if in_repo and solo:
                    r = check_solo_risky_merge(d, rest, switched_branch)
                    if r:
                        return r
                    r = check_solo_merge_verify_step(d, transcript_path, switched_branch)
                    if r:
                        return r
            if sub in ("switch", "checkout"):
                d, (_, solo, shared) = state(cdir)
                discards = sub == "checkout" and checkout_discards_worktree(rest)
                if not discards:
                    sw_target = switch_target_branch(sub, rest)
                    if sw_target == "-":
                        sw_target = (git(d, "rev-parse", "--abbrev-ref", "@{-1}") or "").strip() or sw_target
                    if sw_target:
                        switched_branch[d] = sw_target
                if shared and not solo and not is_scratch_path(d):
                    pre_dash = rest[:rest.index("--")] if "--" in rest else rest
                    pos = [a for a in rest if not a.startswith("-")]
                    changes_branch = (sub == "switch" or any(a in ("-b", "-B", "--orphan", "--detach") for a in pre_dash)
                                      or ("--" not in rest and len(pos) == 1 and (pos[0] == "-" or is_branch(d, pos[0])
                                                                                  or is_commit_not_path(d, pos[0]))))
                    if changes_branch:
                        return decide("deny", "branch-in-shared: never switch branches in the shared checkout. "
                                              "Other sessions work here. Use your worktree.")
                if discards:
                    first_ask = first_ask or decide("ask", "destructive: git checkout -- discards uncommitted working-tree changes. Confirm with Fernando.")
            if sub == "restore" and restore_discards_worktree(rest):
                first_ask = first_ask or decide("ask", "destructive: git restore discards uncommitted working-tree changes. Confirm with Fernando.")
            if sub == "stash":
                d_st, (in_repo_st, _, shared_st) = state(cdir)
                stash_op = stash_destructive_op(rest)
                if stash_op == "git stash clear":
                    same_cmd_stash.clear()
                    first_ask = first_ask or decide("ask", f"destructive: {stash_op} permanently deletes stashed work. Confirm with Fernando.")
                elif stash_op == "git stash drop":
                    if not is_safe_session_stash_drop(d_st, rest, env_vars, in_repo_st, shared_st, same_cmd_stash, transcript_path):
                        first_ask = first_ask or decide("ask", f"destructive: {stash_op} permanently deletes stashed work. Confirm with Fernando.")
                elif rest and rest[0] == "pop":
                    _, _, common_st, _ = repo_info(d_st)
                    if common_st:
                        stack = same_cmd_stash.get(os.path.realpath(common_st))
                        if stack:
                            stack.pop()
                elif stash_creates_entry(rest):
                    inc_u = stash_same_cmd_push_unconditional(rest)
                    if inc_u is not None:
                        _, _, common_st, _ = repo_info(d_st)
                        if common_st:
                            same_cmd_stash.setdefault(os.path.realpath(common_st), []).append(inc_u)
            if sub == "reset" and "--hard" in rest:
                first_ask = first_ask or decide("ask", "destructive: git reset --hard drops uncommitted work. Confirm with Fernando.")
            if sub == "clean" and any(re.match(r"^-[a-zA-Z]*f", a) or a == "--force" for a in rest):
                first_ask = first_ask or decide("ask", "destructive: git clean -f deletes untracked files. Confirm with Fernando.")
            if toks and os.path.basename(toks[0]) == "rm" and {"r", "f"} <= rm_flags(toks[1:]):
                paths = [a for a in toks[1:] if not a.startswith("-")]
                if any(p.rstrip("/*") in ("", "~", "$HOME", "${HOME}", HOME, ".", "..") for p in paths):
                    first_ask = first_ask or decide("ask", "destructive: rm -rf on a root, home or whole-directory path. Confirm with Fernando.")
            op = production_op(toks, heredocs)
            if op:
                first_ask = first_ask or decide("ask", f"production-confirm: {op} touches production. Confirm with Fernando.")
            if toks and toks[0] == "gh" and "create" in toks and gh_words(toks)[:2] == ["pr", "create"]:
                rest_pr = toks[toks.index("create") + 1:]
                base_ref = None
                try:
                    base_ref = resolve_pr_base(pr_create_base(rest_pr), env_vars, default_ref_vars, cwd)
                    r = check_stacked_pr(base_ref, cwd) or check_pr_body(rest_pr, cwd, heredocs)
                except Exception:
                    r = None
                if r:
                    return r
                r = log_proof_pilot(toks, rest_pr, cwd, heredocs, base_ref)
                if r:
                    return r
            if sub == "config":
                key = config_write_key(rest)
                if key and SELF_MERGE_KEYS.fullmatch(key):
                    return decide("deny", SELF_MERGE_CONFIG)
            gw = gh_words(toks) if toks and os.path.basename(toks[0]) == "gh" else []
            if gw[:2] == ["pr", "merge"] or (gw[:1] == ["api"] and any(
                    re.search(r"pulls/[^/\s]+/merge\b|/merges\b|mergePullRequest|enqueuePullRequest", a) for a in toks)):
                d, (in_repo, solo, _) = state(None)
                if in_repo and "verify" in cfg_both("selfMerge", d, "--local", "--no-includes"):
                    return decide("deny", "self-merge: this repo merges its own PRs only through "
                                          "bash ~/.claude/scripts/self-merge.sh, which runs the tests and verify on the "
                                          "rebased head and merges that PR head only.")
                if not solo:
                    first_ask = first_ask or decide("ask", "merge-own: in a team repo a human merges the PR. Confirm with Fernando.")
    if first_ask:
        return first_ask
    try:
        asks = "sudo" in cmd and runs_sudo(cmd)
    except Exception:
        asks = False
    if asks:
        return decide("ask", SUDO_MSG)
    try:
        bad = empty_var_path(cmd)
    except Exception:
        bad = None
    if bad:
        return decide("ask", f"empty-var-path: {bad} becomes / or a folder at / when the variable is empty. Guard it "
                             "with ${VAR:?} or set it to a path earlier in this command. Confirm with Fernando.")
    return None


SOLO_RISKY_PATH = re.compile(
    r"(?:^|/)migrations?/|\.sql$"
    r"|(?:^|/)deploy/|(?:^|/)(?:Dockerfile(?:\.[^/]+)?|docker-compose[^/]*|fly\.toml|wrangler\.toml|vercel\.json)$"
    r"|\.plist(?:\.tmpl)?$|^\.github/workflows/"
    r"|(?:^|/)REVIEW\.md$|(?:^|/)scripts/(?:release|publish)[^/]*$"
    r"|(?:^|/)(?:\.env(?:\.[^/]+)?|[^/]*\.env|secrets\.env|[^/]*\.secret(?:\.[^/]+)?)$|\.(?:pem|key|p12)$"
    r"|(?:^|/)prod(?:uction)?(?:[-_.][^/]*)?\.(?:db|sqlite|sqlite3|jsonl|csv)$",
    re.I,
)
READONLY_SUBAGENTS = {"reviewer", "reader", "runner", "explore", "plan", "statusline-setup",
                      "claude-code-guide"}
PARALLEL_BUILDER_RE = re.compile(
    r"\b(?:variant tournament|competing builder|parallel builder|builder\s+[a-c]\b|unit-[a-c]\b)\b",
    re.I,
)
MERGE_VALUE_FLAGS = {"-m", "-F", "-s", "-X", "-S", "--message", "--file", "--strategy", "--strategy-option",
                     "--cleanup", "--into-name", "--gpg-sign", "--log"}
SWITCH_VALUE_FLAGS = {"-c", "-C", "-b", "-B", "--orphan", "--track", "--conflict"}


def risky_path_in(paths):
    for p in paths:
        if p and SOLO_RISKY_PATH.search(p):
            return p
    return None


def solo_current_branch(repo, switched_branch=None):
    if switched_branch and repo in switched_branch:
        return switched_branch[repo]
    return (git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()


def switch_target_branch(sub, rest):
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--":
            break
        if a in ("-c", "-C", "-b", "-B", "--orphan") and i + 1 < len(rest):
            return rest[i + 1]
        if a in SWITCH_VALUE_FLAGS:
            i += 2
            continue
        if a != "-" and a.startswith("-"):
            i += 1
            continue
        return a
    return None


def merge_targets(rest):
    out = []
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--":
            out.extend(rest[i + 1:])
            break
        if a in MERGE_VALUE_FLAGS:
            i += 2
            continue
        if a != "-" and a.startswith("-"):
            i += 1
            continue
        out.append(a)
        i += 1
    return out


def check_solo_risky_merge(repo, rest, switched_branch=None):
    cur = solo_current_branch(repo, switched_branch)
    if cur not in MAIN:
        return None
    targets = merge_targets(rest)
    if not targets:
        return None
    base_ref = cur if (switched_branch and repo in switched_branch) else "HEAD"
    for target in targets:
        diff_out = git(repo, "diff", "--name-only", f"{base_ref}...{target}") or ""
        hit = risky_path_in(diff_out.splitlines())
        if hit:
            return decide("deny", f"solo-risky-merge: {hit} changes migrations, deploy config, secrets or production data. "
                                  "Open a PR for Fernando even in solo mode.")
    return None


def check_solo_risky_push(repo, rest, switched_branch=None):
    pos = [a for a in rest if not a.startswith("-")]
    refspecs = pos[1:] if len(pos) > 1 else []
    cur = solo_current_branch(repo, switched_branch)
    if not refspecs and cur in MAIN:
        refspecs = [cur]
    for spec in refspecs:
        if ":" in spec:
            src, dst = spec.split(":", 1)
            src = src.lstrip("+")
            dst = dst.removeprefix("refs/heads/")
        else:
            src = spec.lstrip("+")
            dst = src.removeprefix("refs/heads/")
        if dst not in MAIN:
            continue
        head_ref = src or (cur if (switched_branch and repo in switched_branch) else "HEAD")
        if git(repo, "rev-parse", "--verify", "--quiet", f"origin/{dst}"):
            base = f"origin/{dst}"
        elif head_ref != dst and git(repo, "rev-parse", "--verify", "--quiet", dst):
            base = dst
        elif git(repo, "rev-parse", "--verify", "--quiet", "HEAD~1"):
            base = "HEAD~1"
        else:
            base = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
        diff_out = git(repo, "diff", "--name-only", f"{base}...{head_ref}") or ""
        hit = risky_path_in(diff_out.splitlines())
        if hit:
            return decide("deny", f"solo-risky-merge: {hit} changes migrations, deploy config, secrets or production data. "
                                  "Open a PR for Fernando even in solo mode.")
    return None


def repo_verify_cmd(repo):
    cfg = (cfg_get("verifyCmd", repo) or "").strip()
    if cfg:
        return cfg
    if glob.glob(os.path.join(repo, ".claude", "skills", "verify-*", "SKILL.md")):
        return "scripts/verify"
    return None


def unquote_json_str(val):
    if isinstance(val, str) and len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        try:
            decoded = json.loads(val)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    return val if isinstance(val, str) else ""


def transcript_bash_commands(tp):
    cmds = []
    with open(tp, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else ev
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    name = str(block.get("name") or "").lower()
                    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                    if name in ("bash", "run_command"):
                        c = unquote_json_str(inp.get("command") or inp.get("CommandLine") or "")
                        if c:
                            cmds.append(c)
            tcs = ev.get("tool_calls") if isinstance(ev.get("tool_calls"), list) else []
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                if str(tc.get("name") or "").lower() in ("bash", "run_command"):
                    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    c = unquote_json_str(args.get("CommandLine") or args.get("command") or "")
                    if c:
                        cmds.append(c)
            tc = ev.get("toolCall") if isinstance(ev.get("toolCall"), dict) else None
            if tc and str(tc.get("name") or "").lower() in ("bash", "run_command"):
                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                c = unquote_json_str(args.get("command") or args.get("CommandLine") or "")
                if c:
                    cmds.append(c)
            if ev.get("type") == "tool.execution_start" and isinstance(ev.get("data"), dict):
                data = ev["data"]
                if str(data.get("toolName") or "").lower() in ("bash", "run_command"):
                    args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
                    c = unquote_json_str(args.get("command") or args.get("CommandLine") or "")
                    if c:
                        cmds.append(c)
    return cmds


def transcript_ran_verify(tp, cmd_needle):
    if not tp or not os.path.isfile(tp):
        return True
    try:
        cmds = transcript_bash_commands(tp)
    except OSError:
        return True
    return any(cmd_needle in c for c in cmds)


def check_solo_merge_verify_step(d, tp, switched_branch=None):
    if not tp or not os.path.isfile(tp):
        return None
    if solo_current_branch(d, switched_branch) not in MAIN:
        return None
    top = git(d, "rev-parse", "--show-toplevel") or d
    need = repo_verify_cmd(top)
    if need and not transcript_ran_verify(tp, need):
        return decide("deny", f"solo-merge-verify: this solo repo has a verify skill ({need}). "
                              "Run verify on the rebased branch before merging into main.")
    return None


def agent_entries(ti):
    return ti["subagents"] if isinstance(ti.get("subagents"), list) else [ti]


def check_parallel_isolation(p):
    tool, ti = p.get("tool_name", ""), p.get("tool_input") or {}
    if tool not in OFFLOAD_AGENT_TOOLS and tool != "mcp__t3-code__delegate_task":
        return None
    return next((r for r in map(unisolated_builder, agent_entries(ti)) if r), None)


def unisolated_builder(ti):
    sub_type = str(ti.get("subagent_type") or ti.get("TypeName") or "").strip().lower()
    if sub_type in READONLY_SUBAGENTS:
        return None
    iso = str(ti.get("isolation") or ti.get("Workspace") or "").strip().lower()
    if iso in ("worktree", "remote", "branch", "share"):
        return None
    blob = "\n".join(str(ti.get(k) or "") for k in ("description", "prompt", "task", "Prompt", "Role"))
    if "worktree-child" in blob or "CHILD " in blob:
        return None
    if PARALLEL_BUILDER_RE.search(blob):
        return decide("deny", "parallel-isolation: parallel or tournament builders must set isolation='worktree' "
                              "(or use a worktree-child.sh --variant checkout in a Home Repo) so writers do not collide.")
    return None


def task_complete_marker(sid):
    base = os.environ.get("GUARD_TRIAGE_DIR") or os.path.join(HOME, ".local", "state", "agent-triage")
    return os.path.join(base, "claude-triage-" + re.sub(r"[^\w.-]", "_", str(sid))[:80])


SUBAGENT_WAIT_MS = 270000
WAIT_SHAPED = re.compile(r"(^|[;&|(!\n]\s*)(until|while|wait)\b|\bsleep\s+[\d$\"'.]|"
                         r"\btail\b[^;&|\n]*\s(-[a-zA-Z]*[fF]\b|--follow\b)", re.M)
SUBAGENT_WAIT_MSG = ("subagent-wait: a sub-agent's prompt cache lives 5 minutes. A foreground wait of more "
                     "than 270 s lets it expire, and the next request writes your whole context again (12x the "
                     "price of reading it). Start the long command with run_in_background: true, then wait in "
                     "polls of at most 270 s each (timeout: 270000), e.g. "
                     "for i in $(seq 26); do grep -qs DONE build.log && break; sleep 10; done")


SUBAGENT_WAIT_MSG_COPILOT = ("subagent-wait: a sub-agent's prompt cache lives 5 minutes. A foreground wait of more "
                             "than 270 s lets it expire, and the next request writes your whole context again. Start "
                             "the long command with mode: \"async\", then wait with read_bash delays of at most 270 s, "
                             "or poll with initial_wait of at most 270, e.g. "
                             "for i in $(seq 26); do grep -qs DONE build.log && break; sleep 10; done")


def check_subagent_wait(p, copilot=False):
    ti = p.get("tool_input") or {}
    background = ti.get("mode") == "async" if copilot else ti.get("run_in_background")
    if not p.get("agent_id") or background or not WAIT_SHAPED.search(str(ti.get("command", ""))):
        return None
    try:
        timeout = float(ti.get("initial_wait") or 0) * 1000 if copilot else int(ti.get("timeout") or 0)
    except (TypeError, ValueError):
        return None
    if timeout <= SUBAGENT_WAIT_MS:
        return None
    return decide("deny", SUBAGENT_WAIT_MSG_COPILOT if copilot else SUBAGENT_WAIT_MSG)


TASK_COMPLETE_MIN = 250
TASK_COMPLETE_TAIL = 1 << 20
TASK_COMPLETE_WAIT = float(os.environ.get("GUARD_TASK_COMPLETE_WAIT") or 3)
TASK_COMPLETE_POINTER = re.compile(
    r"\b(shown|listed|explained|detailed|written|drafted|see|in the (table|list)|reasons? are)\b[^.\n]{0,40}"
    r"\b(above|below)\b"
    r"|\babove this line\b"
    r"|\bin my (last|previous|earlier) (message|reply|response)\b"
    r"|\bmy (reply|answer|message|response|drafts?) (above|below)\b"
    r"|\b(drafts?|answers?|table|list|steps|commands?|links?) ((is|are) )?(above|below)\b",
    re.I)
TASK_COMPLETE_MSG = ("task-complete: no reply text reached the user's screen before this call, so the user saw none "
                     "of it, and this summary is short or points at text above. Retry task_complete with every "
                     "deliverable the user asked for (answers, drafts, links, commands, tables) in full in summary. "
                     "The user sees the summary. Do not point at text above or at an earlier message.")


def copilot_tail(path):
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - TASK_COMPLETE_TAIL))
        lines = f.read().splitlines()
    whole = size <= TASK_COMPLETE_TAIL
    events = []
    for line in lines if whole else lines[1:]:
        if b'"assistant.message"' not in line and b'"user.message"' not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        data = e.get("data") if isinstance(e, dict) else None
        if isinstance(data, dict) and not e.get("agentId") and not data.get("parentToolCallId"):
            events.append((e.get("type"), e.get("id"), data))
    return events, whole


def tool_args(v):
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return v if isinstance(v, dict) else {}


def completion_at(events, call_id, summary):
    for i in range(len(events) - 1, -1, -1):
        kind, _, data = events[i]
        if kind != "assistant.message":
            continue
        calls = [r for r in data.get("toolRequests") or () if isinstance(r, dict) and r.get("name") == "task_complete"]
        if any((r.get("toolCallId") == call_id) if call_id else
               (tool_args(r.get("arguments")).get("summary") == summary) for r in calls):
            return i, len(calls)
    return None, 0


def has_narration(data):
    blocks = data.get("reasoningBlocks")
    blocks = blocks.get("blocks") if isinstance(blocks, dict) else blocks
    for b in blocks if isinstance(blocks, list) else ():
        if not isinstance(b, dict):
            continue
        if "narration" in (str(b.get("kind") or ""), str(b.get("type") or "")):
            return True
        sig = str(b.get("signature") or "")[:64]
        try:
            if b"narration" in base64.b64decode(sig + "=" * (-len(sig) % 4)):
                return True
        except ValueError:
            continue
    return False


def visible(data):
    return isinstance(data.get("content"), str) and bool(data["content"].strip())


def check_task_complete(p):
    sid, path = p.get("session_id"), p.get("transcript_path")
    if p.get("agent_id") or not sid or not path:
        return None
    summary = tool_args(p.get("tool_input")).get("summary")
    summary = summary if isinstance(summary, str) else ""
    call_id = p.get("tool_use_id") or p.get("toolCallId")
    deadline = time.monotonic() + TASK_COMPLETE_WAIT
    while True:
        try:
            events, whole = copilot_tail(path)
        except OSError:
            return None
        at, count = completion_at(events, call_id, summary)
        if at is not None or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    if at is None or count > 1 or visible(events[at][2]):
        return None
    start = next((i for i in range(at - 1, -1, -1) if events[i][0] == "user.message"
                  and not events[i][2].get("isAutopilotContinuation")), None)
    lo = 0 if start is None else start + 1
    shown = (start is None and not whole) or any(kind == "assistant.message" and visible(data)
                                                 for kind, _, data in events[lo:at])
    short = len(summary.strip()) < TASK_COMPLETE_MIN
    pointer = bool(TASK_COMPLETE_POINTER.search(summary))
    narrated = has_narration(events[at][2])
    if not ((narrated and (short or pointer)) or (pointer and not shown)):
        return None
    key = events[at][2].get("interactionId") or (events[start][1] if start is not None else None)
    if not key:
        return None
    marker = task_complete_marker(sid) + ".task-complete-" + re.sub(r"[^\w.-]", "_", str(key))[:80]
    try:
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return None
    return decide("deny", TASK_COMPLETE_MSG)


try:
    FRESH_SESSION_TOKENS = int(os.environ.get("GUARD_FRESH_SESSION_TOKENS") or 150000)
except ValueError:
    FRESH_SESSION_TOKENS = 150000
WORKTREE_NEXT = re.compile(r"(^|[;&|(\n])\s*(\w+=\S*\s+)*(env\s+)?((ba|z)?sh\s+(-\w+\s+)*)?(\S*/)?worktree-next\.sh\b",
                           re.M)
FRESH_SESSION_MSG = ("fresh-session: this session holds {k}k tokens of context, and every request re-reads all of "
                     "it. Do not start the next task here. Finish this task at its End line, then tell Fernando "
                     "that the next task starts in a new session, where worktree-setup.sh runs again. To keep it in "
                     "this session anyway, Fernando runs the command with the ! prefix.")


def check_fresh_session(p):
    if p.get("agent_id") or not p.get("transcript_path"):
        return None
    if not WORKTREE_NEXT.search(str((p.get("tool_input") or {}).get("command", ""))):
        return None
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    from fresh_session import context_tokens
    ctx = context_tokens(p["transcript_path"])
    return decide("deny", FRESH_SESSION_MSG.format(k=ctx // 1000)) if ctx and ctx > FRESH_SESSION_TOKENS else None


DEFAULT_MAX_COMPACTIONS = 4
DEFAULT_MAX_SUBAGENTS = 30
RUNAWAY_SUBAGENT_CLAUDE = frozenset(("Agent", "Task"))
RUNAWAY_SESSION_MSG = ("runaway-session: this session reached {what}. Long or looping sessions re-read full "
                       "context and burn credits fast. Start a fresh session instead of continuing here, or "
                       "confirm to continue until the next checkpoint.")


def _runaway_limit(name, default):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def runaway_state_path(sid, transcript_path=None):
    base = os.environ.get("GUARD_RUNAWAY_DIR") or os.path.join(os.path.expanduser("~"), ".local", "state", "agent-runaway")
    if sid:
        key = re.sub(r"[^\w.-]", "_", str(sid))[:80]
    else:
        import hashlib
        key = "tr-" + hashlib.sha256(os.path.realpath(transcript_path).encode("utf-8", "replace")).hexdigest()[:24]
    return os.path.join(base, "runaway-" + key + ".json")


def _count_runaway_line(raw):
    has_compact = b"session.compaction_complete" in raw or b"compact_boundary" in raw
    has_cp_sub = b"assistant.message" in raw and b"toolRequests" in raw and b'"task"' in raw
    has_cc_sub = b'"tool_use"' in raw and (b'"Agent"' in raw or b'"Task"' in raw)
    if not (has_compact or has_cp_sub or has_cc_sub):
        return 0, 0
    try:
        d = json.loads(raw)
    except ValueError:
        return 0, 0
    if not isinstance(d, dict):
        return 0, 0
    kind = d.get("type")
    if kind == "session.compaction_complete":
        data_obj = d.get("data")
        if (isinstance(data_obj, dict) and not d.get("agentId")
                and not data_obj.get("parentToolCallId") and data_obj.get("success") is True):
            return 1, 0
        return 0, 0
    if kind == "system":
        return (1, 0) if d.get("subtype") == "compact_boundary" and not d.get("isSidechain") else (0, 0)
    if kind == "assistant.message":
        data_obj = d.get("data")
        if isinstance(data_obj, dict) and not d.get("agentId") and not data_obj.get("parentToolCallId"):
            reqs = data_obj.get("toolRequests")
            if isinstance(reqs, list):
                n = sum(1 for req in reqs if isinstance(req, dict) and req.get("name") == "task")
                return 0, n
        return 0, 0
    if kind == "assistant":
        if not d.get("isSidechain"):
            msg = d.get("message")
            blocks = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(blocks, list):
                n = sum(1 for block in blocks
                        if isinstance(block, dict) and block.get("type") == "tool_use"
                        and block.get("name") in RUNAWAY_SUBAGENT_CLAUDE)
                return 0, n
    return 0, 0


def _scan_runaway_from(f, offset):
    compactions = 0
    subagents = 0
    f.seek(offset)
    pos = offset
    while True:
        line = f.readline()
        if not line:
            break
        if line.endswith(b"\n"):
            pos += len(line)
            c, s = _count_runaway_line(line)
            compactions += c
            subagents += s
        elif line.strip():
            try:
                json.loads(line)
            except ValueError:
                break
            pos += len(line)
            c, s = _count_runaway_line(line)
            compactions += c
            subagents += s
        else:
            pos += len(line)
    return compactions, subagents, pos


def _load_runaway_state(state_path, real_tp, st):
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    offset = state.get("offset")
    if (state.get("path") != real_tp or state.get("ino") != st.st_ino
            or type(offset) is not int or not (0 <= offset <= st.st_size)):
        return None
    try:
        compactions = int(state.get("compactions") or 0)
        subagents = int(state.get("subagents") or 0)
        asked_c = int(state.get("asked_compaction_at") or 0)
        asked_s = int(state.get("asked_subagent_at") or 0)
    except (TypeError, ValueError):
        return None
    return offset, compactions, subagents, asked_c, asked_s


def _runaway_update_locked(tp, real_tp, state_path, max_c, max_s):
    try:
        st = os.stat(tp)
    except OSError:
        return None
    if not st.st_size:
        return None
    loaded = _load_runaway_state(state_path, real_tp, st)
    if loaded is not None:
        offset, compactions, subagents, asked_c, asked_s = loaded
        dirty = False
    else:
        offset = compactions = subagents = asked_c = asked_s = 0
        dirty = True
    if offset < st.st_size:
        try:
            with open(tp, "rb") as f:
                dc, ds, offset = _scan_runaway_from(f, offset)
        except OSError:
            return None
        compactions += dc
        subagents += ds
        dirty = True
    hit_c = max_c > 0 and (compactions // max_c) * max_c > asked_c
    hit_s = max_s > 0 and (subagents // max_s) * max_s > asked_s
    reasons = []
    if hit_c:
        asked_c = (compactions // max_c) * max_c
        reasons.append(f"{compactions} compactions (limit {max_c})")
        dirty = True
    if hit_s:
        asked_s = (subagents // max_s) * max_s
        reasons.append(f"{subagents} subagent spawns (limit {max_s})")
        dirty = True
    if dirty:
        new_state = {
            "path": real_tp,
            "ino": st.st_ino,
            "offset": offset,
            "compactions": compactions,
            "subagents": subagents,
            "asked_compaction_at": asked_c,
            "asked_subagent_at": asked_s,
        }
        try:
            os.makedirs(os.path.dirname(state_path), exist_ok=True)
            tmp = f"{state_path}.tmp.{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(new_state, f)
            os.replace(tmp, state_path)
        except OSError:
            pass
    if not reasons:
        return None
    return decide("ask", RUNAWAY_SESSION_MSG.format(what=" and ".join(reasons)))


def check_runaway_session(p, tool=""):
    if p.get("agent_id") or tool == "task_complete":
        return None
    max_c = _runaway_limit("GUARD_MAX_COMPACTIONS", DEFAULT_MAX_COMPACTIONS)
    max_s = _runaway_limit("GUARD_MAX_SUBAGENTS", DEFAULT_MAX_SUBAGENTS)
    if max_c <= 0 and max_s <= 0:
        return None
    tp = p.get("transcript_path")
    if not tp:
        return None
    try:
        st = os.stat(tp)
    except OSError:
        return None
    if not st.st_size:
        return None
    real_tp = os.path.realpath(tp)
    state_path = runaway_state_path(p.get("session_id"), real_tp)
    lock_fh = None
    try:
        import fcntl
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        lock_fh = open(state_path + ".lock", "a+b")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
    except (ImportError, OSError):
        if lock_fh is not None:
            lock_fh.close()
            lock_fh = None
    try:
        return _runaway_update_locked(tp, real_tp, state_path, max_c, max_s)
    finally:
        if lock_fh is not None:
            try:
                import fcntl
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except (ImportError, OSError):
                pass
            lock_fh.close()


OFFLOAD_AGENT_TOOLS = ("Agent", "Task")
OFFLOAD_ISOLATIONS = ("worktree", "remote")
OFFLOAD_THREADS = 3
T3_ENVIRONMENT_FILE = os.path.join(HOME, ".t3", "userdata", "environment-id")
T3_PLACE_DEFAULT = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "scripts", "t3_place.py")
T3_PLACE_PATH = os.environ.get("GUARD_T3_PLACE", T3_PLACE_DEFAULT)
WORKTREE_VARIANT = re.compile(r"(^|[;&|(\n])\s*(\w+=\S*\s+)*(env\s+)?((ba|z)?sh\s+(-\w+\s+)*)?(\S*/)?worktree-child\.sh\b[^;&|\n]*--variant\b",
                              re.M)
OFFLOAD_MSG = ("offload: {what} is heavy agent work, and this machine is a production host (git config "
               "agent.offload deny): worktrees fill its disk and builders compete with production for RAM. "
               "Run it via a cloud-agnostic routine instead: define a routine-v1 spec and check/generate/run on any "
               "eligible Linux or cloud target (systemd, cron, github-actions, k8s-cronjob, container, or optional "
               "claude-routine) with `python3 services/routines/cli.py place|generate|run <spec>`. "
               "Claude Cloud RemoteTrigger (create, run, get_run_log) is one optional target, never a dependency. "
               "Details: ~/.claude/skills/large-task/SKILL.md, section 'Offload from a production host'. "
               "Work that needs macOS builds or local secrets runs one builder at a time "
               "in your own session worktree. Fernando lifts this for a repo with: git config agent.offload allow."
               )


def local_t3_environment():
    try:
        with open(T3_ENVIRONMENT_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


def runs_elsewhere(target):
    env = (target or {}).get("environmentId") if isinstance(target, dict) else None
    return bool(env) and env != local_t3_environment()


def offload_what(tool, ti):
    if tool == "Workflow":
        return "a Workflow run"
    if tool in OFFLOAD_AGENT_TOOLS and ti.get("isolation") in OFFLOAD_ISOLATIONS:
        return f"an Agent call with isolation \"{ti['isolation']}\""
    if tool == "mcp__t3-code__delegate_task" and ti.get("isolation") == "worktree" and not runs_elsewhere(ti.get("target")):
        return "a delegate_task call with isolation \"worktree\""
    if tool == "mcp__t3-code__t3_thread_launch":
        strategy = ti.get("workspaceStrategy")
        env = ti.get("environmentId")
        local = not env or env == local_t3_environment()
        if local and isinstance(strategy, dict) and strategy.get("type") == "worktree":
            return "a t3_thread_launch call that makes a worktree"
    if tool == "mcp__t3-code__create_threads":
        threads = ti.get("threads")
        local = [t for t in threads if not runs_elsewhere(t.get("target"))] if isinstance(threads, list) else []
        if len(local) >= OFFLOAD_THREADS:
            return f"a create_threads batch of {len(local)} threads"
    if tool == "Bash" and WORKTREE_VARIANT.search(str(ti.get("command", ""))):
        return "a tournament builder worktree (worktree-child.sh --variant)"
    return None


LONG_JOB_TOOLS = ("mcp__t3-code__t3_thread_launch", "mcp__t3-code__delegate_task", "mcp__t3-code__create_threads")
LONG_JOB_TIMEOUT = 8.5
LONG_JOB_MSG = ("long-job: this call starts a session on this machine, and it stops when the lid closes. {label} stays on "
                "and has the repo. Call again with {ids}. That checkout has only pushed work: name the branch to start from "
                "in the prompt. When the work needs this Mac (screen, microphone, a local app, files that exist only here), "
                "use {where}environmentId \"{local}\"{own} instead, and tell Fernando why.")
LONG_JOB_NOTES = {
    "unreachable": "{label} did not answer in time",
    "link-expired": "the T3 link to {label} expired",
    "disk-low": "{label} has little free disk space",
    "unknown-projects": "the project list of {label} could not be read",
    "local-changes": "the checkout has uncommitted changes that {label} does not have",
    "unpushed": "the starting commit is not pushed, so {label} does not have it",
    "not-on-host": "this repo is not a T3 project on {label}",
    "undecided": "the check for the always-on host gave no answer",
}
LONG_JOB_NOTE = ("[guard] long-job: this work runs on this machine, because {why}. It stops when the lid closes. "
                 "Tell Fernando that in your reply.")


def long_job_asks(tool, ti):
    if tool == "mcp__t3-code__t3_thread_launch":
        if ti.get("environmentId") or ti.get("scratch") or not (ti.get("message") or ti.get("attachments")):
            return []
        state, ref = "checkout", None
        strategy = _as_dict(ti.get("workspaceStrategy")) or {}
        if strategy.get("type") == "existing_worktree":
            return []
        if strategy.get("type") == "worktree":
            state, ref = ("none", None) if strategy.get("startFromOrigin") is True else ("commits", strategy.get("baseRef"))
        if ti.get("reviewPullRequest"):
            state, ref = "none", None
        return [(ti.get("projectId"), state, ref, [])]
    if tool == "mcp__t3-code__delegate_task":
        target = _as_dict(ti.get("target")) or {}
        if ti.get("isolation") != "worktree" or target.get("environmentId"):
            return []
        return [(target.get("projectId"), "commits", None, [])]
    if tool == "mcp__t3-code__create_threads":
        threads = ti.get("threads")
        if isinstance(threads, str):
            try:
                threads = json.loads(threads)
            except ValueError:
                return []
        numbers = {}
        for i, t in enumerate(threads if isinstance(threads, list) else (), 1):
            target = (_as_dict(t.get("target")) or {}) if isinstance(t, dict) else {"environmentId": "-"}
            if not target.get("environmentId"):
                numbers.setdefault(target.get("projectId"), []).append(i)
        return [(project, "checkout", None, who) for project, who in numbers.items()]
    return []


def long_job_places(asks, cwd):
    deadline, runs = time.monotonic() + LONG_JOB_TIMEOUT, []
    for project, state, ref, _ in asks:
        argv = [sys.executable, T3_PLACE_PATH, "place", "--cwd", cwd, "--state", state]
        argv += [f"--project-id={project}"] if project else []
        argv += [f"--ref={ref}"] if ref else []
        try:
            runs.append(subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True))
        except OSError:
            runs.append(None)
    places = []
    for run in runs:
        out = None
        try:
            out = json.loads(run.communicate(timeout=max(0.1, deadline - time.monotonic()))[0]) if run else None
        except (ValueError, subprocess.TimeoutExpired):
            run.kill()
        if not isinstance(out, dict):
            linked = os.path.exists(os.path.join(HOME, ".local", "state", "t3-place", "projects.json"))
            out = {"place": "here", "reason": "undecided" if linked else "no-link"}
        places.append(out)
    return places


def check_long_job(p):
    tool, ti = p.get("tool_name", ""), p.get("tool_input") or {}
    asks = long_job_asks(tool, ti) if tool in LONG_JOB_TOOLS else []
    local = local_t3_environment() if asks else ""
    if not local or not os.path.isfile(T3_PLACE_PATH):
        return None
    where = "" if tool == "mcp__t3-code__t3_thread_launch" else "target."
    ids, notes, label = [], [], None
    for (_, _, _, numbers), out in zip(asks, long_job_places(asks, p.get("cwd") or os.getcwd())):
        who = f"thread {', '.join(map(str, numbers))}: " if numbers else ""
        if out.get("place") == "host":
            label = out["label"]
            ids.append(f'{who}{where}environmentId "{out["environmentId"]}" and projectId "{out["projectId"]}"')
        elif out.get("reason") in LONG_JOB_NOTES:
            why = LONG_JOB_NOTES[out["reason"]].format(label=out.get("label") or "the always-on host")
            notes.append(who + why)
    if ids:
        return decide("deny", LONG_JOB_MSG.format(label=label, ids="; ".join(ids), where=where, local=local,
                                                  own=" (in the same target)" if where else ""))
    if not notes:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "additionalContext": LONG_JOB_NOTE.format(why="; ".join(notes))}}


CLAUDE_DELEGATE_PROVIDERS = {"claudeagent", "claude", "claude-agent"}
CLAUDE_DELEGATE_MSG = ("claude-delegate: {what} targets Claude (claudeAgent) from an Antigravity session. "
                       "Keep subagents, critics, and trail reviews on Antigravity: use invoke_subagent "
                       "(inheriting the parent's model), or delegate_task with target.providerInstanceId "
                       "\"antigravity\" only when a different model or worktree is specified. "
                       "Fernando can allow claudeAgent delegation after a Claude reset with: "
                       "git config --global agent.claudeDelegate allow")


def _as_dict(obj):
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, str):
        try:
            decoded = json.loads(obj)
            if isinstance(decoded, dict):
                return decoded
        except ValueError:
            pass
    return None


def _targets_claude(obj):
    d = _as_dict(obj)
    if not d:
        return False
    for k in ("providerInstanceId", "driverKind", "provider", "instanceId"):
        v = d.get(k)
        if isinstance(v, str) and v.strip().lower() in CLAUDE_DELEGATE_PROVIDERS:
            return True
    return False


def claude_delegate_what(tool, ti):
    if tool == "mcp__t3-code__delegate_task":
        if _targets_claude(ti.get("target")):
            return "a delegate_task call"
    elif tool == "mcp__t3-code__t3_thread_launch":
        if _targets_claude(ti.get("modelSelection")) or _targets_claude(ti.get("target")):
            return "a t3_thread_launch call"
    elif tool == "mcp__t3-code__create_threads":
        threads = ti.get("threads")
        if isinstance(threads, str):
            try:
                threads = json.loads(threads)
            except ValueError:
                threads = None
        if isinstance(threads, list) and any(
            isinstance(t, dict) and (_targets_claude(t.get("target")) or _targets_claude(t.get("modelSelection")))
            for t in threads
        ):
            return "a create_threads call"
    return None


def check_claude_delegate(p, antigravity):
    if not antigravity:
        return None
    tool, ti = p.get("tool_name", ""), p.get("tool_input") or {}
    what = claude_delegate_what(tool, ti)
    if not what:
        return None
    where = p.get("cwd") or os.getcwd()
    if (cfg_get("claudeDelegate", where) or "").strip().lower() == "allow":
        return None
    return decide("deny", CLAUDE_DELEGATE_MSG.format(what=what))


def check_offload(p):
    tool, ti = p.get("tool_name", ""), p.get("tool_input") or {}
    if not (tool == "Workflow" or tool in OFFLOAD_AGENT_TOOLS or tool.startswith("mcp__t3-code__") or tool == "Bash"):
        return None
    what = offload_what(tool, ti)
    if not what or (cfg_get("offload", p.get("cwd") or os.getcwd()) or "").strip().lower() != "deny":
        return None
    return decide("deny", OFFLOAD_MSG.format(what=what))


THREAD_WAIT_MIN_MS = 10000
try:
    THREAD_WAIT_MAX_PER_THREAD = int(os.environ.get("GUARD_THREAD_WAIT_MAX_PER_THREAD") or 1)
except ValueError:
    THREAD_WAIT_MAX_PER_THREAD = 1
try:
    THREAD_WAIT_MAX_TOTAL = int(os.environ.get("GUARD_THREAD_WAIT_MAX_TOTAL") or 3)
except ValueError:
    THREAD_WAIT_MAX_TOTAL = 3
try:
    THREAD_WAIT_WINDOW_SEC = float(os.environ.get("GUARD_THREAD_WAIT_WINDOW") or 600)
except ValueError:
    THREAD_WAIT_WINDOW_SEC = 600.0
THREAD_WAIT_TAIL = 2 << 20
THREAD_WAIT_POLL_MSG = ("thread-wait-poll: {why}. Do not poll t3_thread_wait in a loop; end your turn and wait for "
                        "reactive completion (notifyOnCompletion or child completion wakeup), or call t3_thread_read "
                        "once notified.")


def unwrap_t3_tool_call(tool, ti):
    if tool != "mcp__t3-code__tool_call":
        return tool, ti
    inner_name = ti.get("name")
    if isinstance(inner_name, str):
        try:
            decoded = json.loads(inner_name)
            if isinstance(decoded, str):
                inner_name = decoded
        except ValueError:
            pass
    inner_name = str(inner_name or "").strip()
    if not inner_name:
        return tool, ti
    inner_args = _as_dict(ti.get("arguments")) or {}
    return f"mcp__t3-code__{inner_name}", dict(inner_args)


def _unquote_str(val):
    if isinstance(val, str):
        try:
            decoded = json.loads(val)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    return str(val or "")


def transcript_thread_waits(path, exclude_id=None):
    if not path or not os.path.isfile(path):
        return "", []
    try:
        size = os.path.getsize(path)
        start_off = max(0, size - THREAD_WAIT_TAIL)
        with open(path, "rb") as f:
            f.seek(start_off)
            data = f.read()
    except OSError:
        return "", []
    lines = data.splitlines(keepends=True)
    if start_off > 0 and lines:
        start_off += len(lines[0])
        lines = lines[1:]
    offsets = []
    pos = start_off
    for raw in lines:
        offsets.append(pos)
        pos += len(raw)
    waits = []
    errored_ids = set()
    turn_anchor = "0"
    for off, raw in zip(reversed(offsets), reversed(lines)):
        if prompt_text(raw) is not None:
            turn_anchor = str(off)
            break
        if b"t3_thread_wait" not in raw and b'"tool_result"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("type") == "user" and not d.get("isSidechain"):
            blocks = (d.get("message") or {}).get("content")
            for b in blocks if isinstance(blocks, list) else ():
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error") and b.get("tool_use_id"):
                    errored_ids.add(b["tool_use_id"])
            continue
        if d.get("type") == "assistant" and not d.get("isSidechain"):
            blocks = (d.get("message") or {}).get("content")
            for b in blocks if isinstance(blocks, list) else ():
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                bid = b.get("id")
                if (exclude_id and bid == exclude_id) or (bid and bid in errored_ids):
                    continue
                name, args = unwrap_t3_tool_call(str(b.get("name") or ""), _as_dict(b.get("input")) or {})
                if name == "mcp__t3-code__t3_thread_wait":
                    waits.append(str(args.get("threadId") or "").strip())
        elif d.get("type") == "PLANNER_RESPONSE":
            tcs = d.get("tool_calls")
            for tc in tcs if isinstance(tcs, list) else ():
                if not isinstance(tc, dict):
                    continue
                if exclude_id and tc.get("id") == exclude_id:
                    continue
                tc_name = str(tc.get("name") or "")
                tc_args = _as_dict(tc.get("args")) or {}
                if tc_name == "mcp_t3-code_tool_call":
                    name, args = unwrap_t3_tool_call("mcp__t3-code__tool_call", tc_args)
                elif tc_name == "mcp_t3-code_t3_thread_wait":
                    name, args = "mcp__t3-code__t3_thread_wait", tc_args
                elif tc_name == "call_mcp_tool":
                    tname = _unquote_str(tc_args.get("ToolName")).strip()
                    targs = _as_dict(tc_args.get("Arguments")) or {}
                    if tname == "t3_thread_wait":
                        name, args = "mcp__t3-code__t3_thread_wait", targs
                    elif tname == "tool_call":
                        name, args = unwrap_t3_tool_call("mcp__t3-code__tool_call", targs)
                    else:
                        continue
                else:
                    continue
                if name == "mcp__t3-code__t3_thread_wait":
                    waits.append(_unquote_str(args.get("threadId")).strip())
    return turn_anchor, waits


def thread_wait_state_path(sid, agent_id=None):
    base = os.environ.get("GUARD_THREAD_WAIT_DIR") or os.path.join(HOME, ".local", "state", "agent-thread-wait")
    key = f"{sid}-{agent_id}" if agent_id else str(sid)
    return os.path.join(base, "wait-" + re.sub(r"[^\w.-]", "_", key)[:80] + ".json")


def check_thread_wait_poll(p):
    tool, ti = unwrap_t3_tool_call(p.get("tool_name", ""), p.get("tool_input") or {})
    if tool != "mcp__t3-code__t3_thread_wait":
        return None
    raw_timeout = ti.get("timeoutMs")
    if raw_timeout is not None and raw_timeout != "":
        try:
            timeout_ms = float(raw_timeout)
        except (TypeError, ValueError):
            timeout_ms = None
        if timeout_ms is not None and timeout_ms < THREAD_WAIT_MIN_MS:
            return decide("deny", THREAD_WAIT_POLL_MSG.format(
                why=f"t3_thread_wait timeoutMs={int(timeout_ms)} is under {THREAD_WAIT_MIN_MS}ms (tight polling)"))
    tid = _unquote_str(ti.get("threadId")).strip()
    call_id = p.get("tool_use_id") or p.get("toolCallId") or ""
    turn_anchor, tr_waits = transcript_thread_waits(p.get("transcript_path"), exclude_id=call_id or None)
    sid = p.get("session_id")
    now = time.time()
    entries = []
    state_path = thread_wait_state_path(sid, p.get("agent_id")) if sid else None
    if state_path:
        try:
            with open(state_path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, list):
                for e in loaded:
                    if not isinstance(e, dict):
                        continue
                    ts = e.get("ts")
                    if not isinstance(ts, (int, float)) or now - ts > THREAD_WAIT_WINDOW_SEC:
                        continue
                    if turn_anchor and e.get("turn") != turn_anchor:
                        continue
                    if call_id and e.get("id") == call_id:
                        continue
                    entries.append(e)
        except (OSError, ValueError):
            entries = []
    same = max(sum(1 for e in entries if e.get("tid") == tid), sum(1 for t in tr_waits if t == tid))
    total = max(len(entries), len(tr_waits))
    if same >= THREAD_WAIT_MAX_PER_THREAD:
        label = f"thread {tid}" if tid else "this thread"
        return decide("deny", THREAD_WAIT_POLL_MSG.format(
            why=f"already waited on {label} ({same} prior call(s)) in this turn"))
    if total >= THREAD_WAIT_MAX_TOTAL:
        return decide("deny", THREAD_WAIT_POLL_MSG.format(
            why=f"already made {total} t3_thread_wait calls in this turn"))
    if state_path:
        try:
            entries.append({"ts": now, "tid": tid, "turn": turn_anchor, "id": str(call_id)})
            os.makedirs(os.path.dirname(state_path), exist_ok=True)
            tmp = f"{state_path}.tmp.{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(entries, f)
            os.replace(tmp, state_path)
        except OSError:
            pass
    return None


def copilot_payload(p):
    sid = p.get("session_id")
    if p.get("transcript_path") or p.get("agent_id") or not isinstance(sid, str) or not re.fullmatch(r"[\w-]+", sid):
        return p
    home = os.environ.get("COPILOT_HOME") or os.path.join(HOME, ".copilot")
    return dict(p, transcript_path=os.path.join(home, "session-state", sid, "events.jsonl"))


def for_copilot(r):
    out = dict(r["hookSpecificOutput"])
    out.pop("hookEventName", None)
    out["permissionDecisionReason"] = out["permissionDecisionReason"].replace(
        "CLAUDE.md 'Branching'", "the 'Branching' section of your instructions")
    return out


TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", os.environ.get("TMPDIR"), os.environ.get("CLAUDE_CODE_TMPDIR"))


def in_temp_dir(path):
    real = os.path.realpath(path) + os.sep
    return any(real.startswith(os.path.realpath(root).rstrip(os.sep) + os.sep) for root in TEMP_ROOTS if root)


def log_decision(r, tool, cwd, agent):
    try:
        if not os.environ.get("GUARD_LOG") and not os.path.isdir(METRICS_DIR):
            return
        out = r["hookSpecificOutput"]
        rule = out["permissionDecisionReason"].replace("[guard] ", "", 1).split(":", 1)[0]
        common = repo_info(cwd)[2] if cwd else None
        if common and not os.environ.get("GUARD_LOG") and in_temp_dir(common) and not in_temp_dir(DECISION_LOG):
            return
        repo = os.path.basename(os.path.dirname(common)) if common else ""
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "rule": rule,
                "decision": out["permissionDecision"], "tool": tool, "agent": agent, "repo": repo}
        os.makedirs(os.path.dirname(DECISION_LOG), exist_ok=True)
        with open(DECISION_LOG, "a") as f:
            f.write(json.dumps(line) + "\n")
    except Exception:
        pass


def antigravity_fields(args):
    out = dict(args)
    for src, dst in ANTIGRAVITY_FIELDS:
        if src in out and dst not in out:
            out[dst] = out[src]
    return out


def antigravity_payload(p):
    tc = p.get("toolCall") if isinstance(p.get("toolCall"), dict) else {}
    raw_tool = str(tc.get("name") or "")
    raw_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    if raw_tool == "mcp_t3-code_tool_call":
        inner_name = raw_args.get("name")
        if isinstance(inner_name, str):
            try:
                decoded = json.loads(inner_name)
                if isinstance(decoded, str):
                    inner_name = decoded
            except ValueError:
                pass
        inner_name = str(inner_name or "")
        inner_args = raw_args.get("arguments")
        if isinstance(inner_args, str):
            try:
                inner_args = json.loads(inner_args)
            except ValueError:
                inner_args = {}
        tool = f"mcp__t3-code__{inner_name}" if inner_name else raw_tool
        ti = dict(inner_args) if isinstance(inner_args, dict) else {}
    else:
        if raw_tool.startswith("mcp_t3-code_"):
            tool = "mcp__t3-code__" + raw_tool[len("mcp_t3-code_"):]
        else:
            tool = ANTIGRAVITY_TOOLS.get(raw_tool.lower(), raw_tool)
        ti = dict(raw_args)
        ti = antigravity_fields(ti)
        if tool == "Agent":
            entries = ti.get("Subagents")
            if isinstance(entries, str):
                try:
                    entries = json.loads(entries)
                except ValueError:
                    entries = None
            if isinstance(entries, list) and entries:
                ti["subagents"] = [antigravity_fields(e) for e in entries if isinstance(e, dict)]
        if tool == "MultiEdit" and "edits" not in ti and isinstance(ti.get("ReplacementChunks"), list):
            ti["edits"] = [
                {
                    "old_string": c.get("TargetContent", ""),
                    "new_string": c.get("ReplacementContent", ""),
                    "replace_all": bool(c.get("AllowMultiple")),
                }
                for c in ti["ReplacementChunks"] if isinstance(c, dict)
            ]
    out = dict(p)
    out["tool_name"] = tool
    out["tool_input"] = ti
    if tc.get("id") and not out.get("tool_use_id"):
        out["tool_use_id"] = tc["id"]
    if p.get("conversationId") and not out.get("session_id"):
        out["session_id"] = p["conversationId"]
    if p.get("transcriptPath") and not out.get("transcript_path"):
        out["transcript_path"] = p["transcriptPath"]
    if not out.get("agent_id"):
        sub = p.get("agentId") or p.get("parentConversationId") or ("subagent" if p.get("isSubagent") else None)
        if sub:
            out["agent_id"] = sub
    return out


def for_antigravity(r):
    if not r:
        return {"decision": "allow"}
    out = r["hookSpecificOutput"]
    reason = out["permissionDecisionReason"].replace("CLAUDE.md 'Branching'", "the 'Branching' section of your instructions")
    return {"decision": out["permissionDecision"], "reason": reason}


STALE_SHA_RE = re.compile(r"\+([0-9a-f]{7,40})\b", re.I)


def read_state_line(path):
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s:
                    return s
    except OSError:
        return None
    return None


def find_config_clone(home, profile, state_dir):
    candidates = []
    env_repo = os.environ.get("AGENT_CONFIG_REPO")
    if env_repo:
        candidates.append(os.path.expanduser(env_repo))
    saved = read_state_line(os.path.join(state_dir, "repo-path"))
    if saved:
        candidates.append(saved)
    if profile == "personal":
        link_path = os.path.join(home, ".claude", "CLAUDE.md")
        if os.path.exists(link_path):
            candidates.append(os.path.dirname(os.path.realpath(link_path)))
        candidates.extend([os.path.join(home, "agent-config"), os.path.join(home, "dev", "agent-config")])
    else:
        candidates.extend([os.path.join(home, "agent-config-work"), os.path.join(home, "dev", "agent-config-work")])
    for c in candidates:
        if c and os.path.isdir(c):
            top = git(c, "rev-parse", "--show-toplevel")
            if top:
                return top
    return None


def fetch_cached_remote_sha(state_dir, clone_dir):
    cache_path = os.path.join(state_dir, "remote-check.json")
    now = time.time()
    ttl = int(os.environ.get("AGENT_CONFIG_REMOTE_TTL", "28800"))
    fail_ttl = min(ttl, int(os.environ.get("AGENT_CONFIG_REMOTE_FAIL_TTL", "900")))
    timeout_sec = float(os.environ.get("AGENT_CONFIG_REMOTE_TIMEOUT", "1"))
    try:
        with open(cache_path, encoding="utf-8") as f:
            doc = json.load(f)
        if isinstance(doc, dict) and isinstance(doc.get("checked_at"), (int, float)):
            age = now - float(doc["checked_at"])
            limit = ttl if doc.get("ok") else fail_ttl
            if 0 <= age < limit:
                sha = doc.get("remote_sha")
                return sha.lower() if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha, re.I) else None
    except (OSError, ValueError):
        pass
    remote_url = os.environ.get("AGENT_CONFIG_REMOTE") or None
    has_remote = bool(remote_url) or bool(clone_dir and git(clone_dir, "remote", "get-url", "origin"))
    if not has_remote:
        return None
    ssh_timeout = max(1, int(timeout_sec))
    git_env = dict(os.environ)
    git_env.update({
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "true",
        "GIT_SSH_COMMAND": f"ssh -o BatchMode=yes -o ConnectTimeout={ssh_timeout}",
    })
    cmd = ["git", "ls-remote", remote_url, "refs/heads/main"] if remote_url else ["git", "-C", clone_dir, "ls-remote", "origin", "refs/heads/main"]
    remote_full = None
    remote_ok = False
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec, env=git_env)
        if r.returncode == 0 and r.stdout.strip():
            first = r.stdout.strip().splitlines()[0].split()
            if first and re.fullmatch(r"[0-9a-f]{40}", first[0], re.I):
                remote_full = first[0].lower()
                remote_ok = True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        os.makedirs(state_dir, exist_ok=True)
        tmp = f"{cache_path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"checked_at": int(now), "remote_sha": remote_full, "ok": remote_ok}, f)
            f.write("\n")
        os.replace(tmp, cache_path)
    except OSError:
        pass
    return remote_full


def maybe_warn_stale_config(p, copilot):
    if p.get("agent_id") or os.environ.get("GUARD_NO_STALE_CHECK") == "1":
        return None
    try:
        home = os.path.expanduser("~")
        marker = read_state_line(os.path.join(home, ".copilot", ".agent-config-profile"))
        profile = "work" if (copilot or marker == "work") else "personal"
        repo_name = "agent-config-work" if profile == "work" else "agent-config"
        state_dir = os.path.join(home, ".local", "state", repo_name)
        today = time.strftime("%Y-%m-%d", time.gmtime())
        day_file = os.path.join(state_dir, "stale-notice-day")
        if read_state_line(day_file) == today:
            return None
        clone_dir = find_config_clone(home, profile, state_dir)
        installed_raw = read_state_line(os.path.join(state_dir, "installed-version"))
        if not installed_raw and not clone_dir:
            return None
        stale_msg = None
        if not installed_raw:
            stale_msg = f"STALE: {repo_name} not installed -> run git pull --ff-only && ./install.sh"
        else:
            m = STALE_SHA_RE.search(installed_raw)
            installed_sha = m.group(1).lower() if m else None
            head_raw = git(clone_dir, "rev-parse", "HEAD") if clone_dir else None
            head_full = head_raw.lower() if head_raw and re.fullmatch(r"[0-9a-f]{40}", head_raw, re.I) else None
            remote_full = fetch_cached_remote_sha(state_dir, clone_dir)
            installed_behind = bool(head_full and not (installed_sha and head_full.startswith(installed_sha)))
            remote_behind = False
            if remote_full:
                if head_full:
                    if head_full != remote_full and git(clone_dir, "merge-base", "--is-ancestor", remote_full, head_full) is None:
                        remote_behind = True
                elif not (installed_sha and remote_full.startswith(installed_sha)):
                    remote_behind = True
            inst_disp = installed_sha[:7] if installed_sha else installed_raw
            if installed_behind and remote_behind:
                stale_msg = f"STALE: {repo_name} installed {inst_disp}, clone {head_full[:7]}, origin/main {remote_full[:7]} -> run git pull --ff-only && ./install.sh"
            elif installed_behind:
                stale_msg = f"STALE: {repo_name} installed {inst_disp}, clone {head_full[:7]} -> run git pull --ff-only && ./install.sh"
            elif remote_behind:
                stale_msg = f"STALE: {repo_name} installed {inst_disp}, origin/main {remote_full[:7]} -> run git pull --ff-only && ./install.sh"
        if not stale_msg:
            return None
        os.makedirs(state_dir, exist_ok=True)
        tmp = f"{day_file}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(today + "\n")
        os.replace(tmp, day_file)
        return f"[guard] stale_config: {stale_msg}"
    except Exception:
        return None


def reset_caches():
    global HOME, LIVE_EDIT_ROOTS, CAPPED_RUN_PATH, METRICS_DIR, DECISION_LOG, PR_STEWARD_STATE_DIR
    global NEW_DOC_ROOT, TRIAGE_POLLS, TASK_COMPLETE_WAIT, FRESH_SESSION_TOKENS
    global T3_ENVIRONMENT_FILE, T3_PLACE_PATH, THREAD_WAIT_MAX_PER_THREAD, THREAD_WAIT_MAX_TOTAL, THREAD_WAIT_WINDOW_SEC
    REPO_INFO.clear()
    REPO_CFG.clear()
    REPO_STATE.clear()
    HOME = os.path.expanduser("~")
    PR_STEWARD_STATE_DIR = os.path.join(HOME, ".local", "state", "pr-steward")
    LIVE_EDIT_ROOTS = tuple(os.path.join(HOME, d) + os.sep for d in
                            (".claude", ".codex", os.path.join(".copilot", "skills"), os.path.join(".copilot", "hooks"),
                             os.path.join(".gemini", "config"),
                             os.path.join(".t3", "userdata", "providers", "antigravity")))
    CAPPED_RUN_PATH = os.environ.get("GUARD_CAPPED_RUN", os.path.join(HOME, ".claude", "scripts", CAPPED_RUN))
    METRICS_DIR = os.path.join(HOME, ".claude", "agent-metrics")
    DECISION_LOG = os.environ.get("GUARD_LOG") or os.path.join(METRICS_DIR, "history", "guard.jsonl")
    NEW_DOC_ROOT = os.path.join(HOME, ".claude") + os.sep
    try:
        TRIAGE_POLLS = tuple(w * float(os.environ.get("GUARD_TRIAGE_WAIT") or 1) for w in (0.15, 0.15, 0.1))
    except ValueError:
        TRIAGE_POLLS = (0.15, 0.15, 0.1)
    try:
        TASK_COMPLETE_WAIT = float(os.environ.get("GUARD_TASK_COMPLETE_WAIT") or 3)
    except ValueError:
        TASK_COMPLETE_WAIT = 3.0
    try:
        FRESH_SESSION_TOKENS = int(os.environ.get("GUARD_FRESH_SESSION_TOKENS") or 150000)
    except ValueError:
        FRESH_SESSION_TOKENS = 150000
    T3_ENVIRONMENT_FILE = os.path.join(HOME, ".t3", "userdata", "environment-id")
    T3_PLACE_PATH = os.environ.get("GUARD_T3_PLACE", T3_PLACE_DEFAULT)
    try:
        THREAD_WAIT_MAX_PER_THREAD = int(os.environ.get("GUARD_THREAD_WAIT_MAX_PER_THREAD") or 1)
    except ValueError:
        THREAD_WAIT_MAX_PER_THREAD = 1
    try:
        THREAD_WAIT_MAX_TOTAL = int(os.environ.get("GUARD_THREAD_WAIT_MAX_TOTAL") or 3)
    except ValueError:
        THREAD_WAIT_MAX_TOTAL = 3
    try:
        THREAD_WAIT_WINDOW_SEC = float(os.environ.get("GUARD_THREAD_WAIT_WINDOW") or 600)
    except ValueError:
        THREAD_WAIT_WINDOW_SEC = 600.0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    copilot = argv[:2] == ["--format", "copilot"] or argv[:1] == ["--format=copilot"]
    antigravity = argv[:2] == ["--format", "antigravity"] or argv[:1] == ["--format=antigravity"]
    stale_notice = note = None
    try:
        p = json.load(sys.stdin)
        if copilot:
            p = copilot_payload(p)
        elif antigravity:
            p = antigravity_payload(p)
        stale_notice = maybe_warn_stale_config(p, copilot)
        tool, ti = p.get("tool_name", ""), p.get("tool_input") or {}
        if copilot:
            tool = COPILOT_TOOLS.get(tool.lower(), tool)
            ti = dict(ti, **{dst: ti[src] for src, dst in COPILOT_FIELDS if src in ti and dst not in ti})
        where = p.get("cwd") or os.getcwd()
        if tool == "Bash":
            r = check_bash(ti.get("command", ""), where, p.get("transcript_path"))
            if not r:
                r = check_subagent_wait(p, copilot) or check_fresh_session(p) or (None if copilot else check_offload(p))
        elif tool == "Read":
            path = ti.get("file_path") or ti.get("path")
            r = check_read(path, where)
        elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            path = ti.get("file_path") or ti.get("notebook_path") or ti.get("path")
            named = any(k in ti for k in ("file_path", "notebook_path", "path"))
            paths = [path] if path else ([] if named else patch_paths(ti))
            cwd = p.get("cwd") if (copilot or antigravity) else None
            hit = next(((q, d) for q, d in ((q, check_edit(q, cwd) or check_home_child(q, p, copilot)) for q in paths)
                        if d), None)
            r = hit and hit[1]
            if not r:
                r = check_new_doc(tool, path, p, cwd)
            if hit:
                where = os.path.dirname(os.path.join(cwd or "", hit[0]))
                while where and not os.path.isdir(where):
                    where = os.path.dirname(where)
        elif not copilot and (tool == "Workflow" or tool in OFFLOAD_AGENT_TOOLS or tool.startswith("mcp__t3-code__")):
            if tool == "mcp__t3-code__tool_call":
                tool, ti = unwrap_t3_tool_call(tool, ti)
                p = dict(p, tool_name=tool, tool_input=ti)
            r = (check_offload(p) or check_claude_delegate(p, antigravity) or check_parallel_isolation(p)
                 or check_thread_wait_poll(p))
            if not r and tool == "mcp__t3-code__pull_request_create":
                r = check_stacked_pr(ti.get("base") or ti.get("baseBranch") or "", where)
                if not r:
                    r = log_proof_pilot_mcp(ti, where)
            if not r and tool == "mcp__t3-code__pull_request_merge":
                r = check_pr_merge_mcp(ti, where)
            if not r:
                r = check_long_job(p)
                if r and "permissionDecision" not in r["hookSpecificOutput"]:
                    note, r = r, None
        elif copilot and tool == "task_complete":
            r = check_task_complete(p)
        elif tool == "pull_request_create":
            r = check_stacked_pr(ti.get("base") or ti.get("baseBranch") or "", where)
            if not r:
                r = log_proof_pilot_mcp(ti, where)
        elif tool == "pull_request_merge":
            r = check_pr_merge_mcp(ti, where)
        else:
            r = None
        if not r:
            r = check_runaway_session(p, tool)
    except Exception:
        if antigravity:
            print(json.dumps({"decision": "allow"}))
        return 0
    if r:
        agent = "copilot" if copilot else ("antigravity" if antigravity else "claude")
        log_decision(r, tool, where, agent)
    if antigravity:
        if stale_notice:
            print(stale_notice, file=sys.stderr)
        out = for_antigravity(r)
        if note and not r:
            out["reason"] = note["hookSpecificOutput"]["additionalContext"]
        print(json.dumps(out))
    elif copilot:
        if stale_notice:
            print(stale_notice, file=sys.stderr)
        if r:
            print(json.dumps(for_copilot(r)))
    else:
        r = r or note
        if r and stale_notice:
            print(json.dumps(dict(r, systemMessage=stale_notice)))
        elif r:
            print(json.dumps(r))
        elif stale_notice:
            print(json.dumps({"systemMessage": stale_notice}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
