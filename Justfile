set shell := ["bash", "-euo", "pipefail", "-c"]

repo := justfile_directory()
home := env("HOME")

# 顯示 Just target 之間的靜態依賴樹
default:
    @python3 "{{ repo }}/tools/just-tree.py"

# 顯示所有 target 或指定 target 的靜態依賴樹
tree target="":
    @python3 "{{ repo }}/tools/just-tree.py" "{{ target }}"

# 建立或更新指定 Stow 套件的符號連結；衝突的一般檔案會先備份為 .pre-stow
stow package:
    "{{ repo }}/tools/deploy.sh" --fold "{{ repo }}" "{{ package }}"

# 逐檔建立連結並保留實體目錄，讓多個套件共用目錄，執行期檔案也不會寫進儲存庫
link package:
    "{{ repo }}/tools/deploy.sh" "{{ repo }}" "{{ package }}"

# 移除指定 Stow 套件的符號連結
unstow package:
    stow \
        --dir "{{ repo }}" \
        --target "{{ home }}" \
        --delete \
        "{{ package }}"

# 基礎設定

# 建立共用格式化工具設定的 Stow 符號連結
formatters:
    just stow formatters

# 檢查 AUR helper
[private]
yay:
    @command -v yay >/dev/null || { \
        printf '%s\n' "找不到 yay，請先安裝 yay" >&2; \
        exit 1; \
    }

# 安裝固定版本的 OpenCode v1，並連結整個設定套件
opencode: opencode-v1 opencode-config

# 安裝固定版本並驗證 SHA-256 的 OpenCode v1；官方套件庫的 opencode 已是 v2
opencode-v1:
    if [ "$(pacman -Q opencode-bin 2>/dev/null)" = 'opencode-bin 1.19.6-1' ]; then \
        printf '%s\n' 'opencode-bin 1.19.6 已安裝，略過'; \
    elif ! pacman -Q dotfiles-opencode-v1 >/dev/null 2>&1; then \
        build="$(mktemp -d)"; \
        trap 'rm -rf -- "$build"' EXIT; \
        cp "{{ repo }}/pkgbuilds/dotfiles-opencode-v1/PKGBUILD" "$build/"; \
        cd "$build"; \
        makepkg --syncdeps --install; \
    fi
    opencode --version | grep -Fx 1.19.6

# 連結 OpenCode 設定，不安裝程式
opencode-config:
    just link opencode

# 安裝 Claude Code、套用全域設定，並註冊使用者層級的 MCP servers
claude: yay opencode-config
    yay -S --needed claude-code
    just link claude
    claude mcp get zhtw >/dev/null 2>&1 || claude mcp add --scope user zhtw -- "{{ home }}/.claude/mcp/knowledge-mcp.sh" zhtw
    claude mcp get hackmd >/dev/null 2>&1 || claude mcp add --scope user hackmd -- "{{ home }}/.claude/mcp/knowledge-mcp.sh" hackmd
    claude mcp get moodle >/dev/null 2>&1 || claude mcp add --scope user moodle -- "{{ home }}/.claude/mcp/knowledge-mcp.sh" moodle
    claude mcp get playwright >/dev/null 2>&1 || claude mcp add --scope user playwright -- node "{{ home }}/.config/opencode/scripts/playwright-mcp-launcher.js"
    claude mcp get superlogical >/dev/null 2>&1 || claude mcp add --scope user --transport http superlogical https://www.superlogical.com/rex/community-mcp

# 安裝固定版本的 MCP 程式；zhtw 與 hackmd 會從固定 commit 編譯
mcp-runtimes: scripts
    command -v cargo >/dev/null || sudo pacman -S --needed rust
    sudo pacman -S --needed git nodejs python
    "{{ home }}/.local/bin/guard-run" -- timeout --signal=TERM --kill-after=10s 1800s \
        python3 "{{ repo }}/tools/install-mcp-runtimes.py"

