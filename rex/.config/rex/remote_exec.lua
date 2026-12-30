local remote = {}
local capture_limit = 512 * 1024
local frame_limit = 480 * 1024 -- Leave space for line breaks and frame headers.

function remote.run(ctx, argv, options)
  local bytes = 0
  for _, arg in ipairs(argv) do
    if arg:find("\0", 1, true) then
      return nil, "command arguments cannot contain NUL bytes"
    end
    bytes = bytes + #arg + 1
  end
  if bytes > 64 * 1024 then
    return nil, "command arguments exceed 64 KiB"
  end
  if not ctx.session_id then
    return nil, "no session host in action context"
  end

  local execute = rex.exec
  if ctx.server then
    if options.stdin ~= nil or options.text ~= nil then
      return nil, "remote terminal execution cannot preserve stdin or raw streams"
    end
    execute = rex.exec.session
    if type(execute) ~= "function" then
      return nil, "session-host command execution is unavailable"
    end
    options = { cwd = options.cwd, env = options.env, timeout = options.timeout, max_bytes = capture_limit }
  end
  local result, err = execute(argv, options)
  if not result then
    return nil, "command execution failed: " .. tostring(err or "no result")
  end
  if result.timed_out then
    return nil, "command timed out"
  end
  if result.truncated or #(result.output or result.stdout or "") > capture_limit
      or #(result.stderr or "") > capture_limit then
    return nil, "command output was truncated or exceeded 512 KiB"
  end
  if not result.ok then
    local output = result.output or result.stderr or ""
    return result, "command exited with status " .. tostring(result.code)
      .. (output ~= "" and ": " .. output:sub(1, 512) or "")
  end
  return result
end

local frame_output = [=[
encoded=$(
  "$@" | /usr/bin/base64 -w 0 | /usr/bin/head -c 491521
  statuses=("${PIPESTATUS[@]}")
  (( statuses[1] == 0 && statuses[2] == 0 )) || exit 125
  exit "${statuses[0]}"
) || exit $?
(( ${#encoded} <= 491520 )) || exit 125
printf 'REX-BEGIN:%s\n' "${#encoded}"
if [[ -n $encoded ]]; then
  printf '%s\n' "$encoded" | /usr/bin/fold -w 64 || exit 125
fi
printf 'REX-END\n'
]=]

local alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
local values = {}
for index = 1, #alphabet do
  values[alphabet:sub(index, index)] = index - 1
end

function remote.decode_frame(output)
  local size, body = (output or ""):match("^REX%-BEGIN:(%d+)\r?\n(.*)$")
  local encoded
  if body then
    encoded = body:match("^(.*)\nREX%-END%s*$")
    if not encoded and body:match("^REX%-END%s*$") then
      encoded = ""
    end
  end
  if not encoded then
    return nil, "remote output frame is incomplete"
  end
  -- A terminal may wrap frame lines; it must not alter the encoded bytes.
  encoded = encoded:gsub("[\r\n]", "")
  local count = #encoded
  if count ~= tonumber(size) or count > frame_limit or count % 4 ~= 0
      or not encoded:match("^[A-Za-z0-9+/]*=?=?$")
      or (encoded:sub(-2) == "==" and values[encoded:sub(-3, -3)] % 16 ~= 0)
      or (encoded:sub(-1) == "=" and encoded:sub(-2, -2) ~= "=" and values[encoded:sub(-2, -2)] % 4 ~= 0) then
    return nil, "remote output frame is incomplete or invalid"
  end
  return (encoded:gsub("(.)(.)(.)(.)", function(a, b, c, d)
    local first = values[a] * 4 + math.floor(values[b] / 16)
    if c == "=" then
      return string.char(first)
    end
    local second = values[b] % 16 * 16 + math.floor(values[c] / 4)
    if d == "=" then
      return string.char(first, second)
    end
    return string.char(first, second, values[c] % 4 * 64 + values[d])
  end))
end

function remote.capture_linux(ctx, argv, options)
  if not ctx.server then
    local result, err = remote.run(ctx, argv, options)
    if not result or not result.ok then
      return nil, err, result and result.code
    end
    return result.stdout
  end
  local command = { "/usr/bin/bash", "-c", frame_output, "rex-frame" }
  for _, arg in ipairs(argv) do
    command[#command + 1] = arg
  end
  local result, err = remote.run(ctx, command, options)
  if not result or not result.ok then
    return nil, err, result and result.code
  end
  return remote.decode_frame(result.output)
end

return remote
