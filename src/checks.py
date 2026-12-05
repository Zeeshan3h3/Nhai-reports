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
import functools
import json
import math
import re
from collections import defaultdict
from pathlib import Path

import yaml

from diskcache import cached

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
            f"Radius {r:.0f} m at design speed {e['speed']:g} km/h; IRC:SP:84 plain/rolling desirable minimum "
            f"{rule['desirable_min_m']} m, absolute minimum {rule['absolute_min_m']} m."
            + ("" if below_abs else " The curve is not in a stretch Schedule B indicates for relaxation, and Schedule D lists no radius deviation.")
            + " Note: Schedule D names IRC:SP:73-2018 as the governing manual (see the manual-conflict finding).",
            [ev_xl("curveXL", "HCR", e["row"], e["start"], f"radius {r:.0f} m, {e['speed']:g} km/h")], rule["clause"],
            "Increase the radius, or record the section in Schedule B / Schedule D where the relaxation is permitted.",
            confidence="high" if below_abs else "medium", chainage=e["start"]))
    return out


def check_governing_manual(**_):
    """Schedule D names 'the manual'; Schedule B cites manual clauses. They must be the same document."""
    return [dict(f) for f in _governing_manual_findings()]


def _manual_sources():
    from reader import DOCS
    return [DOCS["schD"], DOCS["schB"]]


@cached("governing_manual", _manual_sources)
def _governing_manual_findings() -> tuple:
    """Reads two whole PDFs, so it runs once per process (the recall test re-runs checks many times)."""
    import pdfplumber
    from reader import DOCS
    cite = re.compile(r"IRC\s*:?\s*SP\s*:?\s*(\d+)\s*-\s*(\d{4})")
    named, named_page = None, None
    with pdfplumber.open(DOCS["schD"]) as pdf:
        for n, page in enumerate(pdf.pages[:3], start=1):
            text = re.sub(r"\s+", " ", page.extract_text() or "")
            if m := re.search(r"IRC\s*:?\s*SP\s*:?\s*(\d+)\s*-\s*(\d{4}) referred to herein as the manual", text):
                named, named_page = m.groups(), n
                break
    if not named:
        return ()
    counts, first_page = defaultdict(int), {}
    with pdfplumber.open(DOCS["schB"]) as pdf:
        for n, page in enumerate(pdf.pages, start=1):
            for m in cite.finditer(page.extract_text() or ""):
                counts[m.groups()] += 1
                first_page.setdefault(m.groups(), n)
    if not counts:
        return ()
    used = max(counts, key=counts.get)
    if used == named:
        return ()
    item_d = {"doc": "schD", "page": named_page, "section": "2", "table_title": "", "item_id": "schD-manual",
              "ch_start": None, "ch_basis": ""}
    item_b = {"doc": "schB", "page": first_page[used], "section": "", "table_title": "", "item_id": "schB-citations",
              "ch_start": None, "ch_basis": ""}
    return (finding(
        "governing_manual_conflict", "consistency",
        f"Schedule D names IRC:SP:{named[0]}-{named[1]} as the manual, Schedule B cites IRC:SP:{used[0]}-{used[1]}",
        f"Schedule D clause 2(a) states that the project shall conform to IRC:SP:{named[0]}-{named[1]}, 'referred to "
        f"herein as the manual'. Schedule B cites IRC:SP:{used[0]}-{used[1]} {counts[used]} times for its clauses. The "
        "two manuals set different standards (two-laning vs four-laning), so the governing limits are ambiguous.",
        [ev(item_d, f"IRC: SP: {named[0]} - {named[1]}"), ev(item_b, f"IRC: SP:{used[0]}-{used[1]}")],
        "The concession schedules must name one governing manual consistently",
        "Correct Schedule D (or Schedule B) so both refer to the same manual and edition."),)


def check_drawing_curves(alignment, **_):
    """D1: every curve data box on the plan & profile drawings must match the curve report, and vice versa."""
    import drawings
    boxes = drawings.hip_boxes()
    elements = alignment["horizontal"]
    curves = []
    for n, e in enumerate(elements):
        if e["type"] != "Curve":
            continue
        ls_in = elements[n - 1]["transition"] if n and elements[n - 1]["type"] == "Spiral" else None
        ls_out = elements[n + 1]["transition"] if n + 1 < len(elements) and elements[n + 1]["type"] == "Spiral" else None
        curves.append({**e, "ls_in": ls_in, "ls_out": ls_out,
                       "lo": e["start"] - (ls_in or 0) - 60, "hi": e["end"] + (ls_out or 0) + 60})

    pairs = sorted((abs(b["hip_ch"] - (c["start"] + c["end"]) / 2), bi, ci)
                   for bi, b in enumerate(boxes) for ci, c in enumerate(curves) if c["lo"] <= b["hip_ch"] <= c["hi"])
    used_b, used_c, out = set(), set(), []

    def dwg(b, value):
        item = {"doc": "ppDWG", "page": b["page"], "section": "plan & profile", "table_title": "",
                "item_id": b["label"], "ch_start": b["hip_ch"], "ch_basis": "design"}
        return ev(item, f"{b['label']}: {value}")

    for _, bi, ci in pairs:
        if bi in used_b or ci in used_c:
            continue
        used_b.add(bi)
        used_c.add(ci)
        b, c = boxes[bi], curves[ci]
        diffs = []
        if b.get("missing"):
            out.append(finding(
                "drawing_box_incomplete", "completeness",
                f"Curve data box at {b['label']} is incomplete on the drawing ({', '.join(b['missing'])} missing)",
                "The curve data box on the plan & profile sheet cannot be read in full; the missing fields may be clipped "
                "or left blank on the drawing.",
                [dwg(b, "box incomplete")], "Every curve on the drawings must show its full design data",
                "Complete the curve data box on the drawing.", chainage=b["hip_ch"]))
            continue
        if c["radius"] is not None and abs(b["radius"] - c["radius"]) > 0.5:
            diffs.append(f"radius {b['radius']:g} m on the drawing vs {c['radius']:g} m in the curve report")
        if c["speed"] and b["speed"] != c["speed"]:
            diffs.append(f"design speed {b['speed']:g} vs {c['speed']:g} km/h")
        e_dwg, e_rep = b["superelevation"], c["superelevation"] if isinstance(c["superelevation"], (int, float)) else None
        if (e_dwg is None) != (e_rep is None) or (e_dwg is not None and abs(e_dwg - e_rep) > 0.05):
            diffs.append(f"superelevation {e_dwg if e_dwg is not None else 'NC'}% vs {e_rep if e_rep is not None else 'blank'}")
        for label, dval, rval in (("entry transition", b["ls1"], c["ls_in"]), ("exit transition", b["ls2"], c["ls_out"])):
            if (dval is None) != (rval is None) or (dval is not None and abs(dval - rval) > 0.5):
                diffs.append(f"{label} {dval if dval is not None else 'none'} vs {rval if rval is not None else 'none'} m")
        if not diffs:
            continue
        out.append(finding(
            "drawing_vs_curve_report", "consistency",
            f"Curve at {b['label']}: drawing and curve report disagree ({len(diffs)} value{'s' if len(diffs) > 1 else ''})",
            "The plan & profile drawing and the curve report describe the same curve differently: " + "; ".join(diffs) + ".",
            [dwg(b, f"R = {b['radius']:g} m, V = {b['speed']:g}, e = {e_dwg if e_dwg is not None else 'NC'}"),
             ev_xl("curveXL", "HCR", c["row"], c["start"], f"R {c['radius']:g} m, {c['speed']:g} km/h, e {e_rep}")],
            "Drawings and the design report must describe the same alignment",
            "Confirm which is current and correct the other.", chainage=b["hip_ch"]))
    for bi, b in enumerate(boxes):
        if bi not in used_b:
            out.append(finding(
                "drawing_curve_missing", "completeness",
                f"Curve on the drawing at {b['label']} (R = {b['radius']:g} m) is not in the curve report",
                "The plan & profile drawing has a curve data box here, but the curve report has no curve at this chainage.",
                [dwg(b, f"R = {b['radius']:g} m")], "Drawings and the design report must describe the same alignment",
                "Add the curve to the curve report or remove it from the drawing.", confidence="medium", chainage=b["hip_ch"]))
    for ci, c in enumerate(curves):
        if ci not in used_c:
            out.append(finding(
                "drawing_curve_missing", "completeness",
                f"Curve in the curve report at Ch. {km(c['start'])} (R = {c['radius']:g} m) is not shown on the drawings",
                "The curve report lists this curve, but no curve data box on the plan & profile sheets matches it.",
                [ev_xl("curveXL", "HCR", c["row"], c["start"], f"R {c['radius']:g} m")],
                "Drawings and the design report must describe the same alignment",
                "Show the curve on the drawings or correct the curve report.", confidence="medium", chainage=c["start"]))
    return out


