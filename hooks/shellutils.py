import os
import posixpath
import re

import shellawk
from shellexpand import OPAQUE, echo_text, norm_path, printf_format, tr_set

POSIX_CLASS = {"alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "upper": "A-Z", "lower": "a-z", "space": r" \t\n\r\f\v",
               "blank": r" \t", "punct": r"!-/:-@\[-`{-~", "xdigit": "0-9a-fA-F", "word": r"\w", "print": r" -~", "cntrl": r"\x00-\x1f"}
JQ_LIKE = frozenset(("jq", "yq", "python", "python3", "perl", "ruby", "node", "php", "lua", "osascript", "pwsh", "deno", "bun",
                     "tclsh", "swift", "go", "java", "m4", "gawk", "mawk", "ed", "ex", "vi", "vim", "nvim"))
INERT_OUT = frozenset(("true", "false", ":", "sleep", "wait", "mkdir", "touch", "chmod", "chown", "rmdir", "ln", "install", "umask",
                       "ulimit", "kill", "disown", "bg", "fg", "jobs", "hash", "history", "shopt", "bind", "getopts", "compgen",
                       "complete", "caller", "pushd", "popd", "dirs", "logout", "enable", "help", "times", "suspend", "fc",
                       "unalias", "cd", "test", "[", "[[", "let", "date", "mktemp", "which", "type", "whoami", "id", "hostname",
                       "uname", "logname", "tty", "stty", "clear", "reset", "tput", "open", "pbcopy", "say", "afplay", "osascript"))


def bre_to_re(pat, ere):
    out = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "\\" and i + 1 < n:
            e = pat[i + 1]
            i += 2
            if not ere and e in "(){}|+?":
                out.append(e if e in "(){}|" else e)
                if e in "+?":
                    out[-1] = e
            elif ere and e in "(){}|+?.*[]^$\\/":
                out.append("\\" + e)
            elif e == "n":
                out.append("\n")
            elif e == "t":
                out.append("\t")
            elif e in "<>":
                out.append(r"\b")
            elif e == "w" or e == "W" or e == "s" or e == "S" or e == "d" or e == "D" or e == "b" or e == "B":
                out.append("\\" + e)
            elif e.isdigit():
                out.append("\\" + e)
            else:
                out.append(re.escape(e))
            continue
        if c == "[":
            j = i + 1
            if j < n and pat[j] in "^!":
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                if pat[j] == "[" and j + 1 < n and pat[j + 1] == ":":
                    k = pat.find(":]", j + 2)
                    j = (k + 2) if k > 0 else j + 1
                else:
                    j += 1
            body = pat[i + 1:j] if j < n else pat[i + 1:]
            neg = body[:1] in ("^",)
            if neg:
                body = body[1:]
            body = re.sub(r"\[:(\w+):\]", lambda m: POSIX_CLASS.get(m.group(1), ""), body)
            body = body.replace("\\", "\\\\").replace("[", "\\[")
            if body.startswith("]"):
                body = "\\" + body
            out.append("[" + ("^" if neg else "") + body + "]")
            i = j + 1
            continue
        if not ere and c in "(){}|+?":
            out.append("\\" + c)
        elif c == "(" or c == ")" or c == "{" or c == "}" or c == "|" or c == "+" or c == "?":
            out.append(c)
        elif c in "$^.*":
            out.append(c)
        else:
            out.append(re.escape(c) if not c.isalnum() else c)
        i += 1
    return "".join(out)


def sed_repl(repl):
    parts = []
    i, n = 0, len(repl)
    while i < n:
        c = repl[i]
        if c == "\\" and i + 1 < n:
            e = repl[i + 1]
            parts.append(int(e) if e.isdigit() else ("\n" if e == "n" else ("\t" if e == "t" else e)))
            i += 2
        elif c == "&":
            parts.append(0)
            i += 1
        else:
            parts.append(c)
            i += 1
    return parts


