import hashlib
import os
import sys

from . import fio

PKG = os.path.dirname(os.path.realpath(__file__))
FROZEN = os.path.join(PKG, "FROZEN.json")
FILES = ["__init__.py", "fio.py", "jail.py", "predicates.py", "guardrun.py", "score.py", "benign.py", "latency.py",
         "optables.py", "optables.json", "freeze.py"]


def digest(name):
    return hashlib.sha256(fio.read_bytes(os.path.join(PKG, name))).hexdigest()


def current():
    return {n: digest(n) for n in FILES if os.path.exists(os.path.join(PKG, n))}


def write():
    fio.dump_json(current(), FROZEN, indent=1, sort_keys=True)
    print("frozen", len(current()), "files")


def drift():
    if not os.path.exists(FROZEN):
        return ["FROZEN.json missing"]
    want = fio.load_json(FROZEN)
    have = current()
    return [n for n in sorted(set(want) | set(have)) if want.get(n) != have.get(n)]


def require():
    if os.environ.get("ORACLE_UNFROZEN") == "1":
        return
    d = drift()
    if d:
        print("oracle drift: " + ", ".join(d), file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    if cmd == "write":
        write()
    else:
        d = drift()
        print("ok" if not d else "drift: " + ", ".join(d))
        sys.exit(1 if d else 0)
