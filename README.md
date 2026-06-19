# Dawlaya Production Planning Solver

A **local, offline** mixed-integer optimisation (MILP) planner for the Juhayna
"Dawlya" juice plant. It reads a filled Excel workbook, computes the cheapest
feasible weekly production plan, and writes:

- **`plan_output.xlsx`** — the human-readable plan (with real calendar dates).
- **`plan.json`** — the same data, structured for a web UI to import.

It runs on a laptop with a single command, fully offline, using only
free / open-source libraries. See `SOLVER_SPEC.md` for the full domain spec.

---

## 1. Install (one time)

Requires **Python 3.11+**.

```bash
pip install -r requirements.txt
# (installs ortools, highspy, pandas, openpyxl)
```

---

## 2. Run (one command)

```bash
python -m solver.main --workbook Dawlya_Solver_Templates_v3.xlsx
```

That runs the whole pipeline:

1. **Parse & confirm** — prints what was read (SKUs, lines, pasteurizers,
   parameters, demand, projected Wk1 opening, a sample SKU requirement).
2. **Stage-2 weekly model** (Wk2–Wk12) — capacity outlook (RCCP) + material needs.
3. **Stage-1 daily MILP** (Wk1) — full line sequencing with sequence-dependent
   changeovers, 5-day QC release, pasteurizer coupling, soft warehouse ceiling,
   lost-sales relief.
4. **Write outputs** — `plan_output.xlsx` and `plan.json`.

### Useful flags

| Flag | Meaning |
|------|---------|
| `--parse-only` | Stop after step 1 (the "confirm the numbers" gate). |
| `--stage2-only` | Run only the weekly rough-cut model. |
| `--time-limit 90` | Solver time limit in seconds (default 60). |
| `--gap 0.01` | Optimality gap to stop at (default 1%). |
| `--xlsx-out PATH` / `--json-out PATH` | Change output file paths. |
| `--make-template PATH` | Write a fresh sample/fillable workbook and exit. |

> A daily-sequenced week can be slow to *prove* optimal, so the solver stops at
> the time limit or the gap and returns the best plan found (status `FEASIBLE`
> or `OPTIMAL`). This is expected.

---

## 3. The input workbook

The solver reads the owner's template `Dawlya_Solver_Templates_v3.xlsx` (the
real one is included in this repo). The parser is tolerant — it auto-detects the
header row under each tab's title rows, accepts numeric or text line/SKU IDs
(`6` or `L6`), comma-separated `eligible_lines`, and varied size labels
(`235 ML`, `1 L`, `500 ML`).

If you want a fresh sample skeleton to experiment with, generate one:

```bash
python -m solver.main --make-template sample.xlsx
```

> **Note:** the `--make-template` numbers are illustrative, **not** the plant's
> real figures. The real workbook is the reference input.

**Things the workbook does not carry, supplied from the spec as documented
defaults:**

