#!/usr/bin/env python3
HELP = """The rules of claude/AGENTS.md as git hooks, so they hold for Codex, Copilot and a person too.

Usage:
  repo_check.py commit-msg <message file> [--repo DIR]
  repo_check.py pre-commit [--repo DIR]

commit-msg stops a message with:
  em-dash, co-author  an em dash or Copilot Co-authored-by line in the commit message
  no-test     the staged change adds a new function or method definition with a body (Python, JS and
              TS, Swift, Go, Rust, Kotlin) in a code file, and no test, eval or verify path.
              Exempt: a line `No-test: <reason>` in the body of the message. A change inside an existing
              function, a data-only class or struct, a moved definition, a changed signature and a pure deletion pass. Counted as a test:
              a file whose name says verify, check, e2e, canary, harness, smoke, vectors or fixtures.
  llm-api     the staged diff adds a hosted LLM API host, SDK import or SDK dependency.
              Exempt: a line `LLM-API: <reason>` in the body of the message.
  suppression the staged change adds a lint or type-check suppression of a rule that finds real bugs:
              @ts-ignore, @ts-expect-error, @ts-nocheck, type: ignore, pyright: ignore, a bare noqa or
              eslint-disable (every rule), noqa F401 or BLE001, eslint react-hooks/exhaustive-deps,
              pylint broad-except, swiftlint force_cast, shellcheck SC2086, nolint errcheck, nosec,
              rubocop Lint/. Style and size rules pass (hooks/suppression.py lists them): noqa E1-E5 W D N I
              C90 PLR UP SIM, eslint max-len and @stylistic/, pylint C and R codes, swiftlint line_length,
              shellcheck SC1090 SC1091 SC2016, rubocop Layout/ Style/ Metrics/ Naming/, prettier-ignore.
              A rule that is not on that list counts as a bug rule. A kept or moved suppression passes.
              Exempt: a line `Suppression: <rule> <reason>` in the body of the message. Runs also where
              agent.comments is allow. From Cursor's pstack no-comments skill (Comment Sicko).
  temp-dir    the staged change adds a temp folder with no cleanup in the same function or file:
              Python tempfile.mkdtemp( or TemporaryDirectory(delete=False) with no rmtree, atexit, addCleanup,
              .cleanup() or ExitStack in the same function (a method: its class, so setUp and tearDown pair);
              Node fs.mkdtemp or mkdtempSync with no rm, rmSync, rmdir or rimraf in the file; Swift
              createDirectory in a file that uses temporaryDirectory, with no removeItem; shell mktemp -d with
              no trap and rm in the file. A context manager (with TemporaryDirectory() as d), pytest tmp_path,
              and mkdtemp followed by rmtree (in finally or not) pass, as does a creation line the file already
              held and a call inside a string literal. Exempt: a line `Temp-dir: <reason>` in the body of the
              message (the folder is removed by a caller, a reaper or the test runner). A temp folder that no
              one removes is how $TMPDIR filled with 15 GB of verify-* folders.
  chrome-clone  the staged change adds a Chrome or Playwright chromium.launch call without
              --disable-features=MacAppCodeSignClone, or passes more than one --disable-features flag
              (Chromium honors only the last one). Without it, stopping Chrome on macOS leaves a
              code_sign_clone copy of Chrome.app in $TMPDIR. Existing launch sites pass.
              Exempt: a line `Chrome-clone: <reason>` in the body of the message.
  harness-freeze  in the harness repo (agent-config or agent.home), anti_poteto.py reports harness share
              over the 20% 7-day limit. Product repos are never checked.
              Exempt: a line `Harness-override: <reason>` in the body of the message.
pre-commit stops:
  binary      a new staged file that is a compiled output, archive, app bundle or model file, or is over
              5 MB, unless Git LFS tracks it. By extension: .o .a .so .dylib .dll .exe .class .jar .war
              .pyc .pyo .whl .egg .node .wasm .ipa .apk .aab .dmg .pkg .zip .tar .tgz .gz .bz2 .xz .7z .rar
              .pt .pth .ckpt .safetensors .gguf .ggml .onnx .tflite .mlmodel .h5 .pb .npy .npz .bin, and
              anything inside a .dSYM, .app, .mlpackage or .mlmodelc folder. Also a file that git sees as
              binary with another name whose content starts with a Mach-O, ELF or PE header. Images, fonts,
              PDFs and other assets under 5 MB pass. Track the rest with `git lfs track`. A file that HEAD
              already holds is not checked. A text file of 5 to 50 MB passes when the .gitattributes of the
              commit it follows gives it the attribute large-text (data/journal/**/*.jsonl large-text), so
              the attribute lands in its own commit first. A binary file never passes this way.
  cross-import  a new import of the inside of another service (services/A reaches services/B/...).
              Imports that HEAD already holds pass. Tests and evals may import the inside of another service.
              Use the contract or the API of B.
  comment     a staged added or modified file of a type the comment scan reads (hooks/comment_scan.py)
              that adds a code comment or a Python docstring, against the same file in HEAD. A kept or moved
              comment, a shebang or encoding line, a tool directive (noqa, type: ignore, eslint-disable),
              a license header and a standalone external https:// URL pass. Exempt: git config agent.comments allow (old name claude.comments),
              which only Fernando sets. Enforced at commit time for every agent and every person.
  skill-history  a staged skills/<name>/SKILL.md that adds a sentence (it may wrap over lines) with a date
              (YYYY-MM-DD) and, within 40 characters of it, a decision word: decided, decision, approved,
              approval, agreed, chose, choice, reversed, reverses, reversal, retired, switched, "set this on",
              or ended, since or until right before the date. What was decided on a date, and why, goes to
              the changes log (claude/agent-metrics/changes.md through log-change.sh, or the repo's own log);
              the skill keeps the current rule, because every line of it loads on each call.
              A measured fact with its date passes ("Measured on 2026-11-29: 0 blocked", "Seen on ..."),
              as do a date in a file name or path (config.bak-2026-09-16, runs/2026-11-29.jsonl), a
              timestamp (2026-11-28T09:02:00Z) and a line that HEAD already holds.

On the work laptop (a copilot-instructions.md next to hooks/) the check comment always runs. Each other check runs
only when its rule is in that file and the module it needs is installed, so no rule of the personal setup is enforced there.

Each problem is one line on stderr that starts with its check id. Exit 1 when there is a problem.
Nothing is checked during a merge, rebase, cherry-pick or revert. An internal error exits 0 with a note:
a bug here never blocks a commit. `git commit --no-verify` skips the hook, as for every git hook.
Install in every repo under ~/dev with `bash ~/.claude/scripts/repo-hooks.sh install`.
"""
import argparse
import collections
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
CLAUDE = os.path.dirname(HERE)
MAX_BYTES = 5_000_000
MAX_TEXT_BYTES = 50_000_000
MAX_SCAN_BYTES = 2_000_000
RULES_FILE = "copilot-instructions.md"
CHECK_RULES = {
    "message": ("No em dash", None),
    "no-test": ("ship tests with every behavior change", "agent-metrics/pyramid_metrics.py"),
    "llm-api": ("use local Claude Code (`services/llm/`)", "agent-metrics/pyramid_metrics.py"),
    "binary": ("binaries (`repo_check.py` `binary`)", None),
    "cross-import": ("Build independent services with typed boundary contracts", "agent-metrics/pyramid_metrics.py"),
    "suppression": ("Add no new code comments", "hooks/suppression.py"),
    "temp-dir": ("repo_check.py", None),
    "chrome-clone": ("repo_check.py", None),
    "skill-history": ("repo_check.py", None),
    "harness-freeze": ("repo_check.py", "agent-metrics/anti_poteto.py"),
}
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
LLM_API_LINE = re.compile(r"^[ \t]*llm-api:[ \t]*\S.*\S", re.I | re.M)
SUPPRESSION_LINE = re.compile(r"^[ \t]*suppression:[ \t]*\S.*\S", re.I | re.M)
TEMP_DIR_LINE = re.compile(r"^[ \t]*temp-dir:[ \t]*\S.*\S", re.I | re.M)
CHROME_CLONE_LINE = re.compile(r"^[ \t]*chrome-clone:[ \t]*\S.*\S", re.I | re.M)
HARNESS_OVERRIDE_LINE = re.compile(r"^[ \t]*harness-override:[ \t]*\S.*\S", re.I | re.M)
COPILOT_COAUTHOR_RE = re.compile(r"co-authored-by:\s*(github )?copilot", re.I)
SCISSORS = re.compile(r"^# -+ >8 -+$", re.M)
SKILL_FILE = re.compile(r"(?:^|/)skills/[^/]+/SKILL\.md$")
DATE = r"(?<![\w/.-])\d{4}-\d{2}-\d{2}(?![\w/:-]|\.\w)"
HISTORY_DATE = re.compile(DATE)
DECISION_WORD = re.compile(r"\b(?:decided|decisions?|approv(?:ed|al)|agreed|chose|choice|revers(?:ed|es|al)|retired|switched"
                           r"|set (?:this|it) on)\b|\b(?:ended|since|until)\s+(?:on\s+)?" + DATE, re.I)
