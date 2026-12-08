import os
import posixpath
import re
import lazyre

from shellexpand import DEFAULT_IFS, MAXALT, OPAQUE, Arith, ArithUnknown, ExitShell, ExpandError, glob_match, glob_to_re, has_glob, norm_path
from shellparse import Parser, ansi_c

CAP = 64
BRACE_LIMIT = 512
PLACE = 0xF0000
VOLATILE = frozenset(("$", "!", "RANDOM", "LINENO", "SECONDS", "UID", "EUID", "PPID", "BASH_VERSION", "OSTYPE", "HOSTTYPE",
                      "MACHTYPE", "HOSTNAME", "SHLVL", "BASH", "BASH_SOURCE", "BASH_LINENO", "BASH_ARGV", "BASH_ARGC",
                      "BASH_SUBSHELL", "OPTIND", "HISTCMD", "COMP_CWORD", "COMP_LINE", "COMP_POINT", "DIRSTACK", "GROUPS",
                      "PIPESTATUS", "BASH_VERSINFO"))
UNSET_32 = frozenset(("BASHPID", "EPOCHSECONDS", "EPOCHREALTIME", "SRANDOM", "COLUMNS", "LINES"))
VOLATILE_ARRAYS = frozenset(("BASH_VERSINFO", "BASH_SOURCE", "BASH_LINENO", "BASH_ARGV", "BASH_ARGC", "DIRSTACK", "GROUPS",
                             "PIPESTATUS", "BASH_REMATCH"))
ARITH_ASSIGN = lazyre.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)|(?:\+\+|--)\s*([A-Za-z_][A-Za-z0-9_]*)|([A-Za-z_][A-Za-z0-9_]*)\s*(?:\+\+|--)")
GLOB_ESC = lazyre.compile(r"([\\*?\[\]])")
SEQ = lazyre.compile(r"^(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?$")
CSEQ = lazyre.compile(r"^([A-Za-z])\.\.([A-Za-z])(?:\.\.(-?\d+))?$")
MAX_TEXT = 20000
DEFAULT_OPS = frozenset((":-", "-", ":=", "=", ":?", "?", ":+", "+"))


def esc_glob(text):
    return GLOB_ESC.sub(r"\\\1", text) if text else text


def dedupe(items):
    seen, out = set(), []
    for it in items:
        k = repr(it)
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out


LITERAL_TOKENS = frozenset(("main", "master", "head", "origin", "usr", "etc", "var", "bin", "sbin", "lib", "library", "users",
                            "home", "opt", "applications", "system", "root", "boot", "srv", "mnt", "tmp", "private",
                            "volumes", "dev", "proc", "sys"))
ALNUM_RUN = lazyre.compile(r"[A-Za-z0-9_]+")


def reduce_values(vals):
    import shellwatch
    seen, out = set(), []
    for v in vals:
        toks = ALNUM_RUN.findall(v)
        if len(toks) == 1 and toks[0] == v:
            out.append(v)
            continue
        if shellwatch.scan(v) or any(t.lower() in LITERAL_TOKENS for t in toks):
            out.append(v)
            continue
        k = ALNUM_RUN.sub("a", v)
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def product(a, b):
    if len(a) * len(b) <= CAP:
        return [x + y for x in a for y in b]
    res = [a[0] + y for y in b] + [x + b[0] for x in a[1:]]
    return dedupe(res)[:CAP]


def sequence(body):
    m = SEQ.match(body)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        step = abs(int(m.group(3))) if m.group(3) else 1
        step = step or 1
        width = max(len(m.group(1)) if m.group(1).lstrip("-").startswith("0") and len(m.group(1).lstrip("-")) > 1 else 0,
                    len(m.group(2)) if m.group(2).lstrip("-").startswith("0") and len(m.group(2).lstrip("-")) > 1 else 0)
        if abs(hi - lo) // step > BRACE_LIMIT:
            return None
        rng = range(lo, hi + 1, step) if hi >= lo else range(lo, hi - 1, -step)
        return [str(v).zfill(width) if width else str(v) for v in rng]
    m = CSEQ.match(body)
    if m:
        lo, hi = ord(m.group(1)), ord(m.group(2))
        step = abs(int(m.group(3))) if m.group(3) else 1
        step = step or 1
        rng = range(lo, hi + 1, step) if hi >= lo else range(lo, hi - 1, -step)
        return [chr(v) for v in rng]
    return None