- **Pasteurizer L/h rates** (P1 7,500 · P2 16,000 · P3 16,000 · P6 26,000) and
  which lines they feed (derived from each line's `pasteurizer` column).
- **Changeover_Matrix** — when the tab is absent, the built-in rule applies:
  switch *to* tomato/dark-berry → 8 h CIP; other flavor change or cross-brand →
  4 h intermediate; same flavor → 1 h rinse; any size change forces ≥ 4 h.

The pre-computed "green" tabs (`SafetyStock_Calc`, `Requirements_Preview`,
`PSI_Wk0` projected opening, `SS_History` σ/COV) are **recomputed by the solver
using the same formulas**, so the printed numbers match the workbook's green
cells. The projected Wk1 opening is taken straight from `projWk1_open_TOTAL`
when present. When sell-out **actuals** are missing in `SS_History_13wk`, σ falls
back to `default_COV × demand` (exactly as the workbook does).

Tabs read (missing/blank optional fields fall back to sensible defaults with a
printed warning — the solver never crashes on a blank cell):

| Tab | What it holds |
|-----|---------------|
| `Cost_Policy` | All scalar parameters (below) + the `Wk0_Monday_date` anchor. |
| `SKU_Master` | code, name, brand, size, group, flavor, eligible_lines, pasteurizer, packs_per_carton, cartons_per_pallet, t_per_carton, primary_line_cartons_h, **margin_EGP_per_carton**, **priority_rank**. |
| `Line_Master` | line, group, speed (cartons/h), OEE, pasteurizer. |
| `Pasteurizer_Master` | pasteurizer, rated_L_h, feeds_lines (optional — else derived). |
| `Line_Availability` | availability factor 0–1 per line per Wk1 day (`Wk1-D1`..`Wk1-D7`) and per week (`Wk2`..`Wk12`). |
| `Changeover_Matrix` | from-flavor → to-flavor changeover **hours**. |
| `Demand_Fcst` | weekly forecast (cartons), columns `Wk0`..`Wk12`. |
| `SS_History_13wk` | 13 weeks of `fcst_w*` / `actual_w*` per SKU (drives σ_error / COV). |
| `PSI_Wk0` | opening stock, Wk0 production, ship-to-Tiba, sell-out → projected Wk1 opening. |
| `In_Quality` | batches in QC: code, cartons, completion_date, release_date. |
| `Planned_Production` | remaining/planned production by date (cartons). |

---

## 4. Parameters (the `Cost_Policy` tab)

Every operational number lives in `Cost_Policy` (nothing is hard-coded). Edit a
cell, re-run, and the plan updates. Defaults:

| Parameter | Default |
|-----------|---------|
| `changeover_cost_per_hour` | 1,500 EGP |
| `external_WH_cost_per_pallet_month` | 320 EGP |
| `in_house_WH_pallets` | 9,000 |
| `lost_sales_multiplier` | 1 (× margin/carton) |
| `min_run_hours` | 4 |
| `QC_release_days` | 5 |
| `default_OEE` | 0.85 |
| `service_z` | 2.33 (≈99%) |
| `Tiba_lead_time_weeks` | 1.5 |
| `Tiba_base_cover_days` | 5 |
| `default_COV` | 0.5 |
| `SS_recovery_pct` | 0.5 |
| `under_ss_penalty_per_carton` | 0.5 |
| `dbnr_days_pure / classic / small / 235` | 3 / 4 / 5 / 7 |
| `margin_pure / classic / bekhero` | 55 / 40 / 25 (per-SKU override in `SKU_Master`) |
| `solver_time_limit_s` | 60 |
| `solver_gap` | 0.01 |
| `Wk0_Monday_date` | the plan-start anchor (a real date) |

**To change a parameter:** open the workbook → `Cost_Policy` tab → edit the
`value` cell → save → re-run. (Or pass `--time-limit` / `--gap` on the command
line for a one-off.)

---

## 5. The objective (what "cheapest" means)

```
minimize  CHANGEOVER_COST + EXTERNAL_WH_COST + LOST_SALES_PENALTY  (+ small UNDER_SS_PENALTY)
```

- **Changeover** = Σ changeover hours × `changeover_cost_per_hour` (hours are
  sequence-dependent, from the matrix; a full CIP costs 8× a rinse).
- **External WH** = `max(0, peak_pallets − 9,000) × 320` (a soft, *priced*
  ceiling, not a hard wall).
- **Lost sales** = Σ `unmet_cartons × margin × priority_weight` — a **relief
  valve only**. The solver meets 100% of sales whenever physically possible;
  when capacity is genuinely exceeded it sheds the **lowest-priority** SKUs
  first (high-risk SKUs are expensive to drop).
- **Under-SS** = a small nudge to spend genuinely spare capacity rebuilding
  safety stock (priority-weighted) instead of idling lines.

### Hard constraints (inviolable)

Line-hours, line→SKU eligibility, **pasteurizer P3/P6 coupling**, the
**5-day QC release**, and the **4-hour minimum run** — see `SOLVER_SPEC.md` §5.

---

## 6. Outputs

### `plan_output.xlsx`

| Sheet | Contents |
|-------|----------|
| `MPS_Wk1` | Per line, the run sequence: seq, code, product, family, qty (cartons & tons), pallets, changeover hours, **run start/end as real date-times**, plan day. |
| `Cost_Breakdown` | Changeover / external-WH / lost-sales / under-SS / **total**; external pallets; #runs; total changeover hours; lost cartons; peak pallets. |
| `WH_Outlook` | 14-day pallet occupancy vs the 9,000 cap + external pallets. |
| `DRP_vs_Available` | Cumulative available-to-ship (Tiba opening + 5-day-lagged releases) vs cumulative shipment plan, by day. |
| `RCCP_13wk` | Weekly capacity utilisation by line / line-group / pasteurizer. |
| `Requirements` | Per SKU: sales, Tiba SS, target, projected opening, MIN/FINAL/MAX, cycle stock (excluded), planned production, lost sales. |
| `Material_Requirements` | Wk1–Wk12 production → raw (liters) & pack material needs. |

### `plan.json` (stable keys for the web UI)

```
meta                 { plan_start_date, wk1_dates[], stage1_status,
                       stage2_status, n_skus, n_lines, warnings[] }
mps_wk1              [ { line, plan_day, seq, code, product, brand, family,
                         size, qty_cartons, qty_tons, pallets,
                         changeover_hours, run_hours, run_start, run_end } ]
cost_breakdown      [ { item, value } ]
wh_outlook          [ { date, pallets, in_house_cap, external_pallets } ]
drp_vs_available    [ { date, cumulative_available,
                         cumulative_shipment_plan, tiba_on_hand, feasible } ]
rccp_13wk           [ { week, resource_type, resource, group,
                         used_hours, avail_hours, utilisation } ]
requirements        [ { code, product, brand, group, priority_rank,
                         wk1_sales, tiba_safety_stock, tiba_target,
                         projected_opening, requirement_MIN/FINAL/MAX,
                         cycle_stock_excluded, planned_production, lost_sales } ]
material_requirements [ { week, cartons, raw_liters, packs, tons } ]
```

---

## 7. Modelling notes & honest simplifications

The code favours **correctness and transparency** over cleverness, and prints
intermediate numbers so you can validate them. Where the spec's continuous
reality is approximated for a tractable daily model, it's documented in the
code and here:

- **Integer-exact time.** Stage-1 works in "carton-equivalents" (cartons +
  changeover-hours × line speed). Line speeds are whole cartons/h, so the whole
  model stays integer/exact — no rounding drift.
- **Changeovers are sequenced *within* each production day.** Each day starts
  from a clean (overnight-CIP) line, so the first run of a day carries no
  changeover. Sequence-dependent changeover hours (from the matrix, bumped to
  ≥ intermediate on a size or brand change) apply between consecutive runs.
- **Pasteurizer coupling** (P1/P2/P3/P6, including the P3 & P6 two-group
  bottleneck) is enforced as a **daily volume ceiling** = rated L/h × effective
  daily hours — the tractable daily-bucket analogue of the simultaneous L/h
  limit.
- **5-day QC release.** Production becomes shippable 5 calendar days after
  completion; this gates the plant→Tiba supply curve (`DRP_vs_Available`).
  Drop-point **sales** are served from Tiba's existing safety stock (the
  projected Wk1 opening), so lost sales reflect genuine *capacity* shortage,
  not the QC hold.
- **Cycle stock (DBNR)** is **reported only** — it is not part of the production
  requirement (spec §8).
- **Stage-2 (Wk2–12)** is a continuous rough-cut LP (HiGHS): it sizes capacity
  and materials but does **not** sequence runs or model changeovers.

### When it says "infeasible"

True infeasibility is rare (lost sales are a relief valve), so it usually means
a data problem. The solver prints a plain-language guess at the binding cause
(e.g. "SKU X has demand but no eligible line"). Check eligibility, line speeds,
availability, and pasteurizer rates.

---

## 8. Project layout

```
solver/
  config.py      parameters & defaults (sourced from Cost_Policy)
  datamodel.py   typed SKU / Line / Pasteurizer / ParsedData
  flavors.py     flavor classification + changeover rule
  template.py    sample / fillable workbook generator
  parse.py       workbook -> ParsedData (tolerant, never crashes on blanks)
  calc.py        COV, safety stock, cycle stock, PSI bridge, requirements
  stage2.py      weekly Wk2-12 rough-cut LP (HiGHS)
  stage1.py      daily Wk1 sequencing MILP (CP-SAT)
  outputs.py     plan_output.xlsx + plan.json writers
  main.py        CLI orchestrator
```
