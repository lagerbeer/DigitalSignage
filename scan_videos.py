#!/usr/bin/env python3
"""
Scan videos and populate database
"""

import os
import sqlite3
import subprocess
from datetime import datetime

DB_PATH = os.path.expanduser('~/signage/database/signage.db')
VIDEO_DIR = os.environ.get('SIGNAGE_VIDEO_DIR', '/srv/videos')

def get_video_info(filepath):
    """Get video duration using ffprobe"""
    try:
        cmd = ['ffprobe', '-v', 'error', '-show_entries', 
               'format=duration', '-of', 
               'default=noprint_wrappers=1:nokey=1', filepath]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.stdout:
            return float(result.stdout.strip())
    except:
        pass
    return 0

def scan_videos():
    """Scan video directory and update database"""
    print(f"Scanning {VIDEO_DIR} for videos...")
    
    if not os.path.exists(VIDEO_DIR):
        print(f"Error: {VIDEO_DIR} does not exist")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # An unmounted drive leaves an empty mount point - don't treat that as
    # "every video was deleted".
    if not any(f.lower().endswith('.mp4') for f in os.listdir(VIDEO_DIR)):
        print(f"Error: no videos in {VIDEO_DIR} - is the video drive mounted? Not changing the database.")
        conn.close()
        return

    # Remove DB entries for files that no longer exist on disk
    cursor.execute("SELECT id, filepath FROM videos")
    for row in cursor.fetchall():
        if not os.path.exists(row[1]):
            cursor.execute("DELETE FROM playlist WHERE video_id=?", (row[0],))
            cursor.execute("DELETE FROM videos WHERE id=?", (row[0],))
    conn.commit()
    print("Pruned missing files from database")

    # Get all video files
    video_files = []
    for file in os.listdir(VIDEO_DIR):
        if file.lower().endswith('.mp4'):
            video_files.append(file)

    print(f"Found {len(video_files)} videos")
    
    # Insert into database
    count = 0
    for file in video_files:
        filepath = os.path.join(VIDEO_DIR, file)
        
        # Check if already exists
        cursor.execute("SELECT id FROM videos WHERE filepath = ?", (filepath,))
        if cursor.fetchone():
            continue
        
        # Get duration
        duration = get_video_info(filepath)
        
        # Insert
        cursor.execute("""
            INSERT INTO videos (filename, filepath, duration, added_date, enabled)
            VALUES (?, ?, ?, ?, 1)
        """, (file, filepath, duration, datetime.now().isoformat()))
        
        count += 1
        if count % 100 == 0:
            print(f"Added {count} videos...")
            conn.commit()
    
    conn.commit()
    conn.close()
    print(f"Added {count} new videos to database")

def create_default_playlist():
    """Create a default playlist with all enabled videos"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # Clear existing playlist
    cursor.execute("DELETE FROM playlist")
    
    # Get all enabled videos
    cursor.execute("SELECT id FROM videos WHERE enabled = 1 ORDER BY RANDOM()")
    videos = cursor.fetchall()
    
    # Insert into playlist
    for i, (video_id,) in enumerate(videos):
        cursor.execute("""
            INSERT INTO playlist (video_id, position)
            VALUES (?, ?)
        """, (video_id, i))
    
    conn.commit()
    conn.close()
    print(f"Created playlist with {len(videos)} videos")

if __name__ == "__main__":
    scan_videos()
    create_default_playlist()
    print("Done!")

def update_playlist_from_pc():
    """Update database to match PC's playlist"""
    pc_playlist = '/tmp/playlist.txt'
    
    if not os.path.exists(pc_playlist):
        print("No PC playlist found")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # Clear existing playlist
    cursor.execute("DELETE FROM playlist")
    
    # Read PC playlist and add to database
    with open(pc_playlist, 'r') as f:
        videos = f.readlines()
    
    for i, video_path in enumerate(videos):
        video_path = video_path.strip()
        filename = os.path.basename(video_path)
        
        # Find video ID
        cursor.execute("SELECT id FROM videos WHERE filename = ?", (filename,))
        result = cursor.fetchone()
        if result:
            video_id = result[0]
            cursor.execute("""
                INSERT INTO playlist (video_id, position)
                VALUES (?, ?)
            """, (video_id, i))
    
    conn.commit()
    conn.close()
    print(f"Updated playlist with {len(videos)} videos from PC")
