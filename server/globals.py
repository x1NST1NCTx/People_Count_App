# globals.py
import logging
from concurrent.futures import ThreadPoolExecutor

DB_NAME = "camera_address.db"

executor = ThreadPoolExecutor(max_workers=2)

camera_lines = {}

selected_models = {}

camera_masks = {}  # Maps camera_id -> list of polygons, each polygon = list of (x, y) tuples

camera_mask_styles = {}