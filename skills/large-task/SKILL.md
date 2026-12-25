---
name: large-task
description: Protocol for large tasks (fan-out, tournament, harsh critic loop, stall rule) and split medium tasks. Invoke after triage says large and after compaction. Not for small tasks.
---

# Large task protocol

Invoke after a `large` triage (or splittable `medium`) and after every compaction. Never use a fork as a critic (`/critic` uses `context: fork` to start cold). Say out loud when this loop runs or is skipped.

**Challenge: ask "should this exist?" before Step 0.** Run once for `large` tasks (when `.decisions/<task-slug>.tsv` already holds a `challenge` row (after a compaction), skip this step; `medium` skips it).

1. Read `challenger-prompt.txt` in the folder of this skill (do not copy it elsewhere).
2. Launch `Agent` with `subagent_type: "reviewer"` (cold, never a fork: A fork inherits the lead's reasoning, so it is not a challenger.). Pass `challenger-prompt.txt` with `{request}` replaced by Fernando's request, word for word, and `{outcome}` by the outcome the task names. When the task names no outcome, ask Fernando for it first (Confusion protocol). Add nothing else: no plan, no triage block, no reference, no reasons of the lead.
3. Reply starts with `VERDICT: go`, `shrink` or `stop`, then the strongest case against the task, the cheapest test of whether the task matters, and what not to build. Apply Assert or drop: confirm claims against the source, drop the rest, write how many you dropped in the result cell of the verdict row. If no claim of a shrink or stop survives, log `verdict go: case dropped (<n> claims)` and build.
4. Log a `challenge` row:
   `python3 ~/.claude/scripts/decisions.py log .decisions/<task-slug>.tsv challenge "verdict shrink: <smaller task>" "<case against>" "reviewer agent, request and outcome only" "cheapest test: <test>; do not build: <parts>"`
5. **go: build.** Proceed to Step 0.
6. **shrink or stop: ask Fernando before you build.** The request is Fernando's. This is a stop (a decision the Confusion protocol says is Fernando's, whatever the End line says). Show the verdict, case against, cheapest test, and what not to build. Fernando's answer is final. Log another `challenge` row: `answer accept: <the new scope, or stop>` or `answer overrule: <build as asked>`. An accepted stop ends the task as STOPPED.
7. Tally with `python3 ~/.claude/scripts/decisions.py challenges .decisions/*.tsv`.

**Step 0: name the reference before building.** Write the reference and critic/verifier budget before building (no reference, no build):

1. **The real thing** (copy/parity): blind side-by-side.
2. **Best-in-class analog** (new work): named analog judged side-by-side (for UI, two competitor screenshots).
3. **A frozen rubric**: concrete acceptance criteria + measurable outcome written before building starts.


**The loop, for every task triaged large:**

1. **Decompose and fan out.** Run independent units in parallel. Every new feature gets a variant tournament, no exceptions (2-3 competing builders on the same unit). A small codebase or a session USD cap does not cancel the tournament. If the cap cannot fit 2 builders plus the critic budget, say so in the triage block and stop. Do not build solo.
   - Launch parallel writers with `isolation: "worktree"` (`guard.py` `parallel-isolation`). Because worktree builders start on default branch, the first prompt line is `git switch -C <unit-branch> <task-branch>`, then `git merge-base --is-ancestor <foundation commit> HEAD`. The `git switch -C` line comes before any role line ("You are builder X"): the role goes under it. In a Home Repo child tournament, give each builder `worktree-child.sh <repo> <slug> --variant <a|b|c>` from the committed foundation.
   - Run heavy tests/builds through `capped_run.py`.
   - A worktree does not isolate the scratchpad either. Give each builder its own `scratchpad/<unit>-<variant>/`, never the scratchpad root.
   - A builder never waits more than 270 s in one call. Start long runs with `run_in_background: true` and poll in calls with `timeout: 270000` (`guard.py` `subagent-wait`).
   - A PR that a human merges is never stacked. Use `gh pr create --base <default branch>` (or open as a draft and rebase it onto `origin/main` once the first merges). Only a PR the lead merges itself (`agent.selfMerge` or solo) may be stacked, and check `git merge-base --is-ancestor <its head> origin/main` after each merge.
   - **The lead keeps working while sub-agents run**, checking results as they arrive, but not in a tree a critic or verifier is reading (step 3).

