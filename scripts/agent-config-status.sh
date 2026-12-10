#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: agent-config-status.sh [--profile personal|work] [--repo DIR] [--cached] [--quiet] [--timeout SEC] [--ttl SEC]

Compares installed-version, local clone HEAD, and remote origin/main.
Exit 0 when fresh (or locally fresh while offline), 1 when stale or not installed, 2 on bad usage.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

python3 - "$@" <<'PY'
import json
import os
import re
import subprocess
import sys
import time

SHA_RE = re.compile(r"\+([0-9a-f]{7,40})\b", re.I)


def read_first_line(path):
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s:
                    return s
    except OSError:
        return None
    return None


def run_git(repo, args, timeout=2.0, extra_env=None):
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    cmd = ["git"] + (["-C", repo] if repo else []) + list(args)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return None, False
    return r.stdout.strip(), r.returncode == 0


def git_toplevel(path):
    if not path or not os.path.isdir(path):
        return None
    out, ok = run_git(path, ["rev-parse", "--show-toplevel"])
    return out if ok and out else None


def detect_profile(home, explicit):
    if explicit:
        if explicit not in ("personal", "work"):
            print(f"unknown profile: {explicit} (use personal or work)", file=sys.stderr)
            sys.exit(2)
        return explicit
    marker = read_first_line(os.path.join(home, ".copilot", ".agent-config-profile"))
    return "work" if marker == "work" else "personal"


def find_clone(home, profile, state_dir, explicit_repo):
    candidates = []
    if explicit_repo:
        candidates.append(os.path.expanduser(explicit_repo))
    env_repo = os.environ.get("AGENT_CONFIG_REPO")
    if env_repo:
        candidates.append(os.path.expanduser(env_repo))
    saved = read_first_line(os.path.join(state_dir, "repo-path"))
    if saved:
        candidates.append(saved)
    if profile == "personal":
        link_path = os.path.join(home, ".claude", "CLAUDE.md")
        if os.path.exists(link_path):
            candidates.append(os.path.dirname(os.path.realpath(link_path)))
        candidates.extend([os.path.join(home, "agent-config"), os.path.join(home, "dev", "agent-config")])
    else:
        candidates.extend([os.path.join(home, "agent-config-work"), os.path.join(home, "dev", "agent-config-work")])
    for c in candidates:
        top = git_toplevel(c)
        if top:
            return top
    return None


def read_cache(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_cache(path, payload):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
            f.write("\n")
        os.replace(tmp, path)
    except OSError:
        pass


def fetch_remote_sha(clone_dir, remote_url, timeout_sec):
    ssh_timeout = max(1, int(timeout_sec))
    git_env = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "true",
        "GIT_SSH_COMMAND": f"ssh -o BatchMode=yes -o ConnectTimeout={ssh_timeout}",
    }
    if remote_url:
        out, ok = run_git(None, ["ls-remote", remote_url, "refs/heads/main"], timeout=timeout_sec, extra_env=git_env)
    elif clone_dir:
        out, ok = run_git(clone_dir, ["ls-remote", "origin", "refs/heads/main"], timeout=timeout_sec, extra_env=git_env)
    else:
        return None, False
    if not ok or not out:
        return None, False
    first = out.splitlines()[0].split()
    if first and re.fullmatch(r"[0-9a-f]{40}", first[0], re.I):
        return first[0].lower(), True
    return None, False


def sha_matches(short_or_full, full_sha):
    return bool(short_or_full and full_sha and full_sha.lower().startswith(short_or_full.lower()))


def parse_args(argv):
    profile = None
    repo = None
    cached = False
    quiet = False
    timeout_sec = float(os.environ.get("AGENT_CONFIG_REMOTE_TIMEOUT", "1"))
    ttl_sec = int(os.environ.get("AGENT_CONFIG_REMOTE_TTL", "28800"))
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--profile":
            if i + 1 >= len(argv):
                print("--profile needs a value", file=sys.stderr)
                sys.exit(2)
            profile = argv[i + 1]
            i += 2
        elif a.startswith("--profile="):
            profile = a.split("=", 1)[1]
            i += 1
        elif a == "--repo":
            if i + 1 >= len(argv):
                print("--repo needs a directory", file=sys.stderr)
                sys.exit(2)
            repo = argv[i + 1]
            i += 2
        elif a.startswith("--repo="):
            repo = a.split("=", 1)[1]
            i += 1
        elif a == "--cached":
            cached = True
            i += 1
        elif a in ("--quiet", "-q"):
            quiet = True
            i += 1
        elif a == "--timeout":
            if i + 1 >= len(argv):
                print("--timeout needs seconds", file=sys.stderr)
                sys.exit(2)
            timeout_sec = float(argv[i + 1])
            i += 2
        elif a == "--ttl":
            if i + 1 >= len(argv):
                print("--ttl needs seconds", file=sys.stderr)
                sys.exit(2)
            ttl_sec = int(argv[i + 1])
            i += 2
        else:
            print(f"unknown option: {a}", file=sys.stderr)
            sys.exit(2)
    return profile, repo, cached, quiet, timeout_sec, ttl_sec


