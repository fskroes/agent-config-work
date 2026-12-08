import re
import time
import lazyre

MAX_DEPTH = 48
NAME_RE = lazyre.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ASSIGN_RE = lazyre.compile(r"([A-Za-z_][A-Za-z0-9_]*)(?:\[([^\]]*)\])?(\+?)=")
NAMED_FD = lazyre.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}(?=[<>])")
TILDE_PFX = lazyre.compile(r"~([+-](?![A-Za-z0-9_.])|[A-Za-z0-9_.-]*)(?=/|:|$)")
RESERVED = frozenset(("if", "then", "elif", "else", "fi", "while", "until", "do", "done", "for", "in", "case", "esac",
                      "select", "function", "{", "}", "!", "[[", "]]"))
SPECIAL_VARS = "@*#?$!-"
REDIR_OPS = ("&>>", "&>", "<<<", "<<-", "<<", "<&", "<>", "<", ">>", ">&", ">|", ">")
OPS = (";;&", ";;", ";&", "&>>", "&>", "&&", "||", "|&", "|", ";", "&", "(", ")", "<<<", "<<-", "<<", "<&", "<>", "<", ">>",
       ">&", ">|", ">")
RUNS = {}
ANSI_SIMPLE = {"a": 7, "b": 8, "e": 27, "E": 27, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, "'": 39, '"': 34, "?": 63}


class ParseError(Exception):
    pass


class Deadline(Exception):
    pass


def clock():
    return time.process_time()


class Heredoc:
    __slots__ = ("delim", "quoted", "strip", "body", "parts")

    def __init__(self, delim, quoted, strip):
        self.delim, self.quoted, self.strip = delim, quoted, strip
        self.body, self.parts = None, None


def run_regex(ctx, term):
    key = (ctx, term)
    rx = RUNS.get(key)
    if rx is None:
        if ctx == "w":
            rx = re.compile(r"[^ \t\n|&;()<>\\'\"$`~]+")
        elif ctx == "p":
            rx = re.compile("[^\\\\'\"$`~" + re.escape(term) + "]+")
        elif ctx == "d":
            rx = re.compile('[^\\\\$`"' + re.escape(term.replace('"', "")) + "]+")
        else:
            rx = re.compile(r"[^\\$`]+")
        RUNS[key] = rx
    return rx


def ansi_c(text):
    out = bytearray()
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c != "\\" or i + 1 >= n:
            out += c.encode("utf-8", "surrogateescape")
            i += 1
            continue
        e = text[i + 1]
        if e in ANSI_SIMPLE:
            out.append(ANSI_SIMPLE[e])
            i += 2
        elif e == "x":
            m = re.compile(r"[0-9a-fA-F]{1,2}").match(text, i + 2)
            if m:
                out.append(int(m.group(0), 16))
                i = m.end()
            else:
                out += b"\\x"
                i += 2
        elif e in "01234567":
            m = re.compile(r"[0-7]{1,3}").match(text, i + 1)
            out.append(int(m.group(0), 8) & 255)
            i = m.end()
        elif e in "uU":
            width = 4 if e == "u" else 8
            m = re.compile(r"[0-9a-fA-F]{1,%d}" % width).match(text, i + 2)
            if m:
                cp = int(m.group(0), 16)
                try:
                    out += chr(cp).encode("utf-8")
                except (ValueError, UnicodeEncodeError):
                    out += b"?"
                i = m.end()
            else:
                out += b"\\" + e.encode()
                i += 2
        elif e == "c" and i + 2 < n:
            out.append(ord(text[i + 2]) & 31)
            i += 3
        else:
            out += b"\\" + e.encode("utf-8", "surrogateescape")
            i += 2
    cut = out.find(b"\x00")
    if cut >= 0:
        out = out[:cut]
    return bytes(out).decode("utf-8", "surrogateescape")


def decl_tilde(word):
    first = word[0] if word else None
    if first is None or first[0] != "t" or first[2]:
        return word
    m = ASSIGN_RE.match(first[1])
    if not m:
        return word
    rest = first[1][m.end():]
    value = ([("t", rest, False)] if rest else []) + list(word[1:])
    return [("t", first[1][:m.end()], False)] + Parser.assign_tilde(value)


