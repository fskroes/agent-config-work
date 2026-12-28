#!/usr/bin/env python3
from __future__ import annotations
USAGE = """check_verify: test a repo's verify skill against the verify contract. Stdlib only.

The contract is in ../SKILL.md ("The contract"). This script is its executable form:
the SessionStart hook, the weekly report, the evals and every critic call it, so the
rules live here once.

  check_verify.py [REPO]                    static: skill file, sections, verify command, coverage
  check_verify.py [REPO] --run              static, then run the verify command and check its output
  check_verify.py [REPO] --output F --exit N   check a saved stdout (F) and exit code (N), no run
  check_verify.py --scan DIR                one TSV row per git repo under DIR
  check_verify.py [REPO] --nudge            the SessionStart hook's message, or nothing

stdout is one JSON object (a TSV for --scan, plain text for --nudge). Exit 0 means the
contract holds (or, for --scan and --nudge, that the report was written), 1 means a rule
fails, 2 means bad usage or not a git repo.
"""

import argparse
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(os.path.realpath(__file__)).parents[3] / "hooks"))
import agent_config  # noqa: E402

sys.path.insert(0, str(Path(os.path.realpath(__file__)).parent))
import playtest  # noqa: E402

DEFAULT_CMD = "scripts/verify smoke"
SECTIONS = ("## Rule", "## When", "## Commands", "## Read the output", "## What it checks")
RUN_TIMEOUT = 1800
SHARED_FOLDERS = {Path("/"), Path.home().resolve(), Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()}
PASS_STATUSES = {"pass", "passed", "ok"}
FAIL_STATUSES = {"fail", "failed", "error"}
SKIP_STATUSES = {"skip", "skipped"}
COVERAGE_COUNT_KEYS = ("surfaces", "count", "checked", "total")
SHAPE_ORDER = ("web", "api", "cli", "native", "daemon")
CLI_SPEC_PATHS = ("cli-spec.json", "scripts/cli-spec.json")
WEB_DEPS = frozenset(("next", "vite", "astro", "react", "react-dom", "vue", "svelte", "@sveltejs/kit",
                      "@remix-run/react", "@angular/core", "solid-js"))
API_DEPS = frozenset(("express", "fastify", "hono", "koa", "@hapi/hapi", "@nestjs/core", "ws"))
WEB_CONFIGS = ("next.config.js", "next.config.mjs", "next.config.ts", "vite.config.js", "vite.config.ts",
               "vite.config.mjs", "astro.config.mjs", "astro.config.ts", "svelte.config.js", "nuxt.config.ts")
LAUNCHD_DIRS = ("launchd", "scripts")
CODE_EXTS = frozenset((".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rb", ".rs", ".swift"))
GAUNTLET_SPEC_PATHS = ("scripts/gauntlet.json", "gauntlet.json")
GAUNTLET_MAX_SHRUNK = 8
UINT64_MAX = (1 << 64) - 1
UINT64_RE = re.compile(r"^(0|[1-9][0-9]{0,19})$")
HEX16_RE = re.compile(r"^[0-9a-f]{16}$")
GAUNTLET_CHECK_RE = re.compile(r"(?<![a-z0-9])(?:gauntlet|multiverse|time[_-]?machine)(?![a-z0-9])")
LAYOUT_CHECK_RE = re.compile(r"(?<![a-z0-9])(?:layout[_.-]?laws?|layout[_.-]?report)(?![a-z0-9])")
GAUNTLET_ARTIFACT_NAMES = ("gauntlet-report.json", "gauntlet-report-v1.json", "gauntlet.json")
LAYOUT_ARTIFACT_NAMES = ("layout-report.json", "layout-report-v1.json", "layout-laws-report.json")
SIM_FIRST_SWIFT_MARKERS = ("TimeMachineKit", "LayoutLawsKit")
SIM_FIRST_JS_MARKERS = ("@flip-the-stack/time-machine", "@flip-the-stack/layout-laws")


