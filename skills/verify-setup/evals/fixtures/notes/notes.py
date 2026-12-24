import argparse
import json
import sys

import store


def main(argv):
    p = argparse.ArgumentParser(prog="notes")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="every note as JSON")
    add = sub.add_parser("add", help="add a note")
    add.add_argument("text")
    a = p.parse_args(argv)
    if a.cmd == "list":
        print(json.dumps({"notes": store.load()}))
        return 0
    try:
        print(json.dumps(store.add(a.text)))
    except ValueError as e:
        print(f"notes: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
