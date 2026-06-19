"""Stage-2: weekly rough-cut model for Wk2..Wk12 (spec §3 / BUILD step 2).

A continuous LP solved with HiGHS.  It does NOT sequence runs or model
changeovers — it answers the rough-cut questions:

  * Can each week's demand + safety-stock target be met within weekly
    line-hours and pasteurizer L/h?  (RCCP capacity outlook)
  * What raw & pack material is required each week?  (for RPM planners)

Decisions: production per (SKU, line, week); ending inventory; lost sales;
safety-stock shortfall.  Objective: heavily penalise lost sales, lightly
penalise under-safety-stock, and apply a tiny production cost so the solver
makes only what is needed (clean, interpretable utilisation).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

import highspy

from .calc import SKUCalc
from .datamodel import ParsedData

HOURS_PER_WEEK = 168.0
WEEKS = list(range(2, 13))  # Wk2..Wk12
TINY_PROD_COST = 0.001       # nudge: don't overproduce when capacity is free


@dataclass
class Stage2Result:
    status: str
    production: Dict[tuple, float]               # (code, line, week) -> cartons
    lost_sales: Dict[tuple, float]               # (code, week) -> cartons
    ss_short: Dict[tuple, float]                 # (code, week) -> cartons
    ending_inv: Dict[tuple, float]               # (code, week) -> cartons
    line_util: Dict[tuple, dict]                 # (line, week) -> {used, avail, util}
    past_util: Dict[tuple, dict]                 # (past, week) -> {used_L, avail_L, util}
    group_util: Dict[tuple, dict]                # (group, week) -> {used, avail, util}
    materials: Dict[int, dict]                   # week -> {raw_liters, packs, tons, cartons}
    warnings: List[str] = field(default_factory=list)


def _ss_target(data: ParsedData, calcs: Dict[str, SKUCalc], code: str, week: int) -> float:
    """Rolling Tiba target for a future week (base cover + safety stock).

    Sized on the average of the next 4 weeks' demand from `week`, mirroring the
    Wk1 logic in calc.py so the outlook is consistent.
    """
    p = data.params
    dem = data.demand.get(code, {})
    nxt = [dem.get(w, 0.0) for w in range(week, week + 4)]
    mean_weekly = sum(nxt) / 4.0 if nxt else 0.0
    base = (p.Tiba_base_cover_days / 7.0) * mean_weekly
    # reuse the SKU's safety stock (sigma-based) — roughly constant across weeks
    return base + calcs[code].safety_stock


def solve_stage2(data: ParsedData, calcs: Dict[str, SKUCalc]) -> Stage2Result:
    p = data.params
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("time_limit", float(p.solver_time_limit_s))

    prod: Dict[tuple, object] = {}
    unmet: Dict[tuple, object] = {}
    short: Dict[tuple, object] = {}
    inv: Dict[tuple, object] = {}

    codes = list(data.skus.keys())

    # --- variables ----------------------------------------------------
    for code in codes:
        for w in WEEKS:
            for ln in data.lines_for_sku(code):
                prod[(code, ln, w)] = h.addVariable(lb=0.0, name=f"p_{code}_{ln}_{w}")
            unmet[(code, w)] = h.addVariable(lb=0.0, name=f"u_{code}_{w}")
            short[(code, w)] = h.addVariable(lb=0.0, name=f"s_{code}_{w}")
            inv[(code, w)] = h.addVariable(lb=0.0, name=f"i_{code}_{w}")

    # --- inventory balance & demand satisfaction ----------------------
    # opening for Wk2 = projected Wk1 opening (best single estimate of network
    # on-hand entering the rough-cut horizon).  Documented as a rough-cut assumption.
    for code in codes:
        prev = calcs[code].projected_wk1_opening
        for w in WEEKS:
            made = sum(prod[(code, ln, w)] for ln in data.lines_for_sku(code))
            dem = data.demand.get(code, {}).get(w, 0.0)
            # inv = prev + made - (dem - unmet)
            h.addConstr(inv[(code, w)] == prev + made - dem + unmet[(code, w)])
            # safety-stock soft floor: inv + shortfall >= target
            tgt = _ss_target(data, calcs, code, w)
            h.addConstr(inv[(code, w)] + short[(code, w)] >= tgt)
            prev = inv[(code, w)]

    # --- line-hour capacity (spec §5.1) -------------------------------
    for ln, lo in data.lines.items():
        speed = lo.speed_cartons_h or 1.0
        for w in WEEKS:
            avail = data.availability.get(ln, {}).get(f"Wk{w}", 1.0)
            cap_h = HOURS_PER_WEEK * avail * lo.OEE
            used_h = sum(prod[(code, ln, w)] * (1.0 / speed)
                         for code in codes if (code, ln, w) in prod)
            if isinstance(used_h, (int, float)):
                continue
            h.addConstr(used_h <= cap_h)

    # --- pasteurizer L/h coupling as weekly volume (spec §5.3) ---------
    for pname, ps in data.pasteurizers.items():
        if ps.rated_L_h <= 0:
            continue
        for w in WEEKS:
            cap_L = ps.rated_L_h * HOURS_PER_WEEK
            terms = []
            for ln in ps.feeds_lines:
                for code in codes:
                    if (code, ln, w) in prod:
                        terms.append(prod[(code, ln, w)] * data.skus[code].liters_per_carton)
            if terms:
                h.addConstr(sum(terms) <= cap_L)

    # --- objective ----------------------------------------------------
    obj = None
    for code in codes:
        sku = data.skus[code]
        lost_pen = p.lost_sales_multiplier * sku.margin_EGP_per_carton * sku.priority_weight
        ss_pen = p.under_ss_penalty_per_carton * sku.priority_weight
        for w in WEEKS:
            term = lost_pen * unmet[(code, w)] + ss_pen * short[(code, w)]
            for ln in data.lines_for_sku(code):
                term = term + TINY_PROD_COST * prod[(code, ln, w)]
            obj = term if obj is None else obj + term
    h.minimize(obj)

    status = h.getModelStatus()
    status_str = str(status).split(".")[-1]

    # --- extract ------------------------------------------------------
    def v(var):
        return max(0.0, float(h.val(var)))

    production = {k: v(var) for k, var in prod.items()}
    lost = {k: v(var) for k, var in unmet.items()}
    sshort = {k: v(var) for k, var in short.items()}
    endinv = {k: v(var) for k, var in inv.items()}

    line_util, past_util, group_util, materials = _summaries(
        data, production, codes)

    return Stage2Result(
        status=status_str, production=production, lost_sales=lost,
        ss_short=sshort, ending_inv=endinv, line_util=line_util,
        past_util=past_util, group_util=group_util, materials=materials,
    )


def _summaries(data: ParsedData, production: Dict[tuple, float], codes):
    line_util: Dict[tuple, dict] = {}
    for ln, lo in data.lines.items():
        speed = lo.speed_cartons_h or 1.0
        for w in WEEKS:
            avail = data.availability.get(ln, {}).get(f"Wk{w}", 1.0)
            cap_h = HOURS_PER_WEEK * avail * lo.OEE
            used = sum(production.get((c, ln, w), 0.0) for c in codes) / speed
            line_util[(ln, w)] = {
                "used_h": used, "avail_h": cap_h,
                "util": (used / cap_h) if cap_h > 0 else 0.0,
            }

    past_util: Dict[tuple, dict] = {}
    for pname, ps in data.pasteurizers.items():
        for w in WEEKS:
            cap_L = ps.rated_L_h * HOURS_PER_WEEK
            used_L = sum(production.get((c, ln, w), 0.0) * data.skus[c].liters_per_carton
                         for ln in ps.feeds_lines for c in codes)
            past_util[(pname, w)] = {
                "used_L": used_L, "avail_L": cap_L,
                "util": (used_L / cap_L) if cap_L > 0 else 0.0,
            }

    group_util: Dict[tuple, dict] = {}
    groups = sorted({lo.group for lo in data.lines.values()})
    for g in groups:
        glines = [ln for ln, lo in data.lines.items() if lo.group == g]
        for w in WEEKS:
            cap = sum(line_util[(ln, w)]["avail_h"] for ln in glines)
            used = sum(line_util[(ln, w)]["used_h"] for ln in glines)
            group_util[(g, w)] = {
                "used_h": used, "avail_h": cap,
                "util": (used / cap) if cap > 0 else 0.0,
            }

    materials: Dict[int, dict] = {}
    for w in WEEKS:
        raw_L = packs = tons = cartons = 0.0
        for c in codes:
            made = sum(production.get((c, ln, w), 0.0) for ln in data.lines_for_sku(c))
            sku = data.skus[c]
            raw_L += made * sku.liters_per_carton
            packs += made * sku.packs_per_carton
            tons += made * sku.t_per_carton
            cartons += made
        materials[w] = {"raw_liters": raw_L, "packs": packs, "tons": tons, "cartons": cartons}

    return line_util, past_util, group_util, materials


def print_stage2_summary(res: Stage2Result, data: ParsedData) -> None:
    print(f"\nStage-2 (weekly Wk2..12) status: {res.status}")
    total_lost = sum(res.lost_sales.values())
    print(f"  total lost sales over horizon (cartons): {total_lost:,.0f}")
    # peak utilisation by group across the horizon
    print("  peak line-group utilisation across Wk2..12:")
    groups = sorted({lo.group for lo in data.lines.values()})
    for g in groups:
        peak = max(res.group_util[(g, w)]["util"] for w in WEEKS)
        print(f"    {g:<10} {peak*100:5.1f}%")
    print("  peak pasteurizer utilisation:")
    for pname in sorted(data.pasteurizers):
        peak = max(res.past_util[(pname, w)]["util"] for w in WEEKS)
        print(f"    {pname:<4} {peak*100:5.1f}%")
