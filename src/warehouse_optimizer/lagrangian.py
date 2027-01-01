"""Vectorized Lagrangian decomposition for large-scale warehouse placement and dispatch.

Dualizes the shared DC pre-pick storage volume and picking throughput constraints
(12 coupling constraints for 3 DCs x 2 areas in 1-week planning; 6 constraints for
fixed-placement dispatch), decomposing the problem into N independent per-SKU
subproblems solved in pure vectorized NumPy.
"""
import math
import time

import numpy as np
import pandas as pd

from .array_model import (
    AREA_NAMES,
    ArrayPlan,
    ArrayScenario,
    ArrayState,
    TOL,
    _greedy_place_and_dispatch,
    fast_feasible_dispatch,
    transition_array,
)

NEG_INF = -1e30


def solve_bipartite_max_weight(
    supply: np.ndarray,
    demand: np.ndarray,
    profit: np.ndarray,
) -> np.ndarray:
    """Exact vectorized Successive Shortest Augmenting Path on M tiny (S x R) networks.

    Maximizes sum_{u,r} profit[m, u, r] * F[m, u, r] subject to:
      sum_r F[m, u, r] <= supply[m, u]
      sum_u F[m, u, r] <= demand[m, r]
      F[m, u, r] >= 0

    Exact for arbitrary nonnegative supply/demand and arbitrary edge profits (edges
    with non-positive profit are skipped when no improving alternating path exists).
    """
    M, S, R = profit.shape
    F = np.zeros((M, S, R), dtype=np.float64)
    if M == 0:
        return F

    rem_s = np.maximum(0.0, supply.astype(np.float64, copy=True))
    rem_d = np.maximum(0.0, demand.astype(np.float64, copy=True))
    active = (rem_s.sum(axis=1) > 1e-11) & (rem_d.sum(axis=1) > 1e-11)

    max_aug = S * R + S + R + 4
    for _ in range(max_aug):
        idx = np.flatnonzero(active)
        B = len(idx)
        if B == 0:
            break

        rs = rem_s[idx]     # (B, S)
        rd = rem_d[idx]     # (B, R)
        W = profit[idx]     # (B, S, R)
        f = F[idx]          # (B, S, R)
        ar = np.arange(B)

        dist_L = np.where(rs > 1e-11, 0.0, NEG_INF)
        dist_R = np.full((B, R), NEG_INF, dtype=np.float64)
        parent_R = np.full((B, R), -1, dtype=np.int32)
        parent_L = np.full((B, S), -1, dtype=np.int32)

        for step in range(S):
            # Forward edges u -> r (uncapacitated, weight +W[u, r])
            cand_R = dist_L[:, :, None] + W  # (B, S, R)
            best_u = np.argmax(cand_R, axis=1)  # (B, R)
            best_val_R = np.take_along_axis(cand_R, best_u[:, None, :], axis=1)[:, 0, :]
            imp_R = best_val_R > dist_R + 1e-11
            if not np.any(imp_R):
                break
            dist_R = np.where(imp_R, best_val_R, dist_R)
            parent_R = np.where(imp_R, best_u, parent_R)

            if step == S - 1:
                break

            # Backward edges r -> u (only where f[u, r] > 0, weight -W[u, r])
            cand_L = np.where(f > 1e-11, dist_R[:, None, :] - W, NEG_INF)  # (B, S, R)
            best_r = np.argmax(cand_L, axis=2)  # (B, S)
            best_val_L = np.take_along_axis(cand_L, best_r[:, :, None], axis=2)[:, :, 0]
            imp_L = best_val_L > dist_L + 1e-11
            if not np.any(imp_L):
                break
            dist_L = np.where(imp_L, best_val_L, dist_L)
            parent_L = np.where(imp_L, best_r, parent_L)

        sink_val = np.where(rd > 1e-11, dist_R, NEG_INF)
        best_r_sink = np.argmax(sink_val, axis=1)
        best_gain = sink_val[ar, best_r_sink]
        can_aug = best_gain > 1e-10

        if not np.all(can_aug):
            active[idx[~can_aug]] = False
        if not np.any(can_aug):
            break

        # Vectorized path backtracking on improving subset
        sub = np.flatnonzero(can_aug)
        g_idx = idx[sub]
        K = len(sub)
        k_ar = np.arange(K)
        pR = parent_R[sub]
        pL = parent_L[sub]
        cur_r = best_r_sink[sub].copy()
        r_sink = cur_r.copy()
        delta = rem_d[g_idx, cur_r].copy()

        fwd_u = []
        fwd_r = []
        bwd_u = []
        bwd_r = []
        alive = np.ones(K, dtype=bool)
        start_u = np.full(K, -1, dtype=np.int32)

        for _hop in range(S):
            u = np.where(alive, pR[k_ar, np.maximum(cur_r, 0)], -1)
            fwd_u.append(u)
            fwd_r.append(np.where(alive, cur_r, -1))
            prev_r = np.where(alive & (u >= 0), pL[k_ar, np.maximum(u, 0)], -1)
            at_src = alive & (u >= 0) & (prev_r < 0)
            if np.any(at_src):
                start_u[at_src] = u[at_src]
                delta[at_src] = np.minimum(delta[at_src], rem_s[g_idx[at_src], u[at_src]])
            cont = alive & (u >= 0) & (prev_r >= 0)
            bwd_u.append(np.where(cont, u, -1))
            bwd_r.append(np.where(cont, prev_r, -1))
            if np.any(cont):
                delta[cont] = np.minimum(delta[cont], F[g_idx[cont], u[cont], prev_r[cont]])
            cur_r = np.where(cont, prev_r, cur_r)
            alive = cont
            if not np.any(alive):
                break

        # Guard against any pathological cycle (should never happen with strict 1e-11 improvement)
        valid_aug = (start_u >= 0) & (delta > 1e-12) & (~alive)
        if not np.all(valid_aug):
            active[g_idx[~valid_aug]] = False
        if not np.any(valid_aug):
            break

        vg = g_idx[valid_aug]
        vd = delta[valid_aug]
        rem_s[vg, start_u[valid_aug]] -= vd
        rem_d[vg, r_sink[valid_aug]] -= vd
        for u_arr, r_arr in zip(fwd_u, fwd_r):
            m = valid_aug & (u_arr >= 0) & (r_arr >= 0)
            if np.any(m):
                F[g_idx[m], u_arr[m], r_arr[m]] += delta[m]
        for u_arr, r_arr in zip(bwd_u, bwd_r):
            m = valid_aug & (u_arr >= 0) & (r_arr >= 0)
            if np.any(m):
                F[g_idx[m], u_arr[m], r_arr[m]] -= delta[m]

        # Clamp numerical dust
        rem_s[vg] = np.maximum(0.0, rem_s[vg])
        rem_d[vg] = np.maximum(0.0, rem_d[vg])
        done_now = (rem_s[vg].sum(axis=1) <= 1e-11) | (rem_d[vg].sum(axis=1) <= 1e-11)
        if np.any(done_now):
            active[vg[done_now]] = False

    return np.maximum(0.0, F)