# 安裝 Claude 與 Codex 用量視窗排程及 quota 指令，但不啟用（啟用後會送出模型請求）
usage-windows: yay opencode claude
    yay -S --needed openai-codex-bin
    just link claude-window
    just link opencode-window-shadow
    just link quota
    state="{{ home }}/.cache/codex-ping-tests/adaptive-state.json"; \
    if [ ! -e "$state" ]; then \
        mkdir -p "$(dirname "$state")"; \
        (umask 077; printf '%s\n' '{"last_attempt": 0, "last_success": 0}' >"$state"); \
    fi
    systemctl --user daemon-reload
    @printf '%s\n' '登入 Claude、Codex 與 OpenCode 後，再依 README 啟用排程'

# 部署選用的私人 overlay；預設位置為 ~/dotfiles-private
private directory=(home / "dotfiles-private"):
    test -d "{{ directory }}" || { printf '%s\n' '找不到私人 overlay：{{ directory }}' >&2; exit 1; }
    for package in "{{ directory }}"/*/; do \
        "{{ repo }}/tools/deploy.sh" "{{ directory }}" "$(basename "$package")"; \
    done

# 格式化儲存庫內所有支援的檔案
format:
    stylua $(git ls-files '*.lua')
    ruff format $(git ls-files '*.py')
    shfmt -w $(git ls-files '*.sh' 'bash/.bash*' 'system-bash/etc/bash.bashrc' 'spotify/.local/bin/spotify-wayland' 'hyprland/.config/uwsm/env' 'boot-compatibility/etc/grub.d/*' 'boot-compatibility/etc/mkinitcpio.d/*' 'extra/.xinitrc' 'pkgbuilds/*/PKGBUILD')
    prettier --write $(git ls-files '*.json' '*.jsonc' '*.css' '*.md')
    taplo format $(git ls-files '*.toml')
    just --fmt

# 檢查格式化設定與檔案格式，不修改檔案
format-check:
    test "$(cat stylua.toml)" = "$(cat formatters/.config/stylua/stylua.toml)"
    test "$(cat .editorconfig)" = "$(cat formatters/.editorconfig)"
    test "$(cat .clang-format)" = "$(cat formatters/.clang-format)"
    test "$(cat .prettierrc.json)" = "$(cat formatters/.config/prettier/config.json)"
    test "$(cat pyproject.toml)" = "$(cat formatters/.config/ruff/pyproject.toml)"
    test "$(cat taplo.toml)" = "$(cat formatters/.config/taplo/taplo.toml)"
    stylua --check $(git ls-files '*.lua')
    ruff format --check $(git ls-files '*.py')
    shfmt -d $(git ls-files '*.sh' 'bash/.bash*' 'system-bash/etc/bash.bashrc' 'spotify/.local/bin/spotify-wayland' 'hyprland/.config/uwsm/env' 'boot-compatibility/etc/grub.d/*' 'boot-compatibility/etc/mkinitcpio.d/*' 'extra/.xinitrc' 'pkgbuilds/*/PKGBUILD')
    prettier --check $(git ls-files '*.json' '*.jsonc' '*.css' '*.md')
    taplo format --check $(git ls-files '*.toml')
    just --fmt --check

# 以 root 擁有的副本套用 `/etc` 下的系統 Bash 設定
system-bash:
    sudo pacman -S --needed bash bash-completion
    "{{ repo }}/tools/install-etc.sh" system-bash