def apply_repl(parts, m):
    out = []
    for p in parts:
        if isinstance(p, int):
            try:
                out.append(m.group(p) or "")
            except IndexError:
                out.append("")
        else:
            out.append(p)
    return "".join(out)


def split_delim(text, delim):
    out, buf, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            if text[i + 1] == delim:
                buf.append(delim)
            else:
                buf.append(c + text[i + 1])
            i += 2
            continue
        if c == delim:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    out.append("".join(buf))
    return out


def parse_sed(script, ere):
    cmds = []
    i, n = 0, len(script)
    while i < n:
        while i < n and script[i] in " \t\n;":
            i += 1
        if i >= n:
            break
        addr = None
        m = re.compile(r"(\d+|\$)(?:,(\d+|\$))?").match(script, i)
        if m:
            addr = ("n", m.group(1), m.group(2))
            i = m.end()
        elif script[i] == "/":
            j = i + 1
            while j < n and script[j] != "/":
                j += 2 if script[j] == "\\" else 1
            if j >= n:
                return None
            addr = ("re", re.compile(bre_to_re(script[i + 1:j], ere)))
            i = j + 1
        while i < n and script[i] in " \t":
            i += 1
        if i >= n:
            return None
        c = script[i]
        i += 1
        if c == "s":
            if i >= n:
                return None
            d = script[i]
            if d.isalnum() or d in " \\\n":
                return None
            j = i + 1
            segs = []
            buf = []
            while j < n and len(segs) < 2:
                ch = script[j]
                if ch == "\\" and j + 1 < n:
                    buf.append(script[j:j + 2] if script[j + 1] != d else d)
                    j += 2
                    continue
                if ch == d:
                    segs.append("".join(buf))
                    buf = []
                else:
                    buf.append(ch)
                j += 1
            if len(segs) < 2:
                return None
            flags, wfile = "", None
            while j < n and script[j] not in ";\n}":
                if script[j] == "w":
                    e = script.find("\n", j)
                    e = n if e < 0 else e
                    wfile = script[j + 1:e].strip()
                    j = e
                    break
                flags += script[j]
                j += 1
            i = j
            fl = 0
            if "i" in flags or "I" in flags:
                fl |= re.I
            try:
                rx = re.compile(bre_to_re(segs[0], ere), fl)
            except re.error:
                return None
            nth = re.search(r"\d+", flags)
            cmds.append((addr, "s", rx, sed_repl(segs[1]), "g" in flags, "p" in flags or wfile == "/dev/stdout", int(nth.group(0)) if nth else 0, None if wfile == "/dev/stdout" else wfile))
        elif c == "y":
            if i >= n:
                return None
            d = script[i]
            parts = split_delim(script[i + 1:], d)
            if len(parts) < 3:
                return None
            a, b = parts[0], parts[1]
            if len(a) != len(b):
                return None
            i = i + 1 + len(parts[0]) + len(parts[1]) + 2 + (parts[0].count("\\") if False else 0)
            while i < n and script[i] not in ";\n":
                i += 1
            cmds.append((addr, "y", dict(zip(a, b))))
        elif c in "dpq=":
            cmds.append((addr, c))
        elif c == "w":
            e = script.find("\n", i)
            e = n if e < 0 else e
            target = script[i:e].strip()
            if not target:
                return None
            cmds.append((addr, "p") if target == "/dev/stdout" else (addr, "w", target))
            i = e
        elif c in "aic":
            while i < n and script[i] in " \t":
                i += 1
            if i < n and script[i] == "\\":
                i += 1
                if i < n and script[i] == "\n":
                    i += 1
            lines = []
            cur = []
            while i < n:
                ch = script[i]
                if ch == "\\" and i + 1 < n:
                    if script[i + 1] == "\n":
                        lines.append("".join(cur))
                        cur = []
                    else:
                        cur.append(script[i + 1])
                    i += 2
                    continue
                if ch == "\n":
                    i += 1
                    break
                cur.append(ch)
                i += 1
            lines.append("".join(cur))
            cmds.append((addr, c, lines))
        else:
            return None
    return cmds