def _solve_fast_no_opening(
    up_avail: np.ndarray,
    demand: np.ndarray,
    alpha_m: np.ndarray,
    beta_m: np.ndarray,
):
    """Exact vectorized solver when opening zone stock E = 0 for all DCs in mode m.

    Inputs:
      up_avail: (M,)
      demand:   (M, R)
      alpha_m:  (M, J)   unit placement cost (may be +1e30 if ineligible)
      beta_m:   (M, J, R) unit pick value (may be -1e30 if ineligible)

    Returns: (profit (M,), P_dc (M, J), Q_dc_sum (M, J))
    """
    M, J, R = beta_m.shape
    if M == 0:
        return np.zeros(0), np.zeros((0, J)), np.zeros((0, J))

    # Best DC for new placement to each region r (without allocating (M, J, R) extra copy)
    w_new = beta_m[:, 0, :] - alpha_m[:, 0:1]
    best_j = np.zeros((M, R), dtype=np.int8)
    for j in range(1, J):
        cand = beta_m[:, j, :] - alpha_m[:, j : j + 1]
        better = cand > w_new
        w_new = np.where(better, cand, w_new)
        best_j = np.where(better, j, best_j)

    order = np.argsort(-w_new, axis=1)
    w_ord = np.take_along_axis(w_new, order, axis=1)
    d_ord = np.take_along_axis(demand, order, axis=1)
    cum = np.cumsum(d_ord, axis=1)
    alloc_ord = np.where(w_ord > 0.0, np.clip(up_avail[:, None] - (cum - d_ord), 0.0, d_ord), 0.0)
    profit = np.sum(alloc_ord * np.maximum(w_ord, 0.0), axis=1)

    # Scatter alloc back into original region indices to sum per winning DC
    alloc = np.empty_like(alloc_ord)
    np.put_along_axis(alloc, order, alloc_ord, axis=1)

    P_dc = np.zeros((M, J), dtype=np.float64)
    for j in range(J):
        P_dc[:, j] = np.where(best_j == j, alloc, 0.0).sum(axis=1)
    Q_dc_sum = P_dc.copy()

    # Edge case: if zone_holding < upstream_holding makes some alpha_m < 0, placing
    # unpicked leftover upstream stock improves profit; include to keep LB 100% valid.
    min_alpha = np.min(alpha_m, axis=1)
    neg_a = min_alpha < -1e-12
    if np.any(neg_a):
        up_rem = np.maximum(0.0, up_avail[neg_a] - P_dc[neg_a].sum(axis=1))
        j_dump = np.argmin(alpha_m[neg_a], axis=1)
        idx_neg = np.flatnonzero(neg_a)
        P_dc[idx_neg, j_dump] += up_rem
        profit[idx_neg] += (-min_alpha[neg_a]) * up_rem

    return profit, P_dc, Q_dc_sum


def _solve_mode_exact(
    up_avail: np.ndarray,
    E_m: np.ndarray,
    demand: np.ndarray,
    alpha_m: np.ndarray,
    beta_m: np.ndarray,
):
    """Exact continuous-carton solver for one fixed DC-area mode across M SKUs.

    Exploits three exact fast paths before falling back to general (J+1)xR SSP:
      1. E_m == 0 (no opening stock): O(M R) when upstream covers demand, else R-sort.
      2. Exactly 1 DC with E_m > 0 and up_avail >= sum(d): exact 1-knapsack R-sort.
      3. >=2 DCs with E_m > 0 and up_avail >= sum(d): shifted JxR SSP (routes only E_m).
      4. General constrained-upstream with opening stock: exact (J+1)xR SSP.
    """
    M, J, R = beta_m.shape
    profit = np.zeros(M, dtype=np.float64)
    P_dc = np.zeros((M, J), dtype=np.float64)
    Q_dc_sum = np.zeros((M, J), dtype=np.float64)
    if M == 0:
        return profit, P_dc, Q_dc_sum

    w_new = beta_m[:, 0, :] - alpha_m[:, 0:1]
    best_j = np.zeros((M, R), dtype=np.int8)
    for j in range(1, J):
        cand = beta_m[:, j, :] - alpha_m[:, j : j + 1]
        better = cand > w_new
        w_new = np.where(better, cand, w_new)
        best_j = np.where(better, j, best_j)
    w_pos = np.maximum(0.0, w_new)

    tot_dem = demand.sum(axis=1)
    uncon_up = up_avail >= tot_dem - TOL
    n_open = (E_m > TOL).sum(axis=1)

    # Path 1a: no opening stock & unconstrained upstream (no sort, no SSP)
    m1a = (n_open == 0) & uncon_up
    if np.any(m1a):
        idx = np.flatnonzero(m1a)
        alloc = np.where(w_new[idx] > 0.0, demand[idx], 0.0)
        profit[idx] = np.sum(alloc * w_pos[idx], axis=1)
        bj = best_j[idx]
        for j in range(J):
            p_j = np.where(bj == j, alloc, 0.0).sum(axis=1)
            P_dc[idx, j] = p_j
            Q_dc_sum[idx, j] = p_j

    # Path 1b: no opening stock & constrained upstream (exact R-element sort)
    m1b = (n_open == 0) & (~uncon_up)
    if np.any(m1b):
        idx = np.flatnonzero(m1b)
        p0, P0, Q0 = _solve_fast_no_opening(
            up_avail[idx], demand[idx], alpha_m[idx], beta_m[idx]
        )
        profit[idx] = p0
        P_dc[idx] = P0
        Q_dc_sum[idx] = Q0

    # Path 2: exactly 1 DC with opening stock & unconstrained upstream (exact R-element sort)
    m2 = (n_open == 1) & uncon_up
    if np.any(m2):
        idx = np.flatnonzero(m2)
        ar = np.arange(len(idx))
        E2 = E_m[idx]
        j0 = np.argmax(E2 > TOL, axis=1)
        e0 = E2[ar, j0]
        b_j0 = beta_m[idx, j0, :]
        wp2 = w_pos[idx]
        d2 = demand[idx]
        delta = b_j0 - wp2
        order = np.argsort(-delta, axis=1)
        del_ord = np.take_along_axis(delta, order, axis=1)
        d_ord = np.take_along_axis(d2, order, axis=1)
        cum = np.cumsum(d_ord, axis=1)
        q_ord = np.where(del_ord > 0.0, np.clip(e0[:, None] - (cum - d_ord), 0.0, d_ord), 0.0)
        q_old = np.empty_like(q_ord)
        np.put_along_axis(q_old, order, q_ord, axis=1)

        rem_d = np.maximum(0.0, d2 - q_old)
        q_new = np.where(w_new[idx] > 0.0, rem_d, 0.0)
        profit[idx] = np.sum(q_old * b_j0 + q_new * wp2, axis=1)

        bj = best_j[idx]
        for j in range(J):
            p_j = np.where(bj == j, q_new, 0.0).sum(axis=1)
            P_dc[idx, j] = p_j
            Q_dc_sum[idx, j] = p_j
        Q_dc_sum[idx, j0] += q_old.sum(axis=1)

    # Path 3: >=2 DCs with opening stock & unconstrained upstream (shifted JxR SSP)
    m3 = (n_open >= 2) & uncon_up
    if np.any(m3):
        idx = np.flatnonzero(m3)
        E3 = E_m[idx]
        d3 = demand[idx]
        b3 = beta_m[idx]
        wp3 = w_pos[idx]
        W_shift = b3 - wp3[:, None, :]
        F_old = solve_bipartite_max_weight(E3, d3, W_shift)
        rem_d = np.maximum(0.0, d3 - F_old.sum(axis=1))
        q_new = np.where(w_new[idx] > 0.0, rem_d, 0.0)
        profit[idx] = np.sum(d3 * wp3, axis=1) + np.sum(F_old * W_shift, axis=(1, 2))
        bj = best_j[idx]
        F_old_sum = F_old.sum(axis=2)
        for j in range(J):
            p_j = np.where(bj == j, q_new, 0.0).sum(axis=1)
            P_dc[idx, j] = p_j
            Q_dc_sum[idx, j] = F_old_sum[:, j] + p_j

    # Path 4: opening stock & constrained upstream (exact (J+1)xR SSP)
    m4 = (n_open >= 1) & (~uncon_up)
    if np.any(m4):
        idx = np.flatnonzero(m4)
        u4 = up_avail[idx]
        E4 = E_m[idx]
        d4 = demand[idx]
        b4 = beta_m[idx]
        wn4 = w_new[idx]
        bj4 = best_j[idx]

        supply = np.concatenate([E4, u4[:, None]], axis=1)
        W4 = np.concatenate([b4, wn4[:, None, :]], axis=1)
        F4 = solve_bipartite_max_weight(supply, d4, W4)
        profit[idx] = np.sum(F4 * W4, axis=(1, 2))
        F_old_sum = F4[:, :J, :].sum(axis=2)
        F_new = F4[:, J, :]
        for j in range(J):
            p_j = np.where(bj4 == j, F_new, 0.0).sum(axis=1)
            P_dc[idx, j] = p_j
            Q_dc_sum[idx, j] = F_old_sum[:, j] + p_j

    # Edge case: negative alpha (only if zone_holding < upstream_holding)
    min_alpha = np.min(alpha_m, axis=1)
    neg_a = min_alpha < -1e-12
    if np.any(neg_a):
        idx_neg = np.flatnonzero(neg_a)
        up_rem = np.maximum(0.0, up_avail[idx_neg] - P_dc[idx_neg].sum(axis=1))
        j_dump = np.argmin(alpha_m[idx_neg], axis=1)
        P_dc[idx_neg, j_dump] += up_rem
        profit[idx_neg] += (-min_alpha[idx_neg]) * up_rem

    return profit, P_dc, Q_dc_sum


