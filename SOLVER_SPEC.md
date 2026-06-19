# Dawlaya Production Planning Solver — Build Specification

**For:** Claude Code (or any developer) building the backend MILP solver for the Dawlaya juice‑plant planning tool.
**Owner:** Mohamed (domain expert; validates parameters — not a coder).
**Read this whole file first, then follow the BUILD SEQUENCE at the bottom. Do not start coding the model until Step 1 (parse & confirm) is approved.**

-----

## 1. What this is

A **local Python program** (no web server) that reads a filled Excel workbook, runs a **mixed‑integer optimization (MILP)** to produce the cheapest feasible weekly production plan for the Dawlya juice plant, and writes the result to an Excel file (with real calendar dates) and a JSON file for a web UI.

It must run on the owner’s laptop with a single command. Fully offline, free/open‑source libraries only.

**Decoupled by design:** the solver writes `plan_output.xlsx` + `plan.json`. A separate web UI imports `plan.json`. The solver never needs to be a live service for Phase 1.

-----

## 2. Business context (so the model makes sense)

- **Plant:** Juhayna “Dawlya” — fruit juice. ~58 active SKUs. Brands: **Pure, Classic, Bekhero**. Sizes: 1L, 235ml, 200ml, 225ml. Shelf life ~1 year.
- **Two‑echelon network:** Plant FG warehouse → **Tiba** (in‑group distributor, 43 drop points). Safety stock is held at **Tiba**; the plant warehouse is mostly flow‑through + cycle stock.
- **Quality hold:** finished product is **not shippable for 5 calendar days** (QC release).
- **Warehouse:** **9,000 pallet** in‑house positions; overflow goes to **external rental**.
- **Base unit of the model = CARTONS.** Convert to tons (× t_per_carton) and pallets (÷ cartons_per_pallet) for reporting. Margins are given **per carton**.

-----

## 3. Planning horizon (3 roles)

|Window                |Buckets  |Role                                                                                                                          |
|----------------------|---------|------------------------------------------------------------------------------------------------------------------------------|
|**Wk0** (current week)|daily    |**PSI bridge** — NOT optimized. Uses remaining production + QC releases to project the Wk1 opening stock.                     |
|**Wk1** (next week)   |**daily**|**Stage‑1 MILP** — full line sequencing, sequence‑dependent changeovers, day‑specific capacity. This is the core optimization.|
|**Wk2–Wk12**          |weekly   |**Stage‑2 rough** — SS replenishment + RCCP capacity outlook + RPM (raw/pack) material requirements. No sequencing.           |

-----

## 4. Objective — MINIMIZE TOTAL COST (EGP)

```
minimize  CHANGEOVER_COST + EXTERNAL_WH_COST + LOST_SALES_PENALTY  (+ small UNDER_SS_PENALTY)
```

- **CHANGEOVER_COST** = (Σ changeover hours across all lines) × `changeover_cost_per_hour`.
  An 8‑hour full‑CIP costs 8× a 1‑hour rinse. Changeover hours are **sequence‑dependent** (from the changeover matrix).
- **EXTERNAL_WH_COST** = `max(0, peak_pallets − 9000) × 320 EGP`.
  Flat per‑pallet‑per‑**month** rate, charged even for one week. This makes the 9,000 ceiling a **soft, priced** constraint, not a hard one.
- **LOST_SALES_PENALTY** = Σ over SKUs of `unmet_cartons × margin_per_carton × priority_weight`.
  This is a **relief valve only**. The solver must meet **100% of sales whenever physically possible**; lost sales occur only when capacity is genuinely exceeded, and then the **lowest‑priority SKUs are shed first** (priority_weight makes high‑risk SKUs expensive to drop). Keep the penalty large.
- **UNDER_SS_PENALTY** (optional, small) — a minor penalty on unrecovered safety stock so the solver spends genuinely spare capacity rebuilding SS (priority‑weighted), instead of leaving lines idle.

-----

## 5. Hard constraints (inviolable)

1. **Line‑hours:** for each line and day, production + changeover hours ≤ `24 × availability_factor[line,day] × OEE[line]`. (Availability is the planned‑uptime calendar; OEE is performance loss — they multiply, do not double‑count.)
1. **Line → SKU eligibility:** a SKU may only run on lines in its group:
- 1L‑Pure → **L6**
- 1L‑Classic/Bekhero → **L5, L7**
- 200/225 Small → **L2, L3, L4**
- 235ml → **L1, L8, L9, L10, L12**
1. **Pasteurizer coupling (shared upstream capacity):** total liters/hour drawn from a pasteurizer across the lines it feeds must not exceed its rated L/h, simultaneously.
- P1 = 7,500 L/h (feeds L6)
- P2 = 16,000 L/h (feeds L2,3,4)
- P3 = 16,000 L/h (feeds **L5, L1, L12** — i.e. 1L‑Classic AND 235ml)
- P6 = 26,000 L/h (feeds **L7, L8, L9, L10** — i.e. 1L‑Classic AND 235ml)
- **P3 and P6 each feed two groups — this is the real upstream bottleneck. Enforce as hard.**
1. **5‑day QC release:** product completed on day *d* becomes shippable on day *d+5* (calendar). Shipments (DRP) cannot exceed cumulative released stock.
1. **Minimum run:** any production run ≥ `min_run_hours` (default **4 h**, a parameter) on its line.

