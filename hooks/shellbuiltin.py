import os
import posixpath
import re
import shlex

import shellawk
import lazyre
from shellcall import Call, cat
from shellexpand import OPAQUE, ArithUnknown, ExitShell, Inp, LoopCtl, ReturnFn
from shellparse import ParseError

ENV_S_VAR = lazyre.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

BUILTINS = {
    ":": "b_true", "true": "b_true", "false": "b_false", "cd": "b_cd", "export": "b_export", "local": "b_declare",
    "declare": "b_declare", "typeset": "b_declare", "readonly": "b_readonly", "hash": "b_hash", "type": "b_type", "which": "b_which", "unset": "b_unset", "set": "b_set",
    "shift": "b_shift", "read": "b_read", "eval": "b_eval", "source": "b_source", ".": "b_source", "exec": "b_exec",
    "command": "b_command", "builtin": "b_builtin", "alias": "b_alias", "unalias": "b_unalias", "trap": "b_trap",
    "return": "b_return", "exit": "b_exit", "break": "b_break", "continue": "b_continue", "test": "b_test", "[": "b_test",
    "printf": "b_printf", "let": "b_let", "mapfile": "b_mapfile", "readarray": "b_mapfile", "shopt": "b_shopt",
    "pushd": "b_pushd", "popd": "b_popd", "tee": "b_tee", "getopts": "b_getopts", "wait": "b_true",
}
WRAPPERS = {
    "env": "w_env", "nohup": "w_plain", "nice": "w_nice", "time": "w_time", "timeout": "w_timeout", "setsid": "w_setsid",
    "stdbuf": "w_stdbuf", "ionice": "w_ionice", "caffeinate": "w_caffeinate", "arch": "w_arch", "lockf": "w_lockf",
    "script": "w_script", "sudo": "w_sudo", "doas": "w_sudo", "su": "w_su", "xargs": "w_xargs", "find": "w_find",
    "chroot": "w_plain", "busybox": "w_plain", "unbuffer": "w_plain", "gtimeout": "w_timeout", "gnice": "w_nice",
}
SHELLS = frozenset(("bash", "sh", "zsh", "dash", "ksh", "ash", "fish", "csh", "tcsh", "mksh", "rbash"))
FD_PATH = lazyre.compile(r"/(?:dev|proc/self)/fd/\d+/?$")
STDIN_PATHS = frozenset(("/dev/stdin", "/dev/fd/0", "/proc/self/fd/0", "/proc/self/fd/0/"))
SUDO_ARG = frozenset(("-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t", "-c", "-a"))
STR = lazyre.compile(r'"((?:[^"\\\n]|\\.)*)"')
MARK = lazyre.compile("\x01(\\d+)\x01")
PIPE = lazyre.compile(r"\|&|(?<!\|)\|(?!\|)")
SYSTEM = lazyre.compile(r"\bsystem\s*\(")
ESC = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "/": "/", "r": "\r"}


def read_split(line, ifs, n):
    if not ifs:
        return [line] + [""] * (n - 1)
    ws = "".join(c for c in ifs if c in " \t\n")
    nws = "".join(c for c in ifs if c not in " \t\n")
    i, out = 0, []
    for k in range(n):
        while i < len(line) and line[i] in ws:
            i += 1
        last = k == n - 1
        if i >= len(line):
            out.append("")
            continue
        j = i
        while j < len(line) and line[j] not in ifs:
            j += 1
        m = j
        if m < len(line):
            if line[m] in ws:
                while m < len(line) and line[m] in ws:
                    m += 1
                if m < len(line) and line[m] in nws:
                    m += 1
                    while m < len(line) and line[m] in ws:
                        m += 1
            else:
                m += 1
                while m < len(line) and line[m] in ws:
                    m += 1
        if last and m < len(line):
            out.append(line[i:].rstrip(ws) if ws else line[i:])
        else:
            out.append(line[i:j])
        i = m
    return out


def awk_unescape(s):
    return re.sub(r"\\(.)", lambda m: ESC.get(m.group(1), m.group(1)), s)


def awk_strip(script):
    lits = []

    def keep(m):
        lits.append(awk_unescape(m.group(1)))
        return "\x01%d\x01" % (len(lits) - 1)
    s = STR.sub(keep, script)
    out, i, n = [], 0, len(s)
    prev = ""
    while i < n:
        ch = s[i]
        if ch == "/" and (not prev or prev not in "\x01)]$_" and not prev.isalnum()):
            j = i + 1
            while j < n and s[j] != "\n" and not (s[j] == "/" and s[j - 1] != "\\"):
                j += 1
            if j < n and s[j] == "/":
                out.append(" ")
                prev = " "
                i = j + 1
                continue
        out.append(ch)
        if not ch.isspace():
            prev = ch
        i += 1
    return "".join(out), lits


def awk_segment(seg, lits):
    parts, pos = [], 0
    for m in MARK.finditer(seg):
        gap = seg[pos:m.start()]
        if re.search(r"[\w$]", gap):
            parts.append(OPAQUE)
        parts.append(lits[int(m.group(1))])
        pos = m.end()
    if re.search(r"[\w$]", seg[pos:]):
        parts.append(OPAQUE)
    return "".join(parts)


def awk_commands(script):
    s, lits = awk_strip(script)
    segs = []
    for m in SYSTEM.finditer(s):
        depth, j = 1, m.end()
        while j < len(s) and depth:
            depth += (s[j] == "(") - (s[j] == ")")
            j += 1
        segs.append(s[m.end():j - 1 if depth == 0 else j])
    for m in PIPE.finditer(s):
        right, left = s[m.end():], s[:m.start()]
        r_end = re.search(r"[;}\n]", right)
        right = right[:r_end.start()] if r_end else right
        l_start = max(left.rfind(c) for c in ";{}\n")
        left = left[l_start + 1:]
        if m.group(0) == "|&" or re.match(r"\s*getline\b", right):
            segs.append(left)
        if m.group(0) == "|&" or not re.match(r"\s*getline\b", right):
            segs.append(right)
    return [awk_segment(x, lits) for x in segs if x.strip()]


LONG_OUTPUT = lazyre.compile(r"--o(?:u(?:t(?:p(?:u(?:t)?)?)?)?)?")
LONG_OUTPUT_EQ = lazyre.compile(r"--o(?:u(?:t(?:p(?:u(?:t)?)?)?)?)?=")
SED_WRITE = lazyre.compile(r"(?:^|[\s;{}!/$\d])w\s*([^\s;}]+)")
XXD_VALUED = ("-c", "-l", "-s", "-g", "-o", "-n", "-b", "-e")


