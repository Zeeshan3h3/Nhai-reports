"""Stage G: web review app (FastAPI backend + a static, no-build frontend in web/).

Run locally:   uvicorn src.web:app --port 8000        then open http://localhost:8000
Deploy:        docker build -t dpr-checker . && docker run -p 8000:8000 dpr-checker

The browser loads all findings once (one JSON request) and filters, sorts and draws the strip map itself, so
every click is instant. The server only:
  - serves the findings, evidence crops and full source pages (rendered on demand, cached)
  - saves officer verdicts to out/findings/verdicts.csv (the same file evaluate.py reads)
  - exports the confirmed findings (Excel) and the observation letter (Word)
  - keeps a baseline run and compares the current findings with it (revision compare)
  - runs the pipeline in the background on request (intake)
"""
from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
import project  # noqa: E402
import db  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
FINDINGS = OUT / "findings" / "findings_final.json"
VERDICTS = OUT / "findings" / "verdicts.csv"
BASELINE = OUT / "findings" / "baseline.json"
PAGES = OUT / "pages"
WEB = ROOT / "web"
VERDICT_LABELS = {"true": "✅ True", "false": "❌ False", "unsure": "❓ Unsure"}  # as evaluate.py reads them
FIELDS = ["finding_id", "verdict", "remarks", "updated", "check", "title"]
PIPELINE = [("Read schedules", "src/reader.py"), ("Build items", "src/items.py"), ("Link", "src/linker.py"),
            ("Run checks", "src/checks.py"), ("Evidence and Excel", "src/report.py")]

app = FastAPI(title="DPR Checker", docs_url="/api/docs")
_lock = threading.Lock()
_run = {"state": "idle", "step": "", "log": [], "started": None, "finished": None}


# ------------------------------------------------------------------ data


def findings() -> list[dict]:
    if not FINDINGS.exists():
        return []
    return json.loads(FINDINGS.read_text(encoding="utf-8"))


def key(f: dict) -> str:
    """Stable identity of a finding across runs (finding ids are renumbered every run)."""
    return f"{f['check']}|{f['title']}"


def verdicts() -> dict[str, dict]:
    """Verdicts from the database, keyed by check|title, with the labels the rest of the app expects."""
    return {k: {**r, "verdict": VERDICT_LABELS[r["verdict"]]} for k, r in db.get_verdicts().items()}


def export_csv() -> None:
    """Keep out/findings/verdicts.csv in step with the database (evaluate.py reads the CSV)."""
    current = {key(f): f["finding_id"] for f in findings()}
    with _lock, open(VERDICTS, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for k, r in db.get_verdicts().items():
            w.writerow({"finding_id": current.get(k, r["finding_id"]), "verdict": VERDICT_LABELS[r["verdict"]],
                        "remarks": r["remarks"], "updated": r["updated"], "check": r["check_name"], "title": r["title"]})


def reviewer(request: Request) -> str:
    """Who is reviewing: the name saved in the browser (no password yet)."""
    return unquote(request.cookies.get("reviewer", "")).strip() or "unknown"


AI_DIR = OUT / "ai"


def ai_opinions() -> dict[str, dict]:
    path = AI_DIR / "opinions.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def doc_names() -> dict[str, str]:
    return {d["code"]: d["name"].split(" - ")[0] for d in project.documents()}


# ------------------------------------------------------------------ API

@app.get("/api/project")
def get_project():
    p = project.project()
    return {"name": p["name"], "documents": project.documents(),
            "findings_updated": datetime.fromtimestamp(FINDINGS.stat().st_mtime).isoformat(timespec="minutes")
            if FINDINGS.exists() else None}


@app.get("/api/findings")
def get_findings():
    v, ai = verdicts(), ai_opinions()
    out = []
    for f in findings():
        r = v.get(key(f), {})
        verdict = next((k for k, lab in VERDICT_LABELS.items() if lab == r.get("verdict")), "")
        out.append({**f, "key": key(f), "verdict": verdict, "remarks": r.get("remarks", ""), "ai": ai.get(key(f))})
    return {"findings": out, "docs": doc_names()}


class Verdict(BaseModel):
    verdict: str  # true | false | unsure | "" (clear)
    remarks: str = ""


@app.put("/api/verdicts/{finding_id}")
def put_verdict(finding_id: str, body: Verdict, request: Request):
    f = next((f for f in findings() if f["finding_id"] == finding_id), None)
    if f is None:
        raise HTTPException(404, "no such finding")
    if body.verdict not in ("", *VERDICT_LABELS):
        raise HTTPException(422, "verdict must be true, false, unsure or empty")
    db.set_verdict(key(f), finding_id, body.verdict, body.remarks, reviewer(request))
    export_csv()
    return {"ok": True}


@app.get("/crops/{name}")
def crop(name: str):
    p = OUT / "crops" / Path(name).name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "max-age=3600"})


