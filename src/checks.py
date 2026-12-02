"""Phase 4: run checks over the items and links, and write findings.

Each check reads the Phase 2 items / Phase 3 links and returns findings.
Every finding carries its evidence (doc, page, section, value), so an
officer can open the PDF page and see it for themselves.

Check families:
  count        - summary tables against the lists they summarise; serial numbering
  consistency  - linked items that disagree (opening size, junction type)
  completeness - items in one document with no partner in the other; empty appendices
  coverage     - TCS segments run end to end with no gaps or overlaps
  arithmetic   - range lengths, LHS + RHS = total, "Total" rows = sum of rows
  compliance   - underpass clearances against the standard Schedule B itself sets

Usage:  python src/checks.py
Output: out/findings/findings.csv and findings.json
"""
from __future__ import annotations

import csv
import json
import math
import re
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CFG = yaml.safe_load((ROOT / "config/checks.yaml").read_text(encoding="utf-8"))
SEV = CFG["severity"]
SEV_ORDER = {"Critical": 0, "Major": 1, "Minor": 2, "Advisory": 3}
OUT = ROOT / "out" / "findings"
META = ["doc", "page", "section", "table_title"]
TYPE_NAMES = {"t": "t_junction", "t-junction": "t_junction", "t_junction": "t_junction",
              "y": "y_junction", "y-junction": "y_junction", "y_junction": "y_junction",
              "x": "cross_junction", "cross junction": "cross_junction", "cross_junction": "cross_junction"}


# ---------------------------------------------------------------- loading

def load():
    with open(ROOT / "out/items/items.csv", encoding="utf-8") as f:
        items = list(csv.DictReader(f))
    for i in items:
        i["attrs"] = json.loads(i["attrs"])
        for k in ("ch_start", "ch_end"):
            i[k] = float(i[k]) if i[k] else None
    with open(ROOT / "out/graph/nodes.csv", encoding="utf-8") as f:
        nodes = list(csv.DictReader(f))
    with open(ROOT / "out/graph/mentions.csv", encoding="utf-8") as f:
        mentions = list(csv.DictReader(f))
    with open(ROOT / "out/items/totals.csv", encoding="utf-8") as f:
        totals = list(csv.DictReader(f))
    with open(ROOT / "out/raw/index.csv", encoding="utf-8") as f:
        index = list(csv.DictReader(f))
    return items, nodes, mentions, totals, index


def km(m: float | None) -> str:
    return "" if m is None else f"{int(m // 1000)}+{int(round(m % 1000)):03d}"


def num(v) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def ev(item: dict, value: str = "") -> dict:
    """One piece of evidence: where to look and what it says there."""
    ch = item.get("ch_start")
    where = f"{item['ch_basis']} Ch. {km(ch)}" if ch is not None else ""
    return {"doc": item["doc"], "page": int(item["page"]), "section": item["section"],
            "table_title": item.get("table_title", ""), "item_id": item["item_id"],
            "chainage": where, "value": value}


def finding(check, family, title, detail, evidence, rule, action, confidence="high", chainage=None):
    return {"check": check, "family": family, "severity": SEV[check], "confidence": confidence,
            "title": title, "detail": detail, "evidence": evidence, "rule": rule,
            "suggested_action": action, "status": "For officer review", "chainage": chainage}


# ---------------------------------------------------------------- count family

def check_summary_counts(items, **_):
    out = []
    for doc, mapping in CFG["summaries"].items():
        for s in (i for i in items if i["doc"] == doc and i["kind"] == "structure_count"):
            name = s["attrs"].get("name") or s["attrs"].get("col1")
            stated = num(s["attrs"].get("count", s["attrs"].get("col2"))) or 0
            spec = mapping.get(name)
            if spec is None:
                continue
            listed = [i for i in items if i["doc"] == doc and i["kind"] in spec["kind"]
                      and all(i["attrs"].get(k) == v for k, v in spec.get("attr", {}).items())]
            if len(listed) == stated:
                continue
            pages = sorted({int(i["page"]) for i in listed})
            out.append(finding(
                "summary_count_mismatch", "count",
                f"{doc}: summary says {int(stated)} {name.replace('No. of ', '')}, the list has {len(listed)}",
                f"The summary table states {int(stated)}, but the detailed list(s) in the same schedule "
                f"contain {len(listed)} entries (pages {', '.join(map(str, pages)) or '-'}).",
                [ev(s, f"summary: {name} = {int(stated)}")] +
                ([ev(listed[0], f"list starts here ({len(listed)} rows)")] if listed else []),
                f"{doc} summary table (section {s['section']})",
                "Reconcile the summary count with the detailed list; correct whichever is wrong."))
    return out


