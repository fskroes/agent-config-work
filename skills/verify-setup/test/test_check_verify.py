import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_verify as cv  # noqa: E402

CHECKER = SCRIPTS / "check_verify.py"

SKILL = """---
name: verify-demo
description: Run demo and check it works, with logs as evidence. Use after any change and before a merge.
---

# verify-demo

`scripts/verify smoke` runs the app.

## Rule

**What a PASS means today: the server answers.** It does not mean the data is right.

## When

- After any change.

## Commands

    scripts/verify smoke

## Read the output

JSON lines.

## What it checks, and what it does not

It checks coverage. It does not check data.
"""

VERIFY = f"#!{sys.executable}\n" + """import json, os, sys, tempfile
out = tempfile.mkdtemp(prefix="verify-test-", dir=os.environ.get("CV_VERIFY_TMP") or None)
checks = [{"event": "check", "name": "coverage", "ok": True}, {"event": "check", "name": "page./", "ok": FAIL_OK}]
for c in checks:
    print(json.dumps(c))
failed = [c["name"] for c in checks if not c["ok"]]
print(json.dumps({"event": "summary", "command": "smoke", "pass": not failed, "checks": len(checks),
                  "failed": failed, "skipped": [], "seconds": 0.1, "artifacts": out,
                  "summary": "verify smoke " + ("PASS" if not failed else "FAIL")}))
sys.exit(1 if failed else 0)
"""


def sh(cwd, *argv):
    subprocess.run(argv, cwd=cwd, check=True, capture_output=True)


GOOD_VERIFY = VERIFY.replace("FAIL_OK", "True")
SKILL_PATH = ".claude/skills/verify-demo/SKILL.md"
_TEMPLATE = None


