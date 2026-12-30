#!/usr/bin/env bash
# Steps of `just boot-compatibility` that check the host and place files.
#
# usage: boot-compatibility.sh check | install
#
# check    test every precondition; changes nothing
# install  check again, then write the /etc files and the portable command line
set -euo pipefail

repo="$(realpath -- "$(dirname -- "${BASH_SOURCE[0]}")/..")"
cmdline=/etc/kernel/cmdline
problems=()
portable=

problem() { problems+=("$1"); }

read_cmdline() {
    local argument root='' path
    local -a arguments
    if ! sudo test -s "$cmdline"; then
        problem "$cmdline is missing or empty; the README shows how to create it"
        return
    fi
    if [[ "$(sudo grep -c . "$cmdline")" != 1 ]] || sudo grep -q '^[[:space:]]*#' "$cmdline"; then
        problem "$cmdline must be a single line without comments"
        return
    fi
    read -r -a arguments < <(sudo cat "$cmdline") || true
    for argument in "${arguments[@]}"; do
        case "$argument" in
        # Only correct for the hardware it was set on.
        acpi_backlight=*) continue ;;
        root=/dev/* | resume=/dev/*)
            problem "$cmdline: $argument depends on the device order; use UUID= or PARTUUID="
            ;;
        root=UUID=* | root=PARTUUID=*) root="${argument#root=}" ;;
        esac
        portable="${portable:+$portable }$argument"
    done
    if [[ -z "$root" ]]; then
        problem "$cmdline needs root=UUID=... or root=PARTUUID=..."
        return
    fi
    path="/dev/disk/by-$(tr '[:upper:]' '[:lower:]' <<<"${root%%=*}")/${root#*=}"
    [[ -e "$path" ]] || problem "$cmdline: no such root device: $root"
}

check() {
    local path parent
    [[ "$(uname -m)" == x86_64 ]] || problem 'this recipe supports only x86_64'
    [[ -d /sys/firmware/efi ]] || problem 'the system was not started in UEFI mode'
    [[ "$(findmnt --mountpoint /boot --noheadings --output FSTYPE || true)" == vfat ]] ||
        problem 'the EFI system partition (vfat) must be mounted at /boot'
    sudo test -f /boot/vmlinuz-linux || problem '/boot/vmlinuz-linux is missing; install the linux package'
    if ! sudo test -f /boot/EFI/Linux/arch-linux-fallback.efi &&
        (($(df --output=avail -BM /boot | tail -n 1 | tr -dc 0-9) < 400)); then
        problem '/boot needs 400 MiB of free space for two unified kernel images'
    fi
    for path in etc/default/grub.d/50-boot-compatibility.cfg etc/grub.d/15_uki \
        etc/kernel/os-release-fallback etc/mkinitcpio.conf etc/mkinitcpio.d/linux.preset; do
        [[ -f "$repo/boot-compatibility/$path" ]] || problem "missing in the repository: $path"
        parent="/$(dirname -- "$path")"
        [[ "$(sudo realpath -m -- "$parent")" == "$parent" ]] || problem "$parent is a link"
    done
    [[ -x "$repo/boot-compatibility/etc/grub.d/15_uki" ]] || problem '15_uki is not executable'
    # An earlier version of this recipe linked this file.
    if [[ "$(readlink /etc/grub.d/40_custom || true)" == *boot-compatibility/etc/grub.d/40_custom ]] &&
        ! sudo test -e /etc/grub.d/40_custom.pre-stow; then
        problem '/etc/grub.d/40_custom is an old link and its .pre-stow backup is missing'
    fi
    read_cmdline

    if ((${#problems[@]})); then
        printf 'Nothing was changed. Fix these first:\n' >&2
        printf ' - %s\n' "${problems[@]}" >&2
        exit 1
    fi
}

install_files() {
    if [[ "$(readlink /etc/grub.d/40_custom || true)" == *boot-compatibility/etc/grub.d/40_custom ]]; then
        sudo mv -fT -- /etc/grub.d/40_custom.pre-stow /etc/grub.d/40_custom
    fi
    "$repo/tools/install-etc.sh" boot-compatibility
    printf '%s\n' "$portable" | sudo tee /etc/kernel/.cmdline-portable.new >/dev/null
    sudo chmod 644 /etc/kernel/.cmdline-portable.new
    sudo mv -fT -- /etc/kernel/.cmdline-portable.new /etc/kernel/cmdline-portable
}

case "${1-}" in
check) check ;;
install)
    check
    install_files
    ;;
*)
    printf 'usage: boot-compatibility.sh check | install\n' >&2
    exit 2
    ;;
esac