def check_serial_numbering(index, **_):
    out = []
    for entry in index:
        if entry.get("kind") not in ("data", "label") or int(entry["rows"]) < 3:
            continue
        with open(ROOT / "out/raw" / entry["file"], encoding="utf-8") as f:
            rows = list(csv.reader(f))[1:]
        serials = []
        for r in rows:
            first = r[len(META)].strip() if len(r) > len(META) else ""
            if re.fullmatch(r"\d{1,3}\.?", first):
                serials.append((int(first.rstrip(".")), int(r[1])))
        if len(serials) < 3:
            continue
        for (prev, _), (cur, page) in zip(serials, serials[1:]):
            if cur == prev:
                problem = f"serial number {cur} appears twice in a row"
            elif cur > prev + 1:
                missing = list(range(prev + 1, cur))
                problem = f"serial number(s) {', '.join(map(str, missing))} missing between {prev} and {cur}"
            else:
                continue  # a restart (new sub-list) is normal
            item = {"doc": entry["doc"], "page": page, "section": entry["section"],
                    "table_title": entry["table_title"], "item_id": entry["file"], "ch_start": None, "ch_basis": ""}
            out.append(finding(
                "serial_numbering", "count", f"{entry['doc']} {entry['section']}: {problem}",
                f"In the table on page {page} ({entry['table_title'] or entry['section_title']}), {problem}. "
                "A row may have been deleted or duplicated without renumbering.",
                [ev(item, problem)], f"{entry['doc']} section {entry['section']}",
                "Check whether a row is missing or duplicated, then renumber the table."))
    return out


# ---------------------------------------------------------------- consistency family

def opening(item: dict) -> tuple[float | None, str]:
    """Waterway of a culvert/bridge: area for pipes and boxes with a height, otherwise total width."""
    a = item["attrs"]
    n, span = num(a.get("span_nos")) or 1.0, num(a.get("span"))
    if span is None:
        return None, ""
    if a.get("culvert_type") == "pipe_culvert" or item["kind"] == "pipe_culvert":
        return n * math.pi * (span / 2) ** 2, "area_m2"
    vc = num(a.get("vertical_clearance"))
    if vc:
        return n * span * vc, "area_m2"
    return n * span, "width_m"


def describe(item: dict) -> str:
    a = item["attrs"]
    n, span = num(a.get("span_nos")) or 1, num(a.get("span"))
    kind = a.get("culvert_type") or item["kind"]
    h = f", height {a['vertical_clearance']} m" if num(a.get("vertical_clearance")) else ""
    return f"{kind.replace('_', ' ')} {int(n)} x {span} m{h}"


def check_openings(items, nodes, **_):
    out, by_id = [], {i["item_id"]: i for i in items}
    for n in nodes:
        if n["group"] not in ("culvert", "bridge") or n["status"] != "linked":
            continue
        a, b = by_id[n["a_item"]], by_id[n["b_item"]]
        (oa, ua), (ob, ub) = opening(a), opening(b)
        if oa is None or ob is None:
            continue
        if ua != ub:  # existing box without a height: compare widths
            oa, ob = (num(a["attrs"].get("span_nos")) or 1) * num(a["attrs"]["span"]), \
                     (num(b["attrs"].get("span_nos")) or 1) * num(b["attrs"]["span"])
            ua = "width_m"
        if ob >= oa * 0.999:
            continue
        unit = "m²" if ua == "area_m2" else "m"
        out.append(finding(
            "opening_reduced", "consistency",
            f"Proposed {n['group']} at design Ch. {km(b['ch_start'])} is smaller than the existing one",
            f"Existing (Schedule A): {describe(a)}, opening {oa:.2f} {unit}. "
            f"Proposed (Schedule B): {describe(b)}, opening {ob:.2f} {unit}. "
            f"The proposed waterway is {100 * (1 - ob / oa):.0f}% smaller.",
            [ev(a, describe(a)), ev(b, describe(b))],
            "Waterway of a rebuilt structure should not be less than the existing one unless justified by hydrology",
            "Confirm the proposed size against the hydraulic design, or increase it.",
            confidence="high" if n["confidence"] == "sure" else "medium", chainage=b["ch_start"]))
    return out


