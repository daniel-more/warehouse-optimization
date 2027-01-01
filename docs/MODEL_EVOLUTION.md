# Model evolution and reference benchmarks

All experiments use synthetic data. Reference runs are retained for reproducibility; their objectives and input assumptions differ across modes, so results should only be compared within each experiment.

## V0.1 — Independent distribution centers

Sparse Pyomo MILP for integer cartons and exclusive area assignment, with validation and a greedy fallback. Demand and stock are assigned to each DC in advance; independent solves are exact for this model because there is no shared network constraint.

Reference: 100 distinct SKUs, three DCs, 300 SKU/DC combinations, seed 42, 8-second per-DC solver budget, 1% target gap.

| Policy | Penalized objective | Picking cost | Unit fill rate |
|---|---:|---:|---:|
| Manual only | $68,953.65 | $9,552.43 | 63.66% |
| ABC | $18,835.01 | $12,211.70 | 96.04% |
| Greedy | $17,884.53 | $11,261.22 | 96.04% |
| Optimized | $17,444.90 | $10,821.59 | 96.04% |

The selected MILP plan lowers picking expense by 3.90% and objective by 2.46% relative to greedy at equal modeled service. The manual-only reference has markedly lower service.

A separate single-DC smoke test with 1,000 SKUs produced 5,752 variables and 7,710 constraints, model build time 0.168 seconds, solve time 2.122 seconds, and reported gap approximately 0.00026%. This is a single synthetic run, not a scalability guarantee. Reproduce with `configs/benchmark_1000.json` (legacy V0.1 output folders were pruned from `results/` to keep the repository focused on the three V0.7 showcase runs).

## V0.2 — Joint network allocation

Demand is defined by SKU and customer region, and available inventory pools across DCs. The sequential comparator first assigns regions to nearest-cost DCs with stock quotas, then solves the restricted picking-area model. The joint MILP optimizes these coupled decisions directly. Both use identical costs and physical constraints.

Reference: 60 SKUs, 3 DCs, 5 regions, seed 42, 6,042 units of forecast demand.

| KPI | Sequential | Joint |
|---|---:|---:|
| Unit fill rate | 93.52% | 96.79% |
| Expected units fulfilled | 5,650.76 | 5,848.00 |
| Inbound cost | $1,928.31 | $2,052.43 |
| Picking cost | $5,468.66 | $5,341.38 |
| Outbound cost | $2,098.45 | $2,232.95 |
| Direct cost | $9,495.42 | $9,626.76 |
| Shortage penalty | $5,043.46 | $2,516.87 |
| Penalized objective | $14,538.88 | $12,143.63 |

The joint policy reduces the objective by 16.47%, improves fill rate by 3.26 percentage points, and increases direct expense by 1.38% while serving more demand. Both solver incumbents were validated, with reported gaps of 0.510% and 0.0245% respectively. Reproduce with `configs/network_demo.json` and [04 — Network allocation](../notebooks/04_network_allocation.ipynb).

## V0.3 — Stateful rolling horizon

Extends the joint network formulation to multi-period upstream and DC-area inventory conservation, incoming replenishment, inventory holding costs and chronological forecast vintages. The execution LP observes actual demand but cannot change committed placements. See [technical evaluation](TECHNICAL_EVALUATION.md) for the original V0.3 12-week diagnostic replay.

## V0.4–V0.7 — Service layer, dashboard, six-strategy benchmark, and CI

Adds the FastAPI + SQLite + singleton worker architecture, interactive Streamlit dashboard, isolated public HTTPS showcase with read-only host mounts, named guest invite codes for bounded 2–10 SKU interactive runs, GitHub Actions CI with container smoke tests, tightened MILP formulation with heuristic warm starts and optional LP lookahead (`--relax-future`), and parallel matched six-policy benchmarking (`S01`–`S06`) across automation throughput levels (80%, 100%, 120%). See [strategy study](STRATEGY_STUDY.md) and [dashboard guide](DASHBOARD.md).

## Large-scale Lagrangian decomposition (pure NumPy, up to 200k+ SKUs)

Adds a vectorized NumPy scenario representation (`array_model.py`), Lagrangian capacity decomposition (`lagrangian.py`) dualizing the 12 shared DC storage and picking constraints with exact per-SKU area exclusivity and primal feasibility repair, and a compact large-scale CLI (`large_scale_study.py`) verified directly against the untouched V0.3 Pyomo MILP. Solves single-week 200,000-SKU instances in ~33 seconds (2.14% proven duality gap) and 4-week rolling replays in ~2.5 minutes. See [Lagrangian scaling](LAGRANGIAN_SCALING.md).

Run each mode using the corresponding configuration file. Use a separate output directory for each experiment; the batch CLI does not provide transactional publication or locking.
