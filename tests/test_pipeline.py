import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import cv2
import numpy as np
from src.align import align_btm_to_top, warp_board
from src.detector import PCBDetector
from src.exporters import export_draft
from src.graph_builder import build_netlist
from src.review_cli import apply_tweak
from src.review_overlay import re_export_from_edited_json
from src.schema import BroardDraft, PinNode
from src.vision import extract_trace_mark

root_dir = Path(__file__).resolve().parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

def sample_board(boa)