def git(repo: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def toplevel(path: Path) -> Path | None:
    top = git(path, "rev-parse", "--show-toplevel")
    return Path(top) if top else None


def tracked(repo: Path, *rels: str) -> set[str]:
    return set(git(repo, "ls-files", "--", *rels).splitlines()) if rels else set()


def _read(p: Path, limit: int = 200_000) -> str:
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _is_launchd_plist(p: Path) -> bool:
    text = _read(p, 8192)
    return "<key>ProgramArguments</key>" in text or "<key>KeepAlive</key>" in text


def _launchd_plists(repo: Path) -> list[Path]:
    out: list[Path] = []
    for d in [repo] + [repo / name for name in LAUNCHD_DIRS if (repo / name).is_dir()]:
        for p in sorted(d.glob("*.plist")):
            if p.is_file() and _is_launchd_plist(p):
                out.append(p)
    return out


def _exec_bins(repo: Path) -> list[Path]:
    bin_dir = repo / "bin"
    if not bin_dir.is_dir():
        return []
    return [p for p in sorted(bin_dir.iterdir()) if p.is_file() and not p.name.startswith(".") and os.access(p, os.X_OK)]


def _is_mcp_bin(val: str) -> bool:
    base = Path(val).name.lower()
    stem = Path(base).stem
    return base.endswith("-mcp") or stem.endswith("-mcp") or base.startswith("mcp-bin.") or base == "mcp-bin"


def _has_cli_pkg_bin(bin_field: object) -> bool:
    if isinstance(bin_field, str):
        return bool(bin_field.strip()) and not _is_mcp_bin(bin_field)
    if isinstance(bin_field, dict):
        return any(
            isinstance(k, str) and k.strip()
            and not _is_mcp_bin(k)
            and not (isinstance(v, str) and _is_mcp_bin(v))
            for k, v in bin_field.items()
        )
    return False


def _has_cli_pyproject_scripts(text: str) -> bool:
    in_scripts = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            in_scripts = bool(re.match(r"^\[(project\.scripts|tool\.poetry\.scripts)\]$", line))
            continue
        if in_scripts and "=" in line:
            name = line.split("=", 1)[0].strip().strip("\"'")
            if name and not _is_mcp_bin(name):
                return True
    return False


def _has_cli_cargo_bin(repo: Path, cargo: str) -> bool:
    if not cargo:
        return False
    if "[[bin]]" in cargo:
        bin_names = []
        for block in cargo.split("[[bin]]")[1:]:
            head = block.split("\n[", 1)[0]
            m = re.search(r"(?m)^\s*name\s*=\s*['\"]([^'\"]+)['\"]", head)
            if m:
                bin_names.append(m.group(1))
        if bin_names:
            return any(not _is_mcp_bin(n) for n in bin_names)
    if (repo / "src" / "main.rs").is_file():
        m = re.search(r"(?ms)^\[package\].*?^\s*name\s*=\s*['\"]([^'\"]+)['\"]", cargo)
        return not _is_mcp_bin(m.group(1)) if m else True
    return "[[bin]]" in cargo


def _swift_executables(repo: Path) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    candidates = [repo / "Package.swift"] + [p for p in sorted(repo.glob("*/Package.swift"))
                                             if not p.parent.name.startswith(".") and p.parent.name != "node_modules"]
    for p in candidates:
        if not p.is_file():
            continue
        text = _read(p)
        if ".executable(" in text or "executableTarget(" in text:
            found.append((p, text))
    return found


def find_cli_spec(repo: Path) -> Path | None:
    for rel in CLI_SPEC_PATHS:
        p = repo / rel
        if p.is_file():
            return p
    return None


def _is_str_list(val: object) -> bool:
    return isinstance(val, list) and all(isinstance(x, str) for x in val)


def _is_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_num(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _is_nonempty_str(val: object) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_uint64_str(val: object) -> bool:
    return isinstance(val, str) and bool(UINT64_RE.fullmatch(val)) and int(val) <= UINT64_MAX


def _is_uint64_any(val: object) -> bool:
    return _is_uint64_str(val) or (_is_int(val) and 0 <= val <= UINT64_MAX)


def _validate_rect(obj: object, label: str) -> list[str]:
    if not isinstance(obj, dict):
        return [f"{label} must be an object"]
    out: list[str] = []
    for k in ("x", "y", "width", "height"):
        if not _is_num(obj.get(k)):
            out.append(f"{label}.{k} must be a finite number")
        elif k in ("width", "height") and obj[k] < 0:
            out.append(f"{label}.{k} must be >= 0")
    return out


def _validate_viewport(obj: object, label: str) -> list[str]:
    if not isinstance(obj, dict):
        return [f"{label} must be an object"]
    out: list[str] = []
    for k in ("width", "height", "scale", "fontScale"):
        if not _is_num(obj.get(k)) or obj[k] <= 0:
            out.append(f"{label}.{k} must be a finite number > 0")
    return out


def _validate_layout_violation(obj: object, label: str) -> list[str]:
    if not isinstance(obj, dict):
        return [f"{label} must be an object"]
    out: list[str] = []
    if not _is_nonempty_str(obj.get("law")):
        out.append(f"{label}.law must be a non-empty string")
    node_ids = obj.get("nodeIds")
    if not isinstance(node_ids, list) or not node_ids or not all(_is_nonempty_str(n) for n in node_ids):
        out.append(f"{label}.nodeIds must be a non-empty list of non-empty strings")
    if not isinstance(obj.get("detail"), str):
        out.append(f"{label}.detail must be a string")
    out.extend(_validate_rect(obj.get("rect"), f"{label}.rect"))
    return out


def validate_trace_v1(obj: object, label: str = "trace-v1") -> list[str]:
    if not isinstance(obj, dict):
        return [f"{label} must be a JSON object"]
    out: list[str] = []
    if not _is_int(obj.get("schemaVersion")) or obj.get("schemaVersion") != 1:
        out.append(f"{label}.schemaVersion must be 1")
    if not _is_uint64_str(obj.get("seed")):
        out.append(f"{label}.seed must be an unsigned 64-bit decimal string")
    if not isinstance(obj.get("config"), dict):
        out.append(f"{label}.config must be an object")
    if not isinstance(obj.get("initialState"), dict):
        out.append(f"{label}.initialState must be an object")
    if not isinstance(obj.get("events"), list):
        out.append(f"{label}.events must be a list")
    return out


def validate_gauntlet_report(report: object, *, require_pass: bool = True, max_shrunk: int = GAUNTLET_MAX_SHRUNK,
                             label: str = "gauntlet-report-v1") -> list[str]:
    if not isinstance(report, dict):
        return [f"{label} must be a JSON object"]
    out: list[str] = []
    if "schemaVersion" in report:
        if not _is_int(report["schemaVersion"]) or report["schemaVersion"] != 1:
            out.append(f"{label}.schemaVersion must be 1")
        if report.get("mode") != "gauntlet":
            out.append(f"{label}.mode must be 'gauntlet'")
    elif "mode" in report and report["mode"] != "gauntlet":
        out.append(f"{label}.mode must be 'gauntlet'")

    passed = report.get("passed")
    if not isinstance(passed, bool):
        out.append(f"{label}.passed must be a boolean")
    futures = report.get("futuresRun")
    if not _is_int(futures) or futures < 0:
        out.append(f"{label}.futuresRun must be a non-negative integer")
    elif require_pass and futures <= 0:
        out.append(f"{label}.futuresRun must be > 0")
    transitions = report.get("totalTransitions")
    if not _is_int(transitions) or transitions < 0:
        out.append(f"{label}.totalTransitions must be a non-negative integer")
    elif require_pass and transitions <= 0:
        out.append(f"{label}.totalTransitions must be > 0")
    duration = report.get("durationMs")
    if not _is_num(duration) or duration < 0:
        out.append(f"{label}.durationMs must be a finite number >= 0")
    laws = report.get("lawsChecked")
    if not isinstance(laws, list) or not laws or not all(_is_nonempty_str(l) for l in laws):
        out.append(f"{label}.lawsChecked must be a non-empty list of non-empty strings")

    proofs = report.get("regressionProofs")
    if not isinstance(proofs, list):
        out.append(f"{label}.regressionProofs must be a list")
    else:
        if require_pass and not proofs:
            out.append(f"{label}.regressionProofs must contain at least one planted fault proof")
        for i, proof in enumerate(proofs):
            pl = f"{label}.regressionProofs[{i}]"
            if not isinstance(proof, dict):
                out.append(f"{pl} must be an object")
                continue
            fault = proof.get("fault")
            if not _is_nonempty_str(fault):
                out.append(f"{pl}.fault must be a non-empty string")
                fault_name = f"#{i}"
            else:
                fault_name = fault
            caught = proof.get("caught")
            if not isinstance(caught, bool):
                out.append(f"{pl}.caught must be a boolean")
            elif not caught and (require_pass or passed is True):
                out.append(f"{label}: planted fault {fault_name!r} was not caught")
            orig = proof.get("originalEventCount")
            if not _is_int(orig) or orig < 0:
                out.append(f"{pl}.originalEventCount must be a non-negative integer")
            shrunk = proof.get("shrunkEventCount")
            if not _is_int(shrunk) or shrunk < 0:
                out.append(f"{pl}.shrunkEventCount must be a non-negative integer")
            elif shrunk > max_shrunk and (require_pass or passed is True):
                out.append(f"{label}: planted fault {fault_name!r} shrunkEventCount={shrunk} exceeds {max_shrunk}")
            trace = proof.get("minimalTrace")
            if trace is not None:
                if isinstance(trace, dict) and "schemaVersion" in trace:
                    out.extend(validate_trace_v1(trace, f"{pl}.minimalTrace"))
                elif not isinstance(trace, dict) or not isinstance(trace.get("events"), list):
                    out.append(f"{pl}.minimalTrace must be a trace object with events")

    ring_ok = report.get("ringBufferReplayPassed")
    if not isinstance(ring_ok, bool):
        out.append(f"{label}.ringBufferReplayPassed must be a boolean")
    elif not ring_ok and (require_pass or passed is True):
        out.append(f"{label}: ringBufferReplayPassed is false")

    rb_events = report.get("ringBufferEvents")
    if not _is_int(rb_events) or rb_events < 0:
        out.append(f"{label}.ringBufferEvents must be a non-negative integer")
    rb_ms = report.get("ringBufferReplayMs")
    if not _is_num(rb_ms) or rb_ms < 0:
        out.append(f"{label}.ringBufferReplayMs must be a finite number >= 0")
    digest = report.get("ringBufferDigestHex")
    if not isinstance(digest, str) or not HEX16_RE.fullmatch(digest):
        out.append(f"{label}.ringBufferDigestHex must be 16 lowercase hex chars")

    failure = report.get("failure")
    if failure is not None:
        if passed is True:
            out.append(f"{label}: passed is true with non-null failure")
        if not isinstance(failure, dict):
            out.append(f"{label}.failure must be an object or null")
        else:
            if not _is_int(failure.get("futureIndex")) or failure["futureIndex"] < 0:
                out.append(f"{label}.failure.futureIndex must be a non-negative integer")
            if not _is_uint64_any(failure.get("futureSeed")):
                out.append(f"{label}.failure.futureSeed must be an unsigned 64-bit integer or string")
            if not _is_int(failure.get("originalEventCount")) or failure["originalEventCount"] < 0:
                out.append(f"{label}.failure.originalEventCount must be a non-negative integer")
            if not _is_int(failure.get("shrunkEventCount")) or failure["shrunkEventCount"] < 0:
                out.append(f"{label}.failure.shrunkEventCount must be a non-negative integer")
            viol = failure.get("violation")
            if not isinstance(viol, dict) or not _is_nonempty_str(viol.get("law")) or not _is_int(viol.get("stepIndex")) \
                    or viol["stepIndex"] < 0 or not isinstance(viol.get("detail"), str):
                out.append(f"{label}.failure.violation must have law, stepIndex >= 0, and detail")
            mtrace = failure.get("minimalTrace")
            if mtrace is None:
                out.append(f"{label}.failure.minimalTrace is required when failure is present")
            elif isinstance(mtrace, dict) and "schemaVersion" in mtrace:
                out.extend(validate_trace_v1(mtrace, f"{label}.failure.minimalTrace"))
            elif not isinstance(mtrace, dict) or not isinstance(mtrace.get("events"), list):
                out.append(f"{label}.failure.minimalTrace must be a trace object with events")

    if require_pass and passed is False:
        detail = ""
        if isinstance(failure, dict) and isinstance(failure.get("violation"), dict):
            v = failure["violation"]
            detail = f" ({v.get('law', '?')} at step {v.get('stepIndex', '?')}: {v.get('detail', '')})"
        out.append(f"{label}: gauntlet failed{detail}")
    return out


def validate_layout_report(report: object, *, require_pass: bool = True,
                           label: str = "layout-report-v1") -> list[str]:
    if not isinstance(report, dict):
        return [f"{label} must be a JSON object"]
    out: list[str] = []
    if not _is_int(report.get("schemaVersion")) or report.get("schemaVersion") != 1:
        out.append(f"{label}.schemaVersion must be 1")
    mode = report.get("mode")
    if mode not in ("check", "self-test"):
        out.append(f"{label}.mode must be 'check' or 'self-test'")

    passed = report.get("passed")
    if not isinstance(passed, bool):
        out.append(f"{label}.passed must be a boolean")
    out.extend(_validate_viewport(report.get("viewport"), f"{label}.viewport"))
    nodes = report.get("nodesChecked")
    if not _is_int(nodes) or nodes < 0:
        out.append(f"{label}.nodesChecked must be a non-negative integer")
    elif require_pass and nodes <= 0:
        out.append(f"{label}.nodesChecked must be > 0")
    laws = report.get("lawsChecked")
    if not isinstance(laws, list) or not laws or not all(_is_nonempty_str(l) for l in laws):
        out.append(f"{label}.lawsChecked must be a non-empty list of non-empty strings")
    violations = report.get("violations")
    if not isinstance(violations, list):
        out.append(f"{label}.violations must be a list")
    else:
        for i, v in enumerate(violations):
            out.extend(_validate_layout_violation(v, f"{label}.violations[{i}]"))
        if passed is True and violations:
            out.append(f"{label}: passed is true with {len(violations)} violation(s)")
        elif require_pass and violations:
            v_laws = sorted({v["law"] for v in violations if isinstance(v, dict) and isinstance(v.get("law"), str)})
            out.append(f"{label}: {len(violations)} layout violation(s) ({', '.join(v_laws) or 'unknown'})")
    duration = report.get("durationMs")
    if not _is_num(duration) or duration < 0:
        out.append(f"{label}.durationMs must be a finite number >= 0")

    if mode == "self-test" and "plantedFaults" not in report:
        if require_pass or passed is True:
            out.append(f"{label}.plantedFaults is required for self-test mode")
    if "plantedFaults" in report:
        pf = report["plantedFaults"]
        if not isinstance(pf, list):
            out.append(f"{label}.plantedFaults must be a list")
        else:
            if mode == "self-test" and not pf and (require_pass or passed is True):
                out.append(f"{label}.plantedFaults must be non-empty for self-test mode")
            for i, item in enumerate(pf):
                pl = f"{label}.plantedFaults[{i}]"
                if not isinstance(item, dict):
                    out.append(f"{pl} must be an object")
                    continue
                if not _is_nonempty_str(item.get("fault")):
                    out.append(f"{pl}.fault must be a non-empty string")
                if not _is_nonempty_str(item.get("expectedLaw")):
                    out.append(f"{pl}.expectedLaw must be a non-empty string")
                caught = item.get("caught")
                if not isinstance(caught, bool):
                    out.append(f"{pl}.caught must be a boolean")
                elif not caught and (require_pass or passed is True):
                    out.append(f"{label}: planted layout fault {item.get('fault', i)!r} was not caught")
                claws = item.get("caughtLaws")
                if not isinstance(claws, list) or not all(_is_nonempty_str(c) for c in claws):
                    out.append(f"{pl}.caughtLaws must be a list of non-empty strings")
                vcount = item.get("violationCount")
                if not _is_int(vcount) or vcount < 0:
                    out.append(f"{pl}.violationCount must be a non-negative integer")
                pviols = item.get("violations")
                if not isinstance(pviols, list):
                    out.append(f"{pl}.violations must be a list")
                else:
                    for j, pv in enumerate(pviols):
                        out.extend(_validate_layout_violation(pv, f"{pl}.violations[{j}]"))

    if require_pass and passed is False and not (isinstance(violations, list) and violations):
        out.append(f"{label}: layout check failed")
    return out


def find_gauntlet_spec(repo: Path) -> Path | None:
    for rel in GAUNTLET_SPEC_PATHS:
        p = repo / rel
        if p.is_file():
            return p
    return None


def gauntlet_spec_problems(spec_path: Path, repo: Path) -> list[str]:
    rel = str(spec_path.relative_to(repo))
    try:
        spec = json.loads(_read(spec_path))
    except ValueError as e:
        return [f"{rel}: invalid JSON ({e})"]
    if not isinstance(spec, dict):
        return [f"{rel}: spec must be a JSON object"]
    out: list[str] = []
    cmd = spec.get("command")
    if isinstance(cmd, str):
        cmd_ok = bool(cmd.strip())
    elif isinstance(cmd, list):
        cmd_ok = bool(cmd) and all(isinstance(c, str) and c for c in cmd)
    else:
        cmd_ok = False
    if not cmd_ok:
        out.append(f'{rel}: "command" must be a non-empty list of strings or a string')
    for key in ("futures", "nightlyFutures", "timeout"):
        if key in spec and (not _is_int(spec[key]) or spec[key] <= 0):
            out.append(f'{rel}: "{key}" must be a positive integer')
    for key in ("seedFlag", "futuresFlag", "outFlag"):
        if key in spec and not _is_nonempty_str(spec[key]):
            out.append(f'{rel}: "{key}" must be a non-empty string')
    lcmd = spec.get("layoutCommand")
    if lcmd is not None:
        if isinstance(lcmd, str):
            lcmd_ok = bool(lcmd.strip())
        elif isinstance(lcmd, list):
            lcmd_ok = bool(lcmd) and all(isinstance(c, str) and c for c in lcmd)
        else:
            lcmd_ok = False
        if not lcmd_ok:
            out.append(f'{rel}: "layoutCommand" must be a non-empty list of strings or a string')
    if "enabled" in spec and not isinstance(spec["enabled"], bool):
        out.append(f'{rel}: "enabled" must be a boolean')
    return out


def detect_sim_first(repo: Path, cfg: dict[str, str] | None = None) -> list[str]:
    found: list[str] = []
    g_cmd = gauntlet_cmd(repo, cfg)
    if g_cmd:
        found.append("git config agent.gauntletCmd")
    g_spec = find_gauntlet_spec(repo)
    if g_spec is not None:
        found.append(str(g_spec.relative_to(repo)))

    swift_pkgs = [repo / "Package.swift"]
    for base in (repo, repo / "Packages"):
        if base.is_dir():
            swift_pkgs += [p for p in sorted(base.glob("*/Package.swift"))
                           if not p.parent.name.startswith(".") and p.parent.name != "node_modules"]
    seen_pkgs: set[Path] = set()
    for p in swift_pkgs:
        if p in seen_pkgs or not p.is_file():
            continue
        seen_pkgs.add(p)
        text = _read(p)
        for marker in SIM_FIRST_SWIFT_MARKERS:
            if marker in text:
                found.append(f"{p.relative_to(repo)} {marker}")

    for d in _scan_roots(repo):
        pj = d / "package.json"
        if not pj.is_file():
            continue
        try:
            data = json.loads(_read(pj))
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        names = set()
        if isinstance(data.get("name"), str):
            names.add(data["name"])
        for key in ("dependencies", "devDependencies", "peerDependencies"):
            if isinstance(data.get(key), dict):
                names |= set(data[key].keys())
        for marker in SIM_FIRST_JS_MARKERS:
            if marker in names:
                found.append(f"{pj.relative_to(repo)} {marker}")

    for rel in ("schema/gauntlet-report-v1.schema.json", "schema/layout-report-v1.schema.json"):
        if (repo / rel).is_file():
            found.append(rel)
    return found


def cli_spec_problems(spec_path: Path, repo: Path) -> list[str]:
    rel = str(spec_path.relative_to(repo))
    try:
        spec = json.loads(_read(spec_path))
    except ValueError as e:
        return [f"{rel}: invalid JSON ({e})"]
    if not isinstance(spec, dict):
        return [f"{rel}: spec must be a JSON object"]
    out: list[str] = []
    cmd = spec.get("command")
    if isinstance(cmd, str):
        cmd_ok = bool(cmd.strip())
    elif isinstance(cmd, list):
        cmd_ok = bool(cmd) and all(isinstance(c, str) and c for c in cmd)
    else:
        cmd_ok = False
    if not cmd_ok:
        out.append(f'{rel}: "command" must be a non-empty list of strings or a string')
    reads = spec.get("reads")
    if not isinstance(reads, list) or not reads:
        out.append(f'{rel}: "reads" needs at least one entry')
    else:
        for i, e in enumerate(reads):
            if not isinstance(e, dict) or not _is_str_list(e.get("cmd")) or not e.get("cmd"):
                out.append(f'{rel}: reads[{i}] needs a non-empty "cmd" list of strings')
            elif "args" in e and not _is_str_list(e["args"]):
                out.append(f'{rel}: reads[{i}].args must be a list of strings')
    writes = spec.get("writes", [])
    if not isinstance(writes, list):
        out.append(f'{rel}: "writes" must be a list')
    else:
        for i, e in enumerate(writes):
            if not isinstance(e, dict) or not _is_str_list(e.get("cmd")) or not e.get("cmd"):
                out.append(f'{rel}: writes[{i}] needs a non-empty "cmd" list of strings')
            elif "args" in e and not _is_str_list(e["args"]):
                out.append(f'{rel}: writes[{i}].args must be a list of strings')
    setup = spec.get("setup", [])
    if not isinstance(setup, list) or not all(_is_str_list(s) for s in setup):
        out.append(f'{rel}: "setup" must be a list of string lists')
    env = spec.get("env")
    if env is not None and not isinstance(env, dict):
        out.append(f'{rel}: "env" must be an object')
    elif spec.get("allow_writes"):
        uses_tmp = any("{tmp}" in str(v) for v in (env or {}).values())
        sandbox = spec.get("sandbox")
        if not uses_tmp and not (isinstance(sandbox, str) and sandbox.strip()):
            out.append(f'{rel}: "allow_writes" is true without "{{tmp}}" in env or a non-empty "sandbox"')
    return out


def _scan_roots(repo: Path) -> list[Path]:
    roots = [repo] + [repo / d for d in ("web", "frontend", "backend", "client", "server", "site")
                      if (repo / d).is_dir()]
    roots += [d for base in ("services", "apps", "packages") for d in sorted((repo / base).glob("*")) if d.is_dir()]
    return roots


def runtime_markers(repo: Path) -> list[str]:
    found: list[str] = []

    def pkg(p: Path) -> None:
        try:
            d = json.loads(_read(p))
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        scripts = d.get("scripts") if isinstance(d.get("scripts"), dict) else {}
        hits = sorted(k for k in scripts if k in ("start", "dev", "serve", "preview"))
        if hits:
            found.append(f"{p.relative_to(repo)} scripts: {', '.join(hits)}")
        elif d.get("bin"):
            found.append(f"{p.relative_to(repo)} bin")

    def pyproject(p: Path) -> None:
        if re.search(r"^\[(project\.scripts|tool\.poetry\.scripts)\]", _read(p), re.M):
            found.append(f"{p.relative_to(repo)} [project.scripts]")

    for d in _scan_roots(repo):
        if (d / "package.json").is_file():
            pkg(d / "package.json")
        if (d / "pyproject.toml").is_file():
            pyproject(d / "pyproject.toml")
        for cfg in WEB_CONFIGS:
            if (d / cfg).is_file():
                found.append(str((d / cfg).relative_to(repo)))
    for name in ("manage.py", "app.py", "server.py", "main.py", "wsgi.py", "asgi.py", "Procfile", "Dockerfile",
                 "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", "config.ru",
                 "index.html"):
        if (repo / name).is_file():
            found.append(name)
    for swift_path, _ in _swift_executables(repo):
        found.append(f"{swift_path.relative_to(repo)} executable")
    xcode = sorted(repo.glob("*.xcodeproj")) + sorted(repo.glob("*/*.xcodeproj")) + sorted(repo.glob("*/*/*.xcodeproj"))
    if xcode:
        found.append(str(xcode[0].relative_to(repo)))
    elif any((repo / rel).is_file() for rel in ("project.yml",)) or sorted(repo.glob("ios/*/project.yml")):
        yp = repo / "project.yml" if (repo / "project.yml").is_file() else sorted(repo.glob("ios/*/project.yml"))[0]
        found.append(str(yp.relative_to(repo)))
    if (repo / "go.mod").is_file() and ((repo / "main.go").is_file() or any(repo.glob("cmd/*/main.go"))):
        found.append("go.mod main")
    cargo = _read(repo / "Cargo.toml")
    if cargo and ("[[bin]]" in cargo or (repo / "src" / "main.rs").is_file()):
        found.append("Cargo.toml bin")
    for build in ("pom.xml", "build.gradle", "build.gradle.kts"):
        text = _read(repo / build)
        if "spring-boot" in text or re.search(r"\bapplication\b", text):
            found.append(f"{build} application")
    for plist in _launchd_plists(repo):
        found.append(str(plist.relative_to(repo)))
    bins = _exec_bins(repo)
    if bins:
        found.append(f"bin/{bins[0].name}")
    cli_spec = find_cli_spec(repo)
    if cli_spec:
        found.append(str(cli_spec.relative_to(repo)))
    return found


def detect_shapes(repo: Path) -> list[str]:
    shapes: set[str] = set()
    for d in _scan_roots(repo):
        pj = d / "package.json"
        if pj.is_file():
            try:
                data = json.loads(_read(pj))
            except ValueError:
                data = None
            if isinstance(data, dict):
                scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
                deps = set()
                for key in ("dependencies", "devDependencies"):
                    if isinstance(data.get(key), dict):
                        deps |= set(data[key].keys())
                if _has_cli_pkg_bin(data.get("bin")):
                    shapes.add("cli")
                has_web_dep = bool(deps & WEB_DEPS)
                has_api_dep = bool(deps & API_DEPS)
                dir_name = d.name if d != repo else ""
                has_run_script = any(k in scripts for k in ("start", "dev", "serve", "preview"))
                if (has_web_dep and has_run_script) or (dir_name in ("web", "frontend", "site", "client") and has_run_script):
                    shapes.add("web")
                if (has_api_dep and has_run_script) or (dir_name in ("server", "backend") and has_run_script):
                    shapes.add("api")
                elif has_run_script and not has_web_dep and dir_name not in ("web", "frontend", "site", "client"):
                    if any(k in scripts for k in ("start", "serve")):
                        shapes.add("api")
                    else:
                        shapes.add("web")
        py = d / "pyproject.toml"
        if py.is_file() and _has_cli_pyproject_scripts(_read(py)):
            shapes.add("cli")
        if any((d / cfg).is_file() for cfg in WEB_CONFIGS):
            shapes.add("web")
        if (d / "index.html").is_file() and (d == repo or d.name in ("web", "frontend", "client") or pj.is_file()):
            shapes.add("web")

    if any((repo / name).is_file() for name in ("manage.py", "app.py", "server.py", "wsgi.py", "asgi.py",
                                                "config.ru", "Dockerfile", "docker-compose.yml",
                                                "docker-compose.yaml", "compose.yml", "compose.yaml")):
        shapes.add("api")
    api_dir = repo / "api"
    if api_dir.is_dir() and any(p.is_file() and p.suffix in CODE_EXTS for p in api_dir.iterdir()):
        shapes.add("api")
    if any((repo / name).is_file() for name in ("openapi.json", "openapi.yaml")) or any(
            repo.glob("contracts/*/openapi.*")):
        shapes.add("api")
    for build in ("pom.xml", "build.gradle", "build.gradle.kts"):
        text = _read(repo / build)
        if "spring-boot" in text or re.search(r"\bapplication\b", text):
            shapes.add("api")

    if (repo / "main.py").is_file() or any(not _is_mcp_bin(p.name) for p in _exec_bins(repo)) or find_cli_spec(repo):
        shapes.add("cli")
    if (repo / "go.mod").is_file() and ((repo / "main.go").is_file() or any(
            not _is_mcp_bin(p.parent.name) for p in repo.glob("cmd/*/main.go"))):
        shapes.add("cli")
    cargo = _read(repo / "Cargo.toml")
    if _has_cli_cargo_bin(repo, cargo):
        shapes.add("cli")

    if (sorted(repo.glob("*.xcodeproj")) or sorted(repo.glob("*/*.xcodeproj"))
            or sorted(repo.glob("*/*/*.xcodeproj")) or (repo / "project.yml").is_file()
            or sorted(repo.glob("ios/*/project.yml"))):
        shapes.add("native")
    for swift_path, text in _swift_executables(repo):
        is_apple_app = (".macOS(" in text or ".iOS(" in text or "SwiftUI" in text or "AppKit" in text
                        or "UIKit" in text or (swift_path.parent / "Info.plist").is_file()
                        or swift_path.parent.name == "App")
        shapes.add("native" if is_apple_app else "cli")

    if (repo / "Procfile").is_file() or _launchd_plists(repo):
        shapes.add("daemon")

    return [s for s in SHAPE_ORDER if s in shapes]


def find_skills(repo: Path) -> list[Path]:
    return sorted(p for p in (repo / ".claude" / "skills").glob("verify-*/SKILL.md") if p.is_file())


def frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"---\n(.*?)\n---\n", text.replace("\r\n", "\n"), re.S)
    if not m:
        return {}
    out: dict[str, str] = {}
    key = None
    for line in m.group(1).splitlines():
        if line.startswith((" ", "\t")):
            if key is not None and line.strip():
                out[key] = (out[key] + " " + line.strip()).strip()
            continue
        k, sep, v = line.partition(":")
        if not sep:
            key = None
            continue
        key, v = k.strip(), v.strip()
        if re.fullmatch(r"[>|][+-]?", v):
            v = ""
        elif len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[key] = v
    return out


CONFIG_KEYS = r"^((agent|claude)\.(verify|verifycmd|gauntletcmd|branchprefix)|remote\.origin\.url|user\.email)$"


def repo_config(repo: Path) -> dict[str, str]:
    out = {}
    for line in git(repo, "config", "--get-regexp", CONFIG_KEYS).splitlines():
        k, _, v = line.partition(" ")
        out[k.lower()] = v
    return out


def verify_cmd(repo: Path, cfg: dict[str, str] | None = None) -> str:
    cfg = repo_config(repo) if cfg is None else cfg
    return agent_config.pick(cfg, "verifyCmd") or DEFAULT_CMD


def gauntlet_cmd(repo: Path, cfg: dict[str, str] | None = None) -> str | None:
    cfg = repo_config(repo) if cfg is None else cfg
    val = agent_config.pick(cfg, "gauntletCmd")
    return val.strip() if isinstance(val, str) and val.strip() else None


def _verify_source(repo: Path, script: Path, helpers: list[str]) -> str:
    parts = [_read(script)]
    for rel in helpers:
        p = repo / rel
        if p.suffix in CODE_SUFFIXES and p.is_file():
            parts.append(_read(p))
    return "\n".join(parts).lower()


PLAYTEST_INVOKED = re.compile(
    r"playtest\.py\b|\b(?:import\s+playtest|from\s+playtest\s+import)\b|"
    r"(?<![\w.-])playtest\.(?!json\b)[a-z_]\w*|\bplaytest\s+--|"
    r"(?:^|[/\s\"'])scripts/playtest(?![.\w-])"
)


def _cli_spec_invoked(src: str, cli_spec: Path) -> bool:
    return "check_cli" in src or cli_spec.name.lower() in src


def _playtest_invoked(src: str) -> bool:
    return bool(PLAYTEST_INVOKED.search(src))


def shape_warnings(repo: Path, shapes: list[str], script: Path, helpers: list[str],
                   cli_spec: Path | None, cli_spec_committed: bool = False,
                   src: str | None = None) -> list[str]:
    if not shapes:
        return []
    src = _verify_source(repo, script, helpers) if src is None else src
    rel_script = str(script.relative_to(repo))
    playtest_has_browser = False
    if (repo / playtest.CONFIG).is_file():
        try:
            pt_data = json.loads(_read(repo / playtest.CONFIG))
            playtest_has_browser = isinstance(pt_data, dict) and bool(pt_data.get("browser"))
        except ValueError:
            pass

    out: list[str] = []
    if "cli" in shapes:
        if cli_spec is not None:
            if not cli_spec_committed and not _cli_spec_invoked(src, cli_spec):
                rel_spec = str(cli_spec.relative_to(repo))
                out.append(f"cli shape has {rel_spec} but {rel_script} never runs check_cli.py")
        else:
            out.append(f"cli shape has no {CLI_SPEC_PATHS[0]} (add one so check_cli.py checks --help, --json, and --dry-run)")
    if "native" in shapes:
        if not re.search(r"\b(?:swift\s+test|core|unit|package|headless|socket|ping|pytest)\b", src):
            out.append(f"native shape has no fast headless core/package check in {rel_script} separate from UI checks")
    if "web" in shapes:
        if not playtest_has_browser and not re.search(
                r"\b(?:chrome|chromium|playwright|puppeteer|cdp|headless|browser|playtest|aria|screenshot|webdriver|safari|webkit)\b",
                src):
            out.append(f"web shape has no browser/ARIA driver check in {rel_script} or scripts/playtest.json")
    if "daemon" in shapes:
        if not re.search(r"\b(?:health|ping|socket|ctl|check_cli|127\.0\.0\.1|localhost|launchd|plist|cron|job)\b", src):
            out.append(f"daemon shape has no local health/state control check in {rel_script}")
    if "api" in shapes:
        if not re.search(r"\b(?:http|https|127\.0\.0\.1|localhost|curl|fetch|urllib|route|openapi|endpoint|port)\b", src):
            out.append(f"api shape has no local HTTP/route check in {rel_script}")
    return out


def static_check(repo: Path, cfg: dict[str, str] | None = None, strict_shapes: bool = False) -> dict:
    problems: list[str] = []
    warnings: list[str] = []
    cfg = repo_config(repo) if cfg is None else cfg
    skills = find_skills(repo)
    cmd = verify_cmd(repo, cfg)
    g_cmd = gauntlet_cmd(repo, cfg)
    g_spec = find_gauntlet_spec(repo)
    sim_first = detect_sim_first(repo, cfg)
    shapes = detect_shapes(repo)
    cli_spec = find_cli_spec(repo)
    result = {"repo": str(repo), "skill": None, "verify_cmd": cmd, "gauntlet_cmd": g_cmd,
              "shapes": shapes, "sim_first": sim_first, "problems": problems, "warnings": warnings}
    if cli_spec is not None:
        problems.extend(cli_spec_problems(cli_spec, repo))
    if g_spec is not None:
        problems.extend(gauntlet_spec_problems(g_spec, repo))
    if not skills:
        problems.append("no .claude/skills/verify-<app>/SKILL.md")
        return result
    if len(skills) > 1:
        problems.append(f"{len(skills)} verify skills ({', '.join(s.parent.name for s in skills)}): keep one")
    skill = skills[0]
    rel_skill = str(skill.relative_to(repo))
    result["skill"] = skill.parent.name
    text = _read(skill)
    fm = frontmatter(text)
    if fm.get("name") != skill.parent.name:
        problems.append(f"{rel_skill}: frontmatter name is {fm.get('name')!r}, the folder is {skill.parent.name!r}")
    if len(fm.get("description", "")) < 40:
        problems.append(f"{rel_skill}: description is missing or too short to say when to use it")
    for s in SECTIONS:
        if not re.search(rf"^{re.escape(s)}", text, re.M):
            problems.append(f"{rel_skill}: no '{s}' section")
    if "What a PASS means" not in text:
        problems.append(f"{rel_skill}: no 'What a PASS means' sentence in the Rule section")
    if "does not check" not in text:
        problems.append(f"{rel_skill}: no 'does not check' list")
    try:
        argv = shlex.split(cmd)
    except ValueError:
        argv = []
    script = os.path.normpath(argv[0]) if argv else ""
    if script and (os.path.isabs(script) or script == ".." or script.startswith(".." + os.sep)):
        known = tracked(repo, rel_skill)
        if rel_skill not in known:
            problems.append(f"{rel_skill} is not committed")
        problems.append(f"verify command {cmd!r} must start with a file inside the repo, such as scripts/verify")
        return result
    rel_spec = str(cli_spec.relative_to(repo)) if cli_spec is not None else None
    rel_g_spec = str(g_spec.relative_to(repo)) if g_spec is not None else None
    folder = os.path.dirname(script)
    known = tracked(repo, rel_skill, *([folder or script] if script else []),
                    *([rel_spec] if rel_spec else []), *([rel_g_spec] if rel_g_spec else []))
    if rel_skill not in known:
        problems.append(f"{rel_skill} is not committed")
    if not argv:
        problems.append(f"verify command {cmd!r} cannot be read")
        return result
    if script not in text and argv[0] not in text:
        problems.append(f"{rel_skill} never names the verify command's file {argv[0]}")
    path = repo / script
    if not path.is_file():
        problems.append(f"verify command file {argv[0]} does not exist")
        return result
    if not os.access(path, os.X_OK):
        problems.append(f"{argv[0]} is not executable (chmod +x {argv[0]})")
    if script not in known:
        problems.append(f"{argv[0]} is not committed")
    helpers = sorted(k for k in known if folder and k.startswith(folder + "/") and k != script)
    if not has_coverage_source(repo, path, helpers):
        problems.append(f"no coverage check: neither {script} nor the tracked files next to it name 'coverage'")
    src = _verify_source(repo, path, helpers)
    if (repo / playtest.CONFIG).is_file():
        try:
            playtest.load_config(repo)
        except playtest.ConfigError as e:
            problems.append(str(e))
        if not _playtest_invoked(src):
            problems.append(f"{playtest.CONFIG} exists but {script} does not run playtest.py")
    cli_spec_committed = bool(rel_spec and rel_spec in known)
    if cli_spec is not None and cli_spec_committed and not _cli_spec_invoked(src, cli_spec):
        problems.append(f"committed CLI spec {rel_spec} is never invoked by {script} (run check_cli.py)")
    warnings.extend(shape_warnings(repo, shapes, path, helpers, cli_spec,
                                   cli_spec_committed=cli_spec_committed, src=src))
    if sim_first:
        g_spec_data = None
        if g_spec is not None:
            try:
                parsed = json.loads(_read(g_spec))
                if isinstance(parsed, dict):
                    g_spec_data = parsed
            except ValueError:
                pass
        g_spec_disabled = isinstance(g_spec_data, dict) and g_spec_data.get("enabled") is False
        gauntlet_markers = [
            m for m in sim_first
            if (m == "git config agent.gauntletCmd"
                or (m.endswith("gauntlet.json") and not g_spec_disabled)
                or "TimeMachineKit" in m or "@flip-the-stack/time-machine" in m or "gauntlet-report-v1" in m)
        ]
        wants_layout = (
            any("LayoutLawsKit" in m or "@flip-the-stack/layout-laws" in m or "layout-report-v1" in m for m in sim_first)
            or (isinstance(g_spec_data, dict) and not g_spec_disabled and g_spec_data.get("layoutCommand") is not None)
        )
        if gauntlet_markers and not re.search(r"\b(?:gauntlet|multiverse|time[_-]?machine)\b", src):
            warnings.append(f"sim-first repo declares gauntlet ({gauntlet_markers[0]}) but {script} never runs a gauntlet check")
        if wants_layout and not re.search(r"\b(?:layout[_-]?laws?|layout[_-]?report)\b", src):
            warnings.append(f"sim-first repo declares layout-laws but {script} never runs a layout-laws check")
    if strict_shapes:
        problems.extend(warnings)
    return result


CODE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".swift", ".go", ".rb", "")
COVERAGE_WORD = re.compile(r"(?<![\w.-])coverage(?![\w-])")


