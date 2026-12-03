"""Phase 5: turn findings into officer-ready observations with visual evidence.

For every finding:
  1. find the cited value on its PDF page (chainage, label or number),
  2. render a crop of that page region with the row highlighted,
  3. write an observation in review-letter style,
and export everything to one Excel workbook with a verdict column for the officer.

Usage:  python src/report.py
Output: out/crops/F###_n.png
        out/findings/findings_final.json
        out/findings/DPR_review_findings.xlsx
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pymupdf
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from drawings import DRAWINGS, DRAWING_NAMES
from reports import REPORTS, REPORT_NAMES
from excel import POINTER_SOURCES as XLSX, XLSX_NAMES
from reader import DOCS

ROOT = Path(__file__).resolve().parents[1]
FINDINGS = ROOT / "out" / "findings"
CROPS = ROOT / "out" / "crops"
DOC_NAMES = {"schA": "Schedule A", "schB": "Schedule B", "schC": "Schedule C", "schD": "Schedule D",
             "tcsS": "TCS Schedule", **XLSX_NAMES, **DRAWING_NAMES, **REPORT_NAMES}


def place(e: dict) -> str:
    """Where an evidence item is: PDF page or spreadsheet sheet/row."""
    if e.get("xlsx"):
        return f"{DOC_NAMES[e['doc']]}, sheet '{e['section']}'" + (f", row {e['page']}" if e["page"] else "")
    return f"{DOC_NAMES.get(e['doc'], e['doc'])} p.{e['page']} §{e['section']}"
SEVERITY_FILL = {"Critical": "F4B6B6", "Major": "F9D9A6", "Minor": "FFF2B3", "Advisory": "DCE8F5"}
VERDICTS = ["✅ True", "❌ False", "❓ Unsure"]


# ---------------------------------------------------------------- locate + crop

def search_terms(finding: dict, e: dict) -> list[str]:
    """What to look for on the page, best guess first."""
    terms = [e["search"]] if e.get("search") else []
    if m := re.match(r"(HIP CH\. [\d+.]+)", e.get("value", "")):  # drawing curve box: search its exact label
        terms.append(m.group(1))
    if "Ch. " in e.get("chainage", ""):
        terms.append(e["chainage"].split("Ch. ")[-1])
    value = e.get("value", "")
    if m := re.match(r"summary: (.+?) =", value):
        terms.append(m.group(1))
    if m := re.search(r"missing between \d+ and (\d+)|number (\d+) appears", value):
        terms.append(next(g for g in m.groups() if g))
    if m := re.match(r"(.+?): ([\d.,]+)$", value):  # "Total Length (m): 29160" -> the number first,
        terms += [m.group(2), m.group(1)]             # since the label also appears as a column header
    if finding["check"] == "empty_appendix":
        terms.append(value[:20])
    if finding["check"] == "speed_deviation_not_listed":
        terms.append("Deviation in Design Speed")  # heading of the Schedule D deviation table
    return [t for t in terms if t]


def locate(page: pymupdf.Page, terms: list[str], left_margin_only: bool = False):
    for term in terms:
        if left_margin_only or re.fullmatch(r"\d{1,3}", term):
            # a bare serial number: a whole word ("7" or "7."), in the left part of the page, not inside "172+900"
            hits = [pymupdf.Rect(w[:4]) for w in page.get_text("words")
                    if w[4].rstrip(".") == term and w[0] < page.rect.width * 0.35]
        else:
            hits = page.search_for(term)
        if hits:
            return hits[0], term
    return None, ""


def render_crop(doc_key: str, page_no: int, hit, out_path: Path) -> dict:
    doc = pymupdf.open({**DOCS, **DRAWINGS, **REPORTS}[doc_key])
    page = doc[page_no - 1]
    width = page.rect.width
    if doc_key in DRAWINGS:
        # Drawing sheets are rotated: search hits are in the displayed (rotated) space, annotations
        # need the unrotated space. Show a window around the label instead of a full-width row band.
        # work in the unrotated space (search, highlight and clip agree), then turn the image upright
        rotation = page.rotation
        page.set_rotation(0)
        if hit is None:
            clip = page.rect
        else:
            mark = pymupdf.Rect(hit.x0 - 6, hit.y0 - 6, hit.x1 + 6, hit.y1 + 6)
            annot = page.add_rect_annot(mark)
            annot.set_colors(stroke=(0.85, 0.1, 0.1), fill=(1, 0.93, 0.3))
            annot.set_opacity(0.35)
            annot.update()
            clip = pymupdf.Rect(hit.x0 - 180, hit.y0 - 180, hit.x1 + 180, hit.y1 + 180) & page.rect
        page.get_pixmap(matrix=pymupdf.Matrix(2, 2).prerotate(rotation), clip=clip).save(out_path)
        doc.close()
        return {"crop": str(out_path.relative_to(ROOT)).replace("\\", "/"),
                "bbox": [round(v, 1) for v in hit] if hit is not None else None}
    if hit is None:  # nothing to point at: show the top of the page
        clip = pymupdf.Rect(0, 0, width, min(page.rect.height, 260))
    else:
        band = pymupdf.Rect(18, hit.y0 - 3, width - 18, hit.y1 + 3)
        annot = page.add_rect_annot(band)
        annot.set_colors(stroke=(0.85, 0.1, 0.1), fill=(1, 0.93, 0.3))
        annot.set_opacity(0.35)
        annot.update()
        clip = pymupdf.Rect(0, max(0, hit.y0 - 120), width, min(page.rect.height, hit.y1 + 60))
    page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=clip).save(out_path)
    doc.close()
    return {"crop": str(out_path.relative_to(ROOT)).replace("\\", "/"),
            "bbox": [round(v, 1) for v in hit] if hit is not None else None}


# ---------------------------------------------------------------- observation text

def observation(f: dict) -> str:
    places = "; ".join(place(e) + (f" ({e['chainage']})" if e.get("chainage") else "") for e in f["evidence"])
    return (f"{f['title']}. {f['detail']} "
            f"Evidence: {places}. Requirement: {f['rule']}. "
            f"Suggested action: {f['suggested_action']} "
            f"[Machine-generated, {f['confidence']} confidence – for officer review]")


# ---------------------------------------------------------------- Excel

def write_workbook(findings: list[dict], path: Path) -> None:
    wb = Workbook()

    # Findings sheet
    ws = wb.active
    ws.title = "Findings"
    headers = ["ID", "Severity", "Confidence", "Family", "Finding", "Observation (for the letter)",
               "Requirement", "Suggested action", "Where to look (PDF, page, search for)", "Evidence image(s)",
               "Officer verdict", "Officer remarks"]
    ws.append(headers)
    for f in findings:
        where = "\n".join(
            f"{XLSX[e['doc']].name}, sheet '{e['section']}'" + (f", row {e['page']}" if e["page"] else "")
            + f": {e.get('value', '')}"
            if e.get("xlsx") else
            f"{Path({**DOCS, **DRAWINGS, **REPORTS}[e["doc"]]).name}, page {e['page']}, search: {e.get('found_by') or '-'}"
            for e in f["evidence"])
        ws.append([f["finding_id"], f["severity"], f["confidence"], f["family"], f["title"], f["observation"],
                   f["rule"], f["suggested_action"], where, "", "", ""])
        row = ws.max_row
        crops = [e["crop"] for e in f["evidence"] if e.get("crop")]
        if crops:  # link to the first crop; the rest are listed beside it
            cell = ws.cell(row=row, column=10, value="\n".join(Path(c).name for c in crops))
            cell.hyperlink = "../crops/" + Path(crops[0]).name
            cell.font = Font(color="1F4E9E", underline="single")
        ws.cell(row=row, column=2).fill = PatternFill("solid", fgColor=SEVERITY_FILL[f["severity"]])

    widths = [7, 10, 11, 13, 45, 70, 35, 35, 42, 18, 14, 30]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=col).column_letter].width = w
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2F3E4E")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    last = ws.max_row
    dv = DataValidation(type="list", formula1='"' + ",".join(VERDICTS) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"K2:K{last}")

    # Summary sheet
    sm = wb.create_sheet("Summary", 0)
    sm.append(["DPR review – machine-generated findings"])
    sm["A1"].font = Font(bold=True, size=14)
    sm.append(["Project", "NH-753B GJ/MH Border–Sagbara–Dediapada–Netrang (Design Ch. 116+670 to 172+900)"])
    sm.append(["Generated", date.today().isoformat()])
    sm.append(["Status", "All findings are machine-generated and must be confirmed by the reviewing officer."])
    sm.append([])
    sm.append(["Severity", "Count"])
    for sev in ("Critical", "Major", "Minor", "Advisory"):
        sm.append([sev, f'=COUNTIF(Findings!B2:B{last},"{sev}")'])
        sm.cell(row=sm.max_row, column=1).fill = PatternFill("solid", fgColor=SEVERITY_FILL[sev])
    sm.append(["Total", f"=COUNTA(Findings!A2:A{last})"])
    sm.append([])
    sm.append(["Family", "Count"])
    for fam in sorted({f["family"] for f in findings}):
        sm.append([fam, f'=COUNTIF(Findings!D2:D{last},"{fam}")'])
    sm.append([])
    sm.append(["Officer verification", ""])
    sm.append(["Confirmed true", f'=COUNTIF(Findings!K2:K{last},"{VERDICTS[0]}")'])
    sm.append(["False alarm", f'=COUNTIF(Findings!K2:K{last},"{VERDICTS[1]}")'])
    sm.append(["Unsure", f'=COUNTIF(Findings!K2:K{last},"{VERDICTS[2]}")'])
    t, fa = sm.max_row - 2, sm.max_row - 1
    sm.append(["Precision (true ÷ judged)", f"=IF(B{t}+B{fa}=0,\"-\",B{t}/(B{t}+B{fa}))"])
    sm.cell(row=sm.max_row, column=2).number_format = "0%"
    for r in sm.iter_rows():
        if r[0].value in ("Severity", "Family", "Officer verification"):
            r[0].font = Font(bold=True)
    sm.column_dimensions["A"].width = 28
    sm.column_dimensions["B"].width = 80

    # How-to sheet
    how = wb.create_sheet("How to verify")
    for line in [
        "How to confirm a finding by hand",
        "1. In 'Findings', read 'Where to look': the PDF file, the page, and the text to search for.",
        "2. Open that PDF from the data/ folder, go to the page, press Ctrl+F and search for that text.",
        "3. Click the evidence image link to see the same spot highlighted.",
        "4. Compare with the finding. Set 'Officer verdict' to ✅ True, ❌ False or ❓ Unsure.",
        "5. The Summary sheet computes precision = true ÷ (true + false) automatically.",
        "Completeness findings ('no entry in Schedule B'): search Schedule B ±100 m around the design chainage given.",
    ]:
        how.append([line])
    how["A1"].font = Font(bold=True, size=13)
    how.column_dimensions["A"].width = 120
    wb.save(path)


# ---------------------------------------------------------------- run

def main() -> None:
    CROPS.mkdir(parents=True, exist_ok=True)
    for old in CROPS.glob("*.png"):
        old.unlink()
    findings = json.loads((FINDINGS / "findings.json").read_text(encoding="utf-8"))
    located = total = 0
    for f in findings:
        for n, e in enumerate(f["evidence"], start=1):
            if e.get("xlsx"):  # spreadsheet evidence: the sheet and row are the pointer, no page image
                e.update({"crop": None, "bbox": None, "found_by": f"sheet {e['section']}, row {e['page']}"})
                continue
            total += 1
            doc = pymupdf.open({**DOCS, **DRAWINGS, **REPORTS}[e["doc"]])
            page = doc[e["page"] - 1]
            if e["doc"] in DRAWINGS:
                page.set_rotation(0)  # same coordinate space as render_crop uses for drawings
            if e.get("bbox_hint"):  # drawing labels carry their own position
                hit, term = pymupdf.Rect(e["bbox_hint"]), "label position"
            else:
                hit, term = locate(page, search_terms(f, e), left_margin_only=f["check"] == "serial_numbering")
            doc.close()
            e.update(render_crop(e["doc"], e["page"], hit, CROPS / f"{f['finding_id']}_{n}.png"))
            e["found_by"] = term
            located += hit is not None
        f["observation"] = observation(f)

    (FINDINGS / "findings_final.json").write_text(json.dumps(findings, indent=2, ensure_ascii=False), encoding="utf-8")
    write_workbook(findings, FINDINGS / "DPR_review_findings.xlsx")
    print(f"findings: {len(findings)}  evidence items: {total}  located on page: {located}  "
          f"page-top fallback: {total - located}")
    print(f"workbook: {FINDINGS / 'DPR_review_findings.xlsx'}")


if __name__ == "__main__":
    main()
