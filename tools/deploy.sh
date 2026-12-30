#!/usr/bin/env bash
# Link one Stow package into the home directory.
#
# usage: deploy.sh [--fold] [--ignore REGEX]... STOW_DIR PACKAGE
#
# A regular file in the way moves to the first free name of FILE.pre-stow,
# FILE.pre-stow.1, ...; an identical one is just replaced by the link. If Stow
# fails, the moved files return. Directories are real unless --fold is given, so
# that several packages can share one and programs do not write into a repository.
set -euo pipefail

command -v cmp >/dev/null || {
    printf 'cmp is missing; install diffutils first\n' >&2
    exit 1
}

fold=--no-folding
ignore=()
while [[ "${1-}" == --* ]]; do
    case "$1" in
    --fold) fold= ;;
    --ignore)
        ignore+=("$2")
        shift
        ;;
    *)
        printf 'Unknown option: %s\n' "$1" >&2
        exit 2
        ;;
    esac
    shift
done
stow_dir="$(realpath -- "${1:?stow directory}")"
package="${2:?package}"
[[ -d "$stow_dir/$package" ]] || {
    printf 'No such package: %s\n' "$stow_dir/$package" >&2
    exit 2
}

# Never let Stow fold a shared directory that a new account does not have yet.
mkdir -p -- "$HOME"/.config/systemd/user "$HOME"/.local/{bin,libexec,state} \
    "$HOME"/.local/share/{applications,doc}

ignored() {
    local pattern
    [[ "$1" == .stow-local-ignore ]] && return 0
    for pattern in "${ignore[@]}"; do
        [[ "$1" =~ ($pattern)$ ]] && return 0
    done
    return 1
}

sources=()
targets=()
while IFS= read -r -d '' path; do
    source="$stow_dir/$path"
    relative="${path#"$package"/}"
    target="$HOME/$relative"
    if [[ ! -e "$source" ]] || ignored "$relative"; then
        continue
    fi
    [[ -e "$target" && ! -L "$target" && ! "$target" -ef "$source" ]] || continue
    if [[ ! -f "$target" ]]; then
        printf 'Not a regular file, stopping: %s\n' "$target" >&2
        exit 1
    fi
    sources+=("$source")
    targets+=("$target")
done < <(git -C "$stow_dir" ls-files -z --cached --others --exclude-standard -- "$package")

backups=()
restore() {
    local index
    for index in "${!backups[@]}"; do
        [[ -e "${targets[index]}" || -L "${targets[index]}" ]] ||
            mv -T -- "${backups[index]}" "${targets[index]}"
    done
}
trap restore EXIT
for target in "${targets[@]}"; do
    backup="$target.pre-stow"
    number=0
    while [[ -e "$backup" || -L "$backup" ]]; do
        number=$((number + 1))
        backup="$target.pre-stow.$number"
    done
    backups+=("$backup")
    mv -T -- "$target" "$backup"
done

stow --dir "$stow_dir" --target "$HOME" --restow ${fold:+"$fold"} \
    "${ignore[@]/#/--ignore=}" "$package"
trap - EXIT

for index in "${!backups[@]}"; do
    if cmp -s -- "${backups[index]}" "${sources[index]}"; then
        rm -- "${backups[index]}"
    else
        printf 'Backed up %s to %s\n' "${targets[index]}" "${backups[index]}"
    fi
done