def has_coverage_source(repo: Path, script: Path, helpers: list[str]) -> bool:
    if COVERAGE_WORD.search(_read(script)):
        return True
    for rel in helpers:
        p = repo / rel
        if p.suffix in CODE_SUFFIXES and p.is_file() and COVERAGE_WORD.search(_read(p)):
            return True
    return False


def check_name(line: dict) -> str:
    v = line.get("name", line.get("check"))
    return v if isinstance(v, str) else ""


def check_failed(line: dict) -> bool | None:
    if isinstance(line.get("status"), str):
        return line["status"].lower() not in PASS_STATUSES | SKIP_STATUSES
    if isinstance(line.get("ok"), bool):
        return not line["ok"]
    return None


def check_skipped(line: dict) -> bool:
    if isinstance(line.get("status"), str):
        return line["status"].lower() in SKIP_STATUSES
    return line.get("skipped") is True


def is_coverage_check(line: dict) -> bool:
    name = check_name(line)
    return name == "coverage" or bool(re.match(r"coverage[.:]", name))


def coverage_zero_key(line: dict) -> str | None:
    containers = [line]
    if isinstance(line.get("detail"), dict):
        containers.append(line["detail"])
    for box in containers:
        for key in COVERAGE_COUNT_KEYS:
            if key not in box:
                continue
            val = box[key]
            if (isinstance(val, int) and not isinstance(val, bool) and val <= 0) or (
                    isinstance(val, (list, dict)) and len(val) == 0):
                return key
    return None


