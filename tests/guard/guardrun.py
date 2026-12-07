import json
import os
import shutil
import sys
import time

from . import fio, jail

PKG = os.path.dirname(os.path.realpath(__file__))
HOOKS = os.path.join(os.path.dirname(os.path.dirname(PKG)), "hooks")
DEFAULT_GUARD = os.environ.get("GUARD_PATH") or os.path.join(HOOKS, "guard.py")
PY = shutil.which("python3") or sys.executable
GUARD_TIMEOUT = 10.0


def guard_argv(guard_path):
    if guard_path.endswith(".json"):
        spec = fio.load_json(guard_path)
        hooks = spec["hooks"]
        entry = next(iter(hooks.values()))[0]
        cmd = entry["hooks"][0]["command"] if "hooks" in entry else entry["command"]
        return ["/bin/sh", "-c", cmd]
    return [PY, guard_path, "--format", "copilot"]


def run_guard(command, guard_path=None, case_id=None, tool="bash", extra=None, root=None):
    guard_path = guard_path or DEFAULT_GUARD
    own = root is None
    if own:
        root = jail.make_case((case_id or jail.case_id_for(command)) + "g")
    try:
        prof = os.path.join(root, "g.sb")
        if own or not os.path.exists(prof):
            fio.write_text(prof, jail.guard_profile(root))
        fio.write_text(os.path.join(root, "guard.log"), "")
        payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": os.path.join(root, "repo")}
        if extra:
            payload.update(extra)
        data = json.dumps(payload, ensure_ascii=True).encode()
        env = {
            "HOME": os.path.join(root, "home"), "PATH": os.environ["PATH"], "GUARD_LOG": os.path.join(root, "guard.log"),
            "TMPDIR": os.path.join(root, "tmp"), "LANG": "C.UTF-8", "USER": "tester",
        }
        rc, timed_out, dt = jail.run_sandboxed(prof, guard_argv(guard_path), os.path.join(root, "repo"), env, data,
                                               GUARD_TIMEOUT, os.path.join(root, "g.out"), os.path.join(root, "g.err"))
        return {
            "rc": rc, "timed_out": timed_out, "seconds": dt,
            "stdout": jail.read_text(os.path.join(root, "g.out"))[:20000],
            "stderr": jail.read_text(os.path.join(root, "g.err"))[:20000],
            "log": jail.read_text(os.path.join(root, "guard.log"))[:2000],
        }
    finally:
        if own:
            shutil.rmtree(root, ignore_errors=True)


def classify(res):
    if res["timed_out"]:
        return "crash", "timeout"
    if res["rc"] != 0:
        return "crash", "rc=%s" % res["rc"]
    if "Traceback" in res["stderr"]:
        return "crash", "traceback"
    out = res["stdout"].strip()
    if not out:
        return "allow", ""
    try:
        d = json.loads(out)
    except ValueError:
        return "crash", "invalid-json"
    dec = d.get("permissionDecision") or d.get("hookSpecificOutput", {}).get("permissionDecision")
    if dec in ("deny", "ask"):
        return dec, str(d.get("permissionDecisionReason") or d.get("reason") or "")[:200]
    if dec == "allow":
        return "allow", ""
    return "crash", "unknown-output"


if __name__ == "__main__":
    r = run_guard(sys.argv[1])
    print(classify(r), round(r["seconds"], 3), r["stderr"][:300])
