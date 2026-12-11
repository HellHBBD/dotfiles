local find_session = require("tmux_workflows").find_session

local roots = { "", "rust-project/", "dotfiles/" }
-- Keep these in step with the original tmux-sessionizer.
local exclusions = {
  ".git", "node_modules", "target", ".cache", "dist", "build", ".vscode", ".idea",
  "__pycache__", ".bun", ".cargo", ".cherrystudio", ".claude", ".codex",
  ".devcontainer", ".github", ".gnupg", ".modelscope", ".ngrok", ".npm",
  ".nv", ".pki", ".ruff_cache", ".rustup", ".steam", "go", "funasr/output",
  "ncku-moodle-keeper/web-ext-artifacts", "Documents/Codex",
}
local search_id = "search"
local picker_limit = 2000

local function discover_projects(home)
  local projects, seen = {}, {}
  for _, root in ipairs(roots) do
    local dir = home .. "/" .. root
    local exists = rex.exec({ "/usr/bin/test", "-d", dir }, { timeout = 3 })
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
      local result, err = rex.exec(argv, { timeout = 4 })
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

local function prompt_answer(answer, reason, detail)
  if answer ~= nil or reason == "cancelled" or reason == "timeout" then
    return answer
  end
  error("Project picker unavailable (" .. (reason or "unknown") .. "). "
    .. "In Rune, check Settings → Remote Hosts → Allow script prompts for this host."
    .. (detail and " " .. detail or ""), 0)
end

local function pick_project(projects)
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

  local result, err = rex.exec({ "/usr/bin/fzf", "--read0", "--print0", "--filter=" .. query }, {
    stdin = table.concat(projects, "\0") .. "\0",
    env = { FZF_DEFAULT_OPTS = false, FZF_DEFAULT_OPTS_FILE = false },
    timeout = 4,
  })
  if result and result.code == 1 and not result.timed_out then
    error("No projects match that query", 0)
  end
  if not result or not result.ok then
    error("Fuzzy project search failed: " .. (err or result.stderr), 0)
  end
  local matches = {}
  for match in result.stdout:gmatch("([^%z]+)%z") do
    matches[#matches + 1] = match
  end
  local selected = pick(matches, false)
  return selected
end

local function create_session(label, cwd)
  local directory = rex.exec({ "/usr/bin/test", "-d", cwd }, { cwd = cwd, timeout = 3 })
  if not directory or not directory.ok then
    error("Cannot enter the project directory: " .. cwd, 0)
  end

  -- Rex deduplicates concurrent creates and retries with this key per principal.
  local digest = rex.exec({ "/usr/bin/sha256sum" }, { stdin = label, timeout = 3 })
  local hash = digest and digest.ok and digest.stdout:match("^(%x+) ")
  if not hash then
    error("Could not prepare project session creation", 0)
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
  run = function()
    local home = os.getenv("HOME")
    if not home or home:sub(1, 1) ~= "/" then
      error("The Rex server's home directory is unavailable", 0)
    end
    home = home:gsub("/+$", "")
    local projects = discover_projects(home)
    if #projects == 0 then
      error("No project directories found", 0)
    end
    local project = pick_project(projects)
    if not project then
      return
    end

    local label = project:match("[^/]+$"):gsub("%.", "_")
    local session_id = find_session(label) or create_session(label, home .. "/" .. project)
    rex.client.queue("session.select", { session_id = session_id })
  end,
}