@app.get("/api/page/{code}/{page}.png")
def source_page(code: str, page: int):
    """A whole page of a PDF source, rendered once and cached (the 'open the page' view)."""
    import pymupdf
    try:
        src = project.path(code)
    except KeyError:
        raise HTTPException(404, "unknown document")
    if src.suffix.lower() != ".pdf" or not src.exists():
        raise HTTPException(404, "not a PDF source")
    out = PAGES / f"{code}_{page}.png"
    if not out.exists():
        PAGES.mkdir(parents=True, exist_ok=True)
        with pymupdf.open(src) as doc:
            if not 1 <= page <= doc.page_count:
                raise HTTPException(404, "no such page")
            pg = doc[page - 1]
            zoom = min(2.0, 2400 / max(pg.rect.width, pg.rect.height))
            pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).save(out)
    return FileResponse(out, headers={"Cache-Control": "max-age=86400"})


@app.get("/api/export.xlsx")
def export_xlsx(request: Request, scope: str = "true"):
    """Findings as an Excel observation list: scope=true (confirmed only) or all."""
    db.log(reviewer(request), "excel_exported", details={"scope": scope})
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    rows = [f for f in get_findings()["findings"] if scope == "all" or f["verdict"] == "true"]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Observations"
    head = ["No.", "ID", "Severity", "Chainage", "Observation", "Evidence", "Requirement", "Action", "Verdict", "Remarks"]
    ws.append(head)
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F")
    for n, f in enumerate(rows, 1):
        ev = "; ".join(f"{doc_names().get(e['doc'], e['doc'])} " + (f"sheet {e['section']} row {e['page']}" if e.get("xlsx")
                       else f"p. {e['page']}") + (f" ({e['value']})" if e.get("value") else "") for e in f["evidence"])
        ws.append([n, f["finding_id"], f["severity"], chainage(f["chainage"]), f"{f['title']}. {f['detail']}", ev,
                   f["rule"], f["suggested_action"], f["verdict"], f["remarks"]])
    for col, width in zip("ABCDEFGHIJ", (5, 7, 10, 11, 70, 45, 45, 40, 9, 30)):
        ws.column_dimensions[col].width = width
    for r in ws.iter_rows(min_row=2):
        for c in r:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="DPR_observations_{scope}.xlsx"'})


LETTER_INTRO = ("The DPR submitted for the above project has been reviewed. The observations below were found by "
                "cross-checking the schedules, drawings, reports, curve data and cost estimate against each other and "
                "against the applicable IRC/MoRTH provisions. The consultant is requested to address each observation "
                "and resubmit, quoting the observation number in the compliance statement.")


