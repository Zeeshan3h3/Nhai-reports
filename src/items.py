"""Phase 2: turn the raw schedule tables into one clean list of items.

Every item gets a kind (box_culvert, junction, tcs_segment, ...), a chainage
in metres with its basis (design or existing), standard attribute names, and
the doc / page / section it came from.

Usage:  python src/items.py
Input:  out/raw/index.csv + CSVs, config/sections.yaml, config/synonyms.yaml
Output: out/items/items.csv      one row per item
        out/items/quality.csv    data-quality notes (odd chainages, rows without chainage, ...)
        out/items/totals.csv     "Total" rows, kept for the arithmetic checks
        out/items/unmapped.csv   tables no rule in sections.yaml covers
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "out" / "raw"
OUT = ROOT / "out" / "items"
META = ["doc", "page", "section", "table_title"]

SECTIONS = yaml.safe_load((ROOT / "config/sections.yaml").read_text(encoding="utf-8"))
SYNONYMS = yaml.safe_load((ROOT / "config/synonyms.yaml").read_text(encoding="utf-8"))
COLUMN_ROLES = [(c["role"], re.compile(c["pattern"])) for c in SYNONYMS["columns"]]
VALUE_NAMES = {alias: name for name, aliases in SYNONYMS["values"].items() for alias in aliases}

CHAINAGE_RE = re.compile(r"(\d{1,3})\s*\+\s*(\d{1,3})(?:\.\d+)?")
NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?")
ARRANGEMENT_RE = re.compile(r"^(\d+)\s*[x×X*]\s*(\d+(?:\.\d+)?)")


# ---------------------------------------------------------------- parsing helpers

def parse_chainage(text: str) -> tuple[float | None, str | None]:
    """'125+270' -> 125270.0 metres. Returns (value, issue)."""
    text = (text or "").strip()
    if m := CHAINAGE_RE.search(text):
        km, metres = m.group(1), m.group(2)
        issue = None if len(metres) == 3 else f"chainage '{m.group(0)}' has {len(metres)} digits after '+'"
        return int(km) * 1000 + int(metres), issue
    if re.fullmatch(r"\d{2,3}\.\d{1,3}", text):  # 116.670 written in km
        return round(float(text) * 1000, 1), None
    return None, None


TYPE_ROLES = ("culvert_type", "junction_type", "crossing_type", "junction_category", "type_of_structure")


def parse_value(text: str, role: str = ""):
    """'7.0' -> 7.0, '15o' -> 15.0, '-' -> None, 'Balancing' -> 'Balancing'."""
    text = (text or "").strip()
    if text in ("", "-", "--", "—", "NA", "N/A"):
        return None
    if m := NUMBER_RE.match(text):
        rest = text[m.end():].strip().lower()
        if rest in ("", "o", "°", "deg", "m", "mm", "km", "%"):
            return float(m.group(0))
    # short forms ("BC", "T") are only expanded in type columns: "BC" is a box culvert there,
    # but Bituminous Concrete in a pavement table
    return VALUE_NAMES.get(text.lower(), text) if role in TYPE_ROLES else text


def column_roles(header: list[str]) -> list[tuple[str, str | None]]:
    """Map each column header to (role, basis). basis is design/existing/None."""
    roles, seen, last_basis = [], {}, None
    for h in header:
        low = h.lower()
        role = next((r for r, pat in COLUMN_ROLES if pat.search(low)), None)
        role = role or re.sub(r"[^a-z0-9]+", "_", low).strip("_") or "col"
        basis = "existing" if "existing" in low else "design" if "design" in low else None
        if role == "chainage_from":
            last_basis = basis
        elif role == "chainage_to":
            basis = basis or last_basis  # "To" belongs to the "From" just before it
        seen[role] = seen.get(role, 0) + 1
        roles.append((role if seen[role] == 1 else f"{role}_{seen[role]}", basis))
    return roles


def match_rule(entry: dict) -> dict | None:
    for rule in SECTIONS["rules"]:
        if rule["doc"] != entry["doc"] or rule["section"] != entry["section"]:
            continue
        if rule.get("title", "").lower() not in entry["table_title"].lower():
            continue
        if rule.get("section_title", "").lower() not in entry["section_title"].lower():
            continue
        return rule
    return None


# ---------------------------------------------------------------- main work

def build_items():
    items, quality, totals, unmapped = [], [], [], []
    with open(RAW / "index.csv", encoding="utf-8") as f:
        index = list(csv.DictReader(f))

    for t_no, entry in enumerate(index):
        rule = match_rule(entry)
        if rule is None:
            unmapped.append({k: entry[k] for k in ("file", "doc", "section", "section_title",
                                                   "table_title", "pages", "rows", "kind")})
            continue
        with open(RAW / entry["file"], encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader)[len(META):]
            rows = list(reader)
        roles = column_roles(header)
        default_basis = SECTIONS["defaults"][entry["doc"]]
        has_chainage_col = any(r.startswith("chainage") for r, _ in roles)

        def note(row_no, page, issue, detail=""):
            quality.append({"file": entry["file"], "row_no": row_no, "doc": entry["doc"], "page": page,
                            "section": entry["section"], "issue": issue, "detail": detail})

        prev = None
        for row_no, row in enumerate(rows, start=1):
            page = int(row[1])
            cells = dict(zip(roles, row[len(META):]))
            texts = [c.strip() for c in row[len(META):] if c.strip()]
            if not texts:
                continue
            if texts[0].lower() == "nil":
                note(row_no, page, "table says Nil", "no items of this kind")
                continue
            if any(re.match(r"(sub\s*)?total", t.lower()) for t in texts):
                totals.append({"file": entry["file"], "kind": rule["kind"], "tag": rule.get("tag", ""),
                               "doc": entry["doc"], "page": page, "section": entry["section"],
                               "values": json.dumps({r: v for (r, _), v in cells.items() if v.strip()})})
                continue

            # ---- chainage: from / to / point, per basis
            found: dict[str, dict[str, float]] = {}
            for (role, basis), value in cells.items():
                if not role.startswith("chainage"):
                    continue
                metres, issue = parse_chainage(value)
                if issue:
                    note(row_no, page, "odd chainage format", issue)
                if metres is None:
                    continue
                slot = "to" if role.startswith("chainage_to") else "from"
                found.setdefault(basis or default_basis, {}).setdefault(slot, metres)
            if not found and not has_chainage_col:
                # badly merged header: look for a chainage anywhere in the row
                for value in row[len(META):]:
                    metres, _ = parse_chainage(value)
                    if metres is not None:
                        found[default_basis] = {"from": metres}
                        break

            serial = cells.get(("serial", None), "").strip()
            if not found and has_chainage_col:
                if prev is not None and not serial:
                    # a wrapped line of the previous row (long remarks): attach it there
                    prev["attrs"].setdefault("continued", []).append(" ".join(texts))
                    continue
                note(row_no, page, "row without chainage", " | ".join(texts)[:120])

            basis = "design" if "design" in found else next(iter(found), "")
            ch = found.get(basis, {})
            start = ch.get("from")
            end = ch.get("to", start)

            # ---- attributes
            attrs = {}
            for (role, b), value in cells.items():
                if role.startswith("chainage") or role in ("serial", "x") or not value.strip():
                    continue
                if role == "span_arrangement":
                    if m := ARRANGEMENT_RE.match(value.strip()):  # "2 x 7.0"
                        attrs["span_nos"], attrs["span"] = float(m.group(1)), float(m.group(2))
                        continue
                    if isinstance(parse_value(value), float):  # a single size: "Span/Dia (m)" = 1.2
                        attrs["span"] = parse_value(value)
                        continue
                attrs[role] = parse_value(value, role.rstrip("_0123456789"))
            for other, slots in found.items():
                if other != basis:  # e.g. the existing chainage of a realignment
                    attrs[f"{other}_from"] = slots.get("from")
                    attrs[f"{other}_to"] = slots.get("to")
            if start is not None and end is not None and end < start:
                note(row_no, page, "chainage runs backwards", f"from {start} to {end}")

            item = {
                "item_id": f"{entry['doc']}-{entry['section']}-t{t_no:03d}-{serial.rstrip('.') or row_no}",
                "kind": rule["kind"], "tag": rule.get("tag", ""),
                "ch_basis": basis, "ch_start": start, "ch_end": end,
                "attrs": attrs, "doc": entry["doc"], "page": page, "section": entry["section"],
                "table_title": entry["table_title"], "source_file": entry["file"], "row_no": row_no,
            }
            items.append(item)
            prev = item
    return items, quality, totals, unmapped


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    items, quality, totals, unmapped = build_items()
    item_fields = ["item_id", "kind", "tag", "ch_basis", "ch_start", "ch_end", "attrs",
                   "doc", "page", "section", "table_title", "source_file", "row_no"]
    write_csv(OUT / "items.csv", [{**i, "attrs": json.dumps(i["attrs"], ensure_ascii=False)} for i in items],
              item_fields)
    write_csv(OUT / "quality.csv", quality, ["file", "row_no", "doc", "page", "section", "issue", "detail"])
    write_csv(OUT / "totals.csv", totals, ["file", "kind", "tag", "doc", "page", "section", "values"])
    write_csv(OUT / "unmapped.csv", unmapped,
              ["file", "doc", "section", "section_title", "table_title", "pages", "rows", "kind"])

    print(f"items: {len(items)}   quality notes: {len(quality)}   totals: {len(totals)}   "
          f"unmapped tables: {len(unmapped)}")
    counts: dict[str, int] = {}
    for i in items:
        key = f"{i['doc']}:{i['kind']}" + (f"/{i['tag']}" if i["tag"] else "")
        counts[key] = counts.get(key, 0) + 1
    for key in sorted(counts):
        print(f"  {key:45} {counts[key]}")


if __name__ == "__main__":
    main()
