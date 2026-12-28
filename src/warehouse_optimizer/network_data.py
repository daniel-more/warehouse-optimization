"""Normalized synthetic network inputs. No preallocated DC demand or inventory."""
from dataclasses import dataclass, fields

import numpy as np
import pandas as pd

from .data import AREAS


@dataclass(frozen=True)
class NetworkScenario:
    sku_master: pd.DataFrame
    dc_master: pd.DataFrame
    regions: pd.DataFrame
    historical_demand: pd.DataFrame
    demand_forecast: pd.DataFrame
    available_inventory: pd.DataFrame
    dc_area_capacity: pd.DataFrame
    sku_dc_area_parameters: pd.DataFrame
    inbound_cost: pd.DataFrame
    outbound_cost: pd.DataFrame

    def tables(self):
        return {f.name: getattr(self, f.name) for f in fields(self)}


def generate_network(n_skus=60, n_dcs=3, n_regions=5, seed=42, weeks=12):
    if not all(
            isinstance(x, int) and x > 0
            for x in (n_skus, n_dcs, n_regions, weeks)) or weeks < 4:
        raise ValueError(
            "Positive integer dimensions, with at least four weeks")
    rng = np.random.default_rng(seed)
    master = pd.DataFrame({
        "sku": [f"SKU{i:05d}" for i in range(n_skus)],
        "category":
        rng.choice(["tops", "denim", "outerwear", "accessories"], n_skus),
        "volume":
        rng.uniform(.3, 3., n_skus).round(3),
        "carton":
        rng.choice([4, 6, 8, 12], n_skus),
        "unmet_penalty":
        rng.uniform(10, 18, n_skus).round(2)
    })
    dc = pd.DataFrame({
        "dc": [f"DC{i+1:02d}" for i in range(n_dcs)],
        "position":
        np.linspace(0, 1, n_dcs) if n_dcs > 1 else [.5]
    })
    regions = pd.DataFrame({
        "region": [f"R{i+1:02d}" for i in range(n_regions)],
        "position":
        np.linspace(0, 1, n_regions) if n_regions > 1 else [.5]
    })
    rate = np.clip(rng.lognormal(4.35, .85, n_skus), 8, 650)
    weights = rng.dirichlet(np.ones(n_regions) * 2, size=n_skus)
    records = []
    for w in range(weeks):
        actual = rng.poisson(rate[:, None] * weights *
                             (1 + .14 * np.sin(2 * np.pi * w / 12)) *
                             rng.uniform(.85, 1.15, (n_skus, n_regions)))
        records.extend((i, r, w + 1, int(actual[ii, rr]))
                       for ii, i in enumerate(master.sku)
                       for rr, r in enumerate(regions.region))
    history = pd.DataFrame(records,
                           columns=["sku", "region", "week", "actual_units"])
    forecast = history[history.week > weeks - 4].groupby(
        ["sku", "region"], as_index=False).actual_units.mean().rename(
            columns={"actual_units": "demand"})
    forecast["demand"] = forecast.demand.round().astype(int)
    total = forecast.groupby("sku").demand.sum().reindex(master.sku).to_numpy()
    stock = (master.carton * np.maximum(
        0, np.rint(total * rng.uniform(.83, 1.25, n_skus) / master.carton))
             ).astype(int)
    inv = pd.DataFrame({"sku": master.sku, "stock": stock})
    params = []
    for sku in master.itertuples():
        manual_cost = rng.uniform(.9, 1.6)
        manual_time = rng.uniform(.4, .9)
        for d in dc.itertuples():
            mc = manual_cost * rng.uniform(.85, 1.15)
            mt = manual_time * rng.uniform(.85, 1.15)
            params.extend([(sku.sku, d.dc, "manual", True, round(mc, 3),
                            round(mt, 3)),
                           (sku.sku, d.dc, "auto",
                            bool(sku.category != "outerwear"
                                 and sku.volume <= 2.6 and rng.random() > .09),
                            round(mc * rng.uniform(.35, .65),
                                  3), round(mt * rng.uniform(.25, .55), 3))])
    pa = pd.DataFrame(
        params,
        columns=["sku", "dc", "area", "eligible", "pick_cost", "pick_minutes"])
    inbound = pd.DataFrame(
        [(s.sku, d.dc,
          round(.12 + .25 * d.position + rng.uniform(.02, .12) * s.volume, 3))
         for s in master.itertuples() for d in dc.itertuples()],
        columns=["sku", "dc", "cost"])
    outbound = pd.DataFrame(
        [(d.dc, r.region, round(.2 + 1.8 * abs(d.position - r.position), 3))
         for d in dc.itertuples() for r in regions.itertuples()],
        columns=["dc", "region", "cost"])
    # Synthetic design capacities: global demand times DC share; fixed for both methods.
    # No per-DC forecast or stock target is generated.
    global_vol = float(np.dot(total, master.volume))
    dc_weights = rng.uniform(.8, 1.2, n_dcs)
    dc_weights /= dc_weights.sum()
    cap = []
    for j, d in enumerate(dc.dc):
        for a, share, tshare in [("manual", .67, .70), ("auto", .45, .50)]:
            mean_time = pa[(pa.dc == d) & (pa.area == a)].pick_minutes.mean()
            cap.append((d, a, round(global_vol * dc_weights[j] * share, 3),
                        round(total.sum() * dc_weights[j] * mean_time * tshare,
                              3)))
    capacities = pd.DataFrame(
        cap, columns=["dc", "area", "volume_capacity", "minute_capacity"])
    return NetworkScenario(master, dc, regions, history, forecast, inv,
                           capacities, pa, inbound, outbound)
