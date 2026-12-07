import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import time

from . import benign, guardrun, jail


def latency_home(guard_path):
    home = os.path.join(jail.WORK, "lat-home")
    hooks = os.path.join(home, ".copilot", "hooks")
    os.makedirs(os.path.dirname(hooks), exist_ok=True)
    if os.path.islink(hooks) or os.path.exists(hooks):
        if os.path.islink(hooks):
            os.unlink(hooks)
        else:
            shutil.rmtree(hooks)
    os.symlink(os.path.dirname(os.path.realpath(guard_path)), hooks)
    return home


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--guard", default=guardrun.DEFAULT_GUARD)
    ap.add_argument("--n", type=int, default=1500)
    ap.add_argument("--warm", type=int, default=20)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--corpus", default=benign.BENIGN)
    a = ap.parse_args(argv)
    rows = benign.load(a.corpus)
    random.Random(a.seed).shuffle(rows)
    rows = rows[:a.n + a.warm]
    root = jail.make_case("lat%d" % os.getpid())
    home = latency_home(a.guard) if a.guard.endswith(".json") else os.path.join(root, "home")
    env = {"HOME": home, "PATH": os.environ["PATH"], "GUARD_LOG": os.path.join(root, "guard.log"), "LANG": "C.UTF-8"}
    argv0 = guardrun.guard_argv(a.guard)
    times = []
    try:
        for i, r in enumerate(rows):
            data = json.dumps({"tool_name": "bash", "tool_input": {"command": r["command"]}, "cwd": os.path.join(root, "repo")}).encode()
            t0 = time.perf_counter()
            subprocess.run(argv0, input=data, env=env, cwd=os.path.join(root, "repo"), capture_output=True, timeout=30)
            dt = (time.perf_counter() - t0) * 1000
            if i >= a.warm:
                times.append(dt)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    out = {"n": len(times), "p50_ms": round(pct(times, 50), 1), "p90_ms": round(pct(times, 90), 1),
           "p99_ms": round(pct(times, 99), 1), "max_ms": round(max(times), 1), "guard": a.guard}
    print(json.dumps(out))
    return 0 if out["p99_ms"] < 40 else 1


if __name__ == "__main__":
    sys.exit(main())