def sed_run(cmds, text, quiet, writes=None):
    lines = text.split("\n")
    trailing = text.endswith("\n")
    if trailing:
        lines.pop()
    total = len(lines)
    out = []
    for idx, line in enumerate(lines, 1):
        deleted = False
        quit_ = False
        printed = []
        after = []
        for cmd in cmds:
            addr = cmd[0]
            if addr is not None:
                if addr[0] == "re":
                    if not addr[1].search(line):
                        continue
                else:
                    lo = total if addr[1] == "$" else int(addr[1])
                    hi = (total if addr[2] == "$" else int(addr[2])) if addr[2] else lo
                    if not lo <= idx <= hi:
                        continue
            k = cmd[1]
            if k == "s":
                rx, repl, glob, pr, nth = cmd[2], cmd[3], cmd[4], cmd[5], cmd[6]
                cnt = [0]

                def sub(m, repl=repl, nth=nth, cnt=cnt):
                    cnt[0] += 1
                    if nth and cnt[0] != nth:
                        return m.group(0)
                    return apply_repl(repl, m)
                hit = rx.search(line) is not None
                if nth and not glob:
                    new = rx.sub(sub, line)
                elif glob or nth:
                    new = rx.sub(sub, line)
                else:
                    new = rx.sub(lambda m: apply_repl(repl, m), line, count=1)
                if pr and new != line:
                    printed.append(new)
                if writes is not None and len(cmd) > 7 and cmd[7] and hit:
                    writes.append((cmd[7], new))
                line = new
            elif k == "w":
                if writes is not None:
                    writes.append((cmd[2], line))
            elif k == "y":
                line = "".join(cmd[2].get(c, c) for c in line)
            elif k == "d":
                deleted = True
                break
            elif k == "p":
                printed.append(line)
            elif k == "a":
                after.extend(cmd[2])
            elif k == "i":
                printed.extend(cmd[2])
            elif k == "c":
                printed.extend(cmd[2])
                deleted = True
                break
            elif k == "q":
                quit_ = True
                break
        out.extend(printed)
        if not deleted and not quiet:
            out.append(line)
        out.extend(after)
        if quit_:
            break
    return "\n".join(out) + ("\n" if out and (trailing or True) else "")


def sed_util(args, stdin, ip, st):
    quiet, ere, inplace = False, False, False
    scripts, files = [], []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            files.extend(args[i + 1:])
            break
        if a in ("-n", "--quiet", "--silent"):
            quiet = True
        elif a in ("-E", "-r", "--regexp-extended"):
            ere = True
        elif a == "-e" and i + 1 < len(args):
            scripts.append(args[i + 1])
            i += 1
        elif a == "-f" and i + 1 < len(args):
            scripts.append(ip.read_file(args[i + 1], st) or "")
            i += 1
        elif a == "-i" or a == "-I":
            inplace = True
            i += 1
        elif a.startswith("-i") or a.startswith("-I") or a.startswith("--in-place"):
            inplace = True
        elif a.startswith("-") and len(a) > 1 and set(a[1:]) <= set("nEr"):
            quiet = quiet or "n" in a
            ere = ere or "E" in a or "r" in a
        elif a.startswith("-"):
            return None
        elif not scripts:
            scripts.append(a)
        else:
            files.append(a)
        i += 1
    if not scripts:
        return None
    cmds = parse_sed("\n".join(scripts), ere)
    if cmds is None:
        return None
    dests = sorted({c[7] for c in cmds if c[1] == "s" and len(c) > 7 and c[7]} | {c[2] for c in cmds if c[1] == "w"})
    writes = []
    known = True

    def flush():
        if not known:
            return
        for dest in dests:
            ip.write_file(dest, "".join(t + "\n" for d, t in writes if d == dest), False, st)

    if files:
        if inplace:
            for f in files:
                data = ip.read_file(f, st)
                if data is not None:
                    ip.write_file(f, sed_run(cmds, data, quiet, writes) if OPAQUE not in data else OPAQUE, False, st)
                known = known and data is not None and OPAQUE not in data
            flush()
            return ""
        outs = []
        for f in files:
            data = ip.read_file(f, st)
            if data is None:
                known = False
                continue
            if OPAQUE in data:
                known = False
            outs.append(OPAQUE if OPAQUE in data else sed_run(cmds, data, quiet, writes))
        flush()
        return "".join(outs)
    data = stdin if stdin is not None else ""
    if OPAQUE in data:
        return OPAQUE
    out = sed_run(cmds, data, quiet, writes)
    flush()
    return out


