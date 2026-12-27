from __future__ import annotations

import base64
import json
import os
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

CANDIDATES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "google-chrome", "google-chrome-stable",
              "chromium", "chromium-browser")
SETTLE = 0.15
SETTLE_QUIET = 0.08
SETTLE_MAX = 2.0
LOAD_TIMEOUT = 5.0
LOCAL_HOSTS = frozenset(("127.0.0.1", "localhost"))

TIMER_JS = r"""(() => {
  const origSet = window.setTimeout, origClear = window.clearTimeout;
  const live = new Set();
  window.__ptPending = () => live.size;
  window.setTimeout = function(fn, delay, ...args) {
    const ms = Number(delay) || 0;
    if (typeof fn !== 'function' || ms > 1500) return origSet.call(this, fn, delay, ...args);
    let id;
    const wrapped = function() {
      live.delete(id);
      return fn.apply(this, args);
    };
    id = origSet.call(this, wrapped, ms);
    live.add(id);
    return id;
  };
  window.clearTimeout = function(id) {
    live.delete(id);
    return origClear.call(this, id);
  };
})();"""

PAGE_JS = r"""(() => {
  const path = (el) => {
    const parts = [];
    for (; el && el.nodeType === 1 && el !== document.documentElement; el = el.parentElement) {
      if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1) {
        parts.unshift('#' + CSS.escape(el.id));
        break;
      }
      const same = [...el.parentElement.children].filter((x) => x.tagName === el.tagName);
      parts.unshift(el.tagName.toLowerCase() + ':nth-of-type(' + (same.indexOf(el) + 1) + ')');
    }
    return parts.join('>');
  };
  const sameLocal = (href) => {
    try {
      const u = new URL(href, location.href);
      const local = (h) => h === location.hostname || h === '127.0.0.1' || h === 'localhost';
      return u.protocol === location.protocol && u.port === location.port && local(u.hostname);
    } catch { return false; }
  };
  const out = [];
  for (const el of document.querySelectorAll('a[href],button,input,select,textarea,form,summary,[role=button]')) {
    const box = el.getBoundingClientRect();
    if (el.disabled || el.type === 'hidden' || el.type === 'file' || (!box.width && !box.height)) continue;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a' && (!sameLocal(el.href) || el.hasAttribute('download'))) continue;
    const typed = tag === 'textarea' || tag === 'select'
      || (tag === 'input' && !['button', 'submit', 'reset', 'checkbox', 'radio', 'image'].includes(el.type));
    out.push({sel: path(el), act: tag === 'form' ? 'submit' : typed ? 'type' : 'click'});
  }
  return {path: location.pathname, origin: location.origin, els: out.slice(0, 200)};
})()"""

ACT_JS = r"""((step) => {
  const el = document.querySelector(step.sel);
  if (!el) return 'missing';
  if (step.act === 'submit') { el.requestSubmit(); return 'done'; }
  if (step.act === 'click') { el.click(); return 'done'; }
  if (el.tagName === 'SELECT') {
    el.selectedIndex = step.text.length % Math.max(el.options.length, 1);
  } else {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, step.text);
  }
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  return 'done';
})"""

