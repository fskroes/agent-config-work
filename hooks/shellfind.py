import posixpath

from shellexpand import OPAQUE, glob_match

ARG1 = frozenset((
    "-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-type", "-xtype", "-newer",
    "-anewer", "-cnewer", "-size", "-perm", "-user", "-group", "-uid", "-gid", "-mtime", "-atime", "-ctime", "-mmin",
    "-amin", "-cmin", "-links", "-inum", "-samefile", "-fstype", "-lname", "-ilname", "-printf", "-fprint", "-fprint0",
    "-flags", "-maxdepth", "-mindepth",
))
ACTIONS = frozenset(("-print", "-print0", "-ls", "-printf", "-delete", "-exec", "-execdir", "-ok", "-okdir"))
EXECS = frozenset(("-exec", "-execdir", "-ok", "-okdir"))
MAX_ENTRIES = 400


class Opts:
    def __init__(self):
        self.maxdepth = 1 << 30
        self.mindepth = 0
        self.unknown = False


class Parser:
    def __init__(self, toks, opts):
        self.toks, self.i, self.opts = toks, 0, opts
        self.has_action = False

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def or_expr(self):
        left = self.and_expr()
        while self.peek() in ("-o", "-or"):
            self.i += 1
            left = ("or", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.peek() is not None and self.peek() not in ("-o", "-or", ")"):
            if self.peek() in ("-a", "-and"):
                self.i += 1
            left = ("and", left, self.not_expr())
        return left

    def not_expr(self):
        if self.peek() in ("!", "-not"):
            self.i += 1
            return ("not", self.not_expr())
        return self.primary()

    def number(self, text):
        try:
            return max(0, int(text))
        except (TypeError, ValueError):
            self.opts.unknown = True
            return None

    def primary(self):
        t = self.peek()
        if t is None:
            return ("true",)
        self.i += 1
        if t == "(":
            node = self.or_expr()
            if self.peek() == ")":
                self.i += 1
            return node
        if t == ")":
            return ("true",)
        if t in EXECS:
            self.has_action = True
            cmd = []
            plus = False
            while self.i < len(self.toks):
                a = self.toks[self.i]
                self.i += 1
                if a == ";":
                    break
                if a == "+" and cmd and cmd[-1] == "{}":
                    plus = True
                    break
                cmd.append(a)
            return ("exec", cmd, plus)
        if t in ("-maxdepth", "-mindepth"):
            n = self.number(self.toks[self.i] if self.i < len(self.toks) else None)
            self.i += 1
            if n is not None:
                if t == "-maxdepth":
                    self.opts.maxdepth = n
                else:
                    self.opts.mindepth = n
            return ("true",)
        if t in ACTIONS:
            self.has_action = True
            if t == "-printf":
                self.i += 1
            return ("print", "\0" if t == "-print0" else "\n") if t in ("-print", "-print0", "-printf", "-ls") else ("delete",)
        if t == "-fprintf":
            self.i += 2
            return ("true",)
        if t == "-prune":
            return ("prune",)
        if t == "-quit":
            return ("true",)
        if t in ARG1 or (t.startswith("-newer") and len(t) == 8):
            arg = self.toks[self.i] if self.i < len(self.toks) else ""
            self.i += 1
            return ("pred", t, arg)
        if t in ("-false",):
            return ("false",)
        return ("true",)


def parse(toks):
    opts = Opts()
    p = Parser(list(toks), opts)
    tree = p.or_expr() if toks else ("true",)
    while p.i < len(p.toks):
        tree = ("and", tree, p.or_expr())
    if not p.has_action:
        tree = ("and", tree, ("print", "\n"))
    return tree, opts


def pred_true(name, arg, ent):
    if OPAQUE in arg:
        return True
    disp, _, is_dir, _, is_link = ent[:5]
    if is_dir is None and name in ("-type", "-xtype"):
        return True
    if name in ("-name", "-iname"):
        base = posixpath.basename(disp.rstrip("/")) or disp
        return glob_match(arg, base, name == "-iname")
    if name in ("-path", "-ipath", "-wholename", "-iwholename"):
        return glob_match(arg, disp, name in ("-ipath", "-iwholename"))
    if name in ("-type", "-xtype"):
        kinds = set(arg.split(","))
        if is_link and name == "-type":
            return "l" in kinds
        if is_dir:
            return "d" in kinds or not kinds <= set("fdlpsbc")
        return "f" in kinds or not kinds <= set("fdlpsbc")
    return True


def evaluate(node, ent, act):
    kind = node[0]
    if kind == "and":
        return evaluate(node[1], ent, act) and evaluate(node[2], ent, act)
    if kind == "or":
        return evaluate(node[1], ent, act) or evaluate(node[2], ent, act)
    if kind == "not":
        return not evaluate(node[1], ent, act)
    if kind == "pred":
        return pred_true(node[1], node[2], ent)
    if kind == "false":
        return False
    if kind in ("exec", "print", "delete", "prune"):
        return act(node, ent)
    return True


def execs(node):
    if node[0] == "exec":
        return [node] if node[1] else []
    if node[0] in ("and", "or"):
        return execs(node[1]) + execs(node[2])
    if node[0] == "not":
        return execs(node[1])
    return []
