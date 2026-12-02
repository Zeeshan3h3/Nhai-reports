"""Phase 1 reader: extract every table from the schedule PDFs into CSV files.

Each output row keeps where it came from (doc, page, section, table title),
so later phases can cite it as evidence.

Usage:  python src/reader.py
Output: out/raw/<doc>/<doc>_<nn>_<section>.csv  and  out/raw/index.csv
"""
from __future__ import annotations

import csv
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out" / "raw"

DOCS = {
    "schA": ROOT / "data/schedules/Schedule A (NH-753B).pdf",
    "schB": ROOT / "data/schedules/Schedule B (NH-753B).pdf",
    "schC": ROOT / "data/schedules/Schedule C (NH-753B).pdf",
    "schD": ROOT / "data/schedules/Schedule D (NH-753B).pdf",
    "tcsS": ROOT / "data/tcs/TCS Schedule NH-753B (02-09-2026).pdf",
}

CHAINAGE = re.compile(r"\b\d{1,3}\+\d{2,3}\b")
# "2. Land" (Schedule A style) or "7.2.4 Construction..." (Schedule B style).
# A multi-level number followed by a dot ("7.2.8. Apart...") is a wrapped sentence, not a heading.
SECTION = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){1,3}|\d{1,2})\.?(?<!\d\.\d\.)\s+([A-Z(].{2,})$")
TITLE = re.compile(r"^([A-H])[.)]\s+(.{4,})$")
ANNEX = re.compile(r"^(Annex(?:ure)?\s*[-–]?\s*[IVX]+)", re.IGNORECASE)
RUNNING_HEADER = ("National Highways Authority", "Upgradation of Existing", "Design Ch. 172+900",
                  "to Design Ch.", "Hybrid Annuity Mode")


@dataclass
class Table:
    doc: str
    section: str
    section_title: str
    table_title: str
    pages: list[int]
    columns: list[str]
    mapping: list[int]          # raw column index -> kept for each output column
    raw_ncols: int
    rows: list[list[str]] = field(default_factory=list)
    row_pages: list[int] = field(default_factory=list)
    kind: str = "data"          # data (numbered rows) | label (named rows) | note (a sentence)


def clean(cell: str | None) -> str:
    return re.sub(r"\s+", " ", cell or "").strip()


def is_data_row(row: list[str]) -> bool:
    first = next((c for c in row if c), "")
    # "12", "7.", "(a)", "(iv)" -- but not unit cells like "(m)" or "(km)"
    numbered = re.fullmatch(r"\d{1,3}\.?|\([a-i]\)|\((?:i{1,3}|iv|vi{0,3}|ix|x)\)", first)
    return bool(numbered) or any(CHAINAGE.search(c) for c in row) or first.lower() == "nil"


def is_label_row(row: list[str]) -> bool:
    """A row like ['GSB', '200'] or ['Edge Line', '56230', '4']: 2+ cells, at least one a number."""
    filled = [c for c in row if c]
    return len(filled) >= 2 and any(re.match(r"^-?\d+(\.\d+)?\b", c) for c in filled)


def is_frame(table, page) -> bool:
    """A border around the whole page (few cells, page height), not a real table."""
    return table.bbox[3] - table.bbox[1] > 0.8 * page.height and len(table.rows) <= 3


def serial(row: list[str]) -> int | None:
    """The row's serial number ("12" or "12."), if its first filled cell is one."""
    first = next((c for c in row if c), "")
    return int(first.rstrip(".")) if re.fullmatch(r"\d{1,3}\.?", first) else None


def note_start(raw: list[list[str]]) -> int | None:
    """Index of the sentence row in a header-plus-note table, or None for a header fragment."""
    if len(raw) < 2:
        return None
    empties = [i for i, r in enumerate(raw) if not any(r)]
    start = empties[-1] + 1 if empties and empties[-1] + 1 < len(raw) else len(raw) - 1
    if sum(1 for r in raw[:start] for c in r if c) < 3:  # too little header to be a real table
        return None
    longest = max((len(c) for c in raw[start]), default=0)
    return start if start > 0 and longest >= 30 else None


def build_header(header_rows: list[list[str]], data_rows: list[list[str]], ncols: int):
    """Merge multi-row headers and drop empty columns.

    Header labels often sit one or two columns away from the data they
    describe, so each label is attached to the nearest column that holds data.
    """
    data_cols = [c for c in range(ncols) if any(r[c] for r in data_rows)]
    labels: dict[int, list[str]] = {c: [] for c in data_cols}
    extra: dict[int, list[str]] = {}
    for row in header_rows:
        for c, text in enumerate(row):
            if not text:
                continue
            near = min(data_cols, key=lambda d: (abs(d - c), d)) if data_cols else None
            if near is not None and abs(near - c) <= 2:
                labels[near].append(text)
            else:
                extra.setdefault(c, []).append(text)
    cols = sorted(set(data_cols) | set(extra))
    names, seen = [], {}
    for c in cols:
        name = " ".join(labels.get(c, []) + extra.get(c, [])) or f"col{c}"
        seen[name] = seen.get(name, 0) + 1
        names.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return names, cols


def page_lines(page, table_boxes):
    """Text lines that are not inside any table and not part of the running header."""
    lines = []
    for line in page.extract_text_lines():
        cy = (line["top"] + line["bottom"]) / 2
        cx = (line["x0"] + line["x1"]) / 2
        if any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in table_boxes):
            continue
        text = clean(line["text"])
        if not text or any(h in text for h in RUNNING_HEADER) or re.fullmatch(r"\d{1,3}", text):
            continue
        lines.append((line["top"], text))
    return lines