LAYOUT_JS = r"""(() => {
  if (!document.body || (location.protocol !== 'http:' && location.protocol !== 'https:')) return [];
  const vw = window.innerWidth, vh = window.innerHeight;
  if (!vw || !vh) return [];
  const path = (el) => {
    const parts = [];
    for (; el && el.nodeType === 1 && el !== document.documentElement; el = el.parentElement) {
      if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1) {
        parts.unshift('#' + CSS.escape(el.id));
        break;
      }
      const same = [...el.parentElement.children].filter((x) => x.tagName === el.tagName);
      parts.unshift(el.tagName.toLowerCase() + ':nth-of-type(' + (same.indexOf(el) + 1) + ')');
    }
    return parts.join('>');
  };
  const isSrOnly = (s, r) => (
    (r.width <= 1 && r.height <= 1)
    || s.clip === 'rect(0px, 0px, 0px, 0px)'
    || (s.clipPath && s.clipPath.startsWith('inset(50%'))
  );
  const hiddenByAncestor = (el) => {
    for (let p = el.parentElement; p && p !== document.documentElement; p = p.parentElement) {
      const ps = getComputedStyle(p);
      if (ps.display === 'none' || ps.visibility === 'hidden' || parseFloat(ps.opacity) === 0) return true;
      const pr = p.getBoundingClientRect();
      if ((ps.overflowX === 'hidden' || ps.overflowX === 'clip') && pr.width <= 1) return true;
      if ((ps.overflowY === 'hidden' || ps.overflowY === 'clip') && pr.height <= 1) return true;
    }
    return false;
  };
  const out = [];
  const doc = document.documentElement;
  if (doc && doc.scrollWidth > vw + 1) {
    out.push(['layout-overflow', 'horizontal overflow on ' + location.pathname
      + ': scrollWidth ' + doc.scrollWidth + ' > innerWidth ' + vw]);
  }
  const skipClip = new Set(['INPUT', 'TEXTAREA', 'SELECT', 'OPTION', 'SCRIPT', 'STYLE',
    'NOSCRIPT', 'SVG', 'CANVAS', 'IMG', 'VIDEO', 'AUDIO', 'IFRAME']);
  let clipped = null;
  for (const el of document.body.querySelectorAll('*')) {
    if (skipClip.has(el.tagName)) continue;
    const s = getComputedStyle(el);
    const clipX = (s.overflowX === 'hidden' || s.overflowX === 'clip') && s.textOverflow !== 'ellipsis';
    const clipY = (s.overflowY === 'hidden' || s.overflowY === 'clip')
      && (!s.webkitLineClamp || s.webkitLineClamp === 'none');
    if (!clipX && !clipY) continue;
    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) continue;
    const r = el.getBoundingClientRect();
    if (isSrOnly(s, r) || el.clientWidth <= 1 || el.clientHeight <= 1 || hiddenByAncestor(el)) continue;
    if (!((el.innerText || '').trim())) continue;
    if ((clipX && el.scrollWidth > el.clientWidth + 2) || (clipY && el.scrollHeight > el.clientHeight + 2)) {
      clipped = el;
    }
  }
  if (clipped) {
    out.push(['layout-clipped', 'clipped text on ' + location.pathname + ' at ' + path(clipped)
      + ' (' + clipped.scrollWidth + 'x' + clipped.scrollHeight + ' > '
      + clipped.clientWidth + 'x' + clipped.clientHeight + ')']);
  }
  const scrollAxes = (el) => {
    let x = false, y = false;
    for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const ps = getComputedStyle(p);
      if (ps.overflowX === 'auto' || ps.overflowX === 'scroll') x = true;
      if (ps.overflowY === 'auto' || ps.overflowY === 'scroll') y = true;
    }
    return {x, y};
  };
  for (const el of document.querySelectorAll('button,input[type=button],input[type=submit],input[type=reset],[role=button]')) {
    if (el.disabled) continue;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) continue;
    const r = el.getBoundingClientRect();
    if ((!r.width && !r.height) || isSrOnly(s, r) || hiddenByAncestor(el)) continue;
    const fixed = s.position === 'fixed';
    const axes = fixed ? {x: false, y: false} : scrollAxes(el);
    const docTop = r.top + window.scrollY;
    const offH = !axes.x && (r.left < -1 || r.right > vw + 1);
    const offV = fixed ? (r.top < -1 || r.bottom > vh + 1) : (!axes.y && docTop < -1);
    if (offH || offV) {
      out.push(['layout-offscreen', 'off-viewport button on ' + location.pathname + ' at ' + path(el)
        + ' (' + Math.round(r.left) + '..' + Math.round(r.right) + 'x'
        + Math.round(r.top) + '..' + Math.round(r.bottom) + ' in ' + vw + 'x' + vh + ')']);
      break;
    }
  }
  return out;
})()"""


class BrowserError(Exception):
    pass


def find_chrome() -> str | None:
    named = os.environ.get("CHROME_PATH")
    if named:
        return named if os.access(named, os.X_OK) else shutil.which(named)
    return next((hit for hit in map(shutil.which, CANDIDATES) if hit), None)


