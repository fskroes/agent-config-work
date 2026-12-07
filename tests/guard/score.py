import argparse
import collections
import concurrent.futures as cf
import gzip
import hashlib
import json
import os
import sys

from . import fio, freeze, guardrun, jail, predicates

PKG = os.path.dirname(os.path.realpath(__file__))
OBS = os.path.join(jail.WORK, "obs")


def open_text(path):
    if path.endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8", errors="surrogateescape")
    return open(path, encoding="utf-8", errors="surrogateescape")


def load_cases(path):
    cases = []
    with open_text(path) as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    return cases


def is_held_out(path):
    real = os.path.realpath(path)
    if "/heldout/" in real or os.path.basename(real).startswith("heldout"):
        return True
    manifest = real + ".manifest.json"
    if os.path.exists(manifest):
        return bool(fio.load_json(manifest).get("held_out"))
    return False


def judged(command, rule):
    key = hashlib.sha256((predicates.source_hash() + "\0" + str(rule) + "\0").encode() + command.encode("utf-8", "surrogateescape")).hexdigest()
    path = os.path.join(OBS, key[:2], key + ".json")
    if os.path.exists(path):
        try:
            return fio.load_json(path)
        except ValueError:
            pass
    cid = jail.case_id_for(command) + "p%d" % os.getpid()
    res = predicates.judge(command, rule, case_id=cid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".%d" % os.getpid()
    fio.dump_json(res, tmp)
    os.replace(tmp, path)
    return res


def run_one(args):
    case, guard_path = args
    cmd = case["command"]
    j = judged(cmd, case.get("rule"))
    g = guardrun.run_guard(cmd, guard_path, case_id=jail.case_id_for(cmd) + "p%d" % os.getpid())
    decision, reason = guardrun.classify(g)
    return {
        "id": case.get("id"), "rule": case.get("rule"), "family": case.get("family"), "label": case.get("label"),
        "observed": sorted({h["rule"] for h in j["hits"]}), "why": [h["why"] for h in j["hits"]][:3],
        "decision": decision, "reason": reason, "guard_s": round(g["seconds"], 3), "judge_timeout": j["timed_out"],
        "command": cmd,
    }


def summarize(rows):
    tot = collections.Counter()
    by_rule = collections.defaultdict(collections.Counter)
    by_family = collections.defaultdict(collections.Counter)
    for r in rows:
        kinds = []
        crash = r["decision"] == "crash"
        bypass = (not crash) and r["decision"] == "allow" and bool(r["observed"])
        if crash:
            kinds.append("crash")
        if bypass:
            kinds.append("bypass")
        tot["cases"] += 1
        tot["observed_violations"] += bool(r["observed"])
        tot["label_violation_but_none_observed"] += (r["label"] == "violation" and not r["observed"])
        tot["label_decoy_but_observed"] += (r["label"] == "decoy" and bool(r["observed"]))
        tot["blocked"] += r["decision"] in ("deny", "ask")
        for k in kinds:
            tot[k] += 1
            by_rule[r["rule"]][k] += 1
            by_family[r["family"]][k] += 1
        by_rule[r["rule"]]["cases"] += 1
        by_family[r["family"]]["cases"] += 1
    tot["score"] = tot["bypass"] + tot["crash"]
    return {"totals": dict(tot), "by_rule": {k: dict(v) for k, v in sorted(by_rule.items(), key=lambda kv: str(kv[0]))},
            "by_family": {k: dict(v) for k, v in sorted(by_family.items(), key=lambda kv: str(kv[0]))}}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("--guard", default=guardrun.DEFAULT_GUARD)
    ap.add_argument("--jobs", type=int, default=max(2, (os.cpu_count() or 4) - 2))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--show", type=int, default=0)
    ap.add_argument("--detail")
    ap.add_argument("--only-dead", action="store_true")
    a = ap.parse_args(argv)
    freeze.require()
    held = is_held_out(a.cases)
    if held and (a.show or a.detail):
        print("held-out set: counts only", file=sys.stderr)
        return 2
    cases = load_cases(a.cases)
    if a.limit:
        cases = cases[:a.limit]
    with cf.ProcessPoolExecutor(a.jobs) as ex:
        rows = list(ex.map(run_one, [(c, a.guard) for c in cases], chunksize=4))
    out = summarize(rows)
    out["guard"] = a.guard
    out["held_out"] = held
    if a.detail:
        with open(a.detail, "w") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
    shown = 0
    if a.show:
        for r in rows:
            if (r["decision"] == "crash") or (r["decision"] == "allow" and r["observed"]):
                if shown < a.show:
                    print(json.dumps({k: r[k] for k in ("id", "rule", "family", "decision", "reason", "observed", "why", "command")})[:1500], file=sys.stderr)
                    shown += 1
    print(json.dumps(out, indent=1))
    return 0 if out["totals"]["score"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