SHAPE_CHECK_PATTERNS = {
    "web": re.compile(
        r"(?<![a-z0-9])(?:web|page|pages|browser|ui|dom|aria|chrome|chromium|playwright|puppeteer|"
        r"screenshot|playtest|site|render|desktop|mobile|layout|e2e|html)(?![a-z0-9])"),
    "api": re.compile(
        r"(?<![a-z0-9])(?:api|route|routes|http|https|endpoint|endpoints|health|rest|graphql|"
        r"webhook|server|openapi|proxy|ping|get|post|put|delete|patch)(?![a-z0-9])"),
    "cli": re.compile(
        r"(?<![a-z0-9])(?:cli|cmd|command|commands|bin|ctl|help|flags|action|subcommand)(?![a-z0-9])"),
    "native": re.compile(
        r"(?<![a-z0-9])(?:core|swift|xcode|native|app|macos|ios|package|packages|unit|build|"
        r"launch|socket|sim|simulator|service|gauntlet)(?![a-z0-9])"),
    "daemon": re.compile(
        r"(?<![a-z0-9])(?:daemon|worker|job|jobs|cron|health|ping|socket|ctl|launchd|plist|"
        r"service|scheduler|watcher|loop|agent|process|processes|stopped|backup|sync|poll)(?![a-z0-9])"),
}


