#!/usr/bin/env python3
import argparse
import bisect
import fcntl
import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import reaper_policy as policy  # noqa: E402

HELP = """Delete disk the writers on this machine leave behind, by the table in reaper_policy.py.

Dry run by default: prints every path it would delete with size, rule and age. --apply deletes and
writes one JSON line per deletion to the log. A worktree with commits on no remote is pushed to
origin as refs/heads/wip/<branch> first; one with uncommitted tracked changes or untracked files that
are not ignored is kept. Symlinks are never followed. A path a live process has as cwd or open, or
that is named in a live process command line, is kept. Any other folder is deleted only after the
uncommitted edits and unpushed commits of the git checkouts in it are saved under <state>/saved
(edits.patch, staged.patch, commits.bundle, record.json; kept 30 days). It is kept when that fails, is
too big, or a checkout has a stash. Checkouts with no remote, or a remote in a temp folder, are test
fixtures and are not saved. Targets on /Volumes are opened only with
--volumes, and never when REAPER_NO_VOLUMES is set (the launchd job sets it: it has no stable Full
Disk Access grant, so an open there raises the Removable Volumes stall)."""

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BOOTSTRAP_LINKS = ("node_modules", ".venv")
GIT_TIMEOUT = 120
GIT_HIJACK = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR", "GIT_PREFIX")
SAVE_CAP = 200 * 1024 * 1024
SAVE_GIT = ("git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.splitIndex=false",
            "-c", "core.untrackedCache=false")


class Env:
    def __init__(self, home=None, tmpdir=None, uid=None, now=None, volumes="/Volumes", systmp="/private/tmp",
                 allow_volumes=False, apply=False, sessions_dir=None, state_dir=None, run=None,
                 ttl_override=None, repo=None):
        self.home = home or os.path.expanduser("~")
        self.tmpdir = (tmpdir or os.environ.get("TMPDIR") or "/tmp").rstrip("/") or "/tmp"
        self.uid = os.getuid() if uid is None else uid
        self.now = time.time() if now is None else now
        self.volumes = volumes.rstrip("/")
        self.systmp = systmp.rstrip("/")
        self.volume_prefixes = (self.volumes + "/",)
        self.allow_volumes = allow_volumes
        self.apply = apply
        self.sessions_dir = sessions_dir or os.path.join(self.home, ".claude", "sessions")
        self.state_dir = state_dir or os.path.join(self.home, ".local", "state", "reaper")
        self.run = run or run_command
        self.ttl_override = ttl_override
        self.repo = repo
        self.repo_root = os.path.dirname(repo) if repo else None
        self.temp_roots = (self.tmpdir, self.systmp, self.volumes + "/Data/agent-tmp", "/tmp", "/private/tmp",
                           "/var/folders", "/private/var/folders")
        self.live = None
        self.session_ids = None
        self.session_cwds = None

    def log_path(self):
        return os.path.join(self.state_dir, "reaper.jsonl")


def run_command(cmd, cwd=None, timeout=GIT_TIMEOUT, extra=None, data=""):
    env = {k: v for k, v in os.environ.items() if k not in GIT_HIJACK}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}, **(extra or {}))
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env,
                           input=data, errors="replace")
    except subprocess.TimeoutExpired:
        return 124, "timed out after %ds" % timeout
    except OSError as e:
        return 127, str(e)
    return p.returncode, p.stdout if p.returncode == 0 else (p.stderr or p.stdout)


class LiveSet:
    def __init__(self, paths, cmdtext):
        self.paths = sorted(set(paths))
        self.cmdtext = cmdtext

    @classmethod
    def scan(cls, run):
        rc, out = run(["lsof", "-nP", "-w", "-F", "n"], timeout=300)
        paths = [line[1:] for line in out.splitlines() if line.startswith("n/")] if rc in (0, 1) else []
        rc, cmds = run(["ps", "-axo", "command="], timeout=60)
        return cls(paths, cmds if rc == 0 else "")

    def touches(self, *candidates):
        for c in candidates:
            i = bisect.bisect_left(self.paths, c)
            if i < len(self.paths) and self.paths[i] == c:
                return True
            j = bisect.bisect_left(self.paths, c + "/")
            if j < len(self.paths) and self.paths[j].startswith(c + "/"):
                return True
            if c in self.cmdtext:
                return True
        return False


class Cand:
    def __init__(self, rule, path, st, env):
        self.rule = rule
        self.path = path
        self.name = os.path.basename(path)
        self.st = st
        self.env = env
        self.canon = os.path.join(os.path.realpath(os.path.dirname(path)), self.name)
        self._measure = None
        self._gitdir = False

    def measure(self):
        if self._measure is None:
            self._measure = measure(self.path)
        return self._measure

    def gitdir(self):
        if self._gitdir is False:
            self._gitdir = read_gitdir(self.path)
        return self._gitdir


