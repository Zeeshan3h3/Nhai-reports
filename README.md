# DPR Checker

An AI-assisted reviewer for National Highway **Detailed Project Reports (DPRs)**, built for the
**NHAI Innovation Hackathon 8.0** (submission deadline 7 Dec 2026, 11:00).

It reads a DPR package (technical schedules, TCS schedule, reports, drawings, spreadsheets), links
every structure, junction and road segment across documents by chainage, runs automated checks,
and produces **severity-ranked findings with page-level evidence** for the reviewing officer.
Every finding is machine-generated and marked for officer review: the tool assists, it does not decide.

> **Data notice.** The NHAI sample DPR is provided for the hackathon only and must not be shared.
> It is **not** in this repository: `data/` (input PDFs/Excel) and `out/` (everything extracted
> from them) are git-ignored. Put your own copy of the sample files in `data/` to run the pipeline.

---

## What the ideal output looks like

The goal is what an appraisal officer would want on their desk:

| Field | Example (illustrative) |
|---|---|
| ID / severity | F024 · Major |
| Finding | Summary table says *N* minor bridges, the detailed list has *N+1* |
| Evidence | Schedule A p.10 §10 (summary) and p.7 §8 (list), with a highlighted crop of each |
| Requirement | Summary counts must match the lists they summarise |
| Suggested action | Reconcile the count with the list; correct whichever is wrong |
| Status | Machine-generated, high confidence – for officer review |

The end product (the hackathon target) is:

1. A **universal reader** that pulls every table and value from any DPR, keeping document, page and position.
2. A **project graph**: one node per real-world item, linking all its mentions across documents by chainage.
3. A **rule library**: IRC / MoRTH / NHAI requirements written as checkable rules, each citing its clause.
4. A **check engine** that generates consistency, completeness, coverage, arithmetic and compliance checks from the data.
5. A **review screen**: findings on a chainage strip map, evidence side by side, accept/reject, export of the observation letter.

---

## Pipeline

```
data/ PDFs, Excel
   │
   ▼  Phase 1  src/reader.py     tables + page provenance       → out/raw/*.csv, index.csv
   ▼  Phase 2  src/items.py      clean items (kind, chainage)    → out/items/items.csv
   ▼  Phase 3  src/linker.py     chainage map + cross-doc links  → out/graph/nodes.csv, mentions.csv
   ▼  Phase 4  src/checks.py     checks → findings               → out/findings/findings.json
   ▼  Phase 5  src/report.py     evidence crops + Excel workbook → out/crops/*.png, DPR_review_findings.xlsx
   ▼  Phase 6  src/app.py        Streamlit review screen         → out/findings/verdicts.csv
   ▼  Phase 7  src/evaluate.py   accuracy, recall, run time      → out/eval/evaluation.json, docs/evaluation.md
```

Everything runs locally on a laptop. No GPU, no cloud LLM: no project data leaves the machine.

### Run it

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# copy the NHAI sample files into data/schedules, data/tcs, data/reports, data/drawings, data/patsc
python src/reader.py        # Phase 1 (python src/reader.py tcsS  re-reads one document only)
python src/audit.py         # optional: extraction coverage audit
python src/items.py         # Phase 2
python src/linker.py        # Phase 3
python src/checks.py        # Phase 4
python src/report.py        # Phase 5
streamlit run src/app.py    # Phase 6: review screen at http://localhost:8501
python tests/inject_errors.py   # Phase 7: planted-error recall test
python tests/time_pipeline.py   # Phase 7: run time per phase
python src/evaluate.py          # Phase 7: all accuracy numbers -> out/eval/evaluation.json
```

Open `out/findings/DPR_review_findings.xlsx`: a Summary sheet, the Findings sheet (with an officer
verdict dropdown and evidence image links) and a "How to verify" sheet. Precision is computed
automatically from the verdicts.

### Folder layout

```
config/    sections.yaml  which schedule section holds which kind of item
           synonyms.yaml  column-name roles (chainage, span, skew, ...) and value aliases
           linking.yaml   which kinds can be the same item, distance tolerances
           checks.yaml    severity per check, summary-to-list mapping, tolerances
           irc_rules.yaml IRC:SP:84 limits with clause and edition
