import os
import re
import lazyre

subprocess = lazyre.Module("subprocess")

QUERY_TIMEOUT = 2
READ_LIMIT = 1 << 20
REV_PARSE_OK = {"--show-toplevel", "--git-dir", "--git-common-dir", "--is-inside-work-tree", "--abbrev-ref",
                "--short", "--absolute-git-dir", "--show-prefix", "--show-cdup", "HEAD", "--path-format=absolute"}
BRANCH_QUERIES = (["branch", "--show-current"], ["rev-parse", "--abbrev-ref", "HEAD"],
                  ["symbolic-ref", "--short", "HEAD"], ["symbolic-ref", "--short", "-q", "HEAD"],
                  ["symbolic-ref", "-q", "--short", "HEAD"])
CONFIG_QUERY = lazyre.compile(r"--get(?:-all)?|--get-regexp|--list|-l")


def head_branch(cwd):
    d = cwd
    for _ in range(64):
        g = os.path.join(d, ".git")
        if os.path.isdir(g):
            gd = g
            break
        if os.path.isfile(g):
            try:
                with open(g, errors="replace") as f:
                    line = f.readline().strip()
            except OSError:
                return None
            if not line.startswith("gitdir:"):
                return None
            gd = line[7:].strip()
            if not os.path.isabs(gd):
                gd = os.path.normpath(os.path.join(d, gd))
            break
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    else:
        return None
    try:
        with open(os.path.join(gd, "HEAD"), errors="replace") as f:
            head = f.readline().strip()
    except OSError:
        return None
    if head.startswith("ref: refs/heads/"):
        return head[16:]
    return ""


class GuardCtx:
    def __init__(self, g):
        self.g = g
        self.qcache = {}
        self.virtual = None

    @staticmethod
    def verdict(r):
        if not r:
            return None
        out = r["hookSpecificOutput"]
        return out["permissionDecision"], out["permissionDecisionReason"].replace("[guard] ", "", 1)

    def text(self, text, where):
        r = self.verdict(self.g.check_text(text, where))
        if r:
            return r
        low = text.lower().replace("\u2019", "'")
        if re.search(r"co-authored-by:[^\n]*copilot", low):
            return ("deny", f"co-author: the {where} credits Copilot. Use only the attribution lines Claude Code gives you.")
        for w in self.g.AI_VOCAB:
            if re.search(r"\b" + w, low):
                return ("deny", f"ai-vocab: the {where} contains AI vocabulary '{w}'. Use a plain word.")
        return None

    def state(self, cwd):
        return self.g.repo_state(cwd)

    def production(self, argv, stdin):
        return self.g.production_op(list(argv), stdin)

    def heavy(self, argv):
        if not os.path.isfile(self.g.CAPPED_RUN_PATH):
            return None
        return self.g.heavy_run(list(argv))

    def staged(self, cwd, args, dynamic):
        return self.g.staged_secrets(cwd, list(args), dynamic)

    def read(self, path, cwd):
        p = os.path.join(cwd, os.path.expanduser(path))
        if p.startswith("/dev/") or not os.path.isfile(p):
            return ""
        try:
            with open(p, errors="replace") as f:
                return f.read(READ_LIMIT)
        except OSError:
            return ""

    def file_text(self, path, cwd):
        if self.virtual is not None:
            return self.virtual(path, cwd)
        p = os.path.join(cwd, os.path.expanduser(path))
        return self.read(path, cwd) if os.path.isfile(p) else None

    def scratch(self, cwd):
        return self.g.is_scratch_path(cwd)

    def is_branch(self, cwd, name):
        return self.g.is_branch(cwd, name)

    def is_commit_not_path(self, cwd, name):
        return self.g.is_commit_not_path(cwd, name)

    def pr_create(self, args, cwd, stdin):
        try:
            r = self.g.check_stacked_pr(self.g.pr_create_base(list(args)), cwd) or self.g.check_pr_body(list(args), cwd, stdin)
            if r is None:
                r = self.pr_body_expanded(list(args), cwd, stdin)
        except Exception:
            return None
        return self.verdict(r)

    def pr_body_expanded(self, rest, cwd, stdin):
        title, bodies, files, flags = self.g.pr_create_parts(rest)
        if flags & {"--help", "-h"} or any("\ue000" in a for a in rest):
            return None
        texts = list(bodies)
        if not bodies and not files:
            missing = "a body"
        else:
            for f in files:
                if f == "-":
                    if not stdin.strip():
                        return None
                    texts.append(stdin)
                    continue
                p = os.path.join(cwd, os.path.expanduser(f))
                if p == "/dev/null":
                    continue
                if self.virtual is not None:
                    body = self.virtual(f, cwd)
                    if body is None:
                        return None
                    texts.append(body)
                    continue
                if not os.path.isfile(p):
                    return None
                texts.append(self.read(f, cwd))
            titles = [rest[i + 1] for i, a in enumerate(rest[:-1]) if a in ("-t", "--title")]
            titles += [a.partition("=")[2] for a in rest if a.startswith("--title=")]
            if re.search("test", "\n".join(texts + titles), re.I):
                return None
            missing = "how it was tested"
        return self.g.decide("deny", self.g.PR_BODY_MSG.format(missing=missing, how=""))

    def merge(self, cwd):
        in_repo, solo, _ = self.g.repo_state(cwd)
        if in_repo and "verify" in self.g.agent_config.both("selfMerge", cwd, "--local", "--no-includes"):
            return ("deny", "self-merge: this repo merges its own PRs only through bash ~/.claude/scripts/self-merge.sh")
        if not solo:
            return ("ask", "merge-own: in a team repo a human merges the PR. Confirm with Fernando.")
        return None

    def query(self, argv, cwd):
        if not argv or argv[0] != "git" or not os.path.isdir(cwd):
            return None
        a = list(argv[1:])
        while len(a) >= 2 and a[0] == "-C":
            cwd, a = os.path.normpath(os.path.join(cwd, a[1])), a[2:]
        if a in [list(q) for q in BRANCH_QUERIES]:
            b = head_branch(cwd)
            return None if b is None else b + "\n"
        if a[:1] == ["rev-parse"] and a[1:] and all(x in REV_PARSE_OK for x in a[1:]):
            pass
        elif a[:1] == ["config"] and a[1:] and CONFIG_QUERY.fullmatch(a[1]) and not any(
                self.g.SELF_MERGE_KEYS.fullmatch(x) for x in a[2:]):
            pass
        else:
            return None
        key = (cwd, tuple(a))
        if key not in self.qcache:
            try:
                r = subprocess.run(["git", "-C", cwd] + a, capture_output=True, text=True, timeout=QUERY_TIMEOUT)
                self.qcache[key] = r.stdout if r.returncode == 0 else None
            except (OSError, subprocess.SubprocessError):
                self.qcache[key] = None
        return self.qcache[key]
