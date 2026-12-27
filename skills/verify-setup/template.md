# verify-<app> skill template

Copy everything after the line `<!-- SKILL.md starts on the next line -->`
(so the file starts with the `---` of the frontmatter) to
`<repo>/.claude/skills/verify-<app>/SKILL.md`, replace every `<app>` and every
`<...>` placeholder, and delete the lines that do not fit the app's shape (a
CLI has no screenshots, a web app has no stdin).
The steps and the contract are in `SKILL.md` of the verify-setup skill;
`scripts/check_verify.py` there checks the result.

Keep the five `##` headings, the sentence that starts "What a PASS means", and
the "does not check" list: `check_verify.py` looks for them.

<!-- SKILL.md starts on the next line -->
---
name: verify-<app>
description: Run <app> and check it works, with <screenshots, console errors, failing requests, command output> and logs as evidence. Use after any change, before saying done, before a merge, and when a bug report arrives (reproduce on main first).
---

# verify-<app>

`scripts/verify` starts <app>, uses it the way a person does, and returns pass
or fail with evidence. It is one command. Do not write a new verification
script.

## Rule

Never say a change is done without a passing `scripts/verify smoke` run. Paste
the last line of its output (the `"event": "summary"` line) in your report.

**What a PASS means today: <one sentence, for example "the app boots and every
page renders with no database">.** It does not mean <what it does not prove,
for example "the dashboard shows correct data">. Do not report a change as
verified because of a PASS alone when the change is in something "What it does
not check" lists; look at the evidence and say what you looked at.

## When

- After any change, before you say done.
- Before a merge.
- A bug report arrives: run it on `main` first and keep the failing summary.
  Then fix, then run it again.
- You add a page, route, command or service: the `coverage` check fails until
  `scripts/verify` has a check for it. Add the check in the same diff.

## Commands

Run from the repo root (or your worktree).

    scripts/verify smoke                  # <what smoke covers>
    scripts/verify smoke --only <layer>   # <the layers, if any>
    scripts/verify list                   # the checks smoke runs
    scripts/verify <one-surface command>  # <for example: page /path, api /path --expect 200, cli <name>>

Smoke takes about <n> seconds when <the cache> is warm. <What must be installed
first, and the exact command when it is missing, for example `npm ci`.> A
worktree has none of it until you install it.

Flags: `--out DIR` (empty, and outside every git repo; the default is a new
folder under the temp dir). <`--url http://127.0.0.1:<port>` uses a server
that is already running; the checks that need this run's throwaway credentials
are then reported as `skipped`, not passed. A `--url` that is not this machine
is refused.>

## Read the output

- stdout is JSON lines. One `"event": "check"` line per check, then one
  `"event": "summary"` line. Exit code 0 means pass, 1 means a check failed,
  2 means bad usage.
- A failed check has `problems`: each is one reason (<a console error, an HTTP
  status, an exit code and the end of stderr, a wrong value>).
- `artifacts` in the summary is the evidence folder: <`*.desktop.png`,
  `*.phone.png`, `server.log`, `<check>.out` and `<check>.err`>, and
  `summary.json`. Open the evidence, not only the verdict.

## What it checks, and what it does not

It checks:

- `coverage`: every <page, route, command, service> found from <the files that
  define them, for example `src/routes/*.js`> has a check, and every check
  points at one that still exists. A new one fails this until it has a check.
- <every page or route, found from the files, not a list: status, no console
  errors, no horizontal overflow at phone width>
- <wrong and right credentials; the signed-out redirect for every gated page>
- <every CLI on saved inputs, with the values the inputs fix, and its CLI spec via `check_cli.py` when present>
- <for native apps: fast headless `Core` package tests before thin UI shell/screenshot checks>
- <for Sim-First repos: `gauntlet-report-v1` (planted faults caught, shrunk `<= 8`, ring-buffer replay) and `layout-report-v1` when configured via `scripts/gauntlet.json` or `agent.gauntletCmd`>
- <no errors in the server log>
- <the git tree is as the run found it>

It does not check:

- <Data: the app runs against no or invented data, so no number on a page is
  proven right. Name where the numbers are tested instead.>
- <Routes, jobs or integrations it never starts, and why.>
- <Third-party requests, and how they are treated.>
- <Production: verify never deploys, never reads a production database and
  never calls a production URL.>

Verify never reads <the secret file>. It removes `<APP>_*`, `<PROVIDER>_*` and
`ANTHROPIC_*` from the environment of everything it starts and reads variable
names only, never values. It stops every process it starts, also on SIGINT,
SIGTERM and SIGHUP.

`<the unit test command>` still runs the unit tests. Verify does not replace it.
