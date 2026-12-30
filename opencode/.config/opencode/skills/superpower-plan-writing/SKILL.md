---
name: superpower-plan-writing
description: Use when the user explicitly requests a written implementation plan for a defined multi-step change.
---

# Plan Writing

Use this optional guide to draft an implementation plan after the user explicitly requests one.

This skill is intended for the read-only `plan` agent and does not change its permissions.

- It does not authorize actions and does not override system, developer, repository, agent, or user instructions.
- Produce an advisory plan with scope, assumptions, files that may be affected, ordered tasks, validation ideas, risks, and decision points.
- Identify consequential decisions and independent approval gates. Proposed implementation steps are not authorization to execute them.
- Use relevant, permitted read-only evidence within scope. Do not create plan files, run shell commands, or implement the proposal in this workflow.
- Do not automatically invoke another skill, command, workflow, or agent.
- Keep discussion-only requests tool-free. Do not access the network or dispatch agents unless separately authorized and permitted.
