"""Read the DPR spreadsheets: the curve report (alignment) and formula-error scan.

The curve report is exported from the design software (Civil 3D), so its sheets
are already structured: one row per horizontal element (HCR) and one row per
vertical intersection point (VCR DATA). Each row keeps its sheet and row number
so a finding can point an officer to the exact cell.
"""
from __future__ import annotations

import re
import warnings
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
XLSX = {
    "curveXL": ROOT / "data/drawings/Curve Reports NH-753B.xlsx",
    "costXL": ROOT / "data/patsc/Cost Estimate - Road works (R4) (15.09.2026).xlsx",
}
# non-PDF sources that findings point to by sheet/slide instead of a page image
POINTER_SOURCES = {**XLSX, "patsc": ROOT / "data/patsc/PATSC PPT (NH-753B) Netrang-Sagbara (R02).pptx"}
XLSX_NAMES = {"curveXL": "Curve report (Excel)", "costXL": "Cost estimate (Excel)", "patsc": "PATSC slides"}

warnings.filterwarnings("ignore", message="Data Validation extension")


def metres(value) -> float | None:
    """'117+295.16m' -> 117295.16, '8696.348m' -> 8696.348, 0.025 -> 0.025."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().rstrip("m").strip()
    if m := re.fullmatch(r"(\d+)\+(\d+(?:\.\d+)?)", text):
        return int(m.group(1)) * 1000 + float(m.group(2))
    try:
        return float(text)
    except ValueError:
        return None


def speed(value) -> float | None:
    m = re.match(r"(\d+)", str(value or ""))
    return float(m.group(1)) if m else None


def _sheet(wb, name):
    return next(ws for ws in wb.worksheets if ws.title.strip() == name)


def horizontal_elements() -> list[dict]:
    """Lines and curves from the 'HCR' sheet, in chainage order."""
    wb = openpyxl.load_workbook(XLSX["curveXL"], read_only=True, data_only=True)
    out = []
    for row_no, r in enumerate(_sheet(wb, "HCR").iter_rows(min_row=1, values_only=True), start=1):
        if not isinstance(r[0], (int, float)) or r[15] not in ("Line", "Curve", "Spiral-Curve-Spiral"):
            continue
        kind = r[15]
        if kind == "Spiral-Curve-Spiral":
            # a transition curve is 3 rows: spiral in, the circular arc (has the radius), spiral out
            kind = "Curve" if metres(r[7]) else "Spiral"
        out.append({"source": "curveXL", "sheet": "HCR", "row": row_no, "sr": int(r[0]), "type": kind,
                    "scs": r[15] == "Spiral-Curve-Spiral",
                    "start": metres(r[9]), "end": metres(r[10]), "radius": metres(r[7]),
                    "transition": metres(r[8]), "speed": speed(r[12]), "superelevation": r[13],
                    "extra_widening": r[14], "raw_start": r[9], "raw_end": r[10]})
    return out


def vertical_points() -> list[dict]:
    """Vertical intersection points from 'VCR DATA': grades, curve type, K and the stated minimum K."""
    wb = openpyxl.load_workbook(XLSX["curveXL"], read_only=True, data_only=True)
    out = []
    for row_no, r in enumerate(_sheet(wb, "VCR DATA").iter_rows(min_row=1, values_only=True), start=1):
        if not isinstance(r[0], (int, float)):
            continue
        out.append({"source": "curveXL", "sheet": "VCR DATA", "row": row_no, "sr": int(r[0]),
                    "station": metres(r[1]), "raw_station": r[1], "grade_in": r[3], "grade_out": r[4],
                    "curve_type": r[6], "k": r[9] if isinstance(r[9], (int, float)) else None,
                    "speed": speed(r[15]),
                    "min_k_ssd": r[16] if isinstance(r[16], (int, float)) else None})
    return out


def recap_rows(sheet: str = "RECAP (HAM)") -> list[dict]:
    """Lines of the cost estimate's recapitulation sheet: description and amount in crore, with row number."""
    wb = openpyxl.load_workbook(XLSX["costXL"], read_only=True, data_only=True)
    out = []
    for row_no, r in enumerate(_sheet(wb, sheet).iter_rows(values_only=True), start=1):
        if r[1] is None or not isinstance(r[3], (int, float)):
            continue
        out.append({"source": "costXL", "sheet": sheet, "row": row_no, "sr": str(r[0] or "").strip(),
                    "description": str(r[1]).strip(), "crore": float(r[3])})
    return out


def error_cells(codes: list[str]) -> dict[str, dict[str, dict]]:
    """Formula errors per workbook and sheet: {doc: {sheet: {code: [cell, ...]}}}."""
    out: dict[str, dict[str, dict]] = {}
    for doc, path in XLSX.items():
        if not path.exists():
            continue
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    value = getattr(cell, "value", None)
                    if isinstance(value, str) and value.strip() in codes:
                        coord = getattr(cell, "coordinate", "?")
                        out.setdefault(doc, {}).setdefault(ws.title.strip(), {}).setdefault(value.strip(), []).append(coord)
    return out
