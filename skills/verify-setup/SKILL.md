---
name: verify-setup
description: "Build or update a repo's verify-<app> skill and scripts/verify. Use on 'verify-setup:', /verify-setup, 'add a verify skill', check_verify.py failures, or coverage gaps."
---

# verify-setup

Every runtime repo (server, web app, CLI, native app) has one `.claude/skills/verify-<app>/SKILL.md` and one `scripts/verify`. `scripts/check_verify.py` is the executable contract: it decides compliance, not this text.

## When to run

- **Build:** repo has a runtime and no `.claude/skills/verify-*/SKILL.md`.
- **Update:** `check_verify.py` fails, `scripts/verify smoke` fails `coverage`, or startup changed.
- **Skip:** libraries/docs with no runtime (opt out: `git config agent.verify none`), or upstream clones you do not own.
- Ship on its own branch and PR (`worktree-next.sh verify-setup`) for human merge.

## Contract check

```bash
python3 scripts/check_verify.py [REPO] --run
```

Run from this skill folder (`~/.claude/skills/verify-setup` or `~/.copilot/skills/verify-setup`).

`check_verify.py` verifies static structure (`template.md` headings, `What a PASS means`, `does not check`, committed executable verify command, `coverage` check) and runtime JSONL (`{"event":"check", ...}` + final `{"event":"summary", "pass", "checks", "failed", "skipped", "artifacts", "summary"}`, exit 0/1/2, >0 surfaces, artifacts outside repo).

Prove `coverage` fails on an unchecked surface via gate tests AND step 8 below.

## Build steps

1. **Inventory surfaces:** inspect start scripts, pages, HTTP routes, CLI commands, services, scheduled jobs, secret env var names, and production touchpoints.
2. **Choose checks by shape:**
   - **Web pages:** free port on `127.0.0.1`, headless Chrome at desktop + phone width; fail on console errors, failed requests, blank page, horizontal overflow; save screenshots (CDP or repo's Playwright).
   - **HTTP API:** free port + throwaway data dir, call every route from route table, assert status and shape.
   - **CLI / services:** run commands on saved inputs, assert outputs and error exit codes.
   - **Background job:** run once on throwaway dir and verify output.
   - **Native app:** `xcodebuild build`, launch, screenshot, inspect log.
3. **Write `scripts/verify`** in the repo's language with no new dependencies. Required subcommand: `smoke` (recommended: `list` and per-surface commands). Keep deterministic checks in code; leave visual judgment to the reader.
4. **Safety:** throwaway data dir, free port, strip credential env vars (read names only), refuse non-local `--url`, clean up child processes on SIGINT/SIGTERM/SIGHUP, optional `tree` cleanliness check.
5. **Write `coverage`:** discover surfaces from source files (strip comments, count defining calls without brittle fixed-order regexes), fail on 0 surfaces, unchecked surfaces, or stale checks.
6. **Test `scripts/verify`:** fast offline gate tests proving discovery, `coverage` failure on unchecked surface, and summary accuracy; wire into repo test suite.
7. **Write the skill** from `template.md`; verify `What a PASS means` and `does not check` match code.
8. **Prove it fails (3 breaks):** after `check_verify.py --run` exits 0, break the app one at a time and confirm `scripts/verify smoke` FAILs with the cause: (a) erroring route/page/command, (b) new unchecked surface, (c) broken server/entry startup. Undo breaks and paste 1 PASS + 3 FAIL summary lines in the PR.
9. **Ship** on its own PR; if the command is not `scripts/verify smoke`, note `agent.verifyCmd` for Fernando.

## Update steps

1. Run `check_verify.py --run` (and `scripts/verify smoke` on `main` for bug reports).
2. Add missing checks for `coverage` failures; never narrow discovery to hide a surface.
3. Bring legacy scripts/skills up to contract, re-check `What a PASS means`/`does not check`, then run Build steps 8 and 9.

## Files and tests

- `template.md`, `scripts/check_verify.py`, `test/test_check_verify.py`, `evals/run_evals.py`.
