"""Vectorized NumPy scenario representation, accounting validator, and baselines.

Designed to scale to 200,000+ SKUs in low RAM while remaining 100% compatible
with the V0.3 Pyomo engine via lossless `ArrayScenario.from_scenario(...)`
and `to_v3_plan(...)` adapters.
"""
from dataclasses import dataclass, replace
import math

import numpy as np

from .dynamic_data import State as V3State
from .inventory_state import Plan as V3Plan, TOL as V3_TOL
from .network import inputs as v3_inputs

AREA_NAMES = ("manual", "auto")
TOL = 1e-5


@dataclass(frozen=True)
class ArrayState:
    upstream: np.ndarray  # (N,) float64
    zone: np.ndarray      # (N, J, A) float64


@dataclass(frozen=True)
class ArrayPlan:
    cartons: np.ndarray   # (N, J, A) int64
    placed: np.ndarray    # (N, J, A) float64
    picked: np.ndarray    # (N, J, A, R) float64
    unmet: np.ndarray     # (N, R) float64


@dataclass(frozen=True)
class ArrayScenario:
    """Contiguous array representation of a multi-period warehouse network."""
    sku_ids: tuple[str, ...] | None   # None for large synthetic runs (generated lazily)
    dc_ids: tuple[str, ...]           # (J,)
    region_ids: tuple[str, ...]       # (R,)
    n_skus: int
    n_dcs: int
    n_regions: int
    weeks: int
    vol: np.ndarray                   # (N,) float64
    carton: np.ndarray                # (N,) float64
    penalty: np.ndarray               # (N,) float64
    eligible: np.ndarray              # (N, J, A) bool
    pick_cost: np.ndarray             # (N, J, A) float64
    pick_time: np.ndarray             # (N, J, A) float64
    inbound_cost: np.ndarray          # (N, J) float64
    outbound_cost: np.ndarray         # (J, R) float64
    space: np.ndarray                 # (J, A) float64
    minutes: np.ndarray               # (J, A) float64
    initial: ArrayState
    arrivals: np.ndarray              # (W, N) float64, 0-indexed by week-1
    actual: np.ndarray                # (W, N, R) float64, 0-indexed by week-1
    base_rate: np.ndarray | None = None          # (N, R) float64 for on-the-fly vintages
    promo_factor: np.ndarray | None = None       # (W, N) float64 (broadcast across R)
    explicit_forecasts: dict | None = None       # optional {(origin, target): (N, R)} from V0.3

    def forecast(self, origin: int, target: int) -> np.ndarray:
        """Return forecast demand array of shape (N, R) for 1-indexed (origin, target)."""
        if self.explicit_forecasts is not None:
            return self.explicit_forecasts[origin, target]
        if self.base_rate is None or self.promo_factor is None:
            raise ValueError("Forecast generator parameters not set")
        if origin == 1:
            levels = self.base_rate
        else:
            # Deseasonalized history up to origin - 1 (weeks 0 .. origin - 2).
            hist = self.actual[: origin - 1] / self.promo_factor[: origin - 1, :, None]
            levels = (4.0 * self.base_rate + hist.sum(axis=0)) / (4.0 + origin - 1.0)
        return np.rint(levels * self.promo_factor[target - 1, :, None])

    def with_auto_capacity(self, percent: float) -> "ArrayScenario":
        """Return a shallow copy scaling only automated picking minutes."""
        new_minutes = self.minutes.copy()
        new_minutes[:, 1] = new_minutes[:, 1] * (percent / 100.0)
        return replace(self, minutes=new_minutes)

    def to_v3_plan(self, plan: ArrayPlan) -> V3Plan:
        """Convert an ArrayPlan back to V0.3 dict Plan for ground-truth validation."""
        if self.sku_ids is None:
            sku_ids = tuple(f"SKU{i:06d}" for i in range(self.n_skus))
        else:
            sku_ids = self.sku_ids
        placed = {}
        nz_p = np.argwhere(plan.placed > V3_TOL)
        for i, j, a in nz_p:
            placed[sku_ids[i], self.dc_ids[j], AREA_NAMES[a]] = float(plan.placed[i, j, a])
        picked = {}
        nz_q = np.argwhere(plan.picked > V3_TOL)
        for i, j, a, r in nz_q:
            picked[sku_ids[i], self.dc_ids[j], AREA_NAMES[a], self.region_ids[r]] = float(
                plan.picked[i, j, a, r]
            )
        unmet = {
            (sku_ids[i], self.region_ids[r]): float(plan.unmet[i, r])
            for i in range(self.n_skus)
            for r in range(self.n_regions)
        }
        return V3Plan(placed=placed, picked=picked, unmet=unmet)

    def to_v3_state(self, state: ArrayState) -> V3State:
        sku_ids = self.sku_ids or tuple(f"SKU{i:06d}" for i in range(self.n_skus))
        upstream = {sku_ids[i]: float(state.upstream[i]) for i in range(self.n_skus)}
        zone = {}
        nz = np.argwhere(state.zone > V3_TOL)
        for i, j, a in nz:
            zone[sku_ids[i], self.dc_ids[j], AREA_NAMES[a]] = float(state.zone[i, j, a])
        return V3State(upstream=upstream, zone=zone)

    @classmethod
    def from_scenario(cls, scenario) -> "ArrayScenario":
        """Lossless conversion from a V0.3 dynamic_data.Scenario."""
        z = v3_inputs(scenario.network)
        I = tuple(z["I"])
        J = tuple(z["J"])
        R = tuple(z["R"])
        N, nJ, nR, W = len(I), len(J), len(R), scenario.weeks
        i_idx = {k: idx for idx, k in enumerate(I)}
        j_idx = {k: idx for idx, k in enumerate(J)}
        r_idx = {k: idx for idx, k in enumerate(R)}
        a_idx = {"manual": 0, "auto": 1}

        vol = np.array([z["vol"][i] for i in I], dtype=np.float64)
        carton = np.array([z["carton"][i] for i in I], dtype=np.float64)
        penalty = np.array([z["penalty"][i] for i in I], dtype=np.float64)

        eligible = np.zeros((N, nJ, 2), dtype=bool)
        pick_cost = np.zeros((N, nJ, 2), dtype=np.float64)
        pick_time = np.ones((N, nJ, 2), dtype=np.float64)
        for (i, j, a), is_elig in z["eligible"].items():
            ii, jj, aa = i_idx[i], j_idx[j], a_idx[a]
            eligible[ii, jj, aa] = bool(is_elig)
            pick_cost[ii, jj, aa] = float(z["pick"][i, j, a])
            pick_time[ii, jj, aa] = float(z["time"][i, j, a])

        inbound_cost = np.zeros((N, nJ), dtype=np.float64)
        for (i, j), c in z["inbound"].items():
            inbound_cost[i_idx[i], j_idx[j]] = float(c)

        outbound_cost = np.zeros((nJ, nR), dtype=np.float64)
        for (j, r), c in z["outbound"].items():
            outbound_cost[j_idx[j], r_idx[r]] = float(c)

        space = np.zeros((nJ, 2), dtype=np.float64)
        minutes = np.zeros((nJ, 2), dtype=np.float64)
        for (j, a), v in z["space"].items():
            space[j_idx[j], a_idx[a]] = float(v)
        for (j, a), v in z["minutes"].items():
            minutes[j_idx[j], a_idx[a]] = float(v)

        up0 = np.array([scenario.initial.upstream[i] for i in I], dtype=np.float64)
        zone0 = np.zeros((N, nJ, 2), dtype=np.float64)
        for (i, j, a), v in scenario.initial.zone.items():
            zone0[i_idx[i], j_idx[j], a_idx[a]] = float(v)

        arrivals = np.zeros((W, N), dtype=np.float64)
        actual = np.zeros((W, N, nR), dtype=np.float64)
        for w in range(1, W + 1):
            for i, v in scenario.arrivals[w].items():
                arrivals[w - 1, i_idx[i]] = float(v)
            for (i, r), v in scenario.actual[w].items():
                actual[w - 1, i_idx[i], r_idx[r]] = float(v)

        explicit_forecasts = {}
        for (origin, target), fdict in scenario.forecasts.items():
            arr = np.zeros((N, nR), dtype=np.float64)
            for (i, r), v in fdict.items():
                arr[i_idx[i], r_idx[r]] = float(v)
            explicit_forecasts[origin, target] = arr

        return cls(
            sku_ids=I,
            dc_ids=J,
            region_ids=R,
            n_skus=N,
            n_dcs=nJ,
            n_regions=nR,
            weeks=W,
            vol=vol,
            carton=carton,
            penalty=penalty,
            eligible=eligible,
            pick_cost=pick_cost,
            pick_time=pick_time,
            inbound_cost=inbound_cost,
            outbound_cost=outbound_cost,
            space=space,
            minutes=minutes,
            initial=ArrayState(upstream=up0, zone=zone0),
            arrivals=arrivals,
            actual=actual,
            explicit_forecasts=explicit_forecasts,
        )


