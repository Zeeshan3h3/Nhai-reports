"""AI reasoning over the rule findings: a second opinion on every finding, letter wording, and an executive summary.

The rules stay the source of findings. For each finding the model gets the rule, the checker's observation and the
raw source text around every piece of evidence (the table rows of the PDF page, the labels around a drawing symbol,
the Excel row with its header), and answers:
    opinion       likely_true | likely_false | needs_engineer
    confidence    0..1
    reason        why, in one or two sentences, pointing at the evidence
    check_next    what the officer should look at to decide
    letter_text   the finding in formal letter wording to the consultant (empty if likely false)
Letter wording that contains a number not present in the evidence is rejected (llm.invented_numbers).

Outputs (out/ai/):  opinions.json  (keyed like verdicts: check|title)   summary.json   status.json

    python src/ai_review.py                 every finding, then the summary
    python src/ai_review.py --limit 5       a trial on the first 5 findings
    python src/ai_review.py --ids F001,F020 only these
    python src/ai_review.py --summary       only the executive summary (uses the opinions already made)
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm  # noqa: E402
import project  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out" / "ai"
FINDINGS = ROOT / "out" / "findings" / "findings_final.json"
OPINIONS = OUT / "opinions.json"
SUMMARY = OUT / "summary.json"
STATUS = OUT / "status.json"
MAX_CTX = 1800

SYSTEM = """You are a senior highway engineer at NHAI reviewing a Detailed Project Report (DPR) for a 4-laning project.
A rule-based checker read the DPR documents by machine and raised a finding. Your job is to give the reviewing officer
a second opinion: is this a genuine defect in the DPR, or an artefact of machine reading / wording?

How to judge:
- Use ONLY the finding and the source text given. Do not assume facts that are not in it.
- likely_true: the source text shows the documents really disagree or a code limit is really broken.
- likely_false: the difference is wording, abbreviation, units, or a reading artefact, and the documents actually
  describe the same thing (or the rule does not apply).
- needs_engineer: the text given is not enough to decide, or it is an engineering judgement call.
Domain knowledge:
- "Design chainage" (new alignment) and "existing chainage" (old road) differ where the road is realigned; one
  structure can carry both.
- On drawings, an existing structure marked DISMANTLE with a structure marked NEW CONS. in its place is what the
  schedules call a "reconstruction".
- Abbreviations: B.C box culvert, P.C pipe culvert, VUP/LVUP/SVUP/PUP underpasses, MNB minor bridge, MJB major bridge,
  HCR horizontal curve report, TCS typical cross-section, ROW right of way, LHS/RHS left/right hand side,
  BC/DBM/WMM/GSB bituminous and granular pavement layers, PQC/DLC concrete pavement layers, BOQ bill of quantities.
- Schedules A (existing features), B (works to be done), C (project facilities), D (specifications) are contract
  schedules; they must agree with the drawings, the curve report and the cost estimate.
- Machine reading can merge table cells or shift columns; if the source row clearly says something other than what
  the finding claims, that is likely_false.
Writing:
- reason: one or two plain sentences that point at the evidence.
- check_next: one short instruction to the officer (which document, page or row to look at).
- letter_text: one to three formal sentences to the consultant, in the style "It is observed that ... The Consultant
  is requested to ...". Use only numbers and chainages that appear in the input. Empty string if likely_false."""

SCHEMA = {
    "type": "object",
    "properties": {
        "opinion": {"type": "string", "enum": ["likely_true", "likely_false", "needs_engineer"]},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
        "check_next": {"type": "string"},
        "letter_text": {"type": "string"},
    },
    "required": ["opinion", "confidence", "reason", "check_next", "letter_text"],
}


def key(f: dict) -> str:
    return f"{f['check']}|{f['title']}"


# ------------------------------------------------------------------ source text around the evidence

_lock = threading.Lock()


@lru_cache(maxsize=None)
def _pdf(code: str):
    import pymupdf
    return pymupdf.open(project.path(code))


@lru_cache(maxsize=None)
def _workbook(code: str):
    import openpyxl
    return openpyxl.load_workbook(project.path(code), read_only=True, data_only=True)


def _clip_text(page, rect) -> str:
    import pymupdf
    r = pymupdf.Rect(rect) & page.rect
    text = page.get_text("text", clip=r) if not r.is_empty else ""
    if not text.strip() and page.rotation:  # bbox stored in unrotated coordinates
        r2 = (pymupdf.Rect(rect) * page.rotation_matrix) & page.rect
        text = page.get_text("text", clip=r2) if not r2.is_empty else ""
    return text


def _squash(text: str) -> str:
    lines = [" ".join(ln.split()) for ln in text.splitlines()]
    text = " | ".join(ln for ln in lines if ln)
    return text if len(text) <= MAX_CTX else text[:500] + " … " + text[-(MAX_CTX - 500):]


