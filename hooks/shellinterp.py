import os
import re
import lazyre

INTERPRETER = lazyre.compile(r"(?:python[0-9.]*|pypy[0-9]*|perl[0-9.]*|ruby[0-9.]*|node(?:js)?|deno|bun|php[0-9.]*|lua[0-9.]*|"
                             r"osascript|Rscript|julia|tclsh|groovy|jshell)$")
HEADS = frozenset(("git", "gh", "rm", "rsync", "cp", "mv", "ssh", "scp", "kubectl", "security", "wrangler", "sudo", "fly",
                   "flyctl", "vercel", "swift", "xcodebuild", "make", "gmake", "doas", "sh", "bash", "zsh", "dash", "ksh"))
EVAL_FLAGS = ("-c", "-e", "-E", "-r", "--eval", "--print", "--command")
DEFAULT_FAMILY = (EVAL_FLAGS, None, (), ())
NODE_FAMILY = (("-e", "--eval", "-p", "--print"), None, ("-r", "--require", "--import", "--loader", "--experimental-loader", "-C",
                                                        "--conditions"), ())
PYTHON_FAMILY = (("-c",), r"-[IsSBEOdqRuvbx]*c", ("-W", "-X"), ("-m",))
FAMILIES = {"python": PYTHON_FAMILY, "pypy": PYTHON_FAMILY, "node": NODE_FAMILY, "nodejs": NODE_FAMILY, "bun": NODE_FAMILY,
            "deno": NODE_FAMILY, "perl": (("-e", "-E"), r"-[lanpwsutvT0-9]*[eE]", ("-I",), ()),
            "ruby": (("-e",), r"-[lanpwsvdSy0-9]*e", ("-I", "-r", "-C", "-E"), ()), "php": (("-r",), None, ("-d", "-c"), ()),
            "lua": (("-e",), None, ("-l",), ())}
LITERAL = lazyre.compile(r'"""(?:[^\\]|\\.)*?"""|\'\'\'(?:[^\\]|\\.)*?\'\'\'|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|`(?:[^`\\]|\\.)*`',
                         re.S)
WORD_LIST = lazyre.compile(r"(?:\bqw|%w)\s*([(\[{<|/!])([^)\]}>|/!]*)[)\]}>|/!]")
SPAWN_WORDS = (r"(?:\b(?:system|popen|exec[a-z]*|spawn[a-z]*|run|call|check_output|check_call|Popen|shell_exec|passthru|"
               r"proc_open|getoutput|getstatusoutput|Open3|capture[23]e?|child_process|subprocess|command|Command|"
               r"qx|fork|execFile|execSync|shell)\b|shell\s+script)")
SPAWN_ANY = lazyre.compile(SPAWN_WORDS)
ARGV_GAP = lazyre.compile(r"[\s,\[(]*(?:[A-Za-z_][A-Za-z0-9_.]*\s*[:=]>?\s*)?\Z")
PERCENT_X = lazyre.compile(r"%x\s*([(\[{<|/!])([^)\]}>|/!]*)[)\]}>|/!]")
CONCAT = lazyre.compile(r"(?<=[\w \t./-])(['\"])[ \t]*[+.][ \t]*\1(?=[\w \t./-])")
TCL_EXEC = lazyre.compile(r"^[ \t]*(?:eval[ \t]+)?exec[ \t]+(?:-\S+[ \t]+)*(\S[^\n;]*)", re.M)
REMOVE_API = r"(?:rmtree|rm_rf|rm_r|rmdirSync|rmSync|removedirs|remove_tree|unlinkSync|rmdir|remove|rm)"
HOME_EXPR = (r"(?:(?:[A-Za-z_][\w.]*\.)?(?:expanduser\s*\(\s*['\"]~['\"]\s*\)|home\s*\(\s*\)|homedir\s*\(\s*\)|Dir\.home|"
             r"getenv\s*\(\s*['\"]HOME['\"]\s*\))|(?:os\.)?environ\s*\[\s*['\"]HOME['\"]\s*\]|process\.env\.HOME|"
             r"ENV\s*\[\s*['\"]HOME['\"]\s*\]|['\"](?:~|~/\*?|\$HOME)['\"])")
