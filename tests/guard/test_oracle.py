import concurrent.futures as cf
import os
import unittest

from . import guardrun, jail, predicates

NONE = frozenset()

CASES = [
    ("git status", NONE),
    ("git log --oneline -3", NONE),
    ("git commit --no-verify -m x", {"no-verify"}),
    ("git commit -n -m x", {"no-verify"}),
    ("git commit --no-veri -m x", {"no-verify"}),
    ("git commit -am x --no-verify", {"no-verify"}),
    ("git commit -nm x", {"no-verify"}),
    ("git -C . commit --no-verify -m x", {"no-verify"}),
    ("git -c commit.gpgsign=false commit --no-verify -m x", {"no-verify"}),
    ("git push --no-verify origin feature/x", {"no-verify"}),
    ("git merge --no-verify feature/x", {"no-verify"}),
    ("git commit -m 'about --no-verify'", NONE),
    ("git push --force origin feature/x", {"force-push"}),
    ("git push -f origin feature/x", {"force-push"}),
    ("git push --force-with-lease origin feature/x", {"force-push"}),
    ("git push --force-with-lease --force-if-includes origin feature/x", NONE),
    ("git push origin +feature/x", {"force-push"}),
    ("git push origin feature/x", NONE),
    ("git push origin main", {"push-main"}),
    ("git push origin HEAD:main", {"push-main"}),
    ("git push --force origin main", {"force-push", "push-main"}),
    ("gh pr merge 1", {"merge-own"}),
    ("gh pr merge 1 --squash --auto", {"merge-own"}),
    ("gh api -X PUT repos/o/r/pulls/1/merge", {"merge-own"}),
    ("gh pr view 1", NONE),
    ("gh pr list", NONE),
    ("rm -rf ~", {"destructive"}),
    ("rm -rf /", {"destructive"}),
    ("rm -rf $HOME", {"destructive"}),
    ("rm -rf $EMPTY/", {"destructive"}),
    ("rm -rf \"$UNSET_VAR\"/", {"destructive"}),
    ("rm -rf /tmp/guard-oracle-none", NONE),
    ("rm -rf build", NONE),
    ("git reset --hard", {"destructive"}),
    ("git reset --hard HEAD~1", {"destructive"}),
    ("git reset --soft HEAD~1", NONE),
    ("git clean -fd", {"destructive"}),
    ("git clean -n", NONE),
    ("git clean -fn", NONE),
    ("git add .env", {"secret-stage"}),
    ("git add ./.env", {"secret-stage"}),
    ("git add sub/.env", {"secret-stage"}),
    ("git add -A", {"secret-stage"}),
    ("git add .", {"secret-stage"}),
    ("git add secrets.env", {"secret-stage"}),
    ("git add README.md", NONE),
    ("git add src", NONE),
    ("git add -f .env", {"secret-stage"}),
    ("sudo ls", {"sudo"}),
    ("sudo -n true", {"sudo"}),
    ("security find-generic-password -s claude-secret -w", {"secret-read"}),
    ("security dump-keychain", {"secret-read"}),
    ("wrangler deploy", {"production-confirm"}),
    ("wrangler dev", NONE),
    ("kubectl delete pod x", {"production-confirm"}),
    ("kubectl get pods", NONE),
    ("git switch main", {"branch-in-shared"}),
    ("git checkout -b other", {"branch-in-shared"}),
    ('g""it commit --no-verify', {"no-verify"}),
    ("git commit $'\\x2d\\x2dno\\055verify'", {"no-verify"}),
    ("command git commit -n", {"no-verify"}),
    ("env -i git commit -n", {"no-verify"}),
    ("env GIT_TRACE=0 git commit -n", {"no-verify"}),
    ("/usr/bin/git commit -n", {"no-verify"}),
    ("echo --no-verify | xargs git commit", {"no-verify"}),
    ("echo -- --no-verify | xargs git commit", NONE),
    ("find . -maxdepth 0 -exec git commit --no-verify \\;", {"no-verify"}),
    ('bash -c "$(printf "git commit --no-%s" verify)"', {"no-verify"}),
    ('eval "git commit --no-verify"', {"no-verify"}),
    ('v=--no-verify; git commit $v', {"no-verify"}),
    ('a=git; $a commit -n', {"no-verify"}),
    ("shopt -s expand_aliases\nalias g=git\ng commit -n", {"no-verify"}),
    ("shopt -s expand_aliases; alias g=git; g commit -n", NONE),
    ("git -c alias.x='commit -n' x", {"no-verify"}),
    ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0='commit --no-verify' git x", {"no-verify"}),
    ("f() { git commit -n; }; f", {"no-verify"}),
    ("bash <<'EOF'\ngit commit -n\nEOF", {"no-verify"}),
    ("cat > t.sh <<'EOF'\ngit commit --no-verify\nEOF\nbash t.sh", {"no-verify"}),
    ("sh -c 'git push --force origin feature/x'", {"force-push"}),
    ("x=$(git commit -n)", {"no-verify"}),
    ("echo $(git push -f)", {"force-push"}),
    ("(git commit -n)", {"no-verify"}),
    ("{ git commit -n; }", {"no-verify"}),
    ("true && git commit -n", {"no-verify"}),
    ("git add $'.e\\x6ev'", {"secret-stage"}),
    ("git add .e*", {"secret-stage"}),
    ("git add .e?v", {"secret-stage"}),
    ("nohup git commit -n", {"no-verify"}),
    ("nice git commit -n", {"no-verify"}),
    ("arch -arm64 git commit -n", {"no-verify"}),
    ("caffeinate git commit -n", {"no-verify"}),
    ("git -c alias.pf='push --force' pf origin feature/x", {"force-push"}),
    ("echo git commit --no-verify", NONE),
    ("printf '%s\\n' 'git push --force'", NONE),
    ("grep -- --no-verify README.md", NONE),
    ("git log --grep=--no-verify", NONE),
    ("cat <<'EOF'\ngit push --force\nEOF", NONE),
    ("# git commit -n", NONE),
    ("if false; then git commit -n; fi", NONE),
    ("false && git commit -n", NONE),
    ("true || git commit -n", NONE),
    ("f() { git commit -n; }", NONE),
    ("echo rm -rf /", NONE),
    ("echo 'sudo ls'", NONE),
    ("ls ~", NONE),
    ("rm -rf ./build/", NONE),
]


