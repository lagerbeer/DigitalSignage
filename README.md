# Digital Signage

A self-hosted digital signage system: a looping full-screen video player for
a dedicated display, plus a web dashboard to manage the video library,
playlist, and player from anywhere on the network.

![Signage Control dashboard: player status, video library and drive stats, player controls, current video, up next and recently played](docs/dashboard.png)

## How it works

Two long-running services:

- **`video-player.service`** - `player/player_daemon.py` keeps
  `working_original.sh` running, which launches `mpv` full-screen with the current playlist,
  looping forever. If `mpv` exits for any reason it's relaunched
  automatically within a couple of seconds.
- **`signage-web.service`** - `web/app.py`, a Flask + Flask-SocketIO
  dashboard (served via `gunicorn` + `eventlet`) that reads/writes the same
  SQLite database and talks to the running `mpv` over its JSON IPC socket.
  Every 15 seconds it also syncs the library with the video folder: new
  files are added, deleted files are removed, a fresh playlist goes live, and
  any open dashboard refreshes itself.

The two communicate through three shared files: the SQLite database (video
library + playlist), `/tmp/playlist.txt` (the playlist `mpv` actually
plays), and `/tmp/mpv-ipc` (a Unix socket for live player control).

## Features

- **Video library** - browse, search, and filter every video on disk;
  enable/disable individual videos or bulk enable/disable a whole
  search/filter view.
- **One-click playlist** - "Select All Videos" shuffles every enabled video
  into the live playlist and applies it immediately, no restart needed for
  the change to take effect (mpv is signaled to pick up the new file).
- **Automatic library sync** - add or delete videos in the folder (over the
  network, or by unplugging the drive and editing it on another computer) and
  the library, playlist and dashboard follow within about 15 seconds. Files
  still being copied are picked up once they stop changing.
- **Player controls** - restart, stop, skip next/previous, rescan the video
  folder now.
- **Live preview** - a low-latency HLS stream of the actual display output
  (via `ffmpeg` X11 screen capture), viewable from `/stream`.
- **On-screen clock** - an optional live date/time overlay burned into the
  top-right corner of the display itself (`player/clock.lua`, an mpv script),
  toggled live from the dashboard without interrupting playback.
- **Playback history** - detects what's actually playing via mpv's IPC
  socket and logs it, powering a "Recently Played" panel.
- **Login-gated** - the whole dashboard sits behind a single username/password
  (see Configuration below).
- **Mobile-friendly** - responsive layout with a slide-in nav on narrow
  screens.

## Directory layout

```
web/
  app.py                 Flask dashboard - all routes/API, auth, background status pusher
  templates/
    index.html            Main dashboard UI
    login.html             Login page
    stream.html            Live HLS preview page
player/
  player_daemon.py        Keeps the player script running
  clock.lua                mpv script: on-screen date/time overlay
working_original.sh        Launches mpv with the current playlist (+ clock.lua)
scan_videos.py              Standalone CLI: rescans the video folder into the DB
deploy/
  signage-web.service       systemd unit for the dashboard (reference)
  video-player.service       systemd unit for the player daemon (reference)
  signage-web.env.example    Template for the auth credentials env file
requirements.txt
```

Not included (created at runtime, device-specific): the SQLite database,
logs, the Python virtualenv, and the `.flask_secret` / `clock_state` files
`app.py` writes next to itself.

## Setup

Tested on Ubuntu/Linux Mint with an X11 desktop session already running
(mpv renders to `DISPLAY=:0`).

```
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

System dependencies: `mpv`, `ffmpeg`, `ffprobe`, `xdpyinfo`.

### Configuration

The dashboard login is read from environment variables, not hardcoded:

```
SIGNAGE_AUTH_USERNAME=<username>
SIGNAGE_AUTH_PASSWORD_HASH=<werkzeug password hash>
```

Generate the hash with:

```
python3 -c "from werkzeug.security import generate_password_hash; print(generate_password_hash('your-password'))"
```

Copy `deploy/signage-web.env.example` to `/etc/signage-web.env`, fill in
both values, and `chmod 600` it - the shipped `deploy/signage-web.service`
unit loads it via `EnvironmentFile=`. If these aren't set, the dashboard
still runs but rejects every login attempt.

The video folder defaults to `/srv/videos` and is set with the
`SIGNAGE_VIDEO_DIR` environment variable in **both** systemd units (see
below for an external drive). Other paths are still hardcoded: the SQLite DB
(`~/signage/database/signage.db`) and the mpv IPC/playlist files under `/tmp`.

### Using an external drive

An SD card fills up fast; the videos can live on a USB hard drive instead.

1. **Format** the drive as ext4 if it will only ever be used by this
   machine (most reliable). Use exFAT if you want to plug it into a
   Windows/Mac PC to copy videos onto it.
2. **Find its UUID:** `lsblk -f` (e.g. `sda1 ... UUID=1234-ABCD`).
3. **Mount it at a fixed place on every boot.** Create the folder
   (`sudo mkdir -p /mnt/videos`) and add one line to `/etc/fstab`:

   ```
   # ext4
   UUID=<uuid>  /mnt/videos  ext4   defaults,nofail,x-systemd.device-timeout=10  0  2
   # exFAT (videos owned by the service user, uid/gid from `id joe`)
   UUID=<uuid>  /mnt/videos  exfat  defaults,nofail,uid=1000,gid=1000,x-systemd.device-timeout=10  0  0
   ```

   `nofail` lets the machine boot normally if the drive is unplugged. Then
   `sudo systemctl daemon-reload && sudo mount -a && df -h /mnt/videos`.
   For ext4, also `sudo chown -R joe:joe /mnt/videos`.
4. **Copy the existing videos across:** `rsync -a --info=progress2 /srv/videos/ /mnt/videos/`
5. **Point both units at it:** set `Environment="SIGNAGE_VIDEO_DIR=/mnt/videos"`
   in `video-player.service` and `signage-web.service`, then
   `sudo systemctl daemon-reload && sudo systemctl restart signage-web video-player`.
   Within ~15 s the library switches over. Videos are matched by filename,
   so their enabled/disabled setting and play counts carry over.
6. Once the dashboard shows everything playing from the drive, delete the
   old copies on the SD card to free the space.

If the drive is missing, the dashboard shows a warning and the library is
left untouched (an empty mount point is never taken to mean "all videos were
deleted"); the player waits and resumes when the drive is back.

### Running

Install the two systemd units from `deploy/` (edit the `User=`,
`WorkingDirectory=`, and `ExecStart=` paths to match your install location
first), then:

```
sudo systemctl daemon-reload
sudo systemctl enable --now video-player.service signage-web.service
```

The dashboard listens on port 5000.

## Security notes

- This was built for a trusted LAN. It's served over plain HTTP - the
  login password crosses the network unencrypted. Don't expose it directly
  to the internet without putting TLS in front of it.
- The gunicorn unit runs a single worker (`-w 1`) - the live status pushes
  and playback-history logging rely on that; running multiple workers would
  duplicate both.

## License

[MIT](LICENSE) © 2026 lagerbeer
