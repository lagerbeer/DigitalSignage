#!/bin/bash

# Working video player - with debug logging

VIDEO_DIR="/srv/videos"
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

# Wait for videos
while [ ! -d "$VIDEO_DIR" ] || [ -z "$(ls -A $VIDEO_DIR/*.mp4 2>/dev/null)" ]; do
    log "Waiting for videos..."
    sleep 5
done

log "Found videos"

# Check for uploaded playlist
if [ -f "$PLAYLIST_FILE" ] && [ -s "$PLAYLIST_FILE" ]; then
    log "Using existing playlist"
else
    log "Creating new playlist"
    find "$VIDEO_DIR" -type f -iname "*.mp4" | shuf > "$PLAYLIST_FILE"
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
