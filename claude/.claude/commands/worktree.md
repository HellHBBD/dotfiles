---
description: Add, list, check, or merge Git worktrees with the local worktree.sh helper and Herdr.
argument-hint: "<add | list | status | merge> [branches or task]"
disable-model-invocation: true
---

Request: $ARGUMENTS

Use only `~/.local/bin/worktree.sh` (see `--help`), not raw `git worktree` or the built-in worktree tools. Never open its interactive interface. Before any change, show the `--dry-run` result and the exact command, then wait for confirmation.

- **list, status:** run `worktree.sh --json list` or `--json status` and report the result.
- **add:** `worktree.sh add "<branch>" --title "<title>" --herdr-only`. Keep a branch name the user gave exactly as written; otherwise propose a short slug. `--session` starts OpenCode, so use it only when asked. Do not start implementing the task.
- **merge:** `worktree.sh --json merge <branches in order> --target "<current branch>" --keep|--delete`.
    - Match branch names exactly, using `--json list`. The target must be the checked-out branch; never switch branches.
    - Ask whether to keep or delete the sources if the user did not say. Deleting needs clean source worktrees, and `--yes` only after confirmation.
    - Report uncommitted changes in the sources and target first. Never stash, clean, or abort them.
    - On `MERGE_CONFLICT`, resolve only unambiguous conflicts, then rerun the same command. Otherwise leave the merge state in place and ask.

Do not claim that tests ran, and do not delete OpenCode runtimes or conversation history during cleanup.