def evaluate_lagrangian_dual(
    sc: ArrayScenario,
    state: ArrayState,
    arrivals: np.ndarray,
    demand: np.ndarray,
    lam_vol: np.ndarray,
    lam_min: np.ndarray,
    exclusive: bool = True,
    zone_holding: float = 0.06,
    upstream_holding: float = 0.02,
):
    """Evaluate exact Lagrangian dual bound L(lam_vol, lam_min) <= Z*_MILP.

    Preserves binary area exclusivity exactly (when exclusive=True) by enumerating
    all 2^J valid DC-area modes per SKU in vectorized NumPy while relaxing integer
    cartons to continuous units (guaranteeing a provably valid lower bound).
    """
    N, J, R = sc.n_skus, sc.n_dcs, sc.n_regions
    up_avail = state.upstream + arrivals
    open_vol = np.einsum("i,ija->ja", sc.vol, state.zone)
    free_space = sc.space - open_vol

    Z_const = float(
        upstream_holding * up_avail.sum()
        + zone_holding * state.zone.sum()
        + np.dot(sc.penalty, demand.sum(axis=1))
    )
    L_const = Z_const - float(np.sum(lam_vol * free_space) + np.sum(lam_min * sc.minutes))

    # Reduced costs per (i, j, a) and (i, j, a, r)
    alpha = (
        sc.inbound_cost[:, :, None]
        + (zone_holding - upstream_holding)
        + lam_vol[None, :, :] * sc.vol[:, None, None]
    )
    beta = (
        sc.penalty[:, None, None, None]
        + zone_holding
        - sc.pick_cost[:, :, :, None]
        - sc.outbound_cost[None, :, None, :]
        - lam_min[None, :, :, None] * sc.pick_time[:, :, :, None]
    )
    alpha = np.where(sc.eligible, alpha, 1e30)
    beta = np.where(sc.eligible[:, :, :, None], beta, NEG_INF)

    if exclusive:
        best_prof = np.full(N, NEG_INF, dtype=np.float64)
        best_P_dc = np.zeros((N, J), dtype=np.float64)
        best_Q_dc = np.zeros((N, J), dtype=np.float64)
        best_mode = np.zeros((N, J), dtype=np.int8)

        # Precompute per-DC area locks from opening stock and eligibility
        has_stock = state.zone > TOL  # (N, J, 2)
        j_ar = np.arange(J)

        for mask_int in range(1 << J):
            mode_vec = np.array([(mask_int >> j) & 1 for j in range(J)], dtype=np.int8)
            opp_vec = 1 - mode_vec
            # Valid iff no opening stock in opposing area AND every chosen area is eligible (or has stock)
            valid = np.ones(N, dtype=bool)
            for j in range(J):
                a_j = int(mode_vec[j])
                o_j = int(opp_vec[j])
                valid &= ~has_stock[:, j, o_j]
                if a_j == 1:
                    valid &= sc.eligible[:, j, 1]
            idx = np.flatnonzero(valid)
            if len(idx) == 0:
                continue

            E_m = np.stack([state.zone[idx, j, int(mode_vec[j])] for j in range(J)], axis=1)
            alpha_m = np.stack([alpha[idx, j, int(mode_vec[j])] for j in range(J)], axis=1)
            beta_m = np.stack([beta[idx, j, int(mode_vec[j]), :] for j in range(J)], axis=1)

            prof_m, P_m, Q_m = _solve_mode_exact(
                up_avail[idx], E_m, demand[idx], alpha_m, beta_m
            )

            improved = prof_m > best_prof[idx] + 1e-12
            if np.any(improved):
                imp_g = idx[improved]
                best_prof[imp_g] = prof_m[improved]
                best_P_dc[imp_g] = P_m[improved]
                best_Q_dc[imp_g] = Q_m[improved]
                best_mode[imp_g] = mode_vec

        # Subgradients g_vol[j, a] = sum_i vol[i] * P[i, j, a] - free_space[j, a]
        #              g_min[j, a] = sum_i time[i, j, a] * Q[i, j, a] - minutes[j, a]
        vol_new = np.zeros((J, 2), dtype=np.float64)
        min_used = np.zeros((J, 2), dtype=np.float64)
        for j in range(J):
            for a in (0, 1):
                m = best_mode[:, j] == a
                if np.any(m):
                    vol_new[j, a] = float(np.dot(sc.vol[m], best_P_dc[m, j]))
                    min_used[j, a] = float(np.dot(sc.pick_time[m, j, a], best_Q_dc[m, j]))
        g_vol = vol_new - free_space
        g_min = min_used - sc.minutes
        L_val = L_const - float(np.sum(np.where(best_prof > NEG_INF / 2, best_prof, 0.0)))
        return L_val, g_vol, g_min, best_P_dc, best_mode
    else:
        # Non-exclusive: flatten (J, 2) into 2*J sources directly
        JA = J * 2
        E_flat = state.zone.reshape(N, JA)
        a_flat = alpha.reshape(N, JA)
        b_flat = beta.reshape(N, JA, R)
        prof, P_flat, Q_flat = _solve_mode_exact(up_avail, E_flat, demand, a_flat, b_flat)
        P_ja = P_flat.reshape(N, J, 2)
        Q_ja = Q_flat.reshape(N, J, 2)
        vol_new = np.einsum("i,ija->ja", sc.vol, P_ja)
        min_used = np.einsum("ija,ija->ja", sc.pick_time, Q_ja)
        g_vol = vol_new - free_space
        g_min = min_used - sc.minutes
        L_val = L_const - float(prof.sum())
        return L_val, g_vol, g_min, P_ja, None


def _dispatch_unconstrained(
    sc: ArrayScenario,
    avail: np.ndarray,
    demand: np.ndarray,
    mu: np.ndarray,
    zone_holding: float = 0.06,
):
    """Exact per-SKU dispatch given fixed pre-pick stock `avail` and picking prices `mu`."""
    N, J, A, R = sc.n_skus, sc.n_dcs, 2, sc.n_regions
    avail_clean = np.where(sc.eligible, np.maximum(0.0, avail), 0.0)
    beta = (
        sc.penalty[:, None, None, None]
        + zone_holding
        - sc.pick_cost[:, :, :, None]
        - sc.outbound_cost[None, :, None, :]
        - mu[None, :, :, None] * sc.pick_time[:, :, :, None]
    )
    beta = np.where(sc.eligible[:, :, :, None], beta, NEG_INF)

    has_arc = avail_clean > TOL  # (N, J, 2)
    dual_same_dc = (has_arc.sum(axis=2) > 1).any(axis=1)
    Q = np.zeros((N, J, A, R), dtype=np.float64)

    # Compact path: at most 1 active area per DC -> compact from 2*J to J sources
    compact_mask = ~dual_same_dc
    if np.any(compact_mask):
        idx_c = np.flatnonzero(compact_mask)
        av_c = avail_clean[idx_c]
        a_col = np.argmax(av_c > TOL, axis=2)
        s_dc = np.take_along_axis(av_c, a_col[:, :, None], axis=2)[:, :, 0]
        b_dc = np.stack(
            [beta[idx_c, j, a_col[:, j], :] for j in range(J)], axis=1
        )
        d_c = demand[idx_c]
        n_src = (s_dc > TOL).sum(axis=1)
        F_dc = np.zeros((len(idx_c), J, R), dtype=np.float64)

        one_s = n_src == 1
        if np.any(one_s):
            o_loc = np.flatnonzero(one_s)
            j1 = np.argmax(s_dc[o_loc] > TOL, axis=1)
            s1 = s_dc[o_loc, j1]
            b1 = b_dc[o_loc, j1, :]
            d1 = d_c[o_loc]
            order = np.argsort(-b1, axis=1)
            b_ord = np.take_along_axis(b1, order, axis=1)
            d_ord = np.take_along_axis(d1, order, axis=1)
            cum = np.cumsum(d_ord, axis=1)
            q_ord = np.where(b_ord > 0.0, np.clip(s1[:, None] - (cum - d_ord), 0.0, d_ord), 0.0)
            q1 = np.empty_like(q_ord)
            np.put_along_axis(q1, order, q_ord, axis=1)
            F_dc[o_loc, j1, :] = q1

        multi_s = n_src >= 2
        if np.any(multi_s):
            m_loc = np.flatnonzero(multi_s)
            F_dc[m_loc] = solve_bipartite_max_weight(s_dc[m_loc], d_c[m_loc], b_dc[m_loc])

        for j in range(J):
            m1 = a_col[:, j] == 1
            Q[idx_c[~m1], j, 0, :] = F_dc[~m1, j, :]
            Q[idx_c[m1], j, 1, :] = F_dc[m1, j, :]

    if np.any(dual_same_dc):
        idx_d = np.flatnonzero(dual_same_dc)
        JA = J * A
        F_d = solve_bipartite_max_weight(
            avail_clean[idx_d].reshape(len(idx_d), JA),
            demand[idx_d],
            beta[idx_d].reshape(len(idx_d), JA, R),
        )
        Q[idx_d] = F_d.reshape(len(idx_d), J, A, R)

    prof = float(np.sum(Q * np.where(Q > 0.0, beta, 0.0)))
    min_used = np.einsum("ija,ijar->ja", sc.pick_time, Q)
    return Q, prof, min_used