class Decision:
    def __init__(self, rule, path, action, reason="", nbytes=0, age_days=0.0, wip=None, files=0, saved=()):
        self.rule = rule
        self.path = path
        self.action = action
        self.reason = reason
        self.bytes = nbytes
        self.age_days = age_days
        self.wip = wip
        self.files = files
        self.saved = saved

    def row(self):
        r = {"rule": self.rule, "path": self.path, "action": self.action, "bytes": self.bytes,
             "age_days": round(self.age_days, 2)}
        if self.reason:
            r["reason"] = self.reason
        if self.wip:
            r["wip_ref"] = self.wip
        if self.saved:
            r["would_save" if self.action == "would-delete" else "saved"] = list(self.saved)
        return r


def measure(path):
    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0.0, 0, []
    if not stat.S_ISDIR(st.st_mode):
        return st.st_blocks * 512, st.st_mtime, 1, []
    total, newest, files, seen = st.st_blocks * 512, st.st_mtime, 1, set()
    stack, checkouts = [path], []
    while stack:
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                files += 1
                if e.name == ".git":
                    checkouts.append(cur)
                if s.st_mtime > newest:
                    newest = s.st_mtime
                if s.st_nlink > 1:
                    key = (s.st_dev, s.st_ino)
                    if key in seen:
                        continue
                    seen.add(key)
                total += s.st_blocks * 512
                if stat.S_ISDIR(s.st_mode):
                    stack.append(e.path)
    return total, newest, files, checkouts


def on_volume(path, env):
    parts = [p for p in path.split("/") if p]
    cur = "/"
    for _ in range(40):
        for prefix in env.volume_prefixes:
            if (cur.rstrip("/") + "/").startswith(prefix):
                return True
        if not parts:
            return False
        nxt = os.path.join(cur, parts.pop(0))
        if any((nxt.rstrip("/") + "/").startswith(p) for p in env.volume_prefixes):
            return True
        try:
            st = os.lstat(nxt)
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode):
            target = os.readlink(nxt)
            nxt = target if target.startswith("/") else os.path.normpath(os.path.join(cur, target))
            parts = [p for p in nxt.split("/") if p] + parts
            cur = "/"
            continue
        cur = nxt
    return False


def expand(template, env):
    if "{repo}" in template:
        if not env.repo_root:
            return None
        template = template.replace("{repo}", env.repo_root)
    s = (template.replace("{tmpdir}", env.tmpdir).replace("{home}", env.home)
         .replace("{uid}", str(env.uid))
         .replace("{volumes}", env.volumes).replace("{systmp}", env.systmp).replace("{state}", env.state_dir))
    return os.path.normpath(s)


def has_glob(s):
    return any(c in s for c in "*?[")


def list_dir(path):
    try:
        with os.scandir(path) as it:
            return [(e.name, e.path) for e in it]
    except OSError:
        return []


def expand_glob(pattern, env):
    bases = ["/"]
    for comp in [c for c in pattern.split("/") if c]:
        nxt = []
        for base in bases:
            names = [n for n, _ in list_dir(base) if fnmatch.fnmatchcase(n, comp)] if has_glob(comp) else [comp]
            for n in names:
                p = os.path.join(base, n)
                if on_volume(p, env) and not env.allow_volumes:
                    continue
                if os.path.lexists(p):
                    nxt.append(p)
        bases = nxt
    return sorted(bases)


def candidates(rule, env):
    for template in rule.roots:
        expanded = expand(template, env)
        if expanded is None:
            continue
        for root in expand_glob(expanded, env):
            level = [root]
            for depth in range(1, rule.depth + 1):
                nxt = []
                for d in level:
                    for name, p in list_dir(d):
                        if depth < rule.depth:
                            try:
                                if stat.S_ISDIR(os.lstat(p).st_mode):
                                    nxt.append(p)
                            except OSError:
                                pass
                        elif any(fnmatch.fnmatchcase(name, pat) for pat in rule.names) and not any(
                                fnmatch.fnmatchcase(name, x) for x in rule.exclude):
                            nxt.append(p)
                level = nxt
            for p in level:
                yield p


def read_gitdir(path):
    dotgit = os.path.join(path, ".git")
    try:
        st = os.lstat(dotgit)
        if not stat.S_ISREG(st.st_mode):
            return None
        with open(dotgit) as f:
            first = f.readline().strip()
    except OSError:
        return None
    if not first.startswith("gitdir:"):
        return None
    gd = first[7:].strip()
    return gd if os.path.isabs(gd) else os.path.normpath(os.path.join(path, gd))