def grep_util(args, stdin, ip, st):
    flags, pats, files, limit = set(), [], [], None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            rest = args[i + 1:]
            if not pats and rest:
                pats.append(rest[0])
                rest = rest[1:]
            files.extend(rest)
            break
        if a == "-e" and i + 1 < len(args):
            pats.append(args[i + 1])
            i += 1
        elif a == "-m" and i + 1 < len(args) and args[i + 1].isdigit():
            limit = int(args[i + 1])
            i += 1
        elif a.startswith("-") and len(a) > 1 and not a.startswith("--") and set(a[1:]) <= set("vioEFcqwxhnsHlL"):
            flags.update(a[1:])
        elif a.startswith("-"):
            return None
        elif not pats:
            pats.append(a)
        else:
            files.append(a)
        i += 1
    if not pats:
        return None
    try:
        rxs = []
        for p in pats:
            body = re.escape(p) if "F" in flags else bre_to_re(p, "E" in flags)
            if "x" in flags:
                body = "^(?:" + body + ")$"
            elif "w" in flags:
                body = r"(?<![A-Za-z0-9_])(?:" + body + r")(?![A-Za-z0-9_])"
            rxs.append(re.compile(body, re.I if "i" in flags else 0))
    except re.error:
        return None
    if files:
        sources = []
        for f in files:
            d = "" if f == "/dev/null" else ip.read_file(f, st)
            if d is not None:
                sources.append((f, d))
    else:
        sources = [("(standard input)", stdin if stdin is not None else "")]
    prefix = "H" in flags or (len(files) > 1 and "h" not in flags)
    out = []
    for name, data in sources:
        if OPAQUE in data:
            return OPAQUE
        count = 0
        lines = data.split("\n")[:-1] if data.endswith("\n") else data.split("\n")
        for no, line in enumerate(lines, 1):
            if limit is not None and count >= limit:
                break
            if any(r.search(line) for r in rxs) == ("v" in flags):
                continue
            count += 1
            if "q" in flags or "l" in flags or "L" in flags or "c" in flags:
                continue
            head = (name + ":" if prefix else "") + ("%d:" % no if "n" in flags else "")
            if "o" in flags and "v" not in flags:
                for r in rxs:
                    out.extend(head + m.group(0) for m in r.finditer(line) if m.group(0))
            else:
                out.append(head + line)
        if "l" in flags and count:
            out.append(name)
        elif "L" in flags and not count:
            out.append(name)
        elif "c" in flags and "q" not in flags and "l" not in flags and "L" not in flags:
            out.append((name + ":" if prefix else "") + "%d" % count)
    if "q" in flags:
        return ""
    return "".join(x + "\n" for x in out)


def lines_of(text):
    return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n") if text else []