NEAR = 40
SENTENCE_END = re.compile(r"[.!?](?:\*\*|[)\"'`])*(?=\s|$)")
BLOCK_START = re.compile(r"^\s*(?:[-*+]\s|\d+\.\s|\||#|```|>)")
LFS_POINTER = b"version https://git-lfs.github.com/spec/"
WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
VERIFY_WORDS = {"verify", "check", "checks", "e2e", "canary", "harness", "smoke", "vectors", "fixtures"}
CALL_WORDS = r"(?!(?:if|for|while|switch|catch|return|function|else|do|try|await|new|super|typeof)\b)"
DEFS = {
    ".py": [re.compile(r"^\s*(?:async\s+)?def\s+(\w+)")],
    ".js": [re.compile(r"\bfunction\s*\*?\s*(\w+)"), re.compile(r"\b(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*(?::[^=]+)?=>"),
            re.compile(r"^\s*(?:(?:public|private|protected|static|async|get|set|override)\s+)*" + CALL_WORDS +
                       r"(\w+)\s*\([^)]*\)\s*(?::\s*[^{]+)?\{")],
    ".swift": [re.compile(r"\bfunc\s+(\w+)")],
    ".go": [re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?(\w+)")],
    ".rs": [re.compile(r"\bfn\s+(\w+)")],
    ".kt": [re.compile(r"\bfun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)")],
}
for _ext in (".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"):
    DEFS[_ext] = DEFS[".js"]
DEFS[".kts"] = DEFS[".kt"]
ARTIFACT_EXT = {".o", ".a", ".so", ".dylib", ".dll", ".exe", ".class", ".jar", ".war", ".pyc", ".pyo", ".whl", ".egg",
                ".node", ".wasm", ".ipa", ".apk", ".aab", ".dmg", ".pkg", ".zip", ".tar", ".tgz", ".gz", ".bz2", ".xz",
                ".7z", ".rar", ".pt", ".pth", ".ckpt", ".safetensors", ".gguf", ".ggml", ".onnx", ".tflite", ".mlmodel",
                ".h5", ".pb", ".npy", ".npz", ".bin"}
TEXT_ALLOWED_EXT = {".pb", ".npy", ".bin"}
ARTIFACT_DIRS = (".dsym", ".app", ".mlpackage", ".mlmodelc")
EXEC_MAGIC = (b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
              b"\xca\xfe\xba\xbe", b"MZ")
_modules = {}


def load(name, rel):
    if name not in _modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(CLAUDE, rel))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        _modules[name] = mod
    return _modules[name]


