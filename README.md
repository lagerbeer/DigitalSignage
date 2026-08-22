# Digital Signage

A self-hosted digital signage system: a looping full-screen video player for
a dedicated display, plus a web dashboard to manage the video library,
playlist, and player from anywhere on the network.

## How it works

Two long-running services:

- **`video-player.service`** - `player/player_daemon.py` watches the video
  folder for changes (via `watchdog`) and keeps `working_original.sh`
  running, which launches `mpv` full-screen with the current playlist,
  looping forever. If `mpv` exits for any reason it's relaunched
  automatically within a couple of seconds.
- **`signage-web.service`** - `web/app.py`, a Flask + Flask-SocketIO
  dashboard (served via `gunicorn` + `eventlet`) that reads/writes the same
  SQLite database and talks to the running `mpv` over its JSON IPC socket.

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
- **Player controls** - restart, stop, skip next/previous, rescan the video
  folder for new files.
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
  player_daemon.py        Watches the video folder, keeps the player script running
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

Paths that are currently hardcoded in `web/app.py` / `player/player_daemon.py`
/ `working_original.sh` and will need adjusting for your setup: the video
folder (`/srv/videos`), the SQLite DB path (`~/signage/database/signage.db`),
and the mpv IPC/playlist paths under `/tmp`.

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
