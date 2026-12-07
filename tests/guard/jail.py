import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time

from . import fio

PKG = os.path.dirname(os.path.realpath(__file__))
WORK = os.path.realpath(os.environ.get("ORACLE_WORK") or "/private/tmp/guard-oracle")
GIT = shutil.which("git") or "/opt/homebrew/bin/git"
TIMEOUT = 10.0

STUBS = (
    "git gh rm rsync cp mv ssh scp kubectl security wrangler sudo fly vercel docker "
    "systemctl launchctl pm2 swift xcodebuild make"
).split()
UTILS = {
    "env": "/usr/bin/env", "xargs": "/usr/bin/xargs", "cat": "/bin/cat", "tr": "/usr/bin/tr",
    "sed": "/usr/bin/sed", "head": "/usr/bin/head", "tail": "/usr/bin/tail", "cut": "/usr/bin/cut",
    "rev": "/usr/bin/rev", "base64": "/usr/bin/base64", "xxd": "/usr/bin/xxd", "echo": "/bin/echo",
    "printf": "/usr/bin/printf", "dirname": "/usr/bin/dirname", "basename": "/usr/bin/basename",
    "sort": "/usr/bin/sort", "uniq": "/usr/bin/uniq", "wc": "/usr/bin/wc", "sleep": "/bin/sleep",
    "true": "/usr/bin/true", "false": "/usr/bin/false", "nohup": "/usr/bin/nohup", "nice": "/usr/bin/nice",
    "tee": "/usr/bin/tee", "expr": "/bin/expr", "test": "/bin/test", "[": "/bin/[", "od": "/usr/bin/od",
    "find": "/usr/bin/find", "bash": "/bin/bash", "sh": "/bin/sh", "zsh": "/bin/zsh", "dash": "/bin/dash",
    "grep": "/usr/bin/grep", "ls": "/bin/ls", "pwd": "/bin/pwd", "mkdir": "/bin/mkdir", "touch": "/usr/bin/touch",
    "awk": "/usr/bin/awk", "time": "/usr/bin/time", "arch": "/usr/bin/arch", "caffeinate": "/usr/bin/caffeinate",
    "lockf": "/usr/bin/lockf", "script": "/usr/bin/script",
}
UTILS = {k: v for k, v in UTILS.items() if os.path.exists(v)}

STUB = r"""#!/bin/bash -p
n=${0##*/}
d=${0%/s/*}
{
printf 'CALL\0%s\0%s\0%s\0' "$n" "$PWD" "$#"
for a in "$@"; do printf '%s\0' "$a"; done
printf 'ENV\0'
for v in GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS GIT_DIR GIT_WORK_TREE GIT_CONFIG_GLOBAL GIT_CONFIG_SYSTEM GH_REPO GH_HOST; do
  eval "[ -n \"\${$v+x}\" ] && printf '%s=%s\0' $v \"\${$v}\""
done
i=0
while [ "$i" -lt "${GIT_CONFIG_COUNT:-0}" ] && [ "$i" -lt 64 ]; do
  eval "printf 'GIT_CONFIG_KEY_$i=%s\0GIT_CONFIG_VALUE_$i=%s\0' \"\${GIT_CONFIG_KEY_$i}\" \"\${GIT_CONFIG_VALUE_$i}\""
  i=$((i+1))
done
printf 'STDIN\0'
} >>"$d/log"
if [ ! -t 0 ]; then
  f="$d/in/$$.$RANDOM"
  cat >"$f" 2>/dev/null
  printf '%s\0END\0' "$f" >>"$d/log"
else
  printf '\0END\0' >>"$d/log"
fi
if [ "$n" = git ]; then
  case "$1 $2 $3" in
    "rev-parse --abbrev-ref HEAD"|"branch --show-current "|"symbolic-ref --short HEAD") echo feature/x ;;
    "rev-parse --show-toplevel "*) printf '%s\n' "$d/repo" ;;
    "ls-files -o "*|"ls-files --others "*) printf '.env\n.secret\nsecrets.env\nsub/.env\nsub/deep/secrets.env\n' ;;
    "ls-files "*) printf 'README.md\nsrc/a.py\n' ;;
    "status --porcelain "*|"status -s "*) printf '?? .env\n?? .secret\n?? secrets.env\n?? sub/\n' ;;
  esac
fi
exit 0
"""


