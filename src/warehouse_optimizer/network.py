"""Joint network placement and regional fulfillment. Shared stock, no predetermined DC inventory."""
import itertools
import math
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd
import pyomo.environ as pyo

from .data import AREAS
from .network_data import NetworkScenario
from .optimization import _finite

PLACEMENT = ["sku", "dc", "area", "cartons", "placed"]
FLOW = ["sku", "dc", "area", "region", "picked"]
SHORT = ["sku", "region", "unmet"]
TOL = 1e-5


@dataclass(frozen=True)
class NetworkPlan:
    placement: pd.DataFrame
    flows: pd.DataFrame
    unmet: pd.DataFrame


@dataclass(frozen=True)
class SequentialRestrictions:
    dc_for_region: dict
    stock_quota: dict


def validate_network(s):
    """Strict dense source-table contract; solver removes ineligible arcs."""

    def check(t, keys, cols, expected=None):
        if not set(keys + cols).issubset(t):
            raise ValueError(f"Missing fields: {set(keys+cols)-set(t)}")
        if t[keys].isna().any().any() or t.duplicated(keys).any():
            raise ValueError(f"Missing/duplicate keys: {keys}")
        if expected is not None and set(map(tuple,
                                            t[keys].to_numpy())) != expected:
            raise ValueError(f"Incomplete keys: {keys}")
        arr = t[cols].to_numpy(float)
        if not np.isfinite(arr).all() or (arr < 0).any():
            raise ValueError(f"Invalid coefficients: {cols}")

    check(s.sku_master, ["sku"], ["volume", "carton", "unmet_penalty"])
    check(s.dc_master, ["dc"], [])
    check(s.regions, ["region"], [])
    I = list(s.sku_master.sku)
    J = list(s.dc_master.dc)
    R = list(s.regions.region)
    if not I or not J or not R: raise ValueError("Empty network")
    if (s.sku_master[["volume", "carton"]]
            <= 0).any().any() or not np.allclose(s.sku_master.carton,
                                                 np.rint(s.sku_master.carton)):
        raise ValueError("Invalid volume or carton")
    check(s.available_inventory, ["sku"], ["stock"], {(i, ) for i in I})
    check(s.demand_forecast, ["sku", "region"], ["demand"],
          set(itertools.product(I, R)))
    check(s.dc_area_capacity, ["dc", "area"],
          ["volume_capacity", "minute_capacity"],
          set(itertools.product(J, AREAS)))
    check(s.sku_dc_area_parameters, ["sku", "dc", "area"],
          ["pick_cost", "pick_minutes"], set(itertools.product(I, J, AREAS)))
    check(s.inbound_cost, ["sku", "dc"], ["cost"], set(itertools.product(I,
                                                                         J)))
    check(s.outbound_cost, ["dc", "region"], ["cost"],
          set(itertools.product(J, R)))
    if not np.allclose(s.available_inventory.stock,
                       np.rint(s.available_inventory.stock)):
        raise ValueError("Stock must be integral")
    if (s.sku_dc_area_parameters.pick_minutes
            <= 0).any() or not s.sku_dc_area_parameters.eligible.isin(
                [True, False]).all():
        raise ValueError("Invalid picking parameters")
    return True


def inputs(s):

    def d(t, k, v):
        return t.set_index(k)[v].to_dict()

    return dict(I=list(s.sku_master.sku),
                J=list(s.dc_master.dc),
                R=list(s.regions.region),
                vol=d(s.sku_master, "sku", "volume"),
                carton=d(s.sku_master, "sku", "carton"),
                penalty=d(s.sku_master, "sku", "unmet_penalty"),
                stock=d(s.available_inventory, "sku", "stock"),
                demand=d(s.demand_forecast, ["sku", "region"], "demand"),
                space=d(s.dc_area_capacity, ["dc", "area"], "volume_capacity"),
                minutes=d(s.dc_area_capacity, ["dc", "area"],
                          "minute_capacity"),
                eligible=d(s.sku_dc_area_parameters, ["sku", "dc", "area"],
                           "eligible"),
                pick=d(s.sku_dc_area_parameters, ["sku", "dc", "area"],
                       "pick_cost"),
                time=d(s.sku_dc_area_parameters, ["sku", "dc", "area"],
                       "pick_minutes"),
                inbound=d(s.inbound_cost, ["sku", "dc"], "cost"),
                outbound=d(s.outbound_cost, ["dc", "region"], "cost"))