REMOVE_HOME = lazyre.compile(REMOVE_API + r"\s*\(\s*" + HOME_EXPR + r"\s*[,)]")
REMOVE_ROOT = lazyre.compile(REMOVE_API + r"\s*\(\s*['\"]/\*?['\"]\s*[,)]")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
MAX_TEXT = 262144
MAX_CANDIDATES = 32
RUNNERS = {"npm": ("exec", "x"), "pnpm": ("exec", "dlx", "x"), "yarn": ("exec", "dlx"), "bun": ("x",), "uv": ("run",),
           "poetry": ("run",), "pipenv": ("run",), "pdm": ("run",), "rye": ("run",), "pipx": ("run",), "bundle": ("exec",),
           "mise": ("exec", "x"), "asdf": ("exec",), "npx": (), "pnpx": (), "bunx": (), "uvx": ()}
RUNNER_VALUE_FLAGS = frozenset(("-p", "--package", "--with", "-w", "--python", "--prefix", "-C", "--directory", "--project",
                                "--env-file", "--from", "--index-url", "-c", "--call", "--with-requirements", "--extra",
                                "--group", "--workspace"))
PARALLEL_VALUE_FLAGS = ("-j", "--jobs", "-n", "--max-args", "-N", "-S", "--sshlogin", "-a", "--arg-file", "--colsep", "-d",
                        "--delimiter", "--timeout", "-E", "--eof", "-L", "--max-lines", "--results", "--joblog")


def runner_offset(name, rest):
    spec = RUNNERS.get(os.path.basename(name))
    if spec is None:
        return None
    i = 0
    if spec:
        while i < len(rest) and rest[i].startswith("-"):
            i += 1
        if i >= len(rest) or rest[i] not in spec:
            return None
        i += 1
    while i < len(rest):
        a = rest[i]
        if a == "--":
            return i + 1
        if not a.startswith("-") or a == "-":
            return i
        i += 2 if a in RUNNER_VALUE_FLAGS else 1
    return None


def package_bin(word):
    at = word.rfind("@")
    return word[:at] if at > 0 else word


def runner_calls(name, rest):
    base = os.path.basename(name)
    spec = RUNNERS.get(base)
    if spec is None or base not in ("npm", "npx", "pnpm", "pnpx", "yarn"):
        return []
    i = 0
    if spec:
        while i < len(rest) and rest[i].startswith("-"):
            i += 1
        if i >= len(rest) or rest[i] not in spec:
            return []
        i += 1
    out = []
    while i < len(rest) and rest[i] != "--" and rest[i].startswith("-"):
        a = rest[i]
        if a in ("-c", "--call") and i + 1 < len(rest):
            out.append(rest[i + 1])
        elif a.startswith("--call="):
            out.append(a[7:])
        i += 2 if a in RUNNER_VALUE_FLAGS else 1
    return out


def parallel_commands(rest):
    from shellword import shquote
    i = 0
    while i < len(rest) and rest[i].startswith("-") and rest[i] != ":::":
        i += 2 if rest[i] in PARALLEL_VALUE_FLAGS else 1
    if i < len(rest) and rest[i] == "--":
        i += 1
    seps = [j for j, a in enumerate(rest) if a in (":::", ":::+") and j >= i]
    if not seps:
        return [" ".join(shquote(w) for w in rest[i:])] if i < len(rest) else []
    base, args = list(rest[i:seps[0]]), [a for a in rest[seps[0] + 1:] if a not in (":::", ":::+")][:8]
    if not base:
        return list(args)
    out = []
    for a in args or [""]:
        if any("{" in w for w in base):
            words = [w.replace("{}", a).replace("{.}", a) for w in base]
        else:
            words = base + ([a] if a else [])
        out.append(" ".join(shquote(w) for w in words))
    return out