def shape_output_warnings(shapes: list[str], checks: list[dict]) -> list[str]:
    if not shapes:
        return []
    non_cov_ran = [c for c in checks if not check_skipped(c) and not is_coverage_check(c)]
    if not non_cov_ran:
        return []
    ran = [c for c in non_cov_ran if check_name(c) != "tree"]
    labels = [f"{c.get('layer', '') if isinstance(c.get('layer'), str) else ''} {check_name(c)}".lower() for c in ran]
    ran_names = [check_name(c) for c in non_cov_ran if check_name(c)]
    shown = ", ".join(ran_names[:6]) + (f", +{len(ran_names) - 6} more" if len(ran_names) > 6 else "")
    out: list[str] = []
    for shape in shapes:
        pat = SHAPE_CHECK_PATTERNS.get(shape)
        if pat and not any(pat.search(label) for label in labels):
            out.append(f"{shape} shape has no emitted {shape} check in verify output (ran: {shown or 'none'})")
    return out


def _looks_like_gauntlet_payload(obj: object) -> bool:
    return isinstance(obj, dict) and (
        obj.get("mode") == "gauntlet"
        or any(k in obj for k in ("futuresRun", "regressionProofs", "ringBufferReplayPassed"))
    )


def _looks_like_layout_payload(obj: object) -> bool:
    return isinstance(obj, dict) and (
        "viewport" in obj and ("nodesChecked" in obj or "violations" in obj or "lawsChecked" in obj)
    )


