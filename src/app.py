"""Phase 6: review screen for the DPR findings.

Run:  streamlit run src/app.py

Shows every finding on a chainage strip of the road, with filters, a findings
table, and a detail panel with the highlighted PDF evidence. The officer marks
each finding True / False / Unsure; verdicts are saved to
out/findings/verdicts.csv and the accepted findings can be exported as the
observation list.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
FINDINGS = ROOT / "out" / "findings" / "findings_final.json"
VERDICTS = ROOT / "out" / "findings" / "verdicts.csv"
SEVERITIES = ["Critical", "Major", "Minor", "Advisory"]
SEV_COLOURS = ["#C0392B", "#E67E22", "#D4AC0D", "#2E86C1"]
VERDICT_CHOICES = ["Not reviewed", "✅ True", "❌ False", "❓ Unsure"]
DOC_NAMES = {"schA": "Schedule A", "schB": "Schedule B", "schC": "Schedule C", "schD": "Schedule D",
             "tcsS": "TCS Schedule", "curveXL": "Curve report (Excel)", "costXL": "Cost estimate (Excel)", "ppDWG": "Plan & profile drawing", "tcsDWG": "TCS drawing", "rfDWG": "Road furniture drawing", "patsc": "PATSC slides", "pavRPT": "Pavement design report", "kmz": "Alignment KMZ"}


# ---------------------------------------------------------------- data

@st.cache_data
def load_findings(mtime: float) -> pd.DataFrame:  # mtime busts the cache when the file changes
    rows = json.loads(FINDINGS.read_text(encoding="utf-8"))
    df = pd.DataFrame(rows)
    df["km"] = df["chainage"].apply(lambda m: None if m is None or pd.isna(m) else m / 1000)
    df["where"] = df["evidence"].apply(lambda ev: ", ".join(sorted({DOC_NAMES.get(e["doc"], e["doc"]) for e in ev})))
    return df


def load_verdicts() -> dict[str, dict]:
    if not VERDICTS.exists():
        return {}
    with open(VERDICTS, encoding="utf-8") as f:
        return {r["finding_id"]: r for r in csv.DictReader(f)}


def save_verdict(fid: str, verdict: str, remarks: str) -> None:
    verdicts = load_verdicts()
    verdicts[fid] = {"finding_id": fid, "verdict": verdict, "remarks": remarks,
                     "updated": datetime.now().isoformat(timespec="seconds")}
    with open(VERDICTS, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["finding_id", "verdict", "remarks", "updated"])
        w.writeheader()
        w.writerows(verdicts.values())


def choose_if_changed(source: str, finding_id: str | None) -> None:
    """Open a finding when the map or table selection changes.

    Both widgets keep their selection across reruns, so only a *new* pick
    may change the open finding; otherwise the table would always win.
    """
    key = f"_last_{source}"
    if finding_id and finding_id != st.session_state.get(key):
        st.session_state["selected"] = finding_id
    st.session_state[key] = finding_id


def km_label(m) -> str:
    return "" if m is None or pd.isna(m) else f"{int(m // 1000)}+{int(round(m % 1000)):03d}"


# ---------------------------------------------------------------- page

st.set_page_config(page_title="DPR Checker – review", layout="wide")

if not FINDINGS.exists():
    st.error("No findings yet. Run src/checks.py and src/report.py first.")
    st.stop()

df = load_findings(FINDINGS.stat().st_mtime)
verdicts = load_verdicts()
df["verdict"] = df["finding_id"].map(lambda f: verdicts.get(f, {}).get("verdict", "Not reviewed"))

st.title("DPR review – NH-753B")
st.caption("GJ/MH Border – Sagbara – Dediapada – Netrang, Design Ch. 116+670 to 172+900 · "
           "All findings are machine-generated and must be confirmed by the reviewing officer.")

# ---- headline numbers
cols = st.columns(6)
for col, sev in zip(cols, SEVERITIES):
    col.metric(sev, int((df["severity"] == sev).sum()))
judged = df["verdict"].isin(["✅ True", "❌ False"])
true_n = int((df["verdict"] == "✅ True").sum())
cols[4].metric("Reviewed", f"{int((df['verdict'] != 'Not reviewed').sum())} / {len(df)}")
cols[5].metric("Precision", f"{true_n / judged.sum():.0%}" if judged.any() else "–",
               help="True ÷ (True + False) over the findings reviewed so far")

# ---- filters
with st.sidebar:
    st.header("Filters")
    sev_pick = st.multiselect("Severity", SEVERITIES, default=SEVERITIES)
    fam_pick = st.multiselect("Family", sorted(df["family"].unique()), default=sorted(df["family"].unique()))
    conf_pick = st.multiselect("Confidence", sorted(df["confidence"].unique()), default=sorted(df["confidence"].unique()))
    ver_pick = st.multiselect("Verdict", VERDICT_CHOICES, default=VERDICT_CHOICES)
    km_range = st.slider("Design chainage (km)", 116.0, 173.0, (116.0, 173.0), step=0.5)
    keep_unlocated = st.checkbox("Include findings without a chainage", value=True,
                                 help="Summary counts, numbering, empty pages")

view = df[df["severity"].isin(sev_pick) & df["family"].isin(fam_pick) & df["confidence"].isin(conf_pick)
          & df["verdict"].isin(ver_pick)]
in_range = view["km"].between(*km_range)
view = view[in_range | (view["km"].isna() & keep_unlocated)]

# ---- strip map of the road
st.subheader("Where the findings are")
located = view.dropna(subset=["km"])
if located.empty:
    st.info("No findings with a chainage match the filters.")
else:
    pick = alt.selection_point(name="pick", fields=["finding_id"], on="click")
    strip = alt.Chart(located).mark_circle(size=140, opacity=0.85).encode(
        x=alt.X("km:Q", title="Design chainage (km)", scale=alt.Scale(domain=list(km_range))),
        y=alt.Y("severity:N", sort=SEVERITIES, title=None),
        color=alt.Color("severity:N", scale=alt.Scale(domain=SEVERITIES, range=SEV_COLOURS), legend=None),
        tooltip=["finding_id", "severity", "title"],
    ).add_params(pick).properties(height=170)
    event = st.altair_chart(strip, width="stretch", on_select="rerun", key="strip")
    picked = (event or {}).get("selection", {}).get("pick", []) if isinstance(event, dict) else \
        getattr(getattr(event, "selection", None), "pick", []) or []
    choose_if_changed("map", picked[0]["finding_id"] if picked else None)
    st.caption(f"{len(located)} findings on the road · {int(view['km'].isna().sum())} without a chainage "
               "(listed in the table). Click a dot to open it.")

# ---- findings table
st.subheader(f"Findings ({len(view)})")
table = view[["finding_id", "severity", "confidence", "family", "title", "where", "verdict"]].rename(columns={
    "finding_id": "ID", "severity": "Severity", "confidence": "Confidence", "family": "Family",
    "title": "Finding", "where": "Documents", "verdict": "Verdict"})
sel = st.dataframe(table, hide_index=True, width="stretch", height=320,
                   on_select="rerun", selection_mode="single-row", key="table",
                   column_config={"Finding": st.column_config.TextColumn(width="large")})
rows = sel.selection.rows if sel and hasattr(sel, "selection") else []
choose_if_changed("table", table.iloc[rows[0]]["ID"] if rows else None)

# ---- detail panel
fid = st.session_state.get("selected")
if fid not in set(df["finding_id"]):
    fid = view["finding_id"].iloc[0] if len(view) else None
if fid:
    f = df[df["finding_id"] == fid].iloc[0]
    st.divider()
    head, badge = st.columns([5, 1])
    head.subheader(f"{f['finding_id']} · {f['title']}")
    badge.markdown(f"**{f['severity']}**  \n{f['confidence']} confidence  \n{f['family']}")
    st.write(f["detail"])

    ev_cols = st.columns(len(f["evidence"]))
    for col, e in zip(ev_cols, f["evidence"]):
        with col:
            if e.get("xlsx"):  # spreadsheet evidence: sheet and row instead of a page image
                st.markdown(f"**{DOC_NAMES.get(e['doc'], e['doc'])}**, sheet '{e['section']}'"
                            + (f", row {e['page']}" if e["page"] else "")
                            + (f" · {e['chainage']}" if e.get("chainage") else ""))
                st.code(e.get("value", ""), language=None)
                continue
            st.markdown(f"**{DOC_NAMES.get(e['doc'], e['doc'])}**, page {e['page']}, §{e['section']}"
                        + (f" · {e['chainage']}" if e.get("chainage") else ""))
            crop = ROOT / e["crop"] if e.get("crop") else None
            if crop and crop.exists():
                st.image(str(crop), width="stretch")
            st.caption(f"{e.get('value', '')} · search the PDF for: {e.get('found_by') or '-'}")

    left, right = st.columns(2)
    left.markdown(f"**Requirement**  \n{f['rule']}")
    right.markdown(f"**Suggested action**  \n{f['suggested_action']}")

    current = verdicts.get(fid, {})
    with st.form(f"verdict-{fid}"):
        st.markdown("**Officer verdict**")
        choice = st.radio("Verdict", VERDICT_CHOICES[1:], horizontal=True, label_visibility="collapsed",
                          index=VERDICT_CHOICES[1:].index(current["verdict"]) if current.get("verdict") in VERDICT_CHOICES[1:] else None)
        remarks = st.text_area("Remarks", value=current.get("remarks", ""), height=70)
        if st.form_submit_button("Save verdict", type="primary"):
            if choice is None:
                st.warning("Pick True, False or Unsure first.")
            else:
                save_verdict(fid, choice, remarks)
                st.success(f"Saved: {fid} = {choice}")
                st.rerun()

# ---- export
st.divider()
st.subheader("Export")
accepted = df[df["verdict"] == "✅ True"]
st.write(f"{len(accepted)} finding(s) confirmed as true are ready for the observation list.")
if len(accepted):
    letter = accepted.copy()
    letter["Remarks"] = letter["finding_id"].map(lambda x: verdicts.get(x, {}).get("remarks", ""))
    letter["Evidence"] = letter["evidence"].apply(lambda ev: "; ".join(
        f"{DOC_NAMES.get(e['doc'], e['doc'])} p.{e['page']} §{e['section']} {e.get('chainage', '')}".strip() for e in ev))
    out = letter[["finding_id", "severity", "title", "observation", "Evidence", "rule", "suggested_action", "Remarks"]]
    out.columns = ["ID", "Severity", "Observation", "Details", "Evidence", "Requirement", "Action required", "Officer remarks"]
    buf = io.BytesIO()
    out.to_excel(buf, index=False, sheet_name="Observations")
    st.download_button("Download observation list (Excel)", buf.getvalue(),
                       file_name="NH753B_DPR_observations.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
