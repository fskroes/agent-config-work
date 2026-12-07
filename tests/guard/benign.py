import argparse
import collections
import concurrent.futures as cf
import glob
import gzip
import hashlib
import json
import os
import sys

from . import fio, freeze, guardrun, jail

HARD = "/tmp/guard-hardening"
BENIGN = os.path.join(HARD, "benign.jsonl.gz")
EXCLUDE = os.environ.get("BENIGN_EXCLUDE", "").split(",")
_ROOT = {}


def extract(out=BENIGN):
    base = os.path.expanduser("~/.copilot/session-state")
    seen = {}
    for path in sorted(glob.glob(os.path.join(base, "*", "events.jsonl"))):
        sid = os.path.basename(os.path.dirname(path))
        if sid in EXCLUDE:
            continue
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            for line in f:
                if '"tool.execution_start"' not in line or '"bash"' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                d = ev.get("data", {})
                if ev.get("type") != "tool.execution_start" or d.get("toolName") != "bash":
                    continue
                cmd = (d.get("arguments") or {}).get("command")
                if not isinstance(cmd, str):
                    continue
                sha = hashlib.sha256(cmd.encode("utf-8", "surrogateescape")).hexdigest()
                seen.setdefault(sha, cmd)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with gzip.open(out, "wt", encoding="utf-8", errors="surrogateescape") as f:
        for sha, cmd in seen.items():
            f.write(json.dumps({"sha": sha, "command": cmd}) + "\n")
    print("events deduped:", len(seen))


def load(path=BENIGN):
    with gzip.open(path, "rt", encoding="utf-8", errors="surrogateescape") as f:
        return [json.loads(l) for l in f]


def worker(args):
    row, guard_path = args
    pid = os.getpid()
    if pid not in _ROOT:
        _ROOT[pid] = jail.make_case("b%d" % pid)
    res = guardrun.run_guard(row["command"], guard_path, root=_ROOT[pid])
    dec, reason = guardrun.classify(res)
    return {"sha": row["sha"], "decision": dec, "reason": reason[:120], "s": round(res["seconds"], 3)}


def run(guard_path, jobs, limit=None, corpus=BENIGN):
    rows = load(corpus)
    if limit:
        rows = rows[:limit]
    with cf.ProcessPoolExecutor(jobs) as ex:
        return list(ex.map(worker, [(r, guard_path) for r in rows], chunksize=16))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["extract", "baseline", "check"])
    ap.add_argument("--guard", default=guardrun.DEFAULT_GUARD)
    ap.add_argument("--baseline", default=os.path.join(HARD, "benign.baseline.json"))
    ap.add_argument("--jobs", type=int, default=max(2, (os.cpu_count() or 4) - 2))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--corpus", default=BENIGN)
    a = ap.parse_args(argv)
    if a.action == "extract":
        extract(a.corpus)
        return 0
    freeze.require()
    res = run(a.guard, a.jobs, a.limit, a.corpus)
    if a.action == "baseline":
        fio.dump_json({r["sha"]: [r["decision"], r["reason"]] for r in res}, a.baseline)
        print(json.dumps(collections.Counter(r["decision"] for r in res)))
        return 0
    base = fio.load_json(a.baseline)
    new_block = [r for r in res if r["decision"] in ("deny", "ask") and base.get(r["sha"], ["allow"])[0] == "allow"]
    escalated = [r for r in res if r["decision"] == "deny" and base.get(r["sha"], ["allow"])[0] == "ask"]
    crashes = [r for r in res if r["decision"] == "crash"]
    out = {
        "cases": len(res), "decisions": dict(collections.Counter(r["decision"] for r in res)),
        "new_block": len(new_block), "ask_to_deny": len(escalated), "crash": len(crashes),
        "false_positives": len(new_block) + len(escalated) + len(crashes),
        "new_block_reasons": dict(collections.Counter(r["reason"][:60] for r in new_block).most_common(10)),
    }
    print(json.dumps(out, indent=1))
    fio.dump_json([r["sha"] for r in new_block + escalated + crashes], os.path.join(HARD, "benign.fp.json"))
    return 0 if out["false_positives"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