def template() -> Path:
    global _TEMPLATE
    if _TEMPLATE is None:
        import atexit
        root = Path(tempfile.mkdtemp(prefix="cv-template-")).resolve()
        atexit.register(shutil.rmtree, root, True)
        for rel, text, mode in (("package.json", json.dumps({"scripts": {"start": "node server.js"}}), 0o644),
                                (SKILL_PATH, SKILL, 0o644), ("scripts/verify", GOOD_VERIFY, 0o755)):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
            os.chmod(p, mode)
        sh(root, "git", "init", "-q")
        sh(root, "git", "add", "-A")
        sh(root, "git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "x")
        _TEMPLATE = root
    return _TEMPLATE


class Repo:

    def __init__(self, skill=SKILL, verify=GOOD_VERIFY, commit=True, runtime=True):
        self.root = Path(tempfile.mkdtemp(prefix="cv-repo-")).resolve() / "r"
        shutil.copytree(template(), self.root, symlinks=True)
        for rel, text, mode in ((SKILL_PATH, skill, 0o644), ("scripts/verify", verify, 0o755)):
            if text is None:
                (self.root / rel).unlink()
            elif text != (self.root / rel).read_text():
                self.write(rel, text, mode)
        if not runtime:
            (self.root / "package.json").unlink()
        if commit:
            self.commit()
        else:
            sh(self.root, "git", "rm", "-r", "-q", "--cached", ".")

    def write(self, rel, text, mode=0o644):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        os.chmod(p, mode)
        return p

    def commit(self):
        sh(self.root, "git", "add", "-A")

    def static(self):
        return cv.static_check(self.root)["problems"]

    def cleanup(self):
        shutil.rmtree(self.root.parent, ignore_errors=True)


def has(problems, text):
    return any(text in p for p in problems)


class StaticTests(unittest.TestCase):
    def setUp(self):
        self.repos = []

    def tearDown(self):
        for r in self.repos:
            r.cleanup()

    def repo(self, **kw):
        r = Repo(**kw)
        self.repos.append(r)
        return r

    def test_good_repo_has_no_problems(self):
        self.assertEqual(self.repo().static(), [])

    def test_no_skill(self):
        self.assertTrue(has(self.repo(skill=None).static(), "no .claude/skills/verify-<app>/SKILL.md"))

    def test_two_skills(self):
        r = self.repo(commit=False)
        r.write(".claude/skills/verify-other/SKILL.md", SKILL.replace("verify-demo", "verify-other"))
        r.commit()
        self.assertTrue(has(r.static(), "2 verify skills"))

    def test_name_must_match_folder(self):
        r = self.repo(skill=SKILL.replace("name: verify-demo", "name: verify-x"))
        self.assertTrue(has(r.static(), "frontmatter name is 'verify-x'"))

    def test_short_description(self):
        r = self.repo(skill=SKILL.replace(
            "Run demo and check it works, with logs as evidence. Use after any change and before a merge.", "x"))
        self.assertTrue(has(r.static(), "description is missing or too short"))

    def test_every_section_is_required(self):
        for s in cv.SECTIONS:
            with self.subTest(section=s):
                r = self.repo(skill=SKILL.replace(s, "## Other"))
                self.assertTrue(has(r.static(), f"no '{s}' section"))

    def test_pass_sentence_and_does_not_check(self):
        self.assertTrue(has(self.repo(skill=SKILL.replace("What a PASS means", "It")).static(),
                            "What a PASS means"))
        self.assertTrue(has(self.repo(skill=SKILL.replace("does not check", "skips")).static(),
                            "no 'does not check' list"))

    def test_quoted_frontmatter_values(self):
        for q in ('"', "'"):
            with self.subTest(quote=q):
                r = self.repo(skill=SKILL.replace("name: verify-demo", f"name: {q}verify-demo{q}"))
                self.assertEqual(r.static(), [])

    def test_multi_line_description(self):
        desc = "Run demo and check it works, with logs as evidence. Use after any change and before a merge."
        for head, indent in ((">", "  "), (">-", "  "), ("|", "    "), ("", "  ")):
            with self.subTest(head=head):
                body = f"{head}\n{indent}{desc[:50]}\n{indent}{desc[50:]}" if head else f"{desc[:50]}\n{indent}{desc[50:]}"
                r = self.repo(skill=SKILL.replace(desc, body))
                self.assertEqual(r.static(), [])
        self.assertTrue(has(self.repo(skill=SKILL.replace(desc, ">\n  short")).static(), "too short"))

    def test_crlf_skill_reads_like_lf(self):
        self.assertEqual(self.repo(skill=SKILL.replace("\n", "\r\n")).static(), [])

    def test_skill_must_be_committed(self):
        self.assertTrue(has(self.repo(commit=False).static(), "SKILL.md is not committed"))

    def test_skill_must_name_the_verify_file(self):
        r = self.repo(skill=SKILL.replace("scripts/verify", "the script"))
        self.assertTrue(has(r.static(), "never names the verify command's file scripts/verify"))

    def test_verify_file_missing(self):
        self.assertTrue(has(self.repo(verify=None).static(), "scripts/verify does not exist"))

    def test_verify_not_executable(self):
        r = self.repo(commit=False)
        os.chmod(r.root / "scripts/verify", 0o644)
        r.commit()
        self.assertTrue(has(r.static(), "is not executable"))

    def test_verify_not_committed(self):
        r = self.repo(verify=None)
        r.write("scripts/verify", VERIFY.replace("FAIL_OK", "True"), mode=0o755)
        self.assertTrue(has(r.static(), "scripts/verify is not committed"))

    def test_no_coverage_source(self):
        r = self.repo(verify=VERIFY.replace('"coverage"', '"boot"'))
        self.assertTrue(has(r.static(), "no coverage check"))

    def test_coverage_in_a_helper_next_to_the_script_counts(self):
        r = self.repo(verify=VERIFY.replace('"coverage"', '"boot"'), commit=False)
        r.write("scripts/verifylib/checks.py", 'NAME = "coverage"\n')
        r.commit()
        self.assertFalse(has(r.static(), "no coverage check"))

    def test_coverage_as_a_bare_word_counts(self):
        r = self.repo(verify=VERIFY.replace('"coverage"', '"boot"') + "\n# run_check coverage discover\n")
        self.assertFalse(has(r.static(), "no coverage check"))
        for near in ("--coverage", "test_coverage", "coverage_report", "pycoverage"):
            with self.subTest(near=near):
                r = self.repo(verify=VERIFY.replace('"coverage"', '"boot"') + f"\n# {near}\n")
                self.assertTrue(has(r.static(), "no coverage check"))

    def test_verify_cmd_outside_the_repo_is_a_problem_not_a_crash(self):
        for cmd in ("/usr/bin/env python3 scripts/verify smoke", "/bin/sh scripts/verify", "../x/verify smoke"):
            with self.subTest(cmd=cmd):
                r = self.repo()
                sh(r.root, "git", "config", "claude.verifyCmd", cmd)
                self.assertTrue(has(r.static(), "must start with a file inside the repo"))

    def test_dot_slash_verify_cmd_matches_the_skill_text(self):
        r = self.repo()
        sh(r.root, "git", "config", "claude.verifyCmd", "./scripts/verify smoke")
        self.assertEqual(r.static(), [])

    def test_verify_cmd_config_is_used(self):
        r = self.repo(commit=False)
        r.write("bin/check", VERIFY.replace("FAIL_OK", "True"), mode=0o755)
        r.write(".claude/skills/verify-demo/SKILL.md", SKILL.replace("scripts/verify", "bin/check"))
        r.commit()
        sh(r.root, "git", "config", "claude.verifyCmd", "bin/check smoke")
        self.assertEqual(r.static(), [])


def lines(*objs):
    return "\n".join(json.dumps(o) for o in objs) + "\n"


ART = ""


def setUpModule():
    global ART
    ART = tempfile.mkdtemp(prefix="cv-art-")


def tearDownModule():
    shutil.rmtree(ART, ignore_errors=True)


def summary(**kw):
    s = {"event": "summary", "command": "smoke", "pass": True, "checks": 2, "failed": [], "skipped": [],
         "seconds": 1.0, "artifacts": ART}
    s.update(kw)
    s.setdefault("summary", "verify smoke PASS 2/2" if s["pass"] else "verify smoke FAIL")
    return s


COV = {"event": "check", "name": "coverage", "ok": True}
PAGE = {"event": "check", "name": "page./", "ok": True}
PAGE_FAIL = {"event": "check", "name": "page./", "ok": False, "problems": ["HTTP 500"]}


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="cv-out-")).resolve()

    def tearDown(self):
        shutil.rmtree(self.repo, ignore_errors=True)

    def problems(self, stdout, code=0):
        return cv.output_check(stdout, code, self.repo)["problems"]

    def test_good_output(self):
        self.assertEqual(self.problems(lines(COV, PAGE, summary())), [])

    def test_good_failed_output(self):
        out = lines(COV, PAGE_FAIL, summary(**{"pass": False, "failed": ["page./"]}))
        self.assertEqual(self.problems(out, 1), [])

    def test_status_style_lines(self):
        out = lines({"event": "check", "check": "coverage", "status": "pass"},
                    {"event": "check", "check": "cli.x", "status": "fail"},
                    summary(**{"pass": False, "failed": ["cli.x"]}))
        self.assertEqual(self.problems(out, 1), [])

    def test_stdout_must_be_json_only(self):
        self.assertTrue(has(self.problems("starting server\n" + lines(COV, PAGE, summary())), "is not JSON"))

    def test_no_summary(self):
        self.assertTrue(has(self.problems(lines(COV, PAGE)), "no {\"event\": \"summary\"} line"))

    def test_summary_must_be_last(self):
        out = lines(COV, summary(checks=1), PAGE)
        p = self.problems(out)
        self.assertTrue(has(p, "must be the last stdout line"))
        self.assertTrue(has(p, "a check line after the summary"))

    def test_two_summaries(self):
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(), summary())), "a second summary line"))

    def test_check_count_must_match(self):
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(checks=3))), "says 3 checks"))

    def test_failed_must_match_lines(self):
        out = lines(COV, PAGE_FAIL, summary(**{"pass": False, "failed": []}))
        self.assertTrue(has(self.problems(out, 1), "does not match the failed check lines"))

    def test_failed_names_must_exist(self):
        out = lines(COV, PAGE_FAIL, summary(**{"pass": False, "failed": ["page./", "ghost"]}))
        self.assertTrue(has(self.problems(out, 1), "no check line: ['ghost']"))

    def test_pass_with_failures(self):
        out = lines(COV, PAGE_FAIL, summary(**{"pass": True, "failed": ["page./"]}))
        self.assertTrue(has(self.problems(out, 0), "summary says pass with failed checks"))

    def test_exit_code_must_match(self):
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary()), 1), "exit code 1 does not match pass=True"))
        out = lines(COV, PAGE_FAIL, summary(**{"pass": False, "failed": ["page./"]}))
        self.assertTrue(has(self.problems(out, 0), "exit code 0 does not match pass=False"))
        self.assertTrue(has(self.problems(out, 3), "exit code 3 on a failed run"))

    def test_all_skipped_is_not_a_pass(self):
        out = lines({"event": "check", "name": "coverage", "ok": True, "skipped": True},
                    {"event": "check", "name": "page./", "ok": True, "skipped": True}, summary())
        p = self.problems(out)
        self.assertTrue(has(p, "no check ran"))
        self.assertTrue(has(p, "the coverage check was skipped"))

    def test_no_coverage_check(self):
        self.assertTrue(has(self.problems(lines(PAGE, summary(checks=1))), "no check named 'coverage'"))

    def test_coverage_sub_checks_count(self):
        out = lines({"event": "check", "name": "coverage.pages", "ok": True}, PAGE, summary())
        self.assertEqual(self.problems(out), [])

    def test_check_needs_name_and_result(self):
        out = lines(COV, {"event": "check", "ok": True}, summary())
        self.assertTrue(has(self.problems(out), "a check line has no name"))
        out = lines(COV, {"event": "check", "name": "x"}, summary())
        self.assertTrue(has(self.problems(out), "says neither ok"))

    def test_summary_keys_and_text(self):
        bad = summary()
        del bad["artifacts"]
        self.assertTrue(has(self.problems(lines(COV, PAGE, bad)), "summary key 'artifacts'"))
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(checks=True))), "summary key 'checks'"))
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(summary="PASS"))), "not 'verify '"))

    def test_artifacts_outside_the_repo(self):
        inside = self.repo / "evidence"
        inside.mkdir()
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(artifacts=str(inside)))), "inside the repo"))
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(artifacts="/no/such/dir"))), "is not a folder"))

    def test_summary_text_must_say_what_pass_says(self):
        out = lines(COV, PAGE_FAIL, summary(**{"pass": False, "failed": ["page./"], "summary": "verify smoke PASS 2/2"}))
        self.assertTrue(has(self.problems(out, 1), "the summary text says PASS, pass is false"))
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(summary="verify smoke FAIL 0/2"))),
                            "the summary text says FAIL, pass is true"))
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(summary="verify smoke ok"))),
                            "says neither PASS nor FAIL"))
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(summary="verify PASS, FAIL 0"))), "FAIL/PASS"))

    def test_a_failed_run_names_its_failure(self):
        out = lines(COV, PAGE, summary(**{"pass": False, "failed": []}))
        self.assertTrue(has(self.problems(out, 1), "no check line failed"))
        skip = {"event": "check", "name": "page./", "status": "skip"}
        cov_skip = {"event": "check", "name": "coverage", "status": "skip"}
        out = lines(cov_skip, skip, summary(**{"pass": False, "failed": [], "skipped": ["coverage", "page./"]}))
        self.assertFalse(has(self.problems(out, 1), "no check line failed"))

    def test_artifacts_must_not_be_a_shared_folder(self):
        for art in ("/", "/tmp", str(Path.home()), tempfile.gettempdir(), str(self.repo.parent)):
            with self.subTest(artifacts=art):
                self.assertTrue(has(self.problems(lines(COV, PAGE, summary(artifacts=art))), "is a shared folder"))

    def test_deep_nesting_is_a_problem_not_a_crash(self):
        p = self.problems("[" * 200000 + "\n" + lines(COV, PAGE, summary()))
        self.assertTrue(has(p, "line 1 is not JSON"))

    def test_artifacts_must_be_absolute(self):
        for art in ("", ".", "evidence"):
            with self.subTest(artifacts=art):
                self.assertTrue(has(self.problems(lines(COV, PAGE, summary(artifacts=art))), "not an absolute path"))

    def test_failed_and_skipped_must_be_names(self):
        out = lines(COV, PAGE_FAIL, summary(**{"pass": False, "failed": [["page./"]]}))
        self.assertTrue(has(self.problems(out, 1), "'failed' must be a list of check names"))
        self.assertTrue(has(self.problems(lines(COV, PAGE, summary(skipped=[1]))), "'skipped' must be a list"))

    def test_unknown_status_is_a_failure(self):
        for status in ("timeout", "crash", "warn"):
            with self.subTest(status=status):
                out = lines(COV, {"event": "check", "name": "page./", "status": status}, summary())
                p = self.problems(out)
                self.assertTrue(has(p, f"has status '{status}'"))
                self.assertTrue(cv.check_failed({"status": status}))

    def test_skipped_must_match_lines(self):
        skip = {"event": "check", "name": "page./admin", "status": "skip"}
        self.assertTrue(has(self.problems(lines(COV, PAGE, skip, summary(checks=3))), "summary.skipped [] does not match"))
        self.assertEqual(self.problems(lines(COV, PAGE, skip, summary(checks=3, skipped=["page./admin"]))), [])

    def test_only_coverage_is_not_a_pass(self):
        p = self.problems(lines(COV, summary(checks=1)))
        self.assertTrue(has(p, "only coverage checks"))

    def test_all_non_coverage_skipped_is_not_a_pass(self):
        skip = {"event": "check", "name": "page./", "status": "skip"}
        p = self.problems(lines(COV, skip, summary(skipped=["page./"])))
        self.assertTrue(has(p, "every non-coverage check was skipped"))
        fail_out = lines(COV, skip, summary(**{"pass": False, "failed": [], "skipped": ["page./"]}))
        self.assertEqual(self.problems(fail_out, 1), [])

    def test_coverage_zero_surfaces_is_not_a_pass(self):
        for bad_cov in (
            {"event": "check", "name": "coverage", "ok": True, "detail": {"surfaces": 0}},
            {"event": "check", "name": "coverage", "ok": True, "detail": {"surfaces": []}},
            {"event": "check", "name": "coverage", "ok": True, "count": 0},
            {"event": "check", "name": "coverage.api", "status": "pass", "detail": {"total": 0}},
        ):
            with self.subTest(bad_cov=bad_cov):
                p = self.problems(lines(bad_cov, PAGE, summary()))
                self.assertTrue(has(p, "vacuously true"))
        ok_cov = {"event": "check", "name": "coverage", "ok": True, "detail": {"surfaces": 3, "missing": []}}
        self.assertEqual(self.problems(lines(ok_cov, PAGE, summary())), [])
        fail_cov = {"event": "check", "name": "coverage", "ok": False, "detail": {"surfaces": 0}}
        fail_out = lines(fail_cov, PAGE, summary(**{"pass": False, "failed": ["coverage"]}))
        self.assertEqual(self.problems(fail_out, 1), [])


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="cv-rt-")).resolve()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, rel, text=""):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def test_nothing(self):
        self.write("README.md", "# lib")
        self.write("package.json", json.dumps({"scripts": {"test": "node --test"}}))
        self.write("pyproject.toml", "[project]\nname = 'x'\n")
        self.assertEqual(cv.runtime_markers(self.root), [])

    def test_markers(self):
        cases = {
            "package.json": json.dumps({"scripts": {"dev": "vite"}}),
            "web/package.json": json.dumps({"scripts": {"start": "next start"}}),
            "services/a/pyproject.toml": "[project.scripts]\na = 'a:main'\n",
            "Dockerfile": "FROM node",
            "Package.swift": "products: [.executable(name: \"x\", targets: [\"x\"])]",
            "Cargo.toml": "[[bin]]\nname = 'x'\n",
        }
        for rel, text in cases.items():
            with self.subTest(rel=rel):
                shutil.rmtree(self.root)
                self.root.mkdir()
                self.write(rel, text)
                self.assertNotEqual(cv.runtime_markers(self.root), [], rel)

    def test_bad_package_json_is_not_a_crash(self):
        self.write("package.json", "{not json")
        self.assertEqual(cv.runtime_markers(self.root), [])