def enabled(check):
    phrase, needs = CHECK_RULES[check]
    if needs and not os.path.isfile(os.path.join(CLAUDE, needs)):
        return False
    path = os.path.join(CLAUDE, RULES_FILE)
    if not os.path.isfile(path):
        return True
    with open(path, encoding="utf-8", errors="replace") as f:
        return phrase in f.read()


def metrics():
    return load("pyramid_metrics", "agent-metrics/pyramid_metrics.py")


def git(repo, *args, binary=False):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True)
    if p.returncode != 0:
        return None
    return p.stdout if binary else p.stdout.decode("utf-8", "replace")


def has_head_commit(repo, git_dir=None, common_dir=None):
    if git_dir and common_dir:
        head_file = os.path.join(repo, git_dir, "HEAD")
        try:
            with open(head_file, encoding="utf-8") as fh:
                head = fh.read().strip()
        except OSError:
            head = ""
        if head.startswith("ref: "):
            ref = head[5:].strip()
            for base in (os.path.join(repo, git_dir), os.path.join(repo, common_dir)):
                if os.path.isfile(os.path.join(base, ref)):
                    return True
            packed = os.path.join(repo, common_dir, "packed-refs")
            try:
                with open(packed, encoding="utf-8", errors="replace") as fh:
                    suffix = " " + ref
                    for line in fh:
                        if line.rstrip("\r\n").endswith(suffix) and not line.startswith("#"):
                            return True
            except OSError:
                pass
        elif len(head) >= 40 and all(c in "0123456789abcdef" for c in head[:40].lower()):
            return True
    return bool(git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}"))


def repo_probe(repo):
    args = ["rev-parse", "--show-toplevel", "--git-dir", "--git-common-dir", "--git-path", "SQUASH_MSG"]
    for name in IN_PROGRESS:
        args.extend(["--git-path", name])
    out = git(repo, *args)
    if not out:
        return None
    lines = out.splitlines()
    if len(lines) < 4 + len(IN_PROGRESS):
        return None
    top = lines[0].strip()
    git_dir = os.path.abspath(os.path.join(repo, lines[1].strip()))
    common = os.path.abspath(os.path.join(repo, lines[2].strip()))
    squash_raw = lines[3].strip()
    squash_p = os.path.abspath(os.path.join(repo, squash_raw)) if squash_raw else ""
    active = None
    for name, path in zip(IN_PROGRESS, lines[4:]):
        p = path.strip()
        if p and os.path.exists(os.path.abspath(os.path.join(repo, p))):
            active = name
            break
    squash = bool(squash_p) and os.path.exists(squash_p)
    return top, git_dir, common, squash, active


def in_progress(repo):
    args = ["rev-parse"]
    for name in IN_PROGRESS:
        args.extend(["--git-path", name])
    out = git(repo, *args)
    if not out:
        return None
    for name, path in zip(IN_PROGRESS, out.splitlines()):
        p = path.strip()
        if p and os.path.exists(os.path.join(repo, p)):
            return name
    return None


class Change:

    def __init__(self, repo, new=None, old=None, git_dir=None, common_dir=None, squash=None):
        self.repo, self.new = repo, new
        if old is None:
            old = "HEAD" if has_head_commit(repo, git_dir=git_dir, common_dir=common_dir) else EMPTY_TREE
        self.old = old
        self._files = None
        self._diffs = {}
        self._blobs = {}
        self._old_blobs = {}
        self._listing = None
        self._old_listing = None
        self._squash = squash
        self._common_dir = common_dir

    def squash_pending(self):
        if self._squash is None:
            self._squash = squash_pending(self.repo)
        return self._squash

    def diff(self, *args, paths=()):
        key = (args, tuple(paths))
        if key not in self._diffs:
            base = ["diff", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]
            span = ["--cached", self.old] if self.new is None else [self.old, self.new]
            self._diffs[key] = git(self.repo, *base, *args, *span, *(["--", *paths] if paths else [])) or ""
        return self._diffs[key]

    def files(self):
        if self._files is None:
            parts = self.diff("-M", "-z", "--name-status", "--diff-filter=ACMR").split("\0")
            out, i = [], 0
            while i < len(parts) and parts[i]:
                status = parts[i]
                if status[0] in "RC":
                    out.append((status[0], parts[i + 2], parts[i + 1], int(status[1:] or 0)))
                    i += 3
                else:
                    out.append((status[0], parts[i + 1], parts[i + 1], 0))
                    i += 2
            self._files = out
        return self._files

    def spec(self, path):
        return f":{path}" if self.new is None else f"{self.new}:{path}"

    def blob(self, path):
        if path not in self._blobs:
            self._blobs[path] = git(self.repo, "show", self.spec(path), binary=True)
        return self._blobs[path]

    def old_blob(self, path):
        if path not in self._old_blobs:
            self._old_blobs[path] = git(self.repo, "show", f"{self.old}:{path}", binary=True)
        return self._old_blobs[path]

    def size(self, path):
        if path in self._blobs and self._blobs[path] is not None:
            return len(self._blobs[path])
        out = git(self.repo, "cat-file", "-s", self.spec(path))
        return int(out) if out and out.strip().isdigit() else 0

    def listing(self):
        if self._listing is None:
            if self.new is None:
                out = git(self.repo, "ls-files", "-z")
            else:
                out = git(self.repo, "ls-tree", "-r", "-z", "--name-only", self.new)
            self._listing = [f for f in (out or "").split("\0") if f]
        return self._listing

    def old_listing(self):
        if self._old_listing is None:
            out = git(self.repo, "ls-tree", "-r", "-z", "--name-only", self.old)
            self._old_listing = [f for f in (out or "").split("\0") if f]
        return self._old_listing

    def lfs_tracked(self, path):
        if self.new is None:
            out = git(self.repo, "check-attr", "--cached", "filter", "--", path) or ""
            if out.strip().endswith(": lfs"):
                return True
        return (self.blob(path) or b"").startswith(LFS_POINTER)

    def large_text(self, path):
        out = git(self.repo, "check-attr", f"--source={self.old}", "large-text", "--", path) or ""
        return out.strip().endswith(": set")