def brace_str(s, budget=None):
    if budget is None:
        budget = [BRACE_LIMIT]
    n = len(s)
    i = 0
    while i < n:
        if s[i] == "{":
            depth, j, commas = 0, i, []
            while j < n:
                c = s[j]
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        break
                elif c == "," and depth == 1:
                    commas.append(j)
                j += 1
            if j < n:
                pre, post = s[:i], s[j + 1:]
                if commas:
                    out, prev = [], i + 1
                    for k in commas + [j]:
                        out.extend(brace_str(pre + s[prev:k] + post, budget))
                        prev = k + 1
                        if len(out) >= budget[0]:
                            return out[:budget[0]]
                    return out
                seq = sequence(s[i + 1:j])
                if seq is not None:
                    out = []
                    for x in seq:
                        out.extend(brace_str(pre + x + post, budget))
                        if len(out) >= budget[0]:
                            return out[:budget[0]]
                    return out
        i += 1
    return [s]


def case_map(text, upper, first_only, pat):
    out = []
    done = False
    for ch in text:
        if done and first_only:
            out.append(ch)
            continue
        if pat is None or glob_match(pat, ch):
            out.append(ch.upper() if upper else ch.lower())
            done = True
        else:
            out.append(ch)
            if first_only:
                done = True
    return "".join(out)


def shquote(s):
    if s and re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", s):
        return s
    return "'" + s.replace("'", "'\\''") + "'"


EV_PATH = lazyre.compile(r"[^\s'\"`;|&)<>]*")
EMPTY_LEAD = frozenset(" \t\n=:;|&()<>'\"`${[")
TILDE_VAL = lazyre.compile(r"(?:(?<=:)|^)~([+-](?![A-Za-z0-9_.])|[A-Za-z0-9_.-]*)(?=/|:|$)")