def common_dir(gitdir):
    try:
        with open(os.path.join(gitdir, "commondir")) as f:
            rel = f.read().strip()
    except OSError:
        return None
    return os.path.normpath(os.path.join(gitdir, rel))


def worktree_activity(cand):
    newest = cand.st.st_mtime
    gd = cand.gitdir()
    if gd:
        for rel in ("HEAD", "logs/HEAD"):
            try:
                newest = max(newest, os.lstat(os.path.join(gd, rel)).st_mtime)
            except OSError:
                pass
    return newest


def live(env):
    if env.live is None:
        env.live = LiveSet.scan(env.run)
    return env.live


def live_sessions(env):
    if env.session_ids is None:
        ids, cwds = set(), []
        for name, p in list_dir(env.sessions_dir):
            if not name.endswith(".json"):
                continue
            try:
                with open(p) as f:
                    d = json.load(f)
                pid = int(d.get("pid", 0))
                if pid <= 0:
                    continue
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            except PermissionError:
                pass
            except (OSError, ValueError, TypeError):
                continue
            if d.get("sessionId"):
                ids.add(d["sessionId"])
            if d.get("cwd"):
                cwds.append(d["cwd"])
        ids.update(UUID.findall(live(env).cmdtext))
        env.session_ids, env.session_cwds = ids, cwds
    return env.session_ids, env.session_cwds


def check_owned(c):
    return None if c.st.st_uid == c.env.uid else "owned by another user"


def check_not_open(c):
    if live(c.env).touches(c.canon, c.path):
        return "in use: a live process has it as cwd, open, or in its command line"
    return None


def check_session_idle(c):
    ids, _ = live_sessions(c.env)
    if c.name in ids:
        return "live claude session %s" % c.name
    if stat.S_ISDIR(c.st.st_mode):
        for child_name, _ in list_dir(c.path):
            if child_name in ids:
                return "live claude session %s" % child_name
    return None


def check_empty_dir(c):
    if not stat.S_ISDIR(c.st.st_mode):
        return "not a directory"
    return "not empty" if list_dir(c.path) else None


def check_session_cwd_idle(c):
    _, cwds = live_sessions(c.env)
    for cwd in cwds:
        if cwd == c.canon or cwd == c.path or cwd.startswith(c.canon + "/") or cwd.startswith(c.path + "/"):
            return "live claude session works inside it"
    return None


def disposable_dirs(c):
    spec = os.path.join(c.path, ".worktree-disposable")
    if not os.path.isfile(spec):
        return set()
    rc, _ = c.env.run(["git", "ls-files", "--error-unmatch", ".worktree-disposable"], cwd=c.path)
    if rc != 0:
        return set()
    entries = set()
    try:
        with open(spec) as f:
            for line in f:
                raw = line.split("#", 1)[0].strip().rstrip("/")
                if not raw or raw.startswith("/") or ".." in raw.split("/"):
                    continue
                entries.add(os.path.normpath(raw))
    except OSError:
        return set()
    return entries


def is_disposable_ignored(c, rel, disp):
    if not disp:
        return False
    norm = os.path.normpath(rel)
    if norm not in disp:
        return False
    rc, _ = c.env.run(["git", "check-ignore", "-q", "--", norm], cwd=c.path)
    return rc == 0


def check_no_nested_git(c):
    disp = disposable_dirs(c)
    stack = [(c.path, 0)]
    while stack:
        cur, depth = stack.pop()
        for name, p in list_dir(cur):
            if name == ".git":
                if depth == 0 and c.gitdir():
                    continue
                return "contains a git checkout (%s): kept, review by hand" % os.path.relpath(p, c.path)
            if depth < 3 and name != "node_modules":
                rel = os.path.relpath(p, c.path)
                if is_disposable_ignored(c, rel, disp):
                    continue
                try:
                    if stat.S_ISDIR(os.lstat(p).st_mode):
                        stack.append((p, depth + 1))
                except OSError:
                    pass
    return None


def check_worktree_linked(c):
    return None if c.gitdir() and os.path.isdir(c.gitdir()) else "not a linked git worktree"


def check_worktree_unlocked(c):
    lock = os.path.join(c.gitdir(), "locked")
    if os.path.exists(lock):
        try:
            with open(lock) as f:
                why = f.read().strip()
        except OSError:
            why = ""
        return "locked%s" % (": " + why if why else "")
    return None


def check_worktree_clean(c):
    rc, out = c.env.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=normal"], cwd=c.path)
    if rc != 0:
        return "git status failed: %s" % out.strip()[:80]
    left = []
    entries = out.split("\0")
    i = 0
    while i < len(entries):
        e = entries[i]
        i += 1
        if not e:
            continue
        code, f = e[:2], e[3:]
        if code[0] in "RC":
            i += 1
        if code == "??" and os.path.basename(f.rstrip("/")) in BOOTSTRAP_LINKS and os.path.islink(os.path.join(c.path, f.rstrip("/"))):
            continue
        left.append(f)
    if left:
        return "uncommitted work: %d paths (%s)" % (len(left), ", ".join(left[:3]))
    return None


