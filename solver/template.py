"""Generate `Dawlaya_Solver_Templates_v3.xlsx`.

This builds a fully-populated *sample* workbook that matches every tab the
parser reads (spec §7).  It serves two purposes:

  1. A ready-to-edit template for the owner — replace the sample numbers with
     real ones; the column layout is what the solver expects.
  2. A realistic dataset so the whole pipeline can be exercised end-to-end
     offline (the real workbook was not shipped with the spec).

The numbers are plausible for the Dawlya plant and are deliberately tuned so
the 235 ml group / P3 pasteurizer is the binding bottleneck (spec acceptance
criteria), but they are NOT the owner's real figures.
"""

from __future__ import annotations

import datetime as dt
import math
import random
from typing import Dict, List

import pandas as pd

from . import flavors
from .datamodel import GROUP_235, GROUP_CB, GROUP_PURE, GROUP_SMALL

# ---------------------------------------------------------------------------
# Static plant configuration (matches spec §3 / §9 line table)
# ---------------------------------------------------------------------------
LINES = [
    # line, group, speed cartons/h, OEE, pasteurizer
    ("L6", GROUP_PURE, 750, 0.85, "P1"),
    ("L5", GROUP_CB, 1000, 0.85, "P3"),
    ("L7", GROUP_CB, 1000, 0.85, "P6"),
    ("L2", GROUP_SMALL, 1044, 0.85, "P2"),
    ("L3", GROUP_SMALL, 1044, 0.85, "P2"),
    ("L4", GROUP_SMALL, 1044, 0.85, "P2"),
    ("L1", GROUP_235, 445, 0.85, "P3"),
    ("L8", GROUP_235, 889, 0.85, "P6"),
    ("L9", GROUP_235, 889, 0.85, "P6"),
    ("L10", GROUP_235, 982, 0.85, "P6"),
    ("L12", GROUP_235, 889, 0.85, "P3"),
]

PASTEURIZERS = {
    "P1": (7500, ["L6"]),
    "P2": (16000, ["L2", "L3", "L4"]),
    "P3": (16000, ["L5", "L1", "L12"]),
    "P6": (26000, ["L7", "L8", "L9", "L10"]),
}

GROUP_LINES = {
    GROUP_PURE: ["L6"],
    GROUP_CB: ["L5", "L7"],
    GROUP_SMALL: ["L2", "L3", "L4"],
    GROUP_235: ["L1", "L8", "L9", "L10", "L12"],
}

# packs per carton & pallet stacking by group (representative)
GROUP_PACKS = {GROUP_PURE: 12, GROUP_CB: 12, GROUP_SMALL: 24, GROUP_235: 18}
GROUP_CARTONS_PER_PALLET = {GROUP_PURE: 50, GROUP_CB: 50, GROUP_SMALL: 70, GROUP_235: 80}
GROUP_SIZE = {GROUP_PURE: "1L", GROUP_CB: "1L", GROUP_SMALL: "225ml", GROUP_235: "235ml"}

# margin placeholder by brand (spec §9)
BRAND_MARGIN = {"Pure": 55.0, "Classic": 40.0, "Bekhero": 25.0}

# Which (brand, flavor) SKUs exist per group — tuned to ~58 active SKUs.
SKU_PLAN = {
    GROUP_PURE: [
        ("Pure", f) for f in
        ["mango", "orange", "guava", "apple", "cocktail", "mango_nectar",
         "pomegranate", "pineapple", "tomato"]
    ],
    GROUP_CB: (
        [("Classic", f) for f in
         ["mango", "orange", "guava", "apple", "cocktail", "pineapple", "tomato"]]
        + [("Bekhero", f) for f in ["mango", "orange", "cocktail", "red_grape"]]
    ),
    GROUP_SMALL: (
        [("Pure", f) for f in ["mango", "orange", "apple", "cocktail", "mango_nectar"]]
        + [("Classic", f) for f in ["mango", "orange", "guava", "cocktail", "lemon"]]
    ),
    GROUP_235: (
        [("Pure", f) for f in
         ["mango", "orange", "guava", "apple", "cocktail", "mango_nectar", "pineapple"]]
        + [("Classic", f) for f in
           ["mango", "orange", "guava", "apple", "cocktail", "mixed_berry", "pomegranate"]]
        + [("Bekhero", f) for f in
           ["mango", "orange", "cocktail", "red_grape", "guava", "apple"]]
    ),
}

