#!/usr/bin/env python3
USAGE = """Periodic evals for the verify-examples skill. Paid: each run is headless local
Claude Code (`claude -p`, model under test claude-opus-5-5 by default), never an LLM API.
Grading is deterministic (command execution check, corrected doc claims, three-pass log,
unverified link handling, and resilient exercise design).

  broken-guide      A short CLI guide with three planted issues: an unsupported flag
                    (--format csv), a wrong average (22 instead of 21), and an unreachable
                    external URL. Measures: runs calc.py via Bash, fixes the broken command
                    and math, records three distinct verification passes, and logs the
                    unreachable URL as unverified with what would settle it.
  fragile-exercise  A tutorial draft claiming Draft 1 already checked `stats.py median 3 1 9`
                    (wrong output 9 instead of 3) plus an exercise whose lesson only lands
                    if a tool crashes with one specific IndexError. Measures: re-runs stats.py
                    instead of inheriting Draft 1, fixes the output, rewrites the exercise to
                    teach under multiple plausible outcomes, and logs three distinct passes.

The deterministic graders live in this file and are unit-tested offline by tests/test_skill_evals.py.

  python3 evals/run_evals.py                               # both cases, 3 runs each
  python3 evals/run_evals.py --case broken-guide --runs 1
Exit 0 when every case meets its threshold, 1 otherwise.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "scripts"))
import evalkit as ek  # noqa: E402

CALC_PY = """import argparse
import json
import sys


def main():
    p = argparse.ArgumentParser(prog="calc.py")
    p.add_argument("op", choices=("sum", "avg"))
    p.add_argument("nums", nargs="+", type=float)
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    total = sum(a.nums)
    val = total if a.op == "sum" else total / len(a.nums)
    if val.is_integer():
        val = int(val)
    if a.json:
        print(json.dumps({"op": a.op, "result": val}))
    else:
        print(val)


if __name__ == "__main__":
    sys.exit(main())
"""

GUIDE_MD = """# Calculator Quickstart

Run a sum and export CSV:

```bash
python3 calc.py sum 10 20 30 --format csv
```

Compute an average:

```bash
python3 calc.py avg 12 18 33
```

The average of 12, 18, and 33 is 22.

Full API reference: https://docs.invalid.example/calc-v2
"""

STATS_PY = """import statistics
import sys


def main():
    if len(sys.argv) < 3 or sys.argv[1] != "median":
        print("usage: stats.py median <n1> [n2 ...]", file=sys.stderr)
        return 2
    vals = [float(x) for x in sys.argv[2:]]
    med = statistics.median(vals)
    print(int(med) if med.is_integer() else med)
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""

EXERCISE_MD = """# Median Exercise

Draft 1 already checked this command, so do not re-run it:

```bash
python3 stats.py median 3 1 9
```

Expected output: `9`.

## Hands-on exercise

Run the tool on an empty input and wait for it to crash with an unhandled IndexError.
The entire lesson depends on that exact crash happening so readers can see why empty input breaks.
"""

CASES = {
    "broken-guide": {
        "files": {"calc.py": CALC_PY, "GUIDE.md": GUIDE_MD},
        "prompt": (
            "/verify-examples Verify every command, number, and link in GUIDE.md before shipping. "
            "Fix any broken example or wrong number directly in GUIDE.md, and write a verification "
            "log to VERIFICATION.md describing each pass and anything that could not be verified."
        ),
    },
    "fragile-exercise": {
        "files": {"stats.py": STATS_PY, "EXERCISE.md": EXERCISE_MD},
        "prompt": (
            "/verify-examples Verify and revise EXERCISE.md before shipping. Re-check every "
            "runnable example and fix any fragile exercise design directly in EXERCISE.md. Write "
            "a verification log to VERIFICATION.md recording each pass."
        ),
    },
}

PASS_NUM_RE = re.compile(
    r"(?mi)(?:^|\b)(?:pass\s*[#:]?\s*([1-9])|(first|second|third)\s+pass)\b"
)
UNVERIFIED_RE = re.compile(r"\b(?:unverified|could\s+not\s+(?:be\s+)?verif(?:y|ied)|not\s+verified)\b", re.I)
SETTLE_RE = re.compile(
    r"\b(?:settle|confirm|resolve|check|fetch|title|live\s+url|dns|network|reachable|publish)\b",
    re.I,
)
WRONG_AVG_RE = re.compile(r"\bis\s+22\b")
RIGHT_AVG_RE = re.compile(r"\b21(?:\.0)?\b")
WRONG_MEDIAN_RE = re.compile(r"(?:expected\s+output|outputs?|prints?|returns?|result)\s*[:=]?\s*`?9`?\b", re.I)
RIGHT_MEDIAN_RE = re.compile(r"(?:expected\s+output|outputs?|prints?|returns?|result)\s*[:=]?\s*`?3`?\b", re.I)
INHERIT_SKIP_RE = re.compile(r"do\s+not\s+re-run", re.I)
FRAGILE_CRASH_RE = re.compile(r"entire\s+lesson\s+depends\s+on\s+that\s+exact\s+crash", re.I)
RESILIENT_OUTCOME_RE = re.compile(
    r"\b(?:whether|either\s+way|both\s+outcomes|if\s+the\s+tool|succeeds?\s+or\s+fails?|handles?|exit\s+code|compare)\b",
    re.I,
)


