"""Read the Excel workbook into a typed `ParsedData` object (spec §7).

Design goals:
  * Never crash on a missing/blank optional field — warn and use a default.
  * Tolerant column matching (case / spacing insensitive).
  * Print a clear "parse & confirm" summary so the owner can validate the
    numbers before any modelling (spec BUILD SEQUENCE step 1).
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Callable, Dict, List

import pandas as pd

from . import flavors
from .config import PASTEURIZER_RATED_DEFAULT, Params
from .datamodel import (GROUP_235, GROUP_CB, GROUP_PURE, GROUP_SMALL, Line,
                        Pasteurizer, ParsedData, SKU)


class Warner:
    """Collects warnings and echoes them so nothing is silently swallowed."""

    def __init__(self) -> None:
        self.messages: List[str] = []

    def __call__(self, msg: str) -> None:
        self.messages.append(msg)
        print(f"  [warn] {msg}")


def _norm(s: str) -> str:
    return str(s).strip().lower().replace(" ", "_").replace("-", "_").replace("/", "_")


def _norm_id(v) -> str | None:
    """Normalise an ID (line/SKU code) so numeric and text forms match.

    Excel may hand us 6, 6.0, or '6' for the same line — collapse to '6'.
    """
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, int):
        return str(v)
    s = str(v).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s


def _looks_numeric(x) -> bool:
    if isinstance(x, (int, float)):
        return True
    try:
        float(str(x))
        return True
    except (ValueError, TypeError):
        return False


def _find_header_row(raw: pd.DataFrame) -> int:
    """Locate the real header row (the workbook puts title/blank rows on top).

    The header is the first row with >=2 non-empty cells, at least two of which
    are non-numeric labels (title rows have a single long sentence; data rows
    lead with numeric codes)."""
    for i in range(min(12, len(raw))):
        cells = [x for x in raw.iloc[i].tolist()
                 if pd.notna(x) and str(x).strip() != ""]
        labels = [x for x in cells if isinstance(x, str) and not _looks_numeric(x)]
        if len(cells) >= 2 and len(labels) >= 2:
            return i
    return 0


def _read_sheet(xls: pd.ExcelFile, name: str, warn: Warner) -> pd.DataFrame | None:
    """Read a sheet by tolerant name match, auto-detecting the header row."""
    target = _norm(name)
    sheet = next((s for s in xls.sheet_names if _norm(s) == target), None)
    if sheet is None:
        warn(f"Tab '{name}' not found in workbook.")
        return None
    raw = xls.parse(sheet, header=None)
    if raw.empty:
        return raw
    hdr = _find_header_row(raw)
    cols = raw.iloc[hdr].tolist()
    df = raw.iloc[hdr + 1:].copy()
    df.columns = cols
    df = df.dropna(how="all").reset_index(drop=True)
    return df


def _col(df: pd.DataFrame, *candidates: str) -> str | None:
    """Find a column by any of several tolerant names."""
    norm_map = {_norm(c): c for c in df.columns}
    for cand in candidates:
        if _norm(cand) in norm_map:
            return norm_map[_norm(cand)]
    return None


def _num(value, default=0.0) -> float:
    try:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return default
        if isinstance(value, str) and not value.strip():
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_workbook(path: str) -> ParsedData:
    print(f"\nReading workbook: {path}")
    xls = pd.ExcelFile(path)
    warn = Warner()

    # ---- Cost_Policy -> Params ---------------------------------------
    cp = _read_sheet(xls, "Cost_Policy", warn)
    raw_policy: Dict[str, object] = {}
    if cp is not None:
        pcol = _col(cp, "parameter", "param", "name")
        vcol = _col(cp, "value", "val", "default")
        if pcol and vcol:
            for _, r in cp.iterrows():
                if pd.notna(r[pcol]):
                    raw_policy[str(r[pcol])] = r[vcol]
        else:
            warn("Cost_Policy: expected 'parameter'/'value' columns.")
    params = Params.from_cost_policy(raw_policy, warn)

    # ---- Line_Master -------------------------------------------------
    lines: Dict[str, Line] = {}
    lm = _read_sheet(xls, "Line_Master", warn)
    if lm is not None:
        c_line = _col(lm, "line")
        c_grp = _col(lm, "group")
        c_spd = _col(lm, "speed_cartons_per_h", "speed_cartons_h", "speed", "cartons_h")
        c_oee = _col(lm, "OEE")
        c_pas = _col(lm, "pasteurizer", "past")
        for _, r in lm.iterrows():
            if c_line is None or pd.isna(r[c_line]):
                continue
            ln = _norm_id(r[c_line])
            if ln is None:
                continue
            lines[ln] = Line(
                line=ln,
                group=str(r[c_grp]).strip() if c_grp else "",
                speed_cartons_h=_num(r[c_spd]) if c_spd else 0.0,
                OEE=_num(r[c_oee], params.default_OEE) if c_oee else params.default_OEE,
                pasteurizer=str(r[c_pas]).strip() if c_pas and pd.notna(r[c_pas]) else "",
            )
    if not lines:
        warn("No lines parsed — model cannot run.")

    # ---- Pasteurizer_Master (optional; else derived from Line_Master) -
    pasteurizers: Dict[str, Pasteurizer] = {}
    pm = _read_sheet(xls, "Pasteurizer_Master", warn)
    if pm is not None:
        c_p = _col(pm, "pasteurizer", "name")
        c_lh = _col(pm, "rated_L_h", "rated_lh", "L_h", "liters_h")
        c_feed = _col(pm, "feeds_lines", "lines", "feeds")
        for _, r in pm.iterrows():
            if c_p is None or pd.isna(r[c_p]):
                continue
            name = str(r[c_p]).strip()
            feeds = []
            if c_feed and pd.notna(r[c_feed]):
                feeds = [x.strip() for x in str(r[c_feed]).split(",") if x.strip()]
            pasteurizers[name] = Pasteurizer(name=name, rated_L_h=_num(r[c_lh]), feeds_lines=feeds)
    # ensure every pasteurizer referenced by a line exists and knows its lines
    for ln in lines.values():
        if ln.pasteurizer:
            p = pasteurizers.setdefault(ln.pasteurizer, Pasteurizer(ln.pasteurizer, 0.0, []))
            if ln.line not in p.feeds_lines:
                p.feeds_lines.append(ln.line)
    # the workbook carries no pasteurizer rates — fall back to the spec defaults
    for p in pasteurizers.values():
        if p.rated_L_h <= 0:
            default = PASTEURIZER_RATED_DEFAULT.get(p.name)
            if default:
                p.rated_L_h = default
                warn(f"Pasteurizer {p.name}: no rate in workbook; using spec "
                     f"default {default:,.0f} L/h.")
            else:
                warn(f"Pasteurizer {p.name}: unknown rate; coupling not enforced.")

    # ---- SKU_Master --------------------------------------------------
    skus: Dict[str, SKU] = {}
    sm = _read_sheet(xls, "SKU_Master", warn)
    if sm is not None:
        c = {k: _col(sm, *v) for k, v in {
            "code": ("code",),
            "name": ("name", "description"),
            "brand": ("brand",),
            "size": ("size",),
            "group": ("group",),
            "flavor": ("flavor", "flavour"),
            "elig": ("eligible_lines", "lines"),
            "pas": ("pasteurizer",),
            "packs": ("packs_per_carton", "packs"),
            "cpp": ("cartons_per_pallet",),
            "tpc": ("t_per_carton", "tons_per_carton"),
            "speed": ("primary_line_cartons_h", "speed"),
            "margin": ("margin_EGP_per_carton", "margin"),
            "prio": ("priority_rank", "priority"),
        }.items()}
        for _, r in sm.iterrows():
            code = _norm_id(r[c["code"]]) if c["code"] else None
            if code is None:
                continue
            group = str(r[c["group"]]).strip() if c["group"] else ""
            elig: List[str] = []
            if c["elig"] and pd.notna(r[c["elig"]]):
                elig = [_norm_id(x) for x in str(r[c["elig"]]).split(",") if str(x).strip()]
                elig = [x for x in elig if x is not None]
            if not elig:
                elig = [ln for ln, lo in lines.items() if lo.group == group]
                if not elig:
                    warn(f"SKU {code}: no eligible lines; it cannot be produced.")
            brand = str(r[c["brand"]]).strip() if c["brand"] else "Pure"
            margin = _num(r[c["margin"]], 0.0) if c["margin"] else 0.0
            if margin <= 0:
                margin = {"Pure": params.margin_pure, "Classic": params.margin_classic,
                          "Bekhero": params.margin_bekhero}.get(brand, params.margin_classic)
                warn(f"SKU {code}: blank margin; defaulted to brand margin {margin}.")
            speed = _num(r[c["speed"]], 0.0) if c["speed"] else 0.0
            if speed <= 0 and elig:
                speed = max((lines[l].speed_cartons_h for l in elig if l in lines), default=0.0)
            skus[code] = SKU(
                code=code,
                name=str(r[c["name"]]).strip() if c["name"] else code,
                brand=brand,
                size=str(r[c["size"]]).strip() if c["size"] else "1L",
                group=group,
                flavor=str(r[c["flavor"]]).strip().lower() if c["flavor"] else "unknown",
                eligible_lines=elig,
                pasteurizer=str(r[c["pas"]]).strip() if c["pas"] and pd.notna(r[c["pas"]]) else "",
                packs_per_carton=int(_num(r[c["packs"]], 12)) if c["packs"] else 12,
                cartons_per_pallet=_num(r[c["cpp"]], 50) if c["cpp"] else 50,
                t_per_carton=_num(r[c["tpc"]], 0.0) if c["tpc"] else 0.0,
                primary_line_cartons_h=speed,
                margin_EGP_per_carton=margin,
                priority_rank=int(_num(r[c["prio"]], 5)) if c["prio"] else 5,
            )
    if not skus:
        warn("No SKUs parsed — model cannot run.")

    # fill t_per_carton when blank (liters * density / 1000)
    for s in skus.values():
        if s.t_per_carton <= 0:
            s.t_per_carton = round(s.liters_per_carton * params.kg_per_liter / 1000.0, 6)

    # ---- Line_Availability ------------------------------------------
    availability: Dict[str, Dict[str, float]] = {ln: {} for ln in lines}
    la = _read_sheet(xls, "Line_Availability", warn)
    if la is not None:
        c_line = _col(la, "line")
        period_cols = [col for col in la.columns if col != (c_line or "")]
        for _, r in la.iterrows():
            if c_line is None or pd.isna(r[c_line]):
                continue
            ln = str(r[c_line]).strip()
            availability.setdefault(ln, {})
            for col in period_cols:
                key = _canon_period(col)
                if key:
                    availability[ln][key] = _num(r[col], 1.0)
    # default any missing line/period to fully available
    for ln in lines:
        availability.setdefault(ln, {})
        for d in range(1, 8):
            availability[ln].setdefault(f"Wk1-D{d}", 1.0)
        for w in range(2, 13):
            availability[ln].setdefault(f"Wk{w}", 1.0)

    # ---- Changeover_Matrix ------------------------------------------
    changeover: Dict[str, Dict[str, float]] = {}
    cm = _read_sheet(xls, "Changeover_Matrix", warn)
    if cm is not None:
        c_from = _col(cm, "from_flavor", "from", "flavor")
        to_cols = [col for col in cm.columns if col != (c_from or "")]
        for _, r in cm.iterrows():
            if c_from is None or pd.isna(r[c_from]):
                continue
            f = str(r[c_from]).strip().lower()
            changeover[f] = {}
            for col in to_cols:
                changeover[f][str(col).strip().lower()] = _num(r[col], flavors.INTERMEDIATE_HOURS)
    if not changeover:
        warn("Changeover_Matrix missing/empty; using built-in default rule.")
        fl = flavors.all_flavors()
        changeover = flavors.build_default_matrix(fl)

    # ---- Demand_Fcst -------------------------------------------------
    demand: Dict[str, Dict[int, float]] = {c: {} for c in skus}
    df = _read_sheet(xls, "Demand_Fcst", warn)
    if df is not None:
        c_code = _col(df, "code")
        wk_cols = {col: _week_index(col) for col in df.columns}
        wk_cols = {k: v for k, v in wk_cols.items() if v is not None}
        for _, r in df.iterrows():
            code = _norm_id(r[c_code]) if c_code else None
            if code is None:
                continue
            demand.setdefault(code, {})
            for col, w in wk_cols.items():
                demand[code][w] = _num(r[col], 0.0)
    for code in skus:
        demand.setdefault(code, {})
        for w in range(0, 13):
            demand[code].setdefault(w, 0.0)

    # ---- SS_History_13wk --------------------------------------------
    # Workbook layout: F_H1..F_H13 (forecast) and A_H1..A_H13 (actual) per SKU,
    # plus pre-computed mean/sigma/COV/bias.  We derive the error series here
    # (calc.py recomputes sigma identically, and falls back to default COV when
    # there is no usable history — which is the case in the template).
    ss_history: Dict[str, List[float]] = {c: [] for c in skus}
    sh = _read_sheet(xls, "SS_History_13wk", warn)
    if sh is not None:
        c_code = _col(sh, "code")

        def _idx(name: str) -> int:
            m = re.search(r"(\d+)$", _norm(name))
            return int(m.group(1)) if m else 0

        fcst_cols = sorted([col for col in sh.columns
                            if _norm(col).startswith(("f_h", "fcst"))], key=_idx)
        act_cols = sorted([col for col in sh.columns
                           if _norm(col).startswith(("a_h", "actual"))], key=_idx)
        for _, r in sh.iterrows():
            code = _norm_id(r[c_code]) if c_code else None
            if code is None:
                continue
            errs = []
            for fc, ac in zip(fcst_cols, act_cols):
                # an error needs a real actual sell-out; blank/zero actual means
                # "no data" for that week -> let COV fall back (matches the
                # workbook's SafetyStock_Calc, which uses default COV here).
                if pd.isna(r[ac]) or _num(r[ac]) <= 0:
                    continue
                errs.append(_num(r[ac]) - _num(r[fc]))
            ss_history[code] = errs

    # ---- PSI_Wk0 -----------------------------------------------------
    psi_wk0: Dict[str, Dict[str, float]] = {}
    psi = _read_sheet(xls, "PSI_Wk0", warn)
    if psi is not None:
        c_code = _col(psi, "code")
        fields = {
            "juhayna_opening": _col(psi, "open_Juhayna_now", "juhayna_opening", "plant_opening"),
            "tiba_opening": _col(psi, "open_Tiba_now", "tiba_opening"),
            "wk0_production": _col(psi, "Wk0_production", "wk0_production", "production"),
            "ship_to_tiba": _col(psi, "Wk0_ship_to_Tiba", "ship_to_tiba", "shipped_to_tiba"),
            "sellout": _col(psi, "Wk0_sellout_Tiba", "sellout", "sell_out"),
            # owner's pre-computed projected Wk1 opening (used directly if present)
            "proj_total": _col(psi, "projWk1_open_TOTAL", "projWk1_open_total",
                               "proj_wk1_open_total"),
        }
        for _, r in psi.iterrows():
            code = _norm_id(r[c_code]) if c_code else None
            if code is None:
                continue
            psi_wk0[code] = {k: _num(r[col]) if col else 0.0 for k, col in fields.items()}

    # ---- In_Quality --------------------------------------------------
    in_quality: List[dict] = []
    iq = _read_sheet(xls, "In_Quality", warn)
    if iq is not None:
        c_code = _col(iq, "code")
        c_cart = _col(iq, "cartons")
        c_rel = _col(iq, "release_date")
        c_comp = _col(iq, "completion_date")
        for _, r in iq.iterrows():
            code = _norm_id(r[c_code]) if c_code else None
            if code is None:
                continue
            rel = _as_date(r[c_rel]) if c_rel else None
            if rel is None and c_comp:
                comp = _as_date(r[c_comp])
                if comp:
                    rel = comp + dt.timedelta(days=params.QC_release_days)
            in_quality.append({
                "code": code,
                "cartons": _num(r[c_cart]) if c_cart else 0.0,
                "release_date": rel,
            })

    # ---- Planned_Production -----------------------------------------
    # Workbook layout is WIDE: code, name, group, then one column per calendar
    # date (datetime header).  Also accept a long (code, date, cartons) layout.
    planned_production: Dict[str, Dict[str, float]] = {}
    pp = _read_sheet(xls, "Planned_Production", warn)
    if pp is not None:
        c_code = _col(pp, "code")
        c_cart = _col(pp, "cartons")
        c_date = _col(pp, "date")
        date_cols = [col for col in pp.columns if _as_date(col) is not None]
        for _, r in pp.iterrows():
            code = _norm_id(r[c_code]) if c_code else None
            if code is None:
                continue
            planned_production.setdefault(code, {})
            if date_cols:                       # wide format
                for col in date_cols:
                    qty = _num(r[col], 0.0)
                    if qty > 0:
                        iso = _as_date(col).isoformat()
                        planned_production[code][iso] = (
                            planned_production[code].get(iso, 0.0) + qty)
            elif c_date is not None:            # long format
                d = _as_date(r[c_date])
                if d is not None:
                    iso = d.isoformat()
                    planned_production[code][iso] = (
                        planned_production[code].get(iso, 0.0)
                        + (_num(r[c_cart]) if c_cart else 0.0))

    # ---- priority weights -------------------------------------------
    # Normalise priority_rank across all SKUs so the solver sheds the lowest
    # priority first.  rank 1 (highest out-of-stock risk) -> biggest weight.
    if skus:
        ranks = [s.priority_rank for s in skus.values()]
        rmin, rmax = min(ranks), max(ranks)
        span = (rmax - rmin) or 1
        for s in skus.values():
            s.priority_weight = 1.0 + (rmax - s.priority_rank) / span * 4.0

    # ---- Wk1 calendar dates -----------------------------------------
    wk1_monday = params.plan_start_date + dt.timedelta(days=7)
    wk1_days = [wk1_monday + dt.timedelta(days=i) for i in range(7)]

    data = ParsedData(
        params=params, skus=skus, lines=lines, pasteurizers=pasteurizers,
        availability=availability, changeover=changeover, demand=demand,
        ss_history=ss_history, psi_wk0=psi_wk0, in_quality=in_quality,
        planned_production=planned_production, wk1_days=wk1_days,
        warnings=warn.messages,
    )
    return data


# --------------------------------------------------------------------------
# Small parsing helpers
# --------------------------------------------------------------------------
def _canon_period(col: str) -> str | None:
    """Map availability column headers to canonical period keys."""
    n = _norm(col)
    # Wk1 daily: accept wk1_d3, wk1d3, d3, day3, mon..
    import re
    m = re.search(r"wk1.*?d(\d)", n) or re.search(r"^d(\d)$", n) or re.search(r"day(\d)", n)
    if m:
        return f"Wk1-D{m.group(1)}"
    m = re.search(r"wk(\d+)", n)
    if m:
        w = int(m.group(1))
        return f"Wk{w}" if 2 <= w <= 12 else None
    return None


def _week_index(col: str) -> int | None:
    import re
    m = re.search(r"wk(\d+)", _norm(col))
    if m:
        w = int(m.group(1))
        if 0 <= w <= 12:
            return w
    return None


def _as_date(value) -> dt.date | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return pd.to_datetime(value).date()
    except (ValueError, TypeError):
        return None