def check_junction_types(items, nodes, **_):
    out, by_id = [], {i["item_id"]: i for i in items}
    for n in nodes:
        if n["group"] != "junction" or n["status"] != "linked":
            continue
        a, b = by_id[n["a_item"]], by_id[n["b_item"]]
        def jtype(item):  # Schedule A keeps T/Y/X under "Junction Category" ("Junction Type" = At Grade)
            for key in ("junction_type", "junction_category"):
                t = TYPE_NAMES.get(str(item["attrs"].get(key, "")).lower())
                if t:
                    return t, item["attrs"][key]
            return None, None
        (ta, raw_a), (tb, raw_b) = jtype(a), jtype(b)
        if not ta or not tb or ta == tb:
            continue
        out.append(finding(
            "junction_type_changed", "consistency",
            f"Junction at design Ch. {km(b['ch_start'])}: {ta.replace('_', '-')} existing, {tb.replace('_', '-')} proposed",
            f"Schedule A lists a {ta.replace('_', ' ')} here; Schedule B proposes a {tb.replace('_', ' ')}. "
            "This may be an intended improvement, or the two schedules describe different junctions.",
            [ev(a, f"existing type: {raw_a}"), ev(b, f"proposed type: {raw_b}")],
            "Schedule A (existing site) and Schedule B (scope) should describe the same junction",
            "Confirm the junction type is intended and that both schedules refer to the same location.",
            confidence="medium", chainage=b["ch_start"]))
    return out


# ---------------------------------------------------------------- completeness family

def nearest(item_ch: float, candidates: list[dict]) -> str:
    if not candidates or item_ch is None:
        return "none"
    c = min(candidates, key=lambda m: abs(float(m["ch_design"]) - item_ch))
    return f"Ch. {km(float(c['ch_design']))} ({float(c['ch_design']) - item_ch:+.0f} m, {c['kind']})"


def check_unlinked(items, nodes, mentions, **_):
    out, by_id = [], {i["item_id"]: i for i in items}
    design_of = {m["item_id"]: float(m["ch_design"]) for m in mentions if m["ch_design"]}
    b_side = defaultdict(list)
    for m in mentions:
        if m["side"] == "b" and m["ch_design"]:
            b_side[m["node_id"].split("-")[0]].append(m)
    for n in nodes:
        group = n["group"]
        if group == "tcs":
            continue
        if n["status"] == "a_only":
            a = by_id[n["a_item"]]
            dch = design_of.get(a["item_id"])
            check = "existing_junction_not_covered" if group == "junction" else "existing_structure_not_covered"
            what = describe(a) if group != "junction" else f"{a['attrs'].get('junction_type')}"
            out.append(finding(
                check, "completeness",
                f"Existing {group} at Ch. {km(a['ch_start'])} (≈ design {km(dch)}) has no entry in Schedule B",
                f"Schedule A lists an existing {what} at existing Ch. {km(a['ch_start'])}. "
                f"No Schedule B {group} lies within the matching distance of its converted chainage "
                f"(≈ design {km(dch)}). Nearest Schedule B {group}: {nearest(dch, b_side[group])}.",
                [ev(a, what)],
                "Schedule B 7.2.2: existing culverts are to be reconstructed per 7.2.8"
                if group == "culvert" else "Every existing structure/junction should be retained, rebuilt or removed explicitly",
                "State in Schedule B whether this item is retained, reconstructed or dismantled.",
                confidence="medium", chainage=dch))
        elif n["status"] == "b_only" and group in ("culvert", "bridge"):
            b = by_id[n["b_item"]]
            if b["tag"] not in ("reconstruction", "new_or_reconstruction"):
                continue
            if b["tag"] == "new_or_reconstruction" and b["attrs"].get("new_reconstruction", "").lower().startswith("new"):
                continue  # 7.2.2 rows marked "New Construction" need no existing partner
            out.append(finding(
                "rebuild_without_existing", "completeness",
                f"Schedule B rebuilds a {group} at design Ch. {km(b['ch_start'])}, but Schedule A has none there",
                f"Schedule B lists a reconstruction ({describe(b)}) at design Ch. {km(b['ch_start'])}, "
                f"but no existing {group} in Schedule A converts to within the matching distance.",
                [ev(b, describe(b))],
                "A reconstruction needs an existing structure in the site inventory (Schedule A)",
                "Add the existing structure to Schedule A, or correct the chainage / description in Schedule B.",
                confidence="medium", chainage=b["ch_start"]))
    return out


