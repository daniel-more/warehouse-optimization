# V0.3 — Technical evaluation and development priorities

## Model overview
The framework is a synthetic decision-support system for the apparel logistics problem of placing inventory across a distribution center network and choosing manual or automated picking areas. The forecast is by SKU and demand region, not DC. The Pyomo mixed-integer model decides carton placements and regional flows jointly, honoring shared upstream availability, storage, eligibility and picking throughput. The single-period model is extended to a rolling horizon with upstream and DC-area inventory state. Each week the model only commits the first period's carton placements from the forecast; actual demand is then handled by a fixed-placement dispatch LP. Ending stock carries forward, so the optimizer cannot create inventory or silently relocate it. The evaluation compares against a greedy placement policy and a one-week MILP on identical realized demand. Cost and service are evaluated separately, and the optimizer has a validated fallback if the solve budget is exhausted.

## Reference replay (synthetic, seed 42)
30 SKUs, 3 DCs, 5 demand regions, 12 weeks, 26,406 total realized units demanded; 2-second planning solve budget per weekly invocation, relative gap target 3%.

| Policy | Direct modeled cost | Lost-sales penalty | Total modeled objective | Fill rate | Unmet units |
|---|---:|---:|---:|---:|---:|
| Greedy | $44,732 | $28,599 | $73,331 | 90.73% | 2,449 |
| One-week MILP | $41,380 | $15,338 | $56,718 | 95.72% | 1,131 |
| Four-week MILP | $40,028 | $27,472 | $67,501 | 92.25% | 2,046 |

Interpretation: one-week MILP reduced the objective by 22.7% against greedy; four-week MILP reduced it by 8.0%. Four-week direct cost was 3.3% lower than one-week, but its service was worse by 3.47 percentage points. It is not an improvement against one-week on the specified objective. The four-week run had 10 time-limited accepted incumbents, 1 time-limited heuristic fallback, and 1 solver-reported optimal termination (within the configured tolerance). Its mean recorded planning gap was 20.4%, compared to 1.8% for the one-week model. All 36 actual dispatch solves returned optimal with fixed placements. One seed is not enough to estimate operational improvements; the results are illustrative and do not estimate actual company savings.

Why did rolling underperform? Limited solver time, forecast error and the truncated horizon are hypotheses, not causal conclusions. Test different time limits and horizons, tighten MIP formulation, warm-start, replay multiple seeds, compare service and cost, and calibrate shortage penalties against real business economics. A production deployment would select a policy based on repeated evaluation and service targets, not simply on planning horizon length.

## Formulation and runtime updates
Subsequent engine updates strengthened the dynamic MILP and study runner without changing the mathematical optimum of the exact model:
- Tight per-period, per-arc Big-M bounds (`M_pre`, `K_ub`), explicit variable bounds, and active-only exclusivity cliques (`Y_auto + Y_manual <= 1`, fixing week-0 areas already occupied by opening stock).
- Validated fallback plans passed to `appsi_highs` as MIP warm starts.
- Optional first-stage integer lookahead (`relax_future=True` / `--relax-future`), keeping committed week-0 placements strictly integer/exclusive while solving provisional weeks $t \ge 1$ continuously.
- Multi-process parallel execution across `(capacity, policy)` runs in `strategy_study.py` (heaviest-first LPT scheduling with single-threaded solver workers).

## Production path
- Validate actual WMS inventory, receipts, forecast vintages, capacity and cost master data.
- Explicit transfer lead times, service targets, returns and replenishment uncertainty where necessary.
- For large catalogs (10k–200k+ SKUs), replace monolithic Pyomo MILPs and Python dict-of-tuple state loops with vectorized array storage and capacity decomposition (e.g., Lagrangian / Dantzig–Wolfe over the global DC-area storage and throughput constraints).
- Track solution status, bounds, runtime and exceptions; keep feasible fallback and operational acceptance checks.
- Batch scheduling, run ID/versioning, durable inputs and outputs, approval and handoff to WMS. This version is a local prototype, not a deployed production service.

## Technical discussion
1. Why is a network optimizer different from independent DC optimizers?
2. How does the state prevent phantom inventory and implicit area switching?
3. Why is the LP dispatch decision allowed to use actual demand, but the placement decision not?
4. How would you compare a four-week model fairly to an existing one-week plan?
5. What changes if a planner overrides a placement or a receipt is delayed?
6. What would you do when a solve reaches the time limit?
