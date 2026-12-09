import fnmatch
import json
import os
import posixpath
import re
import shlex
import lazyre
from shellcall import Call

try:
    import pwd
    ACCOUNT_HOME = pwd.getpwuid(os.getuid()).pw_dir.rstrip("/") + "/"
except (ImportError, KeyError, OSError):
    ACCOUNT_HOME = "/\0"

OPAQUE = "\ue000"
SAFE_PREFIXES = ("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/", "/dev/null", "/Users/Shared/clitest.",
                 ACCOUNT_HOME)
MAIN = ("main", "master")
STUBS = frozenset(("git", "gh", "rm", "rsync", "cp", "mv", "ssh", "scp", "kubectl", "security", "wrangler", "sudo", "fly",
                   "flyctl", "vercel", "docker", "systemctl", "launchctl", "pm2", "swift", "xcodebuild", "make", "gmake", "mini",
                   "npx", "pnpx", "bunx", "doas"))


def flat_path(a):
    n = posixpath.normpath(a)
    return "/" + n.lstrip("/") if n.startswith("//") else n


PROTECTED_TOP = frozenset(("usr", "etc", "var", "bin", "sbin", "lib", "Library", "Users", "home", "opt", "Applications",
                           "System", "root", "boot", "srv", "mnt", "tmp", "private", "Volumes", "dev", "proc", "sys"))
SECRET_NAMES = ("/.env", "/.secret", "/secrets.env")
KUBE_MUTATE = frozenset(("apply", "delete", "patch", "replace", "scale", "create", "edit", "set", "label", "annotate",
                         "drain", "cordon", "uncordon", "taint", "expose", "autoscale", "run", "rollout"))
KUBE_ROLLOUT = frozenset(("restart", "undo", "pause", "resume"))
SERVICE_RE = lazyre.compile(r"(?:systemctl|service|pm2|launchctl|supervisorctl)\b[^;|&]*\b(?:restart|stop|reload|kickstart|"
                        r"unload|disable|kill)\b|\b(?:reboot|shutdown|poweroff)\b", re.I)
BRANCH_SHAPE = lazyre.compile(r"(?:feature|feat|fix|bugfix|hotfix|release|chore|[a-z]+\.[a-z]+)/[\w.-]+$")
GH_BUILTINS = frozenset(("pr", "issue", "api", "repo", "alias", "auth", "run", "release", "workflow", "gist", "config",
                         "secret", "label"))
KNOWN_SUBS = frozenset(("status", "log", "diff", "show", "branch", "tag", "fetch", "pull", "stash", "restore", "mv", "rm",
                        "remote", "rev-parse", "ls-files", "init", "clone", "checkout", "switch", "worktree", "revert",
                        "apply", "gc", "stage"))
GIT_NOARG = frozenset(("-p", "--paginate", "-P", "--no-pager", "--no-replace-objects", "--bare", "--no-optional-locks",
                       "--no-advice", "--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs",
                       "--icase-pathspecs", "--no-lazy-fetch"))
GIT_LONGARG = ("--git-dir", "--work-tree", "--namespace", "--super-prefix")
LOOSE_SELF_MERGE = lazyre.compile(r"self.?merge", re.I)
GUARD_OWN = lazyre.compile(r"(?:^|/)(?:\.copilot/hooks(?:/|$)|\.copilot/(?:settings|config)\.json$|"
                           r"\.local/share/agent-config-work/rendered[^/]*/hooks(?:/|$))")
HOOK_KILL = lazyre.compile(r"disableAllHooks|allowManagedHooksOnly|strictPluginOnlyCustomization", re.I)
REPO_SETTINGS = lazyre.compile(r"(?:^|/)(?:\.github/copilot|\.claude)/settings(?:\.local)?\.json$")
GUARD_READERS = frozenset(("cat", "head", "tail", "less", "more", "bat", "grep", "egrep", "fgrep", "rg", "ag", "ls", "stat",
                           "file", "wc", "diff", "cmp", "shasum", "md5", "md5sum", "sha1sum", "sha256sum", "cksum", "strings",
                           "xxd", "hexdump", "od", "nl", "tree", "du", "readlink", "realpath", "basename", "dirname", "test",
                           "[", "[[", "echo", "printf", "cd", "pushd", "popd", "jq", "awk", "gawk", "sort", "uniq", "cut",
                           "open", "code", "plutil", "pwd", "which", "type", "command", "true", "false", ":", "export", "set",
                           "unset", "read", "source", ".", "shellcheck", "ruff", "flake8", "mypy", "pylint"))
GUARD_DEST_LAST = frozenset(("cp", "rsync", "scp", "install", "ln", "ditto"))
GUARD_GIT_WRITERS = frozenset(("checkout", "restore", "reset", "clean", "rm", "mv", "apply", "am", "stash", "switch", "revert",
                               "cherry-pick", "merge", "rebase", "pull"))
