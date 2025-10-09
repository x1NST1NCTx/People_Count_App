# camera_thread.py
import os
import cv2
import time
import torch
import cvzone
import logging
import subprocess
import numpy as np
from datetime import datetime
# from globals import camera_masks
from PyQt5.QtGui import *
from PyQt5.QtCore import *
from PyQt5.QtWidgets import *
from PyQt5.QtCore import pyqtSignal, QThread
from ultralytics import YOLO

from helpers import save_snapshot, get_stream_log_path, update_global_logger
from globals import camera_lines, selected_models, executor

class CameraThread(QThread):
    update_frame = pyqtSignal(int, dict)
    update_count = pyqtSignal(int, int, int)
    status_signal = pyqtSignal(int, str)
    camera_event_occurred = pyqtSignal(int, str, int)  # camera_id, event_type, count

    def __init__(self, url, camera_id):
        super().__init__()
        self.url = url
        self.camera_id = camera_id
        self.process = None
        self.line_start = None
        self.line_end = None
        self.previous_sign = {}
        self.counter_enter = []
        self.counter_out = []
        self.local_occupancy = 0
        self.normal_direction = True
        self.selected_model = "person"  
        self.log_dir = self.create_log_directory()
        self.log_file_path = get_stream_log_path()
        self.running = True
        self.last_frame_time = time.time()
        self.command = [
                    "ffmpeg",
                    "-hwaccel", "cuda",
                    "-rtsp_transport", "tcp",
                    "-i", self.url,
                    "-f", "image2pipe",
                    "-pix_fmt", "bgr24",
                    "-vcodec", "rawvideo",
                    "-s", "480x360",
                    "-r", "8",
                    "-"
                ] 

        try:
            self.process = self.open_ffmpeg_process()
            if not self.process:
                logging.error(f"CameraThread: {self.camera_id}: Invalid RTSP stream - {self.url}")
                return
        except Exception as e:
            logging.error(f"CameraThread: {self.camera_id}: Failed to initialize stream - {e}")
            return

        # Attempt to load YOLO models
        try:
            device = "cuda" if torch.cuda.is_available() else "cpu"
            self.person_model = YOLO('yolov8s.pt').to(device)
            self.head_model   = YOLO('head.pt').to(device)
        except Exception as e:
            logging.error(f"CameraThread: {self.camera_id}: Failed to load models - {e}")
            self.person_model, self.head_model = None, None

    def create_log_directory(self):
        log_base_dir = os.path.join(os.getcwd(), 'logs')
        today = datetime.now().date()

        # Clean up old logs (>5 days)
        if os.path.exists(log_base_dir):
            for folder in os.listdir(log_base_dir):
                folder_path = os.path.join(log_base_dir, folder)
                try:
                    folder_date = datetime.strptime(folder, "%Y-%m-%d").date()
                    days_old = (today - folder_date).days
                    if days_old > 5:
                        logging.info(f"CameraThread: Deleting old log directory: {folder_path} (Age: {days_old} days)")
                        for root, dirs, files in os.walk(folder_path, topdown=False):
                            for file in files:
                                os.remove(os.path.join(root, file))
                            for d in dirs:
                                os.rmdir(os.path.join(root, d))
                        os.rmdir(folder_path)
                except ValueError:
                    pass

        date_folder = datetime.now().strftime('%Y-%m-%d')
        ip_port = self.url.split('@')[-1].split('/')[0]
        ip_port_sanitized = ip_port.replace(":", "_")
        log_base_for_today = os.path.join(log_base_dir, date_folder)
        os.makedirs(log_base_for_today, exist_ok=True)

        if ":" in ip_port:
            log_dir = os.path.join(log_base_for_today, ip_port_sanitized)
        else:
            log_dir = os.path.join(log_base_for_today, ip_port)
        os.makedirs(log_dir, exist_ok=True)

        return log_dir

    def open_ffmpeg_process(self):
        return subprocess.Popen(
            self.command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=10**8
        )

    def update_stream_log_path(self):
        new_log_file_path = get_stream_log_path()
        if new_log_file_path != self.log_file_path:
            self.log_file_path = new_log_file_path
            logging.getLogger().handlers.clear()
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s - %(levelname)s - %(message)s",
                handlers=[logging.FileHandler(self.log_file_path), logging.StreamHandler()]
            )
            logging.info(f"Updated stream log file path as date changed: {self.log_file_path}")

    def run(self):
        frame_size = 480 * 360 * 3
        last_checked_date = datetime.now().date()

        while self.running:
            try:
                current_date = datetime.now().date()
                if current_date != last_checked_date:
                    self.update_stream_log_path()
                    self.log_dir = self.create_log_directory()
                    last_checked_date = current_date
                
                raw_frame = self.process.stdout.read(frame_size)
                if raw_frame:
                    self.last_frame_time = time.time()

                if not raw_frame:
                    logging.warning(f"CameraThread : {self.camera_id}: No stream coming.")
                    self.status_signal.emit(self.camera_id, "No Stream")
                    time.sleep(1)
                    continue

                original_frame = np.frombuffer(raw_frame, np.uint8).reshape((360, 480, 3))
                annotated_frame = original_frame.copy()


                # -- MASKING on both frames before any processing --
                from globals import camera_masks, camera_mask_styles

                mask_polys = camera_masks.get(self.camera_id)
                mask_style = camera_mask_styles.get(self.camera_id, ("blur", 31))  # Default: blur, strength 31

                if mask_polys and len(mask_polys) > 0:
                    frame_h, frame_w = annotated_frame.shape[:2]
                    mask_img = np.ones((frame_h, frame_w), dtype=np.uint8) * 255
                    for polygon in mask_polys:
                        pts = np.array([polygon], dtype=np.int32)
                        cv2.fillPoly(mask_img, [pts], 0)
                    mask = mask_img[:, :, None] == 0  # Broadcast shape for color images

                    if mask_style[0] == "blur":
                        blur_val = int(mask_style[1])
                        # Ensure blur kernel is odd and at least 3
                        blur_val = max(3, blur_val)
                        blur_val = blur_val if blur_val % 2 == 1 else blur_val + 1
                        blurred_orig = cv2.GaussianBlur(original_frame, (blur_val, blur_val), 0)
                        blurred_annot = cv2.GaussianBlur(annotated_frame, (blur_val, blur_val), 0)
                        original_frame = np.where(mask, blurred_orig, original_frame)
                        annotated_frame = np.where(mask, blurred_annot, annotated_frame)
                    elif mask_style[0] == "color":
                        r, g, b, a = mask_style[1]
                        overlay = np.full_like(original_frame, (b, g, r))
                        mask_alpha = a / 255.0
                        original_frame = np.where(
                            mask,
                            (overlay * mask_alpha + original_frame * (1 - mask_alpha)).astype(np.uint8),
                            original_frame)
                        annotated_frame = np.where(
                            mask,
                            (overlay * mask_alpha + annotated_frame * (1 - mask_alpha)).astype(np.uint8),
                            annotated_frame)




                # Check which model is selected for this camera
                if self.camera_id in selected_models and selected_models[self.camera_id] is not None:
                    self.selected_model = selected_models[self.camera_id]
                else:
                    # No model selected => just send frames
                    self.update_frame.emit(self.camera_id, {"original": original_frame, "annotated": original_frame})
                    continue

                model = self.head_model if self.selected_model == 'head' else self.person_model
                if not model:
                    # if there's any model load error, skip
                    self.update_frame.emit(self.camera_id, {"original": original_frame, "annotated": original_frame})
                    continue

                try:
                    results = model.track(
                        source=annotated_frame,
                        persist=True,
                        classes=0,
                        tracker="bytetrack.yaml"
                    )
                except Exception as e:
                    logging.error(f"Camera {self.camera_id}: Prediction error - {e}")
                    torch.cuda.empty_cache()
                    continue

                # Draw line if present
                self.line_start, self.line_end = None, None
                if self.camera_id in camera_lines and camera_lines[self.camera_id] is not None:
                    x1, y1, x2, y2 = camera_lines[self.camera_id]
                    cv2.line(annotated_frame, (x1,y1), (x2,y2), (0,255,255), 2)
                    self.line_start, self.line_end = (x1, y1), (x2, y2)



                # Counting logic
                if (results and len(results) > 0 and results[0].boxes is not None):
                    if results[0].boxes.id is not None:
                        boxes = results[0].boxes.xyxy.int().cpu().tolist()
                        ids   = results[0].boxes.id.int().cpu().tolist()
                        if self.line_start and self.line_end:
                            A,B,C = self.get_line_coefficients(self.line_start, self.line_end)
                            for box, obj_id in zip(boxes, ids):
                                xA,yA,xB,yB = box
                                cx, cy = (xA + xB)//2, (yA + yB)//2
                                cv2.rectangle(annotated_frame, (xA,yA), (xB,yB), (0,255,0), 2)
                                cv2.circle(annotated_frame, (cx,cy), 5, (255,0,255), -1)
                                cvzone.putTextRect(annotated_frame, f'ID: {obj_id}', (xA,yA-10), scale=1, thickness=2)

                                if not self.is_within_segment((cx, cy), self.line_start, self.line_end):
                                    continue

                                side_value = A*cx + B*cy + C
                                current_side = (
                                    'positive' if side_value > 10 else
                                    'negative' if side_value < -10 else
                                    'neutral'
                                )
                                previous_side = self.previous_sign.get(obj_id, None)

                                if previous_side is None:
                                    if current_side in ('positive', 'negative'):
                                        self.previous_sign[obj_id] = current_side
                                else:
                                    if (previous_side != current_side 
                                        and previous_side in ('positive', 'negative')
                                        and current_side in ('positive', 'negative')):
                                        snapshot_needed = False
                                        if previous_side=='negative' and current_side=='positive':
                                            if self.normal_direction:
                                                self.counter_enter.append(obj_id)
                                                self.camera_event_occurred.emit(self.camera_id, 'In', len(self.counter_enter))
                                                self.local_occupancy += 1
                                                snapshot_needed = True
                                            else:
                                                if self.local_occupancy>0:
                                                    self.counter_out.append(obj_id)
                                                    self.camera_event_occurred.emit(self.camera_id, 'Out', len(self.counter_out))
                                                    self.local_occupancy -= 1
                                                    snapshot_needed = True
                                        elif previous_side=='positive' and current_side=='negative':
                                            if self.normal_direction:
                                                if self.local_occupancy>0:
                                                    self.counter_out.append(obj_id)
                                                    self.camera_event_occurred.emit(self.camera_id, 'Out', len(self.counter_out))
                                                    self.local_occupancy -= 1
                                                    snapshot_needed = True
                                            else:
                                                self.counter_enter.append(obj_id)
                                                self.camera_event_occurred.emit(self.camera_id, 'In', len(self.counter_enter))
                                                self.local_occupancy += 1
                                                snapshot_needed = True

                                        # Save snapshot in background if needed
                                        if snapshot_needed:
                                            frame_copy = annotated_frame.copy()
                                            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
                                            frame_path = os.path.join(self.log_dir, f"{current_side}_{obj_id}_{timestamp}.jpg")
                                            executor.submit(save_snapshot, frame_copy, frame_path)

                                        self.previous_sign[obj_id] = current_side
                                    elif current_side in ('positive','negative'):
                                        self.previous_sign[obj_id] = current_side

                # Update counts
                if self.line_start and self.line_end:
                    self.update_count.emit(self.camera_id, len(self.counter_enter), len(self.counter_out))

                # Emit frames
                self.update_frame.emit(self.camera_id, {"original": original_frame, "annotated": annotated_frame})

            except Exception as e:
                logging.error(f"CameraThread: {self.camera_id}: Exception in run function- {e}")
                time.sleep(0.2)

        logging.info(f"CameraThread: {self.camera_id}: Video capture loop ended.")

    def get_line_coefficients(self, point1, point2):
        x1, y1 = point1
        x2, y2 = point2
        A = y2 - y1
        B = x1 - x2
        C = x2*y1 - x1*y2
        return A, B, C

    def is_within_segment(self, point, line_start, line_end, buffer=15):
        line_vec = np.array([line_end[0] - line_start[0], line_end[1] - line_start[1]])
        start_to_point_vec = np.array([point[0] - line_start[0], point[1] - line_start[1]])
        end_to_point_vec   = np.array([point[0] - line_end[0],   point[1] - line_end[1]])
        dot1 = np.dot(line_vec, start_to_point_vec)
        dot2 = np.dot(-line_vec, end_to_point_vec)
        return (dot1 >= -buffer) and (dot2 >= -buffer)

    def disconnect_signals(self):
        try:
            self.update_frame.disconnect()
        except Exception:
            pass
        try:
            self.update_count.disconnect()
        except Exception:
            pass
        try:
            self.status_signal.disconnect()
        except Exception:
            pass
    
    def stop(self):
        self.running = False
        try:
            if self.process:
                self.process.kill()
                self.process.stdout.close()
                self.process = None
        except Exception as e:
            logging.warning(f"CameraThread: {self.camera_id}: Error while killing ffmpeg - {e}")

        self.disconnect_signals()
        self.quit()
        self.wait()