## 6. Soft / priced levers (the solver may use these, at a cost)

- **External warehouse rental** — relieves the 9,000 ceiling, priced as above.
- **Lost sales** — last resort only, priced as above.
- **Partial SS recovery** — SS rebuild is optional/priced; sales come first.

-----

## 7. Inputs — the Excel workbook `Dawlaya_Solver_Templates_v3.xlsx`

Read these tabs (all keyed by SKU `code`; yellow cells are user inputs, green are pre‑computed):

|Tab                     |Use                                                                                                                                                                                                                           |
|------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
|**Cost_Policy**         |All scalar parameters (see §9). Includes `Wk0_Monday_date` anchor.                                                                                                                                                            |
|**SKU_Master**          |code, name, brand, size, group, flavor, eligible_lines, pasteurizer, packs_per_carton, cartons_per_pallet, t_per_carton, primary_line_cartons_h, **margin_EGP_per_carton**, **priority_rank** (1 = highest out‑of‑stock risk).|
|**Line_Master**         |line, group, speed (cartons/h), OEE, pasteurizer.                                                                                                                                                                             |
|**Line_Availability**   |availability factor 0–1 per line per Wk1 day, and per week Wk2–12.                                                                                                                                                            |
|**Changeover_Matrix**   |from‑flavor → to‑flavor changeover **hours** (grid). Size change forces ≥ intermediate.                                                                                                                                       |
|**Demand_Fcst**         |weekly forecast (cartons) Wk0…Wk12.                                                                                                                                                                                           |
|**SS_History_13wk**     |13 weeks of weekly FCST vs actual sell‑out → σ_error, COV, bias (pre‑computed).                                                                                                                                               |
|**SafetyStock_Calc**    |Tiba safety stock = z × σ_error × √LT, on **average of next 4 weeks** demand; Tiba base; DBNR cycle stock (reported, see §8).                                                                                                 |
|**PSI_Wk0**             |opening stock + Wk0 production + ship‑to‑Tiba + sell‑out → projected Wk1 opening (Juhayna + Tiba).                                                                                                                            |
|**In_Quality**          |batches in QC now: batch_id, code, cartons, completion_date, release_date (= completion + 5).                                                                                                                                 |
|**Planned_Production**  |remaining/planned production by day (cartons), Wk0 + Wk1 dates.                                                                                                                                                               |
|**AvailToShip_Gantt**   |cartons becoming shippable by date = planned(date−5) + In_Quality releases. Supply curve that gates DRP.                                                                                                                      |
|**Requirements_Preview**|Wk1 requirement = sales + recovery% × max(0, Tiba target − projected opening). **Cycle stock is excluded** (reported separately).                                                                                             |


> If any tab/field is missing or blank, print a clear warning and use a sensible default — never crash.

-----

## 8. Calculation logic the model must respect

- **Demand COV / bias:** σ_error = stdev of weekly (actual − forecast) over the 13‑week history. COV = σ_error ÷ mean actual. Fallback to `default_COV × demand` when <2 weeks of history.
- **Safety stock (Tiba):** `SS = z × σ_error × √(lead_time_weeks)`, sized on the **average of the next 4 weeks’ demand** (Wk1–Wk4). Tiba target = Tiba_base + SS, where Tiba_base = (base_cover_days/7) × weekly demand.
- **Cycle stock:** `DBNR_days × daily_demand`, floored by the 4‑hour minimum run (`min_run_hours × line cartons/h`). **Cycle stock is REPORTED ONLY — it is NOT part of the production requirement / target.** It is a consequence of the run pattern (relevant for WH occupancy).
- **PSI Wk0 bridge:** Juhayna closing = opening + production − shipped‑to‑Tiba; Tiba closing = opening + received − sell‑out; shipping gated by QC‑released stock. Closing = projected **Wk1 opening**.
- **Requirement (Wk1 target):** sales + recovery% × max(0, Tiba target − projected opening). MIN = 50% recovery, MAX = 100%, FINAL = recovery% slider.
- **Availability‑to‑ship:** release date = production/batch completion + 5 calendar days. Cumulative available must stay ≥ cumulative DRP shipment plan.

-----

## 9. Parameters & defaults (from Cost_Policy — all editable)

|Parameter                                         |Default                                    |
|--------------------------------------------------|-------------------------------------------|
|changeover_cost_per_hour                          |1,500 EGP                                  |
|external_WH_cost_per_pallet_month                 |320 EGP                                    |
|in_house_WH_pallets                               |9,000                                      |
|lost_sales_multiplier                             |1 (× margin/carton)                        |
|min_run_hours                                     |4                                          |
|QC_release_days                                   |5                                          |
|OEE (per line)                                    |0.85                                       |
|service z                                         |2.33 (≈99%)                                |
|Tiba_lead_time_weeks                              |1.5                                        |
|Tiba_base_cover_days                              |5                                          |
|default_COV                                       |0.5                                        |
|SS_recovery_pct                                   |0.5                                        |
|DBNR days by group                                |Pure 3, Classic/Bekhero 4, Small 5, 235ml 7|
|margin EGP/carton (placeholder — owner to replace)|Pure 55, Classic 40, Bekhero 25            |
|Wk0_Monday / plan_start_date                      |from the date cell                         |

