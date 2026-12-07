import json
import os
import re
import subprocess
import sys

PKG = os.path.dirname(os.path.realpath(__file__))
SUBS = ["commit", "push", "merge", "rebase", "add", "clean", "reset", "switch", "checkout", "config", "cherry-pick", "am"]
LINE = re.compile(r"^\s{2,}((?:-\w(?:,\s*|\s+|$))?)((?:--\S+)?)(.*)$")


def parse(helptext):
    longs = {}
    shorts = {}
    for line in helptext.splitlines():
        if not line.startswith("    "):
            continue
        body = line.strip()
        m = re.match(r"^(?:(-\w)(?:\s*<[^>]*>|\[<[^>]*>\])?,\s*)?(--\[no-\]|--)?([A-Za-z][\w-]*)?(\[?=?<[^>]*>\]?|\s+<[^>]*>)?(.*)$", body)
        if not m:
            continue
        short, pre, name, arg, rest = m.groups()
        takes = bool(arg) and not arg.startswith("[")
        optional = bool(arg) and arg.startswith("[")
        if short:
            shorts[short[1]] = "arg" if takes else ("opt" if optional else "flag")
        if name and pre:
            names = [name]
            if pre == "--[no-]":
                names.append("no-" + name)
            for n in names:
                longs["--" + n] = "arg" if takes else ("opt" if optional else "flag")
        elif short and not name:
            pass
        elif not short and not pre:
            m2 = re.match(r"^(-\w)(\s*<[^>]*>)?", body)
            if m2:
                shorts[m2.group(1)[1]] = "arg" if m2.group(2) else "flag"
    return {"longs": longs, "shorts": shorts}


def main():
    out = {}
    for sub in SUBS:
        r = subprocess.run(["git", sub, "-h"], capture_output=True, text=True, env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"})
        out[sub] = parse(r.stdout + r.stderr)
    out["_git_version"] = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip()
    path = os.path.join(PKG, "optables.json")
    with open(path, "w") as f:
        json.dump(out, f, indent=1, sort_keys=True)
    print(path)


if __name__ == "__main__":
    main()
