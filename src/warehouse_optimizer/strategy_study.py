"""Run a six-policy benchmark at matched automation throughput levels."""
import argparse
import json
import platform
from importlib.metadata import version
from pathlib import Path

import pandas as pd

from .dynamic_data import generate_dynamic
from .strategies import CAPACITIES, automation_capacity, compare_strategies


def run_study(output,
              n_skus=30,
              weeks=12,
              seed=42,
              capacities=CAPACITIES,
              time_limit=2.,
              mip_gap=.03):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    capacities = tuple(capacities)
    if not capacities or len(set(capacities)) != len(
            capacities) or not set(capacities) <= set(CAPACITIES):
        raise ValueError("Select unique capacity levels from 80,100,120")
    s = generate_dynamic(n_skus=n_skus,
                         n_dcs=3,
                         n_regions=5,
                         weeks=weeks,
                         seed=seed)
    for k, v in s.network.tables().items():
        v.to_csv(output / f"input_{k}.csv", index=False)
    pd.DataFrame([(t, i, r, v) for t, d in s.actual.items()
                  for (i, r), v in d.items()],
                 columns=["week", "sku", "region",
                          "actual"]).to_csv(output / "input_actual.csv",
                                            index=False)
    pd.DataFrame([(o, t, i, r, v) for (o, t), d in s.forecasts.items()
                  for (i, r), v in d.items()],
                 columns=["origin", "target", "sku", "region", "forecast"
                          ]).to_csv(output / "input_forecast_vintages.csv",
                                    index=False)
    pd.DataFrame([(t, i, v) for t, d in s.arrivals.items()
                  for i, v in d.items()],
                 columns=["week", "sku",
                          "units"]).to_csv(output / "input_arrivals.csv",
                                           index=False)
    pd.DataFrame([(i, "UPSTREAM", "upstream", v)
                  for i, v in s.initial.upstream.items()] +
                 [(*k, v) for k, v in s.initial.zone.items()],
                 columns=["sku", "dc", "area", "units"
                          ]).to_csv(output / "input_initial_inventory.csv",
                                    index=False)
    frames = []
    diagnostics = []
    base = None
    for capacity_index, pct in enumerate(capacities, start=1):
        print(f"Running capacity {pct}% ({capacity_index}/{len(capacities)})",
              flush=True)

        def report_progress(method, week, total_weeks):
            print(f"  [{pct}%] {method}: week {week}/{total_weeks}",
                  flush=True)

        tables = compare_strategies(automation_capacity(s, pct),
                                    time_limit=time_limit,
                                    mip_gap=mip_gap,
                                    progress=report_progress)
        frames.append(tables["comparison"].assign(capacity_pct=pct))
        diagnostics.append(
            tables["solver_diagnostics"].assign(capacity_pct=pct))
        if pct == 100 or len(capacities) == 1: base = tables
    if base is None:
        base = tables  # only when caller explicitly omits the reference level
    for k, v in base.items():
        v.to_csv(output / f"{k}.csv", index=False)
    combined = pd.concat(frames, ignore_index=True)
    combined.to_csv(output / "sensitivity.csv", index=False)
    pd.concat(diagnostics,
              ignore_index=True).to_csv(output / "sensitivity_diagnostics.csv",
                                        index=False)
    cfg = dict(mode="strategy_study",
               n_skus=n_skus,
               n_dcs=3,
               n_regions=5,
               weeks=weeks,
               seed=seed,
               capacities=list(capacities),
               reference_capacity=100 if 100 in capacities else capacities[-1],
               time_limit=time_limit,
               mip_gap=mip_gap,
               horizons=[1, 4],
               exclusive=True)
    manifest = dict(config=cfg,
                    versions=dict(python=platform.python_version(),
                                  pyomo=version("pyomo"),
                                  highspy=version("highspy")),
                    comparison=json.loads(
                        base["comparison"].to_json(orient="records")))
    (output / "run_manifest.json"
     ).write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
    return combined


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True)
    p.add_argument("--small", action="store_true")
    p.add_argument("--capacity", nargs="+", type=int, default=list(CAPACITIES))
    p.add_argument("--time-limit", type=float, default=2.)
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args()
    print(
        run_study(args.output,
                  n_skus=6 if args.small else 30,
                  weeks=4 if args.small else 12,
                  capacities=args.capacity,
                  time_limit=args.time_limit,
                  seed=args.seed).to_string(index=False))


if __name__ == "__main__": main()
