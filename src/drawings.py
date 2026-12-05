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

import hashlib
import math

import pymupdf

from project import paths
ROOT = Path(__file__).resolve().parents[1]
DRAWINGS = paths("ppDWG", "rfDWG", "tcsDWG")
DRAWING_NAMES = {"ppDWG": "Plan & profile drawing", "rfDWG": "Road furniture drawing", "tcsDWG": "TCS drawing"}
CACHE = ROOT / "out" / "drawings"


def _cache_file(name: str, source: Path) -> Path:
    """Cache path tied to the exact source file (path, size, time), so another project's DPR or a revised
    drawing never reuses an old result."""
    st = source.stat()
    sig = hashlib.sha1(f"{source.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:10]
    return CACHE / f"{name}_{sig}.json"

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
    "superelevation": r"e\(%\)\s*=\s*([\d.]+|NC|NR)",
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
    cache = _cache_file("hip_boxes", path)
    if cache.exists() and not refresh:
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
                    old = seen[key]
                    if old["missing"] and len(missing) < len(old["missing"]):  # keep the more complete copy
                        old["also_on_pages"].append(old["page"])
                        old.update(values, missing=missing, page=page_no)
                    else:
                        old["also_on_pages"].append(page_no)
                    continue
                seen[key] = {"source": "ppDWG", "page": page_no, "also_on_pages": [], "hip_ch": ch,
                             "label": f"HIP CH. {m.group(1)}+{m.group(2)}", **values, "missing": missing}
    boxes = _merge_clipped(sorted(seen.values(), key=lambda b: b["hip_ch"]))
    CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(boxes, indent=1), encoding="utf-8")
    return boxes


def _merge_clipped(boxes: list[dict]) -> list[dict]:
    """A box cut by a sheet's match line prints a clipped chainage ('HIP CH. 152+038.' for 152+038.37) and
    lacks fields; it is the same curve as the complete box within 1 m, so only the complete one is kept."""
    out: list[dict] = []
    for b in boxes:
        prev = out[-1] if out else None
        if prev and abs(b["hip_ch"] - prev["hip_ch"]) < 1.0:
            keep, drop = (prev, b) if len(prev["missing"]) <= len(b["missing"]) else (b, prev)
            keep["also_on_pages"] = sorted(set(keep["also_on_pages"] + drop["also_on_pages"] + [drop["page"]]) - {keep["page"]})
            out[-1] = keep
        else:
            out.append(b)
    return out


def _chainage_axis(words) -> tuple[float, float, list[float]] | None:
    """Fit chainage = a*y + b from the 20 m tick labels of the profile (unrotated sheet space).

    Other chainage labels on the sheet (a key-plan scale, notes) are dropped as outliers
    until every remaining tick lies within 2 m of the line. Returns (a, b, y of the ticks kept).
    """
    import statistics
    ticks = [(int(w[4][:3]) * 1000 + int(w[4][4:]), (w[1] + w[3]) / 2)
             for w in words if re.fullmatch(r"\d{3}\+\d{3}", w[4]) and 70 < w[0] < 110]
    while len(ticks) >= 5:
        a, b = statistics.linear_regression([y for _, y in ticks], [c for c, _ in ticks])
        errors = [abs(a * y + b - c) for c, y in ticks]
        if max(errors) <= 2:
            return a, b, [y for _, y in ticks]
        ticks.pop(errors.index(max(errors)))
    return None


def profile_items(refresh: bool = False) -> dict:
    """Grades and culverts read from the plan & profile sheets, each placed at a design chainage.

    grades:   'G=-1.57%' labels on the profile, at the chainage of the label.
    culverts: 'BOX CULVERT' labels with their size ('1X3.0m'); on profile sheets the chainage comes
              from the sheet's axis, on culvert sheets from the printed 'CHAINAGE: 124+540'.
    """
    path = DRAWINGS["ppDWG"]
    cache = _cache_file("profile_items", path)
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8"))
    grades, culverts, covered = [], [], []
    with pymupdf.open(path) as doc:
        for page_no, page in enumerate(doc, start=1):
            page.set_rotation(0)
            words = page.get_text("words")
            axis = _chainage_axis(words)
            if axis:
                a, b, ys = axis  # only the ticks of the axis (title-block chainages are not part of it)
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
                tokens = {x[4].split(":")[-1] for x in near}  # 'TYPE:BOX' is one word on some sheets
                kind = "box" if "BOX" in tokens else "pipe" if tokens & {"PIPE", "HPC"} else "?"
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
                "LUVP": "lvup",  # spelling on one sheet (128+035)
                "SVUP": "svup", "MNB": "minor_bridge", "MJB": "major_bridge", "C.S": "canal_syphon",
                "FOB": "fob", "FLYOVER": "flyover"}


def _struct_type(cell: str) -> str | None:
    """Structure kind from a TYPE cell ('B.C', 'B.C.', 'CANAL SYPHON', 'FOB', ...)."""
    if "CANAL SYPHON" in " ".join(cell.split()):
        return "canal_syphon"
    return next((STRUCT_TYPES[t.rstrip(".")] for t in cell.split() if t.rstrip(".") in STRUCT_TYPES), None)


def _action(text: str) -> str | None:
    """What the PROPOSED row says is done: NEW / N CONS. = new, RE-CONS. / RECON = reconstruction, ..."""
    t = " ".join(text.split())
    if "NEW" in t or "N CONS" in t:
        return "new"
    if "RE-CONS" in t or "RECON" in t:
        return "reconstruction"
    return "widening" if "WIDEN" in t else "retain" if "RETAIN" in t else None