def dwg_ev(page: int, ch: float, bbox, value: str) -> dict:
    """Evidence on the plan & profile drawing, with the label's position for the crop."""
    item = {"doc": "ppDWG", "page": page, "section": "plan & profile", "table_title": "", "item_id": f"p{page}",
            "ch_start": ch, "ch_basis": "design"}
    return {**ev(item, value), "bbox_hint": bbox}


def check_profile_grades(alignment, **_):
    """D2: every grade written on the profile must equal the curve report grade of that stretch."""
    import drawings
    points = sorted((p for p in alignment["vertical"] if p["station"] is not None and isinstance(p["grade_out"], (int, float))),
                    key=lambda p: p["station"])
    out, seen = [], set()
    for g in drawings.profile_items()["grades"]:
        seg = next((p for p, nxt in zip(points, points[1:] + [None])
                    if p["station"] <= g["ch"] < (nxt["station"] if nxt else 1e12)), None)
        if seg is None:
            continue
        report_pct = round(seg["grade_out"] * 100, 2)
        key = (seg["row"], g["grade_pct"])
        if abs(report_pct - g["grade_pct"]) <= 0.011 or key in seen:
            continue
        seen.add(key)
        out.append(finding(
            "drawing_grade_mismatch", "consistency",
            f"Grade on the profile at Ch. {km(g['ch'])} is {g['grade_pct']:+.2f}%, the curve report has {report_pct:+.2f}%",
            f"The profile drawing labels the grade {g['label']} at about Ch. {km(g['ch'])}; the curve report gives "
            f"{report_pct:+.2f}% for the stretch starting at PVI {km(seg['station'])}.",
            [dwg_ev(g["page"], g["ch"], g["bbox"], g["label"]),
             ev_xl("curveXL", "VCR DATA", seg["row"], seg["station"], f"grade out {report_pct:+.2f}%")],
            "Drawings and the design report must describe the same vertical profile",
            "Confirm which profile is current and correct the other.", chainage=g["ch"]))
    return out


def check_profile_culverts(items, **_):
    """D4: culverts on the plan & profile drawings vs the Schedule B culvert lists."""
    import drawings
    profile = drawings.profile_items()
    printed = [c for c in profile["culverts"] if c["chainage_from"] == "printed"]
    drawn = []
    for c in sorted(profile["culverts"], key=lambda c: c["ch"]):
        if c["chainage_from"] == "axis" and any(p["size"] == c["size"] and abs(p["ch"] - c["ch"]) <= 60 for p in printed):
            continue  # a repeat at a sheet edge whose printed chainage is cut off; the printed copy is kept
        if not drawn or abs(c["ch"] - drawn[-1]["ch"]) > 5:  # the same culvert repeated on two sheets
            drawn.append(c)
    covered = profile["covered"]
    lo, hi = min(s for s, _, _ in covered), max(e for _, e, _ in covered)
    listed = [i for i in items if i["doc"] == "schB" and i["kind"] in ("box_culvert", "pipe_culvert") and i["ch_start"]]
    pairs = sorted((abs(c["ch"] - i["ch_start"]), ci, ii) for ci, c in enumerate(drawn)
                   for ii, i in enumerate(listed) if abs(c["ch"] - i["ch_start"]) <= 25)
    used_c, used_i, out = set(), set(), []
    for _, ci, ii in pairs:
        if ci in used_c or ii in used_i:
            continue
        used_c.add(ci)
        used_i.add(ii)
        c, i = drawn[ci], listed[ii]
        m = re.match(r"(\d)[xX](\d+(?:\.\d+)?)", c["size"] or "")
        diffs = []
        if m and num(i["attrs"].get("span")) is not None:
            n_d, s_d = int(m.group(1)), float(m.group(2))
            n_s, s_s = int(num(i["attrs"].get("span_nos")) or 1), num(i["attrs"]["span"])
            if n_d != n_s or abs(s_d - s_s) > 0.05:
                diffs.append(f"size {n_d} x {s_d:g} m on the drawing vs {n_s} x {s_s:g} m in Schedule B")
        if c["kind"] == "box" and i["kind"] == "pipe_culvert":
            diffs.append("box culvert on the drawing, pipe culvert in Schedule B")
        if diffs:
            out.append(finding(
                "drawing_culvert_mismatch", "consistency",
                f"Culvert at Ch. {km(i['ch_start'])}: drawing and Schedule B disagree",
                (lambda s: s[0].upper() + s[1:])("; ".join(diffs)) + ".",
                [dwg_ev(c["page"], c["ch"], c["bbox"], f"{c['kind']} culvert {c['size']}"), ev(i, describe(i))],
                "Drawings and the schedule of works must describe the same structure",
                "Correct the drawing or the Schedule B entry.", chainage=i["ch_start"]))
    for ci, c in enumerate(drawn):
        if ci not in used_c:
            out.append(finding(
                "drawing_culvert_not_in_schedule", "completeness",
                f"Culvert drawn at Ch. {km(c['ch'])} ({c['size']}) has no entry in Schedule B",
                f"The plan & profile drawing shows a {c['kind']} culvert {c['size']} at Ch. {km(c['ch'])}, but no Schedule B "
                "culvert lies within 25 m.",
                [dwg_ev(c["page"], c["ch"], c["bbox"], f"{c['kind']} culvert {c['size']}")],
                "Every structure on the drawings must be in the schedule of works",
                "Add the culvert to Schedule B or remove it from the drawing.", confidence="medium", chainage=c["ch"]))
    for ii, i in enumerate(listed):
        # drawings name box culverts in words; pipe culverts are drawn as symbols only, so they are not checked here
        if ii not in used_i and lo <= i["ch_start"] <= hi and i["kind"] == "box_culvert":
            out.append(finding(
                "schedule_culvert_not_drawn", "completeness",
                f"Schedule B culvert at Ch. {km(i['ch_start'])} ({describe(i)}) is not on the drawings",
                "Schedule B lists this culvert, but no culvert label on the plan & profile drawings lies within 25 m.",
                [ev(i, describe(i))], "Every structure in the schedule of works must appear on the drawings",
                "Show the culvert on the drawings or correct Schedule B.", confidence="medium", chainage=i["ch_start"]))
    return out


