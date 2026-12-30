-- This laptop routes its physical HDMI connector through the NVIDIA GPU.
-- Display mode is selected at runtime by scripts/display-mode.sh.

hl.monitor({
	output = 'eDP-1',
	mode = 'preferred',
	position = '0x0',
	scale = 1.25,
})

hl.monitor({
	output = 'HDMI-A-1',
	mode = 'preferred',
	position = 'auto-right',
	scale = 1,
})

local function after_monitors_settle(action)
	hl.timer(function()
		hl.exec_cmd('bash ~/.config/hypr/scripts/display-mode.sh ' .. action)
	end, { timeout = 500, type = 'oneshot' })
end

-- Repair workspaces erroneously restored to a reconnecting mirror, then
-- reapply display preferences once the outputs are ready.
hl.on('monitor.added', function()
	after_monitors_settle('--repair-mirror')
end)

local function restore_preferences()
	-- config.reloaded can also fire during --verify-config, with no outputs.
	if #hl.get_monitors() > 0 then
		after_monitors_settle('--restore-preferences')
	end
end

hl.on('hyprland.start', restore_preferences)
hl.on('config.reloaded', restore_preferences)
