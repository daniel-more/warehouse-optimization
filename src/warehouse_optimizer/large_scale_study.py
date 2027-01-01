"""Large-scale multi-period warehouse benchmark using Lagrangian decomposition.

Runs matched synthetic benchmarks (up to 200,000+ SKUs) comparing vectorized
Manual, Greedy, and Lagrangian Network placement policies with strict
forecast-vs-actual separation and compact dashboard-compatible outputs.
"""
import argparse
import json
import platform
import time
from importlib.metadata import version
from pathlib import Path

import pandas as pd

from .array_model import generate_array_scenario
from .lagrangian import simulate_array

DEFAULT_METHODS = ("S01_manual", "S02_greedy", "L04_lagrangian_network")


def _print_progress(pct, method, week, total_weeks):
    print(f"  [{pct}%] {method}: week {week}/{total_weeks}", flush=True)


def run_large_scale_study(
    output,
    n_skus: int = 10_000,
    n_dcs: int = 3,
    n_regions: int = 5,
    weeks: int = 12,
    seed: int = 42,
    capacities=(100,),
    methods=DEFAULT_METHODS,
    exclusive: bool = True,
    zone_holding: float = 0.06,
    upstream_holding: float = 0.02,
    mip_gap: float = 0.02,
    max_iter: int = 40,
    time_limit: float = 30.0,
):
    """Run a large-scale matched policy study and save compact dashboard-ready outputs."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    capacities = tuple(capacities)
    methods = tuple(methods)
    if not capacities or len(set(capacities)) != len(capacities):
        raise ValueError("Capacities must be non-empty and unique")
    if not methods:
        raise ValueError("Select at least one method")

    t_gen0 = time.perf_counter()
    base_sc = generate_array_scenario(
        n_skus=n_skus,
        n_dcs=n_dcs,
        n_regions=n_regions,
        weeks=weeks,
        seed=seed,
    )
    gen_seconds = time.perf_counter() - t_gen0
    print(
        f"Generated {n_skus:,} SKUs x {n_dcs} DCs x {n_regions} regions x {weeks} weeks "
        f"in {gen_seconds:.2f}s",
        flush=True,
    )

    sens_comp = []
    sens_diag = []
    base_tables = None
    t_run0 = time.perf_counter()

    for pct in capacities:
        sc = base_sc if pct == 100 else base_sc.with_auto_capacity(pct)
        comp_list = []
        weekly_list = []
        util_list = []
        diag_list = []
        for method in methods:
            t_m = time.perf_counter()
            res = simulate_array(
                sc,
                method=method,
                exclusive=exclusive,
                zone_holding=zone_holding,
                upstream_holding=upstream_holding,
                mip_gap=mip_gap,
                max_iter=max_iter,
                time_limit=time_limit,
                progress=lambda m, w, tw, p=pct: _print_progress(p, m, w, tw),
            )
            elapsed_m = time.perf_counter() - t_m
            row = res["comparison"].iloc[0]
            print(
                f"  [{pct}%] {method} done in {elapsed_m:.1f}s | "
                f"obj=${row['objective']:,.0f} | fill={row['fill_rate'] * 100:.2f}% | "
                f"gap={(row['mean_planning_gap'] * 100 if pd.notna(row['mean_planning_gap']) else 0.0):.2f}%",
                flush=True,
            )
            comp_list.append(res["comparison"])
            weekly_list.append(res["weekly"])
            util_list.append(res["utilization"])
            diag_list.append(res["solver_diagnostics"])

        tables = {
            "comparison": pd.concat(comp_list, ignore_index=True),
            "weekly": pd.concat(weekly_list, ignore_index=True),
            "utilization": pd.concat(util_list, ignore_index=True),
            "solver_diagnostics": pd.concat(diag_list, ignore_index=True),
        }
        sens_comp.append(tables["comparison"].assign(capacity_pct=pct))
        sens_diag.append(tables["solver_diagnostics"].assign(capacity_pct=pct))
        if pct == 100 or len(capacities) == 1:
            base_tables = tables

    if base_tables is None:
        base_tables = tables

    total_run_seconds = time.perf_counter() - t_run0
    for k, df in base_tables.items():
        df.to_csv(output / f"{k}.csv", index=False)

    combined = pd.concat(sens_comp, ignore_index=True)
    if len(capacities) > 1:
        combined.to_csv(output / "sensitivity.csv", index=False)
        pd.concat(sens_diag, ignore_index=True).to_csv(
            output / "sensitivity_diagnostics.csv", index=False
        )

    cfg = dict(
        mode="large_scale_lagrangian",
        n_skus=n_skus,
        n_dcs=n_dcs,
        n_regions=n_regions,
        weeks=weeks,
        seed=seed,
        capacities=list(capacities),
        reference_capacity=100 if 100 in capacities else capacities[-1],
        methods=list(methods),
        exclusive=exclusive,
        zone_holding=zone_holding,
        upstream_holding=upstream_holding,
        mip_gap=mip_gap,
        max_iter=max_iter,
        time_limit=time_limit,
    )
    manifest = dict(
        name=f"Large-scale Lagrangian ({n_skus:,} SKUs)",
        config=cfg,
        timing=dict(
            generation_seconds=round(gen_seconds, 3),
            total_run_seconds=round(total_run_seconds, 3),
        ),
        versions=dict(
            python=platform.python_version(),
            numpy=version("numpy"),
            pandas=version("pandas"),
        ),
        comparison=json.loads(base_tables["comparison"].to_json(orient="records")),
    )
    (output / "run_manifest.json").write_text(
        json.dumps(manifest, indent=2, allow_nan=False) + "\n"
    )
    return combined


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True, help="Output directory for compact CSVs and manifest")
    p.add_argument("--skus", type=int, default=10_000, help="Number of synthetic SKUs (e.g. 200000)")
    p.add_argument("--dcs", type=int, default=3, help="Number of distribution centers")
    p.add_argument("--regions", type=int, default=5, help="Number of demand regions")
    p.add_argument("--weeks", type=int, default=12, help="Simulation length in weeks")
    p.add_argument("--seed", type=int, default=42, help="Random seed")
    p.add_argument("--capacity", nargs="+", type=int, default=[100], help="Automation capacity percents")
    p.add_argument("--methods", nargs="+", default=list(DEFAULT_METHODS), help="Policies to evaluate")
    p.add_argument("--mip-gap", type=float, default=0.02, help="Target Lagrangian duality gap")
    p.add_argument("--max-iter", type=int, default=40, help="Max subgradient iterations per week")
    p.add_argument("--time-limit", type=float, default=30.0, help="Per-week wall-clock time budget (s)")
    p.add_argument("--no-exclusive", action="store_true", help="Disable per-DC manual/auto exclusivity")
    args = p.parse_args(argv)
    df = run_large_scale_study(
        output=args.output,
        n_skus=args.skus,
        n_dcs=args.dcs,
        n_regions=args.regions,
        weeks=args.weeks,
        seed=args.seed,
        capacities=args.capacity,
        methods=args.methods,
        exclusive=not args.no_exclusive,
        mip_gap=args.mip_gap,
        max_iter=args.max_iter,
        time_limit=args.time_limit,
    )
    print("\n" + df[["capacity_pct", "method", "objective", "direct_cost", "fill_rate", "planning_seconds", "mean_planning_gap"]].to_string(index=False))


if __name__ == "__main__":
    main()