def letter_content(scope: str = "true") -> dict:
    """The observation letter as data (used by the preview and the Word file): confirmed findings, or all."""
    rows = [f for f in get_findings()["findings"] if scope == "all" or f["verdict"] == "true"]
    groups, n = [], 0
    for sev in ("Critical", "Major", "Minor", "Advisory"):
        items = []
        for f in (f for f in rows if f["severity"] == sev):
            n += 1
            ai_text = (f.get("ai") or {}).get("letter_text")
            where = "; ".join(f"{doc_names().get(e['doc'], e['doc'])}, " + (f"sheet {e['section']} row {e['page']}"
                              if e.get("xlsx") else f"page {e['page']}") for e in f["evidence"])
            items.append({"no": n, "finding_id": f["finding_id"], "title": f["title"], "text": ai_text or f["detail"],
                          "wording": "AI" if ai_text else "rule", "reference": where, "requirement": f["rule"],
                          "action": f["suggested_action"]})
        if items:
            groups.append({"severity": sev, "items": items})
    return {"title": f"Observations on the Detailed Project Report – {project.project()['name']}",
            "date": f"{date.today():%d %B %Y}", "intro": LETTER_INTRO, "groups": groups, "count": n, "scope": scope}


@app.get("/api/letter")
def letter_preview(scope: str = "true"):
    return letter_content(scope)


@app.get("/api/letter.docx")
def letter(request: Request, scope: str = "true"):
    """Observation letter to the consultant (Word), grouped by severity."""
    db.log(reviewer(request), "letter_downloaded", details={"scope": scope})
    from docx import Document
    from docx.shared import Pt
    c = letter_content(scope)
    doc = Document()
    doc.styles["Normal"].font.name, doc.styles["Normal"].font.size = "Calibri", Pt(10.5)
    doc.add_heading(c["title"], 1)
    doc.add_paragraph(f"Date: {c['date']}")
    doc.add_paragraph(c["intro"])
    for g in c["groups"]:
        doc.add_heading(f"{g['severity']} observations ({len(g['items'])})", 2)
        for it in g["items"]:
            p = doc.add_paragraph(style="List Number")
            p.add_run(f"[{it['finding_id']}] {it['title']}. ").bold = True
            p.add_run(it["text"])
            doc.add_paragraph(f"Reference: {it['reference']}. Requirement: {it['requirement']}. Action: {it['action']}")
    if not c["count"]:
        doc.add_paragraph("No observations have been confirmed yet.")
    doc.add_paragraph("\nReviewing officer")
    buf = io.BytesIO()
    doc.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": 'attachment; filename="DPR_observation_letter.docx"'})


@app.post("/api/baseline")
def set_baseline(request: Request):
    """Remember the current findings as the previous revision."""
    if not FINDINGS.exists():
        raise HTTPException(404, "no findings yet")
    shutil.copyfile(FINDINGS, BASELINE)
    db.log(reviewer(request), "baseline_saved", details={"findings": len(findings())})
    return {"ok": True, "saved": datetime.now().isoformat(timespec="minutes")}


@app.get("/api/compare")
def compare():
    """Findings new in this run, resolved since the baseline, and still open."""
    if not BASELINE.exists():
        return {"baseline": None}
    old = {key(f): f for f in json.loads(BASELINE.read_text(encoding="utf-8"))}
    new = {key(f): f for f in findings()}
    pick = lambda d, keys: [{k2: d[k][k2] for k2 in ("finding_id", "severity", "title", "chainage")} for k in keys]
    return {"baseline": datetime.fromtimestamp(BASELINE.stat().st_mtime).isoformat(timespec="minutes"),
            "new": pick(new, [k for k in new if k not in old]),
            "resolved": pick(old, [k for k in old if k not in new]),
            "open": len([k for k in new if k in old])}