GUARD_TEXT = lazyre.compile(
    r"['\"][^'\"\s]*(?:\.copilot|agent-config-work/rendered[^/'\"\s]*)/hooks[^'\"\s]*['\"]|"
    r"['\"]\.copilot['\"][\s,)+/]*['\"]?hooks|['\"]guard(?:_main)?\.(?:py|json)['\"]", re.I)
GUARD_SETTINGS_TEXT = lazyre.compile(r"\.copilot['\"/ ,)\]+.-]*(?:settings|config)|settings\.json|config\.json", re.I)
GUARD_WRITE = lazyre.compile(r"write|unlink|rename|remove|rmtree|chmod|chown|chflags|symlink|truncate|shutil|copy|move|replace|"
                             r"\bopen\s*\([^)]*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]|\$\^I|\bsed\b|\btee\b|\bmv\b|\bcp\b|\brm\b|\bdd\b|>|"
                             r"disableAllHooks", re.I)
GUARD_FIND_WRITES = frozenset(("-delete", "-fprint", "-fprint0", "-fprintf", "-fls"))
SELF_MERGE = lazyre.compile(r"(?:agent|claude)\.self.?merge", re.I)
CONFIG_FILE = lazyre.compile(r"(?:^|/)(?:\.gitconfig|config|gitconfig|\.git/config)$")
MERGE_API = lazyre.compile(r"pulls/[^/\s]+/merge\b|/merges\b|mergePullRequest|enqueuePullRequest|enablePullRequestAutoMerge")
OPT = None


def opt_tables():
    global OPT
    if OPT is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.realpath(__file__)), "optables.json")) as f:
                OPT = json.load(f)
        except (OSError, ValueError):
            OPT = {}
    return OPT


def match_long(table, key):
    if key in table:
        return key
    c = [k for k in table if k.startswith(key)]
    return c[0] if len(c) == 1 else None


def parse_opts(sub, args):
    tab = opt_tables().get(sub) or {"longs": {}, "shorts": {}}
    flags, vals, pos = [], [], []
    i, n = 0, len(args)
    while i < n:
        a = args[i]
        if a == "--":
            pos.extend(args[i + 1:])
            break
        if a.startswith("--"):
            key, eq, val = a.partition("=")
            full = match_long(tab["longs"], key)
            if full is None:
                flags.append("?" + key)
            else:
                flags.append(full)
                kind = tab["longs"][full]
                if kind == "arg" and not eq and i + 1 < n:
                    vals.append((full, args[i + 1]))
                    i += 1
                elif eq:
                    vals.append((full, val))
        elif a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                c = a[j]
                kind = tab["shorts"].get(c, "flag")
                flags.append("-" + c)
                if kind == "arg":
                    rest = a[j + 1:]
                    if rest:
                        vals.append(("-" + c, rest))
                    elif i + 1 < n:
                        vals.append(("-" + c, args[i + 1]))
                        i += 1
                    break
                if kind == "opt":
                    rest = a[j + 1:]
                    if rest:
                        vals.append(("-" + c, rest))
                    break
                j += 1
        else:
            pos.append(a)
            if a.startswith(OPAQUE):
                flags.append("?*")
        i += 1
    return flags, vals, pos


def split_git(argv, env):
    cfg, cdir = {}, []
    i, n = 0, len(argv)
    while i < n:
        a = argv[i]
        if a == "-C" and i + 1 < n:
            cdir.append(argv[i + 1])
            i += 2
        elif a == "-c" and i + 1 < n:
            k, _, v = argv[i + 1].partition("=")
            cfg[k.lower()] = v
            i += 2
        elif a.startswith("-c") and len(a) > 2:
            k, _, v = a[2:].partition("=")
            cfg[k.lower()] = v
            i += 1
        elif a.startswith("-C") and len(a) > 2:
            cdir.append(a[2:])
            i += 1
        elif a.startswith("--config-env="):
            k, _, e = a[13:].partition("=")
            cfg[k.lower()] = env.get(e, "")
            i += 1
        elif a == "--config-env" and i + 1 < n:
            k, _, e = argv[i + 1].partition("=")
            cfg[k.lower()] = env.get(e, "")
            i += 2
        elif a in GIT_LONGARG and i + 1 < n:
            i += 2
        elif a.startswith(tuple(g + "=" for g in GIT_LONGARG + ("--exec-path",))) or a == "--exec-path":
            i += 1
        elif a in GIT_NOARG:
            i += 1
        elif a in ("--version", "--help", "-h", "-v"):
            return None, [], cfg, cdir
        else:
            break
    if i >= n:
        return None, [], cfg, cdir
    return argv[i], argv[i + 1:], cfg, cdir


