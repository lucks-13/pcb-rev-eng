import json
import sys
import tempfile
import unittest
from pathlib import Path
import cv2
import numpy as np

root_dir = Path(__file__).resolve().parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from src.align import align_btm_to_top, warp_board
from src.detector import PCBDetector
from src.exporters import export_draft
from src.graph_builder import build_netlist
from src.review_cli import apply_tweak
from src.review_overlay import re_export_from_edited_json
from src.schema import BroardDraft, PinNode
from src.vision import extract_trace_mark

def sample_board(board_dir : Path) -> None:
    board_dir.mkdir(parents = True, exist_ok = True)
    top = np.full((600, 800, 3), (35, 85, 35), dtype = np.uint8)
    btm = np.full((600, 800, 3), (35, 85, 35), dtype = np.uint8)
    cv2.rectangle(top, (140, 140), (230, 220), (20, 20, 20), -1)
    cv2.rectangle(top, (140, 140), (230, 220), (220, 220, 220), 2)
    cv2.rectangle(top, (500, 360), (590, 440), (20, 20, 20), -1)
    cv2.rectangle(top, (500, 360), (590, 440), (220, 220, 220), 2)
    cv2.line(top, (230, 180), (500, 400), (235, 235, 235), 6)
    cv2.line(btm, (200, 190), (600, 190), (235, 235, 235), 6)
    cv2.imwrite(str(board_dir / "top.png"), top)
    cv2.imwrite(str(board_dir / "bottom.png"), btm)

class TestPipeline(unittest.TestCase):
    def test_pipeline_review_reexport(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            board_dir = tmp_path / "board_sample"
            out_dir = tmp_path / "out_sample"
            parts_db_path = tmp_path / "parts_db.json"
            sample_board(board_dir)
            parts_db_path.write_text(json.dumps({"footprints" : {"0805" : {"pins" : ["1", "2"]}}, "known_parts" : {}}), encoding = "utf-8")
            top_raw = cv2.imread(str(board_dir / "top.png"))
            btm_raw = cv2.imread(str(board_dir / "bottom.png"))
            th, tw = top_raw.shape[:2]
            bh, bw = btm_raw.shape[:2]
            top_aligned = warp_board(top_raw, [[0, 0], [tw - 1, 0], [tw - 1, th - 1], [0, th - 1]], out_size = (1600, 1200))
            btm_wraped = warp_board(btm_raw, [[0, 0], [bw - 1, 0], [bw - 1, bh - 1], [0, bh - 1]], out_size = (1600, 1200))
            btm_aligned = align_btm_to_top(top_aligned, btm_wraped)
            top_mask = extract_trace_mark(top_aligned)
            btm_mask = extract_trace_mark(btm_aligned)
            self.assertEqual(top_mask.shape, (1200, 1600))
            self.assertEqual(btm_mask.shape, (1200, 1600))
            detector = PCBDetector(parts_db_path = parts_db_path, yolo_weights = None, use_gpu = False)
            detector.ocr = None
            components, pins = detector.detect(top_aligned, btm_aligned, [])
            self.assertGreaterEqual(len(components), 2)
            pins.append(PinNode(pin_id = "VIA_001.1", designator = "VIA_001", pin_num = "1", side = "through", xy = (480, 380), confi = 0.75))
            nets = build_netlist(top_mask, btm_mask, pins)
            draft = BroardDraft(board_name = "board_sample", img_size = (1600, 1200), components = components, pins = pins, nets = nets)
            export_draft(draft, out_dir)
            self.assertTrue((out_dir / "draft_board.json").exists())
            self.assertTrue((out_dir / "components.csv").exists())
            self.assertTrue((out_dir / "bottom.csv").exists())
            self.assertTrue((out_dir / "netlist.csv").exists())
            sch_path = out_dir / "board_sample.kicad_sch"
            self.assertTrue(sch_path.exists())
            pred_boxes = [c.bbox for c in components]
            metrics = PCBDetector.evaluate_detections(p_box = pred_boxes, gtb = pred_boxes, iou_t = 0.30)
            self.assertEqual(metrics["tp"], float(len(pred_boxes)))
            self.assertEqual(metrics["fp"], 0.0)
            self.assertEqual(metrics["fn"], 0.0)
            first_desig = components[0].designator
            updated = apply_tweak(out_dir = out_dir, designator = first_desig, value = "10k", footprint = "0805", clear_review = True)
            self.assertTrue(updated)
            re_export_from_edited_json(out_dir)
            edited = json.loads((out_dir / "draft_board.json").read_text(encoding = "utf-8"))
            edited_comp = next(c for c in edited["components"] if c["designator"] == first_desig)
            self.assertEqual(edited_comp["value"], "10k")
            self.assertFalse(edited_comp["needs_review"])
            self.assertIn("10k", sch_path.read_text(encoding = "utf-8"))

if __name__ == "__main__":
    unittest.main()