def _pipeline():
    _run.update(state="running", log=[], started=time.time(), finished=None)
    for name, script in PIPELINE:
        _run["step"] = name
        t = time.perf_counter()
        r = subprocess.run([sys.executable, script], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
        tail = (r.stdout.strip().splitlines() or [""])[-1]
        _run["log"].append({"step": name, "seconds": round(time.perf_counter() - t, 1), "ok": r.returncode == 0,
                            "output": tail if r.returncode == 0 else r.stderr.strip()[-600:]})
        if r.returncode:
            db.log("system", "pipeline_finished", target=name, new="failed")
            _run.update(state="failed", finished=time.time())
            return
    db.log("system", "pipeline_finished", new="done")
    _run.update(state="done", step="", finished=time.time())


@app.get("/api/audit")
def audit(limit: int = 300):
    return db.history(limit)


@app.get("/api/memory")
def review_memory():
    return db.memory()


@app.post("/api/run")
def run_pipeline(request: Request):
    if _run["state"] == "running":
        raise HTTPException(409, "already running")
    db.log(reviewer(request), "pipeline_started")
    threading.Thread(target=_pipeline, daemon=True).start()
    return {"ok": True}


@app.get("/api/run")
def run_status():
    return _run


# ------------------------------------------------------------------ AI reasoning layer (src/ai_review.py)

_ai_run = {"state": "idle", "log": []}


def _ai_pipeline(summary_only: bool):
    _ai_run.update(state="running", log=[], started=time.time())
    args = [sys.executable, "src/ai_review.py"] + (["--summary"] if summary_only else [])
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    _ai_run.update(state="done" if r.returncode == 0 else "failed", finished=time.time(),
                   error="" if r.returncode == 0 else (r.stderr.strip() or r.stdout.strip())[-600:])


@app.get("/api/ai/status")
def ai_status():
    import llm
    ok, why = llm.available()
    path = AI_DIR / "status.json"
    progress = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {"available": ok, "engine": why, "run": _ai_run, "progress": progress,
            "opinions": len(ai_opinions()), "summary": (AI_DIR / "summary.json").exists()}


@app.post("/api/ai/run")
def ai_run(request: Request, summary_only: bool = False):
    import llm
    ok, why = llm.available()
    if not ok:
        raise HTTPException(400, why)
    if _ai_run["state"] == "running":
        raise HTTPException(409, "already running")
    db.log(reviewer(request), "ai_review_started", details={"summary_only": summary_only})
    threading.Thread(target=_ai_pipeline, args=(summary_only,), daemon=True).start()
    return {"ok": True}


@app.get("/api/ai/summary")
def ai_summary():
    path = AI_DIR / "summary.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


class Statement(BaseModel):
    text: str


@app.post("/api/compliance")
def compliance_check(body: Statement, request: Request):
    """Map the consultant's replies to findings, verify claimed fixes by the re-run, weigh disagreements (AI)."""
    import compliance
    import llm
    ok, why = llm.available()
    if not ok:
        raise HTTPException(400, why)
    if not body.text.strip():
        raise HTTPException(422, "empty statement")
    res = compliance.check_statement(body.text)
    db.log(reviewer(request), "compliance_checked", details=res["counts"])
    return res


@app.get("/api/compliance")
def compliance_last():
    path = AI_DIR / "compliance.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


@app.get("/api/compliance/sample")
def compliance_sample():
    path = ROOT / "docs" / "sample_compliance_statement.txt"
    return {"text": path.read_text(encoding="utf-8") if path.exists() else ""}


class ChatTurn(BaseModel):
    question: str
    history: list[dict] = []


@app.post("/api/chat")
def chat(body: ChatTurn):
    """Ask the DPR: the assistant answers from the review data through tools (src/assistant.py)."""
    import assistant
    if not body.question.strip():
        raise HTTPException(422, "empty question")
    return assistant.ask(body.question.strip(), body.history)


def chainage(m) -> str:
    return "" if m is None else f"{int(m // 1000)}+{int(round(m % 1000)):03d}"


# ------------------------------------------------------------------ frontend

@app.get("/", response_class=HTMLResponse)
def index():
    """The page, with ?v=<file time> on the script and stylesheet so browsers fetch them again after an update."""
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "style.css"):
        html = html.replace(f"/static/{name}", f"/static/{name}?v={int((WEB / name).stat().st_mtime)}")
    return html


app.mount("/static", StaticFiles(directory=WEB), name="static")