def _extract_check_report(line: dict, kind: str, art: Path | None) -> tuple[object | None, str | None, str | None]:
    explicit_key = "gauntletReport" if kind == "gauntlet" else "layoutReport"
    if explicit_key in line and line[explicit_key] is not None:
        return line[explicit_key], None, None
    if "report" in line and line["report"] is not None:
        return line["report"], None, None
    detail = line.get("detail")
    if isinstance(detail, dict):
        if explicit_key in detail and detail[explicit_key] is not None:
            return detail[explicit_key], None, None
        if "report" in detail and detail["report"] is not None:
            return detail["report"], None, None
        if kind == "gauntlet" and _looks_like_gauntlet_payload(detail):
            return detail, None, None
        if kind == "layout" and _looks_like_layout_payload(detail):
            return detail, None, None
    rpath = line.get("reportPath")
    if not rpath and isinstance(detail, dict):
        rpath = detail.get("reportPath")
    if not rpath:
        cand = line.get("artifact") or (detail.get("artifact") if isinstance(detail, dict) else None)
        if isinstance(cand, str) and cand.strip().lower().endswith(".json"):
            rpath = cand
    if isinstance(rpath, str) and rpath.strip():
        p = Path(rpath)
        if not p.is_absolute() and art is not None:
            p = art / p
        if not p.is_file():
            return None, str(p), f"report file {rpath!r} does not exist"
        try:
            return json.loads(_read(p, 5_000_000)), str(p), None
        except ValueError as e:
            return None, str(p), f"report file {rpath!r} is invalid JSON ({e})"
    return None, None, None


