# Mathematical formulation

The model determines inventory placement across distribution centers (DCs) and manual or automated picking areas, and regional demand fulfillment over a multi-period horizon. The problem is a mixed-integer linear program (MILP): new placements are whole cartons, area authorization is binary, and fulfillment is a continuous planning approximation.

## Sets and parameters

| Index | Meaning |
|---|---|
| $i\in I$ | SKU |
| $j\in J$ | Distribution center |
| $a\in\mathcal A$ | Picking area |
| $r\in R$ | Destination region |
| $t\in T$ | Planning week |

| Parameter | Description | Unit |
|---|---|---|
| $d_{irt}$ | Forecast regional demand | Units/week |
| $A_{it}$ | Scheduled upstream replenishment | Units |
| $B_{i0}, E_{ija0}$ | Initial upstream and DC-area inventory | Units |
| $c_i$ | Carton size | Units/carton |
| $v_i$ | Storage volume per unit | Volume/unit |
| $S_{ja}$ | Area storage capacity | Volume |
| $p_{ija}$ | Picking time per unit | Minutes/unit |
| $M_{ja}$ | Weekly picking capacity | Minutes/week |
| $g_{ija}$ | SKU eligibility for a DC/area | Binary |
| $C^{in}_{ij}$ | Inbound placement cost | $/unit |
| $C^{pick}_{ija}$ | Picking cost | $/unit |
| $C^{out}_{jr}$ | Outbound transportation cost | $/unit |
| $h^B,h^E$ | Upstream and DC inventory holding cost | $/unit/week |
| $\pi_i$ | Unmet-demand penalty | $/unit |

Demand is forecast at SKU–region–week level. Neither DC allocation nor picking-area assignment is specified by the forecast.

## Decision variables

| Variable | Description | Domain |
|---|---|---|
| $K_{ijat}$ | New cartons placed at DC $j$, area $a$ | Nonnegative integer |
| $Q_{ijart}$ | Units fulfilled to region $r$ | Nonnegative continuous |
| $E_{ijat}$ | Ending DC-area inventory | Nonnegative continuous |
| $B_{it}$ | Ending upstream inventory | Nonnegative continuous |
| $U_{irt}$ | Unmet regional demand | Nonnegative continuous |
| $Y_{ijat}$ | Authorized area use (when exclusivity enabled) | Binary |

New placed units equal $c_i K_{ijat}$. Existing inventory may remain in a zone after fulfillment.

## Objective function

Minimize total modeled logistics cost and shortage penalty over the planning horizon:

$$
\begin{aligned}
\min Z ={}&
\sum_{i,j,a,t} C^{in}_{ij}c_iK_{ijat}\\
&+\sum_{i,j,a,r,t}(C^{pick}_{ija}+C^{out}_{jr})Q_{ijart}\\
&+\sum_{i,t}h^B B_{it}+\sum_{i,j,a,t}h^E E_{ijat}\\
&+\sum_{i,r,t}\pi_i U_{irt}.
\end{aligned}
$$

The first term charges only new placements; the second charges picking and shipping for fulfilled units. The third accounts for ending inventory at both levels, and the last assigns an economic penalty to lost demand.

## Constraints

**1. Upstream inventory balance**

$$
B_{it}=B_{i,t-1}+A_{it}-\sum_{j,a}c_iK_{ijat}
\qquad \forall i,t
$$

Allocation across all DCs cannot exceed shared available stock plus scheduled receipts. Unallocated inventory carries forward.

**2. DC-area inventory balance**

$$
E_{ijat}=E_{ija,t-1}+c_iK_{ijat}-\sum_r Q_{ijart}
\qquad \forall i,j,a,t
$$

Opening stock plus new placements minus fulfillment equals ending stock. Nonnegative ending stock prevents picking unavailable inventory.

**3. Regional demand balance**

$$
\sum_{j,a}Q_{ijart}+U_{irt}=d_{irt}
\qquad \forall i,r,t
$$

Demand is served by any eligible DC/area or recorded as unmet. Shortages are lost demand, not backorders.

**4. Pre-pick storage capacity**

$$
\sum_i v_i(E_{ija,t-1}+c_iK_{ijat})\le S_{ja}
\qquad \forall j,a,t
$$

Opening and newly placed inventory must fit physically *before* picking creates free storage.

**5. Picking throughput capacity**

