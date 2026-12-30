#!/usr/bin/env bash
# Load one MCP token from ~/.config/mcp-secrets, then start the pinned server
# through the launcher shared with OpenCode. The token never reaches argv or
# ~/.claude.json.
set -euo pipefail

server="${1:?usage: knowledge-mcp.sh zhtw|hackmd|moodle}"
secrets="$HOME/.config/mcp-secrets"

case "$server" in
hackmd)
    HACKMD_API_TOKEN="$(<"$secrets/hackmd-token")"
    export HACKMD_API_TOKEN
    ;;
moodle)
    MOODLE_TOKEN="$(<"$secrets/moodle-token")"
    export MOODLE_TOKEN
    ;;
esac

exec /usr/bin/python3 -I "$HOME/.config/opencode/scripts/knowledge-mcp-launcher.py" "$server"
