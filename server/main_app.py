# main_app.py
import json
import os
import re
import cv2
import logging
import subprocess
import numpy as np
from functools import partial
from helpers import setup_logging
setup_logging()
from login_dialog import LoginDialog
from license_utils import verify_license
from PyQt5.QtGui import *
from PyQt5.QtCore import *
from PyQt5.QtWidgets import *
from datetime import datetime
from globals import camera_lines, selected_models
from mask_editor_widget import MaskEditorWidget
from globals import camera_masks, camera_mask_styles
from globals import DB_NAME  
from helpers import (
    get_local_ip, is_valid_port,
    get_stream_log_path, update_global_logger, is_valid_ip
)
from database import init_database
from database import DatabaseHelper
from camera_thread import CameraThread
from broadcast_thread import BroadcastThread
from logs_server_thread import LogsServerThread
from plc_tcp_sender import PLCTCPSender
from watchdog_thread import WatchdogThread
import sys
from helpers import hash_password
from PyQt5.QtWidgets import QDialog, QLabel, QVBoxLayout, QTableWidget, QFormLayout, QLineEdit, QPushButton, QMessageBox, QAbstractItemView, QTableWidgetItem, QHeaderView
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtCore import Qt


MASKS_FN = "camera_masks.json"
MASKSTYLE_FN = "camera_mask_styles.json"

def save_all_masks():
    serializable = {str(cid): [[list(map(int, pt)) for pt in polygon] for polygon in polygons]
                    for cid, polygons in camera_masks.items()}
    with open(MASKS_FN, "w") as f:
        json.dump(serializable, f)
    with open(MASKSTYLE_FN, "w") as f:
        json.dump({str(cid): style for cid, style in camera_mask_styles.items()}, f)

def load_all_masks():
    if os.path.exists(MASKS_FN):
        with open(MASKS_FN, "r") as f:
            loaded = json.load(f)
        for cid, polygons in loaded.items():
            camera_masks[int(cid)] = [ [tuple(pt) for pt in poly] for poly in polygons ]
    if os.path.exists(MASKSTYLE_FN):
        with open(MASKSTYLE_FN, "r") as f:
            loaded = json.load(f)
        for cid, style in loaded.items():
            # For 'color', convert list to tuple for style[1]
            if style[0] == "color":
                style = (style[0], tuple(style[1]))
            camera_mask_styles[int(cid)] = style



class CameraStreamLabel(QLabel):
    def __init__(self, camera_id, parent=None):
        super().__init__(parent)
        self.camera_id = camera_id
        self.setStyleSheet("border: 2px solid black; background-color: #131212;")
        self.setScaledContents(True)
        self.setMouseTracking(True)
        self.line = None
        self.drawing = False
        self.start_point = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            x, y = self.mapMouseToFrame(event)
            camera_lines[self.camera_id] = [x, y, x, y]
            self.start_point = (x, y)
            self.drawing = True

    def mouseMoveEvent(self, event):
        if self.drawing and self.camera_id in camera_lines:
            x1,y1,_,_ = camera_lines[self.camera_id]
            x, y = self.mapMouseToFrame(event)
            camera_lines[self.camera_id] = [x1, y1, x, y]

    def mouseReleaseEvent(self, event):
        if self.drawing and event.button() == Qt.LeftButton:
            self.drawing = False
            self.start_point = None

    def mouseDoubleClickEvent(self, event):
        if self.camera_id in camera_lines:
            del camera_lines[self.camera_id]

    def mapMouseToFrame(self, event):
        lw, lh = self.width(), self.height()
        fw, fh = 480, 360
        if lw==0 or lh==0:
            return event.x(), event.y()
        x = int(event.x()*(fw/lw))
        y = int(event.y()*(fh/lh))
        return x, y