class CliTests(unittest.TestCase):
    def setUp(self):
        self.repos = []
        self.verify_tmp = Path(tempfile.mkdtemp(prefix="cv-artifacts-")).resolve()
        self.owners_file, cv.OWNERS_FILE = cv.OWNERS_FILE, Path(tempfile.gettempdir()) / "no-such-owners-file"

    def tearDown(self):
        cv.OWNERS_FILE = self.owners_file
        for r in self.repos:
            r.cleanup()
        shutil.rmtree(self.verify_tmp, ignore_errors=True)

    def repo(self, **kw):
        r = Repo(**kw)
        self.repos.append(r)
        return r

    def cli(self, *args, cwd=None):
        env = {**os.environ, "CV_VERIFY_TMP": str(self.verify_tmp)}
        return subprocess.run([sys.executable, str(CHECKER), *args], capture_output=True, text=True, cwd=cwd, env=env)

    def test_run_pass_and_fail(self):
        r = self.repo()
        res = self.cli(str(r.root), "--run")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertTrue(json.loads(res.stdout)["ok"])
        bad = self.repo(verify=VERIFY.replace("FAIL_OK", "False"))
        res = self.cli(str(bad.root), "--run")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertIn("FAIL", json.loads(res.stdout)["run"]["summary"])

    def test_run_needs_artifacts_written_during_the_run(self):
        old = Path(tempfile.mkdtemp(prefix="cv-old-"))
        try:
            os.utime(old, (time.time() - 3600, time.time() - 3600))
            r = self.repo(verify=GOOD_VERIFY.replace('tempfile.mkdtemp(prefix="verify-test-", dir=os.environ.get("CV_VERIFY_TMP") or None)', repr(str(old))))
            res = self.cli(str(r.root), "--run")
            self.assertEqual(res.returncode, 1, res.stdout)
            self.assertTrue(has(json.loads(res.stdout)["run"]["problems"], "was not written during this run"))
        finally:
            shutil.rmtree(old, ignore_errors=True)

    def test_run_contract_break_exits_1(self):
        r = self.repo(verify="#!/bin/sh\necho hello\nexit 0\n")
        res = self.cli(str(r.root), "--run")
        self.assertEqual(res.returncode, 1)
        self.assertTrue(has(json.loads(res.stdout)["run"]["problems"], "is not JSON"))

    def test_nudge_names_the_repo_not_the_worktree_folder(self):
        r = self.repo(skill=None, verify=None)
        wt = r.root.parent / f"{r.root.name}-wt" / "229363cc"
        sh(r.root, "git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x")
        sh(r.root, "git", "worktree", "add", "-q", "--detach", str(wt))
        try:
            self.assertEqual(cv.repo_name(wt), r.root.name)
            self.assertIn(f"verify-setup: {r.root.name} runs", cv.nudge(wt))
            self.assertEqual(cv.repo_name(r.root), r.root.name)
        finally:
            shutil.rmtree(wt.parent, ignore_errors=True)

    def test_output_needs_exit(self):
        r = self.repo()
        self.assertEqual(self.cli(str(r.root), "--output", "/dev/null").returncode, 2)

    def test_not_a_repo(self):
        d = tempfile.mkdtemp()
        try:
            self.assertEqual(self.cli(d).returncode, 2)
        finally:
            shutil.rmtree(d)

    def test_scan(self):
        base = Path(tempfile.mkdtemp(prefix="cv-scan-")).resolve()
        try:
            for name, kw in (("good", {}), ("lib", {"skill": None, "verify": None, "runtime": False}),
                             ("app", {"skill": None, "verify": None})):
                r = self.repo(**kw)
                shutil.move(str(r.root), str(base / name))
            res = self.cli("--scan", str(base))
            self.assertEqual(res.returncode, 0, res.stderr)
            rows = {l.split("\t")[0]: l.split("\t") for l in res.stdout.splitlines()[1:]}
            self.assertEqual(rows["good"][6], "ok")
            self.assertEqual(rows["lib"][6], "n/a")
            self.assertEqual(rows["app"][6], "fail")
            self.assertIn("runtime repos 2, active in 30 days 2, of those meeting the contract 1", res.stderr)
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_nudge(self):
        msg = cv.nudge(self.repo(skill=None, verify=None).root)
        self.assertIn("worktree-next.sh verify-setup` and do /verify-setup there", msg)
        self.assertIn("worktree-next.sh <task-slug>` for the requested task", msg)
        self.assertEqual(cv.nudge(self.repo(skill=None, verify=None, runtime=False).root), "")
        self.assertEqual(cv.nudge(self.repo().root), "")
        stale = self.repo(verify=VERIFY.replace('"coverage"', '"boot"'))
        self.assertIn("/verify-setup update", cv.nudge(stale.root))
        opted = self.repo(skill=None, verify=None)
        sh(opted.root, "git", "config", "claude.verify", "none")
        self.assertEqual(cv.nudge(opted.root), "")

    def test_nudge_skips_someone_elses_github_project(self):
        app = self.repo(skill=None, verify=None)
        sh(app.root, "git", "config", "claude.branchPrefix", "alice")
        sh(app.root, "git", "remote", "add", "origin", "https://github.com/openmmo-org/OpenMMO.git")
        self.assertEqual(cv.nudge(app.root), "")
        sh(app.root, "git", "remote", "set-url", "origin", "git@github.com:Alice/OpenMMO.git")
        self.assertIn("/verify-setup", cv.nudge(app.root))

    def test_is_mine(self):
        self.assertTrue(cv.is_mine({}))
        self.assertTrue(cv.is_mine({"remote.origin.url": "https://github.com/x/y"}))
        self.assertTrue(cv.is_mine({"remote.origin.url": "https://gitlab.com/x/y", "claude.branchprefix": "me"}))
        self.assertFalse(cv.is_mine({"remote.origin.url": "https://github.com/x/y.git", "user.email": "me@a.b"}))
        self.assertTrue(cv.is_mine({"remote.origin.url": "https://github.com/me/y.git", "user.email": "me@a.b"}))

    def test_nudge_makes_two_git_calls(self):
        for kw in ({"skill": None, "verify": None}, {}, {"verify": VERIFY.replace('"coverage"', '"boot"')}):
            with self.subTest(kw=kw):
                r = self.repo(**kw)
                calls = []
                real = cv.git
                cv.git = lambda repo, *a: calls.append(a) or real(repo, *a)
                try:
                    cv.nudge(r.root)
                finally:
                    cv.git = real
                self.assertLessEqual(len(calls), 2, calls)


