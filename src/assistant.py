"""Ask the DPR: a chat assistant that answers an officer's questions from the review data, with citations.

The model does not read the PDFs itself; it calls tools over what the pipeline already extracted and checked:
    find_findings     search the findings (text, chainage range, severity), with AI opinion and officer verdict
    get_finding       one finding in full, with its evidence locations
    items_near        schedule / drawing items listed near a chainage (Schedules A-D, TCS)
    alignment_at      the horizontal curve, design speed and grade at a chainage (curve report)
    schedule_items    every item of one kind (e.g. all minor bridges in Schedule B)
    list_documents    the documents of this DPR
Answers must come from tool results and cite finding ids and document pages, so every statement can be checked.
"""
from __future__ import annotations

import csv
import json
import logging
import re
import sys
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm  # noqa: E402
import project  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FINDINGS = ROOT / "out" / "findings" / "findings_final.json"
VERDICTS = ROOT / "out" / "findings" / "verdicts.csv"
OPINIONS = ROOT / "out" / "ai" / "opinions.json"
ITEMS = ROOT / "out" / "items" / "items.csv"
MAX_ROWS = 40
logging.getLogger("google_genai.models").setLevel(logging.ERROR)  # the SDK warns about tool calling outside chats

SYSTEM = """You are the DPR review assistant for NHAI officers reviewing the Detailed Project Report of
{project}. Answer questions about the DPR and the review findings.
Rules:
- Use the tools to look things up. Answer ONLY from tool results; if the tools return nothing relevant, say so.
- Cite your sources: finding ids like F012, and document + page like (Schedule B p. 34) or (Curve report, HCR row 143).
- Chainages are written km+m, e.g. 138+690. Schedule A uses existing (old road) chainage; Schedules B-D, the drawings
  and the curve report use design chainage. Say which one you mean when it matters.
- Findings come from rule checks; each may carry an AI second opinion and the officer's verdict. Report them as such.
- Be brief and concrete: a short answer first, then the supporting facts as a short list."""


def ch(value) -> float | None:
    """'138+690', '138.69' (km) or '138690' (m) → metres."""
    s = str(value).strip().lower().replace("ch.", "").replace("km", "").strip()
    if m := re.fullmatch(r"(\d+)\+(\d+(?:\.\d+)?)", s):
        return int(m.group(1)) * 1000 + float(m.group(2))
    try:
        x = float(s)
    except ValueError:
        return None
    return x * 1000 if x < 1000 else x


def km(m) -> str:
    return "" if m in (None, "") else f"{int(float(m) // 1000)}+{int(round(float(m) % 1000)):03d}"


@lru_cache(maxsize=1)
def _names() -> dict:
    return {d["code"]: d["name"].split(" - ")[0] for d in project.documents()}


def _findings() -> list[dict]:
    fs = json.loads(FINDINGS.read_text(encoding="utf-8")) if FINDINGS.exists() else []
    ops = json.loads(OPINIONS.read_text(encoding="utf-8")) if OPINIONS.exists() else {}
    ver = {}
    if VERDICTS.exists():
        with open(VERDICTS, encoding="utf-8") as fh:
            ver = {f"{r['check']}|{r['title']}": r for r in csv.DictReader(fh) if r.get("check")}
    for f in fs:
        k = f"{f['check']}|{f['title']}"
        f["_ai"], f["_verdict"] = ops.get(k), ver.get(k)
    return fs


def _where(e: dict) -> str:
    name = _names().get(e["doc"], e["doc"])
    return f"{name}, sheet {e.get('section')} row {e.get('page')}" if e.get("xlsx") else f"{name} p. {e.get('page')}"


def _brief(f: dict) -> dict:
    ai, v = f.get("_ai") or {}, f.get("_verdict") or {}
    return {"id": f["finding_id"], "severity": f["severity"], "chainage": km(f.get("chainage")), "title": f["title"],
            "ai_opinion": ai.get("opinion", ""), "officer_verdict": v.get("verdict", "not reviewed"),
            "evidence": [_where(e) for e in f.get("evidence", [])]}


