#!/usr/bin/env python3
"""Digital Signage control panel — Flask backend.

Serves the dashboard, exposes the video library / playlist / player-control
API, and proxies a live HLS preview of the display via ffmpeg screen capture.
"""
import sys
from functools import wraps
from flask import Flask, render_template, jsonify, request, send_file, session, redirect, url_for
from flask_socketio import SocketIO
from werkzeug.security import check_password_hash
import sqlite3
import json
import subprocess
import os
import glob
import threading
import random
import time
import socket as pysocket
from datetime import timedelta

STREAM_DIR = '/dev/shm/hls_stream'
DB_PATH = os.path.expanduser('~/signage/database/signage.db')
# Where the videos live - e.g. the mount point of an external drive.
# Set SIGNAGE_VIDEO_DIR in both systemd units to change it.
VIDEO_DIR = os.environ.get('SIGNAGE_VIDEO_DIR', '/srv/videos').rstrip('/') or '/'
LIBRARY_SYNC_INTERVAL = 15  # seconds between automatic library syncs
PLAYLIST_FILE = '/tmp/playlist.txt'
MPV_IPC = '/tmp/mpv-ipc'
CLOCK_STATE_FILE = os.path.expanduser('~/signage/clock_state')
SECRET_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.flask_secret')
VIDEO_EXTENSIONS = ('.mp4', '.mkv', '.avi', '.mov', '.wmv', '.flv', '.webm', '.m4v', '.ts', '.mpg', '.mpeg')

# Dashboard login. Configured via environment variables (see the systemd unit
# or README) rather than hardcoded, since this is source-controlled.
# AUTH_PASSWORD_HASH must be produced with werkzeug.security.generate_password_hash.
AUTH_USERNAME = os.environ.get('SIGNAGE_AUTH_USERNAME')
AUTH_PASSWORD_HASH = os.environ.get('SIGNAGE_AUTH_PASSWORD_HASH')
if not AUTH_USERNAME or not AUTH_PASSWORD_HASH:
    print(
        'WARNING: SIGNAGE_AUTH_USERNAME / SIGNAGE_AUTH_PASSWORD_HASH are not set - '
        'dashboard login will reject every attempt until both are configured.',
        file=sys.stderr
    )