def transition_array(
    sc: ArrayScenario,
    state: ArrayState,
    arrivals: np.ndarray,
    demand: np.ndarray,
    plan: ArrayPlan,
    exclusive: bool = True,
    zone_holding: float = 0.06,
    upstream_holding: float = 0.02,
):
    """Independent vectorized feasibility validation, state transition, and accounting.

    Mirrors `inventory_state.transition` down to tolerance checks and cost keys.
    """
    if zone_holding < 0 or upstream_holding < 0 or not (math.isfinite(zone_holding) and math.isfinite(upstream_holding)):
        raise ValueError("Invalid holding costs")

    up_in = state.upstream
    zone_in = state.zone
    placed = plan.placed
    picked = plan.picked
    unmet = plan.unmet

    for arr, name in (
        (up_in, "upstream"),
        (zone_in, "zone"),
        (arrivals, "arrivals"),
        (demand, "demand"),
        (placed, "placed"),
        (picked, "picked"),
        (unmet, "unmet"),
    ):
        if not np.all(np.isfinite(arr)) or np.any(arr < -TOL):
            raise ValueError(f"Invalid or negative quantities in {name}")

    # Eligibility check
    if np.any(placed[~sc.eligible] > TOL) or np.any(picked[~sc.eligible] > TOL):
        raise ValueError("Ineligible arc used")

    # Carton integrality check
    carton_f = placed / sc.carton[:, None, None]
    if np.any(np.abs(carton_f - np.rint(carton_f)) > TOL):
        raise ValueError("Placement must be whole cartons")

    # Shared upstream inventory balance
    placed_by_sku = placed.sum(axis=(1, 2))
    up_end = up_in + arrivals - placed_by_sku
    if np.any(up_end < -TOL):
        raise ValueError("Shared upstream stock exceeded")

    # Pre-pick storage capacity & exclusivity
    pre = zone_in + placed
    vol_used = np.einsum("i,ija->ja", sc.vol, pre)
    if np.any(vol_used > sc.space + TOL):
        raise ValueError(
            f"Pre-pick storage capacity exceeded (max overage {float(np.max(vol_used - sc.space)):.4f})"
        )
    if exclusive:
        active_areas = (pre > TOL).sum(axis=2)  # (N, J)
        if np.any(active_areas > 1):
            raise ValueError("Area exclusivity violated")

    # Picking balance & throughput capacity
    picked_by_arc = picked.sum(axis=3)  # (N, J, A)
    zone_end = pre - picked_by_arc
    if np.any(zone_end < -TOL):
        raise ValueError("Picked beyond stock")

    min_used = np.einsum("ija,ija->ja", sc.pick_time, picked_by_arc)
    if np.any(min_used > sc.minutes + TOL):
        raise ValueError(
            f"Throughput exceeded (max overage {float(np.max(min_used - sc.minutes)):.4f})"
        )

    # Regional demand balance
    served = picked.sum(axis=(1, 2))  # (N, R)
    if np.any(np.abs(served + unmet - demand) > TOL):
        raise ValueError("Demand not balanced")

    # Per-SKU inventory conservation
    before = up_in + arrivals + zone_in.sum(axis=(1, 2))
    after = up_end + zone_end.sum(axis=(1, 2)) + served.sum(axis=1)
    if np.any(np.abs(before - after) > TOL):
        raise ValueError("Inventory not conserved")

    up_next = np.maximum(0.0, up_end)
    zone_next = np.where(zone_end > TOL, zone_end, 0.0)
    next_state = ArrayState(upstream=up_next, zone=zone_next)

    inbound = float(np.einsum("ij,ija->", sc.inbound_cost, placed))
    pickcost = float(np.einsum("ija,ija->", sc.pick_cost, picked_by_arc))
    outcost = float(np.einsum("jr,ijar->", sc.outbound_cost, picked))
    holding = float(zone_holding * zone_next.sum() + upstream_holding * up_next.sum())
    shortage = float(np.einsum("i,ir->", sc.penalty, unmet))
    direct = inbound + pickcost + outcost + holding

    total_demand = float(demand.sum())
    total_fulfilled = float(served.sum())
    metrics = dict(
        inbound_cost=inbound,
        picking_cost=pickcost,
        outbound_cost=outcost,
        holding_cost=holding,
        shortage_cost=shortage,
        direct_cost=direct,
        objective=direct + shortage,
        demand=total_demand,
        fulfilled=total_fulfilled,
        unmet=float(unmet.sum()),
        placed=float(placed.sum()),
        upstream_end=float(up_next.sum()),
        zone_end=float(zone_next.sum()),
        fill_rate=total_fulfilled / total_demand if total_demand > 0 else 1.0,
    )
    return next_state, metrics, vol_used, min_used