def page_has_graphics(doc: str, page_no: int) -> bool:
    """True when the page carries an image or a drawing (a map is content, even without text)."""
    import pdfplumber
    from reader import DOCS
    with pdfplumber.open(DOCS[doc]) as pdf:
        page = pdf.pages[page_no - 1]
        return bool(page.images) or len(page.curves) + len(page.lines) > 40


def check_empty_appendix(index, **_):
    out = []
    for entry in index:
        if entry.get("kind") != "page":
            continue
        with open(ROOT / "out/raw" / entry["file"], encoding="utf-8") as f:
            row = list(csv.reader(f))[1]
        text = row[-1].strip()
        if len(text) < 120 and re.search(r"appendix|annex", text, re.I) \
                and not page_has_graphics(entry["doc"], int(row[1])):
            item = {"doc": entry["doc"], "page": int(row[1]), "section": entry["section"],
                    "table_title": "", "item_id": entry["file"], "ch_start": None, "ch_basis": ""}
            out.append(finding(
                "empty_appendix", "completeness", f"{entry['doc']} page {row[1]}: '{text}' has no content",
                f"The page carries only the heading '{text}' and no table or text.",
                [ev(item, text)], "Every appendix referred to in the schedule must be filled in",
                "Provide the missing appendix content."))
    return out


# ---------------------------------------------------------------- coverage family

def check_tcs_coverage(items, **_):
    out, tol = [], CFG["length_tolerance_m"]
    for doc in ("schB", "tcsS"):
        segs = sorted((i for i in items if i["kind"] == "tcs_segment" and i["doc"] == doc), key=lambda i: i["ch_start"])
        for a, b in zip(segs, segs[1:]):
            gap = b["ch_start"] - a["ch_end"]
            if abs(gap) <= tol:
                continue
            kind = "gap" if gap > 0 else "overlap"
            out.append(finding(
                "tcs_gap_or_overlap", "coverage",
                f"{doc}: TCS {kind} of {abs(gap):.0f} m at Ch. {km(min(a['ch_end'], b['ch_start']))}",
                f"Segment ending at Ch. {km(a['ch_end'])} is followed by one starting at Ch. {km(b['ch_start'])}: "
                f"a {kind} of {abs(gap):.0f} m with {'no' if gap > 0 else 'two'} cross sections defined.",
                [ev(a, f"{a['attrs'].get('tcs')} to {km(a['ch_end'])}"), ev(b, f"{b['attrs'].get('tcs')} from {km(b['ch_start'])}")],
                "TCS schedule must cover the full project length exactly once",
                "Correct the segment chainages so they are continuous.", chainage=a["ch_end"]))
    return out


# ---------------------------------------------------------------- arithmetic family

def check_range_lengths(items, **_):
    out, tol = [], CFG["length_tolerance_m"]
    for i in items:
        if i["kind"] not in CFG["range_length_kinds"] or i["ch_start"] is None or i["ch_end"] is None:
            continue
        stated = num(i["attrs"].get("length"))
        span = i["ch_end"] - i["ch_start"]
        if stated is None or span <= 0:
            continue
        # the length may be written in metres or in km (rounded): accept whichever unit fits
        if abs(stated - span) <= tol or (stated < 200 and abs(stated * 1000 - span) <= 10.0):
            continue
        in_km = stated < 200 and span > 1000
        stated_m = stated * 1000 if in_km else stated
        out.append(finding(
            "length_mismatch", "arithmetic",
            f"{i['doc']} {i['section']}: length {stated:g}{' km' if in_km else ' m'} but Ch. {km(i['ch_start'])} to {km(i['ch_end'])} is {span:.0f} m",
            f"The row gives a length of {stated:g}{' km' if in_km else ' m'}, while its chainages span {span:.0f} m "
            f"(difference {stated_m - span:+.0f} m).",
            [ev(i, f"length {stated:g}; {km(i['ch_start'])} to {km(i['ch_end'])}")],
            "Length must equal To chainage minus From chainage",
            "Correct either the chainages or the length.", chainage=i["ch_start"]))
    return out


def check_side_sums(items, **_):
    out, tol = [], CFG["length_tolerance_m"]
    for i in items:
        a = i["attrs"]
        lhs, rhs, total = num(a.get("length_lhs")), num(a.get("length_rhs")), num(a.get("total_length"))
        if None in (lhs, rhs, total) or abs(lhs + rhs - total) <= tol:
            continue
        out.append(finding(
            "side_sum_mismatch", "arithmetic",
            f"{i['doc']} {i['section']} Ch. {km(i['ch_start'])}: LHS {lhs:g} + RHS {rhs:g} ≠ total {total:g}",
            f"LHS + RHS = {lhs + rhs:g} m, but the total column says {total:g} m.",
            [ev(i, f"LHS {lhs:g}, RHS {rhs:g}, total {total:g}")],
            "Total length must equal LHS + RHS", "Correct the row.", chainage=i["ch_start"]))
    return out


