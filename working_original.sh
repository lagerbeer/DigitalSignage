#!/bin/bash

# Working video player - with debug logging

# Set SIGNAGE_VIDEO_DIR in video-player.service to use an external drive
VIDEO_DIR="${SIGNAGE_VIDEO_DIR:-/srv/videos}"
LOG_FILE="$HOME/signage/logs/working_original.log"
PLAYLIST_FILE="/tmp/playlist.txt"
CLOCK_SCRIPT="$HOME/signage/player/clock.lua"

# Function to log
log() {
    echo "$(date): $1" >> "$LOG_FILE"
}

log "=== STARTING PLAYER ==="

# Kill any existing players
pkill -f mpv
sleep 1

find_videos() {
    find "$VIDEO_DIR" -type f ! -name '.*' \( -iname '*.mp4' -o -iname '*.mkv' -o -iname '*.avi' \
        -o -iname '*.mov' -o -iname '*.wmv' -o -iname '*.flv' -o -iname '*.webm' -o -iname '*.m4v' \
        -o -iname '*.ts' -o -iname '*.mpg' -o -iname '*.mpeg' \) 2>/dev/null
}

# Wait for videos (also covers an external drive that isn't mounted yet)
while [ ! -d "$VIDEO_DIR" ] || [ -z "$(find_videos | head -1)" ]; do
    log "Waiting for videos in $VIDEO_DIR..."
    sleep 5
done

log "Found videos"

# Check for uploaded playlist
if [ -f "$PLAYLIST_FILE" ] && [ -s "$PLAYLIST_FILE" ]; then
    log "Using existing playlist"
else
    log "Creating new playlist"
    find_videos | shuf > "$PLAYLIST_FILE"
fi

VIDEO_COUNT=$(wc -l < "$PLAYLIST_FILE")
log "Playing $VIDEO_COUNT videos"

# Log the first few videos for verification
log "First 5 videos in playlist:"
head -5 "$PLAYLIST_FILE" | while read line; do
    log "  $line"
done

log "Starting MPV"

# Force full screen scaling
mpv --fs \
    --vo=gpu \
    --no-audio \
    --loop-playlist=inf \
    --playlist="$PLAYLIST_FILE" \
    --keepaspect=yes \
    --panscan=1.0 \
    --video-unscaled=no \
    --input-ipc-server=/tmp/mpv-ipc \
    --script="$CLOCK_SCRIPT"


EXIT_CODE=$?
log "MPV exited with code $EXIT_CODE"

# If we get here, something went wrong
log "MPV exited - restarting in 2 seconds"
sleep 2
exec "$0"
