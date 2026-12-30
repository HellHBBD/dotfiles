-- Session startup.
--
-- Direct Hyprland sessions import Wayland variables into systemd and D-Bus.
-- UWSM sessions already manage that environment, so their desktop services are
-- launched through `uwsm app --` for ordered shutdown.

-- An optional shell condition decides whether to start the program at all.
local function start_once(binary, process_pattern, command, condition)
	command = command or binary

	hl.exec_cmd(string.format(
		[[
if ! command -v %s >/dev/null 2>&1; then
    exit 0
fi

if ! {
%s
}; then
    exit 0
fi

if pgrep -f -- '%s' >/dev/null 2>&1; then
    exit 0
fi

if command -v uwsm >/dev/null 2>&1 &&
   systemctl --user is-active --quiet 'wayland-session@*.target'; then
    exec uwsm app -- %s
else
    exec %s
fi
]],
		binary,
		condition or 'true',
		process_pattern,
		command,
		command
	))
end

hl.on('hyprland.start', function()
	-- UWSM already manages the graphical-session activation environment.
	hl.exec_cmd([[
if command -v uwsm >/dev/null 2>&1 &&
   systemctl --user is-active --quiet 'wayland-session@*.target'; then
    exit 0
fi

if command -v dbus-update-activation-environment >/dev/null 2>&1; then
    dbus-update-activation-environment --systemd \
        WAYLAND_DISPLAY \
        HYPRLAND_INSTANCE_SIGNATURE \
        XDG_CURRENT_DESKTOP \
        XDG_SESSION_DESKTOP \
        XDG_SESSION_TYPE
fi

systemctl --user import-environment \
    WAYLAND_DISPLAY \
    HYPRLAND_INSTANCE_SIGNATURE \
    XDG_CURRENT_DESKTOP \
    XDG_SESSION_DESKTOP \
    XDG_SESSION_TYPE
]])

	-- Core desktop components.
	start_once('waybar', '(^|/)waybar($| )', 'waybar')
	start_once('swayosd-server', '(^|/)swayosd-server($| )', 'env GSK_RENDERER=gl swayosd-server')

	-- Desktop services are owned by systemd user services.
	hl.exec_cmd([[
	systemctl --user reset-failed \
    swaync.service \
    hyprpolkitagent.service \
    cliphist.service \
    audio-output-policy.service \
    >/dev/null 2>&1 || true

systemctl --user start \
    swaync.service \
    hyprpolkitagent.service \
    cliphist.service \
    audio-output-policy.service \
    >/dev/null 2>&1 || true
]])

	start_once('hypridle', '(^|/)hypridle($| )', 'hypridle')
	-- Wallpapers are not part of this repository; without one, keep the plain background.
	start_once(
		'hyprpaper',
		'(^|/)hyprpaper($| )',
		'hyprpaper',
		[=[
    image="$(sed -n 's/^[[:space:]]*path[[:space:]]*=[[:space:]]*//p' ~/.config/hypr/hyprpaper.conf | head -n 1)"
    case "$image" in "~/"*) image="$HOME/${image#??}" ;; esac
    [ -e "$image" ]
]=]
	)

	hl.exec_cmd('bash ~/.config/hypr/scripts/workspace-session.sh restore')
end)