def _pdf_context(e: dict) -> str:
    code, page_no = e["doc"], int(e.get("page") or 0)
    with _lock:
        doc = _pdf(code)
        if not 1 <= page_no <= doc.page_count:
            return ""
        page = doc[page_no - 1]
        bbox = e.get("bbox")
        if bbox:
            x0, y0, x1, y1 = bbox
            if max(page.rect.width, page.rect.height) > 1500:  # drawing sheet: the labels around the symbol
                text = _clip_text(page, (x0 - 260, y0 - 260, x1 + 260, y1 + 260))
            else:  # schedule / report page: the table rows above (headings) and the row itself
                text = _clip_text(page, (0, y0 - 300, page.rect.width, y1 + 40))
        else:
            text = page.get_text("text")
            if e.get("search"):
                i = text.find(e["search"])
                text = text[max(0, i - 300): i + 1200] if i >= 0 else text
    return _squash(text)


def _xlsx_context(e: dict) -> str:
    item = str(e.get("item_id") or "")
    if "!" not in item:
        return ""
    sheet, row = item.split("!", 1)
    if not row.isdigit():
        return ""
    row = int(row)
    with _lock:
        wb = _workbook(e["doc"])
        ws = next((w for w in wb.worksheets if w.title.strip() == sheet.strip()), None)
        if ws is None:
            return ""
        top = [[c for c in r] for r in ws.iter_rows(min_row=1, max_row=12, values_only=True)]
        target = next(ws.iter_rows(min_row=row, max_row=row, values_only=True), ())
    header = max(top, key=lambda r: sum(isinstance(c, str) for c in r), default=())
    cells = [f"{h}={v}" if h else str(v) for h, v in zip(list(header) + [None] * len(target), target) if v not in (None, "")]
    return _squash(f"sheet {sheet}, row {row}: " + "; ".join(cells))


def _slide_context(e: dict) -> str:
    from pptx import Presentation
    n = int(e.get("page") or 0)
    with _lock:
        prs = Presentation(project.path(e["doc"]))
        if not 1 <= n <= len(prs.slides):
            return ""
        slide = prs.slides[n - 1]
        text = "\n".join(sh.text_frame.text for sh in slide.shapes if sh.has_text_frame)
    return _squash(text)


def evidence_context(e: dict) -> str:
    try:
        p = project.path(e["doc"])
        if not p.exists():
            return ""
        suffix = p.suffix.lower()
        if suffix == ".pdf":
            return _pdf_context(e)
        if suffix in (".xlsx", ".xlsm"):
            return _xlsx_context(e)
        if suffix == ".pptx":
            return _slide_context(e)
    except Exception as exc:  # a context we cannot read is reported, not fatal
        return f"(source text not available: {type(exc).__name__})"
    return ""


@lru_cache(maxsize=1)
def check_notes() -> dict:
    """config/ai_notes.yaml: how each check works, for the checks whose method the model cannot see."""
    import yaml
    path = ROOT / "config" / "ai_notes.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def build_prompt(f: dict, names: dict) -> tuple[str, str]:
    parts = [f"FINDING {f['finding_id']} ({f['severity']}, {f['family']}, checker confidence {f.get('confidence')})",
             f"Title: {f['title']}", f"Checker's detail: {f.get('detail', '')}", f"Rule: {f.get('rule', '')}",
             f"Suggested action: {f.get('suggested_action', '')}"]
    note = check_notes().get(f["check"])
    if note:
        parts.append(f"How this check works: {' '.join(note.split())}")
    parts.append("")
    for n, e in enumerate(f.get("evidence", []), 1):
        doc = names.get(e["doc"], e["doc"])
        where = f"sheet {e.get('section')}, row {e.get('page')}" if e.get("xlsx") else f"page {e.get('page')}"
        parts.append(f"EVIDENCE {n}: {doc}, {where}, {e.get('chainage', '')}; checker read: {e.get('value', '')}")
        ctx = evidence_context(e)
        parts.append(f"Source text around it: {ctx}" if ctx else "Source text around it: (none extracted)")
        parts.append("")
    prompt = "\n".join(parts)
    return prompt, prompt


# ------------------------------------------------------------------ run

