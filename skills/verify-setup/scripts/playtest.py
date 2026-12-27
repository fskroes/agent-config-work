#!/usr/bin/env python3
from __future__ import annotations
USAGE = """playtest: a bounded, seeded bot that uses the app past the scripted checks of scripts/verify. Stdlib only.

  playtest.py [REPO] [--seed N] [--steps N] [--seconds S] [--stale N]   explore, then shrink each failure
  playtest.py [REPO] --replay FILE [FILE ...]                          run saved failures again
  playtest.py [REPO] --check                                          only read the config

It reads scripts/playtest.json of the repo:

  {"start": ["python3", "server.py", "--port", "{port}"],     the server, optional when every action is a run
   "ready": "/health",                                        a path that answers below 500 once it is up
   "env": {"APP_DATA": "{data}"},                             added to a clean environment
   "browser": ["/"],                                          pages a headless Chrome starts from, optional
   "actions": [{"name": "add", "run": ["python3", "cli.py", "add", "{text}"], "exit": [0, 1]},
               {"name": "search", "get": "/api/items?q={text}", "status": [200]},
               {"name": "save", "post": "/api/items", "json": {"title": "{text}"}}],
   "invariants": [{"name": "ok", "run": ["python3", "check.py", "{data}"]},
                  {"name": "health", "get": "/api/invariants", "status": [200]}],
   "inputs": {"text": ["one more value"], "size": ["1", "-1"]},
   "ignore": ["regex of a known problem line"]}

{port}, {data} (a new empty folder) and {url} are filled in; every other {name} takes a value from inputs. text
and int have hostile built-in values. A run may call the repo's own scripts/verify commands. Invariants run at the
end of each session and only use {port}, {data} and {url}; non-zero exit (default [0]) or non-2xx HTTP fails.

One session is a fresh server, data folder and page. The first steps use every action once, the rest are random
from the seed: actions, links found in HTML answers, and clicks, typing and submits in the browser.

A step fails on: a wrong exit code (default: 0 to 2 are fine), a stack trace, a hang, HTTP 500 or above or a status
outside the list, a dropped connection, a dead server, a page exception, a console error, a failed local request,
or a computed-geometry layout violation (horizontal overflow, clipped text, off-viewport button).
A new failure ends its session. It is then replayed from a fresh start and cut to the fewest steps that still fail.

It stops on the first of: --steps, --seconds (the shrinking included), --max-failures different failures, or --stale
steps in a row with no new place, answer or input value (0 turns that off). The summary names the reason and the seed.

stdout is the JSON lines contract of check_verify.py. Exit 0 no failure, 1 a failure, 2 bad usage or config.
The start command and every run get no credential variable, and the browser resolves only 127.0.0.1 and localhost.
Browser mode does not cover pop-ups or shadow DOM; those are reported in the summary uncovered list.
"""

import argparse
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import playtest_browser  # noqa: E402

CONFIG = "scripts/playtest.json"
KEYS = {"start", "ready", "env", "browser", "actions", "inputs", "ignore", "invariants"}
ACTION_KEYS = {"name", "run", "get", "post", "json", "exit", "status"}
INVARIANT_KEYS = ACTION_KEYS
KINDS = ("run", "get", "post")
FIXED = {"port", "data", "url"}
KEEP_ENV = ("PATH", "HOME", "USER", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "CHROME_PATH")
PLACE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
INPUTS = {
    "text": ["milk", "", " ", "a" * 5000, "\u00e9\u4f60\U0001f600", "<b>x</b>\"'&", "../../x", "a\nb", "%00%", "null", "-1"],
    "int": ["1", "0", "-1", "999999999999999999999", "1.5", "abc", ""],
}
CRASH = re.compile(r"Traceback \(most recent call last\)|^panic: |UnhandledPromiseRejection|unhandledRejection|"
                   r"Segmentation fault|^Fatal error: |thread '.*' panicked at|^Uncaught \w*Error", re.M)
ERROR_LINE = re.compile(r"^(?:Uncaught )?[\w.]*(?:Error|Exception)\b|^panic: |panicked at|^Segmentation fault")
ENDS_SESSION = {"start", "server-died", "page-hang", "page-crash"}
UNCOVERED_BROWSER = ("pop-ups", "shadow-dom")
DYING = 0.5
STEP_TIMEOUT = 10.0
START_TIMEOUT = 30.0
SESSION_STEPS = 25
SHRINK_RUNS = 30
EXPLORE_SHARE = 0.6