# 啟用繁體中文 locale 並以 root 擁有的副本設定系統預設語言
system-locale:
    sudo -v
    if ! sudo grep -Eq '^[[:space:]]*zh_TW\.UTF-8[[:space:]]+UTF-8([[:space:]]|$)' /etc/locale.gen; then \
        if sudo grep -Eq '^[[:space:]]*#[[:space:]]*zh_TW\.UTF-8[[:space:]]+UTF-8([[:space:]]|$)' /etc/locale.gen; then \
            sudo sed -i -E 's@^[[:space:]]*#[[:space:]]*zh_TW\.UTF-8[[:space:]]+UTF-8([[:space:]]|$)@zh_TW.UTF-8 UTF-8@' /etc/locale.gen; \
        else \
            printf '%s\n' '找不到 zh_TW.UTF-8 UTF-8 locale 定義，停止作業' >&2; \
            exit 1; \
        fi; \
    fi
    if ! sudo grep -Eq '^[[:space:]]*en_US\.UTF-8[[:space:]]+UTF-8([[:space:]]|$)' /etc/locale.gen; then \
        if sudo grep -Eq '^[[:space:]]*#[[:space:]]*en_US\.UTF-8[[:space:]]+UTF-8([[:space:]]|$)' /etc/locale.gen; then \
            sudo sed -i -E 's@^[[:space:]]*#[[:space:]]*en_US\.UTF-8[[:space:]]+UTF-8([[:space:]]|$)@en_US.UTF-8 UTF-8@' /etc/locale.gen; \
        else \
            printf '%s\n' '找不到 en_US.UTF-8 UTF-8 locale 定義，停止作業' >&2; \
            exit 1; \
        fi; \
    fi
    "{{ repo }}/tools/install-etc.sh" system-locale
    sudo locale-gen

# 建立一般與 fallback UKI、GRUB removable loader 等可攜式 UEFI 開機環境
boot-compatibility:
    "{{ repo }}/tools/boot-compatibility.sh" check
    sudo pacman -S --needed \
        grub \
        efibootmgr \
        mkinitcpio \
        linux-firmware \
        sof-firmware \
        alsa-firmware \
        wireless-regdb \
        amd-ucode \
        intel-ucode
    "{{ repo }}/tools/boot-compatibility.sh" install
    sudo mkinitcpio -P
    sudo grub-install \
        --target=x86_64-efi \
        --efi-directory=/boot \
        --bootloader-id=GRUB \
        --removable \
        --recheck
    sudo grub-mkconfig -o /boot/grub/grub.cfg

