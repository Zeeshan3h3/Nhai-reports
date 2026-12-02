"""Phase 3: link items from different documents into one node per real thing.

1. Build an existing -> design chainage map from anchors the schedules give
   (project ends, realignments, bypasses), refined with confidently matched bridges.
2. Convert every existing chainage to design chainage.
3. Match items of compatible kinds by chainage + attributes (config/linking.yaml).
4. Match range items (TCS segments) by overlap.

Usage:  python src/linker.py
Output: out/graph/chainage_map.csv, out/graph/nodes.csv, out/graph/mentions.csv
"""
from __future__ import annotations

import bisect
import csv
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ITEMS = ROOT / "out" / "items" / "items.csv"
OUT = ROOT / "out" / "graph"
CFG = yaml.safe_load((ROOT / "config/linking.yaml").read_text(encoding="utf-8"))


def load_items() -> list[dict]:
    with open(ITEMS, encoding="utf-8") as f:
        items = list(csv.DictReader(f))
    for i in items:
        i["attrs"] = json.loads(i["attrs"])
        for k in ("ch_start", "ch_end"):
            i[k] = float(i[k]) if i[k] else None
    return items


# ---------------------------------------------------------------- chainage map

class ChainageMap:
    """Piecewise-linear existing -> design conversion through anchor points."""

    def __init__(self, anchors: list[tuple[float, float, str]]):
        anchors = sorted(anchors)
        kept = []
        for a in anchors:  # both sides must increase, or the anchor is dropped
            if not kept or (a[0] > kept[-1][0] and a[1] > kept[-1][1]):
                kept.append(a)
        self.anchors = kept
        self.xs = [a[0] for a in kept]

    def __call__(self, existing: float) -> float:
        xs, a = self.xs, self.anchors
        i = bisect.bisect_left(xs, existing)
        if i == 0:
            return existing + (a[0][1] - a[0][0])
        if i == len(xs):
            return existing + (a[-1][1] - a[-1][0])
        (x0, y0, _), (x1, y1, _) = a[i - 1], a[i]
        return y0 + (existing - x0) * (y1 - y0) / (x1 - x0)


def base_anchors(items: list[dict]) -> tuple[list, list]:
    """Anchors from the schedules themselves, and the existing ranges left as old road."""
    anchors, old_road = [], []
    existing_ends = [i for i in items if i["kind"] == "project_segment" and i["ch_start"] is not None]
    design_tcs = [i for i in items if i["kind"] == "tcs_segment" and i["doc"] == "schB"]
    if existing_ends and design_tcs:
        anchors.append((min(i["ch_start"] for i in existing_ends), min(i["ch_start"] for i in design_tcs),
                        "project start (Sch A project highway / Sch B TCS)"))
        anchors.append((max(i["ch_end"] for i in existing_ends), max(i["ch_end"] for i in design_tcs),
                        "project end (Sch A project highway / Sch B TCS)"))
    for i in items:
        if i["kind"] in ("realignment", "bypass") and i["attrs"].get("existing_from"):
            ex0, ex1 = i["attrs"]["existing_from"], i["attrs"]["existing_to"]
            label = f"{i['kind']} {i['attrs'].get('name', '')} (Sch B {i['section']}, p{i['page']})".replace("  ", " ")
            anchors += [(ex0, i["ch_start"], label + " start"), (ex1, i["ch_end"], label + " end")]
            old_road.append((ex0, ex1, label))
    return anchors, old_road


# ---------------------------------------------------------------- matching

def design_ch(item: dict, cmap: ChainageMap) -> float | None:
    if item["ch_start"] is None:
        return None
    return cmap(item["ch_start"]) if item["ch_basis"] == "existing" else item["ch_start"]


def size_gap(a: dict, b: dict) -> float:
    """Small extra cost when sizes disagree; it never blocks a match (size changes are Phase 4 findings)."""
    sa, sb = a["attrs"].get("span"), b["attrs"].get("span")
    return 5.0 if isinstance(sa, float) and isinstance(sb, float) and sb < sa else 0.0