# ------------------------------------------------------------------ tools (docstrings are what the model sees)

def find_findings(text: str = "", chainage_from: str = "", chainage_to: str = "", severity: str = "") -> list[dict]:
    """Search the review findings.

    Args:
        text: words to look for in the title or detail (e.g. "radius", "culvert", "BOQ"); empty for any.
        chainage_from: start of a design chainage range, e.g. "138+000"; empty for no limit.
        chainage_to: end of the range, e.g. "142+000"; empty for no limit.
        severity: Critical, Major, Minor or Advisory; empty for any.
    """
    lo, hi = ch(chainage_from) if chainage_from else None, ch(chainage_to) if chainage_to else None
    words = [w for w in text.lower().split() if w]
    out = []
    for f in _findings():
        hay = f"{f['title']} {f.get('detail', '')} {f['check']}".lower()
        if words and not all(w in hay for w in words):
            continue
        if severity and f["severity"].lower() != severity.lower():
            continue
        c = f.get("chainage")
        if (lo is not None or hi is not None) and c is None:
            continue
        if lo is not None and c < lo or hi is not None and c > hi:
            continue
        out.append(_brief(f))
    return out[:MAX_ROWS] + ([{"note": f"{len(out) - MAX_ROWS} more not shown; narrow the search"}] if len(out) > MAX_ROWS else [])


def get_finding(finding_id: str) -> dict:
    """One finding in full: detail, rule, suggested action, evidence locations, AI opinion and officer verdict.

    Args:
        finding_id: the id, e.g. "F012".
    """
    f = next((f for f in _findings() if f["finding_id"].upper() == finding_id.strip().upper()), None)
    if not f:
        return {"error": f"no finding {finding_id}"}
    ai, v = f.get("_ai") or {}, f.get("_verdict") or {}
    return {**_brief(f), "detail": f.get("detail"), "rule": f.get("rule"), "suggested_action": f.get("suggested_action"),
            "evidence": [{"where": _where(e), "value": e.get("value"), "chainage": e.get("chainage")} for e in f["evidence"]],
            "ai_reason": ai.get("reason", ""), "officer_remarks": v.get("remarks", "")}


