#!/usr/bin/env bash

ensure_tmux_session() {
    local session_name="$1"
    local working_directory="$2"
    local first_window
    local window_name

    [[ -d "$working_directory" ]] || return

    if tmux has-session -t "=$session_name" 2>/dev/null; then
        return
    fi

    shift 2
    if (($# == 0)); then
        tmux new-session -d -s "$session_name" -c "$working_directory"
        return
    fi

    first_window="$1"
    tmux new-session -d -s "$session_name" -n "$first_window" -c "$working_directory"
    shift

    for window_name in "$@"; do
        tmux new-window -t "$session_name" -n "$window_name" -c "$working_directory"
    done

    tmux select-window -t "${session_name}:${first_window}"
}

project() {
    local project_directory="${1%/}"
    local session_name="${project_directory##*/}"

    ensure_tmux_session "$session_name" "$project_directory" "Code" "Build"
}

ensure_tmux_session "backend" "$HOME"
ensure_tmux_session "home" "$HOME"

project "$HOME/dotfiles"

# Optional list of further projects, one directory per line relative to $HOME
projects="${XDG_CONFIG_HOME:-$HOME/.config}/dotfiles/projects"
if [[ -r "$projects" ]]; then
    while IFS= read -r directory; do
        [[ -z "$directory" || "$directory" == '#'* ]] || project "$HOME/$directory"
    done <"$projects"
fi