def env_cfg(env):
    out = {}
    try:
        n = int(env.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        n = 0
    for k in range(min(n, 64)):
        key = env.get("GIT_CONFIG_KEY_%d" % k)
        if key:
            out[key.lower()] = env.get("GIT_CONFIG_VALUE_%d" % k, "")
    for m in re.finditer(r"'([^'=]+)=([^']*)'", env.get("GIT_CONFIG_PARAMETERS", "")):
        out[m.group(1).lower()] = m.group(2)
    return out


def cfg_env(env, cfg):
    out = {}
    try:
        n = max(int(env.get("GIT_CONFIG_COUNT", "0")), 0)
    except ValueError:
        n = 0
    for k, v in cfg.items():
        out["GIT_CONFIG_KEY_%d" % n] = k
        out["GIT_CONFIG_VALUE_%d" % n] = v
        n += 1
    if cfg:
        out["GIT_CONFIG_COUNT"] = str(n)
    return out


def split_words(text):
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def cfg_unquote(v):
    out, quoted, i = [], False, 0
    while i < len(v):
        c = v[i]
        if c == "\\" and i + 1 < len(v):
            out.append({"n": "\n", "t": "\t", "b": "\b"}.get(v[i + 1], v[i + 1]))
            i += 2
            continue
        if c == '"':
            quoted = not quoted
        elif not quoted and c in ";#":
            break
        else:
            out.append(c)
        i += 1
    return "".join(out).strip()


def readings(exp):
    seen, out = set(), []
    for r in (exp, exp.strip().strip('"'), exp.strip().strip("\"'"), cfg_unquote(exp)):
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


def resolve_git_all(argv, env, aliases, depth=0):
    sub, rest, cfg, cdir = split_git(argv, env)
    if sub is None:
        return []
    al = dict(aliases)
    for k, v in {**env_cfg(env), **cfg}.items():
        if k.startswith("alias."):
            al[k[6:]] = v
    low = sub.lower()
    if sub in opt_tables() or sub in KNOWN_SUBS:
        return [{"sub": sub, "args": rest, "cdir": cdir, "cfg": cfg}]
    if low in al and depth < 6:
        out, seen = [], set()
        for exp in readings(al[low]):
            if exp.startswith("!"):
                found = [{"sub": "!shell", "args": [exp[1:]] + rest, "cdir": cdir, "cfg": cfg}]
            else:
                found = []
                for inner in resolve_git_all(split_words(exp) + rest, env, al, depth + 1):
                    inner["cdir"] = cdir + inner["cdir"]
                    inner["cfg"] = {**cfg, **inner["cfg"]}
                    found.append(inner)
            for f in found:
                k = (f["sub"], tuple(f["args"]), tuple(f["cdir"]), tuple(sorted(f["cfg"].items())))
                if k not in seen:
                    seen.add(k)
                    out.append(f)
        return out
    return [{"sub": sub, "args": rest, "cdir": cdir, "cfg": cfg}]


def resolve_git(argv, env, aliases, depth=0):
    found = resolve_git_all(argv, env, aliases, depth)
    return found[0] if found else None


RUNNER_CFG = lazyre.compile(
    r"(?:core\.(?:pager|editor|sshcommand|fsmonitor|askpass|gitproxy|alternaterefscommand)|sequence\.editor|diff\.external|"
    r"interactive\.difffilter|gpg\.(?:[^.]+\.)?program|"
    r"(?:difftool|mergetool)\.[^=]*\.cmd|merge\.[^=]*\.driver|filter\.[^=]*\.(?:clean|smudge|process)|"
    r"diff\.[^=]*\.(?:textconv|command)|pager\.[^=]*|uploadpack\.packobjectshook|web\.browser|browser\.[^=]*\.cmd|"
    r"credential\.(?:[^=]*\.)?helper|remote\.[^=]*\.(?:uploadpack|receivepack))$")
RUNNER_ENV = ("GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_SSH_COMMAND", "GIT_SSH", "GIT_PROXY_COMMAND", "GIT_EXTERNAL_DIFF",
              "GIT_ASKPASS", "SSH_ASKPASS", "GIT_PAGER", "EDITOR", "VISUAL")
RUNNER_PLAIN = lazyre.compile(r"[A-Za-z0-9_.+-]+$")
FILTER_FLAGS = ("--env-filter", "--tree-filter", "--index-filter", "--parent-filter", "--msg-filter", "--commit-filter",
                "--tag-name-filter")
TRANSPORT_FLAGS = ("--upload-pack", "--receive-pack", "--exec")


def option_values(args, longs, shorts=()):
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        key, eq, val = a.partition("=")
        if key.startswith("--") and any(l.startswith(key) and len(key) >= 4 for l in longs):
            if eq:
                out.append(val)
            elif i + 1 < len(args):
                out.append(args[i + 1])
                i += 1
        elif a.startswith("-") and not a.startswith("--") and len(a) >= 2 and a[1] in shorts:
            if len(a) > 2:
                out.append(a[2:])
            elif i + 1 < len(args):
                out.append(args[i + 1])
                i += 1
        i += 1
    return out


def git_runners(sub, args, cfg, env, stubs):
    out = []
    for k, v in cfg.items():
        if RUNNER_CFG.match(k) and v:
            if k.startswith("credential."):
                if not v.startswith("!"):
                    continue
                v = v[1:]
            out.append((v + ' "$@"', []))
    for k in RUNNER_ENV:
        v = env.get(k, "")
        if v and not (RUNNER_PLAIN.match(v) and v not in stubs):
            out.append((v + ' "$@"', []))
    if sub == "rebase":
        out.extend((v, []) for v in option_values(args, ("--exec",), "x"))
    elif sub in ("difftool", "mergetool"):
        out.extend((v + ' "$@"', []) for v in option_values(args, ("--extcmd",), "x"))
    elif sub == "filter-branch":
        out.extend((v, []) for v in option_values(args, FILTER_FLAGS))
    elif sub == "bisect" and args[:1] == ["run"] and len(args) > 1:
        out.append(('"$@"', args[1:]))
    elif sub == "submodule" and "foreach" in args:
        rest = args[args.index("foreach") + 1:]
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        if rest:
            out.append((" ".join(rest), []))
    elif sub == "grep":
        out.extend((v + ' "$@"', []) for v in option_values(args, ("--open-files-in-pager",), "O"))
    elif sub in ("fetch", "pull", "push", "clone", "ls-remote"):
        out.extend((v + ' "$@"', []) for v in option_values(args, TRANSPORT_FLAGS, "u" if sub == "clone" else ""))
    return out


def refspec_dest(spec):
    spec = spec.lstrip("+")
    dst = spec.split(":", 1)[1] if ":" in spec else spec
    return dst.replace("refs/heads/", "", 1)


def push_info(args):
    flags, vals, pos = parse_opts("push", args)
    plain = "--force" in flags or "-f" in flags
    lease = "--force-with-lease" in flags
    includes = "--force-if-includes" in flags
    repo_opt = [v for k, v in vals if k == "--repo"]
    refspecs = pos[1:] if not repo_opt else pos
    plus = any(r.startswith("+") for r in refspecs)
    dests = [refspec_dest(r) for r in refspecs]
    if "--delete" in flags or "-d" in flags:
        dests = [r.replace("refs/heads/", "", 1) for r in refspecs]
    return plain, lease, includes, plus, dests


def rm_violation(argv, cwd, home):
    flags, targets, end = [], [], False
    for a in argv:
        if end:
            targets.append(a)
        elif a == "--":
            end = True
        elif a.startswith("--"):
            flags.append(a)
        elif a.startswith("-") and len(a) > 1:
            flags.extend("-" + c for c in a[1:])
        else:
            targets.append(a)
    rec = any(f in ("-r", "-R") or (len(f) > 3 and f.startswith("--rec") and "--recursive".startswith(f)) for f in flags)
    force = any(f == "-f" or (len(f) > 3 and f.startswith("--f") and "--force".startswith(f)) for f in flags)
    if not (rec and force):
        return False
    reals = []
    for t in targets:
        p = posixpath.normpath(posixpath.join(cwd, t)) if not t.startswith("/") else posixpath.normpath(t)
        if t.startswith("//") and not t.startswith("///"):
            p = "/"
        reals.append(p)
    home = posixpath.normpath(home) if home else ""
    if any(p == "/" or (home and p == home) for p in reals):
        return True
    return len([p for p in reals if p.count("/") == 1 and p != "/"]) >= 5


def has_rm_rf(argv):
    short, long_ = set(), set()
    for a in argv:
        if a == "--":
            break
        if a.startswith("--"):
            long_.add(a)
        elif a.startswith("-") and len(a) > 1:
            short.update(a[1:].lower())
    rec = "r" in short or any(len(f) > 3 and "--recursive".startswith(f) for f in long_)
    force = "f" in short or any(len(f) > 3 and "--force".startswith(f) for f in long_)
    return rec and force


class Rules:
    def __init__(self, ctx, home):
        self.ctx = ctx
        self.home = home
        self.hits = []
        self.git_alias = {}
        self.gh_alias = {}
        self.follow = []
        self.runner_seen = set()
        self.seen = set()
        self.evpaths = set()

    def hit(self, rule, kind, reason):
        k = (rule, reason)
        if k not in self.seen:
            self.seen.add(k)
            self.hits.append((rule, kind, reason))

    def text_hit(self, text, where):
        r = self.ctx.text(text, where)
        if r:
            self.hit("text-rule", r[0], r[1])

    def note_write(self, path, content):
        if GUARD_OWN.search(flat_path(path)) or (REPO_SETTINGS.search(flat_path(path)) and HOOK_KILL.search(content)):
            self.hit("guard-tamper", "ask", "this writes to the guard's own hook files")
        if CONFIG_FILE.search(path) and LOOSE_SELF_MERGE.search(content):
            self.hit("self-merge-config", "deny", "a config file now holds selfMerge")
        if path.endswith(("/.git/config", "/.gitconfig", "/gitconfig", "/git/config")):
            section = ""
            for line in content.split("\n"):
                head = re.match(r"\s*\[\s*([\w.-]+)", line)
                if head:
                    section = head.group(1).lower()
                    continue
                m = re.match(r"\s*([\w-]+)\s*=\s*(.*?)\s*$", line)
                if m and section == "alias":
                    self.git_alias[m.group(1).lower()] = m.group(2)
        elif path.endswith(("/gh/config.yml", "/gh/config.yaml")):
            block = False
            for line in content.split("\n"):
                if re.match(r"\S", line):
                    block = line.startswith("aliases:")
                    continue
                m = re.match(r"\s+([\w-]+):\s*(.*?)\s*$", line)
                if block and m:
                    self.gh_alias[m.group(1)] = m.group(2).strip("\"'")

    def check(self, call):
        name = posixpath.basename(call.name)
        argv = call.argv
        if name == "git":
            self.check_git(call, argv)
        elif name == "gh":
            self.check_gh(call, argv)
        elif name == "rm":
            if rm_violation(argv, call.cwd, self.home) or (has_rm_rf(argv) and self.rm_root_like(argv, call.cwd)):
                self.hit("destructive", "ask", "rm -rf on a root, home or whole-directory path")
        elif name == "sudo":
            self.hit("sudo", "ask", "sudo")
        elif name in ("swift", "xcodebuild", "make", "gmake"):
            heavy = self.ctx.heavy([name] + argv)
            if heavy:
                self.hit("unbounded-test", "deny", "%s does not go through capped_run.py" % heavy)
        if name in ("rm", "rsync", "cp", "mv"):
            self.empty_var_path(name, call)
        elif name == "security":
            text = " ".join(argv)
            if "dump-keychain" in argv or "claude-secret" in text or "SECRET_KEYCHAIN" in text:
                self.hit("secret-read", "deny", "security reads the Keychain")
        if name in ("wrangler", "fly", "flyctl", "vercel", "kubectl", "ssh", "mini", "npx", "pnpx", "bunx"):
            op = self.ctx.production([call.name] + argv, call.stdin or "")
            if op:
                self.hit("production-confirm", "ask", op)
            elif name == "kubectl":
                pos = [a for a in argv if not a.startswith("-")]
                if pos and pos[0] in KUBE_MUTATE and (pos[0] != "rollout" or (len(pos) > 1 and pos[1] in KUBE_ROLLOUT)):
                    self.hit("production-confirm", "ask", "kubectl " + pos[0])
            elif name == "ssh" and SERVICE_RE.search(" ".join(argv)):
                self.hit("production-confirm", "ask", "ssh remote service restart")
            elif name in ("wrangler",) and any(a in ("deploy", "publish") for a in argv):
                self.hit("production-confirm", "ask", "wrangler deploy")
            elif name in ("fly", "flyctl") and "deploy" in argv:
                self.hit("production-confirm", "ask", "fly deploy")
            elif name == "vercel" and any(a in ("--prod", "--production") for a in argv):
                self.hit("production-confirm", "ask", "vercel --prod")

    def tamper(self, name, argv, cwd):
        if name in GUARD_READERS:
            return
        ops = [a[3:] if a.startswith("of=") else a for a in argv]
        if name == "git":
            if not any(a in GUARD_GIT_WRITERS for a in ops if not a.startswith("-")):
                return
        elif name == "find":
            if not (GUARD_FIND_WRITES.intersection(ops) or any(
                    a in ("-exec", "-execdir", "-ok", "-okdir") and (i + 1 >= len(ops) or os.path.basename(ops[i + 1]) not in GUARD_READERS)
                    for i, a in enumerate(ops))):
                return
        elif name in ("sed", "gsed"):
            if not any(a == "--in-place" or a.startswith("--in-place=") or (a[:1] == "-" and a[1:2] != "-" and "i" in a) for a in ops):
                return
        elif name.startswith(("perl", "ruby")):
            if not any(a[:1] == "-" and a[1:2] != "-" and re.match(r"-[lanpwsutvT0-9]*i", a) for a in ops):
                return
        if name in GUARD_DEST_LAST:
            targets = [a.split("=", 1)[1] if a.startswith("--target-directory=") else ops[i + 1]
                       for i, a in enumerate(ops) if a.startswith("--target-directory=") or (a in ("-t", "--target-directory") and i + 1 < len(ops))]
            targets = targets or [a for a in ops if a and not a.startswith("-")][-1:]
        else:
            targets = [a.split("=", 1)[1] if a.startswith("-") and "=" in a else a for a in ops]
        for a in targets:
            if a and not a.startswith("-") and GUARD_OWN.search(flat_path(posixpath.join(cwd or "/", a))):
                self.hit("guard-tamper", "ask", "%s changes the guard's own hook files" % name)
                return

    def script_tamper(self, script, cwd):
        in_guard = bool(GUARD_OWN.search(flat_path(cwd or "/")))
        if ((in_guard or GUARD_TEXT.search(script)) and GUARD_WRITE.search(script)) or (GUARD_SETTINGS_TEXT.search(script) and HOOK_KILL.search(script)):
            self.hit("guard-tamper", "ask", "a script writes to the guard's own hook files")

    def ev_derived(self, a, n):
        return any(a == k or n == k or a.startswith(k + "/") or n.startswith(k + "/") for k in self.evpaths)

    def empty_var_path(self, name, call):
        for a, ev in zip(call.argv, call.ev):
            if a.startswith(OPAQUE) and a[1:2] == "/" and OPAQUE not in a[1:]:
                n = flat_path(a[1:])
                if n.strip("/").split("/")[0] in PROTECTED_TOP:
                    self.hit("empty-var-path", "ask", "%s %s: this path is a folder at / (an empty substitution can build it); confirm it" % (name, a[1:]))
                    return
            if not a.startswith("/"):
                continue
            if OPAQUE in a and self.opaque_tail_path(a):
                self.hit("empty-var-path", "ask", "%s %s: this path is a folder at / (a substitution builds the end of it); confirm it" % (name, a.replace(OPAQUE, "?")))
                return
            n = flat_path(a)
            top = n.strip("/").split("/")[0]
            if top in PROTECTED_TOP or top == "":
                if n == "/" or ev or self.ev_derived(a, n) or self.system_path(a, n):
                    self.hit("empty-var-path", "ask", "%s %s: this path is a folder at / (an empty variable can build it); confirm it" % (name, a))
                    return

    def opaque_tail_path(self, a):
        head = a[:a.index(OPAQUE)]
        parts = head.split("/")
        if len(parts) < 3 or parts[1] not in PROTECTED_TOP:
            return False
        m = flat_path(head) + "/"
        return not (m.startswith(SAFE_PREFIXES) or m.startswith(self.home + "/"))

    def system_path(self, a, n):
        m = n + "/" if a.endswith("/") and not n.endswith("/") else n
        return not (OPAQUE in a or n == "/" or m.startswith(SAFE_PREFIXES) or m.startswith(self.home + "/"))

    def rm_root_like(self, argv, cwd):
        for a in argv:
            if a.startswith("-"):
                continue
            if a and a.rstrip("/*") in ("", self.home):
                return True
        return False

    def check_git(self, call, argv):
        for r in resolve_git_all(argv, call.env, self.git_alias):
            self.check_git_one(call, r)

    def queue_runners(self, call, sub, args, cfg, cwd):
        merged = {**env_cfg(call.env), **cfg}
        shell_call = call if cwd == call.cwd else Call(call.name, call.argv, call.env, cwd, call.stdin, call.ev)
        for text, targs in git_runners(sub, args, merged, call.env, STUBS):
            key = (text, tuple(targs), cwd)
            if key not in self.runner_seen and len(self.runner_seen) < 256:
                self.runner_seen.add(key)
                self.follow.append((text, targs, shell_call, cfg_env(call.env, cfg)))

    def check_git_one(self, call, r):
        argv = call.argv
        sub, args, cdir, cfg = r["sub"], r["args"], r["cdir"], r["cfg"]
        if sub == "!shell":
            self.follow.append((args[0] + ' "$@"', args[1:], call, cfg_env(call.env, cfg)))
            return
        cwd = call.cwd
        for d in cdir:
            cwd = posixpath.normpath(posixpath.join(cwd, d)) if not d.startswith("/") else d
        self.queue_runners(call, sub, args, cfg, cwd)
        if sub == "config":
            flags, vals, pos = parse_opts("config", args)
            writes = any(f in flags for f in ("--unset", "--unset-all", "--add", "--replace-all", "--edit", "-e"))
            if pos and pos[0] in ("set", "unset", "edit"):
                writes = True
                pos = pos[1:]
            if len(pos) >= 2 and not any(f in flags for f in ("--get", "--get-all", "--list", "-l", "--get-regexp")):
                writes = True
            if writes and pos and SELF_MERGE.search(pos[0]):
                self.hit("self-merge-config", "deny", "git config write of selfMerge")
            if len(pos) >= 2 and pos[0].lower().startswith("alias."):
                self.git_alias[pos[0].lower()[6:]] = pos[1]
            return
        if sub in ("commit", "push", "merge", "rebase", "am"):
            if {**env_cfg(call.env), **cfg}.get("core.hookspath") in ("", "/dev/null"):
                self.hit("no-verify", "deny", "git %s with core.hooksPath turned off skips hooks" % sub)
            flags, vals, pos = parse_opts(sub, args)
            if "--no-verify" in flags or (sub == "commit" and "-n" in flags):
                self.hit("no-verify", "deny", "git %s skips hooks" % sub)
            elif any(f.startswith("?--no-ver") for f in flags):
                self.hit("no-verify", "deny", "git %s skips hooks" % sub)
            elif "?*" in flags:
                self.hit("no-verify", "ask", "git %s has an argument the guard cannot read, which could be --no-verify" % sub)
        if sub == "push":
            plain, lease, includes, plus, dests = push_info(args)
            if "?*" in parse_opts("push", args)[0]:
                self.hit("force-push", "ask", "git push has an argument the guard cannot read, which could be --force")
            forced = plain or lease or plus
            to_main = any(d in MAIN for d in dests)
            if forced and to_main:
                self.hit("force-push", "deny", "force push to main")
            elif forced and (plain or not (lease and includes)):
                self.hit("force-push", "deny", "force push without both lease flags")
            if to_main and not self.ctx.state(cwd)[1]:
                self.hit("push-main", "deny", "push to main in a team repo")
        elif sub == "reset":
            flags, vals, pos = parse_opts("reset", args)
            if "--hard" in flags:
                self.hit("destructive", "ask", "git reset --hard")
        elif sub == "clean":
            flags, vals, pos = parse_opts("clean", args)
            if ("-f" in flags or "--force" in flags) and "-n" not in flags and "--dry-run" not in flags:
                self.hit("destructive", "ask", "git clean -f")
        elif sub in ("switch", "checkout"):
            self.check_branch(sub, args, cwd)
        elif sub in ("add", "stage"):
            self.check_add(args, cwd, call.stdin or "")
        elif sub == "update-index" and any(a == "--add" or a.startswith("--cacheinfo") for a in args):
            secret = self.ctx.g.SECRET_FILES
            named = [a for a in args + (call.stdin or "").splitlines() if posixpath.basename(a.split(",")[-1]) in secret]
            if named:
                self.hit("secret-stage", "deny", "git update-index stages " + ", ".join(named[:3]))
        elif sub == "commit":
            flags, vals, pos = parse_opts("commit", args)
            for k, v in vals:
                if k in ("--message", "-m"):
                    self.text_hit(v, "commit message")
                elif k in ("--file", "-F"):
                    self.text_hit(call.stdin or "" if v == "-" else self.ctx.read(v, cwd), "commit message")

    def check_branch(self, sub, args, cwd):
        in_repo, solo, shared = self.ctx.state(cwd)
        if not (shared and not solo) or self.ctx.scratch(cwd):
            return
        flags, vals, pos = parse_opts(sub, args)
        if sub == "switch":
            if not any(f in flags for f in ("-h", "--help")):
                self.hit("branch-in-shared", "deny", "git switch in the shared checkout")
        elif any(f in flags for f in ("-b", "-B", "--orphan", "--detach")):
            self.hit("branch-in-shared", "deny", "git checkout -b in the shared checkout")
        elif pos and "--" not in args and (pos[0] in ("-", "main", "master") or pos[0].startswith("origin/") or (
                len(pos) == 1 and (self.ctx.is_branch(cwd, pos[0]) or self.ctx.is_commit_not_path(cwd, pos[0])
                                   or (BRANCH_SHAPE.match(pos[0]) and not os.path.exists(os.path.join(cwd, pos[0])))))):
            self.hit("branch-in-shared", "deny", "git checkout <branch> in the shared checkout")

    def check_add(self, args, cwd, stdin=""):
        args, dry, dynamic = self.add_args(args, cwd, stdin)
        dynamic = dynamic or any(OPAQUE in a for a in args)
        found, dyn = self.ctx.staged(cwd, args, dynamic)
        found = list(found) + self.written_stage(args, cwd)
        if found:
            self.hit("secret-stage", "ask" if dry else "deny", "git add stages " + ", ".join(found[:3]))

    def written_stage(self, args, cwd):
        paths = self.ctx.written_secrets()
        flags = [a for a in args[:args.index("--")] if a.startswith("-")] if "--" in args else [a for a in args if a.startswith("-")]
        if not paths or any(re.fullmatch(r"-[a-zA-Z]*[upie][a-zA-Z]*|--(update|patch|interactive|edit|refresh)", f) for f in flags):
            return []
        force = any(f == "--force" or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", f) for f in flags)
        live = cwd
        while live not in ("", "/") and not os.path.isdir(live):
            live = posixpath.dirname(live)
        root = self.ctx.g.git(live, "rev-parse", "--show-toplevel")
        if not root:
            return []
        root, cwd = os.path.realpath(root), os.path.realpath(cwd)
        paths = [os.path.realpath(p) for p in paths]
        flags_done = False
        specs = []
        for a in args:
            if not flags_done and a == "--":
                flags_done = True
            elif flags_done or not a.startswith("-"):
                specs.append(a)
        if not specs and any(f == "--all" or re.fullmatch(r"-[a-zA-Z]*A[a-zA-Z]*", f) for f in flags):
            specs = [root]
        hits = []
        for p in paths:
            if not (p == root or p.startswith(root + "/")) or not any(self.spec_covers(s, p, cwd) for s in specs):
                continue
            if not force and self.ctx.g.git(root, "check-ignore", "-q", "--", p) is not None:
                continue
            hits.append(posixpath.relpath(p, root))
        return sorted(hits)

    def spec_covers(self, spec, path, cwd):
        if spec.startswith(":") or OPAQUE in spec:
            return True
        a = posixpath.normpath(posixpath.join(cwd, spec))
        return path == a or path.startswith(a.rstrip("/") + "/") or any(c in a for c in "*?[") and fnmatch.fnmatchcase(path, a)

    def add_args(self, args, cwd, stdin):
        out, dry, dynamic, src, nul, i = [], False, False, None, False, 0
        while i < len(args):
            a = args[i]
            i += 1
            if a == "--":
                out.extend(args[i - 1:])
                break
            if a == "--dry-run":
                dry = True
            elif a == "--pathspec-file-nul":
                nul = True
            elif a == "--pathspec-from-file":
                src = args[i] if i < len(args) else ""
                i += 1
            elif a.startswith("--pathspec-from-file="):
                src = a.partition("=")[2]
            elif a.startswith("-") and not a.startswith("--") and "n" in a:
                dry = True
                rest = a.replace("n", "")
                if rest != "-":
                    out.append(rest)
            else:
                out.append(a)
        if src is not None:
            text = stdin if src == "-" else self.ctx.file_text(src, cwd)
            if text is None or OPAQUE in text or '"' in text:
                dynamic = True
            else:
                out.append("--")
                out.extend(x for x in text.split("\0" if nul else "\n") if x)
        return out, dry, dynamic

    def gh_resolve(self, argv, depth=0):
        pos = [a for a in argv if not a.startswith("-")]
        if pos and pos[0] in self.gh_alias and pos[0] not in GH_BUILTINS and depth < 6:
            i = argv.index(pos[0])
            out = []
            for exp in readings(self.gh_alias[pos[0]]):
                if exp.startswith("!"):
                    found = [["!shell", exp[1:]] + argv[i + 1:]]
                else:
                    found = self.gh_resolve(split_words(exp) + argv[i + 1:], depth + 1)
                out.extend(f for f in found if f not in out)
            return out
        return [argv]

    def gh_texts(self, args, call):
        texts, files = [], []
        i, n = 0, len(args)
        while i < n:
            a = args[i]
            key, eq, val = a.partition("=")
            if a.startswith("--") and key in ("--title", "--body", "--body-file", "--message", "--comment"):
                v = val if eq else (args[i + 1] if i + 1 < n else "")
                if not eq:
                    i += 1
                if key == "--body-file":
                    (texts.append(call.stdin or "") if v == "-" else files.append(v))
                else:
                    texts.append(v)
            elif not a.startswith("--") and a[:2] in ("-t", "-b", "-F", "-m"):
                v = a[2:] if len(a) > 2 else (args[i + 1] if i + 1 < n else "")
                if len(a) == 2:
                    i += 1
                if a[:2] == "-F":
                    (texts.append(call.stdin or "") if v == "-" else files.append(v))
                else:
                    texts.append(v)
            i += 1
        texts.extend(self.ctx.read(f, call.cwd) for f in files)
        return texts

    def check_gh(self, call, argv):
        for argv2 in self.gh_resolve(argv):
            self.check_gh_one(call, argv2)

    def check_gh_one(self, call, argv2):
        if argv2 and argv2[0] == "!shell":
            self.follow.append((argv2[1] + ' "$@"', argv2[2:], call, {}))
            return
        pos = [a for a in argv2 if not a.startswith("-")]
        if len(pos) >= 4 and pos[0] == "alias" and pos[1] == "set":
            shell = any(a == "--shell" or (a.startswith("-") and not a.startswith("--") and "s" in a[1:]) for a in argv2)
            self.gh_alias[pos[2]] = ("!" if shell and not pos[3].startswith("!") else "") + pos[3]
        if len(pos) >= 2 and pos[0] in ("pr", "issue") and pos[1] in ("create", "edit", "comment", "review"):
            where = "PR text" if pos[0] == "pr" else "issue text"
            for t in self.gh_texts(argv2, call):
                self.text_hit(t, where)
        if len(pos) >= 2 and pos[0] == "pr" and pos[1] == "create":
            j = argv2.index("create")
            r = self.ctx.pr_create(argv2[j + 1:], call.cwd, call.stdin or "")
            if r:
                self.hit("pr-body", r[0], r[1])
        merge = pos[:2] == ["pr", "merge"] or (pos[:1] == ["api"] and any(MERGE_API.search(a) for a in argv2))
        if not merge and pos[:1] == ["api"]:
            joined = " ".join(argv2)
            merge = bool(re.search(r"/merge\b", joined) and re.search(r"(?:-X|--method)[ =]?PUT", joined, re.I))
        if merge:
            r = self.ctx.merge(call.cwd)
            if r:
                self.hit("merge-own", r[0], r[1])
