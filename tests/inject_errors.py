"""Recall test: plant known errors in a copy of the items and see which ones the checks catch.

Real DPR errors are unknown, so true recall cannot be measured. Instead each
case below changes the extracted data in one known way (a wrong total, a
deleted culvert, a smaller span, ...), re-runs linking and every check, and
counts the case as caught when a NEW finding of the expected kind appears.

Usage:  python tests/inject_errors.py
Output: printed table + out/eval/planted_errors.csv
"""
from __future__ import annotations

import copy
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from checks import load, load_alignment, run_checks  # noqa: E402
from linker import build_graph  # noqa: E402

OUT = ROOT / "out" / "eval"


def first(items, **match):
    return next(i for i in items if all(i.get(k) == v for k, v in match.items()))


def linked_pair(items, nodes, group):
    by_id = {i["item_id"]: i for i in items}
    for n in nodes:
        if n["group"] == group and n["status"] == "linked" and n["confidence"] == "sure":
            yield by_id[n["a_item"]], by_id[n["b_item"]]


# ---------------------------------------------------------------- planted errors
# each case: (name, expected check, function(items, nodes) -> description), mutating items in place

def wrong_total(items, nodes):
    i = first(items, kind="service_road")
    i["attrs"]["total_length"] = (i["attrs"]["total_length"] or 0) + 50
    return f"{i['item_id']}: total_length +50 m (table Total row unchanged)"


def side_sum(items, nodes):
    i = next(x for x in items if x["kind"] == "safety_barrier"
             and all(isinstance(x["attrs"].get(k), float) for k in ("length_lhs", "length_rhs", "total_length")))
    i["attrs"]["length_rhs"] += 30
    return f"{i['item_id']}: RHS length +30 m"


def range_length(items, nodes):
    i = first(items, kind="tcs_segment", doc="schB")
    i["attrs"]["length"] += 25
    return f"{i['item_id']}: TCS length +25 m"


def tcs_gap(items, nodes):
    segs = sorted((x for x in items if x["kind"] == "tcs_segment" and x["doc"] == "schB"), key=lambda x: x["ch_start"])
    i = segs[10]
    i["ch_start"] += 40
    i["attrs"]["length"] -= 40  # keep the row itself consistent: only the gap is wrong
    return f"{i['item_id']}: start moved 40 m later (gap before it)"


def deleted_culvert(items, nodes):
    a, b = next(linked_pair(items, nodes, "culvert"))
    items.remove(b)
    return f"Schedule B culvert {b['item_id']} deleted (existing {a['item_id']} left without partner)"


def smaller_opening(items, nodes):
    # an existing box (not a pipe: a pipe's round opening is already smaller than most boxes)
    for a, b in linked_pair(items, nodes, "culvert"):
        if a["attrs"].get("culvert_type") == "box_culvert" and b["attrs"].get("span"):
            b["attrs"]["span"] = round(a["attrs"]["span"] * 0.5, 2)
            return f"{b['item_id']}: span set to half the existing box ({a['attrs']['span']} m)"


def junction_type(items, nodes):
    for a, b in linked_pair(items, nodes, "junction"):
        if b["attrs"].get("junction_type") == "t_junction" and a["attrs"].get("junction_category") == "t_junction":
            b["attrs"]["junction_type"] = "cross_junction"
            return f"{b['item_id']}: junction type T -> X"


def low_clearance(items, nodes):
    i = first(items, kind="vup")
    i["attrs"]["vertical_clearance"] = 4.5
    return f"{i['item_id']}: VUP vertical clearance 5.5 -> 4.5 m"


def extra_box_culvert(items, nodes):
    i = first(items, kind="box_culvert", tag="new")
    dup = copy.deepcopy(i)
    dup["item_id"] += "-dup"
    dup["ch_start"] = dup["ch_end"] = i["ch_start"] + 500
    items.append(dup)
    return f"box culvert added at design {dup['ch_start']:.0f} (summary still says 92)"


def missing_fob(items, nodes):
    i = first(items, kind="fob")
    items.remove(i)
    return f"{i['item_id']} deleted (summary still says 2 FOBs)"


# ---- IRC alignment cases: these change the curve-report data instead of the items

def tight_radius(items, nodes, al):
    allowed = [(i["ch_start"], i["ch_end"]) for i in items if i["kind"] == "geometric_deficiency"]
    c = next(e for e in al["horizontal"] if e["type"] == "Curve"
             and not any(s <= e["start"] <= t for s, t in allowed))
    c["radius"] = 300.0
    return f"curve at {c['start']:.0f}: radius set to 300 m (desirable minimum 400 m)"


def steep_grade(items, nodes, al):
    p = al["vertical"][10]
    p["grade_out"] = 0.045
    return f"grade after PVI {p['station']:.0f} set to 4.5% (limiting 3.3%)"


def unlisted_low_speed(items, nodes, al):
    deviations = [(i["ch_start"], i["ch_end"]) for i in items if i["kind"] == "speed_deviation"]
    e = next(x for x in al["horizontal"] if x["speed"] == 100 and x["end"] - x["start"] > 200
             and not any(s - 100 <= x["start"] <= t + 100 for s, t in deviations))
    e["speed"] = 80.0
    return f"element at {e['start']:.0f}-{e['end']:.0f}: design speed 100 -> 80 km/h, not in Schedule D"