@lru_cache(maxsize=1)
def _items() -> list[dict]:
    if not ITEMS.exists():
        return []
    with open(ITEMS, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["_s"] = float(r["ch_start"]) if r["ch_start"] else None
        r["_e"] = float(r["ch_end"]) if r["ch_end"] else r["_s"]
    return rows


def _item(r: dict) -> dict:
    attrs = json.loads(r["attrs"]) if r["attrs"] else {}
    return {"document": _names().get(r["doc"], r["doc"]), "page": r["page"], "section": r["section"],
            "kind": r["kind"], "chainage_basis": r["ch_basis"],
            "chainage": km(r["_s"]) + (f" to {km(r['_e'])}" if r["_e"] and r["_e"] != r["_s"] else ""),
            "details": {k: v for k, v in attrs.items() if v not in (None, "")}}


def items_near(chainage: str, within_m: int = 300, document: str = "") -> list[dict]:
    """Items the schedules list at or near a chainage (structures, junctions, walls, TCS segments, ...).

    Args:
        chainage: e.g. "138+690".
        within_m: search radius in metres (default 300).
        document: limit to one schedule: schA, schB, schC, schD or tcsS; empty for all.
    """
    c = ch(chainage)
    if c is None:
        return [{"error": f"cannot read chainage {chainage!r}"}]
    rows = [r for r in _items() if r["_s"] is not None and (not document or r["doc"] == document)
            and r["_s"] - within_m <= c <= (r["_e"] or r["_s"]) + within_m]
    rows.sort(key=lambda r: min(abs(r["_s"] - c), abs((r["_e"] or r["_s"]) - c)))
    return [_item(r) for r in rows[:MAX_ROWS]]


def schedule_items(kind: str, document: str = "schB") -> list[dict]:
    """Every item of one kind in a schedule, e.g. kind "minor_bridge", "box_culvert", "junction", "vup", "fob".

    Args:
        kind: item kind with underscores (minor_bridge, major_bridge, box_culvert, pipe_culvert, vup, lvup, pup,
              junction, retaining_wall, flyover, fob, slip_road, service_road, ...).
        document: schA, schB, schC, schD or tcsS (default schB).
    """
    rows = [r for r in _items() if r["kind"] == kind.strip().lower() and r["doc"] == document]
    rows.sort(key=lambda r: r["_s"] or 0)
    out = [_item(r) for r in rows[:MAX_ROWS]]
    return out + ([{"note": f"{len(rows) - MAX_ROWS} more"}] if len(rows) > MAX_ROWS else []) or [{"note": "none found"}]


def alignment_at(chainage: str) -> dict:
    """The horizontal alignment element (curve radius, design speed, superelevation) and the vertical grade at a design
    chainage, from the curve report.

    Args:
        chainage: e.g. "138+690".
    """
    import excel
    c = ch(chainage)
    if c is None:
        return {"error": f"cannot read chainage {chainage!r}"}
    hs = [e for e in excel.horizontal_elements() if e["start"] - 1 <= c <= e["end"] + 1]  # 2 at a spiral/curve joint
    pts = sorted(excel.vertical_points(), key=lambda p: p["station"])
    before = [p for p in pts if p["station"] <= c]
    out = {"chainage": km(c)}
    if hs:
        out["horizontal"] = [{"element": h["type"], "from": h["raw_start"], "to": h["raw_end"], "radius_m": h["radius"],
                              "design_speed_kmph": h["speed"], "superelevation_pct": h["superelevation"],
                              "source": f"Curve report, sheet {h['sheet']} row {h['row']}"} for h in hs]
    if before:
        p = before[-1]
        out["vertical"] = {"grade_pct": round(p["grade_out"] * 100, 3), "from_station": p["raw_station"],
                           "source": f"Curve report, sheet {p['sheet']} row {p['row']}"}
    return out


def list_documents() -> list[dict]:
    """The documents of this DPR and whether each was found."""
    return [{"code": d["code"], "name": d["name"], "file": d["file"], "found": d["exists"]} for d in project.documents()]


TOOLS = [find_findings, get_finding, items_near, alignment_at, schedule_items, list_documents]


def ask(question: str, history: list[dict] | None = None) -> dict:
    """Answer one question; `history` is [{"role": "user"|"model", "text": ...}] of the earlier turns."""
    from google.genai import types
    ok, why = llm.available()
    if not ok:
        return {"answer": f"The assistant is not available: {why}", "tools": [], "finding_ids": []}
    s = llm.settings()
    if s["provider"] != "gemini":
        return {"answer": "The chat assistant needs a model with tool calling (Gemini provider).", "tools": [],
                "finding_ids": []}
    client = llm.client()
    contents = [types.Content(role=h["role"], parts=[types.Part(text=h["text"])]) for h in (history or [])[-8:]]
    contents.append(types.Content(role="user", parts=[types.Part(text=question)]))
    cfg = types.GenerateContentConfig(
        system_instruction=SYSTEM.format(project=project.project().get("name")), temperature=0, tools=TOOLS,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(maximum_remote_calls=8))
    last = None
    for model in [s["model"]] + [m for m in (s.get("fallback") or []) if not m.startswith("gemma")]:
        try:
            resp = client.models.generate_content(model=model, contents=contents, config=cfg)
            break
        except Exception as exc:  # quota or overload: try the next model
            last = exc
    else:
        return {"answer": f"The model could not answer: {str(last)[:200]}", "tools": [], "finding_ids": []}
    calls = []
    for c in resp.automatic_function_calling_history or []:
        for part in c.parts or []:
            if part.function_call:
                calls.append({"name": part.function_call.name, "args": dict(part.function_call.args or {})})
    answer = resp.text or "(no answer)"
    ids = sorted(set(re.findall(r"\bF\d{3}\b", answer)))
    return {"answer": answer, "tools": calls, "finding_ids": ids, "model": model}


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "What are the critical findings?"
    r = ask(q)
    print(r["answer"])
    print("\ntools used:", r["tools"])
