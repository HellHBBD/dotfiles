local find_session = require("tmux_workflows").find_session
local host = require("session_host")
local remote = require("remote_exec")

local roots = { "", "rust-project/", "dotfiles/" }
-- Keep these in step with the original tmux-sessionizer.
local exclusions = {
  ".git", "node_modules", "target", ".cache", "dist", "build", ".vscode", ".idea",
  "__pycache__", ".bun", ".cargo", ".cherrystudio", ".claude", ".codex",
  ".devcontainer", ".github", ".gnupg", ".modelscope", ".ngrok", ".npm",
  ".nv", ".pki", ".ruff_cache", ".rustup", ".steam", "go", "funasr/output",
  "web-ext-artifacts", "Documents/Codex",
}
local search_id = "search"
local picker_limit = 2000

local function discover_projects(ctx, home)
  local projects, seen = {}, {}
  for _, root in ipairs(roots) do
    local dir = home .. "/" .. root
    local exists = remote.run(ctx, { "/usr/bin/test", "-d", dir }, { timeout = 3 })
    if not exists or (not exists.ok and exists.code ~= 1) then
      error("Could not check project root: " .. dir, 0)
    end
    if exists.ok then
      local argv = {
        "/usr/bin/fd", ".", dir, "--hidden", "--type=dir", "--max-depth=2",
        "--full-path", "--print0",
      }
      for _, exclude in ipairs(exclusions) do
        argv[#argv + 1] = "--exclude"
        argv[#argv + 1] = exclude
      end
      local result, err = remote.run(ctx, argv, { timeout = 4 })
      if not result or not result.ok then
        error("Could not discover projects in " .. dir .. ": " .. (err or result.stderr), 0)
      end
      for path in result.stdout:gmatch("([^%z]+)%z") do
        local relative = path:gsub("/+$", ""):sub(#home + 2)
        if not seen[relative] then
          projects[#projects + 1] = relative
          seen[relative] = true
        end
      end
    end
  end
  return projects
end

local function records(output)
  local paths = {}
  if output ~= "" and output:sub(-1) ~= "\0" then
    error("Project list contains an incomplete record", 0)
  end
  for path in output:gmatch("([^%z]*)%z") do
    if path == "" then error("Project list contains an empty record", 0) end
    paths[#paths + 1] = path
  end
  return paths
end

-- Keep fd's NUL stream and fzf on the Linux session host. Pass roots and
-- exclusions as argv rather than maintaining a second set in the script.
local linux_scan = [=[
set -o pipefail
mode=$1 query=$2 root_count=$3
shift 3
[[ $HOME == /* ]] || exit 10
home=$HOME
while [[ $home != / && $home == */ ]]; do home=${home%/}; done
prefix=${home%/}/
roots=("${@:1:root_count}")
shift "$root_count"
flags=(--hidden --type=dir --max-depth=2 --full-path --print0)
for exclude; do flags+=(--exclude "$exclude"); done
scan() {
  local root dir
  for root in "${roots[@]}"; do
    dir=$prefix$root
    if [[ -d $dir ]]; then /usr/bin/fd . "$dir" "${flags[@]}" || return $?; fi
  done
}
unique() {
  local path relative
  local -A seen=()
  while IFS= read -r -d '' path; do
    relative=${path%/}
    relative=${relative#"$prefix"}
    if [[ -n $relative && ! ${seen[$relative]+yes} ]]; then
      seen[$relative]=1
      printf '%s\0' "$relative" || return $?
    fi
  done
}
if [[ $mode == discover ]]; then
  printf '%s\0' "$home"
  scan | unique
else
  scan | unique | /usr/bin/fzf --read0 --print0 "--filter=$query"
  statuses=("${PIPESTATUS[@]}")
  (( statuses[0] == 0 && statuses[1] == 0 )) || exit 11
  exit "${statuses[2]}"
fi
]=]

local fzf_env = { FZF_DEFAULT_OPTS = false, FZF_DEFAULT_OPTS_FILE = false }

local function scan_linux_remote(ctx, mode, query)
  local argv = { "/usr/bin/bash", "-c", linux_scan, "rex-projects", mode, query or "", tostring(#roots) }
  for _, root in ipairs(roots) do argv[#argv + 1] = root end
  for _, exclude in ipairs(exclusions) do argv[#argv + 1] = exclude end
  return remote.capture_linux(ctx, argv, { env = fzf_env, timeout = 6 })
end

local windows_roots = { "~/codetrial", "~/dotfiles", "~/mobile", "~/uv-test" }
local windows_scan = [=[
function Find-Projects([IO.DirectoryInfo] $Directory, [int] $Depth) {
  if (Test-Path -LiteralPath (Join-Path $Directory.FullName '.git')) {
    if ($seen.Add($Directory.FullName)) { $Directory.FullName }
    return
  }
  if ($Depth -gt 0) {
    foreach ($child in (Get-ChildItem -LiteralPath $Directory.FullName -Directory -Force | Sort-Object Name)) {
      if (-not ($child.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Find-Projects $child ($Depth - 1)
      }
    }
  }
}
$seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
$projects = @(foreach ($root in (ConvertFrom-Json -InputObject $env:REX_WORKFLOW_ROOTS)) {
  if ($root.StartsWith('~/')) {
    if (-not $env:USERPROFILE) { throw 'USERPROFILE is unavailable' }
    $root = Join-Path $env:USERPROFILE $root.Substring(2)
  }
  $full = [IO.Path]::GetFullPath($root)
  if ($full.TrimEnd('\') -eq [IO.Path]::GetPathRoot($full).TrimEnd('\')) {
    throw 'Configure a project directory below the drive or share root'
  }
  if (Test-Path -LiteralPath $full -PathType Container) {
    Find-Projects (Get-Item -LiteralPath $full -Force) 2
  }
})
$payload = if ($projects.Count) { ($projects -join [char]0) + [char]0 } else { '' }
Write-Frame $payload
]=]

local function discover_windows(ctx)
  if ctx.server then
    error("No Windows project roots configured for this remote session host", 0)
  end
  local encoded, err = rex.json.encode(windows_roots)
  if not encoded then error("Could not encode Windows project roots: " .. tostring(err), 0) end
  local output, scan_error = host.windows(ctx, windows_scan, { REX_WORKFLOW_ROOTS = encoded }, 8, true)
  if not output then error("Could not discover Windows projects: " .. tostring(scan_error), 0) end
  return records(output)
end

local function prompt_answer(answer, reason, detail)
  if answer ~= nil or reason == "cancelled" or reason == "timeout" then
    return answer
  end
  error("Project picker unavailable (" .. (reason or "unknown") .. "). "
    .. "In Rune, check Settings → Remote Hosts → Allow script prompts for this host."
    .. (detail and " " .. detail or ""), 0)
end

local function pick_project(ctx, projects, platform)
  local function pick(matches, allow_search)
    local items, paths = {}, {}
    if allow_search then
      items[1] = { id = search_id, title = "Fuzzy search…" }
    end
    local count = math.min(#matches, picker_limit - #items)
    for index = 1, count do
      local id = tostring(index)
      paths[id] = matches[index]
      items[#items + 1] = { id = id, title = matches[index] }
    end
    local title = "Switch project"
    if count < #matches then
      title = title .. " · first " .. count .. " of " .. #matches
    end
    local choice = prompt_answer(rex.ui.pick{ title = title, items = items })
    return paths[choice], choice == search_id
  end

  local project, search = pick(projects, true)
  if not search then
    return project
  end

  local query = prompt_answer(rex.ui.input{
    title = "Fuzzy project search", placeholder = "Type an fzf query", confirm = "Search",
  })
  if not query then
    return
  end

  local output, err, code
  if ctx.server then
    if platform ~= "linux" then error("Remote fuzzy search is not configured for this host", 0) end
    output, err, code = scan_linux_remote(ctx, "filter", query)
  else
    if platform == "windows" and #query > 8192 then error("Fuzzy project query exceeds 8 KiB", 0) end
    local executable = platform == "windows" and "fzf.exe" or "/usr/bin/fzf"
    local result
    result, err = remote.run(ctx, { executable, "--read0", "--print0", "--filter=" .. query }, {
      stdin = table.concat(projects, "\0") .. "\0", env = fzf_env, timeout = 4, text = false,
    })
    output = result and result.ok and result.stdout
    code = result and result.code
  end
  if code == 1 then
    error("No projects match that query", 0)
  end
  if not output then
    error("Fuzzy project search failed: " .. tostring(err), 0)
  end
  local selected = pick(records(output), false)
  return selected
end

local function create_session(ctx, platform, label, cwd)
  local hash, err, code
  if platform == "windows" then
    hash, err, code = host.windows(ctx, [[
Enter-ProjectDirectory
$sha = [Security.Cryptography.SHA256]::Create()
try {
  $bytes = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($env:REX_WORKFLOW_LABEL))
  Write-Frame ([BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant())
} finally { $sha.Dispose() }
]], { REX_WORKFLOW_CWD = cwd, REX_WORKFLOW_LABEL = label }, 5, true)
  else
    local result
    result, err = remote.run(ctx, { "/usr/bin/bash", "-c", [[
set -o pipefail
cd -P -- "$1" || exit 10
printf '%s' "$2" | /usr/bin/sha256sum
]], "rex-project-key", cwd, label }, { timeout = 3 })
    code = result and result.code
    hash = result and result.ok and (result.stdout or result.output):match("^(%x+)  %-%s*$")
  end
  if code == 10 then error("Cannot enter the project directory: " .. cwd, 0) end
  -- Rex deduplicates concurrent creates and retries with this key per principal.
  if not hash or #hash ~= 64 or not hash:match("^%x+$") then
    error("Could not prepare project session creation: " .. tostring(err or "invalid SHA-256 output"), 0)
  end
  local created, err = rex.call("session.create", {
    label = label,
    initial_windows = { {
      layout = rex.layout.block{
        flavor = "com.superlogical.terminal.shell", options = { cwd = cwd },
      },
    } },
    idempotency_key = "tmux-project:" .. hash,
  })
  if not created then
    error("Could not create Rex session: " .. err, 0)
  end
  -- A cached create response can outlive the session it originally created.
  local session_id = find_session(label)
  if not session_id then
    error("The project session closed during creation or a cached retry; try again shortly", 0)
  end
  return session_id
end

rex.action{
  name = "tmux_project_sessionizer",
  title = "Switch project",
  args = {},
  run = function(ctx)
    local platform = host.platform(ctx)
    local home, projects
    if platform == "windows" then
      projects = discover_windows(ctx)
    elseif ctx.server then
      local output, err = scan_linux_remote(ctx, "discover")
      local paths = output and records(output)
      home = paths and host.absolute(table.remove(paths, 1), "linux")
      if not home then error("Could not discover remote projects: " .. tostring(err or "missing home directory"), 0) end
      projects = paths
    else
      home = host.absolute(os.getenv("HOME"), "linux")
      if not home then error("The Rex server's home directory is unavailable", 0) end
      home = home:gsub("/+$", "")
      projects = discover_projects(ctx, home)
    end
    if #projects == 0 then
      error("No project directories found", 0)
    end
    local project = pick_project(ctx, projects, platform)
    if not project then
      return
    end

    local cwd, basename
    if platform == "windows" then
      cwd = host.absolute(project, platform)
      basename = cwd and cwd:match("[^\\]+$")
    else
      cwd = home:gsub("/+$", "") .. "/" .. project
      basename = project:match("[^/]+$")
    end
    if not basename then error("Invalid project path", 0) end
    local label = basename:gsub("%.", "_")
    local session_id = find_session(label) or create_session(ctx, platform, label, cwd)
    rex.client.queue("session.select", { session_id = session_id })
  end,
}