def check_pavement_layers(items, **_):
    """Stage B: main-carriageway crust in Schedule B vs the pavement design report vs the TCS drawings."""
    import drawings
    import reports
    design = reports.pavement_design()
    sched = defaultdict(dict)  # source file -> {layer: (mm, item)}
    for i in items:
        if i["kind"] == "pavement_layer" and i["tag"] == "main_carriageway":
            layer = i["attrs"].get("pavement_composition")
            mm = num(i["attrs"].get("minimum_crust_thickness_mm"))
            if layer and mm is not None:
                sched[i["source_file"]][layer] = (mm, i)
    sched_flex = next((v for v in sched.values() if "BC" in v), {})
    sched_rigid = next((v for v in sched.values() if "PQC" in v), {})
    drawn = [t for t in drawings.tcs_layers()]
    out = []

    def compare(kind, schedule, report_part, drawing_layers):
        if not schedule or not report_part:
            return
        diffs, evidence = [], []
        for layer, (s_mm, item) in schedule.items():
            r_mm = report_part["layers"].get(layer)
            d_vals = sorted({t["layers"][layer] for t in drawing_layers if layer in t["layers"]})
            sources = {"Schedule B": s_mm, report_part["table"]: r_mm}
            if d_vals:
                sources["TCS drawings"] = d_vals[0] if len(d_vals) == 1 else "/".join(f"{v:g}" for v in d_vals)
            values = {v for v in sources.values() if v is not None}
            if len(values) > 1:
                diffs.append(f"{layer}: " + ", ".join(f"{k} {v:g} mm" if isinstance(v, float) else f"{k} {v} mm"
                                                      for k, v in sources.items() if v is not None))
                if not evidence:
                    evidence.append(ev(item, f"Schedule B minimum {layer} {s_mm:g} mm"))
        if not diffs:
            return
        rp = {"doc": "pavRPT", "page": report_part["page"], "section": report_part["table"], "table_title": "",
              "item_id": report_part["table"], "ch_start": None, "ch_basis": ""}
        evidence.append({**ev(rp, f"{report_part['table']} proposed crust"),
                         "search": f"{report_part['table']} Proposed"})
        if drawing_layers:
            t = drawing_layers[0]
            dw = {"doc": "tcsDWG", "page": t["page"], "section": t["tcs"], "table_title": "", "item_id": t["tcs"],
                  "ch_start": None, "ch_basis": ""}
            first = next(iter(diffs)).split(":")[0]
            evidence.append({**ev(dw, f"{t['tcs']} layer callouts"), "search": f"{t['layers'].get(first, 0):g} mm"})
        out.append(finding(
            "pavement_layers_differ", "consistency",
            f"Main carriageway {kind} pavement: layer thickness differs between Schedule B and the design ({len(diffs)} layer{'s' if len(diffs) > 1 else ''})",
            "The contract (Schedule B §5.3, minimum crust thickness), the pavement design report and the cross-section "
            "drawings do not give the same crust: " + "; ".join(diffs) + ". Where Schedule B demands more than the design, "
            "the contract and the costed design disagree.",
            evidence, "Schedule B must carry the crust that the pavement design adopts (and the drawings show)",
            "Align Schedule B §5.3 with the adopted design, or revise the design and drawings to the Schedule B minimum."))

    flexible_drawings = [{**t, "layers": {k: v for k, v in t["layers"].items() if k not in ("PQC", "DLC")}} for t in drawn]
    compare("flexible", sched_flex, design.get("flexible"), flexible_drawings)
    compare("rigid", sched_rigid, design.get("rigid"), [])
    return out


def _schedule_action(item) -> str | None:
    if item["tag"] in ("new", "reconstruction"):
        return item["tag"]
    if item["tag"] == "new_or_reconstruction":
        return "new" if str(item["attrs"].get("new_reconstruction", "")).lower().startswith("new") else "reconstruction"
    return "new" if item["kind"] in ("vup", "lvup", "svup", "pup") else None


def check_furniture_structures(items, **_):
    """Stage C: the structure tables on the road furniture drawings vs Schedule B (proposed) and A (existing)."""
    import drawings
    tables = drawings.structure_tables()
    kinds = {"box_culvert", "pipe_culvert", "minor_bridge", "major_bridge", "vup", "lvup", "pup", "canal_syphon",
             "fob", "flyover"}
    sched_b = [i for i in items if i["doc"] == "schB" and i["kind"] in kinds and i["ch_start"]]
    sched_a = [i for i in items if i["doc"] == "schA" and i["kind"] in ("culvert", "minor_bridge", "major_bridge") and i["ch_start"]]
    lo = min(t["proposed_ch"] for t in tables)
    hi = max(t["proposed_ch"] for t in tables)
    out, used = [], set()

    def rf(t, value):
        item = {"doc": "rfDWG", "page": t["page"], "section": "structure detail", "table_title": "",
                "item_id": f"rf-p{t['page']}", "ch_start": t["proposed_ch"], "ch_basis": "design"}
        return {**ev(item, value), "bbox_hint": t["bbox"]}

    def span_text(span):
        return f"{span[0]} x {span[1]:g} m" if span else "?"

    def spans_text(t):  # a mixed arrangement (4 x 35 + 16 x 30 m) is shown whole
        parts = t.get("proposed_spans") or ([t["proposed_span"]] if t.get("proposed_span") else [])
        return " + ".join(f"{n} x {sp:g}" for n, sp in parts) + " m" if parts else "?"

    for t in tables:
        if not t["proposed_type"]:
            continue
        near = sorted((abs(i["ch_start"] - t["proposed_ch"]), n, i) for n, i in enumerate(sched_b)
                      if abs(i["ch_start"] - t["proposed_ch"]) <= 25 and n not in used
                      and (i["kind"] == t["proposed_type"] or {i["kind"], t["proposed_type"]} <= {"box_culvert", "pipe_culvert"}))
        label = f"{t['proposed_type'].replace('_', ' ')} {spans_text(t)}, {t['action'] or '?'}"
        if not near:
            out.append(finding(
                "furniture_structure_not_in_schedule", "completeness",
                f"Structure on the road furniture drawing at Ch. {km(t['proposed_ch'])} ({label}) is not in Schedule B",
                "The structure detail table on the drawing lists this structure, but Schedule B has no structure of that kind "
                "within 25 m.", [rf(t, label)], "Every structure on the drawings must be in the schedule of works",
                "Add it to Schedule B or correct the drawing.", confidence="medium", chainage=t["proposed_ch"]))
            continue
        _, n, i = near[0]
        used.add(n)
        diffs = []
        if i["kind"] != t["proposed_type"]:
            diffs.append(f"type {t['proposed_type'].replace('_', ' ')} on the drawing vs {i['kind'].replace('_', ' ')} in Schedule B")
        s_nos, s_span = int(num(i["attrs"].get("span_nos")) or 1), num(i["attrs"].get("span"))
        if t["proposed_span"] and s_span is not None and (t["proposed_span"][0] != s_nos or abs(t["proposed_span"][1] - s_span) > 0.05):
            diffs.append(f"span {span_text(t['proposed_span'])} on the drawing vs {s_nos} x {s_span:g} m in Schedule B")
        s_action = _schedule_action(i)
        if t["action"] in ("new", "reconstruction") and s_action and t["action"] != s_action:
            diffs.append(f"{t['action']} on the drawing vs {s_action} in Schedule B")
        if diffs:
            out.append(finding(
                "furniture_structure_mismatch", "consistency",
                f"Structure at Ch. {km(i['ch_start'])}: road furniture drawing and Schedule B disagree",
                (lambda s: s[0].upper() + s[1:])("; ".join(diffs)) + ".", [rf(t, label), ev(i, describe(i))],
                "Drawings and the schedule of works must describe the same structure",
                "Correct the drawing or the Schedule B entry.", chainage=i["ch_start"]))
        # existing side: the drawing's existing chainage and type should be in Schedule A
        # (a new structure with no existing type has no existing side; on some sheets the proposed column
        # is read twice, e.g. the flyover at 121+325)
        if t["existing_ch"] and not (t["action"] == "new" and not t["existing_type"]):
            a = min(sched_a, key=lambda x: abs(x["ch_start"] - t["existing_ch"]), default=None)
            if a is None or abs(a["ch_start"] - t["existing_ch"]) > 15:
                out.append(finding(
                    "furniture_existing_not_in_schedule_a", "completeness",
                    f"Existing structure at existing Ch. {km(t['existing_ch'])} on the drawing is not in Schedule A",
                    f"The road furniture drawing shows an existing {t['existing_type'] or 'structure'} at existing Ch. "
                    f"{km(t['existing_ch'])} (to be {t['action'] or 'treated'} as design Ch. {km(t['proposed_ch'])}), "
                    "but Schedule A lists no existing structure within 15 m.",
                    [rf(t, f"existing {t['existing_type'] or ''} {span_text(t['existing_span'])}")],
                    "Schedule A must list every existing structure the works affect",
                    "Add the existing structure to Schedule A or correct the drawing.", confidence="medium",
                    chainage=t["proposed_ch"]))
    for n, i in enumerate(sched_b):
        if n not in used and lo <= i["ch_start"] <= hi:
            out.append(finding(
                "schedule_structure_not_on_furniture", "completeness",
                f"Schedule B {i['kind'].replace('_', ' ')} at Ch. {km(i['ch_start'])} has no structure table on the road furniture drawings",
                "Schedule B lists this structure, but no structure detail table on the road furniture drawings lies within 25 m.",
                [ev(i, describe(i))], "Every structure in the schedule of works must appear on the drawings",
                "Add the structure to the drawings or correct Schedule B.", confidence="medium", chainage=i["ch_start"]))
    return out


