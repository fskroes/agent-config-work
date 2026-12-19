#!/usr/bin/env python3
USAGE = """Keep and read a decision log: the TSV trail of why each decision of a task was made.

A log has six tab-separated columns: ts, phase, decision, why, evidence, result. A medium or large task
commits it at .decisions/<task-slug>.tsv in the repo the work changes, so the reason for a value travels
with the code and a later agent finds it with one command (`why`). Rows are append-only: a wrong row gets a
new row that supersedes it.

  decisions.py log <file> <phase> <decision> <why> <evidence> <result>
  decisions.py check <file> [<file> ...]
  decisions.py why <term> [<term> ...] [--repo PATH] [--all]
  decisions.py challenges <file> [<file> ...]
  decisions.py transcript [--project-dir DIR] [--session ID]

log         appends one row. Stamps ts in UTC (2026-11-28T09:02:00Z), writes the header when the file is
            empty or new, makes every cell one line (tab, CR, LF and other line breaks become a space),
            prefixes a cell that starts with = + - or @ with a single quote, and refuses an empty phase,
            decision, why or evidence. It opens the file for append only and holds an exclusive lock
            while it writes, so two agents that append at once each get a whole row and one header.
            It keeps the line ends of the file (CRLF stays CRLF) and adds a line break first when the
            last row has none. It never rewrites or truncates a row.
check       reads each log and prints one line per bad row: wrong header, wrong cell count, bad ts,
            empty phase, decision, why or evidence, a commit SHA in evidence that is not a commit of
            the repo that holds the log, a path or path:line in evidence that does not exist there.
            Evidence tokens: a hex word of 7 to 12 or of 40 characters with a digit and a letter is a SHA
            (unless preceded by thread, session, agent, run, worktree or id); a word with a / or a file name
            that ends in a common source, doc or data extension (.py, .sh, .ts, .md, .json, .tsv, .yml,
            .swift, .go and the like), with an optional :LINE or :START-END, is a path, relative to the repo
            root (or absolute). A repo-relative path that was deleted or renamed after logging still passes
            when git history holds it, and a repo-relative path:line whose file later shrank still passes
            when the line existed at the row's commit (or its parent, or HEAD for an uncommitted row). URLs,
            #123, plain words, abbreviations like e.g and i.e, library names
            like Next.js or Node.js, IANA timezones, rate units (tok/s, latency/run), single-letter slash pairs
            (e/g), common slash prose (before/after), and quoted multi-word test names are not checked.
            CRLF line ends are read like LF. A row of phase challenge must have a decision that starts
            with one of: verdict go, verdict shrink, verdict stop, answer accept, answer overrule (then
            the end of the cell, or ": " and more text), and an answer row must follow a shrink or stop verdict.
why         prints the top 10 matching rows of .decisions/*.tsv (pass --all for every row) whose cells hold
            the terms (any case, plus decimal/percent equivalents like 0.005 and 0.5%): rows matching more
            terms first, active tree rows before superseded or deleted git history, newest ts first, with
            superseding rows attached. When no row matches directly in a git repo, falls back to files where
            git grep finds the term and prints rows citing those files. --repo defaults to the current folder.
challenges  counts the challenge stage of large tasks across the logs given (one log is one task). Per log
            the last verdict row counts, and the last answer row after it. Prints one line per log, then:
              logs N  challenged N  go N  shrink N  stop N
              shrink: accepted N  overruled N  unanswered N
              stop: accepted N  overruled N  unanswered N
              changed N of N challenged (P%)
            changed is a shrink or stop that Fernando accepted: the challenge changed the scope or
            stopped the task. A log with no challenge row prints "no challenge". A bad challenge row
            (see check) is printed as path:line: reason, and the exit is 1.
transcript  prints the path of this run's Claude Code transcript:
            ~/.claude/projects/<project dir with every non-alphanumeric character as ->/<session id>.jsonl.
            The session id comes from CLAUDE_CODE_SESSION_ID, the project dir from CLAUDE_PROJECT_DIR,
            else the current folder. It never lists or reads other transcripts.

Examples:
  decisions.py log .decisions/csv-export.tsv build "batch size 37" "the Utrecht label printer jams at 38" \\
      "ops/printer.log:12, commit 3a9f1c2" "tests green"
  decisions.py check .decisions/csv-export.tsv
  decisions.py why BATCH_SIZE --repo ~/dev/shop
  decisions.py log .decisions/csv-export.tsv challenge "verdict shrink: CSV only, no PDF" \
      "nobody opened the PDF export in 90 days" "reviewer agent, request and outcome only" "asked Fernando"
  decisions.py log .decisions/csv-export.tsv challenge "answer accept: CSV only" \
      "Fernando: fine, drop the PDF" "Fernando in this session" "scope cut to CSV"
  decisions.py challenges .decisions/*.tsv
  column -s$'\\t' -t .decisions/csv-export.tsv     render a log in a terminal

Exit: 0 done (check: every row good; why: at least one row matched), 1 check or challenges found a bad row,
why matched nothing, or transcript is missing, 2 bad usage or a file that cannot be read or written.
"""
import argparse
import datetime as dt
import fcntl
import os
import re
import subprocess
import sys
try:
    from zoneinfo import available_timezones
