#!/usr/bin/env bash
# Install the files of a package below / as root-owned copies.
#
# usage: install-etc.sh PACKAGE
#
# Root reads or runs these files, so they must not be links into a home directory.
# A link into this repository is replaced. Any other different file is first copied
# to the first free name of FILE.pre-stow, FILE.pre-stow.1, ...
set -euo pipefail

command -v cmp >/dev/null || {
    printf 'cmp is missing; install diffutils first\n' >&2
    exit 1
}

repo="$(realpath -- "$(dirname -- "${BASH_SOURCE[0]}")/..")"
package="${1:?package}"
mapfile -d '' -t files < <(git -C "$repo" ls-files -z -- "$package/etc")
((${#files[@]})) || {
    printf 'No files to install in package: %s\n' "$package" >&2
    exit 2
}

# Check everything before the first change.
for path in "${files[@]}"; do
    target="/${path#"$package"/}"
    parent="$(sudo realpath -m -- "$(dirname -- "$target")")"
    if [[ ! -f "$repo/$path" || "$parent" != "$(dirname -- "$target")" ]] ||
        sudo test -d "$target"; then
        printf 'Refusing to install %s: unexpected source or target\n' "$target" >&2
        exit 1
    fi
done

for path in "${files[@]}"; do
    source="$repo/$path"
    target="/${path#"$package"/}"
    mode=644
    [[ -x "$source" ]] && mode=755

    if sudo test -L "$target"; then
        keep=true
        [[ "$(sudo readlink -m -- "$target")" == "$repo"/* ]] && keep=
    elif sudo test -e "$target"; then
        keep=true
        if sudo cmp -s -- "$source" "$target"; then
            keep=
            [[ "$(sudo stat -c '%a %u %g' -- "$target")" == "$mode 0 0" ]] && continue
        fi
    else
        keep=
    fi

    if [[ -n "$keep" ]]; then
        backup="$target.pre-stow"
        number=0
        while sudo test -e "$backup" || sudo test -L "$backup"; do
            number=$((number + 1))
            backup="$target.pre-stow.$number"
        done
        sudo cp -a --update=none-fail -- "$target" "$backup"
        # grub-mkconfig runs every executable file in this directory.
        if [[ "$target" == /etc/grub.d/* ]] && ! sudo test -L "$backup"; then
            sudo chmod a-x -- "$backup"
        fi
        printf 'Backed up %s to %s\n' "$target" "$backup"
    fi

    # Replace the target in one step; it is never missing or partly written.
    new="$(dirname -- "$target")/.$(basename -- "$target").new"
    sudo install -d -m 755 -- "$(dirname -- "$target")"
    sudo install -o root -g root -m "$mode" -T -- "$source" "$new"
    sudo mv -fT -- "$new" "$target"
    printf 'Installed %s\n' "$target"
done
