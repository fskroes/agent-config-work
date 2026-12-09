import itertools
import os
import posixpath
import re

import shellinterp
from shellbuiltin import Builtins, BUILTINS, WRAPPERS, SHELLS, consumes_stdin, output_operands, split_output
from shellcall import Call, MAX_ALTS, MAX_OUT, cat, union
from shellexpand import (OPAQUE, MAXALT, Abort, ArithUnknown, Budget, ExitShell, ExpandError, Inp, LoopCtl, ReturnFn, St, glob_match, has_glob,
                         norm_path)
from shellparse import Deadline, ParseError, clock, decl_tilde, parse
from shellrules import STUBS, Rules, resolve_git
from shellutils import INERT_OUT, util
from shellword import Expander, dedupe, reduce_values, shquote

CANDIDATES = ("git", "gh", "rm", "kubectl", "wrangler", "fly", "vercel", "security", "ssh")
PASSTHRU = frozenset(("echo", "printf", "cat", "basename", "dirname", "head", "tail", "pwd", "tee"))
NO_CREATE = frozenset(("rm", "ssh", "kubectl", "security", "wrangler", "fly", "flyctl", "vercel", "systemctl", "launchctl", "pm2",
                       "sudo", "doas", "ls", "pwd", "stat", "file", "du", "df", "diff", "cmp", "ps", "realpath", "readlink"))
GIT_NO_CREATE = frozenset(("status", "log", "diff", "show", "add", "commit", "push", "branch", "rev-parse", "ls-files", "remote",
                           "config", "tag", "fetch", "blame", "describe", "grep", "check-ignore", "ls-remote", "cat-file",
                           "rev-list", "symbolic-ref", "for-each-ref"))


FD_PATH = re.compile(r"/(?:dev|proc/self)/fd/(\d+)/?$")


def may_create_dirs(name, args):
    if name == "git":
        skip = False
        for a in args:
            if skip:
                skip = False
            elif a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
                skip = True
            elif not a.startswith("-"):
                return a not in GIT_NO_CREATE
        return False
    if name == "gh":
        return any(a in ("clone", "checkout", "download", "fork") for a in args)
    return name not in NO_CREATE


class CtxProxy:
    def __init__(self, ctx, ip):
        self.__dict__["ctx"] = ctx
        self.__dict__["ip"] = ip

    def __getattr__(self, name):
        return getattr(self.__dict__["ctx"], name)

    def read(self, path, cwd):
        return self.__dict__["ip"].ctx_read(path, cwd)

    def written_secrets(self):
        secret = self.__dict__["ctx"].g.SECRET_FILES
        return [p for p in self.__dict__["ip"].files if posixpath.basename(p) in secret and not os.path.exists(p)]

    def pr_create(self, args, cwd, stdin):
        ctx = self.__dict__["ctx"]
        ctx.virtual = self.__dict__["ip"].ctx_file
        try:
            return ctx.pr_create(args, cwd, stdin)
        finally:
            ctx.virtual = None


class Result:
    def __init__(self):
        self.hits = []
        self.incomplete = False
        self.tails = []
        self.error = None


def first_status(forks):
    s = {f.status for f in forks}
    return s.pop() if len(s) == 1 else None


def has_sub(parts):
    for p in parts:
        k = p[0]
        if k in ("c", "p", "a"):
            return True
        if k == "v" and p[3] is not None and (has_sub(p[3][1] or []) or has_sub(p[3][2] or [])):
            return True
        if k == "seq" and has_sub(p[1]):
            return True
    return False