CHECKS = {
    "owned": check_owned,
    "not_open": check_not_open,
    "session_idle": check_session_idle,
    "session_cwd_idle": check_session_cwd_idle,
    "no_nested_git": check_no_nested_git,
    "empty_dir": check_empty_dir,
    "worktree_linked": check_worktree_linked,
    "worktree_unlocked": check_worktree_unlocked,
    "worktree_clean": check_worktree_clean,
}


def wip_ref(c):
    rc, branch = c.env.run(["git", "symbolic-ref", "-q", "--short", "HEAD"], cwd=c.path)
    branch = branch.strip() if rc == 0 else ""
    if not branch:
        rc, sha = c.env.run(["git", "rev-parse", "--short", "HEAD"], cwd=c.path)
        branch = "detached-%s" % (sha.strip() if rc == 0 else "unknown")
    return "refs/heads/" + (branch if branch.startswith("wip/") else "wip/" + branch)


def prepare_worktree(c):
    rc, out = c.env.run(["git", "rev-list", "--count", "HEAD", "--not", "--remotes"], cwd=c.path)
    if rc != 0:
        return None, "git rev-list failed: %s" % out.strip()[:80]
    if int(out.strip() or 0) == 0:
        return None, None
    rc, _ = c.env.run(["git", "remote", "get-url", "origin"], cwd=c.path)
    if rc != 0:
        return None, "%s commits on no remote and no origin to push them to" % out.strip()
    ref = wip_ref(c)
    if not c.env.apply:
        return ref, None
    rc, out = c.env.run(["git", "push", "-q", "origin", "HEAD:" + ref], cwd=c.path)
    if rc != 0:
        return None, "push to %s failed: %s" % (ref, out.strip()[:100])
    return ref, None


class SaveError(OSError):
    pass


class Checkout:
    def __init__(self, top, gitdir, common, owned, remotes):
        self.top = top
        self.gitdir = gitdir
        self.common = common
        self.owned = owned
        self.remotes = remotes
        self.head = self.base = None
        self.revs = []
        self.paths = []
        self.hidden = []
        self.staged_differs = False
        self.commits = self.bytes = 0


def inside(path, roots):
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def read_remotes(common):
    remotes, name = {}, None
    try:
        with open(os.path.join(common, "config"), errors="replace") as f:
            lines = f.read().splitlines()
    except (FileNotFoundError, NotADirectoryError):
        return remotes
    for text in lines:
        section = re.match(r"\s*\[([^\]]*)\](.*)", text)
        if section:
            remote = re.fullmatch(r'remote\s+"(.*)"', section.group(1).strip(), re.I)
            name, text = remote and remote.group(1), section.group(2)
        url = re.match(r"\s*url\s*=\s*(.*)", text, re.I)
        if name and url:
            remotes.setdefault(name, url.group(1).strip().strip('"'))
    return remotes


def local_remote(url, top):
    if url.startswith("file://"):
        return os.path.normpath(url[7:])
    if re.match(r"[^/]*:", url):
        return None
    return os.path.normpath(os.path.join(top, os.path.expanduser(url)))


def closed_volume(path, env):
    return not env.allow_volumes and on_volume(path, env)


def read_checkout(top, c):
    dotgit = os.path.join(top, ".git")
    linked = read_gitdir(top)
    gitdir = linked or dotgit
    if closed_volume(gitdir, c.env):
        raise SaveError("git dir of %s is on a volume this run may not open" % top)
    temp = c.env.temp_roots + (c.canon, c.path)
    if not os.path.isdir(gitdir):
        if linked and not inside(gitdir, temp):
            raise SaveError("git dir of %s is gone: %s" % (top, gitdir))
        return None
    common = os.path.realpath(common_dir(gitdir) or gitdir)
    owned = inside(common, (c.canon,))
    remotes = read_remotes(common)
    local = [local_remote(url, top) for url in remotes.values()]
    if all(p and inside(p, temp) for p in local) and inside(common, temp):
        return None
    return Checkout(top, gitdir, common, owned, remotes)


def save_git(c, co, *args, **kw):
    rc, out = c.env.run([*SAVE_GIT, "--git-dir", co.gitdir, "--work-tree", co.top, *args], cwd=co.top,
                        extra=dict({"GIT_NO_LAZY_FETCH": "1"}, **kw.get("extra", {})), data=kw.get("data", ""))
    if rc != 0 and not kw.get("may_fail"):
        raise SaveError("git %s failed in %s: %s" % (args[0], co.top, out.strip()[:120]))
    return out if rc == 0 else ""