def _repair_dispatch_primal(
    sc: ArrayScenario,
    avail: np.ndarray,
    demand: np.ndarray,
    Q_cand: np.ndarray,
    zone_holding: float = 0.06,
):
    """Turn a dual dispatch Q_cand into strictly feasible Q <= minutes with slack refill."""
    N, J, A, R = sc.n_skus, sc.n_dcs, 2, sc.n_regions
    Q = np.maximum(0.0, Q_cand.copy())
    min_used = np.einsum("ija,ijar->ja", sc.pick_time, Q)

    # 1. Trim overloaded (j, a) zones by ascending true net value per picking minute
    for j in range(J):
        for a in range(A):
            excess = float(min_used[j, a] - sc.minutes[j, a])
            if excess <= 1e-9:
                continue
            q_ja = Q[:, j, a, :]  # (N, R)
            nz = np.argwhere(q_ja > 1e-11)
            if len(nz) == 0:
                continue
            ii = nz[:, 0]
            rr = nz[:, 1]
            q_vals = q_ja[ii, rr]
            pt = sc.pick_time[ii, j, a]
            net_val = sc.penalty[ii] + zone_holding - sc.pick_cost[ii, j, a] - sc.outbound_cost[j, rr]
            score = net_val / np.maximum(pt, 1e-6)
            order = np.argsort(score, kind="mergesort")
            ii = ii[order]
            rr = rr[order]
            q_vals = q_vals[order]
            pt = pt[order]
            m_vals = q_vals * pt
            cum_m = np.cumsum(m_vals)
            drop_full = cum_m < excess - 1e-12
            k_full = int(np.argmin(drop_full)) if not np.all(drop_full) else len(order)
            if k_full > 0:
                Q[ii[:k_full], j, a, rr[:k_full]] = 0.0
                excess -= float(m_vals[:k_full].sum())
            if k_full < len(order) and excess > 1e-12:
                q_cut = min(float(q_vals[k_full]), excess / float(pt[k_full]) + 1e-11)
                Q[ii[k_full], j, a, rr[k_full]] = max(0.0, float(q_vals[k_full]) - q_cut)

    # 2. Refill any remaining minutes slack greedily across remaining avail & demand
    rem_avail = np.maximum(0.0, np.where(sc.eligible, avail, 0.0) - Q.sum(axis=3))
    rem_dem = np.maximum(0.0, demand - Q.sum(axis=(1, 2)))
    min_used = np.einsum("ija,ijar->ja", sc.pick_time, Q)
    rem_min = np.maximum(0.0, sc.minutes - min_used)

    if np.any(rem_min > TOL) and np.any(rem_dem > TOL) and np.any(rem_avail > TOL):
        # Process auto areas first, then manual
        for j, a in [(j, 1) for j in range(J)] + [(j, 0) for j in range(J)]:
            cap_m = float(rem_min[j, a])
            if cap_m <= TOL:
                continue
            has_s = rem_avail[:, j, a] > TOL
            if not np.any(has_s):
                continue
            for r in np.argsort(sc.outbound_cost[j]):
                r = int(r)
                if cap_m <= TOL:
                    break
                cand = has_s & (rem_dem[:, r] > TOL)
                if not np.any(cand):
                    continue
                idx = np.flatnonzero(cand)
                net_val = sc.penalty[idx] + zone_holding - sc.pick_cost[idx, j, a] - sc.outbound_cost[j, r]
                prof = net_val > TOL
                if not np.any(prof):
                    continue
                idx = idx[prof]
                pt = sc.pick_time[idx, j, a]
                order = idx[np.argsort(-(net_val[prof] / np.maximum(pt, 1e-6)), kind="mergesort")]
                want = np.minimum(rem_avail[order, j, a], rem_dem[order, r])
                mins = want * sc.pick_time[order, j, a]
                cum_m = np.cumsum(mins)
                fit = cum_m <= cap_m + TOL
                k_full = int(np.argmin(fit)) if not np.all(fit) else len(order)
                if k_full > 0:
                    sel = order[:k_full]
                    q = want[:k_full]
                    Q[sel, j, a, r] += q
                    rem_avail[sel, j, a] -= q
                    rem_dem[sel, r] -= q
                    cap_m -= float(mins[:k_full].sum())
                if k_full < len(order) and cap_m > TOL:
                    ii = int(order[k_full])
                    q_part = min(float(want[k_full]), cap_m / float(sc.pick_time[ii, j, a]))
                    if q_part > TOL:
                        Q[ii, j, a, r] += q_part
                        rem_avail[ii, j, a] -= q_part
                        rem_dem[ii, r] -= q_part
                        cap_m = max(0.0, cap_m - q_part * float(sc.pick_time[ii, j, a]))
                has_s = rem_avail[:, j, a] > TOL

    unmet = np.maximum(0.0, demand - Q.sum(axis=(1, 2)))
    return Q, unmet


def _dispatch_cost(sc: ArrayScenario, avail: np.ndarray, Q: np.ndarray, unmet: np.ndarray, zone_holding: float):
    picked_arc = Q.sum(axis=3)
    ending = np.maximum(0.0, avail - picked_arc)
    return float(
        np.einsum("ija,ija->", sc.pick_cost, picked_arc)
        + np.einsum("jr,ijar->", sc.outbound_cost, Q)
        + zone_holding * ending.sum()
        + np.einsum("i,ir->", sc.penalty, unmet)
    )


