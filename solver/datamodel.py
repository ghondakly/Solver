"""Typed in-memory representation of the parsed workbook.

These dataclasses are the single source of truth the solvers read from, so the
Excel layout is decoupled from the optimisation code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional

import pandas as pd

from .config import Params


# Line-eligibility groups (spec §5.2).  Brand is separate from group.
GROUP_PURE = "1L-Pure"
GROUP_CB = "1L-CB"        # 1L Classic / Bekhero
GROUP_SMALL = "Small"     # 200 / 225 ml
GROUP_235 = "235ml"

# Size (ml) keyed by the size label used in SKU_Master.
SIZE_LITERS = {"1L": 1.0, "1000ml": 1.0, "235ml": 0.235, "200ml": 0.2, "225ml": 0.225}


@dataclass
class SKU:
    code: str
    name: str
    brand: str               # Pure / Classic / Bekhero
    size: str                # "1L", "235ml", ...
    group: str               # one of GROUP_*
    flavor: str
    eligible_lines: List[str]
    pasteurizer: str
    packs_per_carton: int
    cartons_per_pallet: float
    t_per_carton: float
    primary_line_cartons_h: float
    margin_EGP_per_carton: float
    priority_rank: int        # 1 = highest out-of-stock risk

    @property
    def size_liters(self) -> float:
        return SIZE_LITERS.get(self.size, 1.0)

    @property
    def liters_per_carton(self) -> float:
        return self.size_liters * self.packs_per_carton

    @property
    def priority_weight(self) -> float:
        """Higher for higher-risk SKUs so they are expensive to drop.

        priority_rank 1 is the most critical; we invert so rank 1 → biggest
        weight.  Capped range keeps the penalty well-behaved.
        """
        return 1.0 + max(0, 10 - self.priority_rank) * 0.5


@dataclass
class Line:
    line: str
    group: str
    speed_cartons_h: float
    OEE: float
    pasteurizer: str


@dataclass
class Pasteurizer:
    name: str
    rated_L_h: float
    feeds_lines: List[str] = field(default_factory=list)


@dataclass
class ParsedData:
    """Everything the model needs, already cleaned and typed."""

    params: Params
    skus: Dict[str, SKU]
    lines: Dict[str, Line]
    pasteurizers: Dict[str, Pasteurizer]

    # availability factor [line][period] ; period keys: "Wk1-D1".."Wk1-D7", "Wk2".."Wk12"
    availability: Dict[str, Dict[str, float]]

    # changeover hours [from_flavor][to_flavor]
    changeover: Dict[str, Dict[str, float]]

    # weekly demand cartons: demand[code][week]  week in 0..12
    demand: Dict[str, Dict[int, float]]

    # 13-week history of (actual - forecast) per SKU, most-recent last
    ss_history: Dict[str, List[float]]

    # PSI Wk0: opening / production / ship / sellout per SKU (cartons)
    psi_wk0: Dict[str, Dict[str, float]]

    # In-quality batches: list of dicts {code, cartons, release_date}
    in_quality: List[dict]

    # Planned production by date: planned[code][iso_date] = cartons
    planned_production: Dict[str, Dict[str, float]]

    # Optional pre-computed overrides (used if present, else recomputed)
    overrides: Dict[str, pd.DataFrame] = field(default_factory=dict)

    # Calendar helpers (filled by parse)
    wk1_days: List[date] = field(default_factory=list)   # 7 dates of Wk1

    warnings: List[str] = field(default_factory=list)

    # --- convenience accessors -------------------------------------------
    def lines_for_sku(self, code: str) -> List[str]:
        sku = self.skus[code]
        return [ln for ln in sku.eligible_lines if ln in self.lines]

    def skus_for_line(self, line: str) -> List[str]:
        return [c for c, s in self.skus.items() if line in self.lines_for_sku(c)]