def _greedy_place_and_dispatch(
    sc: ArrayScenario,
    state: ArrayState,
    arrivals: np.ndarray,
    demand: np.ndarray,
    exclusive: bool = True,
    manual_only: bool = False,
) -> ArrayPlan:
    """Fast vectorized O(N log N) placement + dispatch baseline (supports 200k SKUs)."""
    N, J, A, R = sc.n_skus, sc.n_dcs, 2, sc.n_regions
    stock = state.upstream + arrivals
    pre = state.zone.copy()
    free_vol = np.maximum(0.0, sc.space - np.einsum("i,ija->ja", sc.vol, pre))
    free_min = sc.minutes.copy()

    # Determine which area each (i, j) can place into under exclusivity & manual_only
    has_manual = pre[:, :, 0] > TOL
    has_auto = pre[:, :, 1] > TOL

    # Vectorized whole-carton DC/area assignment:
    # Step 1: assign each SKU's net demand (after opening stock) to its cheapest outbound DC(s)
    rem_dem = demand.copy()  # (N, R)
    avail = pre.copy()       # (N, J, A)
    picked = np.zeros((N, J, A, R), dtype=np.float64)

    # First serve what we can from existing opening stock (cheapest outbound + pick cost)
    # Build ranked (j, a, r) choices in a vectorized loop over the small J*A*R <= 30 arcs
    arc_order = []
    for j in range(J):
        for a in range(A):
            for r in range(R):
                arc_order.append((float(sc.outbound_cost[j, r]), a, j, r))
    # Prioritize auto (cheaper picking) then outbound distance
    arc_order.sort(key=lambda x: (x[0] + (0.0 if x[1] == 1 else 0.5), x[2], x[3]))

    # Step 1: Compute per-SKU target cartons at best DC for each region (rule-based routing)
    # Best DC per region by outbound cost
    dc_rank_by_r = np.argsort(sc.outbound_cost, axis=0)  # (J, R)
    open_by_dc = pre.sum(axis=2)  # (N, J)
    rem_open = open_by_dc.copy()
    dc_need = np.zeros((N, J), dtype=np.float64)

    # Offset regional demand against opening stock in cheapest-outbound DC order
    for r in range(R):
        need_r = rem_dem[:, r].copy()
        for rank in range(J):
            j = int(dc_rank_by_r[rank, r])
            take = np.minimum(need_r, rem_open[:, j])
            rem_open[:, j] -= take
            need_r -= take
        best_j = int(dc_rank_by_r[0, r])
        dc_need[:, best_j] += need_r

    # Convert dc_need into whole-carton requests capped by upstream stock
    cartons_req = np.ceil(np.maximum(0.0, dc_need - TOL) / sc.carton[:, None]).astype(np.int64)
    total_cartons_avail = np.floor((stock + TOL) / sc.carton).astype(np.int64)
    # Cap proportionally if sum across DCs exceeds available upstream cartons
    req_sum = cartons_req.sum(axis=1)
    over = req_sum > total_cartons_avail
    if np.any(over):
        rem_c = total_cartons_avail[over].copy()
        for j in range(J):
            take = np.minimum(cartons_req[over, j], rem_c)
            cartons_req[over, j] = take
            rem_c -= take

    placed_cartons = np.zeros((N, J, A), dtype=np.int64)
    # Allocate cartons into auto first (unless manual_only), ranked by pick savings per auto minute
    if not manual_only:
        # Savings per auto minute: (pick_manual - pick_auto) / pick_time_auto
        score_auto = (sc.pick_cost[:, :, 0] - sc.pick_cost[:, :, 1]) / np.maximum(sc.pick_time[:, :, 1], 1e-6)
        can_auto = sc.eligible[:, :, 1] & ((not exclusive) | ~has_manual)
        for j in range(J):
            cand = can_auto[:, j] & (cartons_req[:, j] > 0)
            if not np.any(cand) or free_vol[j, 1] <= TOL:
                continue
            idx = np.flatnonzero(cand)
            order = idx[np.argsort(-score_auto[idx, j], kind="mergesort")]
            c_req = cartons_req[order, j]
            c_vol = sc.carton[order] * sc.vol[order]
            # Reserve rough picking minutes proportional to forecast units
            rem_v = float(free_vol[j, 1])
            rem_m = float(max(0.0, free_min[j, 1] - np.dot(pre[:, j, 1], sc.pick_time[:, j, 1])))
            if rem_m <= TOL:
                continue
            # Vectorized prefix fill by storage volume & picking minutes
            req_vol = c_req * c_vol
            req_min = c_req * sc.carton[order] * sc.pick_time[order, j, 1]
            cum_v = np.cumsum(req_vol)
            cum_m = np.cumsum(req_min)
            full_fit = (cum_v <= rem_v + TOL) & (cum_m <= rem_m + TOL)
            k_full = int(np.argmin(full_fit)) if not np.all(full_fit) else len(order)
            if k_full > 0:
                sel = order[:k_full]
                taken = c_req[:k_full]
                placed_cartons[sel, j, 1] += taken
                cartons_req[sel, j] -= taken
                rem_v -= float(req_vol[:k_full].sum())
                rem_m -= float(req_min[:k_full].sum())
            # Try partial carton fit on a small tail window (up to 64 candidates)
            for pos in range(k_full, min(len(order), k_full + 64)):
                if rem_v <= TOL or rem_m <= TOL:
                    break
                ii = int(order[pos])
                cv = float(c_vol[pos])
                cm = float(sc.carton[ii] * sc.pick_time[ii, j, 1])
                n_fit = min(
                    int(c_req[pos]),
                    int(math.floor((rem_v + TOL) / cv)),
                    int(math.ceil(rem_m / cm)) if cm > TOL else int(c_req[pos]),
                )
                if n_fit > 0:
                    placed_cartons[ii, j, 1] += n_fit
                    cartons_req[ii, j] -= n_fit
                    rem_v -= n_fit * cv
                    rem_m = max(0.0, rem_m - n_fit * cm)
            free_vol[j, 1] = max(0.0, rem_v)

    # Allocate remaining cartons into manual area (ranked by penalty descending)
    can_manual = sc.eligible[:, :, 0] & ((not exclusive) | (~has_auto & (placed_cartons[:, :, 1] == 0)))
    for j in range(J):
        cand = can_manual[:, j] & (cartons_req[:, j] > 0)
        if not np.any(cand) or free_vol[j, 0] <= TOL:
            continue
        idx = np.flatnonzero(cand)
        order = idx[np.argsort(-sc.penalty[idx], kind="mergesort")]
        c_req = cartons_req[order, j]
        c_vol = sc.carton[order] * sc.vol[order]
        rem_v = float(free_vol[j, 0])
        req_vol = c_req * c_vol
        cum_v = np.cumsum(req_vol)
        full_fit = cum_v <= rem_v + TOL
        k_full = int(np.argmin(full_fit)) if not np.all(full_fit) else len(order)
        if k_full > 0:
            sel = order[:k_full]
            taken = c_req[:k_full]
            placed_cartons[sel, j, 0] += taken
            cartons_req[sel, j] -= taken
            rem_v -= float(req_vol[:k_full].sum())
        for pos in range(k_full, min(len(order), k_full + 64)):
            if rem_v <= TOL:
                break
            ii = int(order[pos])
            cv = float(c_vol[pos])
            n_fit = min(int(c_req[pos]), int(math.floor((rem_v + TOL) / cv)))
            if n_fit > 0:
                placed_cartons[ii, j, 0] += n_fit
                cartons_req[ii, j] -= n_fit
                rem_v -= n_fit * cv
        free_vol[j, 0] = max(0.0, rem_v)

    placed = placed_cartons.astype(np.float64) * sc.carton[:, None, None]
    avail = state.zone + placed
    picked, unmet = fast_feasible_dispatch(sc, avail, demand)
    return ArrayPlan(cartons=placed_cartons, placed=placed, picked=picked, unmet=unmet)