def clean_message(text):
    cut = SCISSORS.search(text)
    if cut:
        text = text[:cut.start()]
    return "\n".join(l for l in text.splitlines() if not l.startswith("#")).lstrip("\n")


def message_problems(text):
    if not enabled("message"):
        return []
    seen, out = set(), []
    for n, line in enumerate(text.splitlines(), 1):
        reasons = []
        if COPILOT_COAUTHOR_RE.search(line):
            reasons.append("co-author: the commit message credits Copilot. Add no Co-authored-by line for Copilot.")
        if "\u2014" in line:
            reasons.append("em-dash: the commit message contains an em dash. Use a comma, a period or parentheses.")
        for reason in reasons:
            if reason not in seen:
                seen.add(reason)
                out.append(f"{reason} (line {n})")
    return out


def words(path):
    return {w.lower() for w in WORD.findall(os.path.splitext(os.path.basename(path))[0])}


def is_verify_path(path):
    return bool(words(path) & VERIFY_WORDS)


def has_body(ext, text):
    if ext == ".py":
        return text.rstrip().endswith(":") or ":" in text
    if ext == ".kt" or ext == ".kts":
        return "{" in text or re.search(r"\)\s*(?::\s*[\w<>?., ]+)?\s*=\s", text) is not None
    return "{" in text or "=>" in text


def definitions(diff, sign, allowed=None):
    found, path = {}, None
    m = metrics()
    for line in diff.splitlines():
        if line.startswith("+++ "):
            cand = line[6:] if line.startswith("+++ b/") else None
            path = cand if (cand and (allowed is None or cand in allowed)) else None
        elif line.startswith("--- ") or line.startswith("diff --git "):
            continue
        elif line[:1] == sign and path and not m.COMMENT_LINE.match(line[1:]):
            ext = os.path.splitext(path)[1].lower()
            text = line[1:]
            for pattern in DEFS.get(ext, ()):
                hit = pattern.search(text)
                if hit and (sign == "-" or has_body(ext, text)):
                    found.setdefault(hit.group(1), f"{path}: {text.strip()[:60]}")
                    break
    return found


def untested_problem(change, body):
    if not enabled("no-test"):
        return None
    m = metrics()
    paths = [p for status, p, _, sim in change.files() if not (status == "R" and sim == 100)]
    code = [p for p in paths if m.is_code_path(p)]
    if not code or any(m.is_test_path(p) or is_verify_path(p) for p in paths):
        return None
    if m.NO_TEST_LINE.search(body):
        return None
    diff = change.diff("-U0")
    allowed = set(code)
    removed = definitions(diff, "-", allowed=allowed)
    new = [hit for name, hit in definitions(diff, "+", allowed=allowed).items() if name not in removed]
    if not new:
        return None
    return (f"no-test: the change adds a definition ({new[0]}) and no test, eval or verify path. "
            "Add one, or end the message with 'No-test: <reason>'.")


def llm_problem(change, body):
    if not enabled("llm-api") or not change.files():
        return None
    hit = metrics().llm_api_added(change.diff("-U0"))
    if hit and not LLM_API_LINE.search(body):
        return (f"llm-api: the change adds a hosted LLM API ({hit}). Call local Claude Code instead "
                "(AGENTS.md, LLM access), or end the message with 'LLM-API: <reason>'.")
    return None


def commit_msg_problems(change, raw):
    text = clean_message(raw)
    body = text.split("\n", 1)[1] if "\n" in text else ""
    out = message_problems(text)
    for check in (untested_problem, llm_problem, suppression_problem, temp_dir_problem, chrome_clone_problem, harness_freeze_problem):
        problem = check(change, body)
        if problem:
            out.append(problem)
    return out


def artifact_kind(path, binary):
    parts = path.lower().split("/")
    ext = os.path.splitext(parts[-1])[1]
    if ext in ARTIFACT_EXT and (binary or ext not in TEXT_ALLOWED_EXT):
        return "a compiled output, archive or model file"
    if any(os.path.splitext(d)[1] in ARTIFACT_DIRS for d in parts[:-1]):
        return "part of an app bundle, dSYM or model package"
    return None


def binary_problems(change):
    out = []
    if not enabled("binary"):
        return out
    if not any(status == "A" for status, _, _, _ in change.files()):
        return out
    numstat = change.diff("-z", "--numstat", "--no-renames", "--diff-filter=A").split("\0")
    for entry in numstat:
        fields = entry.split("\t", 2)
        if len(fields) != 3:
            continue
        added, _, path = fields
        size = change.size(path)
        why = artifact_kind(path, added == "-")
        if not why and added == "-" and (change.blob(path) or b"")[:4].startswith(EXEC_MAGIC):
            why = "an executable or library by its header"
        if not why and size > MAX_TEXT_BYTES:
            why = f"{size / 1_000_000:.1f} MB, over the 50 MB limit of a text file (50,000,000 bytes)"
        if not why and size > MAX_BYTES and (added == "-" or not change.large_text(path)):
            why = f"{size / 1_000_000:.1f} MB, over the 5 MB limit (5,000,000 bytes)"
        if not why or change.lfs_tracked(path):
            continue
        out.append(f"binary: {path} is a new file that is {why}. Track it with Git LFS (git lfs track), "
                   "or keep it out of the repo.")
    return out