class MainApp(QMainWindow):
    def __init__(self):
        super().__init__()
        setup_logging()
        

        # === LOGIN PROMPT FIRST ===
        login_dialog = LoginDialog()
        if login_dialog.exec_() == QDialog.Accepted:
            self.logged_in_username = login_dialog.validated_username
            # Fetch admin status for the logged-in user (now handled in dialog, but confirm)
            self.cursor = login_dialog.cursor
            self.conn = login_dialog.conn
            self.cursor.execute("SELECT is_admin FROM users WHERE username = ?", (self.logged_in_username,))
            row = self.cursor.fetchone()
            self.is_admin = bool(row[0]) if row else False
            logging.info(f"[LOGIN] User '{self.logged_in_username}' logged in successfully. Admin: {self.is_admin}")
        else:
            logging.warning("[LOGIN] User cancelled login. Exiting.")
            sys.exit(0)
            
        # Optional: Allow private key during first install only
        PRIVATE_KEY_PATH = "private.pem"  # Only for first-run binding! Remove in production.

        LICENSE_PATH = "license.lic"
        PUBLIC_KEY_PATH = "public.pem"

        # 1. Validate and MAC-bind License
        license_data = verify_license(
            LICENSE_PATH,
            PUBLIC_KEY_PATH,
            private_key_path=PRIVATE_KEY_PATH   # Remove this arg after first run for security
        )

        if not license_data:
            QMessageBox.critical(None, "License Error", "Invalid, missing, or MAC-mismatch in license file.\n"
                                                "Application will exit.")
            sys.exit(1)

        self.license_data = license_data
        self.max_channels = license_data["max_channels"]

        # 2. Optional: Validate expiry, features, etc.
        from datetime import date
        if license_data.get("expiry_date"):
            exp = date.fromisoformat(license_data["expiry_date"])
            if date.today() > exp: 
                QMessageBox.critical(None, "License Error", "License has expired. Contact vendor.")
                sys.exit(1)

        # Optionally check for features
        if "streaming" not in license_data.get("features", []):
            QMessageBox.critical(None, "License Error", "Streaming not enabled in your license.")
            sys.exit(1)


        # Set window properties
        self.setWindowTitle("CognisightLabs - Server")
        self.setMinimumSize(1550, 750)
        self.setStyleSheet("background-color: #131212;")
        self.setWindowIcon(QIcon("icons/win_icon.png"))

        # These are the main data structures used in the app
        self.camera_threads = {}
        self.last_frames = {}
        self.grid_widgets = {}
        self.in_labels = {}
        self.out_labels = {}
        self.removed_cameras = set()
        self.added_cameras = set()
        self.server_hosted = False
        self.live_camera_info = {}  # camera_id -> (ip, port)

        # Initialize DB
        self.conn, self.cursor = init_database()
        self.db_helper = DatabaseHelper(self.conn)

        # Add a daily timer for cleanup
        self.cleanup_timer = QTimer(self)
        self.cleanup_timer.timeout.connect(lambda: self.db_helper.clear_old_events())
        self.cleanup_timer.start(24 * 60 * 60 * 1000)  # 24 hours in milliseconds

        #For testing cleanup
        # self.test_cleanup_timer = QTimer(self)
        # self.test_cleanup_timer.timeout.connect(self.db_helper.clear_events_older_than_5_minutes)
        # self.test_cleanup_timer.start(60 * 1000)  # 60 seconds in milliseconds


        self.cursor.execute("SELECT is_admin FROM users WHERE username=?", (self.logged_in_username,))
        row = self.cursor.fetchone()
        self.is_admin = bool(row[0]) if row else False

        # QSettings to store server config
        self.settings = QSettings("CognisightLabs", "PeopleCountClient")
        self.server_host = self.settings.value("server_host", "")
        self.camera_server_port = self.settings.value("camera_server_port", "")
        self.logs_server_port = self.settings.value("logs_server_port", "")

        # Thread placeholders
        self.broadcast_thread = None
        self.logs_server = None
        self.watchdog = None

        # self.tcp_sender = TCPSenderThread(self)
        # # Optional: connect signals for logging/updates
        # self.tcp_sender.connection_status.connect(self.on_sender_status)
        # self.tcp_sender.data_sent.connect(self.on_occupancy_sent)
        # self.tcp_sender.start()

        self.tcp_sender = PLCTCPSender("172.16.2.249", 12345)
        self.tcp_sender.start()

        self.initUI()

    def initUI(self):
        main_widget = QWidget()
        self.main_layout = QVBoxLayout()
        self.main_layout.setContentsMargins(0,0,0,0)
        main_widget.setLayout(self.main_layout)
        self.setCentralWidget(main_widget)

        # Top bar
        top_widget = QWidget(self)
        top_widget.setStyleSheet("background-color: #FFFBFA")
        top_widget.setFixedHeight(60)
        top_layout = QHBoxLayout()
        top_widget.setLayout(top_layout)
        top_layout.setSpacing(50)

        company_logo = QLabel(self)
        pixmap = QPixmap("icons/logoji.png")
        company_logo.setPixmap(pixmap)
        company_logo.setFixedSize(270, 40)
        company_logo.setScaledContents(True)
        top_layout.addWidget(company_logo)

        top_layout.addStretch()

        # Occupancy label
        self.occupancy_label = QLabel("Occupancy: 0", self)
        self.occupancy_label.setStyleSheet("color: #131212; font-weight: bold; font-size: 30px; qproperty-alignment: 'AlignCenter';")
        top_layout.addWidget(self.occupancy_label)
        top_layout.addStretch()

        self.usertype_label = QLabel("Admin" if self.is_admin else "User", self)
        self.usertype_label.setStyleSheet(
        "color: #131212; font-weight: bold; font-size: 20px;"
        "margin-left: 20px; margin-right: 8px;"
        ) 

        # Time label + status dot
        self.time_label = QLabel("00:00:00")
        self.time_label.setStyleSheet("color: #131212; font-size: 24px; font-weight: bold;")

        self.status_dot = QLabel(self)
        self.status_dot.setFixedSize(15, 15)
        self.status_dot.setStyleSheet("background-color: red; border-radius: 7px;")

        # Buttons
        self.host_button = self.create_button("icons/server.png","icons/server_press.png")
        self.host_button.setFixedSize(30,25)
        self.host_button.setToolTip("Host Server")
        self.host_button.clicked.connect(self.open_host_dialog)

        self.user_manager_button = self.create_button("icons/user_manage.png", "icons/user_manage_press.png")
        self.user_manager_button.setFixedSize(30, 30)
        self.user_manager_button.setToolTip("User Management")
        self.user_manager_button.clicked.connect(self.open_user_manager_dialog)

        self.camera_button = self.create_button("icons/camera.png","icons/camera_press.png")
        self.camera_button.setFixedSize(32, 32)
        self.camera_button.setToolTip("Camera Details")
        self.camera_button.clicked.connect(self.create_camera_menu)

        self.setting_button = self.create_button("icons/setting.png","icons/setting_press.png")
        self.setting_button.setFixedSize(32, 32)
        self.setting_button.setToolTip("Settings")
        self.setting_button.clicked.connect(self.open_settings_dialog)

        self.logs_button = self.create_button("icons/snaps.png","icons/snaps_press.png")
        self.logs_button.setFixedSize(30,30)
        self.logs_button.setToolTip("View Logs")
        self.logs_button.clicked.connect(self.open_logs_dialog)

        self.event_button = self.create_button("icons/logs.png","icons/logs_press.png")
        self.event_button.setFixedSize(30, 30)
        self.event_button.setToolTip("View event logs")
        self.event_button.clicked.connect(self.open_event_log_dialog)

        # Add them to top layout
        top_layout.addWidget(self.usertype_label)  
        top_layout.addWidget(self.time_label)
        top_layout.addWidget(self.status_dot)
        top_layout.addWidget(self.host_button)
        top_layout.addWidget(self.user_manager_button)
        top_layout.addWidget(self.camera_button)
        top_layout.addWidget(self.setting_button)
        top_layout.addWidget(self.logs_button)
        top_layout.addWidget(self.event_button)

        self.main_layout.addWidget(top_widget, 0, Qt.AlignTop)

        self.center_stack = QStackedWidget()
        self.main_layout.addWidget(self.center_stack, stretch=1)

        # 1) Welcome label
        self.label_container = QWidget()
        label_container_layout = QVBoxLayout(self.label_container)
        label_container_layout.setContentsMargins(0, 0, 0, 0)
        label_container_layout.setSpacing(0)

        self.welcome_label = QLabel("Welcome to Server Application")
        self.welcome_label.setAlignment(Qt.AlignCenter)
        self.welcome_label.setStyleSheet(
            "color: #FFFBFA; font-weight: bold; font-size: 30px;"
            "background: transparent;"
        )
        label_container_layout.addStretch()
        label_container_layout.addWidget(self.welcome_label, alignment=Qt.AlignCenter)
        label_container_layout.addStretch()        

        # Grid area for camera streams
        self.grid_widget = QWidget()
        self.grid_layout = QGridLayout()
        self.grid_widget.setLayout(self.grid_layout)
        self.main_layout.addWidget(self.grid_widget, stretch=1)

        self.label_index = self.center_stack.addWidget(self.label_container)
        self.grid_index = self.center_stack.addWidget(self.grid_widget)
        self.center_stack.setCurrentIndex(self.label_index)

        # Timer for updating clock
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_time)
        self.timer.start(1000)

    def update_time(self):
        self.time_label.setText(datetime.now().strftime("%H:%M:%S"))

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
    
    def on_sender_status(self, status):
        logging.info(f"TCPSender: {status}")

    def on_occupancy_sent(self, value):
        logging.info(f"TCPSender: Sent occupancy value {value}")
        # Optional: Update UI
        if hasattr(self, "gui"):
            self.gui.update_tcp_status(f"Sent value: {value}")
 
    # ------------------------------------------------------------------------
    # HOST DIALOG
    # ------------------------------------------------------------------------
    def open_host_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("HOST THE SERVER")
        dlg.setWindowIcon(QIcon("icons/server_press.png"))
        dlg.setStyleSheet("background-color: #131212; color: #FFFBFA; border-radius: 14px;")
        dlg.setFixedSize(400,280)
        dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(20, 20, 20, 20)  # Added spacing around the dialog
        layout.setSpacing(15)  # Added spacing between widgets
        heading_label = QLabel("Enter Server Host Credentials", dlg)
        heading_label.setStyleSheet("font-weight: bold; font-size: 22px; color: #FFFBFA;")
        heading_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(heading_label)

        form_layout = QFormLayout()
        form_layout.setHorizontalSpacing(12)  # Added spacing between label and field
        form_layout.setVerticalSpacing(10)    # Added spacing between rows
        form_layout.setLabelAlignment(Qt.AlignRight)  # Align labels properly
        form_layout.setFormAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self.server_ip_field = QLineEdit(dlg)
        self.server_ip_field.setStyleSheet("background-color: #FFFBFA; color: #131212; font-size: 14px; padding-left: 6px; border: 2px solid #F45723; border-radius: 5px;")
        self.server_ip_field.setFixedHeight(30)
        self.server_ip_field.setText(get_local_ip())

        self.server_port_field = QLineEdit(dlg)
        self.server_port_field.setStyleSheet("background-color: #FFFBFA; color: #131212; font-size: 14px; padding-left: 6px; border: 2px solid #F45723; border-radius: 5px;")
        self.server_port_field.setFixedHeight(30)
        self.server_port_field.setText(str(self.camera_server_port))

        self.logs_port_field = QLineEdit(dlg)
        self.logs_port_field.setStyleSheet("background-color: #FFFBFA; color: #131212; font-size: 14px; padding-left: 6px; border: 2px solid #F45723; border-radius: 5px;")
        self.logs_port_field.setFixedHeight(30)
        self.logs_port_field.setText(str(self.logs_server_port))

        form_layout.addRow(QLabel('<span style="font-size:15px; font-weight:bold; color:#FFFBFA;">Server IP:</span>'), self.server_ip_field)
        form_layout.addRow(QLabel('<span style="font-size:15px; font-weight:bold; color:#FFFBFA;">Broadcast Port:</span>'), self.server_port_field)
        form_layout.addRow(QLabel('<span style="font-size:15px; font-weight:bold; color:#FFFBFA;">Logs Port:</span>'), self.logs_port_field)

        layout.addLayout(form_layout)

        connect_button = QPushButton("Connect Server", dlg)
        connect_button.setFixedSize(130, 40)
        connect_button.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );                  
                color: #FFFBFA;
                font-weight: bold;
                border: 1px solid #FFFBFA;
                border-radius: 5px;
                padding: 5px 10px;
                font-size: 14px;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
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
        connect_button.clicked.connect(lambda: self.start_server(dlg))
        layout.addWidget(connect_button, alignment=Qt.AlignCenter)
        dlg.exec_()

    def start_server(self, dlg):
        srv_ip = self.server_ip_field.text().strip()
        bc_port = self.server_port_field.text().strip()
        lg_port = self.logs_port_field.text().strip()

        if not srv_ip or not bc_port or not lg_port:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Input Error",
                text="Please fill all fields."
            )
            return

        if not is_valid_port(bc_port):
            self.show_message(
                icon=QMessageBox.Warning,
                title="Port Error",
                text="Broadcast port invalid (1024-65535)."
            )
            return

        if not is_valid_port(lg_port):
            self.show_message(
                icon=QMessageBox.Warning,
                title="Port Error",
                text="Logs port invalid (1024-65535)."
            )
            return

        if bc_port == lg_port:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Port Conflict",
                text="Broadcast and Logs port cannot be the same."
            )
            return

        try:
            bc_port = int(bc_port)
            lg_port = int(lg_port)
        except ValueError:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Input Error",
                text="Ports must be integers."
            )
            return

        # Stop old threads if any
        if self.broadcast_thread:
            self.broadcast_thread.stop()
        if self.logs_server:
            self.logs_server.stop()
        if self.watchdog:
            self.watchdog.stop()

        # Save to QSettings
        self.settings.setValue("camera_server_port", bc_port)
        self.settings.setValue("logs_server_port", lg_port)

        # Start new threads
        self.broadcast_thread = BroadcastThread(self, host=srv_ip, port=bc_port)
        self.broadcast_thread.client_connected.connect(self.on_client_connected)

        self.logs_server = LogsServerThread(host=srv_ip, port=lg_port)
        self.watchdog = WatchdogThread(self.camera_threads, self)

        self.broadcast_thread.start()
        self.logs_server.start()
        self.watchdog.start()

        self.server_hosted = True
        self.status_dot.setStyleSheet("background-color: green; border-radius: 7px;")

        self.show_message(
            icon=QMessageBox.Information,
            title="Server Hosted",
            text="Server is now hosted successfully!"
        )
        dlg.close()

    @pyqtSlot(str)
    def on_client_connected(self, ip):
        self.show_temporary_message(f"Client connected from {ip}", 4000)

    @pyqtSlot(str)
    def on_client_disconnected(self, ip):
        logging.info(f"ServerSide: Client disconnected: {ip}")
        self.show_temporary_message(f"Client disconnected: {ip}", 4000)

    def show_temporary_message(self, message, duration):
        label = QLabel(message, self)
        label.setStyleSheet("color: #FFFBFA; font-weight: bold; font-size: 18px; background-color: #2C1D1D; border-radius: 16px; border: 1px solid #fff;")
        label.setAlignment(Qt.AlignCenter)

        screen = QDesktopWidget().screenGeometry()
        w,h = 500,80
        x = screen.width()//2 - w//2
        y = screen.height()//2 - h//2
        label.setGeometry(x, y, w, h)
        label.show()

        QTimer.singleShot(duration, label.hide)
        QTimer.singleShot(duration+100, label.deleteLater)

    # CAMERA MENU
    # ------------------------------------------------------------------------
    def create_camera_menu(self):
        cam_dialog = QDialog(self)
        cam_dialog.setWindowTitle("ADD CAMERAS")
        cam_dialog.setFixedSize(900, 500)
        cam_dialog.setWindowIcon(QIcon("icons/camera_press.png"))
        cam_dialog.setWindowFlags(cam_dialog.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        cam_dialog.setStyleSheet("""
        QDialog {
            background-color: #131212;
            border-radius: 16px;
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
            border-radius: 8px;
            padding: 4px 6px;
            background: #FFFBFA;
            color: #131212;
            font-size: 14px;
            font-weight: 600;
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
            border: 1px solid #FFFBFA;
            border-radius: 8px;
            font-size: 15px;
            min-width: 96px;
            padding: 8px 0;
            font-weight: bold;
        }
        QPushButton:hover {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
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

        vlayout = QVBoxLayout(cam_dialog)
        vlayout.setContentsMargins(20, 20, 20, 20)
        vlayout.setSpacing(15)

        heading_label = QLabel("ADD CAMERAS", cam_dialog)
        heading_label.setObjectName("headingLabel")
        vlayout.addWidget(heading_label)

        form_layout = QFormLayout()
        form_layout.setHorizontalSpacing(12)
        form_layout.setVerticalSpacing(12)
        form_layout.setLabelAlignment(Qt.AlignRight)
        form_layout.setFormAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        # Create labels for the form with explicit style
        username_label = QLabel("Username:", cam_dialog)
        password_label = QLabel("Password:", cam_dialog)
        ip_label = QLabel("IP Address:", cam_dialog)
        port_label = QLabel("Port:", cam_dialog)

        self.username_entry = QLineEdit(cam_dialog)
        self.password_entry = QLineEdit(cam_dialog)
        self.ip_entry = QLineEdit(cam_dialog)
        self.port_entry = QLineEdit(cam_dialog)

        self.username_entry.setFixedSize(600, 30)
        self.password_entry.setFixedSize(600, 30)
        self.password_entry.setEchoMode(QLineEdit.Password)
        self.ip_entry.setFixedSize(600, 30)
        self.port_entry.setFixedSize(600, 30)

        form_layout.addRow(username_label, self.username_entry)
        form_layout.addRow(password_label, self.password_entry)
        form_layout.addRow(ip_label, self.ip_entry)
        form_layout.addRow(port_label, self.port_entry)
        vlayout.addLayout(form_layout)

        add_button = QPushButton("Add Camera", cam_dialog)
        add_button.setFixedSize(200, 45)
        add_button.clicked.connect(self.saveCameraDetails)
        vlayout.addWidget(add_button, alignment=Qt.AlignCenter)

        self.select_all_live_checkbox = QCheckBox("Select All Cameras")
        
        self.select_all_live_checkbox.stateChanged.connect(self.toggle_all_camera_streams)
        select_all_layout = QHBoxLayout()
        select_all_layout.addStretch()
        select_all_layout.addWidget(self.select_all_live_checkbox)
        vlayout.addLayout(select_all_layout)

        self.camera_table = QTableWidget(cam_dialog)
        self.camera_table.setColumnCount(6)
        self.camera_table.verticalHeader().setDefaultSectionSize(50)
        self.camera_table.verticalHeader().setVisible(False)  # diabaled the vertical header
        self.camera_table.setHorizontalHeaderLabels([
            "USERNAME", "IP ADDRESS", "PORT", "RTSP LINK", "LIVE", "DELETE"
        ])
        
        self.camera_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.camera_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        vlayout.addWidget(self.camera_table)

        self.loadCamerasFromDatabase()
        cam_dialog.exec_()

    def saveCameraDetails(self):
        # Get number of cameras in DB for this user
        self.cursor.execute("SELECT COUNT(*) FROM cameras WHERE username = ?", (self.logged_in_username,))
        current_camera_count = self.cursor.fetchone()[0]
        if current_camera_count >= self.max_channels:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Channel Limit",
                text=f"Your license allows max {self.max_channels} cameras. Please contact vendor to upgrade.")
            return
        username = self.username_entry.text().strip()
        password = self.password_entry.text().strip()
        ip_address = self.ip_entry.text().strip()
        port = self.port_entry.text().strip()
        

        # reset styles
        self.username_entry.setStyleSheet("background-color: #131212; color: #fff;")
        self.password_entry.setStyleSheet("background-color: #131212; color: #fff;")
        self.ip_entry.setStyleSheet("background-color: #131212; color: #fff;")
        self.port_entry.setStyleSheet("background-color: #131212; color: #fff;")

        error_flag = False
        if not username:
            self.username_entry.setStyleSheet("background-color: #131212; color: #FFFBFA; border:2px solid red;")
            error_flag=True
        if not password:
            self.password_entry.setStyleSheet("background-color: #131212; color: #FFFBFA; border:2px solid red;")
            error_flag=True
        if not ip_address or not is_valid_ip(ip_address):
            self.ip_entry.setStyleSheet("background-color: #131212; color: #ffFFFBFAf; border:2px solid red;")
            error_flag=True

        if error_flag:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Input Error",
                text="Please correct highlighted fields."
            )
            return

        if port:
            rtsp_link = f"rtsp://{username}:{password}@{ip_address}:{port}/profile3/media.smp"
        else:
            rtsp_link = f"rtsp://{username}:{password}@{ip_address}/profile3/media.smp"

        # Quick check with ffmpeg
        if not self.test_rtsp_connection(rtsp_link):
            self.show_message(
                icon=QMessageBox.Critical,
                title="Connection Error",
                text="RTSP connection failed!\nCheck IP, Port, Username, Password."
            )
            return

        # Check for duplicates based on username, password, and IP
        self.cursor.execute("""
            SELECT COUNT(*) FROM cameras 
            WHERE username = ? AND password = ? AND ip_address = ? AND port = ?
        """, (username, password, ip_address, port))
        exists = self.cursor.fetchone()[0]

        if exists:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Duplicate Entry",
                text="Camera with the same username, password, IP and port already exists."
            )
            return

        # Insert into DB
        try:
            self.cursor.execute("""
                INSERT INTO cameras (username, password, ip_address, port, rtsp_link)
                VALUES (?, ?, ?, ?, ?)
            """, (username, password, ip_address, port, rtsp_link))
            self.conn.commit()
        except Exception as e:
            logging.error(f"Database Error: {e}")
            self.show_message(
                icon=QMessageBox.Critical,
                title="Database Error",
                text=f"Could not save camera.\n{e}"
            )
            return

        self.username_entry.clear()
        self.password_entry.clear()
        self.ip_entry.clear()
        self.port_entry.clear()

        row_index = self.camera_table.rowCount()
        self.addCameraToTable((username,ip_address,port,rtsp_link), row_index)

    def loadCamerasFromDatabase(self):
        try:
            self.cursor.execute("SELECT username, ip_address, port, rtsp_link FROM cameras")
            rows = self.cursor.fetchall()
            for i, row_data in enumerate(rows):
               self.addCameraToTable(row_data, i)
            for row in range(self.camera_table.rowCount()):
                widget = self.camera_table.cellWidget(row, 4)
                if widget: 
                    cb = widget.layout().itemAt(1).widget()
                    cb.setEnabled(True)
                    cb.setToolTip("Start/Stop live stream")

            # Update "Select All" checkbox state based only on enabled checkboxes
            all_checked = True
            for r in range(self.camera_table.rowCount()):
                widget = self.camera_table.cellWidget(r, 4)
                if widget:
                    cb = widget.layout().itemAt(1).widget()
                    if cb.isEnabled() and not cb.isChecked():
                        all_checked = False
                        break
            self.select_all_live_checkbox.blockSignals(True)
            self.select_all_live_checkbox.setChecked(all_checked)
            self.select_all_live_checkbox.blockSignals(False)

        except Exception as e:
            self.show_message(
                icon=QMessageBox.Critical,
                title="Database Error",
                text=f"Failed to load cameras.\n{e}"
            )
     

    def addCameraToTable(self, row_data, row_index):
        self.camera_table.insertRow(row_index)
        for col, val in enumerate(row_data):
            self.camera_table.setItem(row_index, col, QTableWidgetItem(val))

        camera_id = row_index

        # LIVE
        live_checkbox = QCheckBox()
        if camera_id in self.camera_threads and self.camera_threads[camera_id].isRunning():
            live_checkbox.setChecked(True)
        live_checkbox.stateChanged.connect(lambda state, r=row_index: self.handle_live_checkbox_change(state, r))

        box_layout = QHBoxLayout()
        box_layout.addStretch()
        box_layout.addWidget(live_checkbox)
        box_layout.addStretch()
        box_widget = QWidget()
        box_widget.setLayout(box_layout)
        self.camera_table.setCellWidget(row_index, 4, box_widget)

        # DELETE
        del_button = QPushButton()
        del_button.setIcon(QIcon("icons/delete.png"))
        del_button.setIconSize(QPixmap("icons/delete.png").size())
        del_button.setStyleSheet("""
            QPushButton {
                background-color: transparent; 
                color: #FFFBFA; 
                font-weight: bold; 
                border: none;
                padding: 5px 10px; 
            }
        """)
        del_button.clicked.connect(lambda _, r=row_index: self.deleteCameraRow(r))

        del_layout = QHBoxLayout()
        del_layout.addStretch()
        del_layout.addWidget(del_button)
        del_layout.addStretch()
        del_widget = QWidget()
        del_widget.setLayout(del_layout)
        self.camera_table.setCellWidget(row_index, 5, del_widget)

    def test_rtsp_connection(self, rtsp_url):
        try:
            cmd = [
                "ffmpeg","-rtsp_transport","tcp","-i",rtsp_url,
                "-t","3",
                "-f","null","-"
            ]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
            return (proc.returncode == 0)
        except Exception as e:
            logging.error(f"RTSP test exception: {e}")
            return False
    
    def get_current_live_count(self):
        """Return the number of currently running (live) camera threads."""
        return sum(1 for t in self.camera_threads.values() if t.isRunning())

    def toggleLive(self, state, row):
        if not self.server_hosted:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Server Not Hosted",
                text="Please host the server first."
            )
            item_widget = self.camera_table.cellWidget(row,4)
            if item_widget:
                cb = item_widget.layout().itemAt(1).widget()
                cb.setChecked(False)
            return

        if state == Qt.Checked:
            # RESTRICTION LOGIC: Count live before activating a new one
            live_count = self.get_current_live_count()
            if live_count >= self.max_channels:
                self.show_message(
                    icon=QMessageBox.Warning,
                    title="Channel Limit",
                    text=f"You can only have {self.max_channels} cameras live at once."
                )
                # Untick the checkbox (since we can't allow this one)
                item_widget = self.camera_table.cellWidget(row, 4)
                if item_widget:
                    cb = item_widget.layout().itemAt(1).widget()
                    cb.blockSignals(True)
                    cb.setChecked(False)
                    cb.blockSignals(False)
                return


        rtsp_item = self.camera_table.item(row, 3)
        if not rtsp_item:
            self.show_message(
                icon=QMessageBox.Critical,
                title="Error",
                text=f"No RTSP link found for row {row}."
            )
            return

        rtsp_link = rtsp_item.text()
        ip_item = self.camera_table.item(row, 1)
        port_item= self.camera_table.item(row, 2)
        ip_txt  = ip_item.text().strip() if ip_item else ""
        port_txt= port_item.text().strip() if port_item else ""

        if state == Qt.Checked:
            selected_models[row] = None
            self.startLiveStream(row, rtsp_link)
            self.live_camera_info[row] = (ip_txt, port_txt)
            self.added_cameras.add(row)
        else:
            selected_models[row] = None
            self.stopLiveStream(row)
            self.live_camera_info.pop(row, None)

        self.updateGridLayout()

    def toggle_all_camera_streams(self, state):
        if not self.server_hosted:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Server Not Hosted",
                text="Please host the server first."
            )
            self.select_all_live_checkbox.blockSignals(True)
            self.select_all_live_checkbox.setChecked(False)
            self.select_all_live_checkbox.blockSignals(False)
            return

        row_count = self.camera_table.rowCount()
        if row_count == 0:
            return
        
        live_count = self.get_current_live_count()
        allowed_to_activate = self.max_channels - live_count

        # 🛡️ Early exit if all checkboxes are already in the desired state
        already_in_desired_state = True
        for row in range(row_count):
            live_widget = self.camera_table.cellWidget(row, 4)
            if not live_widget:
                continue

            checkbox = live_widget.layout().itemAt(1).widget()
            if checkbox and checkbox.isChecked() != (state == Qt.Checked):
                already_in_desired_state = False
                break

        if already_in_desired_state:
            return  # Avoid re-toggling and progress bar

        action_label = "Activating" if state == Qt.Checked else "Deactivating"

        # Create frameless progress dialog
        progress = QProgressDialog("", None, 0, row_count, self)
        progress.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        progress.setWindowModality(Qt.ApplicationModal)
        progress.setAutoClose(False)
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)

        progress.setStyleSheet("""
            QProgressDialog {
                background-color: #131212;
                border: 2px solid #FFFBFA;
                border-radius: 2px;
                color: #FFFBFA;
                padding: 20px;
            }
            QLabel {
                background-color: transparent;
                color: #FFFBFA;
                font-size: 18px;
                font-weight: bold;
                padding-bottom: 10px;
            }
            QProgressBar {
                border: 2px solid #F45723;         
                border-radius: 8px;
                background-color: #FFFBFA;       
                text-align: center;
                font-size: 14px;
                font-weight: bold;
                color: #131342;                   
                height: 20px;
            }
            QProgressBar::chunk {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );                              
                border-radius: 7px;
            }
        """)

        label = QLabel(f"{action_label} all cameras...")
        label.setAlignment(Qt.AlignCenter)
        progress.setLabel(label)
        QApplication.processEvents()

        activated = 0
        for row in range(row_count):
            live_widget = self.camera_table.cellWidget(row, 4)
            if not live_widget:
                continue

            checkbox = live_widget.layout().itemAt(1).widget()
            if checkbox:
                checkbox.blockSignals(True)
                # Only turn ON up to allowed amount (or turn off all if unchecking)
                if state == Qt.Checked:
                    if activated < self.max_channels:
                        if not checkbox.isChecked():
                            checkbox.setChecked(True)
                            activated += 1
                            self.toggleLive(Qt.Checked, row)
                    else:
                        # Prevent extra from being activated
                        checkbox.setChecked(False)
                else:  # Turn all off if deactivating
                    if checkbox.isChecked():
                        checkbox.setChecked(False)
                        self.toggleLive(Qt.Unchecked, row)
                checkbox.blockSignals(False)
                QApplication.processEvents()

            progress.setValue(row + 1)
            QApplication.processEvents()

        progress.close()
                
    def handle_live_checkbox_change(self, state, row):
        self.toggleLive(state, row)

        # Check if all are now checked
        all_checked = True
        for r in range(self.camera_table.rowCount()):
            widget = self.camera_table.cellWidget(r, 4)
            if widget:
                cb = widget.layout().itemAt(1).widget()
                if not cb.isChecked():
                    all_checked = False
                    break

        # Only update and trigger checkbox if the state actually needs to change
        previous_state = self.select_all_live_checkbox.isChecked()
        if previous_state != all_checked:
            self.select_all_live_checkbox.blockSignals(True)
            self.select_all_live_checkbox.setChecked(all_checked)
            self.select_all_live_checkbox.blockSignals(False)

    def startLiveStream(self, camera_id, rtsp_link):
        try:
            # Step 1: Stop existing thread if it's already running for this camera
            if camera_id in self.camera_threads:
                logging.info(f"Camera {camera_id}: Existing stream found. Stopping before restart.")
                self.stopLiveStream(camera_id)
                QThread.msleep(200)  # Allow time for cleanup

            # Step 2: Create and start new CameraThread
            logging.info(f"Camera {camera_id}: Starting new stream - {rtsp_link}")
            thread = CameraThread(rtsp_link, camera_id)
            thread.parent_app = self  # <-- This gives CameraThread access to MainApp.db_helper
            self.camera_threads[camera_id] = thread

            # Connect the new signal to your db_helper
            thread.camera_event_occurred.connect( 
                lambda cid, typ, cnt: self.db_helper.insert_camera_event(cid, typ, cnt)
            )

            # Step 3: Connect signals
            thread.update_frame.connect(self.displayFrame)
            thread.update_count.connect(self.updateCount)
            thread.status_signal.connect(self.updateCameraStatus)

            self.db_helper.insert_camera_event(camera_id, 'Start', 0)

            # Step 4: Start thread
            thread.start()
        except Exception as e:
            logging.error(f"Camera {camera_id}: Failed to start stream - {e}")
            self.show_message(
                icon=QMessageBox.Critical,
                title="Stream Error",
                text=f"Could not start live stream.\n{e}"
            )
    
    def get_camera_event_history(self, camera_id, event_type=None):
        return self.db_helper.get_camera_event_history(camera_id, event_type)

    def stopLiveStream(self, camera_id):
        try:
            if camera_id not in self.camera_threads:
                QMessageBox.information(
                    self, "Stream Not Running",
                    f"No live stream is active for camera at row {camera_id}."
                )
                return

            removed_camera_occupancy = self.camera_threads[camera_id].local_occupancy
            total_occupancy = int(self.occupancy_label.text().split(":")[1].strip()) - removed_camera_occupancy
            self.occupancy_label.setText(f"Occupancy: {max(total_occupancy, 0)}")

            logging.info(f"Camera {camera_id}: Stream stopped by server.")

            # Mark for removal so the client receives 'remove_camera'
            self.removed_cameras.add(camera_id)

            thread = self.camera_threads.pop(camera_id)
            thread.stop()
            thread.wait()
            
            self.updateGridLayout()

            self.db_helper.insert_camera_event(camera_id, 'Stop', len(self.camera_threads[camera_id].counter_enter))


        except Exception as e:
            msg = QMessageBox(self)
            msg.setIcon(QMessageBox.Critical)
            msg.setWindowTitle("Stream Stop Error")
            msg.setText(f"Failed to stop live stream for camera at row {camera_id}.")
            msg.setInformativeText(f"Details: {e}")
            msg.setStyleSheet("""
            QMessageBox {
                background-color: #131212  
                border: 2px solid #FFFBFA;               
                border-radius: 12px;
            }
            QLabel {
                color: #FFFBFA;                          
                font-size: 16px;
                font-weight: bold;
            }
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                font-weight: bold;
                font-size: 14px;
                padding: 6px 16px;
                border-radius: 8px;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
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
            msg.exec_()

    def deleteCameraRow(self, row):
        try:
            rtsp_item = self.camera_table.item(row, 3)
            if not rtsp_item:
                raise ValueError(f"No RTSP link in row {row}.")
            rtsp_link = rtsp_item.text()

            # Ask for confirmation
            reply = self.show_message(
                icon=QMessageBox.Question,
                title="Confirm Delete",
                text="Are you sure you want to delete this camera entry?",
                buttons=(QMessageBox.Yes | QMessageBox.No)
            )
            if reply == QMessageBox.No:
                return
            
            # Stop stream if it's running
            for cam_id, thread in self.camera_threads.items():
                if thread.rtsp_link == rtsp_link:
                    self.stopLiveStream(cam_id)
                    break

            self.cursor.execute("DELETE FROM cameras WHERE rtsp_link = ?", (rtsp_link,))
            self.conn.commit()
            self.camera_table.removeRow(row)
            self.show_message(
                icon=QMessageBox.Information,
                title="Deleted",
                text="Camera details deleted successfully!"
            )
        except Exception as e:
            self.show_message(
                icon=QMessageBox.Critical,
                title="Error",
                text=f"Cannot delete camera.\n{e}"
            )

    # ------------------------------------------------------------------------
    # EVENT LOG DIALOG
    # ------------------------------------------------------------------------
    def open_event_log_dialog(self):
        try:
            base_dir = os.path.join(os.getcwd(), "stream_logs")
            if not os.path.exists(base_dir):
                self.show_message(QMessageBox.Warning, "No Logs Found", "No stream logs directory found.")
                return

            date_folders = sorted([
                d for d in os.listdir(base_dir)
                if os.path.isdir(os.path.join(base_dir, d))
            ], reverse=True)

            if not date_folders:
                self.show_message(QMessageBox.Warning, "No Logs", "No log folders found.")
                return

            dlg = QDialog(self)
            dlg.setWindowTitle("Event Log Viewer")
            dlg.setFixedSize(500, 400)
            dlg.setStyleSheet("background-color: #131212; color: #FFFBFA; border-radius: 16px;")
            dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)

            layout = QVBoxLayout(dlg)

            heading = QLabel("Select a date to view logs")
            heading.setAlignment(Qt.AlignCenter)
            heading.setStyleSheet("font-size: 18px; font-weight: bold; color: #FFFBFA;")
            layout.addWidget(heading)

            self.event_tree = QTreeWidget(dlg)
            self.event_tree.setHeaderLabels(["Date"])
            self.event_tree.setStyleSheet("""
                QTreeWidget {
                    background-color: #201B1B; 
                    color: #FFFBFA;
                    border-radius: 8px;
                }
                QHeaderView::section {
                    background-color: #F45723;
                    color: #FFFBFA;
                    font-weight: bold;
                    font-size: 16px;
                    border: none;
                }
            """)
            self.event_tree.header().setStretchLastSection(True)
            layout.addWidget(self.event_tree)

            # Add date folders as items
            for date in date_folders:
                item = QTreeWidgetItem([date])
                self.event_tree.addTopLevelItem(item)

            self.event_tree.itemClicked.connect(lambda item, _: self.load_event_log(item.text(0)))

            close_btn = QPushButton("Close")
            close_btn.setFixedSize(100, 30)
            close_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)

                );
                color: #FFFBFA;
                border: 1px solid #FFFBFA;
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
            layout.addWidget(close_btn, alignment=Qt.AlignCenter)

            dlg.exec_()

        except Exception as e:
            logging.error(f"Failed to open event log dialog: {e}")
            self.show_message(QMessageBox.Critical, "Error", f"Could not open stream logs.\n{e}")

    def load_event_log(self, date_str):
        log_path = os.path.join(os.getcwd(), "stream_logs", date_str, "stream_log.log")
        if not os.path.exists(log_path):
            self.show_message(QMessageBox.Warning, "Log File Not Found", f"No stream log found for {date_str}")
            return

        try:
            with open(log_path, "r", encoding="utf-8") as f:
                log_content = f.read()

            dlg = QDialog(self)
            dlg.setWindowTitle(f"Stream Log - {date_str}")
            dlg.setMinimumSize(800, 500)
            dlg.setStyleSheet("background-color: #131212; color: #FFFBFA;")

            layout = QVBoxLayout(dlg)

            heading = QLabel(f"Stream Log for {date_str}")
            heading.setStyleSheet("font-weight: bold; font-size: 18px; color: #FFFBFA;")
            heading.setAlignment(Qt.AlignCenter)
            layout.addWidget(heading)

            text_area = QTextEdit()
            text_area.setReadOnly(True)
            text_area.setStyleSheet("background-color: #131212; color: #FFFBFA; font-family: Consolas; font-size: 14px;")
            text_area.setText(log_content)
            layout.addWidget(text_area)

            # Button layout
            btn_layout = QHBoxLayout()
            btn_layout.addStretch()

            refresh_btn = QPushButton("Refresh")
            refresh_btn.setFixedSize(100, 30)
            refresh_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 1px solid #FFFBFA;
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
            refresh_btn.clicked.connect(lambda: self._refresh_log_view(text_area, log_path))
            btn_layout.addWidget(refresh_btn)

            close_btn = QPushButton("Close")
            close_btn.setFixedSize(100, 30)
            close_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 1px solid #FFFBFA;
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

        except Exception as e:
            logging.error(f"Error reading log for {date_str}: {e}")
            self.show_message(QMessageBox.Critical, "Error", f"Could not read log for {date_str}\n{e}")
    
    def _refresh_log_view(self, text_area, log_path):
        try:
            if not os.path.exists(log_path):
                text_area.setPlainText("Log file not found.")
                return
            with open(log_path, 'r', encoding='utf-8') as f:
                log_content = f.read()
                text_area.setPlainText(log_content)
        except Exception as e:
            logging.error(f"Error refreshing stream log: {e}")
            text_area.setPlainText(f"Error reading log:\n{e}")

    # ------------------------------------------------------------------------
    # SETTINGS DIALOG
    # ------------------------------------------------------------------------
    def open_settings_dialog(self):
        if not self.server_hosted:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Server Not Hosted",
                text="Please host the server first."
            )
            return

        settings_dialog = QDialog(self)
        settings_dialog.setWindowTitle("SETTINGS")
        settings_dialog.setFixedSize(800, 400)
        settings_dialog.setWindowIcon(QIcon("icons/setting_press.png"))
        settings_dialog.setWindowFlags(settings_dialog.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        settings_dialog.setStyleSheet("background-color: #131212; color: #FFFBFA; border-radius: 16px;")

        vlayout = QVBoxLayout(settings_dialog)

        heading_label = QLabel("LIVE CAMERA SETTINGS", settings_dialog)
        heading_label.setStyleSheet("font-weight: bold; font-size: 20px; color: #FFFBFA;")
        heading_label.setAlignment(Qt.AlignCenter)
        vlayout.addWidget(heading_label)

        self.settings_table = QTableWidget(settings_dialog)
        self.settings_table.setColumnCount(6)  # Was 5, now 6
        self.settings_table.verticalHeader().setDefaultSectionSize(50)
        self.settings_table.verticalHeader().setVisible(False)
        self.settings_table.setHorizontalHeaderLabels(["IP", "Port", "Person", "Head", "Reset", "Mask"])
        self.settings_table.horizontalHeader().setStyleSheet("""
            QHeaderView::section {
                background-color: #F45723;
                color: #FFFBFA;
                font-weight: bold;
                font-size: 20px;
            }
            QTableCornerButton::section {
                background-color: #F45723;
                border: none;
            }
        """)
        self.settings_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.settings_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.settings_table.setStyleSheet("background-color: #131212; color: #FFFBFA; border-radius: 8px;")

        # Add Select All checkboxes aligned to the right
        select_all_layout = QHBoxLayout()
        select_all_layout.addStretch()

        self.select_all_person_cb = QCheckBox("Select All: Person")
        self.select_all_person_cb.setStyleSheet("font-weight:bold; color: #FFFBFA; font-size:14px;")
        self.select_all_person_cb.stateChanged.connect(lambda state: self.toggle_all_models(state, "person"))
        select_all_layout.addWidget(self.select_all_person_cb)

        self.select_all_head_cb = QCheckBox("Select All: Head")
        self.select_all_head_cb.setStyleSheet("font-weight:bold; color: #FFFBFA; font-size:14px;")
        self.select_all_head_cb.stateChanged.connect(lambda state: self.toggle_all_models(state, "head"))
        select_all_layout.addWidget(self.select_all_head_cb)

        vlayout.addLayout(select_all_layout)
        vlayout.addWidget(self.settings_table)

        self.populate_settings_table()
        settings_dialog.exec_()

    def populate_settings_table(self):
        self.settings_table.setRowCount(0)

        for cam_id, thread in self.camera_threads.items():
            if not thread.isRunning():
                continue

            ip_str, port_str = self.live_camera_info.get(cam_id, ("", ""))
            row_idx = self.settings_table.rowCount()
            self.settings_table.insertRow(row_idx)

            ip_item = QTableWidgetItem(ip_str)
            self.settings_table.setItem(row_idx, 0, ip_item)

            port_item = QTableWidgetItem(port_str)
            self.settings_table.setItem(row_idx, 1, port_item)

            # ----------------------------
            # Person checkbox
            person_checkbox = QCheckBox()
            person_checkbox.setFixedSize(20, 20)
            if selected_models.get(cam_id) == "person":
                person_checkbox.setChecked(True)
            person_checkbox.stateChanged.connect(lambda state, cid=cam_id, m="person": self.updateModelSelection(cid, m))

            p_layout = QHBoxLayout()
            p_layout.addStretch()
            p_layout.addWidget(person_checkbox)
            p_layout.addStretch()
            p_widget = QWidget()
            p_widget.setLayout(p_layout)
            self.settings_table.setCellWidget(row_idx, 2, p_widget)

            # ----------------------------
            # Head checkbox
            head_checkbox = QCheckBox()
            head_checkbox.setFixedSize(20, 20)
            if selected_models.get(cam_id) == "head":
                head_checkbox.setChecked(True)
            head_checkbox.stateChanged.connect(lambda state, cid=cam_id, m="head": self.updateModelSelection(cid, m))

            h_layout = QHBoxLayout()
            h_layout.addStretch()
            h_layout.addWidget(head_checkbox)
            h_layout.addStretch()
            h_widget = QWidget()
            h_widget.setLayout(h_layout)
            self.settings_table.setCellWidget(row_idx, 3, h_widget)

            # ----------------------------
            # Reset button
            reset_btn = QPushButton()
            reset_btn.setIcon(QIcon("icons/reset.png"))
            reset_btn.setIconSize(QSize(30, 30))
            reset_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 1px solid #FFFBFA;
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
            reset_btn.clicked.connect(lambda _, cid=cam_id: self.resetCameraCount(cid))

            r_layout = QHBoxLayout()
            r_layout.addStretch()
            r_layout.addWidget(reset_btn)
            r_layout.addStretch()
            r_widget = QWidget()
            r_widget.setLayout(r_layout)
            self.settings_table.setCellWidget(row_idx, 4, r_widget)

            # After 'Reset' button code in populate_settings_table
            mask_btn = QPushButton("Mask")
            mask_btn.setStyleSheet("""
                QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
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

            mask_btn.setFixedSize(55, 30)
            mask_btn.clicked.connect(lambda _, cid=cam_id: self.open_mask_editor(cid))
            mask_layout = QHBoxLayout()
            mask_layout.addStretch()
            mask_layout.addWidget(mask_btn)
            mask_layout.addStretch()
            mask_widget = QWidget()
            mask_widget.setLayout(mask_layout)
            self.settings_table.setCellWidget(row_idx, 5, mask_widget)

        # ----------------------------
        # Sync "Select All" checkboxes
        any_camera = False
        all_person = True
        all_head = True

        for cam_id, thread in self.camera_threads.items():
            if not thread.isRunning():
                continue
            any_camera = True
            model = selected_models.get(cam_id)
            if model != "person":
                all_person = False
            if model != "head":
                all_head = False

        if hasattr(self, 'select_all_person_cb'):
            self.select_all_person_cb.blockSignals(True)
            self.select_all_person_cb.setChecked(all_person if any_camera else False)
            self.select_all_person_cb.blockSignals(False)

        if hasattr(self, 'select_all_head_cb'):
            self.select_all_head_cb.blockSignals(True)
            self.select_all_head_cb.setChecked(all_head if any_camera else False)
            self.select_all_head_cb.blockSignals(False)

    def open_mask_editor(self, cam_id):
    # Get last frame for that camera as QImage
        frame = self.last_frames.get(cam_id)
        if frame is None:
           self.show_message(QMessageBox.Information, "No Frame", "No live frame for this camera.")
           return
        rgb_img = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb_img.shape
        qimg = QImage(rgb_img.data, w, h, ch * w, QImage.Format_RGB888)
        polygons = camera_masks.get(cam_id, [])
        style = camera_mask_styles.get(cam_id, ("blur", 31))
        dlg = MaskEditorWidget(cam_id, qimg, pre_polygons=[p.copy() for p in polygons], prev_style=style, parent=self)
        if dlg.exec_() == QDialog.Accepted:
            camera_masks[cam_id] = dlg.get_polygons()
            camera_mask_styles[cam_id] = dlg.get_mask_style()
            save_all_masks()
            

    def toggle_all_models(self, state, model_type):
        if not self.server_hosted:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Server Not Hosted",
                text="Please host the server first."
            )
            # Reset checkbox to false safely
            if model_type == "person":
                self.select_all_person_cb.blockSignals(True)
                self.select_all_person_cb.setChecked(False)
                self.select_all_person_cb.blockSignals(False)
            else:
                self.select_all_head_cb.blockSignals(True)
                self.select_all_head_cb.setChecked(False)
                self.select_all_head_cb.blockSignals(False)
            return

        if state == Qt.Checked:
            warned = False
            for cam_id, thread in self.camera_threads.items():
                if not thread.isRunning():
                    continue
                if cam_id not in camera_lines or camera_lines[cam_id] is None:
                    if not warned:
                        self.show_message(
                            icon=QMessageBox.Warning,
                            title="Draw Line First",
                            text="Make sure all STREAMING CAMERAS have LINE drawn."
                        )
                        warned = True
                    continue

                selected_models[cam_id] = model_type
                thread.selected_model = model_type
                logging.info(f"Camera {cam_id}: Model '{model_type}' selected via Select-All.")

            # Deselect the other select-all box
            if model_type == "person":
                self.select_all_head_cb.blockSignals(True)
                self.select_all_head_cb.setChecked(False)
                self.select_all_head_cb.blockSignals(False)
            else:
                self.select_all_person_cb.blockSignals(True)
                self.select_all_person_cb.setChecked(False)
                self.select_all_person_cb.blockSignals(False)

        else:
            # UNCHECKED: remove the model from all cameras using this model
            for cam_id, thread in self.camera_threads.items():
                if not thread.isRunning():
                    continue
                if selected_models.get(cam_id) == model_type:
                    selected_models[cam_id] = None
                    thread.selected_model = None

        self.populate_settings_table()
    
    def updateModelSelection(self, cam_id, model_type):
        if cam_id not in self.camera_threads:
            return
        thread = self.camera_threads[cam_id]
        if not thread.isRunning():
            return

        # Find matching row in the table
        ip_str, port_str = self.live_camera_info.get(cam_id, ("",""))
        row_found = None
        for r in range(self.settings_table.rowCount()):
            row_ip = self.settings_table.item(r, 0).text()
            row_port = self.settings_table.item(r, 1).text()
            if row_ip == ip_str and row_port == port_str:
                row_found = r
                break
        if row_found is None:
            return

        person_widget = self.settings_table.cellWidget(row_found, 2)
        head_widget   = self.settings_table.cellWidget(row_found, 3)
        if not person_widget or not head_widget:
            return

        person_checkbox = person_widget.layout().itemAt(1).widget()
        head_checkbox   = head_widget.layout().itemAt(1).widget()

        # Only show the "draw line" warning IF the user is checking (setChecked(True)) 
        # and no line is drawn for that cam_id
        if model_type == "person":
            if person_checkbox.isChecked():  # user just checked the "person" box
                # now check for line
                if cam_id not in camera_lines or camera_lines[cam_id] is None:
                    self.show_message(
                        icon=QMessageBox.Warning,
                        title="Draw Line First",
                        text="Please draw a line first before selecting a model."
                    )
                    # revert the check
                    person_checkbox.setChecked(False)
                    return
                else:
                    # if line is okay, uncheck head and update selected model
                    head_checkbox.setChecked(False)
                    selected_models[cam_id] = "person"
            else:
                # user unchecked the person box
                # only clear selected_model if head is also unchecked
                if not head_checkbox.isChecked():
                    selected_models[cam_id] = None

        elif model_type == "head":
            if head_checkbox.isChecked():  # user just checked the "head" box
                # now check for line
                if cam_id not in camera_lines or camera_lines[cam_id] is None:
                    self.show_message(
                        icon=QMessageBox.Warning,
                        title="Draw Line First",
                        text="Please draw a line first before selecting a model."
                    )
                    # revert the check
                    head_checkbox.setChecked(False)
                    return
                else:
                    person_checkbox.setChecked(False)
                    selected_models[cam_id] = "head"
            else:
                # user unchecked the head box
                if not person_checkbox.isChecked():
                    selected_models[cam_id] = None

        # reflect the updated model in the camera thread
        self.camera_threads[cam_id].selected_model = selected_models.get(cam_id, None)
        logging.info(f"Camera {cam_id}: Model updated -> {self.camera_threads[cam_id].selected_model}")


    def resetCameraCount(self, cam_id):
        if cam_id not in self.camera_threads:
            self.show_message(
                icon=QMessageBox.Information,
                title="No Live Stream",
                text="Camera is not streaming."
            )
            return
        thread = self.camera_threads[cam_id]
        thread.counter_enter.clear()
        thread.counter_out.clear()
        thread.local_occupancy = 0

        if cam_id in self.in_labels:
            self.in_labels[cam_id].setText("In: 0")
        if cam_id in self.out_labels:
            self.out_labels[cam_id].setText("Out: 0")
        
        self.db_helper.insert_camera_event(cam_id, 'Reset', 0)
        total_occ = sum(t.local_occupancy for t in self.camera_threads.values())
        self.occupancy_label.setText(f"Occupancy: {total_occ}")

        if hasattr(self, 'tcp_sender'):
            self.tcp_sender.send_occupancy(total_occ)

        logging.info(f"Camera {cam_id}: Counts reset to 0.")


    def open_user_manager_dialog(self):
        if not getattr(self, 'is_admin', False):
            self.show_message(
                icon=QMessageBox.Warning,
                title="Access Denied",
                text="Only admin users can access the User Manager."
            )
            return
        
        dlg = QDialog(self)
        dlg.setWindowTitle("User Management")
        dlg.setWindowIcon(QIcon("icons/user_manage_press.png"))
        dlg.setFixedSize(650, 400)
        dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        dlg.setStyleSheet("""
            QDialog {
                background-color: #131212;
                border-radius: 16px;
                color: #FFFBFA;
            }
            QTableWidget {
                background-color: #131212;
                color: #FFFBFA;
                font-size: 14px;
                border: none;
                gridline-color: #FF9664;
            }
            QHeaderView::section {
                background-color: #F45723;
                color: #FFFBFA;
                font-weight: bold;
                font-size: 16px;
                padding: 6px;
                border: none;
            }
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
                border: 1px solid #FFFBFA;
                border-radius: 8px;
                font-size: 14px;
                min-width: 100px;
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

        layout = QVBoxLayout(dlg)

        self.user_table = QTableWidget(dlg)
        self.user_table.setColumnCount(3)
        self.user_table.setHorizontalHeaderLabels(["Username", "Edit", "Delete"])
        self.user_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.user_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        layout.addWidget(self.user_table)

        add_btn = QPushButton("Create User", dlg)
        add_btn.setObjectName("createUserBtn")
        add_btn.clicked.connect(partial(self.show_user_edit_dialog, None))
        layout.addWidget(add_btn, alignment=Qt.AlignRight)

        self.refresh_users_table()
        dlg.exec_()


    def refresh_users_table(self):      
        logging.info("[USERMGMT] Refreshing users table.")
        self.user_table.setRowCount(0)
        self.cursor.execute("SELECT id, username FROM users")
        for row_idx, (uid, username) in enumerate(self.cursor.fetchall()):
            self.user_table.insertRow(row_idx)
            # Only Username in column 0
            self.user_table.setItem(row_idx, 0, QTableWidgetItem(username))

            edit_btn = QPushButton("Edit")
            edit_btn.setObjectName("editBtn")
            edit_btn.clicked.connect(partial(self.show_user_edit_dialog, uid))
            self.user_table.setCellWidget(row_idx, 1, edit_btn)

            del_btn = QPushButton("Delete")
            del_btn.setObjectName("delBtn")
            del_btn.clicked.connect(partial(self.delete_user, uid, username))
            self.user_table.setCellWidget(row_idx, 2, del_btn)

        # Hide left-hand row numbers
        self.user_table.verticalHeader().setVisible(False)
        logging.info("[USERMGMT] Users table loaded.")


    def show_user_edit_dialog(self, user_id):
        is_edit = user_id is not None
        dlg = QDialog(self)
        dlg.setWindowTitle("Edit User" if is_edit else "Create User")
        dlg.setFixedSize(400, 240)
        dlg.setStyleSheet("""
        QDialog {
            background-color: #131212;
            border-radius: 16px;
            color: #FFFBFA;
        }
        QLabel {
            font-size: 14px;
            font-weight: 600;
            color: #FFFBFA;
        }
        QLineEdit {
            border: 2px solid #F45723;
            border-radius: 8px;
            padding: 6px 8px;
            background: #FFFBFA;
            color: #131342;
            font-size: 14px;
        }
        QLineEdit:focus {
            border: 2px solid #FF9664;
            background: #FFF2EE;
            color: #131212;
        }
        QCheckBox {
            font-size: 14px;
            font-weight: 600;
            color: #FFFBFA;
            background: transparent;
        }
        QPushButton {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 150, 100, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            border: 1px solid #FFFBFA;
            border-radius: 8px;
            font-size: 15px;
            min-width: 80px;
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

        layout = QFormLayout(dlg)
        username = QLineEdit()
        password = QLineEdit()
        password.setEchoMode(QLineEdit.Password)
        is_admin_cb = QCheckBox("Is Admin?")
        is_admin_cb.setChecked(False)

        if is_edit:
            self.cursor.execute("SELECT username, is_admin FROM users WHERE id=?", (user_id,))
            row = self.cursor.fetchone()
            if not row:
                self.show_message(QMessageBox.Warning, "Error", "User not found")
                return
            username.setText(row[0])
            username.setReadOnly(True)
            is_admin_cb.setChecked(bool(row[1]))

        # Username label
        username_label = QLabel("Username:")
        username_label.setStyleSheet("font-size: 15px; font-weight: 600; color: #FFFBFA;")
        layout.addRow(username_label, username)

        # Password label (with conditional text)
        password_label_text = "Password:" if not is_edit else "New Password:"
        password_label = QLabel(password_label_text)
        password_label.setStyleSheet("font-size: 15px; font-weight: 600; color: #FFFBFA;")
        layout.addRow(password_label, password)

        # is_admin checkbox label styling
        # Since QCheckBox shows its own label, we style the checkbox itself:
        is_admin_cb.setStyleSheet("font-size: 15px; font-weight: 600; color: #FFFBFA;")
        layout.addRow(is_admin_cb)


        save_btn = QPushButton("Update" if is_edit else "Create")
        if is_edit:
            save_btn.clicked.connect(lambda: self.edit_user(dlg, user_id, username, password, is_admin_cb))
        else:
            save_btn.clicked.connect(lambda: self.create_user(dlg, username, password, is_admin_cb))
        layout.addRow(save_btn)

        dlg.exec_()


    def create_user(self, dlg, username_widget, password_widget, is_admin_cb):
        uname = username_widget.text().strip()
        pwd = password_widget.text()
        is_admin = 1 if is_admin_cb.isChecked() else 0
        if not uname or not pwd:
            self.show_message(QMessageBox.Warning, "Incomplete", "Username and password required.")
            return
        try:
            self.cursor.execute(
                """
                INSERT INTO users (username, password_hash, hash_scheme, is_admin)
                VALUES (?, ?, 'argon2', ?)
                """,
                (uname, hash_password(pwd), is_admin)
            ) 
            self.conn.commit()
            self.refresh_users_table()
            self.show_message(
                icon=QMessageBox.Information,
                title="Success",
                text=f"User '{uname}' created successfully!"
            )
            dlg.accept()
        except sqlite3.IntegrityError:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Duplicate user",
                text="Username already exists."
            )
        except Exception as e:
            self.show_message(
                icon=QMessageBox.Critical,
                title="Error",
                text=f"An error occurred: {e}"
            )


    def edit_user(self, dlg, user_id, username_widget, password_widget, is_admin_cb):
        uname = username_widget.text().strip()
        pwd = password_widget.text()
        is_admin = 1 if is_admin_cb.isChecked() else 0
        if not uname:
            self.show_message(QMessageBox.Warning, "Incomplete", "Username is required.")
            return
        try:
            if pwd:  # Only update if password given
                self.cursor.execute(
                    """
                    UPDATE users
                    SET password_hash = ?, hash_scheme = 'argon2', is_admin = ?
                    WHERE id = ?
                    """,
                    (hash_password(pwd), is_admin, user_id)
                )
            else:
                self.cursor.execute(
                    "UPDATE users SET is_admin=? WHERE id=?",
                    (is_admin, user_id)
                )
            self.conn.commit()
            self.refresh_users_table()
            self.show_message(
                icon=QMessageBox.Information,
                title="Success",
                text=f"User updated for '{uname}'!"
            )
            dlg.accept()
        except Exception as e:
            self.show_message(
                icon=QMessageBox.Critical,
                title="Error",
                text=f"An error occurred: {e}"
            )


    def delete_user(self, user_id, username):
        if hasattr(self, 'logged_in_username') and username == self.logged_in_username:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Denied",
                text="You cannot delete the currently logged-in user."
            )
            return
        ret = self.show_message(
            icon=QMessageBox.Question,
            title="Confirm Delete",
            text=f"Delete user '{username}'?",
            buttons=(QMessageBox.Yes | QMessageBox.No)
        )
        if ret != QMessageBox.Yes:
            return
        try:
            self.cursor.execute("DELETE FROM users WHERE id=?", (user_id,))
            self.conn.commit()
            self.refresh_users_table()
            self.show_message(
                icon=QMessageBox.Information,
                title="Deleted",
                text="User deleted successfully!"
            )
        except Exception as e:
            self.show_message(
                icon=QMessageBox.Critical,
                title="Error",
                text=f"Could not delete user.\n{e}"
            )
  

    # ------------------------------------------------------------------------
    # GRID LAYOUT & FRAME DISPLAY
    # ------------------------------------------------------------------------
    def updateGridLayout(self):
        for i in reversed(range(self.grid_layout.count())):
            w = self.grid_layout.itemAt(i).widget()
            if w:
                w.setParent(None)
        self.grid_widgets.clear()
        self.in_labels.clear()
        self.out_labels.clear()
        n_streams = len(self.camera_threads)
        if n_streams==0:
            self.center_stack.setCurrentIndex(self.label_index)
            return
        cols = int(np.ceil(np.sqrt(n_streams)))
        rows = (n_streams + cols - 1)//cols

        live_ids = list(self.camera_threads.keys())
        if len(live_ids) == 0:
            self.center_stack.setCurrentIndex(self.label_index)
            return
        else:
            self.center_stack.setCurrentIndex(self.grid_index)            
        for idx, cid in enumerate(live_ids):
            r, c = divmod(idx, cols)
            label_obj = CameraStreamLabel(cid, self)
            label_obj.setText("Connecting...")
            label_obj.setAlignment(Qt.AlignCenter)
            label_obj.setStyleSheet(
            """
            color: #FFFBFA;  
            font-weight: bold;
            font-size: 18px;
            border: 2px solid #F45723; 
            background-color: #2C1D1D; 
            border-radius: 5px;
            """
        )
            label_obj.setScaledContents(True)
            self.grid_layout.addWidget(label_obj, r, c)

            overlay = QWidget(self)
            overlay.setStyleSheet(
            """
            background-color: rgba(19, 18, 18, 0.8);
            border-radius: 12px;
            padding: 6px 12px;
            """
        )
            overlay_layout = QVBoxLayout(overlay)
            overlay_layout.setContentsMargins(10,10,10,10)

            in_lbl = QLabel("In: 0", self)
            in_lbl.setStyleSheet("color:green; font-weight:bold; font-size:22px;")
            overlay_layout.addWidget(in_lbl)

            out_lbl = QLabel("Out: 0", self)
            out_lbl.setStyleSheet("color:red; font-weight:bold; font-size:22px;")
            overlay_layout.addWidget(out_lbl)

            self.grid_layout.addWidget(overlay, r, c, alignment=Qt.AlignTop|Qt.AlignLeft)
            self.grid_widgets[cid] = (label_obj, in_lbl, out_lbl)
            self.in_labels[cid] = in_lbl
            self.out_labels[cid]= out_lbl

    def displayFrame(self, cam_id, frames_dict):
        if cam_id not in self.grid_widgets:
            return
        label_obj,_,_ = self.grid_widgets[cam_id]
        frame_annot = frames_dict["annotated"].copy()
        frame_orig  = frames_dict["original"].copy()

        self.last_frames[cam_id] = frame_orig

        if label_obj.text() == "No Stream":
            label_obj.setText("")

        if cam_id in camera_lines and camera_lines[cam_id] is not None:
            x1,y1,x2,y2 = camera_lines[cam_id]
            cv2.line(frame_annot, (x1,y1), (x2,y2), (0,255,255),2)
            self.drawLineDirectionLabels(frame_annot, cam_id)

        rgb_img = cv2.cvtColor(frame_annot, cv2.COLOR_BGR2RGB)
        h,w,ch = rgb_img.shape
        bytespl = ch*w
        qimg = QImage(rgb_img.data, w,h, bytespl, QImage.Format_RGB888)
        pixmap= QPixmap.fromImage(qimg)
        label_obj.setPixmap(pixmap)
        label_obj.update()

    def drawLineDirectionLabels(self, frame, cam_id):
        if cam_id not in camera_lines or camera_lines[cam_id] is None:
            return
        x1,y1,x2,y2 = camera_lines[cam_id]
        cx,cy = (x1+x2)//2, (y1+y2)//2
        dx,dy = x2-x1, y2-y1
        normal = (-dy, dx)
        length = max(abs(normal[0]), abs(normal[1]))
        if length>0:
            normal = (normal[0]*30//length, normal[1]*30//length)
        in_pos  = (cx+normal[0], cy+normal[1])
        out_pos = (cx-normal[0], cy-normal[1])
        cv2.putText(frame,"Out", in_pos, cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,0,255),1, cv2.LINE_AA)
        cv2.putText(frame,"In",  out_pos, cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,255,0),1, cv2.LINE_AA)

    def updateCount(self, cam_id, in_count, out_count):
        if cam_id not in self.in_labels or cam_id not in self.out_labels:
            return
        self.in_labels[cam_id].setText(f"In: {in_count}")
        self.out_labels[cam_id].setText(f"Out: {out_count}")
        tot_occ = sum(t.local_occupancy for t in self.camera_threads.values())
        self.occupancy_label.setText(f"Occupancy: {tot_occ}") 
        # Push updated occupancy to PLC sender queue
        if hasattr(self, 'tcp_sender'):
            self.tcp_sender.send_occupancy(tot_occ)  # This logs and adds to queue

    def updateCameraStatus(self, cam_id, message):
        if cam_id in self.grid_widgets:
            lbl_obj,_,_ = self.grid_widgets[cam_id]  
            lbl_obj.setText(message)
            lbl_obj.setAlignment(Qt.AlignCenter)

    # ------------------------------------------------------------------------
    # LOGS DIALOG
    # ------------------------------------------------------------------------
    def open_logs_dialog(self):
        if not self.server_hosted:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Server Not Hosted",
                text="Please host the server first."
            )
            return

        from PyQt5.QtWidgets import QVBoxLayout, QGraphicsView, QGraphicsScene
        if hasattr(self,'logs_dialog') and self.logs_dialog:
            self.logs_dialog.close()

        self.logs_dialog = QDialog(self)
        self.logs_dialog.setWindowTitle("LOGS VIEWER")
        self.logs_dialog.setStyleSheet("background-color: #131212; border-radius: 16px;color: #FFFBFA;")
        self.logs_dialog.setFixedSize(1150,650)
        self.logs_dialog.setWindowFlags(self.logs_dialog.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self.logs_dialog)
        heading_label = QLabel("Photos Viewer...", self.logs_dialog)
        heading_label.setAlignment(Qt.AlignCenter)
        heading_label.setStyleSheet("font-weight: bold; font-size: 18px; color: #FFFBFA; margin-bottom: 12px; qproperty-alignment: 'AlignCenter';")
        layout.addWidget(heading_label)

        self.logs_tree = QTreeWidget(self.logs_dialog)
        self.logs_tree.setHeaderLabels(["Serial No.","In/Out","Timestamp","Image"])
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

        # Loading logs in a separate thread is optional; you can do it directly
        from PyQt5.QtCore import QThread, pyqtSignal
        class LoadLogsThread(QThread):
            logs_loaded = pyqtSignal(object)

            def run(self):
                logs_data = self.load_logs()
                self.logs_loaded.emit(logs_data)

            def load_logs(self):
                logs_data = {}
                log_base_dir = os.path.join(os.getcwd(), 'logs')
                if not os.path.exists(log_base_dir):
                    return logs_data

                from datetime import datetime
                for date_folder in sorted(os.listdir(log_base_dir)):
                    date_path = os.path.join(log_base_dir, date_folder)
                    if not os.path.isdir(date_path):
                        continue

                    logs_data[date_folder] = {}
                    for ip_folder in sorted(os.listdir(date_path)):
                        ip_path = os.path.join(date_path, ip_folder)
                        if not os.path.isdir(ip_path):
                            continue

                        logs_data[date_folder][ip_folder] = []
                        for image_name in sorted(os.listdir(ip_path)):
                            if not image_name.endswith((".jpg", ".png")):
                                continue
                            image_path = os.path.join(ip_path, image_name)
                            logs_data[date_folder][ip_folder].append(image_path)

                return logs_data

        self.logs_thread = LoadLogsThread()
        self.logs_thread.logs_loaded.connect(self.populate_logs)
        self.logs_thread.start()

        self.logs_tree.itemClicked.connect(self.show_zoomable_image)

        btn_layout = QHBoxLayout()
        layout.addLayout(btn_layout)

        clear_logs_button = QPushButton("CLEAR PHOTOS", self.logs_dialog)
        clear_logs_button.setFixedSize(150,30)
        clear_logs_button.setStyleSheet("""
            QPushButton {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 150, 100, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            border: 1px solid #FFFBFA;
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
        clear_logs_button.clicked.connect(lambda: self.clear_logs(self.logs_tree))
        btn_layout.addWidget(clear_logs_button)

        self.logs_dialog.exec_()

    def populate_logs(self, logs_data):
        if not hasattr(self,'logs_tree') or not self.logs_tree:
            logging.error("logs_tree not inited")
            return
        self.logs_tree.clear()
        all_items = []

        sorted_dates = sorted(logs_data.keys(), reverse=True)
        for date_fold in sorted_dates:
            date_item = QTreeWidgetItem([date_fold])
            self.logs_tree.addTopLevelItem(date_item)
            ip_logs = logs_data[date_fold]

            for ip_folder, images in ip_logs.items():
                ip_item = QTreeWidgetItem([ip_folder])
                date_item.addChild(ip_item)

                in_logs=[]
                out_logs=[]
                for img_path in images:
                    parts = img_path.split('_')
                    if len(parts)>=3:
                        ts_str = parts[-2] + "_" + parts[-1].split('.')[0]
                    else:
                        ts_str = os.path.basename(img_path)
                    in_out = "In" if "positive" in img_path else "Out"
                    if in_out=="In":
                        in_logs.append((ts_str, img_path))
                    else:
                        out_logs.append((ts_str, img_path))

                in_logs.sort(reverse=True, key=lambda x: x[0])
                out_logs.sort(reverse=True, key=lambda x: x[0])

                s_in,s_out =1,1
                for ts,imgp in in_logs:
                    row_item = QTreeWidgetItem([str(s_in),"In",ts,""])
                    ip_item.addChild(row_item)
                    all_items.append((row_item,imgp))
                    s_in+=1

                for ts,imgp in out_logs:
                    row_item = QTreeWidgetItem([str(s_out),"Out",ts,""])
                    ip_item.addChild(row_item)
                    all_items.append((row_item,imgp))
                    s_out+=1

        # Add thumbnails
        for row_item, imgp in all_items:
            lbl = QLabel()
            pm = QPixmap(imgp).scaled(350, 200, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            lbl.setPixmap(pm)
            self.logs_tree.setItemWidget(row_item, 3, lbl)

    def show_zoomable_image(self, item, column):
        if column!=3:
            return
        img_lbl = self.logs_tree.itemWidget(item,3)
        if not isinstance(img_lbl, QLabel):
            return 
        pixmap = img_lbl.pixmap()
        if not pixmap:
            return

        zdlg = QDialog(self)
        zdlg.setWindowTitle("Zoomable Image Viewer")
        zdlg.setStyleSheet("background-color: #131212; color: #FFFBFA;")
        zdlg.setFixedSize(800,500)
        zdlg.setWindowFlags(self.logs_dialog.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        from PyQt5.QtWidgets import QGraphicsView, QGraphicsScene, QVBoxLayout
        gv = QGraphicsView(zdlg)
        gv.setStyleSheet("background-color: #131212;")
        scene = QGraphicsScene()
        pm_item = scene.addPixmap(pixmap)
        pm_item.setTransformationMode(Qt.SmoothTransformation)
        gv.setScene(scene)
        gv.setDragMode(QGraphicsView.ScrollHandDrag)
        gv.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)

        def zoomWheel(event):
            factor = 1.25 if event.angleDelta().y()>0 else 0.8
            gv.scale(factor,factor)

        gv.wheelEvent = zoomWheel

        lay = QVBoxLayout(zdlg)
        lay.addWidget(gv)
        zdlg.exec_()

    def clear_logs(self, tree):
        item = tree.currentItem()
        if not item:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Selection Error",
                text="Please select an IP to clear logs."
            )
            return

        parent = item.parent()
        if not parent:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Invalid Selection",
                text="Select an IP address, not a date."
            )
            return

        ip_fold = item.text(0)
        date_fold= parent.text(0)
        path_ = os.path.join("logs", date_fold, ip_fold)
        if os.path.exists(path_):
            reply = self.show_message(
                icon=QMessageBox.Question,
                title="Confirm Deletion",
                text=f"Delete logs for {ip_fold} on {date_fold}?",
                buttons=(QMessageBox.Yes | QMessageBox.No)
            )
            if reply==QMessageBox.Yes:
                for f in os.listdir(path_):
                    os.remove(os.path.join(path_, f))
                os.rmdir(path_)
                parent.removeChild(item)
                self.show_message(
                    icon=QMessageBox.Information,
                    title="Success",
                    text="Logs cleared successfully!"
                )
        else:
            self.show_message(
                icon=QMessageBox.Warning,
                title="Error",
                text="Logs folder not found."
            )

    # ------------------------------------------------------------------------
    # CLOSE EVENT
    # ------------------------------------------------------------------------
    def closeEvent(self, event):
        dlg = QDialog(self)
        dlg.setWindowTitle("Exit")
        dlg.setWindowIcon(QIcon("icons/off_press.png"))
        dlg.setFixedSize(400,120)
        dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        dlg.setStyleSheet("""
            QDialog  {
                background-color: #131212;
                border-radius: 16px;
                color: #FCFCFF;
                font-size: 16px;
            }
            QLabel {
                font-size: 15px;
                font-weight: 600;
                color: #FCFCFF;
                qproperty-alignment: 'AlignCenter';
            }
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FCFCFF;
                border: 1px solid #FCFCFF;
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
                color: #FCFCFF;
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
        # Horizontal layout for icon + message
        msg_layout = QHBoxLayout()
        msg_layout.setSpacing(12)  # Adjust spacing as needed

        # Off icon
        icon_label = QLabel(dlg)
        pixmap = QPixmap("icons/off_press.png").scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        icon_label.setPixmap(pixmap)
        icon_label.setAlignment(Qt.AlignVCenter)

        # Text label
        label = QLabel(" Do you want to close the App?", dlg)
        label.setAlignment(Qt.AlignCenter)
        label.setStyleSheet("font-size: 15px; font-weight: 600; color: #FCFCFF;")

        # Add icon and label to horizontal layout
        msg_layout.addWidget(icon_label)
        msg_layout.addWidget(label)

        # Center the row horizontally in the dialog
        msg_layout.setAlignment(Qt.AlignCenter)

        main_layout.addLayout(msg_layout)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        yes_btn = QPushButton("Yes", dlg)
        no_btn  = QPushButton("No", dlg)
        yes_btn.clicked.connect(dlg.accept)
        no_btn.clicked.connect(dlg.reject)
        btn_layout.addWidget(yes_btn)
        btn_layout.addWidget(no_btn)
        main_layout.addLayout(btn_layout)
        
        result = dlg.exec_()
        if result==QDialog.Accepted:
            save_all_masks()
            for t in self.camera_threads.values():
                t.stop()
            if self.broadcast_thread:
                self.broadcast_thread.stop()
            if self.logs_server:
                self.logs_server.stop()
            if self.watchdog:
                self.watchdog.stop()
            # =========== ADD THIS =========== #
            # if hasattr(self, 'tcp_sender') and self.tcp_sender is not None:
            #     self.tcp_sender.stop()

            if hasattr(self, 'tcp_sender'):
                self.tcp_sender.stop()
                self.tcp_sender.join()
            # ================================ #
            self.conn.close()
            event.accept()
        else:
            event.ignore()

    # ------------------------------------------------------------------------
    #        Custom helper to show consistent-styled QMessageBox 
    # ------------------------------------------------------------------------
    def show_message(self, icon, title, text, buttons=QMessageBox.Ok):
        msg_box = QMessageBox(self)
        msg_box.setIcon(icon)
        msg_box.setWindowTitle(title)
        msg_box.setText(text)
        msg_box.setStyleSheet("""
        QMessageBox {
            background-color: #131212;
            border-radius: 16px;
            color: #FFFBFA;
            font-size: 16px;
        }
        QLabel {
            color: #FFFBFA;
            font-size: 16px;
            font-weight: 600;
        }
        QPushButton {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 150, 100, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            border: 1px solid #FFFBFA;
            border-radius: 8px;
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
        msg_box.setStandardButtons(buttons)
        ret = msg_box.exec_()
        return ret