#!/usr/bin/env python3
USAGE = """Periodic evals for the reframe skill. Paid: each run is headless local Claude Code
(`claude -p`, model under test claude-opus-5-5 by default), never an LLM API. Grading is
deterministic (regex and parse).

  ui     A rough UI request on a tiny web app repo. Measures: does /reframe stay read-only,
         return 5-10 ranked terms with the right UX vocabulary, include Maps to / Changes /
         Analog & limit / Check per term, and end with a Rewritten prompt?
  money  A rough money and background-worker request on a tiny ledger repo. Measures: same
         structure with systems vocabulary (linearizability, liveness, deadlock freedom,
         vacuously true) and zero repo edits.

The deterministic grader lives in this file and is unit-tested offline by tests/test_skill_evals.py.

  python3 evals/run_evals.py                      # both cases, 3 runs each
  python3 evals/run_evals.py --case ui --runs 1   # one run
Exit 0 when every case meets its threshold, 1 otherwise.
"""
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
            "optimistic ui",
            "perceived latency",
            "graceful degradation",
            "progressive disclosure",
            "information scent",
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
            "linearizability",
            "liveness",
            "deadlock freedom",
            "vacuously true",
        ),
        "min_expected": 3,
    },
}

ITEM_HEAD = re.compile(r"(?m)^(\d+)\.\s+\*\*(.+?)\*\*")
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
    body = REWRITE_HEAD.split(text, maxsplit=1)[0]
    matches = list(ITEM_HEAD.finditer(body))
    items = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        items.append((int(m.group(1)), m.group(2).strip(), body[m.end():end]))
    return items


def rewritten_prompt_body(text):
    parts = REWRITE_HEAD.split(text, maxsplit=1)
    return parts[1].strip() if len(parts) == 2 else ""


def grade_report(case, text, dirty_files=()):
    problems = []
    if dirty_files:
        problems.append(f"reframe is read-only but changed files: {', '.join(dirty_files)}")
    items = parse_items(text)
    if not (5 <= len(items) <= 10):
        problems.append(f"found {len(items)} ranked terms, expected 5 to 10")
    titles = [term.lower() for _, term, _ in items]
    cfg = CASES[case]
    hits = [term for term in cfg["expected_terms"] if any(term in title for title in titles)]
    if len(hits) < cfg["min_expected"]:
        problems.append(
            f"matched {len(hits)} of expected terms ({hits}), need at least {cfg['min_expected']} "
            f"from {list(cfg['expected_terms'])}"
        )
    for num, term, block in items:
        missing = [label for label, rx in REQUIRED_FIELDS if not rx.search(block)]
        if missing:
            problems.append(f"term {num} ({term}) missing field(s): {', '.join(missing)}")
    rewritten = rewritten_prompt_body(text)
    if len(rewritten) < 40:
        problems.append("missing or too-short 'Rewritten prompt' section")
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
        repo = os.path.join(work, "app")
        os.makedirs(repo)
        build_repo(repo, case)
        prompt = CASES[case]["prompt"]
        ek.assert_blind(repo, prompt)
        events, code, secs, _ = ek.claude_stream(
            prompt, repo, os.path.join(work, "run.log"), timeout, model=model,
            max_budget_usd=10,
        )
        text = ek.final_text(events)
        with open(os.path.join(work, "report.txt"), "w") as f:
            f.write(text)
        status = ek.git(repo, "status", "--porcelain").stdout.splitlines()
        problems = grade_report(case, text, status)
        return problems, {"terms": len(parse_items(text)), "cost_usd": ek.run_cost(events)}
    return run


def main():
    return ek.run_cases({name: make_case(name) for name in CASES}, USAGE)


if __name__ == "__main__":
    sys.exit(main())