def match_group(name: str, spec: dict, items: list[dict], cmap: ChainageMap, old_road: list):
    side_a = [i for i in items if i["doc"] == spec["side_a"]["doc"] and i["kind"] in spec["side_a"]["kinds"]]
    side_b = [i for i in items if i["doc"] == spec["side_b"]["doc"] and i["kind"] in spec["side_b"]["kinds"]]
    tol, margin, penalty = spec["tolerance_m"], spec["unsure_margin_m"], spec["b_new_penalty_m"]

    def on_old_road(item):
        ch = item["ch_start"]
        return item["ch_basis"] == "existing" and ch is not None and any(ex0 <= ch <= ex1 for ex0, ex1, _ in old_road)

    pairs = []
    for a in side_a:
        da = design_ch(a, cmap)
        if da is None or on_old_road(a):  # the new road leaves the old line here: no partner expected
            continue
        for b in side_b:
            db = design_ch(b, cmap)
            if db is None or abs(da - db) > tol:
                continue
            score = abs(da - db) + (penalty if b["tag"] == "new" else 0) + size_gap(a, b)
            pairs.append((score, abs(da - db), a["item_id"], b["item_id"]))
    pairs.sort()

    by_id = {i["item_id"]: i for i in side_a + side_b}
    best_a: dict[str, list[float]] = {}
    best_b: dict[str, list[float]] = {}
    for score, _, ia, ib in pairs:
        best_a.setdefault(ia, []).append(score)
        best_b.setdefault(ib, []).append(score)

    used_a, used_b, links = set(), set(), []
    for score, gap, ia, ib in pairs:
        if ia in used_a or ib in used_b:
            continue
        used_a.add(ia)
        used_b.add(ib)
        rivals = [s for s in best_a[ia][1:] + best_b[ib][1:] if s - score < margin]
        far = gap > spec.get("sure_max_gap_m", tol)
        links.append((ia, ib, gap, "unsure" if rivals or far else "sure"))

    nodes, mentions = [], []
    for n, (ia, ib, gap, conf) in enumerate(links, start=1):
        a, b = by_id[ia], by_id[ib]
        nid = f"{name}-{int(design_ch(b, cmap)):06d}"
        nodes.append({"node_id": nid, "group": name, "design_ch": design_ch(b, cmap),
                      "status": "linked", "confidence": conf, "gap_m": round(gap, 1),
                      "a_item": ia, "b_item": ib})
    for i in side_a:
        if i["item_id"] in used_a:
            continue
        da = design_ch(i, cmap)
        on_old = next((lab for ex0, ex1, lab in old_road if i["ch_start"] is not None and ex0 <= i["ch_start"] <= ex1), "")
        status = "a_only_on_old_road" if on_old else "a_only"
        nodes.append({"node_id": f"{name}-{int(da or 0):06d}-A", "group": name, "design_ch": da, "status": status,
                      "confidence": "", "gap_m": "", "a_item": i["item_id"], "b_item": "", "note": on_old})
    for i in side_b:
        if i["item_id"] in used_b:
            continue
        db = design_ch(i, cmap)
        status = "b_only_new" if i["tag"] == "new" else "b_only"
        nodes.append({"node_id": f"{name}-{int(db or 0):06d}-B", "group": name, "design_ch": db, "status": status,
                      "confidence": "", "gap_m": "", "a_item": "", "b_item": i["item_id"]})
    return nodes


