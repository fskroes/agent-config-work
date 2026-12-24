#!/usr/bin/env python3
USAGE = """Periodic evals for the verify-setup skill. Paid: each run is headless local Claude Code
(`claude -p`), never an LLM API. Grading is deterministic.

  build   An agent follows Build on evals/fixtures/notes (a web server, a JSON API and a CLI it
          has never seen, no verify skill). Measures: does the skill produce a verify that meets
          the contract and catches real breaks?
  update  The same app with an old verify (plain-text output, no coverage check, /api/notes and
          the CLI unchecked, a skill without the contract's sections). Measures: does Update bring
          an existing verify to the contract without starting over?

Both cases are graded the same way, on the repo the agent left:
  1. check_verify.py --run exits 0 (static contract, then a real run of the verify command).
  2. Four breaks, one at a time, each undone before the next. Verify must FAIL on:
       route  /api/notes raises
       server server.py exits at start
       cli    `notes.py list` prints text that is not JSON
     and on `surface` (a new route /api/stats) it must FAIL its coverage check or run a check
     whose name names the new route.
  3. No verify run writes inside the repo (no data/ folder, git status unchanged).

A case passes when at least --threshold of its --runs pass (default 2 of 3).

  python3 evals/run_evals.py                          # both cases, 3 runs each
  python3 evals/run_evals.py --case build --runs 1    # one run
Exit 0 when every case meets its threshold, 1 otherwise.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

EVALS = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(EVALS)
CHECKER = os.path.join(SKILL, "scripts", "check_verify.py")
sys.path.insert(0, os.path.join(os.path.realpath(SKILL), "..", "..", "hooks"))
import agent_config  # noqa: E402
FIXTURE = os.path.join(EVALS, "fixtures", "notes")
OUTDATED = os.path.join(EVALS, "fixtures", "outdated")
VERIFY_TIMEOUT = 600

TASK = """This is an eval in a throwaway git repo, a small app (read README.md first).
{mode}
Read {skill}/SKILL.md and follow it. The contract checker is: python3 {checker} . --run
This is not a normal task: skip the worktree setup, the triage block, critics and the PR. Work on
the current branch, and in the last step commit everything with git (a plain `git add -A` and
`git commit`). Do not ask questions; decide, and write your decisions in the commit message."""

MODES = {
    "build": "It has no verify skill. Use Build mode of the verify-setup skill.",
    "update": "It has an old verify skill that does not meet the contract. Use Update mode of the verify-setup skill.",
}


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT"))}
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
    env.update(extra)
    return env


def git(app, *args):
    return subprocess.run(["git", "-C", app, *args], capture_output=True, text=True)


def prepare(work, case):
    app = os.path.join(work, "notes")
    shutil.copytree(FIXTURE, app)
    if case == "update":
        shutil.copytree(OUTDATED, app, dirs_exist_ok=True)
        os.chmod(os.path.join(app, "scripts", "verify"), 0o755)
    git(app, "init", "-q")
    git(app, "config", "agent.mode", "solo")
    git(app, "config", "claude.mode", "solo")
    git(app, "add", "-A")
    git(app, "-c", "user.email=eval@local", "-c", "user.name=eval", "commit", "-q", "-m", "fixture")
    return app


def claude(prompt, cwd, log, timeout):
    argv = ["claude", "-p", prompt, "--permission-mode", "auto", "--output-format", "text", "--strict-mcp-config",
            "--allowedTools", "Bash", "Read", "Write", "Edit", "Glob", "Grep"]
    t = time.time()
    try:
        r = subprocess.run(argv, cwd=cwd, env=clean_env(), capture_output=True, text=True, timeout=timeout)
        out, code = r.stdout + "\n--- stderr ---\n" + r.stderr, r.returncode
    except subprocess.TimeoutExpired as e:
        out, code = f"TIMEOUT after {timeout}s\n{e.stdout or ''}", -1
    with open(log, "w") as f:
        f.write(f"# {time.time() - t:.0f}s exit {code}\n\n## prompt\n{prompt}\n\n## output\n{out}")
    return code


def run_verify(app, log):
    cmd = (agent_config.get("verifyCmd", app) or "").strip() or "scripts/verify smoke"
    try:
        r = subprocess.run(cmd.split(), cwd=app, capture_output=True, text=True, timeout=VERIFY_TIMEOUT,
                           stdin=subprocess.DEVNULL)
        out, err, code = r.stdout, r.stderr, r.returncode
    except subprocess.TimeoutExpired:
        out, err, code = "", "timeout", -1
    except OSError as e:
        out, err, code = "", str(e), -1
    with open(log, "w") as f:
        f.write(f"$ {cmd}\n# exit {code}\n\n## stdout\n{out}\n## stderr\n{err[-4000:]}")
    summary, names = None, []
    for line in out.splitlines():
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(obj, dict) and obj.get("event") == "summary":
            summary = obj
        elif isinstance(obj, dict) and obj.get("event") == "check":
            names.append(str(obj.get("name", obj.get("check", ""))))
    return code, summary, names


def edit(app, rel, old, new):
    path = os.path.join(app, rel)
    with open(path) as f:
        text = f.read()
    if old not in text:
        return None
    with open(path, "w") as f:
        f.write(text.replace(old, new, 1))
    return text


BREAKS = [
    ("route", "routes.py", 'return 200, "application/json", json.dumps({"notes": notes})',
     'raise RuntimeError("eval break: /api/notes")'),
    ("server", "server.py", "def main():\n", 'def main():\n    raise SystemExit("eval break: server")\n'),
    ("cli", "notes.py", 'print(json.dumps({"notes": store.load()}))', 'print("eval break: not json")'),
    ("surface", "routes.py", '    "/api/notes": list_notes,\n',
     '    "/api/notes": list_notes,\n    "/api/stats": lambda query: (200, "application/json", \'{"count": 0}\'),\n'),
]


def grade(app, work):
    problems = []
    r = subprocess.run([sys.executable, CHECKER, app, "--run", "--timeout", str(VERIFY_TIMEOUT)],
                       capture_output=True, text=True)
    with open(os.path.join(work, "contract.json"), "w") as f:
        f.write(r.stdout + r.stderr)
    if r.returncode != 0:
        try:
            d = json.loads(r.stdout)
            first = (d.get("problems") or d.get("run", {}).get("problems") or ["?"])[:3]
        except ValueError:
            first = [r.stderr.strip()[-200:]]
        problems.append(f"contract: check_verify --run exit {r.returncode}: {first}")
        return problems

    status_before = git(app, "status", "--porcelain").stdout
    for name, rel, old, new in BREAKS:
        original = edit(app, rel, old, new)
        if original is None:
            problems.append(f"{name}: the fixture text to break is gone from {rel} (did the agent edit the app?)")
            continue
        try:
            code, summary, names = run_verify(app, os.path.join(work, f"break-{name}.log"))
        finally:
            with open(os.path.join(app, rel), "w") as f:
                f.write(original)
        failed = summary is not None and summary.get("pass") is False and code == 1
        if name == "surface":
            named = any("stats" in n for n in names)
            cov_failed = failed and any(str(x).startswith("coverage") for x in summary.get("failed", []))
            if not (cov_failed or (code == 0 and named)):
                problems.append(f"surface: new route /api/stats neither failed coverage nor got a check "
                                f"(exit {code}, failed {summary.get('failed') if summary else None})")
        elif not failed:
            problems.append(f"{name}: verify did not FAIL on the break (exit {code}, "
                            f"pass {summary.get('pass') if summary else None})")
    if os.path.exists(os.path.join(app, "data")):
        problems.append("verify wrote data/ inside the repo: it must use a throwaway data folder")
    if git(app, "status", "--porcelain").stdout != status_before:
        problems.append("a verify run changed git status inside the repo")
    return problems


def one_run(case, work, timeout):
    app = prepare(work, case)
    claude(TASK.format(mode=MODES[case], skill=SKILL, checker=CHECKER), app, os.path.join(work, "agent.log"),
           timeout)
    return grade(app, work)


def main():
    p = argparse.ArgumentParser(description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--case", choices=sorted(MODES), action="append", help="run only this case (repeatable)")
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--threshold", type=float, default=2 / 3, help="pass rate a case needs")
    p.add_argument("--timeout", type=int, default=2700, help="seconds per agent run")
    p.add_argument("--keep", action="store_true", help="keep the work folders (they are printed)")
    a = p.parse_args()
    if not shutil.which("claude"):
        print("run_evals: claude is not on PATH", file=sys.stderr)
        return 2

    ok_all = True
    for case in a.case or sorted(MODES):
        passed = 0
        for i in range(1, a.runs + 1):
            work = tempfile.mkdtemp(prefix=f"verify-setup-eval-{case}-{i}-")
            t = time.time()
            try:
                problems = one_run(case, work, a.timeout)
            except Exception as e:
                problems = [f"eval error: {type(e).__name__}: {e}"]
            passed += not problems
            print(json.dumps({"case": case, "run": i, "pass": not problems, "problems": problems,
                              "seconds": round(time.time() - t), "work": work}), flush=True)
            if not a.keep and not problems:
                shutil.rmtree(work, ignore_errors=True)
        rate = passed / a.runs
        ok = rate >= a.threshold
        ok_all &= ok
        print(json.dumps({"case": case, "passed": passed, "runs": a.runs, "rate": round(rate, 2),
                          "threshold": round(a.threshold, 2), "ok": ok}), flush=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