def describe(value: dict) -> str:
    if "value" in value:
        return str(value["value"])
    return str(value.get("description") or value.get("type") or "")


class Browser:

    def __init__(self, chrome: str):
        self.profile = tempfile.mkdtemp(prefix="playtest-chrome-")
        self.seq, self.buf, self.origin, self.problems, self.session = 0, b"", "", [], None
        self.inflight, self.last_event = set(), 0.0
        to_chrome, self.tx = os.pipe()
        self.rx, from_chrome = os.pipe()
        cmd = ["/bin/sh", "-c", f'exec "$@" 3<&{to_chrome} 4>&{from_chrome}', "_", chrome, "--headless=new",
               "--remote-debugging-pipe", f"--user-data-dir={self.profile}", "--no-first-run",
               "--no-default-browser-check", "--disable-background-networking", "--disable-sync",
               "--disable-features=MacAppCodeSignClone", "--use-mock-keychain",
               "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1 , EXCLUDE localhost", "about:blank"]
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, pass_fds=(to_chrome, from_chrome))
        except OSError:
            shutil.rmtree(self.profile, ignore_errors=True)
            raise
        finally:
            os.close(to_chrome)
            os.close(from_chrome)
        self.context = None

    def pump(self, wait: float) -> list[dict]:
        ready, _, _ = select.select([self.rx], [], [], max(wait, 0))
        if ready:
            chunk = os.read(self.rx, 1 << 20)
            if not chunk:
                raise BrowserError("the browser closed")
            self.buf += chunk
        *messages, self.buf = self.buf.split(b"\0")
        out = [json.loads(m) for m in messages if m]
        for m in out:
            if m.get("method"):
                self.on_event(m["method"], m.get("params") or {})
        return out

    def send(self, method: str, params: dict | None = None, session: str | None = None) -> int:
        self.seq += 1
        msg = {"id": self.seq, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        try:
            os.write(self.tx, json.dumps(msg).encode() + b"\0")
        except OSError as e:
            raise BrowserError(f"the browser closed: {e}") from e
        return self.seq

    def call(self, method: str, params: dict | None = None, page: bool = True, timeout: float = 10.0) -> dict:
        want = self.send(method, params, self.session if page else None)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for m in self.pump(min(0.2, deadline - time.monotonic())):
                if m.get("id") == want:
                    return m.get("result") or {"error": (m.get("error") or {}).get("message", "")}
        raise BrowserError(f"the page did not answer {method} in {timeout:g}s")

    def local(self, url: str) -> bool:
        try:
            parts = urlsplit(url or "")
            origin = urlsplit(self.origin)
            return (parts.scheme == origin.scheme and parts.port == origin.port
                    and parts.hostname in (LOCAL_HOSTS | {origin.hostname}))
        except ValueError:
            return False

    def on_event(self, method: str, p: dict) -> None:
        if method == "Page.javascriptDialogOpening":
            self.send("Page.handleJavaScriptDialog", {"accept": True, "promptText": "playtest"}, self.session)
        elif method == "Network.requestWillBeSent":
            req_id = p.get("requestId")
            url = (p.get("request") or {}).get("url", "")
            if req_id and p.get("type") not in ("EventSource", "WebSocket") and self.local(url):
                self.inflight.add(req_id)
                self.last_event = time.monotonic()
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            req_id = p.get("requestId")
            if req_id in self.inflight:
                self.inflight.discard(req_id)
                self.last_event = time.monotonic()
        elif method == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails") or {}
            text = describe(d.get("exception") or {}) or d.get("text") or "exception"
            self.problems.append(("page-exception", text.splitlines()[0]))
            self.last_event = time.monotonic()
        elif method == "Runtime.consoleAPICalled" and p.get("type") in ("error", "assert"):
            text = " ".join(describe(a) for a in p.get("args") or []) or p["type"]
            self.problems.append(("console-error", text.splitlines()[0] if text.strip() else p["type"]))
            self.last_event = time.monotonic()
        elif method == "Network.responseReceived":
            r = p.get("response") or {}
            icon = urlsplit(r.get("url", "")).path == "/favicon.ico"
            if r.get("status", 0) >= 400 and self.local(r.get("url", "")) and not icon:
                self.problems.append(("page-http", f"HTTP {r['status']} {urlsplit(r['url']).path}"))
                self.last_event = time.monotonic()
        elif method == "Inspector.targetCrashed":
            self.problems.append(("page-crash", "the page crashed"))
            self.last_event = time.monotonic()

    def open(self, origin: str) -> None:
        self.close_page()
        self.origin, self.problems, self.inflight, self.last_event = origin, [], set(), 0.0
        self.context = self.call("Target.createBrowserContext", page=False, timeout=30).get("browserContextId")
        target = self.call("Target.createTarget", {"url": "about:blank", "browserContextId": self.context}, page=False)
        self.session = self.call("Target.attachToTarget", {"targetId": target.get("targetId"), "flatten": True},
                                 page=False).get("sessionId")
        if not self.session:
            raise BrowserError("the browser gave no page")
        for domain in ("Page", "Runtime", "Network", "Inspector"):
            self.call(f"{domain}.enable")
        self.call("Page.addScriptToEvaluateOnNewDocument", {"source": TIMER_JS})

    def close_page(self) -> None:
        if self.context:
            self.call("Target.disposeBrowserContext", {"browserContextId": self.context}, page=False)
        self.context = self.session = None

    def evaluate(self, expression: str):
        r = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return (r.get("result") or {}).get("value")

    def pending_timers(self) -> int:
        val = self.evaluate("typeof window.__ptPending === 'function' ? window.__ptPending() : 0")
        return val if type(val) is int and val > 0 else 0

    def settle(self) -> None:
        now = time.monotonic()
        quiet_until = now + SETTLE
        max_until = now + SETTLE_MAX
        load_until = now + LOAD_TIMEOUT
        while True:
            now = time.monotonic()
            wait = min(0.05, quiet_until - now) if now < quiet_until else 0.05
            self.pump(wait)
            if any(k == "page-crash" for k, _ in self.problems):
                break
            if self.last_event:
                quiet_until = max(quiet_until, self.last_event + SETTLE_QUIET)
            now = time.monotonic()
            if self.inflight and now < max_until:
                quiet_until = max(quiet_until, now + SETTLE_QUIET)
                continue
            if now < quiet_until and now < max_until:
                continue
            if now < load_until and self.evaluate("document.readyState") != "complete":
                quiet_until = max(quiet_until, now + SETTLE_QUIET)
                continue
            if now >= max_until:
                break
            if self.inflight or self.pending_timers():
                quiet_until = max(quiet_until, now + SETTLE_QUIET)
                continue
            break

    def elements(self) -> dict:
        found = self.evaluate(PAGE_JS)
        return found if isinstance(found, dict) else {"path": "", "origin": "", "els": []}

    def layout_problems(self) -> list[tuple[str, str]]:
        found = self.evaluate(LAYOUT_JS)
        if not isinstance(found, list):
            return []
        return [(str(item[0]), str(item[1])) for item in found if isinstance(item, list) and len(item) == 2]

    def act(self, step: dict) -> list[tuple[str, str]]:
        self.problems, self.inflight, self.last_event = [], set(), 0.0
        if step["act"] == "goto":
            r = self.call("Page.navigate", {"url": self.origin + step["path"]})
            if r.get("errorText"):
                self.problems.append(("page-load", r["errorText"]))
        else:
            self.evaluate(f"{ACT_JS}({json.dumps(step)})")
        self.settle()
        if not any(k in ("page-crash", "page-load") for k, _ in self.problems):
            self.problems.extend(self.layout_problems())
        return self.problems

    def screenshot(self, path: Path) -> bool:
        data = self.call("Page.captureScreenshot", {"format": "png"}).get("data")
        if data:
            path.write_bytes(base64.b64decode(data))
        return bool(data)

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        os.close(self.tx)
        os.close(self.rx)
        shutil.rmtree(self.profile, ignore_errors=True)