def fast_feasible_dispatch(
    sc: ArrayScenario,
    avail: np.ndarray,
    demand: np.ndarray,
    zone_holding: float = 0.06,
):
    """Fast vectorized O(N log N) strictly feasible dispatch given fixed pre-pick stock."""
    N, J, A, R = sc.n_skus, sc.n_dcs, 2, sc.n_regions
    rem_avail = np.where(sc.eligible, np.maximum(0.0, avail), 0.0)
    rem_dem = demand.copy()
    picked = np.zeros((N, J, A, R), dtype=np.float64)

    # First pass: unconstrained greedy per SKU across (j, a, r) ordered by profit,
    # then strictly enforce per-(j, a) picking minutes by dropping lowest profit/minute.
    # For each (j, a), process regions in order of cheapest outbound from j.
    # Even better: greedily assign each SKU's demand to its cheapest-cost available (j, a),
    # then enforce minutes[j, a] via value-per-minute trim + slack refill.
    rem_min = sc.minutes.copy()

    # Build arc priority by net profit per minute globally per (j, a) using 2 fast passes:
    # Pass 1: serve from each (j, a) in auto-first order, respecting rem_min[j, a] via prefix sum.
    # Pass 2: pick up any leftover demand from remaining slack in other DCs/areas.
    dc_pairs = [(j, 1) for j in range(J)] + [(j, 0) for j in range(J)]
    for _pass in range(2):
        for j, a in dc_pairs:
            cap_m = float(rem_min[j, a])
            if cap_m <= TOL:
                continue
            has_s = rem_avail[:, j, a] > TOL
            if not np.any(has_s):
                continue
            # For pass 1, prefer serving regions where DC j is closest/cheapest; pass 2 allows cross-shipping
            r_order = np.argsort(sc.outbound_cost[j])
            for r in r_order:
                r = int(r)
                if cap_m <= TOL:
                    break
                if _pass == 0 and j != int(np.argmin(sc.outbound_cost[:, r])):
                    continue
                cand = has_s & (rem_dem[:, r] > TOL)
                if not np.any(cand):
                    continue
                idx = np.flatnonzero(cand)
                net_val = sc.penalty[idx] + zone_holding - sc.pick_cost[idx, j, a] - sc.outbound_cost[j, r]
                prof = net_val > TOL
                if not np.any(prof):
                    continue
                idx = idx[prof]
                net_val = net_val[prof]
                ptime = sc.pick_time[idx, j, a]
                score = net_val / np.maximum(ptime, 1e-6)
                order = idx[np.argsort(-score, kind="mergesort")]
                want = np.minimum(rem_avail[order, j, a], rem_dem[order, r])
                mins = want * sc.pick_time[order, j, a]
                cum_m = np.cumsum(mins)
                fit = cum_m <= cap_m + TOL
                k_full = int(np.argmin(fit)) if not np.all(fit) else len(order)
                if k_full > 0:
                    sel = order[:k_full]
                    q = want[:k_full]
                    picked[sel, j, a, r] += q
                    rem_avail[sel, j, a] -= q
                    rem_dem[sel, r] -= q
                    cap_m -= float(mins[:k_full].sum())
                if k_full < len(order) and cap_m > TOL:
                    ii = int(order[k_full])
                    q_part = min(float(want[k_full]), cap_m / float(sc.pick_time[ii, j, a]))
                    if q_part > TOL:
                        picked[ii, j, a, r] += q_part
                        rem_avail[ii, j, a] -= q_part
                        rem_dem[ii, r] -= q_part
                        cap_m = max(0.0, cap_m - q_part * float(sc.pick_time[ii, j, a]))
                has_s = rem_avail[:, j, a] > TOL
            rem_min[j, a] = max(0.0, cap_m)

    unmet = np.maximum(0.0, rem_dem)
    return picked, unmet


