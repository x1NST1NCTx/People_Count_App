# login_dialog.py
import os
from PyQt5.QtWidgets import (
    QDialog, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QHBoxLayout, QGridLayout, QMessageBox
)
from PyQt5.QtGui import QIcon
from PyQt5.QtCore import Qt

class LoginDialog(QDialog):
    def __init__(self, parent=None):
        super(LoginDialog, self).__init__(parent)
        self.setWindowTitle("Client Login")
        self.setFixedSize(400, 220)
        # Optional: add icon if available
        icon_path = os.path.abspath("icons/win_icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        self.setStyleSheet("""
            QDialog {
                background-color: #131212;
                border-radius: 16px;
                border: 2px solid #FFFBFA;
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
                color: #131342;
                font-size: 14px;
                font-weight: bold;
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

        # Title label
        title = QLabel("Sign in to your account")
        title.setObjectName("titleLabel")
        title.setAlignment(Qt.AlignCenter)

        # Form layout: Username, Password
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

        # Buttons
        self.login_button = QPushButton("Login")
        self.login_button.clicked.connect(self.check_login)
        self.cancel_button = QPushButton("Cancel")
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

        # Fields for validated user (if needed)
        self.validated_username = None
        self.validated_password = None

    def check_login(self):
        username = self.username_input.text().strip()
        password = self.password_input.text().strip()

        if not username or not password:
            # CHANGED: Use styled dark-theme warning (verified and matched to your other popups)
            msg = QMessageBox(self)
            msg.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
            msg.setFixedSize(400, 200)
            msg.setIcon(QMessageBox.Warning)
            msg.setStyleSheet("""
                QMessageBox {
                    background-color: #131212;
                    border-radius: 16px;
                    border: 1px solid #FFFBFA;
                    color: #FFFBFA;
                    font-size: 16px;
                }
                QLabel {
                    background-color: #131212;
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
                    border: 1px solid #FFFBFA;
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
            msg.setText("Username and password are required.")
            msg.setStandardButtons(QMessageBox.Ok)
            msg.exec_()
            return

        self.validated_username = username
        self.validated_password = password
        self.accept()  # (verified: unchanged, as client sends creds for server verification)
