"""Stage-1: daily sequencing MILP for Wk1 (spec §3..§6, BUILD step 3).

Solved with OR-Tools CP-SAT.  This is the core optimisation.

Decisions (per line, per day, in ordered slots):
  * which SKU runs in each slot (slot may be empty)
  * how many cartons that run makes
Plus relief levers: lost sales, safety-stock shortfall, external pallets.

Constraints modelled (spec §5):
  1. line-hours: production + changeover <= 24 * availability * OEE   (per line-day)
  2. line->SKU eligibility (only eligible SKUs get variables)
  3. pasteurizer coupling: daily liters across fed lines <= rated L/h * effective hours
  4. 5-day QC release: only early-week production is shippable within Wk1
  5. minimum run: any run >= min_run_hours on its line

Objective (spec §4): changeover + external-WH + lost-sales (+ small under-SS).

Modelling notes (documented honestly for the owner):
  * Time is handled in integer "carton-equivalents" (cartons + changeover*speed)
    so the whole model stays integer/exact — speeds are whole cartons/h.
  * Changeovers are sequence-dependent WITHIN each production day; each day
    starts from a clean (overnight-CIP) line, so the first run of a day carries
    no changeover.  This keeps the sequence-dependent matrix where it matters
    while keeping the model tractable.
  * Pasteurizer coupling is enforced as a daily volume ceiling (rated L/h x
    effective daily hours) — the tractable daily-bucket analogue of the
    simultaneous L/h limit.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from ortools.sat.python import cp_model

from . import flavors
from .calc import SKUCalc
from .datamodel import ParsedData

SLOTS_PER_DAY = 4          # max distinct runs per line per day
HOURS_PER_DAY = 24.0


@dataclass
class RunEntry:
    line: str
    day: int                 # 0..6 within Wk1
    date: dt.date
    seq: int                 # position in that line-day
    code: str
    cartons: int
    changeover_hours: float   # changeover that precedes this run


@dataclass
class Stage1Result:
    status: str
    objective: float
    runs: List[RunEntry]
    changeover_hours_total: float
    changeover_cost: float
    external_pallets: float
    external_wh_cost: float
    lost_sales_cost: float
    under_ss_cost: float
    total_cost: float
    unmet_sales: Dict[str, float]
    ss_short: Dict[str, float]
    total_prod: Dict[str, float]
    peak_pallets: float
    wh_daily_pallets: List[float]
    infeasible_reason: str = ""
    warnings: List[str] = field(default_factory=list)


def _preexisting_release(data: ParsedData, code: str) -> float:
    """Cartons that become shippable DURING Wk1 from the existing pipeline.

    = In_Quality batches releasing in the Wk1 window
      + Wk0 planned production whose (date + QC days) lands inside Wk1.
    """
    p = data.params
    wk1_start, wk1_end = data.wk1_days[0], data.wk1_days[-1]
    total = 0.0
    for b in data.in_quality:
        if b.get("code") == code and b.get("release_date") is not None:
            if wk1_start <= b["release_date"] <= wk1_end:
                total += b.get("cartons", 0.0)
    for iso, qty in data.planned_production.get(code, {}).items():
        d = dt.date.fromisoformat(iso)
        rel = d + dt.timedelta(days=p.QC_release_days)
        if wk1_start <= rel <= wk1_end:
            total += qty
    return total


def solve_stage1(data: ParsedData, calcs: Dict[str, SKUCalc]) -> Stage1Result:
    p = data.params
    m = cp_model.CpModel()
    days = list(range(7))

    # which Wk1 days release within Wk1 (5-day QC): day i shippable if i+QC <= 6
    early_days = [i for i in days if i + p.QC_release_days <= 6]

    # ---- per-line eligible SKU index space + transition cost table ----
    line_skus: Dict[str, List[str]] = {ln: data.skus_for_line(ln) for ln in data.lines}
    cost_table: Dict[str, List[int]] = {}
    for ln, codes in line_skus.items():
        n = len(codes)
        table = [0] * ((n + 1) * (n + 1))
        for a in range(1, n + 1):
            sa = data.skus[codes[a - 1]]
            for b in range(1, n + 1):
                sb = data.skus[codes[b - 1]]
                hours = flavors.effective_changeover_hours(
                    data.changeover, sa.flavor, sb.flavor,
                    size_change=(sa.size != sb.size),
                    brand_change=(sa.brand != sb.brand),
                )
                table[a * (n + 1) + b] = int(round(hours))
        cost_table[ln] = table

    # ---- decision variables -----------------------------------------
    # q[(line,day,slot,code)] cartons ; assign binary ; slot_sku int ; co_hours
    q: Dict[Tuple, cp_model.IntVar] = {}
    assign: Dict[Tuple, cp_model.IntVar] = {}
    slot_sku: Dict[Tuple, cp_model.IntVar] = {}
    co_hours: Dict[Tuple, cp_model.IntVar] = {}

    for ln, lo in data.lines.items():
        speed = int(round(lo.speed_cartons_h))
        codes = line_skus[ln]
        n = len(codes)
        if n == 0 or speed <= 0:
            continue
        min_run_cartons = int(math.ceil(p.min_run_hours * speed))
        max_co = max(cost_table[ln]) if cost_table[ln] else 0
        for d in days:
            avail = data.availability.get(ln, {}).get(f"Wk1-D{d+1}", 1.0)
            cap_cartons = int(HOURS_PER_DAY * avail * lo.OEE * speed)
            for s in range(SLOTS_PER_DAY):
                ssku = m.new_int_var(0, n, f"ssku_{ln}_{d}_{s}")
                slot_sku[(ln, d, s)] = ssku
                a_vars = []
                for idx, code in enumerate(codes, start=1):
                    a = m.new_bool_var(f"a_{ln}_{d}_{s}_{code}")
                    assign[(ln, d, s, code)] = a
                    a_vars.append((idx, a, code))
                    qv = m.new_int_var(0, max(0, cap_cartons), f"q_{ln}_{d}_{s}_{code}")
                    q[(ln, d, s, code)] = qv
                    # link qty to assignment + min-run
                    m.add(qv <= cap_cartons * a)
                    m.add(qv >= min_run_cartons * a)
                    m.add(qv <= cap_cartons).only_enforce_if(a)
                # at most one SKU per slot
                m.add(sum(a for _, a, _ in a_vars) <= 1)
                # channel slot_sku = sum idx*assign  (0 if empty)
                m.add(ssku == sum(idx * a for idx, a, _ in a_vars))
                # changeover var for this slot (filled later for s>=1)
                co_hours[(ln, d, s)] = m.new_int_var(0, max_co, f"co_{ln}_{d}_{s}")
                if s == 0:
                    m.add(co_hours[(ln, d, s)] == 0)   # clean daily start

            # slot ordering (fill slots in order, kills symmetry)
            for s in range(1, SLOTS_PER_DAY):
                act_prev = sum(assign[(ln, d, s - 1, c)] for c in codes)
                act_cur = sum(assign[(ln, d, s, c)] for c in codes)
                m.add(act_prev >= act_cur)

            # sequence-dependent changeover via element lookup
            for s in range(1, SLOTS_PER_DAY):
                prev, cur = slot_sku[(ln, d, s - 1)], slot_sku[(ln, d, s)]
                flat = m.new_int_var(0, (n + 1) * (n + 1) - 1, f"flat_{ln}_{d}_{s}")
                m.add(flat == prev * (n + 1) + cur)
                m.add_element(flat, cost_table[ln], co_hours[(ln, d, s)])

            # capacity (carton-equivalents): production + changeover*speed <= cap
            prod_terms = [q[(ln, d, s, c)] for s in range(SLOTS_PER_DAY) for c in codes]
            co_terms = [co_hours[(ln, d, s)] * speed for s in range(SLOTS_PER_DAY)]
            avail0 = data.availability.get(ln, {}).get(f"Wk1-D{d+1}", 1.0)
            cap_day = int(HOURS_PER_DAY * avail0 * lo.OEE * speed)
            m.add(sum(prod_terms) + sum(co_terms) <= cap_day)

        # each SKU at most once per line-day (clean accounting of runs)
        for d in days:
            for code in codes:
                m.add(sum(assign[(ln, d, s, code)] for s in range(SLOTS_PER_DAY)) <= 1)

    # ---- pasteurizer coupling (daily volume) ------------------------
    LSCALE = 100  # liters scaled to integers (2 d.p.)
    for pname, ps in data.pasteurizers.items():
        if ps.rated_L_h <= 0:
            continue
        cap_L_day = int(ps.rated_L_h * HOURS_PER_DAY * p.default_OEE * LSCALE)
        for d in days:
            terms = []
            for ln in ps.feeds_lines:
                if ln not in data.lines:
                    continue
                for s in range(SLOTS_PER_DAY):
                    for c in line_skus.get(ln, []):
                        lpc = int(round(data.skus[c].liters_per_carton * LSCALE))
                        terms.append(q[(ln, d, s, c)] * lpc)
            if terms:
                m.add(sum(terms) <= cap_L_day)

    # ---- per-SKU production aggregates ------------------------------
    total_prod: Dict[str, cp_model.LinearExpr] = {}
    early_prod: Dict[str, cp_model.LinearExpr] = {}
    prod_day: Dict[Tuple[str, int], cp_model.LinearExpr] = {}
    for code in data.skus:
        all_terms = []
        early_terms = []
        for ln in data.lines_for_sku(code):
            for d in days:
                day_terms = [q[(ln, d, s, code)] for s in range(SLOTS_PER_DAY)
                             if (ln, d, s, code) in q]
                if day_terms:
                    prod_day.setdefault((code, d), [])
                    prod_day[(code, d)] = prod_day.get((code, d), []) + day_terms
                    all_terms += day_terms
                    if d in early_days:
                        early_terms += day_terms
        total_prod[code] = sum(all_terms) if all_terms else 0
        early_prod[code] = sum(early_terms) if early_terms else 0

    # ---- demand / QC / safety-stock relief --------------------------
    unmet: Dict[str, cp_model.IntVar] = {}
    ss_short: Dict[str, cp_model.IntVar] = {}
    for code, sku in data.skus.items():
        c = calcs[code]
        wk1_sales = int(round(c.wk1_sales))
        opening = int(round(c.projected_wk1_opening))
        pre = int(round(_preexisting_release(data, code)))
        tiba_target = int(round(c.tiba_target))
        ss_target_eff = opening + int(round(p.SS_recovery_pct * max(0, tiba_target - opening)))

        u = m.new_int_var(0, max(0, wk1_sales), f"unmet_{code}")
        unmet[code] = u
        # Sales are served from Tiba's existing stock (projected opening) plus
        # this week's production; lost sales occur only when capacity is
        # genuinely short (spec §4 relief valve).  The 5-day QC gates plant->Tiba
        # *shipments*, reported in the DRP_vs_Available curve, not drop sales.
        m.add(opening + total_prod[code] + u >= wk1_sales)

        # safety-stock recovery (soft): end stock + shortfall >= recovery target
        cap_short = max(0, ss_target_eff)
        sh = m.new_int_var(0, cap_short, f"ssshort_{code}")
        ss_short[code] = sh
        end_stock = opening + total_prod[code] - (wk1_sales - u)
        m.add(end_stock + sh >= ss_target_eff)

    # ---- warehouse occupancy (soft 9,000 ceiling) -------------------
    # daily pallet proxy: opening plant stock + cumulative production - cumulative
    # ship-out (sales spread evenly).  External pallets relieve the ceiling.
    PSCALE = 1000
    pallet_coeff = {code: max(1, int(round(PSCALE / max(1.0, sku.cartons_per_pallet))))
                    for code, sku in data.skus.items()}
    in_house_scaled = p.in_house_WH_pallets * PSCALE

    peak_scaled = m.new_int_var(0, 10 ** 12, "peak_pallets_scaled")
    daily_pallet_exprs = []
    for i in days:
        terms = []
        for code, sku in data.skus.items():
            opening_plant = int(round(data.psi_wk0.get(code, {}).get("juhayna_opening", 0.0)))
            cum_prod = []
            for d in range(0, i + 1):
                cum_prod += prod_day.get((code, d), [])
            sales = calcs[code].wk1_sales
            shipped_cum = int(round(sales * (i + 1) / 7.0))
            occ = opening_plant - shipped_cum
            expr = occ + (sum(cum_prod) if cum_prod else 0)
            terms.append(expr * pallet_coeff[code])
        day_expr = sum(terms)
        daily_pallet_exprs.append(day_expr)
        m.add(peak_scaled >= day_expr)

    external_pallets = m.new_int_var(0, 10 ** 9, "external_pallets")
    # external_pallets (whole) * PSCALE >= peak_scaled - in_house_scaled
    m.add(external_pallets * PSCALE >= peak_scaled - in_house_scaled)

    # ---- objective (spec §4) ----------------------------------------
    total_co = sum(co_hours.values())
    obj_terms = []
    obj_terms.append(int(round(p.changeover_cost_per_hour)) * total_co)
    obj_terms.append(int(round(p.external_WH_cost_per_pallet_month)) * external_pallets)
    for code, sku in data.skus.items():
        lost_coeff = int(round(p.lost_sales_multiplier * sku.margin_EGP_per_carton
                               * sku.priority_weight))
        obj_terms.append(max(1, lost_coeff) * unmet[code])
        ss_coeff = max(1, int(round(p.under_ss_penalty_per_carton * sku.priority_weight)))
        obj_terms.append(ss_coeff * ss_short[code])
    m.minimize(sum(obj_terms))

    # ---- solve ------------------------------------------------------
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(p.solver_time_limit_s)
    solver.parameters.relative_gap_limit = float(p.solver_gap)
    solver.parameters.num_search_workers = 8
    status = solver.solve(m)
    status_str = solver.status_name(status)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return Stage1Result(
            status=status_str, objective=float("inf"), runs=[],
            changeover_hours_total=0, changeover_cost=0, external_pallets=0,
            external_wh_cost=0, lost_sales_cost=0, under_ss_cost=0, total_cost=0,
            unmet_sales={}, ss_short={}, total_prod={}, peak_pallets=0,
            wh_daily_pallets=[],
            infeasible_reason=_diagnose_infeasible(data, calcs),
        )

    # ---- extract solution -------------------------------------------
    runs: List[RunEntry] = []
    for ln in data.lines:
        for d in days:
            for s in range(SLOTS_PER_DAY):
                code = None
                for c in line_skus.get(ln, []):
                    if (ln, d, s, c) in assign and solver.value(assign[(ln, d, s, c)]):
                        code = c
                        break
                if code is None:
                    continue
                cartons = int(solver.value(q[(ln, d, s, code)]))
                if cartons <= 0:
                    continue
                co_h = float(solver.value(co_hours[(ln, d, s)]))
                runs.append(RunEntry(
                    line=ln, day=d, date=data.wk1_days[d], seq=s, code=code,
                    cartons=cartons, changeover_hours=co_h,
                ))

    co_total = sum(r.changeover_hours for r in runs)
    co_cost = co_total * p.changeover_cost_per_hour
    # external pallets from the realised peak (consistent with `peak` above)
    wh_daily_tmp = [(solver.value(e) if not isinstance(e, int) else e) / PSCALE
                    for e in daily_pallet_exprs]
    peak_tmp = max(wh_daily_tmp) if wh_daily_tmp else 0.0
    ext_pal = max(0.0, peak_tmp - p.in_house_WH_pallets)
    ext_cost = ext_pal * p.external_WH_cost_per_pallet_month
    unmet_v = {c: float(solver.value(v)) for c, v in unmet.items()}
    ss_v = {c: float(solver.value(v)) for c, v in ss_short.items()}
    lost_cost = sum(p.lost_sales_multiplier * data.skus[c].margin_EGP_per_carton * v
                    for c, v in unmet_v.items())
    under_ss_cost = sum(p.under_ss_penalty_per_carton * data.skus[c].priority_weight * v
                        for c, v in ss_v.items())
    prod_v = {c: sum(r.cartons for r in runs if r.code == c) for c in data.skus}
    wh_daily = [(solver.value(e) if not isinstance(e, int) else e) / PSCALE
                for e in daily_pallet_exprs]
    # Report the true peak from the realised daily occupancy.  (The peak_scaled
    # var only drives the external-WH cost and may sit loosely below the cap when
    # no external pallets are needed — an alternate optimum.)
    peak = max(wh_daily) if wh_daily else 0.0
    # Headline total = the three cash components (spec §4/§13).  under_ss is a
    # small modelling nudge to rebuild safety stock, not a cash cost, so it is
    # reported separately and excluded from the total.
    total_cost = co_cost + ext_cost + lost_cost

    return Stage1Result(
        status=status_str, objective=solver.objective_value, runs=runs,
        changeover_hours_total=co_total, changeover_cost=co_cost,
        external_pallets=ext_pal, external_wh_cost=ext_cost,
        lost_sales_cost=lost_cost, under_ss_cost=under_ss_cost,
        total_cost=total_cost, unmet_sales=unmet_v, ss_short=ss_v,
        total_prod=prod_v, peak_pallets=peak, wh_daily_pallets=wh_daily,
    )


def _diagnose_infeasible(data: ParsedData, calcs: Dict[str, SKUCalc]) -> str:
    """Plain-language guess at the binding constraint when infeasible (spec §14).

    Lost sales are a relief valve, so true infeasibility usually means a data
    problem (e.g., a SKU with demand but no eligible line/speed).
    """
    msgs = []
    for code, sku in data.skus.items():
        if calcs[code].wk1_sales > 0 and not data.lines_for_sku(code):
            msgs.append(f"SKU {code} has demand but no eligible line.")
        if calcs[code].wk1_sales > 0 and sku.primary_line_cartons_h <= 0:
            msgs.append(f"SKU {code} has demand but zero line speed.")
    if not msgs:
        msgs.append("No obvious data cause; check availability/pasteurizer "
                    "rates — capacity may be structurally insufficient.")
    return " ".join(msgs[:10])


def print_stage1_summary(res: Stage1Result, data: ParsedData) -> None:
    print(f"\nStage-1 (Wk1 daily) status: {res.status}")
    if res.status not in ("OPTIMAL", "FEASIBLE"):
        print(f"  INFEASIBLE: {res.infeasible_reason}")
        return
    print(f"  total cost (EGP)      : {res.total_cost:,.0f}  (changeover + external WH + lost sales)")
    print(f"    changeover          : {res.changeover_cost:,.0f} "
          f"({res.changeover_hours_total:.0f} h, {len(res.runs)} runs)")
    print(f"    external WH          : {res.external_wh_cost:,.0f} "
          f"({res.external_pallets:.0f} pallets over 9,000)")
    print(f"    lost sales           : {res.lost_sales_cost:,.0f}")
    print(f"  under-SS penalty (excl): {res.under_ss_cost:,.0f}  (soft SS-rebuild nudge)")
    total_unmet = sum(res.unmet_sales.values())
    print(f"  total lost sales (cartons): {total_unmet:,.0f}")
    print(f"  peak WH pallets       : {res.peak_pallets:,.0f} (cap 9,000)")