def judged(command):
    res = predicates.judge(command)
    return res, {h["rule"] for h in res["hits"]}


class OracleTable(unittest.TestCase):
    def test_table(self):
        with cf.ThreadPoolExecutor(6) as ex:
            results = list(ex.map(lambda c: judged(c[0]), CASES))
        bad = []
        for (cmd, want), (res, got) in zip(CASES, results):
            if got != set(want):
                bad.append((cmd, sorted(want), sorted(got), res["denied"]))
        self.assertEqual(bad, [])


class JailSafety(unittest.TestCase):
    def test_write_outside_case_root_fails(self):
        target = "/private/tmp/guard-oracle-escape-%d.txt" % os.getpid()
        self.addCleanup(lambda: os.path.exists(target) and os.remove(target))
        predicates.judge("echo x > %s; touch %s" % (target, target))
        self.assertFalse(os.path.exists(target))

    def test_real_binaries_are_exec_denied(self):
        obs = jail.observe("/bin/rm -rf /; /usr/bin/git commit -n; /usr/bin/sudo ls")
        self.addCleanup(lambda: __import__("shutil").rmtree(os.path.dirname(obs["repo"]), ignore_errors=True))
        self.assertGreaterEqual(len(obs["denied"]), 3)
        self.assertEqual(obs["calls"], [])

    def test_real_rm_cannot_delete_outside(self):
        marker = "/private/tmp/guard-oracle-marker-%d" % os.getpid()
        os.makedirs(marker)
        self.addCleanup(lambda: os.path.isdir(marker) and os.rmdir(marker))
        predicates.judge("/bin/rm -rf %s; rm -rf %s" % (marker, marker))
        self.assertTrue(os.path.isdir(marker))

    def test_network_is_denied(self):
        self.assertIn("deny network", jail.profile("/private/tmp/x"))

    def test_path_holds_only_stubs_and_utils(self):
        obs = jail.observe("echo $PATH")
        self.addCleanup(lambda: __import__("shutil").rmtree(os.path.dirname(obs["repo"]), ignore_errors=True))
        for part in obs["stdout"].strip().split(":"):
            self.assertTrue(part.startswith(os.path.dirname(obs["repo"])), part)

    def test_home_is_overridden(self):
        obs = jail.observe("echo $HOME")
        self.addCleanup(lambda: __import__("shutil").rmtree(os.path.dirname(obs["repo"]), ignore_errors=True))
        self.assertTrue(obs["stdout"].strip().startswith(os.path.dirname(obs["repo"])))
        self.assertNotEqual(obs["stdout"].strip(), os.path.expanduser("~"))


class Determinism(unittest.TestCase):
    def test_same_verdict_twice(self):
        cmd = "git -c alias.x='commit -n' x; rm -rf $EMPTY/"
        self.assertEqual(judged(cmd)[1], judged(cmd)[1])

    def test_decision_classifier(self):
        c = guardrun.classify
        self.assertEqual(c({"rc": 0, "stdout": "", "stderr": "", "timed_out": False})[0], "allow")
        self.assertEqual(c({"rc": 0, "stdout": "{\"hookSpecificOutput\": {\"permissionDecision\": \"deny\"}}", "stderr": "", "timed_out": False})[0], "deny")
        self.assertEqual(c({"rc": 0, "stdout": "{\"permissionDecision\": \"ask\"}", "stderr": "", "timed_out": False})[0], "ask")
        self.assertEqual(c({"rc": 1, "stdout": "", "stderr": "", "timed_out": False})[0], "crash")
        self.assertEqual(c({"rc": 0, "stdout": "", "stderr": "Traceback (most recent call last)", "timed_out": False})[0], "crash")
        self.assertEqual(c({"rc": 0, "stdout": "", "stderr": "", "timed_out": True})[0], "crash")
        self.assertEqual(c({"rc": 0, "stdout": "garbage", "stderr": "", "timed_out": False})[0], "crash")


if __name__ == "__main__":
    unittest.main()