class Parser:
    def __init__(self, s, depth=0, deadline=None):
        self.s, self.n, self.i = s, len(s), 0
        self.depth = depth
        self.deadline = deadline
        self.pending = []
        self.tok = None
        self.ticks = 0
        self.lstart = 0
        self.tspan = (0, 0)
        self.last_end = 0

    def tick(self):
        self.ticks += 1
        if self.deadline is not None and self.ticks & 255 == 0 and clock() > self.deadline:
            raise Deadline()

    def sub(self, text):
        if self.depth + 1 > MAX_DEPTH:
            raise ParseError("depth")
        return Parser(text, self.depth + 1, self.deadline)

    def blanks(self):
        s, n = self.s, self.n
        while self.i < n:
            c = s[self.i]
            if c in " \t":
                self.i += 1
            elif c == "\\" and s.startswith("\n", self.i + 1):
                self.i += 2
            elif c == "#":
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            else:
                break

    def read_heredocs(self):
        s, n = self.s, self.n
        for h in self.pending:
            lines = []
            while self.i < n:
                j = s.find("\n", self.i)
                line = s[self.i:] if j < 0 else s[self.i:j]
                self.i = n if j < 0 else j + 1
                if (line.lstrip("\t") if h.strip else line) == h.delim:
                    break
                lines.append(line.lstrip("\t") if h.strip else line)
                self.tick()
            h.body = "\n".join(lines) + ("\n" if lines else "")
            if not h.quoted:
                try:
                    h.parts = self.sub(h.body).parts("h", "")
                except ParseError:
                    h.parts = [("t", h.body, True)]
        self.pending = []

    def lex(self):
        self.tick()
        self.blanks()
        s, n = self.s, self.n
        self.lstart = self.i
        if self.i >= n:
            return ("eof",)
        c = s[self.i]
        if c == "\n":
            self.i += 1
            if self.pending:
                self.read_heredocs()
            return ("nl",)
        if c in "|&;()<>":
            if c in "<>" and s.startswith("(", self.i + 1):
                return self.lex_word()
            for op in OPS:
                if s.startswith(op, self.i):
                    self.i += len(op)
                    return ("o", op, None)
        return self.lex_word()

    def lex_word(self):
        start = self.i
        s = self.s
        m = NAMED_FD.match(s, self.i)
        if m and not s.startswith("(", m.end() + 1):
            self.i = m.end()
            for op in REDIR_OPS:
                if s.startswith(op, self.i):
                    self.i += len(op)
                    return ("o", op, "{" + m.group(1) + "}")
        m = re.compile(r"[0-9]+(?=[<>])").match(s, self.i)
        if m and not s.startswith("(", m.end() + 1):
            fd = int(m.group(0))
            self.i = m.end()
            for op in REDIR_OPS:
                if s.startswith(op, self.i):
                    self.i += len(op)
                    return ("o", op, fd)
        parts = self.parts("w", "")
        if self.i == start:
            raise ParseError("stuck at %d" % start)
        return ("w", parts, s[start:self.i])

    def peek(self):
        if self.tok is None:
            self.tok = self.lex()
            self.tspan = (self.lstart, self.i)
        return self.tok

    def take(self):
        t = self.peek()
        self.tok = None
        self.last_end = self.tspan[1]
        return t

    def func_body(self, name):
        self.skip_seps(True)
        self.peek()
        start = self.tspan[0]
        body = self.parse_command()
        return ("func", name, body, self.s[start:self.last_end])

    def plain(self, tok):
        if tok[0] != "w":
            return None
        parts = tok[1]
        if len(parts) == 1 and parts[0][0] == "t" and not parts[0][2]:
            return parts[0][1]
        return None

    def is_word(self, tok, word):
        return self.plain(tok) == word

    def skip_seps(self, nl_only=False):
        while True:
            t = self.peek()
            if t[0] == "nl" or (not nl_only and t[0] == "o" and t[1] == ";"):
                self.take()
            else:
                return

    def parse_all(self):
        nodes = self.parse_seq((), ())
        t = self.peek()
        if t[0] != "eof":
            raise ParseError("unexpected %r" % (t[:2],))
        return nodes

    def parse_toplevel(self):
        nodes, tail = [], None
        while True:
            self.skip_seps()
            t = self.peek()
            if t[0] == "eof":
                break
            start = self.i if self.tok is None else max(0, self.i - len(self.tok[2]) if self.tok[0] == "w" else self.i)
            try:
                nodes.append(self.parse_andor())
                t = self.peek()
                if t[0] == "o" and t[1] in (";", "&"):
                    self.take()
                elif t[0] not in ("nl", "eof"):
                    raise ParseError("unexpected %r" % (t[:2],))
            except ParseError as exc:
                tail = (str(exc), start)
                break
        return nodes, tail

    def parse_seq(self, stop_words, stop_ops):
        nodes = []
        while True:
            self.skip_seps()
            t = self.peek()
            if t[0] == "eof":
                break
            if t[0] == "o":
                if t[1] in stop_ops:
                    break
                if t[1] in (")", ";;", ";&", ";;&"):
                    raise ParseError("unexpected " + t[1])
            elif t[0] == "w":
                w = self.plain(t)
                if w is not None and w in stop_words:
                    break
                if w in ("then", "fi", "do", "done", "esac", "elif", "else") and w not in stop_words:
                    raise ParseError("unexpected " + w)
            nodes.append(self.parse_andor())
            t = self.peek()
            if t[0] == "o" and t[1] in (";", "&"):
                self.take()
            elif t[0] not in ("nl", "eof") and not (t[0] == "o" and t[1] in stop_ops) \
                    and not (t[0] == "w" and self.plain(t) in stop_words):
                raise ParseError("unexpected %r" % (t[:2],))
        return nodes

    def parse_andor(self):
        left = self.parse_pipeline()
        while True:
            t = self.peek()
            if t[0] == "o" and t[1] in ("&&", "||"):
                self.take()
                self.skip_seps(True)
                right = self.parse_pipeline()
                left = ("and" if t[1] == "&&" else "or", left, right)
            else:
                return left

    def parse_pipeline(self):
        neg = False
        t = self.peek()
        while self.is_word(t, "!") or self.is_word(t, "time") or self.is_word(t, "coproc"):
            if self.is_word(t, "!"):
                neg = not neg
            self.take()
            t = self.peek()
            if self.is_word(t, "-p"):
                self.take()
                t = self.peek()
        first = self.parse_command()
        items = [first]
        while True:
            t = self.peek()
            if t[0] == "o" and t[1] in ("|", "|&"):
                self.take()
                self.skip_seps(True)
                items.append(self.parse_command())
            else:
                break
        if len(items) == 1 and not neg:
            return first
        return ("pipe", items, neg)

    def redirs_after(self, node):
        redirs = []
        while True:
            t = self.peek()
            if t[0] == "o" and t[1] in REDIR_OPS:
                redirs.append(self.parse_redir())
            else:
                break
        return ("redir", node, redirs) if redirs else node

    def parse_redir(self):
        t = self.take()
        op, fd = t[1], t[2]
        target = self.take()
        if target[0] != "w":
            raise ParseError("redirect target")
        if op in ("<<", "<<-"):
            raw = target[2]
            quoted = any(p[0] == "t" and p[2] for p in target[1]) or "\\" in raw or "'" in raw or '"' in raw
            delim = "".join(p[1] for p in target[1] if p[0] == "t")
            h = Heredoc(delim, quoted, op == "<<-")
            self.pending.append(h)
            return ("r", fd, op, None, h)
        return ("r", fd, op, target[1], None)

    def parse_command(self):
        t = self.peek()
        if t[0] == "o":
            if t[1] == "(":
                self.take()
                if self.s.startswith("(", self.i):
                    return self.parse_arith_cmd()
                body = self.parse_seq((), (")",))
                self.expect_op(")")
                return self.redirs_after(("subshell", body))
            if t[1] in REDIR_OPS:
                return self.parse_simple()
            raise ParseError("unexpected " + t[1])
        if t[0] != "w":
            raise ParseError("expected command")
        w = self.plain(t)
        if w == "{":
            self.take()
            body = self.parse_seq(("}",), ())
            self.expect_word("}")
            return self.redirs_after(("group", body))
        if w == "if":
            self.take()
            return self.redirs_after(self.parse_if())
        if w in ("while", "until"):
            self.take()
            cond = self.parse_seq(("do",), ())
            self.expect_word("do")
            body = self.parse_seq(("done",), ())
            self.expect_word("done")
            return self.redirs_after(("while", cond, body, w == "until"))
        if w in ("for", "select"):
            self.take()
            return self.redirs_after(self.parse_for())
        if w == "case":
            self.take()
            return self.redirs_after(self.parse_case())
        if w == "[[":
            self.take()
            return self.redirs_after(self.parse_dbracket())
        if w == "function":
            self.take()
            name_tok = self.take()
            name = self.plain(name_tok)
            if name is None:
                raise ParseError("function name")
            t2 = self.peek()
            if t2[0] == "o" and t2[1] == "(":
                self.take()
                self.expect_op(")")
            return self.func_body(name)
        return self.parse_simple()

    def expect_op(self, op):
        t = self.take()
        if t[0] != "o" or t[1] != op:
            raise ParseError("expected " + op)

    def expect_word(self, word):
        self.skip_seps()
        t = self.take()
        if not self.is_word(t, word):
            raise ParseError("expected " + word)

    def parse_arith_cmd(self):
        s = self.s
        start = self.i + 1
        depth, j = 0, start
        while j < self.n:
            c = s[j]
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0 and s.startswith(")", j + 1):
                    break
                depth -= 1
            j += 1
        else:
            raise ParseError("arith")
        text = s[start:j]
        self.i = j + 2
        self.tok = None
        return ("arith", self.sub(text).parts("d", ""))

    def parse_if(self):
        arms, other = [], None
        while True:
            cond = self.parse_seq(("then",), ())
            self.expect_word("then")
            body = self.parse_seq(("elif", "else", "fi"), ())
            arms.append((cond, body))
            self.skip_seps()
            t = self.take()
            w = self.plain(t)
            if w == "elif":
                continue
            if w == "else":
                other = self.parse_seq(("fi",), ())
                self.expect_word("fi")
                break
            if w == "fi":
                break
            raise ParseError("if")
        return ("if", arms, other)

    def parse_for(self):
        t = self.peek()
        if t[0] == "o" and t[1] == "(":
            self.take()
            if self.s.startswith("(", self.i):
                self.i += 1
                start = self.i
                depth, j = 0, start
                while j < self.n:
                    c = self.s[j]
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        if depth == 0 and self.s.startswith(")", j + 1):
                            break
                        depth -= 1
                    j += 1
                else:
                    raise ParseError("for arith")
                self.i = j + 2
                self.tok = None
                self.skip_seps()
                self.expect_word("do")
                body = self.parse_seq(("done",), ())
                self.expect_word("done")
                return ("for", None, None, body)
            raise ParseError("for")
        name = self.plain(self.take())
        if name is None:
            raise ParseError("for name")
        words = None
        self.skip_seps(True)
        t = self.peek()
        if self.is_word(t, "in"):
            self.take()
            words = []
            while True:
                t = self.peek()
                if t[0] == "w":
                    words.append(self.take()[1])
                else:
                    break
        self.skip_seps()
        self.expect_word("do")
        body = self.parse_seq(("done",), ())
        self.expect_word("done")
        return ("for", name, words, body)

    def parse_case(self):
        t = self.take()
        if t[0] != "w":
            raise ParseError("case word")
        subject = t[1]
        self.skip_seps(True)
        if not self.is_word(self.take(), "in"):
            raise ParseError("case in")
        arms = []
        while True:
            self.skip_seps()
            t = self.peek()
            if self.is_word(t, "esac"):
                self.take()
                break
            if t[0] == "eof":
                raise ParseError("case eof")
            if t[0] == "o" and t[1] == "(":
                self.take()
            pats = []
            while True:
                tt = self.take()
                if tt[0] != "w":
                    raise ParseError("case pattern")
                pats.append(tt[1])
                t2 = self.take()
                if t2[0] == "o" and t2[1] == "|":
                    continue
                if t2[0] == "o" and t2[1] == ")":
                    break
                raise ParseError("case pattern end")
            body = self.parse_seq(("esac",), (";;", ";&", ";;&"))
            t3 = self.peek()
            term = ";;"
            if t3[0] == "o" and t3[1] in (";;", ";&", ";;&"):
                term = t3[1]
                self.take()
            arms.append((pats, body, term))
        return ("case", subject, arms)

    def parse_dbracket(self):
        words = []
        while True:
            t = self.take()
            if t[0] == "eof":
                raise ParseError("[[")
            if t[0] == "w":
                if self.is_word(t, "]]"):
                    break
                words.append(t[1])
            elif t[0] == "nl":
                continue
        return ("dbr", words)

    def parse_simple(self):
        assigns, words, redirs, raws = [], [], [], []
        first_plain = None
        while True:
            t = self.peek()
            if t[0] == "o":
                if t[1] in REDIR_OPS:
                    redirs.append(self.parse_redir())
                    continue
                if t[1] == "(" and not words and not assigns and first_plain is not None:
                    break
                break
            if t[0] != "w":
                break
            if not words:
                a = self.as_assign(t[1])
                if a is not None:
                    self.take()
                    assigns.append(a)
                    raws.append(t[2])
                    continue
            self.take()
            words.append(t[1])
            raws.append(t[2])
            if len(words) == 1:
                first_plain = self.plain(t)
                t2 = self.peek()
                if first_plain is not None and t2[0] == "o" and t2[1] == "(" and not assigns and not redirs:
                    mark = (self.i, self.tok)
                    self.take()
                    t3 = self.peek()
                    if t3[0] == "o" and t3[1] == ")":
                        self.take()
                        return self.func_body(first_plain)
                    raise ParseError("function def")
        if not words and not assigns and not redirs:
            raise ParseError("empty command")
        return ("s", assigns, words, redirs, " ".join(raws))

    def as_assign(self, parts):
        if not parts:
            return None
        first = parts[0]
        if first[0] != "t" or first[2]:
            return None
        m = ASSIGN_RE.match(first[1])
        if not m:
            return None
        rest = first[1][m.end():]
        value = ([("t", rest, False)] if rest else []) + list(parts[1:])
        return (m.group(1), m.group(2), m.group(3) == "+", self.assign_tilde(value))

    @staticmethod
    def assign_tilde(value):
        out = []
        for k, p in enumerate(value):
            if p[0] != "t" or p[2] or "~" not in p[1]:
                out.append(p)
                continue
            text, last = p[1], k == len(value) - 1
            buf, i = [], 0
            while i < len(text):
                if text[i] == "~" and ((i == 0 and k == 0) or text[i - 1] == ":"):
                    m = TILDE_PFX.match(text, i)
                    if m and (m.end() < len(text) or last):
                        if buf:
                            out.append(("t", "".join(buf), False))
                            buf = []
                        out.append(("tilde", m.group(1)))
                        i = m.end()
                        continue
                buf.append(text[i])
                i += 1
            if buf:
                out.append(("t", "".join(buf), False))
        return out

    def parts(self, ctx, term):
        s, n = self.s, self.n
        out, buf = [], []
        quoted = ctx in ("d", "h")
        rx = run_regex(ctx, term)

        def flush():
            if buf:
                out.append(("t", "".join(buf), quoted))
                buf.clear()

        while self.i < n:
            self.tick()
            c = s[self.i]
            if ctx == "w":
                if c in " \t\n|&;()":
                    if c == "(" and not out and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\+?=", "".join(buf)) is not None:
                        flush()
                        self.i += 1
                        out.append(self.array_literal())
                        continue
                    break
                if c in "<>":
                    if s.startswith("(", self.i + 1):
                        flush()
                        out.append(self.proc_sub())
                        continue
                    break
            elif c in term and ctx != "h":
                break
            m = rx.match(s, self.i)
            if m and m.end() > self.i:
                buf.append(m.group(0))
                self.i = m.end()
                continue
            if c == "\\":
                if self.i + 1 >= n:
                    buf.append("\\")
                    self.i += 1
                    continue
                e = s[self.i + 1]
                if e == "\n":
                    self.i += 2
                    continue
                if ctx in ("d", "h"):
                    if e in '$`\\' or (e == '"' and ctx == "d") or (e == "}" and "}" in term):
                        buf.append(e)
                    else:
                        buf.append("\\" + e)
                    self.i += 2
                    continue
                flush()
                out.append(("t", e, True))
                self.i += 2
                continue
            if c == "'" and ctx in ("w", "p"):
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise ParseError("unterminated '")
                flush()
                out.append(("t", s[self.i + 1:j], True))
                self.i = j + 1
                continue
            if c == '"' and ctx in ("w", "p"):
                self.i += 1
                inner = self.parts("d", '"')
                if self.i >= n or s[self.i] != '"':
                    raise ParseError('unterminated "')
                self.i += 1
                flush()
                out.extend(inner or [("t", "", True)])
                continue
            if c == "$":
                flush()
                part = self.dollar(ctx)
                if part is None:
                    buf.append("$")
                    self.i += 1
                else:
                    out.append(part)
                continue
            if c == "`":
                flush()
                out.append(self.backtick(quoted))
                continue
            if c == "~" and ctx in ("w", "p") and not out and not buf:
                m2 = re.compile(r"~([+-](?![A-Za-z0-9_.])|[A-Za-z0-9_.-]*)").match(s, self.i)
                after = m2.end()
                if after >= n or s[after] in "/ \t\n;&|)<>:" or (ctx == "p" and s[after] in term):
                    flush()
                    out.append(("tilde", m2.group(1)))
                    self.i = after
                    continue
            buf.append(c)
            self.i += 1
        flush()
        return out

    def array_literal(self):
        elems = []
        s, n = self.s, self.n
        while True:
            while self.i < n and s[self.i] in " \t\n":
                self.i += 1
            if self.i >= n:
                raise ParseError("array")
            if s[self.i] == ")":
                self.i += 1
                break
            elems.append(self.parts("w", ""))
        return ("arr", elems)

    def proc_sub(self):
        d = self.s[self.i]
        self.i += 2
        p = self.sub_inline()
        nodes = p.parse_seq((), (")",))
        p.expect_op(")")
        self.i = p.i
        return ("p", nodes, d)

    def sub_inline(self):
        if self.depth + 1 > MAX_DEPTH:
            raise ParseError("depth")
        p = Parser(self.s, self.depth + 1, self.deadline)
        p.i = self.i
        return p

    def dollar(self, ctx):
        s, n = self.s, self.n
        i = self.i
        nxt = s[i + 1] if i + 1 < n else ""
        quoted = ctx in ("d", "h") or (ctx == "p" and False)
        if nxt == "'" and ctx in ("w", "p"):
            j = i + 2
            while j < n and s[j] != "'":
                j += 2 if s[j] == "\\" else 1
            if j >= n:
                raise ParseError("unterminated $'")
            self.i = j + 1
            return ("t", ansi_c(s[i + 2:j]), True)
        if nxt == '"' and ctx in ("w", "p"):
            self.i += 2
            inner = self.parts("d", '"')
            if self.i >= n or s[self.i] != '"':
                raise ParseError('unterminated $"')
            self.i += 1
            return ("seq", inner)
        if nxt == "(":
            if s.startswith("((", i + 1):
                end = self.arith_end(i + 3)
                if end is not None:
                    text = s[i + 3:end]
                    self.i = end + 2
                    return ("a", self.sub(text).parts("d", ""), quoted)
            self.i = i + 2
            p = self.sub_inline()
            nodes = p.parse_seq((), (")",))
            p.expect_op(")")
            self.i = p.i
            return ("c", nodes, quoted)
        if nxt == "{":
            try:
                return self.param(ctx)
            except ParseError as exc:
                if str(exc).startswith("bad substitution"):
                    self.i = i
                    return None
                raise
        if nxt and (nxt.isalpha() or nxt == "_"):
            m = NAME_RE.match(s, i + 1)
            self.i = m.end()
            return ("v", m.group(0), None, None, quoted, None, None)
        if nxt and nxt.isdigit():
            self.i = i + 2
            return ("v", nxt, None, None, quoted, None, None)
        if nxt and nxt in SPECIAL_VARS:
            self.i = i + 2
            return ("v", nxt, None, None, quoted, None, None)
        return None

    def arith_end(self, start):
        s, n = self.s, self.n
        depth, j = 0, start
        while j < n:
            c = s[j]
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    return j if s.startswith(")", j + 1) else None
                depth -= 1
            j += 1
        return None

    def backtick(self, quoted):
        s, n = self.s, self.n
        j = self.i + 1
        buf = []
        while j < n and s[j] != "`":
            if s[j] == "\\" and j + 1 < n and (s[j + 1] in "$`\\" or (quoted and s[j + 1] == '"')):
                buf.append(s[j + 1])
                j += 2
            else:
                buf.append(s[j])
                j += 1
        if j >= n:
            raise ParseError("unterminated `")
        self.i = j + 1
        p = self.sub("".join(buf))
        return ("c", p.parse_all(), quoted)

    def param(self, ctx):
        s, n = self.s, self.n
        quoted = ctx in ("d", "h")
        i = self.i + 2
        pre = None
        if i < n and s[i] == "!" and i + 1 < n and s[i + 1] != "}":
            pre = "!"
            i += 1
        elif i < n and s[i] == "#" and i + 1 < n and s[i + 1] != "}":
            pre = "#"
            i += 1
        m = NAME_RE.match(s, i)
        if m:
            name, i = m.group(0), m.end()
        elif i < n and s[i].isdigit():
            m = re.compile(r"[0-9]+").match(s, i)
            name, i = m.group(0), m.end()
        elif i < n and s[i] in SPECIAL_VARS:
            name, i = s[i], i + 1
        else:
            raise ParseError("bad substitution")
        if pre == "!" and i + 1 < n and s[i] in "*@" and s[i + 1] == "}":
            self.i = i + 2
            return ("v", name, "!" + s[i], None, quoted, None, None)
        sub = None
        if i < n and s[i] == "[":
            j = s.find("]", i)
            if j < 0:
                raise ParseError("subscript")
            sub = s[i + 1:j]
            i = j + 1
        if i < n and s[i] == "}":
            self.i = i + 1
            return ("v", name, pre, None, quoted, sub, None)
        op = None
        for cand in (":-", ":=", ":?", ":+", "##", "%%", "//", "/#", "/%", "^^", ",,", "-", "=", "?", "+", "#", "%", "/",
                     "^", ",", ":", "@"):
            if s.startswith(cand, i):
                op = cand
                break
        if op is None:
            raise ParseError("bad substitution op")
        self.i = i + len(op)
        flavor = "d" if quoted else "p"
        term = "}/" if op.startswith("/") else "}"
        arg = self.parts("p" if op in PATTERN_OPS else flavor, term)
        arg2 = None
        if op.startswith("/") and self.i < n and s[self.i] == "/":
            self.i += 1
            arg2 = self.parts(flavor, "}")
        if self.i >= n or s[self.i] != "}":
            raise ParseError("unterminated ${")
        self.i += 1
        return ("v", name, pre, (op, arg, arg2), quoted, sub, None)

PATTERN_OPS = frozenset(("#", "##", "%", "%%", "/", "//", "/#", "/%", "^", "^^", ",", ",,"))


def parse(text, deadline=None):
    p = Parser(text, 0, deadline)
    return p.parse_toplevel()
