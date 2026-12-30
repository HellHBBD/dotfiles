---
name: superpower-receiving-code-review
description: Evaluate review feedback against the codebase before accepting, rejecting, or implementing requested changes.
---

# Code Review Reception

## Evaluate feedback independently

Check suggestions against the implementation, requirements, compatibility targets,
and available evidence. Accept sound feedback, explain disagreement with evidence,
and correct your own conclusions when new evidence warrants it. Avoid performative
agreement, blind implementation, and unrequested feature expansion.

For example, check supported versions before removing a legacy fallback. Before
adding exports or storage to an apparently unused endpoint, look for callers and
external dependencies; absence of local callers is not proof it can be removed.

## Resolve dependencies

Determine which items depend on one another. Continue independent, authorized
work when another item is unclear. Consolidate remaining questions when ambiguity
materially affects correctness, scope, or a user decision. Do not override an
established design decision based on reviewer feedback alone.

## Implement and verify

Respect read-only review assignments and existing permissions. When implementation
is authorized, group related changes where that helps correctness or verification.
Verify affected behavior proportionately; isolate a fix when that is needed to
diagnose failure or establish correctness. Report implemented, rejected, blocked,
and unverified items accurately.

When explicitly authorized to reply to a GitHub inline review comment, reply in
its thread rather than creating a top-level PR comment.
