"""Phase 7: measure how good the pipeline is.

Collects every accuracy number in one place:
  1. extraction coverage      - from the Phase 1 audit (out/raw/audit_pages.csv)
  2. value agreement          - every extracted number is looked up on its PDF row (automatic)
  3. linking                  - how many Schedule A items are linked or explained
  4. recall on planted errors - from tests/inject_errors.py (out/eval/planted_errors.csv)
  5. precision                - from the officer verdicts saved by the review screen
  6. run time                 - from out/eval/timing.csv when present

Usage:  python src/evaluate.py
Output: printed report + out/eval/evaluation.json
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from pathlib import Path

import pdfplumber

from reader import DOCS

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out" / "eval"
NUMERIC_SKIP = {"length_lhs", "length_rhs", "total_length", "length"}  # long-number columns are checked by arithmetic


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- 1. extraction coverage

def extraction_coverage() -> dict:
    pages = read_csv(ROOT / "out/raw/audit_pages.csv")
    if not pages:
        return {"note": "run src/audit.py first"}
    words = sum(int(p["table_words"]) for p in pages)
    lost = sum(int(p["missing_words"]) for p in pages)
    missing_chainage_pages = sum(1 for p in pages if p["missing_chainages"])
    return {"pages_with_tables": len(pages), "table_words": words,
            "word_coverage": round(1 - lost / words, 4),
            "pages_missing_a_chainage": missing_chainage_pages}


# ---------------------------------------------------------------- 2. value agreement

def numbers_in(text: str) -> set[float]:
    return {float(x) for x in re.findall(r"(?<![\d+])\d+(?:\.\d+)?(?![\d+])", text)}


def value_agreement() -> dict:
    """For each item with a chainage, find its row on the PDF page and check its numbers are there."""
    items = read_csv(ROOT / "out/items/items.csv")
    page_text: dict[tuple[str, int], list[str]] = {}
    per_kind = defaultdict(lambda: [0, 0])  # kind -> [values found, values checked]
    rows_found = rows_checked = 0
    mismatches = []
    for doc in {i["doc"] for i in items}:
        with pdfplumber.open(DOCS[doc]) as pdf:
            for n, page in enumerate(pdf.pages, start=1):
                page_text[(doc, n)] = (page.extract_text() or "").split("\n")
    for i in items:
        if not i["ch_start"]:
            continue
        ch = float(i["ch_start"])
        key = f"{int(ch // 1000)}+{int(round(ch % 1000)):03d}"
        lines = [line for line in page_text.get((i["doc"], int(i["page"])), []) if key in line]
        rows_checked += 1
        if not lines:
            continue
        rows_found += 1
        on_page = set().union(*(numbers_in(line) for line in lines))
        attrs = json.loads(i["attrs"])
        for name, value in attrs.items():
            if name in NUMERIC_SKIP or not isinstance(value, (int, float)) or name.endswith(("_from", "_to")):
                continue
            per_kind[i["kind"]][1] += 1
            if float(value) in on_page:
                per_kind[i["kind"]][0] += 1
            elif len(mismatches) < 15:
                mismatches.append(f"{i['item_id']} {name}={value} not on its PDF row: {lines[0][:80]}")
    found = sum(v[0] for v in per_kind.values())
    checked = sum(v[1] for v in per_kind.values())
    return {"items_with_chainage": rows_checked, "row_located_on_page": rows_found,
            "row_location_rate": round(rows_found / rows_checked, 4) if rows_checked else None,
            "numeric_values_checked": checked, "numeric_values_on_row": found,
            "value_agreement": round(found / checked, 4) if checked else None,
            "by_kind": {k: f"{v[0]}/{v[1]}" for k, v in sorted(per_kind.items())},
            "examples_not_found": mismatches}


# ---------------------------------------------------------------- 3. linking

def linking() -> dict:
    nodes = read_csv(ROOT / "out/graph/nodes.csv")
    out = {}
    for group in sorted({n["group"] for n in nodes}):
        counts = defaultdict(int)
        for n in nodes:
            if n["group"] == group:
                counts[n["status"] + (f"/{n['confidence']}" if n["confidence"] else "")] += 1
        out[group] = dict(counts)
    return out


# ---------------------------------------------------------------- 4/5/6

def planted_errors() -> dict:
    rows = read_csv(OUT / "planted_errors.csv")
    if not rows:
        return {"note": "run tests/inject_errors.py first"}
    return {"caught": sum(r["caught"] == "yes" for r in rows), "planted": len(rows),
            "missed": [r["case"] for r in rows if r["caught"] != "yes"]}


def precision() -> dict:
    findings = json.loads((ROOT / "out/findings/findings_final.json").read_text(encoding="utf-8"))
    meta = {f["finding_id"]: f for f in findings}
    by_key = {f"{f['check']}|{f['title']}": f["finding_id"] for f in findings}
    verdicts = {}
    for r in read_csv(ROOT / "out/findings/verdicts.csv"):  # matched by check|title: finding ids change between runs
        fid = by_key.get(f"{r.get('check')}|{r.get('title')}") if r.get("check") else r["finding_id"]
        if fid:
            verdicts[fid] = r["verdict"]

    def score(ids):
        t = sum(verdicts.get(i) == "✅ True" for i in ids)
        fa = sum(verdicts.get(i) == "❌ False" for i in ids)
        return {"reviewed": sum(i in verdicts for i in ids), "total": len(ids), "true": t, "false": fa,
                "precision": round(t / (t + fa), 3) if t + fa else None}

    result = {"overall": score(list(meta))}
    for field in ("family", "severity", "confidence"):
        groups = defaultdict(list)
        for fid, f in meta.items():
            groups[f[field]].append(fid)
        result[f"by_{field}"] = {k: score(v) for k, v in sorted(groups.items())}
    return result


def ai_agreement() -> dict:
    """How the AI second opinion (src/ai_review.py) compares with the officer's verdicts."""
    path = ROOT / "out/ai/opinions.json"
    if not path.exists():
        return {"note": "run src/ai_review.py"}
    opinions = json.loads(path.read_text(encoding="utf-8"))
    findings = json.loads((ROOT / "out/findings/findings_final.json").read_text(encoding="utf-8"))
    officer = {f"{r['check']}|{r['title']}": r["verdict"] for r in read_csv(ROOT / "out/findings/verdicts.csv") if r.get("check")}
    keys = {f"{f['check']}|{f['title']}" for f in findings}
    counts = defaultdict(int)
    for k in keys & opinions.keys():
        counts[opinions[k]["opinion"]] += 1
    pairs = [(opinions[k]["opinion"], officer[k]) for k in keys & opinions.keys() & officer.keys()
             if officer[k] in ("✅ True", "❌ False") and opinions[k]["opinion"] != "needs_engineer"]
    agree = sum((o == "likely_true") == (v == "✅ True") for o, v in pairs)
    false_total = sum(v == "❌ False" for _, v in pairs)
    false_caught = sum(o == "likely_false" and v == "❌ False" for o, v in pairs)
    true_total = sum(v == "✅ True" for _, v in pairs)
    true_kept = sum(o == "likely_true" and v == "✅ True" for o, v in pairs)
    return {"findings_with_opinion": sum(counts.values()), "opinions": dict(counts),
            "compared_with_officer": len(pairs), "agreement": round(agree / len(pairs), 3) if pairs else None,
            "officer_false_flagged_by_ai": f"{false_caught} / {false_total}",
            "officer_true_kept_by_ai": f"{true_kept} / {true_total}"}


def timing() -> dict:
    rows = read_csv(OUT / "timing.csv")
    return {r["step"]: float(r["seconds"]) for r in rows} if rows else {"note": "run tests/time_pipeline.py"}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    report = {"extraction_coverage": extraction_coverage(), "value_agreement": value_agreement(),
              "linking": linking(), "planted_errors": planted_errors(), "precision": precision(), "ai_agreement": ai_agreement(),
              "timing_seconds": timing()}
    (OUT / "evaluation.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
