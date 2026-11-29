import cv2
import networkx as nx
import numpy as np
from typing import List
from .schema import PinNode, NetEntry

def build_netlist(top_mask : np.ndarray, btm_mask : np.ndarray, pins : List[PinNode], snap_radius : int = 16, ray_reach : int = 24) -> List[NetEntry]:
    G = nx.Graph()
    _, top_labels = cv2.connectedComponents(top_mask)
    _, btm_labels = cv2.connectedComponents(btm_mask)
    for p in pins:
        G.add_node(p.pin_id, meta = p)
        x, y = p.xy
        if p.side in ("top", "through"):
            lbl = find_copper_label(top_labels, x, y, snap_radius, ray_reach)
            if lbl > 0:
                G.add_edge(p.pin_id, f"TOP_COPPER_{lbl}")
        if p.side in ("bottom", "through"):
            lbl = find_copper_label(btm_labels, x, y, snap_radius, ray_reach)
            if lbl > 0:
                G.add_edge(p.pin_id, f"BOTTOM_COPPER_{lbl}")
    nets : List[NetEntry] = []
    idx = 1
    for comp in nx.connected_components(G):
        pin_nodes = sorted([n for n in comp if not n.startswith(("TOP_COPPER_", "BOTTOM_COPPER_"))])
        if len(pin_nodes) < 2:
            continue

        pin_confidences = [G.nodes[n]["meta"].confi for n in pin_nodes]
        confi = round(sum(pin_confidences) / len(pin_confidences), 4)
        flags : List[str] = []
        if len(pin_nodes) >= 12:
            flags.append("high_pin_count")
        if confi < 0.60:
            flags.append("low_confidence")
        nets.append(NetEntry(net_name = f"NET_{idx:03d}", pins = pin_nodes, confi = confi, flags = flags))

        idx += 1
    return nets

def sample_region(label_map : np.ndarray, x : int, y : int, r : int) -> int:
    h, w = label_map.shape
    if x < 0 or y < 0 or x >= w or y >= h:
        return 0
    patch = label_map[max(0, y - r) : min(h, y + r + 1), max(0, x - r) : min(w, x + r + 1)]
    nonzero = patch[patch > 0]
    if len(nonzero) == 0:
        return 0
    vals, counts = np.unique(nonzero, return_counts = True)
    return int(vals[np.argmax(counts)])

def find_copper_label(label_map : np.ndarray, x : int, y : int, r : int, ray_reach : int) -> int:
    lbl = sample_region(label_map, x, y, r)
    if lbl > 0:
        return lbl
    h, w = label_map.shape
    for step in range(r + 1, ray_reach + 1, 4):
        for dx, dy in [(-step, 0), (step, 0), (0, -step), (0, step)]:
            nx_pt, ny_pt = x + dx, y + dy
            if 0 <= nx_pt < w and 0 <= ny_pt < h:
                hit = int(label_map[ny_pt, nx_pt])
                if hit > 0:
                    return hit
    return 0