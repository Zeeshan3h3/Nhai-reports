# Evaluation

How well the DPR Checker reads, links and checks the NHAI sample DPR (NH-753B), measured on the
sample itself. Every number below is reproducible with the commands in the last section.

## Results at a glance

| Measure | Result | How it was measured |
|---|---|---|
| Extraction coverage | **97.8%** of table words, **100%** of chainages on all 96 table pages | `src/audit.py`: words inside every PDF table area vs words in the CSVs |
| Value agreement | **99.2%** (1,306 / 1,316 numbers); the 10 misses are correct values on wrapped rows | `src/evaluate.py`: every extracted number looked up on its PDF row |
| Rows located on their page | **99.9%** (1,334 / 1,336 items with a chainage) | same |
| Planted-error recall | **19 / 19** caught (10 schedule, 5 IRC/alignment incl. KMZ, 3 drawing, 1 pavement) | `tests/inject_errors.py`: 19 known errors planted, full re-run |
| Linking | 21/22 existing bridges linked (1 on bypassed old road); 126/126 TCS segments identical in both documents | `src/linker.py` |
| Precision of findings | **pending officer review** (140 findings) | review screen verdicts → `src/evaluate.py` |
| Run time | **75 s** for the full pipeline on a laptop (reader 60 s, report 12 s, items + linking + checks 3 s) | `tests/time_pipeline.py` |

## 1. Extraction

`audit.py` compares, page by page, the words pdfplumber sees inside each table area with the words
that reached the extracted CSVs (as cell values or column names).

- 16,682 table words on 96 pages, 97.8% captured.
- No page lost a chainage. The remaining 2.2% are repeated header words on continuation pages
  (each page repeats the table header; only the first copy is kept).
- Page-wide border boxes (Schedule A annexes) are saved as page text, not as tables.

## 2. Values

`evaluate.py` takes every item with a chainage, finds the line on its PDF page that carries that
chainage, and checks that each extracted number (span, skew, clearance, width, count, ...) appears
on that line.

- 1,306 of 1,316 numbers found on their row (99.2%).
- All 10 misses were checked by hand: the values are correct but sit on the line above or below,
  because the PDF row wraps (e.g. a bridge with separate LHS/RHS deck widths, or a structure name
  split over two lines). They are a limit of the automatic check, not extraction errors.
- One real loss found this way: where a row gives two deck widths (LHS and RHS), only the first is kept.

Earlier hand checks: 12 random items (one per kind) and 11 links were compared with both PDFs.
All 12 items matched; 9 of 11 links were right and the 2 wrong ones (culverts on the old road inside
the realignment) led to a fix.

## 3. Recall: planted errors

True recall needs a list of every real error in the DPR, which nobody has. Instead, ten known errors
were planted in a copy of the extracted data, one per check type, and the whole linking and checking
pipeline was re-run. A case counts as caught when a new finding of the expected kind appears.

| Planted error | Expected check | Caught |
|---|---|---|
| Table "Total" no longer equals its rows | total_row_mismatch | yes |
| LHS + RHS ≠ total length | side_sum_mismatch | yes |
| Length ≠ To − From | length_mismatch | yes |
| 40 m gap between TCS segments | tcs_gap_or_overlap | yes |
| Culvert deleted from Schedule B | existing_structure_not_covered | yes |
| Rebuilt culvert half the existing span | opening_reduced | yes |
| Junction type changed T → X | junction_type_changed | yes |
| VUP vertical clearance 4.5 m (< 5.5 m) | clearance_below_standard | yes |
| Extra box culvert vs summary count | summary_count_mismatch | yes |
| FOB removed vs summary count | summary_count_mismatch | yes |
| Curve radius 300 m (desirable minimum 400 m) | radius_below_desirable | yes |
| Grade 4.5% (limiting 3.3%) | gradient_above_limiting | yes |
| 80 km/h element outside the Schedule D deviation list | speed_deviation_not_listed | yes |
| Vertical curve K at half the stated minimum | k_below_stated_minimum | yes |

The first run caught 6 of 10. Three misses were mistakes in the test cases themselves; one was a
real weakness: the total-row check accepted a total if it matched *any* column sum, so a wrong total
could hide behind another column. It now compares each total with its own column, which caught the
planted error and added no false findings on the real data.

Serial-numbering checks read the raw tables rather than the items, so they are not in this test;
they are confirmed on real findings instead (a skipped number in the Schedule B structure summary
and in the Schedule C sign list).

## 4. Findings and precision

The checks raise **140 findings** on the sample DPR: 4 Critical, 85 Major, 40 Minor, 11 Advisory (after adding the
drawing, pavement report, road furniture, PATSC slide, cost estimate, BOQ quantity, BOQ layer-thickness and KMZ checks).

