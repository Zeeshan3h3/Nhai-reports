"""Check the consultant's compliance statement against the re-run on the revised DPR.

1. The AI reads the statement and maps each reply to a finding of the previous revision (the baseline), as
   fixed / disagree (with a justification) / clarified.
2. A claimed fix is verified by the rules, not by the AI: if the re-run on the revised DPR still raises the same
   finding (same check and title) the fix is NOT verified; if the finding is gone it is verified.
3. A disagreement is weighed by the AI against the finding's rule and evidence: acceptable / not acceptable /
   needs engineer, with a reason.
4. Baseline findings the statement does not mention are listed as not addressed.

    python src/compliance.py docs/sample_compliance_statement.txt
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FINDINGS = ROOT / "out" / "findings" / "findings_final.json"
BASELINE = ROOT / "out" / "findings" / "baseline.json"
RESULT = ROOT / "out" / "ai" / "compliance.json"

PARSE_SYSTEM = """You read a consultant's compliance statement replying to NHAI's observations on a DPR.
Map every reply to the observation it answers, using the observation list given (ids like F012; the consultant may
quote the id, the observation number, the chainage or the subject). For each reply give:
  finding_id  the id it answers ("" if you cannot tell),
  response    fixed (the consultant says the DPR was corrected) | disagree (the consultant says the observation is
              wrong or justified as is) | clarified (an explanation without a change or a disagreement),
  claim       the consultant's words in short (what was changed, or the justification).
Do not invent replies; one entry per reply in the statement."""

PARSE_SCHEMA = {
    "type": "object",
    "properties": {"replies": {"type": "array", "items": {"type": "object", "properties": {
        "finding_id": {"type": "string"},
        "response": {"type": "string", "enum": ["fixed", "disagree", "clarified"]},
        "claim": {"type": "string"}}, "required": ["finding_id", "response", "claim"]}}},
    "required": ["replies"],
}

JUDGE_SYSTEM = """You are a senior NHAI highway engineer. A consultant disagrees with a DPR review observation.
Weigh the consultant's justification against the observation's rule and evidence. Use only what is given.
  accept          the justification is technically valid (e.g. a relaxation that the contract or code permits)
  reject          the justification does not answer the observation or contradicts the rule
  needs_engineer  it depends on facts or judgement not in the text
Give a one or two sentence reason."""

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"assessment": {"type": "string", "enum": ["accept", "reject", "needs_engineer"]},
                   "reason": {"type": "string"}},
    "required": ["assessment", "reason"],
}


def key(f: dict) -> str:
    return f"{f['check']}|{f['title']}"


def check_statement(text: str) -> dict:
    current = json.loads(FINDINGS.read_text(encoding="utf-8"))
    base_is_baseline = BASELINE.exists()
    baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if base_is_baseline else current
    by_id = {f["finding_id"]: f for f in baseline}
    still = {key(f): f for f in current}

    listing = "\n".join(f"{f['finding_id']} | Ch. {f.get('chainage') or '-'} | {f['title']}" for f in baseline)
    parsed = llm.ask_json(PARSE_SYSTEM, f"OBSERVATIONS:\n{listing}\n\nCOMPLIANCE STATEMENT:\n{text}", PARSE_SCHEMA,
                          thinking="medium")

    rows, answered = [], set()
    for r in parsed["replies"]:
        f = by_id.get(r["finding_id"].strip().upper())
        row = {"finding_id": r["finding_id"], "response": r["response"], "claim": r["claim"],
               "title": f["title"] if f else "(no matching observation)", "severity": f["severity"] if f else ""}
        if f:
            answered.add(f["finding_id"])
            now = still.get(key(f))
            if r["response"] == "fixed":
                row["status"] = "not_verified" if now else "verified"
                row["why"] = (f"The re-run still raises this finding (now {now['finding_id']})." if now
                              else "The re-run on the revised DPR no longer raises this finding.")
            elif r["response"] == "disagree":
                ev = "; ".join(f"{e['doc']} p.{e.get('page')}: {e.get('value', '')}" for e in f.get("evidence", []))
                j = llm.ask_json(JUDGE_SYSTEM, f"OBSERVATION {f['finding_id']}: {f['title']}\nDetail: {f.get('detail')}\n"
                                 f"Rule: {f.get('rule')}\nEvidence: {ev}\n\nCONSULTANT'S JUSTIFICATION: {r['claim']}",
                                 JUDGE_SCHEMA, thinking="medium")
                row["status"] = {"accept": "justified", "reject": "not_justified"}.get(j["assessment"], "needs_engineer")
                row["why"] = j["reason"]
            else:
                row["status"] = "open" if now else "verified"
                row["why"] = ("An explanation only; the re-run still raises the finding." if now
                              else "The finding no longer appears in the re-run.")
        else:
            row["status"], row["why"] = "unmatched", "The reply could not be matched to an observation."
        rows.append(row)

    missing = [{"finding_id": f["finding_id"], "severity": f["severity"], "title": f["title"],
                "still_raised": key(f) in still}
               for f in baseline if f["finding_id"] not in answered and f["severity"] in ("Critical", "Major")]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    result = {"checked": time.strftime("%Y-%m-%d %H:%M"), "against": "baseline" if base_is_baseline else "current run",
              "replies": rows, "counts": counts, "not_addressed": missing}
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


if __name__ == "__main__":
    path = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "docs" / "sample_compliance_statement.txt")
    res = check_statement(path.read_text(encoding="utf-8"))
    for r in res["replies"]:
        print(f"{r['finding_id']:>5}  {r['response']:<9} {r['status']:<14} {r['why'][:100]}")
    print(res["counts"], f"| Critical/Major not addressed: {len(res['not_addressed'])}")
