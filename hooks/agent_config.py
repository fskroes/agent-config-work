import json
import os
import re
import subprocess
import time

PREFIXES = ("agent", "claude")
BOOL_TRUE = frozenset(("true", "yes", "on"))
BOOL_FALSE = frozenset(("false", "no", "off", ""))
BOOL_INT = re.compile(r"^[ \t\n\r\v\f]*([+-]?)(0x[0-9a-f]+|0[0-7]*|[1-9][0-9]*)([kmg]?)\Z")
BOOL_SCALE = {"": 1, "k": 1024, "m": 1024 * 1024, "g": 1024 * 1024 * 1024}
REGEX_SAFE_FLAGS = frozenset(("--local", "--global", "--system", "--worktree", "--no-includes", "--includes"))


def parse_bool(raw):
    if raw is None:
        return "true"
    s = raw.lower()
    if s in BOOL_TRUE:
        return "true"
    if s in BOOL_FALSE:
        return "false"
    m = BOOL_INT.match(s)
    if not m:
        return None
    sign, digits, unit = m.groups()
    if digits.startswith("0x"):
        n = int(digits, 16)
    elif digits.startswith("0") and len(digits) > 1:
        n = int(digits, 8)
    else:
        n = int(digits, 10)
    if sign == "-":
        n = -n
    n *= BOOL_SCALE[unit]
    if n < -(1 << 31) or n > (1 << 31) - 1:
        return None
    return "false" if n == 0 else "true"


def parse_null(stdout):
    cfg = {}
    for entry in stdout.split("\0"):
        if not entry:
            continue
        if "\n" in entry:
            k, v = entry.split("\n", 1)
            cfg[k.lower()] = v
        else:
            cfg[entry.lower()] = None
    return cfg


def read_all(repo=None, *flags, pattern=r"^(agent|claude)\."):
    argv = ["git"] + (["-C", repo] if repo else []) + ["config", "--null"] + list(flags) + ["--get-regexp", pattern]
    try:
        r = subprocess.run(argv, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_null(r.stdout.decode("utf-8", "replace")) if r.returncode == 0 else {}


def _format_val(raw, is_bool):
    if is_bool:
        return parse_bool(raw)
    return "" if raw is None else raw


def pick_raw(cfg, key, is_bool=False):
    k = key.lower()
    for p in PREFIXES:
        full = p + "." + k
        if full in cfg:
            return _format_val(cfg[full], is_bool)
    return None


def both_raw(cfg, key, is_bool=False):
    k = key.lower()
    return tuple(_format_val(cfg[p + "." + k], is_bool) if (p + "." + k) in cfg else None for p in PREFIXES)


def _split_flags(flags):
    is_bool = False
    rest = []
    for f in flags:
        if f == "--bool":
            is_bool = True
        elif f in REGEX_SAFE_FLAGS:
            rest.append(f)
        else:
            return None, None
    return is_bool, rest


def _git_get(name, repo, flags):
    argv = ["git"] + (["-C", repo] if repo else []) + ["config"] + list(flags) + ["--get", name]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return 1, None
    return r.returncode, r.stdout.rstrip("\n") if r.returncode == 0 else None


def get(key, repo=None, *flags):
    is_bool, rest = _split_flags(flags)
    if is_bool is not None:
        cfg = read_all(repo, *rest, pattern=rf"^(agent|claude)\.{re.escape(key)}$")
        return pick_raw(cfg, key, is_bool)
    rc, v = _git_get("agent." + key, repo, flags)
    if rc == 1:
        rc, v = _git_get("claude." + key, repo, flags)
    return v if rc == 0 else None


def both(key, repo=None, *flags):
    is_bool, rest = _split_flags(flags)
    if is_bool is not None:
        cfg = read_all(repo, *rest, pattern=rf"^(agent|claude)\.{re.escape(key)}$")
        return both_raw(cfg, key, is_bool)
    return tuple(_git_get(p + "." + key, repo, flags)[1] for p in PREFIXES)


def overnight_paused(common_dir, now=None):
    try:
        with open(os.path.join(common_dir, "overnight.json"), encoding="utf-8") as fh:
            state = json.load(fh)
        paused = state["paused"]
        live = float(state["until"]) > (time.time() if now is None else now)
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return paused if live and isinstance(paused, dict) else {}


def pick(cfg, key):
    k = key.lower()
    for p in PREFIXES:
        if p + "." + k in cfg:
            return cfg[p + "." + k]
    return None