def solve_dispatch_lagrangian(
    sc: ArrayScenario,
    avail: np.ndarray,
    demand: np.ndarray,
    zone_holding: float = 0.06,
    init_mu: np.ndarray | None = None,
    max_iter: int = 25,
    mip_gap: float = 0.002,
):
    """Dualized + repaired fixed-placement dispatch on the 6 picking-minute constraints."""
    start = time.perf_counter()
    J = sc.n_dcs
    Z_const = float(zone_holding * avail.sum() + np.dot(sc.penalty, demand.sum(axis=1)))

    # Check unconstrained dispatch at mu = 0 first; if feasible, it is globally optimal!
    zero_mu = np.zeros((J, 2), dtype=np.float64)
    Q0, prof0, min0 = _dispatch_unconstrained(sc, avail, demand, zero_mu, zone_holding)
    if np.all(min0 <= sc.minutes + TOL):
        unmet0 = np.maximum(0.0, demand - Q0.sum(axis=(1, 2)))
        obj0 = _dispatch_cost(sc, avail, Q0, unmet0, zone_holding)
        return (
            Q0,
            unmet0,
            dict(
                source="lagrangian",
                termination="optimal",
                objective=obj0,
                bound=obj0,
                gap=0.0,
                iterations=1,
                seconds=time.perf_counter() - start,
            ),
            zero_mu,
        )

    # Initial feasible upper bound via repair of Q0 or fast greedy dispatch
    best_Q, best_unmet = _repair_dispatch_primal(sc, avail, demand, Q0, zone_holding)
    best_UB = _dispatch_cost(sc, avail, best_Q, best_unmet, zone_holding)
    best_LB = Z_const - prof0
    mu = np.zeros((J, 2), dtype=np.float64) if init_mu is None else np.maximum(0.0, init_mu.copy())
    best_mu = mu.copy()

    theta = 1.4
    no_imp = 0
    prev_dir = np.zeros((J, 2), dtype=np.float64)
    cap_scale = np.maximum(1.0, sc.minutes)
    iters = 0

    for it in range(max_iter):
        iters = it + 1
        Q_k, prof_k, min_k = _dispatch_unconstrained(sc, avail, demand, mu, zone_holding)
        L_k = Z_const - float(np.sum(mu * sc.minutes)) - prof_k
        g = min_k - sc.minutes

        if L_k > best_LB + 1e-9:
            best_LB = L_k
            best_mu = mu.copy()
            no_imp = 0
        else:
            no_imp += 1

        if np.all(g <= TOL):
            unmet_k = np.maximum(0.0, demand - Q_k.sum(axis=(1, 2)))
            obj_k = _dispatch_cost(sc, avail, Q_k, unmet_k, zone_holding)
            if obj_k < best_UB:
                best_UB, best_Q, best_unmet = obj_k, Q_k, unmet_k
        elif it % 5 == 0 or it == max_iter - 1:
            Qr, ur = _repair_dispatch_primal(sc, avail, demand, Q_k, zone_holding)
            obj_r = _dispatch_cost(sc, avail, Qr, ur, zone_holding)
            if obj_r < best_UB:
                best_UB, best_Q, best_unmet = obj_r, Qr, ur

        gap = max(0.0, best_UB - best_LB) / max(1.0, abs(best_UB))
        if gap <= mip_gap:
            break

        # Preconditioned deflected Polyak subgradient update
        r = g / cap_scale
        dot = float(np.sum(r * prev_dir))
        if dot < 0.0:
            norm_prev = float(np.sum(prev_dir * prev_dir))
            gamma = -1.3 * dot / max(1e-12, norm_prev)
            d = r + gamma * prev_dir
        else:
            d = r
        prev_dir = d
        denom = float(np.sum(d * d))
        if denom <= 1e-16:
            break
        step = theta * max(0.0, best_UB - L_k) / denom
        mu = np.maximum(0.0, mu + step * (d / cap_scale))

        if no_imp >= 5:
            theta *= 0.6
            no_imp = 0
            if theta < 1e-3:
                break

    # Final repair at best_mu if different from last evaluated mu
    Q_b, _, _ = _dispatch_unconstrained(sc, avail, demand, best_mu, zone_holding)
    Qr, ur = _repair_dispatch_primal(sc, avail, demand, Q_b, zone_holding)
    obj_r = _dispatch_cost(sc, avail, Qr, ur, zone_holding)
    if obj_r < best_UB:
        best_UB, best_Q, best_unmet = obj_r, Qr, ur

    gap = max(0.0, best_UB - best_LB) / max(1.0, abs(best_UB))
    diag = dict(
        source="lagrangian",
        termination="optimal" if gap <= mip_gap + 1e-6 else "max_iter",
        objective=best_UB,
        bound=best_LB,
        gap=gap,
        iterations=iters,
        seconds=time.perf_counter() - start,
    )
    return best_Q, best_unmet, diag, best_mu


