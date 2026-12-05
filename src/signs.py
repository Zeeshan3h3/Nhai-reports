"""Road signs on the road furniture drawings, counted by type and compared with Schedule C.

Two kinds of reading:
  * text, where the sign carries words: a Stop sign is the word STOP inside a red octagon (a STOP road marking on
    the carriageway has no octagon and is not counted);
  * geometry + a vision model for symbol-only signs: the vector pieces of one colour are grouped into symbols
    (red: warning-triangle borders and circles; yellow: object hazard markers and multi-chevron plates), each
    symbol is cropped from the rendered sheet, and the crops go to the vision model in numbered contact sheets
    of 24 to be classified (or rejected as "not a sign", e.g. red chainage text).
Chevron plates (amber) are already counted by drawings.chevron_signs().

    python src/signs.py            find candidates, classify (cached), print counts
"""
from __future__ import annotations

import io
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm  # noqa: E402
from diskcache import cached  # noqa: E402
from project import path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RF = path("rfDWG")
OUT = ROOT / "out" / "drawings"
CROPS = OUT / "signs"
TILE, PER_SHEET = 120, 24

RED = lambda c: c is not None and len(c) == 3 and c[0] > 0.9 and c[1] < 0.15 and c[2] < 0.15  # noqa: E731
YELLOW = lambda c: c is not None and len(c) == 3 and tuple(round(x, 2) for x in c) == (1.0, 1.0, 0.0)  # noqa: E731
COLOURS = {"red": (RED, 30, (8, 30)), "yellow": (YELLOW, 26, (9, 24))}  # piece limit, symbol size range

LABELS = ["object_hazard_marker", "single_chevron", "double_chevron", "triple_chevron", "stop", "give_way",
          "warning_triangle", "prohibitory_or_mandatory_circle", "speed_limit", "no_parking", "height_limit",
          "informatory", "not_a_sign"]


