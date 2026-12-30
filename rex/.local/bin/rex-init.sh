#!/usr/bin/env bash

set -u

report_error() {
    printf 'rex-init: %s\n' "$*" >&2
}

if (($# != 0)) || [[ ${HOME:-} != /* ]]; then
    report_error 'Run without arguments and with HOME set to an absolute path.'
    exit 2
fi

for dependency in rex jq flock; do
    if ! command -v "$dependency" >/dev/null; then
        report_error "Required command not found: $dependency"
        exit 2
    fi
done

# Serialize instances of this script without creating a lock file.
exec 9<"${BASH_SOURCE[0]}" || exit 1
if ! flock -x 9; then
    report_error 'Could not lock the initializer.'
    exit 1
fi

# Ignore terminal context when invoked from another Rex host or session.
unset REX_SERVER REX_CLIENT REX_SESSION REX_BLOCK
rex_local=(rex --autostart=false -S "unix:///run/user/$UID/rex/server.sock")

session_ids() {
    local label="$1" response
    response=$("${rex_local[@]}" api call session.list) || return 1
    jq -ce --arg label "$label" '
        if has("sessions") and (.sessions == null or (.sessions | type) == "array") then
            [(.sessions // [])[] | select(.label == $label) | .session_id
             | if type == "string" and length > 0 then . else error("invalid session ID") end]
        else
            error("invalid session.list response")
        end
    ' <<< "$response"
}

ensure_rex_session() {
    local label="$1" cwd="$2"
    shift 2
    local ids match_count request response session_id first_window

    if [[ ! -d "$cwd" ]]; then
        printf 'Skipped %s (directory missing) %s\n' "$label" "$cwd"
        return 0
    fi

    if ! ids=$(session_ids "$label") || ! match_count=$(jq 'length' <<< "$ids"); then
        report_error "$label: could not check existing sessions."
        return 1
    fi
    case "$match_count" in
        0) ;;
        1)
            printf 'Kept %s (already exists)\n' "$label"
            return 0
            ;;
        *)
            report_error "$label: multiple exact matches; left them alone."
            return 1
            ;;
    esac

    # Rex otherwise falls back to HOME if it cannot enter the requested directory.
    if ! (CDPATH='' cd -P -- "$cwd"); then
        report_error "$label: cannot enter $cwd."
        return 1
    fi

    if ! request=$(jq -cen --arg label "$label" --arg cwd "$cwd" '
        def shell_window:
            {layout: {block: {flavor: "com.superlogical.terminal.shell",
                options: {cwd: $cwd, shell: "/usr/bin/bash", exit: {on_completion: false}}}}};
        {
            label: $label,
            idempotency_key: ("rex-init:" + $label),
            initial_windows: (
                if $ARGS.positional == [] then [shell_window]
                else [$ARGS.positional[] | {window_label: .} + shell_window] end
            )
        }
    ' --args "$@"); then
        report_error "$label: could not build the session layout."
        return 1
    fi
    if ! response=$("${rex_local[@]}" api call session.create "$request"); then
        report_error "$label: creation failed or could not be confirmed; rerun to check."
        return 1
    fi

    # A cached create response can describe a session that has already closed.
    if ! session_id=$(jq -er '.session_id | strings | select(length > 0)' <<< "$response") ||
       ! ids=$(session_ids "$label") ||
       ! jq -e --arg id "$session_id" '. == [$id]' <<< "$ids" >/dev/null; then
        report_error "$label: could not confirm a unique created session; check the session list."
        return 1
    fi

    if (($# > 0)); then
        if ! first_window=$(jq -er '.initial_windows[0].window_id | strings | select(length > 0)' <<< "$response") ||
           ! "${rex_local[@]}" window focus -s "$session_id" "$first_window" >/dev/null; then
            report_error "$label: created, but could not select $1; select it manually."
            return 1
        fi
    fi
    printf 'Created %s\n' "$label"
}

status=0
ensure_rex_session backend "$HOME" || status=1
ensure_rex_session home "$HOME" || status=1
ensure_rex_session dotfiles "$HOME/dotfiles" Code Build || status=1

# Optional list of further projects, one directory per line relative to $HOME
projects="${XDG_CONFIG_HOME:-$HOME/.config}/dotfiles/projects"
if [[ -r "$projects" ]]; then
    while IFS= read -r directory <&3; do
        [[ -z "$directory" || "$directory" == '#'* ]] && continue
        directory="${directory%/}"
        ensure_rex_session "${directory##*/}" "$HOME/$directory" Code Build || status=1
    done 3<"$projects"
fi
exit "$status"
