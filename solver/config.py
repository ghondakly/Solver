"""Central configuration.

EVERY magic number lives here or comes from the workbook's Cost_Policy tab.
Nothing operational is hard-coded elsewhere in the model (spec §14).

The owner edits parameters in the Excel `Cost_Policy` tab; whatever is missing
there falls back to the defaults below.  `Params.from_cost_policy()` merges the
two so the rest of the code only ever sees one tidy object.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import date
from typing import Dict


# ----------------------------------------------------------------------------
# Scalar parameter defaults (spec §9).  Units noted inline.
# ----------------------------------------------------------------------------
DEFAULTS: Dict[str, object] = {
    "changeover_cost_per_hour": 1500.0,        # EGP per changeover hour
    "external_WH_cost_per_pallet_month": 320.0,  # EGP per pallet per month
    "in_house_WH_pallets": 9000,               # in-house pallet positions
    "lost_sales_multiplier": 1.0,              # x margin/carton
    "min_run_hours": 4.0,                       # minimum production run length
    "QC_release_days": 5,                       # quality-hold (calendar days)
    "default_OEE": 0.85,                        # used when a line has no OEE
    "service_z": 2.33,                          # ~99% service level
    "Tiba_lead_time_weeks": 1.5,               # SS lead-time
    "Tiba_base_cover_days": 5,                  # base cover at Tiba
    "default_COV": 0.5,                         # fallback coefficient of variation
    "SS_recovery_pct": 0.5,                     # recovery slider (0.5..1.0)
    "under_ss_penalty_per_carton": 0.5,        # small nudge to rebuild SS (EGP)
    # DBNR cycle-stock days by group (reported only, spec §8)
    "dbnr_days_pure": 3,
    "dbnr_days_classic": 4,       # Classic / Bekhero
    "dbnr_days_small": 5,
    "dbnr_days_235": 7,
    # placeholder margins by brand (owner replaces in SKU_Master per SKU)
    "margin_pure": 55.0,
    "margin_classic": 40.0,
    "margin_bekhero": 25.0,
    # solver controls (spec §11)
    "solver_time_limit_s": 60,
    "solver_gap": 0.01,                         # 1% optimality gap
    # liquid density to convert liters -> kg/tons when t_per_carton is blank
    "kg_per_liter": 1.0,
}

# Pasteurizer rated throughput (L/h) and the line groups they feed (spec §5.3).
# The workbook does not carry these, so they live here as the documented default.
PASTEURIZER_RATED_DEFAULT = {"P1": 7500.0, "P2": 16000.0, "P3": 16000.0, "P6": 26000.0}

# Tolerant aliases: workbook parameter label (normalized) -> Params field.
COST_POLICY_ALIASES = {
    "global_oee": "default_OEE",
    "oee": "default_OEE",
}


@dataclass
class Params:
    """Resolved scalar parameters used throughout the model."""

    changeover_cost_per_hour: float = DEFAULTS["changeover_cost_per_hour"]
    external_WH_cost_per_pallet_month: float = DEFAULTS["external_WH_cost_per_pallet_month"]
    in_house_WH_pallets: int = DEFAULTS["in_house_WH_pallets"]
    lost_sales_multiplier: float = DEFAULTS["lost_sales_multiplier"]
    min_run_hours: float = DEFAULTS["min_run_hours"]
    QC_release_days: int = DEFAULTS["QC_release_days"]
    default_OEE: float = DEFAULTS["default_OEE"]
    service_z: float = DEFAULTS["service_z"]
    Tiba_lead_time_weeks: float = DEFAULTS["Tiba_lead_time_weeks"]
    Tiba_base_cover_days: int = DEFAULTS["Tiba_base_cover_days"]
    default_COV: float = DEFAULTS["default_COV"]
    SS_recovery_pct: float = DEFAULTS["SS_recovery_pct"]
    under_ss_penalty_per_carton: float = DEFAULTS["under_ss_penalty_per_carton"]
    dbnr_days_pure: int = DEFAULTS["dbnr_days_pure"]
    dbnr_days_classic: int = DEFAULTS["dbnr_days_classic"]
    dbnr_days_small: int = DEFAULTS["dbnr_days_small"]
    dbnr_days_235: int = DEFAULTS["dbnr_days_235"]
    margin_pure: float = DEFAULTS["margin_pure"]
    margin_classic: float = DEFAULTS["margin_classic"]
    margin_bekhero: float = DEFAULTS["margin_bekhero"]
    solver_time_limit_s: int = DEFAULTS["solver_time_limit_s"]
    solver_gap: float = DEFAULTS["solver_gap"]
    kg_per_liter: float = DEFAULTS["kg_per_liter"]

    # plan anchor (Wk0 Monday); resolved from the date cell in Cost_Policy
    plan_start_date: date = field(default_factory=lambda: date.today())

    @classmethod
    def from_cost_policy(cls, raw: Dict[str, object], warn) -> "Params":
        """Build Params from a {parameter: value} dict read off Cost_Policy.

        Unknown keys are ignored (with a warning); missing keys fall back to
        the defaults above.  `warn(msg)` is the project's warning sink.
        """
        known = {f.name for f in fields(cls)}
        known_norm = {f.name.lower(): f.name for f in fields(cls) if f.name != "plan_start_date"}
        kwargs: Dict[str, object] = {}
        for key, value in raw.items():
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            norm = _normalize_key(key)
            field_name = _match_field(norm, known_norm)
            if field_name and field_name != "plan_start_date":
                kwargs[field_name] = _coerce_like_default(field_name, value, warn)
        params = cls(**kwargs)

        # DBNR cycle-stock days come in as group-labelled rows in Cost_Policy.
        for key, value in raw.items():
            if value is None:
                continue
            nk = _normalize_key(key)
            target = None
            if nk in ("1l_pure", "pure") or (nk.endswith("pure")):
                target = "dbnr_days_pure"
            elif "classic" in nk or "bekhero" in nk:
                target = "dbnr_days_classic"
            elif "small" in nk or "200_225" in nk or nk.startswith("200"):
                target = "dbnr_days_small"
            elif nk == "235ml" or nk == "235":
                target = "dbnr_days_235"
            if target:
                try:
                    setattr(params, target, int(round(float(value))))
                except (TypeError, ValueError):
                    pass

        # plan_start_date can arrive under several names
        for alias in ("plan_start_date", "wk0_monday_date", "wk0_monday",
                      "wk0monday", "plan_start", "wk0_monday_date_anchor"):
            if alias in {_normalize_key(k): None for k in raw} or alias in raw:
                pass
        anchor = _find_date(raw)
        if anchor is not None:
            params.plan_start_date = anchor
        else:
            warn("Cost_Policy: no plan-start / Wk0 Monday date found; "
                 "using today's date as the calendar anchor.")
        return params


def _match_field(norm_key: str, known_norm: Dict[str, str]):
    """Map a normalized Cost_Policy label to a Params field name.

    Handles unit suffixes (e.g. 'changeover_cost_per_hour_egp_h') by prefix
    matching, and a small alias table (e.g. 'global_oee' -> default_OEE).
    """
    if norm_key in COST_POLICY_ALIASES:
        return COST_POLICY_ALIASES[norm_key]
    if norm_key in known_norm:
        return known_norm[norm_key]
    # longest known field that the key starts with (avoids 'oee' eating others)
    best = None
    for fn_norm, fn in known_norm.items():
        if norm_key.startswith(fn_norm) and (best is None or len(fn_norm) > len(best[0])):
            best = (fn_norm, fn)
    return best[1] if best else None


def _normalize_key(key: str) -> str:
    """Lower-case, collapse spaces/dashes to underscores for tolerant matching."""
    return (
        str(key).strip().lower()
        .replace("-", "_").replace(" ", "_").replace("/", "_")
        .replace("(", "").replace(")", "").replace("%", "pct")
        .replace("__", "_")
    )


def _coerce_like_default(name: str, value: object, warn):
    """Coerce a raw cell value to the type of its default."""
    default = DEFAULTS.get(name)
    try:
        if isinstance(default, bool):
            return bool(value)
        if isinstance(default, int) and not isinstance(default, bool):
            return int(round(float(value)))
        if isinstance(default, float):
            return float(value)
    except (TypeError, ValueError):
        warn(f"Cost_Policy: could not read '{name}'='{value}'; using default {default}.")
        return default
    return value


def _find_date(raw: Dict[str, object]):
    """Pull the plan-start date out of Cost_Policy regardless of label."""
    import datetime as _dt

    for key, value in raw.items():
        nk = _normalize_key(key)
        if "monday" in nk or "plan_start" in nk or ("wk0" in nk and "date" in nk):
            if isinstance(value, (_dt.date, _dt.datetime)):
                return value.date() if isinstance(value, _dt.datetime) else value
            try:
                return _dt.date.fromisoformat(str(value)[:10])
            except (ValueError, TypeError):
                continue
    return None