| Family | Findings | Confidence |
|---|---|---|
| count (summary vs list, numbering) | 8 | high |
| arithmetic (totals, LHS + RHS) | 3 | high |
| completeness (no partner in the other schedule, empty appendix, spreadsheet errors, missing curve data) | 41 | mostly medium |
| consistency (smaller opening, junction type change) | 13 | high / medium |
| compliance (IRC:SP:84 design speed, gradients; DPR-stated K) | 7 | high / medium |

IRC compliance on the alignment (curve report, Excel), limits read from IRC:SP:84-2014 itself:

- 100 horizontal curves (71 with spiral transitions). 4 curves of R = 230 m are below the 250 m absolute minimum
  (Critical); 16 are below the 400 m desirable minimum outside any Schedule B relaxation stretch. (An earlier version
  read only the 29 simple curves and wrongly reported no radius finding; fixed 2 Dec.)
- 4 stretches run at the minimum design speed (80 km/h) without being listed in the Schedule D deviation
  list, which cl. 2.2.2 requires (one verified by hand: about 1.06 km before a listed deviation starts).
- 2 grades exceed the 3.3% limiting gradient by a few thousandths (3.302%, 3.304%); 28 grades lie between
  the ruling and limiting gradient (one advisory finding).
- All vertical curves meet the minimum K the curve report itself states.
- Superelevation in the curve report follows cl. 2.9.3 (7% only below 400 m). The plan & profile drawings show 5% on
  7 curves where the curve report has 7% (drawing vs curve report finding).
- Schedule D names IRC:SP:73-2018 (two-laning) as the governing manual while Schedule B cites IRC:SP:84-2019 49 times.
- The cost estimate workbook shows 1,321 formula-error cells (mostly #REF!) in 36 sheets; the curve report 52.
- The Schedule D deviation table's total (24,760 m) differs from the sum of its 14 rows (24,756 m).
- BOQ layer thickness (volume ÷ sprayed coat area vs the pavement report's design): 4 findings – Abs-SR(RE) WMM
  77 mm vs 250 mm and PQC/DLC ratio 1.53 vs 2.00; Abs-Junction BC 45 mm vs 40 mm and WMM 125 mm vs 250 mm.
- Alignment KMZ: 564 stations (116+670 to 172+898), spacing matches chainage everywhere, and all 100 arcs match the
  curve report within 2 m and 1% – no findings; a planted 10% radius change is caught.

Confirmed by hand against the PDF text so far: both summary-count mismatches in Schedule A, the empty
appendix page, a guard-rail row where LHS + RHS ≠ total, the retaining-wall total 3 m off the sum of
its 259 rows, a rebuilt box culvert smaller than the existing one, and the skipped serial numbers.

**Precision for all 140 findings is pending the officer review** in the review screen; this section
will be updated with overall precision and precision per family once verdicts are recorded.
Completeness findings are expected to be the weakest, because they depend on the existing → design
chainage map (see limitations).

## Chainage map check

The road furniture drawings give both the existing and the design chainage for 81 structures. Against
these, the rebuilt existing -> design map has a median error of 9.7 m, 90% of cases within 31 m (one outlier
of about 2 km, likely a structure moved to a new location).

## 5. Limitations

- **Chainage map.** Schedule A uses existing chainage, Schedule B design chainage, and the appendix that
  should relate them is empty in the sample. The map is rebuilt from anchors (project ends, realignment,
  bypass, matched bridges). A local shift larger than the matching distance (60 m for culverts) can turn
  a real match into a "not covered" finding.
- **Drawings are read in part.** Plan & profile curve boxes and culverts, TCS layers, road-furniture structure tables and
  chevron signs are read; other sign types and dimensioned widths are not yet.
- **BOQ.** Ten count and length items are compared with the schedules; volume items (earthwork, pavement, concrete)
  are not, because they need areas from the cross-sections; BOQ sheets with #REF! lines are reported
  as unverifiable, not checked.
- **IRC edition.** IRC limits come from IRC:SP:84-2014 (the free public copy); the schedules cite the 2019
  edition. Every compliance finding names the 2014 edition; values should be confirmed against 2019.
- **Vertical curves.** IRC:SP:84 refers vertical-curve design to IRC:SP:23, which was not available, so K values
  are checked against the minimum the DPR's own curve report states, not against IRC:SP:23 directly.
- **Messy tables.** Schedule A utility tables (Annex III) extract with merged columns; their totals are skipped.
  Rows with two values in one column (LHS/RHS deck widths) keep only the first.
- **One sample.** All numbers are measured on one DPR. Section mappings live in config files, so another
  DPR mainly needs config changes, but this has not yet been tried.

## Reproduce

```powershell
python src/audit.py              # extraction coverage
python tests/inject_errors.py    # planted-error recall
python tests/time_pipeline.py    # run time
python src/evaluate.py           # collects everything into out/eval/evaluation.json
```