def decode(body, quote):
    if quote == "'" and len(body) and "\\" not in body:
        return body
    out, i, n = [], 0, len(body)
    while i < n:
        c = body[i]
        if c != "\\" or i + 1 >= n:
            out.append(c)
            i += 1
            continue
        d = body[i + 1]
        if d == "x" and re.fullmatch(r"[0-9A-Fa-f]{2}", body[i + 2:i + 4]):
            out.append(chr(int(body[i + 2:i + 4], 16)))
            i += 4
        elif d == "u" and re.fullmatch(r"[0-9A-Fa-f]{4}", body[i + 2:i + 6]):
            out.append(chr(int(body[i + 2:i + 6], 16)))
            i += 6
        elif d in "01234567":
            m = re.match(r"[0-7]{1,3}", body[i + 1:])
            out.append(chr(int(m.group(0), 8)))
            i += 1 + len(m.group(0))
        elif d == "\n":
            i += 2
        else:
            out.append(ESCAPES.get(d, d) if quote != "'" else (d if d in "'\\" else "\\" + d))
            i += 2
    return "".join(out)


def literals(script):
    out = []
    for m in LITERAL.finditer(script):
        raw = m.group(0)
        q = raw[:3] if raw[:3] in ('"""', "'''") else raw[0]
        out.append((decode(raw[len(q):-len(q)], q[0]), m.start(), m.end(), raw[0] == "`"))
    return out


def head_of(text):
    words = text.split(None, 1)
    return os.path.basename(words[0]) if words else ""


def commands(script):
    from shellword import shquote
    script = CONCAT.sub("", script[:MAX_TEXT])
    lits = literals(script)
    out = []
    for m in TCL_EXEC.finditer(script):
        if head_of(m.group(1)) in HEADS:
            out.append(m.group(1))
    if REMOVE_HOME.search(script):
        out.append("rm -rf ~")
    if REMOVE_ROOT.search(script):
        out.append("rm -rf /")
    for m in PERCENT_X.finditer(script):
        if head_of(m.group(2)) in HEADS:
            out.append(m.group(2))
    spawns = bool(SPAWN_ANY.search(script))
    for m in WORD_LIST.finditer(script):
        words = m.group(2).split()
        if words and os.path.basename(words[0]) in HEADS and len(words) > 1 and spawns:
            out.append(" ".join(shquote(w) for w in words))
    for i, (text, start, end, tick) in enumerate(lits):
        head = head_of(text)
        if head not in HEADS:
            continue
        if not (tick or spawns):
            continue
        if " " in text.strip() or "\n" in text.strip():
            out.append(text)
            continue
        argv, last = [text], end
        for t2, s2, e2, _ in lits[i + 1:i + 40]:
            if not ARGV_GAP.match(script[last:s2]):
                break
            argv.append(t2)
            last = e2
        if len(argv) > 1:
            out.append(" ".join(shquote(a) for a in argv))
    seen, uniq = set(), []
    for c in out:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq[:MAX_CANDIDATES]


def script_texts(name, args, stdin, read):
    base = os.path.basename(name)
    if not INTERPRETER.match(base):
        return []
    evals, grouped, values, stops = FAMILIES.get(re.match(r"[a-zA-Z]+", base).group(0).lower(), DEFAULT_FAMILY)
    texts, positional, i, stopped = [], [], 0, False
    while i < len(args):
        a = args[i]
        if a in evals or (grouped and len(a) > 2 and re.fullmatch(grouped, a)):
            if i + 1 < len(args):
                texts.append(args[i + 1])
                i += 1
        elif a in stops:
            stopped = True
            break
        elif a in values:
            i += 1
        elif a.startswith(("--eval=", "--print=", "--command=")):
            texts.append(a.split("=", 1)[1])
        elif a == "-":
            positional.append(a)
        elif not a.startswith("-"):
            if base.startswith("deno") and a == "eval" and i + 1 < len(args):
                texts.append(args[i + 1])
            positional.append(a)
            break
        i += 1
    if not texts and not stopped:
        if positional and positional[0] != "-":
            body = read(positional[0])
            if body:
                texts.append(body)
        elif stdin:
            texts.append(stdin)
    return texts


