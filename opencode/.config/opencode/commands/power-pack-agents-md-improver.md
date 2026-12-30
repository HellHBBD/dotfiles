---
description: Audit relevant project instructions read-only and propose focused improvements.
agent: code-reviewer
subtask: true
---

# Project-Rules Quality Report

Audit the applicable project instructions for this request:

$ARGUMENTS

Scope discovery to the requested workspace and relevant paths. Distinguish
automatically loaded instructions from explicit references, local notes, and
inactive alternatives. Verify behavior against the installed harness:

- OpenCode V1.19.6 loads global `AGENTS.md` or its enabled Claude fallback.
  At project startup it searches up to the worktree boundary, using the first
  filename family with matches (`AGENTS.md`, enabled `CLAUDE.md`, then deprecated
  `CONTEXT.md`). Configured `instructions` are additional; file reads can attach
  nearby nested guidance. `AGENTS.override.md` has no native override role.
- In trusted Codex projects, discovery walks from the project root to the
  working directory. At each level it selects `AGENTS.override.md`, `AGENTS.md`,
  or a configured fallback; the global override or global instructions come
  first. Do not assume arbitrary local Markdown files are automatically loaded.

Report sources and scope, prioritized findings with evidence, and focused
proposed diffs with reasons. Check for stale commands, hidden requirements,
conflicting instructions, and unnecessary context. Do not store secrets in
instruction files, including local or Git-ignored files. Keep this command
read-only; hand proposed edits to Build for separately authorized implementation.