def safe_remotes(c, co):
    temp = c.env.temp_roots + (c.canon, c.path)
    for name, url in co.remotes.items():
        p = local_remote(url, co.top)
        if p is None or not (inside(p, temp) or closed_volume(p, c.env)) and os.path.isdir(p):
            yield name


def outside_worktree(c, co):
    for _, meta in list_dir(os.path.join(co.common, "worktrees")):
        try:
            with open(os.path.join(meta, "gitdir")) as f:
                link = os.path.normpath(os.path.join(meta, f.read().strip()))
        except FileNotFoundError:
            continue
        if inside(link, (c.canon, c.path)):
            continue
        if closed_volume(link, c.env):
            return link
        if os.path.lexists(link) and not inside(os.path.realpath(link), (c.canon,)):
            return link
    return None


def unreadable(err):
    raise SaveError("cannot read %s" % err.filename)


def plan_checkout(c, co, whole_repo):
    for _ in os.walk(co.top, onerror=unreadable):
        pass
    co.head = save_git(c, co, "rev-parse", "-q", "--verify", "HEAD^{commit}", may_fail=True).strip()
    co.base = co.head or save_git(c, co, "hash-object", "-t", "tree", "--stdin").strip()
    head = ["HEAD"] if co.head else []
    if whole_repo:
        if save_git(c, co, "rev-parse", "-q", "--verify", "refs/stash", may_fail=True).strip():
            raise SaveError("%s has a git stash: review by hand" % co.top)
        other = outside_worktree(c, co)
        if other:
            raise SaveError("%s is the repo of a linked worktree outside this folder: %s" % (co.top, other))
        co.revs = head + ["--branches", "--not"] + ["--remotes=" + n for n in safe_remotes(c, co)]
    elif head:
        co.revs = head + ["--not", "--branches"] + (
            ["--remotes=" + n for n in safe_remotes(c, co)] if co.owned else ["--remotes"])
    if co.revs:
        co.commits = int(save_git(c, co, "rev-list", "--count", *co.revs))
    if co.commits:
        co.bytes += int(save_git(c, co, "rev-list", "--disk-usage", "--objects", *co.revs))
    out = save_git(c, co, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames",
                   "--ignore-submodules=dirty")
    entries = [e for e in out.split("\0") if e]
    flagged = [e for e in save_git(c, co, "ls-files", "-v", "-z").split("\0") if e[:1] == "S" or e[:1].islower()]
    co.hidden = [e[2:] for e in flagged if os.path.lexists(os.path.join(co.top, e[2:]))]
    co.paths = sorted({e[3:] for e in entries} | set(co.hidden))
    co.staged_differs = bool(co.hidden) or any(e[0] in "MAT" and e[1] in "MDT" for e in entries)
    for p in co.paths:
        try:
            co.bytes += os.lstat(os.path.join(co.top, p)).st_size
        except OSError:
            pass
    if co.paths:
        attrs = save_git(c, co, "check-attr", "-z", "--stdin", "filter", data="\0".join(co.paths) + "\0").split("\0")
        filtered = [p for p, v in zip(attrs[::3], attrs[2::3]) if v not in ("unspecified", "unset")]
        if filtered:
            raise SaveError("%s has edits behind a git filter such as LFS: %s" % (co.top, filtered[0]))


def write_patch(c, co, dest, extra):
    want = save_git(c, co, "write-tree", extra=extra).strip()
    if want == save_git(c, co, "rev-parse", co.base + "^{tree}", extra=extra).strip():
        return
    save_git(c, co, "diff-index", "--cached", "-p", "--binary", "--full-index", "--no-ext-diff", "--no-textconv",
             "--no-renames", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", "--submodule=short",
             "--ignore-submodules=none", "--output=" + dest, co.base, extra=extra)
    check = dict(extra, GIT_INDEX_FILE=extra["GIT_INDEX_FILE"] + ".check")
    save_git(c, co, "read-tree", co.base, extra=check)
    save_git(c, co, "apply", "--cached", "--whitespace=nowarn", dest, extra=check)
    if save_git(c, co, "write-tree", extra=check).strip() != want:
        raise SaveError("the patch of %s does not give the edits back" % co.top)


