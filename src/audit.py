"""Audit the Phase 1 extraction against the PDFs.

For every page it checks that the words inside pdfplumber's table areas
made it into the CSVs (as cell values or column names), and lists tables
that the reader skipped. For every CSV it checks row numbering, empty
rows, duplicate rows and cells that look merged.

Usage:  python src/audit.py
Output: printed summary + out/raw/audit_pages.csv + out/raw/audit_tables.csv
"""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from pathlib import Path

import pdfplumber

from reader import DOCS, OUT, CHAINAGE, RUNNING_HEADER, is_frame

TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9+./-]*")


def tokens(text: str) -> list[str]:
    return [t.strip(".").lower() for t in TOKEN.findall(text or "") if t.strip(".")]


def load_csvs():
    """doc -> page -> Counter of tokens found in CSV cells / headers; plus per-table rows."""
    by_page: dict[str, dict[int, Counter]] = defaultdict(lambda: defaultdict(Counter))
    tables = []
    with open(OUT / "index.csv", encoding="utf-8") as f:
        index = list(csv.DictReader(f))
    for entry in index:
        with open(OUT / entry["file"], encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader)
            rows = list(reader)
        header_tokens = Counter(t for h in header[4:] for t in tokens(h))
        pages = {int(r[1]) for r in rows}
        for p in pages:  # column names count as captured on every page of the table
            by_page[entry["doc"]][p].update(header_tokens)
        for r in rows:
            by_page[entry["doc"]][int(r[1])].update(t for c in r[4:] for t in tokens(c))
        tables.append((entry, header, rows))
    return by_page, tables


def audit_pages(by_page):
    results = []
    for doc, path in DOCS.items():
        with pdfplumber.open(path) as pdf:
            for pno, page in enumerate(pdf.pages, start=1):
                found = page.find_tables()
                if not found:
                    continue
                want = Counter()
                for t in found:
                    if is_frame(t, page):
                        # a page border: its own words are the page text minus the inner tables
                        inner = [o.bbox for o in found if o is not t]
                        for line in page.extract_text_lines():
                            cy, cx = (line["top"] + line["bottom"]) / 2, (line["x0"] + line["x1"]) / 2
                            inside = any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in inner)
                            if not inside and not any(h in line["text"] for h in RUNNING_HEADER):
                                want.update(tokens(line["text"]))
                        continue
                    for row in t.extract():
                        for cell in row:
                            want.update(tokens(cell))
                have = by_page[doc][pno]
                missing = want - have
                total = sum(want.values())
                lost = sum(missing.values())
                chain_missing = sorted(k for k in missing if CHAINAGE.fullmatch(k))
                results.append({
                    "doc": doc, "page": pno, "tables_on_page": len(found),
                    "table_words": total, "missing_words": lost,
                    "coverage": round(1 - lost / total, 3) if total else 1.0,
                    "missing_chainages": " ".join(chain_missing),
                    "missing_sample": " ".join(sorted(missing)[:25]),
                })
    return results


def audit_tables(tables):
    results = []
    for entry, header, rows in tables:
        issues = []
        cells = [r[4:] for r in rows]
        if any(len(r) != len(header) for r in rows):
            issues.append("ragged rows")
        empty = sum(1 for c in cells if not any(x.strip() for x in c))
        if empty:
            issues.append(f"{empty} empty rows")
        dupes = [k for k, v in Counter(tuple(c) for c in cells).items() if v > 1]
        if dupes:
            issues.append(f"{len(dupes)} duplicate rows")
        merged = [x for c in cells for x in c if len(CHAINAGE.findall(x)) > 2]
        if merged:
            issues.append(f"{len(merged)} cells with >2 chainages (merged?)")
        # serial number checks on the first column, when it is numeric
        serial = [re.sub(r"\D", "", c[0]) for c in cells if c and re.fullmatch(r"\d{1,3}\.?", c[0].strip())]
        nums = [int(s) for s in serial]
        if len(nums) >= 3:
            gaps = sorted(set(range(nums[0], max(nums) + 1)) - set(nums))
            repeats = sorted(k for k, v in Counter(nums).items() if v > 1)
            if gaps:
                issues.append(f"serial gaps {gaps[:10]}")
            if repeats:
                issues.append(f"serial repeats {repeats[:10]}")
        blank_cols = [h for i, h in enumerate(header[4:]) if all(not c[i].strip() for c in cells)] if cells else []
        if blank_cols:
            issues.append(f"empty columns {blank_cols}")
        if any(h.startswith("col") for h in header[4:]):
            issues.append("unnamed columns")
        results.append({"file": entry["file"], "pages": entry["pages"], "rows": len(rows),
                        "issues": "; ".join(issues)})
    return results


def write(name, rows):
    with open(OUT / name, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main() -> None:
    by_page, tables = load_csvs()
    pages = audit_pages(by_page)
    tabs = audit_tables(tables)
    write("audit_pages.csv", pages)
    write("audit_tables.csv", tabs)

    total = sum(p["table_words"] for p in pages)
    lost = sum(p["missing_words"] for p in pages)
    print(f"table words in PDFs: {total}, captured: {total - lost} ({(total - lost) / total:.1%})")
    print("\nPAGES BELOW 98% COVERAGE OR MISSING A CHAINAGE:")
    for p in pages:
        if p["coverage"] < 0.98 or p["missing_chainages"]:
            print(f"  {p['doc']} p{p['page']:>3}  cov={p['coverage']:.0%}  lost={p['missing_words']:>3}"
                  f"  chainages={p['missing_chainages'] or '-'}  | {p['missing_sample'][:90]}")
    print("\nTABLES WITH ISSUES:")
    for t in tabs:
        if t["issues"]:
            print(f"  {t['file']:24} p{t['pages']:7} n={t['rows']:>3}  {t['issues']}")


if __name__ == "__main__":
    main()
