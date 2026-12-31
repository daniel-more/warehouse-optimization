import math
import numpy as np
import pytest
from warehouse_optimizer.dynamic_data import generate_dynamic, State
from warehouse_optimizer.inventory_state import Plan, transition
from warehouse_optimizer.dynamic_optimization import greedy_week, solve_window, build_model
from warehouse_optimizer.rolling_horizon import simulate, compare
from warehouse_optimizer.network import inputs


@pytest.fixture(scope="module")
def scenario():
    return generate_dynamic(4, 2, 2, seed=7, weeks=3)


def test_forecast_vintages(scenario):
    s = scenario
    z = inputs(s.network)
    for (origin, target), d in s.forecasts.items():
        assert origin <= target
        for i, r in d:

            def factor(t):
                return 1 + (.5 if (t + z["I"].index(i) % 5) % 6 == 0 else 0)

            rate = (4 * z["demand"][i, r] +
                    sum(s.actual[p][i, r] / factor(p)
                        for p in range(1, origin))) / (4 + origin - 1)
            assert d[i, r] == round(rate * factor(target))


def test_shared_initial_stock(scenario):
    z = inputs(scenario.network)
    for i in z["I"]:
        assert scenario.initial.upstream[i] + sum(
            v for k, v in scenario.initial.zone.items()
            if k[0] == i) == z["stock"][i]


def test_greedy_transition(scenario):
    s = scenario
    z = inputs(s.network)
    p = greedy_week(z, s.initial, s.arrivals[1], s.forecasts[1, 1])
    nxt, metrics, vol, mins = transition(z, s.initial, s.arrivals[1],
                                         s.forecasts[1, 1], p)
    assert metrics["fulfilled"] + metrics["unmet"] == pytest.approx(
        metrics["demand"])
    assert all(vol[k] <= z["space"][k] + 1e-5 for k in vol)
    assert all(mins[k] <= z["minutes"][k] + 1e-5 for k in mins)
    assert sum(nxt.zone.values()) + sum(
        nxt.upstream.values()) == pytest.approx(
            sum(s.initial.zone.values()) + sum(s.initial.upstream.values()) +
            sum(s.arrivals[1].values()) - metrics["fulfilled"])


def test_fractional_carton_rejected(scenario):
    s = scenario
    z = inputs(s.network)
    k = next(k for k, v in z["eligible"].items() if v)
    with pytest.raises(ValueError, match="whole cartons"):
        transition(z, s.initial, s.arrivals[1], s.actual[1],
                   Plan({k: .5}, {}, s.actual[1]))


def test_no_relocation_and_pick_without_stock(scenario):
    s = scenario
    z = inputs(s.network)
    i, j, a = next(k for k, v in z["eligible"].items() if v)
    r = z["R"][0]
    empty = State({i: 0. for i in z["I"]}, {})
    demand = {k: 0. for k in s.actual[1]}
    demand[i, r] = 1
    unmet = demand.copy()
    unmet[i, r] = 0
    with pytest.raises(ValueError, match="Picked beyond stock"):
        transition(z, empty, {i: 0.
                              for i in z["I"]}, demand,
                   Plan({}, {(i, j, a, r): 1}, unmet))


def test_pre_pick_capacity_and_exclusivity():
    i, j, r = "A", "DC", "R"
    auto = (i, j, "auto")
    manual = (i, j, "manual")
    z = dict(I=[i],
             J=[j],
             R=[r],
             eligible={
                 auto: True,
                 manual: True
             },
             space={
                 (j, "auto"): 10,
                 (j, "manual"): 10
             },
             minutes={
                 (j, "auto"): 100,
                 (j, "manual"): 100
             },
             vol={i: 1},
             carton={i: 5},
             time={
                 auto: 1,
                 manual: 1
             },
             pick={
                 auto: 1,
                 manual: 2
             },
             inbound={(i, j): 1},
             outbound={(j, r): 1},
             penalty={i: 20})
    s = State({i: 20}, {auto: 8})
    with pytest.raises(ValueError, match="Pre-pick"):
        transition(z, s, {i: 0}, {(i, r): 5},
                   Plan({auto: 5}, {(*auto, r): 5}, {(i, r): 0}))
    with pytest.raises(ValueError, match="exclusivity"):
        transition(z, s, {i: 0}, {(i, r): 8},
                   Plan({manual: 5}, {(*auto, r): 8}, {(i, r): 0}))
    nxt, *_ = transition(z, s, {i: 0}, {(i, r): 8},
                         Plan({}, {(*auto, r): 8}, {(i, r): 0}))
    transition(z, nxt, {i: 0}, {(i, r): 5},
               Plan({manual: 5}, {(*manual, r): 5}, {(i, r): 0}))


