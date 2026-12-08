import re

from shellexpand import OPAQUE

ESC = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "/": "/", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


def unescape(s):
    out, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c != "\\" or i + 1 >= n:
            out.append(c)
            i += 1
            continue
        e = s[i + 1]
        if e in "01234567":
            m = re.match(r"[0-7]{1,3}", s[i + 1:])
            out.append(chr(int(m.group(0), 8) & 0xFF))
            i += 1 + len(m.group(0))
        elif e == "x" and re.match(r"[0-9a-fA-F]", s[i + 2:i + 3] or "-"):
            m = re.match(r"[0-9a-fA-F]{1,2}", s[i + 2:])
            out.append(chr(int(m.group(0), 16)))
            i += 2 + len(m.group(0))
        else:
            out.append(ESC.get(e, "\\" + e))
            i += 2
    return "".join(out)


def parse_args(args, read_file):
    sep, prog, files, assigns = None, None, [], {}
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-F"):
            sep = a[2:] if len(a) > 2 else (args[i + 1] if i + 1 < len(args) else " ")
            i += 2 if len(a) == 2 else 1
            continue
        if a == "-f" and i + 1 < len(args):
            prog = read_file(args[i + 1])
            i += 2
            continue
        if a == "-v" and i + 1 < len(args):
            name, _, val = args[i + 1].partition("=")
            assigns[name] = unescape(val)
            i += 2
            continue
        if a == "--":
            i += 1
            continue
        if a.startswith("-") and len(a) > 1 and prog is None:
            i += 1
            continue
        if prog is None:
            prog = a
        else:
            files.append(a)
        i += 1
    return sep, prog, files, assigns


def reads_input(prog):
    if prog is None or OPAQUE in prog:
        return False
    try:
        import shellawkvm
        p = shellawkvm.Parser(prog).program()
    except Exception:
        return False
    return bool(p.rules or p.end) or "getline" in prog


def run(prog, sep, assigns, data, environ=None):
    if prog is None or OPAQUE in prog or len(prog) > 20000:
        return None
    try:
        import shellawkvm
        return shellawkvm.execute(prog, sep, assigns, data, environ)
    except Exception:
        return None
