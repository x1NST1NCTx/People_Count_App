import os
import sqlite3
import logging
from globals import DB_NAME
from datetime import datetime, timedelta

def init_database():
    db_path = os.path.join(DB_NAME)  
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS cameras (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                password TEXT NOT NULL,
                ip_address TEXT NOT NULL,
                port TEXT NOT NULL,
                rtsp_link TEXT NOT NULL
            )
        """)

        init_user_license_tables(conn)
        # cleanup_duplicate_licenses(conn)

        conn.commit()
        return conn, cursor
    except Exception as e:
        logging.error(f"Database: Error initializing database: {e}")
        raise

def init_user_license_tables(conn):
    try:
        cursor = conn.cursor()

        # Users table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                hash_scheme TEXT NOT NULL DEFAULT 'sha256',  -- 'sha256' for legacy, 'argon2' for new
                is_admin INTEGER DEFAULT 0,
                failed_attempts INTEGER DEFAULT 0,
                last_failed_attempt TIMESTAMP DEFAULT NULL
            )
        """)


        # Licenses table (ONE LICENSE PER USER enforced)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS licenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER UNIQUE NOT NULL,
                license_key TEXT NOT NULL,
                max_channels INTEGER NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)


        # Camera Event Logs table (stores every In/Out/Reset event)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS camera_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,   -- 'In', 'Out', 'Reset'
                count INTEGER NOT NULL,     -- count after this event
                timestamp DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(camera_id) REFERENCES cameras(id)
            )
        """)
  
        conn.commit()
    except Exception as e:
        logging.error(f"Database: Failed to create user/license tables: {e}")
        raise


class DatabaseHelper:
    def __init__(self, conn):
        self.conn = conn

    def insert_camera_event(self, camera_id, event_type, count, timestamp=None):
        try:
            """Insert a camera event. If no timestamp given, use current system time."""
            if timestamp is None:
                timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            sql = """
            INSERT INTO camera_events (camera_id, event_type, count, timestamp)
            VALUES (?, ?, ?, ?)
            """
            cursor = self.conn.cursor()
            cursor.execute(sql, (camera_id, event_type, count, timestamp))
            self.conn.commit()
            logging.info(f"Logged camera_id={camera_id} {event_type} (count={count}) to DB")
        except Exception as e:
            logging.error(f"Error saving camera event: {e}")
            raise

    def get_camera_event_history(self, camera_id, event_type=None):
        """Retrieve event history for a given camera."""
        try:
            cursor = self.conn.cursor()
            if event_type:
                cursor.execute(
                    "SELECT timestamp, event_type, count FROM camera_events WHERE camera_id=? AND event_type=? ORDER BY timestamp",
                    (camera_id, event_type)
                )
            else:
                cursor.execute(
                    "SELECT timestamp, event_type, count FROM camera_events WHERE camera_id=? ORDER BY timestamp",
                    (camera_id,)
                )
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error fetching camera event history: {e}")
            return []

    
    def clear_old_events(self, days=180):
        """Delete camera_events older than the given number of days AND reset autoincrement counter."""
        cutoff_date = datetime.now() - timedelta(days=days)
        cutoff_str = cutoff_date.strftime('%Y-%m-%d %H:%M:%S')
        cursor = self.conn.cursor()
        cursor.execute('DELETE FROM camera_events WHERE timestamp < ?', (cutoff_str,))
        # --- Add this line to reset AUTOINCREMENT for camera_events ---
        cursor.execute("DELETE FROM sqlite_sequence WHERE name='camera_events';")
        # -------------------------------------------------------------
        self.conn.commit()
        logging.info(f"Cleared camera events older than {days} days and reset autoincrement (before {cutoff_str})")
    

