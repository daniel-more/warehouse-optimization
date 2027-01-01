# Large-Scale Lagrangian Decomposition (Up to 200,000+ SKUs)

The monolithic Pyomo/HiGHS MILP engine (`dynamic_optimization.py`) solves small and medium catalogs (6–100 SKUs) with exact branch-and-bound, while the additive Lagrangian decomposition engine (`array_model.py`, `lagrangian.py`, `large_scale_study.py`) scales the same network placement and dispatch formulation linearly to **200,000+ SKUs** in pure NumPy.

All existing V0.1–V0.7 Pyomo/HiGHS pipelines, CLIs, notebooks, APIs, and reference benchmarks remain unchanged and serve as the ground-truth reference in automated tests (`tests/test_lagrangian.py`). All data, costs, and results below are synthetic and illustrative.

## Mathematical structure and decomposition

In the single-week ($H = 1$) placement formulation:

- **Five constraint families are 100% separable per SKU $i$:** upstream inventory balance, DC-area inventory balance, regional demand balance, arc eligibility, and manual/auto area exclusivity within each DC.
- **Only two constraint families couple SKUs across the catalog:**
  1. Pre-pick storage volume: $\sum_{i \in I} v_i \big(E_{ija}^0 + c_i K_{ija}\big) \le S_{ja} \quad \forall j \in J,\; a \in \mathcal{A}$
  2. Picking throughput minutes: $\sum_{i \in I}\sum_{r \in R} p_{ija} Q_{ijar} \le M_{ja} \quad \forall j \in J,\; a \in \mathcal{A}$

With 3 DCs and 2 picking areas, that is only **$2 \times 3 \times 2 = 12$ coupling constraints** for planning (and **$6$** picking-minute constraints for fixed-placement actual dispatch), regardless of whether $N = 30$ or $N = 200{,}000$.

Dualizing those 12 capacity limits with nonnegative shadow prices $\lambda^{\text{vol}}_{ja}, \lambda^{\text{min}}_{ja} \ge 0$ produces the Lagrangian dual function:

$$
L(\lambda^{\text{vol}}, \lambda^{\text{min}}) = Z_{\text{const}} - \sum_{j,a}\big(\lambda^{\text{vol}}_{ja} S^{\text{free}}_{ja} + \lambda^{\text{min}}_{ja} M_{ja}\big) - \sum_{i=1}^{N} \max_{(K_i, Q_i) \in \tilde{\mathcal{X}}_i} f_i(K_i, Q_i; \lambda^{\text{vol}}, \lambda^{\text{min}})
$$

Every per-SKU maximization $\max f_i$ is solved **independently and exactly** across all $N$ SKUs simultaneously in vectorized NumPy:

- **Exact binary area exclusivity:** Enumerates all $2^J$ (at most 8 for 3 DCs) valid manual/auto area combinations per SKU, respecting opening-stock locks and eligibility. This avoids Big-M LP relaxation weakening entirely.
- **Continuous-carton outer relaxation for the dual bound:** Relaxes $K_{ija} \in \mathbb{Z}_{\ge 0}$ to continuous units inside the per-SKU subproblem, ensuring $L(\lambda) \le Z^*_{\text{MILP}}$ is a **mathematically guaranteed global lower bound** for every $\lambda \ge 0$.
- **Exact vectorized per-SKU flow:** Exploits exact fast paths when opening zone stock is zero or upstream supply covers regional demand, falling back to an exact vectorized Bellman-Ford Successive Shortest Augmenting Path (`solve_bipartite_max_weight`, verified against HiGHS LP to $< 10^{-12}$) only on the remaining multi-DC opening-stock SKUs.

## Dual updates, primal repair, and dispatch

1. **Scale-invariant deflected Polyak subgradient:** Normalizes storage and picking-minute violations by zone capacity ($r_m = g_m / \max(1, C_m)$) with Camerini–Fratta–Maffioli momentum and adaptive step decay. Week-to-week rolling replays warm-start week $t$'s multipliers from week $t-1$'s converged shadow prices.
2. **Volume-algorithm primal averaging (`P_bar`):** Maintains an exponentially weighted average of dual proposals to dampen bang-bang oscillation among near-indifferent SKUs.
3. **Strict integer primal feasibility repair:**
   - Floors continuous dual placements to whole cartons while preserving each SKU's dual-assigned DC/area fractional remainder.
   - Trims any remaining storage overage by ascending demand-weighted value per unit volume.
   - Completes dual-assigned fractional cartons at their own DC/area ranked by exact marginal dollar gain per carton volume, spills remaining unserved demand to each SKU's best slack zone, and performs exclusivity-aware auto-to-manual demotion when auto storage is saturated and manual storage has slack.
