import cv2
import numpy as np

def extract_trace_mark(aligned_bgr : np.ndarray) -> np.ndarray:
    if aligned_bgr is None or aligned_bgr.size == 0:
        return np.zeros((0,0), dtype = np.uint8)
    lab = cv2.cvtColor(aligned_bgr, cv2.COLOR_BGR2LAB)
    l_chan, _, _ = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit = 2.0, tileGridSize = (8, 8))
    enhanced = clahe.apply(l_chan)
    mask = cv2.adaptiveThreshold(enhanced, 255, cv2)