def _repair_placement_primal(
    sc: ArrayScenario,
    state: ArrayState,
    arrivals: np.ndarray,
    demand: np.ndarray,
    P_dual: np.ndarray,
    mode: np.ndarray | None,
    lam_vol: np.ndarray,
    lam_min: np.ndarray,
    exclusive: bool = True,
    zone_holding: float = 0.06,
    upstream_holding: float = 0.02,
    dispatch_iters: int = 12,
):
    """Recover a 100% strictly feasible integer ArrayPlan from dual placement proposal."""
    N, J, A = sc.n_skus, sc.n_dcs, 2
    up_avail = state.upstream + arrivals
    total_cartons_avail = np.floor((up_avail + TOL) / sc.carton).astype(np.int64)
    has_stock = state.zone > TOL

    tot_dem = np.maximum(1e-9, demand.sum(axis=1))
    out_weighted = (demand @ sc.outbound_cost.T) / tot_dem[:, None]

    # 1. Map continuous P_dual -> whole cartons via floor, recording dual-assigned
    #    fractional remainders per (i, j, a) so Pass 3a completes them at their OWN DC/area.
    K = np.zeros((N, J, A), dtype=np.int64)
    frac_ja = np.zeros((N, J, A), dtype=np.float64)
    if mode is not None:
        K_dc = np.floor((P_dual + 1e-9) / sc.carton[:, None]).astype(np.int64)
        f_dc = np.maximum(0.0, P_dual - K_dc * sc.carton[:, None])
        for j in range(J):
            for a in (0, 1):
                m = (mode[:, j] == a) & sc.eligible[:, j, a] & ((not exclusive) | ~has_stock[:, j, 1 - a])
                K[m, j, a] = K_dc[m, j]
                frac_ja[m, j, a] = f_dc[m, j]
    else:
        K = np.floor((P_dual + 1e-9) / sc.carton[:, None, None]).astype(np.int64)
        K = np.where(sc.eligible, K, 0)
        frac_ja = np.where(sc.eligible, np.maximum(0.0, P_dual - K * sc.carton[:, None, None]), 0.0)
        over = K.sum(axis=(1, 2)) > total_cartons_avail
        if np.any(over):
            rem = total_cartons_avail[over].copy()
            for j in range(J):
                for a in (1, 0):
                    take = np.minimum(K[over, j, a], rem)
                    K[over, j, a] = take
                    rem -= take

    # 2. Enforce pre-pick storage capacity strictly by dropping lowest value-per-volume cartons
    placed = K.astype(np.float64) * sc.carton[:, None, None]
    vol_used = np.einsum("i,ija->ja", sc.vol, state.zone + placed)
    for j in range(J):
        for a in range(A):
            excess = float(vol_used[j, a] - sc.space[j, a])
            if excess <= 1e-9:
                continue
            idx = np.flatnonzero(K[:, j, a] > 0)
            if len(idx) == 0:
                continue
            net_unit = (
                sc.penalty[idx]
                + zone_holding
                - sc.pick_cost[idx, j, a]
                - out_weighted[idx, j]
                - lam_min[j, a] * sc.pick_time[idx, j, a]
                - sc.inbound_cost[idx, j]
                - (zone_holding - upstream_holding)
            )
            score = net_unit / sc.vol[idx]
            order = np.argsort(score, kind="mergesort")
            idx = idx[order]
            k_vals = K[idx, j, a]
            c_vol = sc.carton[idx] * sc.vol[idx]
            tot_v = k_vals * c_vol
            cum_v = np.cumsum(tot_v)
            drop_all = cum_v < excess - 1e-12
            k_full = int(np.argmin(drop_all)) if not np.all(drop_all) else len(idx)
            if k_full > 0:
                K[idx[:k_full], j, a] = 0
                excess -= float(tot_v[:k_full].sum())
            if k_full < len(idx) and excess > 1e-12:
                ii = int(idx[k_full])
                n_drop = min(int(k_vals[k_full]), int(math.ceil((excess - 1e-12) / float(c_vol[k_full]))))
                K[ii, j, a] = max(0, int(k_vals[k_full]) - n_drop)

    # 3. Capacity-aware, DC-respecting slack fill:
    #    Pass 3a: Complete dual-assigned fractional cartons at their OWN (j, a) ranked by
    #             net dollar gain per unit carton volume (never letting DC 0 steal DC 2 SKUs).
    #    Pass 3b: Route any remaining unfulfilled SKU demand to its SINGLE best available (j, a)
    #             with free storage slack (ranked by net value per volume).
    placed = K.astype(np.float64) * sc.carton[:, None, None]
    vol_used = np.einsum("i,ija->ja", sc.vol, state.zone + placed)
    rem_vol = np.maximum(0.0, sc.space - vol_used)
    rem_c = np.maximum(0, total_cartons_avail - K.sum(axis=(1, 2)))
    rem_need = np.maximum(0.0, demand.sum(axis=1) - (state.zone + placed).sum(axis=(1, 2)))

    # Pass 3a: Own-zone fractional completion
    for j in range(J):
        for a in (1, 0):
            cap_v = float(rem_vol[j, a])
            if cap_v <= TOL:
                continue
            opp_used = has_stock[:, j, 1 - a] | (K[:, j, 1 - a] > 0)
            cand = (
                (frac_ja[:, j, a] > TOL)
                & sc.eligible[:, j, a]
                & ((not exclusive) | ~opp_used)
                & (rem_c > 0)
                & (rem_need > TOL)
            )
            if not np.any(cand):
                continue
            idx = np.flatnonzero(cand)
            useful = np.minimum(frac_ja[idx, j, a], rem_need[idx])
            marg_pick = (
                sc.penalty[idx]
                + zone_holding
                - sc.pick_cost[idx, j, a]
                - out_weighted[idx, j]
                - lam_min[j, a] * sc.pick_time[idx, j, a]
            )
            unit_in = sc.inbound_cost[idx, j] + (zone_holding - upstream_holding)
            gain_1c = useful * marg_pick - sc.carton[idx] * unit_in
            prof = gain_1c > TOL
            if not np.any(prof):
                continue
            idx = idx[prof]
            score = gain_1c[prof] / (sc.carton[idx] * sc.vol[idx])
            order = idx[np.argsort(-score, kind="mergesort")]
            c_vol = sc.carton[order] * sc.vol[order]
            cum_v = np.cumsum(c_vol)
            fit = cum_v <= cap_v + TOL
            k_full = int(np.argmin(fit)) if not np.all(fit) else len(order)
            if k_full > 0:
                sel = order[:k_full]
                K[sel, j, a] += 1
                rem_c[sel] -= 1
                rem_need[sel] = np.maximum(0.0, rem_need[sel] - sc.carton[sel])
                cap_v -= float(c_vol[:k_full].sum())
            for pos in range(k_full, min(len(order), k_full + 64)):
                if cap_v <= TOL:
                    break
                ii = int(order[pos])
                cv = float(c_vol[pos])
                if cv <= cap_v + TOL:
                    K[ii, j, a] += 1
                    rem_c[ii] -= 1
                    rem_need[ii] = max(0.0, float(rem_need[ii]) - float(sc.carton[ii]))
                    cap_v -= cv
            rem_vol[j, a] = max(0.0, cap_v)

    # Pass 3b: Route any leftover unserved demand to each SKU's best available (j*, a*) with slack
    #          Loop up to J*A+2 rounds so SKUs spill cleanly past nearly-full zones into slack zones.
    for _round in range(J * A + 2):
        if not (np.any(rem_vol > TOL) and np.any(rem_c > 0) and np.any(rem_need > TOL)):
            break
        need_idx = np.flatnonzero((rem_c > 0) & (rem_need > TOL))
        if len(need_idx) == 0:
            break
        best_score = np.full(len(need_idx), NEG_INF, dtype=np.float64)
        best_ja = np.full(len(need_idx), -1, dtype=np.int32)
        best_want = np.zeros(len(need_idx), dtype=np.int64)
        c_n = sc.carton[need_idx]
        v_n = sc.vol[need_idx]
        rc_n = rem_c[need_idx]
        rn_n = rem_need[need_idx]
        for j in range(J):
            for a in (1, 0):
                if rem_vol[j, a] <= TOL:
                    continue
                opp_used = has_stock[need_idx, j, 1 - a] | (K[need_idx, j, 1 - a] > 0)
                ok = sc.eligible[need_idx, j, a] & ((not exclusive) | ~opp_used)
                if not np.any(ok):
                    continue
                # Only offer zone (j, a) to SKUs whose single carton actually fits in remaining volume!
                ok &= (c_n * v_n) <= (rem_vol[j, a] + TOL)
                if not np.any(ok):
                    continue
                marg_pick = (
                    sc.penalty[need_idx]
                    + zone_holding
                    - sc.pick_cost[need_idx, j, a]
                    - out_weighted[need_idx, j]
                    - lam_min[j, a] * sc.pick_time[need_idx, j, a]
                )
                unit_in = sc.inbound_cost[need_idx, j] + (zone_holding - upstream_holding)
                full_c = np.minimum(rc_n, np.floor((rn_n + TOL) / c_n).astype(np.int64))
                rem_after_full = np.maximum(0.0, rn_n - full_c * c_n)
                add_part = (
                    (full_c < rc_n)
                    & (rem_after_full > TOL)
                    & (rem_after_full * marg_pick > c_n * unit_in)
                )
                want = full_c + add_part.astype(np.int64)
                units_used = np.minimum(rn_n, want * c_n)
                gain = units_used * marg_pick - (want * c_n) * unit_in
                sc_ja = np.where(ok & (want > 0) & (gain > TOL), gain / np.maximum(1e-9, want * c_n * v_n), NEG_INF)
                better = sc_ja > best_score
                best_score = np.where(better, sc_ja, best_score)
                best_ja = np.where(better, j * 2 + a, best_ja)
                best_want = np.where(better, want, best_want)

        placed_any = False
        for j in range(J):
            for a in (1, 0):
                cap_v = float(rem_vol[j, a])
                if cap_v <= TOL:
                    continue
                loc = np.flatnonzero(best_ja == (j * 2 + a))
                if len(loc) == 0:
                    continue
                order_loc = loc[np.argsort(-best_score[loc], kind="mergesort")]
                skus = need_idx[order_loc]
                wc = best_want[order_loc]
                c_vol = sc.carton[skus] * sc.vol[skus]
                req_v = wc * c_vol
                cum_v = np.cumsum(req_v)
                fit = cum_v <= cap_v + TOL
                k_full = int(np.argmin(fit)) if not np.all(fit) else len(skus)
                if k_full > 0:
                    sel = skus[:k_full]
                    add_c = wc[:k_full]
                    K[sel, j, a] += add_c
                    rem_c[sel] -= add_c
                    rem_need[sel] = np.maximum(0.0, rem_need[sel] - add_c * sc.carton[sel])
                    cap_v -= float(req_v[:k_full].sum())
                    placed_any = True
                for pos in range(k_full, min(len(skus), k_full + 64)):
                    if cap_v <= TOL:
                        break
                    ii = int(skus[pos])
                    cv = float(c_vol[pos])
                    n_add = min(int(wc[pos]), int(math.floor((cap_v + TOL) / cv)))
                    if n_add > 0:
                        K[ii, j, a] += n_add
                        rem_c[ii] -= n_add
                        rem_need[ii] = max(0.0, float(rem_need[ii]) - n_add * float(sc.carton[ii]))
                        cap_v -= n_add * cv
                        placed_any = True
                rem_vol[j, a] = max(0.0, cap_v)
        if not placed_any:
            break

    # Pass 3c: Exclusivity-aware demotion (when exclusive=True, a SKU with remaining shortage
    #          that placed cartons in a saturated auto zone can shift its cartons to manual at
    #          the same DC + add needed cartons if manual has free storage and net gain > 0).
    if exclusive and np.any(rem_c > 0) and np.any(rem_need > TOL):
        for j in range(J):
            cap_man = float(rem_vol[j, 0])
            if cap_man <= TOL:
                continue
            cand = (
                (rem_c > 0)
                & (rem_need > TOL)
                & (K[:, j, 1] > 0)
                & (~has_stock[:, j, 1])
                & sc.eligible[:, j, 0]
            )
            if not np.any(cand):
                continue
            idx = np.flatnonzero(cand)
            add_c = np.minimum(rem_c[idx], np.ceil(rem_need[idx] / sc.carton[idx]).astype(np.int64))
            tot_c = K[idx, j, 1] + add_c
            need_v = tot_c * sc.carton[idx] * sc.vol[idx]
            # Net dollar benefit = shortage saved - extra manual pick cost on existing cartons - new carton inbound
            units_saved = np.minimum(rem_need[idx], add_c * sc.carton[idx])
            extra_pick = (K[idx, j, 1] * sc.carton[idx]) * np.maximum(0.0, sc.pick_cost[idx, j, 0] - sc.pick_cost[idx, j, 1])
            marg_man = (
                sc.penalty[idx]
                + zone_holding
                - sc.pick_cost[idx, j, 0]
                - out_weighted[idx, j]
                - lam_min[j, 0] * sc.pick_time[idx, j, 0]
            )
            unit_in = sc.inbound_cost[idx, j] + (zone_holding - upstream_holding)
            net_gain = units_saved * marg_man - (add_c * sc.carton[idx]) * unit_in - extra_pick
            prof = (net_gain > TOL) & (need_v <= cap_man + TOL)
            if not np.any(prof):
                continue
            idx = idx[prof]
            add_c = add_c[prof]
            tot_c = tot_c[prof]
            need_v = need_v[prof]
            score = net_gain[prof] / np.maximum(1e-9, need_v)
            order = np.argsort(-score, kind="mergesort")
            idx = idx[order]
            add_c = add_c[order]
            tot_c = tot_c[order]
            need_v = need_v[order]
            cum_v = np.cumsum(need_v)
            fit = cum_v <= cap_man + TOL
            k_full = int(np.argmin(fit)) if not np.all(fit) else len(idx)
            if k_full > 0:
                sel = idx[:k_full]
                ac = add_c[:k_full]
                tc = tot_c[:k_full]
                freed_auto = float(np.sum(K[sel, j, 1] * sc.carton[sel] * sc.vol[sel]))
                K[sel, j, 1] = 0
                K[sel, j, 0] += tc
                rem_c[sel] -= ac
                rem_need[sel] = np.maximum(0.0, rem_need[sel] - ac * sc.carton[sel])
                cap_man -= float(need_v[:k_full].sum())
                rem_vol[j, 0] = max(0.0, cap_man)
                rem_vol[j, 1] += freed_auto

        # If Pass 3c freed auto volume, allow remaining locked SKUs one final quick Pass 3a fill
        for j in range(J):
            cap_v = float(rem_vol[j, 1])
            if cap_v <= TOL:
                continue
            opp_used = has_stock[:, j, 0] | (K[:, j, 0] > 0)
            cand = (
                sc.eligible[:, j, 1]
                & (~opp_used)
                & (rem_c > 0)
                & (rem_need > TOL)
            )
            if not np.any(cand):
                continue
            idx = np.flatnonzero(cand)
            useful = np.minimum(rem_need[idx], sc.carton[idx])
            marg_pick = (
                sc.penalty[idx]
                + zone_holding
                - sc.pick_cost[idx, j, 1]
                - out_weighted[idx, j]
                - lam_min[j, 1] * sc.pick_time[idx, j, 1]
            )
            unit_in = sc.inbound_cost[idx, j] + (zone_holding - upstream_holding)
            gain_1c = useful * marg_pick - sc.carton[idx] * unit_in
            prof = gain_1c > TOL
            if not np.any(prof):
                continue
            idx = idx[prof]
            score = gain_1c[prof] / (sc.carton[idx] * sc.vol[idx])
            order = idx[np.argsort(-score, kind="mergesort")]
            c_vol = sc.carton[order] * sc.vol[order]
            cum_v = np.cumsum(c_vol)
            fit = cum_v <= cap_v + TOL
            k_full = int(np.argmin(fit)) if not np.all(fit) else len(order)
            if k_full > 0:
                sel = order[:k_full]
                K[sel, j, 1] += 1
                rem_c[sel] -= 1
                rem_need[sel] = np.maximum(0.0, rem_need[sel] - sc.carton[sel])
                cap_v -= float(c_vol[:k_full].sum())
            rem_vol[j, 1] = max(0.0, cap_v)

    placed = K.astype(np.float64) * sc.carton[:, None, None]
    avail = state.zone + placed
    if dispatch_iters <= 0:
        Q_cand, _, min_cand = _dispatch_unconstrained(sc, avail, demand, lam_min, zone_holding)
        if np.all(min_cand <= sc.minutes + TOL):
            Q = Q_cand
            unmet = np.maximum(0.0, demand - Q.sum(axis=(1, 2)))
        else:
            Q, unmet = _repair_dispatch_primal(sc, avail, demand, Q_cand, zone_holding)
    else:
        Q, unmet, _, _ = solve_dispatch_lagrangian(
            sc,
            avail,
            demand,
            zone_holding=zone_holding,
            init_mu=lam_min,
            max_iter=dispatch_iters,
            mip_gap=0.005,
        )
    plan = ArrayPlan(cartons=K, placed=placed, picked=Q, unmet=unmet)
    _, met, _, _ = transition_array(
        sc, state, arrivals, demand, plan,
        exclusive=exclusive,
        zone_holding=zone_holding,
        upstream_holding=upstream_holding,
    )
    return plan, float(met["objective"])


