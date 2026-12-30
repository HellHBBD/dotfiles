# Only run in interactive shells
[[ $- != *i* ]] && return

### ALIASES ###
alias ls='eza --color=always'
alias la='eza -a'
alias ll='eza -alh'
alias l='eza'

alias cd..='cd ..'
alias grep='grep --color=always'

alias reload='source ~/.bashrc'
alias weather='curl wttr.in?lang=zh-tw'
alias clsmem='sudo sh -c "sync; echo 3 > /proc/sys/vm/drop_caches"'

alias pacman='sudo pacman --color always'
unalias clean 2>/dev/null

if command -v yay >/dev/null 2>&1; then
    alias yay='yay --color always --sudoloop'

    clean() {
        local yay_cache="${XDG_CACHE_HOME:-$HOME/.cache}/yay"
        local cache_dir

        printf '\n=== Pacman Package Cache ===\n'
        sudo paccache -rk3 || return 1

        printf '\n=== Yay AUR Package Cache ===\n'
        if [[ -d "$yay_cache" ]]; then
            for cache_dir in "$yay_cache"/*; do
                [[ -d "$cache_dir" && ! -L "$cache_dir" ]] || continue
                paccache -rk3 -c "$cache_dir" || return 1
            done
        else
            printf 'Yay cache directory not found. Skipping.\n'
        fi
    }

    update() {
        if [[ $# -eq 0 ]]; then
            command yay -Syu --sudoloop --noconfirm
        else
            command yay -S "$@" --sudoloop --noconfirm
        fi
    }
fi

alias cleanup='sudo pacman -Rns $(pacman -Qtdq)'

# This will generate a list of explicitly installed packages
alias list="sudo pacman -Qqe"
# This will generate a list of explicitly installed packages without dependencies
alias listt="sudo pacman -Qqet"
# list of AUR packages
alias listaur="sudo pacman -Qqem"

### PERSONAL ###
alias cls='clear'
alias su='sudo -s'
if command -v upower >/dev/null 2>&1; then
    alias showBat='upower -i /org/freedesktop/UPower/devices/battery_BAT0'
fi
alias ip6="ip a | grep -Eo '(2[0-9a-fA-F]{0,3}:)([0-9a-fA-F]{1,4}:){0,6}[0-9a-fA-F]{1,4}'"
alias bios='systemctl reboot --firmware-setup'

### HISTORY ###
export HISTCONTROL=ignoreboth:erasedups
export HISTSIZE=5000
export HISTFILESIZE=10000
shopt -s histappend
__sync_history() {
    builtin history -a
    builtin history -n
}

if [[ ";${PROMPT_COMMAND-};" != *";__sync_history;"* ]]; then
    PROMPT_COMMAND="__sync_history${PROMPT_COMMAND:+; $PROMPT_COMMAND}"
fi

### FZF ###
if command -v fzf &>/dev/null; then
    eval "$(fzf --bash)"

    if declare -F __fzf_history__ &>/dev/null; then
        bind -m emacs-standard -x '"\e[A": __fzf_history__'
        bind -m vi-insert -x '"\e[A": __fzf_history__'
    fi
fi
# function search_history() {
#     local selection cmd
#     selection=$(history | awk '{$1=""; print substr($0,2)}' | tac | fzf --prompt="󰆔 Command History > " --border --exit-0 --expect=tab,enter)
#
#     # Parse the input, The first line is the key value (tab or enter), The second line is the selected command.
#     local key=$(echo "$selection" | head -n1)
#     cmd=$(echo "$selection" | tail -n1)
#
#     if [[ -n $cmd ]]; then
#         if [[ $key == "tab" ]]; then
#             # Tab -> paste command
#             READLINE_LINE="$cmd"
#             READLINE_POINT=${#READLINE_LINE}
#         else
#             # Enter -> execute command
#             eval "echo -e '$(tput setaf 3)▶ $(tput setaf 6)$cmd$(tput sgr0)'; $cmd"
#         fi
#     fi
# }

cddir() {
    if [[ $# -ne 1 ]]; then
        printf 'Usage: cddir DIRECTORY\n' >&2
        return 2
    fi

    mkdir -p -- "$1" && cd -- "$1"
}

### PATH ###
path_prepend() {
    case ":$PATH:" in
    *":$1:"*) ;;
    *) PATH="$1:$PATH" ;;
    esac
}
path_append() {
    case ":$PATH:" in
    *":$1:"*) ;;
    *) PATH="$PATH:$1" ;;
    esac
}
path_prepend "/opt/cuda/bin"
path_prepend "$HOME/.local/bin"
path_prepend "/usr/google/appinventor/commands-for-Appinventor"

export PATH

# Use OpenCode's reviewed skills rather than Claude-specific imports.
export OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=true

if command -v zen-browser >/dev/null 2>&1; then
    export BROWSER=zen-browser
fi

export MANPAGER='nvim +Man!'

# BEGIN opam configuration
# This is useful if you're using opam as it adds:
#   - the correct directories to the PATH
#   - auto-completion for the opam binary
# This section can be safely removed at any time if needed.
test -r "$HOME/.opam/opam-init/init.sh" && . "$HOME/.opam/opam-init/init.sh" >/dev/null 2>/dev/null || true
# END opam configuration

if [[ -d "$HOME/intelFPGA_lite/20.1" ]]; then
    export QSYS_ROOTDIR="$HOME/intelFPGA_lite/20.1/quartus/sopc_builder/bin"

    # Quartus Prime Lite 20.1.1
    export QUARTUS_ROOTDIR="$HOME/intelFPGA_lite/20.1/quartus"
    export PATH="$QUARTUS_ROOTDIR/bin:$PATH"

    # ModelSim Intel FPGA Starter 20.1.1
    export MODELSIM_HOME="$HOME/intelFPGA_lite/20.1/modelsim_ase"
    export PATH="$MODELSIM_HOME/bin:$PATH"
fi