# Approx weekly demand per SKU by group (cartons).  235ml is deliberately the
# heaviest / tightest group (spec acceptance criteria) but sized to leave a
# little headroom for changeovers, so the base case can meet 100% of sales and
# lost sales only appear once the owner stresses capacity (an availability stop,
# higher demand, etc.).
GROUP_BASE_DEMAND = {GROUP_PURE: 7000, GROUP_CB: 13000, GROUP_SMALL: 15000, GROUP_235: 22000}


def _monday_of_this_week(today: dt.date) -> dt.date:
    return today - dt.timedelta(days=today.weekday())


def build_dataframes(seed: int = 7, today: dt.date | None = None) -> Dict[str, pd.DataFrame]:
    rng = random.Random(seed)
    today = today or dt.date.today()
    wk0_monday = _monday_of_this_week(today)

    # ----- SKU_Master --------------------------------------------------
    sku_rows: List[dict] = []
    code_n = 1
    for group, plan in SKU_PLAN.items():
        lines = GROUP_LINES[group]
        size = GROUP_SIZE[group]
        packs = GROUP_PACKS[group]
        cpp = GROUP_CARTONS_PER_PALLET[group]
        size_l = {"1L": 1.0, "225ml": 0.225, "235ml": 0.235, "200ml": 0.2}[size]
        primary_speed = next(s for (ln, g, s, o, p) in LINES if ln == lines[0])
        for brand, flavor in plan:
            t_per_carton = round(size_l * packs * 1.0 / 1000.0, 6)  # ~1 kg/L
            # priority: high-risk = heavy sellers; randomise a bit by group
            base_prio = {GROUP_235: 1, GROUP_PURE: 2, GROUP_CB: 3, GROUP_SMALL: 4}[group]
            sku_rows.append({
                "code": f"SKU{code_n:03d}",
                "name": f"{brand} {flavor.replace('_', ' ').title()} {size}",
                "brand": brand,
                "size": size,
                "group": group,
                "flavor": flavor,
                "eligible_lines": ",".join(lines),
                "pasteurizer": next(p for (ln, g, s, o, p) in LINES if ln == lines[0]),
                "packs_per_carton": packs,
                "cartons_per_pallet": cpp,
                "t_per_carton": t_per_carton,
                "primary_line_cartons_h": primary_speed,
                "margin_EGP_per_carton": BRAND_MARGIN[brand],
                "priority_rank": base_prio + rng.randint(0, 3),
            })
            code_n += 1
    sku_df = pd.DataFrame(sku_rows)

    # ----- Line_Master -------------------------------------------------
    line_df = pd.DataFrame(
        [{"line": ln, "group": g, "speed_cartons_h": s, "OEE": o, "pasteurizer": p}
         for (ln, g, s, o, p) in LINES]
    )

    # ----- Pasteurizer_Master (extra helper tab) ----------------------
    past_df = pd.DataFrame(
        [{"pasteurizer": name, "rated_L_h": lh, "feeds_lines": ",".join(feeds)}
         for name, (lh, feeds) in PASTEURIZERS.items()]
    )

    # ----- Line_Availability ------------------------------------------
    avail_rows = []
    for (ln, g, s, o, p) in LINES:
        row = {"line": ln}
        for d in range(1, 8):
            # most lines fully available; one planned stop to exercise the model
            row[f"Wk1-D{d}"] = 1.0
        if ln == "L9":
            row["Wk1-D3"] = 0.0   # planned maintenance stop
        for w in range(2, 13):
            row[f"Wk{w}"] = 1.0
        avail_rows.append(row)
    avail_df = pd.DataFrame(avail_rows)

    # ----- Changeover_Matrix ------------------------------------------
    flav = flavors.all_flavors()
    matrix = flavors.build_default_matrix(flav)
    co_rows = []
    for f in flav:
        row = {"from_flavor": f}
        for t in flav:
            row[t] = matrix[f][t]
        co_rows.append(row)
    co_df = pd.DataFrame(co_rows)

    # ----- Demand_Fcst (Wk0..Wk12) ------------------------------------
    dem_rows = []
    for _, sku in sku_df.iterrows():
        base = GROUP_BASE_DEMAND[sku["group"]] * rng.uniform(0.7, 1.3)
        row = {"code": sku["code"]}
        for w in range(0, 13):
            season = 1.0 + 0.10 * math.sin(w / 2.0)
            row[f"Wk{w}"] = int(base * season * rng.uniform(0.9, 1.1))
        dem_rows.append(row)
    dem_df = pd.DataFrame(dem_rows)

    # ----- SS_History_13wk --------------------------------------------
    hist_rows = []
    for _, sku in sku_df.iterrows():
        mean_actual = dem_df.loc[dem_df["code"] == sku["code"], "Wk1"].iloc[0]
        row = {"code": sku["code"]}
        for w in range(1, 14):
            fcst = mean_actual * rng.uniform(0.9, 1.1)
            actual = fcst * rng.uniform(0.8, 1.2)
            row[f"fcst_w{w}"] = int(fcst)
            row[f"actual_w{w}"] = int(actual)
        hist_rows.append(row)
    hist_df = pd.DataFrame(hist_rows)

    # ----- PSI_Wk0 -----------------------------------------------------
    psi_rows = []
    for _, sku in sku_df.iterrows():
        wk0 = dem_df.loc[dem_df["code"] == sku["code"], "Wk0"].iloc[0]
        psi_rows.append({
            "code": sku["code"],
            "juhayna_opening": int(wk0 * rng.uniform(0.05, 0.2)),
            "tiba_opening": int(wk0 * rng.uniform(0.4, 0.9)),
            "wk0_production": int(wk0 * rng.uniform(0.6, 1.0)),
            "ship_to_tiba": int(wk0 * rng.uniform(0.5, 0.9)),
            "sellout": int(wk0 * rng.uniform(0.8, 1.05)),
        })
    psi_df = pd.DataFrame(psi_rows)

    # ----- In_Quality --------------------------------------------------
    iq_rows = []
    bid = 1
    for _, sku in sku_df.sample(8, random_state=seed).iterrows():
        completion = wk0_monday + dt.timedelta(days=rng.randint(0, 3))
        release = completion + dt.timedelta(days=5)
        iq_rows.append({
            "batch_id": f"B{bid:03d}",
            "code": sku["code"],
            "cartons": int(GROUP_BASE_DEMAND[sku["group"]] * rng.uniform(0.1, 0.3)),
            "completion_date": completion,
            "release_date": release,
        })
        bid += 1
    iq_df = pd.DataFrame(iq_rows)

    # ----- Planned_Production (Wk0 remaining + nothing in Wk1 yet) ------
    pp_rows = []
    for _, sku in sku_df.iterrows():
        # remaining Wk0 production spread over the last days of Wk0
        for offset in range(3, 7):  # Thu..Sun of Wk0
            d = wk0_monday + dt.timedelta(days=offset)
            qty = int(dem_df.loc[dem_df["code"] == sku["code"], "Wk0"].iloc[0]
                      * rng.uniform(0.0, 0.15))
            if qty > 0:
                pp_rows.append({"code": sku["code"], "date": d, "cartons": qty})
    pp_df = pd.DataFrame(pp_rows)

    # ----- Cost_Policy -------------------------------------------------
    from .config import DEFAULTS
    cp_rows = [{"parameter": k, "value": v} for k, v in DEFAULTS.items()]
    cp_rows.append({"parameter": "Wk0_Monday_date", "value": wk0_monday})
    cp_df = pd.DataFrame(cp_rows)

    return {
        "Cost_Policy": cp_df,
        "SKU_Master": sku_df,
        "Line_Master": line_df,
        "Pasteurizer_Master": past_df,
        "Line_Availability": avail_df,
        "Changeover_Matrix": co_df,
        "Demand_Fcst": dem_df,
        "SS_History_13wk": hist_df,
        "PSI_Wk0": psi_df,
        "In_Quality": iq_df,
        "Planned_Production": pp_df,
    }


def write_template(path: str, seed: int = 7) -> str:
    dfs = build_dataframes(seed=seed)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for sheet, df in dfs.items():
            df.to_excel(writer, sheet_name=sheet, index=False)
    n_skus = len(dfs["SKU_Master"])
    print(f"Wrote sample workbook -> {path}  ({n_skus} SKUs, {len(dfs)} tabs)")
    return path


if __name__ == "__main__":
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "Dawlaya_Solver_Templates_v3.xlsx"
    write_template(out)
