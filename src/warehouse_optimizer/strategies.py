"""Matched allocation-policy study. Rules use only the current forecast vintage."""
from concurrent.futures import ProcessPoolExecutor
import math
import os
from dataclasses import replace
from functools import partial

import pandas as pd

from .dynamic_optimization import greedy_week, solve_window
from .inventory_state import TOL, transition
from .rolling_horizon import simulate, summarize

POLICIES = (
    ("S01_manual", 1, "manual"),
    ("S02_greedy", 1, "greedy"),
    ("S03_myopic_area", 1, "area"),
    ("S04_myopic_network", 1, "network"),
    ("S05_rolling_area", 4, "area"),
    ("S06_rolling_network", 4, "network"),
)
CAPACITIES = (80, 100, 120)


def automation_capacity(s, percent):
    """Scale auto picking minutes only; preserve all inputs and opening inventory."""
    if percent not in CAPACITIES:
        raise ValueError("Capacity must be 80, 100 or 120 percent")
    df = s.network.dc_area_capacity.copy()
    mask = df.area == "auto"
    df.loc[mask,
           "minute_capacity"] = df.loc[mask, "minute_capacity"] * percent / 100
    return replace(s, network=replace(s.network, dc_area_capacity=df))


def rule_targets(z, state, arrivals, forecast):
    """Whole-carton DC ceilings; cheapest outbound first, then alternate DCs.
    Offset forecast with opening stock before allocating new receipts. Aggregate
    storage is a coarse ceiling; zone feasibility may leave some quota unused.
    """
    quota = {(i, j): 0. for i in z["I"] for j in z["J"]}
    remaining = {i: state.upstream[i] + arrivals[i] for i in z["I"]}
    free = {
        j: sum(z["space"][j, a] for a in ("manual", "auto"))
        for j in z["J"]
    }
    opening = {
        (i, j): sum(state.zone.get((i, j, a), 0.) for a in ("manual", "auto"))
        for i in z["I"]
        for j in z["J"]
    }
    for (i, j), q in opening.items():
        free[j] -= q * z["vol"][i]
    virtual = opening.copy()
    for i, r in sorted(forecast,
                       key=lambda k: (-z["penalty"][k[0]], -forecast[k], k)):
        need = forecast[i, r]
        b = z["carton"][i]
        v = z["vol"][i]
        route = sorted(z["J"], key=lambda j: (z["outbound"][j, r], j))
        # Avoid new placement if opening stock can meet the forecast elsewhere.
        for j in route:
            q = min(need, virtual[i, j])
            virtual[i, j] -= q
            need -= q
        for j in route:
            if need <= TOL: break
            n = max(
                0,
                min(math.floor((remaining[i] + TOL) / b),
                    math.floor((free[j] + TOL) / (b * v)),
                    math.ceil(need / b)))
            q = n * b
            if not q: continue
            quota[i, j] += q
            remaining[i] -= q
            free[j] -= q * v
            used = min(q, need)
            need -= used
            virtual[i, j] += q - used
    return quota


def rule_placement(z,
                   state,
                   arrivals,
                   quota,
                   exclusive=True,
                   manual_only=False):
    """Priority by picking-cost saving per auto minute; whole-carton feasibility.
    Opening stock reserves a conservative share of throughput. Unplaced quota
    stays upstream. A final partial carton can be picked in the dispatch LP.
    """
    stock = {i: state.upstream[i] + arrivals[i] for i in z["I"]}
    free = z["space"].copy()
    minutes = z["minutes"].copy()
    used = {}
    placed = {}
    left = quota.copy()
    for k, q in state.zone.items():
        i, j, a = k
        free[j, a] -= q * z["vol"][i]
        minutes[j, a] = max(0., minutes[j, a] - q * z["time"][k])
        if q > TOL: used[i, j] = a

    def add(k):
        i, j, a = k
        if not z["eligible"].get(k) or (exclusive and used.get(
            (i, j), a) != a):
            return
        if minutes[j, a] <= TOL: return
        b = z["carton"][i]
        v = z["vol"][i]
        p = z["time"][k]
        n = max(
            0,
            min(math.floor((stock[i] + TOL) / b),
                math.floor((left[i, j] + TOL) / b),
                math.floor((free[j, a] + TOL) / (b * v)),
                math.ceil(minutes[j, a] / (p * b))))
        q = n * b
        if q:
            placed[k] = q
            stock[i] -= q
            left[i, j] -= q
            free[j, a] -= q * v
            minutes[j, a] = max(0., minutes[j, a] - q * p)
            used[i, j] = a

    auto = [(i, j, "auto") for i, j in quota if z["eligible"][i, j, "auto"]
            and z["pick"][i, j, "manual"] > z["pick"][i, j, "auto"]]
    auto.sort(key=lambda k: (-(z["pick"][k[0], k[1], "manual"] - z["pick"][k])
                             / z["time"][k], k))
    if not manual_only:
        for k in auto:
            add(k)
    for i, j in sorted(quota,
                       key=lambda k: (-z["penalty"][k[0]], -quota[k], k)):
        add((i, j, "manual"))
    # If exclusivity locks existing inventory in auto, do not silently move it;
    # manual baseline never places new auto cartons.
    return placed


