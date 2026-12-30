---
description: Make focused, behavior-preserving refactors for clarity and maintainability.
agent: refactor-cleaner
subtask: true
---

$ARGUMENTS

Inspect the requested code and its relevant callers. Prefer the smallest coherent,
behavior-preserving refactor that addresses a concrete maintenance problem. Keep
public contracts and existing project conventions unless the user authorizes a
change. For an assessment-only request, propose changes without applying them.

Use patterns only when they fit the problem. For example, extract repeated domain
logic when it represents one shared rule, not just similar syntax. Before
simplifying branches or splitting a function, check error behavior, evaluation
order, and observable side effects. Preserve transaction and async boundaries
unless the task specifically authorizes changing them.

Verify affected behavior with proportionate project checks. Report actual changes,
verification and meaningful trade-offs or remaining risks. Provide migration
instructions, performance measurements, comprehensive test additions, external
analysis, or dashboards only when required by the task or project contract. Use
actual evidence and approved tools; report unavailable checks or integrations.