class ShapeAndCliSpecTests(unittest.TestCase):
    def setUp(self):
        self.repos = []
        self.root = Path(tempfile.mkdtemp(prefix="cv-shape-")).resolve()

    def tearDown(self):
        for r in self.repos:
            r.cleanup()
        shutil.rmtree(self.root, ignore_errors=True)

    def repo(self, **kw):
        r = Repo(**kw)
        self.repos.append(r)
        return r

    def write(self, rel, text="", mode=0o644):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        os.chmod(p, mode)

    def test_detect_shapes_all_five(self):
        cases = [
            ("web", "index.html", "<h1>hi</h1>", 0o644, True),
            ("web", "vite.config.ts", "export default {}", 0o644, True),
            ("api", "server.py", "print(1)", 0o644, True),
            ("api", "contracts/app/openapi.json", "{}", 0o644, False),
            ("cli", "bin/myctl", "#!/bin/sh\necho ok\n", 0o755, True),
            ("cli", "package.json", json.dumps({"bin": {"x": "cli.js"}}), 0o644, True),
            ("native", "App/Package.swift", 'products: [.executable(name: "App", targets: ["App"])]', 0o644, True),
            ("daemon", "launchd/com.demo.agent.plist", "<plist><key>ProgramArguments</key></plist>", 0o644, True),
        ]
        for expected, rel, text, mode, expect_runtime in cases:
            with self.subTest(expected=expected, rel=rel):
                shutil.rmtree(self.root)
                self.root.mkdir()
                self.write(rel, text, mode)
                self.assertIn(expected, cv.detect_shapes(self.root))
                if expect_runtime:
                    self.assertNotEqual(cv.runtime_markers(self.root), [])

    def test_info_plist_is_not_a_daemon(self):
        self.write("Info.plist", "<plist><key>CFBundleIdentifier</key><string>x</string></plist>")
        self.assertEqual(cv.detect_shapes(self.root), [])
        self.assertEqual(cv.runtime_markers(self.root), [])

    def test_library_react_dep_and_static_site_do_not_false_positive_web(self):
        self.write("package.json", json.dumps({"scripts": {"test": "node --test"}, "devDependencies": {"react": "19"}}))
        self.write("site/index.html", "<h1>docs</h1>")
        self.assertEqual(cv.detect_shapes(self.root), [])

    def test_xcodegen_ios_project_is_native(self):
        self.write("ios/App/project.yml", "name: App\n")
        self.assertIn("native", cv.detect_shapes(self.root))
        self.assertIn("ios/App/project.yml", cv.runtime_markers(self.root))

    def test_valid_and_broken_cli_spec(self):
        for spec_rel in cv.CLI_SPEC_PATHS[:2]:
            with self.subTest(spec_rel=spec_rel):
                r = self.repo(runtime=False)
                valid = {"command": ["bin/x"], "reads": [{"cmd": ["status"]}], "allow_writes": False}
                r.write(spec_rel, json.dumps(valid))
                st_untracked = cv.static_check(r.root)
                self.assertEqual(st_untracked["problems"], [])
                self.assertTrue(has(st_untracked["warnings"], "never runs check_cli.py"))

                r.commit()
                st = cv.static_check(r.root)
                self.assertIn("cli", st["shapes"])
                self.assertTrue(has(st["problems"], "committed CLI spec"))
                self.assertTrue(has(st["problems"], "never invoked"))
                self.assertFalse(has(st["warnings"], "never runs check_cli.py"))

                r.write("scripts/verify", GOOD_VERIFY + f"\n# check_cli.py {spec_rel}\n", mode=0o755)
                r.commit()
                st_ok = cv.static_check(r.root)
                self.assertEqual(st_ok["problems"], [])
                self.assertEqual(st_ok["warnings"], [])

        r = self.repo(runtime=False)
        spec_rel = cv.CLI_SPEC_PATHS[0]
        bad_allow = {"command": ["bin/x"], "reads": [{"cmd": ["status"]}], "allow_writes": True, "env": {"A": "1"},
                     "sandbox": None}
        r.write(spec_rel, json.dumps(bad_allow))
        self.assertTrue(has(cv.static_check(r.root)["problems"], '"{tmp}"'))

        bad_reads = {"command": ["bin/x"], "reads": []}
        r.write(spec_rel, json.dumps(bad_reads))
        self.assertTrue(has(cv.static_check(r.root)["problems"], '"reads" needs at least one entry'))

    def test_mcp_binaries_are_skipped_in_cli_shape_detection(self):
        mcp_only_cases = [
            ("package.json", json.dumps({"bin": {"wallie-mcp": "bin.js"}}), 0o644),
            ("package.json", json.dumps({"bin": {"tool": "dist/mcp-bin.js"}}), 0o644),
            ("package.json", json.dumps({"bin": "dist/mcp-bin.mjs"}), 0o644),
            ("bin/foo-mcp", "#!/bin/sh\necho ok\n", 0o755),
            ("bin/mcp-bin.js", "#!/usr/bin/env node\n", 0o755),
            ("pyproject.toml", "[project.scripts]\nfoo-mcp = 'foo.mcp:main'\n", 0o644),
            ("Cargo.toml", "[[bin]]\nname = 'foo-mcp'\n", 0o644),
        ]
        for rel, text, mode in mcp_only_cases:
            with self.subTest(rel=rel, text=text[:30]):
                shutil.rmtree(self.root)
                self.root.mkdir()
                self.write(rel, text, mode)
                self.assertNotIn("cli", cv.detect_shapes(self.root))

        shutil.rmtree(self.root)
        self.root.mkdir()
        self.write("Cargo.toml", "[[bin]]\nname = 'foo-mcp'\npath = 'src/main.rs'\n")
        self.write("src/main.rs", "fn main() {}\n")
        self.assertNotIn("cli", cv.detect_shapes(self.root))

        shutil.rmtree(self.root)
        self.root.mkdir()
        self.write("go.mod", "module demo\n")
        self.write("cmd/demo-mcp/main.go", "package main\n")
        self.assertNotIn("cli", cv.detect_shapes(self.root))

        mixed_cases = [
            ("package.json", json.dumps({"bin": {"foo-mcp": "dist/mcp-bin.js", "foo": "dist/cli.js"}}), 0o644),
            ("pyproject.toml", "[project.scripts]\nfoo-mcp = 'foo:mcp'\nfoo = 'foo:main'\n", 0o644),
            ("Cargo.toml", "[[bin]]\nname = 'foo-mcp'\n\n[[bin]]\nname = 'foo'\n", 0o644),
        ]
        for rel, text, mode in mixed_cases:
            with self.subTest(mixed=rel):
                shutil.rmtree(self.root)
                self.root.mkdir()
                self.write(rel, text, mode)
                self.assertIn("cli", cv.detect_shapes(self.root))

    def test_run_verifies_emitted_check_names_against_detected_shapes(self):
        verify_tmp = Path(tempfile.mkdtemp(prefix="cv-shape-run-")).resolve()
        self.addCleanup(shutil.rmtree, verify_tmp, True)

        def run_cli(*args):
            env = {**os.environ, "CV_VERIFY_TMP": str(verify_tmp)}
            return subprocess.run([sys.executable, str(CHECKER), *args], capture_output=True, text=True, env=env)

        unit_only_verify = GOOD_VERIFY.replace('"page./"', '"unit"') + "\n# headless chrome check\n"
        r = self.repo(runtime=False, verify=unit_only_verify)
        r.write("index.html", "<h1>hi</h1>")
        r.commit()
        res = run_cli(str(r.root), "--run")
        self.assertEqual(res.returncode, 0, res.stdout)
        data = json.loads(res.stdout)
        self.assertTrue(has(data["run"]["warnings"], "web shape has no emitted web check"))
        res_strict = run_cli(str(r.root), "--run", "--strict-shapes")
        self.assertEqual(res_strict.returncode, 1, res_strict.stdout)
        self.assertTrue(has(json.loads(res_strict.stdout)["run"]["problems"], "web shape has no emitted web check"))

        skipped_web = (
            f"#!{sys.executable}\n"
            'import json, os, sys, tempfile\n'
            'out = tempfile.mkdtemp(prefix="verify-test-", dir=os.environ.get("CV_VERIFY_TMP") or None)\n'
            'checks = [{"event": "check", "name": "coverage", "ok": True},'
            ' {"event": "check", "name": "unit", "ok": True},'
            ' {"event": "check", "name": "page./", "status": "skip"}]\n'
            'for c in checks: print(json.dumps(c))\n'
            'print(json.dumps({"event": "summary", "command": "smoke", "pass": True, "checks": 3,'
            ' "failed": [], "skipped": ["page./"], "seconds": 0.1, "artifacts": out, "summary": "verify smoke PASS"}))\n'
        )
        r.write("scripts/verify", skipped_web + "\n# headless chrome\n", mode=0o755)
        r.commit()
        res_skip = run_cli(str(r.root), "--run", "--strict-shapes")
        self.assertEqual(res_skip.returncode, 1, res_skip.stdout)
        self.assertTrue(has(json.loads(res_skip.stdout)["run"]["problems"], "web shape has no emitted web check"))

        r.write("scripts/verify", GOOD_VERIFY + "\n# headless chrome\n", mode=0o755)
        r.commit()
        res_ok = run_cli(str(r.root), "--run", "--strict-shapes")
        self.assertEqual(res_ok.returncode, 0, res_ok.stdout)
        self.assertEqual(json.loads(res_ok.stdout)["run"]["warnings"], [])

    def test_run_hard_fails_when_committed_cli_spec_emits_no_cli_check(self):
        verify_tmp = Path(tempfile.mkdtemp(prefix="cv-cli-run-")).resolve()
        self.addCleanup(shutil.rmtree, verify_tmp, True)

        def run_cli(*args):
            env = {**os.environ, "CV_VERIFY_TMP": str(verify_tmp)}
            return subprocess.run([sys.executable, str(CHECKER), *args], capture_output=True, text=True, env=env)

        spec_rel = cv.CLI_SPEC_PATHS[0]
        r = self.repo(runtime=False, verify=GOOD_VERIFY + f"\n# check_cli.py {spec_rel}\n")
        r.write(spec_rel, json.dumps({"command": ["bin/x"], "reads": [{"cmd": ["status"]}], "allow_writes": False}))
        r.commit()
        res = run_cli(str(r.root), "--run")
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertTrue(has(json.loads(res.stdout)["run"]["problems"], "cli shape has no emitted cli check"))

        r.write("scripts/verify", GOOD_VERIFY.replace('"page./"', '"tree"') + f"\n# check_cli.py {spec_rel}\n",
                mode=0o755)
        r.commit()
        res_tree = run_cli(str(r.root), "--run")
        self.assertEqual(res_tree.returncode, 1, res_tree.stdout)
        self.assertTrue(has(json.loads(res_tree.stdout)["run"]["problems"], "cli shape has no emitted cli check"))

        r.write("scripts/verify", GOOD_VERIFY.replace('"page./"', '"cli_contract"') + f"\n# check_cli.py {spec_rel}\n",
                mode=0o755)
        r.commit()
        res_ok = run_cli(str(r.root), "--run")
        self.assertEqual(res_ok.returncode, 0, res_ok.stdout)
        self.assertEqual(json.loads(res_ok.stdout)["run"]["problems"], [])
        self.assertEqual(json.loads(res_ok.stdout)["run"]["warnings"], [])

    def test_non_dict_playtest_json_does_not_crash_shape_warnings(self):
        r = self.repo(runtime=False)
        r.write("index.html", "<h1>hi</h1>")
        r.write("scripts/playtest.json", "[]")
        r.commit()
        st = cv.static_check(r.root)
        self.assertTrue(has(st["problems"], "is not a JSON object"))
        self.assertTrue(has(st["warnings"], "web shape has no browser/ARIA driver check"))

    def test_playtest_json_requires_playtest_wiring(self):
        cfg = json.dumps({"actions": [{"name": "ok", "run": ["true"]}]})
        r = self.repo(runtime=False)
        r.write("scripts/playtest.json", cfg)
        r.commit()
        st = cv.static_check(r.root)
        self.assertIn("scripts/playtest.json exists but scripts/verify does not run playtest.py", st["problems"])

        r.write("scripts/verify", GOOD_VERIFY + '\nCFG = "scripts/playtest.json"\n', mode=0o755)
        r.commit()
        st_mention = cv.static_check(r.root)
        self.assertIn("scripts/playtest.json exists but scripts/verify does not run playtest.py", st_mention["problems"])

        r.write("scripts/verify", GOOD_VERIFY + "\n# python3 ~/.claude/skills/verify-setup/scripts/playtest.py .\n",
                mode=0o755)
        r.commit()
        self.assertEqual(cv.static_check(r.root)["problems"], [])

        r_helper = self.repo(runtime=False)
        r_helper.write("scripts/playtest.json", cfg)
        r_helper.write("scripts/verifylib/play.py", 'CMD = ["python3", "playtest.py"]\n')
        r_helper.commit()
        self.assertEqual(cv.static_check(r_helper.root)["problems"], [])

    def test_api_and_daemon_warnings_are_not_masked_by_status_word(self):
        status_verify = GOOD_VERIFY.replace('"ok": True', '"status": "pass"')
        r = self.repo(runtime=False, verify=status_verify)
        r.write("server.py", "print(1)")
        r.write("launchd/com.demo.plist", "<plist><key>ProgramArguments</key></plist>")
        r.commit()
        st = cv.static_check(r.root)
        self.assertTrue(has(st["warnings"], "api shape has no local HTTP/route check"))
        self.assertTrue(has(st["warnings"], "daemon shape has no local health/state control check"))

    def test_option_a_warns_while_option_b_fails_strict_shapes(self):
        r = self.repo(runtime=False)
        r.write("index.html", "<h1>hi</h1>")
        r.commit()
        st_a = cv.static_check(r.root, strict_shapes=False)
        self.assertEqual(st_a["problems"], [])
        self.assertTrue(has(st_a["warnings"], "web shape has no browser/ARIA driver check"))
        st_b = cv.static_check(r.root, strict_shapes=True)
        self.assertTrue(has(st_b["problems"], "web shape has no browser/ARIA driver check"))

        r.write("scripts/verify", GOOD_VERIFY + "\n# headless chrome check\n", mode=0o755)
        r.commit()
        self.assertEqual(cv.static_check(r.root, strict_shapes=True)["problems"], [])

    def test_native_core_check_clears_warning(self):
        r = self.repo(runtime=False)
        r.write("App/Package.swift", 'platforms: [.macOS(.v14)], products: [.executable(name: "A", targets: ["A"])]')
        r.commit()
        self.assertTrue(has(cv.static_check(r.root)["warnings"], "native shape has no fast headless core"))
        r.write("scripts/verify", GOOD_VERIFY + "\n# swift test core package\n", mode=0o755)
        r.commit()
        self.assertEqual(cv.static_check(r.root)["warnings"], [])

    def test_nudge_names_detected_shapes(self):
        r = self.repo(skill=None, verify=None, runtime=False)
        r.write("launchd/com.demo.plist", "<plist><key>ProgramArguments</key></plist>")
        r.write("bin/democtl", "#!/bin/sh\necho ok\n", mode=0o755)
        msg = cv.nudge(r.root)
        self.assertIn("shapes: cli, daemon;", msg)


