local terminal = "com.superlogical.terminal"

local function find_session(label)
  local response, err = rex.call("session.list")
  if not response then
    error("Could not list Rex sessions: " .. err, 0)
  end

  local session_id
  for _, session in ipairs(response.sessions) do
    if session.label == label then
      if session_id then
        error("Multiple Rex sessions named " .. label .. "; use the session picker", 0)
      end
      session_id = session.session_id
    end
  end

  return session_id
end

local function select_session(_, args)
  local session_id = find_session(args.label)
  if not session_id then
    error(args.label .. " session not found; run rex-init.sh", 0)
  end
  rex.client.queue("session.select", { session_id = session_id })
end

local function popup_context(ctx)
  if not ctx.session_id or not ctx.block_id then
    error("Focus a Rex terminal pane first", 0)
  end
  local placement, err = rex.session.describe_block{ block_id = ctx.block_id }
  if not placement then
    error("Could not locate the focused pane: " .. err, 0)
  end
  local window_id = placement.block.window_id
  if not window_id then
    error("The focused pane is no longer in a tab", 0)
  end

  -- Use the process's actual directory on Linux, including inside foreground apps.
  local processes = rex.block.call(terminal, "process", {})
  local process = processes and processes.foreground
  if type(process) ~= "table" then
    process = processes and processes.child
  end
  local cwd = type(process) == "table" and process.cwd
  if type(cwd) ~= "string" or cwd:sub(1, 1) ~= "/" then
    error("Could not determine the focused terminal's working directory", 0)
  end
  local accessible = rex.exec({ "/usr/bin/true" }, { cwd = cwd, timeout = 3 })
  if not accessible or not accessible.ok then
    error("Cannot enter the focused terminal's working directory: " .. cwd, 0)
  end
  return window_id, cwd
end

local function open_popup(window_id, options)
  local layer, err = rex.session.new_layer{
    window_id = window_id,
    bounds = { 0.1, 0.1, 0.8, 0.8 },
    layout = rex.layout.block{ flavor = terminal .. ".shell", options = options },
    focus = true,
  }
  if not layer then
    error("Could not open a floating terminal: " .. err, 0)
  end
end

local function terminal_popup(ctx)
  local window_id, cwd = popup_context(ctx)
  open_popup(window_id, { cwd = cwd })
end

local function lazygit_popup(ctx)
  local window_id, cwd = popup_context(ctx)
  local lookup = rex.exec({ "/usr/bin/bash", "-c", "type -P lazygit" },
    { cwd = cwd, timeout = 3 })
  local executable = lookup and lookup.ok and lookup.stdout:match("^(/[^\n]+)\n?$")
  if not executable then
    error("lazygit not found; install lazygit first", 0)
  end

  local git, err = rex.exec({ "git", "-C", cwd, "rev-parse", "--is-inside-work-tree" }, {
    timeout = 3,
    env = { GIT_DIR = false, GIT_WORK_TREE = false, GIT_COMMON_DIR = false },
  })
  if not git or git.timed_out then
    error("Could not check the Git working tree: " .. (err or cwd), 0)
  end
  if not git.ok or not git.stdout:match("^true%s*$") then
    error("not a Git repository: " .. cwd, 0)
  end

  open_popup(window_id, { cwd = cwd, command = { executable }, shell = "none" })
end

rex.action{
  name = "tmux_select_session",
  title = "Show exact Rex session",
  args = { label = "string" },
  run = select_session,
}

rex.action{
  name = "tmux_terminal_popup",
  title = "Open terminal popup",
  args = {},
  run = terminal_popup,
}

rex.action{
  name = "tmux_lazygit_popup",
  title = "Open Lazygit popup",
  args = {},
  run = lazygit_popup,
}

return { find_session = find_session }