except ImportError:
    available_timezones = None

HEADER = ("ts", "phase", "decision", "why", "evidence", "result")
FORMULA_START = ("=", "+", "-", "@")
LINE_BREAKS = re.compile(r"[\t\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]")
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SHA_RE = re.compile(r"^(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])(?:[0-9a-f]{7,12}|[0-9a-f]{40})$")
SHA_MID_RE = re.compile(r"^(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{13,39}$")
NON_COMMIT_PREV = frozenset({"thread", "session", "agent", "run", "worktree", "id"})
LINE_SUFFIX = re.compile(r"^(.+?)(?::(\d+)(?:-(\d+))?|#L(\d+)(?:-L(\d+))?)$")
BLAME_HEADER = re.compile(r"^([0-9a-f]{40}) \d+ (\d+)(?: \d+)?$")
ZERO_SHA = "0" * 40
FILE_EXTENSIONS = (
    "py", "pyi", "sh", "bash", "zsh", "fish", "js", "mjs", "cjs", "ts", "mts", "tsx", "jsx", "vue", "svelte",
    "md", "mdx", "rst", "txt", "json", "jsonl", "ndjson", "tsv", "csv", "yml", "yaml", "toml", "ini", "cfg",
    "conf", "env", "lock", "xml", "plist", "html", "htm", "css", "scss", "sass", "less", "sql", "swift", "m",
    "mm", "h", "hpp", "c", "cc", "cpp", "go", "rs", "rb", "java", "kt", "kts", "gradle", "php", "pl", "lua",
    "r", "ipynb", "tmpl", "tpl", "j2", "jinja", "mustache", "svg", "png", "jpg", "jpeg", "gif", "webp", "pdf",
    "log", "diff", "patch", "pbxproj", "xcconfig", "entitlements", "storyboard", "xib", "strings",
)
FILE_NAME = re.compile(r"^[\w.-]*\w\.(?:" + "|".join(FILE_EXTENSIONS) + r")$", re.IGNORECASE)
ABBREVIATION = re.compile(r"^[A-Za-z]\.[A-Za-z]$")
LIBRARY_NAME = re.compile(r"^[A-Z][A-Za-z0-9]*\.js$")
RATIO = re.compile(r"^\d+/\d+$")
SINGLE_LETTER_PAIR = re.compile(r"^[A-Za-z]/[A-Za-z]$")
SLASH_UNIT = re.compile(
    r"^(?:tok|tokens|ms|s|sec|b|kb|mb|gb|kib|mib|l|ml|eur|usd|km|m|px|req|ops|op|calls|rows|items|frames|"
    r"latency|time|cost|rate|bytes|chars|words|lines|pages|hits|queries|runs|err|errors)/"
    r"(?:s|ms|min|h|hr|day|wk|mo|yr|km|m|l|op|ops|req|run|runs|call|calls|row|rows|sec|px|pt|kb|mb|gb|tok)$",
    re.IGNORECASE,
)
SLASH_PROSE = frozenset({
    "before/after", "pass/fail", "true/false", "yes/no", "on/off", "read/write", "input/output",
    "start/end", "min/max", "open/closed", "and/or", "either/or", "up/down", "left/right",
    "light/dark", "high/low", "old/new", "in/out",
})
QUOTED_PHRASE = re.compile(r"(?<!\w)'[^'\t]*\s[^'\t]*'(?!\w)")
SUPERSEDED_TS_RE = re.compile(r"\bsupersed(?:ed|es|e)\b[^:]*?\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\b", re.I)
SUPERSEDED_TIME_RE = re.compile(r"\bsupersed(?:ed|es|e)\b[^:]*?(?<![T\d:-])(\d{2}:\d{2}(?::\d{2})?)Z?(?!:\d|\d)", re.I)
SUPERSEDED_PHASE_RE = re.compile(r"\bsupersed(?:ed|es|e)\s+(?:paths|rows)\s+of\s+(?:the\s+)?([A-Za-z0-9_-]+)\s+rows\b", re.I)
TEMP_PREFIXES = ("/tmp/", "/private/tmp/", "/var/folders/")
TOKEN_SPLIT = re.compile(r"[\s,;]+")
TOKEN_TRIM = "`'\"()[]<>"
REQUIRED = ("phase", "decision", "why", "evidence")
LOG_DIR = ".decisions"
CHALLENGE = "challenge"
CHALLENGE_CELL = re.compile(r"^(verdict|answer) ([a-z]+)(?:: .*)?$")
CHALLENGE_WORDS = {"verdict": ("go", "shrink", "stop"), "answer": ("accept", "overrule")}
_TIMEZONES = None