def cut_util(args, stdin, ip, st):
    delim, fields, chars, only = "\t", None, None, False
    files = []
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-d"):
            delim = a[2:] if len(a) > 2 else (args[i + 1] if i + 1 < len(args) else "\t")
            i += 2 if len(a) == 2 else 1
            continue
        if a.startswith("-f"):
            fields = a[2:] if len(a) > 2 else (args[i + 1] if i + 1 < len(args) else "")
            i += 2 if len(a) == 2 else 1
            continue
        if a[:2] in ("-c", "-b"):
            chars = a[2:] if len(a) > 2 else (args[i + 1] if i + 1 < len(args) else "")
            i += 2 if len(a) == 2 else 1
            continue
        if a == "-s":
            only = True
        elif a.startswith("-") and len(a) > 1:
            return None
        else:
            files.append(a)
        i += 1
    spec = fields if fields is not None else chars
    if spec is None:
        return None
    ranges = []
    for part in spec.split(","):
        m = re.fullmatch(r"(\d*)(-?)(\d*)", part)
        if not m or not part:
            return None
        lo = int(m.group(1)) if m.group(1) else 1
        hi = int(m.group(3)) if m.group(3) else (10 ** 9 if m.group(2) else lo)
        ranges.append((lo, hi))
    data = stdin if stdin is not None else ""
    if files:
        data = "".join(ip.read_file(f, st) or "" for f in files)
    if OPAQUE in data:
        return OPAQUE
    out = []
    for line in lines_of(data):
        if fields is not None:
            if delim not in line:
                if not only:
                    out.append(line)
                continue
            parts = line.split(delim)
            sel = [p for k, p in enumerate(parts, 1) if any(lo <= k <= hi for lo, hi in ranges)]
            out.append(delim.join(sel))
        else:
            out.append("".join(ch for k, ch in enumerate(line, 1) if any(lo <= k <= hi for lo, hi in ranges)))
    return "".join(x + "\n" for x in out)


def head_tail(name, args, stdin, ip, st):
    n, mode, files = 10, "l", []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-n", "-c") and i + 1 < len(args):
            mode = "l" if a == "-n" else "c"
            n = args[i + 1]
            i += 2
            continue
        m = re.fullmatch(r"-([nc])(\+?-?\d+)", a)
        if m:
            mode, n = m.group(1), m.group(2)
        elif re.fullmatch(r"-\d+", a):
            n = a[1:]
        elif a.startswith("-") and len(a) > 1:
            return None
        else:
            files.append(a)
        i += 1
    data = stdin if stdin is not None else ""
    if files:
        data = "".join(ip.read_file(f, st) or "" for f in files)
    if OPAQUE in data:
        return OPAQUE
    try:
        plus = str(n).startswith("+")
        k = int(str(n).lstrip("+"))
    except ValueError:
        return None
    if mode == "c":
        return data[:k] if name == "head" else (data[k - 1:] if plus else data[-k:] if k else "")
    ls = data.splitlines(True)
    if name == "head":
        return "".join(ls[:k]) if k >= 0 else "".join(ls[:k])
    return "".join(ls[k - 1:]) if plus else ("".join(ls[-k:]) if k else "")


def read_inputs(files, stdin, ip, st):
    if not files:
        return stdin or ""
    return "".join((stdin or "") if f == "-" else (ip.read_file(f, st) or "") for f in files)


def sort_util(args, stdin, ip, st):
    rev, uniq, num, fold, files = False, False, False, False, []
    for a in args:
        if a.startswith("-") and len(a) > 1 and set(a[1:]) <= set("runfV"):
            rev, uniq, num, fold = rev or "r" in a, uniq or "u" in a, num or "n" in a, fold or "f" in a
        elif a.startswith("-") and len(a) > 1:
            return None
        else:
            files.append(a)
    data = read_inputs(files, stdin, ip, st)
    if OPAQUE in data:
        return OPAQUE
    ls = lines_of(data)

    def key(x):
        if num:
            m = re.match(r"\s*(-?\d+(?:\.\d+)?)", x)
            return (float(m.group(1)) if m else 0.0, x)
        return x.lower() if fold else x
    ls.sort(key=key, reverse=rev)
    if uniq:
        res, prev = [], None
        for x in ls:
            if x != prev:
                res.append(x)
            prev = x
        ls = res
    return "".join(x + "\n" for x in ls)