def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _atomic_write(path: Path, text: str) -> None:
    """Write via a temporary file so the web app never reads a half-written file."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    for _ in range(5):
        try:
            tmp.replace(path)
            return
        except PermissionError:  # Windows: the reader has it open for a moment
            time.sleep(0.2)


def _status(**kw) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    _atomic_write(STATUS, json.dumps({**kw, "updated": time.strftime("%H:%M:%S")}))


def review(findings: list[dict], workers: int = 4) -> dict:
    names = {d["code"]: d["name"].split(" - ")[0] for d in project.documents()}
    opinions = _load(OPINIONS)
    s = llm.settings()
    done, failed = 0, 0
    _status(state="running", done=0, total=len(findings), failed=0)

    def one(f):
        prompt, source = build_prompt(f, names)
        ans = llm.ask_json(SYSTEM, prompt, SCHEMA, thinking="medium")
        guard = {}
        bad = llm.invented_numbers(ans.get("letter_text", ""), source)
        if bad:
            guard["letter_rejected"] = bad
            ans["letter_text"] = ""
        bad = llm.invented_numbers(ans.get("reason", ""), source)
        if bad:
            guard["reason_unverified_numbers"] = bad
        ans["confidence"] = max(0.0, min(1.0, float(ans.get("confidence") or 0)))
        used = ans.pop("_model", None) or (s["model"] if s["provider"] == "gemini" else s["ollama_model"])
        return {**ans, "finding_id": f["finding_id"], "model": used, "guard": guard}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(one, f): f for f in findings}
        for fut in as_completed(futs):
            f = futs[fut]
            try:
                opinions[key(f)] = fut.result()
                done += 1
                o = opinions[key(f)]
                print(f"{f['finding_id']:>5}  {o['opinion']:<15} {o['confidence']:.2f}  {o['reason'][:90]}", flush=True)
            except llm.LLMError as exc:
                failed += 1
                print(f"{f['finding_id']:>5}  FAILED: {exc}", flush=True)
                if isinstance(exc, llm.QuotaError) or "key" in str(exc).lower() or "PERMISSION" in str(exc):
                    _status(state="error", done=done, total=len(findings), failed=failed, error=str(exc)[:200])
                    pool.shutdown(cancel_futures=True)
                    raise
            _atomic_write(OPINIONS, json.dumps(opinions, ensure_ascii=False, indent=1))
            _status(state="running", done=done, total=len(findings), failed=failed)
    _status(state="done", done=done, total=len(findings), failed=failed)
    return opinions


SUMMARY_SYSTEM = """You are a senior NHAI highway engineer writing the executive summary of an automated DPR review for
the Project Director. You get every finding (id, severity, family, title) with the AI second opinion on it.
Group findings that share a root cause (for example several sub-standard curves in one stretch, or one document
that disagrees with another in many places). Prefer findings rated likely_true; leave out likely_false ones.
Use only facts, numbers and chainages present in the input. Refer to findings by their ids. Be concise and concrete."""

SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "overview": {"type": "string"},
        "themes": {"type": "array", "items": {"type": "object", "properties": {
            "theme": {"type": "string"}, "finding_ids": {"type": "array", "items": {"type": "string"}},
            "root_cause": {"type": "string"}, "ask_consultant": {"type": "string"}},
            "required": ["theme", "finding_ids", "root_cause", "ask_consultant"]}},
        "top_risks": {"type": "array", "items": {"type": "object", "properties": {
            "finding_ids": {"type": "array", "items": {"type": "string"}}, "why": {"type": "string"}},
            "required": ["finding_ids", "why"]}},
    },
    "required": ["headline", "overview", "themes", "top_risks"],
}


def summarise(findings: list[dict]) -> dict:
    opinions = _load(OPINIONS)
    lines = []
    for f in findings:
        o = opinions.get(key(f), {})
        lines.append(f"{f['finding_id']} | {f['severity']} | {f['family']} | {f['title']} | AI: {o.get('opinion', 'n/a')}"
                     + (f" ({o['reason']})" if o.get("reason") else ""))
    prompt = f"Project: {project.project().get('name')}\nFindings ({len(findings)}):\n" + "\n".join(lines)
    ans = llm.ask_json(SUMMARY_SYSTEM, prompt, SUMMARY_SCHEMA, thinking="high")
    ids = {f["finding_id"] for f in findings}
    for group in ans["themes"] + ans["top_risks"]:
        group["finding_ids"] = [i for i in group["finding_ids"] if i in ids]
    text = json.dumps(ans, ensure_ascii=False)
    ans["guard"] = {"unverified_numbers": llm.invented_numbers(text, prompt)}
    ans["model"] = ans.pop("_model", None) or llm.settings()["model"]
    ans["made"] = time.strftime("%Y-%m-%d %H:%M")
    _atomic_write(SUMMARY, json.dumps(ans, ensure_ascii=False, indent=1))
    return ans


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    ap.add_argument("--ids")
    ap.add_argument("--summary", action="store_true", help="only the executive summary")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--redo", action="store_true", help="also findings that already have an opinion")
    ap.add_argument("--checks", help="only findings of these checks (comma-separated), e.g. after adding a note")
    a = ap.parse_args()
    ok, why = llm.available()
    if not ok:
        sys.exit(f"AI not available: {why}")
    print(f"AI: {why}")
    findings = json.loads(FINDINGS.read_text(encoding="utf-8"))
    if not a.summary:
        todo = findings
        if a.ids:
            want = set(a.ids.split(","))
            todo = [f for f in findings if f["finding_id"] in want]
        if a.checks:
            want = set(a.checks.split(","))
            todo = [f for f in todo if f["check"] in want]
        if not a.redo:
            have = _load(OPINIONS)
            todo = [f for f in todo if key(f) not in have]
        if a.limit:
            todo = todo[: a.limit]
        print(f"{len(todo)} findings to review")
        review(todo, workers=a.workers)
    if a.summary or not (a.ids or a.limit or a.checks):
        s = summarise(findings)
        print("\n" + s["headline"])


if __name__ == "__main__":
    main()
