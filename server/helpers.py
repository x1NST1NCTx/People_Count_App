# helpers.py
import os
import re
import cv2
import socket
import logging
import uuid
import torch
import json, rsa, base64  
from datetime import datetime 
from pathlib import Path
import hashlib
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

# from appdirs import user_data_dir

# Configure Argon2 hasher (tweak costs as needed for your hardware)
ph = PasswordHasher(
    time_cost=3,          # Iterations
    memory_cost=64*1024,  # 64 MB memory
    parallelism=2         # Threads
)

def get_app_data_path():
    appname = "People Count"
    appauthor = "PeopleCountData"
    path = Path(os.getcwd((appname, appauthor)))
    path.mkdir(parents=True, exist_ok=True)
    return path

def hash_password(password: str) -> str:
    """Hash a password using Argon2 for storing in DB."""
    return ph.hash(password)

def check_password(password: str, stored_hash: str) -> bool:
    """Verify supplied password against stored Argon2 hash."""
    try:
        ph.verify(stored_hash, password)
        return True
    except VerifyMismatchError:
        return False

# Legacy SHA-256 check for migration
def legacy_check_password(password: str, stored_hash: str) -> bool:
    """Verify against old SHA-256 hash for migration."""
    return hashlib.sha256(password.encode()).hexdigest() == stored_hash

def get_mac_address():
    mac = uuid.getnode()
    return ':'.join(['{:02X}'.format((mac >> ele) & 0xff) for ele in range(40, -1, -8)])

def get_stream_log_path():
    log_base_dir = os.path.join(os.getcwd(), 'stream_logs')
    os.makedirs(log_base_dir, exist_ok=True)
    today_date = datetime.now().strftime('%Y-%m-%d')
    log_dir = os.path.join(log_base_dir, today_date)
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, "stream_log.log")

def update_global_logger():
    log_file_path = get_stream_log_path()
    logging.getLogger().handlers.clear()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[
            logging.FileHandler(log_file_path),
            logging.StreamHandler()
        ]
    )
    logging.info(f"Log file updated for new day: {log_file_path}")

def setup_logging():
    log_file_path = get_stream_log_path()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[
            logging.FileHandler(log_file_path, encoding='utf-8', mode='a'),
            logging.StreamHandler()
        ]
    )

def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0)
    try:
        s.connect(('10.254.254.254', 1))
        local_ip = s.getsockname()[0]
    except Exception:
        local_ip = '127.0.0.1'
    finally:
        s.close()
    return local_ip

def is_valid_port(port):
    try:
        port = int(port)
        return 1024 <= port <= 65535
    except ValueError:
        return False

def save_snapshot(frame, path):
    try:
        cv2.imwrite(path, frame)
    except Exception as e:
        logging.error(f"Error saving snapshot: {e}")

def is_valid_ip(ip):
    pattern = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
    return bool(pattern.match(ip))
