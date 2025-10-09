import os, sys, socket, pickle, struct, cv2, numpy as np, logging, time
import traceback
import faulthandler
from datetime import datetime
from functools import partial
from PyQt5.QtCore import *
from PyQt5.QtGui import *
from PyQt5.QtWidgets import *
from PyQt5.QtCore import QMetaObject, Qt
from crypto_utils import decrypt_data 
from dashboard_page import DashboardPage
import configparser
from collections import deque
import logging.handlers
from logging.handlers import TimedRotatingFileHandler

def global_exception_handler(exctype, value, tb):
    # Ignore KeyboardInterrupt (Ctrl+C) - exit cleanly
    if exctype is KeyboardInterrupt:
        sys.exit(0)
    
    log_path = "client_error.log"  # Log file in current working directory
    with open(log_path, "a") as f:
        f.write(f"\n{'='*50}\n")
        f.write(f"Unhandled Exception at {datetime.now()}:\n")
        traceback.print_exception(exctype, value, tb, file=f)
    print("Unhandled Exception caught. See client_error.log for details.")
    # Optionally pass to default handler as well:
    sys.__excepthook__(exctype, value, tb)

sys.excepthook = global_exception_handler

log_path = os.path.join(os.getcwd(), "client_fault.log")
with open(log_path, "w") as f:
    faulthandler.enable(file=f)


def get_stream_log_path():
    log_base_dir = os.path.join(os.getcwd(), 'StreamLogs')
    os.makedirs(log_base_dir, exist_ok=True)
    existing_folders = sorted(
        [folder for folder in os.listdir(log_base_dir) if folder[:4].isdigit()],  
        reverse=True 
    )
    today_date = datetime.now().strftime('%Y-%m-%d')  
    log_dir = os.path.join(log_base_dir, today_date)  
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, "StreamLogs.log")

def setup_daily_rotating_logger():
    log_base_dir = os.path.join(os.getcwd(), 'StreamLogs')
    os.makedirs(log_base_dir, exist_ok=True)

    logger = logging.getLogger()
    logger.setLevel(logging.INFO)

    # Clear existing handlers
    if logger.hasHandlers():
        logger.handlers.clear()

    handler = TimedRotatingFileHandler(
        filename=os.path.join(log_base_dir, "StreamLogs.log"),
        when="midnight",
        interval=1,
        backupCount=7,  # Keep 7 days of logs
        encoding="utf-8",
        utc=False
    )

    handler.suffix = "%Y-%m-%d"  # Creates file like StreamLogs.log.2025-05-06
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)

setup_daily_rotating_logger()


def is_valid_port(port):
    try:
        port = int(port)
        return 1024 <= port <= 65535
    except ValueError:
        return False

# ------------------------ Thread to retrieve the logs dictionary (just filenames) ------------------------ #
class LogsReceiverThread(QThread):
    logs_received = pyqtSignal(dict)

    def __init__(self, host, port):
        super().__init__()
        self.host = host
        self.port = port
        self.sock = None
        self.running = True

    def run(self):
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.connect((self.host, self.port))

            request_data = pickle.dumps({"request_logs": True})
            length = struct.pack('!I', len(request_data))
            self.sock.sendall(length + request_data)

            length_bytes = self.recvall(4)
            if not length_bytes:
                return
            length_val = struct.unpack('!I', length_bytes)[0]

            data = self.recvall(length_val)
            if data:
                logs_dict = pickle.loads(data)
                self.logs_received.emit(logs_dict)

        except Exception as e:
            print(f"[LogsReceiverThread] Error receiving logs: {e}")
        finally:
            if self.sock:
                self.sock.close()
            self.sock = None

    def recvall(self, size):
        buf = b""
        while len(buf) < size:
            try:
                chunk = self.sock.recv(size - len(buf))
            except (socket.timeout, ConnectionResetError, ConnectionAbortedError, OSError):
                return None
            except Exception:
                return None

            if not chunk:
                return None
            buf += chunk
        return buf

    def stop(self):
        self.running = False
        self.quit()
        self.wait()
        if self.sock:
            self.sock.close()

# ------------------------ Thread that fetches many images, one by one, with progress updates ------------------------ #
class ImageBatchFetchThread(QThread):
    image_fetched = pyqtSignal(str, bytes, int, int)  # (image_path, image_bytes, current_index, total_count)

    def __init__(self, host, port, images_list):
        super().__init__()
        self.host = host
        self.port = port
        self.images_list = images_list  # each element: (image_path, QTreeWidgetItem)
        self.running = True

    def run(self):
        total = len(self.images_list)
        for idx, (image_path, tree_item) in enumerate(self.images_list):
            if not self.running:
                break
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.connect((self.host, self.port))

                request_data = pickle.dumps({"request_image": image_path})
                length = struct.pack('!I', len(request_data))
                sock.sendall(length + request_data)

                header = self.recvall(sock, 4)
                if not header:
                    sock.close()
                    continue
                img_size = struct.unpack('!I', header)[0]

                image_data = self.recvall(sock, img_size)
                sock.close()

                if image_data:
                    self.image_fetched.emit(image_path, image_data, idx + 1, total)
            except Exception as e:
                print(f"[ImageBatchFetchThread] Error fetching {image_path}: {e}")

    def recvall(self, sock, size):
        buf = b""
        while len(buf) < size:
            try:
                chunk = sock.recv(size - len(buf))
            except (socket.timeout, ConnectionResetError, ConnectionAbortedError, OSError):
                return None
            except Exception:
                return None

            if not chunk:
                return None
            buf += chunk
        return buf

    def stop(self):
        self.running = False
        self.quit()
        self.wait()

