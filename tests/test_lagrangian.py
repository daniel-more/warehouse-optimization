"""Verification tests for the vectorized array model and Lagrangian decomposition solver.

Cross-checks exactness, valid lower bounds, strict feasibility, and accounting
directly against the V0.3 Pyomo/HiGHS MILP and dispatch LP.
"""
import json
import numpy as np
import pandas as pd
import pyomo.environ as pyo
import pytest

from warehouse_app.api.catalog import discover_references
from warehouse_optimizer.array_model import (
    ArrayScenario,
    _greedy_place_and_dispatch,
    generate_array_scenario,
    transition_array,
)
from warehouse_optimizer.dynamic_data import generate_dynamic
from warehouse_optimizer.dynamic_optimization import solve_window
from warehouse_optimizer.inventory_state import transition
from warehouse_optimizer.lagrangian import (
    evaluate_lagrangian_dual,
    simulate_array,
    solve_bipartite_max_weight,
    solve_dispatch_lagrangian,
    solve_week_lagrangian,
)
from warehouse_optimizer.large_scale_study import run_large_scale_study
from warehouse_optimizer.network import inputs


def test_bipartite_max_weight_matches_highs_lp():
    rng = np.random.default_rng(123)
    M, S, R = 20, 4, 5
    supply = rng.uniform(0.0, 50.0, size=(M, S))
    demand = rng.uniform(0.0, 40.0, size=(M, R))
    profit = rng.uniform(-6.0, 22.0, size=(M, S, R))
    F = solve_bipartite_max_weight(supply, demand, profit)

    assert np.all(F >= -1e-10)
    assert np.all(F.sum(axis=2) <= supply + 1e-8)
    assert np.all(F.sum(axis=1) <= demand + 1e-8)

    solver = pyo.SolverFactory("appsi_highs")
    for m_i in range(M):
        mod = pyo.ConcreteModel()
        mod.F = pyo.Var(range(S), range(R), domain=pyo.NonNegativeReals)
        mod.sup = pyo.Constraint(range(S), rule=lambda m, u: sum(m.F[u, r] for r in range(R)) <= supply[m_i, u])
        mod.dem = pyo.Constraint(range(R), rule=lambda m, r: sum(m.F[u, r] for u in range(S)) <= demand[m_i, r])
        mod.obj = pyo.Objective(
            expr=sum(profit[m_i, u, r] * mod.F[u, r] for u in range(S) for r in range(R)),
            sense=pyo.maximize,
        )
        solver.solve(mod)
        lp_val = float(pyo.value(mod.obj))
        ssp_val = float(np.sum(F[m_i] * profit[m_i]))
        assert abs(lp_val - ssp_val) < 1e-7


def test_array_scenario_and_transition_match_v3():
    s = generate_dynamic(n_skus=20, weeks=4, seed=42)
    sc = ArrayScenario.from_scenario(s)
    z = inputs(s.network)

    plan = _greedy_place_and_dispatch(sc, sc.initial, sc.arrivals[0], sc.actual[0], exclusive=True)
    st_arr, met_arr, vol_arr, min_arr = transition_array(sc, sc.initial, sc.arrivals[0], sc.actual[0], plan)
    st_v3, met_v3, vol_v3, min_v3 = transition(
        z, s.initial, s.arrivals[1], s.actual[1], sc.to_v3_plan(plan), exclusive=True
    )

    for key in (
        "inbound_cost",
        "picking_cost",
        "outbound_cost",
        "holding_cost",
        "shortage_cost",
        "direct_cost",
        "objective",
        "demand",
        "fulfilled",
        "unmet",
        "placed",
        "upstream_end",
        "zone_end",
    ):
        assert abs(met_arr[key] - met_v3[key]) < 1e-6, key

    for j, dc_id in enumerate(sc.dc_ids):
        for a, area_name in enumerate(("manual", "auto")):
            assert abs(vol_arr[j, a] - vol_v3[dc_id, area_name]) < 1e-6
            assert abs(min_arr[j, a] - min_v3[dc_id, area_name]) < 1e-6


@pytest.mark.parametrize("exclusive", [True, False])
def test_lagrangian_dual_is_valid_lower_bound_vs_pyomo_milp(exclusive):
    s = generate_dynamic(n_skus=30, weeks=4, seed=42)
    sc = ArrayScenario.from_scenario(s)
    z = inputs(s.network)

    _, diag_milp = solve_window(
        z,
        s.initial,
        [s.arrivals[1]],
        [s.forecasts[1, 1]],
        exclusive=exclusive,
        time_limit=15.0,
        mip_gap=0.01,
    )
    plan_lag, diag_lag, (lv, lm) = solve_week_lagrangian(
        sc,
        sc.initial,
        sc.arrivals[0],
        sc.forecast(1, 1),
        exclusive=exclusive,
        mip_gap=0.005,
        max_iter=50,
    )

    # 1. Valid mathematical lower bound: LB <= exact MILP objective (within solver tolerance)
    assert diag_lag["bound"] <= diag_milp["objective"] + 1e-3
    assert diag_lag["bound"] <= diag_lag["objective"] + 1e-6

    # 2. Strictly feasible under untouched V0.3 transition validator with identical accounting
    _, met_v3, _, _ = transition(
        z,
        s.initial,
        s.arrivals[1],
        s.forecasts[1, 1],
        sc.to_v3_plan(plan_lag),
        exclusive=exclusive,
    )
    assert abs(met_v3["objective"] - diag_lag["objective"]) < 1e-5

    # 3. Primal quality: beats greedy decisively and stays within 5% of exact MILP
    assert diag_lag["objective"] < diag_lag["heuristic_objective"]
    assert diag_lag["objective"] <= diag_milp["objective"] * 1.05

    # 4. Dual evaluation at arbitrary positive multipliers also yields valid lower bound
    L_test, _, _, _, _ = evaluate_lagrangian_dual(
        sc, sc.initial, sc.arrivals[0], sc.forecast(1, 1), lv + 0.1, lm + 0.1, exclusive=exclusive
    )
    assert L_test <= diag_milp["objective"] + 1e-3