def hits_in(repo, files, wanted, read):
    m = metrics()
    tmp = tempfile.mkdtemp(prefix="repo-check-")
    try:
        for path in wanted:
            data = read(path)
            if data is None:
                continue
            dest = os.path.join(tmp, path)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
        return m.cross_imports(tmp, files)[1]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cross_import_problems(change):
    if not enabled("cross-import"):
        return []
    m = metrics()
    changed = [(p, old) for _, p, old, _ in change.files() if p.startswith("services/") and p.endswith(m.CODE_EXT)]
    if not changed:
        return []
    new_files = change.listing()
    if not any(f.startswith("services/") for f in new_files):
        return []
    old_of = dict(changed)
    new_hits = [h for h in hits_in(change.repo, new_files, [p for p, _ in changed], change.blob)
                if h[3] == "internal" and not m.is_test_path(h[0])]
    old_files = change.old_listing()
    before = collections.Counter(
        (f, b) for f, _, b, k in hits_in(change.repo, old_files + [p for p in old_of if p not in old_files],
                                         [p for p, _ in changed], lambda p: change.old_blob(old_of[p])) if k == "internal")
    out, shown = [], collections.Counter()
    for f, line, b, _ in new_hits:
        shown[(f, b)] += 1
        if shown[(f, b)] > before[(f, b)]:
            out.append(f"cross-import: {f}:{line} imports the inside of services/{b}. "
                       f"Use the contract or the API of services/{b}.")
    return out


def text_of(blob):
    if blob is None or len(blob) > MAX_SCAN_BYTES or b"\0" in blob[:8192]:
        return None
    return blob.decode("utf-8", "replace")


def comments_allowed(repo):
    return (load("agent_config", "hooks/agent_config.py").get("comments", repo) or "").strip().lower() == "allow"


def vendored_paths(repo, paths):
    wanted = [p for p in dict.fromkeys(paths) if p]
    if not wanted:
        return set()
    p = subprocess.run(
        ["git", "-C", repo, "check-attr", "--stdin", "linguist-vendored"],
        input="\n".join(wanted) + "\n", text=True, capture_output=True,
    )
    if p.returncode != 0:
        return set()
    found = set()
    for line in p.stdout.splitlines():
        path, _, rest = line.rpartition(": linguist-vendored: ")
        if path and rest.strip().lower() in ("set", "true"):
            found.add(path)
    return found


def squash_pending(repo):
    path = (git(repo, "rev-parse", "--git-path", "SQUASH_MSG") or "").strip()
    return bool(path) and os.path.exists(os.path.join(repo, path))


def comment_report(repo, entries, squash=None):
    if not entries:
        return []
    if squash is True:
        return []
    scan = load("comment_scan", "hooks/comment_scan.py")
    flagged = []
    for path, old, new in entries:
        if new is None or not scan.language(path):
            continue
        hits = [h for h in scan.added(new, old or "", path) if not h.allowed]
        if hits:
            flagged.append((path, hits))
    if not flagged:
        return []
    if comments_allowed(repo) or (squash is None and squash_pending(repo)):
        return []
    vendored = vendored_paths(repo, [path for path, _ in flagged])
    out = []
    for path, hits in flagged:
        if path in vendored:
            continue
        first = (hits[0].text.strip().splitlines() or [""])[0][:60]
        more = f" and {len(hits) - 1} more" if len(hits) > 1 else ""
        out.append(f"comment: {path}:{hits[0].line} adds a {hits[0].kind} ('{first}'){more}. Add no code comments "
                   "and no docstrings: rename or restructure the code, put the reason in the commit message, turn "
                   "a rule into a check. Tool directives, license headers and standalone external https:// URLs pass.")
    return out


def new_suppressions(scan, path, old, new):
    rules = load("suppression", "hooks/suppression.py")
    try:
        before = collections.Counter(" ".join(h.text.split()) for h in scan.scan(old, path)) if old else collections.Counter()
        hits = scan.scan(new, path)
    except Exception:
        return []
    out = []
    for h in hits:
        key = " ".join(h.text.split())
        if before[key]:
            before[key] -= 1
            continue
        out += [(h.line, rule) for rule in rules.guilty(h.text)]
    return out


def suppression_problem(change, body):
    if not enabled("suppression") or SUPPRESSION_LINE.search(body) or change.squash_pending():
        return None
    scan = load("comment_scan", "hooks/comment_scan.py")
    found = []
    for status, path, old_path, _ in change.files():
        new = text_of(change.blob(path)) if scan.language(path) else None
        if new is None:
            continue
        old = (text_of(change.old_blob(old_path)) or "") if status in "MRC" else ""
        found += [(path, line, rule) for line, rule in new_suppressions(scan, path, old, new)]
    if not found:
        return None
    vendored = vendored_paths(change.repo, [path for path, _, _ in found])
    found = [item for item in found if item[0] not in vendored]
    if not found:
        return None
    path, line, rule = found[0]
    more = f" and {len(found) - 1} more" if len(found) > 1 else ""
    return (f"suppression: {path}:{line} silences {rule}{more}, a check that finds real bugs. Fix what it found, or "
            "end the message with 'Suppression: <rule> <why the rule is wrong here>'. Style rules (E402, E501, "
            "max-len, line_length, Layout/) pass.")