def _directed_words(page) -> list[dict]:
    """Every word with its text direction (degrees, unrotated page space), baseline start/end and size."""
    out = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            dx, dy = line["dir"]
            angle = math.degrees(math.atan2(dy, dx))
            for span in line["spans"]:
                size = span["size"]
                word: list = []
                for ch in span["chars"] + [{"c": " "}]:
                    if ch["c"].strip():
                        word.append(ch)
                        continue
                    if word:
                        x0, y0, x1, y1 = (min(c["bbox"][0] for c in word), min(c["bbox"][1] for c in word),
                                          max(c["bbox"][2] for c in word), max(c["bbox"][3] for c in word))
                        last = word[-1]
                        adv = math.hypot(last["bbox"][2] - last["bbox"][0], last["bbox"][3] - last["bbox"][1]) * 0.6
                        out.append({"text": "".join(c["c"] for c in word), "angle": angle, "size": size,
                                    "start": word[0]["origin"],
                                    "end": (last["origin"][0] + dx * adv, last["origin"][1] + dy * adv),
                                    "bbox": [x0, y0, x1, y1]})
                    word = []
    return out


def _project(w: dict, angle: float):
    """The word's box in a frame whose x axis runs along `angle` (and y down the glyphs)."""
    a = math.radians(angle)
    d, n = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    u0 = w["start"][0] * d[0] + w["start"][1] * d[1]
    u1 = w["end"][0] * d[0] + w["end"][1] * d[1]
    v = w["start"][0] * n[0] + w["start"][1] * n[1]
    return pymupdf.Rect(min(u0, u1), v - 0.8 * w["size"], max(u0, u1), v + 0.2 * w["size"])


def _frame(words: list[dict], angle: float, tol: float = 4.0) -> list:
    """Words written in (about) the same direction, as (rect in that direction's frame, text, page bbox)."""
    return [(_project(w, angle), w["text"], w["bbox"]) for w in words
            if abs((w["angle"] - angle + 180) % 360 - 180) <= tol]


def _table_anchors(page):
    """(words, CHAINAGE word box, page bbox) for every structure table on the sheet, each in its own frame.

    Tables written along the sheet axes are read from the page's words turned with the sheet (the proven path);
    tables drawn at another angle along the alignment (about 20 sheets) from words projected onto their own text
    direction, so their rows and columns line up the same way.
    """
    raw = page.get_text("words")
    words = [(pymupdf.Rect(w[:4]) * page.rotation_matrix, w[4], w[:4]) for w in raw]
    for rect, text, unrot in words:
        if text == "CHAINAGE":
            yield words, rect, unrot
    directed = _directed_words(page)
    frames: dict[int, list] = {}
    for anchor in directed:
        off_axis = abs((anchor["angle"] + 45) % 90 - 45)
        if anchor["text"] != "CHAINAGE" or off_axis < 0.5:
            continue
        key = round(anchor["angle"])
        if key not in frames:
            frames[key] = _frame(directed, anchor["angle"])
        yield frames[key], _project(anchor, anchor["angle"]), anchor["bbox"]


def structure_tables(refresh: bool = False) -> list[dict]:
    """The 'STRUCTURE DETAIL' tables on the road furniture sheets (existing and proposed columns).

    Read by position: for each CHAINAGE label, the values on the same visual row under the
    EXISTING and PROPOSED headers, then the TYPE, PROPOSED (action) and SPAN rows below it.
    """
    path = DRAWINGS["rfDWG"]
    cache = _cache_file("structure_tables", path)
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8"))
    out, seen = [], set()
    with pymupdf.open(path) as doc:
        for page_no, page in enumerate(doc, start=1):
            cy = lambda r: (r.y0 + r.y1) / 2  # noqa: E731
            for words, rect, unrot in _table_anchors(page):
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
                pr_type = _struct_type(cells.get(("TYPE", "PROPOSED"), ""))
                ex_type = _struct_type(cells.get(("TYPE", "EXISTING"), ""))
                action = _action(cells.get(("PROPOSED", "PROPOSED"), ""))
                if action == "new" and ex_ch and "DISMANTLE" in cells.get(("PROPOSED", "EXISTING"), ""):
                    action = "reconstruction"
                spans_p = SPAN_RE.findall(cells.get(("SPAN", "PROPOSED"), ""))
                spans_e = SPAN_RE.findall(cells.get(("SPAN", "EXISTING"), ""))
                rec = {"source": "rfDWG", "page": page_no, "bbox": list(unrot),
                       "existing_ch": int(ex_ch[-1][0]) * 1000 + int(ex_ch[-1][1]) if ex_ch else None,
                       "existing_type": ex_type,
                       "existing_span": [int(spans_e[0][0]), float(spans_e[0][1])] if ex_ch and spans_e else None,
                       "proposed_ch": int(pr_ch[-1][0]) * 1000 + int(pr_ch[-1][1]) if pr_ch else None,
                       "proposed_type": pr_type, "action": action,
                       # one span group is compared with Schedule B; a mixed arrangement (4X35+16X30) is kept
                       # whole in proposed_spans and not reduced to its last group
                       "proposed_span": [int(spans_p[0][0]), float(spans_p[0][1])] if len(set(spans_p)) == 1 else None,
                       "proposed_spans": [[int(n), float(sp)] for n, sp in spans_p]}
                key = (rec["proposed_ch"], rec["proposed_type"], rec["existing_ch"])
                if rec["proposed_ch"] and key not in seen:
                    seen.add(key)
                    out.append(rec)
    # a tilted table read by both paths: keep the copy that has a structure type
    typed = {(r["page"], r["proposed_ch"]) for r in out if r["proposed_type"]}
    out = [r for r in out if r["proposed_type"] or (r["page"], r["proposed_ch"]) not in typed]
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
    cache = _cache_file("chevrons", path)
    if cache.exists() and not refresh:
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
