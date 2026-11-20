# Native worktree workflow

Git Worktree → Herdr Terminal → Native OpenCode Permissions.

`worktree.sh add <branch>` creates a worktree and opens its Herdr terminal at
the checkout directory. It does not initialize or launch OpenCode. Run
`opencode` manually in that terminal when ready. `--herdr-only` is the explicit
default, `--no-session` creates only the Git worktree, and `--session` explicitly
initializes a native OpenCode session and starts it in Herdr.

The helper does not inject sandbox variables, change PATH, wrap Git/OpenCode,
or create a per-worktree OpenCode runtime. Native tools use their normal cache,
authentication and data locations. Start new work from a fresh native Herdr
terminal; an existing legacy shell retains its old PATH and environment even
after its OpenCode process exits.

## Permissions and resource limits

OpenCode allows normal Build edits and asks for external-directory access,
subject to sensitive-directory denials, command restrictions and agent-specific
rules. Plan remains read-only. Subagents have their own effective permissions.
Directory checks are tool-level controls, not OS filesystem isolation; shell
commands and subprocesses retain the host user's authority. Review project
overrides and do not grant a blanket shell or `guard-run` exemption.

Inspect substantial jobs before running them, then use the independent helper:

```sh
guard-run -- timeout --signal=TERM --kill-after=10s 120s <command> <arguments...>
```

Select a longer finite timeout when justified by the actual work. Put temporary
`NAME=VALUE` assignments immediately after `guard-run --`. Resource limits do
not grant permission or replace command restrictions. Do not batch-wrap an
interactive UI, server or watcher.

## Sessions and review history

New native sessions use normal OpenCode storage, normally
`~/.local/share/opencode/opencode.db`. Worktrees of one repository may share a
project ID; each session must retain its correct checkout directory. Launch
and resume from the intended checkout rather than changing session associations.

Legacy per-worktree storage remains under
`~/.local/share/worktrees/<project>/.opencode/<branch>/`. Nothing imports,
merges, replaces or deletes these databases. A session ID alone does not select
a database. To resume a legacy session natively, use a fresh native terminal in
the existing checkout and explicitly select its data store, for example:

```sh
XDG_DATA_HOME="$HOME/.local/share/worktrees/<project>/.opencode/<branch>/data" \
  /usr/bin/opencode --session "<session-id>"
```

This is standard XDG storage selection, not a sandbox. Authentication is also
looked up in that selected data store: the old sandbox's read-only auth bind
mount is absent natively. If that store has no credentials, use OpenCode's
normal authentication flow for it; do not copy or display secrets automatically.
Leave a running legacy session alone and avoid concurrent use of its session ID.

Native CodeTrial review tools normally use the shared common-Git review store.
The separate legacy `state/review/memory.db`, pending reports and receipts remain
in place. Use the review tool's documented `--db` option or `CODETRIAL_MEMORY`
explicitly when that private store is intended; there is no implicit mount or
automatic synchronization. Check schema compatibility before any operation
that could migrate an existing review store.

Worktree cleanup retains both normal history and legacy runtime data. Legacy
sandbox helpers and their installation links remain until all consumers,
including inherited shells, are confirmed inactive. They are not part of the
new launch path. Existing sessions keep their loaded configuration; new native
sessions load the current permission rules.
