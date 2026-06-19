"""Write the results to `plan_output.xlsx` (with real calendar dates) and
`plan.json` for the web UI (spec §10).

The JSON keys are stable and documented in the README.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Dict, List

import pandas as pd

from .calc import SKUCalc
from .datamodel import ParsedData
from .stage1 import Stage1Result
from .stage2 import WEEKS, Stage2Result

SHIFT_START_HOUR = 6   # production day starts 06:00 for the calendar timeline


# --------------------------------------------------------------------------
# Build the MPS run schedule with real calendar date-times
# --------------------------------------------------------------------------
def _mps_rows(data: ParsedData, s1: Stage1Result) -> List[dict]:
    rows: List[dict] = []
    # group runs by (line, day) and order by slot to lay out the timeline
    by_line_day: Dict[tuple, list] = {}
    for r in s1.runs:
        by_line_day.setdefault((r.line, r.day), []).append(r)

    for (line, day), runs in sorted(by_line_day.items()):
        runs.sort(key=lambda r: r.seq)
        lo = data.lines[line]
        speed = lo.speed_cartons_h or 1.0
        cursor = dt.datetime.combine(data.wk1_days[day],
                                     dt.time(hour=SHIFT_START_HOUR))
        for pos, r in enumerate(runs, start=1):
            sku = data.skus[r.code]
            co_h = r.changeover_hours
            run_h = r.cartons / speed
            start = cursor + dt.timedelta(hours=co_h)   # changeover, then run
            end = start + dt.timedelta(hours=run_h)
            cursor = end
            rows.append({
                "line": line,
                "plan_day": data.wk1_days[day].isoformat(),
                "seq": pos,
                "code": r.code,
                "product": sku.name,
                "brand": sku.brand,
                "family": sku.flavor,
                "size": sku.size,
                "qty_cartons": r.cartons,
                "qty_tons": round(r.cartons * sku.t_per_carton, 3),
                "pallets": round(r.cartons / sku.cartons_per_pallet, 1),
                "changeover_hours": round(co_h, 2),
                "run_hours": round(run_h, 2),
                "run_start": start.isoformat(sep=" ", timespec="minutes"),
                "run_end": end.isoformat(sep=" ", timespec="minutes"),
            })
    return rows


def _cost_rows(s1: Stage1Result) -> List[dict]:
    return [
        {"item": "Changeover cost (EGP)", "value": round(s1.changeover_cost, 2)},
        {"item": "External warehouse cost (EGP)", "value": round(s1.external_wh_cost, 2)},
        {"item": "Lost sales cost (EGP)", "value": round(s1.lost_sales_cost, 2)},
        {"item": "TOTAL cost (EGP)", "value": round(s1.total_cost, 2)},
        {"item": "Under safety-stock penalty (excl. from total)", "value": round(s1.under_ss_cost, 2)},
        {"item": "External pallets (over 9,000)", "value": round(s1.external_pallets, 1)},
        {"item": "Number of changeovers (runs)", "value": len(s1.runs)},
        {"item": "Total changeover hours", "value": round(s1.changeover_hours_total, 2)},
        {"item": "Total lost sales (cartons)", "value": round(sum(s1.unmet_sales.values()), 1)},
        {"item": "Peak warehouse pallets", "value": round(s1.peak_pallets, 1)},
    ]


def _wh_outlook_rows(data: ParsedData, s1: Stage1Result, s2: Stage2Result) -> List[dict]:
    """14-day occupancy: 7 Wk1 days (from Stage-1) + 7 projected (from Wk2)."""
    rows = []
    cap = data.params.in_house_WH_pallets
    for i, pal in enumerate(s1.wh_daily_pallets):
        d = data.wk1_days[i]
        rows.append({
            "date": d.isoformat(), "pallets": round(pal, 1),
            "in_house_cap": cap,
            "external_pallets": round(max(0.0, pal - cap), 1),
        })
    # Extend 7 more days into Wk2.  The plant warehouse is flow-through (safety
    # stock is held at Tiba), so production ships on to Tiba rather than piling
    # up; we hold occupancy ~flat at the last Wk1 level, scaled by the Wk2/Wk1
    # production ratio so a heavier next week shows a mild rise.
    last = s1.wh_daily_pallets[-1] if s1.wh_daily_pallets else 0.0
    wk1_cartons = sum(s1.total_prod.values()) or 1.0
    wk2_cartons = s2.materials.get(2, {}).get("cartons", wk1_cartons)
    ratio = max(0.5, min(2.0, wk2_cartons / wk1_cartons))
    for j in range(1, 8):
        d = data.wk1_days[-1] + dt.timedelta(days=j)
        level = last * ratio
        rows.append({
            "date": d.isoformat(), "pallets": round(level, 1),
            "in_house_cap": cap,
            "external_pallets": round(max(0.0, level - cap), 1),
        })
    return rows


def _drp_rows(data: ParsedData, s1: Stage1Result) -> List[dict]:
    """Cumulative available-to-ship vs cumulative shipment plan, by day (spec §10).

    Models the Tiba supply curve: Tiba on-hand = opening + releases received
    (production becomes shippable 5 calendar days after completion, per the
    QC hold), drawn down by daily sell-out.  The gate is that cumulative
    available (opening + lagged releases) must stay >= cumulative shipment plan
    (sell-out) so Tiba never runs dry.
    """
    p = data.params
    # release events arriving at Tiba: (release_date, cartons)
    releases: List[tuple] = []
    for b in data.in_quality:
        if b.get("release_date"):
            releases.append((b["release_date"], b.get("cartons", 0.0)))
    for code, byday in data.planned_production.items():
        for iso, qty in byday.items():
            rel = dt.date.fromisoformat(iso) + dt.timedelta(days=p.QC_release_days)
            releases.append((rel, qty))
    for r in s1.runs:
        rel = r.date + dt.timedelta(days=p.QC_release_days)
        releases.append((rel, r.cartons))

    # network on-hand released stock available to serve Wk1 sales = plant FG
    # (open_Juhayna_now, already past QC) + Tiba on-hand (open_Tiba_now).
    on_hand = sum(v.get("juhayna_opening", 0.0) + v.get("tiba_opening", 0.0)
                  for v in data.psi_wk0.values())
    total_weekly_sales = sum(d.get(1, 0.0) for d in data.demand.values())
    daily_ship = total_weekly_sales / 7.0

    # DRP is the Wk1 daily shipment-out curve (spec DRP_Daily_W1).
    horizon = list(data.wk1_days)
    rows = []
    cum_ship = 0.0
    for d in horizon:
        cum_releases = sum(c for rel, c in releases if rel <= d)
        cum_avail = on_hand + cum_releases
        cum_ship += daily_ship
        rows.append({
            "date": d.isoformat(),
            "cumulative_available": round(cum_avail, 1),
            "cumulative_shipment_plan": round(cum_ship, 1),
            "stock_on_hand": round(cum_avail - cum_ship, 1),
            "feasible": cum_avail >= cum_ship,
        })
    return rows


def _rccp_rows(data: ParsedData, s1: Stage1Result, s2: Stage2Result) -> List[dict]:
    rows = []
    # Wk1 line utilisation from Stage-1
    for ln, lo in data.lines.items():
        speed = lo.speed_cartons_h or 1.0
        used = sum(r.cartons for r in s1.runs if r.line == ln) / speed
        used += sum(r.changeover_hours for r in s1.runs if r.line == ln)
        avail = sum(24.0 * data.availability.get(ln, {}).get(f"Wk1-D{d+1}", 1.0) * lo.OEE
                    for d in range(7))
        rows.append({
            "week": 1, "resource_type": "line", "resource": ln, "group": lo.group,
            "used_hours": round(used, 1), "avail_hours": round(avail, 1),
            "utilisation": round(used / avail, 3) if avail else 0.0,
        })
    # Wk2..12 line utilisation from Stage-2
    for (ln, w), u in s2.line_util.items():
        rows.append({
            "week": w, "resource_type": "line", "resource": ln,
            "group": data.lines[ln].group,
            "used_hours": round(u["used_h"], 1), "avail_hours": round(u["avail_h"], 1),
            "utilisation": round(u["util"], 3),
        })
    # pasteurizer utilisation Wk2..12
    for (pn, w), u in s2.past_util.items():
        rows.append({
            "week": w, "resource_type": "pasteurizer", "resource": pn, "group": "-",
            "used_hours": round(u["used_L"], 0), "avail_hours": round(u["avail_L"], 0),
            "utilisation": round(u["util"], 3),
        })
    # group utilisation Wk2..12
    for (g, w), u in s2.group_util.items():
        rows.append({
            "week": w, "resource_type": "group", "resource": g, "group": g,
            "used_hours": round(u["used_h"], 1), "avail_hours": round(u["avail_h"], 1),
            "utilisation": round(u["util"], 3),
        })
    return rows


def _requirements_rows(data: ParsedData, calcs: Dict[str, SKUCalc],
                       s1: Stage1Result) -> List[dict]:
    rows = []
    for code, c in calcs.items():
        sku = data.skus[code]
        rows.append({
            "code": code, "product": sku.name, "brand": sku.brand,
            "group": sku.group, "priority_rank": sku.priority_rank,
            "wk1_sales": round(c.wk1_sales, 0),
            "tiba_safety_stock": round(c.safety_stock, 0),
            "tiba_target": round(c.tiba_target, 0),
            "projected_opening": round(c.projected_wk1_opening, 0),
            "requirement_MIN": round(c.requirement_min, 0),
            "requirement_FINAL": round(c.requirement_final, 0),
            "requirement_MAX": round(c.requirement_max, 0),
            "cycle_stock_excluded": round(c.cycle_stock, 0),
            "planned_production": round(s1.total_prod.get(code, 0.0), 0),
            "lost_sales": round(s1.unmet_sales.get(code, 0.0), 0),
        })
    return rows


def _material_rows(data: ParsedData, s1: Stage1Result, s2: Stage2Result) -> List[dict]:
    rows = []
    # Wk1 materials from Stage-1
    raw = packs = tons = cartons = 0.0
    for code in data.skus:
        made = s1.total_prod.get(code, 0.0)
        sku = data.skus[code]
        raw += made * sku.liters_per_carton
        packs += made * sku.packs_per_carton
        tons += made * sku.t_per_carton
        cartons += made
    rows.append({"week": 1, "cartons": round(cartons), "raw_liters": round(raw),
                 "packs": round(packs), "tons": round(tons, 1)})
    for w in WEEKS:
        mt = s2.materials.get(w, {})
        rows.append({"week": w, "cartons": round(mt.get("cartons", 0)),
                     "raw_liters": round(mt.get("raw_liters", 0)),
                     "packs": round(mt.get("packs", 0)),
                     "tons": round(mt.get("tons", 0), 1)})
    return rows


# --------------------------------------------------------------------------
# Public entry points
# --------------------------------------------------------------------------
def build_result_dict(data: ParsedData, calcs, s1: Stage1Result,
                      s2: Stage2Result) -> Dict[str, object]:
    return {
        "meta": {
            "plan_start_date": data.params.plan_start_date.isoformat(),
            "wk1_dates": [d.isoformat() for d in data.wk1_days],
            "stage1_status": s1.status,
            "stage2_status": s2.status,
            "n_skus": len(data.skus),
            "n_lines": len(data.lines),
            "warnings": data.warnings,
        },
        "mps_wk1": _mps_rows(data, s1),
        "cost_breakdown": _cost_rows(s1),
        "wh_outlook": _wh_outlook_rows(data, s1, s2),
        "drp_vs_available": _drp_rows(data, s1),
        "rccp_13wk": _rccp_rows(data, s1, s2),
        "requirements": _requirements_rows(data, calcs, s1),
        "material_requirements": _material_rows(data, s1, s2),
    }


def write_outputs(data: ParsedData, calcs, s1: Stage1Result, s2: Stage2Result,
                  xlsx_path: str = "plan_output.xlsx",
                  json_path: str = "plan.json") -> None:
    result = build_result_dict(data, calcs, s1, s2)

    sheets = {
        "MPS_Wk1": result["mps_wk1"],
        "Cost_Breakdown": result["cost_breakdown"],
        "WH_Outlook": result["wh_outlook"],
        "DRP_vs_Available": result["drp_vs_available"],
        "RCCP_13wk": result["rccp_13wk"],
        "Requirements": result["requirements"],
        "Material_Requirements": result["material_requirements"],
    }
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        for name, rows in sheets.items():
            df = pd.DataFrame(rows) if rows else pd.DataFrame({"(empty)": []})
            df.to_excel(writer, sheet_name=name, index=False)
    print(f"Wrote {xlsx_path}")

    with open(json_path, "w") as f:
        json.dump(result, f, indent=2, default=str)
    print(f"Wrote {json_path}")