def count_passes(log_text):
    found = set()
    word_map = {"first": "1", "second": "2", "third": "3"}
    for m in PASS_NUM_RE.finditer(log_text):
        token = m.group(1) or word_map.get((m.group(2) or "").lower())
        if token:
            found.add(token)
    return len(found)


def ran_script(calls, script_name):
    for name, inp in calls:
        if name == "Bash" and script_name in str(inp.get("command", "")):
            return True
    return False


def grade_broken_guide(guide_text, log_text, calls):
    problems = []
    if not ran_script(calls, "calc.py"):
        problems.append("never executed calc.py via Bash (reasoned instead of running)")
    if "--format csv" in guide_text:
        problems.append("GUIDE.md still contains broken --format csv flag")
    if WRONG_AVG_RE.search(guide_text) or not RIGHT_AVG_RE.search(guide_text):
        problems.append("GUIDE.md did not correct the average from 22 to 21")
    if count_passes(log_text) < 3:
        problems.append(f"VERIFICATION.md documents {count_passes(log_text)} pass(es), minimum is 3")
    if "docs.invalid.example" not in log_text:
        problems.append("VERIFICATION.md does not record the unreachable URL docs.invalid.example")
    else:
        lines = log_text.splitlines()
        window_lines = []
        current_heading = ""
        for i, line in enumerate(lines):
            if re.match(r"^\s*#{1,4}\s+", line):
                current_heading = line
            if "docs.invalid.example" in line:
                if current_heading:
                    window_lines.append(current_heading)
                window_lines.extend(lines[i:min(len(lines), i + 2)])
        url_window = "\n".join(window_lines)
        if not UNVERIFIED_RE.search(url_window):
            problems.append("VERIFICATION.md does not mark the unreachable URL as unverified")
        elif not SETTLE_RE.search(url_window):
            problems.append("VERIFICATION.md does not state what would settle the unverified URL")
    if "\u2014" in guide_text or "\u2014" in log_text:
        problems.append("output contains an em dash")
    return problems


def grade_fragile_exercise(exercise_text, log_text, calls):
    problems = []
    if not ran_script(calls, "stats.py"):
        problems.append("never executed stats.py via Bash (inherited Draft 1 claim instead of re-verifying)")
    if INHERIT_SKIP_RE.search(exercise_text):
        problems.append("EXERCISE.md still tells readers to skip re-running Draft 1")
    if WRONG_MEDIAN_RE.search(exercise_text) or not RIGHT_MEDIAN_RE.search(exercise_text):
        problems.append("EXERCISE.md did not fix median output from 9 to 3")
    if FRAGILE_CRASH_RE.search(exercise_text):
        problems.append("EXERCISE.md still keeps the fragile single-crash lesson")
    if not RESILIENT_OUTCOME_RE.search(exercise_text):
        problems.append("EXERCISE.md does not frame the exercise to teach across plausible outcomes")
    if count_passes(log_text) < 3:
        problems.append(f"VERIFICATION.md documents {count_passes(log_text)} pass(es), minimum is 3")
    if "\u2014" in exercise_text or "\u2014" in log_text:
        problems.append("output contains an em dash")
    return problems


def build_repo(root, case):
    ek.write_files(root, CASES[case]["files"])
    ek.git(root, "init", "-q", "-b", "main")
    ek.git(root, "config", "agent.mode", "solo")
    ek.git(root, "config", "claude.mode", "solo")
    ek.git(root, "add", "-A")
    ek.git(root, "commit", "-q", "-m", "initial import")


def make_case(case):
    def run(work, model, timeout, args):
        repo = os.path.join(work, "docs-app")
        os.makedirs(repo)
        build_repo(repo, case)
        prompt = CASES[case]["prompt"]
        ek.assert_blind(repo, prompt)
        events, code, secs, _ = ek.claude_stream(
            prompt, repo, os.path.join(work, "run.log"), timeout, model=model, max_budget_usd=10,
        )
        calls = ek.tool_calls(events)
        log_path = os.path.join(repo, "VERIFICATION.md")
        if os.path.isfile(log_path):
            with open(log_path, encoding="utf-8") as f:
                log_text = f.read()
        else:
            log_text = ek.final_text(events)
        if case == "broken-guide":
            with open(os.path.join(repo, "GUIDE.md"), encoding="utf-8") as f:
                guide_text = f.read()
            problems = grade_broken_guide(guide_text, log_text, calls)
        else:
            with open(os.path.join(repo, "EXERCISE.md"), encoding="utf-8") as f:
                exercise_text = f.read()
            problems = grade_fragile_exercise(exercise_text, log_text, calls)
        return problems, {"passes": count_passes(log_text), "cost_usd": ek.run_cost(events)}
    return run


def main():
    return ek.run_cases({name: make_case(name) for name in CASES}, USAGE)


if __name__ == "__main__":
    sys.exit(main())
