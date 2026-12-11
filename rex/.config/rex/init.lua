local mode = "tmux-prefix"

rex.mode(mode, { exclusive = true })
rex.bind("ctrl+space", "client.mode.enter", { name = mode, once = true })

local function bind(key, action, args)
  rex.bind(mode .. "/" .. key, action, args)
end

-- Forward the prefix to terminal applications and nested tmux.
bind("ctrl+s", "pane.send_key", { key = "ctrl+space" })

-- Tabs (tmux windows).
bind("c", "client.tab.new")
bind("n", "client.tab.next")
bind("p", "client.tab.previous")
for index = 1, 9 do
  bind(tostring(index), "client.tab.goto", { index = index })
end
bind(",", "client.tab.rename")
bind("shift+7", "client.tab.close") -- &
bind("l", "client.focus_history.reverse", { scope = "tab" })
bind("w", "client.palette.toggle")
bind("tab", "client.palette.toggle")

-- Panes.
bind("shift+5", "pane.split", { direction = "right" }) -- %
bind("shift+'", "pane.split", { direction = "down" }) -- "
for _, direction in ipairs({ "left", "right", "up", "down" }) do
  bind(direction, "pane.focus", { direction = direction })
  -- Rune measures resize steps in split percentage points.
  bind("ctrl+" .. direction, "pane.resize", { direction = direction, amount = 1 })
  bind("alt+" .. direction, "pane.resize", { direction = direction, amount = 5 })
end
bind("o", "pane.focus_next")
bind(";", "client.focus_history.reverse", { scope = "pane" })
bind("z", "pane.zoom")
bind("shift+t", "pane.rename")
bind("shift+e", "pane.balance")
bind("x", "pane.close")
bind("shift+8", "pane.new_floating") -- *

-- Sessions.
bind("s", "session.switch")
bind("shift+tab", "session.switch")
bind("shift+9", "session.previous") -- (
bind("shift+0", "session.next") -- )
bind("shift+4", "session.rename") -- $
bind("shift+l", "client.focus_history.reverse", { scope = "session" })

-- Copy mode, clipboard, commands and configuration.
bind("[BracketLeft]", "pane.copy_mode")
bind("[BracketRight]", "pane.paste")
bind("shift+;", "client.palette.toggle") -- :
bind("r", "client.config.reload")

-- Custom tmux workflows.
require("tmux_workflows")
require("tmux_sessionizer")
bind("b", "tmux_select_session", { label = "backend" })
bind("h", "tmux_select_session", { label = "home" })
bind("f", "tmux_project_sessionizer")
bind("t", "tmux_terminal_popup")
bind("g", "tmux_lazygit_popup")
