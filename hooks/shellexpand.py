import os
import posixpath
import re

OPAQUE = "\ue000"
MAXALT = 48
MAXCWD = 8
MAXFIELDS = 2000
DEFAULT_IFS = " \t\n"


class ArithUnknown(ValueError):
    pass


class ExpandError(Exception):
    pass


class Abort(Exception):
    pass


class Budget(Exception):
    pass


class ExitShell(Exception):
    def __init__(self, status=None):
        Exception.__init__(self)
        self.status = status


class ReturnFn(Exception):
    pass


class LoopCtl(Exception):
    def __init__(self, kind, n=1):
        Exception.__init__(self)
        self.kind, self.n = kind, n


class Inp:
    __slots__ = ("text", "pos")

    def __init__(self, text):
        self.text, self.pos = text, 0

    def line(self, delim="\n"):
        if self.pos >= len(self.text):
            return None
        j = self.text.find(delim, self.pos)
        if j < 0:
            out, self.pos = self.text[self.pos:], len(self.text)
        else:
            out, self.pos = self.text[self.pos:j], j + 1
        return out

    def rest(self):
        out = self.text[self.pos:]
        self.pos = len(self.text)
        return out


class St:
    def __init__(self, home, cwd):
        self.v = {"HOME": (home,), "PWD": (cwd,)}
        self.arr = {}
        self.assoc = set()
        self.exp = {"HOME", "PWD"}
        self.ro = set()
        self.roany = set()
        self.retok = 0
        self.fstack = []
        self.hashed = {}
        self.funcs = {}
        self.fsrc = {}
        self.aliases = {}
        self.fextra = {}
        self.aextra = {}
        self.hextra = {}
        self.cwd = cwd
        self.oldpwd = cwd
        self.cwdx = ()
        self.cwdov = False
        self.pos = []
        self.arg0 = "bash"
        self.dialect = "bash"
        self.files = {}
        self.dirs = set()
        self.status = True
        self.opts = set()
        self.procs = {}
        self.traps = {}
        self.frames = []
        self.fds = {}
        self.ifds = {}
        self.pvbuf = ("",)

    def fork(self):
        n = St.__new__(St)
        n.v = dict(self.v)
        n.arr = {k: dict(v) for k, v in self.arr.items()}
        n.assoc = set(self.assoc)
        n.exp = set(self.exp)
        n.ro = set(self.ro)
        n.roany = set(self.roany)
        n.retok = self.retok
        n.fstack = list(self.fstack)
        n.hashed = dict(self.hashed)
        n.funcs = dict(self.funcs)
        n.fsrc = dict(self.fsrc)
        n.aliases = dict(self.aliases)
        n.fextra = dict(self.fextra)
        n.aextra = dict(self.aextra)
        n.hextra = dict(self.hextra)
        n.cwd, n.oldpwd = self.cwd, self.oldpwd
        n.cwdx, n.cwdov = self.cwdx, self.cwdov
        n.pos = list(self.pos)
        n.arg0 = self.arg0
        n.dialect = self.dialect
        n.files = dict(self.files)
        n.dirs = set(self.dirs)
        n.status = self.status
        n.opts = set(self.opts)
        n.procs = dict(self.procs)
        n.traps = dict(self.traps)
        n.frames = list(self.frames)
        n.fds = dict(self.fds)
        n.ifds = dict(self.ifds)
        n.pvbuf = self.pvbuf
        return n

    def merge(self, forks):
        names = set(self.v)
        for f in forks:
            names.update(f.v)
        for name in names:
            alts = []
            for s in [self] + forks:
                for a in s.v.get(name, ("",)):
                    if a not in alts:
                        alts.append(a)
            if len(alts) == 1 and all(name in s.v for s in [self] + forks):
                self.v[name] = (alts[0],)
            else:
                self.v[name] = tuple(alts[:MAXALT])
        for f in forks:
            for k, v in f.arr.items():
                cur = self.arr.setdefault(k, dict(v))
                for i, x in v.items():
                    c = cur.get(i, x)
                    if c == x:
                        cur[i] = x
                        continue
                    alts = list(c) if isinstance(c, tuple) else [c]
                    alts += [y for y in (x if isinstance(x, tuple) else (x,)) if y not in alts]
                    cur[i] = tuple(alts[:MAXALT])
            self.assoc |= f.assoc
            self.exp |= f.exp
            self.merge_hashed(f)
            self.merge_defs(self.aliases, self.aextra, f.aliases, f.aextra)
            self.merge_defs(self.funcs, self.fextra, f.funcs, f.fextra, self.fsrc, f.fsrc)
            self.files.update(f.files)
            self.dirs |= f.dirs
            self.procs.update(f.procs)
            for k, v in f.traps.items():
                cur = self.traps.get(k, ())
                self.traps[k] = cur + tuple(t for t in v if t not in cur)
            self.opts |= f.opts
            for k, v in f.ifds.items():
                cur = self.ifds.get(k)
                self.ifds[k] = v if cur is None else cur + [t for t in v if t not in cur]
        pairs = [(self.cwd, self.oldpwd, tuple(self.pos))] + list(self.cwdx)
        for f in forks:
            pairs += [(f.cwd, f.oldpwd, tuple(f.pos))] + list(f.cwdx)
        pairs = list(dict.fromkeys(pairs))
        self.cwd, self.oldpwd, pos = pairs[0]
        self.pos = list(pos)
        self.cwdx = tuple(pairs[1:MAXCWD])
        self.cwdov = self.cwdov or len(pairs) > MAXCWD or any(f.cwdov for f in forks)
        self.pvbuf = tuple(dict.fromkeys(a for p in [self] + forks for a in p.pvbuf))[:MAXALT]
        parts = [self] + forks
        self.roany = set().union(*(p.roany | p.ro for p in parts))
        self.ro = set.intersection(*(p.ro for p in parts))
        statuses = {s.status for s in [self] + forks}
        self.status = statuses.pop() if len(statuses) == 1 else None

    def merge_hashed(self, f):
        for name in set(self.hashed) | set(f.hashed):
            alts = [self.hashed.get(name, name)] + list(self.hextra.get(name, ()))
            alts += [f.hashed.get(name, name)] + list(f.hextra.get(name, ()))
            alts = sorted(dict.fromkeys(alts), key=lambda t: t == name)
            if alts == [name]:
                self.hashed.pop(name, None)
                self.hextra.pop(name, None)
                continue
            self.hashed[name] = alts[0]
            if len(alts) > 1:
                self.hextra[name] = tuple(alts[1:])
            else:
                self.hextra.pop(name, None)

    @staticmethod
    def merge_defs(cur, extra, other, other_extra, cur_src=None, other_src=None):
        for name, val in other.items():
            if name not in cur:
                cur[name] = val
                if cur_src is not None and name in other_src:
                    cur_src[name] = other_src[name]
            elif cur[name] != val:
                lst = list(extra.get(name, ()))
                if val not in lst:
                    lst.append(val)
                extra[name] = tuple(lst)
        for name, vals in other_extra.items():
            lst = list(extra.get(name, ()))
            lst.extend(v for v in vals if v not in lst and v != cur.get(name))
            if lst:
                extra[name] = tuple(lst)

    def get(self, name):
        if name in self.v:
            return self.v[name]
        a = self.arr.get(name)
        if a is not None and "0" in a:
            return a["0"] if isinstance(a["0"], tuple) else (a["0"],)
        return None

    def restore_pos(self, saved):
        self.pos = saved
        if self.cwdx:
            alts = dict.fromkeys((c, o, tuple(saved)) for c, o, _ in self.cwdx)
            primary = (self.cwd, self.oldpwd, tuple(saved))
            self.cwdx = tuple(a for a in alts if a != primary)

    def setv(self, name, alts):
        if name in self.ro:
            return
        if name in self.roany:
            alts = list(self.v.get(name, ())) + [a for a in alts if a not in self.v.get(name, ())]
        if len(alts) > MAXALT:
            alts = alts[:MAXALT]
        self.v[name] = tuple(alts)