def write_checkout(c, co, dest):
    work = os.path.join(dest, "work")
    os.makedirs(os.path.join(work, "objects"))
    objects = os.path.join(co.common, "objects")
    extra = {"GIT_INDEX_FILE": os.path.join(work, "index"), "GIT_OBJECT_DIRECTORY": os.path.join(work, "objects"),
             "GIT_ALTERNATE_OBJECT_DIRECTORIES": '"%s"' % objects.replace("\\", "\\\\").replace('"', '\\"')}
    if co.paths:
        index = os.path.join(co.gitdir, "index")
        if os.path.exists(index):
            shutil.copy2(index, extra["GIT_INDEX_FILE"])
        if co.staged_differs:
            write_patch(c, co, os.path.join(dest, "staged.patch"), extra)
        for flag in ("--no-skip-worktree", "--no-assume-unchanged"):
            if co.hidden:
                save_git(c, co, "update-index", flag, "-z", "--stdin", extra=extra, data="\0".join(co.hidden) + "\0")
        save_git(c, co, "add", "-A", "--sparse", "--", ".", extra=extra)
        write_patch(c, co, os.path.join(dest, "edits.patch"), extra)
    if co.commits:
        bundle = os.path.join(dest, "commits.bundle")
        save_git(c, co, "bundle", "create", "-q", bundle, *co.revs)
        save_git(c, co, "bundle", "unbundle", bundle, extra=extra)
    shutil.rmtree(work)
    shallow = []
    if os.path.exists(os.path.join(co.common, "shallow")):
        with open(os.path.join(co.common, "shallow")) as f:
            shallow = f.read().split()
    url = co.remotes.get("origin") or next(iter(co.remotes.values()), "")
    with open(os.path.join(dest, "record.json"), "w") as f:
        json.dump({"path": co.top, "origin": re.sub(r"://[^/@]*@", "://", url), "base": co.head,
                   "paths": co.paths, "commits": co.commits, "shallow": shallow}, f, indent=1, sort_keys=True)


def save_git_work(c, tops):
    todo, repos = [], set()
    for top in sorted(tops):
        co = read_checkout(top, c)
        if co:
            plan_checkout(c, co, co.owned and co.common not in repos)
            repos.add(co.common)
            if co.paths or co.commits:
                todo.append(co)
    if not todo:
        return ()
    total = sum(co.bytes for co in todo)
    if total > SAVE_CAP:
        raise SaveError("%s to save is above the %s cap" % (human(total), human(SAVE_CAP)))
    if not c.env.apply:
        return tuple("%s (%d paths, %d commits)" % (co.top, len(co.paths), co.commits) for co in todo)
    root = os.path.join(c.env.state_dir, "saved")
    os.makedirs(root, mode=0o700, exist_ok=True)
    part = tempfile.mkdtemp(prefix=".partial-", dir=root)
    try:
        for i, co in enumerate(todo):
            write_checkout(c, co, os.path.join(part, str(i)))
        size = measure(part)[0]
        if size > SAVE_CAP:
            raise SaveError("%s saved is above the %s cap" % (human(size), human(SAVE_CAP)))
        final = os.path.join(root, "%s-%s-%s" % (time.strftime("%Y%m%d-%H%M%S", time.localtime(c.env.now)),
                                                 c.name[:80], part.rsplit("-", 1)[1]))
        os.rename(part, final)
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)
        raise
    return tuple(os.path.join(final, str(i)) for i in range(len(todo)))


def remove_tree(path):
    def onerror(func, p, exc):
        try:
            os.chmod(os.path.dirname(p), 0o700)
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            raise exc[1]
    st = os.lstat(path)
    if stat.S_ISDIR(st.st_mode):
        shutil.rmtree(path, onerror=onerror)
    else:
        os.unlink(path)


def remove_worktree(c):
    gd = c.gitdir()
    cd = common_dir(gd) if gd else None
    if not cd:
        raise OSError("no common dir for %s" % c.path)
    disp = disposable_dirs(c)
    for rel in sorted(disp):
        if is_disposable_ignored(c, rel, disp):
            target = os.path.join(c.path, rel)
            if os.path.lexists(target):
                remove_tree(target)
    rc, out = c.env.run(["git", "--git-dir", cd, "worktree", "remove", "--force", c.path])
    if rc != 0:
        raise OSError("git worktree remove failed: %s" % out.strip()[:120])
    if os.path.lexists(c.path):
        remove_tree(c.path)
        c.env.run(["git", "--git-dir", cd, "worktree", "prune"])


