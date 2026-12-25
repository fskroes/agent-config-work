# agent-config-work

Guardrails for GitHub Copilot CLI on a work laptop.

## Why

Left alone, a coding agent can push to `main`, skip hooks, commit secrets, or overwrite another session's work. This setup catches the common cases, and gives Copilot rules and skills for working in small, tested PRs. It is a guardrail, not a sandbox.

## Install

```bash
git clone https://github.com/fskroes/agent-config-work.git
cd agent-config-work
./install.sh --name "Your Name"
```

This also adds commit hooks to every git repo directly under `~/dev`. To choose the repos yourself, add their paths: `./install.sh --name "Your Name" ~/dev/repo-a`.

## Use

Run `copilot` in a repo as usual. The rules and guard hook load automatically.

Skills: `large-task`, `critic`, `verify-examples`, `verify-setup`, `background-job`, `show-me`, `reframe`.

## Update

```bash
git pull --ff-only && ./install.sh
```

If you chose repos at install, pass the same paths again; without them, every repo under `~/dev` gets the hooks.

Replaced files are backed up in `~/.local/state/agent-config-work/backups/`. `./install.sh --help` lists everything it writes.

Generated from a private repo. Don't edit it here; the next export overwrites changes.