def glob_to_re(pat, anchored=True, nocase=False):
    out = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            out.append(".*")
        elif c == "?":
            out.append(".")
        elif c == "[":
            j = i + 1
            if j < n and pat[j] in "!^":
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
            else:
                body = pat[i + 1:j]
                neg = body[:1] in ("!", "^")
                if neg:
                    body = body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[" + ("^" if neg else "") + body + "]")
                i = j
        elif c == "\\" and i + 1 < n:
            i += 1
            out.append(re.escape(pat[i]))
        else:
            out.append(re.escape(c))
        i += 1
    body = "".join(out)
    flags = "(?si)" if nocase else "(?s)"
    return re.compile(flags + "^" + body + "$" if anchored else flags + body)


def glob_match(pat, text, nocase=False):
    try:
        return glob_to_re(pat, nocase=nocase).match(text) is not None
    except re.error:
        return pat == text


def has_glob(s):
    return "*" in s or "?" in s or "[" in s


def norm_path(cwd, p):
    if not p.startswith("/"):
        p = cwd + "/" + p
    if p.startswith("//") and not p.startswith("///"):
        return "/" if posixpath.normpath(p[1:]) == "/" else posixpath.normpath(p)
    return posixpath.normpath(p)


class Arith:
    TOK = re.compile(r"\s*(?:(0[xX][0-9a-fA-F]+|[0-9]+#[0-9a-zA-Z]+|[0-9]+)|([A-Za-z_][A-Za-z0-9_]*)|(\*\*|<<=|>>=|\+\+|--|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^]=|[-+*/%<>=!~?:&|^(),]))")

    def __init__(self, text, st, getter, setter):
        self.toks = []
        i, n = 0, len(text.strip())
        text = text.strip()
        while i < n:
            m = self.TOK.match(text, i)
            if not m:
                raise (ArithUnknown if text[i:].lstrip()[:1] in ("[", "]", '"', "'", "\\", "") else ValueError)("arith")
            if m.group(1) is not None:
                self.toks.append(("n", self.num(m.group(1))))
            elif m.group(2) is not None:
                self.toks.append(("v", m.group(2)))
            else:
                self.toks.append(("o", m.group(3)))
            i = m.end()
        self.i = 0
        self.get, self.set = getter, setter

    @staticmethod
    def num(s):
        if "#" in s:
            b, _, d = s.partition("#")
            return int(d, int(b))
        if s[:2] in ("0x", "0X"):
            return int(s, 16)
        if len(s) > 1 and s[0] == "0":
            return int(s, 8)
        return int(s)

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else ("e", None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def run(self):
        if not self.toks:
            return 0
        v = self.comma()
        if self.i != len(self.toks):
            raise ValueError("arith")
        return v

    def comma(self):
        v = self.assign()
        while self.peek() == ("o", ","):
            self.take()
            v = self.assign()
        return v

    def assign(self):
        t = self.peek()
        if t[0] == "v" and self.i + 1 < len(self.toks) and self.toks[self.i + 1][0] == "o" and self.toks[self.i + 1][1] in (
                "=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="):
            self.take()
            op = self.take()[1]
            rhs = self.assign()
            if op != "=":
                rhs = self.binop(op[:-1], self.get(t[1]), rhs)
            self.set(t[1], rhs)
            return rhs
        return self.ternary()

    def ternary(self):
        c = self.binary(0)
        if self.peek() == ("o", "?"):
            self.take()
            a = self.assign()
            if self.take() != ("o", ":"):
                raise ValueError("arith")
            b = self.assign()
            return a if c else b
        return c

    LEVELS = (("||",), ("&&",), ("|",), ("^",), ("&",), ("==", "!="), ("<", "<=", ">", ">="), ("<<", ">>"), ("+", "-"),
              ("*", "/", "%"), ("**",))

    def binary(self, lvl):
        if lvl >= len(self.LEVELS):
            return self.unary()
        v = self.binary(lvl + 1)
        while True:
            t = self.peek()
            if t[0] == "o" and t[1] in self.LEVELS[lvl]:
                self.take()
                r = self.binary(lvl + 1) if t[1] != "**" else self.binary(lvl)
                v = self.binop(t[1], v, r)
            else:
                return v

    @staticmethod
    def binop(op, a, b):
        if op in ("/", "%") and b == 0:
            raise ValueError("div0")
        if op == "**" and (b < 0 or b > 64):
            raise ArithUnknown("pow")
        if op in ("<<", ">>") and (b < 0 or b > 64):
            raise ArithUnknown("shift")
        return {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b, "/": lambda: int(a / b) if abs(a) < 2 ** 52 else a // b,
                "%": lambda: a - b * int(a / b), "**": lambda: a ** b, "<<": lambda: a << b, ">>": lambda: a >> b,
                "&": lambda: a & b, "|": lambda: a | b, "^": lambda: a ^ b, "&&": lambda: int(bool(a) and bool(b)),
                "||": lambda: int(bool(a) or bool(b)), "==": lambda: int(a == b), "!=": lambda: int(a != b),
                "<": lambda: int(a < b), "<=": lambda: int(a <= b), ">": lambda: int(a > b), ">=": lambda: int(a >= b)}[op]()

    def unary(self):
        t = self.peek()
        if t[0] == "o" and t[1] in ("-", "+", "!", "~"):
            self.take()
            v = self.unary()
            return {"-": -v, "+": v, "!": int(not v), "~": ~v}[t[1]]
        if t[0] == "o" and t[1] in ("++", "--"):
            self.take()
            name = self.take()
            if name[0] != "v":
                raise ValueError("arith")
            v = self.get(name[1]) + (1 if t[1] == "++" else -1)
            self.set(name[1], v)
            return v
        return self.primary()

    def primary(self):
        t = self.take()
        if t[0] == "n":
            return t[1]
        if t[0] == "v":
            nxt = self.peek()
            if nxt[0] == "o" and nxt[1] in ("++", "--"):
                self.take()
                v = self.get(t[1])
                self.set(t[1], v + (1 if nxt[1] == "++" else -1))
                return v
            return self.get(t[1])
        if t == ("o", "("):
            v = self.comma()
            if self.take() != ("o", ")"):
                raise ValueError("arith")
            return v
        raise ValueError("arith")


def printf_format(fmt, args):
    out = bytearray()
    state = {"stop": False}

    def enc(s):
        return s.encode("utf-8", "surrogateescape")

    def escapes(s, in_b):
        buf = bytearray()
        i, n = 0, len(s)
        while i < n:
            c = s[i]
            if c != "\\" or i + 1 >= n:
                buf += enc(c)
                i += 1
                continue
            e = s[i + 1]
            simple = {"a": 7, "b": 8, "e": 27, "E": 27, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34, "'": 39,
                      "?": 63}
            if e in simple:
                buf.append(simple[e])
                i += 2
            elif e == "c" and in_b:
                state["stop"] = True
                return bytes(buf)
            elif e == "x":
                m = re.compile(r"[0-9a-fA-F]{1,2}").match(s, i + 2)
                if m:
                    buf.append(int(m.group(0), 16))
                    i = m.end()
                else:
                    buf += b"\\x"
                    i += 2
            elif e in "01234567" or (e == "0" and in_b):
                m = re.compile(r"[0-7]{1,3}").match(s, i + 1 if e != "0" or not in_b else i + 2)
                if in_b and e == "0":
                    m = re.compile(r"[0-7]{0,3}").match(s, i + 2)
                    buf.append(int(m.group(0) or "0", 8) & 255)
                    i = m.end()
                else:
                    buf.append(int(m.group(0), 8) & 255)
                    i = m.end()
            elif e in "uU":
                m = re.compile(r"[0-9a-fA-F]{1,%d}" % (4 if e == "u" else 8)).match(s, i + 2)
                if m:
                    try:
                        buf += chr(int(m.group(0), 16)).encode("utf-8")
                    except (ValueError, UnicodeEncodeError):
                        buf += b"?"
                    i = m.end()
                else:
                    buf += b"\\" + e.encode()
                    i += 2
            else:
                buf += b"\\" + enc(e)
                i += 2
        return bytes(buf)

    spec = re.compile(r"%([-+ #0]*)(\*|[0-9]+)?(?:\.(\*|[0-9]+)?)?([a-zA-Z%])|%\((.*?)\)T")
    queue = list(args)
    first = True
    while first or queue:
        first = False
        i, n = 0, len(fmt)
        consumed = False
        while i < n and not state["stop"]:
            c = fmt[i]
            if c == "%":
                m = spec.match(fmt, i)
                if not m:
                    out += b"%"
                    i += 1
                    continue
                i = m.end()
                if m.group(5) is not None:
                    if queue:
                        queue.pop(0)
                        consumed = True
                    continue
                flags, width, prec, conv = m.group(1) or "", m.group(2), m.group(3), m.group(4)
                if conv == "%":
                    out += b"%"
                    continue
                if width == "*":
                    width = queue.pop(0) if queue else "0"
                    consumed = True
                if prec == "*":
                    prec = queue.pop(0) if queue else "0"
                    consumed = True
                arg = queue.pop(0) if queue else ""
                consumed = consumed or arg != ""
                if conv in "sbq":
                    if conv == "b":
                        piece = escapes(arg, True)
                    elif conv == "q":
                        piece = enc("'" + arg.replace("'", "'\\''") + "'") if arg else b"''"
                    else:
                        piece = enc(arg)
                    if prec is not None and prec != "":
                        try:
                            piece = piece[:int(prec)]
                        except ValueError:
                            pass
                    out += pad(piece, width, flags)
                elif conv == "c":
                    out += pad(enc(arg[:1]), width, flags)
                elif conv in "diouxXeEfgGaA":
                    out += pad(enc(num_format(conv, flags, prec, arg)), width, flags, conv in "diouxX" and prec is None)
                else:
                    out += enc(m.group(0))
            elif c == "\\":
                j = i + 1
                if j < n and fmt[j] in "01234567xuU":
                    k = j + 1
                    while k < n and k - j < 9 and (fmt[k] in "0123456789abcdefABCDEF" if fmt[j] in "xuU" else fmt[k] in "01234567"):
                        k += 1
                    out += escapes(fmt[i:k], False)
                    i = k
                else:
                    out += escapes(fmt[i:i + 2], False)
                    i += 2
            else:
                out += enc(c)
                i += 1
        if state["stop"] or not consumed:
            break
    return bytes(out).decode("utf-8", "surrogateescape")


def pad(piece, width, flags, numeric=False):
    try:
        w = int(width) if width else 0
    except ValueError:
        w = 0
    w = min(w, 4096)
    if len(piece) >= w:
        return piece
    if numeric and "0" in flags and "-" not in flags:
        sign = piece[:1] if piece[:1] in (b"+", b"-", b" ") else b""
        return sign + b"0" * (w - len(piece)) + piece[len(sign):]
    fill = b" " * (w - len(piece))
    return piece + fill if "-" in flags else fill + piece


def to_int(arg):
    if arg == "":
        return 0
    if arg[0] in "'\"" and len(arg) > 1:
        return ord(arg[1])
    try:
        return Arith.num(arg.lstrip("+")) if not arg.startswith("-") else -Arith.num(arg[1:])
    except ValueError:
        return 0


def num_format(conv, flags, prec, arg):
    try:
        if conv in "di":
            return ("%" + flags + "d") % to_int(arg)
        if conv in "ouxX":
            v = to_int(arg) & 0xFFFFFFFFFFFFFFFF
            return ("%" + flags + conv) % v
        return ("%" + flags + (("." + prec) if prec else "") + conv) % float(arg or 0)
    except (ValueError, OverflowError, TypeError):
        return "0"


def echo_text(args):
    interp, newline, i = False, True, 0
    while i < len(args):
        a = args[i]
        if re.fullmatch(r"-[neE]+", a):
            if "n" in a:
                newline = False
            if "e" in a:
                interp = True
            if "E" in a:
                interp = False
            i += 1
        else:
            break
    text = " ".join(args[i:])
    if interp:
        text = printf_format(text.replace("%", "%%").replace("\\c", "\\c"), []) if "\\c" not in text else text.split("\\c")[0]
        if "\\c" in " ".join(args[i:]):
            newline = False
            text = printf_format(" ".join(args[i:]).split("\\c")[0].replace("%", "%%"), [])
    return text + ("\n" if newline else "")


def tr_set(spec):
    out = []
    classes = {"[:lower:]": "abcdefghijklmnopqrstuvwxyz", "[:upper:]": "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "[:digit:]": "0123456789",
               "[:alpha:]": "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ", "[:space:]": " \t\n\r\v\f",
               "[:alnum:]": "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "[:punct:]": "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~",
               "[:blank:]": " \t", "[:xdigit:]": "0123456789abcdefABCDEF"}
    i, n = 0, len(spec)
    chars = []
    while i < n:
        matched = False
        for k, v in classes.items():
            if spec.startswith(k, i):
                chars.extend((c, False) for c in v)
                i += len(k)
                matched = True
                break
        if matched:
            continue
        c = spec[i]
        if c == "\\" and i + 1 < n:
            e = spec[i + 1]
            if e in "01234567":
                m = re.compile(r"[0-7]{1,3}").match(spec, i + 1)
                chars.append((chr(int(m.group(0), 8)), True))
                i = m.end()
                continue
            chars.append(({"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}.get(e, e), True))
            i += 2
            continue
        chars.append((c, False))
        i += 1
    j = 0
    while j < len(chars):
        c, lit = chars[j]
        if j + 2 < len(chars) and chars[j + 1] == ("-", False):
            lo, hi = ord(c), ord(chars[j + 2][0])
            if hi >= lo and hi - lo < 1 << 16:
                out.extend(chr(x) for x in range(lo, hi + 1))
                j += 3
                continue
        out.append(c)
        j += 1
    return out