def sample_gauntlet_report(**overrides):
    base = {
        "schemaVersion": 1,
        "mode": "gauntlet",
        "passed": True,
        "futuresRun": 10000,
        "totalTransitions": 240000,
        "durationMs": 420.5,
        "lawsChecked": ["conservation", "idempotence", "monotonicClock"],
        "regressionProofs": [
            {
                "fault": "drop_event",
                "caught": True,
                "caughtAtFuture": 4,
                "caughtLaw": "conservation",
                "originalEventCount": 25,
                "shrunkEventCount": 3,
                "minimalTrace": {
                    "schemaVersion": 1,
                    "seed": "1337",
                    "config": {},
                    "initialState": {},
                    "events": [{"kind": "step"}],
                },
            }
        ],
        "ringBufferEvents": 500,
        "ringBufferReplayPassed": True,
        "ringBufferReplayMs": 4.2,
        "ringBufferDigestHex": "0123456789abcdef",
        "failure": None,
    }
    base.update(overrides)
    return base


def sample_layout_report(**overrides):
    base = {
        "schemaVersion": 1,
        "mode": "check",
        "passed": True,
        "viewport": {"width": 1280, "height": 800, "scale": 2, "fontScale": 1},
        "nodesChecked": 14,
        "lawsChecked": ["noSiblingOverlap", "noTextClipping", "minHitTargetSize"],
        "violations": [],
        "durationMs": 1.8,
    }
    base.update(overrides)
    return base


