# Rex

The optional `rex` Stow package was verified with Rex Server and CLI
1.0.2-snapshot.3035 (API revision 37) and Rex Rune 0.16.4 on Arch Linux.
`just rex` links the three Lua files and `rex-init.sh` individually. Session
state, sockets, Rune workspace and shortcuts, host permissions, and local backups
stay outside this package.

## Dependencies

- GNU Stow and `just` for deployment. Install Rex Server, the Rex CLI, and Rune
  separately.
- Bash, `jq`, and `flock` (util-linux) for `rex-init.sh`.
- `fd`, `fzf`, and GNU coreutils for the project sessionizer.
- Git and Lazygit for the Lazygit popup.

For the project picker, open **Settings → Remote Hosts** in Rune, select the
trusted local host at `unix:///run/user/<uid>/rex/server.sock`, and enable
**Allow script prompts** for that host. This allows Lua scripts on that host
to display picker and input dialogs in Rune. Remote Control is independent
and can stay off. Both preferences remain local to Rune.

## Deploy

On a fresh install with no conflicts, run `just -f "$HOME/dotfiles/Justfile" rex`.
For existing regular files that match the repository copies, use the following
Bash block. It checks all four files before moving any, then saves the
originals under a timestamped directory in your home. If the checks find a
symlink or a different file, resolve the discrepancy before deploying.

```bash
bash <<'BASH'
set -euo pipefail
repo="$HOME/dotfiles"
paths=(
    .config/rex/init.lua
    .config/rex/tmux_workflows.lua
    .config/rex/tmux_sessionizer.lua
    .local/bin/rex-init.sh
)
for path in "${paths[@]}"; do
    if [[ -L "$HOME/$path" || ! -f "$HOME/$path" ]] ||
        ! cmp -s -- "$HOME/$path" "$repo/rex/$path"; then
        printf 'Review this file before deployment: %s\n' "$HOME/$path" >&2
        exit 1
    fi
done
backup=$(mktemp -d -- "$HOME/rex-pre-stow-$(date +%Y%m%dT%H%M%S%z).XXXXXX")
printf 'Rex backup: %s\n' "$backup"
mkdir -p -- "$backup/.config/rex" "$backup/.local/bin"
for path in "${paths[@]}"; do
    mv -T -- "$HOME/$path" "$backup/$path"
done
just -f "$repo/Justfile" rex
BASH
```

If deployment stops after printing the backup path, keep that directory.
After removing any Rex package links that were created, restore the originals
that were moved, to their now-vacant paths.

Validate the installed Lua files. To load the configuration into a running
local server and create the default sessions, run the following commands
manually. The initializer keeps existing sessions and skips absent project
directories. It expects the standard local socket at
`/run/user/<uid>/rex/server.sock`.

```bash
rex config check "$HOME/.config/rex/init.lua"
rex --autostart=false -S "unix:///run/user/$(id -u)/rex/server.sock" config reload
"$HOME/.local/bin/rex-init.sh"
```

In Rune, check `Ctrl+Space` then `Ctrl+S` for prefix forwarding, `b` and `h`
for the default sessions, `f` for the picker, and `t` and `g` for popups.
Try the Lazygit popup from a Git working tree.

## Roll back

For a fresh installation, run `just -f "$HOME/dotfiles/Justfile" rex-unstow`.
If you migrated existing files, set `backup` to the full directory printed
during deployment and run the block below. The backup copies remain available.

```bash
test -d "${backup:?Set backup to the directory printed during deployment}" &&
    just -f "$HOME/dotfiles/Justfile" rex-unstow &&
    mkdir -p -- "$HOME/.config/rex" "$HOME/.local/bin" &&
    cp -p --update=none-fail -- "$backup/.config/rex/"*.lua "$HOME/.config/rex/" &&
    cp -p --update=none-fail -- "$backup/.local/bin/rex-init.sh" "$HOME/.local/bin/"
```

If you already reloaded Rex, validate and reload again after restoring the
files. Unlinking or restoring configuration leaves Rex sessions in place.