def append_log(env, row):
    os.makedirs(env.state_dir, exist_ok=True)
    row = dict(row, ts=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(env.now)))
    with open(env.log_path(), "a") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def evaluate(rule, path, env):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return Decision(rule.id, path, "keep", "symlink, never followed")
    kind = "dir" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "other"
    if kind not in rule.kinds:
        return None
    c = Cand(rule, path, st, env)
    ttl = rule.ttl_days if env.ttl_override is None or rule.group == "saved" else env.ttl_override
    cutoff = env.now - ttl * 86400
    newest = worktree_activity(c) if rule.age == "worktree" else st.st_mtime
    if newest > cutoff:
        return Decision(rule.id, path, "keep", "young", age_days=(env.now - newest) / 86400)
    for name in rule.checks:
        why = CHECKS[name](c)
        if why:
            return Decision(rule.id, path, "keep", why, age_days=(env.now - newest) / 86400)
    wip = None
    if rule.remover == "worktree":
        wip, why = prepare_worktree(c)
        if why:
            return Decision(rule.id, path, "keep", why, age_days=(env.now - newest) / 86400)
    nbytes, deep_newest, files, checkouts = c.measure()
    if rule.age == "deep":
        newest = max(newest, deep_newest)
        if newest > cutoff:
            return Decision(rule.id, path, "keep", "young", age_days=(env.now - newest) / 86400)
    saved = ()
    if rule.remover == "tree" and checkouts:
        try:
            saved = save_git_work(c, checkouts)
        except (OSError, ValueError) as e:
            d = Decision(rule.id, path, "keep", "git work not saved: %s" % str(e)[:300],
                         age_days=(env.now - newest) / 86400)
            if env.apply:
                append_log(env, d.row())
            return d
    d = Decision(rule.id, path, "would-delete", nbytes=nbytes, age_days=(env.now - newest) / 86400,
                 wip=wip, files=files, saved=saved)
    if not env.apply:
        return d
    try:
        if rule.remover == "worktree":
            remove_worktree(c)
        else:
            remove_tree(path)
    except OSError as e:
        d.action, d.reason = "error", str(e)[:200]
        append_log(env, d.row())
        return d
    d.action = "deleted"
    append_log(env, d.row())
    return d


def common_of(path):
    gd = read_gitdir(path)
    cd = common_dir(gd) if gd else None
    return os.path.realpath(cd) if cd else None


def run_rules(env, rules, only=None, on_decision=None):
    decisions, claimed = [], set()
    for rule in rules:
        if only and rule.id not in only and rule.group not in only:
            continue
        roots = [x for x in (expand(r, env) for r in rule.roots) if x]
        if roots and any(on_volume(r, env) for r in roots) and not env.allow_volumes:
            d = Decision(rule.id, roots[0], "skip", "volume target, not opened (needs --volumes, never from launchd)")
            decisions.append(d)
            if on_decision:
                on_decision(d)
            continue
        for path in candidates(rule, env):
            if path in claimed:
                continue
            claimed.add(path)
            if env.repo and rule.remover == "worktree" and common_of(path) != env.repo:
                continue
            d = evaluate(rule, path, env)
            if d:
                decisions.append(d)
                if on_decision:
                    on_decision(d)
    return decisions


def human(n):
    for unit in ("B", "K", "M", "G", "T"):
        if n < 1024 or unit == "T":
            return ("%d%s" % (n, unit)) if unit == "B" else "%.1f%s" % (n, unit)
        n /= 1024.0


def line(d):
    if d.action in ("would-delete", "deleted", "error"):
        extra = " wip=%s" % d.wip if d.wip else ""
        extra += " %s=%s" % ("would-save" if d.action == "would-delete" else "saved", "; ".join(d.saved)) if d.saved else ""
        extra += " ERROR %s" % d.reason if d.action == "error" else ""
        return "%-12s %8s  %-16s age=%5.1fd  %s%s" % (d.action, human(d.bytes), d.rule, d.age_days, d.path, extra)
    return "%-12s %8s  %-16s age=%5.1fd  %s  (%s)" % (d.action, "-", d.rule, d.age_days, d.path, d.reason)


def summarize(decisions, rules):
    rows = []
    for rule in rules:
        mine = [d for d in decisions if d.rule == rule.id]
        if not mine:
            continue
        gone = [d for d in mine if d.action in ("would-delete", "deleted")]
        rows.append({"rule": rule.id, "ttl_days": rule.ttl_days, "delete": len(gone),
                     "bytes": sum(d.bytes for d in gone),
                     "young": sum(1 for d in mine if d.action == "keep" and d.reason == "young"),
                     "kept": sum(1 for d in mine if d.action == "keep" and d.reason != "young"),
                     "skipped": sum(1 for d in mine if d.action == "skip"),
                     "errors": sum(1 for d in mine if d.action == "error")})
    return rows


def print_summary(rows, apply):
    verb = "deleted" if apply else "would delete"
    print("%-16s %6s %-13s %8s %8s %7s" % ("rule", "ttl_d", verb, "bytes", "young", "kept"))
    for r in rows:
        print("%-16s %6g %-13d %8s %8d %7d%s%s" % (
            r["rule"], r["ttl_days"], r["delete"], human(r["bytes"]), r["young"], r["kept"],
            "  skipped (volume)" if r["skipped"] else "", "  ERRORS %d" % r["errors"] if r["errors"] else ""))
    print("%-16s %6s %-13d %8s" % ("TOTAL", "", sum(r["delete"] for r in rows),
                                   human(sum(r["bytes"] for r in rows))))