src/       reader.py  audit.py  items.py  linker.py  excel.py  drawings.py  checks.py  report.py  app.py  evaluate.py  peek.py
tests/     inject_errors.py (planted-error recall)  time_pipeline.py (run time)
docs/      evaluation.md (results, method, limitations)
data/      input files (git-ignored)
out/       generated output (git-ignored)
```

Nothing is hard-coded to one project: section mappings, tolerances and severities live in `config/`,
so another DPR needs config changes, not code changes.

---

## What is done

### Phase 0 – setup
Python venv, folder structure, `.gitignore` that keeps the sample data out of git.

### Phase 1 – reader (`src/reader.py`, `src/audit.py`)
- Extracts every table from Schedules A–D and the TCS schedule with pdfplumber, tagging each with
  its section number, section title and table caption.
- Merges multi-row headers and attaches each label to the nearest data column (labels in these PDFs
  sit one or two columns away from their data).
- Stitches tables that continue across pages; starts a new table when the serial number restarts at 1.
- Keeps three table types: numbered data rows, label rows (e.g. pavement layers) and note tables
  (a header plus one sentence). Page-wide border boxes are saved as page text instead.
- `audit.py` compares the words inside every PDF table area with what reached the CSVs:
  ~98% of table words captured, and **every chainage on every page** captured. Remaining losses are
  repeated header words on continuation pages.

### Phase 2 – items (`src/items.py`)
- Turns ~120 raw tables into ~1,400 clean items with a standard shape: `kind`, `tag`,
  `ch_start`/`ch_end` in metres, chainage basis (design or existing, decided per column), standard
  attribute names (span, skew, clearance, width, lengths...), and the source doc/page/section.
- Parses chainages (`125+270` → 125270 m), span arrangements (`2 x 7.0` → nos 2, span 7.0) and
  units; joins wrapped remark lines to their row; keeps "Total" rows separately for arithmetic checks.
- Writes data-quality notes (odd chainage formats, rows without chainage, "Nil" tables) and lists
  every table that no config rule covers, so nothing is dropped silently.
- Spot check: 12 random items, one per kind, all match the PDF.

### Phase 3 – linking (`src/linker.py`)
- **Existing → design chainage map.** Schedule A uses existing chainage, Schedule B design chainage.
  The map is built piecewise from anchors the schedules give (project ends, realignment, bypass),
  then refined with bridges that match exactly; the offset varies smoothly along the road.
- Links Schedule A items to Schedule B items of compatible kinds (culverts, bridges, junctions)
  within a per-kind distance, best pairs first; ties and far links are marked *unsure*.
- Items on stretches the new road no longer follows (realignment, bypass) are marked "old road"
  instead of "missing".
- TCS segments in Schedule B and the separate TCS schedule are matched by overlap.
- Spot check of 11 links found 2 errors (old-road culverts matched to new culverts); fixed.

### Phase 4 – check engine (`src/checks.py`)
17 checks in 6 families, driven by `config/checks.yaml` and `config/irc_rules.yaml`:

| Family | Checks |
|---|---|
| count | summary tables vs the lists they summarise; serial numbers skipped or repeated |
| consistency | rebuilt culvert/bridge smaller than the existing one; junction type changed |
| completeness | existing structure/junction with no entry in Schedule B; rebuild with no existing structure; empty appendix pages |
| coverage | TCS segments continuous, no gaps or overlaps |
| arithmetic | length = To − From; LHS + RHS = total; "Total" rows = sum of rows |
| compliance | underpass clearances vs Schedule B §2.6.2; IRC:SP:84 design speed (vs the Schedule D deviation list), minimum radius, gradients; vertical-curve K vs the DPR's stated minimum |
| data integrity | formula-error cells (#REF!, #N/A, ...) in the DPR spreadsheets; curve data not stated |

On the sample DPR: **153 findings** (4 Critical, 82 Major, 56 Minor, 11 Advisory). Count, arithmetic, numbering
and empty-appendix findings were confirmed by hand against the PDF text. Completeness findings are
medium confidence because they depend on the chainage map.

### Phase 4b – IRC rules on the alignment (`src/excel.py`, `config/irc_rules.yaml`)
- Limits read from **IRC:SP:84-2014** itself (Tables 2.1, 2.6, 2.8; cl. 2.2.2, 2.9.3, 2.9.6.4), each rule
  citing its clause and edition. The schedules cite the 2019 edition, so values are to be confirmed against it.
- `excel.py` reads the curve report exported from the design software: 130 horizontal elements (29 curves)
  with radius and design speed, and 132 vertical points with grades and K values.
- Design speed: every stretch below the ruling 100 km/h must lie in the **Schedule D deviation list**
  (cl. 2.2.2) — a cross-document check between the curve report and Schedule D.
- Radius vs desirable/absolute minimum (below desirable allowed only in Schedule B relaxation stretches);
  gradients vs ruling/limiting; vertical-curve K vs the minimum the curve report states (IRC:SP:23 itself
  was not available).
- Data integrity: formula-error cells (#REF!, #N/A, #DIV/0!, ...) in the curve report and cost estimate;
  missing superelevation/transition data.
- Spreadsheet evidence points to sheet and row instead of a PDF page.

### Stage A – plan & profile drawings (`src/drawings.py`)
- Reads the 83 vector plan & profile sheets (rotated 270°): 98 curve data boxes (HIP chainage, R, Lc,
  transitions, N/E, design speed, e%), and 123 culvert labels with size and printed chainage.
- Fits a chainage axis on each of the 77 profile sheets from the 20 m tick labels (outliers dropped).
- Checks: curve box vs curve report (radius, speed, superelevation, transitions); incomplete or clipped
  boxes; curves missing on either side; box culverts on the drawings vs Schedule B (position and size).
- Evidence crops show the drawing region upright with the label highlighted.
- Fixed with it: the curve-report reader had skipped the 71 spiral-curve-spiral curves; radius,
  superelevation and design-speed checks now cover all 100 curves (4 curves at R = 230 m are below the
  250 m absolute minimum). Schedule D names IRC:SP:73-2018 as the manual while Schedule B cites
  IRC:SP:84-2019 – reported as a finding.
- Not run yet: profile grades vs curve report – the drawings carry separate LHS and RHS profiles, the
  curve report one profile; pipe culverts are drawn as symbols without text.

### Stage B – pavement across documents (`src/reports.py`, `src/drawings.py`)
- Pavement design report: Table 9-1 (flexible) and 9-2 (rigid) crust, design traffic (75 MSA), design CBR.
- Cross-section drawings: layer callouts on all 19 TCS sheets.
- Check: Schedule B §5.3 minimum crust vs the design report vs the drawings, layer by layer. Finds BC
  50 mm in Schedule B vs 40 mm in the design and on every drawing, and rigid GSB 300 vs 200 mm.
- Fixed: short forms like "BC" are expanded only in type columns (it is Bituminous Concrete in a pavement table).
- Still open: widths from drawing dimensions; design traffic vs the traffic survey.

### Stage C – road furniture drawings (`src/drawings.py`)
- Reads the 166 "STRUCTURE DETAIL" tables on the 58 road furniture sheets by position: existing chainage,
  type and span; proposed chainage, type, action (new / reconstruction) and span.
- Checks: drawing table vs Schedule B (type, span, new vs reconstruction) and vs Schedule A (existing
  structure). Finds e.g. the bridge at 138+830 rebuilt as 2 x 6 m on the drawing but 2 x 5 m in Schedule B.
- The 81 tables that give both chainages validate the existing -> design chainage map: median error
  9.7 m, 90% within 31 m.
- Signs: chevron signs detected as vector symbols (yellow plate pieces clustered; 31 of 31 found on an
  overlay check of sheet 11). 918 drawn vs 550 in Schedule C (400 single + 150 double) - reported, medium
  confidence. Other sign types (warning, speed limit, hazard markers) not counted yet.

### Stage D – PATSC slides and cost estimate (`src/slides.py`, `src/excel.py`)
- Reads the 39 PATSC slides: texts, structure tables (64 rows), cost abstract (37 lines); and the cost
  estimate's RECAP sheet.
- Checks: project identity on every slide (slide 1 describes "Bijni to Mandi section of NH-20");
  slide structure tables vs Schedule B (3 disagreements, e.g. 138+830 is 2 x 6 m on the slide and the
  drawing but 2 x 5 m in Schedule B); slide cost lines vs RECAP (all match); RECAP total vs sub-estimates.
- BOQ (cost estimate sub-estimate abstracts): line arithmetic (qty x rate = amount), abstract total vs its
  lines, abstract total vs RECAP, sub-estimate numbering vs RECAP, and BOQ quantity vs Schedule B. Column-numbering
  rows, sheets with #REF! lines and stale duplicate abstracts are skipped so they do not raise false findings.
  Real findings: crash barrier with friction slab 25,230 m in the BOQ vs 25,680 m in Schedule B; 6 abstract sheets
  carry a different sub-estimate number than RECAP.
- BOQ quantities vs schedules (`check_boq_quantities`): nine like-for-like pairs (kilometre, hectometre and 5th-km
  stones, solar blinkers, road studs, bus bays, tree planting, metal beam and concrete median barriers). Real
  findings: kilometre stones 88 vs 112 in Schedule C; hectometre stones 452 vs 320; solar blinkers 124 vs 85;
  road studs 23,170 vs 30,027; bus bays 7 vs 21 bus shelter locations; metal beam barrier 22,808 m vs 21,790 m;
  concrete median barrier 48,199 m vs 50,620 m. Tree planting and 5th-km stones match.
- Not done yet: volume items (earthwork, pavement layers, concrete) need area x thickness from the cross-sections
  and are not compared; sign BOQ lines are grouped by plate shape, Schedule C by sign type, so they are not paired;
  main report facts.

### Phase 5 – evidence and export (`src/report.py`)
- Locates each cited value on its PDF page (chainage, label or number; serial numbers as whole
  words only) and renders a crop with the row highlighted. 76 of 76 evidence items located.
- Writes each finding as an observation in review-letter style (finding, evidence, requirement,
  suggested action, confidence, "for officer review").
- Exports an Excel workbook with severity colours, evidence links, a verdict dropdown
  (True / False / Unsure) and an automatic precision formula.
- Looking at the crops exposed a real linking bug (canal syphons listed as culverts in Schedule A but
  as bridges in Schedule B), which removed 4 false alarms.

### Phase 6 – review screen (`src/app.py`)
- Streamlit app: severity counts, reviewed count and live precision at the top.
- Road strip map (design chainage km 116–173): one dot per finding, coloured by severity; click a dot
  to open the finding.
- Sidebar filters: severity, family, confidence, verdict, chainage range.
- Findings table; selecting a row opens the detail panel with the observation, the evidence crops
  side by side (e.g. the Schedule A row next to the Schedule B row), requirement and suggested action.
- Officer verdict (True / False / Unsure) and remarks, saved to `out/findings/verdicts.csv` so they
  survive restarts.
- Export of the findings confirmed as true as an Excel observation list.
- Tested by clicking through in a browser: row selection, map selection, verdict saving and export.

### Phase 7 – evaluation (`src/evaluate.py`, `tests/`, `docs/evaluation.md`)

| Measure | Result on the sample DPR |
|---|---|
| Extraction coverage | 97.8% of table words, 100% of chainages (96 pages) |
| Value agreement | 99.2% of extracted numbers found on their PDF row (misses are correct values on wrapped rows) |
| Planted-error recall | 18 / 18 known errors caught (schedule, IRC/alignment, drawing, pavement, structure-table cases) |
| Linking | 21/22 existing bridges linked (1 on bypassed old road); 126/126 TCS segments identical |
| Run time | ~75 s for the full pipeline on a laptop |
| Precision | pending officer review of the 153 findings in the review screen |

- `evaluate.py` looks up every extracted number on its PDF row automatically, and reads precision
  from the officer verdicts.
- `inject_errors.py` plants 10 known errors (wrong total, deleted culvert, smaller span, low clearance,
  ...), re-runs linking and all checks, and reports which are caught. Its first run exposed a real
  weakness (a wrong total could match another column's sum), which is fixed.
- Full write-up, method and limitations: [docs/evaluation.md](docs/evaluation.md).

---

## What is left

| Phase | Work | Status |
|---|---|---|
| 4 (rules) | Confirm IRC limits against the 2019 edition of IRC:SP:84; vertical-curve K against IRC:SP:23 itself; spiral and superelevation checks once the data is available | partly done – SP:84-2014 rules implemented |
| 3 / 4 | Link more documents: DPR main report structure tables, PATSC slides, cost estimate (Excel), Schedule C facilities | to do |
| 4 | Cost-estimate arithmetic (abstracts = sum of items; PATSC cost = estimate) | done (stage D) |
| 6 | Review screen: observation letter in Word format; open the PDF page from the evidence | optional extras |
| 7 | Record officer verdicts for all 153 findings and report precision (overall and per family) | in progress – measurement built, review pending |
| 8 | Concept note, technical documentation, demo video, sample outputs, packaged code | to do |
| later | Optional local LLM (Ollama) to word observations, never to add facts; reading drawings (plan & profile) | stretch |

### Known limitations
- Schedule A utility tables (Annex III) extract with merged columns; their totals are not checked yet.
- Schedules C and D are extracted but not yet mapped to item kinds.
- Completeness findings depend on the existing → design chainage map; a large local shift could
  produce a false "not covered" finding. They are marked medium confidence for that reason.
- Drawings (plan & profile, road furniture, cross sections) are not read yet.

---

## Hackathon context

NHAI asks for AI-enabled solutions that automate DPR review: information extraction, technical
validation against IRC/MoRTH, technical schedule validation, completeness and consistency checks,
and automated review observations with evidence and severity. Evaluation: innovation 30,
feasibility 30, scalability & sustainability 20, presentation & documentation 20.