def check_total_rows(items, totals, **_):
    out, tol = [], CFG["length_tolerance_m"]
    by_file = defaultdict(list)
    for i in items:
        by_file[i["source_file"]].append(i)
    for t in totals:
        rows = by_file.get(t["file"], [])
        if not rows or t["kind"] in CFG["skip_total_kinds"]:
            continue
        values = json.loads(t["values"])
        label = str(values.get("serial") or values.get("chainage_from") or "Total")

        def total_of(attr):
            return sum(num(r["attrs"].get(attr)) or 0 for r in rows)
        sums = {k: total_of(k) for k in ("length_lhs", "length_rhs", "total_length", "length")}
        both_sides = sums["length_lhs"] + sums["length_rhs"]
        for key, raw in values.items():
            stated = num(raw)
            if key not in ("length", "length_lhs", "length_rhs", "total_length") or stated is None:
                continue
            # A total is compared with its own column. Only where that column is empty in the rows
            # (the total cell sits under a merged header) do the other column sums count.
            if sums[key]:
                pool = {sums[key]}
                if key == "length_lhs" and "sub" not in label.lower():
                    # a grand-total cell merged across LHS + RHS (and the Total column)
                    pool |= {both_sides, sums["total_length"]}
            else:
                pool = {v for v in sums.values() if v} | {both_sides}
            if key == "length" and t["kind"] == "project_segment":
                pool = {round(total_of("length"), 3)}
                if any(abs(stated - p) <= 0.002 for p in pool):
                    continue
            elif any(abs(stated - p) <= tol for p in pool if p):
                continue
            best = min((p for p in pool if p), key=lambda p: abs(p - stated), default=0)
            first = rows[0]
            out.append(finding(
                "total_row_mismatch", "arithmetic",
                f"{t['doc']} {t['section']}: '{label}' says {stated:g}, the rows add up to {best:g}",
                f"The '{label}' row in this table ({len(rows)} rows, page {t['page']}) states {stated:g} "
                f"for '{key}', but adding up the rows gives {best:g} (difference {stated - best:+g}).",
                [ev({**first, "page": t["page"], "ch_start": None}, f"{label}: {stated:g}")],
                "Table totals must equal the sum of their rows",
                "Recompute the total; check for a missing or extra row.", confidence="high"))
    return out


# ---------------------------------------------------------------- compliance family

def check_clearances(items, **_):
    out = []
    standards = {i["attrs"].get("type_of_underpass"): i for i in items if i["kind"] == "underpass_clearance_standard"}
    for kind, label in CFG["clearance_standard"].items():
        std = standards.get(label)
        if not std:
            continue
        need_v, need_h = num(std["attrs"].get("vertical_clearance")), num(std["attrs"].get("horizontal_clearance"))
        for i in (x for x in items if x["kind"] == kind):
            v, span = num(i["attrs"].get("vertical_clearance")), num(i["attrs"].get("span"))
            problems = []
            if need_v and v is not None and v < need_v:
                problems.append(f"vertical clearance {v:g} m < {need_v:g} m")
            if need_h and span is not None and span < need_h:
                problems.append(f"clear span {span:g} m < {need_h:g} m")
            if not problems:
                continue
            out.append(finding(
                "clearance_below_standard", "compliance",
                f"{kind.upper()} at Ch. {km(i['ch_start'])}: {'; '.join(problems)}",
                f"Schedule B 2.6.2 requires at least {need_v:g} m vertical and {need_h:g} m horizontal clearance for a "
                f"{label}. This one has {'; '.join(problems)}.",
                [ev(i, describe(i)), ev(std, f"standard: {need_v:g} m vertical, {need_h:g} m horizontal")],
                "Schedule B 2.6.2 minimum clearances at underpasses",
                "Increase the clearance or record an approved relaxation.", chainage=i["ch_start"]))
    return out


# ---------------------------------------------------------------- IRC compliance (alignment)

IRC = yaml.safe_load((ROOT / "config/irc_rules.yaml").read_text(encoding="utf-8"))