def plan_policy(z, state, arrivals, forecasts, kind, **opts):
    if kind == "network":
        return solve_window(z, state, arrivals, forecasts, **opts)
    exclusive = opts.get("exclusive", True)
    acc = {
        k: opts[k]
        for k in ("exclusive", "zone_holding", "upstream_holding")
    }
    projected = state
    caps = []
    plans = []
    for a, d in zip(arrivals, forecasts):
        cap = rule_targets(z, projected, a, d)
        placed = rule_placement(z,
                                projected,
                                a,
                                cap,
                                exclusive,
                                manual_only=kind == "manual")
        p = greedy_week(z, projected, a, d, exclusive, fixed=placed)
        projected, _, _, _ = transition(z, projected, a, d, p, **acc)
        caps.append(cap)
        plans.append(p)
    plans, diag = solve_window(z,
                               state,
                               arrivals,
                               forecasts,
                               **opts,
                               placement_caps=caps,
                               fallback_plans=plans,
                               heuristic_only=kind in ("manual", "greedy"))
    if kind == "manual": diag["source"] = "manual"
    return plans, diag


def _init_worker():
    """Keep linear algebra libraries single-threaded inside parallel workers."""
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                "NUMEXPR_NUM_THREADS"):
        os.environ[var] = "1"


def run_policy(s, name, horizon, kind, progress=None, **opts):
    """Run one named policy simulation (picklable top-level worker entry)."""
    return simulate(s,
                    horizon,
                    name,
                    planner=partial(plan_policy, kind=kind),
                    progress=progress,
                    **opts)


def summarize_strategy_runs(runs):
    """Aggregate per-policy simulation tables into comparison metrics."""
    tables = summarize(runs)
    comp = tables["comparison"]
    diag = tables["solver_diagnostics"]
    planning = diag[diag.stage == "planning"]
    stats = planning.groupby("method", sort=False).agg(
        planning_seconds=("seconds", "sum"),
        mean_planning_gap=("gap", "mean"),
        heuristic_weeks=("source", lambda x:
                         (x != "solver").sum())).reset_index()
    comp = comp.merge(stats, on="method")
    comp["cost_per_fulfilled"] = comp.direct_cost.div(
        comp.fulfilled.where(comp.fulfilled > 0))
    util = tables["utilization"]
    auto = util[util.area == "auto"].groupby("method")[[
        "minutes_used", "minute_capacity"
    ]].sum()
    comp = comp.merge(
        (auto.minutes_used / auto.minute_capacity).rename("auto_utilization"),
        on="method")
    tables["comparison"] = comp
    return tables


def _run_policy_task(s, name, horizon, kind, progress, opts):
    return name, run_policy(s, name, horizon, kind, progress=progress, **opts)


def compare_strategies(s, progress=None, workers=1, **opts):
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError("workers must be a positive integer")
    effective_workers = min(workers, len(POLICIES))
    if effective_workers == 1:
        runs = [
            run_policy(s, name, h, kind, progress=progress, **opts)
            for name, h, kind in POLICIES
        ]
    else:
        results = {}
        with ProcessPoolExecutor(max_workers=effective_workers,
                                 initializer=_init_worker) as pool:
            # Schedule heaviest policies (S06, S05) first to minimize makespan.
            futures = [
                pool.submit(_run_policy_task, s, name, h, kind, progress, opts)
                for name, h, kind in reversed(POLICIES)
            ]
            for fut in futures:
                name, run = fut.result()
                results[name] = run
        runs = [results[name] for name, _, _ in POLICIES]
    return summarize_strategy_runs(runs)