class SimFirstContractTests(unittest.TestCase):
    def setUp(self):
        self.repos = []
        self.art = Path(tempfile.mkdtemp(prefix="cv-sim-art-")).resolve()

    def tearDown(self):
        for r in self.repos:
            r.cleanup()
        shutil.rmtree(self.art, ignore_errors=True)

    def repo(self, **kw):
        r = Repo(**kw)
        self.repos.append(r)
        return r

    def test_validate_gauntlet_report_valid_and_m1_compat(self):
        self.assertEqual(cv.validate_gauntlet_report(sample_gauntlet_report()), [])
        m1 = sample_gauntlet_report()
        m1.pop("schemaVersion")
        m1.pop("mode")
        self.assertEqual(cv.validate_gauntlet_report(m1), [])

    def test_validate_gauntlet_report_missing_required_fields(self):
        for key in ("passed", "futuresRun", "totalTransitions", "durationMs",
                    "lawsChecked", "regressionProofs", "ringBufferReplayPassed",
                    "ringBufferEvents", "ringBufferReplayMs", "ringBufferDigestHex"):
            with self.subTest(missing=key):
                bad = sample_gauntlet_report()
                bad.pop(key)
                problems = cv.validate_gauntlet_report(bad)
                self.assertTrue(any(key in p for p in problems), problems)

        no_mode = sample_gauntlet_report()
        no_mode.pop("mode")
        self.assertTrue(has(cv.validate_gauntlet_report(no_mode), "mode must be 'gauntlet'"))

        no_trace = sample_gauntlet_report(
            passed=False,
            failure={
                "futureIndex": 0,
                "futureSeed": "1",
                "originalEventCount": 5,
                "shrunkEventCount": 2,
                "violation": {"law": "x", "stepIndex": 1, "detail": "bad"},
            },
        )
        self.assertTrue(has(cv.validate_gauntlet_report(no_trace, require_pass=False), "minimalTrace is required"))

    def test_validate_gauntlet_report_catches_fault_shrink_and_replay_failures(self):
        uncaught = sample_gauntlet_report(regressionProofs=[
            {"fault": "missed_bug", "caught": False, "originalEventCount": 20, "shrunkEventCount": 0}
        ])
        self.assertTrue(has(cv.validate_gauntlet_report(uncaught), "was not caught"))

        unshrunk = sample_gauntlet_report(regressionProofs=[
            {"fault": "huge_trace", "caught": True, "originalEventCount": 40, "shrunkEventCount": 9}
        ])
        self.assertTrue(has(cv.validate_gauntlet_report(unshrunk), "shrunkEventCount=9 exceeds 8"))

        bad_replay = sample_gauntlet_report(ringBufferReplayPassed=False)
        self.assertTrue(has(cv.validate_gauntlet_report(bad_replay), "ringBufferReplayPassed is false"))

        vacuous = sample_gauntlet_report(futuresRun=0, totalTransitions=0, lawsChecked=[], regressionProofs=[])
        probs = cv.validate_gauntlet_report(vacuous)
        self.assertTrue(has(probs, "futuresRun must be > 0"))
        self.assertTrue(has(probs, "lawsChecked"))
        self.assertTrue(has(probs, "regressionProofs"))

    def test_validate_gauntlet_report_failure_object_and_require_pass_false(self):
        failing = sample_gauntlet_report(
            passed=False,
            failure={
                "futureIndex": 12,
                "futureSeed": "99999",
                "originalEventCount": 30,
                "shrunkEventCount": 4,
                "violation": {"law": "conservation", "stepIndex": 2, "detail": "negative balance"},
                "minimalTrace": {
                    "schemaVersion": 1,
                    "seed": "99999",
                    "config": {},
                    "initialState": {},
                    "events": [{"kind": "debit"}],
                },
            },
        )
        self.assertTrue(has(cv.validate_gauntlet_report(failing, require_pass=True), "conservation"))
        self.assertEqual(cv.validate_gauntlet_report(failing, require_pass=False), [])

        inconsistent = sample_gauntlet_report(passed=True, failure=failing["failure"])
        self.assertTrue(has(cv.validate_gauntlet_report(inconsistent, require_pass=False), "passed is true with non-null failure"))

    def test_validate_layout_report_valid_and_invalid(self):
        self.assertEqual(cv.validate_layout_report(sample_layout_report()), [])

        for key in ("schemaVersion", "mode", "passed", "viewport", "nodesChecked", "lawsChecked", "violations", "durationMs"):
            with self.subTest(missing=key):
                bad = sample_layout_report()
                bad.pop(key)
                self.assertTrue(any(key in p for p in cv.validate_layout_report(bad)))

        empty_self = sample_layout_report(mode="self-test")
        self.assertTrue(has(cv.validate_layout_report(empty_self), "plantedFaults is required"))
        empty_self["plantedFaults"] = []
        self.assertTrue(has(cv.validate_layout_report(empty_self), "plantedFaults must be non-empty"))

        bad_vp = sample_layout_report(viewport={"width": 0, "height": 800, "scale": 2, "fontScale": 1})
        self.assertTrue(has(cv.validate_layout_report(bad_vp), "viewport.width"))

        viol = {
            "law": "noSiblingOverlap",
            "nodeIds": ["a", "b"],
            "detail": "overlap",
            "rect": {"x": 0, "y": 0, "width": 10, "height": 10},
        }
        failed_rep = sample_layout_report(passed=False, violations=[viol])
        self.assertTrue(has(cv.validate_layout_report(failed_rep, require_pass=True), "noSiblingOverlap"))
        self.assertEqual(cv.validate_layout_report(failed_rep, require_pass=False), [])

        lying = sample_layout_report(passed=True, violations=[viol])
        self.assertTrue(has(cv.validate_layout_report(lying, require_pass=False), "passed is true with 1 violation"))

        bad_self = sample_layout_report(
            mode="self-test",
            plantedFaults=[{
                "fault": "clipped",
                "expectedLaw": "noTextClipping",
                "caught": False,
                "caughtLaws": [],
                "violationCount": 0,
                "violations": [],
            }],
        )
        self.assertTrue(has(cv.validate_layout_report(bad_self), "was not caught"))

    def test_detect_sim_first_markers_and_gauntlet_spec_validation(self):
        r = self.repo(runtime=False)
        r.write("Package.swift", 'dependencies: [.package(path: "../TimeMachineKit")], targets: [.target(name: "LayoutLawsKit")]')
        r.write("scripts/gauntlet.json", json.dumps({"command": ["bin/bench", "--gauntlet"], "futures": 50000}))
        r.commit()
        sh(r.root, "git", "config", "agent.gauntletCmd", "bin/bench --gauntlet")
        st = cv.static_check(r.root)
        self.assertEqual(st["problems"], [])
        self.assertIn("git config agent.gauntletCmd", st["sim_first"])
        self.assertIn("scripts/gauntlet.json", st["sim_first"])
        self.assertTrue(any("TimeMachineKit" in m for m in st["sim_first"]))
        self.assertTrue(any("LayoutLawsKit" in m for m in st["sim_first"]))
        self.assertTrue(has(st["warnings"], "never runs a gauntlet check"))
        self.assertTrue(has(st["warnings"], "never runs a layout-laws check"))

        r.write("scripts/verify", GOOD_VERIFY + "\n# gauntlet and layout_laws\n", mode=0o755)
        r.commit()
        st_ok = cv.static_check(r.root, strict_shapes=True)
        self.assertEqual(st_ok["problems"], [])
        self.assertEqual(st_ok["warnings"], [])

        r.write("scripts/gauntlet.json", json.dumps({"command": [], "futures": 0, "enabled": "yes"}))
        st_bad = cv.static_check(r.root)
        self.assertTrue(has(st_bad["problems"], '"command"'))
        self.assertTrue(has(st_bad["problems"], '"futures"'))
        self.assertTrue(has(st_bad["problems"], '"enabled"'))

    def test_output_check_validates_inline_and_artifact_sim_first_reports(self):
        r = self.repo()
        good_out = "\n".join(json.dumps(x) for x in (
            {"event": "check", "name": "coverage", "ok": True},
            {"event": "check", "name": "gauntlet", "ok": True, "report": sample_gauntlet_report()},
            {"event": "check", "name": "layout-laws", "ok": True, "report": sample_layout_report()},
            {"event": "summary", "pass": True, "checks": 3, "failed": [], "skipped": [],
             "artifacts": str(self.art), "summary": "verify smoke PASS"},
        ))
        self.assertEqual(cv.output_check(good_out, 0, r.root)["problems"], [])

        bad_gauntlet = sample_gauntlet_report(ringBufferReplayPassed=False)
        bad_out = "\n".join(json.dumps(x) for x in (
            {"event": "check", "name": "coverage", "ok": True},
            {"event": "check", "name": "gauntlet", "ok": True, "report": bad_gauntlet},
            {"event": "summary", "pass": True, "checks": 2, "failed": [], "skipped": [],
             "artifacts": str(self.art), "summary": "verify smoke PASS"},
        ))
        self.assertTrue(has(cv.output_check(bad_out, 0, r.root)["problems"], "ringBufferReplayPassed is false"))

        (self.art / "layout-report.json").write_text(json.dumps(sample_layout_report(nodesChecked=0)))
        art_out = "\n".join(json.dumps(x) for x in (
            {"event": "check", "name": "coverage", "ok": True},
            {"event": "check", "name": "page./", "ok": True},
            {"event": "summary", "pass": True, "checks": 2, "failed": [], "skipped": [],
             "artifacts": str(self.art), "summary": "verify smoke PASS"},
        ))
        self.assertTrue(has(cv.output_check(art_out, 0, r.root)["problems"], "nodesChecked must be > 0"))

        (self.art / "layout-report.json").unlink()
        missing_path_out = "\n".join(json.dumps(x) for x in (
            {"event": "check", "name": "coverage", "ok": True},
            {"event": "check", "name": "gauntlet", "ok": True, "reportPath": "missing.json"},
            {"event": "summary", "pass": True, "checks": 2, "failed": [], "skipped": [],
             "artifacts": str(self.art), "summary": "verify smoke PASS"},
        ))
        self.assertTrue(has(cv.output_check(missing_path_out, 0, r.root)["problems"], "does not exist"))

        plain_log_out = "\n".join(json.dumps(x) for x in (
            {"event": "check", "name": "coverage", "ok": True},
            {"event": "check", "name": "gauntlet", "ok": True, "artifact": "gauntlet.out"},
            {"event": "summary", "pass": True, "checks": 2, "failed": [], "skipped": [],
             "artifacts": str(self.art), "summary": "verify smoke PASS"},
        ))
        self.assertEqual(cv.output_check(plain_log_out, 0, r.root)["problems"], [])

        detail_layout_out = "\n".join(json.dumps(x) for x in (
            {"event": "check", "name": "coverage", "ok": True},
            {"event": "check", "name": "page./", "ok": True,
             "detail": {"layoutReport": sample_layout_report(nodesChecked=0)}},
            {"event": "summary", "pass": True, "checks": 2, "failed": [], "skipped": [],
             "artifacts": str(self.art), "summary": "verify smoke PASS"},
        ))
        self.assertTrue(has(cv.output_check(detail_layout_out, 0, r.root)["problems"], "nodesChecked must be > 0"))


def tearDownModule():
    if _TEMPLATE is not None:
        shutil.rmtree(_TEMPLATE, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
