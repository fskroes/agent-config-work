#!/usr/bin/env python3
import json
import os
import re
import sys

try:
    STOP_TOKENS = int(os.environ.get("FRESH_SESSION_STOP_TOKENS") or 150000)
except ValueError:
    STOP_TOKENS = 150000
TAIL_BYTES = 4 << 20
PR_LINK = re.compile(rb'"type":\s*"pr-link"[^\n]*?"prUrl":\s*"([^"]+)"|"prUrl":\s*"([^"]+)"[^\n]*?"type":\s*"pr-link"')


def context_tokens(transcript_path):
    try:
        size = os.path.getsize(transcript_path)
        with open(transcript_path, "rb") as f:
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        copilot = raw.startswith((b'{"type":"session.usage_record"', b'{"type":"session.compaction_complete"'))
        antigravity = b'"PLANNER_RESPONSE"' in raw and b'"input_tokens"' in raw
        if b'"usage"' not in raw and not copilot and not antigravity:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if antigravity and d.get("type") == "PLANNER_RESPONSE":
            ctx = int(d.get("input_tokens") or 0) + int(d.get("cache_read_tokens") or 0)
            if ctx:
                return ctx
            continue
        if copilot:
            data = d.get("data") if isinstance(d.get("data"), dict) else {}
            if d.get("agentId"):
                continue
            if d["type"] == "session.compaction_complete":
                ctx = int(data.get("postCompactionTokens") or 0) if data.get("success") else 0
            else:
                u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                ctx = int(u.get("inputTokens") or 0)
            if ctx:
                return ctx
            continue
        u = (d.get("message") or {}).get("usage") if isinstance(d.get("message"), dict) else None
        if d.get("type") != "assistant" or d.get("isSidechain") or not isinstance(u, dict):
            continue
        ctx = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                "cache_read_input_tokens"))
        if ctx:
            return ctx
    return None


def pr_count(transcript_path):
    try:
        with open(transcript_path, "rb") as f:
            data = f.read()
    except OSError:
        return 0
    return len({a or b for a, b in PR_LINK.findall(data)})


def main() -> int:
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict) or event.get("agent_id"):
            return 0
        tp, sid = event.get("transcript_path"), str(event.get("session_id") or "")
        if not tp or not sid:
            return 0
        ctx = context_tokens(tp)
        if ctx is None or ctx <= STOP_TOKENS:
            return 0
        prs = pr_count(tp)
        marker = os.path.join(os.environ.get("FRESH_SESSION_DIR") or os.environ.get("TMPDIR") or "/tmp",
                              "claude-fresh-" + re.sub(r"[^\w.-]", "_", sid)[:80] + f".{prs}")
        try:
            os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            return 0
        pr_note = f" and has {prs} PR(s) open or done" if prs else ""
        print(json.dumps({"systemMessage": (
            f"This session holds {ctx // 1000}k tokens of context{pr_note}. Every request "
            "re-reads all of it. Start the next task in a new session (worktree-setup.sh runs there); "
            "chained tasks cost 2x to 4x the same task in a fresh session.")}))
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