class Interp(Expander, Builtins):
    def __init__(self, ctx, home, cwd, deadline, env=None, budget=8000):
        self.ctx = ctx
        self.home = home
        self.deadline = deadline
        self.budget = budget
        self.steps = 0
        self.depth = 0
        self.fan = 0
        self.cur_inp = None
        self.fresh = set()
        self.rules = Rules(CtxProxy(ctx, self), home)
        self.files = {}
        self.dirs = set()
        self.sinks = {}
        self.fdstream = {}
        self.tails = []
        self.incomplete = False
        self.fs_dirty = False
        self.firing = set()
        self.err = []
        self.fd = 60
        self.tmp = 0
        self.parsed = {}
        self.base_env = dict(os.environ) if env is None else dict(env)
        self.base_env.setdefault("HOME", home)
        self.init_exp()
        self.cwd0 = cwd

    def new_state(self, cwd=None):
        st = St(self.home, cwd or self.cwd0)
        for k, v in self.base_env.items():
            if k.startswith("BASH_FUNC") or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
                continue
            st.v[k] = (v,)
            st.exp.add(k)
        st.v["PWD"] = (st.cwd,)
        st.arg0 = None
        return st

    def tick(self, n=1):
        self.steps += n
        if self.steps > self.budget:
            raise Budget()
        if clock() > self.deadline:
            raise Deadline()

    def make_env(self, st, penv):
        if penv and None in penv:
            env = {}
        else:
            env = {k: st.v[k][0] for k in st.exp if k in st.v}
        if penv:
            for k, v in penv.items():
                if k is None:
                    continue
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
        return env

    def child_state(self, st, penv):
        env = self.make_env(st, penv)
        n = St(self.home, st.cwd)
        n.v = {k: (v,) for k, v in env.items()}
        n.v.setdefault("HOME", (self.home,))
        n.v["PWD"] = (st.cwd,)
        n.exp = set(n.v)
        n.funcs = dict(st.funcs)
        n.fextra = dict(st.fextra)
        n.opts = {o for o in st.opts if o.startswith("shopt:")}
        return n

    def norm(self, path, st):
        return norm_path(st.cwd, path)

    def exists(self, path):
        return path in self.files or path in self.dirs or os.path.exists(path)

    def listdir(self, d):
        names = set()
        pre = d.rstrip("/") + "/"
        for p in list(self.files) + list(self.dirs):
            if p.startswith(pre):
                names.add(p[len(pre):].split("/")[0])
        try:
            names.update(os.listdir(d)[:2000])
        except OSError:
            pass
        return sorted(names)

    def read_alts(self, path, st):
        p = self.norm(path, st)
        m = FD_PATH.match(p)
        if m and st.ifds.get(int(m.group(1))) is not None:
            return list(st.ifds[int(m.group(1))])
        if p in ("/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"):
            held = st.ifds.get(0)
            if held is not None:
                return list(held)
            if self.cur_inp is not None:
                return [self.cur_inp.text[self.cur_inp.pos:]]
            return None
        if p in self.files:
            return list(self.files[p])
        if p in self.sinks or p in self.dirs:
            return None
        try:
            if os.path.isfile(p) and os.path.getsize(p) <= MAX_OUT:
                with open(p, "r", encoding="utf-8", errors="surrogateescape") as fh:
                    return [fh.read()]
        except OSError:
            pass
        return None

    def read_file(self, path, st):
        alts = self.read_alts(path, st)
        if alts is None:
            return None
        return alts[0] if len(alts) == 1 else OPAQUE

    def ctx_file(self, path, cwd):
        alts = self.read_alts(path, St(self.home, cwd))
        if alts is None:
            return None
        return "".join(alts)

    def ctx_read(self, path, cwd):
        alts = self.read_alts(path, St(self.home, cwd))
        return "".join(alts) if alts else ""

    def write_file(self, path, text, append, st):
        p = self.norm(path, st)
        if p in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"):
            return
        self.tick()
        sink = self.sinks.get(p)
        if sink is not None:
            f = sink[1].fork()
            try:
                self.run_nodes(sink[0], f, Inp(text))
            except (ExitShell, ReturnFn, LoopCtl):
                pass
            return
        old = self.read_alts(p, st) if append else None
        if old is None:
            old = [""]
        new = [(o + text) if append else text for o in old] if append else [text]
        fresh = p in self.fresh
        self.fresh.discard(p)
        if self.fan and p in self.files and not fresh:
            new = union(self.files[p], new) if len(self.files[p]) < 6 else [OPAQUE]
        self.files[p] = [x if len(x) <= MAX_OUT else OPAQUE for x in new]
        parent = posixpath.dirname(p)
        while parent not in ("", "/"):
            self.dirs.add(parent)
            parent = posixpath.dirname(parent)
        self.rules.note_write(p, "".join(self.files[p]))

    def listing(self, args, st):
        targets = [a for a in args if not a.startswith("-")] or ["."]
        show_all = any(a.startswith("-") and not a.startswith("--") and ("a" in a or "A" in a) for a in args)
        out = []
        for t in targets:
            d = self.norm(t, st)
            if d in self.files and d not in self.dirs and not os.path.isdir(d):
                out.append(t)
                continue
            names = self.listdir(d)
            if len(targets) > 1:
                out.append(t + ":")
            out.extend(n for n in names if show_all or not n.startswith("."))
        return "".join(x + "\n" for x in out)

    def mktemp(self, args):
        self.tmp += 1
        d = "-d" in args
        base = "/tmp/tmp.%06d" % self.tmp
        for a in args:
            if not a.startswith("-") and "X" in a:
                base = re.sub(r"X+$", "%06d" % self.tmp, a)
                if not base.startswith("/"):
                    base = "/tmp/" + base
        if d:
            self.dirs.add(base)
        else:
            self.files[base] = [""]
        return base + "\n"

    def procsub(self, p, st):
        self.fd += 1
        path = "/dev/fd/%d" % self.fd
        if p[2] == "<":
            self.files[path] = self.run_capture(p[1], st)
        else:
            self.sinks[path] = (p[1], st.fork())
        return path

    def read_sub(self, node, st):
        r = node[3][0]
        outs = []
        for t in self.word_str(r[3], st) if r[3] else []:
            alts = None if OPAQUE in t else self.read_alts(t, st)
            outs.extend(alts if alts is not None else [OPAQUE])
        return dedupe(outs)[:MAX_ALTS] or [OPAQUE]

    def run_capture(self, nodes, st):
        if len(nodes) == 1 and nodes[0][0] == "s" and not nodes[0][1] and not nodes[0][2] and len(nodes[0][3]) == 1 \
                and nodes[0][3][0][2] == "<" and nodes[0][3][0][1] in (None, 0):
            return self.read_sub(nodes[0], st)
        f = st.fork()
        self.depth += 1
        try:
            if self.depth > 40:
                self.incomplete = True
                return [OPAQUE]
            f.traps = {}
            try:
                outs = self.run_nodes(nodes, f, self.cur_inp)
            except (ExitShell, ReturnFn, LoopCtl) as e:
                outs = getattr(e, "out", [""])
            self.sub_exit(f)
        finally:
            self.depth -= 1
        return dedupe(outs) or [""]

    def parse_cached(self, text):
        r = self.parsed.get(text)
        if r is None:
            r = parse(text, self.deadline)
            if len(self.parsed) < 256:
                self.parsed[text] = r
        return r

    def run_script(self, text, st, inp, args=None):
        if not text.replace(OPAQUE, "").strip():
            return [""]
        self.tick()
        nodes, tail = self.parse_cached(text)
        if tail is not None:
            self.tails.append(text[tail[1]:])
        if args is not None:
            saved = st.pos
            st.pos = list(args)
        try:
            return self.run_nodes(nodes, st, inp)
        finally:
            if args is not None:
                st.restore_pos(saved)

    def run_nodes(self, nodes, st, inp):
        outs = [""]
        for k, n in enumerate(nodes):
            if st.traps and n[0] in ("for", "case", "arith", "dbr"):
                self.fire_trap(st, "DEBUG", "")
            try:
                o = self.run_node(n, st, inp)
            except (ExitShell, ReturnFn, LoopCtl) as e:
                e.out = cat(outs, getattr(e, "out", [""]))
                raise
            except ExpandError:
                st.status = False
                o = [""]
            tgt = st.fds.get(1) if st.fds else None
            if tgt is not None and tgt != "stdout":
                self.emit_file(tgt, o, st)
                o = [""]
            outs = cat(outs, o)
            if st.traps and st.status is not True:
                self.fire_trap(st, "ERR")
            if st.cwdx and k + 1 < len(nodes):
                try:
                    return cat(outs, self.split_cwd(nodes[k + 1:], st, inp))
                except (ExitShell, ReturnFn, LoopCtl) as e:
                    e.out = cat(outs, getattr(e, "out", [""]))
                    raise
        return outs

    def split_cwd(self, rest, st, inp, cont=None):
        if st.cwdov:
            self.incomplete = True
        pairs = [(st.cwd, st.oldpwd, tuple(st.pos))] + list(st.cwdx)

        def branch(pair):
            def go(f):
                f.cwd, f.oldpwd, pos = pair
                f.pos = list(pos)
                f.cwdx = ()
                return cont(f) if cont else self.run_nodes(rest, f, inp)

            return go

        return self.alts_run(st, [branch(p) for p in pairs])

    def emit_file(self, tgt, outs, st):
        if len(outs) == 1:
            self.write_file(tgt[0], outs[0], tgt[1], st)
            return
        self.fan += 1
        try:
            for o in outs:
                self.write_file(tgt[0], o, True, st)
        finally:
            self.fan -= 1

    def exec_redirs(self, redirs, st):
        for r in redirs:
            fd, op, tparts = r[1], r[2], r[3]
            ts = self.word_str(tparts, st) if tparts else []
            t = ts[0] if ts else ""
            if op in ("<<", "<<-", "<<<", "<", "<>", "<&"):
                self.open_in(r, st, st.ifds)
            elif op in (">", ">>", ">|", "&>", "&>>") and OPAQUE not in t:
                p = self.norm(t, st)
                if p in ("/dev/null", "/dev/stdout", "/dev/stderr"):
                    continue
                if op in (">", ">|", "&>"):
                    self.write_file(p, "", False, st)
                st.fds[1 if fd is None or op.startswith("&") else fd] = (p, True)
            elif op == ">&" and t.isdigit():
                src = 1 if fd is None else fd
                cur = st.fds.get(int(t), "stdout")
                if cur == "stdout":
                    st.fds.pop(src, None) if src == 1 else st.fds.__setitem__(src, "stdout")
                else:
                    st.fds[src] = cur
            elif op == ">&" and t == "-":
                st.fds.pop(1 if fd is None else fd, None)
        st.status = True
        return [""]

    def run_node(self, node, st, inp):
        self.tick()
        prev, self.cur_inp = self.cur_inp, inp
        try:
            return getattr(self, "n_" + node[0])(node, st, inp)
        finally:
            self.cur_inp = prev

    def alts_run(self, st, fns):
        forks, outs, errs = [], [], []
        self.fan += 1
        inp = self.cur_inp
        start = inp.pos if inp is not None else 0
        ends = []
        try:
            for fn in fns:
                f = st.fork()
                if inp is not None:
                    inp.pos = start
                try:
                    o = fn(f)
                    if inp is not None:
                        ends.append(inp.pos)
                    outs.extend(o)
                    forks.append(f)
                except ExitShell as e:
                    outs.extend(getattr(e, "out", [""]))
                    errs.append(e)
                except (ReturnFn, LoopCtl) as e:
                    outs.extend(getattr(e, "out", [""]))
                    forks.append(f)
                    errs.append(e)
        finally:
            self.fan -= 1
        if inp is not None:
            inp.pos = min(ends) if ends else start
        if len(errs) == len(fns):
            err = errs[0]
            err.out = dedupe(outs) or [""]
            raise err
        st.__dict__.update(forks[0].__dict__)
        if len(forks) > 1:
            st.merge(forks[1:])
        return union([], outs) if len(outs) > 1 else (outs or [""])

    def noop(self, f):
        return [""]

    def n_and(self, node, st, inp):
        return self.run_chain(node, st, inp)

    def n_or(self, node, st, inp):
        return self.run_chain(node, st, inp)

    def run_chain(self, node, st, inp):
        items, ops = [], []
        while node[0] in ("and", "or"):
            items.append(node[2])
            ops.append(node[0])
            node = node[1]
        items.append(node)
        items.reverse()
        ops.reverse()
        first = self.run_node(items[0], st, inp)
        return cat(first, self.chain_rest(ops, items, 0, st, inp))

    def chain_rest(self, ops, items, i, st, inp):
        outs = [""]
        while i < len(ops):
            if st.cwdx:
                return cat(outs, self.split_cwd(None, st, inp, lambda f: self.chain_rest(ops, items, i, f, inp)))
            run_when = ops[i] == "and"
            s = st.status
            if s is None:
                def go_run(f, i=i):
                    return cat(self.run_node(items[i + 1], f, inp), self.chain_rest(ops, items, i + 1, f, inp))

                def go_skip(f, i=i):
                    f.status = not run_when
                    return self.chain_rest(ops, items, i + 1, f, inp)
                return cat(outs, self.alts_run(st, [go_run, go_skip]))
            if s is run_when:
                outs = cat(outs, self.run_node(items[i + 1], st, inp))
            i += 1
        return outs

    def n_pipe(self, node, st, inp):
        items, neg = node[1], node[2]
        ins = [inp]
        outs = [""]
        forks = []
        for item in items:
            stage, forks = [], []
            for i in ins:
                f = st.fork()
                f.traps = {}
                try:
                    stage.extend(self.run_node(item, f, i))
                except (ExitShell, ReturnFn, LoopCtl) as e:
                    stage.extend(getattr(e, "out", [""]))
                self.sub_exit(f)
                forks.append(f)
            outs = dedupe(stage) or [""]
            if len(outs) > MAX_ALTS:
                outs = [OPAQUE]
            ins = [Inp(o) for o in outs]
        s = first_status(forks)
        st.status = (not s) if (neg and s is not None) else (None if neg else s)
        return outs

    def sub_exit(self, f):
        try:
            self.run_traps(f)
        except (ExitShell, ReturnFn, LoopCtl):
            pass

    def n_subshell(self, node, st, inp):
        f = st.fork()
        f.traps = {}
        try:
            outs = self.run_nodes(node[1], f, inp)
        except (ExitShell, ReturnFn, LoopCtl) as e:
            outs = getattr(e, "out", [""])
        self.sub_exit(f)
        st.status = f.status
        return outs

    def n_group(self, node, st, inp):
        return self.run_nodes(node[1], st, inp)

    def n_func(self, node, st, inp):
        st.funcs[node[1]] = node[2]
        st.fsrc[node[1]] = node[3]
        st.fextra.pop(node[1], None)
        st.status = True
        return [""]

    def n_arith(self, node, st, inp):
        self.xtrace(st)
        texts = self.word_str(node[1], st)
        vals = []
        for t in texts:
            if OPAQUE in t:
                self.arith_taint(t, st)
                vals.append(None)
                continue
            try:
                vals.append(self.arith_int(t, st))
            except ArithUnknown:
                self.arith_taint(t, st)
                vals.append(None)
            except (ValueError, RecursionError, OverflowError, ZeroDivisionError):
                vals.append(None)
        st.status = None if None in vals or len(set(vals)) > 1 else (vals[0] != 0)
        return [""]

    def n_dbr(self, node, st, inp):
        self.xtrace(st)
        st.status = self.test_words(node[1], st, True)
        return [""]

    def n_if(self, node, st, inp):
        arms, els = node[1], node[2]
        return self.if_chain(arms, 0, els, st, inp)

    def if_chain(self, arms, i, els, st, inp):
        if i >= len(arms):
            st.status = True
            return self.run_nodes(els, st, inp) if els else [""]
        cond, body = arms[i]
        co = self.run_nodes(cond, st, inp)
        s = st.status
        if s is True:
            return cat(co, self.run_nodes(body, st, inp))
        if s is False:
            return cat(co, self.if_chain(arms, i + 1, els, st, inp))
        return cat(co, self.alts_run(st, [lambda f: self.run_nodes(body, f, inp),
                                          lambda f: self.if_chain(arms, i + 1, els, f, inp)]))

    def n_while(self, node, st, inp):
        cond, body, until = node[1], node[2], node[3]
        outs = [""]
        try:
            for _ in range(200):
                co = self.run_nodes(cond, st, inp)
                outs = cat(outs, co)
                s = st.status
                if s is not None and until:
                    s = not s
                if s is False:
                    st.status = True
                    return outs
                if s is None:
                    outs = cat(outs, self.alts_run(st, [lambda f: self.loop_passes(cond, body, f, inp), self.noop]))
                    return outs
                try:
                    outs = cat(outs, self.run_nodes(body, st, inp))
                except LoopCtl as e:
                    outs = cat(outs, getattr(e, "out", [""]))
                    if e.n > 1:
                        e.n -= 1
                        e.out = outs
                        raise
                    if e.kind == "break":
                        return outs
            self.incomplete = True
        finally:
            pass
        return outs

    def loop_passes(self, cond, body, st, inp):
        outs = [""]
        for _ in range(3):
            try:
                outs = cat(outs, self.run_nodes(cond, st, inp))
                outs = cat(outs, self.run_nodes(body, st, inp))
            except LoopCtl as e:
                outs = cat(outs, getattr(e, "out", [""]))
                if e.n > 1:
                    e.n -= 1
                    e.out = outs
                    raise
                if e.kind == "break":
                    break
        return outs

    def n_for(self, node, st, inp):
        name, words, body = node[1], node[2], node[3]
        if name is None:
            st.status = True
            return self.alts_run(st, [lambda f: self.loop_passes([], body, f, inp), self.noop])
        if words is None:
            alts = [[(a, False) for a in st.pos]]
        else:
            alts = self.argv_alts(words, st)
            alts = [list(zip(a[0], a[1])) for a in alts]
        if len(alts) == 1:
            return self.for_items(name, alts[0], body, st, inp)
        return self.alts_run(st, [(lambda f, a=a: self.for_items(name, a, body, f, inp)) for a in alts])

    def for_items(self, name, items, body, st, inp):
        outs = [""]
        st.status = True
        head, rest = items[:200], items[200:]
        try:
            for v, ev in head:
                st.setv(name, (v,))
                try:
                    outs = cat(outs, self.run_nodes(body, st, inp))
                except LoopCtl as e:
                    outs = cat(outs, getattr(e, "out", [""]))
                    if e.n > 1:
                        e.n -= 1
                        e.out = outs
                        raise
                    if e.kind == "break":
                        return outs
            if rest:
                vals = reduce_values(dedupe([v for v, ev in rest]))
                if len(vals) > MAXALT:
                    self.incomplete = True
                st.setv(name, tuple(vals[:MAXALT]))
                outs = cat(outs, self.run_nodes(body, st, inp))
        except LoopCtl as e:
            outs = cat(outs, getattr(e, "out", [""]))
            if e.n > 1:
                e.n -= 1
                e.out = outs
                raise
        return outs

    def n_case(self, node, st, inp):
        subjects = self.word_str(node[1], st)
        arms = node[2]
        det = len(subjects) == 1 and OPAQUE not in subjects[0]
        if det:
            return self.case_run(subjects[0], arms, st, inp)
        fns = []
        for k in range(len(arms)):
            fns.append(lambda f, k=k: self.arm_chain(arms, k, f, inp))
        fns.append(self.noop)
        return self.alts_run(st, fns)

    def arm_chain(self, arms, k, st, inp):
        outs = [""]
        while k < len(arms):
            outs = cat(outs, self.run_nodes(arms[k][1], st, inp))
            term = arms[k][2]
            if term == ";&":
                k += 1
                continue
            break
        return outs

    def case_run(self, subject, arms, st, inp):
        outs = [""]
        k = 0
        matched = False
        while k < len(arms):
            pats, body, term = arms[k]
            hit = matched
            if not hit:
                for p in pats:
                    for ps in self.word_pat(p, st):
                        if glob_match(ps, subject, "shopt:nocasematch" in st.opts):
                            hit = True
            if not hit:
                k += 1
                continue
            outs = cat(outs, self.run_nodes(body, st, inp))
            if term == ";;":
                break
            if term == ";&":
                matched = True
            else:
                matched = False
            k += 1
        st.status = True if st.status is None and not outs else st.status
        return outs

    def n_redir(self, node, st, inp):
        return self.with_redirs(node[2], st, inp, lambda i: self.run_node(node[1], st, i), None)

    def n_s(self, node, st, inp):
        assigns, words, redirs = node[1], node[2], node[3]
        if inp is None and st.ifds.get(0):
            return self.run_ins(st, [Inp(t) for t in st.ifds[0]], lambda i: self.n_s(node, st, i))
        if st.traps:
            self.fire_trap(st, "DEBUG", node[4])
        self.xtrace(st)
        if not words:
            return self.with_redirs(redirs, st, inp, lambda i: self.assign_only(assigns, st), None) if redirs else self.assign_only(assigns, st)
        if redirs and len(words) == 1 and len(words[0]) == 1 and words[0][0][0] == "t" and words[0][0][1] == "exec":
            return self.exec_redirs(redirs, st)
        return self.with_redirs(redirs, st, inp, lambda i: self.simple(assigns, words, st, i), None)

    def assign_only(self, assigns, st):
        sub = False
        for a in assigns:
            sub = sub or has_sub(a[3])
        self.do_assigns(assigns, st)
        st.status = None if sub else True
        return [""]

    def do_assigns(self, assigns, st):
        for name, sub, plus, parts in assigns:
            if name in st.ro:
                if not (parts and parts[0][0] == "arr"):
                    self.word_str(parts, st)
                continue
            if parts and parts[0][0] == "arr":
                a = st.arr.setdefault(name, {})
                if not plus:
                    a.clear()
                idx = len(a)
                for w in parts[0][1]:
                    kp, vw = self.arr_key(w)
                    if kp is not None:
                        key = self.word_str(kp, st)[0]
                        k = key if name in st.assoc else str(self.safe_index(key, st))
                        a[k] = (self.word_str(vw, st) or [""])[0]
                        idx = int(k) + 1 if k.isdigit() else idx
                        continue
                    if w and w[0][0] == "t" and not w[0][2] and w[0][1].startswith("["):
                        self.incomplete = True
                    for alt in self.argv_alts([w], st)[:1]:
                        for v in alt[0]:
                            a[str(idx)] = v
                            idx += 1
                if "0" in a:
                    st.v.pop(name, None)
                continue
            vals = self.word_str(parts, st)
            if sub is not None:
                key = self.sub_key(sub, st) if name in st.assoc else self.safe_index(sub, st)
                st.arr.setdefault(name, {})[key] = vals[0]
                if name in st.v and "0" not in st.arr[name]:
                    st.arr[name]["0"] = st.v[name][0]
                continue
            if plus:
                old = st.get(name) or ("",)
                vals = dedupe([o + v for o in old for v in vals])[:MAXALT]
            st.setv(name, vals)

    def arr_key(self, w):
        if not w or w[0][0] != "t" or w[0][2] or not w[0][1].startswith("["):
            return None, None
        key = []
        for j, p in enumerate(w):
            text = p[1][1:] if j == 0 else p[1]
            if p[0] == "t" and not p[2] and "]=" in text:
                k, _, v = text.partition("]=")
                key.append(("t", k, False))
                return key, ([("t", v, False)] if v else []) + list(w[j + 1:])
            key.append(("t", text, p[2]) if p[0] == "t" else p)
        return None, None

    def safe_index(self, sub, st):
        text = self.dq_text(sub, st) if ("$" in sub or "`" in sub) else sub
        if OPAQUE in text:
            return "0"
        try:
            return str(self.arith_int(text, st))
        except (ValueError, RecursionError, ZeroDivisionError, OverflowError):
            return "0"

    def argv_alts(self, words, st):
        per = [self.word_fields(w, st) for w in words]
        total = 1
        for p in per:
            total *= len(p)
            if total > 64:
                break
        if total <= 64:
            combos = itertools.product(*per)
        else:
            base = [p[0] for p in per]
            combos = [tuple(base)]
            for i, p in enumerate(per):
                for alt in p[1:]:
                    c = list(base)
                    c[i] = alt
                    combos.append(tuple(c))
        out = []
        for combo in combos:
            vals, evs = [], []
            for fields in combo:
                for v, ev in fields:
                    vals.append(v)
                    evs.append(ev)
            out.append((vals, evs))
        return out or [([], [])]

    def decl_arrays(self, words, st):
        assoc = any(len(w) == 1 and w[0][0] == "t" and w[0][1].startswith("-") and "A" in w[0][1] for w in words)
        for w in words:
            arr = [p for p in w if p[0] == "arr"]
            if not arr or len(w) < 2 or w[0][0] != "t" or not w[0][1].endswith("="):
                continue
            name = w[0][1][:-1]
            plus = name.endswith("+")
            name = name.rstrip("+")
            if assoc:
                st.assoc.add(name)
            self.do_assigns([(name, None, plus, [arr[0]])], st)

    def simple(self, assigns, words, st, inp):
        head = words[0][0][1] if len(words[0]) == 1 and words[0][0][0] == "t" else None
        if head in ("declare", "typeset", "local", "export", "readonly") and any(p[0] == "arr" for w in words for p in w):
            self.decl_arrays(words[1:], st)
            words = [[p for p in w if p[0] != "arr"] if any(p[0] == "arr" for p in w) else w for w in words]
        if head in ("declare", "typeset", "local", "export", "readonly"):
            words = [words[0]] + [decl_tilde(w) for w in words[1:]]
        penv = None
        if assigns:
            penv = {}
            tmp = st.fork()
            self.do_assigns(assigns, tmp)
            for a in assigns:
                if a[1] is None and not (a[3] and a[3][0][0] == "arr"):
                    v = tmp.get(a[0])
                    penv[a[0]] = v[0] if v else ""
        alts = self.argv_alts(words, st)
        if len(alts) == 1:
            return self.exec_argv(alts[0][0], alts[0][1], penv, st, inp, assigns)
        return self.alts_run(st, [(lambda f, a=a: self.exec_argv(a[0], a[1], penv, f, inp, assigns)) for a in alts])

    def exec_argv(self, argv, evs, penv, st, inp, assigns=None):
        if not argv:
            if assigns:
                self.do_assigns(assigns, st)
            st.v["_"] = ("",) + tuple(x for x in st.v.get("_", ()) if x)
            st.status = True
            return [""]
        self.tick()
        st.status = None
        st.v["_"] = (argv[-1],)
        return self.exec_cmd(argv, evs, penv, st, inp, 0, assigns)

    def exec_cmd(self, argv, evs, penv, st, inp, depth, assigns=None, skip=0):
        name = argv[0]
        rest, revs = argv[1:], evs[1:]
        if OPAQUE in name:
            return self.dynamic(argv, evs, penv, st, inp)
        if depth > 6:
            self.incomplete = True
            return [OPAQUE]
        if skip < 1 and name in st.aliases:
            texts = (st.aliases[name],) + st.aextra.get(name, ())
            fns = []
            for text in texts:
                if not text.strip():
                    continue
                used, words = [name], list(rest)
                while text[-1:] in (" ", "\t") and words and words[0] in st.aliases and words[0] not in used:
                    used.append(words[0])
                    text += st.aliases[words.pop(0)]
                script = text + " " + " ".join(shquote(a) for a in words)
                fns.append(self.alias_runner(script, used, inp))
            if fns:
                start = inp.pos if inp is not None else 0

                def plain(f):
                    if inp is not None:
                        inp.pos = start
                    return self.exec_cmd(argv, evs, penv, f, inp, depth, assigns, 1)

                if name not in st.funcs and name not in BUILTINS and name not in WRAPPERS and name not in SHELLS and name not in STUBS:
                    return fns[0](st) if len(fns) == 1 else self.alts_run(st, fns)
                return self.alts_run(st, fns + [plain])
        if skip < 2 and name in st.funcs:
            alts = st.fextra.get(name)
            if alts:
                return self.alts_run(st, [self.func_runner(name, d, rest, inp, penv) for d in (st.funcs[name],) + alts])
            return self.call_func(name, rest, st, inp, penv)
        if "/" in name:
            return self.exec_path(name, rest, revs, penv, st, inp, depth, assigns)
        return self.exec_named(name, rest, revs, penv, st, inp, depth, assigns, skip)

    def alias_runner(self, script, used, inp):
        def aliased(f):
            saved = {u: f.aliases.pop(u) for u in used if u in f.aliases}
            try:
                return self.run_script(script, f, inp)
            finally:
                f.aliases.update(saved)

        return aliased

    def hash_runner(self, name, target, rest, revs, penv, inp, depth, assigns):
        def run(f):
            f.hashed = {k: v for k, v in f.hashed.items() if k != name}
            f.hextra = {k: v for k, v in f.hextra.items() if k != name}
            return self.exec_cmd([target] + list(rest), [target] + list(revs), penv, f, inp, depth + 1, assigns, 2)

        return run

    def func_runner(self, name, node, rest, inp, penv):
        def call(f):
            f.funcs = dict(f.funcs)
            f.funcs[name] = node
            f.fextra = {k: v for k, v in f.fextra.items() if k != name}
            return self.call_func(name, rest, f, inp, penv)

        return call

    def vet_command(self, name, rest, st, inp, penv):
        base = posixpath.basename(name)
        interp = shellinterp.INTERPRETER.match(base)
        passive = ((base in BUILTINS and base != "tee") or (base in WRAPPERS and base != "find") or base in SHELLS or interp
                   or base in shellinterp.RUNNERS or base in ("make", "gmake", "parallel"))
        if not passive or (interp and base.startswith(("perl", "ruby"))):
            self.rules.tamper(base, rest, st.cwd)
        if interp:
            self.run_interpreter(base, rest, st, inp)
        elif base in ("make", "gmake"):
            self.run_makefile(rest, st, penv)
        elif base == "parallel":
            for line in shellinterp.parallel_commands(rest):
                self.run_inner(line, st, penv)
        else:
            for text in shellinterp.runner_calls(base, rest):
                self.run_inner(text, st, penv)
            k = shellinterp.runner_offset(base, rest)
            if k is not None and k < len(rest):
                inner = [shellinterp.package_bin(rest[k])] + list(rest[k + 1:])
                self.run_inner(" ".join(shquote(w) for w in inner), st, penv)
        for dest in output_operands(base, rest)[:6]:
            if dest and OPAQUE not in dest:
                self.write_file(dest, OPAQUE, False, st)

    def exec_named(self, name, rest, revs, penv, st, inp, depth, assigns=None, skip=0, invoked=None):
        self.vet_command(name, rest, st, inp, penv)
        b = BUILTINS.get(name)
        if b is not None:
            return getattr(self, b)(rest, revs, penv, st, inp, depth)
        w = WRAPPERS.get(name)
        if w is not None:
            return getattr(self, w)(rest, revs, penv, st, inp, depth)
        target = st.hashed.get(name)
        if target is not None and target != name:
            targets = [target] + [t for t in st.hextra.get(name, ()) if t != target]
            if len(targets) == 1:
                return self.exec_cmd([target] + list(rest), [target] + list(revs), penv, st, inp, depth + 1, assigns, 2)
            return self.alts_run(st, [self.hash_runner(name, t, rest, revs, penv, inp, depth, assigns) for t in targets])
        if name in SHELLS:
            return self.shell_cmd(name, rest, penv, st, inp, depth, invoked)
        if name in STUBS:
            self.fs_dirty = self.fs_dirty or may_create_dirs(name, rest)
            return self.emit(name, rest, revs, penv, st, inp)
        if name in ("mkfifo", "mknod"):
            self.incomplete = True
        text = inp.text[inp.pos:] if inp is not None else None
        kept, dests = split_output(name, rest)
        if name in INERT_OUT and name not in ("date", "mktemp", "which", "type", "whoami", "id", "hostname", "uname", "logname"):
            self.fs_dirty = self.fs_dirty or name in ("ln", "install")
            self.inert(name, rest, st)
            st.status = True if name in ("true", ":") else None
            return [""]
        res = self.emulate(name, kept, text, st, penv)
        reads = inp is not None and consumes_stdin(name, kept)
        if dests:
            for d in dests[:4]:
                if d and OPAQUE not in d:
                    self.write_file(d, res if res is not None else OPAQUE, False, st)
            if reads:
                inp.pos = len(inp.text)
            st.status = None
            return [""]
        if res is not None:
            if reads:
                inp.pos = len(inp.text)
            return [res]
        self.fs_dirty = self.fs_dirty or may_create_dirs(name, rest)
        return [OPAQUE]

    def run_inner(self, text, st, penv):
        try:
            self.run_script(text, self.child_state(st, penv), None)
        except (ExitShell, ReturnFn, LoopCtl):
            pass

    def run_interpreter(self, name, rest, st, inp):
        def read(path):
            alts = self.files.get(self.norm(path, st))
            return alts[0] if alts and OPAQUE not in alts[0] else None

        text = inp.text[inp.pos:] if inp is not None else ""
        for script in shellinterp.script_texts(name, rest, text, read):
            if OPAQUE in script:
                continue
            self.rules.script_tamper(script, st.cwd)
            for cmd in shellinterp.commands(script):
                try:
                    self.run_script(cmd, self.child_state(st, None), None)
                except (ExitShell, ReturnFn, LoopCtl):
                    pass

    def run_makefile(self, rest, st, penv):
        files, targets, overrides, base = shellinterp.makefile_args(rest)
        cwd = self.norm(base, st) if base else st.cwd
        if not files:
            files = [f for f in ("GNUmakefile", "makefile", "Makefile") if self.files.get(self.norm(posixpath.join(cwd, f), st))][:1]
        env = self.make_env(st, penv)
        count = 0
        for f in files[:4]:
            alts = self.files.get(self.norm(posixpath.join(cwd, f), st))
            if not alts or OPAQUE in alts[0]:
                continue
            for line in shellinterp.makefile_recipes(alts[0], targets, overrides, lambda k: env.get(k, "")):
                count += 1
                if count > shellinterp.MAX_MAKE_LINES:
                    return
                child = self.child_state(st, penv)
                child.cwd = cwd
                try:
                    self.run_script(line, child, None)
                except (ExitShell, ReturnFn, LoopCtl):
                    pass

    def emulate(self, name, args, stdin, st, penv=None):
        joined = "".join(args)
        if OPAQUE in joined or (stdin and OPAQUE in stdin):
            if name not in PASSTHRU:
                return OPAQUE
        if name == "awk" or name in ("gawk", "mawk", "nawk"):
            self.awk_exec(args, st, stdin, penv)
        try:
            self.tick(2)
            r = util(name, args, stdin, self, st)
        except (ValueError, IndexError, KeyError, re.error, OverflowError, RecursionError, UnicodeError):
            return OPAQUE
        if r is None:
            return None
        return r if len(r) <= MAX_OUT else OPAQUE

    def inert(self, name, args, st):
        files = [a for a in args if not a.startswith("-")]
        if name == "mkdir":
            for f in files:
                p = self.norm(f, st)
                self.dirs.add(p)
        elif name in ("touch", "install"):
            for f in files:
                p = self.norm(f, st)
                if p not in self.files:
                    self.files[p] = [""]
        elif name == "ln" and len(files) >= 2:
            src = self.read_alts(files[0], st)
            if src is not None:
                dest = self.norm(files[-1], st)
                self.files[dest] = src
                self.rules.note_write(dest, "".join(src))

    def residual_text(self, name, st):
        seen, parts, todo = set(), [], [name]
        while todo:
            n = todo.pop()
            if n in seen or n not in st.funcs:
                continue
            seen.add(n)
            stack = [st.funcs[n]]
            while stack:
                x = stack.pop()
                if isinstance(x, str):
                    parts.append(x)
                    todo.append(x)
                elif isinstance(x, (tuple, list)):
                    if isinstance(x, tuple):
                        stack.extend(x[1:4] if x and x[0] == "s" else x[1:])
                    else:
                        stack.extend(x)
                elif isinstance(x, dict):
                    stack.extend(x.values())
        skip = {"HOME", "PWD", "OLDPWD"}
        values = []
        for k, vals in st.v.items():
            if k not in skip and self.base_env.get(k) != vals[0]:
                values.extend(vals)
        for a in st.arr.values():
            for x in a.values():
                values.extend(x if isinstance(x, tuple) else (x,))
        values.extend(st.pos)
        return "\n".join(parts), [v.split(None, 1)[0] for v in values if v.strip()]

    def recursion_converged(self, name, st):
        import shellwatch
        code, values = self.residual_text(name, st)
        if shellwatch.scan(code) is not None:
            return False
        return not any(shellwatch.SENSITIVE.search(v.lower()) for v in values)

    def call_func(self, name, args, st, inp, penv=None):
        if len(st.frames) > 8:
            if not self.recursion_converged(name, st):
                self.incomplete = True
            st.status = None
            return [OPAQUE]
        saved_pos = st.pos
        st.pos = list(args)
        st.fstack.append(name)
        st.arr["FUNCNAME"] = {str(i): n for i, n in enumerate(st.fstack[::-1] + ["main"])}
        st.frames.append({})
        saved = {}
        if penv:
            for k, v in penv.items():
                if k is not None:
                    saved[k] = (st.v.get(k), k in st.exp)
                    st.v[k] = (v,) if v is not None else ("",)
                    st.exp.add(k)
        try:
            try:
                outs = self.run_node(st.funcs[name], st, inp)
            except ReturnFn as e:
                outs = getattr(e, "out", [""])
            if st.traps:
                self.fire_trap(st, "RETURN")
            return outs
        finally:
            st.fstack.pop()
            if st.fstack:
                st.arr["FUNCNAME"] = {str(i): n for i, n in enumerate(st.fstack[::-1] + ["main"])}
            else:
                st.arr.pop("FUNCNAME", None)
            frame = st.frames.pop()
            for k, v in frame.items():
                if v is None:
                    st.v.pop(k, None)
                else:
                    st.v[k] = v
            for k, (v, e) in saved.items():
                if v is None:
                    st.v.pop(k, None)
                else:
                    st.v[k] = v
                if not e:
                    st.exp.discard(k)
            st.restore_pos(saved_pos)

    def exec_path(self, name, rest, revs, penv, st, inp, depth, assigns=None):
        p = self.norm(name, st)
        base = posixpath.basename(name)
        alts = self.files.get(p)
        if alts is not None and not name.startswith("/usr/") and not name.startswith("/bin/"):
            return self.run_files(alts, rest, penv, st, inp)
        if base in BUILTINS or base in WRAPPERS or base in SHELLS or base in STUBS or base in INERT_OUT:
            return self.exec_named(base, rest, revs, penv, st, inp, depth + 1, None, 0, name)
        self.vet_command(base, rest, st, inp, penv)
        text = inp.text[inp.pos:] if inp is not None else None
        res = self.emulate(base, rest, text, st, penv)
        if res is not None:
            return [res]
        self.fs_dirty = self.fs_dirty or may_create_dirs(base, rest)
        return [OPAQUE]

    def run_files(self, alts, args, penv, st, inp):
        def one(text):
            def go(f):
                c = self.child_state(f, penv)
                c.pos = list(args)
                return self.run_script(self.strip_shebang(text), c, inp)
            return go
        if len(alts) == 1:
            return one(alts[0])(st)
        return self.alts_run(st, [one(t) for t in alts])

    @staticmethod
    def strip_shebang(text):
        return text

    def emit(self, name, rest, revs, penv, st, inp):
        env = self.make_env(st, penv)
        stdins = [inp.text[inp.pos:] if inp is not None else ""]
        if inp is not None and name in ("git", "gh"):
            inp.pos = len(inp.text)
        for text in stdins:
            call = Call(name, list(rest), env, st.cwd, text, list(revs))
            self.rules.check(call)
        self.drain_follow(st, env)
        return self.stub_out(name, rest, st, env)

    def drain_follow(self, st, env):
        while self.rules.follow:
            items, self.rules.follow = self.rules.follow, []
            for text, args, call, extra in items:
                c = self.child_state(st, None)
                c.v = {k: (v,) for k, v in {**call.env, **extra}.items()}
                c.exp = set(c.v)
                c.pos = list(args)
                c.cwd = call.cwd
                self.run_script(text, c, Inp(call.stdin) if call.stdin else None)

    def stub_out(self, name, rest, st, env):
        if name in ("cp", "mv") or name == "rsync":
            files = [a for a in rest if not a.startswith("-")]
            if len(files) >= 2 and name != "rsync":
                src = self.read_alts(files[0], st)
                if src is not None:
                    dest = self.norm(files[-1], st)
                    self.files[dest] = src
                    self.rules.note_write(dest, "".join(src))
                    if name == "mv":
                        self.files.pop(self.norm(files[0], st), None)
            return [""]
        if name == "git" or name == "gh":
            r = self.ctx.query([name] + list(rest), st.cwd) if hasattr(self.ctx, "query") else None
            if r is not None:
                return [r]
            return [OPAQUE]
        return [""]

    def lists_paths(self, rest, st):
        r = resolve_git(list(rest), {}, self.rules.git_alias)
        if r is None:
            return False
        args = r["args"]
        if r["sub"] == "ls-files":
            return any(a in ("-o", "--others", "-m", "--modified", "-d", "--deleted", "--exclude-standard") for a in args)
        if r["sub"] == "status":
            return any(a in ("-s", "--short", "-z") or a.startswith("--porcelain") for a in args)
        return False

    def dynamic(self, argv, evs, penv, st, inp):
        before = len(self.rules.hits)
        for cand in CANDIDATES:
            self.emit(cand, argv[1:], evs[1:], penv, st, inp)
        if len(self.rules.hits) == before:
            self.rules.hit("dynamic", "ask", "command name built from data the guard cannot resolve")
        return [""]

    def test_words(self, words, st, dbl=False):
        res = []
        for w in words:
            vals = self.word_str(w, st)
            if len(vals) != 1 or OPAQUE in vals[0]:
                return None
            res.append(vals[0])
        return self.test_eval(res, st)

    def test_eval(self, args, st):
        if args and args[-1] == "]":
            args = args[:-1]
        if not args:
            return False
        if args[0] == "!":
            r = self.test_eval(args[1:], st)
            return None if r is None else not r
        if len(args) == 1:
            return args[0] != ""
        if len(args) == 2:
            op, a = args
            if op == "-n":
                return a != ""
            if op == "-z":
                return a == ""
            if op in ("-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-h"):
                p = self.norm(a, st)
                if op == "-d":
                    return p in self.dirs or (p not in self.files and os.path.isdir(p))
                if op == "-f":
                    return p in self.files or (p not in self.dirs and os.path.isfile(p))
                if op == "-e":
                    return self.exists(p)
                return None
            return None
        if len(args) == 3:
            a, op, b = args
            if op in ("=", "==", "!="):
                eq = glob_match(b, a) if (op != "=" and has_glob(b)) else a == b
                return eq if op != "!=" else not eq
            if op in ("-eq", "-ne", "-lt", "-le", "-gt", "-ge"):
                try:
                    x, y = int(a), int(b)
                except ValueError:
                    return None
                return {"-eq": x == y, "-ne": x != y, "-lt": x < y, "-le": x <= y, "-gt": x > y, "-ge": x >= y}[op]
            if op in ("<", ">"):
                return (a < b) if op == "<" else (a > b)
            return None
        return None

    def with_redirs(self, redirs, st, inp, run, extra):
        if not redirs:
            return run(inp)
        ins = [inp]
        mode = "keep"
        targets = []
        sink = None
        err_files = []
        err_merge = False
        loc = dict(st.ifds)
        for r in redirs:
            fd, op, tparts, heredoc = r[1], r[2], r[3], r[4]
            if op in ("<<", "<<-", "<<<", "<", "<>", "<&"):
                got = self.open_in(r, st, loc)
                if got is not None:
                    ins = [Inp(t) for t in got]
                if op != "<&":
                    continue
            if op in (">&", "<&"):
                tgt = "".join(self.word_str(tparts, st)[:1]) if tparts else ""
                if fd == 2 and op == ">&":
                    err_merge = err_merge or tgt == "1"
                if fd in (None, 1) and op == ">&":
                    held = st.fds.get(int(tgt)) if tgt.isdigit() else None
                    if tgt in ("1", "-"):
                        mode = "keep"
                    elif tgt == "2" and held is None:
                        mode = "toerr"
                    elif held == "stdout":
                        mode = "keep"
                    elif held is not None:
                        mode, targets = "files", [held]
                    else:
                        mode = "discard"
                continue
            if op in (">", ">>", ">|", "&>", "&>>") and (fd in (None, 1) or op.startswith("&")):
                if tparts and len(tparts) == 1 and tparts[0][0] == "p" and tparts[0][2] == ">":
                    sink = tparts[0][1]
                    mode = "sink"
                    continue
                ts = self.word_str(tparts, st) if tparts else []
                targets = [(t, op.endswith(">>")) for t in ts]
                if op.startswith("&"):
                    err_files = list(targets)
                mode = "files"
                if targets:
                    for t, app in targets:
                        if not app and OPAQUE not in t:
                            p = self.norm(t, st)
                            if p not in ("/dev/null", "/dev/stdout", "/dev/stderr"):
                                if p not in self.files:
                                    self.files[p] = [""]
                                    self.fresh.add(p)
                continue
            if op in (">", ">>", ">|") and fd == 2:
                err_files = [(t, op == ">>") for t in (self.word_str(tparts, st) if tparts else [])]
                continue
        mark = len(self.err)
        added = {k: v for k, v in loc.items() if st.ifds.get(k) is not v}
        saved = {k: st.ifds.get(k) for k in added}
        st.ifds.update(added)
        try:
            outs = run(ins[0]) if len(ins) == 1 else self.run_ins(st, ins, run)
        finally:
            for k, v in saved.items():
                if v is None:
                    st.ifds.pop(k, None)
                else:
                    st.ifds[k] = v
        if err_files or err_merge:
            caught = "".join(self.err[mark:])
            del self.err[mark:]
            if caught and err_merge:
                outs = [o + caught for o in outs]
            if caught:
                for t, app in err_files:
                    if OPAQUE not in t:
                        self.write_file(t, caught, app, st)
        return self.route(outs, mode, targets, sink, st)

    def in_texts(self, r, st):
        op, tparts, heredoc = r[2], r[3], r[4]
        zfail = [""] if st.dialect == "zsh" else []
        if op in ("<<", "<<-"):
            if heredoc is None:
                return None
            if heredoc.quoted or heredoc.parts is None:
                return [heredoc.body or ""] + zfail
            return self.word_str(heredoc.parts, st) + zfail
        if op == "<<<":
            return [t + "\n" for t in self.word_str(tparts, st)] + zfail
        texts = []
        for t in self.word_str(tparts, st) if tparts else []:
            if OPAQUE in t:
                texts.append(OPAQUE)
                continue
            alts = self.read_alts(t, st)
            texts.extend(alts if alts is not None else [""])
        return dedupe(texts)[:MAX_ALTS]

    def open_in(self, r, st, table):
        fd, op, tparts = r[1], r[2], r[3]
        if op == "<&":
            tgt = "".join(self.word_str(tparts, st)[:1]) if tparts else ""
            if tgt == "-":
                if isinstance(fd, int):
                    table.pop(fd, None)
                return None
            held = table.get(int(tgt)) if tgt.isdigit() else None
            texts = list(held) if held is not None else None
        else:
            texts = self.in_texts(r, st)
        if texts is None:
            return None
        if fd is None or fd == 0:
            if table is st.ifds:
                table[0] = texts
                return None
            return texts
        if isinstance(fd, str):
            n = 10
            while n in table:
                n += 1
            st.setv(fd[1:-1], (str(n),))
            fd = n
        table[fd] = texts
        return None

    def run_ins(self, st, ins, run):
        outs = []
        for i in ins:
            outs.extend(run(i))
        return dedupe(outs) or [""]

    def route(self, outs, mode, targets, sink, st):
        if mode == "keep":
            return outs
        if mode == "discard":
            return [""]
        if mode == "toerr":
            for o in outs[:4]:
                if o and len(self.err) < 200:
                    self.err.append(o)
            return [""]
        if mode == "sink":
            for o in outs:
                f = st.fork()
                try:
                    self.run_nodes(sink, f, Inp(o))
                except (ExitShell, ReturnFn, LoopCtl):
                    pass
            return [""]
        for t, app in targets:
            if OPAQUE in t:
                continue
            p = self.norm(t, st)
            if p in ("/dev/stdout", "/dev/fd/1"):
                return outs
            if p in ("/dev/null", "/dev/stderr", "/dev/fd/2"):
                continue
            if len(outs) == 1:
                self.write_file(t, outs[0], app, st)
            else:
                self.fan += 1
                try:
                    for o in outs:
                        self.write_file(t, o, app, st)
                finally:
                    self.fan -= 1
        return [""]


def analyze(text, ctx, home, cwd, deadline, env=None, budget=8000):
    res = Result()
    ip = Interp(ctx, home, cwd, deadline, env, budget)
    st = ip.new_state()
    try:
        nodes, tail = parse(text, deadline)
        if tail is not None:
            ip.tails.append(text[tail[1]:])
        try:
            ip.run_nodes(nodes, st, None)
        except (ExitShell, ReturnFn, LoopCtl):
            pass
        ip.run_traps(st)
    except (Budget, Deadline, Abort, RecursionError, ExpandError):
        res.incomplete = True
    except ParseError:
        res.incomplete = True
    res.incomplete = res.incomplete or ip.incomplete
    res.hits = ip.rules.hits
    res.tails = ip.tails
    return res