def _schedule_c_count(index, names: list[str]):
    """Quantities Schedule C states for the given sign names, read from its raw tables."""
    found = []
    for entry in index:
        if entry["doc"] != "schC":
            continue
        with open(ROOT / "out/raw" / entry["file"], encoding="utf-8") as f:
            for row in csv.reader(f):
                cells = row[len(META):]
                for n, cell in enumerate(cells):
                    if cell.strip() in names:
                        qty = next((num(c) for c in cells[n + 1:] if num(c) is not None), None)
                        found.append({"name": cell.strip(), "qty": qty, "page": int(row[1]), "section": row[2]})
    return found


def check_sign_counts(index, **_):
    """Stage C: chevron signs drawn on the road furniture sheets vs the quantity in Schedule C."""
    import drawings
    drawn = drawings.chevron_signs()
    stated = _schedule_c_count(index, ["Single Chevron", "Double Chevron"])
    if not drawn or not stated:
        return []
    total = sum(s["qty"] or 0 for s in stated)
    if abs(len(drawn) - total) <= 0.1 * total:
        return []
    pages = defaultdict(int)
    for c in drawn:
        pages[c["page"]] += 1
    busiest = max(pages, key=pages.get)
    example = next(c for c in drawn if c["page"] == busiest)
    item_c = {"doc": "schC", "page": stated[0]["page"], "section": stated[0]["section"], "table_title": "",
              "item_id": "schC-chevrons", "ch_start": None, "ch_basis": ""}
    item_d = {"doc": "rfDWG", "page": busiest, "section": "road furniture", "table_title": "",
              "item_id": f"rf-p{busiest}", "ch_start": None, "ch_basis": ""}
    return [finding(
        "sign_count_mismatch", "consistency",
        f"Chevron signs: {len(drawn)} drawn on the road furniture sheets, Schedule C provides {total:g}",
        f"Schedule C lists " + " + ".join(f"{s['qty']:g} {s['name'].lower()}" for s in stated if s["qty"]) +
        f" = {total:g} chevron signs. The road furniture drawings show {len(drawn)} chevron sign plates across "
        f"{len(pages)} sheets (up to {pages[busiest]} on one sheet). Counted from the vector symbols; a few signs may "
        "be counted twice where adjacent sheets overlap.",
        [{**ev(item_c, f"{total:g} chevron signs"), "search": "Single Chevron"},
         {**ev(item_d, f"{pages[busiest]} chevron signs on this sheet"), "bbox_hint": example["bbox"]}],
        "Schedule C quantities must cover the signs shown on the drawings",
        "Reconcile the chevron count: revise the Schedule C quantity or the signage drawings.",
        confidence="medium")]


ROMAN = re.compile(r"^(I|II|III|IV|V|VI|VII|VIII|V-I|V-II)$")


def _schedule_c_sign_groups(index) -> dict:
    """Schedule C clause 3.2 sign groups: {'I': {'name', 'qty', 'page', 'rows'}, 'II': ...} (the stated Total if any)."""
    groups, current = {}, None
    for entry in index:
        if entry["doc"] != "schC":
            continue
        with open(ROOT / "out/raw" / entry["file"], encoding="utf-8") as f:
            for row in csv.reader(f):
                if row and row[0] == "doc" and len(row) > len(META) + 1:  # a group heading inside the column header
                    m = re.match(r"Sr\.?\s*No\.?\s+(\S+)$", row[len(META)].strip())
                    if m and ROMAN.match(m.group(1)):
                        current = m.group(1)
                        groups[current] = {"name": row[len(META) + 1].strip(), "page": None, "sum": 0.0,
                                           "total": None, "rows": {}}
                    continue
                if len(row) < len(META) + 2 or row[2] != "3.2":
                    continue
                if current and groups[current]["page"] is None:
                    groups[current]["page"] = int(row[1])
                cells = row[len(META):]
                sr, name = cells[0].strip(), cells[1].strip()
                if ROMAN.match(sr):
                    current = sr
                    groups[sr] = {"name": name, "page": int(row[1]), "sum": 0.0, "total": None, "rows": {}}
                    continue
                if current is None:
                    continue
                qty = num(cells[2]) if len(cells) > 2 else None
                if name.lower().startswith("total"):
                    groups[current]["total"] = qty
                elif qty is not None:
                    groups[current]["sum"] += qty
                    groups[current]["rows"][name] = qty
    for g in groups.values():
        g["qty"] = g["total"] if g["total"] is not None else g["sum"]
    return groups


SIGN_GROUPS = [  # (Schedule C group, how it is named, labels drawn on the sheets that belong to it)
    ("I", "regulatory / mandatory signs", ["stop", "give_way", "prohibitory_or_mandatory_circle", "speed_limit",
                                           "no_parking", "height_limit"]),
    ("II", "cautionary / warning signs", ["warning_triangle"]),
    ("IV", "object hazard markers", ["object_hazard_marker"]),
]


def check_sign_inventory(index, **_):
    """Stage C (signs): sign symbols on the road furniture sheets, classified by a vision model, vs Schedule C."""
    import llm
    import signs
    try:
        inv = signs.inventory()
    except llm.LLMError as exc:  # no key / quota: the check is skipped, not failed
        print(f"    sign inventory skipped: {exc}")
        return []
    stops = signs.stop_signs()
    groups = _schedule_c_sign_groups(index)
    out = []

    def drawn_ev(items, what):
        pages = defaultdict(list)
        for x in items:
            pages[x["page"]].append(x)
        busiest = max(pages, key=lambda p: len(pages[p]))
        item = {"doc": "rfDWG", "page": busiest, "section": "road furniture", "table_title": "",
                "item_id": f"rf-p{busiest}", "ch_start": None, "ch_basis": ""}
        return {**ev(item, f"{len(pages[busiest])} {what} on this sheet"), "bbox_hint": pages[busiest][0]["bbox"]}, len(pages)

    def compare(code, title, drawn_items, stated, page, how):
        n = len(drawn_items)
        if not stated or not n or abs(n - stated) <= max(5, 0.15 * stated):
            return
        d_ev, sheets = drawn_ev(drawn_items, title)
        item_c = {"doc": "schC", "page": page, "section": "3.2", "table_title": "", "item_id": f"schC-signs-{code}",
                  "ch_start": None, "ch_basis": ""}
        out.append(finding(
            "sign_inventory_mismatch", "consistency",
            f"{title[0].upper() + title[1:]}: {n} drawn on the road furniture sheets, Schedule C provides {stated:g}",
            f"Schedule C clause 3.2 provides {stated:g} {title}. The road furniture drawings show {n} across {sheets} "
            f"sheets ({how}). The count is machine-made: a sign drawn touching another object of the same colour can be "
            "missed and a sign on an overlapping sheet edge counted twice, so treat this as a prompt to reconcile the "
            "quantities, not as proof.", [ev(item_c, f"{stated:g} {title}"), d_ev],
            "Schedule C quantities must cover the signs shown on the drawings",
            "Reconcile the sign quantities in Schedule C with the signage drawings.",
            confidence="medium" if code == "stop" else "low"))

    stop_qty = next((q for name, q in groups.get("I", {}).get("rows", {}).items() if name.lower().startswith("stop")), None)
    compare("stop", "stop signs", stops, stop_qty, groups.get("I", {}).get("page"), "the word STOP inside a red octagon")
    for code, title, labels in SIGN_GROUPS:
        g = groups.get(code)
        if not g:
            continue
        drawn = [x for x in inv if x["label"] in labels and x["label"] != "stop"]
        if "stop" in labels:
            drawn += stops
        compare(code, title, drawn, g["qty"], g["page"], "symbols found in the vector drawing and classified by a "
                "vision model; review the crops")
    return out


