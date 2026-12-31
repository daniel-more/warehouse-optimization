"""Run a six-policy benchmark at matched automation throughput levels."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import partial
import json
import os
import platform
import time
from importlib.metadata import version
from pathlib import Path

import pandas as pd

from .dynamic_data import generate_dynamic
from .strategies import (CAPACITIES, POLICIES, _init_worker,
                         automation_capacity, compare_strategies, run_policy,
                         summarize_strategy_runs)


def _report_progress(pct, method, week, total_weeks):
    print(f"  [{pct}%] {method}: week {week}/{total_weeks}", flush=True)


def _run_study_task(scenario, pct, name, horizon, kind, opts, show_progress):
    start = time.perf_counter()
    progress = partial(_report_progress, pct) if show_progress else None
    result = run_policy(scenario,
                        name,
                        horizon,
                        kind,
                        progress=progress,
                        **opts)
    return pct, name, result, time.perf_counter() - start


def run_study(output,
              n_skus=30,
              weeks=12,
              seed=42,
              capacities=CAPACITIES,
              time_limit=2.,
              mip_gap=.05,
              workers=None,
              relax_future=False):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    capacities = tuple(capacities)
    if not capacities or len(set(capacities)) != len(
            capacities) or not set(capacities) <= set(CAPACITIES):
        raise ValueError("Select unique capacity levels from 80,100,120")
    if workers is not None and (isinstance(workers, bool)
                                or not isinstance(workers, int)
                                or workers < 1):
        raise ValueError("workers must be a positive integer")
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
    total_tasks = len(capacities) * len(POLICIES)
    if workers is None:
        effective_workers = 1 if (n_skus <= 6 and weeks <= 4) else min(
            total_tasks, os.cpu_count() or 1)
    else:
        effective_workers = min(workers, total_tasks)
    opts = dict(time_limit=time_limit,
                mip_gap=mip_gap,
                relax_future=relax_future)
    frames = []
    diagnostics = []
    base = None
    if effective_workers == 1:
        for capacity_index, pct in enumerate(capacities, start=1):
            print(
                f"Running capacity {pct}% ({capacity_index}/{len(capacities)})",
                flush=True)
            tables = compare_strategies(automation_capacity(s, pct),
                                        progress=partial(_report_progress, pct),
                                        workers=1,
                                        **opts)
            frames.append(tables["comparison"].assign(capacity_pct=pct))
            diagnostics.append(
                tables["solver_diagnostics"].assign(capacity_pct=pct))
            if pct == 100 or len(capacities) == 1: base = tables
    else:
        print(
            f"Running {total_tasks} policy runs across capacities "
            f"{list(capacities)} with {effective_workers} workers",
            flush=True)
        scenarios = {pct: automation_capacity(s, pct) for pct in capacities}
        # Schedule heaviest policies first (LPT) across all capacities to minimize makespan.
        tasks = [(scenarios[pct], pct, name, h, kind, opts, True)
                 for name, h, kind in reversed(POLICIES)
                 for pct in capacities]
        runs_by_pct = {pct: {} for pct in capacities}
        with ProcessPoolExecutor(max_workers=effective_workers,
                                 initializer=_init_worker) as pool:
            futures = [pool.submit(_run_study_task, *task) for task in tasks]
            for fut in as_completed(futures):
                pct, name, run, elapsed = fut.result()
                runs_by_pct[pct][name] = run
                print(f"  [{pct}%] {name}: completed in {elapsed:.1f}s",
                      flush=True)
        for pct in capacities:
            ordered_runs = [runs_by_pct[pct][name] for name, _, _ in POLICIES]
            tables = summarize_strategy_runs(ordered_runs)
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
               exclusive=True,
               relax_future=relax_future)
    manifest = dict(config=cfg,
                    versions=dict(python=platform.python_version(),
                                  pyomo=version("pyomo"),
                                  highspy=version("highspy")),
                    comparison=json.loads(
                        base["comparison"].to_json(orient="records")))
    (output / "run_manifest.json"
     ).write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
    return combined


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True)
    p.add_argument("--small", action="store_true")
    p.add_argument("--skus", type=int, default=None)
    p.add_argument("--weeks", type=int, default=None)
    p.add_argument("--capacity", nargs="+", type=int, default=list(CAPACITIES))
    p.add_argument("--time-limit", type=float, default=2.)
    p.add_argument("--mip-gap", type=float, default=0.05)
    p.add_argument("--workers", type=int, default=None)
    p.add_argument("--relax-future", action="store_true")
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args(argv)
    n_skus = args.skus if args.skus is not None else (6 if args.small else 30)
    weeks = args.weeks if args.weeks is not None else (4 if args.small else 12)
    print(
        run_study(args.output,
                  n_skus=n_skus,
                  weeks=weeks,
                  capacities=args.capacity,
                  time_limit=args.time_limit,
                  mip_gap=args.mip_gap,
                  workers=args.workers,
                  relax_future=args.relax_future,
                  seed=args.seed).to_string(index=False))


if __name__ == "__main__": main()