def _cluster(rects: list, tol: float = 1.5) -> list:
    """Group touching rectangles (grid-bucketed, so a sheet with thousands of pieces stays fast)."""
    cell = 30.0
    grid = defaultdict(list)
    for i, r in enumerate(rects):
        for gx in range(int(r.x0 // cell), int(r.x1 // cell) + 1):
            for gy in range(int(r.y0 // cell), int(r.y1 // cell) + 1):
                grid[(gx, gy)].append(i)
    parent = list(range(len(rects)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, r in enumerate(rects):
        g = pymupdf.Rect(r.x0 - tol, r.y0 - tol, r.x1 + tol, r.y1 + tol)
        for gx in range(int(g.x0 // cell), int(g.x1 // cell) + 1):
            for gy in range(int(g.y0 // cell), int(g.y1 // cell) + 1):
                for j in grid[(gx, gy)]:
                    if j > i and g.intersects(rects[j]):
                        parent[find(i)] = find(j)
    groups: dict[int, pymupdf.Rect] = {}
    for i, r in enumerate(rects):
        k = find(i)
        groups[k] = pymupdf.Rect(r) if k not in groups else groups[k] | r
    return list(groups.values())


@cached("sign_candidates", lambda: [RF])
def candidates() -> list[dict]:
    """Symbol-sized groups of red or yellow vector pieces on every road furniture sheet."""
    out = []
    with pymupdf.open(RF) as doc:
        for page_no, page in enumerate(doc, start=1):
            drawings = page.get_drawings()
            for colour, (test, piece_max, (lo, hi)) in COLOURS.items():
                pieces = [pymupdf.Rect(d["rect"]) for d in drawings
                          if test(d.get("fill")) and max(d["rect"].width, d["rect"].height) < piece_max]
                for r in _cluster(pieces):
                    side, short = max(r.width, r.height), min(r.width, r.height)
                    if lo <= side <= hi and short >= 0.25 * side:
                        out.append({"page": page_no, "colour": colour, "bbox": [r.x0, r.y0, r.x1, r.y1]})
    return out


def stop_signs() -> list[dict]:
    """The word STOP inside a red octagon (not BUS STOP, not a STOP marking on the road)."""
    out = []
    with pymupdf.open(RF) as doc:
        for page_no, page in enumerate(doc, start=1):
            reds = [pymupdf.Rect(d["rect"]) for d in page.get_drawings()
                    if RED(d.get("fill")) and 3 < d["rect"].width < 40]
            words = page.get_text("words")
            for i, w in enumerate(words):
                if w[4] != "STOP" or (i and words[i - 1][4] == "BUS"):
                    continue
                c = pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)
                if any(r.contains(c) for r in reds):
                    out.append({"page": page_no, "bbox": list(w[:4])})
    return out


def _crop(doc, cand: dict):
    from PIL import Image
    page = doc[cand["page"] - 1]
    r = pymupdf.Rect(cand["bbox"]) * page.rotation_matrix
    pad = max(r.width, r.height) * 0.35 + 2
    clip = pymupdf.Rect(r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad) & page.rect
    zoom = TILE / max(clip.width, clip.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip)
    return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")


def _contact_sheet(images: list):
    from PIL import Image, ImageDraw
    cols = 6
    rows = (len(images) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (TILE + 8), rows * (TILE + 22)), "white")
    draw = ImageDraw.Draw(sheet)
    for n, im in enumerate(images):
        x, y = (n % cols) * (TILE + 8), (n // cols) * (TILE + 22)
        sheet.paste(im, (x + (TILE - im.width) // 2, y + 18 + (TILE - im.height) // 2))
        draw.text((x + 2, y + 2), str(n + 1), fill="blue")
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    return buf.getvalue()


VISION_SYSTEM = """You classify road-sign symbols cropped from Indian highway road-furniture drawings (IRC:67).
Each numbered tile shows one candidate symbol (centred) with some drawing around it.
Labels:
  object_hazard_marker  yellow board with black diagonal stripes (at culverts, bridges, obstructions)
  single_chevron / double_chevron / triple_chevron  black chevron arrows on yellow (count the arrows)
  stop                  red octagon
  give_way              inverted red-bordered triangle (point down)
  warning_triangle      red-bordered triangle point up with a black symbol (hump, curve, side road, narrow road, ...)
  prohibitory_or_mandatory_circle  red-ring or blue circle sign (no U-turn, no overtaking, compulsory direction, ...)
  speed_limit           red ring with a number
  no_parking            red ring with P crossed
  height_limit          red ring with a height
  informatory           green/blue/white guide or direction board
  not_a_sign            text, a chainage label, a line, a kerb or anything that is not a sign
For warning_triangle give the symbol in `subtype` (e.g. "speed hump", "side road left", "narrow road ahead")."""

VISION_SCHEMA = {
    "type": "object",
    "properties": {"tiles": {"type": "array", "items": {"type": "object", "properties": {
        "n": {"type": "integer"}, "label": {"type": "string", "enum": LABELS}, "subtype": {"type": "string"}},
        "required": ["n", "label", "subtype"]}}},
    "required": ["tiles"],
}


@cached("sign_inventory", lambda: [RF, ROOT / "src" / "signs.py"])
def inventory() -> list[dict]:
    """Every candidate with the vision model's label (one call per contact sheet of 24 crops)."""
    cands = candidates()
    with pymupdf.open(RF) as doc:
        for start in range(0, len(cands), PER_SHEET):
            batch = cands[start:start + PER_SHEET]
            png = _contact_sheet([_crop(doc, c) for c in batch])
            ans = llm.ask_json_image(VISION_SYSTEM, f"Classify each of the {len(batch)} numbered tiles.", png,
                                     VISION_SCHEMA)
            labels = {t["n"]: t for t in ans["tiles"]}
            for n, c in enumerate(batch, start=1):
                t = labels.get(n, {})
                c["label"], c["subtype"] = t.get("label", "not_a_sign"), t.get("subtype", "")
            print(f"  classified {min(start + PER_SHEET, len(cands))} / {len(cands)}", flush=True)
    return cands


def counts() -> dict:
    """Signs by type on the drawings: vision-classified symbols, STOP from text, chevrons from drawings.py."""
    import drawings
    c = Counter(x["label"] for x in inventory() if x["label"] != "not_a_sign")
    c["stop"] = len(stop_signs())  # text is more reliable than the octagon crop
    c["chevron_plates"] = len(drawings.chevron_signs())  # amber single/double plates, counted from vector symbols
    return dict(c)


if __name__ == "__main__":
    cs = candidates()
    print(f"{len(cs)} candidate symbols:", Counter(x["colour"] for x in cs))
    if "--classify" in sys.argv:
        print(json.dumps(counts(), indent=1))