def slide_ev(n: int, value: str) -> dict:
    """Evidence on a PATSC slide (no page image: the slide number is the pointer)."""
    return {"doc": "patsc", "page": n, "section": f"slide {n}", "table_title": "", "item_id": f"slide-{n}",
            "chainage": "", "value": value, "xlsx": True}


def check_project_identity(**_):
    """Stage D: no document of this DPR may describe a different project."""
    import slides
    out = []
    for s in slides.slides():
        for text in s["texts"]:
            m = re.search(r"of\s+(.{3,40}?)\s+section.{0,80}?of\s+NH-?\s?(\d+[A-Z]?)", text.replace("\n", " "))
            if m and m.group(2) != "753B":
                out.append(finding(
                    "wrong_project_text", "consistency",
                    f"PATSC slide {s['slide']} describes another project ({m.group(1)} section of NH-{m.group(2)})",
                    f"Slide {s['slide']} carries the text \"{text[:160]}\", which names a different road and project "
                    "than NH-753B GJ/MH Border–Sagbara–Dediapada–Netrang. It looks copied from another DPR's deck.",
                    [slide_ev(s["slide"], text[:120])], "Every document of the DPR must refer to this project only",
                    "Remove the other project's text from the slide."))
    return out


def check_slide_structures(items, **_):
    """Stage D: the structure tables in the PATSC slides vs Schedule B."""
    import slides
    rows = [r for r in slides.structure_rows() if r["kind"]]
    sched = [i for i in items if i["doc"] == "schB" and i["ch_start"]
             and i["kind"] in {r["kind"] for r in rows}]
    out, used = [], set()
    for r in rows:
        near = sorted((abs(i["ch_start"] - r["ch"]), n, i) for n, i in enumerate(sched)
                      if i["kind"] == r["kind"] and abs(i["ch_start"] - r["ch"]) <= 15 and n not in used)
        if not near:
            out.append(finding(
                "slide_structure_not_in_schedule", "completeness",
                f"PATSC slide {r['slide']}: {r['kind'].replace('_', ' ')} at Ch. {km(r['ch'])} is not in Schedule B",
                f"The slide lists \"{r['text']}\", but Schedule B has no {r['kind'].replace('_', ' ')} within 15 m.",
                [slide_ev(r["slide"], r["text"][:100])], "The approval deck must match the schedule of works",
                "Correct the slide or Schedule B.", confidence="medium", chainage=r["ch"]))
            continue
        _, n, i = near[0]
        used.add(n)
        diffs = []
        s_nos, s_span = int(num(i["attrs"].get("span_nos")) or 1), num(i["attrs"].get("span"))
        if r["span"] and s_span is not None and (r["span"][0] != s_nos or abs(r["span"][1] - s_span) > 0.05):
            diffs.append(f"span {r['span'][0]} x {r['span'][1]:g} m on the slide vs {s_nos} x {s_span:g} m in Schedule B")
        s_action = _schedule_action(i)
        if r["action"] and s_action and r["action"] != s_action:
            diffs.append(f"{r['action']} on the slide vs {s_action} in Schedule B")
        if diffs:
            out.append(finding(
                "slide_structure_mismatch", "consistency",
                f"PATSC slide {r['slide']} and Schedule B disagree on the {r['kind'].replace('_', ' ')} at Ch. {km(i['ch_start'])}",
                (lambda t: t[0].upper() + t[1:])("; ".join(diffs)) + ".",
                [slide_ev(r["slide"], r["text"][:100]), ev(i, describe(i))],
                "The approval deck must match the schedule of works", "Correct the slide or Schedule B.",
                chainage=i["ch_start"]))
    return out


def check_cost_abstract(**_):
    """Stage D: cost abstract on the slides vs the cost estimate RECAP; RECAP total vs its sub-estimates."""
    import excel
    import slides
    recap = excel.recap_rows()
    key = lambda d: re.sub(r"[^a-z]", "", d.lower().replace("sub estimate no", ""))[:22]  # noqa: E731
    by_key, by_sr_key = defaultdict(list), {}
    for r in recap:
        k = key(re.sub(r"^Sub Estimate No\.?\s*\w+\s*:\s*", "", r["description"]))
        by_key[k].append(r)
        by_sr_key.setdefault((r["sr"].lower(), k), r)
    out = []
    for s in slides.cost_rows():
        k = key(s["description"])
        # serial + description first; description alone only when it is unique on the sheet
        r = by_sr_key.get((s["sr"].lower(), k)) or (by_key[k][0] if len(by_key[k]) == 1 else None)
        if r and abs(round(r["crore"], 2) - s["crore"]) > 0.011:
            out.append(finding(
                "slide_cost_mismatch", "arithmetic",
                f"PATSC slide {s['slide']}: '{s['description'][:40]}' is {s['crore']:g} cr, the cost estimate gives {r['crore']:.2f} cr",
                f"The cost abstract on the slide and the cost estimate RECAP sheet disagree by {s['crore'] - r['crore']:+.2f} crore.",
                [slide_ev(s["slide"], f"{s['description'][:40]}: {s['crore']:g} cr"),
                 {"doc": "costXL", "page": r["row"], "section": r["sheet"], "table_title": "", "item_id": "recap",
                  "chainage": "", "value": f"{r['description'][:40]}: {r['crore']:.2f} cr", "xlsx": True}],
                "The approval deck must show the cost estimate's figures", "Correct the slide or the estimate."))
    subs = [r for r in recap if r["description"].startswith("Sub Estimate")]
    total = next((r for r in recap if r["description"].startswith("Total Civil Cost:")), None)
    if subs and total and abs(sum(r["crore"] for r in subs) - total["crore"]) > 0.01:
        out.append(finding(
            "recap_total_mismatch", "arithmetic",
            f"Cost estimate RECAP: Total Civil Cost {total['crore']:.2f} cr ≠ sum of sub-estimates {sum(r['crore'] for r in subs):.2f} cr",
            "The total civil cost on the recapitulation sheet does not equal the sum of its sub-estimates.",
            [{"doc": "costXL", "page": total["row"], "section": total["sheet"], "table_title": "", "item_id": "recap",
              "chainage": "", "value": f"Total Civil Cost {total['crore']:.2f}", "xlsx": True}],
            "Totals must equal the sum of their lines", "Recompute the total."))
    return out


def _xl_ev(sheet: str, row: int, value: str) -> dict:
    return {"doc": "costXL", "page": row, "section": sheet, "table_title": "", "item_id": f"{sheet}!{row}",
            "chainage": "", "value": value, "xlsx": True}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in ("sub", "estimate", "work", "road", "the", "and")}


