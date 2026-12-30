local remote = require("remote_exec")
local host = {}

function host.platform(ctx)
  if not ctx.session_id then
    error("Focus a Rex session first", 0)
  end
  -- The action context routes rex.call to the session's server. ctx.server
  -- names a routed host, not its OS; absent means the action owner hosts it.
  local version, err = rex.call("server.version")
  local platform = version and type(version.platform) == "string"
    and version.platform:lower():match("^([a-z]+)")
  if platform == "linux" or platform == "windows" then
    return platform
  elseif platform then
    error("Rex workflows are not configured for session host platform " .. platform, 0)
  end

  -- Older servers may not report a platform in server.version.
  local status = rex.call("server.status")
  for _, listener in ipairs(status and status.listeners or {}) do
    if listener.transport == "named_pipe" then
      return "windows"
    end
  end
  local result, probe_error = remote.run(ctx, { "/usr/bin/uname", "-s" }, { timeout = 3 })
  if result and result.ok and (result.stdout or result.output or ""):match("^Linux%s*$") then
    return "linux"
  end
  error("Could not identify a supported session host: " .. tostring(probe_error or err or "unexpected platform"), 0)
end

function host.absolute(path, platform)
  if type(path) ~= "string" or path:find("\0", 1, true) then
    return nil
  end
  if platform == "windows" then
    path = path:gsub("/", "\\")
    if path:match("^%a:\\") or path:match("^\\\\[^\\]+\\[^\\]+") then
      return path
    end
  elseif platform == "linux" and path:sub(1, 1) == "/" then
    return path
  end
end

function host.reported_windows_path(path)
  if type(path) == "string" and path:sub(1, 7):lower() == "file://" then
    local authority, pathname = path:sub(8):match("^([^/]*)(/.*)$")
    if not authority then return nil end
    pathname = pathname:gsub("%%(%x%x)", function(byte)
      return string.char(tonumber(byte, 16))
    end)
    if authority == "" or authority:lower() == "localhost" then
      path = pathname:sub(2)
    else
      path = "//" .. authority .. pathname
    end
  end
  return host.absolute(path, "windows")
end

local windows_preamble = [[
$ErrorActionPreference = 'Stop'
function Enter-ProjectDirectory {
  try { Set-Location -LiteralPath $env:REX_WORKFLOW_CWD }
  catch { exit 10 }
}
function Write-Frame([string] $Value) {
  $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Value))
  if ($encoded.Length -gt 491520) { throw 'Rex output exceeds frame limit' }
  [Console]::WriteLine('REX-BEGIN:' + $encoded.Length)
  for ($i = 0; $i -lt $encoded.Length; $i += 64) {
    [Console]::WriteLine($encoded.Substring($i, [Math]::Min(64, $encoded.Length - $i)))
  }
  [Console]::WriteLine('REX-END')
}
]]

function host.windows(ctx, script, env, timeout, capture)
  local system_root = not ctx.server and host.absolute(os.getenv("SystemRoot"), "windows")
  local executable = system_root and (system_root .. "\\System32\\WindowsPowerShell\\v1.0\\powershell.exe")
    or "powershell.exe"
  local command = { executable, "-NoProfile", "-NonInteractive", "-Command", windows_preamble .. script }
  local result, err = remote.run(ctx, command, { env = env, timeout = timeout })
  if not result or not result.ok then
    return nil, err, result and result.code
  end
  if capture then
    return remote.decode_frame(result.stdout or result.output)
  end
  return true
end

return host
