# dotfiles

Arch Linux 個人桌面與純伺服器設定，使用 GNU Stow 與 `just` 管理。`Justfile` 是唯一的套件清單。

本儲存庫只放一般設定。身分、個人片語與專案清單放在選用的私人 overlay；token 與金鑰不放進任何儲存庫。

## 還原步驟

在已完成基本安裝、可連線網路且可使用 `sudo` 的 Arch Linux 上，以一般使用者依序執行。使用者名稱不限。

各步驟的標記：

- **手動**：recipe 不會代勞。
- **sudo**：會要求管理者權限。
- **硬體**：只適用特定硬體。
- **未測試**：未在乾淨環境中驗證。

步驟 1 到 4、步驟 8 的 `just private`，以及步驟 5 與 6 中沒有標記「未測試」的 recipe，已在乾淨的 Arch 容器中以不同的使用者名稱演練；容器的設定檔是複製進去的，沒有測試從 GitHub 下載。容器沒有圖形工作階段，因此桌面本身的顯示與操作並未測試。

### 1. 基本工具（sudo）

```bash
sudo pacman -S --needed git just stow base-devel
```

### 2. 安裝 yay（手動、sudo）

先閱讀 [yay 安裝說明](https://github.com/Jguer/yay/blob/next/README.md#installation) 與 `PKGBUILD`，再執行：

```bash
git clone https://aur.archlinux.org/yay.git /tmp/yay
cd /tmp/yay
makepkg -si
```

純伺服器不需要這一步。

### 3. 下載設定

```bash
git clone https://github.com/HellHBBD/dotfiles.git ~/dotfiles
cd ~/dotfiles
```

### 4. 安裝一般設定（sudo）

桌面：

```bash
just all
```

包含 Bash、Git、Neovim、locale、tmux、個人指令，以及 Hyprland、Waybar、Fuzzel、Espanso、Rime、Zen Browser 等桌面元件，並啟用 NetworkManager 與 Bluetooth。若目前使用其他網路管理程式，請先停用它。

純伺服器：

```bash
just server
```

只安裝 Bash、Git、headless Neovim、tmux 與個人指令，不使用 AUR。

既有的一般檔案（例如 Arch 預先建立的 `.bashrc`）會先移至 `.pre-stow`；名稱已被占用時依序使用 `.pre-stow.1`、`.pre-stow.2`，不會覆蓋舊備份。所有 recipe 都可以重複執行。

完成後重新登入，讓群組與環境變數生效。

### 5. 登入管理員（sudo）

```bash
just login-manager
```

安裝 greetd、tuigreet 與 gnome-keyring，並套用 greetd 設定與 PAM 檔案。確認設定後手動啟用（**手動、未測試**）：

```bash
sudo systemctl enable greetd.service
```

### 6. 選用功能

| 指令                 | 內容                                                             | 標記               |
| -------------------- | ---------------------------------------------------------------- | ------------------ |
| `just opencode`      | 固定版本並驗證 SHA-256 的 OpenCode v1.19.6，以及全部設定         | sudo               |
| `just claude`        | Claude Code、全域設定、hook 與 MCP 註冊                          | sudo               |
| `just mcp-runtimes`  | 固定版本的 MCP 程式；zhtw 與 hackmd 會從固定 commit 編譯         | sudo               |
| `just usage-windows` | Claude 與 Codex 用量視窗排程、`quota` 指令；不會自動啟用         | sudo               |
| `just herdr`         | Herdr 與設定                                                     | sudo               |
| `just rex`           | 只連結 Rex 設定，程式需自行安裝                                  |                    |
| `just apps`          | Firefox、LibreOffice、Discord、OBS、Spotify、LocalSend、RustDesk | sudo、未測試       |
| `just systemd-oomd`  | 記憶體壓力保護                                                   | sudo               |
| `just nvidia`        | NVIDIA open DKMS 驅動，不包含在 `just all`                       | sudo、硬體、未測試 |
| `just steam`         | Steam 與 Intel、NVIDIA 32-bit Vulkan 驅動                        | sudo、硬體、未測試 |
| `just firmware`      | 可攜式磁碟在其他硬體上需要的額外韌體                             | sudo、硬體、未測試 |

`just --list` 顯示全部 recipe，`just` 顯示依賴樹。下方另有各項的補充說明。

### 7. 登入 GitHub（手動）

```bash
gh auth login
```

選擇 SSH 並上傳公開金鑰。之後可以改用 SSH 遠端：

```bash
git -C ~/dotfiles remote set-url origin git@github.com:HellHBBD/dotfiles.git
```

### 8. 私人 overlay（選用）

```bash
git clone git@github.com:HellHBBD/dotfiles-private.git ~/dotfiles-private
cd ~/dotfiles
just private
```

overlay 的每個頂層目錄都是一個 Stow 套件，會逐檔連結到家目錄。沒有 overlay 時，一般設定仍可完整運作。目前支援：

| 檔案                                         | 用途                                                               | 沒有時             |
| -------------------------------------------- | ------------------------------------------------------------------ | ------------------ |
| `espanso/.config/espanso/match/personal.yml` | 個人片語                                                           | 只有一般片語       |
| `git/.config/git/identity`                   | Git 姓名、信箱、簽署金鑰與 `commit.gpgsign`                        | 需自行設定身分     |
| `projects/.config/dotfiles/projects`         | `tmux-init.sh` 與 `rex-init.sh` 開啟的專案，每行一個家目錄下的路徑 | 只開啟預設工作階段 |
| `wallpapers/wallpapers/`                     | 桌布圖片，連結到 `~/wallpapers`                                    | 純色背景           |

使用其他路徑時執行 `just private /path/to/overlay`。

### 9. 還原秘密資料（手動、未測試）

以下項目不在任何儲存庫中，請從自己的備份還原或重新登入：

| 路徑                                 | 還原方式                                                |
| ------------------------------------ | ------------------------------------------------------- |
| `~/.ssh/`                            | 還原備份或建立新金鑰；目錄權限 700，私鑰 600            |
| `~/.gnupg/`                          | `gpg --import` 匯入私鑰，再以 `gpg --edit-key` 設定信任 |
| `~/.config/gh/`                      | `gh auth login`                                         |
| `~/.config/mcp-secrets/hackmd-token` | 於 HackMD 重新產生；權限 600                            |
| `~/.config/mcp-secrets/moodle-token` | 於 Moodle 重新產生；權限 600                            |
| `~/.claude/.credentials.json`        | 執行 `claude` 並登入                                    |
| `~/.codex/auth.json`                 | `codex login`                                           |
| `~/.local/share/opencode/auth.json`  | `opencode auth login`                                   |

Git 身分啟用了 GPG 簽署；尚未匯入私鑰時無法提交。

在 remote 為 `HellHBBD/dotfiles` 的儲存庫中，`~/.config/git/public-dotfiles` 會改用 GitHub noreply 身分並關閉簽署，因此公開的提交不含真實姓名與信箱。Fork 後請修改 `extra/.gitconfig` 與這個檔案，或直接移除。

HackMD MCP 另外需要工作目錄：`mkdir -p ~/obsidian/HackMD`。

### 10. 系統檔案與服務

由 recipe 安裝的 `/etc` 檔案都是 root 擁有的副本，不是指向家目錄的連結。修改儲存庫後需重新執行對應的 recipe。

| 檔案                                                                                                                   | recipe                    |
| ---------------------------------------------------------------------------------------------------------------------- | ------------------------- |
| `/etc/bash.bashrc`                                                                                                     | `just system-bash`        |
| `/etc/locale.conf`，並編輯 `/etc/locale.gen`                                                                           | `just system-locale`      |
| `/etc/greetd/config.toml`、`/etc/pam.d/greetd`                                                                         | `just login-manager`      |
| `/etc/systemd/oomd.conf.d/`、`/etc/systemd/system/user@.service.d/`                                                    | `just systemd-oomd`       |
| `/etc/mkinitcpio.conf`、`/etc/mkinitcpio.d/linux.preset`、`/etc/grub.d/15_uki`、`/etc/default/grub.d/`、`/etc/kernel/` | `just boot-compatibility` |

依需要手動處理（**手動、sudo、未測試**）：

- `/etc/pacman.conf`：啟用 `[multilib]`（Steam 需要）。
- `/etc/pacman.d/mirrorlist`：執行 `update-mirror.sh`。
- `/etc/systemd/zram-generator.conf`：安裝 `zram-generator` 後設定壓縮 swap。
- `sudo systemctl enable --now fstrim.timer systemd-timesyncd.service`
- `sudo pacman -S power-profiles-daemon` 後 `sudo systemctl enable --now power-profiles-daemon.service`
- 遠端登入：`sudo pacman -S openssh` 後檢查 `/etc/ssh/sshd_config.d/`，再 `sudo systemctl enable --now sshd.service`
- Tailscale：`sudo pacman -S tailscale`、`sudo systemctl enable --now tailscaled.service`、`sudo tailscale up`
- 防火牆：`sudo pacman -S ufw`，自行建立規則，再 `sudo ufw enable`。從遠端操作時，先允許 SSH。

### 11. 可攜式 UEFI 開機檔案（sudo、硬體、開機未測試）

請最後執行，並先準備可開機的 Arch 安裝媒體。適用條件為 x86_64、UEFI、`linux` kernel，且 vfat 格式的 ESP 掛載在 `/boot`。

先建立 `/etc/kernel/cmdline`。以下指令從目前的根檔案系統取得 PARTUUID：

```bash
printf 'root=PARTUUID=%s rootfstype=%s rw\n' \
    "$(findmnt --noheadings --output PARTUUID /)" \
    "$(findmnt --noheadings --output FSTYPE /)" |
    sudo tee /etc/kernel/cmdline
```

檔案必須只有一行，並使用 `root=UUID=` 或 `root=PARTUUID=`。根目錄位於 LUKS、LVM 或 Btrfs 子卷時，請自行加入所需參數與 mkinitcpio hook；內建設定不包含這些 hook。只適用本機的 `acpi_backlight=` 可以加入，fallback 映像會自動略過它。

```bash
just boot-compatibility
just boot-compatibility-check
```

修改任何檔案前會先檢查全部條件，不符合時列出原因並停止。

## 補充說明

### OpenCode

官方套件庫的 `opencode` 已是 v2，AUR 的 `opencode-bin` 則會跟隨上游更新，因此使用 `pkgbuilds/dotfiles-opencode-v1`。來源檔案的 SHA-256 與 GitHub 不可變更的 v1.19.6 release 相同。v2 遷移是另一項工作。

`~/.config/opencode` 是實體目錄，其中的設定逐檔連結；OpenCode 產生的 `node_modules` 等檔案留在家目錄，不會寫入儲存庫。

### Claude Code

`just claude` 會連結 OpenCode 設定，因為 MCP launcher 由兩者共用。`PreToolUse` hook 失敗時會阻擋指令。`SessionStart` hook 由 Herdr 提供；未執行 `herdr integration install claude` 前，啟動時會顯示不影響使用的 hook 錯誤。

### MCP 程式

`just mcp-runtimes` 安裝至 `~/.local/share/opencode-extension-manager`，已安裝的項目會略過。所有下載都以固定雜湊驗證。HackMD 上游已移除審查過的版本，因此 hackmd 與 zhtw 從固定 commit 與 `Cargo.lock` 編譯；本機編譯結果的雜湊會記錄在執行檔旁，供 launcher 檢查。

### 用量視窗排程

啟用後會定期送出少量模型請求。登入 Claude、Codex 與 OpenCode 後再啟用：

```bash
systemctl --user enable --now claude-window-daily.timer quota-refresh.timer opencode-window-scheduler.service
quota
```

### Graphify

Graphify 需另外安裝（**手動、未測試**）。設定中的 skill 以 0.9.95 審查：

```bash
sudo pacman -S --needed uv
uv tool install graphifyy==0.9.95
```

Claude Code 使用的 `~/.claude/skills/graphify` 不在本儲存庫中。

### Rex

Rex 由第三方 pacman 儲存庫提供，recipe 只連結設定。依賴、信任設定與既有檔案的處理方式見 [Rex setup guide](docs/rex.md)。

### Rime

只追蹤手寫的 `*.custom.yaml`。使用者詞庫、同步資料與建置結果包含輸入紀錄，不會納入。Fcitx 5 會自行改寫輸入法清單與快速鍵，因此 `rime/seed` 只在檔案不存在時複製。

### Espanso

執行檔在 Wayland 下需要 `cap_dac_override`，由 `espanso-wayland` 套件的安裝腳本設定。Espanso 新增的檔案會留在 `~/.config/espanso`。

### Dolphin

套用前請關閉所有 Dolphin 視窗。全域檢視偏好以 `~/.config/dolphin/view-properties-global.ini` 為來源，由套用腳本寫入 `~/.local/share/dolphin/view_properties/global` 的延伸屬性。Places 書籤、個別資料夾的檢視狀態與工具列不納管。

### Steam

先在 `/etc/pacman.conf` 取消註解 `[multilib]` 與其 `Include`，再執行 `just steam`。首次啟動後，在 `Steam -> Settings -> Compatibility` 啟用 Steam Play。

### tmux 外掛

[Tmux Plugin Manager](https://github.com/tmux-plugins/tpm) 為選用（**手動、未測試**）：

```bash
git clone https://github.com/tmux-plugins/tpm ~/.config/tmux/plugins/tpm
```

### Rust

`just mcp-runtimes` 在沒有 `cargo` 時安裝 `rust` 套件。若要管理多個 toolchain，請先安裝 `rustup` 套件並執行 `rustup default stable`。

### 桌布

儲存庫不含桌布圖片。將自己的圖片放在 `~/wallpapers/aurora-borealis.jpg`，或修改 `hyprland/.config/hypr/hyprpaper.conf` 的 `path`，再重新登入。找不到圖片時不會啟動 hyprpaper，桌面維持純色背景，其他功能不受影響。

### 筆電專用設定

以下設定針對原本的筆電，換機後請自行調整：

- 螢幕：`hyprland/.config/hypr/custom/monitors.lua` 的 `eDP-1`、`HDMI-A-1` 與縮放比例，以及 [display-mode](docs/display-mode.md)。
- 音訊：`hyprland/.config/hypr/scripts/audio-output-policy.sh` 的藍牙與 HDMI 優先順序。
- 觸控板：`hyprland/.config/hypr/hyprland/input.lua` 的裝置名稱與靈敏度。
- Spotify：`spotify/.local/bin/spotify-wayland` 的縮放比例。

`~/.xinitrc` 只供 X11 使用，不會部署。

Neovim 首次啟動需要網路下載 plugins 與 Mason tools。

## Windows

Windows 筆電與 Arch 共用同一個儲存庫。Arch 仍使用 Stow；Windows 由 `windows/install.ps1` 建立連結，適用內建的 Windows PowerShell 5.1。

共用的設定只有 Neovim、格式化工具、Git、Espanso 一般片語與 Rex 的 Lua 檔案，其餘套件與 `rex-init.sh` 只供 Linux 使用。Ruff 在 Windows 上從 `%APPDATA%\ruff` 讀取使用者設定，因此連結到該處，而不是 `%USERPROFILE%\.config\ruff`。

事前準備（**手動**）：

- 安裝 Git 與需要的程式。腳本只列出缺少的程式，不會安裝。
- 啟用開發人員模式（設定 → 更新與安全性 → 開發人員專用），或以同一個使用者的系統管理員身分開啟 PowerShell。檔案符號連結需要其中一項。
- 在該機器自行建立 `%USERPROFILE%\.config\git\identity`，寫入 `user.name` 與 `user.email`。

在儲存庫目錄中先檢查，再套用：

```powershell
powershell -ExecutionPolicy Bypass -File windows\install.ps1
powershell -ExecutionPolicy Bypass -File windows\install.ps1 -Apply
```

加上 `-PrivateRoot C:\path\to\dotfiles-private` 會另外連結私人 overlay 的 `personal.yml`，不會連結 Git 身分。

只要有任何目標已存在且不是正確的連結，腳本就會列出全部衝突並停止，不會覆蓋、移動或刪除檔案。Espanso 首次啟動時會自行建立 `default.yml` 與 `base.yml`，請先自行移開。可以重複執行；新增或移動儲存庫中的檔案後請再執行一次。

移除連結時只刪除連結本身，儲存庫中的檔案不受影響：

```powershell
# 目錄連結（junction）：不可加上 /s，也不要使用 Remove-Item -Recurse
cmd /c rmdir "$env:LOCALAPPDATA\nvim"

# 檔案符號連結
cmd /c del "$env:USERPROFILE\.gitconfig"
```

Neovim 的 `lazy-lock.json` 也在連結的目錄中，在 Windows 更新外掛會修改儲存庫。F6、F7、`<leader>x`，以及以 `<leader>r` 執行 C/C++，在 Windows 上只會顯示不支援的訊息。

## 測試

```bash
for test in tools/test-*.py; do python3 -B "$test"; done
just format-check
```

測試不會送出模型請求。

## 授權

第三方檔案的來源與授權見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
