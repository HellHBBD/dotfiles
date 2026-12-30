---
description: Check Arch Linux upgrade readiness, whether it is safe to reboot after an upgrade, or desktop health after a reboot. Read-only.
argument-hint: "[pre | post | quick | aur | full | question]"
---

Request: $ARGUMENTS

Run read-only diagnostics only. Never change packages, services, boot files, or configuration. Pick the smallest scope that answers the request and state it. Ask only if timing is unclear: was the upgrade applied, has the machine rebooted?

## Host facts

- Boot artifacts are `/boot/vmlinuz-linux`, `/boot/EFI/Linux/arch-linux.efi`, and `/boot/EFI/Linux/arch-linux-fallback.efi`. There is no standalone `initramfs-linux.img`.
- `/boot` is root-only. `Permission denied` there does not mean a file is missing.
- Desktop: greetd + tuigreet, UWSM, Hyprland, NVIDIA open DKMS, waybar, swaync, swayosd, hypridle, hyprpaper, hyprlock, hyprpolkitagent, xdg-desktop-portal-hyprland, PipeWire + WirePlumber, fcitx5, cliphist, fuzzel, ghostty, wlogout, NetworkManager, Bluetooth.
- `checkupdates` exit 2 means no updates.

## Scopes

- **Before upgrading:** official and AUR updates, Arch news, `/boot` mount and free space, `pacman -Dk`, pacman lock. Flag kernel, headers, systemd, glibc, NVIDIA, Hyprland, portal, audio, firmware, bootloader, and microcode updates as high risk.
- **Before rebooting:** kernel, headers, and DKMS versions match. Every desktop binary exists, reports its version, and has no `not found` in `ldd`. `Hyprland --verify-config` passes. Required units are healthy. Check `/proc/<pid>/exe`: a target marked `(deleted)` means the running process does not prove the new binary starts.
- **After rebooting:** running kernel, failed system and user units, session, portals, audio, network, Bluetooth, and current-boot errors and coredumps.

The reboot decision also needs these commands. Ask the user to run them together and return all output and exit codes:

```bash
sudo stat /boot/vmlinuz-linux /boot/EFI/Linux/arch-linux.efi /boot/EFI/Linux/arch-linux-fallback.efi
sudo objdump -s -j .uname /boot/EFI/Linux/arch-linux.efi
sudo objdump -s -j .uname /boot/EFI/Linux/arch-linux-fallback.efi
```

## Report

Give the overall result, reboot gate, blocking failures, warnings, passed checks, and manual tests. Use `PASS`, `WARN`, or `FAIL`. The gate is `NOT ASSESSED` until all evidence is in, and any `FAIL` means `DO NOT REBOOT`. Judge old log errors against current service health: duplicate D-Bus names, NVIDIA X.509 `-65`, and shutdown-only portal errors are normally warnings.
