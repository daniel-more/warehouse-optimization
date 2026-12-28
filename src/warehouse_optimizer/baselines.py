"""Deterministic policies subject to the SAME constraints as MILP."""
import math

import pandas as pd

from .data import AREAS
from .validation import validate_solution


def allocate(skus, caps, method="greedy"):
    """Create a deterministic SKU-to-area allocation plan.

    The function processes each distribution center independently and fills
    auto or manual capacity using one of the supported baseline policies:
    ``greedy`` prioritizes the estimated benefit per unit of constrained
    space, ``abc`` applies velocity-based routing, and ``manual`` excludes
    the automated area entirely.

    Args:
        skus: SKU demand and cost data, including the DC, stock, volume,
            carton size, eligibility, processing times, and ABC class.
        caps: Available volume and minute capacity by DC and area.
        method: Baseline policy to use: ``"greedy"``, ``"abc"``, or
            ``"manual"``
        
        Greedy: Sorts SKUs by estimated priority (priority) and considers 
        both auto and manual. For each SKU, it chooses the area with the 
        highest unmet-demand benefit, then quantity.

        ABC: Sorts SKUs in ABC order: A, B, then C. 
        It routes A-class SKUs toward auto when possible and B/C-class SKUs 
        toward manual when possible.

        Manual: Sorts SKUs in ABC order like ABC, but excludes auto completely. 
        Every allocation goes to the manual area..

    Returns:
        A validated pandas DataFrame with one row per SKU containing its
        assigned area and carton, placed, picked, and unmet quantities.

    Raises:
        ValueError: If ``method`` is not one of the supported baseline names.
    """
    if method not in {"abc", "greedy", "manual"}:
        raise ValueError("Unknown baseline")
    from .validation import validate_inputs
    validate_inputs(skus, caps)
    results = []
    # Allocate DCs independently because volume and time capacity are local
    # to each distribution center.
    for dc, items in skus.groupby("dc", sort=True):
        available = caps[caps.dc == dc].set_index("area")
        space = available.volume_capacity.to_dict()
        minutes = available.minute_capacity.to_dict()
        items = items.copy()
        # Rank SKUs by their estimated opportunity cost, then break ties in
        # the selected ordering below.
        items["priority"] = items.demand * (items.unmet_penalty - items[[
            "manual_cost", "auto_cost"
        ]].min(axis=1)) / (items.volume * items.demand.clip(lower=1))
        if method == "greedy":
            # Process the highest-priority SKU first.
            items = items.sort_values(["priority", "demand", "sku"],
                                      ascending=[False, False, True])
        else:
            # For ABC and manual policies, route faster-moving SKUs first.
            items = items.sort_values(["abc", "demand", "sku"],
                                      ascending=[True, False, True])
        for r in items.itertuples():
            options = []
            for a in AREAS:
                # Automatic processing is unavailable for ineligible SKUs and
                # is excluded entirely by the manual policy.
                if (a == "auto"
                        and (not r.auto_eligible or method == "manual")):
                    continue
                t = getattr(r, a + "_minutes")
                cost = getattr(r, a + "_cost")
                # Maximum carton quantity limited by stock and remaining volume.
                max_k = max(
                    0,
                    math.floor(
                        min(r.stock, space[a] / r.volume) / r.carton + 1e-10))
                # Demand, carton, and available-minute limits determine how much
                # can actually be picked in this area.
                q = max(0, min(r.demand, max_k * r.carton, minutes[a] / t))
                # Only allocate beneficial fulfillment, accounting for shortage penalty.
                if q <= 1e-9 or cost >= r.unmet_penalty: continue
                k = min(max_k, math.ceil(q / r.carton - 1e-10))
                options.append((a, k, q, (r.unmet_penalty - cost) * q))
            if options:
                if method == "abc":
                    # Velocity rule: A goes to auto when viable; B/C prefer manual.
                    first = "auto" if r.abc == "A" else "manual"
                    # Prefer full fulfillment; otherwise choose greater served quantity.
                    a, k, q, _ = max(options,
                                     key=lambda z: (z[2], z[0] == first, z[3]))
                else:
                    # Greedy and manual policies maximize estimated benefit,
                    # then quantity, then use area name as a final tie-breaker.
                    a, k, q, _ = max(options, key=lambda z: (z[3], z[2], z[0]))
                # Reserve both the carton volume and the processing minutes
                # consumed by the selected allocation.
                p = k * r.carton
                space[a] -= p * r.volume
                minutes[a] -= q * getattr(r, a + "_minutes")
            else:
                a, k, q, p = "none", 0, 0., 0.
            results.append(
                dict(dc=dc,
                     sku=r.sku,
                     area=a,
                     cartons=k,
                     placed=p,
                     picked=q,
                     unmet=r.demand - q))
    plan = pd.DataFrame(results).sort_values(["dc",
                                              "sku"]).reset_index(drop=True)
    validate_solution(skus, caps, plan)
    return plan