PY_TEMP = re.compile(r"(?<![\w.])(?:tempfile\.)?mkdtemp\s*\(|\bTemporaryDirectory\s*\([^)]*\bdelete\s*=\s*False")
PY_CLEAN = re.compile(r"\brmtree\b|\batexit\b|\baddCleanup\b|\baddfinalizer\b|\.cleanup\s*\(|\bExitStack\b|\bos\.rmdir\b|\.rmdir\s*\(|\bremovedirs\b|\bweakref\.finalize\b")
JS_TEMP = re.compile(r"\bmkdtemp(?:Sync)?\s*\(")
JS_CLEAN = re.compile(r"(?<![\w])(?:rm|rmSync|rmdir|rmdirSync)\s*\(|\brimraf\b|\bremoveSync\s*\(|\bemptyDirSync\s*\(")
SWIFT_TEMP = re.compile(r"\bcreateDirectory\s*\(")
SWIFT_TEMP_DIR = re.compile(r"\btemporaryDirectory\b|\bNSTemporaryDirectory\b")
SWIFT_CLEAN = re.compile(r"\bremoveItem\s*\(")
SH_TEMP = re.compile(r"\bmktemp\b[^|;&\n]*?(?:\s-[A-Za-z]*d[A-Za-z]*(?=[\s)\"';]|$)|\s--directory\b)")
SH_TRAP = re.compile(r"^\s*trap\b", re.M)
SH_RM = re.compile(r"\brm\s+-[A-Za-z]*[rR]|\brmdir\b")
TEMP_PY_EXT = {".py"}
TEMP_JS_EXT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
TEMP_SH_EXT = {".sh", ".bash", ".zsh"}
SHEBANG = re.compile(r"^#!.*\b(?:ba|z|da)?sh\b")


def in_string(line, pos):
    quote = None
    i = 0
    while i < pos:
        c = line[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'`":
            quote = c
        i += 1
    return quote is not None


def temp_language(path, text):
    ext = os.path.splitext(path)[1].lower()
    if ext in TEMP_PY_EXT:
        return "py"
    if ext in TEMP_JS_EXT:
        return "js"
    if ext == ".swift":
        return "swift"
    if ext in TEMP_SH_EXT or (not ext and SHEBANG.match(text)):
        return "sh"
    return None


def py_scope(lines, index):
    def indent(s):
        return len(s) - len(s.lstrip())

    def parent(i):
        need = indent(lines[i])
        for j in range(i - 1, -1, -1):
            if lines[j].strip() and indent(lines[j]) < need and re.match(r"\s*(?:async\s+def|def|class)\b", lines[j]):
                return j
        return None

    start, node = None, parent(index)
    while node is not None and re.match(r"\s*(?:async\s+def|def)\b", lines[node]):
        start = node
        node = parent(node)
    if node is not None:
        start = node
    if start is None:
        return 0, len(lines)
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or indent(lines[end]) > indent(lines[start])):
        end += 1
    return start, end


def temp_sites(lang, text):
    lines = text.splitlines()
    swift_ok = lang == "swift" and SWIFT_TEMP_DIR.search(text)
    pattern = {"py": PY_TEMP, "js": JS_TEMP, "sh": SH_TEMP, "swift": SWIFT_TEMP}[lang]
    out = []
    for n, line in enumerate(lines):
        code = line.lstrip()
        if code.startswith(("#", "//", "*", "/*")) and not (lang == "sh" and code.startswith("#!")):
            continue
        if lang == "swift" and not swift_ok:
            continue
        for hit in pattern.finditer(line):
            if lang != "sh" and in_string(line, hit.start()):
                continue
            if re.match(r"\s*(?:async\s+)?def\s", line) or re.match(r"\s*(?:async\s+)?function\s", line):
                continue
            out.append(n)
            break
    return lines, out


def temp_cleaned(lang, lines, index, text):
    if lang == "py":
        start, end = py_scope(lines, index)
        return bool(PY_CLEAN.search("\n".join(lines[start:end])))
    if lang == "js":
        return bool(JS_CLEAN.search(text))
    if lang == "swift":
        return bool(SWIFT_CLEAN.search(text))
    return bool(SH_TRAP.search(text) and SH_RM.search(text))


def new_temp_dirs(path, old, new):
    lang = temp_language(path, new)
    if not lang:
        return []
    lines, sites = temp_sites(lang, new)
    before = collections.Counter()
    if old:
        old_lines, old_sites = temp_sites(lang, old)
        before = collections.Counter(" ".join(old_lines[n].split()) for n in old_sites)
    out = []
    for n in sites:
        key = " ".join(lines[n].split())
        if before[key]:
            before[key] -= 1
        elif not temp_cleaned(lang, lines, n, new):
            out.append((n + 1, lines[n].strip()[:60]))
    return out


def temp_dir_problem(change, body):
    if not enabled("temp-dir") or TEMP_DIR_LINE.search(body) or change.squash_pending():
        return None
    found = []
    for status, path, old_path, _ in change.files():
        new = text_of(change.blob(path))
        if new is None:
            continue
        old = (text_of(change.old_blob(old_path)) or "") if status in "MRC" else ""
        found += [(path, n, text) for n, text in new_temp_dirs(path, old, new)]
    if not found:
        return None
    path, n, text = found[0]
    more = f" and {len(found) - 1} more" if len(found) > 1 else ""
    return (f"temp-dir: {path}:{n} creates a temp folder ('{text}'){more} with no cleanup in the same function or file. "
            "Use 'with TemporaryDirectory() as d' or pytest tmp_path, or remove it in finally, atexit, addCleanup, "
            "a trap or fs.rm, or end the message with 'Temp-dir: <who removes it>'.")


PW_LAUNCH = re.compile(r"\bchromium\.launch(?:PersistentContext)?\s*\(")
CHROME_CLI = re.compile(r"--remote-debugging-port\b")
CHROME_HEADLESS = re.compile(r"--headless=new\b")
CHROME_PROFILE = re.compile(r"--user-data-dir\b")
CHROME_CLONE_FLAG = "MacAppCodeSignClone"
DISABLE_FEATURES_RE = re.compile(r"--disable-features(?:\s*=|\s+)")


