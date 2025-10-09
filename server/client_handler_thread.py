#client_handler_thread.py
from datetime import datetime
import pickle
import struct
import time
import logging
import cv2
from PyQt5.QtGui import *
from PyQt5.QtCore import *  
from PyQt5.QtWidgets import *
from crypto_utils import encrypt_data
from database import init_database
from helpers import check_password, legacy_check_password, hash_password  # Import secure helpers
from datetime import datetime, timedelta
from license_utils import verify_license  # Import for license verification

class ClientHandlerThread(QThread):
    client_disconnected = pyqtSignal(str)
    
    def __init__(self, parent, client_socket):
        super().__init__(parent)
        self.parent_app = parent
        self.client_socket = client_socket
        self.running = True
        

    def run(self):
        self.conn, _ = init_database()  # Initialize DB connection once

        try:
            # Step 1: Receive Login Info
            login_data = self.receive_data()
            username = login_data.get("username")
            password = login_data.get("password")
            auth_ok, is_admin_flag = self.authenticate_user(self.conn, username, password)
            if not auth_ok:
                self.send_data({"status": "LOGIN_FAILED"})
                return
            self.send_data({"status": "LOGIN_SUCCESS", "is_admin": is_admin_flag}) 
            
            # Continue with streaming...
            while self.running:
                data_dict = {}
                total_occ = 0
                for cam_id, thread in self.parent_app.camera_threads.items():
                    if cam_id not in self.parent_app.last_frames:
                        continue
                    frame = self.parent_app.last_frames[cam_id]
                    _, jpg_bytes = cv2.imencode('.jpg', frame)
                    in_count = len(thread.counter_enter)
                    out_count = len(thread.counter_out)
                    local_occ = thread.local_occupancy
                    total_occ += local_occ
                    rtsp_link = getattr(thread, "url", f"Unknown-{cam_id}")
                    data_dict[cam_id] = {
                        "frame": jpg_bytes.tobytes(),
                        "is_live": True,  # or actual logic for live state
                        "in": in_count,
                        "out": out_count,
                        "occupancy": local_occ,
                        "rtsp_link": rtsp_link
                    }
                data_dict["total_occupancy"] = total_occ
                
                # Add total cameras from database
                data_dict["total_cameras"] = self.get_total_cameras()
                
                # Add license information
                data_dict["license_info"] = self.get_license_info()

                all_events = self._get_all_camera_events()
                data_dict["camera_events"] = all_events
                
                for added_cam in list(self.parent_app.added_cameras):
                    data_dict["added_camera"] = added_cam
                    self.parent_app.added_cameras.remove(added_cam)
                for removed_cam in list(self.parent_app.removed_cameras):
                    data_dict["remove_camera"] = removed_cam
                    self.parent_app.removed_cameras.remove(removed_cam)
                
                try:
                    pickled = pickle.dumps(data_dict)
                    encrypted_data, iv = encrypt_data(pickled)
                    logging.info("ClientHandlerThread: Payload encrypted successfully.")
                    self.client_socket.sendall(struct.pack('!I', len(iv)))
                    self.client_socket.sendall(iv)
                    self.client_socket.sendall(struct.pack('!I', len(encrypted_data)))
                    self.client_socket.sendall(encrypted_data)
                    logging.info(f"ClientHandlerThread: Sent encrypted payload to client. Size: {len(encrypted_data)} bytes")
                except (BrokenPipeError, ConnectionResetError, OSError) as e:
                    try:
                        client_ip = self.client_socket.getpeername()[0]
                        logging.warning(f"ClientHandlerThread: Connection lost for user '{username}' at IP {client_ip}: {e}")
                    except Exception:
                        client_ip = "Unknown"
                    logging.warning(f"ClientHandlerThread: Client {client_ip} connection lost: {e}")
                    self.client_disconnected.emit(client_ip)
                    break
                time.sleep(0.05)
        except Exception as e:
            logging.error(f"ClientHandlerThread: Unhandled exception: {e}")
        finally:
            try:
                if self.client_socket:
                    self.client_socket.close()
            except Exception:
                pass
            self.client_socket = None
            if hasattr(self, 'conn'):
                self.conn.close() 

    def get_total_cameras(self):
        try:
            cursor = self.conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM cameras")
            return cursor.fetchone()[0]
        except Exception as e:
            logging.error(f"Error fetching total cameras: {e}")
            return 0  # Default to 0 on error

    def get_license_info(self):
        try:
            license_data = verify_license("license.lic")  # Assuming license file path
            if not license_data:
                return {
                    "company_name": "Unknown",
                    "status": "inactive",
                    "expiry_date": "N/A",
                    "max_channels": "N/A"
                }
            
            company_name = license_data.get("company_name") or license_data.get("company") or "Unknown"
            expiry_date_str = license_data.get("expiry_date", "N/A")
            max_channels = license_data.get("max_channels", "N/A")
            expiry_date = datetime.strptime(expiry_date_str, "%Y-%m-%d") if expiry_date_str != "N/A" else None
            status = "active" if expiry_date and expiry_date >= datetime.now() else "inactive"
            
            return {
                "company_name": company_name,
                "status": status,
                "expiry_date": expiry_date_str,
                "max_channels": max_channels
            }
        except Exception as e:
            logging.error(f"Error fetching license info: {e}")
            return {
                "company_name": "Unknown",
                "status": "inactive",
                "expiry_date": "N/A",
                "max_channels": "N/A"
            }
        
    def _get_all_camera_events(self):
        """Fetch all camera events as a list of dictionaries for easy serialization."""
        try:
            cursor = self.conn.cursor()
            cursor.execute("SELECT id, camera_id, event_type, count, timestamp FROM camera_events")
            columns = [column[0] for column in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except Exception as e:
            logging.error(f"Error fetching all camera events in client handler: {e}")
            return []
 

    def authenticate_user(self, conn, username, password):
        try:
            cursor = conn.cursor()
            # Fetch user details including rate limiting info
            cursor.execute("""
                SELECT password_hash, hash_scheme, is_admin, failed_attempts, last_failed_attempt
                FROM users WHERE username = ?
            """, (username,))
            row = cursor.fetchone()
            if not row:
                logging.warning(f"[REMOTE LOGIN] Failed attempt for non-existent user '{username}'")
                return False, 0
            stored_hash, hash_scheme, is_admin, failed_attempts, last_failed = row
            # Check for lockout
            lockout_duration = timedelta(minutes=10)
            if failed_attempts >= 5 and last_failed and (datetime.now() - datetime.fromisoformat(last_failed)) < lockout_duration:
                logging.warning(f"[REMOTE LOGIN] Account '{username}' is locked due to too many failed attempts")
                return False, 0
            # Verify password based on scheme
            if hash_scheme == 'argon2':
                verified = check_password(password, stored_hash)
            else:  # Legacy 'sha256'
                verified = legacy_check_password(password, stored_hash)
            if verified:
                # Reset failed attempts
                cursor.execute("""
                    UPDATE users SET failed_attempts = 0, last_failed_attempt = NULL WHERE username = ?
                """, (username,))
                conn.commit()
                # Migrate to Argon2 if legacy
                if hash_scheme != 'argon2':
                    new_hash = hash_password(password)
                    cursor.execute("""
                        UPDATE users SET password_hash = ?, hash_scheme = 'argon2' WHERE username = ?
                    """, (new_hash, username))
                    conn.commit()
                    logging.info(f"[REMOTE LOGIN] Migrated '{username}' from SHA-256 to Argon2")
                logging.info(f"[REMOTE LOGIN] User '{username}' login success. Admin: {is_admin}")
                return True, is_admin
            else:
                # Increment failed attempts
                new_attempts = failed_attempts + 1
                now = datetime.now().isoformat()
                cursor.execute("""
                    UPDATE users SET failed_attempts = ?, last_failed_attempt = ? WHERE username = ?
                """, (new_attempts, now, username))
                conn.commit()
                logging.warning(f"[REMOTE LOGIN] Failed attempt for '{username}' (attempt {new_attempts})")
                return False, 0
        except Exception as e:
            logging.error(f"[REMOTE AUTH] Failed to validate user '{username}': {e}")
            return False, 0
    
    def receive_data(self):
        length_data = self.recvall(4)
        if not length_data:
            return {}
        data_len = struct.unpack('!I', length_data)[0]
        data = self.recvall(data_len)
        return pickle.loads(data)
    
    def send_data(self, data_dict):
        data_bytes = pickle.dumps(data_dict)
        self.client_socket.sendall(struct.pack('!I', len(data_bytes)))
        self.client_socket.sendall(data_bytes)
    
    def recvall(self, size):
        buf = b''
        while len(buf) < size:
            chunk = self.client_socket.recv(size - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf
    
    def stop(self):
        self.running = False
        self.quit()
        self.wait()