def solve_week_lagrangian(
    sc: ArrayScenario,
    state: ArrayState,
    arrivals: np.ndarray,
    demand: np.ndarray,
    exclusive: bool = True,
    zone_holding: float = 0.06,
    upstream_holding: float = 0.02,
    mip_gap: float = 0.02,
    max_iter: int = 50,
    time_limit: float = 30.0,
    init_lam: tuple[np.ndarray, np.ndarray] | None = None,
):
    """Solve one planning week via Lagrangian decomposition + deflected Polyak subgradient.

    Returns (best_plan, diagnostics_dict, (best_lam_vol, best_lam_min)).
    """
    start = time.perf_counter()
    J = sc.n_dcs

    # Initial guaranteed-feasible baseline incumbent
    best_plan = _greedy_place_and_dispatch(sc, state, arrivals, demand, exclusive=exclusive, manual_only=False)
    _, base_met, _, _ = transition_array(
        sc, state, arrivals, demand, best_plan,
        exclusive=exclusive, zone_holding=zone_holding, upstream_holding=upstream_holding,
    )
    base_obj = float(base_met["objective"])
    best_UB = base_obj

    if init_lam is None:
        lam_vol = np.zeros((J, 2), dtype=np.float64)
        lam_min = np.zeros((J, 2), dtype=np.float64)
    else:
        lam_vol = np.maximum(0.0, init_lam[0].copy())
        lam_min = np.maximum(0.0, init_lam[1].copy())

    best_LB = -1e30
    best_lam = (lam_vol.copy(), lam_min.copy())
    best_dual_pair = None  # (P_dual, mode) at best_LB
    P_bar = np.zeros((sc.n_skus, J, 2), dtype=np.float64)
    has_bar = False
    has_stock = state.zone > TOL

    def _bar_to_exclusive_proposal(p_bar_arr):
        if not exclusive:
            return p_bar_arr, None
        p0 = np.where(sc.eligible[:, :, 0] & ~has_stock[:, :, 1], p_bar_arr[:, :, 0], -1.0)
        p1 = np.where(sc.eligible[:, :, 1] & ~has_stock[:, :, 0], p_bar_arr[:, :, 1], -1.0)
        m_bar = np.where(p1 > p0, 1, 0).astype(np.int8)
        m_bar = np.where(has_stock[:, :, 0], 0, np.where(has_stock[:, :, 1], 1, m_bar))
        return p_bar_arr.sum(axis=2), m_bar

    vol_scale = np.maximum(1.0, sc.space)
    min_scale = np.maximum(1.0, sc.minutes)
    prev_dir = np.zeros(4 * J, dtype=np.float64)
    theta = 1.6
    no_imp = 0
    iters = 0
    termination = "max_iter"

    for it in range(max_iter):
        if it > 0 and (time.perf_counter() - start) >= time_limit:
            termination = "maxTimeLimit"
            break
        iters = it + 1

        L_k, g_vol, g_min, P_k, mode_k = evaluate_lagrangian_dual(
            sc, state, arrivals, demand, lam_vol, lam_min,
            exclusive=exclusive, zone_holding=zone_holding, upstream_holding=upstream_holding,
        )

        improved_lb = L_k > best_LB + 1e-9
        if improved_lb:
            best_LB = L_k
            best_lam = (lam_vol.copy(), lam_min.copy())
            best_dual_pair = (P_k, mode_k)
            no_imp = 0
        else:
            no_imp += 1

        w_bar = 1.0 if not has_bar else (0.25 if improved_lb else 0.08)
        has_bar = True
        P_bar *= (1.0 - w_bar)
        if mode_k is not None:
            for j in range(J):
                m1 = mode_k[:, j] == 1
                P_bar[~m1, j, 0] += w_bar * P_k[~m1, j]
                P_bar[m1, j, 1] += w_bar * P_k[m1, j]
        else:
            P_bar += w_bar * P_k

        # Periodically recover strictly feasible integer plans using fast 1-shot dispatch
        if it in (0, 8, 18, 30, 44) or it == max_iter - 1 or (np.all(g_vol <= TOL) and np.all(g_min <= TOL)):
            cand_plan, cand_obj = _repair_placement_primal(
                sc, state, arrivals, demand, P_k, mode_k, lam_vol, lam_min,
                exclusive=exclusive, zone_holding=zone_holding, upstream_holding=upstream_holding,
                dispatch_iters=0,
            )
            if cand_obj < best_UB - 1e-9:
                best_UB = cand_obj
                best_plan = cand_plan
            if it >= 8:
                Pb_dc, mb = _bar_to_exclusive_proposal(P_bar)
                bar_plan, bar_obj = _repair_placement_primal(
                    sc, state, arrivals, demand, Pb_dc, mb, best_lam[0], best_lam[1],
                    exclusive=exclusive, zone_holding=zone_holding, upstream_holding=upstream_holding,
                    dispatch_iters=0,
                )
                if bar_obj < best_UB - 1e-9:
                    best_UB = bar_obj
                    best_plan = bar_plan

        gap = max(0.0, best_UB - best_LB) / max(1.0, abs(best_UB))
        if gap <= mip_gap:
            termination = "optimal"
            break

        # Scale-invariant deflected Polyak subgradient step
        r_vec = np.concatenate([(g_vol / vol_scale).ravel(), (g_min / min_scale).ravel()])
        dot = float(np.dot(r_vec, prev_dir))
        if dot < 0.0:
            norm_prev = float(np.dot(prev_dir, prev_dir))
            gamma = -1.3 * dot / max(1e-12, norm_prev)
            d_vec = r_vec + gamma * prev_dir
        else:
            d_vec = r_vec
        prev_dir = d_vec
        denom = float(np.dot(d_vec, d_vec))
        if denom <= 1e-16:
            termination = "optimal"
            break

        step = theta * max(0.0, best_UB - L_k) / denom
        dv = (d_vec[: 2 * J].reshape(J, 2)) / vol_scale
        dm = (d_vec[2 * J :].reshape(J, 2)) / min_scale
        lam_vol = np.maximum(0.0, lam_vol + step * dv)
        lam_min = np.maximum(0.0, lam_min + step * dm)

        if no_imp >= 6:
            theta *= 0.6
            no_imp = 0
            if theta < 1e-3:
                termination = "converged"
                break

    # Final high-accuracy primal repair from both best_lam and Volume primal average P_bar
    for pair in (
        best_dual_pair,
        _bar_to_exclusive_proposal(P_bar) if has_bar else None,
    ):
        if pair is None:
            continue
        cand_plan, cand_obj = _repair_placement_primal(
            sc, state, arrivals, demand,
            pair[0], pair[1],
            best_lam[0], best_lam[1],
            exclusive=exclusive, zone_holding=zone_holding, upstream_holding=upstream_holding,
            dispatch_iters=12,
        )
        if cand_obj < best_UB - 1e-9:
            best_UB = cand_obj
            best_plan = cand_plan

    gap = max(0.0, best_UB - best_LB) / max(1.0, abs(best_UB))
    if gap <= mip_gap:
        termination = "optimal"

    diag = dict(
        source="lagrangian" if best_UB < base_obj - 1e-9 else "greedy",
        termination=termination,
        objective=best_UB,
        bound=best_LB,
        gap=gap,
        iterations=iters,
        seconds=time.perf_counter() - start,
        heuristic_objective=base_obj,
    )
    return best_plan, diag, best_lam


