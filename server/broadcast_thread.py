# broadcast_thread.py
import socket
import logging
from PyQt5.QtGui import *
from PyQt5.QtCore import *
from PyQt5.QtWidgets import *
from client_handler_thread import ClientHandlerThread

class BroadcastThread(QThread):
    client_connected = pyqtSignal(str)

    def __init__(self, parent, host="0.0.0.0", port=8980):
        super().__init__(parent)
        self.server_host = host
        self.server_port = port
        self.server_socket = None
        self.running = True

    def run(self):
        self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.server_socket.bind((self.server_host, self.server_port))
            self.server_socket.listen(5)
            logging.info(f"BroadcastThread: Server listening on {self.server_host}:{self.server_port}")
            while self.running:
                client_socket, client_addr = self.server_socket.accept()
                client_ip = client_addr[0]
                logging.info(f" Broadcast Thread: Client connected from {client_ip}")
                self.client_connected.emit(client_ip)
                client_thread = ClientHandlerThread(self.parent(), client_socket)
                client_thread.client_disconnected.connect(self.parent().on_client_disconnected)
                client_thread.start()
        except Exception as e:
            logging.error(f"BroadcastThread: connection closed for client.")
        finally:
            if self.server_socket:
                self.server_socket.close()
            logging.info("BroadcastThread: Server stopped listening.")

    def stop(self):
        self.running = False
        if self.server_socket:
            self.server_socket.close()
        self.quit()
        self.wait()