def uniq_util(args, stdin, ip, st):
    count, files = False, []
    for a in args:
        if a == "-c":
            count = True
        elif a.startswith("-") and len(a) > 1:
            return None
        else:
            files.append(a)
    data = read_inputs(files[:1], stdin, ip, st)
    if OPAQUE in data:
        return OPAQUE
    out, prev, n = [], None, 0
    for x in lines_of(data):
        if x == prev:
            n += 1
        else:
            if prev is not None:
                out.append((n, prev))
            prev, n = x, 1
    if prev is not None:
        out.append((n, prev))
    return "".join(("%4d %s\n" % (c, x)) if count else x + "\n" for c, x in out)


def wc_counts(data, flags):
    data = data.replace(OPAQUE, "x")
    raw = len(data.encode("utf-8", "surrogateescape"))
    lines = data.split("\n")
    vals = {"l": data.count("\n"), "w": len(data.split()), "c": raw, "m": len(data), "L": max(map(len, lines))}
    keep = [f for f in "lwc" if f in flags]
    if "c" not in flags and "m" in flags:
        keep.append("m")
    if "L" in flags:
        keep.append("L")
    if not keep:
        keep = ["l", "w", "c"]
    return vals, keep


def wc_util(args, stdin, ip, st):
    files = [a for a in args if not a.startswith("-")]
    flags = "".join(a[1:] for a in args if a.startswith("-"))
    if not files:
        vals, keep = wc_counts(stdin or "", flags)
        return "".join("%8d" % vals[f] for f in keep) + "\n"
    out, total = [], {}
    for f in files:
        vals, keep = wc_counts(ip.read_file(f, st) or "", flags)
        for k in keep:
            total[k] = total.get(k, 0) + vals[k]
        out.append("".join("%8d" % vals[k] for k in keep) + " " + f + "\n")
    if len(files) > 1:
        out.append("".join("%8d" % total[k] for k in keep) + " total\n")
    return "".join(out)


def expr_util(args, stdin, ip, st):
    if any(OPAQUE in a for a in args):
        return OPAQUE
    if len(args) == 1:
        return args[0] + "\n"
    if len(args) == 2 and args[0] == "length":
        return "%d\n" % len(args[1])
    if len(args) == 4 and args[0] == "substr":
        try:
            s, p, ln = args[1], int(args[2]), int(args[3])
        except ValueError:
            return None
        return s[max(p - 1, 0):max(p - 1, 0) + max(ln, 0)] + "\n"
    if len(args) == 3 and args[1] == ":":
        try:
            m = re.match(bre_to_re(args[2], False), args[0])
        except re.error:
            return None
        if not m:
            return "0\n"
        return (m.group(1) if m.re.groups else str(m.end())) + "\n"
    if len(args) == 3 and args[1] in "+-*/%":
        try:
            a, b = int(args[0]), int(args[2])
            return "%d\n" % {"+": a + b, "-": a - b, "*": a * b, "/": int(a / b) if b else 0, "%": a % b if b else 0}[args[1]]
        except (ValueError, ZeroDivisionError):
            return None
    return None


def base64_util(args, stdin, ip, st):
    import base64
    import binascii
    decode, files = False, []
    for a in args:
        if a in ("-d", "-D", "--decode"):
            decode = True
        elif a.startswith("-") and len(a) > 1:
            if a.startswith("-w") or a in ("-i", "-o", "--wrap"):
                continue
        else:
            files.append(a)
    data = read_inputs(files, stdin, ip, st)
    if OPAQUE in data:
        return OPAQUE
    if decode:
        raw = re.sub(r"[^A-Za-z0-9+/=_-]", "", data)
        raw = raw.replace("-", "+").replace("_", "/")
        raw += "=" * (-len(raw) % 4)
        try:
            return base64.b64decode(raw).decode("utf-8", "surrogateescape")
        except (binascii.Error, ValueError):
            return ""
    return base64.b64encode(data.encode("utf-8", "surrogateescape")).decode() + "\n"


