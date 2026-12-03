"""Read the DPR drawings (vector PDFs exported from CAD).

The plan & profile sheets carry a data box for every horizontal curve:

    HIP CH. 120+927.84 KM
    R = 360.000 m        Lc = 54.092 m
    Ls1 = 130.000 m      Ls2 = 130.000 m
    N = ...  E = ...     Δ = ...
    Design Speed (V) = 80 km/h
    e(%) = 7.0

hip_boxes() reads every such box with its sheet, so the drawings can be
checked against the curve report, the schedules and IRC.
Results are cached in out/drawings/ (parsing 83 sheets takes a while).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
DRAWINGS = {
    "ppDWG": ROOT / "data/drawings/NH 753B - Plan & Profile.pdf",
    "rfDWG": ROOT / "data/drawings/Netrang Road Furniture Drawing.pdf",
    "tcsDWG": ROOT / "data/tcs/NH 753B TCS -02-09-2026.pdf",
}
DRAWING_NAMES = {"ppDWG": "Plan & profile drawing", "rfDWG": "Road furniture drawing", "tcsDWG": "TCS drawing"}
CACHE = ROOT / "out" / "drawings"

HIP_START = re.compile(r"HIP CH\.\s*(\d+)\+(\d+(?:\.\d+)?)")
# each field read on its own, so one clipped or missing field does not hide the whole box
FIELDS = {
    "radius": r"R\s*=\s*([\d.]+)\s*m",
    "arc_length": r"Lc\s*=\s*([\d.]+)\s*m",
    "ls1": r"Ls1\s*=\s*([\d.]+|NR)",
    "ls2": r"Ls2\s*=\s*([\d.]+|NR)",
    "north": r"N\s*=\s*([\d.]{6,})",
    "east": r"E\s*=\s*([\d.]{6,})",
    "speed": r"Design Speed \(V\)\s*=\s*(\d+)\s*km/h",
    "superelevation": r"e\(%\)\s*=\s*([\d.]+|NC)",
}


def _num(text: str) -> float | None:
    return None if text in ("NR", "NC") else float(text)


def _parse_box(chunk: str) -> tuple[dict, list[str]]:
    """Read the fields of one curve box; return (values, names of fields that could not be read)."""
    values, missing = {}, []
    for name, pattern in FIELDS.items():
        m = re.search(pattern, chunk)
        if m:
            values[name] = _num(m.group(1))
        else:
            values[name] = None
            missing.append(name)
    return values, missing


def hip_boxes(refresh: bool = False) -> list[dict]:
    """Every curve data box on the plan & profile sheets, one per HIP (repeats on match-line sheets dropped)."""
    path = DRAWINGS["ppDWG"]
    cache = CACHE / "hip_boxes.json"
    if cache.exists() and not refresh and cache.stat().st_mtime > path.stat().st_mtime:
        return json.loads(cache.read_text(encoding="utf-8"))
    seen: dict[float, dict] = {}
    with pymupdf.open(path) as doc:
        for page_no, page in enumerate(doc, start=1):
            text = page.get_text()
            starts = list(HIP_START.finditer(text))
            for n, m in enumerate(starts):
                # a box runs from its "HIP CH." line to the next box (or ~400 characters at most)
                end = starts[n + 1].start() if n + 1 < len(starts) else m.end() + 400
                chunk = text[m.end():min(end, m.end() + 400)]
                ch = int(m.group(1)) * 1000 + float(m.group(2))
                key = round(ch, 2)
                values, missing = _parse_box(chunk)
                if key in seen:
                    seen[key]["also_on_pages"].append(page_no)
                    if seen[key]["missing"] and len(missing) < len(seen[key]["missing"]):
                        seen[key].update(values, missing=missing, page=page_no)  # keep the more complete copy
                    continue
                seen[key] = {"source": "ppDWG", "page": page_no, "also_on_pages": [], "hip_ch": ch,
                             "label": f"HIP CH. {m.group(1)}+{m.group(2)}", **values, "missing": missing}
    boxes = sorted(seen.values(), key=lambda b: b["hip_ch"])
    CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(boxes, indent=1), encoding="utf-8")
    return boxes


def _chainage_axis(words) -> tuple[float, float] | None:
    """Fit chainage = a*y + b from the 20 m tick labels of the profile (unrotated sheet space).

    Other chainage labels on the sheet (a key-plan scale, notes) are dropped as outliers
    until every remaining tick lies within 2 m of the line.
    """
    import statistics
    ticks = [(int(w[4][:3]) * 1000 + int(w[4][4:]), (w[1] + w[3]) / 2)
             for w in words if re.fullmatch(r"\d{3}\+\d{3}", w[4]) and 70 < w[0] < 110]
    while len(ticks) >= 5:
        a, b = statistics.linear_regression([y for _, y in ticks], [c for c, _ in ticks])
        errors = [abs(a * y + b - c) for c, y in ticks]
        if max(errors) <= 2:
            return a, b
        ticks.pop(errors.index(max(errors)))
    return None


def profile_items(refresh: bool = False) -> dict:
    """Grades and culverts read from the plan & profile sheets, each placed at a design chainage.

    grades:   'G=-1.57%' labels on the profile, at the chainage of the label.
    culverts: 'BOX CULVERT' labels with their size ('1X3.0m'); on profile sheets the chainage comes
              from the sheet's axis, on culvert sheets from the printed 'CHAINAGE: 124+540'.
    """
    path = DRAWINGS["ppDWG"]
    cache = CACHE / "profile_items.json"
    if cache.exists() and not refresh and cache.stat().st_mtime > path.stat().st_mtime:
        return json.loads(cache.read_text(encoding="utf-8"))
    grades, culverts, covered = [], [], []
    with pymupdf.open(path) as doc:
        for page_no, page in enumerate(doc, start=1):
            page.set_rotation(0)
            words = page.get_text("words")
            text = page.get_text()
            axis = _chainage_axis(words)
            if axis:
                a, b = axis
                ys = [(w[1] + w[3]) / 2 for w in words if re.fullmatch(r"\d{3}\+\d{3}", w[4]) and 70 < w[0] < 110]
                covered.append([round(a * min(ys) + b), round(a * max(ys) + b), page_no])
                for w in words:
                    if m := re.fullmatch(r"G=(-?\d+(?:\.\d+)?)%", w[4]):
                        grades.append({"page": page_no, "ch": round(a * (w[1] + w[3]) / 2 + b, 1),
                                       "grade_pct": float(m.group(1)), "label": w[4], "bbox": list(w[:4])})
            for w in words:
                if w[4] != "CULVERT":
                    continue
                cy = (w[1] + w[3]) / 2
                near = [x for x in words if abs(x[0] - w[0]) < 40 and abs((x[1] + x[3]) / 2 - cy) < 60 and x is not w]
                size = next((x[4] for x in near if re.fullmatch(r"\d[xX]\d+(?:\.\d+)?m?", x[4])), None)
                kind = "box" if any(x[4] == "BOX" for x in near) else "pipe" if any(x[4] in ("PIPE", "HPC") for x in near) else "?"
                printed = re.search(r"CHAINAGE:\s*(\d{3})\+(\d{3})", " ".join(x[4] for x in near))
                if printed:
                    ch, how = int(printed.group(1)) * 1000 + int(printed.group(2)), "printed"
                elif axis:
                    ch, how = round(axis[0] * cy + axis[1], 1), "axis"
                else:
                    continue
                culverts.append({"page": page_no, "ch": ch, "chainage_from": how, "kind": kind, "size": size,
                                 "bbox": list(w[:4])})
    result = {"grades": grades, "culverts": culverts, "covered": covered}
    CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


LAYER = re.compile(r"(\d+)\s*mm\s*(REINFORCED WMM|WMM|DBM|BC|SDBC|GSB|PQC|DLC|SUBGRADE)")
LAYER_NAMES = {"REINFORCED WMM": "Reinforced WMM", "WMM": "WMM", "DBM": "DBM", "BC": "BC", "SDBC": "SDBC",
               "GSB": "GSB", "PQC": "PQC", "DLC": "DLC", "SUBGRADE": "Subgrade"}


def tcs_layers() -> list[dict]:
    """Pavement layers called out on each typical cross-section sheet.

    Only the first callout of each layer is kept per sheet (main carriageway; the same callouts repeat
    for the other carriageway). A '300mm SUBGRADE' under the earthen shoulder is a separate callout and
    is ignored in favour of the main carriageway subgrade (the thicker one).
    """
    out = []
    with pymupdf.open(DRAWINGS["tcsDWG"]) as doc:
        for page_no, page in enumerate(doc, start=1):
            text = page.get_text()
            name = re.search(r"TCS-\s?(\d+[A-Z]?)", text)
            if not name:
                continue
            layers: dict[str, float] = {}
            for m in LAYER.finditer(text):
                layer = LAYER_NAMES[m.group(2)]
                mm = float(m.group(1))
                if layer == "Subgrade":
                    layers[layer] = max(layers.get(layer, 0), mm)
                else:
                    layers.setdefault(layer, mm)
            if layers:
                out.append({"source": "tcsDWG", "page": page_no, "tcs": f"TCS-{name.group(1)}",
                            "rigid": "PQC" in layers, "layers": layers})
    return out


CH_RE = re.compile(r"(\d{3})\+(\d{3})")
SPAN_RE = re.compile(r"(\d+)\s*[xX]\s*(\d+(?:\.\d+)?)")
STRUCT_TYPES = {"B.C": "box_culvert", "P.C": "pipe_culvert", "PUP": "pup", "VUP": "vup", "LVUP": "lvup",
                "SVUP": "svup", "MNB": "minor_bridge", "MJB": "major_bridge", "C.S": "canal_syphon"}


def structure_tables(refresh: bool = False) -> list[dict]:
    """The 'STRUCTURE DETAIL' tables on the road furniture sheets (existing and proposed columns).

    Read by position: for each CHAINAGE label, the values on the same visual row under the
    EXISTING and PROPOSED headers, then the TYPE, PROPOSED (action) and SPAN rows below it.
    """
    path = DRAWINGS["rfDWG"]
    cache = CACHE / "structure_tables.json"
    if cache.exists() and not refresh and cache.stat().st_mtime > path.stat().st_mtime:
        return json.loads(cache.read_text(encoding="utf-8"))
    out, seen = [], set()
    with pymupdf.open(path) as doc:
        for page_no, page in enumerate(doc, start=1):
            raw = page.get_text("words")
            words = [(pymupdf.Rect(w[:4]) * page.rotation_matrix, w[4], w[:4]) for w in raw]
            cy = lambda r: (r.y0 + r.y1) / 2  # noqa: E731
            for rect, text, unrot in words:
                if text != "CHAINAGE":
                    continue
                heads = {t: (r.x0 + r.x1) / 2 for r, t, _ in words
                         if t in ("EXISTING", "PROPOSED") and 0 < cy(rect) - cy(r) < 16 and rect.x1 - 5 < r.x0 < rect.x1 + 160}
                if len(heads) < 2:
                    continue
                row_h = max(4.0, cy(rect) - min(cy(r) for r, t, _ in words if t in heads and 0 < cy(rect) - cy(r) < 16))
                cells = {}
                for label in ("CHAINAGE", "TYPE", "PROPOSED", "SPAN"):
                    lab = [r for r, t, _ in words if t == label and abs(r.x0 - rect.x0) < 3 and -1 < cy(r) - cy(rect) < row_h * 5.5]
                    if not lab:
                        continue
                    ly = cy(lab[0])
                    vals = sorted(((r, t) for r, t, _ in words
                                   if abs(cy(r) - ly) < row_h * 0.4 and rect.x1 + 2 < r.x0 < rect.x1 + 170), key=lambda z: z[0].x0)
                    for col, hx in heads.items():
                        cells[(label, col)] = " ".join(t for r, t in vals if abs((r.x0 + r.x1) / 2 - hx) < 30)
                ex_ch = CH_RE.findall(cells.get(("CHAINAGE", "EXISTING"), ""))
                pr_ch = CH_RE.findall(cells.get(("CHAINAGE", "PROPOSED"), ""))
                pr_type = next((STRUCT_TYPES[t] for t in cells.get(("TYPE", "PROPOSED"), "").split() if t in STRUCT_TYPES), None)
                ex_type = next((STRUCT_TYPES[t] for t in cells.get(("TYPE", "EXISTING"), "").split() if t in STRUCT_TYPES), None)
                action_text = cells.get(("PROPOSED", "PROPOSED"), "")
                action = ("new" if "NEW" in action_text else "reconstruction" if "RE-CONS" in action_text
                          else "widening" if "WIDEN" in action_text else "retain" if "RETAIN" in action_text else None)
                spans_p = SPAN_RE.findall(cells.get(("SPAN", "PROPOSED"), ""))
                spans_e = SPAN_RE.findall(cells.get(("SPAN", "EXISTING"), ""))
                rec = {"source": "rfDWG", "page": page_no, "bbox": list(unrot),
                       "existing_ch": int(ex_ch[-1][0]) * 1000 + int(ex_ch[-1][1]) if ex_ch else None,
                       "existing_type": ex_type,
                       "existing_span": [int(spans_e[0][0]), float(spans_e[0][1])] if ex_ch and spans_e else None,
                       "proposed_ch": int(pr_ch[-1][0]) * 1000 + int(pr_ch[-1][1]) if pr_ch else None,
                       "proposed_type": pr_type, "action": action,
                       "proposed_span": [int(spans_p[-1][0]), float(spans_p[-1][1])] if spans_p else None}
                key = (rec["proposed_ch"], rec["proposed_type"], rec["existing_ch"])
                if rec["proposed_ch"] and key not in seen:
                    seen.add(key)
                    out.append(rec)
    CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


CHEVRON_YELLOW = (1.0, 0.75, 0.0)


def chevron_signs(refresh: bool = False) -> list[dict]:
    """Chevron signs on the road furniture sheets, found as vector symbols.

    A chevron sign is a yellow plate (fill 1.0/0.75/0.0) with a black arrow. Only the yellow pieces are
    clustered (pieces within 1.5 pt join), so road lines or posts touching a sign cannot merge
    neighbouring signs; a plate is 9-22 pt across. A double-chevron sign is one plate and counts once.
    Checked by overlaying the detections on sheet 11 (31 of 31 visible chevrons found).
    """
    path = DRAWINGS["rfDWG"]
    cache = CACHE / "chevrons.json"
    if cache.exists() and not refresh and cache.stat().st_mtime > path.stat().st_mtime:
        return json.loads(cache.read_text(encoding="utf-8"))
    out = []
    with pymupdf.open(path) as doc:
        for page_no, page in enumerate(doc, start=1):
            pieces = [pymupdf.Rect(p["rect"]) for p in page.get_drawings()
                      if p.get("fill") is not None and tuple(round(x, 2) for x in p["fill"]) == CHEVRON_YELLOW
                      and max(p["rect"].width, p["rect"].height) < 26]
            parent = list(range(len(pieces)))

            def find(i):
                while parent[i] != i:
                    parent[i] = parent[parent[i]]
                    i = parent[i]
                return i
            for a, ra in enumerate(pieces):
                grown = pymupdf.Rect(ra.x0 - 1.5, ra.y0 - 1.5, ra.x1 + 1.5, ra.y1 + 1.5)
                for b in range(a + 1, len(pieces)):
                    if grown.intersects(pieces[b]):
                        parent[find(a)] = find(b)
            plates: dict[int, pymupdf.Rect] = {}
            for i, r in enumerate(pieces):
                k = find(i)
                plates[k] = r if k not in plates else plates[k] | r
            for r in plates.values():
                if 9 <= max(r.width, r.height) <= 22:
                    out.append({"page": page_no, "bbox": [r.x0, r.y0, r.x1, r.y1]})
    CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out), encoding="utf-8")
    return out


if __name__ == "__main__":
    boxes = hip_boxes(refresh=True)
    print(f"{len(boxes)} curve boxes on the plan & profile sheets")
    for b in boxes[:5]:
        print(" ", b)