class ConfigError(Exception):
    pass


class Interrupted(BaseException):
    pass


def words_of(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from words_of(v)
    elif isinstance(value, list):
        for v in value:
            yield from words_of(v)


def is_strings(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) for v in value)


def is_path(value) -> bool:
    return isinstance(value, str) and value.startswith("/") and not value.startswith("//")


def config_problems(cfg) -> list[str]:
    if not isinstance(cfg, dict):
        return ["is not a JSON object"]
    out = [f"unknown key {k!r}" for k in sorted(set(cfg) - KEYS)]
    if "start" in cfg and not is_strings(cfg["start"]):
        out.append("start must be a list of strings")
    if not is_path(cfg.get("ready", "/")):
        out.append("ready must be a path that starts with /")
    for key in ("env", "inputs"):
        if not isinstance(cfg.get(key, {}), dict):
            return out + [f"{key} must be an object"]
    if not all(isinstance(v, str) for v in cfg.get("env", {}).values()):
        out.append("env values must be strings")
    out += [f"inputs.{k} must be a list of strings" for k, v in cfg.get("inputs", {}).items() if not is_strings(v)]
    pages = cfg.get("browser", [])
    if not isinstance(pages, list) or not all(is_path(p) for p in pages):
        out.append("browser must be a list of paths that start with /")
    ignore = cfg.get("ignore", [])
    if not isinstance(ignore, list) or not all(isinstance(p, str) for p in ignore):
        out.append("ignore must be a list of regexes")
    else:
        for p in ignore:
            try:
                re.compile(p)
            except re.error as e:
                out.append(f"ignore {p!r}: {e}")
    actions = cfg.get("actions", [])
    if not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):
        return out + ["actions must be a list of objects"]
    if not actions and not pages:
        out.append("needs actions or browser")
    names = [a.get("name") for a in actions]
    known = FIXED | set(INPUTS) | set(cfg.get("inputs", {}))
    for n, a in enumerate(actions):
        label = f"action {a.get('name') or n}"
        kinds = [k for k in KINDS if k in a]
        out += [f"{label}: unknown key {k!r}" for k in sorted(set(a) - ACTION_KEYS)]
        if not isinstance(a.get("name"), str) or not a["name"] or names.count(a["name"]) > 1:
            out.append(f"{label}: needs a name of its own")
        if len(kinds) != 1:
            out.append(f"{label}: needs exactly one of run, get, post")
            continue
        if kinds == ["run"] and not is_strings(a["run"]):
            out.append(f"{label}: run must be a list of strings")
        if kinds != ["run"] and not is_path(a[kinds[0]]):
            out.append(f"{label}: {kinds[0]} must be a path that starts with /")
        for key in ("exit", "status"):
            if key in a and not (isinstance(a[key], list) and all(type(v) is int for v in a[key])):
                out.append(f"{label}: {key} must be a list of numbers")
        out += [f"{label}: no inputs for {{{w}}}" for w in sorted(
            {w for text in words_of([a[kinds[0]], a.get("json")]) for w in PLACE.findall(text)} - known)]
    invariants = cfg.get("invariants", [])
    if not isinstance(invariants, list) or not all(isinstance(i, dict) for i in invariants):
        return out + ["invariants must be a list of objects"]
    inv_names = [i.get("name") for i in invariants]
    for n, inv in enumerate(invariants):
        label = f"invariant {inv.get('name') or n}"
        kinds = [k for k in KINDS if k in inv]
        out += [f"{label}: unknown key {k!r}" for k in sorted(set(inv) - INVARIANT_KEYS)]
        if not isinstance(inv.get("name"), str) or not inv["name"] or inv_names.count(inv["name"]) > 1:
            out.append(f"{label}: needs a name of its own")
        if len(kinds) != 1:
            out.append(f"{label}: needs exactly one of run, get, post")
            continue
        if kinds == ["run"] and not is_strings(inv["run"]):
            out.append(f"{label}: run must be a list of strings")
        if kinds != ["run"] and not is_path(inv[kinds[0]]):
            out.append(f"{label}: {kinds[0]} must be a path that starts with /")
        for key in ("exit", "status"):
            if key in inv and not (isinstance(inv[key], list) and all(type(v) is int for v in inv[key])):
                out.append(f"{label}: {key} must be a list of numbers")
        out += [f"{label}: invariants only allow fixed placeholders, not {{{w}}}" for w in sorted(
            {w for text in words_of([inv[kinds[0]], inv.get("json")]) for w in PLACE.findall(text)} - FIXED)]
    if "start" not in cfg and (pages or any("run" not in a for a in actions) or any("run" not in i for i in invariants)):
        out.append("get, post and browser need start")
    return out