def _load_or_create_secret_key():
    """Persists the session-signing key across restarts so a service restart
    doesn't silently log everyone out."""
    try:
        with open(SECRET_KEY_FILE, 'r') as f:
            key = f.read().strip()
            if key:
                return key
    except OSError:
        pass
    key = os.urandom(32).hex()
    try:
        fd = os.open(SECRET_KEY_FILE, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(key)
    except OSError:
        pass
    return key


app = Flask(__name__)
app.config['SECRET_KEY'] = _load_or_create_secret_key()
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.permanent_session_lifetime = timedelta(days=30)
socketio = SocketIO(app, cors_allowed_origins="*")

_stream_process = None
_stream_lock = threading.Lock()


@socketio.on('connect')
def handle_socket_connect():
    if not session.get('authed'):
        return False  # reject - live status pushes are for logged-in dashboards only


# ------------------------------------------------------------------------- auth

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get('authed'):
            if request.path.startswith('/api/') or request.path.startswith('/stream/hls/'):
                return jsonify({'success': False, 'error': 'Not authenticated'}), 401
            return redirect(url_for('login', next=request.path))
        return view(*args, **kwargs)
    return wrapped


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        username = request.form.get('username', '')
        password = request.form.get('password', '')
        if AUTH_USERNAME and AUTH_PASSWORD_HASH and username == AUTH_USERNAME \
                and check_password_hash(AUTH_PASSWORD_HASH, password):
            session.clear()
            session['authed'] = True
            session.permanent = True
            dest = request.args.get('next') or url_for('index')
            if not dest.startswith('/'):
                dest = url_for('index')
            return redirect(dest)
        error = 'Incorrect username or password.'
    return render_template('login.html', error=error)


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect(url_for('login'))


# --------------------------------------------------------------------- database

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS videos (
        id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, filepath TEXT UNIQUE NOT NULL,
        duration INTEGER DEFAULT 0, width INTEGER DEFAULT 0, height INTEGER DEFAULT 0,
        filesize INTEGER DEFAULT 0, added_date DATETIME DEFAULT CURRENT_TIMESTAMP,
        play_count INTEGER DEFAULT 0, enabled BOOLEAN DEFAULT 1)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS playlist (
        id INTEGER PRIMARY KEY AUTOINCREMENT, video_id INTEGER, position INTEGER,
        FOREIGN KEY (video_id) REFERENCES videos(id))''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS playback_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, video_id INTEGER, start_time DATETIME,
        status TEXT, FOREIGN KEY (video_id) REFERENCES videos(id))''')
    conn.commit()
    conn.close()


init_db()


# ----------------------------------------------------------------------- status

def get_uptime():
    try:
        with open('/proc/uptime') as f:
            return str(timedelta(seconds=float(f.readline().split()[0])))
    except OSError:
        return 'N/A'


def get_cpu_temp():
    """Reads the live SoC/CPU temperature straight from the kernel - not stored,
    always current."""
    for zone in sorted(glob.glob('/sys/class/thermal/thermal_zone*')):
        try:
            with open(os.path.join(zone, 'temp')) as f:
                milli = int(f.read().strip())
            if 0 < milli < 150000:
                return round(milli / 1000, 1)
        except (OSError, ValueError):
            continue
    return None


def get_current_video():
    try:
        s = pysocket.socket(pysocket.AF_UNIX, pysocket.SOCK_STREAM)
        s.settimeout(1)
        s.connect(MPV_IPC)
        s.send((json.dumps({"command": ["get_property", "filename"]}) + '\n').encode())
        response = json.loads(s.recv(4096).decode())
        s.close()
        return response.get('data') or ''
    except (OSError, ValueError, json.JSONDecodeError):
        return ''


def is_player_running():
    try:
        return subprocess.run(['pgrep', '-f', 'mpv'], capture_output=True).returncode == 0
    except OSError:
        return False


def build_status():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT COUNT(*) FROM videos WHERE enabled=1')
    video_enabled = cursor.fetchone()[0]
    cursor.execute('SELECT COUNT(*) FROM videos')
    video_total = cursor.fetchone()[0]
    cursor.execute('SELECT COUNT(*) FROM playlist')
    playlist_count = cursor.fetchone()[0]
    conn.close()

    running = is_player_running()
    return {
        'player_status': 'playing' if running else 'stopped',
        'current_video': get_current_video() if running else '',
        'cpu_temp': get_cpu_temp(),
        'video_enabled': video_enabled,
        'video_total': video_total,
        'playlist_count': playlist_count,
        'uptime': get_uptime(),
        'library_available': _library_available,
        'video_dir': VIDEO_DIR,
    }


_last_logged_video = None


def _log_playback_change(current_video):
    """Records a playback_log entry (and bumps play_count) the moment mpv's
    current file changes - this is the only reliable signal we have for what
    actually played, since mpv's IPC socket doesn't push change events."""
    global _last_logged_video
    if not current_video or current_video == _last_logged_video:
        return
    _last_logged_video = current_video
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id FROM videos WHERE filename=?', (current_video,))
    row = cursor.fetchone()
    video_id = row['id'] if row else None
    cursor.execute(
        "INSERT INTO playback_log (video_id, start_time, status) VALUES (?, datetime('now','localtime'), 'played')",
        (video_id,)
    )
    if video_id is not None:
        cursor.execute('UPDATE videos SET play_count = play_count + 1 WHERE id=?', (video_id,))
    conn.commit()
    conn.close()


def background_updater():
    """Pushes a fresh, real status snapshot to every connected browser every
    few seconds so the dashboard updates live without polling, records
    playback history, and keeps the library in step with the video folder."""
    last_sync = 0
    while True:
        socketio.sleep(5)
        if time.monotonic() - last_sync >= LIBRARY_SYNC_INTERVAL:
            last_sync = time.monotonic()
            try:
                sync_library()
            except Exception as e:  # never let a sync error kill the status pusher
                print(f'Library sync failed: {e}', file=sys.stderr)
        status = build_status()
        _log_playback_change(status.get('current_video'))
        socketio.emit('status_update', status)


# ------------------------------------------------------------------ library sync
#
# The database is reconciled against what is actually on disk by polling,
# rather than by filesystem events: inotify misses changes made while the
# drive was unplugged, made on another computer, or made before the drive was
# mounted, and a bulk copy would otherwise restart the player once per file.

_sync_lock = threading.Lock()
_library_available = True  # False while VIDEO_DIR looks unplugged/empty
_seen_files = {}  # path -> (size, mtime) from the previous pass, to spot files still copying
SETTLED_AGE = 120  # a file untouched this many seconds is treated as fully copied
SKIP_DIRS = {'System Volume Information', '$RECYCLE.BIN', 'lost+found'}


def list_video_files():
    """Every video file under VIDEO_DIR, as {path: (size, mtime)}. Skips
    hidden files (macOS '._' files, rsync temp files) and OS junk folders
    that Windows/macOS leave on removable drives."""
    found = {}
    for root, dirs, files in os.walk(VIDEO_DIR):
        dirs[:] = [d for d in dirs if not d.startswith(('.', '$')) and d not in SKIP_DIRS]
        for fname in files:
            if fname.startswith('.') or not fname.lower().endswith(VIDEO_EXTENSIONS):
                continue
            fpath = os.path.join(root, fname)
            try:
                st = os.stat(fpath)
            except OSError:
                continue
            found[fpath] = (st.st_size, st.st_mtime)
    return found


def probe_video(fpath):
    duration = width = height = 0
    try:
        probe = subprocess.run(
            ['ffprobe', '-v', 'quiet', '-print_format', 'json', '-show_streams', '-show_format', fpath],
            capture_output=True, text=True, timeout=30
        )
        info = json.loads(probe.stdout)
        duration = int(float(info.get('format', {}).get('duration', 0)))
        for stream in info.get('streams', []):
            if stream.get('codec_type') == 'video':
                width, height = stream.get('width', 0), stream.get('height', 0)
                break
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
        pass
    return duration, width, height


def sync_library():
    """Brings the videos table in line with VIDEO_DIR: adds new files, drops
    deleted ones, and puts a fresh playlist live if anything changed.
    Returns a summary dict."""
    global _library_available
    with _sync_lock:
        result = _sync_library_locked()
    _library_available = result['available']
    if result['added'] or result['removed'] or result['moved']:
        rebuild_playlist()
        socketio.emit('library_changed', result)
    elif not os.path.exists(PLAYLIST_FILE) and result['available']:
        rebuild_playlist()  # e.g. after a reboot cleared /tmp
    return result


def _sync_library_locked():
    on_disk = list_video_files() if os.path.isdir(VIDEO_DIR) else {}
    result = {'added': 0, 'removed': 0, 'moved': 0, 'pending': 0, 'available': True}

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id, filename, filepath FROM videos')
    rows = cursor.fetchall()

    # Safety: an unplugged drive looks exactly like "every video was deleted"
    # (the bare mount point is an empty folder). Never wipe the library on
    # that basis - wait for the drive to come back.
    if not on_disk and rows:
        conn.close()
        result['available'] = False
        return result

    known = {r['filepath'] for r in rows}
    missing = [r for r in rows if r['filepath'] not in on_disk]
    missing_by_name = {}
    for r in missing:
        missing_by_name.setdefault(r['filename'], r)

    now = time.time()
    for fpath, (size, mtime) in sorted(on_disk.items()):
        if fpath in known:
            continue
        settled = _seen_files.get(fpath) == (size, mtime) or now - mtime > SETTLED_AGE
        if not settled or size == 0:
            result['pending'] += 1  # still being copied - pick it up next pass
            continue
        fname = os.path.basename(fpath)
        moved = missing_by_name.pop(fname, None)
        if moved is not None:
            # Same file, new location (e.g. moved to the external drive or
            # into a subfolder) - keep its enabled flag and play count.
            cursor.execute('UPDATE videos SET filepath=? WHERE id=?', (fpath, moved['id']))
            missing.remove(moved)
            result['moved'] += 1
            continue
        duration, width, height = probe_video(fpath)
        cursor.execute(
            'INSERT INTO videos (filename, filepath, duration, width, height, filesize) VALUES (?,?,?,?,?,?)',
            (fname, fpath, duration, width, height, size)
        )
        result['added'] += 1

    for r in missing:
        cursor.execute('DELETE FROM playlist WHERE video_id=?', (r['id'],))
        cursor.execute('DELETE FROM videos WHERE id=?', (r['id'],))
        result['removed'] += 1

    conn.commit()
    conn.close()
    _seen_files.clear()
    _seen_files.update(on_disk)
    return result


def rebuild_playlist():
    """Shuffles every enabled video into the live playlist (file + DB table)
    and restarts mpv so it plays the new list. Returns the video count."""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id, filepath FROM videos WHERE enabled = 1')
    rows = list(cursor.fetchall())
    random.shuffle(rows)

    with open(PLAYLIST_FILE, 'w') as f:
        f.write(''.join(r['filepath'] + '\n' for r in rows))

    cursor.execute('DELETE FROM playlist')
    cursor.executemany('INSERT INTO playlist (video_id, position) VALUES (?, ?)',
                       [(r['id'], i) for i, r in enumerate(rows)])
    conn.commit()
    conn.close()

    # The player script relaunches mpv automatically whenever it exits,
    # picking up the freshly written playlist file.
    subprocess.run(['pkill', '-f', 'mpv'], stderr=subprocess.DEVNULL)
    return len(rows)


# ------------------------------------------------------------------- HLS preview

def get_display_resolution():
    try:
        result = subprocess.run(['xdpyinfo'], capture_output=True, text=True,
                                 env={**os.environ, 'DISPLAY': ':0'})
        for line in result.stdout.split('\n'):
            if 'dimensions:' in line:
                return line.strip().split()[1]
    except OSError:
        pass
    return '1920x1080'


def start_hls_stream():
    global _stream_process
    with _stream_lock:
        if _stream_process and _stream_process.poll() is None:
            return
        os.makedirs(STREAM_DIR, exist_ok=True)
        for f in glob.glob(f'{STREAM_DIR}/*.ts'):
            os.remove(f)
        resolution = get_display_resolution()
        cmd = [
            'ffmpeg', '-y', '-f', 'x11grab', '-framerate', '25',
            '-video_size', resolution, '-i', ':0',
            '-c:v', 'libx264', '-preset', 'ultrafast',
            '-tune', 'zerolatency', '-g', '25',
            '-sc_threshold', '0',
            '-vf', 'scale=1280:720',
            '-f', 'hls', '-hls_time', '1',
            '-hls_list_size', '3',
            '-hls_flags', 'delete_segments+append_list+omit_endlist',
            '-hls_segment_filename', f'{STREAM_DIR}/seg%05d.ts',
            f'{STREAM_DIR}/stream.m3u8'
        ]
        env = {**os.environ, 'DISPLAY': ':0', 'XAUTHORITY': os.path.expanduser('~/.Xauthority')}
        _stream_process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)


def stop_hls_stream():
    global _stream_process
    with _stream_lock:
        if _stream_process:
            _stream_process.terminate()
            _stream_process = None


# --------------------------------------------------------------------- pages

@app.route('/')
@login_required
def index():
    return render_template('index.html')


@app.route('/stream')
@login_required
def stream_page():
    return render_template('stream.html')


@app.route('/favicon.ico')
def favicon():
    return '', 204


# --------------------------------------------------------------------- status API

@app.route('/api/status')
@login_required
def api_status():
    return jsonify(build_status())


def _disk_stat_df(path):
    try:
        result = subprocess.run(['df', '-B1', path], capture_output=True, text=True)
        parts = result.stdout.strip().split('\n')[-1].split()
        total, used, free, source = int(parts[1]), int(parts[2]), int(parts[3]), parts[0]
        root = subprocess.run(['df', '/'], capture_output=True, text=True).stdout.strip().split('\n')[-1].split()[0]
        return {
            'source': source,
            'total_gb': round(total / 1e9, 1),
            'used_gb': round(used / 1e9, 1),
            'free_gb': round(free / 1e9, 1),
            'percent': round((used / total) * 100) if total else 0,
            'same_as_system': source == root,
        }
    except (OSError, IndexError, ValueError):
        return {'total_gb': 0, 'used_gb': 0, 'free_gb': 0, 'percent': 0, 'same_as_system': True}


@app.route('/api/storage')
@login_required
def api_storage():
    return jsonify({'videos': _disk_stat_df(VIDEO_DIR)})


# --------------------------------------------------------------------- videos API

@app.route('/api/videos')
@login_required
def api_videos():
    page = max(1, int(request.args.get('page', 1)))
    page_size = min(200, max(1, int(request.args.get('page_size', 50))))
    q = request.args.get('q', '').strip()
    filt = request.args.get('filter', 'all')

    where, params = [], []
    if q:
        where.append('filename LIKE ?')
        params.append(f'%{q}%')
    if filt == 'enabled':
        where.append('enabled = 1')
    elif filt == 'disabled':
        where.append('enabled = 0')
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(f'SELECT COUNT(*) FROM videos {where_sql}', params)
    total = cursor.fetchone()[0]

    offset = (page - 1) * page_size
    cursor.execute(
        f'SELECT id, filename, duration, width, height, play_count, enabled '
        f'FROM videos {where_sql} ORDER BY filename LIMIT ? OFFSET ?',
        params + [page_size, offset]
    )
    videos = [dict(r) for r in cursor.fetchall()]
    conn.close()

    total_pages = max(1, -(-total // page_size))
    return jsonify({'videos': videos, 'total': total, 'page': page,
                     'page_size': page_size, 'total_pages': total_pages})


@app.route('/api/video/<int:video_id>/toggle', methods=['POST'])
@login_required
def api_toggle_video(video_id):
    data = request.json or {}
    enabled = 1 if data.get('enabled') else 0
    conn = get_db()
    conn.execute('UPDATE videos SET enabled=? WHERE id=?', (enabled, video_id))
    conn.commit()
    conn.close()
    return jsonify({'success': True})


@app.route('/api/videos/bulk-toggle', methods=['POST'])
@login_required
def api_bulk_toggle_videos():
    """Enables/disables every video matching the current search+filter view -
    lets you curate large batches without clicking one at a time."""
    data = request.json or {}
    enabled = 1 if data.get('enabled') else 0
    q = (data.get('q') or '').strip()
    filt = data.get('filter', 'all')

    where, params = [], []
    if q:
        where.append('filename LIKE ?')
        params.append(f'%{q}%')
    if filt == 'enabled':
        where.append('enabled = 1')
    elif filt == 'disabled':
        where.append('enabled = 0')
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(f'UPDATE videos SET enabled=? {where_sql}', [enabled] + params)
    affected = cursor.rowcount
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'affected': affected})


@app.route('/api/scan', methods=['POST'])
@login_required
def api_scan():
    try:
        r = sync_library()
    except OSError as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    if not r['available']:
        return jsonify({'success': False, 'error': f'No videos found in {VIDEO_DIR} - is the video drive plugged in and mounted?'}), 503
    msg = f"Scan complete: {r['added']} new, {r['removed']} removed"
    if r['pending']:
        msg += f", {r['pending']} still copying"
    return jsonify({'success': True, **r, 'message': msg})


# ------------------------------------------------------------------- playlist API

@app.route('/api/playlist')
@login_required
def api_playlist():
    page = max(1, int(request.args.get('page', 1)))
    page_size = min(200, max(1, int(request.args.get('page_size', 50))))

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT COUNT(*) FROM playlist')
    total = cursor.fetchone()[0]

    offset = (page - 1) * page_size
    cursor.execute('''
        SELECT p.position, v.filename, v.duration
        FROM playlist p JOIN videos v ON p.video_id = v.id
        ORDER BY p.position LIMIT ? OFFSET ?
    ''', (page_size, offset))
    items = [dict(r) for r in cursor.fetchall()]
    conn.close()

    total_pages = max(1, -(-total // page_size))
    return jsonify({'items': items, 'total': total, 'page': page,
                     'page_size': page_size, 'total_pages': total_pages})


@app.route('/api/playlist/build-all', methods=['POST'])
@login_required
def api_build_playlist_all():
    """Selects every enabled video, shuffles it, and puts it live - this is
    the one-click 'select all videos' action."""
    try:
        count = rebuild_playlist()
    except OSError as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    if not count:
        return jsonify({'success': False, 'error': 'No enabled videos found'}), 400
    return jsonify({'success': True, 'count': count,
                    'message': f'Playlist rebuilt with all {count} enabled videos'})


# -------------------------------------------------------------------- player API

def send_mpv_command(command):
    """Sends a command to the running mpv instance over its IPC socket -
    raises if mpv isn't currently running or doesn't respond."""
    s = pysocket.socket(pysocket.AF_UNIX, pysocket.SOCK_STREAM)
    s.settimeout(2)
    s.connect(MPV_IPC)
    s.send((json.dumps({"command": command}) + '\n').encode())
    resp = json.loads(s.recv(4096).decode())
    s.close()
    return resp


@app.route('/api/player/control/<action>', methods=['POST'])
@login_required
def api_player_control(action):
    try:
        if action == 'restart':
            subprocess.run(['pkill', '-f', 'mpv'], stderr=subprocess.DEVNULL)
            return jsonify({'success': True, 'message': 'Player restarting'})

        elif action == 'stop':
            subprocess.run(['pkill', '-f', 'mpv'], stderr=subprocess.DEVNULL)
            return jsonify({'success': True, 'message': 'Player stopped'})

        elif action == 'next':
            send_mpv_command(['playlist-next'])
            return jsonify({'success': True, 'message': 'Skipped to next'})

        elif action == 'previous':
            send_mpv_command(['playlist-prev'])
            return jsonify({'success': True, 'message': 'Skipped to previous'})

        else:
            return jsonify({'success': False, 'error': f'Unknown action: {action}'}), 400

    except (OSError, ValueError, json.JSONDecodeError) as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ------------------------------------------------------------------- display settings

@app.route('/api/settings/clock', methods=['GET'])
@login_required
def api_get_clock_setting():
    try:
        with open(CLOCK_STATE_FILE, 'r') as f:
            enabled = f.read().strip() != 'off'
    except OSError:
        enabled = True  # no state file yet - the overlay defaults to on
    return jsonify({'enabled': enabled})


@app.route('/api/settings/clock', methods=['POST'])
@login_required
def api_set_clock_setting():
    data = request.json or {}
    enabled = bool(data.get('enabled'))

    # Persist first, so a future mpv (re)launch picks up the choice even if
    # mpv isn't running right now to receive the live toggle below.
    try:
        with open(CLOCK_STATE_FILE, 'w') as f:
            f.write('on' if enabled else 'off')
    except OSError as e:
        return jsonify({'success': False, 'error': str(e)}), 500

    try:
        send_mpv_command(['script-message', 'clock-toggle', 'on' if enabled else 'off'])
    except (OSError, ValueError, json.JSONDecodeError):
        pass  # mpv not running right now - the state file will apply on next launch

    return jsonify({'success': True, 'enabled': enabled})


# -------------------------------------------------------------------- stream API

@app.route('/stream/hls/<path:filename>')
@login_required
def serve_hls(filename):
    return send_file(os.path.join(STREAM_DIR, filename))


@app.route('/api/stream/start', methods=['POST'])
@login_required
def api_stream_start():
    start_hls_stream()
    return jsonify({'success': True, 'streaming': True})


@app.route('/api/stream/stop', methods=['POST'])
@login_required
def api_stream_stop():
    stop_hls_stream()
    return jsonify({'success': True, 'streaming': False})


@app.route('/api/stream/status')
@login_required
def api_stream_status():
    running = _stream_process is not None and _stream_process.poll() is None
    return jsonify({'streaming': running})


# ------------------------------------------------------------------- recent plays

@app.route('/api/recent')
@login_required
def api_recent():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT pl.start_time, v.filename
        FROM playback_log pl LEFT JOIN videos v ON pl.video_id = v.id
        ORDER BY pl.id DESC LIMIT 10
    ''')
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify(rows)


# Started unconditionally at import time (not gated behind __main__) because
# production runs this module through gunicorn, which imports it directly and
# never executes the __main__ block below. Relies on running a single worker
# process (-w 1 in the systemd unit) so this doesn't fire more than once.
socketio.start_background_task(background_updater)


if __name__ == '__main__':
    socketio.run(app, host='0.0.0.0', port=5000, debug=False, allow_unsafe_werkzeug=True)
