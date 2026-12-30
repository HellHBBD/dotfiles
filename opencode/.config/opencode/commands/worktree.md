---
description: Interpret and confirm worktree add, list, status, and merge requests.
agent: worktree
subtask: false
---

Interpret this request as add, list, status, or merge. Clarify material ambiguity
and use only the local helper script for validation and execution:

$ARGUMENTS

For add requests, create the worktree and open its Herdr terminal using
`--herdr-only` by default. Do not initialize or launch OpenCode unless the user
explicitly requests `--session`. Honor explicit `--no-session` as Git-only.
The terminal uses native tools and OpenCode permissions. Users can run `opencode`
manually in it; do not prepare sandbox variables or modify its PATH.

Use only the local helper script after confirmation for mutating operations. Do
not inspect project files, implement code, create an implementation plan,
alter explicit branch names, or run additional Git commands. Only a verified
`MERGE_CONFLICT` may dispatch the hidden `worktree-merge-resolver`.
