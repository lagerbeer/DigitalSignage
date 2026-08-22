-- Persistent date/time overlay in the top-right corner of the video output.
-- Toggled live from the web dashboard via mpv's IPC socket:
--   {"command": ["script-message", "clock-toggle", "on"]}   (or "off")
-- State survives an mpv restart via a small state file the dashboard also
-- writes to directly, so a freshly (re)launched mpv comes up in the last
-- setting the user chose even before it reconnects to the IPC socket.

local STATE_FILE = os.getenv('HOME') .. '/signage/clock_state'
local overlay = mp.create_osd_overlay('ass-events')
local enabled = true

local function read_state()
    local f = io.open(STATE_FILE, 'r')
    if not f then return true end
    local content = f:read('*a') or ''
    f:close()
    return content:gsub('%s+', '') ~= 'off'
end

local function write_state(is_on)
    local f = io.open(STATE_FILE, 'w')
    if f then
        f:write(is_on and 'on' or 'off')
        f:close()
    end
end

local function render()
    if not enabled then
        overlay.data = ''
        overlay:update()
        return
    end
    local text = os.date('%a %b %d, %Y   %I:%M:%S %p')
    -- \an9 = top-right anchor; white text with a black outline/shadow so it
    -- stays readable over any video content.
    overlay.data = string.format(
        '{\\an9\\fs42\\bord2\\shad1\\1c&HFFFFFF&\\3c&H000000&\\4c&H000000&}%s',
        text
    )
    overlay:update()
end

enabled = read_state()
render()
mp.add_periodic_timer(1, render)

mp.register_script_message('clock-toggle', function(state)
    enabled = (state == 'on')
    write_state(enabled)
    render()
end)
