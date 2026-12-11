#!/usr/bin/env python3
"""Keeps the player script (working_original.sh -> mpv) running.

Keeping the library and playlist in step with the video folder is done by
the web app (web/app.py, sync_library), which rewrites the playlist and
restarts mpv when videos are added or removed.
"""

import os
import subprocess
import sys
import time
import logging
import signal

log_file = os.path.expanduser('~/signage/logs/player.log')

logging.basicConfig(
    filename=log_file,
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)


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

    def run(self):
        logging.info("Starting video player daemon "
                     f"(videos: {os.environ.get('SIGNAGE_VIDEO_DIR', '/srv/videos')})")

        script_path = os.path.expanduser('~/signage/working_original.sh')
        if not os.path.exists(script_path):
            logging.error(f"Player script not found at {script_path}")
            return

        # The script inherits this environment, including SIGNAGE_VIDEO_DIR.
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
