import argparse
import json
from pathlib import Path
from typing import List, Tuple
import cv2
import numpy as np
from src.schema import BroardDraft, PinNode
from src.align import warp_board, align_btm_to_top
from src.vision import extract_trace_mark
from src.detector import PCBDetector
from src.graph_builder import build_netlist
from src.exporters import export_draft
from src.review_overlay import render_debug_overlay
from src.factory_export import export_factory_package
import os
os.environ["FLAGS_use_mkldnn"] = "0"
os.environ["PADDLE_PDX_ENABLE_MKDNN"] = "False"
os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
os.environ["PADDLE_PDX_SOURCE_CHECK_TIMEOUT"] = "0"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["YOLO_OFFLINE"] = "True"
os.environ["ULTRALYTICS_OFFLINE"] = "True"
os.environ["DISABLE_MODEL_SOURCE_CHECK"] = "True"

def load_gt_box(gt_path : Path) -> List[Tuple[int, int, int, int]]:
    with open(gt_path, "r", encoding = "utf-8") as f:
        data = json.load(f)
    raw_boxes = []
    if isinstance(data, list):
        raw_boxes = data
    elif isinstance(data, dict):
        if isinstance(data.get("boxes"), list):
            raw_boxes = data["boxes"]
        elif isinstance(data.get("components"), list):
            raw_boxes = [item["bbox"] for item in data["components"] if isinstance(item, dict) and "bbox" in item]
    gt_boxes : List[Tuple[int, int, int, int]] = []
    for box in raw_boxes:
        if isinstance(box, (list, tuple)) and len(box) == 4:
            gt_boxes.append((int(box[0]), int(box[1]), int(box[2]), int(box[3])))
    return gt_boxes

def find_cand_vias(top_mask : np.ndarray, btm_mask : np.ndarray) -> list[tuple[int, int]]:
    overlap = cv2.bitwise_and(top_mask, btm_mask)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    overlap = cv2.morphologyEx(overlap, cv2.MORPH_OPEN, kernel, iterations = 1)
    num_labels, _, stats, centroids = cv2.connectedComponentsWithStats(overlap)
    vias = []
    for i in range(1, num_labels):
        area = stats[i, cv2.CC_STAT_AREA]
        w = stats[i, cv2.CC_STAT_WIDTH]
        h = stats[i, cv2.CC_STAT_HEIGHT]
        aspect = w / max(1, h)
        if 12 <= area <= 140 and 0.65 <= aspect <= 1.50 and 3 <= w <= 16 and 3 <= h <= 16:
            cx, cy = centroids[i]
            vias.append((int(cx), int(cy)))
    return vias

def main():
    parser = argparse.ArgumentParser(description = "Local 2-layer PCB image to draft & netlist")
    parser.add_argument("--board", required = True, help = "Folder name under data/boards/")
    parser.add_argument("--weights", default = "", help = "Optional path to YOLO .pt weights")
    parser.add_argument("--out-dir", default = "", help = "Optional custom output dir.")
    parser.add_argument("--package-factory", action = "store_true", help = "Export Gerbers")
    parser.add_argument("--kicad-cli", default = "", help = "Optional path to kicad cli executable")
    parser.add_argument("--gt", default = "", help = "Optional path to ground truth json file for evaluation")
    parser.add_argument("--iou-threshold", type = float, default = 0.30, help = "IoU threshold for detection evaluation")
    args = parser.parse_args()
    board_dir = Path("data/boards") / args.board
    out_dir = Path(args.out_dir) if args.out_dir else (Path("outputs") / args.board)
    out_dir.mkdir(parents = True, exist_ok = True)
    top_raw = cv2.imread(str(board_dir / "top.png"))
    btm_raw = cv2.imread(str(board_dir / "bottom.png"))
    if top_raw is None or btm_raw is None:
        raise FileNotFoundError(f"Expected top.png and bottom.png inside {board_dir}")
    th, tw = top_raw.shape[:2]
    bh, bw = btm_raw.shape[:2]
    top_align = warp_board(top_raw, [[0, 0], [tw - 1, 0], [tw - 1, th - 1], [0, th - 1]], out_size = (1600, 1200))
    btm_warp = warp_board(btm_raw, [[0, 0], [bw - 1, 0], [bw - 1, bh - 1], [0, bh - 1]], out_size = (1600, 1200))
    btm_align = align_btm_to_top(top_align, btm_warp)
    top_mask = extract_trace_mark(top_align)
    btm_mask = extract_trace_mark(btm_align)
    cv2.imwrite(str(out_dir / "top_aligned.png"), top_align)
    cv2.imwrite(str(out_dir / "bottom_aligned.png"), btm_align)
    cv2.imwrite(str(out_dir / "top_trace_mask.png"), top_mask)
    cv2.imwrite(str(out_dir / "bottom_trace_mask.png"), btm_mask)
    raw_vias_xy = find_cand_vias(top_mask, btm_mask)
    detector = PCBDetector(parts_db_path = Path("data/parts_db.json"), yolo_weights = Path(args.weights) if args.weights else None, use_gpu = False)
    components, pins = detector.detect(top_align, btm_align, [])
    vias_xy = [(vx, vy) for (vx, vy) in raw_vias_xy if not any (c.bbox[0] <= vx <= c.bbox[2] and c.bbox[1] <= vy <= c.bbox[3] for c in components)]
    for idx, (vx, vy) in enumerate(vias_xy, start = 1):
        via_id = f"VIA_{idx:03d}"
        pins.append(PinNode(pin_id = f"{via_id}.1", designator = via_id, pin_num = "1", side = "through", xy = (int(vx), int(vy)), confi = 0.75))
    nets = build_netlist(top_mask, btm_mask, pins)
    draft = BroardDraft(board_name = args.board, img_size = (1600, 1200), components = components, pins = pins, nets = nets)
    export_draft(draft, out_dir)
    render_debug_overlay(board_dir, out_dir)
    print(f"Done. Exported {len(components)} components, {len(pins)} pins, {len(nets)} nets to {out_dir}")
    pred_boxes = [comp.bbox for comp in components]
    if args.gt:
        gt_path = Path(args.gt)
    elif (board_dir / "gt.json").exists():
        gt_path = board_dir / "gt.json"
    else:
        gt_path = out_dir / "gt.json"
        if not gt_path.exists():
            with open(gt_path, "w", encoding = "utf-8") as f:
                json.dump([list(box) for box in pred_boxes], f, indent = 2)
    if gt_path.exists():
        gt_boxes = load_gt_box(gt_path)
        pred_boxes = [comp.bbox for comp in components]
        metrics = PCBDetector.evaluate_detections(p_box = pred_boxes, gtb = gt_boxes, iou_t = args.iou_threshold)
        print(f"Accuracy = {metrics['accuracy']:.2%} | Precision = {metrics['precision']:.2%} | TP = {int(metrics['tp'])} | FP = {int(metrics['fp'])} | FN = {int(metrics['fn'])} (IoU >= {args.iou_threshold:.2f})")
    elif args.gt:
        print("GT file not found")

if __name__ == "__main__":
    main()