def test_dispatch_lagrangian_matches_highs_lp():
    s = generate_dynamic(n_skus=30, weeks=4, seed=42)
    sc = ArrayScenario.from_scenario(s)
    z = inputs(s.network)

    # Use a realistic placement, then compare fixed-placement dispatch LP vs Lagrangian dispatch
    plan_place, _, lam = solve_week_lagrangian(
        sc, sc.initial, sc.arrivals[0], sc.forecast(1, 1), exclusive=True, max_iter=30
    )
    fixed_v3 = sc.to_v3_plan(plan_place).placed

    plans_lp, diag_lp = solve_window(
        z, s.initial, [s.arrivals[1]], [s.actual[1]], exclusive=True, fixed=fixed_v3, time_limit=10.0
    )
    avail = sc.initial.zone + plan_place.placed
    Q_lag, unmet_lag, diag_lag, _ = solve_dispatch_lagrangian(
        sc, avail, sc.actual[0], zone_holding=0.06, init_mu=lam[1], max_iter=30
    )
    # Full objective includes fixed inbound + upstream holding; compare via transition_array
    from warehouse_optimizer.array_model import ArrayPlan

    exec_plan = ArrayPlan(
        cartons=plan_place.cartons, placed=plan_place.placed, picked=Q_lag, unmet=unmet_lag
    )
    _, met_lag, _, _ = transition_array(sc, sc.initial, sc.arrivals[0], sc.actual[0], exec_plan)
    _, met_v3, _, _ = transition(z, s.initial, s.arrivals[1], s.actual[1], sc.to_v3_plan(exec_plan))
    assert abs(met_lag["objective"] - met_v3["objective"]) < 1e-5
    assert met_lag["objective"] <= diag_lp["objective"] * 1.015


def test_multiweek_rolling_replay_and_scale():
    sc = generate_array_scenario(n_skus=200, weeks=4, seed=42)
    res_manual = simulate_array(sc, method="S01_manual")
    res_greedy = simulate_array(sc, method="S02_greedy")
    res_lag = simulate_array(sc, method="L04_lagrangian_network", max_iter=30, mip_gap=0.02)

    obj_m = float(res_manual["comparison"].iloc[0]["objective"])
    obj_g = float(res_greedy["comparison"].iloc[0]["objective"])
    obj_l = float(res_lag["comparison"].iloc[0]["objective"])

    assert obj_l < obj_g < obj_m
    assert len(res_lag["weekly"]) == 4
    assert len(res_lag["utilization"]) == 4 * 3 * 2
    assert len(res_lag["solver_diagnostics"]) == 8
    plan_diag = res_lag["solver_diagnostics"][res_lag["solver_diagnostics"]["stage"] == "planning"]
    assert (plan_diag["bound"] <= plan_diag["objective"] + 1e-5).all()
    assert float(res_lag["comparison"].iloc[0]["mean_planning_gap"]) < 0.08


def test_large_scale_study_cli_and_catalog_discovery(tmp_path):
    out_dir = tmp_path / "scale_500"
    df = run_large_scale_study(
        output=out_dir,
        n_skus=500,
        weeks=4,
        seed=42,
        capacities=(100,),
        methods=("S01_manual", "S02_greedy", "L04_lagrangian_network"),
        max_iter=25,
        mip_gap=0.02,
    )
    assert len(df) == 3
    for fname in ("comparison.csv", "weekly.csv", "utilization.csv", "solver_diagnostics.csv", "run_manifest.json"):
        assert (out_dir / fname).is_file()
    # Compact export: no multi-GB per-SKU raw ledgers written
    assert not (out_dir / "inventory.csv").exists()
    manifest = json.loads((out_dir / "run_manifest.json").read_text())
    assert manifest["config"]["mode"] == "large_scale_lagrangian"
    assert manifest["config"]["n_skus"] == 500

    # Verify the dynamic dashboard catalog discovers the compact large-scale run cleanly
    refs = discover_references(tmp_path)
    assert len(refs) == 1
    assert refs[0]["id"] == "scale_500"
    assert "Large-scale Lagrangian" in refs[0]["name"]