def load_alignment() -> dict:
    """Curve report data + spreadsheet formula errors (read once per run)."""
    import excel
    return {"horizontal": excel.horizontal_elements(), "vertical": excel.vertical_points(),
            "errors": excel.error_cells(IRC["spreadsheet_errors"])}


def ev_xl(source: str, sheet: str, row: int, chainage: float | None, value: str) -> dict:
    """Evidence that points to a spreadsheet cell row instead of a PDF page."""
    return {"doc": source, "page": row, "section": sheet, "table_title": "", "item_id": f"{sheet}!{row}",
            "chainage": f"design Ch. {km(chainage)}" if chainage is not None else "", "value": value, "xlsx": True}


def merge_stretches(spans: list[tuple[float, float]], gap: float) -> list[list[float]]:
    out: list[list[float]] = []
    for s, e in sorted(spans):
        if out and s - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def uncovered(stretch: list[float], covers: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    """Parts of a stretch not inside any cover, ignoring pieces shorter than tol."""
    pieces = [tuple(stretch)]
    for cs, ce in covers:
        nxt = []
        for s, e in pieces:
            if ce <= s or cs >= e:
                nxt.append((s, e))
                continue
            if cs > s:
                nxt.append((s, cs))
            if ce < e:
                nxt.append((ce, e))
        pieces = nxt
    return [(s, e) for s, e in pieces if e - s > tol]


def check_design_speed(items, alignment, **_):
    out, rule = [], IRC["design_speed"]
    tol = CFG["speed_stretch_tolerance_m"]
    elements = [e for e in alignment["horizontal"] if e["speed"] and e["start"] is not None]
    for e in elements:
        if e["speed"] < rule["minimum_kmph"]:
            out.append(finding(
                "speed_below_minimum", "compliance",
                f"Design speed {e['speed']:g} km/h at Ch. {km(e['start'])}–{km(e['end'])} is below the minimum {rule['minimum_kmph']} km/h",
                f"The curve report gives a design speed of {e['speed']:g} km/h for this element; the minimum for plain/rolling terrain is {rule['minimum_kmph']} km/h.",
                [ev_xl("curveXL", "HCR", e["row"], e["start"], f"{e['type']}, {e['speed']:g} km/h")],
                f"{IRC['source']} Table 2.1", "Redesign the element for at least the minimum design speed.",
                chainage=e["start"]))
    low = [(e["start"], e["end"]) for e in elements if e["speed"] < rule["ruling_kmph"]]
    deviations = [(i["ch_start"], i["ch_end"]) for i in items if i["kind"] == "speed_deviation" and i["ch_start"]]
    dev_item = next((i for i in items if i["kind"] == "speed_deviation"), None)
    for stretch in merge_stretches(low, tol):
        for s, e in uncovered(stretch, deviations, tol):
            row = next(x["row"] for x in elements if x["end"] > s and x["speed"] < rule["ruling_kmph"])
            evidence = [ev_xl("curveXL", "HCR", row, s, f"{rule['minimum_kmph']} km/h from {km(s)} to {km(e)}")]
            if dev_item:
                evidence.append(ev({**dev_item, "ch_start": None}, "Schedule D list of design-speed deviations"))
            out.append(finding(
                "speed_deviation_not_listed", "compliance",
                f"Design speed below {rule['ruling_kmph']} km/h at Ch. {km(s)}–{km(e)} is not listed as a deviation in Schedule D",
                f"The curve report uses {rule['minimum_kmph']} km/h over {e - s:.0f} m (Ch. {km(s)} to {km(e)}), but no "
                f"stretch in the Schedule D deviation list (Annexure II) covers it. IRC:SP:84 allows the minimum design "
                f"speed only where it is indicated as a deviation in Schedule D.",
                evidence, rule["clause"],
                "Add this stretch to the Schedule D deviation list with justification, or redesign it for the ruling speed.",
                confidence="high", chainage=s))
    return out


def check_horizontal_radius(items, alignment, **_):
    out, rule = [], IRC["horizontal_radius"]
    allowed = [(i["ch_start"], i["ch_end"]) for i in items if i["kind"] == "geometric_deficiency" and i["ch_start"]]
    for e in alignment["horizontal"]:
        r = e["radius"]
        if e["type"] != "Curve" or r is None or r >= rule["desirable_min_m"]:
            continue
        below_abs = r < rule["absolute_min_m"]
        in_schedule_b = any(s <= e["start"] <= t or s <= e["end"] <= t for s, t in allowed)
        if not below_abs and in_schedule_b:
            continue  # below desirable but in a stretch Schedule B indicates: permitted
        out.append(finding(
            "radius_below_absolute" if below_abs else "radius_below_desirable", "compliance",
            f"Curve at Ch. {km(e['start'])}: radius {r:.0f} m is below the {'absolute' if below_abs else 'desirable'} minimum",
            f"Radius {r:.0f} m; IRC:SP:84 plain/rolling desirable minimum {rule['desirable_min_m']} m, absolute minimum "
            f"{rule['absolute_min_m']} m." + ("" if below_abs else " The curve is not in a stretch Schedule B indicates for relaxation."),
            [ev_xl("curveXL", "HCR", e["row"], e["start"], f"radius {r:.0f} m")], rule["clause"],
            "Increase the radius, or record the section in Schedule B where the relaxation is permitted.",
            chainage=e["start"]))
    return out


def check_gradients(alignment, **_):
    out, rule = [], IRC["gradient"]
    points = [p for p in alignment["vertical"] if isinstance(p["grade_out"], (int, float))]
    between = []
    for p, nxt in zip(points, points[1:] + [None]):
        g = round(abs(p["grade_out"]) * 100, 3)  # 0.033 * 100 must equal 3.3, not 3.3000000000000003
        end = nxt["station"] if nxt else None
        where = f"Ch. {km(p['station'])}" + (f"–{km(end)}" if end else "")
        if g > rule["limiting_pct"]:
            out.append(finding(
                "gradient_above_limiting", "compliance", f"Gradient {g:.3f}% at {where} exceeds the limiting gradient {rule['limiting_pct']}%",
                f"The vertical profile has a grade of {p['grade_out'] * 100:+.3f}% after PVI {km(p['station'])}"
                + (f" (length {end - p['station']:.0f} m)" if end else "") + f"; the limiting gradient for plain/rolling terrain is {rule['limiting_pct']}%.",
                [ev_xl("curveXL", "VCR DATA", p["row"], p["station"], f"grade out {p['grade_out'] * 100:+.3f}%")],
                rule["clause"], "Flatten the grade to the limiting gradient or record a justified deviation in Schedule D.",
                confidence="high" if g - rule["limiting_pct"] > 0.05 else "medium", chainage=p["station"]))
        elif g > rule["ruling_pct"]:
            between.append((p, end, g))
    if between:
        total = sum((end - p["station"]) for p, end, _ in between if end)
        worst = sorted(between, key=lambda x: -x[2])[:3]
        out.append(finding(
            "gradients_above_ruling", "compliance",
            f"{len(between)} grades between the ruling {rule['ruling_pct']}% and limiting {rule['limiting_pct']}% gradient ({total / 1000:.1f} km)",
            f"IRC:SP:84 allows the limiting gradient only in difficult situations and for short lengths. {len(between)} grade "
            f"segments (about {total / 1000:.1f} km in total) are steeper than the ruling gradient. Steepest: "
            + "; ".join(f"{g:.2f}% at Ch. {km(p['station'])}" for p, _, g in worst) + ".",
            [ev_xl("curveXL", "VCR DATA", p["row"], p["station"], f"grade out {p['grade_out'] * 100:+.3f}%") for p, _, _ in worst],
            rule["clause"], "Confirm each is a difficult situation of short length; otherwise flatten to the ruling gradient.",
            confidence="medium"))
    return out


def check_vertical_k(alignment, **_):
    out = []
    for p in alignment["vertical"]:
        if p["k"] is not None and p["min_k_ssd"] is not None and p["k"] < p["min_k_ssd"]:
            out.append(finding(
                "k_below_stated_minimum", "compliance",
                f"{p['curve_type']} curve at Ch. {km(p['station'])}: K {p['k']:g} below the stated minimum {p['min_k_ssd']:g}",
                f"The curve report states a minimum K of {p['min_k_ssd']:g} for stopping sight distance at {p['speed']:g} km/h, "
                f"but this curve has K = {p['k']:g}.",
                [ev_xl("curveXL", "VCR DATA", p["row"], p["station"], f"K {p['k']:g}, minimum {p['min_k_ssd']:g}")],
                IRC["vertical_curves"]["clause"], "Lengthen the vertical curve to meet the minimum K.", chainage=p["station"]))
    return out


def check_spreadsheet_errors(alignment, **_):
    out = []
    import excel
    for doc, sheets in alignment["errors"].items():
        total = sum(len(cells) for codes in sheets.values() for cells in codes.values())
        by_code = defaultdict(int)
        for codes in sheets.values():
            for code, cells in codes.items():
                by_code[code] += len(cells)
        ranked = sorted(sheets.items(), key=lambda kv: -sum(len(c) for c in kv[1].values()))
        check = "spreadsheet_errors_cost" if doc == "costXL" else "spreadsheet_errors_other"
        out.append(finding(
            check, "completeness",
            f"{excel.XLSX_NAMES[doc]}: {total} cells show formula errors in {len(sheets)} sheets",
            f"Cells display {', '.join(f'{k} ×{v}' for k, v in sorted(by_code.items(), key=lambda kv: -kv[1]))}. "
            "#REF! means a formula points to a deleted cell or sheet, so any quantity or amount that depends on it is "
            "unreliable. Most affected sheets: "
            + "; ".join(f"{s} ({sum(len(c) for c in codes.values())})" for s, codes in ranked[:6]) + ".",
            [{"doc": doc, "page": 0, "section": s, "table_title": "", "item_id": s, "chainage": "",
              "value": f"{', '.join(sorted(codes))} e.g. {next(iter(codes.values()))[0]}", "xlsx": True}
             for s, codes in ranked[:3]],
            "Quantities and estimates must be computed from intact formulas",
            "Repair the broken references and confirm the totals that depend on them.",
            confidence="high"))
    return out


def check_curve_data_stated(alignment, **_):
    curves = [e for e in alignment["horizontal"] if e["type"] == "Curve"]
    missing = [c for c in curves if c["superelevation"] in (None, "") and c["transition"] in (None, "")]
    if not curves or len(missing) < len(curves) / 2:
        return []
    return [finding(
        "curve_data_not_stated", "completeness",
        f"Curve report gives no superelevation or transition length for {len(missing)} of {len(curves)} curves",
        "The Horizontal Alignment Report leaves the superelevation, extra widening and transition-length columns empty, "
        "so IRC:SP:84 cl. 2.9.2 (spiral transitions) and cl. 2.9.3 (superelevation limits) cannot be verified from it.",
        [ev_xl("curveXL", "HCR", c["row"], c["start"], f"radius {c['radius']:.0f} m, superelevation blank") for c in missing[:2]],
        f"{IRC['source']} cl. 2.9.2 and 2.9.3", "Provide superelevation and transition details for every curve.",
        confidence="high")]


CHECKS = [check_summary_counts, check_serial_numbering, check_openings, check_junction_types, check_unlinked,
          check_empty_appendix, check_tcs_coverage, check_range_lengths, check_side_sums, check_total_rows,
          check_clearances, check_design_speed, check_horizontal_radius, check_gradients, check_vertical_k,
          check_spreadsheet_errors, check_curve_data_stated]


def run_checks(items, nodes, mentions, totals, index, verbose: bool = False, alignment: dict | None = None) -> list[dict]:
    """Run every check and return the findings, sorted and numbered."""
    alignment = alignment if alignment is not None else load_alignment()
    context = dict(items=items, nodes=nodes, mentions=mentions, totals=totals, index=index, alignment=alignment)
    findings = []
    for check in CHECKS:
        found = check(**context)
        if verbose:
            print(f"  {check.__name__:28} {len(found)}")
        findings += found
    findings.sort(key=lambda f: (SEV_ORDER[f["severity"]], f["chainage"] if f["chainage"] is not None else 1e9))
    for n, f in enumerate(findings, start=1):
        f["finding_id"] = f"F{n:03d}"
    return findings


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    items, nodes, mentions, totals, index = load()
    findings = run_checks(items, nodes, mentions, totals, index, verbose=True)

    (OUT / "findings.json").write_text(json.dumps(findings, indent=2, ensure_ascii=False), encoding="utf-8")
    fields = ["finding_id", "severity", "confidence", "family", "check", "title", "detail", "evidence",
              "rule", "suggested_action", "status"]
    with open(OUT / "findings.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in findings:
            evidence = "; ".join(f"{e['doc']} p{e['page']} §{e['section']} {e['chainage']} {e['value']}".strip()
                                 for e in row["evidence"])
            w.writerow({**row, "evidence": evidence})

    counts = defaultdict(int)
    for f in findings:
        counts[f["severity"]] += 1
    print(f"\nfindings: {len(findings)}  " + "  ".join(f"{k}={counts[k]}" for k in SEV_ORDER if counts[k]))


if __name__ == "__main__":
    main()