def generate_array_scenario(
    n_skus: int = 1000,
    n_dcs: int = 3,
    n_regions: int = 5,
    weeks: int = 12,
    seed: int = 42,
) -> ArrayScenario:
    """Fully vectorized synthetic multi-period scenario generator (scales to 200k+ SKUs)."""
    if n_skus < 1 or n_dcs < 1 or n_regions < 1 or weeks < 1:
        raise ValueError("Dimensions must be positive integers")

    rng = np.random.default_rng(seed)
    dc_ids = tuple(f"DC{j + 1:02d}" for j in range(n_dcs))
    region_ids = tuple(f"R{r + 1:02d}" for r in range(n_regions))

    # SKU master parameters (matching network_data.py distributions)
    cat_idx = rng.integers(0, 4, size=n_skus)  # 2 = outerwear
    vol = np.round(rng.uniform(0.3, 3.0, size=n_skus), 3)
    carton = rng.choice(np.array([4.0, 6.0, 8.0, 12.0]), size=n_skus)
    penalty = np.round(rng.uniform(10.0, 18.0, size=n_skus), 2)

    dc_pos = np.linspace(0.0, 1.0, n_dcs) if n_dcs > 1 else np.array([0.5])
    reg_pos = np.linspace(0.0, 1.0, n_regions) if n_regions > 1 else np.array([0.5])

    # Base regional demand rates (N, R)
    rate_total = np.clip(rng.lognormal(4.35, 0.85, size=n_skus), 8.0, 650.0)
    weights = rng.dirichlet(np.ones(n_regions) * 2.0, size=n_skus)
    lam = rate_total[:, None] * weights

    # Compute 4-week trailing mean base forecast rate without storing 12-week history
    base_hist_sum = np.zeros((n_skus, n_regions), dtype=np.float64)
    for w in range(8, 12):
        seasonal = 1.0 + 0.14 * math.sin(2.0 * math.pi * w / 12.0)
        shock = rng.uniform(0.85, 1.15, size=(n_skus, n_regions))
        base_hist_sum += rng.poisson(lam * seasonal * shock)
    base_rate = np.rint(base_hist_sum / 4.0)
    sku_weekly_total = base_rate.sum(axis=1)

    # Initial total stock (whole cartons)
    total_stock = carton * np.maximum(
        0.0, np.rint(sku_weekly_total * rng.uniform(0.83, 1.25, size=n_skus) / carton)
    )

    # Picking cost, picking time, eligibility (N, J, 2)
    manual_cost_base = rng.uniform(0.9, 1.6, size=(n_skus, 1))
    manual_time_base = rng.uniform(0.4, 0.9, size=(n_skus, 1))
    mc = np.round(manual_cost_base * rng.uniform(0.85, 1.15, size=(n_skus, n_dcs)), 3)
    mt = np.round(manual_time_base * rng.uniform(0.85, 1.15, size=(n_skus, n_dcs)), 3)
    ac = np.round(mc * rng.uniform(0.35, 0.65, size=(n_skus, n_dcs)), 3)
    at = np.round(mt * rng.uniform(0.25, 0.55, size=(n_skus, n_dcs)), 3)

    pick_cost = np.stack([mc, ac], axis=2)
    pick_time = np.stack([mt, at], axis=2)

    auto_elig = (
        (cat_idx[:, None] != 2)
        & (vol[:, None] <= 2.6)
        & (rng.random(size=(n_skus, n_dcs)) > 0.09)
    )
    eligible = np.stack([np.ones((n_skus, n_dcs), dtype=bool), auto_elig], axis=2)

    inbound_cost = np.round(
        0.12 + 0.25 * dc_pos[None, :] + rng.uniform(0.02, 0.12, size=(n_skus, n_dcs)) * vol[:, None],
        3,
    )
    outbound_cost = np.round(0.2 + 1.8 * np.abs(dc_pos[:, None] - reg_pos[None, :]), 3)

    # Synthetic design capacities proportional to global demand (same shares as network_data.py)
    global_vol = float(np.dot(sku_weekly_total, vol))
    dc_weights = rng.uniform(0.8, 1.2, size=n_dcs)
    dc_weights /= dc_weights.sum()
    total_units = float(sku_weekly_total.sum())
    space = np.zeros((n_dcs, 2), dtype=np.float64)
    minutes = np.zeros((n_dcs, 2), dtype=np.float64)
    for j in range(n_dcs):
        for a, share, tshare in ((0, 0.67, 0.70), (1, 0.45, 0.50)):
            mean_time = float(pick_time[:, j, a].mean())
            space[j, a] = round(global_vol * dc_weights[j] * share, 3)
            minutes[j, a] = round(total_units * dc_weights[j] * mean_time * tshare, 3)

    # Rolling-horizon realized demand, promo calendar, and biweekly carton arrivals
    rng_dyn = np.random.default_rng(seed + 1000)
    sku_mod5 = np.arange(n_skus) % 5
    t_vals = np.arange(1, weeks + 1)[:, None]  # (W, 1)
    promo_factor = np.where(((t_vals + sku_mod5[None, :]) % 6) == 0, 1.5, 1.0)  # (W, N)

    actual = np.empty((weeks, n_skus, n_regions), dtype=np.float64)
    for w in range(weeks):
        shock = rng_dyn.uniform(0.85, 1.15, size=(n_skus, n_regions))
        actual[w] = rng_dyn.poisson(base_rate * promo_factor[w, :, None] * shock)

    arrivals = np.zeros((weeks, n_skus), dtype=np.float64)
    for w in range(0, weeks, 2):  # 1-indexed odd weeks: w = 0, 2, 4, ...
        w_end = min(w + 2, weeks)
        two_wk_promo = promo_factor[w:w_end].sum(axis=0)  # (N,)
        arrivals[w] = carton * np.ceil(0.97 * sku_weekly_total * two_wk_promo / carton)

    # Construct initial zone stock via 35% of initial greedy placement (matches dynamic_data.py)
    empty_state = ArrayState(upstream=total_stock.copy(), zone=np.zeros((n_skus, n_dcs, 2), dtype=np.float64))
    temp_sc = ArrayScenario(
        sku_ids=None,
        dc_ids=dc_ids,
        region_ids=region_ids,
        n_skus=n_skus,
        n_dcs=n_dcs,
        n_regions=n_regions,
        weeks=weeks,
        vol=vol,
        carton=carton,
        penalty=penalty,
        eligible=eligible,
        pick_cost=pick_cost,
        pick_time=pick_time,
        inbound_cost=inbound_cost,
        outbound_cost=outbound_cost,
        space=space,
        minutes=minutes,
        initial=empty_state,
        arrivals=arrivals,
        actual=actual,
        base_rate=base_rate,
        promo_factor=promo_factor,
    )
    init_plan = _greedy_place_and_dispatch(
        temp_sc,
        empty_state,
        np.zeros(n_skus, dtype=np.float64),
        base_rate,
        exclusive=True,
        manual_only=False,
    )
    init_zone_cartons = np.floor(init_plan.cartons * 0.35).astype(np.int64)
    init_zone = init_zone_cartons.astype(np.float64) * carton[:, None, None]
    init_upstream = np.maximum(0.0, total_stock - init_zone.sum(axis=(1, 2)))

    return replace(temp_sc, initial=ArrayState(upstream=init_upstream, zone=init_zone))
