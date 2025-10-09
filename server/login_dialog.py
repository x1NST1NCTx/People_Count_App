#login_dialog.py
import os
from PyQt5.QtWidgets import (
    QDialog, QLabel, QLineEdit, QPushButton, QVBoxLayout, QHBoxLayout,
    QGridLayout, QMessageBox, QSpacerItem, QSizePolicy
)
from PyQt5.QtGui import QFont, QPalette, QColor, QIcon  
from PyQt5.QtCore import Qt
from database import init_database 
from helpers import hash_password, check_password, legacy_check_password
import logging
from datetime import datetime, timedelta

class LoginDialog(QDialog):
    def __init__(self, parent=None):
        super(LoginDialog, self).__init__(parent)
        self.setWindowTitle("Server Login")
        self.setFixedSize(400, 220)
        self.setWindowIcon(QIcon(os.path.abspath("icons/win_icon.png"))) 
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self.setStyleSheet("""
            QDialog {
                background-color: #131212;
                border-radius: 16px;
            }
            QLabel#titleLabel {
                color: #FFFBFA;
                font-weight: bold;
                font-size: 18px;
                margin-top: 8px;
                margin-bottom: 18px;
                qproperty-alignment: 'AlignCenter';
            }
            QLabel {
                font-size: 15px;
                font-weight: 600;
                color: #FFFBFA;
                padding-right: 8px;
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
        title = QLabel("Sign in to your account")
        title.setObjectName("titleLabel")
        title.setAlignment(Qt.AlignCenter)
        # Form layout with labels and inputs
        form_layout = QGridLayout()
        form_layout.setContentsMargins(24, 0, 24, 0)
        form_layout.setVerticalSpacing(18)
        form_layout.setHorizontalSpacing(8)
        username_label = QLabel("Username:")
        username_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.username_input = QLineEdit()
        self.username_input.setPlaceholderText("Enter your username")
        form_layout.addWidget(username_label, 0, 0)
        form_layout.addWidget(self.username_input, 0, 1)
        
        password_label = QLabel("Password:")
        password_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.password_input = QLineEdit()
        self.password_input.setEchoMode(QLineEdit.Password)
        self.password_input.setPlaceholderText("Enter your password")
        form_layout.addWidget(password_label, 1, 0)
        form_layout.addWidget(self.password_input, 1, 1)
        # Button row
        self.login_button = QPushButton("Login")
        self.login_button.clicked.connect(self.check_login)
        self.cancel_button = QPushButton("Cancel")
        # self.cancel_button.setObjectName("cancelBtn")
        self.cancel_button.clicked.connect(self.reject)
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_layout.addWidget(self.login_button)
        btn_layout.addWidget(self.cancel_button)
        btn_layout.addStretch()
        # Main layout
        main_layout = QVBoxLayout()
        main_layout.setSpacing(10)
        main_layout.setContentsMargins(30, 14, 30, 14)
        main_layout.addWidget(title)
        main_layout.addLayout(form_layout)
        main_layout.addSpacing(8)
        main_layout.addLayout(btn_layout)
        self.setLayout(main_layout)
        self.validated_username = None
        self.conn, self.cursor = init_database()

    def check_login(self):
        username = self.username_input.text().strip()
        password = self.password_input.text().strip()
        if not username or not password:
            QMessageBox.warning(self, "Login Failed", "Username and password are required.")
            return

        try:
            # Fetch user details including rate limiting info
            self.cursor.execute("""
                SELECT password_hash, hash_scheme, is_admin, failed_attempts, last_failed_attempt
                FROM users WHERE username = ?
            """, (username,))
            row = self.cursor.fetchone()
            if not row:
                logging.warning(f"[LOGIN] Failed attempt for non-existent user '{username}'")
                QMessageBox.warning(self, "Login Failed", "Invalid username or password")
                return

            stored_hash, hash_scheme, is_admin, failed_attempts, last_failed = row

            # Check for lockout
            lockout_duration = timedelta(minutes=10)
            if failed_attempts >= 5 and last_failed and (datetime.now() - datetime.fromisoformat(last_failed)) < lockout_duration:
                logging.warning(f"[LOGIN] Account '{username}' is locked due to too many failed attempts")
                QMessageBox.warning(self, "Account Locked", "Too many failed attempts. Try again after 10 minutes.")
                return

            # Verify password based on scheme
            if hash_scheme == 'argon2':
                verified = check_password(password, stored_hash)
            else:  # Legacy 'sha256'
                verified = legacy_check_password(password, stored_hash)

            if verified:
                # Reset failed attempts
                self.cursor.execute("""
                    UPDATE users SET failed_attempts = 0, last_failed_attempt = NULL WHERE username = ?
                """, (username,))
                self.conn.commit()

                # Migrate to Argon2 if legacy
                if hash_scheme != 'argon2':
                    new_hash = hash_password(password)
                    self.cursor.execute("""
                        UPDATE users SET password_hash = ?, hash_scheme = 'argon2' WHERE username = ?
                    """, (new_hash, username))
                    self.conn.commit()
                    logging.info(f"[LOGIN] Migrated '{username}' from SHA-256 to Argon2")

                self.validated_username = username
                self.is_admin = bool(is_admin)
                logging.info(f"[LOGIN] User '{username}' login success. Admin: {self.is_admin}")
                self.accept()
            else:
                # Increment failed attempts
                new_attempts = failed_attempts + 1
                now = datetime.now().isoformat()
                self.cursor.execute("""
                    UPDATE users SET failed_attempts = ?, last_failed_attempt = ? WHERE username = ?
                """, (new_attempts, now, username))
                self.conn.commit()

                logging.warning(f"[LOGIN] Failed attempt for '{username}' (attempt {new_attempts})")
                QMessageBox.warning(self, "Login Failed", "Invalid username or password")
        except Exception as e:
            logging.error(f"[LOGIN] Error during login for '{username}': {e}")
            QMessageBox.critical(self, "Login Error", f"Could not verify user.\n{e}")