def short_vertical_curve(items, nodes, al):
    p = next(x for x in al["vertical"] if x["k"] and x["min_k_ssd"])
    p["k"] = round(p["min_k_ssd"] * 0.5, 1)
    return f"crest curve at {p['station']:.0f}: K set to half the stated minimum"


def drawing_radius_differs(items, nodes, al):
    c = next(e for e in al["horizontal"] if e["type"] == "Curve" and e["scs"])
    c["radius"] += 50
    return f"curve report radius at {c['start']:.0f} changed by +50 m (drawing box unchanged)"


def kmz_radius_differs(items, nodes, al):
    c = [e for e in al["horizontal"] if e["type"] == "Curve"][5]
    c["radius"] *= 1.10
    return f"curve report radius at {c['start']:.0f} +10% (alignment KMZ unchanged)"


def culvert_size_differs(items, nodes):
    i = next(x for x in items if x["kind"] == "box_culvert" and x["doc"] == "schB" and x["attrs"].get("span"))
    i["attrs"]["span"] += 1.0
    return f"{i['item_id']}: Schedule B span +1 m (drawing label unchanged)"


def pavement_layer_differs(items, nodes):
    i = next(x for x in items if x["kind"] == "pavement_layer" and x["attrs"].get("pavement_composition") == "DBM")
    i["attrs"]["minimum_crust_thickness_mm"] = 60.0
    return f"{i['item_id']}: Schedule B DBM 50 -> 60 mm (design and drawings unchanged)"


def bridge_span_differs(items, nodes):
    i = next(x for x in items if x["kind"] == "minor_bridge" and x["doc"] == "schB" and x["tag"] == "new" and x["attrs"].get("span"))
    i["attrs"]["span"] += 3.0
    return f"{i['item_id']}: Schedule B span +3 m (road furniture table unchanged)"


CASES = [
    ("Wrong table total", "total_row_mismatch", wrong_total),
    ("LHS + RHS ≠ total", "side_sum_mismatch", side_sum),
    ("Length ≠ To − From", "length_mismatch", range_length),
    ("Gap in TCS coverage", "tcs_gap_or_overlap", tcs_gap),
    ("Culvert missing from Schedule B", "existing_structure_not_covered", deleted_culvert),
    ("Rebuilt culvert smaller", "opening_reduced", smaller_opening),
    ("Junction type changed", "junction_type_changed", junction_type),
    ("Underpass clearance too low", "clearance_below_standard", low_clearance),
    ("Extra culvert vs summary", "summary_count_mismatch", extra_box_culvert),
    ("Missing FOB vs summary", "summary_count_mismatch", missing_fob),
    ("IRC: radius below desirable minimum", "radius_below_desirable", tight_radius),
    ("IRC: gradient above limiting", "gradient_above_limiting", steep_grade),
    ("IRC: 80 km/h not listed in Schedule D", "speed_deviation_not_listed", unlisted_low_speed),
    ("Vertical curve K below stated minimum", "k_below_stated_minimum", short_vertical_curve),
    ("Drawing: curve box differs from curve report", "drawing_vs_curve_report", drawing_radius_differs),
    ("Drawing: culvert size differs from Schedule B", "drawing_culvert_mismatch", culvert_size_differs),
    ("Pavement layer differs from design", "pavement_layers_differ", pavement_layer_differs),
    ("Drawing structure table differs from Schedule B", "furniture_structure_mismatch", bridge_span_differs),
    ("Alignment KMZ radius differs from curve report", "kmz_vs_curve_report", kmz_radius_differs),
]
ALIGNMENT_CASES = {tight_radius, steep_grade, unlisted_low_speed, short_vertical_curve, drawing_radius_differs,
                   kmz_radius_differs}


def findings_for(items, totals, index, alignment):
    _, _, nodes, mentions = build_graph(items)
    found = run_checks(items, nodes, mentions, totals, index, alignment=alignment)
    return nodes, {(f["check"], f["title"]) for f in found}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    items, _, _, totals, index = load()
    alignment = load_alignment()
    base_nodes, baseline = findings_for(items, totals, index, alignment)

    rows = []
    for name, expected, plant in CASES:
        trial, trial_al = copy.deepcopy(items), copy.deepcopy(alignment)
        what = plant(trial, base_nodes, trial_al) if plant in ALIGNMENT_CASES else plant(trial, base_nodes)
        _, found = findings_for(trial, totals, index, trial_al)
        new = found - baseline
        caught = any(check == expected for check, _ in new)
        rows.append({"case": name, "planted": what, "expected_check": expected, "caught": "yes" if caught else "no",
                     "new_findings": len(new), "example": next((t for c, t in new if c == expected), "")})

    with open(OUT / "planted_errors.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    caught = sum(r["caught"] == "yes" for r in rows)
    print(f"planted errors caught: {caught} / {len(rows)}\n")
    for r in rows:
        print(f"  [{'x' if r['caught'] == 'yes' else ' '}] {r['case']:34} new findings: {r['new_findings']:<3} {r['example'][:80]}")


if __name__ == "__main__":
    main()
