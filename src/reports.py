"""Read design facts from the DPR reports (pavement design, traffic, main report).

Facts are taken from the report's own tables and sentences with the page they come from,
so a finding can cite them. Each reader looks for a specific, named table or sentence;
when the text is not found it returns nothing rather than guessing.
"""
from __future__ import annotations

import re
from pathlib import Path

import pdfplumber

ROOT = Path(__file__).resolve().parents[1]
REPORTS = {
    "pavRPT": ROOT / "data/reports/NH 753B - Pavement Design Report.pdf",
    "trafRPT": ROOT / "data/reports/NH 753B Traffic Survey Report.pdf",
    "mainRPT": ROOT / "data/reports/NH 753B Draft DPR (Main Report)-R1.pdf",
}
REPORT_NAMES = {"pavRPT": "Pavement design report", "trafRPT": "Traffic survey report", "mainRPT": "DPR main report"}


def pavement_design() -> dict:
    """Proposed crust for the main carriageway (Tables 9-1 and 9-2), design traffic and design CBR."""
    out: dict = {}
    with pdfplumber.open(REPORTS["pavRPT"]) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            if "flexible" not in out and "Table 9-1 Proposed Flexible Crust Composition for Main Carriageway" in text:
                # row: "1. 10.00% 75 40 50 250 200" = CBR, MSA, BC, DBM, Reinforced WMM, GSB
                m = re.search(r"Table 9-1.*?\n1\.\s*([\d.]+)%\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", text, re.S)
                if m:
                    cbr, msa, bc, dbm, wmm, gsb = (float(g) for g in m.groups())
                    out["flexible"] = {"page": page_no, "table": "Table 9-1", "cbr_pct": cbr, "msa": msa,
                                       "layers": {"BC": bc, "DBM": dbm, "Reinforced WMM": wmm, "GSB": gsb}}
            if "rigid" not in out and "Table 9-2 Proposed Rigid Crust Composition for Main Carriageway" in text:
                # row: "1. 10.00% 3483 300 150 200" = CBR, CVPD, PQC, DLC, GSB
                part = text[text.index("Table 9-2 Proposed Rigid"):]  # below the table heading, not the intro sentence
                m = re.search(r"\n1\.\s*([\d.]+)%\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", part)
                if m:
                    cbr, cvpd, pqc, dlc, gsb = (float(g) for g in m.groups())
                    out["rigid"] = {"page": page_no, "table": "Table 9-2", "cbr_pct": cbr, "cvpd": cvpd,
                                    "layers": {"PQC": pqc, "DLC": dlc, "GSB": gsb}}
            if "design_msa" not in out and (m := re.search(r"Design Traffic is considered as (\d+) MSA for Main Carriageway", text)):
                out["design_msa"] = {"page": page_no, "msa": float(m.group(1))}
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(pavement_design(), indent=1))