def call_span(lines, index, start_col):
    depth = 0
    started = False
    chunk = []
    for i in range(index, min(len(lines), index + 30)):
        line = lines[i]
        col = start_col if i == index else 0
        chunk.append(line[col:])
        j = col
        quote = None
        while j < len(line):
            c = line[j]
            if quote:
                if c == "\\":
                    j += 1
                elif c == quote:
                    quote = None
            elif c in "\"'`":
                quote = c
            elif c == "(":
                depth += 1
                started = True
            elif c == ")":
                depth -= 1
                if started and depth == 0:
                    return "\n".join(chunk)
            j += 1
    return "\n".join(chunk)


def chrome_sites(lang, text):
    lines = text.splitlines()
    out = []
    for n, line in enumerate(lines):
        code = line.lstrip()
        if code.startswith(("#", "//", "*", "/*")) and not (lang == "sh" and code.startswith("#!")):
            continue
        pw = PW_LAUNCH.search(line)
        if pw and not in_string(line, pw.start()):
            out.append((n, "pw", pw.start()))
            continue
        if CHROME_CLI.search(line) or (CHROME_HEADLESS.search(line) and CHROME_PROFILE.search(line)):
            out.append((n, "cli", 0))
    return lines, out


def chrome_site_issue(lang, lines, index, kind, col, text):
    if kind == "pw":
        span = call_span(lines, index, col)
        flags = DISABLE_FEATURES_RE.findall(span)
        if len(flags) > 1:
            return "passes more than one --disable-features flag"
        if CHROME_CLONE_FLAG in span:
            return None
        if re.search(r"\bargs\s*:", span) and not re.search(r"\bargs\s*:\s*\[", span) and CHROME_CLONE_FLAG in text:
            return None
        return "launches Chromium without --disable-features=MacAppCodeSignClone"
    scope = "\n".join(lines[py_scope(lines, index)[0]:py_scope(lines, index)[1]]) if lang == "py" else text
    if len(DISABLE_FEATURES_RE.findall(scope)) > 1:
        return "passes more than one --disable-features flag"
    if CHROME_CLONE_FLAG in scope:
        return None
    return "launches Chrome without --disable-features=MacAppCodeSignClone"


def new_chrome_launches(path, old, new):
    lang = temp_language(path, new)
    if lang not in ("py", "js", "sh"):
        return []
    lines, sites = chrome_sites(lang, new)
    before = collections.Counter()
    if old:
        old_lines, old_sites = chrome_sites(lang, old)
        before = collections.Counter(" ".join(old_lines[n].split()) for n, _, _ in old_sites)
    out = []
    for n, kind, col in sites:
        key = " ".join(lines[n].split())
        if before[key]:
            before[key] -= 1
            continue
        why = chrome_site_issue(lang, lines, n, kind, col, new)
        if why:
            out.append((n + 1, why, lines[n].strip()[:60]))
    return out


def chrome_clone_problem(change, body):
    if not enabled("chrome-clone") or CHROME_CLONE_LINE.search(body) or change.squash_pending():
        return None
    found = []
    for status, path, old_path, _ in change.files():
        new = text_of(change.blob(path))
        if new is None:
            continue
        old = (text_of(change.old_blob(old_path)) or "") if status in "MRC" else ""
        found += [(path, n, why, text) for n, why, text in new_chrome_launches(path, old, new)]
    if not found:
        return None
    path, n, why, text = found[0]
    more = f" and {len(found) - 1} more" if len(found) > 1 else ""
    return (f"chrome-clone: {path}:{n} {why} ('{text}'){more}. "
            "Pass --disable-features=MacAppCodeSignClone (merge into any existing --disable-features flag), "
            "or end the message with 'Chrome-clone: <reason>'.")


def anti_poteto_mod():
    return load("anti_poteto", "agent-metrics/anti_poteto.py")


def harness_repo_root(repo, common=None):
    if common is None:
        common = (git(repo, "rev-parse", "--git-common-dir") or "").strip()
    if common:
        common_abs = os.path.realpath(os.path.join(repo, common))
        root = os.path.dirname(common_abs)
        if os.path.basename(root) == "agent-config":
            return root
    if (load("agent_config", "hooks/agent_config.py").get("home", repo) or "").strip().lower() in ("true", "1", "yes"):
        return os.path.realpath(repo)
    if os.path.isfile(os.path.join(repo, "claude", "agent-metrics", "anti_poteto.py")):
        return os.path.realpath(repo)
    return None


def harness_freeze_problem(change, body):
    if not enabled("harness-freeze") or HARNESS_OVERRIDE_LINE.search(body) or change.squash_pending():
        return None
    harness_root = harness_repo_root(change.repo, common=change._common_dir)
    if not harness_root:
        return None
    ap = anti_poteto_mod()
    repos_root = os.environ.get("ANTI_POTETO_REPOS_ROOT") or ap.DEFAULT_REPOS_ROOT
    default_harness = os.path.join(os.path.expanduser(repos_root), ap.HARNESS_REPO)
    harness_path = default_harness if os.path.isdir(default_harness) else harness_root
    now = ap.parse_now(os.environ.get("ANTI_POTETO_NOW"))
    report = ap.collect_metrics(
        repos_root=repos_root,
        weeks=1,
        harness_repo_path=harness_path,
        now=now,
    )
    if not report["harness_freeze_active"]:
        return None
    return (
        f"harness-freeze: harness share is {report['harness_share_pct']}% "
        f"(limit {report['max_harness_pct']}%, "
        f"{report['harness_commits_7d']}/{report['total_commits_7d']} commits "
        f"in last {report['window_days']}d). Ship product work first, or end the message with "
        "'Harness-override: <reason>'."
    )