# 檢查 UEFI loader、UKI、cmdline、microcode 與 fallback modules，不修改既有開機產物
boot-compatibility-check:
    sudo sh -eu -c ' \
        test "$(findmnt --target /boot --noheadings --output FSTYPE)" = vfat; \
        test -f /boot/EFI/BOOT/BOOTX64.EFI; \
        test -f /boot/EFI/Linux/arch-linux.efi; \
        test -f /boot/EFI/Linux/arch-linux-fallback.efi; \
        test -f /boot/grub/grub.cfg; \
        test -x /etc/grub.d/15_uki; \
        sh -n /etc/grub.d/15_uki; \
        if [ -e /etc/grub.d/15_uki.pre-stow ]; then test ! -x /etc/grub.d/15_uki.pre-stow; fi; \
        test -f /etc/default/grub.d/50-boot-compatibility.cfg; \
        grep -Fx "GRUB_DEFAULT=saved" /etc/default/grub.d/50-boot-compatibility.cfg; \
        grep -Fx "GRUB_SAVEDEFAULT=true" /etc/default/grub.d/50-boot-compatibility.cfg; \
        test -z "$(find /etc/grub.d /etc/kernel /etc/mkinitcpio.d -xtype l -print)"; \
        ! grep -Fq "Arch Linux (UKI)" /boot/grub/grub.cfg; \
        test -s /etc/kernel/cmdline-portable; \
        ! grep -Eq "(^| )acpi_backlight=" /etc/kernel/cmdline-portable; \
        ! grep -Eq "(^| )(root|resume)=/dev/" /etc/kernel/cmdline /etc/kernel/cmdline-portable; \
        grep -Eq "(^| )root=(UUID|PARTUUID)=" /etc/kernel/cmdline-portable \
    '
    test "$(sudo rg -c '^[[:space:]]*set blsuki_save_default=true[[:space:]]*$' /boot/grub/grub.cfg)" -eq 1
    test "$(sudo rg -c '^[[:space:]]*uki[[:space:]]*$' /boot/grub/grub.cfg)" -eq 1
    generated_config="$(sudo mktemp)"; \
    trap 'sudo rm -f "$generated_config"' EXIT; \
    sudo grub-mkconfig -o "$generated_config"; \
    test "$(sudo rg -c '^[[:space:]]*set blsuki_save_default=true[[:space:]]*$' "$generated_config")" -eq 1; \
    test "$(sudo rg -c '^[[:space:]]*uki[[:space:]]*$' "$generated_config")" -eq 1
    for uki in /boot/EFI/Linux/arch-linux.efi /boot/EFI/Linux/arch-linux-fallback.efi; do \
        early_contents="$(sudo lsinitcpio --early "$uki")"; \
        for microcode in AuthenticAMD GenuineIntel; do \
            grep -Fq "$microcode" <<<"$early_contents"; \
        done; \
    done
    fallback_contents="$(sudo lsinitcpio /boot/EFI/Linux/arch-linux-fallback.efi)"; \
    for module in vmd nvme ahci uas usb_storage; do \
        module_path="$(modinfo -F filename "$module")"; \
        if [ "$module_path" != '(builtin)' ]; then \
            grep -Fq "${module_path##*/}" <<<"$fallback_contents"; \
        fi; \
    done
    default_cmdline="$(sudo objcopy --dump-section .cmdline=/dev/stdout /boot/EFI/Linux/arch-linux.efi | tr '\0' '\n')"; \
    fallback_cmdline="$(sudo objcopy --dump-section .cmdline=/dev/stdout /boot/EFI/Linux/arch-linux-fallback.efi | tr '\0' '\n')"; \
    default_osrelease="$(sudo objcopy --dump-section .osrel=/dev/stdout /boot/EFI/Linux/arch-linux.efi | tr '\0' '\n')"; \
    fallback_osrelease="$(sudo objcopy --dump-section .osrel=/dev/stdout /boot/EFI/Linux/arch-linux-fallback.efi | tr '\0' '\n')"; \
    if sudo grep -Eq '(^| )acpi_backlight=' /etc/kernel/cmdline; then \
        grep -Eq '(^| )acpi_backlight=' <<<"$default_cmdline"; \
    fi; \
    ! grep -Eq '(^| )acpi_backlight=' <<<"$fallback_cmdline"; \
    grep -Fx 'PRETTY_NAME="Arch Linux"' <<<"$default_osrelease"; \
    grep -Fx 'PRETTY_NAME="Arch Linux (fallback)"' <<<"$fallback_osrelease"

# 安裝並套用使用者與系統 Bash 設定，以及 alias 與函式用到的指令
bash: system-bash
    sudo pacman -S --needed stow eza fzf jq less man-db pacman-contrib
    just stow bash

# 安裝 Git 並套用 Git 使用者設定；姓名、信箱與簽署金鑰放在 ~/.config/git/identity
git:
    sudo pacman -S --needed git git-delta gnupg stow
    "{{ repo }}/tools/deploy.sh" --ignore '\.xinitrc' "{{ repo }}" extra

# 安裝 Ghostty 並套用終端機設定
ghostty:
    sudo pacman -S --needed ghostty stow
    just stow ghostty

# 安裝個人指令與私有 helper，不接管既有 ~/.local 內容
scripts:
    sudo pacman -S --needed fd fzf git github-cli gum jq python reflector stow
    just link script

# 安裝 tmux 並套用 tmux 設定
tmux: scripts
    sudo pacman -S --needed tmux lazygit stow
    just link tmux

# Link the optional Rex configuration and initializer as individual files
rex:
    just link rex

# Remove the Rex package's managed links
rex-unstow:
    stow \
        --dir "{{ repo }}" \
        --target "{{ home }}" \
        --delete \
        --no-folding \
        rex

# 透過 `yay` 安裝 Herdr 並套用設定
herdr: yay
    yay -S --needed herdr-bin
    just link herdr