def check_boq(items, **_):
    """Stage D: the cost estimate's abstract sheets - line arithmetic, totals, RECAP, numbering, quantities."""
    import excel
    sheets = excel.abstract_sheets()
    recap = [r for r in excel.recap_rows() if r["description"].startswith("Sub Estimate")]
    out, numbering = [], []
    # which RECAP lines some abstract reproduces exactly: other abstracts mapped to them are stale copies
    def abstract_amount(s):
        line_sum = sum(l["amount"] for l in s["lines"] if isinstance(l["amount"], (int, float)))
        total = s["total"]["value"] if s["total"] and isinstance(s["total"]["value"], (int, float)) else None
        return total if total is not None and total > 0.01 * max(line_sum, 1) else line_sum
    exact = {r["row"] for r in recap for s in sheets if abs(abstract_amount(s) - r["crore"] * 1e7) <= max(100.0, r["crore"] * 10)}
    for s in sheets:
        # skip the column-numbering row under each header (1 2 3 ... 8)
        nums = [l for l in s["lines"] if all(isinstance(l[k], (int, float)) for k in ("qty", "rate", "amount"))
                and not all(float(l[k]).is_integer() and l[k] <= 20 for k in ("qty", "rate", "amount"))]
        unverifiable = [l for l in s["lines"] if not all(isinstance(l[k], (int, float)) for k in ("qty", "rate", "amount"))]
        bad = [l for l in nums if abs(l["qty"] * l["rate"] - l["amount"]) > max(1.0, abs(l["amount"]) * 0.001)]
        if bad:
            out.append(finding(
                "boq_line_arithmetic", "arithmetic",
                f"Cost estimate '{s['sheet']}': {len(bad)} line(s) where quantity × rate ≠ amount",
                "; ".join(f"row {l['row']}: {l['qty']:g} × {l['rate']:g} = {l['qty'] * l['rate']:,.0f}, amount shows {l['amount']:,.0f}"
                          for l in bad[:3]) + ".",
                [_xl_ev(s["sheet"], l["row"], f"{l['qty']:g} × {l['rate']:g} vs {l['amount']:,.0f}") for l in bad[:2]],
                "Each abstract line must equal quantity × rate", "Correct the quantity, rate or amount."))
        line_sum = sum(l["amount"] for l in s["lines"] if isinstance(l["amount"], (int, float)))
        total = s["total"]["value"] if s["total"] and isinstance(s["total"]["value"], (int, float)) else None
        plausible = total is not None and total > 0.01 * max(line_sum, 1)
        if plausible and not unverifiable and abs(total - line_sum) > max(10.0, abs(total) * 1e-6):
            out.append(finding(
                "boq_total_mismatch", "arithmetic",
                f"Cost estimate '{s['sheet']}': total {total:,.0f} ≠ sum of its lines {line_sum:,.0f}",
                f"The abstract's total differs from the sum of its line amounts by {total - line_sum:+,.0f} rupees.",
                [_xl_ev(s["sheet"], s["total"]["row"], f"total {total:,.0f}")],
                "An abstract's total must equal the sum of its lines", "Recompute the total."))
        # the RECAP sub-estimate this abstract feeds, matched by title words (sub-estimate numbers disagree)
        best = max(recap, key=lambda r: len(_words(r["description"]) & _words(s["title"])), default=None)
        if not best or len(_words(best["description"]) & _words(s["title"])) < 1:
            continue
        rec_no = re.search(r"No\.?\s*(\w+)", best["description"]).group(1)
        if rec_no != s["sub_no"]:
            numbering.append((s, best, rec_no))
        mine = total if plausible else line_sum
        rec = best["crore"] * 1e7
        comparable = not unverifiable and (plausible or len(s["lines"]) >= 2) and best["row"] not in exact
        if comparable and abs(mine - rec) > max(100.0, rec * 1e-6):
            out.append(finding(
                "boq_vs_recap", "arithmetic",
                f"Cost estimate: '{s['sheet']}' gives {mine / 1e7:.2f} cr, RECAP '{best['description'][:40]}' {best['crore']:.2f} cr",
                f"The abstract sheet {'total' if plausible else 'line amounts add up to'} {mine:,.0f} rupees, but the "
                f"recapitulation sheet carries {rec:,.0f} for the same sub-estimate (difference {mine - rec:+,.0f})."
                + ("" if plausible else " The abstract's own total cell could not be read, so the line sum is used."),
                [_xl_ev(s["sheet"], s["total"]["row"] if s["total"] else (s["lines"][0]["row"] if s["lines"] else 1),
                        f"{mine:,.0f}"),
                 _xl_ev(best["sheet"], best["row"], f"{best['crore']:.2f} cr")],
                "The recapitulation must carry each abstract's amount",
                "Reconcile the abstract with the RECAP sheet.", confidence="high" if plausible else "medium"))
    if numbering:
        out.append(finding(
            "boq_numbering", "consistency",
            f"Cost estimate: {len(numbering)} abstract sheet(s) carry a different sub-estimate number than RECAP",
            "; ".join(f"'{s['sheet']}' says No. {s['sub_no']}, RECAP lists it as No. {n}" for s, _, n in numbering[:6]) + ".",
            [_xl_ev(s["sheet"], 1, f"Sub Estimate No. {s['sub_no']}") for s, _, _ in numbering[:2]],
            "Sub-estimate numbers must be the same in the abstracts and the recapitulation",
            "Renumber the abstract sheets to match RECAP.", confidence="high"))
    # quantity vs schedule: RCC crash barrier with friction slab at RE-wall approaches vs Schedule B 8.4
    barrier = next((l for s in sheets for l in s["lines"]
                    if isinstance(l["qty"], (int, float)) and "crash barrier" in l["description"].lower()
                    and "fri" in l["description"].lower() and str(l["unit"]).lower().startswith("met")), None)
    sched = [i for i in items if i["kind"] == "safety_barrier" and i["tag"] == "concrete_single"]
    if barrier and sched:
        sched_len = sum((num(i["attrs"].get("length_lhs")) or 0) + (num(i["attrs"].get("length_rhs")) or 0) for i in sched)
        if abs(barrier["qty"] - sched_len) > 0.01 * sched_len:
            sheet = next(s["sheet"] for s in sheets if barrier in s["lines"])
            out.append(finding(
                "boq_quantity_vs_schedule", "consistency",
                f"Concrete crash barrier with friction slab: {barrier['qty']:,.0f} m in the cost estimate, {sched_len:,.0f} m in Schedule B",
                f"Schedule B §8.4 lists {len(sched)} stretches of concrete single-faced barrier with friction slab totalling "
                f"{sched_len:,.0f} m (both sides); the cost estimate prices {barrier['qty']:,.0f} m "
                f"({barrier['qty'] - sched_len:+,.0f} m).",
                [_xl_ev(sheet, barrier["row"], f"{barrier['qty']:,.0f} m"), ev(sched[0], "Schedule B §8.4 barrier list")],
                "The estimate must price the quantities the schedule of works requires",
                "Reconcile the barrier length in the estimate with Schedule B.", confidence="medium"))
    return out


def _schc_rows(index, section: str):
    """Raw rows (dicts) of the Schedule C tables in one section."""
    rows = []
    for entry in index:
        if entry["doc"] == "schC" and entry["section"] == section:
            with open(ROOT / "out/raw" / entry["file"], encoding="utf-8") as f:
                rows += list(csv.DictReader(f))
    return rows


def _schc_named(index, section: str, prefix: str):
    """Schedule C 'Item / Number' row whose item starts with the prefix -> (number, row)."""
    for r in _schc_rows(index, section):
        if str(r.get("Item", "")).strip().lower().startswith(prefix.lower()):
            for key in ("Number", "Number/ Length (m)", "Chainage / Number"):
                if num(r.get(key)) is not None:
                    return num(r[key]), r
    return None, None


def _schc_sum(index, section: str, column: str, skip_first_col=None, exclude=None):
    """Sum of a numeric column over the Schedule C tables in one section -> (sum, first row, rows counted)."""
    rows = [r for r in _schc_rows(index, section) if num(r.get(column)) is not None]
    if skip_first_col:  # keep numbered rows only: drops "Total" rows
        rows = [r for r in rows if r.get(skip_first_col, "").strip().rstrip(".").isdigit()]
    if exclude:
        rows = [r for r in rows if not any(exclude.lower() in str(v).lower() for v in r.values())]
    return (sum(num(r[column]) for r in rows), rows[0], len(rows)) if rows else (None, None, 0)


