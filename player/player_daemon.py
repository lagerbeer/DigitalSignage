#!/usr/bin/env python3

import glob
import json
import os
import random
import sqlite3
import subprocess
import sys
import time
import logging
import signal
import threading

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

VIDEO_DIR = '/srv/videos'
DB_PATH = os.path.expanduser('~/signage/database/signage.db')
PLAYLIST_FILE = '/tmp/playlist.txt'
log_file = os.path.expanduser('~/signage/logs/player.log')

logging.basicConfig(
    filename=log_file,
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)


def reload_playlist():
    """Regenerate playlist from disk and restart mpv."""
    try:
        videos = glob.glob(f'{VIDEO_DIR}/*.mp4')
        random.shuffle(videos)
        with open(PLAYLIST_FILE, 'w') as f:
            f.write('\n'.join(videos) + '\n')
        subprocess.run(['pkill', '-f', 'mpv'], stderr=subprocess.DEVNULL)
        logging.info(f"Playlist reloaded with {len(videos)} videos")
    except Exception as e:
        logging.error(f"Playlist reload error: {e}")


def db_add_video(filepath):
    filename = os.path.basename(filepath)
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM videos WHERE filepath=?", (filepath,))
        if cursor.fetchone():
            conn.close()
            return
        cursor.execute("""
            INSERT INTO videos (filename, filepath, duration, added_date, enabled)
            VALUES (?, ?, 0, datetime('now'), 1)
        """, (filename, filepath))
        video_id = cursor.lastrowid
        cursor.execute("SELECT MAX(position) FROM playlist")
        row = cursor.fetchone()
        next_pos = (row[0] or 0) + 1
        cursor.execute("INSERT INTO playlist (video_id, position) VALUES (?, ?)",
                       (video_id, next_pos))
        conn.commit()
        conn.close()
        logging.info(f"Added to DB: {filename}")
    except Exception as e:
        logging.error(f"DB add error for {filename}: {e}")


def db_remove_video(filepath):
    filename = os.path.basename(filepath)
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM videos WHERE filepath=?", (filepath,))
        row = cursor.fetchone()
        if row:
            cursor.execute("DELETE FROM playlist WHERE video_id=?", (row[0],))
            cursor.execute("DELETE FROM videos WHERE id=?", (row[0],))
            conn.commit()
            logging.info(f"Removed from DB: {filename}")
        conn.close()
    except Exception as e:
        logging.error(f"DB remove error for {filename}: {e}")


class VideoFolderHandler(FileSystemEventHandler):
    def _is_mp4(self, path):
        return path.lower().endswith('.mp4')

    def on_created(self, event):
        if not event.is_directory and self._is_mp4(event.src_path):
            time.sleep(2)  # wait for file to finish copying
            db_add_video(event.src_path)
            reload_playlist()

    def on_deleted(self, event):
        if not event.is_directory and self._is_mp4(event.src_path):
            db_remove_video(event.src_path)
            reload_playlist()

    def on_moved(self, event):
        if not event.is_directory:
            if self._is_mp4(event.src_path):
                db_remove_video(event.src_path)
            if self._is_mp4(event.dest_path):
                db_add_video(event.dest_path)
            reload_playlist()


class VideoPlayer:
    def __init__(self):
        self.process = None
        self.running = True
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)

    def signal_handler(self, signum, frame):
        logging.info(f"Received signal {signum}, shutting down...")
        self.running = False
        if self.process:
            self.process.terminate()
        sys.exit(0)

    def start_watcher(self):
        observer = Observer()
        observer.schedule(VideoFolderHandler(), VIDEO_DIR, recursive=False)
        observer.daemon = True
        observer.start()
        logging.info(f"Watching {VIDEO_DIR} for changes")

    def run(self):
        logging.info("Starting video player daemon")
        self.start_watcher()

        script_path = os.path.expanduser('~/signage/working_original.sh')
        if not os.path.exists(script_path):
            logging.error(f"Player script not found at {script_path}")
            return

        self.process = subprocess.Popen(
            ['/bin/bash', script_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        logging.info(f"Player started with PID {self.process.pid}")

        while self.running and self.process and self.process.poll() is None:
            time.sleep(10)

        if self.process and self.process.poll() is not None:
            logging.warning(f"Player exited with code {self.process.returncode}")


if __name__ == "__main__":
    player = VideoPlayer()
    player.run()