def strip_output_flag(args):
    kept, out, i = [], [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            kept.extend(args[i:])
            break
        if LONG_OUTPUT.fullmatch(a) and i + 1 < len(args):
            out.append(args[i + 1])
            i += 2
        elif LONG_OUTPUT_EQ.match(a):
            out.append(a.split("=", 1)[1])
            i += 1
        elif a.startswith("-") and not a.startswith("--") and "o" in a[1:]:
            k = a.index("o")
            if k > 1:
                kept.append(a[:k])
            if a[k + 1:]:
                out.append(a[k + 1:])
                i += 1
            elif i + 1 < len(args):
                out.append(args[i + 1])
                i += 2
            else:
                i += 1
        else:
            kept.append(a)
            i += 1
    return kept, out


def split_operand(args, valued, nth):
    kept, out, seen, i = [], [], 0, 0
    while i < len(args):
        a = args[i]
        if a == "--":
            kept.append(a)
            i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            take = 2 if a in valued else 1
            kept.extend(args[i:i + take])
            i += take
            continue
        if seen == nth:
            out.append(a)
        else:
            kept.append(a)
        seen += 1
        i += 1
    return kept, out


def split_output(name, args):
    if name in ("sort", "base64", "gsort", "gbase64"):
        return strip_output_flag(args)
    if name == "uniq":
        return split_operand(args, ("-f", "-s"), 1)
    if name == "xxd":
        return split_operand(args, XXD_VALUED, 1)
    return args, []


STDIN_UTILS = {
    "cat": "", "rev": "", "wc": "", "tr": None, "head": "nc", "tail": "nc", "cut": "bcfd", "sort": "kotTS",
    "uniq": "fsw", "grep": "efmABC", "sed": "ef", "awk": "Ffv",
}


def consumes_stdin(name, args):
    valued = STDIN_UTILS.get(name)
    if name == "tr":
        return True
    if valued is None:
        return False
    operands, has_script, i = [], False, 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            operands.extend(args[i:])
            break
        if a == "-" or not a.startswith("-"):
            operands.append(a)
            continue
        if a.startswith("--"):
            continue
        for k, c in enumerate(a[1:], 1):
            if c in valued:
                val = a[k + 1:] or (args[i] if i < len(args) else "")
                if not a[k + 1:]:
                    i += 1
                if c in "ef" and name in ("grep", "sed"):
                    has_script = True
                if c == "f" and name == "awk":
                    has_script = True
                if name in ("head", "tail") and val.strip("0+") == "" and val:
                    return False
                break
    if name in ("grep", "sed", "awk") and not has_script and operands:
        if name == "awk" and not shellawk.reads_input(operands[0]):
            return False
        operands = operands[1:]
    return not operands or "-" in operands


def output_operands(name, args):
    if name == "sed":
        return [m for a in args if not a.startswith("-") for m in SED_WRITE.findall(a)]
    if name == "time":
        return strip_output_flag(args[:2])[1]
    if name == "script":
        return split_operand(args, ("-t", "-c", "-T", "-I", "-O", "-B", "-E", "-m", "-s"), 0)[1]
    return []


class Builtins:
    def b_true(self, rest, revs, penv, st, inp, depth):
        st.status = True
        return [""]

    def b_false(self, rest, revs, penv, st, inp, depth):
        st.status = False
        return [""]

    def b_return(self, rest, revs, penv, st, inp, depth):
        if not st.frames and not st.retok:
            st.status = False
            return [""]
        raise ReturnFn()

    def b_exit(self, rest, revs, penv, st, inp, depth):
        code = None
        if rest:
            try:
                code = int(rest[0]) & 255
            except ValueError:
                code = None
        e = ExitShell(code)
        raise e

    def b_break(self, rest, revs, penv, st, inp, depth):
        raise LoopCtl("break", self.loop_n(rest))

    def b_continue(self, rest, revs, penv, st, inp, depth):
        raise LoopCtl("continue", self.loop_n(rest))

    @staticmethod
    def loop_n(rest):
        try:
            return max(1, int(rest[0])) if rest else 1
        except ValueError:
            return 1

    def b_cd(self, rest, revs, penv, st, inp, depth):
        args = [a for a in rest if a not in ("-L", "-P", "-e", "-@", "--")]
        if not args:
            h = st.get("HOME")
            target = h[0] if h else self.home
        elif args[0] == "-":
            target = st.oldpwd
        else:
            target = args[0]
        if OPAQUE in target:
            st.status = None
            return [""]
        p = self.norm(target, st)
        known = p in self.dirs or p == "/" or (p not in self.files and __import__("os").path.isdir(p))
        if not known and not target.startswith("/") and not st.get("CDPATH") and not self.fs_dirty:
            st.status = False
            return [""]
        st.oldpwd = st.cwd
        st.cwd = p
        st.v["PWD"] = (p,)
        st.v["OLDPWD"] = (st.oldpwd,)
        st.status = True if known else None
        return [""]

    def b_pushd(self, rest, revs, penv, st, inp, depth):
        return self.b_cd([a for a in rest if not a.startswith("-") or a == "-"][:1], [], penv, st, inp, depth)

    def b_popd(self, rest, revs, penv, st, inp, depth):
        return self.b_cd([st.oldpwd], [], penv, st, inp, depth)

    def b_export(self, rest, revs, penv, st, inp, depth):
        unexport = False
        for a in rest:
            if a in ("-n",):
                unexport = True
                continue
            if a.startswith("-") and not "=" in a:
                continue
            name, eq, val = a.partition("=")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?", name):
                continue
            plus = name.endswith("+")
            name = name.rstrip("+")
            if eq:
                if plus:
                    old = st.get(name) or ("",)
                    st.setv(name, [o + val for o in old])
                else:
                    st.setv(name, (val,))
            if unexport:
                st.exp.discard(name)
            else:
                st.exp.add(name)
                if name not in st.v:
                    st.v[name] = ("",)
        st.status = True
        return [""]

    def b_declare(self, rest, revs, penv, st, inp, depth):
        flags = set()
        names = []
        for a in rest:
            if a.startswith("-") and len(a) > 1 and not names:
                flags.update(a[1:])
            elif a.startswith("+") and len(a) > 1 and not names:
                continue
            else:
                names.append(a)
        if flags & {"f", "F"}:
            return self.declare_funcs(flags, names, st)
        if "p" in flags and not any("=" in a for a in names):
            return self.declare_print(names, st)
        local = bool(st.frames) and "g" not in flags
        for a in names:
            name, eq, val = a.partition("=")
            plus = name.endswith("+")
            name = name.rstrip("+")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                continue
            if local and name not in st.frames[-1]:
                st.frames[-1][name] = st.v.get(name)
            if "A" in flags:
                st.assoc.add(name)
            if eq and not plus and flags & {"a", "A"} and val.startswith("(") and val.endswith(")"):
                self.declare_compound(name, val[1:-1], st)
            elif eq:
                if plus:
                    old = st.get(name) or ("",)
                    st.setv(name, [o + val for o in old])
                else:
                    st.setv(name, (val,))
            elif name not in st.v and name not in st.arr:
                st.v[name] = ("",)
            if "x" in flags:
                st.exp.add(name)
            if "r" in flags:
                st.ro.add(name)
        st.status = True
        return [""]

    def declare_compound(self, name, inner, st):
        try:
            items = shlex.split(inner)
        except ValueError:
            items = inner.split()
        arr, idx = {}, 0
        for it in items:
            m = re.fullmatch(r"\[([^\]]*)\]=(.*)", it, re.S)
            if m:
                key = m.group(1)
                arr[key] = m.group(2)
                idx = int(key) + 1 if key.isdigit() else idx
            else:
                arr[str(idx)] = it
                idx += 1
        st.v.pop(name, None)
        st.arr[name] = arr

    def declare_funcs(self, flags, names, st):
        outs = []
        for n in names or sorted(st.fsrc):
            src = st.fsrc.get(n)
            if src is None:
                continue
            if "F" in flags and "f" not in flags:
                outs.append("declare -f %s\n" % n)
                continue
            body = src[1:-1].strip("\n ") if src.startswith("{") and src.endswith("}") else src
            outs.append("%s () \n{ \n    %s\n}\n" % (n, body))
        st.status = bool(outs) or not names
        return ["".join(outs)]

    def declare_print(self, names, st):
        def dq(v):
            return '"' + re.sub(r'([\\"$`])', r"\\\1", v) + '"'
        outs = [""]
        ok = True
        for n in names or sorted(set(st.v) | set(st.arr)):
            if n in st.arr:
                a = st.arr[n]
                keys = sorted(a, key=lambda k: (0, int(k)) if k.isdigit() else (1, k))
                body = " ".join("[%s]=%s" % (k, dq(OPAQUE if isinstance(a[k], tuple) else a[k])) for k in keys)
                alts = ["declare -a %s='(%s)'\n" % (n, body.replace("'", "'\\''"))]
            elif n in st.v:
                flag = "-x" if n in st.exp else "--"
                alts = ["declare %s %s=%s\n" % (flag, n, dq(v)) for v in st.v[n]]
            else:
                ok = False
                continue
            outs = cat(outs, alts)
        st.status = ok
        return outs

    def b_readonly(self, rest, revs, penv, st, inp, depth):
        return self.b_declare(["-r"] + [a for a in rest if a != "-r"], revs, penv, st, inp, depth)

    def b_unset(self, rest, revs, penv, st, inp, depth):
        funcs = "-f" in rest
        for a in rest:
            if a.startswith("-"):
                continue
            if funcs:
                st.funcs.pop(a, None)
                st.fsrc.pop(a, None)
                st.fextra.pop(a, None)
                continue
            if a in st.ro:
                continue
            m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\[([^\]]*)\]", a)
            if m:
                st.arr.get(m.group(1), {}).pop(m.group(2), None)
                continue
            st.v.pop(a, None)
            st.arr.pop(a, None)
            st.exp.discard(a)
        st.status = True
        return [""]

    def b_set(self, rest, revs, penv, st, inp, depth):
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--":
                st.pos = list(rest[i + 1:])
                break
            if len(a) > 1 and a[0] in "-+":
                on = a[0] == "-"
                for c in a[1:]:
                    if c == "f":
                        (st.opts.add if on else st.opts.discard)("noglob")
                    elif c == "x":
                        (st.opts.add if on else st.opts.discard)("xtrace")
                    elif c == "o" and i + 1 < len(rest):
                        i += 1
                        if rest[i] in ("noglob", "xtrace"):
                            (st.opts.add if on else st.opts.discard)(rest[i])
                i += 1
                continue
            st.pos = list(rest[i:])
            break
        st.status = True
        return [""]

    def b_shift(self, rest, revs, penv, st, inp, depth):
        try:
            n = int(rest[0]) if rest else 1
        except ValueError:
            n = 1
        if n > len(st.pos):
            st.status = False
        else:
            st.pos = st.pos[n:]
            st.status = True
        return [""]

    def b_shopt(self, rest, revs, penv, st, inp, depth):
        on = "-s" in rest
        off = "-u" in rest
        for a in rest:
            if not a.startswith("-"):
                if on:
                    st.opts.add("shopt:" + a)
                elif off:
                    st.opts.discard("shopt:" + a)
        st.status = None
        return [""]

    def b_getopts(self, rest, revs, penv, st, inp, depth):
        if len(rest) >= 2:
            st.setv(rest[1], (OPAQUE,))
            st.setv("OPTARG", (OPAQUE,))
        st.status = None
        return [""]

    def b_read(self, rest, revs, penv, st, inp, depth):
        names, delim, arr, raw, ufd = [], "\n", None, False, None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--":
                names.extend(rest[i + 1:])
                break
            if a.startswith("-") and len(a) > 1 and not names:
                j = 1
                while j < len(a):
                    c = a[j]
                    if c in "pdnNtua":
                        if j + 1 < len(a):
                            val = a[j + 1:]
                        else:
                            val = rest[i + 1] if i + 1 < len(rest) else ""
                            i += 1
                        if c == "d":
                            delim = val[:1] or "\0"
                        elif c == "a":
                            arr = val
                        elif c == "u":
                            ufd = val
                        break
                    if c == "r":
                        raw = True
                    j += 1
            else:
                names.append(a)
            i += 1
        if not names and arr is None:
            names = ["REPLY"]
        if ufd is not None:
            texts = st.ifds.get(int(ufd)) if ufd.isdigit() else None
            inp = None
            if texts:
                held = self.fdstream.get(id(texts))
                if held is None:
                    held = self.fdstream[id(texts)] = (texts, Inp(texts[0]))
                inp = held[1]
        if inp is None:
            for n in names:
                st.setv(n, (OPAQUE,))
            if arr:
                st.arr[arr] = {"0": OPAQUE}
            st.status = None
            return [""]
        line = inp.line(delim)
        if line is None:
            for n in names:
                st.setv(n, ("",))
            st.status = False
            return [""]
        st.status = True
        if not raw:
            line = re.sub(r"\\(.)", r"\1", line)
        ifs = penv["IFS"] if penv and "IFS" in penv else self.ifs(st)
        if arr is not None:
            st.arr[arr] = {str(k): v for k, v in enumerate(self.ifs_split(line, ifs)[0])}
            return [""]
        if names == ["REPLY"]:
            st.setv("REPLY", (line,))
            return [""]
        pieces = read_split(line, ifs, len(names))
        for k, n in enumerate(names):
            st.setv(n, (pieces[k] if k < len(pieces) else "",))
        return [""]

    def b_mapfile(self, rest, revs, penv, st, inp, depth):
        names = [a for a in rest if not a.startswith("-")]
        name = names[-1] if names else "MAPFILE"
        data = inp.rest() if inp is not None else OPAQUE
        if OPAQUE in data:
            st.arr[name] = {"0": OPAQUE}
        else:
            lines = data.split("\n")
            if lines and lines[-1] == "":
                lines.pop()
            st.arr[name] = {str(k): v for k, v in enumerate(lines)}
        st.status = True
        return [""]

    def b_test(self, rest, revs, penv, st, inp, depth):
        if any(OPAQUE in a for a in rest):
            st.status = None
        else:
            st.status = self.test_eval(list(rest), st)
        return [""]

    def b_let(self, rest, revs, penv, st, inp, depth):
        val = None
        for a in rest:
            if OPAQUE in a:
                self.arith_taint(a, st)
                st.status = None
                return [""]
            try:
                val = self.arith_int(a, st)
            except ArithUnknown:
                self.arith_taint(a, st)
                st.status = None
                return [""]
            except (ValueError, RecursionError, OverflowError, ZeroDivisionError):
                st.status = None
                return [""]
        st.status = None if val is None else val != 0
        return [""]

    def b_printf(self, rest, revs, penv, st, inp, depth):
        if rest and rest[0] == "-v" and len(rest) >= 3:
            name = rest[1]
            res = self.emulate("printf", rest[2:], None, st)
            if res == "" and rest[2] and not rest[2].replace("%b", ""):
                vals = st.pvbuf
            else:
                vals = st.pvbuf = (res if res is not None else OPAQUE,)
            st.setv(re.sub(r"\[.*", "", name), vals)
            st.status = None
            return [""]
        res = self.emulate("printf", rest, None, st)
        return [res if res is not None else OPAQUE]

    def b_tee(self, rest, revs, penv, st, inp, depth):
        append = "-a" in rest
        files = [a for a in rest if not a.startswith("-")]
        text = inp.rest() if inp is not None else ""
        for f in files:
            if OPAQUE not in f:
                self.write_file(f, text, append, st)
        st.status = None
        return [text]

    @staticmethod
    def enter_penv(st, penv):
        saved = []
        for k, v in (penv or {}).items():
            if k is None:
                continue
            saved.append((k, st.v.get(k), k in st.exp))
            st.v[k] = (v,) if v is not None else ("",)
            st.exp.add(k)
        return saved

    @staticmethod
    def leave_penv(st, saved):
        for k, v, e in reversed(saved):
            if v is None:
                st.v.pop(k, None)
            else:
                st.v[k] = v
            if not e:
                st.exp.discard(k)

    def b_eval(self, rest, revs, penv, st, inp, depth):
        text = " ".join(rest)
        saved = self.enter_penv(st, penv)
        try:
            return self.run_script(text, st, inp)
        finally:
            self.leave_penv(st, saved)

    def b_source(self, rest, revs, penv, st, inp, depth):
        st.retok += 1
        saved = self.enter_penv(st, penv)
        try:
            outs = self.source_file(rest, revs, penv, st, inp, depth)
        except ReturnFn as e:
            outs = getattr(e, "out", [""])
        finally:
            self.leave_penv(st, saved)
            st.retok -= 1
        if st.traps:
            self.fire_trap(st, "RETURN")
        return outs

    def source_file(self, rest, revs, penv, st, inp, depth):
        if not rest:
            st.status = False
            return [""]
        path = rest[0]
        args = rest[1:] if len(rest) > 1 else None
        if path in STDIN_PATHS and inp is not None:
            return self.run_script(inp.rest(), st, None, args)
        if OPAQUE in path:
            return self.run_script(OPAQUE, st, inp, args)
        alts = self.files.get(self.norm(path, st))
        if alts is None and "/" not in path:
            alts = self.path_sources(path, penv, st)
        if alts is None and FD_PATH.match(self.norm(path, st)):
            alts = self.read_alts(path, st)
        if alts is None:
            st.status = None
            return [""]
        if len(alts) == 1:
            return self.run_script(alts[0], st, inp, args)
        return self.alts_run(st, [(lambda f, t=t: self.run_script(t, f, inp, args)) for t in alts])

    def path_sources(self, name, penv, st):
        if penv and "PATH" in penv:
            paths = [penv["PATH"]]
        else:
            paths = list(st.get("PATH") or ("",))
        found = []
        for pv in paths:
            for d in (pv or ".").split(":"):
                for t in self.files.get(self.norm((d or ".") + "/" + name, st)) or ():
                    if t not in found:
                        found.append(t)
        return found or None

    def b_exec(self, rest, revs, penv, st, inp, depth):
        if not rest:
            st.status = True
            return [""]
        a = list(rest)
        while a and a[0].startswith("-") and a[0] in ("-c", "-l"):
            a = a[1:]
        if a[:1] == ["-a"]:
            a = a[2:]
        if not a:
            return [""]
        try:
            outs = self.exec_cmd(a, revs[len(rest) - len(a):], penv, st, inp, depth + 1, None, 2)
        except (ExitShell, ReturnFn, LoopCtl):
            raise
        e = ExitShell(st.status)
        e.out = outs
        raise e

    def b_command(self, rest, revs, penv, st, inp, depth):
        a, k = list(rest), 0
        while a and a[0].startswith("-") and a[0] != "-":
            if a[0] in ("-v", "-V"):
                names = [x for x in a[1:] if not x.startswith("-")]
                st.status = None
                return ["".join("/usr/bin/%s\n" % n for n in names), ""]
            if a[0] == "--":
                a = a[1:]
                break
            a = a[1:]
            k += 1
        if not a:
            st.status = True
            return [""]
        return self.exec_cmd(a, revs[len(rest) - len(a):], penv, st, inp, depth + 1, None, 2)

    def b_builtin(self, rest, revs, penv, st, inp, depth):
        if not rest:
            return [""]
        name = rest[0]
        b = BUILTINS.get(name)
        if b is None:
            st.status = False
            return [""]
        return getattr(self, b)(rest[1:], revs[1:], penv, st, inp, depth)

    def b_hash(self, rest, revs, penv, st, inp, depth):
        if rest[:1] == ["-r"]:
            st.hashed.clear()
            st.hextra.clear()
        elif rest[:1] == ["-p"] and len(rest) >= 3 and rest[1]:
            st.hashed[rest[2]] = rest[1]
            st.hextra.pop(rest[2], None)
        st.status = True
        return [""]

    def b_type(self, rest, revs, penv, st, inp, depth):
        st.status = None
        if any(a in ("-P", "-p") for a in rest):
            return self.b_which([a for a in rest if not a.startswith("-")], revs, penv, st, inp, depth)
        return [OPAQUE]

    def b_which(self, rest, revs, penv, st, inp, depth):
        st.status = None
        return ["".join("/usr/bin/%s\n" % n for n in rest if not n.startswith("-")), ""]

    def b_alias(self, rest, revs, penv, st, inp, depth):
        for a in rest:
            name, eq, val = a.partition("=")
            if eq and not name.startswith("-"):
                st.aliases[name] = val
                st.aextra.pop(name, None)
        st.status = True
        return [""]

    def b_unalias(self, rest, revs, penv, st, inp, depth):
        if "-a" in rest:
            st.aliases.clear()
            st.aextra.clear()
        for a in rest:
            st.aliases.pop(a, None)
            st.aextra.pop(a, None)
        st.status = True
        return [""]

    def b_trap(self, rest, revs, penv, st, inp, depth):
        a = [x for x in rest if x not in ("-p", "-l", "--")]
        if len(a) >= 2:
            if a[0] == "-":
                for s in a[1:]:
                    st.traps.pop(s.upper(), None)
            elif a[0]:
                for s in a[1:]:
                    st.traps[s.upper()] = (a[0],)
        st.status = True
        return [""]

    def xtrace(self, st):
        if "xtrace" not in st.opts or "PS4" in self.firing:
            return
        saved = st.status
        self.firing.add("PS4")
        try:
            for text in st.get("PS4") or ("+ ",):
                if "$" in text or "`" in text:
                    self.dq_text(text, st)
        except ParseError:
            self.incomplete = True
        finally:
            self.firing.discard("PS4")
            st.status = saved

    def fire_trap(self, st, sig, cmd=None):
        texts = st.traps.get(sig)
        if not texts or sig in self.firing:
            return
        if cmd is not None:
            st.v["BASH_COMMAND"] = (cmd,)
        saved = st.status
        self.firing.add(sig)
        try:
            for text in texts:
                try:
                    self.run_script(text, st, None)
                except (ExitShell, ReturnFn, LoopCtl):
                    pass
        finally:
            self.firing.discard(sig)
            st.status = saved

    def run_traps(self, st):
        traps, st.traps = st.traps, {}
        for sig, texts in traps.items():
            for text in texts:
                f = st.fork()
                try:
                    self.run_script(text, f, None)
                except (ExitShell, ReturnFn, LoopCtl):
                    pass

    def plain_inner(self, rest, revs, k, penv, st, inp, depth):
        if k >= len(rest):
            st.status = True
            return [""]
        return self.exec_cmd(rest[k:], revs[k:], penv, st, inp, depth + 1, None, 2)

    def w_plain(self, rest, revs, penv, st, inp, depth):
        return self.plain_inner(rest, revs, 0, penv, st, inp, depth)

    def skip_flags(self, rest, with_arg):
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--":
                return i + 1
            if not a.startswith("-") or a == "-":
                return i
            if a in with_arg or (a[:2] in with_arg and len(a) == 2):
                i += 2
            else:
                i += 1
        return i

    def w_nice(self, rest, revs, penv, st, inp, depth):
        i = 0
        while i < len(rest) and rest[i].startswith("-") and rest[i] != "--":
            i += 2 if rest[i] == "-n" else 1
        if i < len(rest) and rest[i] == "--":
            i += 1
        return self.plain_inner(rest, revs, i, penv, st, inp, depth)

    def w_time(self, rest, revs, penv, st, inp, depth):
        return self.plain_inner(rest, revs, self.skip_flags(rest, ("-o", "-f")), penv, st, inp, depth)

    def w_setsid(self, rest, revs, penv, st, inp, depth):
        return self.plain_inner(rest, revs, self.skip_flags(rest, ()), penv, st, inp, depth)

    def w_stdbuf(self, rest, revs, penv, st, inp, depth):
        return self.plain_inner(rest, revs, self.skip_flags(rest, ("-i", "-o", "-e")), penv, st, inp, depth)

    def w_ionice(self, rest, revs, penv, st, inp, depth):
        return self.plain_inner(rest, revs, self.skip_flags(rest, ("-c", "-n", "-p", "-P", "-u")), penv, st, inp, depth)

    def w_caffeinate(self, rest, revs, penv, st, inp, depth):
        return self.plain_inner(rest, revs, self.skip_flags(rest, ("-t", "-w")), penv, st, inp, depth)

    def w_arch(self, rest, revs, penv, st, inp, depth):
        return self.plain_inner(rest, revs, self.skip_flags(rest, ("-e",)), penv, st, inp, depth)

    def w_timeout(self, rest, revs, penv, st, inp, depth):
        i = self.skip_flags(rest, ("-s", "-k", "--signal", "--kill-after"))
        return self.plain_inner(rest, revs, i + 1, penv, st, inp, depth)

    def w_lockf(self, rest, revs, penv, st, inp, depth):
        i = self.skip_flags(rest, ("-t",))
        return self.plain_inner(rest, revs, i + 1, penv, st, inp, depth)

    def w_script(self, rest, revs, penv, st, inp, depth):
        i, cmd = 0, None
        while i < len(rest) and rest[i].startswith("-") and rest[i] != "--":
            if rest[i] == "-c" and i + 1 < len(rest):
                cmd = rest[i + 1]
                i += 2
                continue
            i += 2 if rest[i] in ("-t", "-T", "-I", "-O", "-B", "-E", "-m", "-o", "-s") else 1
        if cmd is not None:
            return self.shell_cmd("sh", ["-c", cmd], penv, st, inp, depth)
        return self.plain_inner(rest, revs, i + 1, penv, st, inp, depth)

    def w_env(self, rest, revs, penv, st, inp, depth):
        pe = dict(penv or {})
        a = list(rest)
        i = 0
        cwd = None
        while i < len(a):
            x = a[i]
            if x == "--":
                i += 1
                break
            if x in ("-i", "-", "--ignore-environment"):
                pe = {None: True}
            elif x in ("-u", "--unset") and i + 1 < len(a):
                pe[a[i + 1]] = None
                i += 1
            elif x.startswith("--unset="):
                pe[x[8:]] = None
            elif x in ("-C", "--chdir") and i + 1 < len(a):
                cwd = a[i + 1]
                i += 1
            elif x.startswith("--chdir="):
                cwd = x[8:]
            elif x in ("-S", "--split-string") and i + 1 < len(a):
                env = self.make_env(st, pe)
                text = ENV_S_VAR.sub(lambda m: env.get(m.group(1), ""), a[i + 1])
                try:
                    a[i + 1:i + 2] = shlex.split(text)
                except ValueError:
                    a[i + 1:i + 2] = text.split()
            elif x.startswith("--split-string=") or (x.startswith("-S") and len(x) > 2):
                text = x.split("=", 1)[1] if x.startswith("--") else x[2:]
                try:
                    a[i:i + 1] = ["-S", text]
                    continue
                except ValueError:
                    pass
            elif x in ("-P",) and i + 1 < len(a):
                i += 1
            elif x.startswith("-") and len(x) > 1 and "=" not in x:
                if "i" in x[1:]:
                    pe = {None: True}
            elif "=" in x and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", x):
                k, _, v = x.partition("=")
                pe[k] = v
            else:
                break
            i += 1
        if i >= len(a):
            env = self.make_env(st, pe)
            st.status = True
            return ["".join("%s=%s\n" % kv for kv in env.items())]
        if cwd is not None:
            f = st.fork()
            f.cwd = self.norm(cwd, st)
            try:
                return self.exec_cmd(a[i:], [False] * (len(a) - i), pe, f, inp, depth + 1, None, 2)
            finally:
                st.status = f.status
        evs = [False] * (len(a) - i)
        return self.exec_cmd(a[i:], evs, pe, st, inp, depth + 1, None, 2)

    def w_sudo(self, rest, revs, penv, st, inp, depth):
        name = "sudo"
        env = self.make_env(st, penv)
        self.rules.check(Call("sudo", list(rest), env, st.cwd, "", list(revs)))
        i, shell = 0, False
        while i < len(rest):
            a = rest[i]
            if a == "--":
                i += 1
                break
            if a in ("-s", "-i", "--shell", "--login"):
                shell = True
                i += 1
                continue
            if a in SUDO_ARG:
                i += 2
                continue
            if a.startswith("-") and len(a) > 1:
                if a[1] == "-" or not any(c in a[1:] for c in "ugpCDRTUrtca" if a[1:].endswith(c)):
                    i += 1
                    continue
                i += 2 if a[-1] in "ugpCDRTUrtca" else 1
                continue
            if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", a):
                i += 1
                continue
            break
        if i >= len(rest):
            st.status = True
            return [""]
        if shell:
            return self.shell_cmd("sh", ["-c", " ".join(rest[i:])], penv, st, inp, depth)
        return self.exec_cmd(rest[i:], list(revs[i:]), penv, st, inp, depth + 1, None, 2)

    def w_su(self, rest, revs, penv, st, inp, depth):
        for k, a in enumerate(rest):
            if a == "-c" and k + 1 < len(rest):
                return self.shell_cmd("sh", ["-c", rest[k + 1]], penv, st, inp, depth)
            if re.fullmatch(r"-[a-z]*c", a) and k + 1 < len(rest):
                return self.shell_cmd("sh", ["-c", rest[k + 1]], penv, st, inp, depth)
        st.status = None
        return [""]

    def w_xargs(self, rest, revs, penv, st, inp, depth):
        i = 0
        nul, delim, repl, per, lines_mode, afile = False, None, None, None, None, None
        while i < len(rest):
            a = rest[i]
            if a == "--":
                i += 1
                break
            if not a.startswith("-") or a == "-":
                break
            key, eq, val = a.partition("=")
            if a == "-0" or a == "--null":
                nul = True
            elif a in ("-I", "-J", "-i") or key in ("--replace",):
                if a == "-i" or key == "--replace":
                    repl = val or "{}"
                elif i + 1 < len(rest):
                    repl = rest[i + 1]
                    i += 1
            elif a[:2] in ("-I", "-J") and len(a) > 2:
                repl = a[2:]
            elif a in ("-n", "--max-args", "-L", "--max-lines", "-s", "-P", "-E", "-e", "-d", "-a", "-R", "-S"):
                if i + 1 < len(rest):
                    v = rest[i + 1]
                    i += 1
                    if a in ("-n", "--max-args"):
                        per = self.to_n(v)
                    elif a in ("-L", "--max-lines"):
                        lines_mode = self.to_n(v)
                    elif a == "-d":
                        delim = v
                    elif a == "-a":
                        afile = v
            elif key in ("--max-args",):
                per = self.to_n(val)
            elif key in ("--delimiter",):
                delim = val
            elif re.fullmatch(r"-[nLsPEdaRS].+", a):
                if a[1] == "n":
                    per = self.to_n(a[2:])
                elif a[1] == "L":
                    lines_mode = self.to_n(a[2:])
                elif a[1] == "d":
                    delim = a[2:]
            i += 1
        cmd = list(rest[i:]) or ["echo"]
        if afile is not None:
            alts = self.read_alts(afile, st)
            text = alts[0] if alts else ""
        elif inp is not None:
            text = inp.rest()
        else:
            text = ""
        st.status = None
        if not text.strip(" \t\n\0") and OPAQUE not in text:
            return [""]
        groups = None
        if OPAQUE in text:
            items = [OPAQUE]
        elif nul:
            items = [x for x in text.split("\0") if x != ""]
        elif delim is not None:
            d = delim.encode().decode("unicode_escape") if delim.startswith("\\") else delim
            items = [x for x in text.split(d) if x != ""]
        elif repl is not None:
            items = [" ".join(self.xargs_words(x)) for x in text.split("\n") if x.strip()]
        elif lines_mode is not None:
            rows = [self.xargs_words(x) for x in text.split("\n") if x.strip()]
            step = lines_mode or 1
            groups = [[w for r in rows[k:k + step] for w in r] for k in range(0, len(rows), step)]
            items = [w for g in groups for w in g]
        else:
            try:
                items = shlex.split(text)
            except ValueError:
                items = text.split()
        batches = []
        if repl is not None:
            for it in items:
                batches.append([c.replace(repl, it) for c in cmd])
        else:
            size = per or 0
            if groups is not None:
                chunks = groups
            elif size and len(items) > size:
                chunks = [items[k:k + size] for k in range(0, len(items), size)]
            else:
                chunks = [items]
            for ch in chunks[:2000]:
                batches.append(cmd + ch)
        flags = [any(OPAQUE in w or self.norm(w, st) in self.files or self.norm(w, st) in self.dirs for w in b[len(cmd):] or b) for b in batches]
        picked = [b for b, f in zip(batches, flags) if f][:200] + [b for b, f in zip(batches, flags) if not f][:16]
        outs = [""]
        for b in picked:
            outs = cat(outs, self.exec_cmd(b, [False] * len(b), penv, st, None, depth + 1, None, 2))
        return outs

    @staticmethod
    def xargs_words(line):
        try:
            return shlex.split(line)
        except ValueError:
            return line.split()

    @staticmethod
    def to_n(v):
        try:
            return max(0, int(v))
        except ValueError:
            return 0

    def w_find(self, rest, revs, penv, st, inp, depth):
        i = 0
        starts, sev = [], []
        while i < len(rest) and rest[i] in ("-H", "-L", "-P", "-E", "-X", "-x", "-d", "-s"):
            i += 1
        while i < len(rest) and (not rest[i].startswith("-") or rest[i] == "-") and rest[i] not in ("(", "!", ")"):
            starts.append(rest[i])
            sev.append(bool(revs[i]) if i < len(revs) else False)
            i += 1
        starts = starts or ["."]
        sev = sev or [False]
        import shellfind
        tree, opts = shellfind.parse(rest[i:])
        state = {"outs": [""], "left": shellfind.MAX_ENTRIES, "kept": 4 * shellfind.MAX_ENTRIES, "cut": False, "execs": 0, "pruned": set(), "plus": {}, "dels": []}

        def run(inv, evs):
            state["outs"] = cat(state["outs"], self.exec_cmd(inv, evs, penv, st, None, depth + 1, None, 2))

        def act(node, ent):
            kind = node[0]
            if kind == "print":
                state["outs"] = cat(state["outs"], [ent[0] + node[1]])
            elif kind == "prune":
                state["pruned"].add(ent[1])
            elif kind == "delete":
                state["dels"].append((ent[0], ent[5]))
            elif kind == "exec" and node[1]:
                if node[2]:
                    state["plus"].setdefault(id(node), (node, []))[1].append((ent[0], ent[5]))
                elif state["execs"] < 60:
                    state["execs"] += 1
                    run([c.replace("{}", ent[0]) for c in node[1]], [ent[5] and "{}" in c for c in node[1]])
            return True

        def walk(disp, a, is_dir, level, ev):
            if level > 24:
                state["cut"] = True
                return
            known = a in self.files or a in self.dirs
            if state["left" if not known else "kept"] <= 0:
                state["cut"] = True
                return
            state["left" if not known else "kept"] -= 1
            if level >= opts.mindepth:
                shellfind.evaluate(tree, (disp, a, is_dir, level, False, ev), act)
            if is_dir and level < opts.maxdepth and a not in state["pruned"]:
                for name in self.listdir(a):
                    c = posixpath.join(a, name)
                    walk(posixpath.join(disp, name), c, c in self.dirs or os.path.isdir(c), level + 1, ev)

        for s, ev in zip(starts, sev):
            a = self.norm(s, st)
            known = self.exists(a)
            walk(s, a, (a in self.dirs or os.path.isdir(a)) if known else None, 0, ev)
        for node, names in state["plus"].values():
            inv, evs = [], []
            for c in node[1]:
                if c == "{}":
                    inv.extend(n for n, _ in names)
                    evs.extend(e for _, e in names)
                else:
                    inv.append(c)
                    evs.append(False)
            run(inv, evs)
        if state["cut"]:
            for node in shellfind.execs(tree):
                for s in starts:
                    tail = s.rstrip("/") + "/"
                    run([c.replace("{}", tail) for c in node[1]], ["{}" in c for c in node[1]])
        if state["dels"]:
            self.rules.check(Call("rm", ["-rf"] + [d for d, _ in state["dels"]], self.make_env(st, penv), st.cwd, "", [False] + [e for _, e in state["dels"]]))
        st.status = None
        return cat(state["outs"], [OPAQUE]) if state["cut"] else state["outs"]

    def awk_exec(self, args, st, stdin=None, penv=None):
        sep, script, files, assigns = shellawk.parse_args(args, lambda f: (self.read_alts(f, st) or [None])[0] or "")
        if script is None or OPAQUE in script:
            return
        alts = [[stdin or ""] if f == "-" else self.read_alts(f, st) for f in files]
        unknown = any(a is None for a in alts)
        variants = [stdin or ""]
        if files:
            variants = [""]
            if not unknown:
                for a in alts:
                    variants = [v + (x or "") for v in variants for x in a][:8]
                unknown = any(len(a) > 1 for a in alts) and len(variants) >= 8
        ran = False
        for data in variants:
            mini = shellawk.run(script, sep, assigns, data, self.make_env(st, penv))
            if mini is None:
                continue
            ran = True
            for dest, text, app in mini[3]:
                if OPAQUE not in dest and dest:
                    self.write_file(dest, text, app, st)
            for cmd, text in mini[1]:
                self.awk_sh(cmd, Inp(text), st)
            for cmd in mini[2]:
                self.awk_sh(cmd, None, st)
        if ran and not unknown:
            return
        for dest in re.findall(r">>?\s*\"([^\"\n]+)\"", script):
            self.write_file(dest, OPAQUE, False, st)
        for text in awk_commands(script):
            bare = text.replace(OPAQUE, "").strip()
            if not bare:
                self.rules.hit("dynamic", "ask", "awk runs a command the guard cannot resolve")
                continue
            self.awk_sh(text, None, st)

    def awk_sh(self, text, inp, st):
        if OPAQUE in text and not text.replace(OPAQUE, "").strip():
            self.rules.hit("dynamic", "ask", "awk runs a command the guard cannot resolve")
            return
        c = self.child_state(st, None)
        try:
            self.run_script(text, c, inp)
        except (ExitShell, ReturnFn, LoopCtl):
            pass

    def shell_cmd(self, name, rest, penv, st, inp, depth, invoked=None):
        i, cflag, sflag, interactive, login, noexec = 0, False, False, False, False, False
        rc = {"file": None, "norc": False, "noprofile": False}
        while i < len(rest):
            a = rest[i]
            if a in ("--", "-"):
                i += 1
                break
            if a in ("--rcfile", "--init-file"):
                rc["file"] = rest[i + 1] if i + 1 < len(rest) else None
                i += 2
                continue
            if a in ("-o", "+o", "-O", "+O"):
                i += 2
                continue
            if a == "-n":
                noexec = True
                i += 1
                continue
            if a.startswith("--"):
                login = login or a == "--login"
                rc["norc"] = rc["norc"] or a in ("--norc", "--no-rcs")
                rc["noprofile"] = rc["noprofile"] or a in ("--noprofile", "--no-rcs")
                i += 1
                continue
            if a[:1] in "-+" and len(a) > 1:
                if a[0] == "-":
                    rc["x"] = rc.get("x") or "x" in a[1:]
                    cflag = cflag or "c" in a[1:]
                    sflag = sflag or "s" in a[1:]
                    interactive = interactive or "i" in a[1:]
                    login = login or "l" in a[1:]
                    if name in ("zsh", "csh", "tcsh") and "f" in a[1:] or name == "fish" and "N" in a[1:]:
                        rc["norc"] = rc["noprofile"] = True
                i += 1
                continue
            break
        if noexec:
            st.status = True
            return [""]
        text, args, arg0 = None, [], invoked or name
        if cflag:
            if i < len(rest):
                text = rest[i]
                args = rest[i + 2:]
                arg0 = rest[i + 1] if i + 1 < len(rest) else invoked or name
            else:
                text = ""
        elif i < len(rest) and not sflag and rest[i] not in STDIN_PATHS:
            alts = self.files.get(self.norm(rest[i], st))
            if alts is None and FD_PATH.match(self.norm(rest[i], st)):
                alts = self.read_alts(rest[i], st)
            if alts is None:
                self.run_child("", st, penv, inp, rest[i + 1:], interactive, login, rest[i], name, rc)
                st.status = None
                return [""]
            args = rest[i + 1:]
            arg0 = rest[i]
            if len(alts) == 1:
                text = alts[0]
            else:
                return self.alts_run(st, [(lambda f, t=t: self.run_child(t, f, penv, inp, args, interactive, login, arg0, name, rc)) for t in alts])
        else:
            if not sflag and i < len(rest):
                arg0 = rest[i]
                i += 1
            args = rest[i:]
            text = inp.rest() if inp is not None else ""
            if inp is None:
                st.status = None
                return [""]
        return self.run_child(text, st, penv, inp, args, interactive, login, arg0, name, rc)

    def rc_paths(self, name, env, interactive, login, rc):
        home = env["HOME"][0] if env.get("HOME") and env["HOME"][0] else self.home
        pre = []
        if name == "zsh":
            zd = env["ZDOTDIR"][0] if env.get("ZDOTDIR") and env["ZDOTDIR"][0] else home
            if not rc["norc"]:
                pre.append(zd + "/.zshenv")
                if login:
                    pre.append(zd + "/.zprofile")
                if interactive:
                    pre.append(zd + "/.zshrc")
                if login:
                    pre.append(zd + "/.zlogin")
        elif name in ("csh", "tcsh"):
            if not rc["norc"]:
                pre.extend((home + "/.tcshrc", home + "/.cshrc"))
                if login:
                    pre.append(home + "/.login")
        elif name == "fish":
            if not rc["norc"]:
                pre.append(home + "/.config/fish/config.fish")
        elif name in ("bash", "rbash"):
            if not interactive and env.get("BASH_ENV") and env["BASH_ENV"][0]:
                pre.append(env["BASH_ENV"][0])
            if login and not rc["noprofile"]:
                pre.extend(home + "/" + n for n in (".bash_profile", ".bash_login", ".profile"))
            if interactive and not rc["norc"]:
                pre.append(rc["file"] or home + "/.bashrc")
        else:
            if login:
                pre.append(home + "/.profile")
            if interactive and env.get("ENV") and env["ENV"][0]:
                pre.append(env["ENV"][0])
        return pre

    def run_child(self, text, st, penv, inp, args, interactive, login, arg0="bash", name="bash", rc=None):
        c = self.child_state(st, penv)
        c.pos = list(args)
        c.arg0 = arg0
        c.dialect = name
        if (rc or {}).get("x") or "xtrace" in (c.v.get("SHELLOPTS") or ("",))[0].split(":"):
            c.opts.add("xtrace")
        outs = [""]
        pre = self.rc_paths(name, c.v, interactive, login, rc or {"file": None, "norc": False, "noprofile": False})
        try:
            for path in pre:
                alts = self.files.get(self.norm(path, c))
                if alts:
                    outs = cat(outs, self.run_script(alts[0], c, None))
            outs = cat(outs, self.run_script(text, c, inp))
        except (ExitShell, ReturnFn, LoopCtl) as e:
            outs = cat(outs, getattr(e, "out", [""]))
        try:
            self.run_traps(c)
        except (ExitShell, ReturnFn, LoopCtl):
            pass
        st.status = c.status
        return outs