2. **Builder never grades its own work.** Send deliverable + reference only to a cold critic (never a fork). The critic prompt never holds a target score, the round number, the rounds left, or the hoped-for verdict.
   **The extra critic slot.** Controlled by `git config agent.extraCritic` (set only by Fernando):
   - **The flag.** `antigravity` (a Gemini model on Antigravity, a different model family), `claude` (Opus medium), or `both`. Unset = none. No Codex critic runs anywhere, code or UI. When a repo flag still says `codex`, run only the `claude` critic and report it.
   - **When it runs.** Code units (1 per round; 2 for `both`; runs beside cold critic on medium tasks).
   - **`claude`:** `Agent` with `subagent_type: "reviewer"`, `model: "opus"`, `effort: "medium"`, `/critic` body + deliverable + reference (never a fork). Log `--kind claude-alt --note "opus medium"`.
   - **`antigravity`: a Gemini model:** code leaves the machine; check that what it will read (the diff, the working tree) holds no secrets first (if secrets exist, run only `claude` critic). Log it as `--kind antigravity` with model in `--note`.

3. **The critic is harsh by default; its job is to reject.** Judge blind A/B where comparison exists. "Pretty good" or "Acceptable" is FAIL. Every finding carries `high`, `medium`, or `low`; PASS requires 0 confirmed `high` and 0 confirmed `medium`. Low findings become follow-ups.
   - **Verify against the live thing, not the diff.** Run `verify-<app>` / `scripts/verify` when present (verify FAIL = FAIL), or exercise the running deliverable directly.
   - **No writes during review.** While a critic or verifier round runs on a tree, the lead does not write in that tree. A fix waits for the verdict or uses its own worktree. A notification saying "waiting on its own background work" is interim, not the verdict.
   - **Assert or drop.** Confirm every finding at a file:line, command output, or screenshot; put unconfirmed suspicions under "Could not check". Lead confirms or drops every critic finding and reports the drop count.

4. **Loop until pass, at most 3 rounds per unit.**
   - Round 1: full harsh critic + verify.
   - Rounds 2+: regression rounds (pass previous confirmed findings + evidence only; verify fixes, check fix regressions, add new finding only if `high` with repro).
   - Exit unit on PASS; cap at 3 rounds (ship as DONE_WITH_CONCERNS, or ask Fernando if a `high` item remains).
   - **System round (`--unit system`):** after units merge, run one full critic round driving the live integrated system.
   - **Repeat filter:** from round 2 on, drop repeated fixed findings lacking new evidence and log `--repeats`.

5. **Stall rule.** If 3 consecutive rounds of a unit show no improvement (comparing `/tmp/<task>/critique/`), stop and report BLOCKED with approach taken, recurring findings, and 1-2 alternative approaches. Check `critic_log.py count` before every round (exit 1 stops the loop).

6. **Evidence.** Store critic artifacts under `/tmp/<task>/critique/` and cite exact paths in the final report. `.decisions/` rows cannot cite them: copy a needed one into the repo first, or cite the commit.

**Budget and log.** Default critic budget: `ceil(2 * units / 0.7)` (plus verify runs and extra critic runs; override via `agent.criticBudget`). Log every run and check budget before starting:

```bash
python3 ~/.claude/agent-metrics/critic_log.py add --task <slug> --kind claude|claude-alt|antigravity|verify \
    --verdict PASS|FAIL --findings N --confirmed N --unique N --round R --repeats N --followups N \
    --unit <unit> --severity-high N --severity-medium N --severity-low N   # severities of confirmed findings only, follow-ups left out
python3 ~/.claude/agent-metrics/critic_log.py count --task <slug> --unit <unit> --budget <n> --round <next round>
```

`codex` stays valid only for old log rows: `add` refuses it. Extra slot decision rule: drop if `unique_per_run < 0.1` at 20 runs; under `both`, compare with `report --paired` where `antigravity` and `claude-alt` both ran (tie goes to `claude`). On code units the slot runs the flag value; a UI round runs the second Claude critic of "UI climb", rule 5. Never Codex.

**UI climb: the rules for UI and visual work.**

2. **Competitor reference.** Step 0 reference is screenshots of the two best apps of the same kind, in the same state, plus our before screenshot. Our old version alone is not a reference.
3. **Control pair.** Include an unchanging control pair in every round's blind A/B (does not say which pair is the control). If its verdict flips, discard the round, log `--note control-flip`, and rerun.
4. **No target leak.** Critic never sees target scores or round counts.
5. **A second Claude critic.** Every UI round adds a second critic (`model: "opus"` and `effort: "medium"`, never a fork). It gets screenshots only, never code. Log `--kind claude-alt`. No Codex critic runs in a UI round.
6. **Taste gate.** After the first PASS of a UI unit, stop before the unit ships. Show before/after screenshots and ask Fernando for one sentence of direction for the rubric.

**Solo (no fan-out) is the rule for:** small tasks, most medium tasks, Q&A, and single-context checks.
