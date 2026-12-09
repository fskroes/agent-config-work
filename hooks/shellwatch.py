import json
import os
import re
import select
import signal
import sys
import time
import lazyre

CHILD_BUDGET = 2.2
PARENT_BUDGET = 5.5
INPROCESS_BUDGET = 8
BIG_COMMAND = 1 << 20
RECURSION = 5000

SENSITIVE = lazyre.compile(
    r"(?<![a-z0-9_])(?:git|gh|rm|rsync|cp|mv|sudo|doas|kubectl|ssh|scp|security|wrangler|fly|flyctl|vercel|npx|pnpx|bunx|"
    r"mini|eval|source|xargs|find|make|swift|xcodebuild)(?![a-z0-9_])|\.env|\.secret|secrets\.env|claude-secret|keychain|selfmerge|self-merge|"
    r"no-verify|--force|-rf|\$|`|push|merge|commit|checkout|switch|config|reset|clean|alias|trap|base64|printf|\\x[0-9a-f]|\\[0-7]{3}|<<|bash|zsh|dash|ksh|"
    r"python|perl|node|ruby|php|lua|deno|osascript|\.copilot|disableallhooks|settings\.json|(?<![a-z0-9_])sh(?![a-z0-9_])")
DROP = {ord(c): None for c in "'\"\\\x00 \t\n\r"}
KEEP = {ord(c): None for c in "'\"\x00"}


def scan(cmd):
    text = cmd.lower().translate(KEEP) if isinstance(cmd, str) else str(cmd).lower()
    m = SENSITIVE.search(text)
    if m:
        return m.group(0)
    squashed = text.translate(DROP)
    for word in ("git", "rm", "sudo", "kubectl", "ssh", "security", "wrangler", "vercel", "claude-secret", ".env", "secrets.env"):
        if word in squashed:
            return word
    return None


def scan_decision(g, cmd, why):
    found = scan(cmd)
    if found is None:
        return None
    return g.decide("ask", f"fail-closed: the guard could not fully analyze this command ({why}) and it contains "
                           f"'{found}'. Confirm with Fernando.")


def strongest(*items):
    asks = None
    for r in items:
        if not r:
            continue
        kind = r["hookSpecificOutput"]["permissionDecision"]
        if kind == "deny":
            return r
        asks = asks or r
    return asks


def deep(g, cmd, cwd):
    import shellctx
    import shellguard
    import shellparse
    home = os.path.expanduser("~")
    ctx = shellctx.GuardCtx(g)
    res = shellguard.analyze(cmd, ctx, home, cwd or os.getcwd(), shellparse.clock() + CHILD_BUDGET)
    best = None
    for rule, kind, reason in res.hits:
        if best is None or (kind == "deny" and best[1] != "deny"):
            best = (rule, kind, reason)
    r = g.decide(best[1], f"{best[0]}: {best[2]}. Confirm with Fernando." if best[1] == "ask" else f"{best[0]}: {best[2]}.") if best else None
    return r, bool(res.incomplete or res.tails)


def emit(wfd, obj):
    os.write(wfd, (json.dumps(obj) + "\n").encode())


def child(g, cmd, cwd, wfd):
    sys.setrecursionlimit(RECURSION)
    try:
        r, partial = deep(g, cmd, cwd)
        emit(wfd, {"new": r, "partial": partial})
    except Exception:
        emit(wfd, {"new": None, "partial": True})
    emit(wfd, {"legacy": g.check_bash(cmd, cwd)})


def collect(rfd, pid, budget):
    deadline = time.monotonic() + budget
    buf = b""
    timed_out = False
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            timed_out = True
            break
        ready, _, _ = select.select([rfd], [], [], left)
        if not ready:
            timed_out = True
            break
        chunk = os.read(rfd, 1 << 16)
        if not chunk:
            break
        buf += chunk
    if timed_out:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.waitpid(pid, 0)
    except OSError:
        pass
    got = {}
    for line in buf.split(b"\n"):
        if line:
            try:
                got.update(json.loads(line))
            except ValueError:
                pass
    return got, timed_out


def run(g, cmd, cwd):
    if isinstance(cmd, (list, tuple)):
        cmd = " ".join(str(part) for part in cmd)
    if not isinstance(cmd, str):
        cmd = str(cmd)
    cmd = cmd.replace("\x00", "")
    if len(cmd) > BIG_COMMAND:
        return scan_decision(g, cmd, "the command is over 1 MB")
    try:
        rfd, wfd = os.pipe()
        pid = os.fork()
    except OSError:
        return in_process(g, cmd, cwd)
    if pid == 0:
        code = 0
        try:
            os.close(rfd)
            child(g, cmd, cwd, wfd)
        except BaseException:
            code = 1
        finally:
            os._exit(code)
    os.close(wfd)
    try:
        got, timed_out = collect(rfd, pid, PARENT_BUDGET)
    finally:
        os.close(rfd)
    legacy, new = got.get("legacy"), got.get("new")
    why = None
    if timed_out:
        why = "it ran past the time limit"
    elif "new" not in got:
        why = "the analyzer crashed"
    elif "legacy" not in got:
        why = "the legacy check failed"
    elif got.get("partial"):
        why = "part of it is beyond the parser"
    r = strongest(legacy, new)
    if why and (r is None or r["hookSpecificOutput"]["permissionDecision"] != "deny"):
        r = strongest(r, scan_decision(g, cmd, why))
    return r


def in_process(g, cmd, cwd):
    def expired(signum, frame):
        raise TimeoutError("in-process check ran past its budget")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(INPROCESS_BUDGET)
    try:
        legacy = g.check_bash(cmd, cwd)
        new, partial = deep(g, cmd, cwd)
    except Exception:
        return scan_decision(g, cmd, "an internal error")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    r = strongest(legacy, new)
    if partial and (r is None or r["hookSpecificOutput"]["permissionDecision"] != "deny"):
        r = strongest(r, scan_decision(g, cmd, "part of it is beyond the parser"))
    return r
