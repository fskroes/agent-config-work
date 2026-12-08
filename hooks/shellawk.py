import re
import lazyre

from shellexpand import OPAQUE, printf_format

TOKEN = lazyre.compile(
    r'[ \t]*(?:(?P<cmt>#[^\n]*)|(?P<str>"(?:[^"\\\n]|\\.)*")|(?P<num>\d+(?:\.\d+)?)|(?P<fld>\$\s*(?:\d+|NF))'
    r'|(?P<id>[A-Za-z_]\w*)|(?P<op>[(){}\[\],;|=]|\n))')
ESC = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "/": "/", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
PIPE_LIMIT = 64


class Unsupported(Exception):
    pass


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


def tokenize(prog):
    toks, pos = [], 0
    while pos < len(prog):
        if not prog[pos:].strip(" \t"):
            break
        m = TOKEN.match(prog, pos)
        if not m or m.end() == pos:
            raise Unsupported
        pos = m.end()
        kind = m.lastgroup
        if kind == "cmt":
            continue
        toks.append((kind, m.group(kind).strip(" \t")))
    return toks


class Prog:
    def __init__(self, prog, sep, assigns, data, environ=None):
        self.toks = tokenize(prog)
        self.environ = environ
        self.i = 0
        self.vars = dict(assigns)
        self.sep = sep
        self.out = []
        self.pipes = []
        self.systems = []
        self.fields = [""]
        self.nr = 0
        self.data = data
        self.steps = 0
        self.exited = False

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self, want=None):
        t = self.peek()
        if want is not None and t[1] != want:
            raise Unsupported
        self.i += 1
        return t

    def skip_sep(self):
        while self.peek()[1] in (";", "\n"):
            self.i += 1

    def field(self, ref):
        k = ref[1:].strip()
        if k == "NF":
            return self.fields[-1] if len(self.fields) > 1 else ""
        k = int(k)
        return self.fields[k] if k < len(self.fields) else ""

    def atom(self):
        kind, text = self.take()
        if kind == "str":
            return unescape(text[1:-1])
        if kind == "num":
            return text
        if kind == "fld":
            return self.field(text)
        if text == "(":
            v = self.expr()
            self.take(")")
            return v
        if kind != "id":
            raise Unsupported
        if self.peek()[1] == "[" and text == "ENVIRON":
            self.take("[")
            key = self.expr()
            self.take("]")
            if self.environ is None or OPAQUE in key:
                return OPAQUE
            return self.environ.get(key, "")
        if self.peek()[1] == "(":
            return self.call(text)
        if text == "NF":
            return str(len(self.fields) - 1)
        if text == "NR":
            return str(self.nr)
        return self.vars.get(text, "")

    def call(self, name):
        self.take("(")
        args = []
        if self.peek()[1] != ")":
            args.append(self.expr())
            while self.peek()[1] == ",":
                self.take(",")
                args.append(self.expr())
        self.take(")")
        if name == "tolower" and len(args) == 1:
            return args[0].lower()
        if name == "toupper" and len(args) == 1:
            return args[0].upper()
        if name == "length" and len(args) == 1:
            return str(len(args[0]))
        if name == "sprintf" and args:
            return printf_format(args[0], args[1:])
        if name == "substr" and len(args) in (2, 3):
            if OPAQUE in "".join(args) or not all(re.fullmatch(r"\d+", a) for a in args[1:]):
                return OPAQUE
            start = max(int(args[1]), 1)
            return args[0][start - 1:] if len(args) == 2 else args[0][start - 1:start - 1 + int(args[2])]
        if name == "system":
            self.systems.append(args[0] if args else "")
            return "0"
        raise Unsupported

    def concat(self):
        v = self.atom()
        while self.peek()[0] in ("str", "num", "fld", "id") or self.peek()[1] == "(":
            if self.peek()[0] == "id" and self.peek()[1] in ("print", "printf", "exit"):
                break
            v += self.atom()
        return v

    def expr(self):
        return self.concat()

    def exprs(self):
        out = [self.expr()]
        while self.peek()[1] == ",":
            self.take(",")
            out.append(self.expr())
        return out

    def stmt(self):
        self.steps += 1
        if self.steps > 4000:
            raise Unsupported
        kind, text = self.peek()
        if text in ("print", "printf"):
            self.take()
            args = [] if self.peek()[1] in (";", "\n", "}", "|", None) else self.exprs()
            sink = None
            if self.peek()[1] == "|":
                self.take("|")
                sink = self.expr()
            if text == "print":
                body = (" ".join(args) if args else self.field("$0")) + "\n"
            else:
                if not args:
                    raise Unsupported
                body = printf_format(args[0], args[1:])
            if sink is None:
                self.out.append(body)
            else:
                self.pipes.append((sink, body))
            return
        if text == "exit":
            self.take()
            self.exited = True
            return
        if kind == "id":
            self.take()
            if self.peek()[1] != "=":
                self.i -= 1
                self.expr()
                return
            self.take("=")
            self.vars[text] = self.expr()
            return
        raise Unsupported

    def block(self):
        self.take("{")
        start = self.i
        depth = 1
        j = self.i
        while j < len(self.toks) and depth:
            depth += self.toks[j][1] == "{"
            depth -= self.toks[j][1] == "}"
            j += 1
        if depth:
            raise Unsupported
        end = j - 1
        return start, end

    def exec_block(self, start, end):
        saved_toks, saved_i = self.toks, self.i
        self.toks, self.i = saved_toks[:end], start
        try:
            self.skip_sep()
            while self.i < end and not self.exited:
                self.stmt()
                if self.i < end and self.peek()[1] not in (";", "\n"):
                    raise Unsupported
                self.skip_sep()
        finally:
            self.toks, self.i = saved_toks, saved_i

    def set_record(self, line):
        if self.sep is None or self.sep == " ":
            parts = line.split()
        elif len(self.sep) == 1:
            parts = line.split(self.sep)
        else:
            parts = re.split(self.sep, line)
        self.fields = [line] + parts

    def run(self):
        blocks = []
        self.skip_sep()
        while self.i < len(self.toks):
            kind, text = self.peek()
            if text in ("BEGIN", "END"):
                self.take()
                tag = text
            elif text == "{":
                tag = "MAIN"
            else:
                raise Unsupported
            start, end = self.block()
            blocks.append((tag, start, end))
            self.i = end + 1
            self.skip_sep()
        for tag, start, end in blocks:
            if tag == "BEGIN":
                self.exec_block(start, end)
            if self.exited:
                break
        if not self.exited:
            lines = self.data.split("\n")
            if lines and lines[-1] == "":
                lines.pop()
            for line in lines:
                self.nr += 1
                self.set_record(line)
                for tag, start, end in blocks:
                    if tag == "MAIN":
                        self.exec_block(start, end)
                if self.exited:
                    break
            for tag, start, end in blocks:
                if tag == "END":
                    self.exec_block(start, end)
        pipes = {}
        for sink, body in self.pipes[:PIPE_LIMIT]:
            pipes[sink] = pipes.get(sink, "") + body
        return "".join(self.out), list(pipes.items()), self.systems[:PIPE_LIMIT]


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


def run(prog, sep, assigns, data, environ=None):
    if prog is None or OPAQUE in prog or len(prog) > 20000:
        return None
    try:
        return Prog(prog, sep, assigns, data, environ).run()
    except (Unsupported, IndexError, ValueError, RecursionError):
        return None
