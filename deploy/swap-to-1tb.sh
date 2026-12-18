#!/bin/bash
# One-off: make the 1 TB NTFS drive ("New Volume") the video drive at
# /srv/videos, and move the old 462 GB exFAT drive to /mnt/old-videos.
# Run with:  sudo bash ~/signage/swap-to-1tb.sh
set -u

NEW_UUID=0094BCB994BCB310          # 1 TB WD drive, NTFS "New Volume"
OLD_UUID=615C-66DD                 # 462 GB exFAT "videos"
LOG_USER=${SUDO_USER:-pi}           # desktop user who ran sudo (owns mpv)
NEW_TMP="/media/$LOG_USER/New Volume" # where the desktop auto-mounted it
VIDEO_DIR=/srv/videos
OLD_DIR=/mnt/old-videos

[ "$(id -u)" = 0 ] || { echo "Run with sudo: sudo bash $0"; exit 1; }
blkid -U "$NEW_UUID" >/dev/null || { echo "1 TB drive (UUID $NEW_UUID) not found - is it plugged in?"; exit 1; }
if pgrep -f "rsync.*New Volume" >/dev/null; then
    echo "The first copy is still running - wait for it to finish (see ~/signage/logs/copy-to-1tb.log)."; exit 1
fi
if ! mountpoint -q "$NEW_TMP"; then
    echo "Expected the 1 TB drive mounted at '$NEW_TMP' for the final copy."; exit 1
fi

echo "== Final top-up copy (anything added since the first copy)"
rsync -rt --exclude "System Volume Information" --exclude '$RECYCLE.BIN' --info=progress2 "$VIDEO_DIR/" "$NEW_TMP/" || { echo "Copy failed - nothing changed."; exit 1; }

echo "== Checking every video is on the new drive"
MISSING=$(rsync -rtn --size-only --out-format='%n' --exclude "System Volume Information" --exclude '$RECYCLE.BIN' "$VIDEO_DIR/" "$NEW_TMP/" | grep -v '/$')
if [ -n "$MISSING" ]; then
    echo "These files differ or are missing on the new drive - nothing changed:"; echo "$MISSING"; exit 1
fi
echo "All videos present."

echo "== Stopping signage and file sharing"
systemctl stop video-player signage-web
pkill -u "$LOG_USER" -x mpv
systemctl stop smbd 2>/dev/null

cp /etc/fstab "/etc/fstab.bak-$(date +%Y%m%d-%H%M%S)"
FSTAB_BACKUP=$(ls -t /etc/fstab.bak-* | head -1)
rollback() {
    echo "!! $1 - restoring the previous setup"
    umount "$VIDEO_DIR" 2>/dev/null; umount "$OLD_DIR" 2>/dev/null
    cp "$FSTAB_BACKUP" /etc/fstab
    systemctl daemon-reload
    mount "$VIDEO_DIR"
    systemctl start smbd 2>/dev/null
    systemctl start signage-web video-player
    echo "Back to the old drive. Nothing was deleted."
    exit 1
}

echo "== Updating /etc/fstab"
mkdir -p "$OLD_DIR"
# Old drive: keep it, but mount it out of the way
sed -i "s#^UUID=$OLD_UUID[[:space:]]\+/srv/videos[[:space:]]#UUID=$OLD_UUID  $OLD_DIR  #" /etc/fstab
grep -q "^UUID=$NEW_UUID" /etc/fstab || cat >> /etc/fstab <<EOF
# 1 TB video drive (signage)
UUID=$NEW_UUID  $VIDEO_DIR  ntfs3  defaults,uid=1000,gid=1000,umask=0002,nofail,noatime,x-systemd.device-timeout=10  0  0
EOF
[ "$(grep -v '^[[:space:]]*#' /etc/fstab | awk '$2 == "/srv/videos"' | wc -l)" = 1 ] \
    || rollback "/etc/fstab doesn't have exactly one /srv/videos entry"
systemctl daemon-reload

echo "== Remounting"
umount "$VIDEO_DIR" || rollback "Could not unmount the old drive (something still using it?)"
umount "$NEW_TMP"   || rollback "Could not unmount the 1 TB drive from the desktop"
if ! mount "$VIDEO_DIR"; then
    echo "ntfs3 driver refused the drive, trying ntfs-3g"
    sed -i "s#^\(UUID=$NEW_UUID[[:space:]]\+$VIDEO_DIR[[:space:]]\+\)ntfs3#\1ntfs-3g#" /etc/fstab
    systemctl daemon-reload
    mount "$VIDEO_DIR" || rollback "Could not mount the 1 TB drive"
fi
mount "$OLD_DIR" || echo "(old drive not mounted at $OLD_DIR - not needed, continuing)"

[ "$(findmnt -no SOURCE "$VIDEO_DIR")" = "$(blkid -U "$NEW_UUID")" ] || rollback "Wrong drive at $VIDEO_DIR"
COUNT=$(find "$VIDEO_DIR" -maxdepth 1 -type f -iname '*.mp4' | wc -l)
[ "$COUNT" -gt 0 ] || rollback "No videos visible on the 1 TB drive"

echo "== Starting signage and file sharing"
systemctl start smbd 2>/dev/null
systemctl start signage-web video-player

echo
df -h "$VIDEO_DIR" "$OLD_DIR" 2>/dev/null
echo
echo "Done: $COUNT videos on the 1 TB drive at $VIDEO_DIR."
echo "The old drive is at $OLD_DIR, untouched. fstab backup: $FSTAB_BACKUP"
