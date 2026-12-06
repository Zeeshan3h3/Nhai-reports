# Officer review notes

Notes from reviewing all 140 findings one by one against the source documents (Schedules A–D, plan & profile
and road furniture drawings, curve report and cost estimate spreadsheets, pavement design report, PATSC slides):
false findings, tool bugs and wording issues. Each entry names the page or sheet that decided it.
They feed two things: the fixes made after the review, and the precision figures in `evaluation.md`
(precision as first reviewed, and after the fixes).

Tags: **BUG** = the tool is wrong (fix in code), **WORDING** = the finding is right but its text needs fixing,
**DPR** = a real error in the DPR worth noting for the video or document.

## False findings and tool bugs

| Finding | Check | Verdict | Problem | Fix |
|---|---|---|---|---|
| F025+F097, F029+F099, F066+F111, F054+F106, F046, F036, F047 | `existing_structure_not_covered`, `rebuild_without_existing` | False | **BUG (11 findings, the biggest).** Matching uses an estimated existing-to-design chainage (Sch A Appendix A-IV is empty, F071) and only matches culvert to culvert. The road furniture drawing's structure tables state the mapping explicitly (e.g. rf p17: ex 133+260 box 6.0 m becomes minor bridge 1x7.0 m at 131+038), and the tool ignores it. One structure then shows up as two findings: "existing not covered" plus "rebuilt without existing". | Read the drawing structure tables first and use their existing-to-proposed pairs; match across types (culvert to bridge/PUP); fall back to nearest-chainage only for the rest. Also report the waterway change these pairs reveal (F029: 3.5 m to 3.0 m). |
| F065, F102 | `schedule_culvert_not_drawn`, `schedule_structure_not_on_furniture` | False | **BUG.** The structure is on the drawing (P&P p53 "Box Culvert 165+220 1X3m"; rf p34 "148+730 B.C NEW CONS."), but the parser missed the label/table. | Fall back to a plain text search for the chainage on the sheet before raising. |
| F132–F136, F138 | `junction_type_changed` | False | **BUG.** Existing Y junction realigned to a T: a standard IRC safety improvement, not a discrepancy. | Do not flag Y to T; flag only when the number of legs changes (F130, F131, F137, F139 kept as True). |
| F087 | `boq_layer_thickness` | False | **BUG.** 'Abs-SR(RE)' is service road; its rigid crust is PQC 230 / DLC 150 (Pavement report Table 9-4) = 1.53:1, exactly what the estimate has. The check used the main carriageway crust (Table 9-2). | Use the service-road crusts (Tables 9-3/9-4) for SR sheets. F086 needs the same basis (WMM 180, not 250). |
| F027, F061 | `gradient_above_limiting` | False | **BUG.** 3.302% / 3.304% against a 3.3% limit. IRC states gradients to one decimal, so these round to 3.3% and comply; over 686 m the extra 0.002% is about 1.4 cm of height. No officer would raise it. | Compare against the limit with a rounding tolerance (flag only from 3.35%). |

(F007 was first marked False as a "flat curve" bug; re-checked: the drawings draw full boxes even for R 8,696–43,722 m, so a missing box for R 53,060 m is a real gap. Now True; see wording table.)

## Wording issues (finding correct)

| Finding | Check | Problem | Fix |
|---|---|---|---|
| F006 | `drawing_vs_curve_report` | Detail reads "superelevation 5.0% vs 7." | Format both values the same way: "5.0% vs 7.0%". |
| F007, F010, F015 | `drawing_curve_missing` | Title says the curve is "not shown on the drawings", but the sheet has a short "R=53060m" (p.6) / "R=1500m" (p.7) / "R=260m" (p.10) label in the alignment band; only the HIP curve data box is missing. | Look for the short "R=…m" label too; if found, say "no curve data box (only a radius label)" and lower severity to Minor. |
| F011 | `existing_structure_not_covered` | Two existing pipe culverts 50 m apart (124+280, 124+330) map to one Schedule B 7.2.8 box culvert at 122+200; the first was matched, the second reported as "no entry". | When the nearest Schedule B structure is already matched to a neighbour, say "possibly merged into the culvert at …; Schedule B should state it" and lower severity to Minor. |
| F028 | `radius_below_desirable` | Detail quotes the 80 km/h absolute minimum (250 m) for a 100 km/h curve; at 100 km/h, R 360 m is close to the limit (≈ 358 m with e 7%, f 0.15), so the finding understates the problem. | Use speed-specific minimums. |
| F037 (False) | `opening_reduced` | Compared the new 2.0 m box at 140+660 with the 2.6 m box at ex 142+950, but the drawing (rf p26) says it replaces the 0.9 m pipe at ex 142+910 (Sch A rows 43 and 44 are separate culverts). Missed: the 2.6 m box at ex 142+950 has no Sch B entry or drawing table at all. | Same fix as the structure-matching bug (use the drawing tables). |
| F083 | `boq_quantity_vs_schedule` | Reads only row 1 of 'Abs-Bus Bay' (7 bus lay-bys); row 2 has 20 standalone shelters (unit cell blank). | Sum all rows of the item; compare 21 Sch C locations with 7 bays + 20 shelters. |
| F091 | `schedule_structure_not_on_furniture` | Duplicate of F008 (same PUP, 226 m apart). | Merge the two directions of the same mismatch into one finding. |
| F008 | `furniture_structure_not_in_schedule` | Says "not in Schedule B", but Schedule B has the same PUP 226 m away. | When nothing is within 25 m, name the nearest same-type structure and the gap (as `existing_structure_not_covered` already does). |

## Notable true findings

| Finding | What was confirmed |
|---|---|
| F006 | Curve at HIP 119+247.15: R 301 m, V 80 km/h, Ls 75 m match, but the drawing shows e = 5.0% while the curve report shows 7.0%. V²/225R = 9.5%, capped at 7%, so the drawing is wrong. |
| F013, F016, F030 | Same pattern as F006 at HIP 122+364.14 (R 301 m, 80 km/h): drawing e = 5.0%, curve report 7%. Two R 301 m curves (119+247, 122+364) show 5.0% on the drawings while others (R 250 m at 122+873.97, R 301 m at 125+197.98) show 7: a repeated drawing error, not a one-off. |
| F008 | PUP 1 x 7 m (new) at Ch. 120+854 on the road furniture drawing (p.6) but at Ch. 121+080 in Schedule B (p.13, 2.9.5): same structure, 226 m chainage mismatch. |