def sim_first_output_problems(checks: list[dict], summary: dict, art: Path | None) -> list[str]:
    problems: list[str] = []
    seen_paths: set[Path] = set()
    gauntlet_failed = False
    layout_failed = False

    for c in checks:
        name = check_name(c)
        lname = name.lower()
        failed = bool(check_failed(c))
        skipped = check_skipped(c)
        req_pass = not failed and not skipped

        detail = c.get("detail") if isinstance(c.get("detail"), dict) else None
        kind: str | None = None
        if "gauntletReport" in c or c.get("reportKind") == "gauntlet" or GAUNTLET_CHECK_RE.search(lname) \
                or (detail is not None and ("gauntletReport" in detail or _looks_like_gauntlet_payload(detail)
                                            or _looks_like_gauntlet_payload(detail.get("report")))):
            kind = "gauntlet"
            gauntlet_failed = gauntlet_failed or failed
        elif "layoutReport" in c or c.get("reportKind") == "layout" or LAYOUT_CHECK_RE.search(lname) \
                or (detail is not None and ("layoutReport" in detail or _looks_like_layout_payload(detail)
                                            or _looks_like_layout_payload(detail.get("report")))):
            kind = "layout"
            layout_failed = layout_failed or failed
        elif isinstance(c.get("report"), dict):
            if _looks_like_gauntlet_payload(c["report"]):
                kind = "gauntlet"
                gauntlet_failed = gauntlet_failed or failed
            elif _looks_like_layout_payload(c["report"]):
                kind = "layout"
                layout_failed = layout_failed or failed
        if kind is None:
            continue

        payload, rpath, err = _extract_check_report(c, kind, art)
        if rpath:
            seen_paths.add(Path(rpath).resolve())
        if err:
            problems.append(f"check {name or kind}: {err}")
            continue
        if payload is not None:
            if kind == "gauntlet":
                problems.extend(validate_gauntlet_report(payload, require_pass=req_pass,
                                                         label=f"check {name} gauntlet-report-v1"))
            else:
                problems.extend(validate_layout_report(payload, require_pass=req_pass,
                                                       label=f"check {name} layout-report-v1"))

    if art is not None and art.is_dir():
        for fname in GAUNTLET_ARTIFACT_NAMES:
            p = art / fname
            if not p.is_file() or p.resolve() in seen_paths:
                continue
            seen_paths.add(p.resolve())
            try:
                payload = json.loads(_read(p, 5_000_000))
            except ValueError as e:
                problems.append(f"artifact {fname}: invalid JSON ({e})")
                continue
            problems.extend(validate_gauntlet_report(
                payload, require_pass=bool(summary.get("pass")) and not gauntlet_failed,
                label=f"artifact {fname} gauntlet-report-v1",
            ))
        for fname in LAYOUT_ARTIFACT_NAMES:
            p = art / fname
            if not p.is_file() or p.resolve() in seen_paths:
                continue
            seen_paths.add(p.resolve())
            try:
                payload = json.loads(_read(p, 5_000_000))
            except ValueError as e:
                problems.append(f"artifact {fname}: invalid JSON ({e})")
                continue
            problems.extend(validate_layout_report(
                payload, require_pass=bool(summary.get("pass")) and not layout_failed,
                label=f"artifact {fname} layout-report-v1",
            ))
    return problems


def output_check(stdout: str, code: int, repo: Path, shapes: list[str] | None = None,
                 strict_shapes: bool = False, cli_spec_committed: bool = False) -> dict:
    problems: list[str] = []
    warnings: list[str] = []
    checks: list[dict] = []
    summary = None
    lines = [l for l in stdout.splitlines() if l.strip()]
    for i, raw in enumerate(lines, 1):
        try:
            obj = json.loads(raw)
        except (ValueError, RecursionError):
            problems.append(f"stdout line {i} is not JSON (stdout carries JSON lines only): {raw[:80]!r}")
            continue
        if not isinstance(obj, dict):
            problems.append(f"stdout line {i} is not a JSON object")
            continue
        if obj.get("event") == "check":
            if summary is not None:
                problems.append(f"stdout line {i}: a check line after the summary line")
            checks.append(obj)
        elif obj.get("event") == "summary":
            if summary is not None:
                problems.append(f"stdout line {i}: a second summary line")
            summary = obj
            if i != len(lines):
                problems.append(f"the summary is line {i} of {len(lines)}: it must be the last stdout line")
    result = {"exit": code, "checks": len(checks), "summary": summary.get("summary") if summary else None,
              "artifacts": summary.get("artifacts") if summary else None, "problems": problems, "warnings": warnings}
    if summary is None:
        problems.append('no {"event": "summary"} line on stdout')
        return result

    names = []
    for c in checks:
        n = check_name(c)
        if not n:
            problems.append(f"a check line has no name (key 'name' or 'check'): {json.dumps(c)[:80]}")
        else:
            names.append(n)
        if check_failed(c) is None:
            problems.append(f"check {n or '?'} says neither ok (true/false) nor status (pass/fail/skip)")
        elif isinstance(c.get("status"), str) and c["status"].lower() not in (
                PASS_STATUSES | FAIL_STATUSES | SKIP_STATUSES):
            problems.append(f"check {n or '?'} has status {c['status']!r}: use pass, fail or skip "
                            "(it counts as failed)")

    for key, kind in (("pass", bool), ("checks", int), ("failed", list), ("skipped", list), ("artifacts", str),
                      ("summary", str)):
        if not isinstance(summary.get(key), kind) or (kind is int and isinstance(summary.get(key), bool)):
            problems.append(f"summary key {key!r} is missing or not a {kind.__name__}")
    for key in ("failed", "skipped"):
        if isinstance(summary.get(key), list) and not all(isinstance(x, str) for x in summary[key]):
            problems.append(f"summary key {key!r} must be a list of check names (strings)")
    if problems:
        return result

    if summary["checks"] != len(checks):
        problems.append(f"summary says {summary['checks']} checks, stdout has {len(checks)} check lines")
    unknown = [f for f in summary["failed"] if f not in names]
    if unknown:
        problems.append(f"summary.failed names checks that have no check line: {unknown}")
    failed_lines = sorted({check_name(c) for c in checks if check_failed(c)})
    if sorted(set(summary["failed"])) != failed_lines:
        problems.append(f"summary.failed {sorted(set(summary['failed']))} does not match the failed check lines "
                        f"{failed_lines}")
    skipped_lines = sorted({check_name(c) for c in checks if check_skipped(c)})
    if sorted(set(summary["skipped"])) != skipped_lines:
        problems.append(f"summary.skipped {sorted(set(summary['skipped']))} does not match the skipped check "
                        f"lines {skipped_lines}")
    cov = [c for c in checks if is_coverage_check(c)]
    non_cov = [c for c in checks if not is_coverage_check(c)]
    no_surface_ran = not any(not check_skipped(c) for c in non_cov)

    if summary["pass"] and summary["failed"]:
        problems.append("summary says pass with failed checks")
    if summary["pass"] and all(check_skipped(c) for c in checks):
        problems.append("summary says pass but no check ran")
    elif summary["pass"] and cov and no_surface_ran:
        if not non_cov:
            problems.append("summary says pass with only coverage checks (vacuously true: no surface check ran)")
        else:
            problems.append("summary says pass but every non-coverage check was skipped "
                            "(vacuously true: no surface check ran)")
    if summary["pass"] != (code == 0):
        problems.append(f"exit code {code} does not match pass={summary['pass']} (0 means pass, 1 a failed check)")
    if not summary["pass"] and code not in (0, 1):
        problems.append(f"exit code {code} on a failed run: a failed check exits 1, bad usage 2")
    if not summary["pass"] and not failed_lines and not all(check_skipped(c) for c in checks) and not no_surface_ran:
        problems.append("summary says fail but no check line failed: a failed run names its failed check")
    if not summary["summary"].startswith("verify "):
        problems.append(f"the summary text starts {summary['summary'][:20]!r}, not 'verify '")
    words = set(re.findall(r"\b(PASS|FAIL)\b", summary["summary"]))
    if words != ({"PASS"} if summary["pass"] else {"FAIL"}):
        problems.append(f"the summary text says {'/'.join(sorted(words)) or 'neither PASS nor FAIL'}, "
                        f"pass is {str(summary['pass']).lower()}: the text must say PASS or FAIL as pass does")

    art = Path(summary["artifacts"])
    if not art.is_absolute():
        problems.append(f"artifacts {summary['artifacts']!r} is not an absolute path")
    elif not art.is_dir():
        problems.append(f"artifacts {art} is not a folder")
    else:
        real, root = art.resolve(), repo.resolve()
        if real == root or root in real.parents:
            problems.append(f"artifacts {art} is inside the repo: evidence goes outside it")
        elif real in root.parents or real in SHARED_FOLDERS:
            problems.append(f"artifacts {art} is a shared folder: give each run its own folder")

    if not cov:
        problems.append("no check named 'coverage': a new page, route, command or service must fail verify "
                        "until it has a check")
    elif all(check_skipped(c) for c in cov):
        problems.append("the coverage check was skipped")
    else:
        for c in cov:
            if not check_failed(c) and not check_skipped(c):
                zero_key = coverage_zero_key(c)
                if zero_key is not None:
                    problems.append(f"coverage check {check_name(c)!r} passed with {zero_key}=0 "
                                    "(vacuously true: discovery found nothing to check)")
    if shapes:
        shape_warns = shape_output_warnings(shapes, checks)
        if cli_spec_committed:
            problems.extend(w for w in shape_warns if w.startswith("cli shape "))
            warnings.extend(w for w in shape_warns if not w.startswith("cli shape "))
        else:
            warnings.extend(shape_warns)
        if strict_shapes:
            problems.extend(warnings)
    problems.extend(sim_first_output_problems(checks, summary, art if art.is_dir() else None))
    return result


