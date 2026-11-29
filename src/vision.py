import cv2
import numpy as np

def extract_trace_mark(aligned_bgr : np.ndarray) -> np.ndarray:
    if aligned_bgr is None or aligned_bgr.size == 0:
        return np.zeros((0,0), dtype = np.uint8)
    lab = cv2.cv