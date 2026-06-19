"""Flavor classification and the default changeover rule (spec §9 / §5.5).

The Changeover_Matrix tab in the workbook is a flavor->flavor hours grid and is
authoritative when present.  These helpers (a) generate that default grid for
the template, and (b) apply the SKU-pair adjustments the grid can't express
(size change and cross-brand both force at least an intermediate clean).
"""

from __future__ import annotations

from typing import Dict, List

# Flavors that force a full 8 h CIP when you switch *to* them.
DARK_OR_TOMATO = {"tomato", "pomegranate", "red_grape", "mixed_berry"}

# Pulpy flavors -> intermediate 4 h (cross-brand also triggers intermediate).
PULPY = {"mango", "guava", "cocktail", "pineapple"}

# Light / clear flavors -> intermediate when switching between different ones.
LIGHT = {"orange", "apple", "lemon", "mango_nectar", "mixed_fruit"}

FULL_CIP_HOURS = 8.0
INTERMEDIATE_HOURS = 4.0
RINSE_HOURS = 1.0


def all_flavors() -> List[str]:
    return sorted(DARK_OR_TOMATO | PULPY | LIGHT)


# Substrings that mark a staining flavor (workbook spellings vary / truncate,
# e.g. 'pomegran', 'mixed berr', 'red grape').
DARK_SUBSTRINGS = ("tomato", "pomegran", "red grape", "redgrape", "grape", "berr")


def _norm_flavor(f: str) -> str:
    return str(f).strip().lower().replace("_", " ")


def _is_dark(flavor: str) -> bool:
    f = _norm_flavor(flavor)
    return any(sub in f for sub in DARK_SUBSTRINGS)


def base_changeover_hours(from_flavor: str, to_flavor: str) -> float:
    """Default flavor->flavor changeover hours (the matrix cell)."""
    f, t = _norm_flavor(from_flavor), _norm_flavor(to_flavor)
    if f == t:
        return RINSE_HOURS                 # same family -> quick rinse
    if _is_dark(t):
        return FULL_CIP_HOURS              # switching to a staining flavor
    return INTERMEDIATE_HOURS             # any other flavor change


def build_default_matrix(flavors: List[str]) -> Dict[str, Dict[str, float]]:
    """Materialise the full default grid for the template / fallback."""
    return {f: {t: base_changeover_hours(f, t) for t in flavors} for f in flavors}


def effective_changeover_hours(
    matrix: Dict[str, Dict[str, float]],
    from_flavor: str,
    to_flavor: str,
    size_change: bool,
    brand_change: bool,
) -> float:
    """Changeover hours for a concrete SKU->SKU transition.

    Starts from the flavor-grid value, then enforces "size change forces >=
    intermediate" and treats cross-brand as at least intermediate (spec §9).
    """
    base = _lookup(matrix, from_flavor, to_flavor)
    if size_change or brand_change:
        base = max(base, INTERMEDIATE_HOURS)
    return base


def _lookup(matrix: Dict[str, Dict[str, float]], f: str, t: str) -> float:
    f, t = f.lower(), t.lower()
    if f in matrix and t in matrix[f]:
        return matrix[f][t]
    # graceful fallback if a flavor is missing from a hand-edited matrix
    return base_changeover_hours(f, t)
