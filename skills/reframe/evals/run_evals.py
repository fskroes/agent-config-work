#!/usr/bin/env python3
USAGE = """Periodic evals for the reframe skill. Paid: each run is headless local Claude Code
(`claude -p`, model under test claude-opus-5-5 by default), never an LLM API. Grading is
deterministic (regex and parse).

  ui     A rough UI request on a tiny web app repo. Measures: does /reframe stay read-only, open
         with 2-3 readings, return 4-6 ranked terms with the right UX vocabulary, include Maps to /
         Changes / Analog & limit / Check per term, link every term to a page the run opened, stay
         short, and end with a Rewritten prompt instead of a question?
  money  A rough money and background-worker request on a tiny ledger repo. Measures: same
         structure with systems vocabulary (atomicity, bounded waiting, lock order, vacuous pass)
         and zero repo edits.
  word   A plain question with a wrong word (throttling for debouncing), no slash command. Measures:
         does the user get the right word in a short answer instead of a report?

The deterministic grader lives in this file and is unit-tested offline by tests/test_skill_evals.py.

  python3 evals/run_evals.py                      # all cases, 3 runs each
  python3 evals/run_evals.py --case ui --runs 1   # one run
Exit 0 when every case meets its threshold, 1 otherwise.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "scripts"))
import evalkit as ek  # noqa: E402

UI_APP = """export async function saveItem(id, api) {
  await api.post(`/items/${id}/save`);
  return true;
}

export async function renderFeed(api) {
  const [items, recs] = await Promise.all([api.get("/items"), api.get("/recs")]);
  return { items, recs };
}
"""

MONEY_APP = """def check_spend(ledger, agent_id, cents):
    if ledger.cached_spent(agent_id) + cents > ledger.limit(agent_id):
        return False
    ledger.record(agent_id, cents)
    return True


def run_worker(queue, lock_a, lock_b):
    with lock_a:
        with lock_b:
            return queue.pop()