def timezones():
    global _TIMEZONES
    if _TIMEZONES is None:
        try:
            _TIMEZONES = frozenset(available_timezones()) if available_timezones else frozenset()
        except Exception:
            _TIMEZONES = frozenset()
    return _TIMEZONES


def is_non_path_slash(name):
    return (
        "/" in name
        and (
            name in timezones()
            or name.lower() in SLASH_PROSE
            or bool(SINGLE_LETTER_PAIR.match(name))
            or bool(SLASH_UNIT.match(name))
        )
    )


class UsageError(Exception):
    pass


def clean(value):
    v = LINE_BREAKS.sub(" ", value).strip()
    return "'" + v if v.startswith(FORMULA_START) else v


def utc_now():
    return dt.datetime.now(dt.timezone.utc).strftime(TS_FORMAT)


def split_lines(data):
    lines = data.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def outside_repo_paths(evidence, repo):
    bad = []
    real_repo = os.path.realpath(repo) if repo else None
    prev = ""
    cleaned = QUOTED_PHRASE.sub(" ", evidence)
    for raw in TOKEN_SPLIT.split(cleaned):
        token = raw.strip(TOKEN_TRIM).rstrip(".:").strip(TOKEN_TRIM)
        if not token or "://" in token or token.startswith("#"):
            prev = token.lower()
            continue
        if SHA_RE.match(token) or (prev == "commit" and SHA_MID_RE.match(token)):
            prev = token.lower()
            continue
        m = LINE_SUFFIX.match(token)
        name = m.group(1) if m else token
        prev = token.lower()
        if ABBREVIATION.match(name) or RATIO.match(name) or is_non_path_slash(name) or not ("/" in name or (FILE_NAME.match(name) and not LIBRARY_NAME.match(name))):
            continue
        expanded = os.path.expanduser(name)
        if expanded.startswith(TEMP_PREFIXES):
            bad.append(name)
            continue
        if real_repo:
            full = os.path.realpath(expanded if os.path.isabs(expanded) else os.path.join(real_repo, expanded))
            if full != real_repo and not full.startswith(real_repo + os.sep):
                bad.append(name)
        elif os.path.isabs(expanded) or os.path.normpath(expanded).startswith(".."):
            bad.append(name)
    return bad


