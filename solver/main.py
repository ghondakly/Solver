"""Command-line orchestrator (spec BUILD SEQUENCE + §11).

Run the whole pipeline with one command:

    python -m solver.main --workbook Dawlaya_Solver_Templates_v3.xlsx

Steps:
  1. Parse the workbook and print the "parse & confirm" summary.
  2. Stage-2 weekly model (Wk2..12)  -> RCCP + materials.
  3. Stage-1 daily MILP (Wk1)        -> sequenced schedule + costs.
  4. Write plan_output.xlsx + plan.json.

Use --parse-only to stop after step 1 (the spec's first approval gate).
"""

from __future__ import annotations

import argparse
import sys

from .calc import compute_sku_calcs, print_parse_summary
from .outputs import write_outputs
from .parse import parse_workbook
from .stage1 import print_stage1_summary, solve_stage1
from .stage2 import print_stage2_summary, solve_stage2
from .template import write_template


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Dawlaya production planning solver")
    ap.add_argument("--workbook", "-w", default="Dawlaya_Solver_Templates_v3.xlsx",
                    help="input Excel workbook")
    ap.add_argument("--xlsx-out", default="plan_output.xlsx", help="output workbook")
    ap.add_argument("--json-out", default="plan.json", help="output JSON for the UI")
    ap.add_argument("--parse-only", action="store_true",
                    help="stop after the parse & confirm summary (approval gate)")
    ap.add_argument("--stage2-only", action="store_true",
                    help="run only the weekly Wk2..12 rough-cut model")
    ap.add_argument("--time-limit", type=int, default=None,
                    help="override solver time limit (seconds)")
    ap.add_argument("--gap", type=float, default=None,
                    help="override optimality gap (e.g. 0.01 = 1%%)")
    ap.add_argument("--make-template", metavar="PATH", default=None,
                    help="write a fresh sample/fillable workbook and exit")
    args = ap.parse_args(argv)

    if args.make_template:
        write_template(args.make_template)
        return 0

    # ---- Step 1: parse & confirm ------------------------------------
    data = parse_workbook(args.workbook)
    if args.time_limit is not None:
        data.params.solver_time_limit_s = args.time_limit
    if args.gap is not None:
        data.params.solver_gap = args.gap

    calcs = compute_sku_calcs(data)
    print_parse_summary(data, calcs)

    if args.parse_only:
        print("Parse-only mode: stopping at the approval gate (spec step 1).")
        return 0

    # ---- Step 2: weekly rough-cut -----------------------------------
    print("\nSolving Stage-2 (weekly Wk2..12) ...")
    s2 = solve_stage2(data, calcs)
    print_stage2_summary(s2, data)

    if args.stage2_only:
        print("Stage-2-only mode: skipping the daily MILP and outputs.")
        return 0

    # ---- Step 3: daily MILP -----------------------------------------
    print("\nSolving Stage-1 (Wk1 daily sequencing) ...")
    s1 = solve_stage1(data, calcs)
    print_stage1_summary(s1, data)

    # ---- Step 4: outputs --------------------------------------------
    print("\nWriting outputs ...")
    write_outputs(data, calcs, s1, s2, args.xlsx_out, args.json_out)

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