def test_dispatch_fixed_and_solver(scenario):
    s = scenario
    z = inputs(s.network)
    plans, diag = solve_window(z,
                               s.initial, [s.arrivals[1]], [s.forecasts[1, 1]],
                               time_limit=2)
    assert diag["source"] == "solver", diag
    p = plans[0]
    obs, rec = solve_window(z,
                            s.initial, [s.arrivals[1]], [s.actual[1]],
                            fixed=p.placed,
                            time_limit=2)
    assert obs[0].placed == p.placed
    assert rec["source"] == "solver", rec


def test_policy_no_current_or_future_demand_leakage(scenario):
    from dataclasses import replace
    s = scenario
    modified = replace(s,
                       actual={
                           t: {
                               k: 0.
                               for k in d
                           }
                           for t, d in s.actual.items()
                       })
    a = simulate(s, 1, "greedy")
    b = simulate(modified, 1, "greedy")
    x = a["inventory"]
    y = b["inventory"]
    assert np.allclose(x[x.week == 1].placed, y[y.week == 1].placed)


def test_rolling_inventory_and_cost_accounting(scenario):
    out = compare(scenario, horizons=(1, 2), time_limit=1)
    inv = out["inventory"]
    assert np.allclose(inv.opening + inv.arrivals + inv.placed - inv.picked,
                       inv.ending)
    for _, g in inv.groupby(["method", "sku", "dc", "area"]):
        g = g.sort_values("week")
        assert np.allclose(g.opening.iloc[1:], g.ending.iloc[:-1])
    c = out["comparison"]
    assert c.demand.nunique() == 1
    assert np.allclose(c.objective, c.direct_cost + c.shortage_cost)
    assert np.allclose(c.fill_rate, c.fulfilled / c.demand)
    assert set(c.method) == {"greedy", "myopic", "rolling_2"}
    assert (out["weekly"].groupby("method").size() == scenario.weeks).all()


def test_solver_failure_falls_back(scenario, monkeypatch):
    import warehouse_optimizer.dynamic_optimization as module
    s = scenario
    z = inputs(s.network)

    def fail(*args, **kwargs):
        raise RuntimeError("test solver failure")

    monkeypatch.setattr(module.pyo, "SolverFactory", fail)
    p, d = solve_window(z, s.initial, [s.arrivals[1]], [s.forecasts[1, 1]])
    assert d["source"] == "greedy" and "test solver failure" in d["termination"]
    transition(z, s.initial, s.arrivals[1], s.forecasts[1, 1], p[0])