def simulate_array(
    sc: ArrayScenario,
    method: str = "L04_lagrangian_network",
    exclusive: bool = True,
    zone_holding: float = 0.06,
    upstream_holding: float = 0.02,
    mip_gap: float = 0.02,
    max_iter: int = 50,
    time_limit: float = 30.0,
    progress=None,
):
    """Rolling-origin multi-week replay at scale (up to 200k+ SKUs) with strict separation
    between forecast-based placement planning and actual-demand dispatch.
    """
    state = sc.initial
    weekly_rows = []
    diag_rows = []
    util_rows = []
    warm_lam = None
    warm_disp_mu = None

    for week in range(1, sc.weeks + 1):
        arr = sc.arrivals[week - 1]
        fcst = sc.forecast(week, week)
        act = sc.actual[week - 1]

        # 1. Planning stage (forecast only; no access to realized demand)
        if method == "S01_manual":
            t0 = time.perf_counter()
            plan = _greedy_place_and_dispatch(sc, state, arr, fcst, exclusive=exclusive, manual_only=True)
            p_diag = dict(
                source="manual",
                termination="heuristic",
                objective=float("nan"),
                bound=None,
                gap=None,
                iterations=0,
                seconds=time.perf_counter() - t0,
                heuristic_objective=None,
            )
        elif method == "S02_greedy":
            t0 = time.perf_counter()
            plan = _greedy_place_and_dispatch(sc, state, arr, fcst, exclusive=exclusive, manual_only=False)
            p_diag = dict(
                source="greedy",
                termination="heuristic",
                objective=float("nan"),
                bound=None,
                gap=None,
                iterations=0,
                seconds=time.perf_counter() - t0,
                heuristic_objective=None,
            )
        elif method == "L04_lagrangian_network":
            plan, p_diag, warm_lam = solve_week_lagrangian(
                sc, state, arr, fcst,
                exclusive=exclusive,
                zone_holding=zone_holding,
                upstream_holding=upstream_holding,
                mip_gap=mip_gap,
                max_iter=max_iter,
                time_limit=time_limit,
                init_lam=warm_lam,
            )
        else:
            raise ValueError(f"Unknown large-scale method: {method}")

        # 2. Execution stage: fix committed integer placement, observe actual demand, dispatch
        avail = state.zone + plan.placed
        init_mu = warm_lam[1] if warm_lam is not None else warm_disp_mu
        Q_exec, unmet_exec, d_diag, warm_disp_mu = solve_dispatch_lagrangian(
            sc, avail, act, zone_holding=zone_holding, init_mu=init_mu, max_iter=25, mip_gap=0.002
        )
        exec_plan = ArrayPlan(cartons=plan.cartons, placed=plan.placed, picked=Q_exec, unmet=unmet_exec)
        next_state, met, vol_used, min_used = transition_array(
            sc, state, arr, act, exec_plan,
            exclusive=exclusive, zone_holding=zone_holding, upstream_holding=upstream_holding,
        )

        weekly_rows.append(
            dict(
                method=method,
                week=week,
                horizon=1,
                forecast_demand=float(fcst.sum()),
                **met,
            )
        )
        diag_rows.append(dict(method=method, week=week, stage="planning", **p_diag))
        diag_rows.append(dict(method=method, week=week, stage="dispatch", **d_diag))
        for j, dc_id in enumerate(sc.dc_ids):
            for a, area_name in enumerate(AREA_NAMES):
                util_rows.append(
                    dict(
                        method=method,
                        week=week,
                        dc=dc_id,
                        area=area_name,
                        volume_used=float(vol_used[j, a]),
                        volume_capacity=float(sc.space[j, a]),
                        minutes_used=float(min_used[j, a]),
                        minute_capacity=float(sc.minutes[j, a]),
                    )
                )
        state = next_state
        if progress is not None:
            progress(method, week, sc.weeks)

    weekly_df = pd.DataFrame(weekly_rows)
    diag_df = pd.DataFrame(diag_rows)
    util_df = pd.DataFrame(util_rows)

    plan_d = diag_df[diag_df["stage"] == "planning"]
    finite_gaps = plan_d["gap"].dropna()
    auto_u = util_df[util_df["area"] == "auto"]
    auto_util = float(auto_u["minutes_used"].sum() / max(1e-9, auto_u["minute_capacity"].sum()))

    total_dem = float(weekly_df["demand"].sum())
    total_ful = float(weekly_df["fulfilled"].sum())
    total_dir = float(weekly_df["direct_cost"].sum())
    comp_row = dict(
        method=method,
        objective=float(weekly_df["objective"].sum()),
        direct_cost=total_dir,
        inbound_cost=float(weekly_df["inbound_cost"].sum()),
        picking_cost=float(weekly_df["picking_cost"].sum()),
        outbound_cost=float(weekly_df["outbound_cost"].sum()),
        holding_cost=float(weekly_df["holding_cost"].sum()),
        shortage_cost=float(weekly_df["shortage_cost"].sum()),
        demand=total_dem,
        fulfilled=total_ful,
        unmet=float(weekly_df["unmet"].sum()),
        placed=float(weekly_df["placed"].sum()),
        fill_rate=total_ful / total_dem if total_dem > 0 else 1.0,
        upstream_end=float(weekly_df.iloc[-1]["upstream_end"]),
        zone_end=float(weekly_df.iloc[-1]["zone_end"]),
        planning_seconds=float(plan_d["seconds"].sum()),
        mean_planning_gap=float(finite_gaps.mean()) if len(finite_gaps) else float("nan"),
        heuristic_weeks=int((plan_d["source"] != "lagrangian").sum()),
        cost_per_fulfilled=total_dir / total_ful if total_ful > 0 else float("nan"),
        auto_utilization=auto_util,
    )
    return dict(
        comparison=pd.DataFrame([comp_row]),
        weekly=weekly_df,
        utilization=util_df,
        solver_diagnostics=diag_df,
    )
