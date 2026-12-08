from shellexpand import OPAQUE
from shellword import dedupe

MAX_OUT = 262144
MAX_ALTS = 8


class Call:
    __slots__ = ("name", "argv", "env", "cwd", "stdin", "ev")

    def __init__(self, name, argv, env, cwd, stdin, ev):
        self.name, self.argv, self.env, self.cwd, self.stdin, self.ev = name, argv, env, cwd, stdin, ev


def cat(a, b):
    if b == [""]:
        return a
    if a == [""]:
        return b
    if len(a) * len(b) > MAX_ALTS:
        return [OPAQUE]
    out = dedupe([x + y for x in a for y in b])
    if any(len(x) > MAX_OUT for x in out):
        return [OPAQUE]
    return out


def union(a, b):
    out = dedupe(list(a) + list(b))
    return out if len(out) <= MAX_ALTS else [OPAQUE]
