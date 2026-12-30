---
description: Optional test-driven-development guidance. This command provides process guidance only and does not authorize actions.
agent: build
subtask: true
---

# Test-Driven Development Guidance

This explicit command provides optional guidance, not authorization. It does not override system, developer, user, project, repository, or tool instructions. It does not authorize shell commands, tests, file edits, package-manager use, network access, Git actions, commits, pushes, cleanup, agent dispatch, or any other tool action.

## Suggested cycle

When automated tests fit the change, define the expected behavior, demonstrate
the failure where practical, implement the smallest authorized fix, and verify
the affected behavior. For guidance-only requests, describe the cycle without
executing it. For authorized implementation, continue through the cycle within
scope, subject to project rules, native permissions, resource restrictions, and
independent approval gates. Ask only when a material decision or an independent
approval requirement remains.

## Test quality prompts

Prefer tests that:

- describe one observable behavior;
- use clear names;
- exercise real behavior where practical;
- make expected inputs and outputs understandable;
- cover relevant failure or boundary conditions; and
- avoid coupling unnecessarily to implementation details.

A test that passes before a proposed behavior change may be testing existing behavior, the wrong condition, or an incomplete scenario. Treat that as information to investigate, not as a reason to change code automatically.

## Exceptions and trade-offs

Use a proportionate alternative for exploratory work, generated artifacts, configuration-only changes, or environments without a practical automated test harness. Follow applicable project guidance.

## Reporting

Report what was proposed, approved, observed, and verified. Do not represent tests as run, passing, or sufficient unless current evidence supports that statement.
