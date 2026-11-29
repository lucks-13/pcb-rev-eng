import re
import json
import cv2
import numpy as np
from pathlib import Path
from typing import List, Tuple, Dict, Optional, Set
from .schema import ComponentItem, PinNode
import urllib.request
import urllib.error
import os

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("YOLO_OFFLINE", "True")

try:
    from ultralytics import YOLO
except Exception:
    YOLO = None

try:
    from paddleocr import PaddleOCR
except Exception:
    PaddleOCR = None

class PCBDetector:
    def __init__(self, parts_db_path : Path, yolo_weights : Optional[Path] = None, use_gpu : bool = False):
        with open(parts_db_path, "r", encoding = "utf-8") as f:
            self.parts_db : Dict = json.load(f)
        self.model = None
        if YOLO is not None and yolo_weights and yolo_weights.exists():
            self.model = YOLO(str(yolo_weights))
        self.ocr = None
        if PaddleOCR is not None:
            for kw in (
                {
                    "lang": "en",
                    "enable_mkldnn": False,
                    "use_doc_orientation_classify": False,
                    "use_doc_unwarping": False,
                    "use_textline_orientation": False,
                },
                {"use_angle_cls": True, "lang": "en"},
                {"lang": "en"},
            ):
                try:
                    self.ocr = PaddleOCR(**kw)
                    break
                except TypeError:
                    continue
                except Exception:
                    self.ocr = None
                    break

    def run_ocr_crops(self, img : np.ndarray, boxes : List[Tuple[int, int, int, int]]) -> List[str]:
        if self.ocr is None:
            return ["" for _ in boxes]
        h, w = img.shape[:2]
        texts : List[str] = []
        pad = 28
        for (x1, y1, x2, y2) in boxes:
            cx1, cy1 = max(0, x1 - pad), max(0, y1 - pad)
            cx2, cy2 = min(w, x2 + pad), min(h, y2 + pad)
            crop = img[cy1:cy2, cx1:cx2]
            if crop.size == 0:
                texts.append("")
                continue
            crop_up = cv2.resize(crop, None, fx = 2.0, fy = 2.0, interpolation = cv2.INTER_CUBIC)
            found : List = []
            for c_img in (crop_up, cv2.flip(crop_up, 1)):
                try:
                    if hasattr(self.ocr, "predict"):
                        res = self.ocr.predict(c_img)
                        if res:
                            for item in res:
                                text_list = item.get("rec_texts", []) if isinstance(item, dict) else getattr(item, "rec_texts", [])
                                scores_list = item.get("rec_scores", []) if isinstance(item, dict) else getattr(item, "rec_scores", [])
                                for txt, conf in zip(text_list, scores_list):
                                    if float(conf) >= 0.40 and str(txt).strip():
                                        found.append(str(txt).strip())
                    else:
                        result = self.ocr.ocr(c_img, cls = True)
                        if result and result[0]:
                            for line in result[0]:
                                txt, conf = line[1][0], line[1][1]
                                if conf >= 0.40 and txt.strip():
                                    found.append(txt.strip())
                except Exception:
                    pass
                if found:
                    break
            texts.append(" | ".join(found))
        return texts

    def parse_value_token(self, upper : str, designator : str) -> str:
        tokens = re.findall(r"(?<![A-Z0-9])(\d+(?:[U|K|M|R|N|P]\d+|\.\d+\s*(?:K|M|R|U|N|P|UH|NH|MH|PF|NF|UF|OHM|V)?|\s*(?:K|M|R|U|N|P|UH|NH|MH|PF|NF|UF|OHM|V)))(?![A-Z0-9])", upper)
        for tok in tokens:
            cleaned = tok.strip()
            if cleaned and cleaned != designator:
                return cleaned
        return ""

    def ollama_refine_metadata(self, ocr_text : str, designator : str, part_type : str, value : str, footprint : str, model : str = "qwen2.5:3b", host : str = "http://localhost:11434") -> Optional[Dict[str, str]]:
        if not ocr_text.strip():
            return None
        prompt = (
            "Return ONLY a JSON object with keys "
            '"designator", "part_type", "value", "footprint". '
            'Allowed part_type: ["resistor", "capacitor", "inductor", "diode", "ic", "transistor", "connector", "unknown"]. '
            f"OCR: {ocr_text!r}, designator: {designator!r}, type: {part_type!r}, value: {value!r}, footprint: {footprint!r}"
        )
        payload = json.dumps({
            "model" : model,
            "prompt" : prompt,
            "stream" : False,
            "format" : "json",
            "options" : {"temperature" : 0.1}
        }).encode("utf-8")
        try:
            req = urllib.request.Request(f"{host.rstrip('/')}/api/generate", data = payload, headers = {"Content-Type" : "application/json"}, method = "POST")
            with urllib.request.urlopen(req, timeout = 3.0) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            parsed = json.loads(body.get("response", ""))
            if isinstance(parsed, dict):
                return {k : str(v).strip() for k, v in parsed.items() if v is not None}
        except Exception:
            return None
        return None   

    def infer_part_metadata(self, ocr_text : str, raw_cls : str, use_ollama : bool = False) -> Tuple[str, str, str, str, float, bool, str]:
        upper = ocr_text.upper()
        des_match = re.search(r"(?<![A-Z0-9])([RCDULJQT]\d+)(?![A-Z0-9])", upper)
        designator = des_match.group(1) if des_match else ""
        parsed_val = self.parse_value_token(upper, designator)
        for part_key, info in self.parts_db.get("known_parts", {}).items():
            if re.search(rf"(?<![A-Z0-9]){re.escape(part_key.upper())}(?![A-Z0-9])", upper):
                ptype = info.get("part_type", "ic")
                default_prefix = {"resistor" : "R", "capacitor" : "C", "ic" : "U", "diode" : "D", "inductor" : "L"}.get(ptype, "U")
                des = designator or f"{default_prefix}_{part_key.upper()}"
                val = parsed_val or info.get("default_value", part_key)
                return (des, ptype, val, info.get("footprint", "SOIC-8"), 0.88, False, f"Matched {part_key} from OCR : {ocr_text}")
        prefix = designator[0] if designator else ""
        type_map = {
            "R" : ("resistor", "0805", "R_UNK?"),
            "C" : ("capacitor", "0805", "C_UNK?"),
            "U" : ("ic", "SOIC-8", "IC_UNK?"),
            "D" : ("diode", "SOD-123", "D_UNK?"),
            "L" : ("inductor", "0805", "L_UNK?"),
            "J" : ("connector", "HDR-1X4", "CONN_UNK?"),
            "Q" : ("transistor", "SOT-23", "Q_UNK?"),
            "T" : ("transistor", "SOT-23", "T_UNK?")
        }
        if prefix in type_map:
            ptype, fp, default_val = type_map[prefix]
            val = parsed_val if parsed_val else default_val
            needs_review = (parsed_val == "") or (ptype in ("capacitor", "inductor", "ic", "transistor"))
            notes = f"OCR : {ocr_text}" if ocr_text else "Designator inferred, verify value/footprint"
            if use_ollama and needs_review and ocr_text:
                hint = self.ollama_refine_metadata(ocr_text, designator, ptype, val, fp)
                if hint:
                    allowed_types = {"resistor", "capacitor", "inductor", "diode", "ic", "transistor", "connector", "unknown"}
                    if hint.get("part_type", "").lower() in allowed_types:
                        ptype = hint["part_type"].lower()
                    if hint.get("value") and val.endswith("UNK?"):
                        val = hint["value"]
                    if hint.get("footprint") and fp == "UNKNOWN":
                        fp = hint["footprint"]
                    notes = f"{notes} | Ollama hint applied (review)"
            return designator, ptype, val, fp, 0.75 if parsed_val else 0.65, needs_review, notes
        if parsed_val:
            return ("", raw_cls or "unknown", parsed_val, "UNKNOWN", 0.55, True, f"OCR value candidate : {ocr_text}")
        return ("", raw_cls or "unknown", "UNK?", "UNKNOWN", 0.40, True, f"Unclassified part, OCR : {ocr_text}" if ocr_text else "Unclassified part, no OCR text")

    def fallback_boxes(self, img: np.ndarray) -> List[Tuple[str, Tuple[int, int, int, int]]]:
        h, w = img.shape[:2]
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit = 2.0, tileGridSize = (8, 8))
        norm = clahe.apply(gray)
        blur = cv2.GaussianBlur(norm, (3, 3), 0)
        raw_blur = cv2.GaussianBlur(gray, (3, 3), 0)
        bg_med = float(np.median(raw_blur))
        p15 = float(np.percentile(raw_blur, 15))
        dark_thresh = int(np.clip(p15 + 0.25 * (bg_med - p15), 15, max(20, bg_med - 6.0)))
        _, dark_mask = cv2.threshold(raw_blur, dark_thresh, 255, cv2.THRESH_BINARY_INV)
        low_edge = int(np.clip(0.66 * bg_med, 25, 120))
        high_edge = int(np.clip(1.33 * bg_med, low_edge + 30, 220))
        edges = cv2.Canny(blur, low_edge, high_edge)
        small_k = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        dark_clean = cv2.morphologyEx(dark_mask, cv2.MORPH_OPEN, small_k, iterations = 1)
        dark_clean = cv2.morphologyEx(dark_clean, cv2.MORPH_CLOSE, small_k, iterations = 1)
        edge_closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, small_k, iterations = 1)
        contours_dark, _ = cv2.findContours(dark_clean, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contours_edge, _ = cv2.findContours(edge_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contours = list(contours_dark) + list(contours_edge)
        candidates: List[Tuple[int, Tuple[int, int, int, int]]] = []
        min_w = max(16, int(0.010 * w))
        min_h = max(16, int(0.012 * h))
        min_area = max(260, int(0.00015 * w * h))
        max_area = int(0.06 * w * h)
        border = 4
        for cnt in contours:
            x, y, bw, bh = cv2.boundingRect(cnt)
            x2, y2 = x + bw, y + bh
            if x <= border or y <= border or x2 >= w - border or y2 >= h - border:
                continue
            if bw < min_w or bh < min_h:
                continue
            area = bw * bh
            if not (min_area <= area <= max_area):
                continue
            cnt_area = cv2.contourArea(cnt)
            rect_fill = cnt_area / max(1.0, float(area))
            if rect_fill < 0.10:
                continue
            aspect = bw / max(1, bh)
            if not (0.20 <= aspect <= 5.0):
                continue
            aspect_penalty = 1.0 if 0.35 <= aspect <= 3.5 else 0.75
            score = int(10000 * rect_fill * aspect_penalty)
            candidates.append((score, area, x, y, (x, y, x2, y2)))
        candidates.sort(key=lambda item: (-item[0], -item[1], item[2], item[3]))
        selected: List[Tuple[int, int, int, int]] = []
        for _, _, _, _, box in candidates:

        selected: List[Tuple[int, int, int, int]] = []
        for _, box in candidates:
            if any(self.iou(box, prev) > 0.40 or self.containment(box, prev) >= 0.75 for prev in selected):
                continue
            selected.append(box)
            if len(selected) >= 60:
                break
        return [("candidate", box) for box in selected]

    @staticmethod
    def iou(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
        ax1, ay1, ax2, ay2 = a
        bx1, by1, bx2, by2 = b
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = min(ax2, bx2), min(ay2, by2)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        inter = (ix2 - ix1) * (iy2 - iy1)
        area_a = max(1, (ax2 - ax1) * (ay2 - ay1))
        area_b = max(1, (bx2 - bx1) * (by2 - by1))
        return inter / float(area_a + area_b - inter)

    @staticmethod
    def containment(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
        ax1, ay1, ax2, ay2 = a
        bx1, by1, bx2, by2 = b
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = max(ax2, bx2), max(ay2, by2)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        inter = (ix2 - ix1) * (iy2 - iy1)
        area_a = max(1, (ax2 - ax1) * (ay2 - ay1))
        return inter / float(area_a)

    @classmethod
    def evaluate_detections(cls, p_box : List[Tuple[int, int, int, int]], gtb : List[Tuple[int, int, int, int]], iou_t : float = 0.30, ntn : int = 0) -> Dict[str, float]:
        mgt : Set[int] = set()
        tp = 0
        fp = 0
        for pred_box in p_box:
            b_gt_idx : Optional[int] = None
            b_iou = iou_t
            for gt_idx, gt_box in enumerate(gtb):
                if gt_idx in mgt:
                    continue
                score = cls.iou(pred_box, gt_box)
                if score >= b_iou:
                    b_iou = score
                    b_gt_idx = gt_idx
            if b_gt_idx is not None:
                mgt.add(b_gt_idx)
                tp += 1
            else:
                fp += 1
        fn = max(0, len(gtb) - tp)
        tn = max(0, ntn)
        precision = tp / float(tp + fp) if (tp + fp) > 0 else (1.0 if fn == 0 else 0.0)
        recall = tp / float(tp + fn) if (tp + fn) > 0 else (1.0 if fp == 0 else 0.0)
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
        denom = tp + fp + fn + tn
        accuracy = (tp + tn) / float(denom) if denom > 0 else 1.0
        return {
            "tp" : float(tp),
            "fp" : float(fp),
            "fn" : float(fn),
            "tn" : float(tn),
            "precision" : round(precision, 4),
            "recall" : round(recall, 4),
            "f1" : round(f1, 4),
            "accuracy" : round(accuracy, 4)
        }

    def gen_pins_for_component(self, comp: ComponentItem, side: str = "top") -> List[PinNode]:
        x1, y1, x2, y2 = comp.bbox
        fp_info = self.parts_db.get("footprints", {}).get(comp.footprint, {})
        pin_labels = fp_info.get("pins", ["1", "2"])
        n = len(pin_labels)
        pins: List[PinNode] = []
        mid_y = (y1 + y2) // 2
        if n == 2:
            pts = [(x1, mid_y), (x2, mid_y)]
        else:
            half = max(1, n // 2)
            pts = []
            for i in range(n):
                if i < half:
                    frac = (i + 0.5) / half
                    pts.append((x1, int(y1 + frac * (y2 - y1))))
                else:
                    frac = (i - half + 0.5) / max(1, n - half)
                    pts.append((x2, int(y1 + frac * (y2 - y1))))
        pin_conf = round(comp.confi * 0.85, 4)
        for label, xy in zip(pin_labels, pts):
            pins.append(PinNode(pin_id = f"{comp.designator}.{label}", designator = comp.designator, pin_num = str(label), side = side, xy = xy, confi = pin_conf))
        return pins

    def detect(self, top_img : np.ndarray, btm_img : np.ndarray, vias_xy : List[Tuple[int, int]]) -> Tuple[List[ComponentItem], List[PinNode]]:
        raw_detections : List[Tuple[str, str, Tuple[int, int, int,int]]] = []
        if self.model is not None:
            for side_name, img in [("top", top_img), ("bottom", btm_img)]:
                results = self.model.predict(img, verbose = False)
                for r in results:
                    names = r.names
                    for box in r.boxes:
                        cls_id = int(box.cls[0])
                        cls_name = names.get(cls_id, str(cls_id))
                        bx1, by1, bx2, by2 = map(int, box.xyxy[0].tolist())
                        raw_detections.append((side_name, cls_name, (bx1, by1, bx2, by2)))
        else:
            for side_name, img in [("top", top_img), ("bottom", btm_img)]:
                for cls_name, bbox in self.fallback_boxes(img):
                    raw_detections.append((side_name, cls_name, bbox))
        components : List[ComponentItem] = []
        pins : List[PinNode] = []
        u_d : Set[str] = set()
        auto_idx : Dict[str, int] = {}
        for side_name, cls_name, bbox in raw_detections:
            src_img = top_img if side_name == "top" else btm_img
            ocr_txt = self.run_ocr_crops(src_img, [bbox])[0]
            des, ptype, val, fp, conf, review, notes = self.infer_part_metadata(ocr_txt, cls_name)
            if not des:
                prefix = {"resistor" : "R", "capacitor" : "C", "ic" : "U", "diode" : "D", "inductor" : "L", "transistor" : "Q", "connector" : "J"}.get(ptype, "X")
                auto_idx[prefix] = auto_idx.get(prefix, 0) + 1
                des = f"{prefix}_AUTO_{auto_idx[prefix]}"
            if des in u_d:
                original_des = des
                suffix = side_name[0].upper()
                duplicate_idx = 1
                des = f"{original_des}_{suffix}"
                while des in u_d:
                    duplicate_idx += 1
                    des = f"{original_des}_{suffix}{duplicate_idx}"
                review = True
                notes = f"{notes} | Disambiguated duplicate designator".strip(" |")
            u_d.add(des)
            comp = ComponentItem(designator = des, part_type = ptype, value = val, footprint = fp, bbox = bbox, confi = conf, needs_review = review, notes = notes)
            components.append(comp)
            pins.extend(self.gen_pins_for_component(comp, side = side_name))
        for idx, (vx, vy) in enumerate(vias_xy, start = 1):
            via_id  = f"VIA_{idx:03d}"
            pins.append(PinNode(pin_id = f"{via_id}.1", designator = via_id, pin_num = "1", side = "through", xy = (int(vx), int(vy)), confi = 0.75))
        return components, pins