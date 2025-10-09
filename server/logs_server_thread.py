# logs_server_thread.py
import os
import pickle
import struct
import threading
import logging
from PyQt5.QtGui import *
from PyQt5.QtCore import *
from PyQt5.QtWidgets import *

class LogsServerThread(QThread):
    def __init__(self, host="0.0.0.0", port=9998):
        super().__init__()
        self.server_host = host
        self.server_port = port
        self.server_socket = None
        self.running = True

    def run(self):
        import socket
        self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.server_socket.bind((self.server_host, self.server_port))
            self.server_socket.listen(5)
            logging.info(f"LogsServerThread: Listening on {self.server_host}:{self.server_port}")
            while self.running:
                client_socket, client_addr = self.server_socket.accept()
                t = threading.Thread(target=self.handle_client, args=(client_socket, client_addr))
                t.start()
        except Exception as e:
            logging.error(f"LogsServerThread: Connection closed.")
        finally:
            if self.server_socket:
                self.server_socket.close()
            logging.info("LogsServerThread: Stopped.")

    def get_logs_data(self):
        logs_data = {}
        logs_dir = os.path.join(os.getcwd(), 'logs')
        if not os.path.exists(logs_dir):
            return logs_data
        for date_folder in sorted(os.listdir(logs_dir)):
            date_path = os.path.join(logs_dir, date_folder)
            if not os.path.isdir(date_path):
                continue
            logs_data[date_folder] = {}
            for ip_folder in sorted(os.listdir(date_path)):
                ip_path = os.path.join(date_path, ip_folder)
                if not os.path.isdir(ip_path):
                    continue
                logs_data[date_folder][ip_folder] = []
                for image_file in sorted(os.listdir(ip_path)):
                    if image_file.lower().endswith((".jpg", ".png")):
                        full_path = os.path.join(ip_path, image_file)
                        logs_data[date_folder][ip_folder].append(full_path)
        return logs_data

    def handle_client(self, client_socket, client_addr):
        try:
            length_bytes = self.recvall(client_socket, 4)
            if not length_bytes:
                return
            length = struct.unpack('!I', length_bytes)[0]
            request_data = self.recvall(client_socket, length)
            if not request_data:
                return

            request = pickle.loads(request_data)

            if "request_logs" in request:
                logs_data = self.get_logs_data()
                pickled_data = pickle.dumps(logs_data)
                resp_len = struct.pack('!I', len(pickled_data))
                client_socket.sendall(resp_len)
                client_socket.sendall(pickled_data)
            elif "request_image" in request:
                image_path = request["request_image"]
                if os.path.exists(image_path):
                    with open(image_path,"rb") as f:
                        img_bytes = f.read()
                    img_len = struct.pack('!I', len(img_bytes))
                    client_socket.sendall(img_len)
                    client_socket.sendall(img_bytes)
                else:
                    logging.warning(f"LogsServerThread: Image not found: {image_path}")
                    client_socket.sendall(struct.pack('!I', 0))
            else:
                logging.warning(f"LogsServerThread: Unknown request: {request}")

        except Exception as e:
            logging.error(f"LogsServerThread: handle_client error: {e}")
        finally:
            try:
                client_socket.close()
            except Exception:
                pass

    def recvall(self, sock, size):
        buf = b""
        while len(buf) < size:
            chunk = sock.recv(size - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def stop(self):
        self.running = False
        if self.server_socket:
            self.server_socket.close()
        self.quit()
        self.wait()