def check_boq_quantities(items, index, **_):
    """Stage D: quantities priced in the BOQ abstracts vs the quantities the schedules require.

    Each pair names a BOQ line (by words in its description) and the schedule quantity it must cover. Only
    like-for-like units are compared (numbers with numbers, metres with metres); a difference above 1% is reported.
    """
    import excel
    sheets = excel.abstract_sheets()
    lines = [(s["sheet"], l) for s in sheets for l in s["lines"] if isinstance(l["qty"], (int, float))]

    def boq(*words):
        return next(((sh, l) for sh, l in lines if all(w in l["description"].lower() for w in words)), None)

    def sched_b(tags):
        rows = [i for i in items if i["kind"] == "safety_barrier" and i["tag"] in tags]
        total = sum(num(i["attrs"].get("total_length")) or num(i["attrs"].get("length")) or
                    (num(i["attrs"].get("length_lhs")) or 0) + (num(i["attrs"].get("length_rhs")) or 0) for i in rows)
        return (total, ev(rows[0], "Schedule B §8.4 barrier list"), f"Schedule B §8.4 ({len(rows)} stretches)") if rows else None

    def sched_c(section, value, row, label, search):
        if value is None:
            return None
        item = {"doc": "schC", "page": int(row["page"]), "section": section, "table_title": "",
                "item_id": f"schC-{section}-{search[:12]}", "ch_start": None, "ch_basis": ""}
        return value, {**ev(item, f"{value:,.0f}"), "search": search}, label

    def named(section, prefix):
        v, r = _schc_named(index, section, prefix)
        return sched_c(section, v, r, f"Schedule C §{section} '{prefix}'", prefix) if r else None

    def summed(section, column, label, search, skip="Sr. No.", exclude=None):
        v, r, n = _schc_sum(index, section, column, skip, exclude)
        return sched_c(section, v, r, f"Schedule C §{section} {label} ({n} rows)", search) if r else None

    studs = summed("3.5", "Number", "road studs, white + red + amber + green", "Road Studs",
                   skip="Sr. No. A– For 4 Lane Projects (Main carriageway and Service Road)", exclude="Solar")
    pairs = [
        ("Kilometre stones", "nos", boq("kilo metre stone"), named("3.1", "Kilometres Marker")),
        ("Hectometre stones", "nos", boq("hecto metre stone"), named("3.1", "Hectometre Marker")),
        ("5th kilometre stones", "nos", boq("5th kilometre stone"), named("3.1", "5th Kilometre")),
        ("Solar blinkers", "nos", boq("solar blinker"), named("3.4", "Solar Blinkers")),
        ("Road studs (raised pavement markers)", "nos", boq("reflective pavement markers"), studs),
        ("Bus bays / bus shelters", "nos", boq("bus lay bay"), summed("6.1", "Nos.", "bus shelter locations", "Bus Shelter")),
        ("Roadside tree planting", "nos", boq("planting of trees"), summed("11", "Nos. of Trees", "tree stretches", "Nos. of Trees")),
        ("Metal beam crash barrier", "m", boq("metal beam crash barrier"), sched_b({"shoulder_metal", "median_metal"})),
        ("Concrete median barrier", "m", boq("new jersey crash barrier"), sched_b({"concrete_double_median"})),
    ]
    out = []
    for name, unit, b, s in pairs:
        if not b or not s or not s[0]:
            continue
        (sheet, line), (need, s_ev, label) = b, s
        if abs(line["qty"] - need) <= 0.01 * need:
            continue
        short = line["qty"] < need
        out.append(finding(
            "boq_quantity_vs_schedule", "consistency",
            f"{name}: {line['qty']:,.0f} {unit} in the cost estimate, {need:,.0f} {unit} in {label.split(' §')[0]}",
            f"{label} requires {need:,.0f} {unit}; the cost estimate ('{sheet}', row {line['row']}) prices "
            f"{line['qty']:,.0f} {unit} ({line['qty'] - need:+,.0f}, {100 * (line['qty'] - need) / need:+.0f}%). "
            + ("The estimate is short of the scope, so the project cost is understated."
               if short else "The estimate prices more than the schedule asks for."),
            [_xl_ev(sheet, line["row"], f"{line['qty']:,.0f} {unit}"), s_ev],
            "The estimate must price the quantities the schedule of works requires",
            f"Reconcile the {name.lower()} quantity in the estimate with the schedule.",
            confidence="medium"))
    return out


LAYER_WORDS = [("BC", "bituminous concrete"), ("DBM", "dense graded bituminous"), ("WMM", "wet mix macadam"),
               ("GSB", "granular sub-base"), ("DLC", "dry lean"), ("PQC", "cement concrete pavement"),
               ("PRIME", "primer coat"), ("TACK", "tack coat")]


def check_boq_layer_thickness(**_):
    """Stage D: pavement volumes in the BOQ vs the design thicknesses (pavement design report, Tables 9-1 / 9-2).

    There are no cross-section quantity sheets, so each abstract is checked against itself: a layer's volume divided by
    the area of the coat sprayed on it gives the thickness the estimate assumes.
      BC  = BC volume  / area of the tack coat laid just before BC
      DBM = DBM volume / that same area (DBM and BC have the same footprint)
      WMM = WMM volume / prime coat area (prime is sprayed on WMM)
      PQC / DLC volume ratio = design PQC / DLC thickness (rigid; DLC is a little wider, so 20 % is allowed)
    GSB is not checked: it runs wider than the layers above it.
    """
    import excel
    import reports
    design = reports.pavement_design()
    flex = {("WMM" if "WMM" in k else k): v for k, v in (design.get("flexible") or {}).get("layers", {}).items()}
    rigid = (design.get("rigid") or {}).get("layers", {})
    if not flex:
        return []
    out = []
    for s in excel.abstract_sheets():
        seq = []
        for l in s["lines"]:
            k = next((k for k, w in LAYER_WORDS if w in l["description"].lower()), None)
            if k and isinstance(l["qty"], (int, float)) and l["qty"] > 0:
                seq.append((k, float(l["qty"]), l["row"]))
        get = lambda k: next((x for x in seq if x[0] == k), None)
        bc = get("BC")
        bc_area = next((x for x in reversed(seq[:seq.index(bc)]) if x[0] == "TACK"), None) if bc else None
        tests = []
        if bc and bc_area:
            tests.append(("BC", bc, bc_area, "tack coat under BC"))
            if get("DBM"):
                tests.append(("DBM", get("DBM"), bc_area, "BC tack coat (same footprint)"))
        if get("WMM") and get("PRIME"):
            tests.append(("WMM", get("WMM"), get("PRIME"), "prime coat on WMM"))
        for layer, vol, area, basis in tests:
            want = flex.get(layer)
            got = vol[1] / area[1] * 1000
            if want and abs(got - want) > 0.10 * want:
                out.append(finding(
                    "boq_layer_thickness", "consistency",
                    f"Cost estimate '{s['sheet']}': {layer} volume implies {got:.0f} mm, design is {want:g} mm",
                    f"{layer} {vol[1]:,.1f} cum (row {vol[2]}) over {area[1]:,.0f} sqm of {basis} (row {area[2]}) = "
                    f"{got:.0f} mm average thickness. The pavement design report (Table 9-1) gives {layer} {want:g} mm. "
                    "Either the quantity or the area is wrong, or this part of the work has a different design that "
                    "the report does not state.",
                    [_xl_ev(s["sheet"], vol[2], f"{vol[1]:,.1f} cum"), _xl_ev(s["sheet"], area[2], f"{area[1]:,.0f} sqm"),
                     {"doc": "pavRPT", "page": design["flexible"]["page"], "section": "Table 9-1", "table_title": "",
                      "item_id": "pavRPT-9-1", "chainage": "", "value": f"{layer} {want:g} mm",
                      "search": "Table 9-1"}],
                    "BOQ quantities must follow the design pavement crust",
                    f"Recompute the {layer} quantity from the design thickness, or state the design used here.",
                    confidence="medium"))
        if get("PQC") and get("DLC") and rigid.get("PQC") and rigid.get("DLC"):
            ratio, want = get("PQC")[1] / get("DLC")[1], rigid["PQC"] / rigid["DLC"]
            if abs(ratio - want) > 0.20 * want:
                out.append(finding(
                    "boq_layer_thickness", "consistency",
                    f"Cost estimate '{s['sheet']}': PQC / DLC volumes are {ratio:.2f} : 1, design thicknesses {want:.2f} : 1",
                    f"PQC {get('PQC')[1]:,.1f} cum (row {get('PQC')[2]}) and DLC {get('DLC')[1]:,.1f} cum (row {get('DLC')[2]}). "
                    f"With the design PQC {rigid['PQC']:g} mm on DLC {rigid['DLC']:g} mm (Table 9-2) the volumes should be "
                    f"about {want:.1f} : 1 (a little less, as DLC is wider). A ratio of {ratio:.2f} means one of the two "
                    "quantities does not follow the design.",
                    [_xl_ev(s["sheet"], get("PQC")[2], f"PQC {get('PQC')[1]:,.1f} cum"),
                     _xl_ev(s["sheet"], get("DLC")[2], f"DLC {get('DLC')[1]:,.1f} cum")],
                    "BOQ quantities must follow the design pavement crust",
                    "Recompute the PQC and DLC quantities from the design thicknesses.", confidence="medium"))
    return out