def test_tightened_model_matches_unbounded_big_m_exact_optimum(scenario):
    import pyomo.environ as pyo
    s = scenario
    z = inputs(s.network)
    arr = [s.arrivals[w] for w in (1, 2, 3)]
    fcs = [s.forecasts[1, w] for w in (1, 2, 3)]

    # Reference naive formulation (original space/vol Big-M, two binaries per (t, i, j))
    H = len(fcs)
    A = [k for k, v in z["eligible"].items() if v]
    I, R = z["I"], z["R"]
    by_i = {i: [k for k in A if k[0] == i] for i in I}
    by_area = {k: [a for a in A if a[1:] == k] for k in z["space"]}
    by_dc = {(i, j): [k for k in by_i[i] if k[1] == j] for i in I for j in z["J"]}
    ref = pyo.ConcreteModel()
    ref.T = pyo.RangeSet(0, H - 1)
    ref.A = pyo.Set(dimen=3, initialize=A)
    ref.I = pyo.Set(initialize=I)
    ref.R = pyo.Set(initialize=R)
    ref.K = pyo.Var(ref.T, ref.A, domain=pyo.NonNegativeIntegers)
    ref.Q = pyo.Var(ref.T, ref.A, ref.R, domain=pyo.NonNegativeReals)
    ref.E = pyo.Var(ref.T, ref.A, domain=pyo.NonNegativeReals)
    ref.B = pyo.Var(ref.T, ref.I, domain=pyo.NonNegativeReals)
    ref.U = pyo.Var(ref.T, ref.I, ref.R, domain=pyo.NonNegativeReals)
    ref.Y = pyo.Var(ref.T, ref.A, domain=pyo.Binary)
    def pre(t, k):
        return (s.initial.zone.get(k, 0.) if t == 0 else ref.E[t - 1, k]) + z["carton"][k[0]] * ref.K[t, k]
    ref.balance = pyo.Constraint(ref.T, ref.A, rule=lambda m, t, i, j, a: m.E[t, i, j, a] == pre(t, (i, j, a)) - sum(m.Q[t, i, j, a, r] for r in R))
    ref.upstream = pyo.Constraint(ref.T, ref.I, rule=lambda m, t, i: m.B[t, i] == (s.initial.upstream[i] if t == 0 else m.B[t - 1, i]) + arr[t][i] - sum(z["carton"][i] * m.K[t, k] for k in by_i[i]))
    ref.demand = pyo.Constraint(ref.T, ref.I, ref.R, rule=lambda m, t, i, r: sum(m.Q[t, k, r] for k in by_i[i]) + m.U[t, i, r] == fcs[t][i, r])
    ref.storage = pyo.ConstraintList()
    ref.throughput = pyo.ConstraintList()
    ref.link = pyo.ConstraintList()
    ref.one = pyo.ConstraintList()
    for t in ref.T:
        for k, aa in by_area.items():
            if aa:
                ref.storage.add(sum(z["vol"][a[0]] * pre(t, a) for a in aa) <= z["space"][k])
                ref.throughput.add(sum(z["time"][a] * ref.Q[t, a, r] for a in aa for r in R) <= z["minutes"][k])
        for k in A:
            ref.link.add(pre(t, k) <= z["space"][k[1:]] / z["vol"][k[0]] * ref.Y[t, k])
        for aa in by_dc.values():
            if aa:
                ref.one.add(sum(ref.Y[t, k] for k in aa) <= 1)
    ref.obj = pyo.Objective(expr=sum(
        sum(z["inbound"][k[:2]] * z["carton"][k[0]] * ref.K[t, k] + .06 * ref.E[t, k]
            + sum((z["pick"][k] + z["outbound"][k[1], r]) * ref.Q[t, k, r] for r in R) for k in A)
        + sum(.02 * ref.B[t, i] + sum(z["penalty"][i] * ref.U[t, i, r] for r in R) for i in I)
        for t in ref.T))

    tight = build_model(z, s.initial, arr, fcs, exclusive=True)
    assert len(tight.Y_idx) < len(ref.T) * len(ref.A)
    opt = pyo.SolverFactory("appsi_highs")
    opt.options.update(time_limit=10., mip_rel_gap=0., threads=1)
    opt.solve(ref)
    opt.solve(tight)
    assert pyo.value(tight.obj) == pytest.approx(pyo.value(ref.obj), rel=1e-6, abs=1e-4)


def test_relax_future_commits_valid_week0_plan(scenario):
    s = scenario
    z = inputs(s.network)
    arr = [s.arrivals[w] for w in (1, 2, 3)]
    fcs = [s.forecasts[1, w] for w in (1, 2, 3)]
    plans, diag = solve_window(z, s.initial, arr, fcs, time_limit=5., mip_gap=0.01, relax_future=True)
    assert diag["source"] == "solver"
    assert diag["termination"] == "optimal"
    transition(z, s.initial, arr[0], fcs[0], plans[0])


def test_dynamic_pipeline_accepts_relax_future(tmp_path):
    import json
    from warehouse_optimizer.dynamic_pipeline import run_dynamic
    cfg = {
        "mode": "dynamic",
        "n_skus": 4,
        "n_dcs": 2,
        "n_regions": 2,
        "weeks": 3,
        "seed": 7,
        "horizons": [1, 3],
        "time_limit": 2.0,
        "mip_gap": 0.03,
        "exclusive": True,
        "relax_future": True,
        "zone_holding": 0.06,
        "upstream_holding": 0.02,
    }
    comp, diag = run_dynamic(cfg, tmp_path)
    assert set(comp.method) == {"greedy", "myopic", "rolling_3"}
    manifest = json.loads((tmp_path / "run_manifest.json").read_text())
    assert manifest["config"]["relax_future"] is True
