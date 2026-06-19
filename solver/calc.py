"""Derived business calculations (spec §8) and the Step-1 parse summary.

These are pure functions over `ParsedData` — no optimisation here.  They produce
the safety-stock targets, projected Wk1 opening, cycle stock (reported only) and
the Wk1 production requirement that the Stage-1 model must meet.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Dict

from .datamodel import (GROUP_235, GROUP_CB, GROUP_PURE, GROUP_SMALL, ParsedData)


@dataclass
class SKUCalc:
    """All derived numbers for one SKU (cartons unless noted)."""

    code: str
    sigma_error: float          # stdev of (actual - forecast)
    cov: float                  # coefficient of variation
    mean_weekly_demand: float   # avg of Wk1..Wk4
    safety_stock: float         # Tiba SS = z * sigma * sqrt(LT)
    tiba_base: float            # base cover stock at Tiba
    tiba_target: float          # tiba_base + safety_stock
    projected_wk1_opening: float
    cycle_stock: float          # DBNR — REPORTED ONLY, excluded from target
    wk1_sales: float            # Wk1 forecast demand
    requirement_min: float      # 50% SS recovery
    requirement_final: float    # slider recovery%
    requirement_max: float      # 100% SS recovery


def _dbnr_days(group: str, p) -> int:
    """DBNR cycle-stock days for a group, matched tolerantly by label."""
    g = str(group).lower()
    if "pure" in g:
        return p.dbnr_days_pure
    if "235" in g:
        return p.dbnr_days_235
    if "small" in g or "200" in g or "225" in g:
        return p.dbnr_days_small
    if "classic" in g or "bekhero" in g:
        return p.dbnr_days_classic
    return p.dbnr_days_classic


def compute_sku_calcs(data: ParsedData) -> Dict[str, SKUCalc]:
    p = data.params
    out: Dict[str, SKUCalc] = {}

    for code, sku in data.skus.items():
        dem = data.demand.get(code, {})
        # mean of next 4 weeks (Wk1..Wk4), per spec §8
        next4 = [dem.get(w, 0.0) for w in (1, 2, 3, 4)]
        mean_weekly = sum(next4) / 4.0 if next4 else 0.0

        # --- sigma_error / COV -------------------------------------
        hist = data.ss_history.get(code, [])
        if len(hist) >= 2:
            sigma = statistics.pstdev(hist) if len(hist) < 2 else statistics.stdev(hist)
            mean_actual = mean_weekly  # proxy denominator
            cov = (sigma / mean_actual) if mean_actual > 0 else p.default_COV
        else:
            # fallback: default COV applied to demand (spec §8)
            cov = p.default_COV
            sigma = p.default_COV * mean_weekly

        # --- safety stock (Tiba) -----------------------------------
        ss = p.service_z * sigma * math.sqrt(p.Tiba_lead_time_weeks)
        daily = mean_weekly / 7.0
        tiba_base = (p.Tiba_base_cover_days / 7.0) * mean_weekly
        tiba_target = tiba_base + ss

        # --- projected Wk1 opening (PSI bridge) --------------------
        proj_open = _project_wk1_opening(data, code)

        # --- cycle stock (DBNR) — reported only --------------------
        dbnr = _dbnr_days(sku.group, p)
        cycle = dbnr * daily
        # floor by the 4-hour minimum run on the primary line (spec §8)
        min_run_cartons = p.min_run_hours * (sku.primary_line_cartons_h or 0.0)
        cycle = max(cycle, min_run_cartons)

        # --- requirement (Wk1 target) ------------------------------
        wk1_sales = dem.get(1, 0.0)
        gap = max(0.0, tiba_target - proj_open)
        req_min = wk1_sales + 0.50 * gap
        req_final = wk1_sales + p.SS_recovery_pct * gap
        req_max = wk1_sales + 1.00 * gap

        out[code] = SKUCalc(
            code=code, sigma_error=sigma, cov=cov, mean_weekly_demand=mean_weekly,
            safety_stock=ss, tiba_base=tiba_base, tiba_target=tiba_target,
            projected_wk1_opening=proj_open, cycle_stock=cycle, wk1_sales=wk1_sales,
            requirement_min=req_min, requirement_final=req_final, requirement_max=req_max,
        )
    return out


def _project_wk1_opening(data: ParsedData, code: str) -> float:
    """PSI Wk0 bridge -> projected Wk1 opening (Juhayna + Tiba), spec §8/§10.

    Juhayna closing = opening + production - shipped_to_Tiba
    Tiba   closing  = opening + received   - sellout
    Projected Wk1 opening = both closings combined (network on-hand).
    Plus any In_Quality / Planned Wk0 production that releases by Wk1 Monday.
    """
    psi = data.psi_wk0.get(code, {})
    # Prefer the owner's pre-computed projected opening when the workbook carries
    # it (the green projWk1_open_TOTAL cell), so the solver matches what they see.
    proj_total = psi.get("proj_total", 0.0)
    if proj_total and proj_total > 0:
        return proj_total
    juh_open = psi.get("juhayna_opening", 0.0)
    tiba_open = psi.get("tiba_opening", 0.0)
    production = psi.get("wk0_production", 0.0)
    shipped = psi.get("ship_to_tiba", 0.0)
    sellout = psi.get("sellout", 0.0)

    juh_close = juh_open + production - shipped
    tiba_close = tiba_open + shipped - sellout  # received == shipped to Tiba
    network = max(0.0, juh_close) + max(0.0, tiba_close)
    return network


def total_weekly_demand(data: ParsedData, week: int) -> float:
    return sum(d.get(week, 0.0) for d in data.demand.values())


# --------------------------------------------------------------------------
# Step-1 "parse & confirm" summary (spec BUILD SEQUENCE step 1)
# --------------------------------------------------------------------------
def print_parse_summary(data: ParsedData, calcs: Dict[str, SKUCalc]) -> None:
    p = data.params
    line = "=" * 72
    print(f"\n{line}\nPARSE & CONFIRM — please validate these numbers before modelling\n{line}")

    print(f"\nPlan start (Wk0 Monday): {p.plan_start_date}")
    print(f"Wk1 dates             : {data.wk1_days[0]} .. {data.wk1_days[-1]}")

    print(f"\nSKUs parsed           : {len(data.skus)}")
    print(f"Lines parsed          : {len(data.lines)}")
    print("\nLines (speed cartons/h, OEE, pasteurizer):")
    for ln, lo in data.lines.items():
        print(f"  {ln:<4} {lo.group:<8} {lo.speed_cartons_h:>6.0f} c/h  "
              f"OEE {lo.OEE:.2f}  -> {lo.pasteurizer}")

    print("\nPasteurizer coupling (rated L/h -> lines fed):")
    for name, ps in sorted(data.pasteurizers.items()):
        print(f"  {name}: {ps.rated_L_h:>7.0f} L/h -> {', '.join(ps.feeds_lines)}")

    print("\nKey parameters:")
    for k in ("changeover_cost_per_hour", "external_WH_cost_per_pallet_month",
              "in_house_WH_pallets", "min_run_hours", "QC_release_days",
              "service_z", "Tiba_lead_time_weeks", "SS_recovery_pct",
              "solver_time_limit_s", "solver_gap"):
        print(f"  {k:<34} = {getattr(p, k)}")

    print("\nTotal weekly demand (cartons):")
    for w in range(0, 13):
        tag = {0: " (Wk0)", 1: " (Wk1)"}.get(w, "")
        print(f"  Wk{w:<2} {total_weekly_demand(data, w):>12,.0f}{tag}")

    # group demand mix for Wk1 (235ml should be the heavy/tight one)
    grp: Dict[str, float] = {}
    for code, sku in data.skus.items():
        grp[sku.group] = grp.get(sku.group, 0.0) + data.demand[code].get(1, 0.0)
    print("\nWk1 demand by group (cartons):")
    for g, v in sorted(grp.items(), key=lambda x: -x[1]):
        print(f"  {g:<10} {v:>12,.0f}")

    # projected Wk1 opening total
    proj_total = sum(c.projected_wk1_opening for c in calcs.values())
    print(f"\nProjected Wk1 opening (network on-hand, cartons): {proj_total:,.0f}")

    # sample SKU requirement
    sample = next(iter(calcs.values()))
    s = data.skus[sample.code]
    print(f"\nSample SKU requirement — {sample.code} ({s.name}):")
    print(f"  Wk1 sales forecast    : {sample.wk1_sales:,.0f}")
    print(f"  sigma_error / COV     : {sample.sigma_error:,.0f} / {sample.cov:.2f}")
    print(f"  Tiba safety stock     : {sample.safety_stock:,.0f}")
    print(f"  Tiba target           : {sample.tiba_target:,.0f}")
    print(f"  projected opening     : {sample.projected_wk1_opening:,.0f}")
    print(f"  requirement MIN/FINAL/MAX: {sample.requirement_min:,.0f} / "
          f"{sample.requirement_final:,.0f} / {sample.requirement_max:,.0f}")
    print(f"  cycle stock (EXCLUDED): {sample.cycle_stock:,.0f}")

    if data.warnings:
        print(f"\n{len(data.warnings)} warning(s) raised during parse (see [warn] above).")
    print(f"\n{line}\n")
