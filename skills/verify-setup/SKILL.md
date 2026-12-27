---
name: verify-setup
description: "Build or update a repo's verify-<app> skill and scripts/verify. Use on 'verify-setup:', /verify-setup, 'add a verify skill', check_verify.py failures, or coverage gaps."
---

# verify-setup

Every runtime repo has `.claude/skills/verify-<app>/SKILL.md` and `scripts/verify`. `scripts/check_verify.py` is the executable contract.

## When to run

- **Build:** runtime repo without `.claude/skills/verify-*/SKILL.md`.
- **Update:** `check_verify.py` fails, `scripts/verify smoke` fails `coverage`, or startup changed.
- **Skip:** non-runtime repos (`git config agent.verify none`), or upstream clones you do not own.
- Ship on its own branch and PR (`worktree-next.sh verify-setup`) for human merge.

## Contract check

```bash
python3 scripts/check_verify.py [REPO] --run
```

Run from `~/.claude/skills/verify-setup` or `~/.copilot/skills/verify-setup`.

Verifies static structure (`template.md` headings, `What a PASS means`, `does not check`, committed executable script, `coverage`, valid `scripts/playtest.json` and CLI spec JSON when present), auto-detected shapes (`web`, `api`, `cli`, `native`, `daemon`) with driver warnings (hard with `--strict-shapes`), and JSONL (`{"event":"check",...}` + final `{"event":"summary","pass","checks","failed","skipped","artifacts","summary"}`, exit 0/1/2, >0 surfaces, external artifacts).

## Build steps

1. **Inventory:** start scripts, pages, routes, CLI commands, services, jobs, secret env names, prod touchpoints.
2. **Checks by shape (auto-detected by `check_verify.py`):**
   - **Web:** free port on `127.0.0.1`, headless Chrome / ARIA driver (`scripts/playtest.json` browser or Playwright/CDP); fail on console/request errors, blank page, overflow; save desktop + phone screenshots.
   - **API:** free port + throwaway dir; hit every route from route table, assert status and shape.
   - **CLI / services:** add a CLI spec JSON (`cli-spec.json`, checked for `--help`, `--json`, `--dry-run`) plus saved-input fixtures and error exit codes.
   - **Daemon / jobs:** run once on throwaway dir and verify local health/state control surface (`<app>ctl --json` or loopback/Unix socket).
   - **Native:** fast headless `Core` package tests (`swift test` or pure state-kernel tests in <5s) first; keep `xcodebuild`, simulator, or OS-bridge checks strictly for thin UI shell wiring and screenshots.
3. **Write `scripts/verify`** in repo language, zero new deps; required `smoke` (optional `list`, per-surface).
4. **Safety:** throwaway dir, free port, strip credential env vars, refuse non-local `--url`, trap SIGINT/SIGTERM/SIGHUP, optional `tree` check.
5. **Coverage:** discover surfaces from source (strip comments); fail on 0, unchecked, or stale checks.
6. **Test:** fast offline gate tests for discovery, `coverage` failure, summary accuracy; wire into test suite.
7. **Skill:** write from `template.md`; keep `What a PASS means` and `does not check` matching code.
8. **Prove 3 breaks:** after `check_verify.py --run` passes, break one at a time and confirm `scripts/verify smoke` FAILs: (a) erroring surface, (b) new unchecked surface, (c) broken startup. Undo and paste 1 PASS + 3 FAIL lines in PR.
9. **Ship;** note `agent.verifyCmd` if not `scripts/verify smoke`.

## Update steps

1. Run `check_verify.py --run` (and `scripts/verify smoke` on `main` for bugs).
2. Add checks for `coverage` gaps; never narrow discovery.
3. Update legacy scripts/skills to contract, then run Build steps 8 and 9.

## Playtest

```bash
python3 scripts/playtest.py REPO [--seed N] [--steps N] [--seconds S]
```

Seeded bot runs random flows from `scripts/playtest.json` (`--help`) and prints `--replay` per failure. Browser mode does not cover pop-ups or shadow DOM (reported in summary `uncovered`). Turn real failures into regression tests.
