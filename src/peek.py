"""Quick look at the tables pdfplumber finds on one PDF page.

Usage:  python src/peek.py <page> [pdf path]
Page numbers are 1-based, as shown in a PDF viewer.
"""
import sys

import pdfplumber

DEFAULT_PDF = "data/schedules/Schedule B (NH-753B).pdf"


def main() -> None:
    page_no = int(sys.argv[1])
    path = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_PDF
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[page_no - 1]
        text = page.extract_text()
        print(f"{path} | page {page_no} | {len(text)} characters")
        for line in text.split("\n")[:8]:
            print(line)


if __name__ == "__main__":
    main()