4. **Dualized fixed-placement dispatch:** Solves the 6-constraint picking-minute dispatch problem via the same Lagrangian dual + strict primal trim/refill for both planning evaluation and realized-demand execution.
5. **Independent vectorized validation:** Every committed week passes `transition_array`, verifying carton integrality, eligibility, exclusivity, upstream/zone/demand balance, inventory conservation, storage $\le S_{ja}$, and minutes $\le M_{ja}$ to `1e-5` (matching `inventory_state.transition` to machine precision).

## Ground-truth verification vs Pyomo/HiGHS MILP

Single-week ($H=1$) comparison on identical V0.3 `generate_dynamic` datasets (`seed=42`, `exclusive=True`):

| SKUs | Exact Pyomo MILP | Lagrangian (Pure NumPy) | Proven LB | Duality gap | vs Exact MILP |
|---:|---:|---:|---:|---:|---:|
| 30 | $3,269.49 (`0.32s`) | $3,319.13 (`0.17s`) | $3,180.63 | 4.17% | +1.52% |
| 100 | $16,780.78 (`0.91s`) | $17,004.08 (`0.28s`) | $16,462.56 | 3.18% | +1.33% |

On all tested cases (`exclusive=True` and `exclusive=False`), `Lagrangian LB <= Exact MILP` holds strictly and repaired plans pass the untouched V0.3 `inventory_state.transition` validator with $< 10^{-12}$ accounting difference.

## Scaling benchmarks (1,000 to 200,000 SKUs)

Measured locally on synthetic `generate_array_scenario` runs (`3` DCs, `5` regions, `seed=42`, `exclusive=True`, single-process pure NumPy, `max_iter=40`):

### Single-week scaling ladder (Week 1)

| SKUs | Generate | Solve (40 iters) | Proven LB | Feasible Integer UB | Proven gap | vs Greedy | Peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 0.01 s | 0.41 s | $156,645 | $160,161 | 2.20% | −44.1% | 115 MB |
| 10,000 | 0.04 s | 1.86 s | $1,560,646 | $1,602,286 | 2.60% | −44.4% | 184 MB |
| 50,000 | 0.20 s | 8.52 s | $7,762,712 | $7,936,208 | 2.19% | −41.0% | 402 MB |
| 200,000 | 1.04 s | 33.11 s | $30,987,890 | $31,664,853 | 2.14% | −43.9% | 1,451 MB |

### Full 4-week rolling-origin replay at 200,000 SKUs

`200,000 SKUs × 3 DCs × 5 regions × 4 weeks`, `seed=42`, forecast-only placement planning followed by realized-demand dispatch (`0.83 s` data generation, `1.84 GB` peak RSS across all 3 policies):

| Policy | Modeled objective | Direct cost | Shortage penalty | Fill rate | Runtime | Mean planning gap |
|---|---:|---:|---:|---:|---:|---:|
| S01 Manual | $525,639,665 | $98,126,273 | $427,513,392 | 58.16% | 3.5 s | — |
| S02 Greedy | $237,506,712 | $127,084,967 | $110,421,745 | 89.01% | 4.8 s | — |
| L04 Lagrangian network | $175,046,287 | $135,524,121 | $39,522,166 | 96.61% | 153.8 s | 4.40% |

Relative to `S02 Greedy`, `L04 Lagrangian network` lowers total modeled objective by **26.3%**, lifts realized fill rate by **+7.60 percentage points**, and cuts modeled shortage penalty by **64.2%**. Timing and memory depend on hardware and NumPy/BLAS builds; these synthetic benchmarks are illustrative.

## CLI usage

```bash
# 10,000 SKUs, 12 weeks (finishes in ~20–30 seconds)
python -m warehouse_optimizer.large_scale_study \
  --skus 10000 --weeks 12 --output results/my_scale_10k

# 200,000 SKUs, 4 weeks
python -m warehouse_optimizer.large_scale_study \
  --skus 200000 --weeks 4 --mip-gap 0.025 --max-iter 35 --output results/my_scale_200k
```

To avoid multi-GB per-SKU CSV exports, `large_scale_study` writes compact dashboard-compatible outputs (`comparison.csv`, `weekly.csv`, `utilization.csv`, `solver_diagnostics.csv`, `run_manifest.json`, and `sensitivity.csv` when multiple `--capacity` levels are requested). Any local run written under `results/` is automatically discovered by the private dashboard after clicking **Refresh data**.
