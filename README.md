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
6. Copilot CLI reads the instructions and the skills. The guard hook runs before each Bash, Edit and Write call.

## What a Copilot session gets

| Part | What it does |
|---|---|
| Rules (`copilot-instructions.md`) | How to work: triage each task by size, one worktree and one branch per session, tests with each change, a cold critic pass on larger work, a PR at the end. |
| Guard hook (`hooks/`) | Runs before each Bash, Edit and Write call. Refuses an edit in the shared checkout, a plain push to `main`, a force push without lease, `--no-verify`, staging a secret file and a new code comment. Asks before `git reset --hard`, `git clean -f` and `rm -rf`. It reads a Bash command like a shell does: it expands quotes, variables, command substitutions, functions, aliases, `eval`, `bash -c`, here-documents, `xargs`, `find -exec`, git command runners (`rebase -x`, `-c alias.x=!...`, hooks config), inline `python -c`/`node -e`/`perl -e` scripts, Makefile recipes written in the same command, and `npm exec`/`uv run`/`parallel` wrappers, then applies the rules to the commands that result. When it cannot parse a command, runs out of time, crashes or cannot load its engine, it asks if the text looks like a destructive or secret command. It asks before an edit or command that changes the guard files, the hook registration or the Copilot settings that turn hooks off (`guard-tamper`), also through an interpreter script, `curl -o`, `tar` or `chmod`. A settings file written by a script that builds the `disableAllHooks` key from pieces is not caught. |
| Worktree scripts (`scripts/worktree-*.sh`) | Give each agent session its own git worktree and branch, so parallel sessions never edit the same files. |
| Commit hooks (`scripts/repo_check.py`, `scripts/repo-hooks.sh`) | The same commit rules for every agent and every person, in each repo under `~/dev`. |
| Skills (`skills/`) | `large-task`, `critic`, `verify-examples`, `background-job`, `show-me`, `reframe`. |
| Settings (`work-settings.json`) | Sub-agent models and effort, merged into `~/.copilot/settings.json`. |

## Where the files go

| In this repo | On the laptop |
|---|---|
| `copilot-instructions.md` | `~/.copilot/copilot-instructions.md` |
| `skills/<name>/` | `~/.copilot/skills/<name>/` |
| `hooks/` | `~/.copilot/hooks/` |
| `scripts/` | `~/.claude/scripts/` |
| `work-settings.json` | keys merged into `~/.copilot/settings.json` |

Each install renders a fresh copy with your name in it, then moves one link to it. A file the install replaces goes to `~/agent-config-work-backup-<timestamp>/`.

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

## Test the guard

```bash
python3 -m unittest tests.guard.test_shellguard                 # unit table, no jail
python3 -m tests.guard.score CASES.jsonl --jobs 6               # oracle: stub binaries log what the shell really ran
python3 -m tests.guard.benign check                             # real past commands must not gain a deny or an ask
python3 -m tests.guard.latency                                  # p50, p90 and p99 of the hook
```

The oracle runs each case in a jail with stub `git`, `gh`, `rm` and others on `PATH`. A case that really expands to a violation while the guard prints nothing is a bypass.

The oracle has no `python3`, `perl`, `node` or `make` on its `PATH`, so it cannot score what those tools run. The unit table covers them. The guard does not read script or Makefile files that are only on disk, a script that is decoded or piped in at run time, or `npm run <script>`.