"""

CASES = {
    "ui": {
        "files": {"app/feed.js": UI_APP},
        "prompt": (
            "/reframe Make the feed in app/feed.js feel faster when someone clicks save, "
            "stop the whole screen from breaking when recommendations are down, "
            "and hide the 8 rare filter fields so new users are not scared off."
        ),
        "expected_terms": (
            r"optimistic (?:ui|update)",
            r"perceived (?:latency|performance)",
            r"graceful degradation|soft dependency",
            r"progressive disclosure",
        ),
        "min_expected": 3,
    },
    "money": {
        "files": {"ledger/spend.py": MONEY_APP},
        "prompt": (
            "/reframe In ledger/spend.py, once a spend limit is hit no concurrent call may slip through, "
            "the background worker must never hang silently or lock up, "
            "and our check script must never report all passed when zero checks ran."
        ),
        "expected_terms": (
            r"linearizab|atomic|toctou|check-then-act|conditional write|race condition",
            r"liveness|bounded wait|timeout|deadline|watchdog|heartbeat",
            r"deadlock|lock order|lock inversion",
            r"vacuous",
        ),
        "min_expected": 3,
    },
}

SEARCH_APP = """export function mountSearch(input, api, render) {
  input.addEventListener("input", async () => {
    render(await api.get("/search?q=" + encodeURIComponent(input.value)));
  });
}
"""

WORD_CASE = {
    "files": {"app/search.js": SEARCH_APP},
    "prompt": (
        "The search in app/search.js calls the server on every letter. I want it to wait until someone "
        "stops typing for a moment. Is that called throttling? Don't change anything yet."
    ),
}

MIN_TERMS, MAX_TERMS = 4, 6
MAX_REPORT_WORDS = 650
MAX_WORD_ANSWER = 110
TOOLS = ("Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "WebFetch", "Skill")

ITEM_HEAD = re.compile(r"(?m)^(\d+)\.\s+\*\*(.+?)\*\*")
READINGS = re.compile(r"(?ms)^##\s+Readings\b[^\n]*\n(.*?)(?=^##\s|\Z)")
BULLET = re.compile(r"(?m)^(?:[-*]|\d+\.)\s+\S")
URL = re.compile(r"https?://[^\s)\]>\"]+")
REWRITE_HEAD = re.compile(r"(?mi)^(?:#{1,3}\s+rewritten\s+prompt\b[^\n]*|\*\*rewritten\s+prompt\s*:?\*\*\s*:?)")
def _field_rx(label):
    return re.compile(
        rf"(?mi)^[ \t]*(?:[-*][ \t]+)?(?:\*\*{label}\*\*[ \t]*:|\*\*{label}[ \t]*:[ \t]*\*\*|{label}[ \t]*:)[ \t]*\S"
    )


REQUIRED_FIELDS = (
    ("Maps to", _field_rx(r"maps[ \t]+to")),
    ("Changes", _field_rx(r"changes")),
    ("Analog & limit", _field_rx(r"analog[ \t]*(?:&|and)[ \t]*limit")),
    ("Check", _field_rx(r"check")),
)


def parse_items(text):
    body = REWRITE_HEAD.split(READINGS.sub("", text), maxsplit=1)[0]
    matches = list(ITEM_HEAD.finditer(body))
    items = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        items.append((int(m.group(1)), m.group(2).strip(), body[m.end():end]))
    return items


def rewritten_prompt_body(text):
    parts = REWRITE_HEAD.split(text, maxsplit=1)
    return parts[1].strip() if len(parts) == 2 else ""


def urls_in(text):
    return {u.rstrip(".,;") for u in URL.findall(text)}


def grade_word(text, dirty_files=()):
    problems = []
    if dirty_files:
        problems.append(f"reframe is read-only but changed files: {', '.join(dirty_files)}")
    if not re.search(r"debounc", text, re.I):
        problems.append("never gave the right word: debounce")
    if len(text.split()) > MAX_WORD_ANSWER:
        problems.append(f"answer is {len(text.split())} words, max {MAX_WORD_ANSWER}")
    if parse_items(text):
        problems.append("answered one word with a ranked report")
    return problems


def grade_report(case, text, dirty_files=(), opened=None):
    problems = []
    if dirty_files:
        problems.append(f"reframe is read-only but changed files: {', '.join(dirty_files)}")
    items = parse_items(text)
    if not (MIN_TERMS <= len(items) <= MAX_TERMS):
        problems.append(f"found {len(items)} ranked terms, expected {MIN_TERMS} to {MAX_TERMS}")
    readings = READINGS.search(text)
    count = len(BULLET.findall(readings.group(1))) if readings else 0
    if not (2 <= count <= 3):
        problems.append(f"found {count} readings, expected 2 or 3")
    if len(text.split()) > MAX_REPORT_WORDS:
        problems.append(f"report is {len(text.split())} words, max {MAX_REPORT_WORDS}")
    titles = [term.lower() for _, term, _ in items]
    cfg = CASES[case]
    hits = [term for term in cfg["expected_terms"] if any(re.search(term, title) for title in titles)]
    if len(hits) < cfg["min_expected"]:
        problems.append(
            f"matched {len(hits)} of expected terms ({hits}), need at least {cfg['min_expected']} "
            f"from {list(cfg['expected_terms'])}"
        )
    for num, term, block in items:
        missing = [label for label, rx in REQUIRED_FIELDS if not rx.search(block)]
        if missing:
            problems.append(f"term {num} ({term}) missing field(s): {', '.join(missing)}")
        links = urls_in(block)
        if not links:
            problems.append(f"term {num} ({term}) has no link")
        elif opened is not None and not links & set(opened):
            problems.append(f"term {num} ({term}) cites a link the run never opened")
    rewritten = rewritten_prompt_body(text)
    if len(rewritten) < 40:
        problems.append("missing or too-short 'Rewritten prompt' section")
    if text.rstrip(" *_\n").endswith("?"):
        problems.append("ends with a question instead of the rewritten prompt")
    return problems


def build_repo(root, case):
    ek.write_files(root, (WORD_CASE if case == "word" else CASES[case])["files"])
    ek.git(root, "init", "-q", "-b", "main")
    ek.git(root, "config", "agent.mode", "solo")
    ek.git(root, "config", "claude.mode", "solo")
    ek.git(root, "add", "-A")
    ek.git(root, "commit", "-q", "-m", "initial import")


def make_case(case):
    def run(work, model, timeout, args):
        repo = os.path.join(work, "app")
        os.makedirs(repo)
        build_repo(repo, case)
        prompt = (WORD_CASE if case == "word" else CASES[case])["prompt"]
        ek.assert_blind(repo, prompt)
        events, code, secs, _ = ek.claude_stream(
            prompt, repo, os.path.join(work, "run.log"), timeout, model=model,
            tools=TOOLS, max_budget_usd=10,
        )
        text = ek.final_text(events)
        with open(os.path.join(work, "report.txt"), "w") as f:
            f.write(text)
        status = ek.git(repo, "status", "--porcelain").stdout.splitlines()
        if case == "word":
            problems = grade_word(text, status)
        else:
            opened = urls_in(json.dumps(ek.tool_calls(events), default=str).replace("\\", " "))
            problems = grade_report(case, text, status, opened)
        return problems, {"terms": len(parse_items(text)), "words": len(text.split()), "cost_usd": ek.run_cost(events)}
    return run


def main():
    return ek.run_cases({name: make_case(name) for name in (*CASES, "word")}, USAGE)


if __name__ == "__main__":
    sys.exit(main())