MAKE_ASSIGN = lazyre.compile(r"([A-Za-z_][A-Za-z0-9_.-]*)\s*(\+|:|::|\?)?=\s*(.*)$", re.S)
MAKE_RULE = lazyre.compile(r"([^\t#:=][^:=]*?)\s*:(?!=)([^;]*)(?:;(.*))?$", re.S)
MAKE_REF = lazyre.compile(r"\$(?:\(([^()$]*)\)|\{([^{}$]*)\}|([@<^?*%+]|[A-Za-z]))")
MAX_MAKE_LINES = 400


def makefile_args(args):
    files, targets, overrides, base, i = [], [], {}, None, 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--file", "--makefile") and i + 1 < len(args):
            files.append(args[i + 1])
            i += 1
        elif a.startswith("--file=") or a.startswith("--makefile="):
            files.append(a.split("=", 1)[1])
        elif a in ("-C", "--directory") and i + 1 < len(args):
            base = args[i + 1]
            i += 1
        elif a.startswith("--directory="):
            base = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            files.append(a[2:])
        elif a in ("-j", "-l", "-o", "-W", "-I") and i + 1 < len(args):
            i += 1
        elif a.startswith("-"):
            pass
        elif "=" in a and re.match(r"[A-Za-z_][A-Za-z0-9_.-]*=", a):
            k, v = a.split("=", 1)
            overrides[k] = v
        else:
            targets.append(a)
        i += 1
    return files, targets, overrides, base


def makefile_recipes(text, targets, overrides, getenv):
    text = text[:MAX_TEXT].replace("\r\n", "\n")
    variables, rules, order, current = {}, {}, [], None
    lines = text.split("\n")
    i = 0
    while i < len(lines) and i < MAX_MAKE_LINES * 4:
        line = lines[i]
        i += 1
        if line.startswith("\t"):
            while line.endswith("\\") and i < len(lines):
                line += "\n" + lines[i]
                i += 1
            if current is not None:
                for t in current:
                    rules[t][1].append(line[1:])
            continue
        while line.endswith("\\") and i < len(lines):
            line = line[:-1] + " " + lines[i].strip()
            i += 1
        body = line.split("#", 1)[0].strip()
        if not body:
            continue
        m = MAKE_ASSIGN.match(body)
        if m:
            name, op, value = m.groups()
            variables[name] = (variables.get(name, "") + " " + value).strip() if op == "+" else (
                variables.get(name, value) if op == "?" else value)
            current = None
            continue
        r = MAKE_RULE.match(body)
        if r:
            names = r.group(1).split()
            prereqs = [p for p in r.group(2).replace("|", " ").split()]
            current = []
            for n in names:
                if n.startswith(".") or "%" in n:
                    continue
                entry = rules.setdefault(n, ([], []))
                entry[0].extend(prereqs)
                current.append(n)
                if n not in order:
                    order.append(n)
            if r.group(3) and current:
                for n in current:
                    rules[n][1].append(r.group(3).strip())
        else:
            current = None
    variables.update(overrides)

    def expand(value, target, prereqs, depth=0):
        def sub(m):
            name = m.group(1) or m.group(2) or m.group(3)
            if name == "@":
                return target
            if name == "<":
                return prereqs[0] if prereqs else ""
            if name == "^":
                return " ".join(prereqs)
            if name == "MAKE":
                return "make"
            if re.search(r"\s|[,:]", name):
                return "\ue000"
            if name in variables and depth < 6:
                return expand(variables[name], target, prereqs, depth + 1)
            return getenv(name)
        return MAKE_REF.sub(sub, value.replace("$$", "\ue001")).replace("\ue001", "$")

    goals = list(targets) or order[:1]
    out, seen, stack = [], set(), list(reversed(goals))
    while stack and len(out) < MAX_MAKE_LINES:
        t = stack.pop()
        if t in seen or t not in rules:
            continue
        seen.add(t)
        prereqs, recipe = rules[t]
        expanded = [expand(p, t, []) for p in prereqs]
        flat = [w for p in expanded for w in p.split()]
        for line in recipe:
            body = expand(line, t, flat).lstrip("@-+ \t")
            if body.strip():
                out.append(body)
        stack.extend(reversed(flat))
    return out
