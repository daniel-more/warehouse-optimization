"""Deterministic synthetic input and explicit planning assumptions."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

AREAS = ("manual", "auto")
KEY = ["dc", "sku"]


@dataclass(frozen=True)
class Scenario:
    skus: pd.DataFrame
    history: pd.DataFrame
    capacities: pd.DataFrame


def generate(n_skus=100, n_dcs=3, seed=42, weeks=12):
    """n_skus is global SKU count, each DC stocks all SKUs. Weekly planning."""
    if min(n_skus, n_dcs) < 1 or weeks < 4:
        raise ValueError(
            "Positive SKU/DC counts and at least four weeks required")
    rng = np.random.default_rng(seed)
    master = pd.DataFrame({
        "sku": [f"SKU{i:05d}" for i in range(n_skus)],
        "category":
        rng.choice(["tops", "denim", "outerwear", "accessories"], n_skus),
        "volume":
        rng.uniform(.3, 3., n_skus).round(3),
        "carton":
        rng.choice([4, 6, 8, 12], n_skus),
        "manual_cost":
        rng.uniform(.75, 1.65, n_skus).round(3),
        "manual_minutes":
        rng.uniform(.35, .95, n_skus).round(3),
        "base_demand":
        np.clip(rng.lognormal(3.6, .95, n_skus), 4, 600),
    })
    master["auto_cost"] = (master.manual_cost *
                           rng.uniform(.32, .68, n_skus)).round(3)
    master["auto_minutes"] = (master.manual_minutes *
                              rng.uniform(.25, .55, n_skus)).round(3)
    master["auto_eligible"] = (master.category != "outerwear") & (master.volume
                                                                  <= 2.6)
    histories = []
    rows = []
    cap_rows = []
    for d in range(n_dcs):
        dc = f"DC{d+1:02d}"
        local = master.copy()
        local["dc"] = dc
        rate = local.base_demand.to_numpy() * rng.uniform(
            .7, 1.3, n_skus) * rng.uniform(.85, 1.15)
        weekly = []
        for w in range(weeks):
            counts = rng.poisson(rate *
                                 (1 + .16 * np.sin(w * 2 * np.pi / 12)) *
                                 rng.uniform(.8, 1.2, n_skus))
            weekly.append(counts)
            histories.append(
                pd.DataFrame({
                    "dc": dc,
                    "sku": local.sku,
                    "week": w + 1,
                    "actual_units": counts
                }))
        # Forecast uses only observed history; no future realization used.
        local["demand"] = np.maximum(
            0, np.rint(np.array(weekly[-4:]).mean(axis=0))).astype(int)
        local["stock"] = (local.carton * np.maximum(
            0,
            np.rint(local.demand * rng.uniform(.8, 1.35, n_skus) /
                    local.carton))).astype(int)
        local["unmet_penalty"] = rng.uniform(8, 16, n_skus).round(2)
        volume = float((local.demand * local.volume).sum())
        manual_minutes = float((local.demand * local.manual_minutes).sum())
        auto_minutes = float((local.demand * local.auto_minutes).sum())
        # Exogenous synthetic design capacities, held fixed across methods.
        for a, space_share, time_share, minute_base in [
            ("manual", .66, .68, manual_minutes),
            ("auto", .40, .46, auto_minutes)
        ]:
            cap_rows.append({
                "dc":
                dc,
                "area":
                a,
                "volume_capacity":
                round(max(1, volume * space_share), 3),
                "minute_capacity":
                round(max(1, minute_base * time_share), 3)
            })
        rows.append(local.drop(columns="base_demand"))
    skus = pd.concat(rows, ignore_index=True)
    hist = pd.concat(histories, ignore_index=True)
    # ABC contribution by forecast units in each DC (not revenue ABC).
    skus = skus.sort_values(["dc", "demand", "sku"],
                            ascending=[True, False,
                                       True]).reset_index(drop=True)
    before = skus.groupby("dc").demand.cumsum() - skus.demand
    total = skus.groupby("dc").demand.transform("sum").replace(0, 1)
    skus["abc"] = np.where(before / total < .8, "A",
                           np.where(before / total < .95, "B", "C"))
    return Scenario(skus, hist, pd.DataFrame(cap_rows))
