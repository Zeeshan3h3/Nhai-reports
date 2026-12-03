"""Read the PATSC presentation (the deck shown to the appraisal committee).

slides()          every slide's text and tables
structure_rows()  rows of the structure tables (Major Bridges, Viaducts, Minor Bridges, Grade Separated
                  Structures, ...): chainage, span arrangement, type, new / reconstruction
cost_rows()       rows of the "Abstract of Civil Cost" tables: description and amount (crore)
"""
from __future__ import annotations

import re
from pathlib import Path

from pptx import Presentation

ROOT = Path(__file__).resolve().parents[1]
PATSC = ROOT / "data/patsc/PATSC PPT (NH-753B) Netrang-Sagbara (R02).pptx"
SLIDE_KINDS = {"Major Bridges": "major_bridge", "Viaducts": "major_bridge", "Minor Bridges": "minor_bridge",
               "Canal Syphon": "canal_syphon", "Box Culvert": "box_culvert", "Pipe Culvert": "pipe_culvert"}
GSS_TYPES = {"PUP": "pup", "LVUP": "lvup", "VUP": "vup", "SVUP": "svup", "FLYOVER": "flyover", "FOB": "fob"}
CH = re.compile(r"(\d{3})\+(\d{3})")
SPAN = re.compile(r"(\d+)\s*[xX]\s*(\d+(?:\.\d+)?)")


def slides() -> list[dict]:
    out = []
    for n, slide in enumerate(Presentation(PATSC).slides, start=1):
        texts, tables = [], []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                texts.append(shape.text_frame.text.strip())
            if shape.has_table:
                tables.append([[c.text.strip() for c in row.cells] for row in shape.table.rows])
        out.append({"slide": n, "texts": texts, "tables": tables})
    return out


def structure_rows() -> list[dict]:
    rows = []
    for s in slides():
        titles = [t for t in s["texts"] if t in SLIDE_KINDS]
        for k, table in enumerate(s["tables"]):
            header = " ".join(table[0]).lower() if table else ""
            if "chainage" not in header or "span" not in header:
                continue
            title = titles[k] if k < len(titles) else (titles[-1] if titles else "")
            cols = [c.lower() for c in table[0]]
            type_col = next((i for i, c in enumerate(cols) if "structure type" in c), None)
            for row in table[1:]:
                joined = " ".join(row)
                ch, span = CH.search(joined), SPAN.search(joined)
                if not ch:
                    continue
                if type_col is not None:
                    word = row[type_col].split()[0].upper() if row[type_col].split() else ""
                    kind = GSS_TYPES.get(word)
                else:
                    kind = SLIDE_KINDS.get(title)
                action = "new" if "new" in joined.lower() else "reconstruction" if "recons" in joined.lower() else None
                rows.append({"slide": s["slide"], "kind": kind, "title": title,
                             "ch": int(ch.group(1)) * 1000 + int(ch.group(2)),
                             "span": [int(span.group(1)), float(span.group(2))] if span else None,
                             "action": action, "text": " | ".join(row)})
    return rows


def cost_rows() -> list[dict]:
    rows = []
    for s in slides():
        if not any("Abstract of Civil Cost" in t for t in s["texts"]):
            continue
        for table in s["tables"]:
            for row in table[1:]:
                amount = next((float(c.replace(",", "")) for c in reversed(row)
                               if re.fullmatch(r"[\d,]+(?:\.\d+)?", c.replace(" ", ""))), None)
                if amount is not None and len(row) >= 2:
                    rows.append({"slide": s["slide"], "sr": row[0], "description": row[1], "crore": amount})
    return rows


if __name__ == "__main__":
    for r in structure_rows()[:5]:
        print(r)
    print(len(structure_rows()), "structure rows;", len(cost_rows()), "cost rows")