def match_segments(name: str, spec: dict, items: list[dict]):
    side_a = [i for i in items if i["doc"] == spec["side_a"]["doc"] and i["kind"] in spec["side_a"]["kinds"]]
    side_b = [i for i in items if i["doc"] == spec["side_b"]["doc"] and i["kind"] in spec["side_b"]["kinds"]]
    nodes, used = [], set()
    for a in side_a:
        best, best_overlap = None, 0.0
        for b in side_b:
            overlap = min(a["ch_end"], b["ch_end"]) - max(a["ch_start"], b["ch_start"])
            if overlap > best_overlap:
                best, best_overlap = b, overlap
        if best is None:
            nodes.append({"node_id": f"{name}-{int(a['ch_start']):06d}-A", "group": name, "design_ch": a["ch_start"],
                          "status": "a_only", "a_item": a["item_id"], "b_item": ""})
            continue
        used.add(best["item_id"])
        same = a["ch_start"] == best["ch_start"] and a["ch_end"] == best["ch_end"]
        nodes.append({"node_id": f"{name}-{int(a['ch_start']):06d}", "group": name, "design_ch": a["ch_start"],
                      "status": "linked", "confidence": "sure" if same else "unsure",
                      "gap_m": abs(a["ch_start"] - best["ch_start"]) + abs(a["ch_end"] - best["ch_end"]),
                      "a_item": a["item_id"], "b_item": best["item_id"]})
    for b in side_b:
        if b["item_id"] not in used:
            nodes.append({"node_id": f"{name}-{int(b['ch_start']):06d}-B", "group": name, "design_ch": b["ch_start"],
                          "status": "b_only", "a_item": "", "b_item": b["item_id"]})
    return nodes


# ---------------------------------------------------------------- run

def build_graph(items: list[dict]):
    """Chainage map + links for a list of items. Returns (cmap, extra_anchors, nodes, mentions)."""
    by_id = {i["item_id"]: i for i in items}
    anchors, old_road = base_anchors(items)
    cmap = ChainageMap(anchors)
    # refine: bridges that link closely become extra anchors, then everything is matched again
    bridge_nodes = match_group("bridge", CFG["groups"]["bridge"], items, cmap, old_road)
    extra = []
    for n in bridge_nodes:
        if n["status"] == "linked" and n["confidence"] == "sure" and n["gap_m"] <= CFG["anchor_refine_max_gap_m"]:
            a, b = by_id[n["a_item"]], by_id[n["b_item"]]
            extra.append((a["ch_start"], b["ch_start"], f"bridge match {a['item_id']} = {b['item_id']}"))
    cmap = ChainageMap(anchors + extra)

    nodes = []
    for name, spec in CFG["groups"].items():
        nodes += match_group(name, spec, items, cmap, old_road)
    for name, spec in CFG["segments"].items():
        nodes += match_segments(name, spec, items)

    mentions = []
    for n in nodes:
        for side in ("a_item", "b_item"):
            if n.get(side):
                i = by_id[n[side]]
                mentions.append({"node_id": n["node_id"], "side": side[0], "item_id": i["item_id"], "doc": i["doc"],
                                 "kind": i["kind"], "tag": i["tag"], "ch_basis": i["ch_basis"],
                                 "ch_raw": i["ch_start"], "ch_design": design_ch(i, cmap), "page": i["page"],
                                 "section": i["section"], "attrs": json.dumps(i["attrs"], ensure_ascii=False)})
    return cmap, extra, nodes, mentions


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cmap, extra, nodes, mentions = build_graph(load_items())

    with open(OUT / "chainage_map.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["existing_m", "design_m", "offset_m", "source"])
        for x, y, src in cmap.anchors:
            w.writerow([x, y, y - x, src])
    node_fields = ["node_id", "group", "design_ch", "status", "confidence", "gap_m", "a_item", "b_item", "note"]
    with open(OUT / "nodes.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=node_fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(sorted(nodes, key=lambda n: (n["group"], n["design_ch"] or 0)))
    with open(OUT / "mentions.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(mentions[0]))
        w.writeheader()
        w.writerows(mentions)

    print(f"chainage map: {len(cmap.anchors)} anchors ({len(extra)} from bridge matches)")
    for x, y, src in cmap.anchors:
        print(f"  existing {x:>9.0f} -> design {y:>9.0f}  offset {y - x:>6.0f}  {src[:70]}")
    print("\nlinks per group:")
    groups = sorted({n["group"] for n in nodes})
    for g in groups:
        counts: dict[str, int] = {}
        for n in nodes:
            if n["group"] == g:
                key = n["status"] + (f"/{n['confidence']}" if n.get("confidence") else "")
                counts[key] = counts.get(key, 0) + 1
        print(f"  {g:10} " + "  ".join(f"{k}={v}" for k, v in sorted(counts.items())))


if __name__ == "__main__":
    main()
