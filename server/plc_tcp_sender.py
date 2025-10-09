#plc_tcp_sender.py
import socket
import time
import json
import struct
import threading
import logging
from queue import Queue, Empty

# CONFIGURABLE: Set (listener) machine details
PLC_IP = "172.16.2.249"    # Destination IP of the PLC/third machine
PLC_PORT = 12345           # Must match listener

# Setup logging
logging.basicConfig(
    filename='plc_tcp_sender.log',
    level=logging.INFO,
    format='%(asctime)s %(levelname)s: %(message)s'
)

class PLCTCPSender(threading.Thread):
    def __init__(self, plc_ip, plc_port):
        super().__init__(daemon=True)
        self.plc_ip = plc_ip
        self.plc_port = plc_port
        self.queue = Queue()
        self.running = True

    def send_occupancy(self, value):
        logging.info(f"Queueing occupancy value to send: {value}")
        self.queue.put(value)

    def run(self):
        logging.info("PLCTCPSender thread started.")
        while self.running:
            try:
                logging.debug("Waiting for occupancy value...")
                # Block until a value is received, with a graceful exit
                try:
                    value = self.queue.get(timeout=1)
                except Empty:
                    continue
                logging.debug(f"Dequeued occupancy value: {value}")
                if value is None:
                    logging.info("Received stop signal. Stopping sender thread.")
                    break
                logging.info(f"Preparing to send value: {value}")

                data = {
                    "value": value,
                    "timestamp": time.time(),
                    "type": "occupancy"
                }
                payload_bytes = json.dumps(data).encode('utf-8')

                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.settimeout(5)
                    try:
                        logging.info(f"Connecting to PLC listener at {self.plc_ip}:{self.plc_port}...")
                        s.connect((self.plc_ip, self.plc_port))
                        s.sendall(struct.pack('!I', len(payload_bytes)))
                        s.sendall(payload_bytes)
                        logging.info(f"Sent data to PLC: {data}")
                    except Exception as e:
                        logging.error(f"Connection/send failed: {e}")
            except Exception as e:
                logging.error(f"Unexpected error in sender loop: {e}")
        logging.info("PLCTCPSender thread exiting.")

    def stop(self):
        logging.info("Stop called for PLCTCPSender.")
        self.running = False
        self.queue.put(None)


if __name__ == "__main__":
    # Example: run this as a standalone script for testing
    sender = PLCTCPSender(PLC_IP, PLC_PORT)
    sender.start()

    for occ_value in [5, 13, 7]:
        sender.send_occupancy(occ_value)
        time.sleep(2)  # Just to space out sample sends in a demo

    sender.stop()
    sender.join()
    print("Finished sending test values. See plc_tcp_sender.log for details.")
