"""Rolling-origin evaluation: decide with forecasts, execute with observed demand."""
import pandas as pd
from .network import inputs, validate_network
from .inventory_state import transition
from .dynamic_optimization import solve_window


def simulate(s,
             horizon=4,
             method=None,
             exclusive=True,
             zone_holding=.06,
             upstream_holding=.02,
             time_limit=2.,
             mip_gap=.03,
             planner=None,
             progress=None,
             relax_future=False):
    if not isinstance(horizon, int) or horizon < 1:
        raise ValueError("horizon must be positive")
    validate_network(s.network)
    z = inputs(s.network)
    state = s.initial
    method = method or f"rolling_{horizon}"
    opts = dict(exclusive=exclusive,
                zone_holding=zone_holding,
                upstream_holding=upstream_holding,
                time_limit=time_limit,
                mip_gap=mip_gap,
                relax_future=relax_future)
    dispatch_opts = {**opts, "relax_future": False}
    accounting = {
        k: opts[k]
        for k in ("exclusive", "zone_holding", "upstream_holding")
    }
    metrics = []
    diagnostics = []
    inventory = []
    flows = []
    shortages = []
    utilization = []
    for t in range(1, s.weeks + 1):
        # The planning call has no access to actual demand or future forecast vintages.
        targets = list(range(t, min(s.weeks + 1, t + horizon)))
        arrival = [s.arrivals[w] for w in targets]
        forecast = [s.forecasts[t, w] for w in targets]
        plans, diag = (planner(z, state, arrival, forecast, **opts) if planner
                       else solve_window(z,
                                         state,
                                         arrival,
                                         forecast,
                                         **opts,
                                         heuristic_only=method == "greedy"))
        # Commit placement before observing actual, then solve the dispatch LP.
        execution, rec = solve_window(z,
                                      state, [arrival[0]], [s.actual[t]],
                                      **dispatch_opts,
                                      fixed=plans[0].placed)
        p = execution[0]
        end, met, vol, mins = transition(z, state, arrival[0], s.actual[t], p,
                                         **accounting)
        row = dict(method=method,
                   week=t,
                   horizon=len(targets),
                   forecast_demand=sum(forecast[0].values()),
                   **met)
        row["fill_rate"] = met["fulfilled"] / met["demand"] if met[
            "demand"] else 1.
        metrics.append(row)
        for stage, d in [("planning", diag), ("dispatch", rec)]:
            diagnostics.append(dict(method=method, week=t, stage=stage, **d))
        placed_by_i = {}
        for k, v in p.placed.items():
            placed_by_i[k[0]] = placed_by_i.get(k[0], 0.) + v
        picked_by_arc = {}
        for a, v in p.picked.items():
            arc = a[:3]
            picked_by_arc[arc] = picked_by_arc.get(arc, 0.) + v
        for i in z["I"]:
            inventory.append(
                dict(method=method,
                     week=t,
                     sku=i,
                     dc="UPSTREAM",
                     area="upstream",
                     opening=state.upstream[i],
                     arrivals=arrival[0][i],
                     placed=-placed_by_i.get(i, 0.),
                     picked=0.,
                     ending=end.upstream[i]))
        for k in z["eligible"]:
            if not z["eligible"][k]: continue
            inventory.append(
                dict(method=method,
                     week=t,
                     sku=k[0],
                     dc=k[1],
                     area=k[2],
                     opening=state.zone.get(k, 0.),
                     arrivals=0.,
                     placed=p.placed.get(k, 0.),
                     picked=picked_by_arc.get(k, 0.),
                     ending=end.zone.get(k, 0.)))
        for (i, j, a, r), v in p.picked.items():
            flows.append(
                dict(method=method,
                     week=t,
                     sku=i,
                     dc=j,
                     area=a,
                     region=r,
                     picked=v))
        for (i, r), v in p.unmet.items():
            shortages.append(
                dict(method=method,
                     week=t,
                     sku=i,
                     region=r,
                     forecast=forecast[0][i, r],
                     actual=s.actual[t][i, r],
                     unmet=v))
        for (j, a), v in vol.items():
            utilization.append(
                dict(method=method,
                     week=t,
                     dc=j,
                     area=a,
                     volume_used=v,
                     volume_capacity=z["space"][j, a],
                     minutes_used=mins[j, a],
                     minute_capacity=z["minutes"][j, a]))
        state = end
        if progress is not None:
            progress(method, t, s.weeks)
    return {
        k: pd.DataFrame(v)
        for k, v in dict(weekly=metrics,
                         solver_diagnostics=diagnostics,
                         inventory=inventory,
                         flows=flows,
                         shortages=shortages,
                         utilization=utilization).items()
    }


def compare(s, horizons=(1, 4), **opts):
    names = [("greedy", 1)] + [("myopic" if h == 1 else f"rolling_{h}", h)
                               for h in dict.fromkeys(horizons)]
    runs = [simulate(s, h, name, **opts) for name, h in names]
    return summarize(runs)


def summarize(runs):
    tables = {
        k: pd.concat([r[k] for r in runs], ignore_index=True)
        for k in runs[0]
    }
    w = tables["weekly"]
    cols = [
        "objective", "direct_cost", "inbound_cost", "picking_cost",
        "outbound_cost", "holding_cost", "shortage_cost", "demand",
        "fulfilled", "unmet", "placed"
    ]
    summary = w.groupby("method", sort=False)[cols].sum().reset_index()
    summary["fill_rate"] = summary.fulfilled.div(summary.demand).where(
        summary.demand > 0, 1.)
    summary = summary.merge(w.groupby("method",
                                      sort=False)[["upstream_end", "zone_end"
                                                   ]].last().reset_index(),
                            on="method")
    tables["comparison"] = summary
    return tables