def validate(rules):
    problems, seen = [], set()
    for r in rules:
        if r.id in seen:
            problems.append("duplicate id %s" % r.id)
        seen.add(r.id)
        if not r.ttl_days > 0:
            problems.append("%s: ttl_days must be above 0" % r.id)
        if not r.roots or not r.names:
            problems.append("%s: roots and names are required" % r.id)
        for n in r.checks:
            if n not in CHECKS:
                problems.append("%s: unknown check %s" % (r.id, n))
        for n in r.names:
            if "/" in n:
                problems.append("%s: name pattern %r has a slash" % (r.id, n))
        for root in r.roots:
            if not (root.startswith("/") or root.startswith("{")):
                problems.append("%s: root %r is not absolute" % (r.id, root))
        if r.remover == "worktree" and "worktree_clean" not in r.checks:
            problems.append("%s: a worktree row needs worktree_clean" % r.id)
        if r.remover == "worktree" and r.age != "worktree":
            problems.append("%s: a worktree row needs age=worktree" % r.id)
        if r.remover not in ("tree", "worktree"):
            problems.append("%s: unknown remover %s" % (r.id, r.remover))
        if r.age not in ("deep", "mtime", "worktree"):
            problems.append("%s: unknown age basis %s" % (r.id, r.age))
        if r.depth < 1:
            problems.append("%s: depth must be 1 or more" % r.id)
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="delete (default: dry run)")
    ap.add_argument("--volumes", action="store_true", help="also open targets under /Volumes")
    ap.add_argument("--only", action="append", default=[], metavar="RULE_OR_GROUP",
                    help="rule id or group (tmp, chrome, scratch, worktrees, saved); repeatable")
    ap.add_argument("--repo", metavar="PATH", help="worktree rows: only worktrees of this repo")
    ap.add_argument("--ttl-days", type=float, help="override every selected rule's ttl (not the saved group)")
    ap.add_argument("--list-rules", action="store_true", help="print the policy table and exit")
    ap.add_argument("--json", action="store_true", help="print one JSON object per decision")
    ap.add_argument("--quiet", action="store_true", help="print only the summary")
    ap.add_argument("--state-dir", default=os.environ.get("REAPER_STATE_DIR"))
    a = ap.parse_args(argv)

    rules = policy.RULES
    problems = validate(rules)
    if problems:
        print("reaper: bad policy table:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 2
    if a.list_rules:
        for r in rules:
            print("%-16s %-9s ttl=%-5g depth=%d names=%s roots=%s checks=%s" % (
                r.id, r.group, r.ttl_days, r.depth, ",".join(r.names), ",".join(r.roots), ",".join(r.checks)))
        return 0
    known = {r.id for r in rules} | {r.group for r in rules}
    for o in a.only:
        if o not in known:
            print("reaper: unknown rule or group %r" % o, file=sys.stderr)
            return 2

    repo = None
    if a.repo:
        rc, out = run_command(["git", "-C", a.repo, "rev-parse", "--path-format=absolute", "--git-common-dir"])
        if rc != 0:
            print("reaper: %s is not a git repo" % a.repo, file=sys.stderr)
            return 2
        repo = os.path.realpath(out.strip())
    env = Env(volumes=os.environ.get("REAPER_VOLUMES", "/Volumes"), systmp=os.environ.get("REAPER_SYSTMP", "/private/tmp"),
              allow_volumes=a.volumes and not os.environ.get("REAPER_NO_VOLUMES"), apply=a.apply,
              state_dir=a.state_dir, ttl_override=a.ttl_days, repo=repo)

    lock = None
    if a.apply:
        os.makedirs(env.state_dir, exist_ok=True)
        lock = open(os.path.join(env.state_dir, "lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            print("reaper: another run holds the lock", file=sys.stderr)
            return 3
    try:
        return sweep(a, env, rules)
    finally:
        if lock:
            lock.close()


def sweep(a, env, rules):
    def show(d):
        if a.json:
            print(json.dumps(d.row(), sort_keys=True), flush=True)
        elif not a.quiet and not (d.action == "keep" and d.reason == "young"):
            print(line(d), flush=True)

    decisions = run_rules(env, rules, set(a.only) or None, show)
    rows = summarize(decisions, rules)
    if a.json:
        print(json.dumps({"summary": rows, "apply": a.apply}, sort_keys=True))
    else:
        print_summary(rows, a.apply)
        if not a.apply:
            print("dry run: nothing deleted. --apply deletes.")
    if a.apply:
        append_log(env, {"action": "run", "deleted": sum(r["delete"] for r in rows),
                         "bytes": sum(r["bytes"] for r in rows), "errors": sum(r["errors"] for r in rows)})
    return 1 if any(r["errors"] for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