class Expander:
    def init_exp(self):
        self.ptext = {}

    def parse_dq(self, text):
        r = self.ptext.get(text)
        if r is None:
            r = Parser(text, 1, self.deadline).parts("d", "")
            self.ptext[text] = r
        return r

    def dq_text(self, text, st):
        return self.word_str(self.parse_dq(text), st)[0]

    def sub_key(self, sub, st):
        key = self.dq_text(sub, st)
        if len(key) >= 2 and key[0] == key[-1] and key[0] in "\"'":
            key = key[1:-1]
        return key

    def brace_parts(self, parts):
        if not any(p[0] == "t" and not p[2] and "{" in p[1] for p in parts):
            return [parts]
        items, s = [], []
        for p in parts:
            if p[0] == "t" and not p[2]:
                if any(ord(c) >= PLACE for c in p[1]):
                    return [parts]
                s.append(p[1])
            else:
                s.append(chr(PLACE + len(items)))
                items.append(p)
        outs = brace_str("".join(s))
        if len(outs) == 1 and outs[0] == "".join(s):
            return [parts]
        res = []
        for o in outs:
            pl, buf = [], []
            for ch in o:
                k = ord(ch) - PLACE
                if 0 <= k < len(items):
                    if buf:
                        pl.append(("t", "".join(buf), False))
                        buf = []
                    pl.append(items[k])
                else:
                    buf.append(ch)
            if buf:
                pl.append(("t", "".join(buf), False))
            res.append(pl)
        return res

    def chunk_alts(self, parts, st):
        alts = [[]]
        for p in parts:
            pa = self.part_chunks(p, st)
            if len(pa) == 1:
                for a in alts:
                    a.extend(pa[0])
            else:
                alts = product(alts, pa)
        for a in alts:
            self.mark_empty_lead(a)
        return alts

    def mark_empty_lead(self, chunks):
        last = ""
        for i in range(len(chunks) - 1):
            text, mode, cev = chunks[i]
            nxt = chunks[i + 1][0].lstrip("'\"")
            if cev and text == "" and nxt.startswith("/") and (not last or last in EMPTY_LEAD):
                rest = nxt + "".join(" " if m == "s" else t for t, m, _ in chunks[i + 2:])
                key = EV_PATH.match(rest).group().rstrip("/")
                if key and OPAQUE not in key and len(self.rules.evpaths) < 256:
                    self.rules.evpaths.update((key, posixpath.normpath(key)))
            last = " " if mode == "s" else (text[-1:] or last)

    def part_chunks(self, p, st):
        k = p[0]
        if k == "t":
            return [[(p[1], "q" if p[2] else "l", False)]]
        if k == "v":
            return self.var_chunks(p, st)
        if k == "c":
            mode = "q" if p[2] else "u"
            res = []
            for o in self.run_capture(p[1], st):
                o = o.replace("\x00", "").rstrip("\n")
                res.append([(o, mode, o == "")])
            return dedupe(res) or [[("", mode, True)]]
        if k == "a":
            mode = "q" if p[2] else "u"
            return dedupe([[(self.arith_text(t, st), mode, False)] for t in self.word_str(p[1], st)])
        if k == "tilde":
            return [[(self.tilde(p[1], st), "q", False)]]
        if k == "seq":
            return self.chunk_alts(p[1], st)
        if k == "p":
            return [[(self.procsub(p, st), "q", False)]]
        return [[("", "q", False)]]

    def tilde_val(self, text, st):
        if "~" not in text:
            return text
        return TILDE_VAL.sub(lambda m: self.tilde(m.group(1), st), text)

    def tilde(self, user, st):
        if user == "":
            h = st.get("HOME")
            return h[0] if h else "~"
        if user == "+":
            return st.cwd
        if user == "-":
            return st.oldpwd
        if user == os.environ.get("USER", "\0"):
            h = st.get("HOME")
            return h[0] if h else "~" + user
        return "~" + user

    def ifs(self, st):
        v = st.v.get("IFS")
        return v[0] if v else (" \t\n" if v is None else "")

    def ifs_split(self, text, ifs):
        if ifs == " \t\n":
            pieces = re.split(r"[ \t\n]+", text)
            lead = bool(pieces) and pieces[0] == "" and text != ""
            trail = bool(pieces) and pieces[-1] == "" and text != ""
            pieces = [p for p in pieces if p]
            return pieces, lead, trail
        if not ifs:
            return [text], False, False
        ws = "".join(c for c in ifs if c in " \t\n")
        nw = "".join(c for c in ifs if c not in " \t\n")
        wsx = "[" + re.escape(ws) + "]*" if ws else ""
        if nw:
            rx = re.compile(wsx + "[" + re.escape(nw) + "]" + wsx + (("|[" + re.escape(ws) + "]+") if ws else ""))
        else:
            rx = re.compile("[" + re.escape(ws) + "]+")
        pieces = rx.split(text)
        head = rx.match(text) if text else None
        lead = head is not None and head.end() > 0
        trail = False
        if pieces and pieces[-1] == "":
            pieces.pop()
            trail = True
        if lead and pieces and pieces[0] == "" and not any(c in nw for c in head.group(0)):
            pieces.pop(0)
        return pieces, lead, trail

    def assemble(self, chunks, st):
        ifs = self.ifs(st)
        fields = []
        val, pat = [], []
        state = {"ev": False, "ex": False}

        def flush():
            if state["ex"]:
                v = "".join(val)
                fields.append((v, "".join(pat), state["ev"]))
            val.clear()
            pat.clear()
            state["ex"] = False
            state["ev"] = False

        for text, mode, cev in chunks:
            if cev:
                state["ev"] = True
            if mode == "s":
                flush()
            elif mode == "q":
                val.append(text)
                pat.append(esc_glob(text))
                state["ex"] = True
            elif mode == "l":
                val.append(text)
                pat.append(text)
                state["ex"] = True
            else:
                if not text:
                    continue
                pieces, lead, trail = self.ifs_split(text, ifs)
                if lead and state["ex"]:
                    flush()
                    if pieces and pieces[0] == "":
                        pieces = pieces[1:]
                if not pieces:
                    if state["ex"]:
                        flush()
                    state["ev"] = True
                    continue
                for idx, pc in enumerate(pieces):
                    if idx:
                        flush()
                    val.append(pc)
                    pat.append(pc)
                    state["ex"] = True
                if trail:
                    flush()
        flush()
        return fields

    def globbed(self, fields, st):
        if "noglob" in st.opts:
            return [(v, ev) for v, pat, ev in fields]
        out = []
        for v, pat, ev in fields:
            if (pat != v or has_glob(v)) and has_glob(pat) and re.search(r"(?<!\\)[*?\[]", pat):
                m = self.glob(pat, st)
                if m:
                    out.extend((x, ev) for x in m)
                    continue
                if "shopt:nullglob" in st.opts:
                    continue
            out.append((v, ev))
        return out

    def glob(self, pat, st):
        self.tick(8)
        absolute = pat.startswith("/")
        comps = [c for c in pat.split("/") if c != ""]
        bases = ["/"] if absolute else [""]
        for ci, comp in enumerate(comps):
            last = ci == len(comps) - 1
            nxt = []
            if not (re.search(r"(?<!\\)[*?\[]", comp)):
                lit = re.sub(r"\\(.)", r"\1", comp)
                for b in bases:
                    nxt.append(b + ("/" if b not in ("", "/") else "") + lit if b not in ("",) else lit)
                    if b == "/":
                        nxt[-1] = "/" + lit
                bases = nxt
                continue
            try:
                rx = glob_to_re(comp, nocase="shopt:nocaseglob" in st.opts)
            except Exception:
                return []
            for b in bases:
                d = norm_path(st.cwd, b) if b else st.cwd
                for name in self.listdir(d):
                    if name.startswith(".") and not comp.startswith("."):
                        continue
                    if rx.match(name):
                        nxt.append(((b + "/" + name) if b not in ("", "/") else (("/" + name) if b == "/" else name)))
                if len(nxt) > 512:
                    break
            bases = nxt[:512]
        res = []
        for b in bases:
            p = b if b else ""
            if not p:
                continue
            full = norm_path(st.cwd, p)
            if self.exists(full):
                res.append(p)
        return sorted(res)

    def word_fields(self, parts, st):
        res = [()]
        for pl in self.brace_parts(parts):
            alts = []
            for chunks in self.chunk_alts(pl, st):
                alts.append(tuple(self.globbed(self.assemble(chunks, st), st)))
            alts = dedupe(alts)[:MAXALT] or [()]
            res = dedupe([r + a for r in res for a in alts])[:MAXALT]
        return res or [()]

    def word_str(self, parts, st):
        res = []
        for chunks in self.chunk_alts(parts, st):
            segs = []
            for text, mode, cev in chunks:
                segs.append(" " if mode == "s" else text)
            res.append("".join(segs))
        return dedupe(res)[:MAXALT] or [""]

    def word_pat(self, parts, st):
        res = []
        for chunks in self.chunk_alts(parts, st):
            segs = []
            for text, mode, cev in chunks:
                segs.append(" " if mode == "s" else esc_glob(text) if mode == "q" else text)
            res.append("".join(segs))
        return dedupe(res)[:MAXALT] or [""]

    def arith_text(self, text, st):
        if OPAQUE in text:
            self.arith_taint(text, st)
            return OPAQUE
        try:
            return str(self.arith_int(text, st))
        except ArithUnknown:
            self.arith_taint(text, st)
            return OPAQUE
        except (RecursionError, OverflowError):
            self.arith_taint(text, st)
            return OPAQUE
        except (ValueError, ZeroDivisionError):
            raise ExpandError("arith")

    def arith_taint(self, text, st):
        for m in ARITH_ASSIGN.finditer(text):
            name = next(g for g in m.groups() if g)
            st.setv(name, (OPAQUE,))

    def arith_int(self, text, st, depth=0):
        if depth > 4:
            raise ValueError("deep")

        def getter(name):
            v = self.scalar_vals(name, st)
            if not v:
                return 0
            if len(v) > 1 and len(set(v)) > 1:
                raise ArithUnknown("multi")
            t = v[0]
            if t == "":
                return 0
            if OPAQUE in t:
                raise ArithUnknown("opaque")
            try:
                return Arith.num(t.strip())
            except ValueError:
                return self.arith_int(t, st, depth + 1)

        def setter(name, val):
            st.setv(name, (str(val),))

        return Arith(text, st, getter, setter).run()

    def scalar_vals(self, name, st):
        if name == "0":
            return ("bash", OPAQUE) if st.arg0 is None else (st.arg0,)
        if name == "BASH_COMMAND":
            return st.v["BASH_COMMAND"] if name in st.v else ("",)
        if name == "-":
            return ("hB", "hBx", "himBH")
        if name in VOLATILE:
            return (OPAQUE,)
        if name in UNSET_32:
            return st.v[name] if name in st.v else ("", OPAQUE)
        if name == "#":
            return (str(len(st.pos)),)
        if name == "?":
            return ("0",) if st.status is True else ("1",) if st.status is False else ("0", "1")
        if name.isdigit() and name != "0":
            i = int(name)
            return (st.pos[i - 1],) if 0 < i <= len(st.pos) else None
        r = st.get(name)
        if r is None and name == "IFS":
            return (DEFAULT_IFS,)
        return r

    def array_items(self, name, st):
        if name in ("@", "*"):
            return list(st.pos)
        a = st.arr.get(name)
        if a is None and name in VOLATILE_ARRAYS:
            return [OPAQUE]
        if a is None:
            v = st.get(name)
            return [tuple(v)] if v is not None else []
        return [a[k] for k in self.arr_keys(a)]

    @staticmethod
    def array_variants(items):
        variants = [[]]
        for it in items:
            alts = it if isinstance(it, tuple) else (it,)
            if len(variants) * len(alts) > MAXALT:
                alts = (OPAQUE,)
            variants = [v + [x] for v in variants for x in alts]
        return variants

    @staticmethod
    def arr_keys(a):
        def key(k):
            try:
                return (0, int(k), "")
            except ValueError:
                return (1, 0, k)

        return sorted(a, key=key)

    def lookup(self, name, pre, sub, st):
        if pre == "!":
            if sub in ("@", "*"):
                a = st.arr.get(name)
                if a is None:
                    a = {"0": ""} if self.scalar_vals(name, st) is not None else {}
                return [(sub, list(self.arr_keys(a)), True)]
            base = self.lookup(name, None, sub, st)
            outs = []
            for kind, data, isset in base:
                if kind != "s":
                    outs.append(("s", "", False))
                    continue
                ref = data
                m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)(?:\[([^\]]*)\])?", ref)
                if m:
                    outs.extend(self.lookup(m.group(1), None, m.group(2), st))
                elif ref in VOLATILE or ref in UNSET_32 or ref.isdigit() or ref in ("#", "?", "@", "*"):
                    outs.extend(self.lookup(ref, None, None, st))
                else:
                    outs.append(("s", "", False))
            return outs or [("s", "", False)]
        if sub is not None:
            if sub in ("@", "*"):
                return [(sub, v, True) for v in self.array_variants(self.array_items(name, st))]
            if name in st.assoc:
                key = self.sub_key(sub, st)
            else:
                text = self.dq_text(sub, st) if "$" in sub or "`" in sub else sub
                if OPAQUE in text:
                    return [("s", OPAQUE, True)]
                try:
                    key = str(self.arith_int(text, st))
                except ArithUnknown:
                    return [("s", OPAQUE, True)]
                except (ValueError, RecursionError, ZeroDivisionError, OverflowError):
                    key = "0"
            a = st.arr.get(name)
            if a is not None:
                if key.lstrip("-").isdigit() and int(key) < 0 and name not in st.assoc:
                    ks = self.arr_keys(a)
                    idx = len(ks) + int(key)
                    key = ks[idx] if 0 <= idx < len(ks) else "\0"
                if key in a:
                    el = a[key]
                    return [("s", x, True) for x in (el if isinstance(el, tuple) else (el,))]
                return [("s", "", False)]
            if name in VOLATILE_ARRAYS:
                return [("s", OPAQUE, True)]
            if key == "0":
                v = self.scalar_vals(name, st)
                if v is not None:
                    return [("s", x, True) for x in v]
            return [("s", "", False)]
        if name in ("@", "*"):
            return [(name, list(st.pos), True)]
        v = self.scalar_vals(name, st)
        if v is None:
            return [("s", "", False)]
        if name in UNSET_32 and name not in st.v:
            return [("s", "", False), ("s", OPAQUE, True)]
        return [("s", x, True) for x in v]

    def var_chunks(self, p, st):
        name, pre, op, quoted, sub = p[1], p[2], p[3], p[4], p[5]
        if pre in ("!*", "!@"):
            names = sorted(k for k in set(st.v) | set(st.arr) if k.startswith(name))
            vals = [(pre[1], names, True)]
        else:
            vals = self.lookup(name, "!" if pre == "!" else None, sub, st)
        if pre == "#":
            res = []
            for kind, data, isset in vals:
                res.append(("s", OPAQUE if kind == "s" and OPAQUE in data else str(len(data)), True))
            vals = res
        if op is not None:
            out = []
            for v in vals:
                out.extend(self.apply_op(op[0], (op[1], op[2]), v, name, sub, st))
            vals = out
        mode = "q" if quoted else "u"
        res = []
        ifs = self.ifs(st)
        for kind, data, isset in vals:
            if kind == "s":
                res.append([(data, mode, data == "")])
            elif not data:
                res.append([("", "u", True)])
            elif kind == "*" and quoted:
                sep = ifs[:1] if ifs else ""
                res.append([(sep.join(data), "q", False)])
            elif kind == "*":
                res.append([(" ".join(data), "u", False)])
            else:
                chunks = []
                for i, el in enumerate(data):
                    if i:
                        chunks.append(("", "s", False))
                    chunks.append((el, mode, el == ""))
                res.append(chunks)
        return dedupe(res) or [[("", mode, True)]]

    def pat_regex(self, pat, anchored):
        try:
            return glob_to_re(pat, anchored)
        except Exception:
            return None

    def apply_op(self, op, args, v, name, sub, st):
        kind, data, isset = v
        if op in DEFAULT_OPS:
            return self.op_default(op, args, v, name, st)
        if kind == "s":
            return self.op_string(op, args, v, name, sub, st)
        if op == ":":
            return self.op_substr(args, v, name, st)
        outs = []
        for el in data:
            for r in self.op_string(op, args, ("s", el, True), name, sub, st):
                outs.append(r[1])
        return [(kind, outs, True)]

    def op_default(self, op, args, v, name, st):
        kind, data, isset = v
        colon = op.startswith(":")
        base = op[-1]
        empty = (not isset) or (colon and (data == "" if kind == "s" else not data))
        if base in ("-", "="):
            if empty:
                outs = [("s", x, True) for x in self.word_str(args[0], st)]
                if base == "=":
                    st.setv(name, [o[1] for o in outs])
                return outs
            return [v]
        if base == "+":
            if empty:
                return [("s", "", True)]
            return [("s", x, True) for x in self.word_str(args[0], st)]
        if base == "?" and empty:
            raise ExitShell(1)
        return [v]

    def op_string(self, op, args, v, name, sub, st):
        kind, data, isset = v
        parts, parts2 = args
        if OPAQUE in data or len(data) > MAX_TEXT:
            if op in ("@",):
                return [("s", OPAQUE, True)]
            return [("s", OPAQUE, True)]
        if op in ("#", "##", "%", "%%"):
            outs = []
            for pat in self.word_pat(parts, st):
                rx = self.pat_regex(pat, True)
                if rx is None:
                    outs.append(data)
                    continue
                n = len(data)
                res = data
                if op == "#":
                    for i in range(0, n + 1):
                        if rx.match(data[:i]):
                            res = data[i:]
                            break
                elif op == "##":
                    for i in range(n, -1, -1):
                        if rx.match(data[:i]):
                            res = data[i:]
                            break
                elif op == "%":
                    for i in range(n, -1, -1):
                        if rx.match(data[i:]):
                            res = data[:i]
                            break
                else:
                    for i in range(0, n + 1):
                        if rx.match(data[i:]):
                            res = data[:i]
                            break
                outs.append(res)
            return [("s", o, True) for o in dedupe(outs)]
        if op in ("/", "//", "/#", "/%"):
            outs = []
            reps = self.word_str(parts2, st) if parts2 is not None else [""]
            for pat in self.word_pat(parts, st):
                if pat == "":
                    outs.append(data)
                    continue
                rx = self.pat_regex(pat, False)
                if rx is None:
                    outs.append(data)
                    continue
                for rep in reps:
                    if op == "/#":
                        m = self.pat_regex(pat, False).match(data)
                        outs.append(rep + data[m.end():] if m and m.end() > 0 else data)
                    elif op == "/%":
                        rx2 = glob_to_re(pat, False)
                        res = data
                        for i in range(0, len(data) + 1):
                            m = re.fullmatch(rx2.pattern, data[i:], re.S)
                            if m:
                                res = data[:i] + rep
                                break
                        outs.append(res)
                    elif op == "//":
                        pos, buf = 0, []
                        for m in rx.finditer(data):
                            if m.end() == m.start():
                                continue
                            buf.append(data[pos:m.start()])
                            buf.append(rep)
                            pos = m.end()
                        buf.append(data[pos:])
                        outs.append("".join(buf))
                    else:
                        m = rx.search(data)
                        while m is not None and m.end() == m.start():
                            m = rx.search(data, m.end() + 1) if m.end() < len(data) else None
                        outs.append(data[:m.start()] + rep + data[m.end():] if m else data)
            return [("s", o, True) for o in dedupe(outs)]
        if op in ("^^", "^", ",,", ","):
            pats = self.word_pat(parts, st) if parts else [None]
            outs = [case_map(data, op[0] == "^", len(op) == 1, p or None) for p in pats]
            return [("s", o, True) for o in dedupe(outs)]
        if op == ":":
            return self.op_substr(args, v, name, st)
        if op == "@":
            tr = "".join(self.word_str(parts, st)[:1])
            if tr == "Q":
                return [("s", "'" + data.replace("'", "'\\''") + "'", True)]
            if tr == "U":
                return [("s", data.upper(), True)]
            if tr == "L":
                return [("s", data.lower(), True)]
            if tr == "u":
                return [("s", data[:1].upper() + data[1:], True)]
            if tr == "E":
                return [("s", ansi_c(data), True)]
            if tr in ("a", "K", "k"):
                return [("s", "", True)]
            return [("s", OPAQUE, True)]
        return [v]

    def op_substr(self, args, v, name, st):
        kind, data, isset = v
        parts = args[0]
        texts = self.word_str(parts, st)
        outs = []
        for t in texts:
            off_s, _, len_s = t.partition(":")
            try:
                off = self.arith_int(off_s, st) if off_s.strip() else 0
                ln = self.arith_int(len_s, st) if len_s.strip() else None
            except (ValueError, RecursionError, ZeroDivisionError, OverflowError):
                outs.append(("s", OPAQUE, True))
                continue
            if kind == "s":
                if OPAQUE in data:
                    outs.append(("s", OPAQUE, True))
                    continue
                s = off if off >= 0 else max(len(data) + off, 0)
                if ln is None:
                    outs.append(("s", data[s:], True))
                elif ln >= 0:
                    outs.append(("s", data[s:s + ln], True))
                else:
                    outs.append(("s", data[s:len(data) + ln], True))
            else:
                items = list(data)
                if name in ("@", "*") and not name == "0":
                    items = ["bash"] + items if off == 0 and False else items
                s = off if off >= 0 else max(len(items) + off, 0)
                if name in ("@", "*") and off > 0:
                    s = off - 1
                sl = items[s:] if ln is None else items[s:s + ln] if ln >= 0 else items[s:len(items) + ln]
                outs.append((kind, sl, True))
        return dedupe(outs)
