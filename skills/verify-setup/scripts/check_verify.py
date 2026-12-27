#!/usr/bin/env python3
from __future__ import annotations
USAGE = """check_verify: test a repo's verify skill against the verify contract. Stdlib only.

The contract is in ../SKILL.md ("The contract"). This script is its executable form:
the SessionStart hook, the weekly report, the evals and every critic call it, so the
rules live here once.

  check_verify.py [REPO]                    static: skill file, sections, verify command, coverage
  check_verify.py [REPO] --run              static, then run the verify command and check its output
  check_verify.py [REPO] --output F --exit N   check a saved stdout (F) and exit code (N), no run
  check_verify.py --scan DIR                one TSV row per git repo under DIR
  check_verify.py [REPO] --nudge            the SessionStart hook's message, or nothing

stdout is one JSON object (a TSV for --scan, plain text for --nudge). Exit 0 means the
contract holds (or, for --scan and --nudge, that the report was written), 1 means a rule
fails, 2 means bad usage or not a git repo.
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(os.path.realpath(__file__)).parents[3] / "hooks"))
import agent_config  # noqa: E402

sys.path.insert(0, str(Path(os.path.realpath(__file__)).parent))
import playtest  # noqa: E402

DEFAULT_CMD = "scripts/verify smoke"
SECTIONS = ("## Rule", "## When", "## Commands", "## Read the output", "## What it checks")
RUN_TIMEOUT = 1800
SHARED_FOLDERS = {Path("/"), Path.home().resolve(), Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()}
PASS_STATUSES = {"pass", "passed", "ok"}
FAIL_STATUSES = {"fail", "failed", "error"}
SKIP_STATUSES = {"skip", "skipped"}
COVERAGE_COUNT_KEYS = ("surfaces", "count", "checked", "total")


def git(repo: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def toplevel(path: Path) -> Path | None:
    top = git(path, "rev-parse", "--show-toplevel")
    return Path(top) if top else None


def tracked(repo: Path, *rels: str) -> set[str]:
    return set(git(repo, "ls-files", "--", *rels).splitlines()) if rels else set()


def _read(p: Path, limit: int = 200_000) -> str:
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def runtime_markers(repo: Path) -> list[str]:
    found: list[str] = []

    def pkg(p: Path) -> None:
        try:
            d = json.loads(_read(p))
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        scripts = d.get("scripts") if isinstance(d.get("scripts"), dict) else {}
        hits = sorted(k for k in scripts if k in ("start", "dev", "serve", "preview"))
        if hits:
            found.append(f"{p.relative_to(repo)} scripts: {', '.join(hits)}")
        elif d.get("bin"):
            found.append(f"{p.relative_to(repo)} bin")

    def pyproject(p: Path) -> None:
        if re.search(r"^\[(project\.scripts|tool\.poetry\.scripts)\]", _read(p), re.M):
            found.append(f"{p.relative_to(repo)} [project.scripts]")

    roots = [repo] + [repo / d for d in ("web", "frontend", "backend", "client", "server", "site")
                      if (repo / d).is_dir()]
    roots += [d for base in ("services", "apps", "packages") for d in sorted((repo / base).glob("*")) if d.is_dir()]
    for d in roots:
        if (d / "package.json").is_file():
            pkg(d / "package.json")
        if (d / "pyproject.toml").is_file():
            pyproject(d / "pyproject.toml")
    for name in ("manage.py", "app.py", "server.py", "main.py", "wsgi.py", "asgi.py", "Procfile", "Dockerfile",
                 "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", "config.ru",
                 "index.html"):
        if (repo / name).is_file():
            found.append(name)
    swift = _read(repo / "Package.swift")
    if ".executable(" in swift or "executableTarget(" in swift:
        found.append("Package.swift executable")
    xcode = sorted(repo.glob("*.xcodeproj")) + sorted(repo.glob("*/*.xcodeproj"))
    if xcode:
        found.append(str(xcode[0].relative_to(repo)))
    if (repo / "go.mod").is_file() and ((repo / "main.go").is_file() or any(repo.glob("cmd/*/main.go"))):
        found.append("go.mod main")
    cargo = _read(repo / "Cargo.toml")
    if cargo and ("[[bin]]" in cargo or (repo / "src" / "main.rs").is_file()):
        found.append("Cargo.toml bin")
    for build in ("pom.xml", "build.gradle", "build.gradle.kts"):
        text = _read(repo / build)
        if "spring-boot" in text or re.search(r"\bapplication\b", text):
            found.append(f"{build} application")
    return found


def find_skills(repo: Path) -> list[Path]:
    return sorted(p for p in (repo / ".claude" / "skills").glob("verify-*/SKILL.md") if p.is_file())


def frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"---\n(.*?)\n---\n", text.replace("\r\n", "\n"), re.S)
    if not m:
        return {}
    out: dict[str, str] = {}
    key = None
    for line in m.group(1).splitlines():
        if line.startswith((" ", "\t")):
            if key is not None and line.strip():
                out[key] = (out[key] + " " + line.strip()).strip()
            continue
        k, sep, v = line.partition(":")
        if not sep:
            key = None
            continue
        key, v = k.strip(), v.strip()
        if re.fullmatch(r"[>|][+-]?", v):
            v = ""
        elif len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[key] = v
    return out


CONFIG_KEYS = r"^((agent|claude)\.(verify|verifycmd|branchprefix)|remote\.origin\.url|user\.email)$"


def repo_config(repo: Path) -> dict[str, str]:
    out = {}
    for line in git(repo, "config", "--get-regexp", CONFIG_KEYS).splitlines():
        k, _, v = line.partition(" ")
        out[k.lower()] = v
    return out


def verify_cmd(repo: Path, cfg: dict[str, str] | None = None) -> str:
    cfg = repo_config(repo) if cfg is None else cfg
    return agent_config.pick(cfg, "verifyCmd") or DEFAULT_CMD


def static_check(repo: Path, cfg: dict[str, str] | None = None) -> dict:
    problems: list[str] = []
    skills = find_skills(repo)
    cmd = verify_cmd(repo, cfg)
    result = {"repo": str(repo), "skill": None, "verify_cmd": cmd, "problems": problems}
    if not skills:
        problems.append("no .claude/skills/verify-<app>/SKILL.md")
        return result
    if len(skills) > 1:
        problems.append(f"{len(skills)} verify skills ({', '.join(s.parent.name for s in skills)}): keep one")
    skill = skills[0]
    rel_skill = str(skill.relative_to(repo))
    result["skill"] = skill.parent.name
    text = _read(skill)
    fm = frontmatter(text)
    if fm.get("name") != skill.parent.name:
        problems.append(f"{rel_skill}: frontmatter name is {fm.get('name')!r}, the folder is {skill.parent.name!r}")
    if len(fm.get("description", "")) < 40:
        problems.append(f"{rel_skill}: description is missing or too short to say when to use it")
    for s in SECTIONS:
        if not re.search(rf"^{re.escape(s)}", text, re.M):
            problems.append(f"{rel_skill}: no '{s}' section")
    if "What a PASS means" not in text:
        problems.append(f"{rel_skill}: no 'What a PASS means' sentence in the Rule section")
    if "does not check" not in text:
        problems.append(f"{rel_skill}: no 'does not check' list")
    try:
        argv = shlex.split(cmd)
    except ValueError:
        argv = []
    script = os.path.normpath(argv[0]) if argv else ""
    if script and (os.path.isabs(script) or script == ".." or script.startswith(".." + os.sep)):
        known = tracked(repo, rel_skill)
        if rel_skill not in known:
            problems.append(f"{rel_skill} is not committed")
        problems.append(f"verify command {cmd!r} must start with a file inside the repo, such as scripts/verify")
        return result
    folder = os.path.dirname(script)
    known = tracked(repo, rel_skill, *([folder or script] if script else []))
    if rel_skill not in known:
        problems.append(f"{rel_skill} is not committed")
    if not argv:
        problems.append(f"verify command {cmd!r} cannot be read")
        return result
    if script not in text and argv[0] not in text:
        problems.append(f"{rel_skill} never names the verify command's file {argv[0]}")
    path = repo / script
    if not path.is_file():
        problems.append(f"verify command file {argv[0]} does not exist")
        return result
    if not os.access(path, os.X_OK):
        problems.append(f"{argv[0]} is not executable (chmod +x {argv[0]})")
    if script not in known:
        problems.append(f"{argv[0]} is not committed")
    helpers = sorted(k for k in known if folder and k.startswith(folder + "/") and k != script)
    if not has_coverage_source(repo, path, helpers):
        problems.append(f"no coverage check: neither {script} nor the tracked files next to it name 'coverage'")
    if (repo / playtest.CONFIG).is_file():
        try:
            playtest.load_config(repo)
        except playtest.ConfigError as e:
            problems.append(str(e))
    return result


CODE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".swift", ".go", ".rb", "")
COVERAGE_WORD = re.compile(r"(?<![\w.-])coverage(?![\w-])")


def has_coverage_source(repo: Path, script: Path, helpers: list[str]) -> bool:
    if COVERAGE_WORD.search(_read(script)):
        return True
    for rel in helpers:
        p = repo / rel
        if p.suffix in CODE_SUFFIXES and p.is_file() and COVERAGE_WORD.search(_read(p)):
            return True
    return False


def check_name(line: dict) -> str:
    v = line.get("name", line.get("check"))
    return v if isinstance(v, str) else ""


def check_failed(line: dict) -> bool | None:
    if isinstance(line.get("status"), str):
        return line["status"].lower() not in PASS_STATUSES | SKIP_STATUSES
    if isinstance(line.get("ok"), bool):
        return not line["ok"]
    return None


def check_skipped(line: dict) -> bool:
    if isinstance(line.get("status"), str):
        return line["status"].lower() in SKIP_STATUSES
    return line.get("skipped") is True


def is_coverage_check(line: dict) -> bool:
    name = check_name(line)
    return name == "coverage" or bool(re.match(r"coverage[.:]", name))


def coverage_zero_key(line: dict) -> str | None:
    containers = [line]
    if isinstance(line.get("detail"), dict):
        containers.append(line["detail"])
    for box in containers:
        for key in COVERAGE_COUNT_KEYS:
            if key not in box:
                continue
            val = box[key]
            if (isinstance(val, int) and not isinstance(val, bool) and val <= 0) or (
                    isinstance(val, (list, dict)) and len(val) == 0):
                return key
    return None


def output_check(stdout: str, code: int, repo: Path) -> dict:
    problems: list[str] = []
    checks: list[dict] = []
    summary = None
    lines = [l for l in stdout.splitlines() if l.strip()]
    for i, raw in enumerate(lines, 1):
        try:
            obj = json.loads(raw)
        except (ValueError, RecursionError):
            problems.append(f"stdout line {i} is not JSON (stdout carries JSON lines only): {raw[:80]!r}")
            continue
        if not isinstance(obj, dict):
            problems.append(f"stdout line {i} is not a JSON object")
            continue
        if obj.get("event") == "check":
            if summary is not None:
                problems.append(f"stdout line {i}: a check line after the summary line")
            checks.append(obj)
        elif obj.get("event") == "summary":
            if summary is not None:
                problems.append(f"stdout line {i}: a second summary line")
            summary = obj
            if i != len(lines):
                problems.append(f"the summary is line {i} of {len(lines)}: it must be the last stdout line")
    result = {"exit": code, "checks": len(checks), "summary": summary.get("summary") if summary else None,
              "artifacts": summary.get("artifacts") if summary else None, "problems": problems}
    if summary is None:
        problems.append('no {"event": "summary"} line on stdout')
        return result

    names = []
    for c in checks:
        n = check_name(c)
        if not n:
            problems.append(f"a check line has no name (key 'name' or 'check'): {json.dumps(c)[:80]}")
        else:
            names.append(n)
        if check_failed(c) is None:
            problems.append(f"check {n or '?'} says neither ok (true/false) nor status (pass/fail/skip)")
        elif isinstance(c.get("status"), str) and c["status"].lower() not in (
                PASS_STATUSES | FAIL_STATUSES | SKIP_STATUSES):
            problems.append(f"check {n or '?'} has status {c['status']!r}: use pass, fail or skip "
                            "(it counts as failed)")

    for key, kind in (("pass", bool), ("checks", int), ("failed", list), ("skipped", list), ("artifacts", str),
                      ("summary", str)):
        if not isinstance(summary.get(key), kind) or (kind is int and isinstance(summary.get(key), bool)):
            problems.append(f"summary key {key!r} is missing or not a {kind.__name__}")
    for key in ("failed", "skipped"):
        if isinstance(summary.get(key), list) and not all(isinstance(x, str) for x in summary[key]):
            problems.append(f"summary key {key!r} must be a list of check names (strings)")
    if problems:
        return result

    if summary["checks"] != len(checks):
        problems.append(f"summary says {summary['checks']} checks, stdout has {len(checks)} check lines")
    unknown = [f for f in summary["failed"] if f not in names]
    if unknown:
        problems.append(f"summary.failed names checks that have no check line: {unknown}")
    failed_lines = sorted({check_name(c) for c in checks if check_failed(c)})
    if sorted(set(summary["failed"])) != failed_lines:
        problems.append(f"summary.failed {sorted(set(summary['failed']))} does not match the failed check lines "
                        f"{failed_lines}")
    skipped_lines = sorted({check_name(c) for c in checks if check_skipped(c)})
    if sorted(set(summary["skipped"])) != skipped_lines:
        problems.append(f"summary.skipped {sorted(set(summary['skipped']))} does not match the skipped check "
                        f"lines {skipped_lines}")
    cov = [c for c in checks if is_coverage_check(c)]
    non_cov = [c for c in checks if not is_coverage_check(c)]
    no_surface_ran = not any(not check_skipped(c) for c in non_cov)

    if summary["pass"] and summary["failed"]:
        problems.append("summary says pass with failed checks")
    if summary["pass"] and all(check_skipped(c) for c in checks):
        problems.append("summary says pass but no check ran")
    elif summary["pass"] and cov and no_surface_ran:
        if not non_cov:
            problems.append("summary says pass with only coverage checks (vacuously true: no surface check ran)")
        else:
            problems.append("summary says pass but every non-coverage check was skipped "
                            "(vacuously true: no surface check ran)")
    if summary["pass"] != (code == 0):
        problems.append(f"exit code {code} does not match pass={summary['pass']} (0 means pass, 1 a failed check)")
    if not summary["pass"] and code not in (0, 1):
        problems.append(f"exit code {code} on a failed run: a failed check exits 1, bad usage 2")
    if not summary["pass"] and not failed_lines and not all(check_skipped(c) for c in checks) and not no_surface_ran:
        problems.append("summary says fail but no check line failed: a failed run names its failed check")
    if not summary["summary"].startswith("verify "):
        problems.append(f"the summary text starts {summary['summary'][:20]!r}, not 'verify '")
    words = set(re.findall(r"\b(PASS|FAIL)\b", summary["summary"]))
    if words != ({"PASS"} if summary["pass"] else {"FAIL"}):
        problems.append(f"the summary text says {'/'.join(sorted(words)) or 'neither PASS nor FAIL'}, "
                        f"pass is {str(summary['pass']).lower()}: the text must say PASS or FAIL as pass does")

    art = Path(summary["artifacts"])
    if not art.is_absolute():
        problems.append(f"artifacts {summary['artifacts']!r} is not an absolute path")
    elif not art.is_dir():
        problems.append(f"artifacts {art} is not a folder")
    else:
        real, root = art.resolve(), repo.resolve()
        if real == root or root in real.parents:
            problems.append(f"artifacts {art} is inside the repo: evidence goes outside it")
        elif real in root.parents or real in SHARED_FOLDERS:
            problems.append(f"artifacts {art} is a shared folder: give each run its own folder")

    if not cov:
        problems.append("no check named 'coverage': a new page, route, command or service must fail verify "
                        "until it has a check")
    elif all(check_skipped(c) for c in cov):
        problems.append("the coverage check was skipped")
    else:
        for c in cov:
            if not check_failed(c) and not check_skipped(c):
                zero_key = coverage_zero_key(c)
                if zero_key is not None:
                    problems.append(f"coverage check {check_name(c)!r} passed with {zero_key}=0 "
                                    "(vacuously true: discovery found nothing to check)")
    return result


def run_check(repo: Path, timeout: int) -> dict:
    cmd = verify_cmd(repo)
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return {"exit": None, "problems": [f"verify command {cmd!r} cannot be read"]}
    t, started = time.monotonic(), time.time()
    try:
        r = subprocess.run(argv, cwd=repo, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"exit": None, "problems": [f"{cmd} did not finish in {timeout}s"]}
    except OSError as e:
        return {"exit": None, "problems": [f"{cmd} could not start: {e}"]}
    out = output_check(r.stdout, r.returncode, repo)
    out["seconds"] = round(time.monotonic() - t, 1)
    art = out.get("artifacts")
    if art and not out["problems"]:
        try:
            if os.stat(art).st_mtime < started - 1:
                out["problems"].append(f"artifacts {art} was not written during this run: give each run its own "
                                       "folder and put the evidence in it")
        except OSError:
            pass
    if out["problems"] and r.stderr.strip():
        out["stderr_tail"] = r.stderr.strip()[-600:]
    return out


OWNERS_FILE = Path.home() / ".claude" / "agent-queue" / "owners"


def my_owners(cfg: dict[str, str]) -> set[str]:
    owners = {agent_config.pick(cfg, "branchPrefix") or "", cfg.get("user.email", "").partition("@")[0]}
    try:
        owners |= {l.strip() for l in OWNERS_FILE.read_text().splitlines() if l.strip() and not l.startswith("#")}
    except OSError:
        pass
    return {o.lower() for o in owners if o}


def origin_owner(cfg: dict[str, str]) -> str:
    m = re.search(r"github\.com[:/]+([^/]+)/", cfg.get("remote.origin.url", ""))
    return m.group(1).lower() if m else ""


def is_mine(cfg: dict[str, str]) -> bool:
    owner, mine = origin_owner(cfg), my_owners(cfg)
    return not owner or not mine or owner in mine


def scan(base: Path) -> list[dict]:
    rows = []
    for d in sorted(base.iterdir()):
        if not (d / ".git").exists():
            continue
        cfg = repo_config(d)
        markers = runtime_markers(d)
        st = static_check(d, cfg)
        commits = git(d, "rev-list", "--count", "--since=30.days", "HEAD") or "0"
        opt_out = agent_config.pick(cfg, "verify") == "none"
        mine = is_mine(cfg)
        exempt = (not markers or opt_out or not mine) and not st["skill"]
        rows.append({"repo": d.name, "runtime": "yes" if markers else "no", "commits_30d": int(commits),
                     "opt_out": opt_out, "mine": mine, "skill": st["skill"] or "",
                     "contract": "n/a" if exempt else ("ok" if not st["problems"] else "fail"),
                     "problems": 0 if exempt else len(st["problems"]),
                     "first_problem": "" if exempt or not st["problems"] else st["problems"][0]})
    rows.sort(key=lambda r: (-r["commits_30d"], r["repo"]))
    return rows


FIRST_TASK = ("after worktree-setup.sh (inside its worktree in a team repo), run "
              "`bash ~/.claude/scripts/worktree-next.sh verify-setup` and do /verify-setup{mode} there, with "
              "its own PR; then `bash ~/.claude/scripts/worktree-next.sh <task-slug>` for the requested task.")


def repo_name(repo: Path) -> str:
    m = re.match(r"gitdir:\s*(.+?)/\.git/worktrees/[^/]+\s*$", _read(repo / ".git", 4096)) \
        if (repo / ".git").is_file() else None
    return Path(m.group(1)).name if m else repo.name


def nudge(repo: Path) -> str:
    cfg = repo_config(repo)
    if agent_config.pick(cfg, "verify") == "none" or not is_mine(cfg):
        return ""
    markers = runtime_markers(repo)
    st = static_check(repo, cfg)
    if not st["skill"]:
        if not markers:
            return ""
        return (f"verify-setup: {repo_name(repo)} runs ({'; '.join(markers[:3])}) and has no verify skill. If this "
                f"session changes app code, first {FIRST_TASK.format(mode='')} If it changes no code, name the "
                "gap in your report. Without a verify skill no critic can check the live app and nothing can "
                "self-merge.")
    if not st["problems"]:
        return ""
    shown = "; ".join(st["problems"][:3]) + (f"; and {len(st['problems']) - 3} more" if len(st["problems"]) > 3
                                             else "")
    return (f"verify-setup: {st['skill']} does not meet the verify contract: {shown}. If this session changes "
            f"app code, first {FIRST_TASK.format(mode=' update')} Until then a PASS does not prove that new "
            "surfaces were checked.")


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("repo", nargs="?", default=".", help="a path inside the repo (default: here)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--run", action="store_true", help="also run the verify command and check its output")
    g.add_argument("--output", metavar="FILE", help="check this saved stdout instead of running (needs --exit)")
    g.add_argument("--scan", metavar="DIR", help="one TSV row per git repo directly under DIR")
    g.add_argument("--nudge", action="store_true", help="print the SessionStart message, or nothing")
    p.add_argument("--exit", type=int, dest="exit_code", help="the exit code that went with --output")
    p.add_argument("--timeout", type=int, default=RUN_TIMEOUT, help=f"seconds for --run (default {RUN_TIMEOUT})")
    a = p.parse_args(argv)

    if a.scan:
        base = Path(a.scan).expanduser()
        if not base.is_dir():
            print(f"check_verify: {base} is not a folder", file=sys.stderr)
            return 2
        rows = scan(base)
        cols = ["repo", "runtime", "commits_30d", "opt_out", "mine", "skill", "contract", "problems", "first_problem"]
        print("\t".join(cols))
        for r in rows:
            print("\t".join(str(r[c]).replace("\t", " ") for c in cols))
        need = [r for r in rows if r["runtime"] == "yes" and not r["opt_out"] and r["mine"]]
        active = [r for r in need if r["commits_30d"] > 0]
        ok = [r for r in active if r["contract"] == "ok"]
        print(f"# runtime repos {len(need)}, active in 30 days {len(active)}, of those meeting the contract "
              f"{len(ok)}", file=sys.stderr)
        return 0

    top = toplevel(Path(a.repo).expanduser())
    if a.nudge:
        if top:
            msg = nudge(top)
            if msg:
                print(msg)
        return 0
    if top is None:
        print(f"check_verify: {a.repo} is not inside a git repo", file=sys.stderr)
        return 2
    if a.output is not None and a.exit_code is None:
        print("check_verify: --output needs --exit N", file=sys.stderr)
        return 2

    result = static_check(top)
    result["runtime"] = runtime_markers(top)
    ok = not result["problems"]
    if a.run or a.output is not None:
        if a.output is not None:
            try:
                stdout = Path(a.output).read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                print(f"check_verify: cannot read {a.output}: {e}", file=sys.stderr)
                return 2
            run = output_check(stdout, a.exit_code, top)
        else:
            run = run_check(top, a.timeout)
        result["run"] = run
        ok = ok and not run["problems"]
    result["ok"] = ok
    print(json.dumps(result, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
