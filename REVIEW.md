<!-- Exported from agent-config. Do not edit here; make changes in agent-config. -->

# Review Policy

## Risk Tiers

- `human-required`: any PR that touches a human-gated path, changes more than 400 lines (excluding lockfiles), changes more than 15 files, is a draft, comes from a fork, or targets a non-default branch. Never auto-approve or auto-merge.
- `low-risk`: touches zero human-gated paths, is non-draft, non-fork, targets `main`, stays within 400 lines and 15 files, has all required checks green, zero unresolved review threads, and a cold reviewer verdict of `PASS`.

## Human-gated paths

- `REVIEW.md`
- `install.sh`
- `.github/workflows/**`
- `claude/AGENTS.md`
- `claude/hooks/**`
- `claude/scripts/review_policy.py`

## Review Checklist

1. Bugs and edge cases: report `file:line`, what breaks, and the trigger input. Skip style nits.
2. Tests and verification: confirm behavior changes ship tests and required checks plus the verify command pass.
3. Repo invariants: check `CLAUDE.md` and `AGENTS.md` rules, including no secrets, no binaries, no new code comments or docstrings, and no em dashes.
4. Output contract (max 400 words): start with `VERDICT: PASS` or `VERDICT: CHANGES_REQUESTED` and `RISK: low-risk` or `RISK: human-required`. High and medium findings block; low findings do not block.

## Steward Limits

- Cap autonomous fix cycles at 3 per PR and 2 repeats of the same failing check. When capped, add label `needs-human` and post the exact blocker.
- Auto-resolve automated reviewer threads after a verified fix commit. Reply with the commit SHA to human threads and let the human resolve them.
- Before pushing a fix commit, run `review_policy.py` on the fix delta. Abort push and add `needs-human` if the fix touches a human-gated path.