# 安裝 headless Neovim 與格式化工具，並套用編輯器設定
nvim-headless: formatters
    sudo pacman -S --needed \
        neovim \
        nodejs \
        npm \
        luarocks \
        stylua \
        shfmt \
        ruff \
        prettier \
        taplo-cli \
        ripgrep \
        fd \
        tree-sitter-cli \
        lazygit \
        unzip \
        stow
    just stow nvim

# 安裝 Neovim 的 Wayland clipboard 整合
nvim: nvim-headless
    sudo pacman -S --needed wl-clipboard

# Hyprland 外部元件

# 安裝 SwayNC 並套用通知中心設定
swaync:
    sudo pacman -S --needed \
        swaync \
        libnotify \
        stow
    just stow swaync

# 安裝 SwayOSD 並套用音量與亮度 OSD 設定
swayosd:
    sudo pacman -S --needed \
        swayosd \
        stow
    sudo usermod --append --groups video "$(id -un)"
    just stow swayosd

# 套用並啟用 systemd-oomd 記憶體壓力保護
systemd-oomd:
    "{{ repo }}/tools/install-etc.sh" systemd-oomd
    sudo systemctl daemon-reload
    sudo systemctl enable --now systemd-oomd.service
    sudo systemctl set-property --runtime "user@$(id -u).service" \
        ManagedOOMSwap=kill \
        ManagedOOMMemoryPressure=kill \
        ManagedOOMMemoryPressureLimit=40% \
        ManagedOOMMemoryPressureDurationSec=20s
    sudo systemctl restart systemd-oomd.service

# 安裝 Waybar 並套用狀態列與相關元件設定
waybar: swaync
    sudo pacman -S --needed \
        waybar \
        jq \
        playerctl \
        networkmanager \
        bluez \
        bluez-utils \
        plasma-nm \
        bluedevil \
        pipewire \
        pipewire-pulse \
        wireplumber \
        pavucontrol \
        fuzzel \
        grim \
        slurp \
        hyprpicker \
        wl-clipboard \
        ttf-jetbrains-mono-nerd \
        noto-fonts-cjk \
        stow
    just stow waybar

# 安裝 Fuzzel 並套用應用程式啟動器設定
fuzzel:
    sudo pacman -S --needed fuzzel stow
    just stow fuzzel

# 安裝 Cliphist 並套用剪貼簿歷史設定
cliphist: fuzzel
    sudo pacman -S --needed cliphist wl-clipboard stow
    just link cliphist
    systemctl --user daemon-reload