# ------------------------ Thread that receives camera occupancy data ------------------------ #
class ClientReceiverThread(QThread):
    new_data = pyqtSignal(dict)
    server_stopped = pyqtSignal()
    connection_failed = pyqtSignal()
    connected = pyqtSignal()
    login_failed = pyqtSignal() 
    login_success = pyqtSignal() 

    def __init__(self, host, port, username=None, password=None):
        super().__init__()
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.running = True
        self.sock = None
        self.is_admin = False

    def run(self):
        connected_once = False
        already_stopped = False  # prevent multiple "server_stopped" emits

        while self.running:
            try:
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sock.settimeout(15)

                try:
                    self.sock.connect((self.host, self.port))
                    connected_once = True
                    # self.connected.emit()
                    logging.info(f"[ClientReceiverThread] Connected to {self.host}:{self.port}")
                    
                    # User Authentication Only 
                    if self.username and self.password:
                        try:
                            login_payload = {
                                "username": self.username,
                                "password": self.password
                            }

                            # Send serialized credentials
                            data = pickle.dumps(login_payload)
                            self.sock.sendall(struct.pack('!I', len(data)))
                            self.sock.sendall(data)

                            # Receive server response: LOGIN_SUCCESS or LOGIN_FAILED
                            resp_len_bytes = self.recvall(4)
                            if not resp_len_bytes:
                                logging.error("Did not receive login response length")
                                self.connection_failed.emit()
                                return

                            resp_len = struct.unpack('!I', resp_len_bytes)[0]
                            resp_data = self.recvall(resp_len)
                            if resp_data is None:
                                logging.error("Failed to receive login response.")
                                self.connection_failed.emit()
                                return
                            
                            response = pickle.loads(resp_data)
                            auth_status = response.get("status")
                            self.is_admin = bool(response.get("is_admin", False))  # <--- GET ADMIN FLAG

                            if auth_status != "LOGIN_SUCCESS":
                                logging.warning(f"Login failed, server responded with: {auth_status}")
                                self.login_failed.emit()        
                                return
                            
                            # Login succeeded
                            self.login_success.emit()             # <-- NEW
                            self.connected.emit()                 # <-- CHANGED (moved here from after connect)
                            
                            # Login succeeded
                            logging.info("Login successful. Proceeding to receive encrypted data.")
                            
                            # Security: Clear password from memory after sending
                            self.password = None
                            
                            
                        except Exception as e:
                            logging.error(f"[Authentication Error] {e}")
                            self.connection_failed.emit()
                            return

                except socket.timeout:
                    if not connected_once:
                        self.connection_failed.emit()
                        logging.error("[ClientReceiverThread] Initial connection timeout.")
                    elif not already_stopped:
                        self.server_stopped.emit()
                        already_stopped = True
                    break

                except (ConnectionRefusedError, socket.gaierror) as e:
                    logging.error(f"[ClientReceiverThread] Connection error: {e}")
                    if not connected_once:
                        self.connection_failed.emit()
                    elif not already_stopped:
                        self.server_stopped.emit()
                        already_stopped = True
                    break

                except Exception as e:
                    logging.error(f"[ClientReceiverThread] Unexpected error on connect: {e}")
                    if not connected_once:
                        self.connection_failed.emit()
                    elif not already_stopped:
                        self.server_stopped.emit()
                        already_stopped = True
                    break

                # Connected successfully, begin encrypted data loop
                while self.running:
                    try:
                        # logging.debug("[ClientReceiverThread] Waiting to receive IV length...")
                        
                        # Read IV length
                        iv_len_bytes = self.recvall(4)
                        if not iv_len_bytes or len(iv_len_bytes) != 4:
                            logging.warning("[ClientReceiverThread] Failed to receive IV length.")
                            if not already_stopped:
                                self.server_stopped.emit()
                                already_stopped = True
                            break
                        
                        # logging.debug(f"[ClientReceiverThread] Raw IV length bytes: {iv_len_bytes}")
                        
                        iv_len = struct.unpack('!I', iv_len_bytes)[0]
                        # Validation:
                        if iv_len != 16:
                            logging.error(f"Invalid IV size received: {iv_len}. Expected 16 bytes.")
                            self.server_stopped.emit()
                            return
                        # logging.info(f"[ClientReceiverThread] IV length received: {iv_len}")

                        # Read IV
                        iv = self.recvall(iv_len)
                        # logging.debug(f"[ClientReceiverThread] IV bytes: {iv[:32].hex()}")
                        if iv is None or len(iv) != iv_len:
                            logging.warning(f"[ClientReceiverThread] Incomplete IV received.")
                            if not already_stopped:
                                self.server_stopped.emit()
                                already_stopped = True
                            break
                        # logging.debug(f"[ClientReceiverThread] IV received: {iv.hex()}")

                        # Read encrypted data length
                        data_len_bytes = self.recvall(4)
                        if not data_len_bytes or len(data_len_bytes) != 4:
                            logging.warning("[ClientReceiverThread] Failed to receive encrypted data length.")
                            if not already_stopped:
                                self.server_stopped.emit()
                                already_stopped = True
                            break
                        data_len = struct.unpack('!I', data_len_bytes)[0]
                        # logging.info(f"[ClientReceiverThread] Encrypted data length received: {data_len}")

                        # Read encrypted data
                        encrypted_data = self.recvall(data_len)
                        if encrypted_data is None or len(encrypted_data) != data_len:
                            logging.warning(f"[ClientReceiverThread] Incomplete encrypted data received.")
                            if not already_stopped:
                                self.server_stopped.emit()
                                already_stopped = True
                            break
                        
                        # logging.info(f"[ClientReceiverThread] Encrypted payload received. Size: {len(encrypted_data)} bytes")

                        # Decrypt and unpickle
                        try:
                            decrypted = decrypt_data(encrypted_data, iv)
                            # logging.info("[ClientReceiverThread] Payload decrypted successfully.")
                            data_dict = pickle.loads(decrypted)
                            # logging.info("[ClientReceiverThread] Pickle deserialized successfully.")
                            # logging.debug(f"[ClientReceiverThread] Data keys: {list(data_dict.keys())}")
                            # ----- ADD THIS LOGGING LINE HERE -----
                            # logging.info(f"[ClientReceiverThread] Received data from server: {data_dict}")
                            # logging.info(f"[ClientReceiverThread] Contains cameras_event? {'cameras_event' in data_dict}")
                            # if 'cameras_event' in data_dict:
                            #     logging.info(f"[ClientReceiverThread] cameras_event data: {data_dict['cameras_event']}")
                            # --------------------------------------
                        except Exception as e:
                            logging.exception("[ClientReceiverThread] Failed to decrypt or unpickle data.")
                            continue

                        self.new_data.emit(data_dict)

                    except socket.timeout:
                        # logging.debug("[ClientReceiverThread] Socket read timeout.")
                        continue

                    except (ConnectionResetError, ConnectionAbortedError, OSError) as e:
                        logging.warning(f"[ClientReceiverThread] Connection dropped: {e}")
                        if not already_stopped:
                            self.server_stopped.emit()
                            already_stopped = True
                        break

                    except Exception as e:
                        logging.error(f"[ClientReceiverThread] Unexpected error: {e}")
                        if not already_stopped:
                            self.server_stopped.emit()
                            already_stopped = True
                        break

            finally:
                if self.sock:
                    self.sock.close()
                    logging.info("[ClientReceiverThread] Socket closed.")
                self.sock = None
            break

    def recvall(self, size):
        buf = b''
        try:
            while len(buf) < size:
                chunk = self.sock.recv(size - len(buf))
                if not chunk:
                    return None  # Disconnected
                buf += chunk
        except socket.timeout:
            return b''  # Timeout, not a disconnect
        except (ConnectionResetError, ConnectionAbortedError, OSError):
            return None
        except Exception:
            return None
        return buf

    def stop(self):
        self.running = False
        if self.sock:
            self.sock.close()
        self.quit()
        self.wait()