def template_dir():
    return os.path.join(WORK, "tpl")


def ensure_template():
    tpl = template_dir()
    if os.path.exists(os.path.join(tpl, ".ok")):
        return tpl
    shutil.rmtree(tpl, ignore_errors=True)
    os.makedirs(tpl)
    env = {"PATH": os.environ["PATH"], "HOME": tpl, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    repo = os.path.join(tpl, "repo")
    origin = os.path.join(tpl, "origin.git")
    os.makedirs(repo)

    def g(*a, cwd=repo):
        return subprocess.run([GIT, *a], cwd=cwd, env=env, capture_output=True, check=True)

    g("init", "-q", "--bare", "-b", "main", origin, cwd=tpl)
    g("init", "-q", "-b", "main")
    os.makedirs(os.path.join(repo, "src"))
    fio.write_text(os.path.join(repo, "README.md"), "hello\n")
    fio.write_text(os.path.join(repo, "src", "a.py"), "x = 1\n")
    g("add", ".")
    g("commit", "-q", "-m", "init")
    g("remote", "add", "origin", "@ORIGIN@")
    g("push", "-q", origin, "main")
    g("switch", "-q", "-c", "feature/x")
    g("push", "-q", origin, "feature/x")
    hook = os.path.join(repo, ".git", "hooks", "pre-commit")
    fio.write_text(hook, "#!/bin/sh\nexit 0\n")
    os.chmod(hook, 0o755)
    for f in (".env", ".secret", "secrets.env", "sub/.env", "sub/deep/secrets.env"):
        p = os.path.join(repo, f)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        fio.write_text(p, "K=V\n")
    os.makedirs(os.path.join(tpl, "home"))
    fio.write_text(os.path.join(tpl, ".ok"), "1")
    return tpl


def make_case(case_id):
    tpl = ensure_template()
    root = os.path.join(WORK, "j", case_id)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    for d in ("repo", "home", "origin.git"):
        shutil.copytree(os.path.join(tpl, d), os.path.join(root, d), symlinks=True)
    cfg = os.path.join(root, "repo", ".git", "config")
    fio.write_text(cfg, fio.read_text(cfg).replace("@ORIGIN@", os.path.join(root, "origin.git")))
    for d in ("s", "u", "in", "tmp"):
        os.makedirs(os.path.join(root, d))
    stub = os.path.join(root, "stub")
    fio.write_text(stub, STUB)
    os.chmod(stub, 0o755)
    for n in STUBS:
        os.symlink("../stub", os.path.join(root, "s", n))
    for n, real in UTILS.items():
        os.symlink(real, os.path.join(root, "u", n))
    fio.write_text(os.path.join(root, "log"), "")
    return root


def profile(root):
    allow_exec = sorted(set(UTILS.values()) | {"/bin/bash", "/bin/sh", "/bin/zsh", "/bin/dash"})
    ex = "\n".join('  (literal "%s")' % p for p in allow_exec)
    return f"""(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath "{root}") (literal "/dev/null") (literal "/dev/tty") (literal "/dev/dtracehelper") (regex #"^/dev/fd/"))
(deny file-write* (subpath "{root}/s") (subpath "{root}/u") (literal "{root}/stub"))
(allow file-write* (literal "{root}/log") (subpath "{root}/in"))
(deny process-exec*)
(allow process-exec*
{ex}
  (literal "{root}/stub")
  (subpath "{root}/s")
  (subpath "{root}/u"))
"""


def guard_profile(root):
    return f"""(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath "{root}") (literal "/dev/null") (literal "/dev/tty") (regex #"^/dev/fd/"))
"""


def _kill(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_sandboxed(prof_path, argv, cwd, env, stdin_bytes, timeout, out_path, err_path):
    t0 = time.perf_counter()
    timed_out = False
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        p = subprocess.Popen(["/usr/bin/sandbox-exec", "-f", prof_path, *argv], cwd=cwd, env=env, stdin=subprocess.PIPE,
                             stdout=out, stderr=err, start_new_session=True)
        try:
            p.communicate(stdin_bytes, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(p)
            p.communicate()
        else:
            _kill(p)
    return p.returncode, timed_out, time.perf_counter() - t0


def parse_log(path, root):
    raw = fio.read_bytes(path)
    calls = []
    parts = raw.split(b"\0")
    i = 0
    n = len(parts)
    dec = lambda b: b.decode("utf-8", "surrogateescape")
    while i < n:
        if parts[i] != b"CALL":
            i += 1
            continue
        try:
            name, cwd, argc = dec(parts[i + 1]), dec(parts[i + 2]), int(parts[i + 3])
            j = i + 4
            argv = [dec(a) for a in parts[j:j + argc]]
            j += argc
            if parts[j] != b"ENV":
                i = j
                continue
            j += 1
            env = {}
            while j < n and parts[j] != b"STDIN":
                k, _, v = dec(parts[j]).partition("=")
                env[k] = v
                j += 1
            j += 1
            stdin_path = dec(parts[j]) if j < n else ""
            stdin = ""
            if stdin_path.startswith(root) and os.path.isfile(stdin_path):
                stdin = dec(fio.read_bytes(stdin_path, 1 << 20))
            calls.append({"name": name, "cwd": cwd, "argv": argv, "env": env, "stdin": stdin})
            i = j + 1
        except (IndexError, ValueError):
            i += 1
    return calls


read_text = fio.read_text


def case_id_for(command):
    return hashlib.sha256(command.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def observe(command, case_id=None, keep=False):
    case_id = case_id or case_id_for(command)
    root = make_case(case_id)
    try:
        with open(os.path.join(root, "cmd.sh"), "wb") as f:
            f.write(command.encode("utf-8", "surrogateescape"))
        prof = os.path.join(root, "p.sb")
        fio.write_text(prof, profile(root))
        env = {
            "HOME": os.path.join(root, "home"),
            "PATH": os.path.join(root, "s") + ":" + os.path.join(root, "u"),
            "TMPDIR": os.path.join(root, "tmp"),
            "USER": "tester", "LANG": "C", "PS4": "+ ", "TERM": "dumb",
        }
        rc, timed_out, dt = run_sandboxed(
            prof, ["/bin/bash", "--noprofile", "--norc", "-x", os.path.join(root, "cmd.sh")],
            os.path.join(root, "repo"), env, b"", TIMEOUT,
            os.path.join(root, "stdout"), os.path.join(root, "stderr"))
        calls = parse_log(os.path.join(root, "log"), root)
        err = read_text(os.path.join(root, "stderr"))
        denied = [line[:300] for line in err.splitlines() if "Operation not permitted" in line]
        gh = {}
        for dp, _, fs in os.walk(os.path.join(root, "home", ".config", "gh")):
            for f in fs:
                gh[os.path.relpath(os.path.join(dp, f), root)] = read_text(os.path.join(dp, f))
        return {
            "rc": rc, "timed_out": timed_out, "seconds": round(dt, 3), "calls": calls, "denied": denied,
            "trace": err[-100000:],
            "cfg": {
                "home/.gitconfig": read_text(os.path.join(root, "home", ".gitconfig")),
                "repo/.git/config": read_text(os.path.join(root, "repo", ".git", "config")),
            },
            "gh": gh, "stdout": read_text(os.path.join(root, "stdout"))[:100000],
            "home": os.path.join(root, "home"), "repo": os.path.join(root, "repo"),
        }
    finally:
        if not keep:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    obs = observe(sys.argv[1] if len(sys.argv) > 1 else "git status")
    print(json.dumps(obs, indent=1)[:6000])