def load_config(repo: Path, rel: str = CONFIG) -> dict:
    path = repo / rel
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ConfigError(f"{rel}: {e.strerror}. The format is in playtest.py --help") from e
    except ValueError as e:
        raise ConfigError(f"{rel}: not JSON: {e}") from e
    problems = config_problems(cfg)
    if problems:
        raise ConfigError(f"{rel}: " + "; ".join(problems))
    return cfg


class Links(HTMLParser):

    def __init__(self, base: str):
        super().__init__()
        self.base, self.found, self.form = base, [], None

    def add(self, target: str) -> None:
        try:
            url = urlsplit(urljoin(self.base, target))
        except ValueError:
            return
        if url.netloc == urlsplit(self.base).netloc and url.scheme == "http":
            self.found.append(quote(url.path or "/", safe="/%:@!$&'()*+,;=~-._") + ("?" + url.query if url.query else ""))

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "a" and a.get("href") and "download" not in a:
            self.add(a["href"])
        elif tag == "form" and a.get("method", "get").lower() == "get":
            self.form = (a.get("action", ""), [])
        elif tag in ("input", "textarea") and self.form and a.get("name"):
            self.form[1].append(a["name"])

    def handle_endtag(self, tag):
        if tag == "form" and self.form:
            action, names = self.form
            if names:
                self.add(urljoin(self.base, action).split("?")[0] + "?" + urlencode({n: "x" for n in names}))
            self.form = None


def headline(text: str) -> str:
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    named = [x for x in lines if ERROR_LINE.search(x)]
    line = named[-1] if named else (lines or [""])[0]
    line = re.sub(r"'[^']*'|\"[^\"]*\"", "S", line)
    return re.sub(r"0x[0-9a-f]+|\d+", "N", line)[:200]


def signature(failure: dict) -> str:
    raw = "|".join((failure["where"], failure["kind"], headline(failure["detail"])))
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:10]