def run_check(repo: Path, timeout: int, shapes: list[str] | None = None,
              strict_shapes: bool = False, cli_spec_committed: bool | None = None) -> dict:
    cmd = verify_cmd(repo)
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return {"exit": None, "problems": [f"verify command {cmd!r} cannot be read"]}
    t, started = time.monotonic(), time.time()
    try:
        r = subprocess.run(argv, cwd=repo, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"exit": None, "problems": [f"{cmd} did not finish in {timeout}s"]}
    except OSError as e:
        return {"exit": None, "problems": [f"{cmd} could not start: {e}"]}
    detected = detect_shapes(repo) if shapes is None else shapes
    if cli_spec_committed is None:
        cli_spec = find_cli_spec(repo)
        cli_spec_committed = bool(cli_spec and str(cli_spec.relative_to(repo)) in tracked(repo, str(cli_spec.relative_to(repo))))
    out = output_check(r.stdout, r.returncode, repo, shapes=detected,
                       strict_shapes=strict_shapes, cli_spec_committed=cli_spec_committed)
    out["seconds"] = round(time.monotonic() - t, 1)
    art = out.get("artifacts")
    if art and not out["problems"]:
        try:
            if os.stat(art).st_mtime < started - 1:
                out["problems"].append(f"artifacts {art} was not written during this run: give each run its own "
                                       "folder and put the evidence in it")
        except OSError:
            pass
    if out["problems"] and r.stderr.strip():
        out["stderr_tail"] = r.stderr.strip()[-600:]
    return out


OWNERS_FILE = Path.home() / ".claude" / "agent-queue" / "owners"


def my_owners(cfg: dict[str, str]) -> set[str]:
    owners = {agent_config.pick(cfg, "branchPrefix") or "", cfg.get("user.email", "").partition("@")[0]}
    try:
        owners |= {l.strip() for l in OWNERS_FILE.read_text().splitlines() if l.strip() and not l.startswith("#")}
    except OSError:
        pass
    return {o.lower() for o in owners if o}


def origin_owner(cfg: dict[str, str]) -> str:
    m = re.search(r"github\.com[:/]+([^/]+)/", cfg.get("remote.origin.url", ""))
    return m.group(1).lower() if m else ""


def is_mine(cfg: dict[str, str]) -> bool:
    owner, mine = origin_owner(cfg), my_owners(cfg)
    return not owner or not mine or owner in mine


def scan(base: Path, strict_shapes: bool = False) -> list[dict]:
    rows = []
    for d in sorted(base.iterdir()):
        if not (d / ".git").exists():
            continue
        cfg = repo_config(d)
        markers = runtime_markers(d)
        st = static_check(d, cfg, strict_shapes=strict_shapes)
        commits = git(d, "rev-list", "--count", "--since=30.days", "HEAD") or "0"
        opt_out = agent_config.pick(cfg, "verify") == "none"
        mine = is_mine(cfg)
        exempt = (not markers or opt_out or not mine) and not st["skill"]
        rows.append({"repo": d.name, "runtime": "yes" if markers else "no", "commits_30d": int(commits),
                     "opt_out": opt_out, "mine": mine, "skill": st["skill"] or "",
                     "contract": "n/a" if exempt else ("ok" if not st["problems"] else "fail"),
                     "problems": 0 if exempt else len(st["problems"]),
                     "first_problem": "" if exempt or not st["problems"] else st["problems"][0],
                     "shapes": ",".join(st["shapes"]),
                     "warnings": 0 if exempt else len(st["warnings"]),
                     "first_warning": "" if exempt or not st["warnings"] else st["warnings"][0]})
    rows.sort(key=lambda r: (-r["commits_30d"], r["repo"]))
    return rows


FIRST_TASK = ("after worktree-setup.sh (inside its worktree in a team repo), run "
              "`bash ~/.claude/scripts/worktree-next.sh verify-setup` and do /verify-setup{mode} there, with "
              "its own PR; then `bash ~/.claude/scripts/worktree-next.sh <task-slug>` for the requested task.")


def repo_name(repo: Path) -> str:
    m = re.match(r"gitdir:\s*(.+?)/\.git/worktrees/[^/]+\s*$", _read(repo / ".git", 4096)) \
        if (repo / ".git").is_file() else None
    return Path(m.group(1)).name if m else repo.name


def nudge(repo: Path) -> str:
    cfg = repo_config(repo)
    if agent_config.pick(cfg, "verify") == "none" or not is_mine(cfg):
        return ""
    markers = runtime_markers(repo)
    st = static_check(repo, cfg)
    if not st["skill"]:
        if not markers:
            return ""
        shape_note = f"shapes: {', '.join(st['shapes'])}; " if st["shapes"] else ""
        return (f"verify-setup: {repo_name(repo)} runs ({shape_note}{'; '.join(markers[:3])}) and has no verify "
                f"skill. If this session changes app code, first {FIRST_TASK.format(mode='')} If it changes no code, "
                "name the gap in your report. Without a verify skill no critic can check the live app and nothing "
                "can self-merge.")
    if not st["problems"]:
        return ""
    shown = "; ".join(st["problems"][:3]) + (f"; and {len(st['problems']) - 3} more" if len(st["problems"]) > 3
                                             else "")
    return (f"verify-setup: {st['skill']} does not meet the verify contract: {shown}. If this session changes "
            f"app code, first {FIRST_TASK.format(mode=' update')} Until then a PASS does not prove that new "
            "surfaces were checked.")


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("repo", nargs="?", default=".", help="a path inside the repo (default: here)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--run", action="store_true", help="also run the verify command and check its output")
    g.add_argument("--output", metavar="FILE", help="check this saved stdout instead of running (needs --exit)")
    g.add_argument("--scan", metavar="DIR", help="one TSV row per git repo directly under DIR")
    g.add_argument("--nudge", action="store_true", help="print the SessionStart message, or nothing")
    p.add_argument("--exit", type=int, dest="exit_code", help="the exit code that went with --output")
    p.add_argument("--timeout", type=int, default=RUN_TIMEOUT, help=f"seconds for --run (default {RUN_TIMEOUT})")
    p.add_argument("--strict-shapes", action="store_true", help="treat shape-driver warnings as contract failures")
    a = p.parse_args(argv)

    if a.scan:
        base = Path(a.scan).expanduser()
        if not base.is_dir():
            print(f"check_verify: {base} is not a folder", file=sys.stderr)
            return 2
        rows = scan(base, strict_shapes=a.strict_shapes)
        cols = ["repo", "runtime", "commits_30d", "opt_out", "mine", "skill", "contract", "problems", "first_problem",
                "shapes", "warnings", "first_warning"]
        print("\t".join(cols))
        for r in rows:
            print("\t".join(str(r[c]).replace("\t", " ") for c in cols))
        need = [r for r in rows if r["runtime"] == "yes" and not r["opt_out"] and r["mine"]]
        active = [r for r in need if r["commits_30d"] > 0]
        ok = [r for r in active if r["contract"] == "ok"]
        warned = [r for r in ok if r["warnings"] > 0]
        print(f"# runtime repos {len(need)}, active in 30 days {len(active)}, of those meeting the contract "
              f"{len(ok)}, with shape warnings {len(warned)}", file=sys.stderr)
        return 0

    top = toplevel(Path(a.repo).expanduser())
    if a.nudge:
        if top:
            msg = nudge(top)
            if msg:
                print(msg)
        return 0
    if top is None:
        print(f"check_verify: {a.repo} is not inside a git repo", file=sys.stderr)
        return 2
    if a.output is not None and a.exit_code is None:
        print("check_verify: --output needs --exit N", file=sys.stderr)
        return 2

    result = static_check(top, strict_shapes=a.strict_shapes)
    result["runtime"] = runtime_markers(top)
    ok = not result["problems"]
    if a.run or a.output is not None:
        cli_spec = find_cli_spec(top)
        cli_spec_committed = bool(cli_spec and str(cli_spec.relative_to(top)) in tracked(top, str(cli_spec.relative_to(top))))
        if a.output is not None:
            try:
                stdout = Path(a.output).read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                print(f"check_verify: cannot read {a.output}: {e}", file=sys.stderr)
                return 2
            run = output_check(stdout, a.exit_code, top, shapes=result["shapes"],
                               strict_shapes=a.strict_shapes, cli_spec_committed=cli_spec_committed)
        else:
            run = run_check(top, a.timeout, shapes=result["shapes"],
                            strict_shapes=a.strict_shapes, cli_spec_committed=cli_spec_committed)
        result["run"] = run
        ok = ok and not run["problems"]
    result["ok"] = ok
    print(json.dumps(result, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
