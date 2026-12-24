# agent-config-work

Rules, guard hooks, worktree scripts and skills for an AI coding agent on a work laptop that has GitHub Copilot CLI only.

This repo is the work slice of a private repo, agent-config. An export job writes every file here. Do not edit this repo by hand: the next export replaces a hand commit. Change agent-config instead.

## How it gets here and what it does

```mermaid
flowchart LR
  subgraph SRC["agent-config (private)"]
    A["claude/AGENTS.md<br/>the rules"]
    O["copilot/work-overlay.md<br/>Copilot tool names"]
    K["skills on<br/>copilot/work-skills.txt"]
    G["guard.py, repo_check.py,<br/>worktree scripts"]
  end
  E["export job<br/>install.sh --export<br/>cuts the personal blocks"]
  L{"leak check<br/>file allowlist,<br/>personal terms"}
  R[("agent-config-work<br/>this repo, public")]
  X["no push,<br/>owner is told"]
  subgraph LAP["work laptop"]
    I["./install.sh --name NAME"]
    C["~/.copilot/<br/>instructions, skills,<br/>hooks, settings"]
    H["commit hooks<br/>in each repo"]
    P["Copilot CLI session"]
  end
  A --> E
  O --> E
  K --> E
  G --> E
  E --> L
  L -- pass --> R
  L -- fail --> X
  R -- "git clone over HTTPS" --> I
  I --> C
  I --> H
  C --> P
  H -. refuses a new code comment .-> P
```

1. agent-config changes on its main branch.
2. The export job copies the work files and cuts every block marked as personal.
3. A leak check reads the result. It stops the push when a file is not on the allowlist, or when a file names a personal skill, repo or term.
4. The job commits the export here and pushes.
5. On the laptop, `./install.sh` copies the files into `~/.copilot` and `~/.claude/scripts`, and puts commit hooks in your repos.
6. Copilot CLI reads the instructions and the skills. The guard hook runs before each Bash, Edit, Write and `task_complete` call.

## What a Copilot session gets

| Part | What it does |
|---|---|
| Rules (`copilot-instructions.md`) | How to work: match effort to task size, one worktree and one branch per session, tests with each change, a cold critic pass on larger work, a PR at the end. |
| Guard hook (`hooks/`) | Runs before each Bash, Edit, Write and `task_complete` call. Refuses an edit in the shared checkout, a plain push to `main`, a force push without lease, `--no-verify`, and staging a secret file. Refuses once a `task_complete` whose answer never reached the screen, so the agent puts it in the summary. Asks before `git reset --hard`, `git clean -f` and `rm -rf`. |
| Worktree scripts (`scripts/worktree-*.sh`) | Give each agent session its own git worktree and branch, so parallel sessions never edit the same files. |
| Status check (`scripts/agent-config-status.sh`) | Compare installed version, local clone HEAD, and `origin/main` in one line. |
| Sandbox smoke test (`scripts/sandbox-smoke.sh`) | Run the 6-step OS sandbox checklist and `/delegate` / `&` probe, printing one JSON verdict and candidate `work-settings.json` keys. |
| Commit hooks (`scripts/repo_check.py`, `scripts/repo-hooks.sh`) | The same commit rules for every agent and every person, in each repo under `~/dev`. |
| Review policy (`REVIEW.md`, `scripts/review_policy.py`) | Deterministic PR risk tiers and human-gated path classifier. |
| Skills (`skills/`) | `large-task`, `critic`, `verify-examples`, `background-job`, `show-me`, `reframe`, `verify-setup`. |
| Version stamp (`VERSION`) | Auto-generated release date, content hash, and source commit SHA for this export. |
| Settings (`work-settings.json`) | Sub-agent models and effort, merged into `~/.copilot/settings.json`. |

## Where the files go

| In this repo | On the laptop |
|---|---|
| `copilot-instructions.md` | `~/.copilot/copilot-instructions.md` |
| `skills/<name>/` | `~/.copilot/skills/<name>/` |
| `hooks/` | `~/.copilot/hooks/` |
| `scripts/` | `~/.claude/scripts/` |
| `REVIEW.md` | PR review policy reference (exported from `agent-config`; do not edit here) |
| `VERSION` | stamped into `~/.local/state/agent-config-work/installed-version` and the `copilot-instructions.md` header |
| `work-settings.json` | keys merged into `~/.copilot/settings.json` |

Each install renders a fresh copy with your name in it, then moves one link to it. A file the install replaces goes to `~/.local/state/agent-config-work/backups/<timestamp>/`; old `~/agent-config-work-backup-*` folders move there too.

## Install

```bash
git clone https://github.com/fskroes/agent-config-work.git
cd agent-config-work
./install.sh --name "Your Name"
```

`--name` writes your name in place of the owner's name in the rules. Later runs reuse it.

To give only some repos the commit hooks, name them: `./install.sh ~/dev/repo-a ~/dev/repo-b`. With no repo named, every git repo one level below `~/dev` gets them.

## Update

Nothing updates by itself:

```bash
git pull --ff-only && ./install.sh
```

`./install.sh --help` lists every file it writes.

## Optional OS sandbox test checklist (work laptop)

`work-settings.json` ships no OS sandbox keys yet because Copilot CLI sandbox flags and settings must be verified on a laptop where `copilot` is installed. Before adding sandbox keys to `~/.copilot/settings.json` or promoting them to `work-settings.json`, run the smoke test script on the work laptop:

```bash
bash ~/.claude/scripts/sandbox-smoke.sh --repo ~/dev/<your-repo>
```

It prints one JSON verdict plus `candidate_work_settings` and checks all 6 items below, plus whether the installed Copilot CLI supports `/delegate` and background `&`:

1. Check the installed Copilot CLI version and supported sandbox flags or settings keys (`copilot --help` and release notes).
2. Confirm writes outside the working directory fail (`touch ../sandbox-escape-test` fails with permission denied).
3. Confirm credential reads fail (`cat ~/.ssh/config` and a throwaway `.env` file outside the allowlist fail).
4. Confirm daily git and worktree tools pass (`bash ~/.claude/scripts/worktree-guard.sh`, `git status`, `gh auth status`, `gh pr list --limit 1`).
5. Confirm the project test runner passes inside the sandbox (never put test runners in an unsandboxed exclusion list).
6. If testing on macOS, note that nested `sandbox-exec` calls fail with `Operation not permitted` inside an active Seatbelt sandbox.

Promote only keys that pass all checks into `copilot/work-settings.json` in the source repo.
