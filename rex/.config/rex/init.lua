local mode = "tmux-prefix"

rex.mode(mode, { exclusive = true })
rex.bind("ctrl+space", "client.mode.enter", { name = mode, once = true })

local function bind(key, action, args)
  rex.bind(mode .. "/" .. key, action, args)
end

local function bind_client(key, chord, native, args)
  -- The newest supported binding wins. Rune requires a direct key for
  -- focus history; a Lua-returned client action cannot step through it.
  bind(key, "tmux_client_action", { chord = chord })
  bind(key, native, args)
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
bind_client("l", "tab", "client.focus_history.reverse", { scope = "tab" })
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
bind_client(";", "pane", "client.focus_history.reverse", { scope = "pane" })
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
bind_client("shift+l", "session", "client.focus_history.reverse", { scope = "session" })

-- Copy mode, clipboard, commands and configuration.
bind_client("[BracketLeft]", "copy", "pane.copy_mode")
bind("[BracketRight]", "pane.paste")
bind("shift+;", "client.palette.toggle") -- :
bind("r", "client.config.reload")

-- Custom tmux workflows.
local previous = { pane = "pane.focus_previous", tab = "client.tab.previous", session = "session.previous" }
rex.action{
  name = "tmux_client_action",
  title = "Run tmux client shortcut",
  args = {
    type = "object", required = { "chord" }, additionalProperties = false,
    properties = { chord = { type = "string", enum = { "copy", "pane", "tab", "session" } } },
  },
  run = function(ctx, args)
    if not ctx.client_id then
      error("This shortcut needs an invoking Rex client", 0)
    end
    -- Unlike rex.call("client.inspect"), this goes to the Lua owner's server,
    -- even when the focused session belongs to another host.
    local info, err = rex.client.inspect{ client_id = ctx.client_id }
    if not info or not info.client or info.client.client_id ~= ctx.client_id then
      error("Could not inspect the invoking Rex client: " .. tostring(err or "unexpected client identity"), 0)
    end
    local actions = {}
    for _, action in ipairs(info.actions or {}) do
      actions[action.name] = true
    end
    local chord = args.chord
    if chord == "copy" then
      if actions["pane.copy_mode.enter"] then
        rex.client.queue("pane.copy_mode.enter")
        return
      end
    elseif previous[chord] then
      local client = info.client.info
      if client and client.platform == "windows" and actions[previous[chord]] then
        rex.client.queue(previous[chord])
        return
      end
    end
    error("The invoking Rex client does not support the tmux " .. tostring(chord) .. " shortcut", 0)
  end,
}

require("tmux_workflows")
require("tmux_sessionizer")
bind("b", "tmux_select_session", { label = "backend" })
bind("h", "tmux_select_session", { label = "home" })
bind("f", "tmux_project_sessionizer")
bind("t", "tmux_terminal_popup")
bind("g", "tmux_lazygit_popup")
