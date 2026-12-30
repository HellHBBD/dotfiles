---
description: Propose durable project-instruction updates from the current task or supplied evidence.
agent: build
subtask: true
---

# Propose Project-Instruction Revisions

$ARGUMENTS

Review the relevant task evidence for durable, non-obvious learnings: verified
commands, recurring pitfalls, project conventions, and genuine requirements.
Omit one-off fixes, unsupported assumptions, and generic advice.

Inspect only relevant instruction files. In OpenCode V1.19.6, global `AGENTS.md`
precedes the enabled Claude fallback. Project startup searches up to the
worktree boundary for the first matching filename family (`AGENTS.md`, enabled
`CLAUDE.md`, then deprecated `CONTEXT.md`). Configured `instructions` are
additional and file reads can attach nearby nested guidance. In trusted Codex
projects, the chain runs from the root to the working directory, preferring
`AGENTS.override.md`, then `AGENTS.md`, then configured fallback names per
directory, after global instructions. Distinguish automatically loaded files
from explicit references and inactive local notes.

Group concise diffs by target file and explain why each change matters. Never
include secrets in proposed instructions, even if the file is local or ignored.
Keep this run read-only even though it routes to Build. Return proposals to the
caller for separately authorized Build implementation; if the user rejected
an addition, do not re-propose it in the same session.