def read_doc(doc: str, path: Path) -> list[Table]:
    tables: list[Table] = []
    ctx = {"section": "", "section_title": "", "table_title": ""}

    def update_context(lines, start, end, table_top=None):
        """Apply headings found between y=start and y=end to the running context."""
        span = [(top, text) for top, text in lines if start <= top < end]
        for top, text in span:
            if m := SECTION.match(text):
                ctx.update(section=m.group(1), section_title=m.group(2), table_title="")
            elif len(text) < 40 and (m := ANNEX.match(text)):  # a standalone annex title, not a sentence
                ctx.update(section=m.group(1).replace(" ", ""), section_title=text, table_title="")
            elif TITLE.match(text):
                ctx["table_title"] = text
        # a short line right above a table, not a sentence, is that table's caption
        if table_top is not None and span:
            top, text = span[-1]
            is_caption = (table_top - top < 45 and len(text) < 80 and text[0].isupper()
                          and not text.endswith((".", ";", ":")) and "Clause" not in text
                          and not SECTION.match(text))
            if is_caption:
                ctx["table_title"] = text

    with pdfplumber.open(path) as pdf:
        for pno, page in enumerate(pdf.pages, start=1):
            found = sorted(page.find_tables(), key=lambda t: t.bbox[1])
            # a border drawn around the whole page is not a table: keep its text as a page note
            frames = [t for t in found if is_frame(t, page)]
            if frames:
                found = [t for t in found if t not in frames]
                inner = [t.bbox for t in found]
                text = " ".join(text for top, text in page_lines(page, inner))
                note = Table(doc, ctx["section"], ctx["section_title"], "page text (bordered page)",
                             [pno], ["text"], [0], 1, kind="page")
                note.rows.append([text])
                note.row_pages.append(pno)
                tables.append(note)
            lines = page_lines(page, [t.bbox for t in found])
            cursor = 0.0
            for t in found:
                update_context(lines, cursor, t.bbox[1], table_top=t.bbox[1])
                cursor = t.bbox[3]
                section, section_title, table_title = ctx["section"], ctx["section_title"], ctx["table_title"]

                raw = [[clean(c) for c in r] for r in t.extract()]
                if not raw:
                    continue
                ncols = max(len(r) for r in raw)
                raw = [r + [""] * (ncols - len(r)) for r in raw]
                kind = "data"
                first_data = next((i for i, r in enumerate(raw) if is_data_row(r)), None)
                if first_data is None:
                    # label tables: rows start with a name ("GSB", "Edge Line") and carry numbers
                    kind = "label"
                    first_data = next((i for i, r in enumerate(raw) if i > 0 and is_label_row(r)), None)
                if first_data is None:
                    # note tables: a header, then one sentence ("MLFF toll system shall be implemented")
                    kind = "note"
                    first_data = note_start(raw)
                if first_data is None:
                    continue  # header fragment ("Sr. / No") with no content
                header_rows, data_rows = raw[:first_data], raw[first_data:]

                names, cols = build_header(header_rows, data_rows, ncols)
                has_header = any(any(r) for r in header_rows)
                prev = tables[-1] if tables else None
                mapping = None
                # continuing at the top of the next page, in the same section -> one table
                if prev and prev.section == section and pno == prev.pages[-1] + 1 and t.bbox[1] < 150:
                    serial_follows = serial(data_rows[0]) is not None and \
                        serial(data_rows[0]) == (serial(prev.rows[-1]) or -99) + 1
                    same_title = prev.table_title == table_title
                    restarts = serial(data_rows[0]) == 1 and bool(prev.rows)  # Sr. No. 1 again = a new list
                    if ncols == prev.raw_ncols and (serial_follows or (same_title and not restarts)):
                        # prefer this page's own data columns when they line up with the table's
                        mapping = cols if len(cols) == len(prev.columns) else prev.mapping
                    elif same_title and not restarts and (not has_header or names == prev.columns) \
                            and len(cols) == len(prev.columns):
                        mapping = cols
                if mapping is not None:
                    target = prev
                else:
                    target = Table(doc, section, section_title, table_title, [], names, cols, ncols, kind=kind)
                    tables.append(target)
                    mapping = cols
                if pno not in target.pages:
                    target.pages.append(pno)
                for r in data_rows:
                    if any(r):
                        target.rows.append([r[c] for c in mapping])
                        target.row_pages.append(pno)
            # headings below the last table carry over to the next page
            update_context(lines, cursor, float("inf"))
    return tables


