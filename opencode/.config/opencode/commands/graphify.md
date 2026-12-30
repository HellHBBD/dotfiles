---
description: Build, refresh, or query a local code knowledge graph using the restricted Graphify skill.
agent: build
subtask: false
---

Before any Graphify execution, load the installed `graphify` skill with the
`skill` tool for this invocation. Do not rely on Graphify instructions
previously loaded in this conversation.

Require the reviewed definition at `~/.config/opencode/skills/graphify/SKILL.md`
(or its managed symlink target) and its paired `scripts/graphify-verify.py` in
the same configuration root. If the loaded skill's location or verifier
reference is missing or unexpected, stop and report the mismatch. Do not run
Graphify or substitute another workflow.

Invocation authorization: this command template is running because the user
explicitly invoked `/graphify $ARGUMENTS`. This satisfies the loaded skill's
explicit `/graphify` requirement for any extraction it otherwise permits. Do
not ask the user to invoke `/graphify` again or claim that no Graphify action
was requested.

The requested Graphify action is:

$ARGUMENTS

For an active-workspace build or refresh, never run `graphify update`. Subject
to the skill's prechecks and postchecks, use only:

```bash
graphify extract <workspace> --code-only --no-cluster
```

Apply the host-required `guard-run` and finite timeout from the skill around
extraction; the Graphify arguments above stay unchanged.

The local integration is reviewed for CLI 0.9.95; the loaded skill performs
the version check and defines the accepted graph/manifest shapes. Queries
remain supported only as allowed by that skill. Treat allowed external-import
stubs as traversal hints, never as verified source files.
Use the paired first-party `scripts/graphify-verify.py` for local prechecks and
postchecks. AST dependency references and source rationale annotations are
reviewed structural nodes; an unused media inventory row is not indexed content.
Do not infer semantic pollution or prescribe a clean rebuild from `file_type`
alone. Report actual verifier failures.

Do not install or upgrade software. Do not access networks, credentials, environment variables, hooks, plugins, MCP, watchers, databases, or non-code corpus contents. Inventory metadata may be checked only as specified by the paired verifier.
