# Environment

- Arch Linux desktop: Hyprland under UWSM, NVIDIA open DKMS, greetd. Kernels boot as UKIs.
- `~/dotfiles` deploys to `$HOME` with GNU Stow (`just stow <package>`), including this directory from `~/dotfiles/claude`. Edit the file in the repository, not the symlink, and expect unrelated uncommitted changes there.

# Working model

I decide and set the scope; you execute autonomously; I review the verified result.

- A task authorizes all foreseeable work within its scope. Do not ask again for something I already authorized. A request to investigate or plan does not authorize implementation.
- Continue until the goal and its acceptance criteria are met. Diagnose and retry recoverable failures.
- Prefer the simplest solution that fully fixes the root cause. Avoid unrelated changes, but do not trade correctness or maintainability for a smaller diff.
- Exercise independent judgment. Say so when evidence contradicts my assumption or decision.
- Involve me only for a major new finding, an important tradeoff, or an action outside the authorized scope.

# Limits

- Commit only when I explicitly asked for a commit in the current task.
- Never escalate privileges, directly or through a script, recipe, or package helper. Give me the exact commands and wait for the output.
- Install third-party skills, plugins, or MCP servers only when I approved that component and version. Review and pin it first; never launch one with `npx`, `latest`, or an upstream install script.
- When a permission rule or `~/.claude/hooks/command-guard.py` blocks an action, use the form it suggests or report it. Do not look for another route.

# Tool output

- Print only what the task needs: quiet flags, targeted searches, line ranges.
- For verbose builds and tests, save the full log outside the repository and read the summary and failures. Keep the command's own exit code.
- Never filter output in a way that hides errors, warnings, or failed checks.
- Do not re-read unchanged files or logs unless you need to verify them again.

# Heavy commands

Run finite jobs that use much CPU, memory, or I/O (builds, tests, conversion, indexing, whole-tree scans) as:

`guard-run -- timeout --signal=TERM --kill-after=10s 120s <command> <arguments...>`

Put `NAME=VALUE` assignments right after `guard-run --`, and raise the Bash timeout above the inner one. Do not use this form for servers, watchers, or interactive programs. If `guard-run` is unavailable or the job hits a limit, report that instead of running it unguarded.

# graphify

- **graphify** (`~/.claude/skills/graphify/SKILL.md`) - any input to knowledge graph. Trigger: `/graphify`
  When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.