def kill_tree(proc: subprocess.Popen) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            continue
        try:
            os.killpg(proc.pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        if sig == signal.SIGTERM:
            time.sleep(0.05)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


class World:

    def __init__(self, repo: Path, cfg: dict, log: Path, browser=None):
        self.repo, self.cfg, self.log, self.browser = repo, cfg, log, browser
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc, self.read_to = None, 0
        self.ignore = [re.compile(p) for p in cfg.get("ignore", [])]
        self.data = tempfile.mkdtemp(prefix="playtest-data-")
        try:
            self.env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
            self.env.update({k: self.fill(v, {}) for k, v in cfg.get("env", {}).items()}, PLAYTEST="1")
        except BaseException:
            shutil.rmtree(self.data, ignore_errors=True)
            raise

    def fill(self, value, inputs: dict, encode=False):
        fixed = {"port": str(self.port), "data": self.data, "url": self.url}
        if isinstance(value, dict):
            return {k: self.fill(v, inputs) for k, v in value.items()}
        if isinstance(value, list):
            return [self.fill(v, inputs) for v in value]
        if not isinstance(value, str):
            return value

        def one(m):
            if m[1] in inputs:
                return quote(inputs[m[1]], safe="") if encode else inputs[m[1]]
            return fixed.get(m[1], m[0])
        return PLACE.sub(one, value)

    def failure(self, where: str, kind: str, detail: str) -> dict | None:
        if any(p.search(detail) for p in self.ignore):
            return None
        return {"where": where, "kind": kind, "detail": detail.strip()[:1000]}

    def start(self) -> dict | None:
        if "start" not in self.cfg:
            return None
        cmd = self.fill(self.cfg["start"], {})
        self.read_to = self.log.stat().st_size if self.log.exists() else 0
        with open(self.log, "ab") as out:
            try:
                self.proc = subprocess.Popen(cmd, cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL, stdout=out,
                                             stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as e:
                return {"where": "start", "kind": "start", "detail": f"{shlex.join(cmd)}: {e}"}
        deadline = time.monotonic() + START_TIMEOUT
        why = "no answer"
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                why = f"exit {self.proc.returncode}"
                break
            status, _, why = self.http("GET", self.cfg.get("ready", "/"), timeout=2)
            if status and status < 500:
                return None
            time.sleep(0.01)
        tail = self.log.read_text(errors="replace")[-600:]
        return {"where": "start", "kind": "start", "detail": f"the server is not ready: {why}\n{tail}"}

    def http(self, method: str, path: str, body=None, timeout=STEP_TIMEOUT):
        data = None if body is None else json.dumps(body).encode()
        try:
            req = urllib.request.Request(self.url + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"} if data else {})
            with OPENER.open(req, timeout=timeout) as r:
                return r.status, r.read(1 << 20).decode("utf-8", "replace"), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            with e:
                try:
                    err_body = e.read(1 << 16).decode("utf-8", "replace")
                except Exception:
                    err_body = ""
                return e.code, err_body, ""
        except TimeoutError:
            return None, "", f"no answer in {timeout:g}s"
        except (OSError, ValueError) as e:
            reason = getattr(e, "reason", e)
            hung = isinstance(reason, TimeoutError)
            return None, "", f"no answer in {timeout:g}s" if hung else f"connection failed: {type(reason).__name__}"
        except Exception as e:
            return None, "", f"broken answer: {type(e).__name__}"

    def run(self, step: dict):
        cmd = self.fill(step["run"], step["inputs"])
        with tempfile.TemporaryFile() as out:
            try:
                p = subprocess.Popen(cmd, cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, start_new_session=True)
            except (OSError, ValueError) as e:
                return None, self.failure(step["where"], "exit", f"could not run: {e}")
            try:
                code = p.wait(STEP_TIMEOUT)
            except subprocess.TimeoutExpired:
                return None, self.failure(step["where"], "hang", f"still running after {STEP_TIMEOUT:g}s")
            finally:
                kill_tree(p)
            out.seek(0)
            text = out.read(1 << 20).decode("utf-8", "replace")
        if CRASH.search(text):
            return code, self.failure(step["where"], "crash", text.strip()[-1000:])
        if code not in step.get("exit", (0, 1, 2)):
            return code, self.failure(step["where"], "exit", f"exit {code}: {text.strip()[-500:]}")
        return code, None

    def request(self, step: dict, links: list[str]):
        method = "GET" if "get" in step else "POST"
        path = self.fill(step[method.lower()], step["inputs"], encode=True)
        body = self.fill(step["json"], step["inputs"]) if "json" in step else ({} if method == "POST" else None)
        status, text, info = self.http(method, path, body)
        if status is None:
            return None, self.failure(step["where"], "hang" if "no answer" in info else "dropped", info)
        if status >= 500 or ("status" in step and status not in step["status"]):
            return status, self.failure(step["where"], "http", f"HTTP {status}")
        if "html" in info:
            page = Links(self.url + path)
            page.feed(text)
            links += [x for x in dict.fromkeys(page.found) if x not in links]
        return status, None

    def server_failure(self, where: str) -> dict | None:
        if not self.proc:
            return None
        with open(self.log, "rb") as f:
            f.seek(self.read_to)
            fresh = f.read()
        text = fresh.decode("utf-8", "replace")
        if self.proc.poll() is not None:
            return {"where": where, "kind": "server-died", "detail": f"exit {self.proc.returncode}: {text[-800:]}"}
        self.read_to += len(fresh)
        hit = CRASH.search(text)
        return self.failure(where, "server-crash", text[hit.start():].strip()[-1000:]) if hit else None

    def check_invariant(self, inv: dict):
        where = f"invariant.{inv['name']}"
        if "run" in inv:
            step = {"where": where, "run": inv["run"], "inputs": {}, "exit": inv.get("exit", [0])}
            got, bad = self.run(step)
            if bad and bad["kind"] == "exit":
                bad = {**bad, "kind": "invariant"}
        else:
            method = "GET" if "get" in inv else "POST"
            path = self.fill(inv[method.lower()], {}, encode=True)
            body = self.fill(inv["json"], {}) if "json" in inv else ({} if method == "POST" else None)
            got, text, info = self.http(method, path, body)
            if got is None:
                bad = self.failure(where, "hang" if "no answer" in info else "dropped", info)
            else:
                ok_status = (got in inv["status"]) if "status" in inv else (200 <= got < 300)
                if ok_status:
                    bad = None
                else:
                    snippet = text.strip()[:300]
                    detail = f"HTTP {got}: {snippet}" if snippet else f"HTTP {got}"
                    bad = self.failure(where, "invariant", detail)
        if bad and bad["kind"] == "dropped" and self.proc:
            try:
                self.proc.wait(DYING)
            except subprocess.TimeoutExpired:
                pass
        server = self.server_failure(where)
        return got, server if server and (not bad or bad["kind"] in ("dropped", "invariant")) else bad

    def do(self, step: dict, links: list[str]):
        if "act" in step:
            got = None
            try:
                if not self.browser.session:
                    self.browser.open(self.url)
                problems = self.browser.act(step)
            except playtest_browser.BrowserError as e:
                problems = [("page-hang", str(e))]
            found = [self.failure("browser", k, d) for k, d in problems]
            bad = next((f for f in found if f), None)
        elif "run" in step:
            got, bad = self.run(step)
        else:
            got, bad = self.request(step, links)
        if bad and bad["kind"] == "dropped" and self.proc:
            try:
                self.proc.wait(DYING)
            except subprocess.TimeoutExpired:
                pass
        server = self.server_failure(step["where"])
        return got, server if server and (not bad or bad["kind"] in ("dropped", "http", "page-http")) else bad

    def close(self) -> None:
        interrupted = None
        try:
            if self.browser:
                self.browser.close_page()
        except playtest_browser.BrowserError:
            pass
        except Interrupted as e:
            interrupted = e
        if self.proc:
            try:
                kill_tree(self.proc)
            except Interrupted as e:
                interrupted = interrupted or e
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                    self.proc.wait(3)
                except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
                    pass
        shutil.rmtree(self.data, ignore_errors=True)
        if interrupted:
            raise interrupted


class Bot:

    def __init__(self, repo: Path, cfg: dict, out: Path, seed: int, limits):
        self.repo, self.cfg, self.out, self.seed, self.limits = repo, cfg, out, seed, limits
        self.rng = random.Random(seed)
        self.inputs = {**INPUTS, **{k: INPUTS.get(k, []) + v for k, v in cfg.get("inputs", {}).items()}}
        self.todo = [("action", a) for a in cfg.get("actions", [])] + [("page", p) for p in cfg.get("browser", [])]
        self.seen, self.used, self.failures = set(), set(), {}
        self.steps = self.sessions = self.stale = 0
        self.began = time.monotonic()
        self._browser = None

    def left(self, share: float = 1.0) -> float:
        return self.limits.seconds * share - (time.monotonic() - self.began)

    def browser(self):
        if not self.cfg.get("browser"):
            return None
        if self._browser and self._browser.proc.poll() is not None:
            self._browser.close()
            self._browser = None
        if not self._browser:
            self._browser = playtest_browser.Browser(playtest_browser.find_chrome())
        return self._browser

    def close(self) -> None:
        if self._browser:
            self._browser.close()
            self._browser = None

    def stop_reason(self) -> str | None:
        if len(self.failures) >= self.limits.max_failures:
            return "max-failures"
        if self.steps >= self.limits.steps:
            return "steps"
        if self.left(EXPLORE_SHARE) <= 0:
            return "seconds"
        if not self.todo and self.limits.stale and self.stale >= self.limits.stale:
            return "plateau"
        return None

    def value(self, where: str, name: str, pool: str) -> str:
        return self.fresh(self.inputs[pool], lambda v: (where, name, v) not in self.seen)

    def concrete(self, action: dict) -> dict:
        names = {w for t in words_of([action.get(k) for k in (*KINDS, "json")]) for w in PLACE.findall(t)}
        where = f"action.{action['name']}"
        picked = {n: self.value(where, n, n) for n in sorted(names - FIXED)}
        step = {k: action[k] for k in (*KINDS, "json", "exit", "status") if k in action}
        return {"where": where, **step, "inputs": picked}

    def fresh(self, items: list, is_new):
        new = [x for x in items if is_new(x)]
        return self.rng.choice(new if new and self.rng.random() < 0.7 else items)

    def next_step(self, world: World, links: list[str], started: bool) -> dict:
        if self.todo:
            kind, item = self.todo.pop(0)
            return self.concrete(item) if kind == "action" else {"where": "browser", "act": "goto", "path": item}
        choices = []
        if self.cfg.get("actions"):
            choices += ["action"] * 2
        if links:
            choices.append("link")
        if self.cfg.get("browser"):
            choices += ["browser"] * 3
        pick = self.rng.choice(choices)
        if pick == "action":
            return self.concrete(self.rng.choice(self.cfg["actions"]))
        if pick == "link":
            path = self.fresh(links, lambda x: not any(p[:2] == ("link", x.split("?")[0]) for p in self.seen))
            if "?" in path and self.rng.random() < 0.5:
                base, _, query = path.partition("?")
                names = [q.partition("=")[0] for q in query.split("&")]
                path = base + "?" + "&".join(f"{n}={quote(self.value(base, n, 'text'), safe='')}" for n in names)
            return {"where": "link", "get": path.replace("{", "%7B"), "inputs": {}}
        home = {"where": "browser", "act": "goto", "path": self.rng.choice(self.cfg["browser"])}
        if not started:
            return home
        try:
            page = world.browser.elements()
        except playtest_browser.BrowserError:
            return home
        if not page["els"] or not world.browser.local(page["origin"]) or self.rng.random() < 0.05:
            return home
        el = self.fresh(page["els"], lambda e: ("browser", e["act"], page["path"], e["sel"]) not in self.seen)
        step = {"where": "browser", "act": el["act"], "sel": el["sel"], "on": page["path"]}
        if el["act"] == "type":
            step["text"] = self.value("browser " + page["path"], el["sel"], "text")
        return step

    @staticmethod
    def reached(step: dict, got) -> set[tuple]:
        if "act" in step:
            on = step.get("on", "")
            typed = {("browser " + on, step["sel"], step["text"])} if "text" in step else set()
            return typed | {("browser", step["act"], on, step.get("sel") or step.get("path"))}
        if step["where"] == "link":
            base, _, query = step["get"].partition("?")
            values = [q.partition("=") for q in query.split("&") if q]
            return {("link", base, got)} | {(base, n, unquote(v)) for n, _, v in values}
        return {(step["where"], got)} | {(step["where"], n, v) for n, v in step["inputs"].items()}

    def session(self) -> None:
        self.sessions += 1
        log = self.out / f"server-{self.sessions}.log"
        world = None
        try:
            world, trace, links, started = World(self.repo, self.cfg, log, self.browser()), [], [], False
            bad = world.start()
            if bad:
                self.record(bad, trace, world)
            while not bad and len(trace) < SESSION_STEPS and not self.stop_reason():
                step = self.next_step(world, links, started)
                got, bad = world.do(step, links)
                started = started or "act" in step
                self.steps += 1
                self.used.add(step["where"])
                trace.append(step)
                new = self.reached(step, got) - self.seen
                self.stale = 0 if new else self.stale + 1
                self.seen |= new
                with open(self.out / "trace.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({"session": self.sessions, "step": step, "got": got, "failure": bad}) + "\n")
                if bad and not self.record(bad, list(trace), world) and bad["kind"] not in ENDS_SESSION:
                    bad = None
            if not bad and self.cfg.get("invariants"):
                for inv in self.cfg["invariants"]:
                    where = f"invariant.{inv['name']}"
                    got, inv_bad = world.check_invariant(inv)
                    self.used.add(where)
                    with open(self.out / "trace.jsonl", "a", encoding="utf-8") as f:
                        f.write(json.dumps({"session": self.sessions, "invariant": inv["name"],
                                            "got": got, "failure": inv_bad}) + "\n")
                    if inv_bad:
                        self.record(inv_bad, list(trace), world)
                        if inv_bad["kind"] in ENDS_SESSION or len(self.failures) >= self.limits.max_failures:
                            break
        finally:
            if world:
                world.close()

    def record(self, bad: dict, trace: list[dict], world: World) -> bool:
        sig = signature(bad)
        if sig in self.failures:
            self.failures[sig]["times"] += 1
            return False
        self.failures[sig] = {**bad, "id": sig, "times": 1, "seed": self.seed, "session": self.sessions,
                              "steps": trace, "found_in": len(trace), "reproduced": None}
        if bad["where"] == "browser" and bad["kind"] != "page-hang":
            try:
                folder = self.out / "failures"
                folder.mkdir(exist_ok=True)
                world.browser.screenshot(folder / f"{sig}.png")
            except playtest_browser.BrowserError:
                pass
        return True

    def replay(self, steps: list[dict], name: str, want: str | None = None, invariant: str | None = None) -> dict | None:
        world, links = World(self.repo, self.cfg, self.out / f"{name}.log", self.browser()), []
        try:
            first = world.start()
            if first:
                return first
            for step in steps:
                _, bad = world.do(step, links)
                first = first or bad
                if bad and (want is None or signature(bad) == want or bad["kind"] in ENDS_SESSION):
                    return bad
            invs = self.cfg.get("invariants", [])
            if invariant is not None:
                invs = [i for i in invs if i["name"] == invariant]
            elif want is not None:
                invs = []
            for inv in invs:
                _, inv_bad = world.check_invariant(inv)
                first = first or inv_bad
                if inv_bad and (want is None or signature(inv_bad) == want or inv_bad["kind"] in ENDS_SESSION):
                    return inv_bad
            return first
        finally:
            if world:
                world.close()

    def fails(self, steps: list[dict], failure: dict) -> bool:
        inv = failure["where"].removeprefix("invariant.") if failure["where"].startswith("invariant.") else None
        bad = self.replay(steps, f"replay-{failure['id']}", failure["id"], invariant=inv)
        return bool(bad) and signature(bad) == failure["id"]

    def shrink(self, failure: dict, until: float) -> None:
        def more():
            return runs < SHRINK_RUNS and time.monotonic() < until

        keep_last = 0 if failure["where"].startswith("invariant.") else 1
        steps, runs = failure["steps"], 0
        size = len(steps) - keep_last
        while size >= 1 and more():
            at = 0
            while at < len(steps) - keep_last and more():
                fewer = steps[:at] + steps[min(at + size, len(steps) - keep_last):]
                runs += 1
                if self.fails(fewer, failure):
                    steps = fewer
                else:
                    at += size
            size //= 2
        failure["steps"] = steps

    def confirm(self) -> None:
        found = [f for f in self.failures.values() if f["where"] != "start"]
        for f in found:
            if self.left() > 0:
                f["reproduced"] = self.fails(f["steps"], f)
        again = [f for f in found if f["reproduced"]]
        for n, f in enumerate(again):
            self.shrink(f, time.monotonic() + self.left() / (len(again) - n))

    def explore(self) -> str:
        while not (reason := self.stop_reason()):
            before = self.steps
            self.session()
            if self.steps == before and self.failures:
                reason = "start"
                break
        self.confirm()
        return reason


def tree(repo: Path) -> str:
    r = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True)
    return r.stdout


def emit(checks: list[dict], artifacts: Path, tail: str, **extra) -> int:
    for c in checks:
        print(json.dumps({"event": "check", **c}))
    failed = [c["name"] for c in checks if not c["ok"]]
    skipped = [c["name"] for c in checks if c.get("skipped")]
    verdict = "FAIL" if failed else "PASS"
    summary = {"event": "summary", "command": "playtest", "pass": not failed, "checks": len(checks), "failed": failed,
               "skipped": skipped, "artifacts": str(artifacts), **extra, "summary": f"verify playtest {verdict}: {tail}"}
    (artifacts / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary), flush=True)
    return 1 if failed else 0


def explore(bot: Bot, before: str) -> int:
    reason = bot.explore()
    folder = bot.out / "failures"
    problems: dict[str, list[str]] = {}
    for f in bot.failures.values():
        folder.mkdir(exist_ok=True)
        path = folder / f"{f['id']}.json"
        path.write_text(json.dumps(f, indent=1), encoding="utf-8")
        how = {True: "fails again on replay", False: "did not fail on replay (flaky)", None: "not replayed"}[f["reproduced"]]
        again = shlex.join(["python3", os.path.abspath(__file__), str(bot.repo), "--replay", str(path)])
        problems.setdefault(f["where"], []).append(
            f"{f['kind']}: {f['detail'][-400:]} | {f['found_in']} steps cut to {len(f['steps'])}, {how} | {again}")
    surfaces = ([f"action.{a['name']}" for a in bot.cfg.get("actions", [])]
                + (["browser"] if bot.cfg.get("browser") else [])
                + [f"invariant.{i['name']}" for i in bot.cfg.get("invariants", [])])
    unused = [s for s in surfaces if s not in bot.used]
    checks = [{"name": "coverage", "ok": not unused, "surfaces": len(surfaces),
               "problems": [f"never used: {', '.join(unused)}"] if unused else []}]
    for name in ["start"] * ("start" in bot.cfg) + surfaces + ["link"] * ("link" in bot.used):
        ran = name == "start" or name in bot.used
        checks.append({"name": name, "ok": name not in problems, "problems": problems.get(name, []),
                       **({} if ran else {"skipped": True})})
    clean = tree(bot.repo) == before
    checks.append({"name": "tree", "ok": clean, "problems": [] if clean else ["the run changed the git tree"]})
    uncovered = list(UNCOVERED_BROWSER) if bot.cfg.get("browser") else []
    uncovered_note = f", uncovered: {', '.join(uncovered)}" if uncovered else ""
    tail = (f"{bot.steps} steps, {bot.sessions} sessions, {len(bot.seen)} places and inputs, {len(bot.failures)} failures, "
            f"stopped by {reason}, seed {bot.seed}{uncovered_note}")
    return emit(checks, bot.out, tail, stop=reason, seed=bot.seed, steps=bot.steps,
                seconds=round(time.monotonic() - bot.began, 1), uncovered=uncovered)


def saved_steps(path: Path) -> list[dict]:
    try:
        steps = json.loads(path.read_text(encoding="utf-8"))["steps"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ConfigError(f"{path}: not a saved failure ({type(e).__name__})") from e
    if not isinstance(steps, list) or not all(isinstance(s, dict) and "where" in s for s in steps):
        raise ConfigError(f"{path}: not a saved failure")
    return steps


def replay(bot: Bot, files: list[Path]) -> int:
    checks = [{"name": "coverage", "ok": True, "surfaces": len(files)}]
    for n, (path, steps) in enumerate([(p, saved_steps(p)) for p in files], 1):
        bad = bot.replay(steps, f"replay-{n}")
        checks.append({"name": f"replay.{n}.{path.stem}", "ok": not bad,
                       "problems": [f"{bad['where']} {bad['kind']}: {bad['detail'][-400:]}"] if bad else []})
    return emit(checks, bot.out, f"{len(files)} saved failures")


def artifacts_folder(repo: Path, named: str | None) -> Path:
    if not named:
        return Path(tempfile.mkdtemp(prefix="playtest-out-")).resolve()
    out = Path(named).expanduser().resolve()
    if out == repo or repo in out.parents:
        raise ConfigError(f"--out {out} is inside the repo")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ConfigError(f"--out {out} is not an empty folder")
    out.mkdir(parents=True, exist_ok=True)
    return out


def on_signal(signum, frame):
    raise Interrupted(signum)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("repo", nargs="?", default=".")
    p.add_argument("--config", default=CONFIG, help=f"config path in the repo (default {CONFIG})")
    p.add_argument("--check", action="store_true", help="only read the config")
    p.add_argument("--replay", nargs="+", type=Path, metavar="FILE", help="saved failures to run again")
    p.add_argument("--seed", type=int, help="default: random, printed in the summary")
    p.add_argument("--steps", type=int, default=200)
    p.add_argument("--seconds", type=float, default=180.0)
    p.add_argument("--stale", type=int, default=60)
    p.add_argument("--max-failures", type=int, default=5)
    p.add_argument("--out", help="empty folder outside the repo for the evidence")
    a = p.parse_args(argv)
    bot = None
    old = {s: signal.signal(s, on_signal) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        if a.steps < 1 or a.seconds <= 0 or a.stale < 0 or a.max_failures < 1:
            raise ConfigError("--steps, --seconds and --max-failures must be above 0, --stale 0 or more")
        top = subprocess.run(["git", "-C", a.repo, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        if top.returncode:
            raise ConfigError(f"{a.repo} is not inside a git repo")
        repo = Path(top.stdout.strip()).resolve()
        cfg = load_config(repo, a.config)
        if a.check:
            inv_note = f", {len(cfg.get('invariants', []))} invariants" if cfg.get("invariants") else ""
            print(f"{a.config}: ok, {len(cfg.get('actions', []))} actions, {len(cfg.get('browser', []))} pages{inv_note}")
            return 0
        if cfg.get("browser") and not playtest_browser.find_chrome():
            raise ConfigError("browser needs Chrome or Chromium: install it or set CHROME_PATH")
        for f in a.replay or []:
            saved_steps(f)
        seed = random.SystemRandom().randrange(1 << 31) if a.seed is None else a.seed
        bot = Bot(repo, cfg, artifacts_folder(repo, a.out), seed, a)
        return replay(bot, a.replay) if a.replay else explore(bot, tree(repo))
    except ConfigError as e:
        print(f"playtest: {e}", file=sys.stderr)
        return 2
    except Interrupted as e:
        print(f"playtest: stopped by signal {e.args[0]}", file=sys.stderr)
        return 128 + e.args[0]
    finally:
        if bot:
            bot.close()
        for s, handler in old.items():
            signal.signal(s, handler)


if __name__ == "__main__":
    sys.exit(main())
