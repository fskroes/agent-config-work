import math
import re

import lazyre
from shellexpand import OPAQUE

MAX_STEPS = 400000
MAX_OUT = 1 << 22
MAX_DEPTH = 48
PIPE_LIMIT = 64
KEYWORDS = frozenset(("BEGIN", "END", "function", "func", "if", "else", "while", "for", "do", "break", "continue", "next",
                      "nextfile", "exit", "return", "delete", "in", "getline", "print", "printf"))
BUILTINS = frozenset(("length", "substr", "index", "split", "sub", "gsub", "match", "sprintf", "sin", "cos", "atan2", "exp", "log",
                      "sqrt", "int", "tolower", "toupper", "system", "close", "fflush", "gensub", "strtonum", "and", "or",
                      "xor", "lshift", "rshift", "compl"))
ASSIGN_OPS = frozenset(("=", "+=", "-=", "*=", "/=", "%=", "^=", "**="))
STR_ESC = {"n": "\n", "t": "\t", "r": "\r", "f": "\f", "v": "\v", "a": "\a", "b": "\b", "\\": "\\", '"': '"', "/": "/"}
POSIX = {"alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "upper": "A-Z", "lower": "a-z", "space": " \\t\\n\\r\\f\\v",
         "blank": " \\t", "punct": "!-/:-@\\[-`{-~", "print": " -~", "graph": "!-~", "cntrl": "\\x00-\\x1f\\x7f",
         "xdigit": "0-9A-Fa-f"}
SKIP = lazyre.compile(r"(?:[ \t\r]+|\\\r?\n|#[^\n]*)*")
TOK = lazyre.compile(
    r"(?P<nl>\n)|(?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)|(?P<name>[A-Za-z_]\w*)"
    r"|(?P<op>\*\*=|\*\*|\+\+|--|&&|\|\||==|!=|<=|>=|\+=|-=|\*=|/=|%=|\^=|!~|>>|[-+*/%^!<>=?:,;(){}\[\]$~|])")
