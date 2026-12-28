"""Independent checks. Do not rely on Pyomo constraint evaluation."""
import numpy as np
import pandas as pd
from .data import AREAS, KEY

NUMERIC = [
    "demand", "stock", "volume", "carton", "manual_cost", "auto_cost",
    "manual_minutes", "auto_minutes", "unmet_penalty"
]


def validate_inputs(skus, caps):
    required = set(KEY + NUMERIC + ["auto_eligible", "abc"])
    if not required.issubset(skus):
        raise ValueError(f"Missing SKU columns: {required-set(skus)}")
    if skus.empty or skus[KEY].isna().any().any() or skus.duplicated(
            KEY).any():
        raise ValueError("SKU/DC keys must be unique and nonempty")
    nums = skus[NUMERIC].to_numpy(dtype=float)
    if not np.isfinite(nums).all() or (nums < 0).any():
        raise ValueError("SKU coefficients must be finite and nonnegative")
    if (skus[["volume", "carton", "manual_minutes", "auto_minutes"]]
            <= 0).any().any():
        raise ValueError("Volume/carton/minutes must be positive")
    if not np.allclose(skus[["carton", "stock"]],
                       np.rint(skus[["carton", "stock"]])):
        raise ValueError("Stock/carton must be integral")
    if not skus.auto_eligible.isin(
        [True, False]).all() or skus.auto_eligible.isna().any():
        raise ValueError("Eligibility must be Boolean")
    if not skus.abc.isin(["A", "B", "C"]).all():
        raise ValueError("ABC must be A/B/C")
    if (not {"dc", "area", "volume_capacity", "minute_capacity"}.issubset(caps)
            or caps.duplicated(["dc", "area"]).any()):
        raise ValueError("Invalid capacity table")
    if set(map(tuple,
               caps[["dc", "area"]].to_numpy())) != {(d, a)
                                                     for d in skus.dc.unique()
                                                     for a in AREAS}:
        raise ValueError("Exactly two capacity rows per DC required")
    v = caps[["volume_capacity", "minute_capacity"]].to_numpy(float)
    if not np.isfinite(v).all() or (v < 0).any():
        raise ValueError("Invalid capacity")
    return True


def validate_solution(skus, caps, plan, tol=1e-5):
    """Exactly one plan row per SKU/DC; area 'none' means zero placement."""
    validate_inputs(skus, caps)
    cols = KEY + ["area", "cartons", "placed", "picked", "unmet"]
    if not set(cols).issubset(plan) or plan.duplicated(KEY).any():
        raise ValueError("Invalid output keys or columns")
    x = skus.merge(plan[cols],
                   on=KEY,
                   how="outer",
                   validate="one_to_one",
                   indicator=True)
    if not (x["_merge"] == "both").all():
        raise ValueError("Plan and input keys differ")
    q = x[["cartons", "placed", "picked", "unmet"]].to_numpy(float)
    if not np.isfinite(q).all() or (q < -tol).any():
        raise ValueError("Nonfinite or negative quantities")

    def require(condition, msg):
        if not bool(np.all(condition)): raise ValueError(msg)

    require(x.area.isin([*AREAS, "none"]), "Invalid area")
    require(
        np.abs(x.cartons - np.rint(x.cartons)) <= tol, "Fractional cartons")
    require(np.abs(x.placed - x.cartons * x.carton) <= tol, "Carton balance")
    require(x.picked <= x.placed + tol, "Picked exceeds placed")
    require(x.placed <= x.stock + tol, "Stock exceeded")
    require(np.abs(x.picked + x.unmet - x.demand) <= tol, "Demand balance")
    require((x.area != "auto") | x.auto_eligible, "Ineligible auto assignment")
    require((x.area != "none") | (x.placed <= tol), "Unassigned placement")
    for r in caps.itertuples():
        t = x[(x.dc == r.dc) & (x.area == r.area)]
        require((t.placed * t.volume).sum() <= r.volume_capacity + tol,
                "Space exceeded")
        require((t.picked * t[r.area + "_minutes"]).sum()
                <= r.minute_capacity + tol, "Time exceeded")
    return True