def comment_problems(change):
    scan = load("comment_scan", "hooks/comment_scan.py")
    entries = []
    for status, path, old_path, _ in change.files():
        if scan.language(path):
            old = text_of(change.old_blob(old_path)) if status in "MRC" else ""
            entries.append((path, old, text_of(change.blob(path))))
    if not entries:
        return []
    return comment_report(change.repo, entries, squash=change.squash_pending())


def work_export_problems(change):
    leaks = os.path.join(change.repo, "tests", "work_export_leaks.py")
    inst = os.path.join(change.repo, "install.sh")
    if not (os.path.isfile(leaks) and os.path.isfile(inst)):
        return []
    touched = [p for _, p, _, _ in change.files()
               if p.startswith(("claude/", "copilot/")) or p in ("install.sh", "tests/work_export_leaks.py")]
    if not touched:
        return []
    with tempfile.TemporaryDirectory(prefix="repo-check-export-") as tmp:
        exp = subprocess.run(["bash", "install.sh", "--export", tmp],
                             cwd=change.repo, capture_output=True, text=True, timeout=30)
        if exp.returncode != 0:
            msg = (exp.stderr or exp.stdout).strip().splitlines()
            return [f"work-export: install.sh --export failed: {msg[0] if msg else exp.returncode}"]
        chk = subprocess.run([sys.executable, leaks, "--repo", ".", "--export", tmp],
                             cwd=change.repo, capture_output=True, text=True, timeout=30)
        if chk.returncode == 0:
            return []
        lines = [line.strip() for line in (chk.stdout + "\n" + chk.stderr).splitlines() if line.strip()]
        return [f"work-export: {line}" for line in lines[:5]] or ["work-export: work_export_leaks.py failed"]


def block_history(block):
    joined, marks, found, start = "", [], [], 0
    for n, line in block:
        marks.append((len(joined), n))
        joined += line + " "
    for end in [m.end() for m in SENTENCE_END.finditer(joined)] + [len(joined)]:
        sentence = joined[start:end]
        date = next((d for d in HISTORY_DATE.finditer(sentence)
                     if DECISION_WORD.search(sentence, max(0, d.start() - NEAR), d.end() + NEAR)), None)
        if date:
            at = start + date.start()
            found.append((max(n for offset, n in marks if offset <= at), " ".join(sentence.split())))
        start = end
    return found


def history_lines(text):
    out, block = [], []
    for n, line in enumerate(text.splitlines() + [""], 1):
        if block and (not line.strip() or BLOCK_START.match(line) or block[-1][1].startswith("|")):
            out += block_history(block)
            block = []
        if line.strip():
            block.append((n, line.strip()))
    return out


def new_history_lines(old, new):
    before = collections.Counter(" ".join(line.split()) for _, line in history_lines(old))
    out = []
    for n, line in history_lines(new):
        key = " ".join(line.split())
        if before[key]:
            before[key] -= 1
        else:
            out.append((n, line[:80]))
    return out


def skill_history_problems(change):
    if not enabled("skill-history"):
        return []
    found = []
    for status, path, old_path, _ in change.files():
        if not SKILL_FILE.search(path):
            continue
        new = text_of(change.blob(path))
        if new is None:
            continue
        old = (text_of(change.old_blob(old_path)) or "") if status in "MRC" else ""
        found += [(path, n, text) for n, text in new_history_lines(old, new)]
    if not found:
        return []
    path, n, text = found[0]
    more = f" and {len(found) - 1} more" if len(found) > 1 else ""
    return [f"skill-history: {path}:{n} adds decision history to a skill ('{text}'){more}. Keep the current rule in "
            "the skill; put what was decided on that date, and why, in the changes log "
            "(claude/agent-metrics/changes.md through log-change.sh, or the repo's own log)."]


def doc_lint_problems(change):
    lint = os.path.join(change.repo, "claude", "scripts", "doc_lint.py")
    if not os.path.isfile(lint):
        return []
    touched = [
        p for _, p, _, _ in change.files()
        if p in ("claude/AGENTS.md", "CLAUDE.md", "claude/hooks/guard.py", "claude/agent-metrics/rules.tsv",
                 "claude/agent-metrics/prose-budget.tsv", "copilot/work-overlay.md")
        or p.startswith(("claude/skills/", "codex/skills/", "claude/memory/", "claude/skills-attic/"))
    ]
    if not touched:
        return []
    r = subprocess.run([sys.executable, lint, "--repo", change.repo],
                       capture_output=True, text=True, timeout=30)
    if r.returncode == 0:
        return []
    lines = [line.strip() for line in r.stderr.splitlines() if line.strip()]
    return lines[:8] or ["doc-lint: failed"]


def pre_commit_problems(change):
    return (binary_problems(change) + cross_import_problems(change) + comment_problems(change)
            + skill_history_problems(change) + work_export_problems(change) + doc_lint_problems(change))


def main(argv=None):
    ap = argparse.ArgumentParser(description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["commit-msg", "pre-commit"])
    ap.add_argument("message_file", nargs="?")
    ap.add_argument("--repo", default=".")
    args = ap.parse_args(argv)
    try:
        probed = repo_probe(args.repo)
        if not probed or not probed[0]:
            print("repo_check: not a git repo, skipped", file=sys.stderr)
            return 0
        repo, git_dir, common, squash, active = probed
        if active:
            return 0
        change = Change(repo, git_dir=git_dir, common_dir=common, squash=squash)
        if args.mode == "commit-msg":
            if not args.message_file:
                ap.error("commit-msg needs the message file")
            with open(args.message_file, encoding="utf-8", errors="replace") as f:
                problems = commit_msg_problems(change, f.read())
        else:
            problems = pre_commit_problems(change)
    except Exception as e:
        print(f"repo_check: skipped, internal error: {type(e).__name__}: {e}", file=sys.stderr)
        return 0
    for line in problems:
        print(line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
