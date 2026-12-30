local host = require("session_host")
local remote = require("remote_exec")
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

local function select_session(ctx, args)
  local session_id = find_session(args.label)
  if not session_id then
    local hint = host.platform(ctx) == "linux" and "; run rex-init.sh on the session host" or ""
    error(args.label .. " session not found" .. hint, 0)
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

  local platform = host.platform(ctx)
  local processes = rex.block.call(terminal, "process", {})
  local foreground = processes and processes.foreground
  local child = processes and processes.child
  local cwd = type(foreground) == "table" and host.absolute(foreground.cwd, platform)
  local name = type(foreground) == "table" and type(foreground.name) == "string" and foreground.name:lower()
  if platform == "windows" and (not cwd or name == "powershell.exe" or name == "pwsh.exe") then
    local reported = rex.block.call(terminal, "pwd", {})
    local owner = reported and reported.owner
    if not cwd or (type(owner) == "table" and owner.pid == foreground.pid and owner.name == foreground.name) then
      cwd = (reported and host.reported_windows_path(reported.pwd)) or cwd
    end
  end
  cwd = cwd or (type(child) == "table" and host.absolute(child.cwd, platform))
  if not cwd then
    error("Could not determine the focused terminal's working directory", 0)
  end
  return window_id, cwd, platform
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
  local window_id, cwd, platform = popup_context(ctx)
  local accessible, err
  if platform == "windows" then
    accessible, err = host.windows(ctx, "Enter-ProjectDirectory\n", { REX_WORKFLOW_CWD = cwd }, 4)
  else
    local result
    result, err = remote.run(ctx, { "/usr/bin/bash", "-c", 'cd -P -- "$1"', "rex-cwd", cwd }, { timeout = 3 })
    accessible = result and result.ok
  end
  if not accessible then
    error("Cannot enter the focused terminal's working directory: " .. cwd .. " (" .. tostring(err) .. ")", 0)
  end
  open_popup(window_id, { cwd = cwd })
end

local linux_lazygit = [=[
cd -P -- "$1" || exit 10
lazygit=$(type -P lazygit) || exit 11
if [[ $lazygit != /* || ! -f $lazygit || ! -x $lazygit ]]; then exit 11; fi
command -v git >/dev/null || exit 12
inside=$(git -C "$1" rev-parse --is-inside-work-tree)
status=$?
if (( status == 126 || status == 127 )); then exit 12; fi
if (( status != 0 )) || [ "$inside" != true ]; then exit 13; fi
printf '%s' "$lazygit"
]=]

local windows_lazygit = [[
Enter-ProjectDirectory
$lazygit = Get-Command lazygit.exe -CommandType Application -ErrorAction SilentlyContinue
if (-not $lazygit) { exit 11 }
$git = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue
if (-not $git) { exit 12 }
$ErrorActionPreference = 'Continue'
$inside = & $git.Source -C $env:REX_WORKFLOW_CWD rev-parse --is-inside-work-tree 2>$null
if ($LASTEXITCODE -ne 0 -or $inside -ne 'true') { exit 13 }
Write-Frame $lazygit.Source
]]

local function lazygit_popup(ctx)
  local window_id, cwd, platform = popup_context(ctx)
  local env = { GIT_DIR = false, GIT_WORK_TREE = false, GIT_COMMON_DIR = false }
  local output, err, code
  if platform == "windows" then
    env.REX_WORKFLOW_CWD = cwd
    output, err, code = host.windows(ctx, windows_lazygit, env, 5, true)
  else
    output, err, code = remote.capture_linux(ctx,
      { "/usr/bin/bash", "-c", linux_lazygit, "rex-lazygit", cwd }, { timeout = 4, env = env })
  end
  if code == 10 then
    error("Cannot enter the focused terminal's working directory: " .. cwd, 0)
  elseif code == 11 then
    error("lazygit not found on the session host's PATH", 0)
  elseif code == 12 then
    error("Git not found or could not run on the session host's PATH", 0)
  elseif code == 13 then
    error("not a Git repository: " .. cwd, 0)
  end
  local executable = host.absolute(output, platform)
  if not executable then
    error("Could not check Lazygit and the Git working tree: " .. (err or "invalid executable path"), 0)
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
