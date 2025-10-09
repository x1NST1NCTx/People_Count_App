# watchdog_thread.py
import time
import logging
from PyQt5.QtGui import *
from PyQt5.QtCore import *
from PyQt5.QtWidgets import *

from camera_thread import CameraThread

class WatchdogThread(QThread):
    def __init__(self, camera_threads, main_app):
        super().__init__()
        self.camera_threads = camera_threads
        self.main_app = main_app
        self.running = True
 
    def run(self):
        while self.running:
            current_time = time.time()
            for camera_id, thread in list(self.camera_threads.items()):
                if not thread.isRunning():
                    continue
                time_since_last = current_time - thread.last_frame_time
                if time_since_last > 60:
                    logging.warning(f"WatchdogThread: Camera {camera_id}: No frames for {int(time_since_last)}s. Restarting...")
                    self.restart_camera(camera_id)

            for _ in range(10):
                if not self.running:
                    return
                time.sleep(1)

    def restart_camera(self, camera_id):
        if camera_id not in self.camera_threads:
            return
        old_thread = self.camera_threads[camera_id]
        old_counts = {
            "counter_enter": old_thread.counter_enter.copy(),
            "counter_out": old_thread.counter_out.copy(),
            "local_occupancy": old_thread.local_occupancy
        }
        old_thread.stop()
        old_thread.wait()
        del self.camera_threads[camera_id]

        new_thread = CameraThread(old_thread.url, camera_id)
        self.camera_threads[camera_id] = new_thread
        new_thread.counter_enter = old_counts["counter_enter"]
        new_thread.counter_out   = old_counts["counter_out"]
        new_thread.local_occupancy = old_counts["local_occupancy"]
        new_thread.update_frame.connect(self.main_app.displayFrame)
        new_thread.update_count.connect(self.main_app.updateCount)
        new_thread.status_signal.connect(self.main_app.updateCameraStatus)
        new_thread.start()
        logging.info(f" WatchDogThread: Camera {camera_id}: Stream restarted with preserved counts.")

    def stop(self):
        self.running = False