**Line speeds (t/h) and cartons/h:** L6 9.27 (750 c/h), L5/L7 12.6 (1000), L2/3/4 5.64 (1044), L8/9/12 5.952 (889), L1 2.977 (445), L10 6.575 (982). 168 h/week × OEE.

**Changeover rule (default matrix, editable):** tomato or dark‑berry (pomegranate, red grape, mixed berry) transitions → full‑CIP 8 h; pulpy mango/guava/cocktail/pineapple or cross‑brand → intermediate 4 h; same family → rinse 1 h; any size change → ≥ intermediate.

-----

## 10. Outputs

**`plan_output.xlsx`** with:

- **MPS_Wk1** — per line, the run sequence with: seq #, code, product, family, qty (cartons & tons), pallets, changeover hours, **run start / end as real calendar date‑times** (computed from plan_start_date), plan day.
- **Cost_Breakdown** — changeover cost, external‑WH cost, lost‑sales cost, total; external pallets; #changeovers; total changeover hours.
- **WH_Outlook** — 14‑day occupancy (shippable FG + QC pipeline) vs 9,000 cap + external pallets.
- **DRP_vs_Available** — cumulative available‑to‑ship vs cumulative shipment plan, by day.
- **RCCP_13wk** — weekly capacity utilization by line group / line / pasteurizer.
- **Requirements** — per SKU: sales, Tiba SS, target, projected opening, MIN/FINAL/MAX, cycle stock (excluded).
- **Material_Requirements** — Wk2–12 weekly production → raw & pack material needs for RPM planners.

**`plan.json`** — same data, structured for the web UI to import (per‑line schedule array, cost vector, WH series, RCCP matrix, requirements array). Keep keys stable and documented in the README.

-----

## 11. Tech stack (free / open‑source only)

- **Python 3.11+**
- **Optimization:** Google **OR‑Tools CP‑SAT** for the Wk1 daily sequencing (excellent for scheduling with sequence‑dependent changeovers); **HiGHS** (or CP‑SAT) for the Wk2–12 weekly LP/MILP. Both free.
- **Data:** `pandas`, `openpyxl` (read/write Excel).
- Install: `pip install ortools highspy pandas openpyxl`.
- Provide a **solver time limit** (default 60 s) and **optimality gap** (default 1%) as parameters — a daily‑sequenced week can be slow to prove optimal; stop at a good‑enough gap.

-----

## 12. BUILD SEQUENCE (do these in order; get approval at each ★)

1. **★ Parse & confirm.** Read the workbook and **print** what was parsed: # SKUs, lines + speeds + OEE, pasteurizer map, parameters, total weekly demand, projected Wk1 opening, a sample SKU’s requirement. **Stop and let the owner confirm the numbers look right before modeling.**
1. **Stage‑2 weekly model first (simpler).** Build the Wk2–12 weekly LP/MILP: meet demand + SS replenishment, respect weekly line‑hours, pasteurizer L/h, eligibility. Output RCCP + material requirements. Verify utilization looks sane (235ml group should be the tight one).
1. **★ Stage‑1 daily MILP.** Add Wk1 daily buckets: binary “SKU runs on line on day”, sequence‑dependent changeover variables, 5‑day QC release linking production to shippable, day‑specific availability, min‑run, soft WH ceiling, lost‑sales relief. Objective = total cost (§4). Prove it returns a sane schedule on the real data; **show the owner the Gantt + cost breakdown.**
1. **Write outputs** (`plan_output.xlsx` with calendar dates + `plan.json`).
1. **README** with the exact one‑line run command and how to change parameters.
1. **(Later, optional)** wrap as a FastAPI service so a hosted UI can call it live — same model, thin web layer.

-----

## 13. Acceptance criteria

- Runs offline with one command; no crash on blank optional fields.
- Meets 100% of sales when feasible; only sheds load when capacity is genuinely exceeded, lowest‑priority first.
- Respects all §5 hard constraints (verify pasteurizer P3/P6 coupling and 5‑day QC explicitly).
- Cycle stock reported but excluded from the requirement.
- `plan_output.xlsx` MPS shows real calendar dates from the plan‑start cell.
- Total cost in the output equals the sum of its three components.
- Re‑running with a changed parameter (e.g. changeover cost, a margin, an availability stop) changes the plan sensibly.

-----

## 14. Notes for the builder

- The owner is a supply‑chain expert, not a coder — explain trade‑offs in plain language, print intermediate results for validation, and keep the code readable with comments.
- Prefer correctness and transparency over cleverness. When the model is infeasible, report **which constraint** is binding, don’t just fail.
- Keep all magic numbers in one config section sourced from Cost_Policy so nothing is hard‑coded.