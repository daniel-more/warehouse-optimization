"""Measures reconstructed exclusively from validated output and inputs."""
import numpy as np
import pandas as pd

from .data import AREAS, KEY


def evaluate(skus, caps, plan):
    x = skus.merge(plan, on=KEY, validate="one_to_one")
    x["picking_cost"] = np.where(
        x.area == "auto", x.auto_cost,
        np.where(x.area == "manual", x.manual_cost, 0)) * x.picked
    x["shortage_cost"] = x.unmet * x.unmet_penalty
    x["leftover"] = x.placed - x.picked
    demand = float(x.demand.sum())
    picked = float(x.picked.sum())
    pick_cost = float(x.picking_cost.sum())
    shortage = float(x.shortage_cost.sum())
    result = {
        "demand": demand,
        "picked": picked,
        "unmet": float(x.unmet.sum()),
        "fill_rate": picked / demand if demand else 1.,
        "picking_cost": pick_cost,
        "shortage_cost": shortage,
        "objective": pick_cost + shortage,
        "placed": float(x.placed.sum()),
        "leftover": float(x.leftover.sum())
    }
    return result


def utilization(skus, caps, plan):
    x = skus.merge(plan, on=KEY, validate="one_to_one")
    records = []
    for r in caps.itertuples():
        t = x[(x.dc == r.dc) & (x.area == r.area)]
        v = float((t.placed * t.volume).sum())
        h = float((t.picked * t[r.area + "_minutes"]).sum())
        records.append({
            "dc":
            r.dc,
            "area":
            r.area,
            "volume_used":
            v,
            "volume_capacity":
            r.volume_capacity,
            "minutes_used":
            h,
            "minute_capacity":
            r.minute_capacity,
            "volume_utilization":
            v / r.volume_capacity if r.volume_capacity else 0.,
            "time_utilization":
            h / r.minute_capacity if r.minute_capacity else 0.
        })
    return pd.DataFrame(records)