NUMLIKE = lazyre.compile(r"[ \t\n]*[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?[ \t\n]*\Z")
NUMPFX = lazyre.compile(r"[ \t\n]*[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
FMT = lazyre.compile(r"%([-+ #0]*)(\*|\d+)?(\.(?:\*|\d+)?)?([hlLqjzt]*)([a-zA-Z%])")


class Unsupported(Exception):
    pass


class NextRec(Exception):
    pass


class ExitProg(Exception):
    pass


class BreakLoop(Exception):
    pass


class ContLoop(Exception):
    pass


class ReturnFn(Exception):
    def __init__(self, value):
        Exception.__init__(self)
        self.value = value


class Strnum(str):
    pass


UNINIT = Strnum("")


def num(v):
    if isinstance(v, float):
        return v
    if v is UNINIT:
        return 0.0
    if OPAQUE in v:
        raise Unsupported
    m = NUMPFX.match(v)
    if not m:
        return 0.0
    try:
        return float(m.group(0))
    except ValueError:
        return 0.0


CONV = ["%.6g"]


def string(v):
    if isinstance(v, float):
        return fmt_num(v, CONV[0])
    return v


def fmt_num(v, spec):
    try:
        if v == int(v) and abs(v) < 1e30:
            return str(int(v))
    except (OverflowError, ValueError):
        return "nan" if v != v else ("inf" if v > 0 else "-inf")
    return spec % v


def is_num(v):
    if isinstance(v, float):
        return True
    return isinstance(v, Strnum) and (v is UNINIT or NUMLIKE.match(v) is not None)


def truth(v):
    if isinstance(v, float):
        return v != 0.0
    if isinstance(v, Strnum) and (v is UNINIT or NUMLIKE.match(v)):
        return num(v) != 0.0
    return v != ""


def compare(a, b):
    if is_num(a) and is_num(b):
        x, y = num(a), num(b)
    else:
        x, y = string(a), string(b)
    return (x > y) - (x < y)


def read_string(src, i):
    out, n = [], len(src)
    while i < n:
        c = src[i]
        if c == '"':
            return "".join(out), i + 1
        if c == "\n":
            raise Unsupported
        if c != "\\" or i + 1 >= n:
            out.append(c)
            i += 1
            continue
        e = src[i + 1]
        if e == "\n":
            i += 2
        elif e in "01234567":
            m = re.compile(r"[0-7]{1,3}").match(src, i + 1)
            out.append(chr(int(m.group(0), 8) & 0xFF))
            i = m.end()
        elif e == "x" and re.compile(r"[0-9a-fA-F]").match(src, i + 2):
            m = re.compile(r"[0-9a-fA-F]{1,2}").match(src, i + 2)
            out.append(chr(int(m.group(0), 16)))
            i = m.end()
        else:
            out.append(STR_ESC.get(e, e))
            i += 2
    raise Unsupported


def read_regex(src, i):
    start, n, inb = i, len(src), False
    while i < n:
        c = src[i]
        if c == "\n":
            raise Unsupported
        if c == "\\":
            i += 2
            continue
        if c == "[" and not inb:
            inb = True
            if src.startswith("^", i + 1):
                i += 1
            if src.startswith("]", i + 1):
                i += 1
        elif c == "]" and inb:
            inb = False
        elif c == "/" and not inb:
            return src[start:i], i + 1
        i += 1
    raise Unsupported


def lex(src):
    toks, i, n = [], 0, len(src)
    while True:
        i = SKIP.match(src, i).end()
        if i >= n:
            break
        c = src[i]
        if c == '"':
            val, i = read_string(src, i + 1)
            toks.append(("str", val))
            continue
        prev = toks[-1] if toks else None
        if c == "/" and not (prev and (prev[0] in ("num", "str", "name") or (prev[0] == "op" and prev[1] in (")", "]", "++", "--")))):
            text, i = read_regex(src, i + 1)
            toks.append(("ere", text))
            continue
        m = TOK.match(src, i)
        if not m:
            raise Unsupported
        kind, text, i = m.lastgroup, m.group(m.lastgroup), m.end()
        if kind == "name":
            if text in KEYWORDS:
                toks.append(("kw", text))
            elif src.startswith("(", i):
                toks.append(("fn", text))
            else:
                toks.append(("name", text))
        elif kind == "num":
            toks.append(("num", float(text)))
        else:
            toks.append((kind, text))
    toks.append(("nl", "\n"))
    toks.append(("eof", ""))
    return toks


class Parser:
    def __init__(self, src):
        self.t = lex(src)
        self.p = 0
        self.no_gt = False
        self.begin, self.end, self.rules, self.funcs = [], [], [], {}

    def peek(self):
        return self.t[self.p]

    def take(self):
        tok = self.t[self.p]
        if tok[0] == "eof":
            raise Unsupported
        self.p += 1
        return tok

    def is_op(self, *vals):
        tok = self.t[self.p]
        return tok[0] == "op" and tok[1] in vals

    def is_kw(self, val):
        tok = self.t[self.p]
        return tok[0] == "kw" and tok[1] == val

    def want_op(self, val):
        if not self.is_op(val):
            raise Unsupported
        self.p += 1

    def skip_nl(self):
        while self.t[self.p][0] == "nl":
            self.p += 1

    def skip_terms(self):
        while self.t[self.p][0] == "nl" or self.is_op(";"):
            self.p += 1

    def program(self):
        self.skip_terms()
        while self.peek()[0] != "eof":
            self.item()
            self.skip_terms()
        return self

    def item(self):
        tok = self.peek()
        if tok[0] == "kw" and tok[1] in ("function", "func"):
            self.take()
            name = self.take()
            if name[0] not in ("name", "fn"):
                raise Unsupported
            self.want_op("(")
            params = []
            self.skip_nl()
            while not self.is_op(")"):
                pt = self.take()
                if pt[0] != "name":
                    raise Unsupported
                params.append(pt[1])
                self.skip_nl()
                if self.is_op(","):
                    self.take()
                    self.skip_nl()
            self.want_op(")")
            self.skip_nl()
            body = self.block()
            self.funcs[name[1]] = (params, body, array_params(params, body))
            return
        if tok[0] == "kw" and tok[1] in ("BEGIN", "END"):
            self.take()
            (self.begin if tok[1] == "BEGIN" else self.end).append(self.block())
            return
        pat = None
        if not self.is_op("{"):
            pat = self.expr()
            if self.is_op(","):
                self.take()
                self.skip_nl()
                pat = ("range", pat, self.expr(), [False])
        action = self.block() if self.is_op("{") else None
        self.rules.append((pat, action))

    def block(self):
        self.want_op("{")
        stmts = []
        self.skip_terms()
        while not self.is_op("}"):
            stmts.append(self.stmt())
            self.skip_terms()
        self.take()
        return ("block", stmts)

    def end_simple(self):
        if self.t[self.p][0] == "nl" or self.is_op(";", "}"):
            return
        raise Unsupported

    def body(self):
        self.skip_nl()
        if self.is_op(";"):
            self.take()
            return ("block", [])
        return self.stmt()

    def stmt(self):
        tok = self.peek()
        if tok[0] == "op" and tok[1] == "{":
            return self.block()
        if tok[0] == "op" and tok[1] == ";":
            self.take()
            return ("block", [])
        if tok[0] == "kw":
            k = tok[1]
            if k == "if":
                self.take()
                self.want_op("(")
                cond = self.expr()
                self.want_op(")")
                then = self.body()
                mark = self.p
                self.skip_terms()
                if self.is_kw("else"):
                    self.take()
                    return ("if", cond, then, self.body())
                self.p = mark
                return ("if", cond, then, None)
            if k == "while":
                self.take()
                self.want_op("(")
                cond = self.expr()
                self.want_op(")")
                if self.is_op(";"):
                    self.take()
                    return ("while", cond, ("block", []))
                return ("while", cond, self.body())
            if k == "do":
                self.take()
                body = self.body()
                self.skip_terms()
                if not self.is_kw("while"):
                    raise Unsupported
                self.take()
                self.want_op("(")
                cond = self.expr()
                self.want_op(")")
                self.end_simple()
                return ("do", body, cond)
            if k == "for":
                return self.for_stmt()
        node = self.simple()
        self.end_simple()
        return node

    def for_stmt(self):
        self.take()
        self.want_op("(")
        a, b, c, d = self.t[self.p:self.p + 4]
        if a[0] == "name" and b == ("kw", "in") and c[0] == "name" and d == ("op", ")"):
            self.p += 4
            return ("forin", a[1], c[1], self.body())
        init = cond = step = None
        if not self.is_op(";"):
            init = self.simple()
        self.want_op(";")
        self.skip_nl()
        if not self.is_op(";"):
            cond = self.expr()
        self.want_op(";")
        self.skip_nl()
        if not self.is_op(")"):
            step = self.simple()
        self.want_op(")")
        if self.is_op(";"):
            self.take()
            return ("for", init, cond, step, ("block", []))
        return ("for", init, cond, step, self.body())

    def simple(self):
        tok = self.peek()
        if tok[0] == "kw":
            k = tok[1]
            if k in ("break", "continue", "next", "nextfile"):
                self.take()
                return (k,)
            if k in ("exit", "return"):
                self.take()
                val = None if self.t[self.p][0] == "nl" or self.is_op(";", "}") else self.expr()
                return (k, val)
            if k == "delete":
                self.take()
                name = self.take()
                if name[0] != "name":
                    raise Unsupported
                if self.is_op("["):
                    return ("delete", name[1], self.subscripts())
                return ("delete", name[1], None)
            if k in ("print", "printf"):
                return self.print_stmt()
        return ("expr", self.expr())

    def at_print_end(self):
        return self.t[self.p][0] == "nl" or self.is_op(";", "}", ">", ">>", "|")

    def print_stmt(self):
        kind = self.take()[1]
        args = []
        if not self.at_print_end():
            grouped = False
            if self.is_op("("):
                mark = self.p
                self.take()
                saved, self.no_gt = self.no_gt, False
                try:
                    lst = self.expr_list()
                    if self.is_op(")"):
                        self.take()
                        if self.at_print_end():
                            args, grouped = lst, True
                except Unsupported:
                    pass
                self.no_gt = saved
                if not grouped:
                    self.p = mark
            if not grouped:
                saved, self.no_gt = self.no_gt, True
                args = self.expr_list()
                self.no_gt = saved
        redir = None
        if self.is_op(">", ">>", "|"):
            op = self.take()[1]
            saved, self.no_gt = self.no_gt, True
            dest = self.p_concat()
            self.no_gt = saved
            redir = (op, dest)
        return (kind, args, redir)

    def expr_list(self):
        out = [self.expr()]
        while self.is_op(","):
            self.take()
            self.skip_nl()
            out.append(self.expr())
        return out

    def expr(self):
        return self.p_ternary()

    def p_ternary(self):
        c = self.p_or()
        if self.is_op("?"):
            self.take()
            self.skip_nl()
            a = self.p_ternary()
            self.skip_nl()
            self.want_op(":")
            self.skip_nl()
            return ("cond", c, a, self.p_ternary())
        tok = self.peek()
        if tok[0] == "op" and tok[1] in ASSIGN_OPS and c[0] in ("var", "idx", "field"):
            self.take()
            self.skip_nl()
            return ("assign", "^=" if tok[1] == "**=" else tok[1], c, self.p_ternary())
        return c

    def p_or(self):
        left = self.p_and()
        while self.is_op("||"):
            self.take()
            self.skip_nl()
            left = ("or", left, self.p_and())
        return left

    def p_and(self):
        left = self.p_in()
        while self.is_op("&&"):
            self.take()
            self.skip_nl()
            left = ("and", left, self.p_in())
        return left

    def p_in(self):
        left = self.p_match()
        while self.is_kw("in"):
            self.take()
            name = self.take()
            if name[0] != "name":
                raise Unsupported
            left = ("in", [left], name[1])
        return left

    def p_match(self):
        left = self.p_rel()
        while self.is_op("~", "!~"):
            op = self.take()[1]
            left = ("match", op == "!~", left, self.p_rel())
        return left

    def p_rel(self):
        left = self.p_concat()
        tok = self.peek()
        if tok[0] == "op" and (tok[1] in ("<", "<=", "==", "!=", ">=") or (tok[1] == ">" and not self.no_gt)):
            self.take()
            return ("cmp", tok[1], left, self.p_concat())
        return left

    def starts_operand(self):
        tok = self.peek()
        if tok[0] in ("num", "str", "name", "fn", "ere"):
            return True
        return tok[0] == "op" and tok[1] in ("$", "(", "++", "--")

    def p_concat(self):
        left = self.p_add()
        while self.starts_operand():
            left = ("cat", left, self.p_add())
        return left

    def p_add(self):
        left = self.p_mul()
        while self.is_op("+", "-"):
            op = self.take()[1]
            left = ("bin", op, left, self.p_mul())
        return left

    def p_mul(self):
        left = self.p_unary()
        while self.is_op("*", "/", "%"):
            op = self.take()[1]
            left = ("bin", op, left, self.p_unary())
        return left

    def p_unary(self):
        if self.is_op("!"):
            self.take()
            return ("not", self.p_unary())
        if self.is_op("-"):
            self.take()
            return ("neg", self.p_unary())
        if self.is_op("+"):
            self.take()
            return ("pos", self.p_unary())
        return self.p_pow()

    def p_pow(self):
        base = self.p_postfix()
        if self.is_op("^", "**"):
            self.take()
            if self.is_op("-"):
                self.take()
                return ("bin", "^", base, ("neg", self.p_pow_arg()))
            return ("bin", "^", base, self.p_pow_arg())
        return base

    def p_pow_arg(self):
        if self.is_op("-"):
            self.take()
            return ("neg", self.p_pow_arg())
        if self.is_op("+"):
            self.take()
            return self.p_pow_arg()
        if self.is_op("!"):
            self.take()
            return ("not", self.p_pow_arg())
        return self.p_pow()

    def p_postfix(self):
        node = self.p_primary()
        if node[0] in ("var", "idx", "field") and self.is_op("++", "--"):
            return ("post", self.take()[1], node)
        return node

    def subscripts(self):
        self.want_op("[")
        saved, self.no_gt = self.no_gt, False
        subs = self.expr_list()
        self.no_gt = saved
        self.want_op("]")
        return subs

    def p_primary(self):
        tok = self.take()
        kind, val = tok
        if kind == "num":
            return ("num", val)
        if kind == "str":
            return ("str", val)
        if kind == "ere":
            return ("ere", val)
        if kind == "op":
            if val == "$":
                if self.is_op("++", "--"):
                    op = self.take()[1]
                    return ("field", ("pre", op, self.p_primary()))
                if self.is_op("-"):
                    self.take()
                    return ("field", ("neg", self.p_primary()))
                return ("field", self.p_primary())
            if val in ("++", "--"):
                target = self.p_primary()
                if target[0] not in ("var", "idx", "field"):
                    raise Unsupported
                return ("pre", val, target)
            if val == "(":
                saved, self.no_gt = self.no_gt, False
                self.skip_nl()
                lst = self.expr_list()
                self.skip_nl()
                self.want_op(")")
                self.no_gt = saved
                if len(lst) > 1:
                    if not self.is_kw("in"):
                        raise Unsupported
                    self.take()
                    name = self.take()
                    if name[0] != "name":
                        raise Unsupported
                    return ("in", lst, name[1])
                return ("group", lst[0])
            raise Unsupported
        if kind == "fn":
            self.want_op("(")
            saved, self.no_gt = self.no_gt, False
            args = []
            self.skip_nl()
            if not self.is_op(")"):
                args = self.expr_list()
                self.skip_nl()
            self.want_op(")")
            self.no_gt = saved
            return ("call", val, args)
        if kind == "name":
            if self.is_op("["):
                return ("idx", val, self.subscripts())
            if val == "length":
                return ("call", "length", [])
            return ("var", val)
        if kind == "kw" and val == "getline":
            if self.is_op("<"):
                raise Unsupported
            target = None
            nxt = self.peek()
            if nxt[0] in ("name",) or (nxt[0] == "op" and nxt[1] == "$"):
                target = self.p_primary()
            if self.is_op("<"):
                raise Unsupported
            return ("getline", target)
        raise Unsupported


def array_params(params, body):
    found = set()

    def walk(node):
        if isinstance(node, tuple):
            if node and node[0] in ("idx", "forin", "delete") and len(node) > 2:
                name = node[1] if node[0] != "forin" else node[2]
                if name in params:
                    found.add(name)
            if node and node[0] == "in" and len(node) == 3 and node[2] in params:
                found.add(node[2])
            if node and node[0] == "call" and node[1] == "split" and len(node[2]) > 1 and node[2][1][0] == "var":
                if node[2][1][1] in params:
                    found.add(node[2][1][1])
            for x in node:
                walk(x)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(body)
    return found


def to_regex(src):
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c == "\\":
            i += 1
            if i >= n:
                out.append("\\\\")
                break
            e = src[i]
            i += 1
            if e in "01234567":
                m = re.compile(r"[0-7]{1,3}").match(src, i - 1)
                out.append(re.escape(chr(int(m.group(0), 8) & 0xFF)))
                i = m.end()
            elif e == "x" and re.compile(r"[0-9a-fA-F]").match(src, i):
                m = re.compile(r"[0-9a-fA-F]{1,2}").match(src, i)
                out.append(re.escape(chr(int(m.group(0), 16))))
                i = m.end()
            else:
                out.append(re.escape(STR_ESC.get(e, e)))
        elif c == "[":
            frag, i = bracket(src, i)
            out.append(frag)
        elif c == "$":
            out.append("\\Z")
            i += 1
        elif c == "{":
            m = re.compile(r"\{\d+(?:,\d*)?\}").match(src, i)
            if m and out:
                out.append(m.group(0))
                i = m.end()
            else:
                out.append("\\{")
                i += 1
        elif c == "}":
            out.append("\\}")
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def bracket(src, i):
    n, j, out = len(src), i + 1, ["["]
    if j < n and src[j] == "^":
        out.append("^")
        j += 1
    first = True
    while j < n:
        c = src[j]
        if c == "]" and not first:
            out.append("]")
            return "".join(out), j + 1
        first = False
        if c == "[" and src.startswith(":", j + 1):
            end = src.find(":]", j + 2)
            if end > 0 and src[j + 2:end] in POSIX:
                out.append(POSIX[src[j + 2:end]])
                j = end + 2
                continue
        if c == "\\" and j + 1 < n:
            out.append(re.escape(STR_ESC.get(src[j + 1], src[j + 1])))
            j += 2
            continue
        if c in "[&~|^]":
            out.append("\\" + c)
        else:
            out.append(c)
        j += 1
    raise Unsupported


def bwk_hash(key, size):
    h = 0
    for ch in key.encode("utf-8", "surrogateescape"):
        h = (ch + 31 * h) & 0xFFFFFFFF
    return h % size


def bwk_order(keys):
    size, buckets, count = 50, [[] for _ in range(50)], 0
    for key in keys:
        count += 1
        if count > 2 * size:
            nsize, nb = size * 4, [[] for _ in range(size * 4)]
            for b in buckets:
                for k in b:
                    nb[bwk_hash(k, nsize)].insert(0, k)
            size, buckets = nsize, nb
        buckets[bwk_hash(key, size)].insert(0, key)
    return [k for b in buckets for k in b]


def awk_format(fmt, args):
    out, queue, i = [], list(args), 0
    while i < len(fmt):
        c = fmt[i]
        m = FMT.match(fmt, i) if c == "%" else None
        if m is None:
            out.append(c)
            i += 1
            continue
        i = m.end()
        flags, width, dot, conv = m.group(1) or "", m.group(2), m.group(3) or "", m.group(5)
        if conv == "%":
            out.append("%")
            continue
        if width == "*":
            width = str(int(num(queue.pop(0)))) if queue else "0"
        if dot == ".*":
            dot = "." + (str(int(num(queue.pop(0)))) if queue else "0")
        if width and width.startswith("-"):
            flags, width = flags + "-", width[1:]
        arg = queue.pop(0) if queue else UNINIT
        spec = "%" + flags + (width or "") + dot
        try:
            if conv in "di":
                out.append((spec + "d") % int(num(arg)))
            elif conv in "ouxX":
                v = int(num(arg))
                out.append((spec + conv) % (v & 0xFFFFFFFFFFFFFFFF if v < 0 else v))
            elif conv in "eEfFgG":
                out.append((spec + conv) % num(arg))
            elif conv == "c":
                ch = chr(int(num(arg)) & 0xFF) if is_num(arg) and arg is not UNINIT else string(arg)[:1]
                out.append(("%" + ("-" if "-" in flags else "") + (width or "") + "s") % ch)
            elif conv == "s":
                out.append((spec + "s") % string(arg))
            else:
                out.append(m.group(0))
        except (ValueError, OverflowError, TypeError):
            raise Unsupported
    return "".join(out)


class Environ(dict):
    def __init__(self, env):
        dict.__init__(self)
        self.env = env

    def __contains__(self, key):
        return True

    def __getitem__(self, key):
        if self.env is None or OPAQUE in key:
            return OPAQUE
        return Strnum(self.env.get(key, ""))


class Machine:
    def __init__(self, parsed, sep, assigns, data, environ):
        self.pr = parsed
        CONV[0] = "%.6g"
        self.data = data
        self.environ = environ
        self.g = {"FS": " " if sep is None else sep, "OFS": " ", "ORS": "\n", "RS": "\n", "NR": 0.0, "FNR": 0.0, "SUBSEP": "\x1c",
                  "RSTART": 0.0, "RLENGTH": -1.0, "CONVFMT": "%.6g", "OFMT": "%.6g", "FILENAME": UNINIT}
        for k, v in assigns.items():
            self.g[k] = Strnum(v)
        self.g["ENVIRON"] = Environ(environ)
        self.frame = None
        self.out, self.pipes, self.systems, self.files, self.opened = [], [], [], [], set()
        self.size = 0
        self.steps = 0
        self.depth = 0
        self.f0 = ""
        self.flds = None
        self.dirty = False
        self.rec_fs = self.g["FS"]
        self.records, self.ri, self.ready = [], 0, False
        self.rx = {}
        self.arrays = {}
        self.ev_map = {k[3:]: getattr(self, k) for k in dir(self) if k.startswith("ev_")}
        self.ex_map = {k[3:]: getattr(self, k) for k in dir(self) if k.startswith("ex_")}

    def tick(self):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise Unsupported

    def ev(self, node):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise Unsupported
        return self.ev_map[node[0]](node)

    def ex(self, node):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise Unsupported
        self.ex_map[node[0]](node)

    def text(self, node):
        return string(self.ev(node))

    def numv(self, node):
        return num(self.ev(node))

    def regex(self, node):
        if node[0] == "ere":
            return self.compile(node[1])
        return self.compile(self.text(node))

    def compile(self, src):
        rx = self.rx.get(src)
        if rx is None:
            if len(src) > 2000 or OPAQUE in src:
                raise Unsupported
            try:
                rx = re.compile(to_regex(src), re.S)
            except (re.error, RecursionError, OverflowError):
                raise Unsupported
            self.rx[src] = rx
        return rx

    def lookup(self, name):
        if self.frame is not None and name in self.frame:
            return self.frame[name]
        return self.g.get(name, UNINIT)

    def bind(self, name, value):
        if self.frame is not None and name in self.frame:
            self.frame[name] = value
        else:
            self.g[name] = value

    def get_var(self, name):
        if self.frame is not None and name in self.frame:
            v = self.frame[name]
        elif name == "NF":
            self.split_fields()
            return float(len(self.flds))
        else:
            v = self.g.get(name, UNINIT)
        if isinstance(v, dict):
            raise Unsupported
        return v

    def set_var(self, name, value):
        if isinstance(self.lookup(name), dict):
            raise Unsupported
        if name == "NF" and not (self.frame is not None and name in self.frame):
            self.split_fields()
            n = max(int(num(value)), 0)
            self.flds = (self.flds + [UNINIT] * n)[:n] if n > len(self.flds) else self.flds[:n]
            self.dirty = True
            return
        if name == "FS":
            value = string(value)
        if name == "CONVFMT":
            CONV[0] = string(value)
        self.bind(name, value)

    def array(self, name):
        cur = self.lookup(name)
        if isinstance(cur, dict):
            return cur
        if cur is not UNINIT and not (isinstance(cur, str) and cur == ""):
            raise Unsupported
        d = {}
        self.bind(name, d)
        return d

    def key(self, subs):
        return self.g["SUBSEP"].join(self.text(s) for s in subs)

    def rec_set(self, line):
        self.f0 = line
        self.flds = None
        self.dirty = False
        self.rec_fs = string(self.g["FS"])

    def split_text(self, s, fs):
        if s == "":
            return []
        if fs == " ":
            return [t for t in re.split(r"[ \t\n]+", s) if t]
        if fs == "":
            return list(s)
        if len(fs) == 1 and fs != "\\":
            return s.split(fs)
        rx = self.compile(fs)
        parts, pos = [], 0
        for m in rx.finditer(s):
            if m.end() == m.start():
                continue
            parts.append(s[pos:m.start()])
            pos = m.end()
        parts.append(s[pos:])
        return parts

    def split_fields(self):
        if self.flds is None:
            self.flds = [Strnum(x) for x in self.split_text(self.f0, self.rec_fs)]

    def rebuild(self):
        if self.dirty:
            self.f0 = string(self.g["OFS"]).join(string(x) for x in self.flds)
            self.dirty = False
        return self.f0

    def get_field(self, n):
        if n < 0:
            raise Unsupported
        if n == 0:
            return Strnum(self.rebuild())
        self.split_fields()
        return self.flds[n - 1] if n <= len(self.flds) else UNINIT

    def set_field(self, n, value):
        if n < 0 or n > 10000:
            raise Unsupported
        sv = string(value)
        if n == 0:
            self.rec_set(sv)
            return
        self.split_fields()
        if n > len(self.flds):
            self.flds = self.flds + [UNINIT] * (n - len(self.flds))
        self.flds[n - 1] = Strnum(sv)
        self.dirty = True

    def ref(self, node):
        k = node[0]
        if k == "var":
            return ("var", node[1])
        if k == "idx":
            return ("idx", self.array(node[1]), self.key(node[2]))
        if k == "field":
            return ("field", int(self.numv(node[1])))
        raise Unsupported

    def ref_get(self, r):
        if r[0] == "var":
            return self.get_var(r[1])
        if r[0] == "idx":
            if r[2] not in r[1]:
                r[1][r[2]] = UNINIT
            return r[1][r[2]]
        return self.get_field(r[1])

    def ref_set(self, r, value):
        if r[0] == "var":
            self.set_var(r[1], value)
        elif r[0] == "idx":
            r[1][r[2]] = value
        else:
            self.set_field(r[1], value)

    def emit(self, text, redir):
        self.size += len(text)
        if self.size > MAX_OUT:
            raise Unsupported
        if redir is None:
            self.out.append(text)
            return
        op, dnode = redir
        dest = self.text(dnode)
        if op == "|":
            self.pipes.append((dest, text))
        elif dest in ("/dev/stdout", "-"):
            self.out.append(text)
        elif dest == "/dev/stderr":
            return
        else:
            self.files.append((dest, text, op == ">>" or dest in self.opened))
            self.opened.add(dest)

    def ev_num(self, node):
        return node[1]

    def ev_str(self, node):
        return node[1]

    def ev_group(self, node):
        return self.ev(node[1])

    def ev_ere(self, node):
        return 1.0 if self.regex(node).search(self.rebuild()) else 0.0

    def ev_var(self, node):
        return self.get_var(node[1])

    def ev_idx(self, node):
        return self.ref_get(self.ref(node))

    def ev_field(self, node):
        return self.get_field(int(self.numv(node[1])))

    def ev_cat(self, node):
        left = self.text(node[1])
        return left + self.text(node[2])

    def ev_bin(self, node):
        op = node[1]
        a, b = self.numv(node[2]), self.numv(node[3])
        try:
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            if op == "/":
                return a / b
            if op == "%":
                return math.fmod(a, b)
            return float(a ** b)
        except (ZeroDivisionError, OverflowError, ValueError, TypeError):
            raise Unsupported

    def ev_neg(self, node):
        return -self.numv(node[1])

    def ev_pos(self, node):
        return self.numv(node[1])

    def ev_not(self, node):
        return 0.0 if truth(self.ev(node[1])) else 1.0

    def ev_and(self, node):
        return 1.0 if truth(self.ev(node[1])) and truth(self.ev(node[2])) else 0.0

    def ev_or(self, node):
        return 1.0 if truth(self.ev(node[1])) or truth(self.ev(node[2])) else 0.0

    def ev_cond(self, node):
        return self.ev(node[2]) if truth(self.ev(node[1])) else self.ev(node[3])

    def ev_cmp(self, node):
        c = compare(self.ev(node[2]), self.ev(node[3]))
        op = node[1]
        return 1.0 if (c < 0 if op == "<" else c <= 0 if op == "<=" else c == 0 if op == "==" else c != 0 if op == "!=" else c > 0 if op == ">" else c >= 0) else 0.0

    def ev_match(self, node):
        s = self.text(node[2])
        hit = self.regex(node[3]).search(s) is not None
        return 1.0 if hit != node[1] else 0.0

    def ev_in(self, node):
        key = self.key(node[1])
        return 1.0 if key in self.array(node[2]) else 0.0

    def ev_assign(self, node):
        op, target, rhs = node[1], self.ref(node[2]), node[3]
        if op == "=":
            v = self.ev(rhs)
            self.ref_set(target, v)
            return v
        a, b = num(self.ref_get(target)), self.numv(rhs)
        try:
            v = a + b if op == "+=" else a - b if op == "-=" else a * b if op == "*=" else a / b if op == "/=" else math.fmod(a, b) if op == "%=" else float(a ** b)
        except (ZeroDivisionError, OverflowError, ValueError, TypeError):
            raise Unsupported
        self.ref_set(target, v)
        return v

    def ev_pre(self, node):
        r = self.ref(node[2])
        v = num(self.ref_get(r)) + (1.0 if node[1] == "++" else -1.0)
        self.ref_set(r, v)
        return v

    def ev_post(self, node):
        r = self.ref(node[2])
        old = num(self.ref_get(r))
        self.ref_set(r, old + (1.0 if node[1] == "++" else -1.0))
        return old

    def ensure_records(self):
        if not self.ready:
            self.ready = True
            self.records = self.read_records()

    def ev_getline(self, node):
        self.ensure_records()
        if self.ri >= len(self.records):
            return 0.0
        line = self.records[self.ri]
        self.ri += 1
        self.g["NR"] = num(self.g["NR"]) + 1
        self.g["FNR"] = num(self.g["FNR"]) + 1
        if node[1] is None:
            self.rec_set(line)
        else:
            self.ref_set(self.ref(node[1]), Strnum(line))
        return 1.0

    def ev_call(self, node):
        name, args = node[1], node[2]
        if name in self.pr.funcs:
            return self.call_user(name, args)
        if name not in BUILTINS:
            raise Unsupported
        return getattr(self, "fn_" + name, self.fn_missing)(args)

    def fn_missing(self, args):
        raise Unsupported

    def call_user(self, name, args):
        params, body, arrp = self.pr.funcs[name]
        if len(args) > len(params) or self.depth >= MAX_DEPTH:
            raise Unsupported
        frame = {}
        for i, p in enumerate(params):
            if i >= len(args):
                frame[p] = UNINIT
                continue
            a = args[i]
            if a[0] == "var":
                cur = self.lookup(a[1])
                if isinstance(cur, dict):
                    frame[p] = cur
                    continue
                if p in arrp and cur is UNINIT:
                    d = {}
                    self.bind(a[1], d)
                    frame[p] = d
                    continue
            frame[p] = self.ev(a)
        saved = self.frame
        self.frame = frame
        self.depth += 1
        try:
            self.ex(body)
            return UNINIT
        except ReturnFn as r:
            return r.value
        finally:
            self.frame = saved
            self.depth -= 1

    def fn_length(self, args):
        if not args:
            return float(len(self.rebuild()))
        a = args[0]
        if a[0] == "var":
            cur = self.lookup(a[1])
            if isinstance(cur, dict):
                return float(len(cur))
        return float(len(self.text(a)))

    def fn_substr(self, args):
        if len(args) not in (2, 3):
            raise Unsupported
        s = self.text(args[0])
        k = len(s) + 1
        m = int(self.numv(args[1]))
        m = 1 if m <= 0 else min(m, k)
        n = int(self.numv(args[2])) if len(args) == 3 else k
        n = max(0, min(n, k - m))
        return s[m - 1:m - 1 + n]

    def fn_index(self, args):
        if len(args) != 2:
            raise Unsupported
        return float(self.text(args[0]).find(self.text(args[1])) + 1)

    def fn_split(self, args):
        if len(args) not in (2, 3) or args[1][0] != "var":
            raise Unsupported
        s = self.text(args[0])
        if len(args) == 3:
            fs = args[2]
            if fs[0] == "ere":
                parts = self.regex_split(s, self.compile(fs[1]))
            else:
                parts = self.split_text(s, self.text(fs))
        else:
            parts = self.split_text(s, string(self.g["FS"]))
        arr = self.array(args[1][1])
        arr.clear()
        for i, part in enumerate(parts):
            arr[str(i + 1)] = Strnum(part)
        return float(len(parts))

    def regex_split(self, s, rx):
        if s == "":
            return []
        parts, pos = [], 0
        for m in rx.finditer(s):
            if m.end() == m.start():
                continue
            parts.append(s[pos:m.start()])
            pos = m.end()
        parts.append(s[pos:])
        return parts

    def sub_impl(self, args, every):
        if len(args) not in (2, 3):
            raise Unsupported
        rx = self.regex(args[0])
        repl = self.text(args[1])
        target = self.ref(args[2]) if len(args) == 3 and args[2][0] in ("var", "idx", "field") else ("field", 0)
        if len(args) == 3 and args[2][0] not in ("var", "idx", "field"):
            raise Unsupported
        src = string(self.ref_get(target))
        out, i, n, count, last = [], 0, len(src), 0, -1
        while i <= n:
            m = rx.search(src, i)
            if m is None:
                break
            a, b = m.span()
            if a == b and a == last:
                if a >= n:
                    break
                out.append(src[i:a + 1])
                i = a + 1
                continue
            out.append(src[i:a])
            out.append(expand_repl(repl, src[a:b]))
            count += 1
            if a == b:
                if a < n:
                    out.append(src[a])
                i = a + 1
            else:
                i, last = b, b
            if not every:
                break
        if i <= n:
            out.append(src[i:])
        if count:
            self.ref_set(target, "".join(out))
        return float(count)

    def fn_sub(self, args):
        return self.sub_impl(args, False)

    def fn_gsub(self, args):
        return self.sub_impl(args, True)

    def fn_gensub(self, args):
        if len(args) not in (3, 4):
            raise Unsupported
        rx = self.regex(args[0])
        repl = self.text(args[1])
        how = self.text(args[2])
        src = self.text(args[3]) if len(args) == 4 else self.rebuild()
        every = how[:1] in ("g", "G")
        which = 1 if every else int(num(how)) if how.strip().isdigit() else 1
        out, pos, idx = [], 0, 0
        for m in rx.finditer(src):
            idx += 1
            if every or idx == which:
                out.append(src[pos:m.start()])
                out.append(gensub_repl(repl, m))
                pos = m.end()
                if not every:
                    break
        out.append(src[pos:])
        return "".join(out)

    def fn_match(self, args):
        if len(args) != 2:
            raise Unsupported
        m = self.regex(args[1]).search(self.text(args[0]))
        if m is None:
            self.g["RSTART"], self.g["RLENGTH"] = 0.0, -1.0
        else:
            self.g["RSTART"], self.g["RLENGTH"] = float(m.start() + 1), float(m.end() - m.start())
        return self.g["RSTART"]

    def fn_sprintf(self, args):
        if not args:
            raise Unsupported
        return awk_format(self.text(args[0]), [self.ev(a) for a in args[1:]])

    def math1(self, args, fn):
        if len(args) != 1:
            raise Unsupported
        try:
            return float(fn(self.numv(args[0])))
        except (ValueError, OverflowError):
            raise Unsupported

    def fn_int(self, args):
        return self.math1(args, math.trunc)

    def fn_sin(self, args):
        return self.math1(args, math.sin)

    def fn_cos(self, args):
        return self.math1(args, math.cos)

    def fn_exp(self, args):
        return self.math1(args, math.exp)

    def fn_log(self, args):
        return self.math1(args, math.log)

    def fn_sqrt(self, args):
        return self.math1(args, math.sqrt)

    def fn_atan2(self, args):
        if len(args) != 2:
            raise Unsupported
        return math.atan2(self.numv(args[0]), self.numv(args[1]))

    def fn_tolower(self, args):
        return "".join(c.lower() if "A" <= c <= "Z" else c for c in self.text(args[0])) if len(args) == 1 else self.fn_missing(args)

    def fn_toupper(self, args):
        return "".join(c.upper() if "a" <= c <= "z" else c for c in self.text(args[0])) if len(args) == 1 else self.fn_missing(args)

    def fn_system(self, args):
        if len(self.systems) < PIPE_LIMIT:
            self.systems.append(self.text(args[0]) if args else "")
        return 0.0

    def fn_close(self, args):
        for a in args:
            self.ev(a)
        return 0.0

    def fn_fflush(self, args):
        for a in args:
            self.ev(a)
        return 0.0

    def fn_strtonum(self, args):
        s = self.text(args[0]).strip()
        try:
            if re.fullmatch(r"0[xX][0-9a-fA-F]+", s):
                return float(int(s, 16))
            if re.fullmatch(r"0[0-7]+", s):
                return float(int(s, 8))
        except ValueError:
            pass
        return num(s)

    def bits(self, args, fn):
        if len(args) < 2:
            raise Unsupported
        vals = [int(self.numv(a)) for a in args]
        acc = vals[0]
        for v in vals[1:]:
            acc = fn(acc, v)
        return float(acc)

    def fn_and(self, args):
        return self.bits(args, lambda a, b: a & b)

    def fn_or(self, args):
        return self.bits(args, lambda a, b: a | b)

    def fn_xor(self, args):
        return self.bits(args, lambda a, b: a ^ b)

    def fn_lshift(self, args):
        return self.bits(args, lambda a, b: a << min(max(b, 0), 64))

    def fn_rshift(self, args):
        return self.bits(args, lambda a, b: a >> min(max(b, 0), 64))

    def fn_compl(self, args):
        return float(~int(self.numv(args[0])) & 0xFFFFFFFFFFFFF)

    def ex_block(self, node):
        for s in node[1]:
            self.ex(s)

    def ex_expr(self, node):
        self.ev(node[1])

    def ex_print(self, node):
        args = node[1]
        if args:
            ofs = string(self.g["OFS"])
            ofmt = string(self.g["OFMT"])
            vals = [fmt_num(v, ofmt) if isinstance(v, float) else v for v in (self.ev(a) for a in args)]
            body = ofs.join(vals)
        else:
            body = self.rebuild()
        self.emit(body + string(self.g["ORS"]), node[2])

    def ex_printf(self, node):
        args = node[1]
        if not args:
            raise Unsupported
        vals = [self.ev(a) for a in args]
        self.emit(awk_format(string(vals[0]), vals[1:]), node[2])

    def ex_if(self, node):
        if truth(self.ev(node[1])):
            self.ex(node[2])
        elif node[3] is not None:
            self.ex(node[3])

    def loop_body(self, body):
        try:
            self.ex(body)
        except ContLoop:
            return False
        except BreakLoop:
            return True
        return False

    def ex_while(self, node):
        while truth(self.ev(node[1])):
            if self.loop_body(node[2]):
                break

    def ex_do(self, node):
        while True:
            if self.loop_body(node[1]):
                break
            if not truth(self.ev(node[2])):
                break

    def ex_for(self, node):
        if node[1] is not None:
            self.ex(node[1])
        while node[2] is None or truth(self.ev(node[2])):
            if self.loop_body(node[4]):
                break
            if node[3] is not None:
                self.ex(node[3])

    def ex_forin(self, node):
        for key in bwk_order(list(self.array(node[2]).keys())):
            if key not in self.array(node[2]):
                continue
            self.set_var(node[1], key)
            if self.loop_body(node[3]):
                break

    def ex_break(self, node):
        raise BreakLoop

    def ex_continue(self, node):
        raise ContLoop

    def ex_next(self, node):
        raise NextRec

    def ex_nextfile(self, node):
        raise NextRec

    def ex_exit(self, node):
        raise ExitProg

    def ex_return(self, node):
        raise ReturnFn(UNINIT if node[1] is None else self.ev(node[1]))

    def ex_delete(self, node):
        arr = self.array(node[1])
        if node[2] is None:
            arr.clear()
        else:
            arr.pop(self.key(node[2]), None)

    def matches(self, pat):
        if pat is None:
            return True
        if pat[0] == "range":
            state = pat[3]
            if not state[0]:
                if not truth(self.ev(pat[1])):
                    return False
                state[0] = True
            if truth(self.ev(pat[2])):
                state[0] = False
            return True
        return truth(self.ev(pat))

    def read_records(self):
        rs = string(self.g["RS"])
        data = self.data
        if data == "":
            return []
        if rs == "":
            raise Unsupported
        if len(rs) == 1:
            parts = data.split(rs)
        else:
            parts = self.regex_split(data, self.compile(rs))
        if parts and parts[-1] == "":
            parts.pop()
        return parts

    def run(self):
        try:
            for blk in self.pr.begin:
                self.ex(blk)
            self.ensure_records()
            if self.pr.rules or self.pr.end:
                while self.ri < len(self.records):
                    line = self.records[self.ri]
                    self.ri += 1
                    self.g["NR"] = num(self.g["NR"]) + 1
                    self.g["FNR"] = num(self.g["FNR"]) + 1
                    self.rec_set(line)
                    try:
                        for pat, action in self.pr.rules:
                            if self.matches(pat):
                                if action is None:
                                    self.emit(self.rebuild() + string(self.g["ORS"]), None)
                                else:
                                    self.ex(action)
                    except NextRec:
                        continue
        except ExitProg:
            pass
        try:
            for blk in self.pr.end:
                self.ex(blk)
        except ExitProg:
            pass
        pipes = {}
        for sink, body in self.pipes[:PIPE_LIMIT]:
            pipes[sink] = pipes.get(sink, "") + body
        return "".join(self.out), list(pipes.items()), self.systems[:PIPE_LIMIT], self.files[:PIPE_LIMIT]


def expand_repl(repl, matched):
    if "&" not in repl and "\\" not in repl:
        return repl
    out, i, n = [], 0, len(repl)
    while i < n:
        c = repl[i]
        if c == "\\" and i + 1 < n and repl[i + 1] in "&\\":
            out.append(repl[i + 1])
            i += 2
        elif c == "&":
            out.append(matched)
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def gensub_repl(repl, m):
    out, i, n = [], 0, len(repl)
    while i < n:
        c = repl[i]
        if c == "\\" and i + 1 < n:
            e = repl[i + 1]
            if e.isdigit():
                k = int(e)
                try:
                    out.append(m.group(k) or "" if k else m.group(0))
                except IndexError:
                    pass
            elif e == "&":
                out.append("&")
            else:
                out.append(e)
            i += 2
        elif c == "&":
            out.append(m.group(0))
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def execute(prog, sep, assigns, data, environ=None):
    parsed = Parser(prog).program()
    return Machine(parsed, sep, assigns, data, environ).run()