# 安裝 Fcitx 5 與 Rime，連結手寫的 Rime 設定；輸入法清單只在尚未存在時複製
rime:
    sudo pacman -S --needed \
        fcitx5 \
        fcitx5-gtk \
        fcitx5-qt \
        fcitx5-configtool \
        fcitx5-rime \
        stow
    just link rime
    mkdir -p "{{ home }}/.config/fcitx5"
    cp --update=none -- "{{ repo }}"/rime/seed/* "{{ home }}/.config/fcitx5/"

# 透過 `yay` 安裝 Espanso、套用一般片語，並啟用套件提供的 user service
espanso: yay
    yay -S --needed espanso-wayland
    just link espanso
    systemctl --user daemon-reload
    systemctl --user enable --now espanso.service

# 透過 `yay` 安裝 Wlogout 並套用電源選單設定
wlogout: yay
    yay -S --needed wlogout
    sudo pacman -S --needed stow
    just stow wlogout

# 透過 `yay` 安裝 Spotify，並設定原生 Wayland 啟動
spotify: yay
    yay -S --needed spotify
    sudo pacman -S --needed stow
    just link spotify

# 安裝 Zen Browser
zen: yay
    yay -S --needed zen-browser-bin

# 為已安裝的 Arch kernel 建置 NVIDIA open DKMS 驅動；僅適用 Turing 以後的顯示卡
nvidia:
    headers=(); \
    for kernel in linux linux-lts linux-zen linux-hardened; do \
        if pacman -Q "$kernel" >/dev/null 2>&1; then headers+=("$kernel-headers"); fi; \
    done; \
    if [ "${#headers[@]}" -eq 0 ]; then \
        printf '%s\n' '找不到支援的 kernel 套件，停止作業' >&2; \
        exit 1; \
    fi; \
    sudo pacman -S --needed "${headers[@]}" nvidia-open-dkms nvidia-utils nvidia-prime egl-wayland

# 安裝 linux-firmware 未包含的額外韌體，供可攜式磁碟在其他硬體上開機
firmware: yay
    sudo pacman -S --needed \
        linux-firmware-broadcom \
        linux-firmware-liquidio \
        linux-firmware-mellanox \
        linux-firmware-nfp \
        linux-firmware-qlogic
    yay -S --needed aic94xx-firmware ast-firmware upd72020x-fw wd719x-firmware

# 安裝常用桌面應用程式
apps: yay zen spotify
    sudo pacman -S --needed discord firefox libreoffice-still libreoffice-still-zh-tw obs-studio
    yay -S --needed localsend-bin rustdesk-bin

# 安裝 Intel 與 NVIDIA 混合顯示卡的 Steam 與 32-bit Vulkan 驅動
steam:
    @pacman-conf --repo-list | grep -Fx multilib >/dev/null || { \
        printf '%s\n' '請先在 /etc/pacman.conf 啟用 [multilib] 後再執行 just steam' >&2; \
        exit 1; \
    }
    @locale -a | grep -Fx en_US.utf8 >/dev/null || { \
        printf '%s\n' '找不到 en_US.UTF-8；請先執行 just system-locale' >&2; \
        exit 1; \
    }
    sudo pacman -Syu --needed \
        steam \
        xorg-xwayland \
        nvidia-utils \
        lib32-nvidia-utils \
        vulkan-intel \
        lib32-vulkan-intel \
        ntsync-autoload

# 備份既有 Dolphin 偏好並建立 Stow 符號連結
dolphin:
    just link dolphin
    bash "{{ home }}/.local/bin/dolphin-apply-view-properties"

# 安裝並套用 Hyprland、桌面元件與相關整合設定
hyprland: ghostty tmux swaync swayosd waybar fuzzel cliphist rime espanso wlogout zen
    sudo pacman -S --needed \
        hyprland \
        hyprshutdown \
        uwsm \
        hyprpaper \
        hyprlock \
        hypridle \
        hyprpolkitagent \
        polkit \
        xdg-desktop-portal \
        xdg-desktop-portal-hyprland \
        xdg-desktop-portal-gtk \
        dolphin \
        grim \
        slurp \
        hyprpicker \
        brightnessctl \
        ddcutil \
        python-gobject \
        gtk4 \
        libadwaita \
        upower \
        attr \
        ttf-jetbrains-mono-nerd \
        noto-fonts-cjk \
        noto-fonts-emoji \
        stow

    sudo systemctl enable --now NetworkManager.service
    sudo systemctl enable --now bluetooth.service

    systemctl --user daemon-reload
    just dolphin
    just stow hyprland

# 安裝 `greetd` 與 `greetd-tuigreet`，並以 root 擁有的副本套用設定與 PAM；不啟用服務
login-manager:
    sudo pacman -S --needed greetd greetd-tuigreet gnome-keyring
    "{{ repo }}/tools/install-etc.sh" greetd

# 安裝完整 Hyprland 桌面環境與登入管理員
desktop: login-manager hyprland
    @printf '%s\n' "桌面套件與設定已完成"

# 安裝 headless server 的終端開發環境與個人 scripts
server: bash git nvim-headless tmux
    @printf '%s\n' "Server dotfiles 已完成"

# 安裝並套用 Bash、Git、Neovim、系統 locale 與 Hyprland 核心設定
all: bash git nvim system-locale hyprland
    @printf '%s\n' "所有 dotfiles 已完成"