def check_kmz_alignment(alignment, **_):
    """Stage E: the alignment KMZ (Google Earth) vs the curve report - station spacing, every arc's position and radius,
    and the project end. On the sample DPR all 100 arcs agree within 2 m / 1 %, so this check normally stays silent."""
    import kmz
    if not alignment or not kmz.stations():
        return []
    kmz_ev = lambda ch, value: {"doc": "kmz", "page": 1, "section": "alignment KMZ", "table_title": "",
                                "item_id": f"kmz-{ch:.0f}", "chainage": f"design Ch. {km(ch)}", "value": value, "xlsx": True}
    out = []
    for e in kmz.spacing_errors():
        a, b = e["from"], e["to"]
        out.append(finding(
            "kmz_station_spacing", "consistency",
            f"Alignment KMZ: stations {a['label']} and {b['label']} are {e['distance']:.1f} m apart on the ground",
            f"The chainage difference is {e['chainage_diff']:.1f} m but the station ticks in the KMZ are "
            f"{e['distance']:.1f} m apart: the chainage or the geometry is wrong here.",
            [kmz_ev(a["ch"], a["label"]), kmz_ev(b["ch"], b["label"])],
            "Chainage must equal distance along the design centre line",
            "Re-export the KMZ from the final alignment, or correct the chainage equation.", chainage=a["ch"]))
    arcs = list(kmz.arcs())
    curves = [e for e in alignment["horizontal"] if e["type"] == "Curve" and e["radius"]]
    for c in curves:
        a = min(arcs, key=lambda a: abs(a["ch_start"] - c["start"]) + abs(a["ch_end"] - c["end"]), default=None)
        if a is None or abs(a["ch_start"] - c["start"]) > 50:
            out.append(finding(
                "kmz_curve_missing", "completeness",
                f"Curve at {km(c['start'])} (R = {c['radius']:g} m) is not in the alignment KMZ",
                "The curve report lists this curve but the KMZ has no arc within 50 m of it.",
                [ev_xl("curveXL", c["sheet"], c["row"], c["start"], f"R = {c['radius']:g} m")],
                "The KMZ and the curve report must describe the same alignment",
                "Re-export the KMZ or the curve report from the final alignment.", chainage=c["start"]))
            continue
        dr = (a["radius"] - c["radius"]) / c["radius"]
        shift = max(abs(a["ch_start"] - c["start"]), abs(a["ch_end"] - c["end"]))
        if abs(dr) > 0.01 or shift > 2.0:
            out.append(finding(
                "kmz_vs_curve_report", "consistency",
                f"Curve at {km(c['start'])}: R = {c['radius']:g} m in the curve report, {a['radius']:,.0f} m in the alignment KMZ",
                f"Curve report {km(c['start'])} to {km(c['end'])}, R = {c['radius']:g} m; KMZ arc {km(a['ch_start'])} to "
                f"{km(a['ch_end'])}, R = {a['radius']:,.1f} m (radius {dr:+.1%}, ends up to {shift:.1f} m apart).",
                [ev_xl("curveXL", c["sheet"], c["row"], c["start"], f"R = {c['radius']:g} m"),
                 kmz_ev(a["ch_start"], f"R = {a['radius']:,.0f} m")],
                "The KMZ and the curve report must describe the same alignment",
                "Confirm which alignment is final and re-export the other.", chainage=c["start"]))
    end_kmz, end_cr = kmz.stations()[-1]["ch"], max(e["end"] for e in alignment["horizontal"])
    if abs(end_kmz - end_cr) > 5:
        out.append(finding(
            "kmz_vs_curve_report", "consistency",
            f"Project end: {km(end_cr)} in the curve report, {km(end_kmz)} in the alignment KMZ",
            "The last station of the KMZ and the last element of the curve report should be the same chainage.",
            [kmz_ev(end_kmz, km(end_kmz))], "The KMZ and the curve report must describe the same alignment",
            "Re-export from the final alignment.", chainage=end_cr))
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


def check_superelevation(alignment, **_):
    """cl. 2.9.3: superelevation at most 7% below the desirable radius, at most 5% above it."""
    out, rule = [], IRC["horizontal_radius"]
    for c in alignment["horizontal"]:
        e = c["superelevation"]
        if c["type"] != "Curve" or not isinstance(e, (int, float)) or c["radius"] is None:
            continue
        limit = 7.0 if c["radius"] < rule["desirable_min_m"] else 5.0
        if e <= limit:
            continue
        out.append(finding(
            "superelevation_above_limit", "compliance",
            f"Curve at Ch. {km(c['start'])}: superelevation {e:g}% above the {limit:g}% limit for R = {c['radius']:.0f} m",
            f"IRC:SP:84 limits superelevation to 7% where the radius is below the desirable minimum "
            f"({rule['desirable_min_m']} m) and to 5% above it. This curve has R = {c['radius']:.0f} m and e = {e:g}%.",
            [ev_xl("curveXL", "HCR", c["row"], c["start"], f"R {c['radius']:.0f} m, e {e:g}%")],
            f"{IRC['source']} cl. 2.9.3", "Reduce the superelevation to the limit or revise the radius.",
            chainage=c["start"]))
    return out


def check_curve_data_stated(alignment, **_):
    """Curves sharp enough to need superelevation (R < 1000 m) must state it."""
    curves = [e for e in alignment["horizontal"] if e["type"] == "Curve" and e["radius"] and e["radius"] < 1000]
    missing = [c for c in curves if c["superelevation"] in (None, "")]
    if not missing:
        return []
    return [finding(
        "curve_data_not_stated", "completeness",
        f"Curve report gives no superelevation for {len(missing)} curve(s) with radius below 1000 m",
        "These curves are sharp enough to need superelevation, but the Horizontal Alignment Report leaves it blank, "
        "so IRC:SP:84 cl. 2.9.3 cannot be verified for them.",
        [ev_xl("curveXL", "HCR", c["row"], c["start"], f"radius {c['radius']:.0f} m, superelevation blank") for c in missing[:3]],
        f"{IRC['source']} cl. 2.9.3", "State the superelevation for every curve that needs it.",
        confidence="high")]


CHECKS = [check_summary_counts, check_serial_numbering, check_openings, check_junction_types, check_unlinked,
          check_empty_appendix, check_tcs_coverage, check_range_lengths, check_side_sums, check_total_rows,
          check_clearances, check_design_speed, check_horizontal_radius, check_gradients, check_vertical_k,
          check_spreadsheet_errors, check_superelevation, check_curve_data_stated, check_governing_manual, check_drawing_curves, check_profile_culverts, check_pavement_layers, check_furniture_structures, check_sign_counts, check_sign_inventory,
          check_project_identity, check_slide_structures, check_cost_abstract, check_boq, check_boq_quantities, check_boq_layer_thickness, check_kmz_alignment]
# check_profile_grades is not run: the drawings show separate LHS and RHS profiles (two
# 'VERTICAL ALIGNMENT' bands) while the curve report has one profile, so the comparison
# needs the band that the curve report describes before it can be trusted.


def run_checks(items, nodes, mentions, totals, index, verbose: bool = False, alignment: dict | None = None) -> list[dict]:
    """Run every check and return the findings, sorted and numbered."""
    try:
        alignment = alignment if alignment is not None else load_alignment()
    except FileNotFoundError:  # no curve report in this DPR: the alignment checks skip themselves
        alignment = {"horizontal": [], "vertical": [], "errors": {}}
    context = dict(items=items, nodes=nodes, mentions=mentions, totals=totals, index=index, alignment=alignment)
    findings = []
    for check in CHECKS:
        try:
            found = check(**context)
        except FileNotFoundError as e:  # a document this check needs is not part of this DPR
            print(f"  {check.__name__:28} skipped: {Path(e.filename or '?').name} not found")
            found = []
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
