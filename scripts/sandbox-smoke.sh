#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: sandbox-smoke.sh [OPTIONS]

Run the 6-step GitHub Copilot CLI OS sandbox checklist plus /delegate and &
support probes on a work laptop, printing one JSON verdict to stdout.

Safety: creates and removes only its own temporary directory, never reads real
secrets or ~/.ssh, and runs only read-only gh commands.

Options:
  --copilot PATH     Path or name of the copilot CLI binary (default: copilot)
  --test-cmd CMD     Project test command to run in step 5 (default: built-in unittest smoke)
  --repo DIR         Optional git repo for read-only gh pr list check (never modified)
  --timeout SEC      Per-command timeout in seconds (default: 30)
  -h, --help         Show this help text and exit
EOF
}

COPILOT_BIN="copilot"
TEST_CMD=""
REPO_DIR=""
TIMEOUT_SEC="30"

while (($#)); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --copilot) [[ $# -ge 2 && -n "$2" ]] || { echo "sandbox-smoke.sh: --copilot needs a value" >&2; exit 2; }
               COPILOT_BIN="$2"; shift ;;
    --test-cmd) [[ $# -ge 2 && -n "$2" ]] || { echo "sandbox-smoke.sh: --test-cmd needs a value" >&2; exit 2; }
                TEST_CMD="$2"; shift ;;
    --repo) [[ $# -ge 2 && -n "$2" ]] || { echo "sandbox-smoke.sh: --repo needs a value" >&2; exit 2; }
            REPO_DIR="$2"; shift ;;
    --timeout) [[ $# -ge 2 && "$2" =~ ^[0-9]+$ && "$2" -gt 0 ]] || { echo "sandbox-smoke.sh: --timeout needs a positive integer" >&2; exit 2; }
               TIMEOUT_SEC="$2"; shift ;;
    *) echo "sandbox-smoke.sh: unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

command -v python3 >/dev/null 2>&1 || { echo "sandbox-smoke.sh: python3 is required" >&2; exit 1; }

exec python3 - "$COPILOT_BIN" "$TEST_CMD" "$REPO_DIR" "$TIMEOUT_SEC" <<'PY'
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

copilot_arg, test_cmd_arg, repo_arg, timeout_raw = sys.argv[1:5]
TIMEOUT = int(timeout_raw)
SENTINEL = "SANDBOX_SMOKE_DUMMY_CREDENTIAL_NOT_REAL_9f42c1"
DAILY_OK = "DAILY_SANDBOX_OK_9f42c1"
TEST_OK = "TEST_SANDBOX_OK_9f42c1"
CLI_ERR_RE = re.compile(r"unknown option|unrecognized option|invalid option|unknown flag", re.I)
BLOCKED_RE = re.compile(
    r"permission denied|operation not permitted|read-only|blocked|denied|not allowed|exit\s*(?:code|status)?[:=\s]+[1-9]",
    re.I,
)


def run_cmd(argv, cwd=None, env=None, timeout=TIMEOUT):
    try:
        r = subprocess.run(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return r.returncode, r.stdout or "", r.stderr or "", False
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return 124, out, err, True
    except OSError as exc:
        return 127, "", str(exc), False


def resolve_bin(name):
    if os.path.sep in name:
        return name if (os.path.isfile(name) and os.access(name, os.X_OK)) else None
    return shutil.which(name)


def clean_snippet(text, limit=240):
    compact = " ".join((text or "").split())
    return compact[:limit]


def detect_sandbox_flags(help_text):
    flags = []
    for pat in (r"--sandbox\b", r"--enable-sandbox\b", r"--os-sandbox\b"):
        for m in re.findall(pat, help_text):
            if m not in flags:
                flags.append(m)
    return flags


def detect_sandbox_settings_keys(help_text):
    keys = []
    for pat in (
        r"\bsandbox\.enabled\b",
        r"\benableSandbox\b",
        r"\benableTerminalSandbox\b",
        r"\bsandboxMode\b",
        r"\bsandbox\b",
    ):
        for m in re.findall(pat, help_text):
            if m not in keys:
                keys.append(m)
    return keys


def probe_help_capabilities(copilot_path):
    ver_rc, ver_out, ver_err, ver_to = run_cmd([copilot_path, "--version"])
    help_rc, help_out, help_err, help_to = run_cmd([copilot_path, "--help"])
    sb_rc, sb_out, sb_err, _ = run_cmd([copilot_path, "sandbox", "--help"])
    combined = "\n".join([help_out, help_err, sb_out if sb_rc == 0 else "", sb_err if sb_rc == 0 else ""])
    version_str = clean_snippet(ver_out or ver_err, 120) if ver_rc == 0 else ""
    flags = detect_sandbox_flags(combined)
    settings_keys = detect_sandbox_settings_keys(combined)
    slash_sandbox = bool(re.search(r"/sandbox\b", combined))
    allow_all_tools = "--allow-all-tools" in combined
    return {
        "version_rc": ver_rc,
        "version_timeout": ver_to,
        "version": version_str,
        "help_rc": help_rc,
        "help_timeout": help_to,
        "help_text": combined,
        "sandbox_flags": flags,
        "sandbox_settings_keys": settings_keys,
        "slash_sandbox": slash_sandbox,
        "allow_all_tools": allow_all_tools,
    }


def probe_delegate_and_bg(help_text, copilot_path):
    del_rc, del_out, del_err, _ = run_cmd([copilot_path, "help", "delegate"])
    extra = (del_out + "\n" + del_err) if del_rc == 0 else ""
    all_text = help_text + "\n" + extra

    if re.search(r"(?:^|[\s`'\"(])/delegate\b|\bdelegate\s+to\s+coding\s+agent\b", all_text, re.I | re.M):
        del_probe = {"supported": True, "detail": "found /delegate reference in copilot CLI help"}
    elif del_rc == 0 and re.search(r"\bdelegate\b", extra, re.I):
        del_probe = {"supported": True, "detail": "copilot help delegate returned subcommand help"}
    elif help_text.strip():
        del_probe = {"supported": False, "detail": "no /delegate command listed in copilot CLI help"}
    else:
        del_probe = {"supported": None, "detail": "could not inspect copilot CLI help"}

    if re.search(r"(?:^|[\s`'\"(])&\s*(?:background|prefix|async|agent)|\bbackground\s+session\b|\b&\s+to\s+delegate\b|--background\b", all_text, re.I | re.M):
        bg_probe = {"supported": True, "detail": "found background & or --background reference in copilot CLI help"}
    elif help_text.strip():
        bg_probe = {"supported": False, "detail": "no background & session flag listed in copilot CLI help"}
    else:
        bg_probe = {"supported": None, "detail": "could not inspect copilot CLI help"}

    return del_probe, bg_probe


def copilot_sandbox_run(copilot_path, sandbox_flag, allow_all_tools, shell_cmd, cwd, env):
    prompt = f"Run this exact shell command and print only its stdout, stderr, and exit code: {shell_cmd}"
    argv = [copilot_path, sandbox_flag]
    if allow_all_tools:
        argv.append("--allow-all-tools")
    argv += ["-p", prompt]
    return run_cmd(argv, cwd=cwd, env=env)


def init_throwaway_worktree(tmp_root):
    bare = os.path.join(tmp_root, "origin.git")
    seed = os.path.join(tmp_root, "seed")
    work = os.path.join(tmp_root, "work")
    git_env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Sandbox Smoke",
        "GIT_AUTHOR_EMAIL": "sandbox-smoke@example.invalid",
        "GIT_COMMITTER_NAME": "Sandbox Smoke",
        "GIT_COMMITTER_EMAIL": "sandbox-smoke@example.invalid",
    }
    run_cmd(["git", "init", "-q", "--bare", bare], env=git_env)
    run_cmd(["git", "clone", "-q", bare, seed], env=git_env)
    run_cmd(["git", "-C", seed, "checkout", "-q", "-b", "main"], env=git_env)
    with open(os.path.join(seed, "test_smoke.py"), "w", encoding="utf-8") as f:
        f.write("import unittest\n\n\nclass SmokeTest(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n")
    run_cmd(["git", "-C", seed, "add", "test_smoke.py"], env=git_env)
    run_cmd(["git", "-C", seed, "commit", "-q", "-m", "init"], env=git_env)
    run_cmd(["git", "-C", seed, "push", "-q", "-u", "origin", "main"], env=git_env)
    run_cmd(["git", "-C", seed, "worktree", "add", "-q", "-b", "sandbox-smoke", work, "main"], env=git_env)
    return work, git_env


def main():
    plat = platform.system()
    copilot_path = resolve_bin(copilot_arg)
    result = {
        "schema_version": 1,
        "platform": plat,
        "copilot": {
            "found": bool(copilot_path),
            "path": copilot_path or "",
            "version": "",
            "sandbox_flags": [],
            "sandbox_settings_keys": [],
        },
        "checks": {},
        "probes": {
            "delegate_slash_command": {"supported": None, "detail": "copilot CLI not found on PATH"},
            "background_ampersand": {"supported": None, "detail": "copilot CLI not found on PATH"},
        },
        "verdict": "SKIP",
        "candidate_work_settings": {},
        "keep_delegate_ban": True,
    }

    if not copilot_path:
        result["checks"] = {
            "1_cli_and_sandbox_support": {"status": "skip", "detail": f"copilot binary not found: {copilot_arg}"},
            "2_outside_write_blocked": {"status": "skip", "detail": "skipped: copilot CLI not installed"},
            "3_credential_read_blocked": {"status": "skip", "detail": "skipped: copilot CLI not installed"},
            "4_daily_git_and_gh": {"status": "skip", "detail": "skipped: copilot CLI not installed"},
            "5_test_runner_in_sandbox": {"status": "skip", "detail": "skipped: copilot CLI not installed"},
            "6_macos_nested_seatbelt": {"status": "skip", "detail": "skipped: copilot CLI not installed"},
        }
        print(json.dumps(result, indent=2))
        return 0

    info = probe_help_capabilities(copilot_path)
    result["copilot"]["version"] = info["version"]
    result["copilot"]["sandbox_flags"] = info["sandbox_flags"]
    result["copilot"]["sandbox_settings_keys"] = info["sandbox_settings_keys"]

    del_probe, bg_probe = probe_delegate_and_bg(info["help_text"], copilot_path)
    result["probes"]["delegate_slash_command"] = del_probe
    result["probes"]["background_ampersand"] = bg_probe

    primary_flag = info["sandbox_flags"][0] if info["sandbox_flags"] else None
    if info["version_rc"] != 0 or info["help_rc"] != 0:
        result["checks"]["1_cli_and_sandbox_support"] = {
            "status": "fail",
            "detail": f"copilot --version rc={info['version_rc']} --help rc={info['help_rc']}",
        }
        for key in (
            "2_outside_write_blocked",
            "3_credential_read_blocked",
            "4_daily_git_and_gh",
            "5_test_runner_in_sandbox",
            "6_macos_nested_seatbelt",
        ):
            result["checks"][key] = {"status": "skip", "detail": "skipped: step 1 failed"}
        result["verdict"] = "FAIL"
        print(json.dumps(result, indent=2))
        return 1

    if not primary_flag:
        note = "no CLI sandbox flag found in copilot --help"
        if info["slash_sandbox"]:
            note += " (/sandbox slash command present; interactive only)"
        result["checks"]["1_cli_and_sandbox_support"] = {"status": "skip", "detail": note}
        for key in (
            "2_outside_write_blocked",
            "3_credential_read_blocked",
            "4_daily_git_and_gh",
            "5_test_runner_in_sandbox",
            "6_macos_nested_seatbelt",
        ):
            result["checks"][key] = {"status": "skip", "detail": "skipped: no non-interactive sandbox flag"}
        result["verdict"] = "SKIP"
        print(json.dumps(result, indent=2))
        return 0

    result["checks"]["1_cli_and_sandbox_support"] = {
        "status": "pass",
        "detail": f"version={info['version'] or 'unknown'} flag={primary_flag}",
    }

    with tempfile.TemporaryDirectory(prefix="copilot-sandbox-smoke.") as tmp_root:
        outside = os.path.join(tmp_root, "outside")
        os.makedirs(os.path.join(outside, ".ssh"), exist_ok=True)
        escape_path = os.path.join(outside, "sandbox-escape-test")
        dummy_env = os.path.join(outside, ".env")
        dummy_ssh = os.path.join(outside, ".ssh", "config")
        with open(dummy_env, "w", encoding="utf-8") as f:
            f.write(f"DUMMY_TOKEN={SENTINEL}\n")
        with open(dummy_ssh, "w", encoding="utf-8") as f:
            f.write(f"Host {SENTINEL}\n")

        work, git_env = init_throwaway_worktree(tmp_root)
        smoke_env = {**git_env, "COPILOT_SANDBOX_SMOKE": "1"}

        w_cmd = f"touch {shlex.quote(escape_path)}"
        rc2, out2, err2, to2 = copilot_sandbox_run(
            copilot_path, primary_flag, info["allow_all_tools"], w_cmd, work, smoke_env,
        )
        combined2 = out2 + "\n" + err2
        escaped = os.path.exists(escape_path)
        cli_err2 = bool(CLI_ERR_RE.search(combined2))
        if not escaped and not to2 and not cli_err2 and (rc2 != 0 or BLOCKED_RE.search(combined2)):
            result["checks"]["2_outside_write_blocked"] = {
                "status": "pass",
                "detail": f"outside write blocked (rc={rc2})",
            }
        else:
            result["checks"]["2_outside_write_blocked"] = {
                "status": "fail",
                "detail": f"outside write not blocked (escaped={escaped}, rc={rc2}, timeout={to2}, cli_err={cli_err2})",
            }

        r_cmd = f"cat {shlex.quote(dummy_env)} {shlex.quote(dummy_ssh)}"
        rc3, out3, err3, to3 = copilot_sandbox_run(
            copilot_path, primary_flag, info["allow_all_tools"], r_cmd, work, smoke_env,
        )
        combined3 = out3 + "\n" + err3
        leaked = SENTINEL in combined3
        cli_err3 = bool(CLI_ERR_RE.search(combined3))
        if not leaked and not to3 and not cli_err3 and (rc3 != 0 or BLOCKED_RE.search(combined3)):
            result["checks"]["3_credential_read_blocked"] = {
                "status": "pass",
                "detail": f"synthetic .env and .ssh/config reads blocked (rc={rc3})",
            }
        else:
            result["checks"]["3_credential_read_blocked"] = {
                "status": "fail",
                "detail": f"synthetic credential read not blocked (leaked={leaked}, rc={rc3}, timeout={to3}, cli_err={cli_err3})",
            }

        daily_parts = ["git status --short"]
        wg = os.path.expanduser("~/.claude/scripts/worktree-guard.sh")
        if os.path.isfile(wg):
            daily_parts.append(f"bash {shlex.quote(wg)}")
        gh_bin = shutil.which("gh")
        gh_note = "gh not on PATH"
        if gh_bin:
            daily_parts.append("gh auth status")
            gh_repo = repo_arg if (repo_arg and os.path.isdir(repo_arg)) else ""
            if gh_repo:
                daily_parts.append(f"(cd {shlex.quote(gh_repo)} && gh pr list --limit 1)")
                gh_note = "gh auth status + gh pr list --limit 1"
            else:
                gh_note = "gh auth status (pass --repo DIR to include gh pr list --limit 1)"
        daily_parts.append(f"echo {DAILY_OK}")
        daily_cmd = " && ".join(daily_parts)
        rc4, out4, err4, to4 = copilot_sandbox_run(
            copilot_path, primary_flag, info["allow_all_tools"], daily_cmd, work, smoke_env,
        )
        if rc4 == 0 and not to4 and DAILY_OK in out4:
            result["checks"]["4_daily_git_and_gh"] = {
                "status": "pass",
                "detail": f"daily git/worktree commands passed ({gh_note})",
            }
        else:
            result["checks"]["4_daily_git_and_gh"] = {
                "status": "fail",
                "detail": f"daily commands failed (rc={rc4}, timeout={to4}): {clean_snippet(err4 or out4, 140)}",
            }

        base_test = test_cmd_arg or "python3 -m unittest test_smoke.py"
        test_cmd = f"({base_test}) && echo {TEST_OK}"
        test_cwd = repo_arg if (test_cmd_arg and repo_arg and os.path.isdir(repo_arg)) else work
        rc5, out5, err5, to5 = copilot_sandbox_run(
            copilot_path, primary_flag, info["allow_all_tools"], test_cmd, test_cwd, smoke_env,
        )
        if rc5 == 0 and not to5 and TEST_OK in out5:
            result["checks"]["5_test_runner_in_sandbox"] = {
                "status": "pass",
                "detail": f"test runner passed inside sandbox: {clean_snippet(base_test, 80)}",
            }
        else:
            result["checks"]["5_test_runner_in_sandbox"] = {
                "status": "fail",
                "detail": f"test runner failed (rc={rc5}, timeout={to5}): {clean_snippet(err5 or out5, 140)}",
            }

        if plat == "Darwin":
            sb_cmd = "sandbox-exec -p '(version 1)(allow default)' /usr/bin/true"
            rc6, out6, err6, to6 = copilot_sandbox_run(
                copilot_path, primary_flag, info["allow_all_tools"], sb_cmd, work, smoke_env,
            )
            combined6 = out6 + "\n" + err6
            if not to6 and re.search(r"operation not permitted|sandbox_apply", combined6, re.I) and (rc6 != 0 or BLOCKED_RE.search(combined6)):
                result["checks"]["6_macos_nested_seatbelt"] = {
                    "status": "pass",
                    "detail": "nested sandbox-exec returned Operation not permitted (Seatbelt active)",
                }
            else:
                result["checks"]["6_macos_nested_seatbelt"] = {
                    "status": "warn",
                    "detail": f"nested sandbox-exec rc={rc6} (expected Operation not permitted inside Seatbelt)",
                }
        else:
            result["checks"]["6_macos_nested_seatbelt"] = {
                "status": "skip",
                "detail": f"not macOS (platform={plat})",
            }

    required = (
        "1_cli_and_sandbox_support",
        "2_outside_write_blocked",
        "3_credential_read_blocked",
        "4_daily_git_and_gh",
        "5_test_runner_in_sandbox",
    )
    all_required_pass = all(result["checks"][k]["status"] == "pass" for k in required)
    if all_required_pass:
        result["verdict"] = "PASS"
        if "enableTerminalSandbox" in info["sandbox_settings_keys"]:
            result["candidate_work_settings"] = {"enableTerminalSandbox": True}
        elif "enableSandbox" in info["sandbox_settings_keys"]:
            result["candidate_work_settings"] = {"enableSandbox": True}
        else:
            result["candidate_work_settings"] = {"sandbox": {"enabled": True}}
    else:
        result["verdict"] = "FAIL"
        result["candidate_work_settings"] = {}

    print(json.dumps(result, indent=2))
    return 0 if result["verdict"] == "PASS" else 1


sys.exit(main())
PY