def write(tables: list[Table]) -> None:
    index = []
    for doc in {t.doc for t in tables}:
        (OUT / doc).mkdir(parents=True, exist_ok=True)
        for old in (OUT / doc).glob("*.csv"):  # drop results of the previous run
            old.unlink()
    counters: dict[str, int] = {}
    for t in tables:
        counters[t.doc] = counters.get(t.doc, 0) + 1
        sec = re.sub(r"[^\w.]+", "", t.section) or "nosec"
        name = f"{t.doc}_{counters[t.doc]:02d}_{sec}.csv"
        with open(OUT / t.doc / name, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["doc", "page", "section", "table_title"] + t.columns)
            for page, row in zip(t.row_pages, t.rows):
                w.writerow([t.doc, page, t.section, t.table_title] + row)
        index.append({"file": f"{t.doc}/{name}", "doc": t.doc, "section": t.section,
                      "section_title": t.section_title, "table_title": t.table_title,
                      "pages": f"{t.pages[0]}-{t.pages[-1]}", "rows": len(t.rows), "kind": t.kind,
                      "columns": " | ".join(t.columns)})
    # keep index rows of documents that were not re-read in this run
    redone = {t.doc for t in tables}
    index_path = OUT / "index.csv"
    if index_path.exists():
        with open(index_path, encoding="utf-8") as f:
            kept = [r for r in csv.DictReader(f) if r["doc"] not in redone]
        index = kept + index
    with open(index_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(index[-1]))
        w.writeheader()
        w.writerows(index)


def main() -> None:
    """python src/reader.py            -> read every document
       python src/reader.py tcsS schB  -> read only those documents, keep the rest of the index"""
    wanted = sys.argv[1:] or list(DOCS)
    all_tables: list[Table] = []
    for doc in wanted:
        tables = read_doc(doc, DOCS[doc])
        print(f"{doc}: {len(tables)} tables, {sum(len(t.rows) for t in tables)} rows")
        all_tables += tables
    write(all_tables)
    print(f"saved to {OUT}")


if __name__ == "__main__":
    main()