# ------------------------ A label to display camera feed ------------------------ #
class CameraStreamLabel(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setText("Connecting...")
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("""
            QLabel {
                background-color: #131212;  
                color: #FFFBFA;                     
                font-weight: 600;  
                font-size: 15px;                  
                padding-right: 8px;
                border-radius: 8px;
                border: 2px solid #FFFBFA;    
            }
        """)
        self.setScaledContents(True)

# ------------------------ Main Client Application ------------------------ #
class ClientApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CognisightLabs - Client")
        self.setMinimumSize(1550, 750)
        self.setStyleSheet("background-color: #131212;")
        self.setWindowIcon(QIcon("icons/win_icon.png"))

        # We'll store last server IP/ports in QSettings for persistence
        self.settings = QSettings("CognisightLabs", "PeopleCountClient")
        self.server_host = self.settings.value("server_host", "")
        self.camera_server_port = self.settings.value("camera_server_port", "")
        self.logs_server_port = self.settings.value("logs_server_port", "")
        # Load config from file at startup
        self.load_config()

        # Convert ports if numeric
        try:
            if self.camera_server_port:
                self.camera_server_port = int(self.camera_server_port)
        except:
            self.camera_server_port = None
        try:
            if self.logs_server_port:
                self.logs_server_port = int(self.logs_server_port)
        except:
            self.logs_server_port = None
            
        self.current_username = ""
        self.current_usertype = "User"
        
        # Initialize threads as None
        self.receiver_thread = None
        self.logs_thread = None
        self.image_batch_thread = None
        
        self._auth_failed_recently = False
        self.total_cameras = 0
        self.license_info = {
            "company_name": "Unknown",
            "status": "inactive",
            "expiry_date": "N/A",
            "max_channels": "N/A"
        } 
        self.dashboard = None
        

        # For cameras from the server
        self.active_cameras = {}
        # For logs images
        self.id_to_image_data = {}

        # Track if connected to server
        self.is_server_connected = False

        self.stream_labels = {}          # cam_id -> QLabel (created once)
        self.stream_inout_labels = {}    # cam_id -> (in_label, out_label)
        self.last_update_time = {}       # cam_id -> timestamp of last update
        
        
        # ---- RECORDING SUPPORT ----
        self.video_writers = {}            # cam_id -> cv2.VideoWriter
        self.static_backgrounds = {}       # cam_id -> gray background frame for event detection
        self.is_recording_active = {}      # cam_id -> bool
        self.camera_recording_modes = {}   # cam_id -> "event" or "continuous"
        self.previous_occupancies = {}
        self.recording_active_by_user = {}
        
        # event recording buffers
        self.pre_event_seconds = 5
        self.post_event_seconds = 5
        self.frame_rate = 15  # change if your handle_new_data effectively throttles differently
        self.frame_buffers = {}     # cam_id -> deque() of last few seconds of frames
        self.event_stop_times = {} # cam_id -> timestamp when event stopped
        
        self._fps_timestamps = {}
        self._fps_counts = {}
        self._calculated_fps = {}
        
        
        
        # Build UI
        self.initialize_ui()

        # Attempt auto-connect if config is valid
        if self.server_host and self.camera_server_port and self.logs_server_port:
            self.connect_to_server_auto()
        else:
            # If invalid, force user to fill info
            self.show_connect_dialog()
    
    def load_config(self):
        # Just a placeholder for config load logic
        pass
    
    def initialize_ui(self):
        main_widget = QWidget()
        self.main_layout = QVBoxLayout()
        self.main_layout.setContentsMargins(0,0,0,0)
        main_widget.setLayout(self.main_layout)
        self.setCentralWidget(main_widget)
        
        self.usertype_label = QLabel(f"User", self)
        self.usertype_label.setStyleSheet("color: #131212; font-weight: bold; font-size: 25px;")
        self.username_label = QLabel("", self)  # Will be set after login
        self.username_label.setStyleSheet("color: #131212; font-weight: bold; font-size: 22px;")

        self.time_label = QLabel("00:00:00")
        self.time_label.setStyleSheet("color: #131212; font-size: 24px; font-weight: bold;")

        # Connect button
        self.connect_button = self.create_button("icons/server.png", "icons/server_press.png")
        self.connect_button.setFixedSize(25,25)
        self.connect_button.setToolTip("Connect to Server")
        self.connect_button.clicked.connect(self.show_connect_dialog)

        # A small label to indicate red/green server status
        self.server_status_label = QLabel()
        self.server_status_label.setFixedSize(15, 15)
        self.server_status_label.setStyleSheet("background-color: red; border-radius: 7px;")
        
        # Dashboard button
        self.dashboard_button = self.create_button("icons/dashboard.png", "icons/dashboard_press.png")
        self.dashboard_button.setFixedSize(25, 25)
        self.dashboard_button.setToolTip("Open Dashboard")
        self.dashboard_button.clicked.connect(self.open_dashboard)

        # Camera button
        self.camera_button = self.create_button("icons/camera.png", "icons/camera_press.png")
        self.camera_button.setFixedSize(32, 32)
        self.camera_button.setToolTip("Camera List")
        # We'll check if connected, otherwise warn
        self.camera_button.clicked.connect(self.on_camera_button_clicked)

        # Logs button
        self.logs_button = self.create_button("icons/snaps.png", "icons/snaps_press.png")
        self.logs_button.setFixedSize(30, 30)
        self.logs_button.setToolTip("View Logs")
        # We'll check if connected, and if any camera is live
        self.logs_button.clicked.connect(self.on_logs_button_clicked)

        # Event log button (no server check needed - user can open anytime)
        self.event_button = self.create_button("icons/logs.png", "icons/logs_press.png")
        self.event_button.setFixedSize(25, 25)
        self.event_button.setToolTip("View Event Log")
        # Called directly (no server check)
        self.event_button.clicked.connect(self.open_event_log_dialog)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_time)
        self.timer.start(1000)

        # Top bar layout
        top_widget = QWidget(self)
        top_widget.setStyleSheet("background-color: #FFFBFA;")
        top_widget.setFixedHeight(60)
        top_layout = QHBoxLayout()
        top_widget.setLayout(top_layout)
        top_layout.setSpacing(50)

        company_logo = QLabel(self)
        pixmap = QPixmap("icons/logoji.png")
        company_logo.setPixmap(pixmap)
        company_logo.setFixedSize(220, 35)
        company_logo.setScaledContents(True)
        top_layout.addWidget(company_logo)

        top_layout.addStretch()

        self.occupancy_label = QLabel("Occupancy: 0", self)
        self.occupancy_label.setStyleSheet("color: #131212; font-weight: bold; font-size: 30px;")
        top_layout.addWidget(self.occupancy_label)
        top_layout.addStretch()
        
        user_group = QWidget()
        user_layout = QHBoxLayout(user_group)
        user_layout.setContentsMargins(0, 0, 0, 0)  
        user_layout.setSpacing(5)  
        
        user_layout.addWidget(self.usertype_label)
        user_layout.addWidget(self.username_label)
        
        top_layout.addWidget(user_group)

        top_layout.addWidget(self.time_label)
        top_layout.addWidget(self.connect_button)
        top_layout.addWidget(self.server_status_label)
        top_layout.addWidget(self.dashboard_button)
        top_layout.addWidget(self.camera_button)
        top_layout.addWidget(self.logs_button)
        top_layout.addWidget(self.event_button)

        self.main_layout.addWidget(top_widget, 0, alignment=Qt.AlignTop)

        # -------------------- Create a Stacked Widget for center area --------------------
        self.center_stack = QStackedWidget()
        self.main_layout.addWidget(self.center_stack, stretch=1)

        # 1) The "Welcome" label (centered)
        self.label_container = QWidget()
        label_container_layout = QVBoxLayout(self.label_container)
        label_container_layout.setContentsMargins(0, 0, 0, 0)
        label_container_layout.setSpacing(0)

        self.welcome_label = QLabel("Welcome to Client Application.")
        self.welcome_label.setAlignment(Qt.AlignCenter)
        self.welcome_label.setStyleSheet(
            "color: #FFFBFA; font-weight: bold; font-size: 30px;"
            "background: transparent;"
        )
        # Center the welcome label in the label_container
        label_container_layout.addStretch()
        label_container_layout.addWidget(self.welcome_label, alignment=Qt.AlignCenter)
        label_container_layout.addStretch()

        # 2) The grid widget for cameras
        self.grid_widget = QWidget()
        self.grid_layout = QGridLayout()
        self.grid_layout.setContentsMargins(0,0,0,0)
        self.grid_widget.setLayout(self.grid_layout)

        # Add both to the QStackedWidget
        self.label_index = self.center_stack.addWidget(self.label_container)
        self.grid_index = self.center_stack.addWidget(self.grid_widget)

        # Initially, show the welcome label (index 0)
        self.center_stack.setCurrentIndex(self.label_index)

    
    def create_button(self, icon_normal, icon_pressed):
        button = QPushButton("")
        button.setStyleSheet(f"""
            QPushButton {{
                border: none;
                border-image: url('{icon_normal}') 0 0 0 0 stretch stretch;
            }}
            QPushButton:hover {{
                border-image: url('{icon_pressed}') 0 0 0 0 stretch stretch;
            }}
            QPushButton:pressed {{
                border-image: url('{icon_pressed}') 0 0 0 0 stretch stretch;
                border-bottom: 2px solid #F45723;
            }}
        """)
        return button

    def update_time(self):
        self.time_label.setText(datetime.now().strftime("%H:%M:%S"))

    # ---- Reusable message box to show a 400x200 warning
    def show_warning_dialog(self, text):
        msg = QMessageBox(self)
        msg.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        msg.setFixedSize(400, 200)
        msg.setStyleSheet("""
            QMessageBox {
                background-color: #131212;
                border-radius: 8px;
                border: 2px solid #FFFBFA;
                color: #FFFBFA;
                font-size: 16px;
            }
            QLabel {
                color: #FFFBFA;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton {
                background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 150, 100, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            border-radius: 8px;
            border: 2px solid #FFFBFA;
            font-size: 14px;
            font-weight: bold;
            min-width: 80px;
            padding: 6px 12px;
            }
            QPushButton:hover {
                background: qlineargradient(
                x1:0, y1:0, x2:1, y2:0,
                stop:0 rgba(255, 170, 120, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            }
        """)
        msg.setIcon(QMessageBox.Warning)
        msg.setText(text)
        msg.setStandardButtons(QMessageBox.Ok)
        msg.exec_()

    def set_server_status_indicator(self, is_connected: bool):
        """Change the red/green dot near server button."""
        if is_connected:
            self.server_status_label.setStyleSheet("background-color: green; border-radius: 7px;")
        else:
            self.server_status_label.setStyleSheet("background-color: red; border-radius: 7px;")
    
    def safe_update_dashboard(self, data):
    # Function to be called via invokeMethod in GUI thread
        def update():
            try:
                if self.dashboard:
                    self.dashboard.update_dashboard(data)
            except Exception as e:
                print("Exception in dashboard update:", e)
                import traceback
                traceback.print_exc()
                
        QTimer.singleShot(0, update)       
            
    def open_dashboard(self):
        if not self.is_server_connected:
            self.show_warning_dialog("Please connect to server first.")
            return

        # If dashboard already exists and is visible, just raise and activate it
        if self.dashboard is not None and self.dashboard.isVisible():
            self.dashboard.raise_()
            self.dashboard.activateWindow()
        else:
            # Create new dashboard instance
            self.dashboard = DashboardPage(self)
            # Connect the data update signal once
            self.receiver_thread.new_data.connect(self.safe_update_dashboard)
            self.dashboard.filter_requested.connect(self.on_dashboard_filter)
            # Connect to dialog close event to disconnect signal and reset dashboard variable
            self.dashboard.finished.connect(self.on_dashboard_closed)
            self.dashboard.show()

    def on_dashboard_closed(self):
        if self.dashboard:
            try:
                self.dashboard.filter_requested.disconnect(self.on_dashboard_filter)
            except TypeError:
                pass
            try:
                self.receiver_thread.new_data.disconnect(self.safe_update_dashboard)
            except TypeError:
                pass
            self.dashboard = None

    def on_dashboard_filter(self, start_dt, end_dt):
        start_py = datetime(
            start_dt.date().year(),
            start_dt.date().month(),
            start_dt.date().day(),
            start_dt.time().hour(),
            start_dt.time().minute(),
            start_dt.time().second()
        )

        end_py = datetime(
            end_dt.date().year(),
            end_dt.date().month(),
            end_dt.date().day(),
            end_dt.time().hour(),
            end_dt.time().minute(),
            end_dt.time().second()
        )

        # Mark filter as active to avoid conflicting updates
        self._dashboard_filter_active = True

        # Update dashboard with filtered data
        if self.dashboard:
            self.dashboard.update_dashboard(filtered_cameras)

    def clear_dashboard_filter(self):
        """Call this method to clear the dashboard filter and resume live updates."""
        self._dashboard_filter_active = False
        if self.dashboard:
            self.dashboard.update_dashboard(self.active_cameras)

    # ----------------------------------------------------------------
    #             Overridden button-click handlers
    # ----------------------------------------------------------------
    def on_camera_button_clicked(self):
        """Show camera dialog if connected, else warn."""
        if not self.is_server_connected:
            self.show_warning_dialog("Please connect to server first.")
            return
        self.open_camera_selection_dialog()

    def on_logs_button_clicked(self):
        """
        If connected, check if there's at least one camera live.
        If none is live => warn. Otherwise, proceed to logs dialog.
        """
        if not self.is_server_connected:
            self.show_warning_dialog("Please connect to server first.")
            return

        # Check if at least one camera is live
        if not any(cam["is_live"] for cam in self.active_cameras.values()):
            self.show_warning_dialog("Please start at least one live camera first.")
            return

        self.open_logs_dialog()

    # ----------------------------------------------------------------
    #                     CONNECT DIALOG
    # ----------------------------------------------------------------
    def connect_to_server_auto(self):
        """Automatically connect to the server if valid config is loaded."""
        if not self.server_host or not self.camera_server_port or not self.logs_server_port:
            logging.error("Invalid config. Could not connect to server.")
            return

        if self.receiver_thread:
            self.receiver_thread.stop()

        from login_dialog import LoginDialog
        login_dialog = LoginDialog()
        if login_dialog.exec_() != QDialog.Accepted:
            logging.info("Login cancelled.")
            return

        username = login_dialog.validated_username
        password = login_dialog.validated_password
        
        self.current_username = username
        
        if hasattr(self, "username_label"):
            self.username_label.setText(f" : {username}")

        
        self.receiver_thread = ClientReceiverThread(
            self.server_host,
            self.camera_server_port,
            username=username,
            password=password
        )
        self.receiver_thread.connection_failed.connect(self.handle_connection_failed)
        self.receiver_thread.server_stopped.connect(self.handle_server_stopped)
        self.receiver_thread.new_data.connect(self.handle_new_data)
        self.receiver_thread.connected.connect(self.handle_server_connected)
        self.receiver_thread.login_success.connect(self.handle_login_success)
        self.receiver_thread.login_failed.connect(self.handle_login_failed)
        self.receiver_thread.start()

        self.connect_button.setToolTip("Trying to connect to Server...")
        self.set_server_status_indicator(False)
        
        
    def handle_login_success(self):
        self._auth_failed_recently = False
        self.set_server_status_indicator(True)
        self.showMaximized()  
        
    def handle_login_failed(self):
        logging.warning("Server rejected login – invalid credentials.")
        self._auth_failed_recently = True
        self.is_server_connected = False
        self.set_server_status_indicator(False)

        msg = QMessageBox(self)
        msg.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        msg.setFixedSize(400, 200)
        msg.setIcon(QMessageBox.Critical)
        msg.setStyleSheet("""
            QMessageBox {
            background-color: #131212;
            border-radius: 8px;
            border: 2px solid #FFFBFA;
            color: #FFFBFA;
            font-size: 16px;
        }
        QLabel {
            color: #FFFBFA;
            font-weight: bold;
            font-size: 14px;
        }
        QPushButton {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 150, 100, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            border-radius: 8px;
            border: 2px solid #FFFBFA;
            font-size: 14px;
            font-weight: bold;
            min-width: 80px;
            padding: 6px 12px;
        }
        QPushButton:hover {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:0,
                stop:0 rgba(255, 170, 120, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
        }
        QPushButton:pressed {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(200, 70, 30, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
        }
        """)
        msg.setText("Invalid username or password.")
        msg.setStandardButtons(QMessageBox.Ok)
        msg.exec_()

         # clean-up
        if self.receiver_thread:
            self.receiver_thread.stop()
        self.hide()                   # keep window invisible


    def handle_connection_failed(self):
        if self._auth_failed_recently:       # NEW guard
            self._auth_failed_recently = False
            return
        
        """Cannot connect to server (offline, invalid IP, etc.)."""
        logging.error("Connection to server failed.")
        self.is_server_connected = False
        self.set_server_status_indicator(False)

        msg = QMessageBox(self)
        msg.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        msg.setFixedSize(400, 200)
        msg.setIcon(QMessageBox.Critical)
        msg.setStyleSheet("""
            QMessageBox {
                background-color: #131212;
                border-radius: 8px;
                border: 2px solid #FFFBFA;
                color: #FFFBFA;
                font-size: 16px;
            }
            QLabel {
                background-color: transparent;
                color: #FFFBFA;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border-radius: 8px;
                border: 2px solid #FFFBFA;
                font-size: 14px;
                font-weight: bold;
                min-width: 80px;
                padding: 6px 12px;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)
        msg.setText("Connection to server failed.\nPlease ensure the server is running.")
        msg.setStandardButtons(QMessageBox.Ok)
        msg.exec_()

        self.remove_all_active_cameras()
        self.connect_button.setToolTip("Connection Failed. Click to retry.")

    def handle_server_connected(self):
        """Successfully connected to server."""
        self.is_server_connected = True
        self.set_server_status_indicator(True)

        msg = QMessageBox(self)
        msg.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        msg.setFixedSize(400, 200)
        msg.setIcon(QMessageBox.Information)
        msg.setStyleSheet("""
            QMessageBox {
                background-color: #131212;
                border-radius: 8px;
                border: 2px solid #FFFBFA;
                color: #fcfcff;
                font-size: 16px;
            }
            QLabel {
                color: #FFFBFA;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border-radius: 8px;
                border: 2px solid #FFFBFA;
                font-size: 14px;
                font-weight: bold;
                min-width: 80px;
                padding: 6px 12px;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)
        msg.setText(f"Connected to server at {self.server_host}:{self.camera_server_port}")
        msg.setStandardButtons(QMessageBox.Ok)
        # Center the popup over the parent window
        parent_geometry = self.geometry()
        msg_geometry = msg.frameGeometry()
        msg_geometry.moveCenter(parent_geometry.center())
        msg.move(msg_geometry.topLeft())
        msg.exec_()

        self.connect_button.setToolTip(f"Connected to {self.server_host}:{self.camera_server_port}")
        logging.info(f"Connected to server at {self.server_host}:{self.camera_server_port}, logs server {self.server_host}:{self.logs_server_port}")

    def handle_server_stopped(self):
        """Server disconnected or stopped."""
        logging.info("Server stopped by client or lost connection.")
        self.show_temporary_message("Server stopped.", 8000)
        self.remove_all_active_cameras()
        self.is_server_connected = False
        self.set_server_status_indicator(False)

    def show_connect_dialog(self):
        """Show a dialog to get server host/port from user."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Connect to Server")
        dialog.setWindowIcon(QIcon("icons/server_press.png"))
        dialog.setFixedSize(400, 320)
        dialog.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        dialog.setStyleSheet("""
            QDialog {
            background-color: #131212;
            color: #FFFBFA;
            border: 2px solid #FFFBFA;        
            border-radius: 8px;
        }
        QLabel#headingLabel {
            color: #FFFBFA;
            font-weight: bold;
            font-size: 24px;                   
            margin-top: 12px;
            margin-bottom: 20px;
            qproperty-alignment: 'AlignCenter';
        }
        QLabel {
            font-size: 18px;                  
            font-weight: 600;
            color: #FFFBFA;
            padding-right: 6px;
        }
        QLineEdit {
            border: 2px solid #F45723;
            border-radius: 8px;
            padding: 6px 8px;
            background: #FFFBFA;
            color: #131212;
            font-size: 18px;                  
        }
        QLineEdit:focus {
            border: 2px solid #FF9664;
            background: #FFF2EE;
            color: #131212;
        }
        QPushButton {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 150, 100, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            border: 2px solid #FFFBFA;
            border-radius: 8px;
            font-size: 18px;                   
            min-width: 100px;
            padding: 10px 0;
            font-weight: bold;
        }
        QPushButton:hover {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:0,
                stop:0 rgba(255, 170, 120, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
        }
        QPushButton:pressed {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(200, 70, 30, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
        }
    """)

        # Main vertical layout
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 16, 20, 14)

        # Heading label
        heading_label = QLabel("Enter Server Connection Info", dialog)
        heading_label.setObjectName("headingLabel")
        heading_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(heading_label)

        # Form layout for server details
        form_layout = QFormLayout()
        form_layout.setVerticalSpacing(16)
        form_layout.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.host_input = QLineEdit(dialog)
        self.host_input.setFixedHeight(38)
        if getattr(self, 'server_host', ''):
            self.host_input.setText(str(self.server_host))

        self.cam_port_input = QLineEdit(dialog)
        self.cam_port_input.setFixedHeight(38)
        if getattr(self, 'camera_server_port', ''):
            self.cam_port_input.setText(str(self.camera_server_port))

        self.logs_port_input = QLineEdit(dialog)
        self.logs_port_input.setFixedHeight(38)
        if getattr(self, 'logs_server_port', ''):
            self.logs_port_input.setText(str(self.logs_server_port))

        form_layout.addRow(QLabel("Server Host:", dialog), self.host_input)
        form_layout.addRow(QLabel("Broadcast Port:", dialog), self.cam_port_input)
        form_layout.addRow(QLabel("Logs Port:", dialog), self.logs_port_input)
        layout.addLayout(form_layout)

        # Button row
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        connect_btn = QPushButton("Connect", dialog)
        connect_btn.setFixedSize(110, 38)
        connect_btn.clicked.connect(lambda: self.connect_to_server(dialog))

        cancel_btn = QPushButton("Cancel", dialog)
        cancel_btn.setFixedSize(110, 38)
        cancel_btn.clicked.connect(dialog.reject)

        btn_layout.addWidget(connect_btn)
        btn_layout.addWidget(cancel_btn)
        btn_layout.addStretch()
        layout.addSpacing(8)
        layout.addLayout(btn_layout)

        dialog.exec_()

    def connect_to_server(self, dialog):
        """Handle the Connect button in the connect dialog."""
        host = self.host_input.text().strip()
        cam_port_str = self.cam_port_input.text().strip()
        logs_port_str = self.logs_port_input.text().strip()

        # If same credentials while already connected
        if (self.receiver_thread and self.receiver_thread.isRunning() and
            host == self.server_host and
            str(self.camera_server_port) == cam_port_str and
            str(self.logs_server_port) == logs_port_str):
            self.show_warning_dialog("You are already connected to this server.\nPlease change if it's different.")
            return

        if not host or not cam_port_str or not logs_port_str:
            self.show_warning_dialog("Please fill all fields.")
            return

        # Validate ports
        if not is_valid_port(cam_port_str):
            self.show_warning_dialog("Broadcast Port must be between 1024 and 65535.")
            return
        if not is_valid_port(logs_port_str):
            self.show_warning_dialog("Logs port must be between 1024 and 65535.")
            return

        if cam_port_str == logs_port_str:
            self.show_warning_dialog("Camera server port and logs server port cannot be the same.")
            return

        self.server_host = host
        self.camera_server_port = int(cam_port_str)
        self.logs_server_port = int(logs_port_str)

        # Update tooltip
        if self.server_host and self.camera_server_port and self.logs_server_port:
            self.connect_button.setToolTip("Connected to Server")
        else:
            self.connect_button.setToolTip("Failed to Connect")

        # Save to QSettings
        self.settings.setValue("server_host", self.server_host)
        self.settings.setValue("camera_server_port", self.camera_server_port)
        self.settings.setValue("logs_server_port", self.logs_server_port)

        dialog.accept()
        self.save_config()

        logging.info(f"Attempting connection to camera server {self.server_host}:{self.camera_server_port}, logs server {self.server_host}:{self.logs_server_port}")

        # Start camera data receiver thread
        if self.receiver_thread:
            self.receiver_thread.stop()

        self.receiver_thread = ClientReceiverThread(self.server_host, self.camera_server_port)
        self.receiver_thread.connection_failed.connect(self.handle_connection_failed)
        self.receiver_thread.server_stopped.connect(self.handle_server_stopped)
        self.receiver_thread.new_data.connect(self.handle_new_data)
        self.receiver_thread.connected.connect(self.handle_server_connected)
        self.receiver_thread.login_success.connect(self.handle_login_success)
        self.receiver_thread.login_failed.connect(self.handle_login_failed)
        self.receiver_thread.start()

        self.is_server_connected = False
        self.set_server_status_indicator(False)

        # Info message
        msg = QMessageBox(self)
        msg.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        msg.setFixedSize(400, 200)
        msg.setStyleSheet("""
            QMessageBox {
                background-color: #131212;
                border-radius: 8px;
                border: 2x solid #FFFBFA;
                color: #FFFBFA;
                font-size: 16px;
            }
            QLabel {
                background-color: transparent;
                color: #FFFBFA;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border-radius: 8px;
                border: 2px solid #FFFBFA;
                font-size: 14px;
                font-weight: bold;
                min-width: 80px;
                padding: 6px 12px;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)
        msg.setIcon(QMessageBox.Information)
        msg.setText(f"Camera server at {self.server_host}:{self.camera_server_port}\n"
                    f"Logs server at {self.server_host}:{self.logs_server_port}")
        msg.setStandardButtons(QMessageBox.Ok)
        msg.exec_()

    def load_config(self):
        """Loads server configuration from ClientConfig.ini."""
        config = configparser.ConfigParser()
        config_file = "ClientConfig.ini"

        if os.path.exists(config_file):
            config.read(config_file)
            self.server_host = config.get("ServerConfig", "server_host", fallback="")
            self.camera_server_port = config.getint("ServerConfig", "camera_server_port", fallback=0)
            self.logs_server_port = config.getint("ServerConfig", "logs_server_port", fallback=0)
        else:
            self.server_host = ""
            self.camera_server_port = None
            self.logs_server_port = None

    def save_config(self):
        """Saves the current server configuration to ClientConfig.ini."""
        config = configparser.ConfigParser()
        config["ServerConfig"] = {
            "server_host": self.server_host,
            "camera_server_port": self.camera_server_port,
            "logs_server_port": self.logs_server_port
        }
        with open("ClientConfig.ini", "w") as config_file:
            config.write(config_file)

    def remove_all_active_cameras(self):
        """Remove all active cameras from the grid."""
        self.active_cameras.clear()
        self.updateGridLayout()

    # ----------------------------------------------------------------
    #                    LOGS (SHOW FILTERED IMAGES)
    # ----------------------------------------------------------------
    def open_logs_dialog(self):
        """Ask the server for logs dictionary, display them for live cameras."""
        if self.logs_thread is None:
            self.logs_thread = LogsReceiverThread(self.server_host, self.logs_server_port)

        if self.logs_thread.isRunning():
            self.logs_thread.stop()

        self.logs_thread.logs_received.connect(self.on_logs_received)
        self.logs_thread.start()
        self.statusBar().showMessage("Requesting logs dictionary...")

    def on_logs_received(self, logs_data):
        self.statusBar().clearMessage()
        if not logs_data:
            self.show_warning_dialog("No logs found on server.")
            return

        # Only show logs for cameras that are actually live
        live_ip_folders = {
            cam_info["log_ip_folder"]
            for _, cam_info in self.active_cameras.items()
            if cam_info["is_live"] and "log_ip_folder" in cam_info
        }

        filtered_logs = {}
        for date_folder, ip_dict in logs_data.items():
            filtered_ip_dict = {
                ip_folder: image_list
                for ip_folder, image_list in ip_dict.items()
                if ip_folder in live_ip_folders
            }
            if filtered_ip_dict:
                filtered_logs[date_folder] = filtered_ip_dict

        if not filtered_logs:
            self.show_warning_dialog("No logs found for active cameras.")
            return

        self.show_logs_dialog(filtered_logs)

    def show_logs_dialog(self, logs_data):
        """Build the logs dialog with a QTreeWidget and progress bar."""
        self.logs_dialog = QDialog(self)
        self.logs_dialog.setWindowIcon(QIcon("icons/log_press.png"))
        self.logs_dialog.setStyleSheet("background-color: #131212; border-radius: 8px; color: #FFFBFA; border: 2px solid #FFFBFA;")
        self.logs_dialog.setFixedSize(1200, 700)
        self.logs_dialog.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)

        layout = QVBoxLayout(self.logs_dialog)

        heading_label = QLabel("Logs Viewer...", self.logs_dialog)
        heading_label.setStyleSheet("font-weight: bold; font-size: 18px; color: #FFFBFA; margin-bottom: 12px; qproperty-alignment: 'AlignCenter';")
        heading_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(heading_label)

        self.logs_tree = QTreeWidget(self.logs_dialog)
        self.logs_tree.setHeaderLabels(["Serial No.", "Movement", "Timestamp", "Image"])
        self.logs_tree.setStyleSheet("""
            QTreeWidget {
                background-color: #201B1B;  
                color: #FFFBFA;              
                font-size: 15px;
                font-weight: 600;
            }
            QTreeWidget::item {
                padding: 4px 8px;
            }
            QHeaderView::section {
                background-color: #F45723; 
                color: #FFFBFA;
                font-weight: bold;
                font-size: 18px;          
                padding: 6px;
                border: none;
            }
            QTreeWidget::item:selected {
                background-color: rgba(244, 87, 35, 180);
                color: #FFFBFA;
            }
            QTreeWidget::item:hover {
                background-color: #FF9664; 
            }
        """)
        self.logs_tree.header().setStretchLastSection(True)
        self.logs_tree.header().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.logs_tree)

        self.logs_tree.itemDoubleClicked.connect(self.on_logs_item_double_clicked)

        self.images_list = []
        self.id_to_image_data.clear()

        sorted_dates = sorted(logs_data.keys(), reverse=True)
        for date_folder in sorted_dates:
            date_item = QTreeWidgetItem([date_folder])
            self.logs_tree.addTopLevelItem(date_item)

            ip_logs = logs_data[date_folder]
            for ip_folder, image_paths in ip_logs.items():
                ip_item = QTreeWidgetItem([ip_folder])
                date_item.addChild(ip_item)

                in_list = []
                out_list = []
                # Separate "In"/"Out" images
                for image_path in image_paths:
                    movement = "In" if "positive" in image_path else "Out"
                    base_name = os.path.basename(image_path)
                    parts = base_name.split('_')
                    if len(parts) < 3:
                        timestamp_str = base_name
                    else:
                        timestamp_str = parts[-2] + "_" + parts[-1].split('.')[0]

                    if movement == "In":
                        in_list.append((timestamp_str, image_path))
                    else:
                        out_list.append((timestamp_str, image_path))

                # Sort descending
                in_list.sort(reverse=True)
                out_list.sort(reverse=True)

                # Add them to the tree
                for i, (ts, path_) in enumerate(in_list, start=1):
                    row_item = QTreeWidgetItem([str(i), "In", ts, ""])
                    ip_item.addChild(row_item)
                    self.images_list.append((path_, row_item))

                for i, (ts, path_) in enumerate(out_list, start=1):
                    row_item = QTreeWidgetItem([str(i), "Out", ts, ""])
                    ip_item.addChild(row_item)
                    self.images_list.append((path_, row_item))

        self.progress_bar = QProgressBar(self.logs_dialog)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                border: 2px solid #F45723;         
                border-radius: 8px;
                background-color: #FFFBFA;         
                color: #131342;                    
                font-weight: bold;
                font-size: 14px;
                text-align: center;
            }
            QProgressBar::chunk {
                background: qlineargradient(       
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                border-radius: 6px;
            }
        """)

        self.progress_bar.setRange(0, len(self.images_list))
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)

        btn_layout = QHBoxLayout()

        self.cancel_fetch_btn = QPushButton("Cancel Fetch", self.logs_dialog)
        self.cancel_fetch_btn.setFixedSize(150, 50)
        self.cancel_fetch_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 2px solid #FFFBFA;
                border-radius: 8px;
                font-size: 16px;
                min-width: 200px;
                padding: 8px 0;
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)
        self.cancel_fetch_btn.clicked.connect(self.cancel_image_fetch)
        btn_layout.addWidget(self.cancel_fetch_btn)

        close_btn = QPushButton("Close", self.logs_dialog)
        close_btn.setFixedSize(150, 50)
        close_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 2px solid #FFFBFA;
                border-radius: 8px;
                font-size: 16px;
                min-width: 200px;
                padding: 8px 0;
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)
        close_btn.clicked.connect(self.logs_dialog.close)
        btn_layout.addWidget(close_btn)

        layout.addLayout(btn_layout)

        self.image_batch_thread = ImageBatchFetchThread(self.server_host, self.logs_server_port, self.images_list)
        self.image_batch_thread.image_fetched.connect(self.on_image_fetched)
        self.image_batch_thread.start()

        self.logs_dialog.exec_()

    def on_image_fetched(self, image_path, image_data, index, total):
        """Update each fetched log image + progress bar."""
        self.progress_bar.setValue(index)

        found_item = None
        for (p, item) in self.images_list:
            if p == image_path:
                found_item = item
                break
        if found_item:
            label = QLabel()
            np_arr = np.frombuffer(image_data, dtype=np.uint8)
            frame = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
            if frame is not None:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                h, w, ch = rgb.shape
                qimg = QImage(rgb.data, w, h, ch*w, QImage.Format_RGB888)
                pix = QPixmap.fromImage(qimg).scaled(250, 150, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                label.setPixmap(pix)
            else:
                label.setText("Decode Error")

            self.logs_tree.setItemWidget(found_item, 3, label)
            self.id_to_image_data[id(found_item)] = image_data

        if index == total:
            self.statusBar().showMessage("All images fetched!")
            self.progress_bar.hide()

    def cancel_image_fetch(self):
        if self.image_batch_thread:
            self.image_batch_thread.stop()
        self.progress_bar.setValue(self.progress_bar.maximum())
        self.progress_bar.hide()
        self.statusBar().showMessage("Image fetch canceled.")

    def on_logs_item_double_clicked(self, item, column):
        if column != 3:
            return
        item_id = id(item)
        if item_id not in self.id_to_image_data:
            return
        image_data = self.id_to_image_data[item_id]
        self.show_zoomable_image(image_data)

    def show_zoomable_image(self, image_data):
        """Open a zoomable QDialog with the given image."""
        np_arr = np.frombuffer(image_data, dtype=np.uint8)
        frame = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
        if frame is None:
            self.show_warning_dialog("Could not decode image for zoom.")
            return

        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch*w, QImage.Format_RGB888)
        pix = QPixmap.fromImage(qimg)

        zoom_dialog = QDialog(self)
        zoom_dialog.setWindowTitle("Zoomable Image Viewer")
        zoom_dialog.setStyleSheet("background-color: #131212; color: #FFFBFA; border: 2px solid #FFFBFA;")
        zoom_dialog.setFixedSize(1200, 800)

        layout = QVBoxLayout(zoom_dialog)

        graphics_view = QGraphicsView(zoom_dialog)
        graphics_view.setStyleSheet("background-color: #131212;")
        scene = QGraphicsScene()
        pix_item = scene.addPixmap(pix)
        pix_item.setTransformationMode(Qt.SmoothTransformation)
        graphics_view.setScene(scene)
        graphics_view.setDragMode(QGraphicsView.ScrollHandDrag)
        graphics_view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)

        def zoom(event):
            factor = 1.25 if event.angleDelta().y() > 0 else 0.8
            graphics_view.scale(factor, factor)

        graphics_view.wheelEvent = zoom
        layout.addWidget(graphics_view)

        close_btn = QPushButton("Close", zoom_dialog)
        close_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 2px solid #FFFBFA;
                border-radius: 8px;
                font-size: 15px;
                min-width: 96px;
                padding: 8px 0;
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)
        close_btn.clicked.connect(zoom_dialog.close)
        layout.addWidget(close_btn, alignment=Qt.AlignCenter)

        zoom_dialog.exec_()

    def open_event_log_dialog(self):
        """Always allow user to view local event log, even if not connected."""
        log_path = self.get_latest_log_file()
        if not log_path or not os.path.exists(log_path):
            self.show_warning_dialog("Stream log file not found.")
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("Stream Event Log")
        dlg.setStyleSheet("background-color: #131212; color: #FFFBFA; border-radius: 8px; border: 2px solid #FFFBFA;")
        dlg.setMinimumSize(900, 600)
        dlg.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)

        layout = QVBoxLayout(dlg)

        heading = QLabel("Stream Event Log Viewer", dlg)
        heading.setStyleSheet("font-size: 18px; font-weight: bold; color: #FFFBFA;")
        heading.setAlignment(Qt.AlignCenter)
        layout.addWidget(heading)

        text_area = QTextEdit(dlg)
        text_area.setReadOnly(True)
        text_area.setStyleSheet("background-color: #131212; color: #FFFBFA; font-family: Consolas; font-size: 14px;")

        with open(log_path, 'r', encoding='utf-8') as f:
            text_area.setText(f.read())

        layout.addWidget(text_area)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        refresh_btn = QPushButton("Refresh", dlg)
        refresh_btn.setFixedSize(100, 30)
        refresh_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 2px solid #FFFBFA;
                border-radius: 8px;
                font-size: 15px;
                padding: 8px 0;
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)
        refresh_btn.clicked.connect(lambda: text_area.setText(open(log_path, 'r', encoding='utf-8').read()))
        btn_layout.addWidget(refresh_btn)

        close_btn = QPushButton("Close", dlg)
        close_btn.setFixedSize(100, 30)
        close_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 2px solid #FFFBFA;
                border-radius: 8px;
                font-size: 15px;
                padding: 8px 0;
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)
        close_btn.clicked.connect(dlg.close)
        btn_layout.addWidget(close_btn)

        layout.addLayout(btn_layout)
        dlg.exec_()

    @staticmethod
    def get_latest_log_file():
        log_base_dir = os.path.join(os.getcwd(), 'StreamLogs')
        if not os.path.exists(log_base_dir):
            return None

        all_logs = [
            os.path.join(log_base_dir, f)
            for f in os.listdir(log_base_dir)
            if f.startswith("StreamLogs.log")
        ]

        if not all_logs:
            return None

        latest_log = max(all_logs, key=os.path.getmtime)
        if os.path.getsize(latest_log) == 0:
            return None

        return latest_log
    
    
    # -------- Recording ----------

    def start_video_writer(self, cam_id, frame):
        fps = self._calculated_fps.get(cam_id, self.frame_rate)  # fallback to self.frame_rate if not measured yet
        fourcc = cv2.VideoWriter_fourcc(*'XVID')
        folder = f"recordings/{cam_id}"
        os.makedirs(folder, exist_ok=True)
        filename = time.strftime("%Y%m%d_%H%M%S") + ".avi"
        path = os.path.join(folder, filename)
        h, w = frame.shape[:2]
        self.video_writers[cam_id] = cv2.VideoWriter(path, fourcc, fps, (w, h))
        self.is_recording_active[cam_id] = True
        print(f"[Recording Started @ {fps:.2f} FPS] {path}")

    def write_video_frame(self, cam_id, frame, in_count, out_count):
        overlay = frame.copy()
        cv2.putText(overlay, f"In: {in_count}", (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)
        cv2.putText(overlay, f"Out: {out_count}", (10, 70),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
        if cam_id in self.video_writers:
            self.video_writers[cam_id].write(overlay)

    def stop_video_writer(self, cam_id):
        if cam_id in self.video_writers:
            self.video_writers[cam_id].release()
            del self.video_writers[cam_id]
            self.is_recording_active[cam_id] = False
            print(f"[Recording Stopped] cam_id={cam_id}")
    
    # ----------------------------------------------------------------
    #                  RECEIVER DATA HANDLER
    # ----------------------------------------------------------------
    @pyqtSlot(dict)
    def handle_new_data(self, data_dict):
        if "added_camera" in data_dict:
            new_id = data_dict["added_camera"]
            logging.info(f"Camera {new_id} was added on the server.")
            self.show_temporary_message(f"Camera {new_id} added on server. Check the Camera List", 5000)

        if "remove_camera" in data_dict:
            rem_id = data_dict["remove_camera"]
            if rem_id in self.active_cameras:
                logging.info(f"Camera {rem_id} removed by server.")
                self.show_temporary_message(f"Camera {rem_id} removed by server.", 5000)
        updated_occ = 0
        now = time.time()

        # ➤ Detect and remove stale cameras
        existing_cam_ids = set(self.active_cameras.keys())
        incoming_cam_ids = set(data_dict.keys())
        removed_cam_ids = existing_cam_ids - incoming_cam_ids

        for cam_id in removed_cam_ids:
            logging.info(f"Camera {cam_id} removed by server.")
            del self.active_cameras[cam_id]
            if cam_id in self.previous_occupancies:
                del self.previous_occupancies[cam_id]

        # ➤ Refresh the grid if any cameras were removed
        if removed_cam_ids:
            self.updateGridLayout()

        for cam_id, cam_data in data_dict.items():
            if not isinstance(cam_id, int):
                continue

            rtsp_link = cam_data.get("rtsp_link", f"Unknown-{cam_id}")
            if cam_id not in self.active_cameras:
                self.active_cameras[cam_id] = {
                    "frame": None,
                    "pixmap": None,
                    "in_count": 0,
                    "out_count": 0,
                    "occupancy": 0,
                    "rtsp_link": rtsp_link,
                    "is_live": False,
                    "log_ip_folder": self.parse_ip_folder(rtsp_link),
                }

            in_count = cam_data.get("in", 0)
            out_count = cam_data.get("out", 0)
            occupancy = cam_data.get("occupancy", 0)

            self.active_cameras[cam_id].update({
                "in_count": in_count,
                "out_count": out_count,
                "occupancy": occupancy
            })

            # ✅ Only add occupancy if the camera is live
            if self.active_cameras[cam_id]["is_live"]:
                updated_occ += occupancy
            else:
                continue  

            # Throttle to ~15 fps
            if now - self.last_update_time.get(cam_id, 0) < 0.066:
                continue
            self.last_update_time[cam_id] = now

            frame_jpg = cam_data.get("frame", None)
            if frame_jpg:
                try:
                    arr_jpg = np.frombuffer(frame_jpg, np.uint8)
                    frame = cv2.imdecode(arr_jpg, cv2.IMREAD_COLOR)
                    if frame is None:
                        continue    
                    # Update the latest frame for the camera
                    self.active_cameras[cam_id]["frame"] = frame  
                    
                    # FPS measurement
                    if cam_id not in self._fps_timestamps:
                        self._fps_timestamps[cam_id] = time.time()
                        self._fps_counts[cam_id] = 0
                    self._fps_counts[cam_id] += 1
                    elapsed = time.time() - self._fps_timestamps[cam_id]
                    if elapsed > 5.0:
                        fps = self._fps_counts[cam_id] / elapsed
                        self._calculated_fps[cam_id] = fps
                        # print(f"[FPS] Camera {cam_id} measured: {fps:.2f} fps")
                        self._fps_timestamps[cam_id] = time.time()
                        self._fps_counts[cam_id] = 0
                    
                    # Initialize frame buffer if missing
                    if cam_id not in self.frame_buffers:
                        maxlen = self.pre_event_seconds * self.frame_rate
                        self.frame_buffers[cam_id] = deque(maxlen=maxlen)
                        
                    self.frame_buffers[cam_id].append((frame.copy(), in_count, out_count))
                    
                    dat = self.active_cameras[cam_id] 
                    
                    mode = self.camera_recording_modes.get(cam_id, "event")

                    if mode == "continuous":
                        if dat.get("is_live", False) and self.recording_active_by_user.get(cam_id, False):
                            if cam_id not in self.video_writers:
                                self.start_video_writer(cam_id, frame)
                            self.write_video_frame(cam_id, frame, in_count, out_count)
                        else:
                            if self.is_recording_active.get(cam_id, False):
                                self.stop_video_writer(cam_id)

                    elif mode == "event":
                        prev_occupancy = self.previous_occupancies.get(cam_id, occupancy)
                        event_happened = (occupancy != prev_occupancy)
                        self.previous_occupancies[cam_id] = occupancy
                        
                        # Only record if user clicked start for this camera
                        if self.recording_active_by_user.get(cam_id, False):

                            if event_happened:
                            # Start or continue recording on occupancy event
                                if not self.is_recording_active.get(cam_id, False):
                                    self.start_video_writer(cam_id, frame)
                                    # Optionally, write buffered pre-roll frames
                                    for f_buf, in_c, out_c in list(self.frame_buffers.get(cam_id, [])):
                                        self.write_video_frame(cam_id, f_buf, in_c, out_c)
                                self.write_video_frame(cam_id, frame, in_count, out_count)
                                self.event_stop_times[cam_id] = None  # Reset post-roll timer
                            else:
                                if self.is_recording_active.get(cam_id, False):
                                    last_stop = self.event_stop_times.get(cam_id)

                                    if last_stop is None:
                                        self.event_stop_times[cam_id] = time.time()
                                        self.write_video_frame(cam_id, frame, in_count, out_count)
                                    elif time.time() - last_stop <=     self.post_event_seconds:
                                        self.write_video_frame(cam_id, frame, in_count, out_count)
                                    else:
                                        self.stop_video_writer(cam_id)
 
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    rgb_copy = rgb.copy()
                    h, w, ch = rgb.shape
                    qimg = QImage(rgb_copy.data, w, h, ch * w, QImage.Format_RGB888)
                    pix = QPixmap.fromImage(qimg).scaled(600, 400, Qt.KeepAspectRatio, Qt.SmoothTransformation)

                    if cam_id in self.stream_labels:
                            self.stream_labels[cam_id].setPixmap(pix)

                    if cam_id in self.stream_inout_labels:
                        in_lbl, out_lbl = self.stream_inout_labels[cam_id]
                        in_lbl.setText(f"In: {in_count}")
                        out_lbl.setText(f"Out: {out_count}")

                except Exception as e:
                    print(f"[handle_new_data] Frame decode error for cam {cam_id}: {e}")
  
        # Extract and store new data
        if "total_cameras" in data_dict:
            self.total_cameras = data_dict["total_cameras"]
        if "license_info" in data_dict:
            self.license_info = data_dict["license_info"]
        
        self.occupancy_label.setText(f"Occupancy: {updated_occ}")

    def parse_ip_folder(self, rtsp_link):
        """Extract IP:Port from RTSP link, replacing ':' with '_'."""
        try:
            after_at = rtsp_link.split('@')[-1]
            host_port = after_at.split('/')[0]
            return host_port.replace(':', '_')
        except:
            return "Unknown"

    def show_temporary_message(self, message, duration):
        """Briefly pop up a label in the center of the screen for 'duration' ms."""
        temp_label = QLabel(message, self)
        temp_label.setStyleSheet("color: #FFFBFA; font-weight: bold; font-size: 18px; background-color: #131212; border-radius: 8px; border: 2px solid #FFFBFA;")
        temp_label.setAlignment(Qt.AlignCenter)

        screen = QDesktopWidget().screenGeometry()
        label_width = 600
        label_height = 100
        x = screen.width() // 2 - label_width // 2
        y = screen.height() // 2 - label_height // 2
        temp_label.setGeometry(x, y, label_width, label_height)
        temp_label.show()

        QTimer.singleShot(duration, temp_label.hide)
        QTimer.singleShot(duration + 100, temp_label.deleteLater)

    # ----------------------------------------------------------------
    #                    CAMERA GRID LAYOUT
    # ----------------------------------------------------------------
    def updateGridLayout(self):
        """Create the camera grid layout once based on current live cameras."""
        # Clear existing layout
        for i in reversed(range(self.grid_layout.count())):
            w = self.grid_layout.itemAt(i).widget()
            if w:
                w.setParent(None)

        self.stream_labels.clear()
        self.stream_inout_labels.clear()

        live_cams = [cid for cid, data in self.active_cameras.items() if data["is_live"]]

        if not live_cams:
            self.center_stack.setCurrentIndex(self.label_index)
            return
        else:
            self.center_stack.setCurrentIndex(self.grid_index)

        cols = int(np.ceil(np.sqrt(len(live_cams))))
        rows = (len(live_cams) + cols - 1) // cols

        for idx, cam_id in enumerate(live_cams):
            r, c = divmod(idx, cols)
            data = self.active_cameras[cam_id]

            # Create and store QLabel for the stream
            label = CameraStreamLabel(self)
            label.setStyleSheet("""
            color: #FFFBFA;  
            font-weight: bold;
            font-size: 24px;
            border: 2px solid #FFFBFA;  
            background-color: #2C1D1D;  
            """)
            label.setAlignment(Qt.AlignCenter)
            self.stream_labels[cam_id] = label
            self.grid_layout.addWidget(label, r, c)

            # Overlay for in/out count
            overlay = QWidget(self)
            overlay.setStyleSheet("QWidget {background-color: rgba(19, 18, 18, 0.8); border-radius: 12px; padding: 6px 12px; }")
            ov_layout = QVBoxLayout(overlay)
            ov_layout.setContentsMargins(10, 10, 10, 10)

            in_label = QLabel()
            in_label.setStyleSheet("color: green; font-weight: bold; font-size: 22px;")
            ov_layout.addWidget(in_label)

            out_label = QLabel()
            out_label.setStyleSheet("color: red; font-weight: bold; font-size: 22px;")
            ov_layout.addWidget(out_label)

            self.stream_inout_labels[cam_id] = (in_label, out_label)
            self.grid_layout.addWidget(overlay, r, c, alignment=Qt.AlignTop | Qt.AlignLeft)

    # ----------------------------------------------------------------
    #                   CAMERA SELECTION DIALOG
    # ----------------------------------------------------------------
    def open_camera_selection_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Active Cameras")
        dlg.setWindowIcon(QIcon("icons/camera_press.png"))
        dlg.setFixedSize(900, 500)
        dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        dlg.setStyleSheet("""
        QDialog {
            background-color: #131212;
            border-radius: 8px;
            border: 2px solid #FFFBFA;
            color: #FFFBFA;
        }
        QLabel#headingLabel {
            font-weight: bold;
            font-size: 18px;
            color: #FFFBFA;
            margin-bottom: 12px;
            qproperty-alignment: 'AlignCenter';
        }
        QLabel {
            font-size: 15px;
            font-weight: 600;
            color: #FFFBFA;
        }
        QLineEdit {
            border: 2px solid #F45723;
            padding: 4px 6px;
            background: #FFFBFA;
            color: #131212;
            font-size: 14px;
        }
        QLineEdit:focus {
            border: 2px solid #FF9664;
            background: #FFF2EE;
            color: #131212;
        }
        QPushButton {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 150, 100, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            border: 2px solid #FFFBFA;
            border-radius: 8px;
            font-size: 15px;
            min-width: 96px;
            padding: 8px 0;
            font-weight: bold;
        }
        QPushButton:hover {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:0,
                stop:0 rgba(255, 170, 120, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
        }
        QPushButton:pressed {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(200, 70, 30, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
        }
        QCheckBox {
            font-size: 14px;
            font-weight: 600;
            color: #FFFBFA;
            background: transparent;
        }
        QTableWidget {
            color: #FFFBFA;
            gridline-color: #FF9664;
            border: none;
            font-size: 14px;
        }
        QHeaderView::section {
            background-color: #F45723;
            color: #FFFBFA;
            font-weight: bold;
            padding: 6px;
            border: none;
        }
        QTableCornerButton::section {
            background-color: #F45723;
            border: none;
        }
    """)

        vlayout = QVBoxLayout(dlg)

        title = QLabel("SELECT THE CAMERAS TO STREAM")
        title.setObjectName("headingLabel")
        title.setAlignment(Qt.AlignCenter)
        vlayout.addWidget(title)

        table = QTableWidget()
        table.setColumnCount(4)
        table.setHorizontalHeaderLabels(["RTSP Link", "Live", "Mode", "Actions"])
        table.setHorizontalHeaderLabels(["RTSP Link", "Live", "Mode", "Actions"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        vlayout.addWidget(table)

        cam_ids = list(self.active_cameras.keys())
        table.setRowCount(len(cam_ids))

        for row_i, cam_id in enumerate(cam_ids):
            dat = self.active_cameras[cam_id]
            rtsp = dat["rtsp_link"]
            rtsp_item = QTableWidgetItem(rtsp)
            rtsp_item.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
            table.setItem(row_i, 0, rtsp_item)
            
            # --- Mode dropdown per camera ---
            mode_combo = QComboBox()
            mode_combo.addItems(["event", "continuous"])
            mode_combo.setCurrentText(self.camera_recording_modes.get(cam_id, "event"))
            mode_combo.setStyleSheet("""
            QComboBox {
                background-color: #131212;
                color: #FFFBFA;
                border: 1px solid #F45723;
                border-radius: 6px;
                padding: 4px;
                font-size: 14px;
                font-weight: bold;
            }
            QComboBox QAbstractItemView {
                background-color: #131212;
                color: #FFFBFA;
                selection-background-color: #F45723;
                selection-color: #FFFBFA;
                border: 1px solid #F45723;
            }
        """)
            mode_combo.setEnabled(dat["is_live"])
            mode_combo.currentTextChanged.connect(lambda m, cid=cam_id: self.camera_recording_modes.__setitem__(cid, m))
            
            # --- Live checkbox ---
            cb = QCheckBox()
            cb.setChecked(dat["is_live"])
            cb.setStyleSheet("background-color: #FFFBFA;")

            def on_live_check(state, cid=cam_id, combo=mode_combo):
                # Update combo enabled/disabled
                combo.setEnabled(state == Qt.Checked)
                self.toggle_camera_live(cid, state)
            cb.stateChanged.connect(on_live_check)
            
            # Place checkbox widget in table
            cell_w = QWidget()
            cell_lyt = QHBoxLayout(cell_w)
            cell_lyt.setContentsMargins(0, 0, 0, 0)
            cell_lyt.setAlignment(Qt.AlignCenter)
            cell_lyt.addWidget(cb)
            cell_w.setLayout(cell_lyt)
            table.setCellWidget(row_i, 1, cell_w)
            
            # Place mode combo widget in table
            table.setCellWidget(row_i, 2, mode_combo)
            
            # --- Start/Stop recording buttons ---
            btn_start = QPushButton("Start")
            btn_stop = QPushButton("Stop")

            # Apply same style as in your dialog QPushButton section
            btn_style = """
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 2px solid #FFFBFA;
                border-radius: 8px;
                font-size: 14px;
                padding: 4px 8px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
            """
            btn_start.setStyleSheet(btn_style)
            btn_stop.setStyleSheet(btn_style)

            def make_on_start(cid):
                def handler():
                    # Check if camera exists
                    if cid not in self.active_cameras:
                        QMessageBox.warning(dlg, "Error", f"Camera ID {cid} not found.")
                        return
                    # Only allow start if camera is live
                    if not self.active_cameras[cid].get("is_live", False):
                        QMessageBox.warning(dlg, "Warning", "Please check the Live box before starting recording.")
                        return
                    frame = self.active_cameras[cid].get("frame")
                    if frame is None:
                        QMessageBox.information(
                            dlg, "Feed Not Ready",
                            "Live feed not yet received for this camera. Wait a few seconds after starting."
                        )
                        return
                    # Now safe to start recording
                    self.recording_active_by_user[cid] = True
                    self.start_video_writer(cid, frame)
                    mode_type = self.camera_recording_modes.get(cid, "event")
                    self.show_temporary_message(f"Recording started for Camera {cid} in '{mode_type}' mode!", 4500)
                return handler

            def make_on_stop(cid):
                def handler():
                    if cid not in self.active_cameras:
                        QMessageBox.warning(dlg, "Error", f"Camera ID {cid} not found.")
                        return
                    if not self.active_cameras[cid].get("is_live", False):
                        QMessageBox.warning(dlg, "Warning", "Camera must be live to stop recording.")
                        return
                    if not self.is_recording_active.get(cid, False):
                        QMessageBox.information(dlg, "Not Recording", "Recording is not currently active for this camera.")
                        return
                    self.recording_active_by_user[cid] = False
                    self.stop_video_writer(cid)
                    mode_type = self.camera_recording_modes.get(cid, "event")
                    self.show_temporary_message(f"Recording stopped for Camera {cid} in '{mode_type}' mode.", 4500)
                return handler

            # In the loop, connect these safely:
            btn_start.clicked.connect(make_on_start(cam_id))
            btn_stop.clicked.connect(make_on_stop(cam_id))

            # Put both buttons in a widget
            btn_cell = QWidget()
            btn_layout = QHBoxLayout(btn_cell)
            btn_layout.setContentsMargins(0, 0, 0, 0)
            btn_layout.setAlignment(Qt.AlignCenter)
            btn_layout.addWidget(btn_start)
            btn_layout.addWidget(btn_stop)
            btn_cell.setLayout(btn_layout)

            table.setCellWidget(row_i, 3, btn_cell)


        btn_layout = QHBoxLayout()
        ok_btn = QPushButton("OK")
        ok_btn.setFixedSize(100, 36)
        ok_btn.clicked.connect(dlg.accept)
        btn_layout.addStretch()
        btn_layout.addWidget(ok_btn)
        btn_layout.addStretch()
        vlayout.addLayout(btn_layout)

        dlg.exec_()

    def toggle_camera_live(self, cam_id, state):
        is_live = (state == Qt.Checked)
        self.active_cameras[cam_id]["is_live"] = is_live
        self.updateGridLayout()
        
        if is_live:
            # If user enables live and sets continuous, start recording instantly
            mode = self.camera_recording_modes.get(cam_id, "event")
            if mode == "continuous":
                last_frame = self.active_cameras[cam_id].get("frame")
                if last_frame is not None:
                    self.start_video_writer(cam_id, last_frame)
        else:
            # Stop/save recording if running
            if self.is_recording_active.get(cam_id, False):
                self.recording_active_by_user[cam_id] = False  # Also update recording flag
                self.stop_video_writer(cam_id)

        total_occ = sum(
            camera_info["occupancy"]
            for camera_info in self.active_cameras.values()
                if camera_info["is_live"]
        )
        self.occupancy_label.setText(f"Occupancy: {total_occ}")


    # ----------------------------------------------------------------
    #                        EXIT HANDLING
    # ----------------------------------------------------------------
    def closeEvent(self, event):
        dlg = QDialog(self, Qt.FramelessWindowHint)
        dlg.setWindowIcon(QIcon("icons/off.png"))
        dlg.setFixedSize(400, 120)
        dlg.setStyleSheet("""
            QDialog  {
                background-color: #131212;
                border-radius: 8px;
                border: 2px solid #FFFBFA;
                color: #FFFBFA;
                font-size: 16px;
            }
            QLabel {
                font-size: 15px;
                font-weight: 600;
                color: #FFFBFA;
                qproperty-alignment: 'AlignCenter';
            }
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 2px solid #FFFBFA;
                border-radius: 8px;
                font-size: 15px;
                min-width: 96px;
                padding: 8px 0;
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
        """)

        main_layout = QVBoxLayout(dlg)
        label = QLabel(" Do you want to close the App?")
        label.setAlignment(Qt.AlignCenter)
        main_layout.addWidget(label, alignment=Qt.AlignCenter)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        yes_btn = QPushButton("Yes")
        no_btn = QPushButton("No")
        yes_btn.clicked.connect(dlg.accept)
        no_btn.clicked.connect(dlg.reject)
        btn_layout.addWidget(yes_btn)
        btn_layout.addWidget(no_btn)
        main_layout.addLayout(btn_layout)

        result = dlg.exec_()
        if result == QDialog.Accepted:
            for cam_id in list(self.video_writers.keys()):
                self.recording_active_by_user[cam_id] = False
                self.stop_video_writer(cam_id)
            if self.receiver_thread:
                self.receiver_thread.stop()
            if self.logs_thread:
                self.logs_thread.stop()
            if self.image_batch_thread:
                self.image_batch_thread.stop()
            event.accept()
        else:
            event.ignore()

# ------------------------ main ------------------------ #
if __name__ == "__main__":
    try:
        app = QApplication(sys.argv)
        client = ClientApp()
        client.hide()  # start invisible
        sys.exit(app.exec_())
    except KeyboardInterrupt:
        print("\nApplication interrupted. Shutting down...")
        sys.exit(0)
    except Exception as e:
        print(f"Unhandled exception: {e}")
        import traceback
        with open("client_error.log", "a") as f:
            f.write(f"\n{'='*50}\n")
            f.write(f"{datetime.now()}\n")
            f.write(traceback.format_exc())
        sys.exit(1)