$$
\sum_{i,r}p_{ija}Q_{ijart}\le M_{ja}
\qquad \forall j,a,t
$$

Processing time cannot exceed weekly throughput capacity. Storage and throughput are independent limits.

**6. Eligibility**

Ineligible SKU–DC–area combinations ($g_{ija}=0$) are omitted from the Pyomo variable sets; stock and fulfillment on these arcs are prohibited.

**7. Area authorization and exclusivity (optional)**

$$
E_{ija,t-1}+c_iK_{ijat}\le M^{\text{pre}}_{ijat}Y_{ijat}
\qquad \forall (i,j)\text{ dual-eligible},\; a\in\mathcal A,\; t
$$

$$
\sum_{a\in\mathcal A} Y_{ijat}\le 1
\qquad \forall (i,j)\text{ dual-eligible},\; t
$$

where $M^{\text{pre}}_{ijat}$ is a tightened per-arc, per-period upper bound on pre-pick stock rather than the loose zone-wide capacity $S_{ja}/v_i$. Specifically, the implementation bounds new placements $K_{ijat} \le K^{\text{ub}}_{ijat}$ and pre-pick stock $M^{\text{pre}}_{ijat}$ using the tightest valid limit across:

- Zone storage capacity $S_{ja}/v_i$.
- Cumulative available upstream supply $B_{i0} + \sum_{s \le t} A_{is}$ and (for area-only policies) cumulative rule placement ceilings.
- Remaining horizon demand and picking throughput $\min\!\big(\sum_{s \ge t, r} d_{irs},\; (H-t) M_{ja}/p_{ija}\big)$ (with one-carton rounding headroom) whenever $h^E \ge h^B$ and $C^{in}_{ij} \ge 0$, which preserves global optimality.

Binary variables $Y_{ijat}$ are instantiated only for dual-eligible $(i, j)$ pairs where both areas can hold positive pre-pick stock: single-area SKUs omit exclusivity binaries, and week-0 pairs locked by existing zone inventory ($E_{ija0} > 0$) fix the opposing area's placement $K_{ij a' 0} = 0$ directly. Whenever $c_i K^{\text{ub}}_{ijat} < M^{\text{pre}}_{ijat}$, the linking cut $K_{ijat} \le K^{\text{ub}}_{ijat} Y_{ijat}$ is also added. Keeping the clique form $\sum_a Y_{ijat} \le 1$ preserves solver clique/indicator reductions.

If authorization is zero, no stock can occupy the area. A SKU may be stocked at multiple DCs but at most one area within each DC when exclusivity is enabled. Existing inventory occupies its original area until depleted; implicit relocation is not permitted.

## Rolling-horizon execution

At planning origin $\tau$, optimize up to $H$ forecast weeks, truncated at the final evaluation week. Before invoking HiGHS, the solver computes and validates a feasible heuristic fallback plan and supplies it as a MIP warm-start whenever it satisfies variable bounds. Commit only the first week's carton placements, then observe actual demand and solve a separate fixed-placement dispatch LP. Persist the ending inventory and advance one week.

An optional first-stage integer mode (`relax_future=True`, CLI `--relax-future`) enforces whole-carton integrality on $K_{ija0}$ and binary area exclusivity on $t=0$ while relaxing provisional future periods $t \ge 1$ to continuous LP lookahead. Committed week-0 placements remain strictly feasible under the same validation checks as the full MILP.

This separates planning decisions from actual-demand execution and prevents future demand leakage. Policy comparisons use identical realized demand and receipts.

For large catalogs (10k–200k+ SKUs) where a monolithic Pyomo MILP is impractical, an additive pure-NumPy Lagrangian decomposition engine dualizes Constraints 4 and 5 (the only cross-SKU coupling constraints) and solves all $N$ per-SKU subproblems independently with exact area exclusivity and primal feasibility repair; see [Lagrangian scaling](LAGRANGIAN_SCALING.md).

## Modeling assumptions

- Deterministic forecast vintages and known scheduled receipts.
- Immediate placement availability, static storage and weekly throughput capacity.
- Continuous fulfillment, integer cartons, linear cost functions.
- Lost sales rather than backlog; no relocation or transfer lead time.
- No terminal inventory target or terminal value.

These assumptions define a reproducible baseline rather than a full representation of operational warehouse execution.