def append_row(path, cells, now=utc_now):
    row = [now()] + [clean(c) for c in cells]
    missing = [name for name, value in zip(HEADER, row) if name in REQUIRED and not value]
    if missing:
        raise UsageError(f"empty {', '.join(missing)}: every row needs a phase, a decision, a why and evidence")
    folder = os.path.dirname(os.path.abspath(path))
    probe = folder
    while probe and not os.path.isdir(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    repo = repo_root(probe) if os.path.isdir(probe) else None
    outside = outside_repo_paths(row[4], repo)
    if outside:
        raise UsageError(f"evidence path {outside[0]} is outside the repo; cite a repo-relative path")
    os.makedirs(folder, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        size = os.fstat(fd).st_size
        eol, prefix = "\n", ""
        if size:
            with open(path, "rb") as f:
                first = f.readline()
                f.seek(-1, os.SEEK_END)
                last = f.read(1)
            eol = "\r\n" if first.endswith(b"\r\n") else "\n"
            if last != b"\n":
                prefix = eol
        text = prefix
        if not size:
            text += "\t".join(HEADER) + eol
        text += "\t".join(row) + eol
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    return row


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)


def repo_root(path):
    r = git(path, "rev-parse", "--show-toplevel")
    return r.stdout.strip() if r.returncode == 0 else None


def is_commit(repo, sha):
    return git(repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def line_count_bytes(data):
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def line_count(path):
    with open(path, "rb") as f:
        return line_count_bytes(f.read())


def historical_commit_for(repo, name, cache):
    key = (repo, name)
    if key in cache:
        return cache[key]
    r = git(repo, "log", "-n", "1", "--diff-filter=AMCR", "--format=%H", "--", name)
    sha = r.stdout.strip() if r.returncode == 0 else ""
    cache[key] = sha or None
    return cache[key]


def historical_line_count(repo, sha, name, cache=None):
    key = ("lines", repo, sha, name)
    if cache is not None and key in cache:
        return cache[key]
    kind = git(repo, "cat-file", "-t", f"{sha}:{name}")
    if kind.returncode != 0 or kind.stdout.strip() != "blob":
        result = None
    else:
        r = subprocess.run(["git", "-C", repo, "show", f"{sha}:{name}"], capture_output=True)
        result = line_count_bytes(r.stdout) if r.returncode == 0 else None
    if cache is not None:
        cache[key] = result
    return result


def row_blame_commits(repo, log_path, cache):
    key = ("blame", repo, log_path)
    if key in cache:
        return cache[key]
    commits = {}
    if repo and log_path:
        rel_log = os.path.relpath(os.path.realpath(log_path), os.path.realpath(repo))
        if rel_log != ".." and not rel_log.startswith(".." + os.sep) and not os.path.isabs(rel_log):
            r = git(repo, "blame", "--porcelain", "--", rel_log)
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    if line.startswith("\t"):
                        continue
                    m = BLAME_HEADER.match(line)
                    if m:
                        commits[int(m.group(2))] = m.group(1)
    cache[key] = commits
    return commits


def line_valid_historically(repo, name, last, log_path, row_num, cache):
    if repo is None:
        return False
    sha = row_blame_commits(repo, log_path, cache).get(row_num) if (log_path and row_num is not None) else None
    revs = (sha, f"{sha}^") if (sha and sha != ZERO_SHA) else ("HEAD",)
    for rev in revs:
        n = historical_line_count(repo, rev, name, cache)
        if n is not None and last <= n:
            return True
    return False


def evidence_problems(evidence, repo, base, hist_cache=None, log_path=None, row_num=None):
    problems = []
    prev = ""
    cache = hist_cache if hist_cache is not None else {}
    cleaned = QUOTED_PHRASE.sub(" ", evidence)
    for raw in TOKEN_SPLIT.split(cleaned):
        token = raw.strip(TOKEN_TRIM).rstrip(".:").strip(TOKEN_TRIM)
        if not token or "://" in token or token.startswith("#"):
            prev = token.lower()
            continue
        if SHA_RE.match(token) or (prev == "commit" and SHA_MID_RE.match(token)):
            if prev not in NON_COMMIT_PREV:
                if repo is None:
                    problems.append(f"commit {token} cannot be checked: the log is not in a git repo")
                elif not is_commit(repo, token):
                    problems.append(f"commit {token} is not in the repo")
            prev = token.lower()
            continue
        m = LINE_SUFFIX.match(token)
        name, start, end = (m.group(1), m.group(2) or m.group(4), m.group(3) or m.group(5)) if m else (token, None, None)
        prev = token.lower()
        if ABBREVIATION.match(name) or RATIO.match(name) or is_non_path_slash(name) or not ("/" in name or (FILE_NAME.match(name) and not LIBRARY_NAME.match(name))):
            continue
        expanded = os.path.expanduser(name)
        rel_name = os.path.normpath(expanded)
        is_repo_rel = (repo is not None and not os.path.isabs(expanded)
                       and rel_name != ".." and not rel_name.startswith(".." + os.sep) and rel_name != ".")
        full = os.path.join(base, expanded)
        if not os.path.exists(full):
            sha = historical_commit_for(repo, rel_name, cache) if is_repo_rel else None
            if not sha:
                problems.append(f"path {name} does not exist")
                continue
            if start is not None:
                n = historical_line_count(repo, sha, rel_name, cache)
                if n is None:
                    problems.append(f"{token}: {name} is a folder, it has no lines")
                    continue
                last = int(end or start)
                if int(start) < 1 or last < int(start):
                    problems.append(f"{token}: {name} has {n} lines")
                elif last > n and not line_valid_historically(repo, rel_name, last, log_path, row_num, cache):
                    problems.append(f"{token}: {name} has {n} lines")
            continue
        if start is not None:
            if os.path.isdir(full):
                problems.append(f"{token}: {name} is a folder, it has no lines")
                continue
            last = int(end or start)
            n = line_count(full)
            if int(start) < 1 or last < int(start):
                problems.append(f"{token}: {name} has {n} lines")
            elif last > n and not (is_repo_rel and line_valid_historically(repo, rel_name, last, log_path, row_num, cache)):
                problems.append(f"{token}: {name} has {n} lines")
    return problems


def challenge_kind(decision):
    m = CHALLENGE_CELL.match(decision)
    if not m or m.group(2) not in CHALLENGE_WORDS[m.group(1)]:
        return None
    return m.group(1), m.group(2)


def challenge_rows(rows):
    bad, found, verdict = [], [], None
    for n, row in rows:
        if row["phase"] != CHALLENGE:
            continue
        kind = challenge_kind(row["decision"])
        if kind is None:
            bad.append((n, "challenge decision must start with verdict go, verdict shrink, verdict stop, "
                           "answer accept or answer overrule"))
            continue
        if kind[0] == "verdict":
            verdict = kind[1]
        elif verdict not in ("shrink", "stop"):
            bad.append((n, "challenge answer with no shrink or stop verdict before it"))
            continue
        found.append((n, kind))
    return bad, found


def superseded_map(parsed):
    superseded = {}
    for m, row in parsed:
        dec = row["decision"]
        ts_hits = set(SUPERSEDED_TS_RE.findall(dec))
        time_hits = set(SUPERSEDED_TIME_RE.findall(dec))
        phase_hits = {p.lower() for p in SUPERSEDED_PHASE_RE.findall(dec)}
        if not (ts_hits or time_hits or phase_hits):
            continue
        m_date = row["ts"][:10]
        for n, prev in parsed:
            if n >= m:
                break
            matched = False
            if prev["ts"] in ts_hits:
                matched = True
            elif time_hits and prev["ts"][:10] == m_date and len(prev["ts"]) >= 19:
                hms = prev["ts"][11:19]
                hm = prev["ts"][11:16]
                if hms in time_hits or hm in time_hits:
                    matched = True
            elif phase_hits and prev["phase"].lower() in phase_hits:
                matched = True
            if matched:
                superseded.setdefault(n, []).append(m)
    return superseded


def check_lines(lines, repo, base, log_path=None):
    bad = []
    good = []
    if not lines:
        return [(1, "the file is empty, it needs the header line")]
    if tuple(lines[0].split("\t")) != HEADER:
        bad.append((1, "wrong header, want: " + " ".join(HEADER)))
    parsed = []
    for n, line in enumerate(lines[1:], 2):
        cells = line.split("\t")
        if tuple(cells) == HEADER:
            bad.append((n, "header repeated inside the log"))
            continue
        if len(cells) != len(HEADER):
            bad.append((n, f"{len(cells)} cells, want {len(HEADER)}"))
            continue
        parsed.append((n, dict(zip(HEADER, cells))))
    superseded = superseded_map(parsed)
    hist_cache = {}
    for n, row in parsed:
        if not TS_RE.match(row["ts"]):
            bad.append((n, f"bad ts {row['ts']!r}, want UTC like 2026-11-28T09:02:00Z"))
        else:
            try:
                dt.datetime.strptime(row["ts"], TS_FORMAT)
            except ValueError:
                bad.append((n, f"bad ts {row['ts']!r}, not a real time"))
        for name in REQUIRED:
            if not row[name].strip():
                bad.append((n, f"empty {name}"))
        if n not in superseded:
            for p in evidence_problems(row["evidence"], repo, base, hist_cache, log_path=log_path, row_num=n):
                bad.append((n, f"evidence: {p}"))
        good.append((n, row))
    bad += challenge_rows(good)[0]
    return sorted(bad, key=lambda b: b[0])


def check_file(path):
    try:
        with open(path, "rb") as f:
            data = f.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise UsageError(f"cannot read {path}: {e}")
    folder = os.path.dirname(os.path.abspath(path))
    repo = repo_root(folder)
    return check_lines(split_lines(data), repo, repo or folder, log_path=path)


def parse_rows(data):
    lines = split_lines(data)
    out = []
    for n, line in enumerate(lines, 1):
        cells = line.split("\t")
        if tuple(cells) == HEADER or not line.strip():
            continue
        out.append((n, line, cells))
    return out


WHY_LIMIT = 10
DATE_LIKE_RE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{2}:\d{2}")
NUMERIC_RE = re.compile(r"^\d+(?:\.\d+)?$")
PERCENT_RE = re.compile(r"^\d+(?:\.\d+)?%$")
UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
HEX_ID_RE = re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b", re.IGNORECASE)
SIBILANT_ES_RE = re.compile(r"(?:ch|sh|x|s|z)es$")
BRACKET_NOISE = re.compile(r"[\[\](),]+")
GENERIC_PARTS = frozenset({
    "true", "false", "none", "null", "self", "this", "that", "from", "with", "into",
    "over", "under", "test", "tests", "data", "file", "line", "name", "type", "value",
    "size", "list", "dict", "code", "path", "default", "config", "check", "count",
})


def term_variants(term):
    t = term.strip()
    out = [t.casefold()]
    if re.fullmatch(r"0\.\d+", t):
        val = float(t)
        if 0 < val < 1:
            out.append(f"{val * 100:g}%".casefold())
    elif re.fullmatch(r"\d+(?:\.\d+)?%", t):
        val = float(t[:-1])
        if 0 < val < 100:
            out.append(f"{val / 100:g}".casefold())
    stripped = " ".join(BRACKET_NOISE.sub(" ", t).split()).casefold()
    if len(stripped) >= 3 and stripped not in out:
        out.append(stripped)
    return out


def expanded_variants(term):
    out = list(term_variants(term))
    t = term.strip()
    if NUMERIC_RE.match(t) or PERCENT_RE.match(t):
        return out
    camel = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", t)
    parts = [p.casefold() for p in re.split(r"[^A-Za-z0-9]+", camel) if p]
    candidates = []
    for p in parts:
        if len(p) >= 4 and p not in GENERIC_PARTS:
            candidates.append(p)
        stem = None
        if SIBILANT_ES_RE.search(p):
            stem = p[:-2]
        elif p.endswith("s") and not p.endswith("ss"):
            stem = p[:-1]
        if stem and len(stem) >= 4 and stem not in GENERIC_PARTS:
            candidates.append(stem)
    for c in candidates:
        if c not in out:
            out.append(c)
    return out


def strip_ids(text):
    return HEX_ID_RE.sub(" ", UUID_RE.sub(" ", text))


def variant_in_cells(variant, cells):
    target = cells if DATE_LIKE_RE.search(variant) else cells[1:]
    if NUMERIC_RE.match(variant):
        pat = re.compile(rf"(?<![A-Za-z0-9._]){re.escape(variant)}(?![0-9.])")
        return any(pat.search(strip_ids(c)) for c in target)
    if PERCENT_RE.match(variant):
        pat = re.compile(rf"(?<![0-9.]){re.escape(variant)}")
        return any(pat.search(c) for c in target)
    return any(variant in c.casefold() for c in target)


def matches(cells, term):
    return any(variant_in_cells(v, cells) for v in term_variants(term))


def match_score(cells, variant_groups):
    return sum(1 for vs in variant_groups if any(variant_in_cells(v, cells) for v in vs))


def code_files_for(repo, terms):
    files = []
    seen = set()
    for term in terms:
        t = term.strip()
        if len(t) < 3 or t.isdigit():
            continue
        r = git(repo, "grep", "-l", "-F", "--", t, "--", f":!{LOG_DIR}")
        if r.returncode != 0:
            continue
        found = [line.strip() for line in r.stdout.splitlines() if line.strip()]
        if 1 <= len(found) <= 5:
            for path in found:
                if path not in seen:
                    seen.add(path)
                    files.append(path)
    return files


def is_path_term(term):
    t = term.strip()
    return ("/" in t and not is_non_path_slash(t) and not RATIO.match(t)) or (
        bool(FILE_NAME.match(t)) and not bool(LIBRARY_NAME.match(t))
    )


def tree_superseded_index(tree):
    by_file = {}
    row_by_loc = {}
    for where, _, cells in tree:
        if ":" not in where or len(cells) != len(HEADER):
            continue
        fpath, ln_s = where.rsplit(":", 1)
        if not ln_s.isdigit():
            continue
        ln = int(ln_s)
        by_file.setdefault(fpath, []).append((ln, dict(zip(HEADER, cells))))
        row_by_loc[(fpath, ln)] = (where, cells)
    sup_by_file = {fpath: superseded_map(rows) for fpath, rows in by_file.items()}
    return sup_by_file, row_by_loc


def attach_superseding(hits, sup_by_file, row_by_loc):
    seen = {w.split(" (via ", 1)[0] for w, _ in hits}
    out = []
    for where, cells in hits:
        out.append((where, cells))
        loc = where.split(" (via ", 1)[0]
        if ":" not in loc:
            continue
        fpath, ln_s = loc.rsplit(":", 1)
        if not ln_s.isdigit():
            continue
        for sup_ln in sup_by_file.get(fpath, {}).get(int(ln_s), ()):
            sup_where, sup_cells = row_by_loc[(fpath, sup_ln)]
            if sup_where not in seen:
                seen.add(sup_where)
                out.append((sup_where, sup_cells))
    return out


def tree_rows(repo):
    folder = os.path.join(repo, LOG_DIR)
    found = []
    if not os.path.isdir(folder):
        return found
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not name.endswith(".tsv") or not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            data = f.read().decode("utf-8", errors="replace")
        for n, line, cells in parse_rows(data):
            found.append((f"{LOG_DIR}/{name}:{n}", line, cells))
    return found


def history_rows(repo, present):
    r = git(repo, "log", "-p", "--no-color", "--no-renames", "--no-ext-diff", "--format=@@commit %H %cs",
            "--", f"{LOG_DIR}/*.tsv")
    if r.returncode:
        return []
    found, seen, commit, day, path = [], set(), "", "", ""
    for raw in r.stdout.split("\n"):
        if raw.startswith("@@commit "):
            _, commit, day = raw.split(" ", 2)
        elif raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
        elif raw.startswith("--- "):
            continue
        elif raw.startswith("+") and path:
            line = raw[1:].rstrip("\r")
            cells = line.split("\t")
            if tuple(cells) == HEADER or not line.strip() or line in present or line in seen:
                continue
            seen.add(line)
            found.append((f"{path}@{commit[:10]} ({day}, deleted from the tree)", line, cells))
    return found


def show(where, cells):
    print(where)
    names = HEADER if len(cells) == len(HEADER) else [f"cell{i}" for i in range(1, len(cells) + 1)]
    for name, value in zip(names, cells):
        print(f"  {name:<9} {value}")


def rank_rows(entries, sup_by_file):
    def is_sup(where):
        loc = where.split(" (via ", 1)[0]
        if ":" not in loc:
            return 0
        fpath, ln_s = loc.rsplit(":", 1)
        return 1 if (ln_s.isdigit() and int(ln_s) in sup_by_file.get(fpath, {})) else 0

    ordered = sorted(entries, key=lambda e: (e[3][0] if e[3] else ""), reverse=True)
    ordered.sort(key=lambda e: (-e[0], -e[1], e[2], is_sup(e[4])))
    return [(e[4], e[3]) for e in ordered]


def collect_matches(tagged, p_groups, f_groups):
    all_hit, any_hit = [], []
    for is_hist, w, c in tagged:
        ps = match_score(c, p_groups)
        if not ps:
            continue
        fs = match_score(c, f_groups) if f_groups else 0
        entry = (ps, fs, is_hist, c, w)
        if ps == len(p_groups):
            all_hit.append(entry)
        any_hit.append(entry)
    return all_hit, any_hit


def cmd_why(terms, repo_arg, show_all=False):
    if isinstance(terms, str):
        terms = [terms]
    terms = [t.strip() for t in terms if t.strip()]
    if not terms:
        raise UsageError("why needs a non-empty term")
    start = os.path.abspath(os.path.expanduser(repo_arg or os.getcwd()))
    if not os.path.isdir(start):
        raise UsageError(f"no folder {start}")
    repo = repo_root(start)
    in_git = repo is not None
    repo = repo or start
    tree = tree_rows(repo)
    present = {line for _, line, _ in tree}
    history = history_rows(repo, present) if in_git else []
    sup_by_file, row_by_loc = tree_superseded_index(tree)
    tagged = [(0, w, c) for w, _, c in tree] + [(1, w, c) for w, _, c in history]
    primary = [t for t in terms if not is_path_term(t)]
    files = [t for t in terms if is_path_term(t)]
    if not primary:
        primary, files = files, []
    p_groups = [term_variants(t) for t in primary]
    f_groups = [term_variants(t) for t in files]
    hits = []
    all_primary, any_primary = collect_matches(tagged, p_groups, f_groups)
    if all_primary:
        hits = rank_rows(all_primary, sup_by_file)
    else:
        exp_groups = [expanded_variants(t) for t in primary]
        all_exp, any_exp = collect_matches(tagged, exp_groups, f_groups)
        if all_exp:
            hits = rank_rows(all_exp, sup_by_file)
        elif any_primary:
            hits = rank_rows(any_primary, sup_by_file)
        elif any_exp:
            hits = rank_rows(any_exp, sup_by_file)
        elif f_groups:
            file_entries = []
            for is_hist, w, c in tagged:
                fs = match_score(c, f_groups)
                if fs:
                    file_entries.append((fs, 0, is_hist, c, w))
            if file_entries:
                hits = rank_rows(file_entries, sup_by_file)
    if not hits and in_git and tagged:
        anchor_files = code_files_for(repo, primary)
        if anchor_files:
            seen_where = set()
            anchor_entries = []
            for fpath in anchor_files:
                low_path = fpath.casefold()
                for is_hist, w, c in tagged:
                    if w in seen_where:
                        continue
                    if any(low_path in cell.casefold() for cell in c):
                        seen_where.add(w)
                        anchor_entries.append((1, 0, is_hist, c, f"{w} (via {fpath})"))
            if anchor_entries:
                hits = rank_rows(anchor_entries, sup_by_file)
    if hits:
        hits = attach_superseding(hits, sup_by_file, row_by_loc)
    omitted = 0
    if not show_all and len(hits) > WHY_LIMIT:
        omitted = len(hits) - WHY_LIMIT
        hits = hits[:WHY_LIMIT]
    for i, (where, cells) in enumerate(hits):
        if i:
            print()
        show(where, cells)
    if omitted:
        print(f"\n... and {omitted} more matching rows (pass --all or add a term to narrow)")
    if hits:
        return 0
    label = terms[0] if len(terms) == 1 else " ".join(terms)
    where = f"{repo}/{LOG_DIR}/*.tsv"
    scope = f"{len(tree)} rows in the tree, {len(history)} deleted rows in git history" if in_git else \
        f"{len(tree)} rows in the tree, no git history (not a git repo)"
    print(f"decisions: no row matches {label!r} in {where} ({scope}). No logged reason; try a shorter term, "
          f"then `git log -S {label!r}` and the why skill.", file=sys.stderr)
    return 1


def challenge_of(path):
    try:
        with open(path, "rb") as f:
            data = f.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise UsageError(f"cannot read {path}: {e}")
    rows = [(n, dict(zip(HEADER, cells))) for n, _, cells in parse_rows(data) if len(cells) == len(HEADER)]
    bad, found = challenge_rows(rows)
    verdict, answer = None, None
    for _, (kind, word) in found:
        if kind == "verdict":
            verdict, answer = word, None
        else:
            answer = word
    return bad, verdict, answer


def tally(results):
    t = {"logs": len(results), "challenged": 0, "go": 0, "shrink": 0, "stop": 0}
    for v in ("shrink", "stop"):
        for a in ("accept", "overrule", None):
            t[(v, a)] = 0
    for verdict, answer in results:
        if verdict is None:
            continue
        t["challenged"] += 1
        t[verdict] += 1
        if verdict != "go":
            t[(verdict, answer)] += 1
    t["changed"] = t[("shrink", "accept")] + t[("stop", "accept")]
    return t


def cmd_challenges(paths):
    results, code = [], 0
    for path in paths:
        bad, verdict, answer = challenge_of(path)
        for n, reason in bad:
            print(f"{path}:{n}: {reason}")
            code = 1
        results.append((verdict, answer))
        state = "no challenge" if verdict is None else f"verdict {verdict}" + (
            "" if verdict == "go" else f", answer {answer or 'none yet'}")
        print(f"{path}: {state}")
    t = tally(results)
    print(f"logs {t['logs']}  challenged {t['challenged']}  go {t['go']}  shrink {t['shrink']}  stop {t['stop']}")
    for v in ("shrink", "stop"):
        print(f"{v}: accepted {t[(v, 'accept')]}  overruled {t[(v, 'overrule')]}  unanswered {t[(v, None)]}")
    share = f"{round(100 * t['changed'] / t['challenged'])}%" if t["challenged"] else "n/a"
    print(f"changed {t['changed']} of {t['challenged']} challenged ({share})")
    return code


def cmd_transcript(project_dir, session):
    session = session or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not re.fullmatch(r"[A-Za-z0-9-]+", session or ""):
        raise UsageError("no session id: set CLAUDE_CODE_SESSION_ID or pass --session")
    base = os.path.abspath(os.path.expanduser(project_dir or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    munged = re.sub(r"[^A-Za-z0-9]", "-", base)
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    path = os.path.join(home, "projects", munged, f"{session}.jsonl")
    print(path)
    if os.path.isfile(path):
        return 0
    print(f"decisions: {path} does not exist; pass --project-dir with the folder this session started in",
          file=sys.stderr)
    return 1


def parser():
    p = argparse.ArgumentParser(prog="decisions.py", description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser("log", help="append one row")
    lg.add_argument("file")
    for name in HEADER[1:]:
        lg.add_argument(name)
    ck = sub.add_parser("check", help="exit 1 with a reason per bad row")
    ck.add_argument("files", nargs="+")
    wh = sub.add_parser("why", help="print the rows whose cells hold any term, tree and git history")
    wh.add_argument("terms", nargs="+")
    wh.add_argument("--repo")
    wh.add_argument("--all", action="store_true", help="print every matching row without the default cap")
    ch = sub.add_parser("challenges", help="count challenge verdicts and Fernando's answers across logs")
    ch.add_argument("files", nargs="+")
    tr = sub.add_parser("transcript", help="print this run's transcript path")
    tr.add_argument("--project-dir")
    tr.add_argument("--session")
    return p


def cmd_log(args):
    if args[:1] == ["--"]:
        args = args[1:]
    if len(args) != len(HEADER):
        raise UsageError(f"log takes {len(HEADER)} arguments, got {len(args)}: "
                         "log <file> <phase> <decision> <why> <evidence> <result>")
    try:
        append_row(args[0], args[1:])
    except OSError as e:
        raise UsageError(f"cannot write {args[0]}: {e}")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["log"] and not set(argv[1:2]) & {"-h", "--help"}:
        try:
            return cmd_log(argv[1:])
        except UsageError as e:
            print(f"decisions: {e}", file=sys.stderr)
            return 2
    a = parser().parse_args(argv)
    try:
        if a.cmd == "check":
            code = 0
            for path in a.files:
                for n, reason in check_file(path):
                    print(f"{path}:{n}: {reason}")
                    code = 1
            return code
        if a.cmd == "why":
            return cmd_why(a.terms, a.repo, show_all=a.all)
        if a.cmd == "challenges":
            return cmd_challenges(a.files)
        return cmd_transcript(a.project_dir, a.session)
    except UsageError as e:
        print(f"decisions: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