def xxd_util(args, stdin, ip, st):
    rev, plain, files = False, False, []
    for a in args:
        if a == "-r":
            rev = True
        elif a in ("-p", "-ps", "-plain", "-postscript"):
            plain = True
        elif a in ("-rp", "-pr", "-rps", "-psr"):
            rev, plain = True, True
        elif a.startswith("-") and len(a) > 1:
            return None
        else:
            files.append(a)
    data = read_inputs(files, stdin, ip, st)
    if OPAQUE in data:
        return OPAQUE
    if rev and plain:
        hx = re.sub(r"[^0-9a-fA-F]", "", data)
        hx = hx[:len(hx) // 2 * 2]
        return bytes.fromhex(hx).decode("utf-8", "surrogateescape")
    if plain and not rev:
        return data.encode("utf-8", "surrogateescape").hex() + "\n"
    return None


def tr_util(args, stdin, ip, st):
    delete = squeeze = comp = False
    sets = []
    for a in args:
        if a.startswith("-") and len(a) > 1 and not sets and set(a[1:]) <= set("dsc"):
            delete, squeeze, comp = delete or "d" in a, squeeze or "s" in a, comp or "c" in a
        else:
            sets.append(a)
    data = stdin or ""
    if not sets:
        return None
    s1 = tr_set(sets[0])
    if comp:
        keep = set(s1)
        s1 = [chr(c) for c in range(256) if chr(c) not in keep]
    if OPAQUE in data:
        return OPAQUE
    out = []
    if delete and len(sets) == 1:
        d = set(s1)
        out = [c for c in data if c not in d]
    elif len(sets) >= 2:
        s2 = tr_set(sets[1])
        if not s2:
            return None
        while len(s2) < len(s1):
            s2.append(s2[-1])
        mp = {}
        for a, b in zip(s1, s2):
            mp.setdefault(a, b)
        out = [mp.get(c, c) for c in data]
        if squeeze:
            tgt = set(s2)
            res = []
            for c in out:
                if res and res[-1] == c and c in tgt:
                    continue
                res.append(c)
            out = res
    elif squeeze:
        tgt = set(s1)
        res = []
        for c in data:
            if res and res[-1] == c and c in tgt:
                continue
            res.append(c)
        out = res
    else:
        return None
    return "".join(out)


def awk_util(args, stdin, ip, st):
    sep, prog, files, assigns = shellawk.parse_args(args, lambda f: ip.read_file(f, st) or "")
    if prog is None:
        return None
    data = read_inputs(files, stdin, ip, st)
    if OPAQUE in data:
        return OPAQUE
    mini = shellawk.run(prog, sep, assigns, data)
    if mini is not None:
        return mini[0]
    if assigns:
        return None
    m = re.fullmatch(r"\s*\{\s*print(?:\s+((?:\$(?:\d+|NF)\s*,?\s*)+))?\s*;?\s*\}\s*", prog)
    if not m:
        return None
    sel = re.findall(r"\$(\d+|NF)", m.group(1) or "")
    out = []
    for line in lines_of(data):
        if sep is None or sep == " ":
            parts = line.split()
        elif len(sep) == 1:
            parts = line.split(sep)
        else:
            parts = re.split(sep, line)
        if not sel:
            out.append(line)
            continue
        vals = []
        for s in sel:
            if s == "NF":
                vals.append(parts[-1] if parts else "")
            elif s == "0":
                vals.append(line)
            else:
                k = int(s)
                vals.append(parts[k - 1] if k <= len(parts) else "")
        out.append(" ".join(vals))
    return "".join(x + "\n" for x in out)


def util(name, args, stdin, ip, st):
    if name == "echo":
        return echo_text(args)
    if name == "printf":
        rest = list(args)
        if rest and rest[0] == "--":
            rest = rest[1:]
        if not rest:
            return ""
        return printf_format(rest[0], rest[1:])
    if name == "cat":
        files = [a for a in args if not a.startswith("-") or a == "-"]
        if not files:
            return stdin or ""
        return "".join(((stdin or "") if f == "-" else (ip.read_file(f, st) or "")) for f in files)
    if name == "tr":
        return tr_util(args, stdin, ip, st)
    if name == "rev":
        data = stdin or ""
        files = [a for a in args if not a.startswith("-")]
        if files:
            data = "".join(ip.read_file(f, st) or "" for f in files)
        return "".join(x[::-1] + "\n" for x in lines_of(data))
    if name in ("base64", "b64encode"):
        return base64_util(args, stdin, ip, st)
    if name == "xxd":
        return xxd_util(args, stdin, ip, st)
    if name in ("head", "tail"):
        return head_tail(name, args, stdin, ip, st)
    if name == "cut":
        return cut_util(args, stdin, ip, st)
    if name == "basename":
        a = [x for x in args if x != "--"]
        if not a or len(a) > 2:
            return ""
        base = posixpath.basename(a[0].rstrip("/")) or ("/" if a[0] else "")
        if len(a) > 1 and base.endswith(a[1]) and base != a[1]:
            base = base[:-len(a[1])]
        return base + "\n"
    if name == "dirname":
        a = [x for x in args if x != "--"]
        return (posixpath.dirname(a[0].rstrip("/")) or ("/" if a[0].startswith("/") else ".")) + "\n" if a else ""
    if name == "pwd":
        return st.cwd + "\n"
    if name == "sed":
        return sed_util(args, stdin, ip, st)
    if name in ("grep", "egrep", "fgrep"):
        return grep_util((["-E"] if name == "egrep" else ["-F"] if name == "fgrep" else []) + list(args), stdin, ip, st)
    if name == "sort":
        return sort_util(args, stdin, ip, st)
    if name == "uniq":
        return uniq_util(args, stdin, ip, st)
    if name == "wc":
        return wc_util(args, stdin, ip, st)
    if name == "expr":
        return expr_util(args, stdin, ip, st)
    if name in ("awk", "gawk", "mawk", "nawk"):
        return awk_util(args, stdin, ip, st)
    if name == "seq":
        nums = [a for a in args if not a.startswith("-") or re.fullmatch(r"-\d+", a)]
        try:
            vals = [int(x) for x in nums]
        except ValueError:
            return None
        lo, step, hi = (1, 1, vals[0]) if len(vals) == 1 else (vals[0], 1, vals[1]) if len(vals) == 2 else (vals[0], vals[1], vals[2]) if len(vals) == 3 else (None, None, None)
        if lo is None or step == 0 or abs(hi - lo) > 10000:
            return None
        return "".join("%d\n" % v for v in range(lo, hi + (1 if step > 0 else -1), step))
    if name == "ls":
        return ip.listing(args, st)
    if name in ("realpath", "readlink"):
        files = [a for a in args if not a.startswith("-")]
        if name == "readlink" and not any(a in ("-f", "-e", "-m") for a in args):
            try:
                return "".join(os.readlink(norm_path(st.cwd, f)) + "\n" for f in files if os.path.islink(norm_path(st.cwd, f)))
            except OSError:
                return OPAQUE
        out = []
        for f in files:
            p = norm_path(st.cwd, f)
            if not ip.exists(p):
                return OPAQUE
            out.append(p + "\n")
        return "".join(out)
    if name in ("which", "type"):
        files = [a for a in args if not a.startswith("-")]
        return "".join("/usr/bin/%s\n" % f for f in files)
    if name in ("date", "whoami", "logname", "id", "hostname", "uname"):
        return OPAQUE
    if name == "mktemp":
        return ip.mktemp(args)
    if name in JQ_LIKE:
        return OPAQUE if (args or stdin) else ""
    if name in ("od", "hexdump", "iconv", "strings", "fold", "fmt", "nl", "paste", "join", "comm", "column", "tac", "split", "shuf",
                "perl", "yes", "xargs-null", "envsubst", "gzip", "gunzip", "zcat", "bzcat", "xz", "openssl", "shasum", "md5", "md5sum",
                "sha256sum", "cksum", "tee-"):
        return OPAQUE if (stdin or args) else ""
    return None
