---
name: verify-setup
description: "Build or update a repo's verify-<app> skill and scripts/verify. Use on 'verify-setup:', /verify-setup, 'add a verify skill', check_verify.py failures, or coverage gaps."
---

# verify-setup

Every runtime repo has `.claude/skills/verify-<app>/SKILL.md` and `scripts/verify`. `scripts/check_verify.py` enforces the contract.

## When to run

- **Build:** runtime repo lacking `.claude/skills/verify-*/SKILL.md`.
- **Update:** `check_verify.py` fails, `scripts/verify smoke` fails `coverage`, or startup changed.
- **Skip:** non-runtime repos (`git config agent.verify none`) or upstream clones.
- Ship on its own PR (`worktree-next.sh verify-setup`) for human merge.

## Contract check

```bash
python3 scripts/check_verify.py [REPO] --run
```

Run from `~/.claude/skills/verify-setup` or `~/.copilot/skills/verify-setup`.

Checks static structure (`template.md` headings, `What a PASS means`, `does not check`, committed executable script, `coverage`, valid `scripts/playtest.json`, CLI spec, `scripts/gauntlet.json`), shapes (`web`, `api`, `cli`, `native`, `daemon`) + Sim-First markers (`agent.gauntletCmd`, `scripts/gauntlet.json`, `TimeMachineKit`, `LayoutLawsKit`; hard with `--strict-shapes`), and JSONL (`{"event":"check"}` + final `{"event":"summary","pass","checks","failed","skipped","artifacts","summary"}`, exit 0/1/2, >0 surfaces, external artifacts, strict `gauntlet-report-v1` / `layout-report-v1` validation).

## Build steps

1. **Inventory:** start scripts, pages, routes, CLIs, services, jobs, secrets, prod edges.
2. **Checks by shape (auto-detected):**
   - **Web:** `127.0.0.1` free port, headless Chrome/ARIA (`scripts/playtest.json` or Playwright/CDP); fail on console/request errors, blank page, overflow; save desktop+phone shots; validate `layout-report-v1` if used.
   - **API:** free port + throwaway dir; hit every route, check status and shape.
   - **CLI / services:** CLI spec (`cli-spec.json`: `--help`, `--json`, `--dry-run`), saved-input fixtures, error exits.
   - **Daemon / jobs:** run once on throwaway dir; verify health/state (`<app>ctl --json` or loopback/Unix socket).
   - **Native:** headless `Core` tests (`swift test` or state-kernel gauntlet) first; keep `xcodebuild`/simulator/OS-bridge to thin UI shots.
   - **Sim-First:** set `scripts/gauntlet.json` or `agent.gauntletCmd`; emit `gauntlet-report-v1` (planted faults caught, `shrunkEventCount <= 8`, `ringBufferReplayPassed`) and `layout-report-v1`.
3. **Write `scripts/verify`** in repo language, zero new deps; required `smoke` (optional `list`, per-surface).
4. **Safety:** throwaway dir, free port, strip secret env vars, refuse non-local `--url`, trap SIGINT/SIGTERM/SIGHUP, optional `tree`.
5. **Coverage:** discover surfaces from source (strip comments); fail on 0, unchecked, or stale.
6. **Test:** offline gate tests for discovery, `coverage` fail, summary accuracy; wire into test suite.
7. **Skill:** copy `template.md`; keep `What a PASS means` and `does not check` true to code.
8. **Prove 3 breaks:** after `check_verify.py --run` passes, break one by one and confirm `smoke` FAILs: (a) erroring surface, (b) unchecked surface, (c) broken startup. Undo; paste 1 PASS + 3 FAIL lines in PR.
9. **Ship;** note custom `agent.verifyCmd` and `agent.gauntletCmd`.

## Update steps

1. Run `check_verify.py --run` (and `scripts/verify smoke` on `main` for bugs).
2. Fix `coverage` gaps; never narrow discovery.
3. Update legacy scripts/skills to contract; run Build steps 8-9.

## Playtest

```bash
python3 scripts/playtest.py REPO [--seed N] [--steps N] [--seconds S]
```

Seeded bot runs `scripts/playtest.json` flows (`--help`), prints `--replay` per failure. Browser mode skips pop-ups/shadow DOM (`uncovered`). Promote real failures to tests.