def main():
    profile_arg, repo_arg, cached, quiet, timeout_sec, ttl_sec = parse_args(sys.argv[1:])
    home = os.path.expanduser("~")
    profile = detect_profile(home, profile_arg)
    repo_name = "agent-config-work" if profile == "work" else "agent-config"
    state_dir = os.path.join(home, ".local", "state", repo_name)
    clone_dir = find_clone(home, profile, state_dir, repo_arg)

    installed_raw = read_first_line(os.path.join(state_dir, "installed-version"))
    if not installed_raw:
        if not quiet:
            print(f"STALE: {repo_name} not installed -> run git pull --ff-only && ./install.sh")
        sys.exit(1)

    m = SHA_RE.search(installed_raw)
    installed_sha = m.group(1).lower() if m else None

    head_full = None
    if clone_dir:
        out, ok = run_git(clone_dir, ["rev-parse", "HEAD"])
        if ok and re.fullmatch(r"[0-9a-f]{40}", out, re.I):
            head_full = out.lower()

    remote_full = None
    remote_ok = False
    has_remote = False
    used_cache = False
    cache_path = os.path.join(state_dir, "remote-check.json")
    now = time.time()
    fail_ttl = min(ttl_sec, int(os.environ.get("AGENT_CONFIG_REMOTE_FAIL_TTL", "900")))

    if cached:
        doc = read_cache(cache_path)
        if doc and isinstance(doc.get("checked_at"), (int, float)):
            age = now - float(doc["checked_at"])
            limit = ttl_sec if doc.get("ok") else fail_ttl
            if 0 <= age < limit:
                sha = doc.get("remote_sha")
                remote_full = sha.lower() if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha, re.I) else None
                remote_ok = bool(doc.get("ok")) and remote_full is not None
                has_remote = True
                used_cache = True

    if not used_cache:
        remote_url = os.environ.get("AGENT_CONFIG_REMOTE") or None
        has_remote = bool(remote_url)
        if not has_remote and clone_dir:
            _, has_remote = run_git(clone_dir, ["remote", "get-url", "origin"])
        if has_remote:
            remote_full, remote_ok = fetch_remote_sha(clone_dir, remote_url, timeout_sec)
            write_cache(cache_path, {"checked_at": int(now), "remote_sha": remote_full, "ok": remote_ok})

    installed_behind_clone = bool(head_full and not sha_matches(installed_sha, head_full))
    clone_behind_remote = False
    ahead_of_remote = False
    if remote_full:
        if head_full:
            if head_full != remote_full:
                _, is_anc = run_git(clone_dir, ["merge-base", "--is-ancestor", remote_full, head_full])
                if is_anc:
                    ahead_of_remote = True
                else:
                    clone_behind_remote = True
        elif not sha_matches(installed_sha, remote_full):
            clone_behind_remote = True

    inst_disp = installed_sha[:7] if installed_sha else installed_raw
    if installed_behind_clone and clone_behind_remote:
        if not quiet:
            print(
                f"STALE: {repo_name} installed {inst_disp}, clone {head_full[:7]}, "
                f"origin/main {remote_full[:7]} -> run git pull --ff-only && ./install.sh"
            )
        sys.exit(1)
    if installed_behind_clone:
        if not quiet:
            print(
                f"STALE: {repo_name} installed {inst_disp}, clone {head_full[:7]} "
                f"-> run git pull --ff-only && ./install.sh"
            )
        sys.exit(1)
    if clone_behind_remote:
        if not quiet:
            print(
                f"STALE: {repo_name} installed {inst_disp}, origin/main {remote_full[:7]} "
                f"-> run git pull --ff-only && ./install.sh"
            )
        sys.exit(1)

    suffix = ""
    if ahead_of_remote:
        suffix = " (ahead of origin/main)"
    elif has_remote and not remote_ok:
        suffix = " (offline)"
    if not quiet:
        print(f"OK: {repo_name} {installed_raw}{suffix}")
    sys.exit(0)


main()
PY