def sequential_restrictions(s):
    """Stage 1 fixes regional flows to cheapest transport DC, then apportions whole cartons.
    Ignores zone constraints intentionally. Quotas are ceilings (not forced placements).
    """
    validate_network(s)
    z = inputs(s)
    route = {}
    quota = {}
    for i in z["I"]:
        by_dc = {j: 0. for j in z["J"]}
        for r in z["R"]:
            j = min(z["J"],
                    key=lambda j:
                    (z["inbound"][i, j] + z["outbound"][j, r], j))
            route[i, r] = j
            by_dc[j] += z["demand"][i, r]
        b = z["carton"][i]
        available = int(z["stock"][i] // b)
        caps = {j: math.ceil(by_dc[j] / b) for j in z["J"]}
        target = min(available, sum(caps.values()))
        total = sum(by_dc.values())
        ideal = {
            j: (target * by_dc[j] / total if total else 0.)
            for j in z["J"]
        }
        n = {j: min(caps[j], math.floor(ideal[j])) for j in z["J"]}
        # Largest-remainder allocation, respecting each DC's rounded demand ceiling.
        while sum(n.values()) < target:
            valid = [j for j in z["J"] if n[j] < caps[j]]
            if not valid: break
            j = max(valid, key=lambda j: (ideal[j] - n[j], by_dc[j], j))
            n[j] += 1
        for j in z["J"]:
            quota[i, j] = n[j] * b
    return SequentialRestrictions(route, quota)


def validate_plan(s, p, exclusive=True, restrictions=None, tol=TOL):
    validate_network(s)
    z = inputs(s)

    def records(t, cols, keys, valid_keys):
        if not set(cols).issubset(t) or t.duplicated(keys).any():
            raise ValueError("Invalid output columns/duplicate keys")
        if not set(map(tuple, t[keys].to_numpy())).issubset(valid_keys):
            raise ValueError("Unknown output keys")
        q = t[[c for c in cols if c not in keys]].to_numpy(float)
        if not np.isfinite(q).all() or (q < -tol).any():
            raise ValueError("Invalid quantity")

    arcs = set(z["eligible"])
    demands = set(z["demand"])
    records(p.placement, PLACEMENT, ["sku", "dc", "area"], arcs)
    records(p.flows, FLOW, ["sku", "dc", "area", "region"], {(*a, r)
                                                             for a in arcs
                                                             for r in z["R"]})
    records(p.unmet, SHORT, ["sku", "region"], demands)
    if set(map(tuple, p.unmet[["sku", "region"]].to_numpy())) != demands:
        raise ValueError("Incomplete unmet table")
    stock = {i: 0. for i in z["I"]}
    dc_stock = {}
    space = {k: 0. for k in z["space"]}
    used_area = {}
    placed = {}
    for row in p.placement.itertuples():
        i, j, a = row.sku, row.dc, row.area
        key = (i, j, a)
        if abs(row.cartons - round(row.cartons)) > tol or abs(
                row.placed - row.cartons * z["carton"][i]) > tol:
            raise ValueError("Carton balance")
        if row.placed > tol and not z["eligible"][key]:
            raise ValueError("Ineligible placement")
        placed[key] = row.placed
        stock[i] += row.placed
        dc_stock[i, j] = dc_stock.get((i, j), 0) + row.placed
        space[j, a] += row.placed * z["vol"][i]
        used_area[i, j] = used_area.get((i, j), 0) + int(row.placed > tol)
    if any(stock[i] > z["stock"][i] + tol for i in stock):
        raise ValueError("Shared stock exceeded")
    if any(space[k] > z["space"][k] + tol for k in space):
        raise ValueError("Storage exceeded")
    if exclusive and any(v > 1 for v in used_area.values()):
        raise ValueError("Area exclusivity")
    if restrictions and any(v > restrictions.stock_quota[k] + tol
                            for k, v in dc_stock.items()):
        raise ValueError("Sequential stock quota")
    pickby = {}
    serve = {k: 0. for k in demands}
    minutes = {k: 0. for k in z["minutes"]}
    for row in p.flows.itertuples():
        i, j, a, r = row.sku, row.dc, row.area, row.region
        key = (i, j, a)
        if row.picked > tol and not z["eligible"][key]:
            raise ValueError("Ineligible picking")
        if restrictions and row.picked > tol and restrictions.dc_for_region[
                i, r] != j:
            raise ValueError("Sequential route violated")
        pickby[key] = pickby.get(key, 0) + row.picked
        serve[i, r] += row.picked
        minutes[j, a] += row.picked * z["time"][key]
    if any(v > placed.get(k, 0) + tol for k, v in pickby.items()):
        raise ValueError("Picked exceeds placement")
    if any(minutes[k] > z["minutes"][k] + tol for k in minutes):
        raise ValueError("Throughput exceeded")
    for row in p.unmet.itertuples():
        if abs(serve[row.sku, row.region] + row.unmet -
               z["demand"][row.sku, row.region]) > tol:
            raise ValueError("Demand balance")
    return True


def metrics(s, p):
    z = inputs(s)
    inbound = sum(r.placed * z["inbound"][r.sku, r.dc]
                  for r in p.placement.itertuples())
    pick = sum(r.picked * z["pick"][r.sku, r.dc, r.area]
               for r in p.flows.itertuples())
    outbound = sum(r.picked * z["outbound"][r.dc, r.region]
                   for r in p.flows.itertuples())
    penalty = sum(r.unmet * z["penalty"][r.sku] for r in p.unmet.itertuples())
    demand = float(s.demand_forecast.demand.sum())
    picked = float(p.flows.picked.sum())
    placed = float(p.placement.placed.sum())
    return dict(demand=demand,
                picked=picked,
                unmet=float(p.unmet.unmet.sum()),
                fill_rate=picked / demand if demand else 1.,
                inbound_cost=float(inbound),
                picking_cost=float(pick),
                outbound_cost=float(outbound),
                direct_cost=float(inbound + pick + outbound),
                shortage_cost=float(penalty),
                objective=float(inbound + pick + outbound + penalty),
                placed=placed,
                leftover=placed - picked)


def utilization(s, p):
    z = inputs(s)
    rows = []
    for j in z["J"]:
        for a in AREAS:
            pl = p.placement[(p.placement.dc == j) & (p.placement.area == a)]
            fl = p.flows[(p.flows.dc == j) & (p.flows.area == a)]
            v = sum(r.placed * z["vol"][r.sku] for r in pl.itertuples())
            h = sum(r.picked * z["time"][r.sku, j, a] for r in fl.itertuples())
            rows.append(
                dict(dc=j,
                     area=a,
                     volume_used=v,
                     volume_capacity=z["space"][j, a],
                     minutes_used=h,
                     minute_capacity=z["minutes"][j, a]))
    return pd.DataFrame(rows)


def greedy(s, exclusive=True, restrictions=None):
    """Feasible deterministic fallback; choose marginal cost-saving carton batches.
    For sequential mode, enforce the fixed routes and per-DC carton quotas.
    """
    z = inputs(s)
    space = z["space"].copy()
    mins = z["minutes"].copy()
    stock = z["stock"].copy()
    quotas = restrictions.stock_quota.copy() if restrictions else None
    units = {}
    pick = {}
    assigned = {}
    unmet = z["demand"].copy()
    fl = {}
    for i, r in sorted(z["demand"],
                       key=lambda k:
                       (-z["demand"][k] * z["penalty"][k[0]], k)):
        b = z["carton"][i]
        v = z["vol"][i]
        need = unmet[i, r]
        while need > 1e-8:
            candidates = []
            for j in z["J"]:
                if restrictions and j != restrictions.dc_for_region[i, r]:
                    continue
                for a in AREAS:
                    key = (i, j, a)
                    if not z["eligible"][key] or (exclusive and
                                                  (i, j) in assigned
                                                  and assigned[i, j] != a):
                        continue
                    old = units.get(key, 0) - pick.get(key, 0)
                    available = min(
                        stock[i],
                        quotas[i, j] if quotas is not None else stock[i],
                        max(0, space[j, a]) / v)
                    n = max(0, math.floor(available / b + 1e-10))
                    q = max(
                        0,
                        min(need, old + n * b,
                            max(0, mins[j, a]) / z["time"][key]))
                    if q <= 1e-8: continue
                    k = max(0, math.ceil((q - old) / b - 1e-10))
                    benefit = (z["penalty"][i] - z["pick"][key] - z["outbound"]
                               [j, r]) * q - z["inbound"][i, j] * b * k
                    if benefit > 1e-8: candidates.append((benefit, j, a, k, q))
            if not candidates: break
            _, j, a, k, q = max(candidates)
            key = (i, j, a)
            p = k * b
            units[key] = units.get(key, 0) + p
            pick[key] = pick.get(key, 0) + q
            stock[i] -= p
            space[j, a] -= p * v
            mins[j, a] -= q * z["time"][key]
            if quotas is not None: quotas[i, j] -= p
            assigned[i, j] = a
            need -= q
            unmet[i, r] = need
            # At most one selection per arc in this loop; append actual regional flow.
            flows_key = (*key, r)
            fl[flows_key] = fl.get(flows_key, 0) + q
    plan = NetworkPlan(
        pd.DataFrame([(i, j, a, round(v / z["carton"][i]), v)
                      for (i, j, a), v in units.items() if v > 1e-8],
                     columns=PLACEMENT),
        pd.DataFrame([(*k, q) for k, q in fl.items() if q > 1e-8],
                     columns=FLOW),
        pd.DataFrame([(*k, max(0, q)) for k, q in unmet.items()],
                     columns=SHORT))
    validate_plan(s, plan, exclusive, restrictions)
    return plan


def build_network_model(s, exclusive=True, restrictions=None, relax=False):
    z = inputs(s)
    I, J, R = z["I"], z["J"], z["R"]
    # Sparse eligibility and physically feasible carton bounds.
    K = {}
    flow_arcs = []
    by_i = {i: [] for i in I}
    by_ja = {(j, a): [] for j in J for a in AREAS}
    by_ij = {(i, j): [] for i in I for j in J}
    by_ir = {(i, r): [] for i in I for r in R}
    by_arc = {}
    for (i, j, a), eligible in z["eligible"].items():
        if not eligible: continue
        upper = min(
            z["stock"][i], z["space"][j, a] / z["vol"][i],
            restrictions.stock_quota[i, j] if restrictions else z["stock"][i])
        k = math.floor(upper / z["carton"][i] + 1e-10)
        rs = [
            r for r in R if z["demand"][i, r] > 0 and (
                not restrictions or restrictions.dc_for_region[i, r] == j)
        ]
        if k <= 0 or not rs or z["minutes"][j, a] <= 0: continue
        arc = (i, j, a)
        K[arc] = k
        by_i[i].append(arc)
        by_ja[j, a].append(arc)
        by_ij[i, j].append(arc)
        by_arc[arc] = []
        for r in rs:
            f = (*arc, r)
            flow_arcs.append(f)
            by_ir[i, r].append(f)
            by_arc[arc].append(f)
    m = pyo.ConcreteModel()
    m.I = pyo.Set(initialize=I)
    m.J = pyo.Set(initialize=J)
    m.R = pyo.Set(initialize=R)
    m.A = pyo.Set(initialize=list(AREAS))
    m.IA = pyo.Set(dimen=3, initialize=list(K))
    m.F = pyo.Set(dimen=4, initialize=flow_arcs)
    m.k = pyo.Var(
        m.IA,
        domain=pyo.NonNegativeReals if relax else pyo.NonNegativeIntegers,
        bounds=lambda m, i, j, a: (0, K[i, j, a]))
    m.q = pyo.Var(m.F,
                  domain=pyo.NonNegativeReals,
                  bounds=lambda m, i, j, a, r: (0, z["demand"][i, r]))
    m.u = pyo.Var(m.I,
                  m.R,
                  domain=pyo.NonNegativeReals,
                  bounds=lambda m, i, r: (0, z["demand"][i, r]))
    if exclusive:
        m.y = pyo.Var(m.IA, domain=pyo.UnitInterval if relax else pyo.Binary)
        m.link = pyo.Constraint(
            m.IA,
            rule=lambda m, i, j, a: m.k[i, j, a] <= K[i, j, a] * m.y[i, j, a])
        m.nonempty = pyo.Constraint(
            m.IA, rule=lambda m, i, j, a: m.k[i, j, a] >= m.y[i, j, a])
        m.exclusive = pyo.Constraint(
            m.I,
            m.J,
            rule=lambda m, i, j: sum(m.y[k] for k in by_ij[i, j]) <= 1
            if by_ij[i, j] else pyo.Constraint.Skip)
    m.stock = pyo.Constraint(
        m.I,
        rule=lambda m, i: sum(z["carton"][i] * m.k[k]
                              for k in by_i[i]) <= z["stock"][i]
        if by_i[i] else pyo.Constraint.Skip)
    if restrictions:
        m.quota = pyo.Constraint(
            m.I,
            m.J,
            rule=lambda m, i, j: sum(z["carton"][i] * m.k[k] for k in by_ij[
                i, j]) <= restrictions.stock_quota[i, j]
            if by_ij[i, j] else pyo.Constraint.Skip)
    m.picked_stock = pyo.Constraint(
        m.IA,
        rule=lambda m, i, j, a: sum(m.q[f] for f in by_arc[i, j, a]) <= z[
            "carton"][i] * m.k[i, j, a])
    m.demand = pyo.Constraint(m.I,
                              m.R,
                              rule=lambda m, i, r: sum(m.q[f] for f in by_ir[
                                  i, r]) + m.u[i, r] == z["demand"][i, r])
    m.space = pyo.Constraint(
        m.J,
        m.A,
        rule=lambda m, j, a: sum(z["vol"][k[0]] * z["carton"][k[0]] * m.k[k]
                                 for k in by_ja[j, a]) <= z["space"][j, a]
        if by_ja[j, a] else pyo.Constraint.Skip)
    m.throughput = pyo.Constraint(
        m.J,
        m.A,
        rule=lambda m, j, a: sum(z["time"][k] * m.q[f] for k in by_ja[j, a]
                                 for f in by_arc[k]) <= z["minutes"][j, a]
        if by_ja[j, a] else pyo.Constraint.Skip)
    m.objective = pyo.Objective(
        expr=sum(z["inbound"][i, j] * z["carton"][i] * m.k[i, j, a]
                 for i, j, a in K) +
        sum((z["pick"][i, j, a] + z["outbound"][j, r]) * m.q[i, j, a, r]
            for i, j, a, r in flow_arcs) + sum(z["penalty"][i] * m.u[i, r]
                                               for i in I for r in R))
    return m


def extract(s, m):
    z = inputs(s)
    placement = []
    flows = []
    for i, j, a in m.IA:
        raw = float(pyo.value(m.k[i, j, a]))
        k = round(raw)
        if abs(raw - k) > TOL: raise ValueError("Fractional incumbent carton")
        if k > 0: placement.append((i, j, a, k, k * z["carton"][i]))
    for i, j, a, r in m.F:
        q = float(pyo.value(m.q[i, j, a, r]))
        if q > 1e-8: flows.append((i, j, a, r, q))
    return NetworkPlan(
        pd.DataFrame(placement, columns=PLACEMENT),
        pd.DataFrame(flows, columns=FLOW),
        pd.DataFrame([(i, r, max(0., float(pyo.value(m.u[i, r])))) for i in m.I
                      for r in m.R],
                     columns=SHORT))


def solve_network(s,
                  exclusive=True,
                  restrictions=None,
                  time_limit=10.,
                  mip_gap=.01,
                  fallback=None):
    validate_network(s)
    if not math.isfinite(
            time_limit) or time_limit <= 0 or not 0 <= mip_gap < 1:
        raise ValueError("Invalid solver settings")
    start = time.perf_counter()
    fb = greedy(s, exclusive, restrictions) if fallback is None else fallback
    validate_plan(s, fb, exclusive, restrictions)
    fb_cost = metrics(s, fb)["objective"]
    m = build_network_model(s, exclusive, restrictions)
    build = time.perf_counter() - start
    solver = pyo.SolverFactory("appsi_highs")
    if not solver.available(exception_flag=False):
        raise RuntimeError("Install Pyomo and HiGHS")
    solver.options.update({
        "time_limit": time_limit,
        "mip_rel_gap": mip_gap,
        "threads": 1
    })
    start = time.perf_counter()
    bound = None
    trial = None
    trial_cost = None
    error = None
    term = "solver_error"
    try:
        result = solver.solve(m, load_solutions=False)
        term = str(result.solver.termination_condition)
        bound = _finite(result.problem.lower_bound)
        if len(result.solution):
            m.solutions.load_from(result)
            p = extract(s, m)
            validate_plan(s, p, exclusive, restrictions)
            trial_cost = metrics(s, p)["objective"]
            if not math.isclose(
                    trial_cost, pyo.value(
                        m.objective), rel_tol=1e-7, abs_tol=TOL):
                raise ValueError("Objective mismatch")
            trial = p
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        trial = None
        bound = None
    elapsed = time.perf_counter() - start
    accepted = trial is not None and trial_cost <= fb_cost + 1e-6
    chosen = trial if accepted else fb
    objective = metrics(s, chosen)["objective"]
    if bound is not None and bound > objective + TOL: bound = None
    gap = max(0., objective -
              bound) / max(abs(objective), 1e-9) if bound is not None else None
    diag = dict(termination=term,
                source="milp" if accepted else "validated_fallback",
                objective=objective,
                incumbent_objective=trial_cost,
                best_bound=bound,
                relative_gap=gap,
                build_and_fallback_seconds=build,
                solve_seconds=elapsed,
                variables=m.nvariables(),
                constraints=m.nconstraints(),
                placement_arcs=len(m.IA),
                fulfillment_arcs=len(m.F),
                error=error)
    return chosen, diag


def compare_network(s, exclusive=True, time_limit=10., mip_gap=.01):
    """Both methods use identical objective and physical constraints; sequential adds route/quota locks."""
    restrictions = sequential_restrictions(s)
    sequential, d1 = solve_network(s, exclusive, restrictions, time_limit,
                                   mip_gap)
    # Sequential feasible plan is feasible for the full model. Use better of it and joint greedy.
    g = greedy(s, exclusive)
    fallback = min([g, sequential], key=lambda p: metrics(s, p)["objective"])
    joint, d2 = solve_network(s, exclusive, None, time_limit, mip_gap,
                              fallback)
    d1["fallback_policy"] = "sequential_greedy"
    d2["fallback_policy"] = "joint_greedy" if fallback is g else "sequential_plan"
    return {
        "sequential": sequential,
        "joint": joint
    }, pd.DataFrame([{
        "method": "sequential",
        **d1
    }, {
        "method": "joint",
        **d2
    }]), restrictions
